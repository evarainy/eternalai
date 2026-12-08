"""Read active IM through the same owner leases and file routes as the clients."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import unquote, urlencode, urlsplit

from app.chat_sources import (
    SourceAction,
    SourceContinuationUnavailable,
    SourceCoverage,
    SourceReadView,
    chat_read_request,
    chat_zulip_history_target,
)
from app.emobile import EMobileService
from app.im_client import IMClientService
from app.infra.adapters.chat_reads import AdditionalRead, SourceReadUnavailable
from app.ports.auth import Principal
from app.ports.im_client import IMClientError, IMClientRequest

if TYPE_CHECKING:
    from app.im_client import _RequestLease

_ZULIP_UPLOAD = re.compile(r"/user_uploads/(?:download/)?[1-9]\d*/[^?#]+")
_EMOBILE_REFERENCE = re.compile(r"[0-9a-f]{64}")
_IM_RESULT_LIMIT = 1_048_576
_ZULIP_ATTACHMENT_LIMIT = 12


class _ZulipFiles(HTMLParser):
    def __init__(self, origin: str | None) -> None:
        super().__init__()
        self._origin = urlsplit(origin) if origin else None
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        value = dict(attrs).get("href") if tag == "a" else None
        if not value or len(value) > 2048 or any(char.isspace() for char in value):
            return
        try:
            parsed = urlsplit(value)
        except ValueError:
            return
        if parsed.query or parsed.fragment:
            return
        if parsed.scheme or parsed.netloc:
            if self._origin is None or (parsed.scheme, parsed.netloc) != (
                self._origin.scheme,
                self._origin.netloc,
            ):
                return
        path = "/" + parsed.path.lstrip("/")
        decoded = unquote(path)
        if (
            not _ZULIP_UPLOAD.fullmatch(decoded)
            or any(part in {".", ".."} for part in decoded.split("/"))
            or any(not char.isprintable() or char in "\\%" for char in decoded)
        ):
            return
        self.links.append(path)


def _short(value: str) -> str:
    return " ".join(value.split())[:140]


async def _empty_body() -> AsyncIterator[bytes]:
    yield b""


def _project(item: dict[str, Any], *fields: str) -> dict[str, Any]:
    return {
        name: value
        for name in fields
        if isinstance(value := item.get(name), (str, int, bool, float))
    }


def _rows(page: dict[str, Any], key: str = "items") -> list[dict[str, Any]]:
    rows = page.get(key)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise SourceReadUnavailable("protocol_error")
    return rows


def _title_matches(value: object, selected: str) -> bool:
    return isinstance(value, str) and value.strip().casefold() == selected.strip().casefold()


def _named_scope_error(provider: str, *, ambiguous: bool) -> SourceReadUnavailable:
    return SourceReadUnavailable(
        "needs_binding_scope" if ambiguous else "permission_denied",
        code=f"{provider}_target_ambiguous" if ambiguous else f"{provider}_target_not_visible",
        summary=(
            "当前可见会话有同名或尚无法核清，请从原入口确认具体目标。"
            if ambiguous else "当前本人可见范围没有这个会话，请核对完整名称和来源。"
        ),
    )


def _unavailable(error: IMClientError) -> SourceReadUnavailable:
    status, message = {
        401: ("expired", "通信来源需要验证当前登录。"),
        403: ("permission_denied", "通信来源拒绝读取此范围。"),
        404: ("permission_denied", "本人当前可见范围没有该资源。"),
        409: ("unbound", "通信账号绑定或连接已改变，请打开原消息入口检查。"),
        502: ("upstream_error", "通信来源暂未能返回数据。"),
        503: ("upstream_error", "通信来源暂不可用。"),
        504: ("timeout", "通信来源查询超时。"),
    }.get(error.http_status, ("upstream_error", "通信来源未接受此查询。"))
    return SourceReadUnavailable(status, code=error.code, summary=message)


def _page(
    title: str,
    rows: list[dict[str, Any]],
    raw_count: int,
    *,
    scope: dict[str, Any],
    cursor: str | None = None,
    complete: bool | None = None,
    coverage_basis: str = "source_cursor",
    facts: dict[str, Any] | None = None,
    actions: list[SourceAction] | None = None,
    truncated: bool = False,
) -> SourceReadView:
    hints: list[str] = []
    for item in rows[:5]:
        card = item.get("card")
        value = (
            item.get("text")
            or item.get("summary")
            or item.get("title")
            or item.get("name")
            or (card.get("title") if isinstance(card, dict) else None)
            or item.get("topic")
        )
        if isinstance(value, str) and value.strip():
            hints.append("· " + _short(value))
    summary = "\n".join([f"{title}，本次返回 {len(rows)} 条", *hints])
    return SourceReadView(
        summary=summary,
        data={"items": rows, **({"next_cursor": cursor} if cursor else {}), **(facts or {})},
        scope=scope,
        actions=actions or [],
        coverage=SourceCoverage(
            raw_count=raw_count,
            returned_count=len(rows),
            has_more=True if cursor is not None else (False if complete is True else None),
            has_more_basis=coverage_basis,
            truncated=truncated,
        ),
    )


class CommunicationChatReads:
    def __init__(
        self,
        zulip: IMClientService | None,
        emobile: EMobileService | None,
        *,
        zulip_origin: str | None,
    ) -> None:
        self.zulip, self.emobile = zulip, emobile
        self._zulip_origin = zulip_origin

    def handlers(self) -> dict[str, AdditionalRead]:
        return {
            "zulip.conversations": self.zulip_conversations,
            "zulip.history": self.zulip_history,
            "zulip.attachments": self.zulip_attachments,
            "emobile.conversations": self.emobile_conversations,
            "emobile.latest_notifications": self.latest_notifications,
            "emobile.contacts": self.emobile_contacts,
            "emobile.history": self.emobile_history,
            "emobile.notification_history": self.emobile_notifications,
            "emobile.attachments": self.emobile_attachments,
        }

    async def binding_version(self, principal: Principal, source: str) -> str | None:
        try:
            if source == "zulip" and self.zulip is not None:
                lease = await self.zulip.acquire(principal)
                return f"{lease.snapshot.binding_id}:{lease.snapshot.binding_version}"
            if source == "emobile":
                _, _, state = await self._emobile_state(principal)
                epoch, generation = state.get("bindingEpoch"), state.get("generation")
                if isinstance(epoch, str) and isinstance(generation, str):
                    return f"{epoch}:{generation}"
        except IMClientError as error:
            if error.http_status >= 500:
                raise SourceContinuationUnavailable from None
        except SourceReadUnavailable as error:
            if error.status in {"upstream_error", "timeout"}:
                raise SourceContinuationUnavailable from None
        return None

    async def _zulip(
        self,
        principal: Principal,
        path: str,
        params: dict[str, Any],
        *,
        lease: _RequestLease | None = None,
    ) -> dict[str, Any]:
        if self.zulip is None:
            raise SourceReadUnavailable("not_configured")
        try:
            if lease is None:
                lease = await self.zulip.acquire(principal)
            request = IMClientRequest(
                kind="api",
                method="GET",
                path=path,
                query=urlencode(params).encode("ascii"),
                headers={},
                body=_empty_body(),
                session_scope=lease.scope,
            )
            body = bytearray()
            async with self.zulip.request(lease, request) as result:
                async for chunk in result.body:
                    if len(body) + len(chunk) > _IM_RESULT_LIMIT:
                        raise SourceReadUnavailable("protocol_error", code="zulip_result_too_large")
                    body.extend(chunk)
            await self.zulip.revalidate(lease)
            payload = json.loads(body)
        except IMClientError as error:
            raise _unavailable(error) from None
        except (UnicodeDecodeError, ValueError):
            raise SourceReadUnavailable("protocol_error") from None
        if not isinstance(payload, dict) or payload.get("result") != "success":
            raise SourceReadUnavailable("protocol_error")
        return payload

    @staticmethod
    def _zulip_scope(args: dict[str, Any]) -> list[dict[str, Any]]:
        channel, topic, peers = args.get("channel_id"), args.get("topic"), args.get("peer_ids")
        if channel is not None and not peers:
            return [
                {"operator": "channel", "operand": channel},
                *([{"operator": "topic", "operand": topic}] if topic is not None else []),
            ]
        if peers and channel is None and topic is None:
            return [{"operator": "dm", "operand": sorted(set(peers))}]
        raise SourceReadUnavailable(
            "needs_binding_scope",
            code="zulip_conversation_scope_required",
            summary="请选择一个频道（可加话题）或一组私聊参与者。",
        )

    async def _zulip_messages(
        self,
        principal: Principal,
        args: dict[str, Any],
        narrow: list[dict[str, Any]],
        *,
        apply_markdown: bool = False,
        include_anchor: bool = False,
        lease: _RequestLease | None = None,
    ) -> tuple[list[dict[str, Any]], str | None, bool | None]:
        anchor = args.get("cursor")
        provider_anchor = int(anchor) if anchor is not None else "newest"
        result = await self._zulip(
            principal,
            "/messages",
            {
                "anchor": provider_anchor,
                "include_anchor": "true" if include_anchor else "false",
                "num_before": args.get("limit", 20) - int(include_anchor),
                "num_after": 0,
                "apply_markdown": "true" if apply_markdown else "false",
                "narrow": json.dumps(narrow, ensure_ascii=False, separators=(",", ":")),
            },
            lease=lease,
        )
        rows = _rows(result, "messages")
        ids = [item["id"] for item in rows if type(item.get("id")) is int and item["id"] > 0]
        minimum = min(ids) if ids else None
        oldest = result.get("found_oldest")
        cursor = (
            str(minimum)
            if (
                oldest is False
                and minimum is not None
                and (
                    not isinstance(provider_anchor, int) or minimum < provider_anchor
                    or (include_anchor and minimum == provider_anchor)
                )
            )
            else None
        )
        return rows, cursor, oldest if isinstance(oldest, bool) else None

    async def zulip_conversations(
        self,
        principal: Principal,
        args: dict[str, Any],
        _: dict[str, Any],
    ) -> SourceReadView:
        channel = args.get("channel_id")
        if channel is not None:
            page = await self._zulip(principal, f"/users/me/{channel}/topics", {})
            raw = _rows(page, "topics")
            topics = [_project(item, "name", "max_id") for item in raw[: args.get("limit", 20)]]
            return _page(
                "Zulip 频道话题",
                topics,
                len(raw),
                scope={"kind": "channel", "channel_id": channel},
                complete=True if len(raw) == len(topics) else None,
                coverage_basis="source_topics",
                truncated=len(raw) > len(topics),
            )
        raw, cursor, oldest = await self._zulip_messages(principal, args, [])
        groups: dict[tuple[int, str] | tuple[int, ...], dict[str, Any]] = {}
        for item in sorted(raw, key=lambda msg: msg.get("timestamp") or 0, reverse=True):
            channel = item.get("stream_id")
            if type(channel) is int:
                topic = item.get("subject") or ""
                groups.setdefault(
                    (channel, topic),
                    {
                        "kind": "channel",
                        "channel_id": channel,
                        "topic": topic,
                        "title": item.get("display_recipient"),
                        "timestamp": item.get("timestamp"),
                    },
                )
            elif isinstance(item.get("display_recipient"), list):
                members = [
                    _project(user, "id", "full_name")
                    for user in item["display_recipient"]
                    if isinstance(user, dict) and type(user.get("id")) is int
                ]
                if members:
                    ids = tuple(sorted(user["id"] for user in members))
                    groups.setdefault(
                        ids,
                        {
                            "kind": "dm",
                            "peer_ids": list(ids),
                            "participants": members,
                            "timestamp": item.get("timestamp"),
                        },
                    )
        return _page(
            "Zulip 本人近期会话",
            list(groups.values()),
            len(raw),
            scope={"kind": "self_recent"},
            cursor=cursor,
            complete=oldest,
            coverage_basis="visible_message_window",
        )

    async def _zulip_read(
        self,
        principal: Principal,
        args: dict[str, Any],
        *,
        attachments: bool,
    ) -> SourceReadView:
        name = args.get("target_name")
        selection: dict[str, Any] = {}
        lease = None
        if isinstance(name, str):
            request = chat_read_request.get()
            target = chat_zulip_history_target(request.original_message, name) if request else None
            kind = target[1] if target and target[0] == name else None
            if kind != "channel" and kind != "dm":
                raise SourceReadUnavailable(
                    "needs_binding_scope", code="zulip_conversation_scope_required",
                    summary="请指定要查的频道或群，或写明与哪位本人可见用户私聊。",
                )
            if self.zulip is None:
                raise SourceReadUnavailable("not_configured")
            try:
                lease = await self.zulip.acquire(principal)
            except IMClientError as error:
                raise _unavailable(error) from None
            selection = await self._zulip_named_scope(principal, name, kind, lease=lease)
            args = {
                key: value for key, value in args.items() if key not in {"channel_id", "peer_ids"}
            } | selection
        narrow = self._zulip_scope(args)
        if query := args.get("query"):
            narrow.append({"operator": "search", "operand": query})
        if attachments:
            narrow.append({"operator": "has", "operand": "attachment"})
            return await self._zulip_attachment_page(principal, args, narrow)
        raw, cursor, oldest = await self._zulip_messages(principal, args, narrow, lease=lease)
        items = [
            {
                **_project(row, "id", "stream_id", "subject", "sender_full_name", "timestamp"),
                "text": row["content"][:800],
            }
            for row in raw if isinstance(row.get("content"), str)
        ]
        return _page(
            "Zulip 会话消息", items, len(raw), scope={
                "kind": "visible_conversation",
                **({"target_name": name} if name else {}),
                **selection,
            },
            cursor=cursor, complete=oldest, truncated=any(
                len(row["content"]) > 800 for row in raw if isinstance(row.get("content"), str)
            ),
        )

    async def _zulip_named_scope(
        self, principal: Principal, name: str, kind: Literal["channel", "dm"],
        *, lease: _RequestLease,
    ) -> dict[str, Any]:
        # The subscriptions API covers the user's channel list. The visible user
        # directory identifies a one-to-one DM peer independently of message recency.
        path, list_key, id_key, title_key = (
            ("/users/me/subscriptions", "subscriptions", "stream_id", "name")
            if kind == "channel" else ("/users", "members", "user_id", "full_name")
        )
        try:
            listing = await self._zulip(principal, path, {}, lease=lease)
        except SourceReadUnavailable as error:
            if error.code != "zulip_result_too_large":
                raise
            raise SourceReadUnavailable(
                "needs_binding_scope", code="zulip_conversation_scope_required",
                summary="本人可见列表未能完整核对，请在原消息入口选择会话或给出准确编号。",
            ) from None
        candidates: set[int] = set()
        for row in _rows(listing, list_key):
            identifier, title = row.get(id_key), row.get(title_key)
            if type(identifier) is not int or identifier <= 0 or not isinstance(title, str):
                raise SourceReadUnavailable(
                    "protocol_error",
                    summary="本人可见列表未能完整核对，请在原消息入口选择会话。",
                )
            if _title_matches(title, name):
                candidates.add(identifier)
        if kind == "channel" and not candidates:
            raise SourceReadUnavailable(
                "needs_binding_scope", code="zulip_conversation_scope_required",
                summary="当前订阅中没有核到该名称。请在原消息入口选择频道，或给出频道编号。",
            )
        if len(candidates) != 1:
            raise _named_scope_error("zulip", ambiguous=bool(candidates))
        identifier = next(iter(candidates))
        return {"channel_id": identifier} if kind == "channel" else {"peer_ids": [identifier]}

    async def _zulip_attachment_page(
        self, principal: Principal, args: dict[str, Any], narrow: list[dict[str, Any]],
    ) -> SourceReadView:
        reference = args.get("cursor", "")
        boundary: tuple[int, int] | None = None
        read_args = args
        if ":" in reference:
            window, message, offset = reference.split(":")
            boundary = (int(message), int(offset))
            read_args = {**args, "cursor": window}
        raw, older_cursor, oldest = await self._zulip_messages(
            principal, read_args, narrow, apply_markdown=True,
            include_anchor=boundary is not None or not reference,
        )
        messages = sorted(
            (row for row in raw if type(row.get("id")) is int and row["id"] > 0),
            key=lambda row: row["id"], reverse=True,
        )
        items: list[dict[str, Any]] = []
        actions: list[SourceAction] = []
        seen_paths: set[str] = set()
        cursor = older_cursor
        reached = boundary is None
        remaining_in_window = False
        # Replay the authorized window from its newest message for local deduplication.
        # Inside a message use the original order of the distinct attachment links.
        for row in messages:
            content = row.get("content")
            if not isinstance(content, str):
                continue
            selected = _project(row, "id", "stream_id", "subject", "sender_full_name", "timestamp")
            parser = _ZulipFiles(self._zulip_origin)
            parser.feed(content)
            for position, path in enumerate(dict.fromkeys(parser.links)):
                reached = reached or boundary == (row["id"], position)
                if path in seen_paths:
                    continue
                seen_paths.add(path)
                if not reached:
                    continue
                if len(actions) == _ZULIP_ATTACHMENT_LIMIT:
                    cursor = f"{messages[0]['id']}:{row['id']}:{position}"
                    remaining_in_window = True
                    break
                filename = unquote(path.rsplit("/", 1)[-1])[:150]
                items.append({**selected, "name": filename})
                actions.append(SourceAction(
                    kind="open_source", label=filename,
                    destination="zulip_attachment", resource_id=path,
                ))
            if remaining_in_window:
                break

        if not reached:
            raise SourceReadUnavailable(
                "protocol_error", code="zulip_attachment_cursor_changed",
                summary="附件续页位置已变更，请从当前会话重新查询。",
            )
        return _page(
            "Zulip 可见附件", items, len(raw), scope={"kind": "visible_conversation"},
            cursor=cursor, complete=oldest if not remaining_in_window else False,
            coverage_basis=("within_attachment_window" if remaining_in_window else "source_cursor"),
            actions=actions, truncated=remaining_in_window,
        )

    async def zulip_history(
        self,
        principal: Principal,
        args: dict[str, Any],
        _: dict[str, Any],
    ) -> SourceReadView:
        return await self._zulip_read(principal, args, attachments=False)

    async def zulip_attachments(
        self,
        principal: Principal,
        args: dict[str, Any],
        _: dict[str, Any],
    ) -> SourceReadView:
        return await self._zulip_read(principal, args, attachments=True)

    async def _emobile_state(
        self,
        principal: Principal,
    ) -> tuple[EMobileService, str, dict[str, Any]]:
        if self.emobile is None:
            raise SourceReadUnavailable("not_configured")
        try:
            status = await self.emobile.execute(principal, "status")
        except IMClientError as error:
            raise _unavailable(error) from None
        connection = status.get("connection")
        if status.get("phase") != "ready" or not isinstance(connection, str):
            phase = status.get("phase")
            summary = (
                "旧版消息需要在原入口验证后继续。"
                if phase in {"captcha", "password"}
                else ("旧版消息未连接，请在原入口打开本人连接。")
            )
            raise SourceReadUnavailable(
                "unbound", code="emobile_connection_required", summary=summary
            )
        return self.emobile, connection, status

    @staticmethod
    async def _emobile(
        service: EMobileService,
        principal: Principal,
        operation: str,
        connection: str,
        **arguments: Any,
    ) -> dict[str, Any]:
        try:
            return await service.execute(principal, operation, connection=connection, **arguments)
        except IMClientError as error:
            raise _unavailable(error) from None

    @staticmethod
    def _cursor(page: dict[str, Any]) -> str | None:
        value = page.get("nextCursor")
        if type(value) is int or isinstance(value, str):
            text = str(value)
            if re.fullmatch(r"[0-9]{1,20}", text):
                return text
        return None

    async def emobile_conversations(
        self,
        principal: Principal,
        args: dict[str, Any],
        _: dict[str, Any],
    ) -> SourceReadView:
        service, connection, _state = await self._emobile_state(principal)
        cursor = {"cursor": args["cursor"]} if "cursor" in args else {}
        page = await self._emobile(service, principal, "conversations", connection, **cursor)
        raw = _rows(page)
        items = [
            _project(row, "targetId", "title", "isGroup", "isNotification", "timestamp", "unread")
            for row in raw
        ]
        return _page(
            "E-Mobile 本人可见会话",
            items,
            len(raw),
            scope={"kind": "self_recent"},
            cursor=self._cursor(page),
            coverage_basis="conversation_cursor",
        )

    async def latest_notifications(
        self,
        principal: Principal,
        args: dict[str, Any],
        _: dict[str, Any],
    ) -> SourceReadView:
        service, connection, _state = await self._emobile_state(principal)
        cursor = {"cursor": args["cursor"]} if "cursor" in args else {}
        page = await self._emobile(service, principal, "conversations", connection, **cursor)
        raw = _rows(page)
        items = [
            _project(item, "targetId", "title", "unread")
            | {
                "summary": item.get("notificationPreview"),
                "timestamp_ms": item.get("timestamp"),
            }
            for item in raw
            if item.get("isNotification") is True
        ]
        return _page(
            "E-Mobile 当前页应用通知",
            items,
            len(raw),
            scope={"kind": "visible_notifications"},
            cursor=self._cursor(page),
            coverage_basis="conversation_cursor",
        )

    async def emobile_contacts(
        self,
        principal: Principal,
        args: dict[str, Any],
        _: dict[str, Any],
    ) -> SourceReadView:
        service, connection, _state = await self._emobile_state(principal)
        page = await self._emobile(
            service,
            principal,
            "search",
            connection,
            query=args["query"],
        )
        raw = _rows(page)
        items = [_project(row, "targetId", "title", "isGroup") for row in raw[:30]]
        return _page(
            "E-Mobile 联系人和群匹配",
            items,
            len(raw),
            scope={"kind": "visible_contacts"},
            coverage_basis="directory_search",
            truncated=len(raw) > len(items),
        )

    async def _emobile_read(
        self,
        principal: Principal,
        args: dict[str, Any],
        *,
        view: str,
    ) -> SourceReadView:
        service, connection, _state = await self._emobile_state(principal)
        notices = view == "notifications"
        if name := args.get("target_name"):
            if notices:
                page = await self._emobile(service, principal, "conversations", connection)
                matches = {
                    (row["targetId"], row["isGroup"]) for row in _rows(page)
                    if isinstance(row.get("targetId"), str) and type(row.get("isGroup")) is bool
                    and row.get("isNotification") is True and _title_matches(row.get("title"), name)
                }
                if self._cursor(page) is not None:
                    raise _named_scope_error("emobile", ambiguous=True)
            else:
                page = await self._emobile(service, principal, "search", connection, query=name)
                matches = {
                    (row["targetId"], row["isGroup"]) for row in _rows(page)
                    if isinstance(row.get("targetId"), str) and type(row.get("isGroup")) is bool
                    and row.get("isNotification") is not True
                    and _title_matches(row.get("title"), name)
                }
            if len(matches) != 1:
                raise _named_scope_error("emobile", ambiguous=bool(matches))
            target_id, is_group = next(iter(matches))
        elif "target_id" in args and (notices or "is_group" in args):
            target_id, is_group = args["target_id"], args.get("is_group", False)
        else:
            raise SourceReadUnavailable(
                "needs_binding_scope", code="emobile_target_required",
                summary="请指定当前本人可见的会话完整名称。",
            )
        target = {"targetId": target_id, "isGroup": is_group}
        resolved = await self._emobile(service, principal, "resolve", connection, **target)
        candidates = _rows(resolved)
        if not any(
            row.get("targetId") == target["targetId"]
            and row.get("isGroup") is target["isGroup"]
            and (row.get("isNotification") is True) == notices
            and row.get("unresolved") is not True
            for row in candidates
        ):
            raise SourceReadUnavailable(
                "permission_denied",
                code="emobile_target_not_visible",
                summary="该目标在本人当前连接下不可见，或属于其他会话类型。",
            )
        cursor = {"cursor": args["cursor"]} if "cursor" in args else {}
        result = await self._emobile(service, principal, "history", connection, **target, **cursor)
        raw = _rows(result)
        rows: list[dict[str, Any]] = []
        actions: list[SourceAction] = []
        query = args.get("query", "").casefold()
        wanted = args.get("message_id")
        for item in raw:
            if wanted is not None and wanted not in {item.get("key"), item.get("originalId")}:
                continue
            projected = _project(item, "key", "originalId", "senderName", "timestamp", "kind")
            if view == "attachments":
                attachment = item.get("attachment")
                if not isinstance(attachment, dict):
                    continue
                ref = attachment.get("reference")
                if not isinstance(ref, str) or not _EMOBILE_REFERENCE.fullmatch(ref):
                    continue
                rows.append(
                    {
                        **projected,
                        **_project(
                            attachment, "kind", "name", "size", "hasOriginal", "hasThumbnail"
                        ),
                    }
                )
                variant = (
                    "thumbnail"
                    if (attachment.get("kind") == "image" and not attachment.get("hasOriginal"))
                    else "download"
                )
                actions.append(
                    SourceAction(
                        kind="open_source",
                        label=str(attachment.get("name") or "打开消息附件")[:150],
                        destination="emobile_attachment",
                        resource_id=f"{ref}/{variant}",
                    )
                )
                continue
            text = item.get("text")
            if query and (not isinstance(text, str) or query not in text.casefold()):
                continue
            if isinstance(text, str):
                projected["text"] = text[:800]
            card = item.get("card")
            if notices and isinstance(card, dict):
                projected["card"] = _project(card, "title", "description", "label")
                link = item.get("notificationLink")
                if isinstance(link, str) and link:
                    # The connector emits this only for same-origin allowed OA record navigation.
                    projected["notification_link"] = link
            rows.append(projected)
        title = {
            "attachments": "E-Mobile 可见附件",
            "notifications": "E-Mobile 通知历史与卡片",
            "history": "E-Mobile 会话页内匹配" if query else "E-Mobile 会话历史",
        }[view]
        omitted = result.get("omitted", 0)
        return _page(
            title,
            rows,
            len(raw),
            scope={"kind": "visible_notifications" if notices else "visible_conversation"},
            cursor=self._cursor(result),
            complete=result.get("emptyConfirmed") is True,
            coverage_basis="visible_history_page",
            actions=actions,
            truncated=bool(omitted)
            or (
                view != "attachments"
                and any(
                    len(row.get("text", "")) > 800
                    for row in raw
                    if isinstance(row.get("text"), str)
                )
            ),
            facts={
                "omitted": omitted,
                "empty_confirmed": result.get("emptyConfirmed") is True,
                "covers_from": result.get("coversFrom"),
                **({"route_type": result.get("targetType")} if notices else {}),
            },
        )

    async def emobile_history(
        self,
        principal: Principal,
        args: dict[str, Any],
        _: dict[str, Any],
    ) -> SourceReadView:
        return await self._emobile_read(principal, args, view="history")

    async def emobile_notifications(
        self,
        principal: Principal,
        args: dict[str, Any],
        _: dict[str, Any],
    ) -> SourceReadView:
        return await self._emobile_read(principal, args, view="notifications")

    async def emobile_attachments(
        self,
        principal: Principal,
        args: dict[str, Any],
        _: dict[str, Any],
    ) -> SourceReadView:
        return await self._emobile_read(principal, args, view="attachments")
