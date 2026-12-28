"""Current-session authorization for the separate E-Mobile connection."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlencode

from app.emobile_text import legacy_text
from app.im_client import (
    IMClientService,
    IMClientTicketExpired,
    _RequestLease,
    check_im_session,
    check_im_ticket_deadline,
    peer_visible,
)
from app.ports.auth import (
    AuthenticatedSessionContext,
    Principal,
    SessionRevocationStorePort,
    authenticated_session,
)
from app.ports.credential_binding import CredentialBindingStorePort, CredentialBindingVerifierPort
from app.ports.im_client import IMClientError, IMClientRequest, IMClientResponse
from app.ports.system_entry import EntryPasswordReaderPort, SystemEntryError
from app.system_entry.service import verify_oa_owner

_log = logging.getLogger(__name__)
MAX_MEDIA_BYTES = 20 * 1024 * 1024
MAX_MEDIA_THUMBNAIL_BYTES = 128 * 1024


class Connector(Protocol):
    async def call(self, scope: str, operation: str, **data: Any) -> dict[str, Any]: ...
    async def upload(self, scope: str, body: AsyncIterator[bytes], **data: Any) -> str: ...
    def attachment(
        self, scope: str, **data: Any,
    ) -> AbstractAsyncContextManager[IMClientResponse]: ...
    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class Lease:
    session: AuthenticatedSessionContext = field(repr=False)
    binding_id: str = field(repr=False)
    revision: int
    scope: str = field(repr=False)

    @property
    def expires_ms(self) -> int:
        return int(self.session.expires_at.timestamp() * 1000)


@dataclass(slots=True)
class _ConnectionWatch:
    lease: Lease = field(repr=False)
    requested_start: bool = False
    task: asyncio.Task[None] = field(init=False, repr=False)


class EMobileService:
    def __init__(
        self, *, connector: Connector, bindings: CredentialBindingStorePort,
        reader: EntryPasswordReaderPort, verifier: CredentialBindingVerifierPort,
        revocations: SessionRevocationStorePort, tenant_id: str,
        zulip: IMClientService | None,
        peer_ids: Callable[[list[str]], Awaitable[dict[str, int]]] | None,
        verify_directory_ref: Callable[[Principal, AuthenticatedSessionContext, str], str]
        | None = None,
        directory_key: Callable[[int], Awaitable[str | None]] | None = None,
    ) -> None:
        self._connector, self._bindings, self._reader = connector, bindings, reader
        self._verifier, self._revocations, self._tenant_id = verifier, revocations, tenant_id
        self._zulip, self._peer_ids = zulip, peer_ids
        self._directory_key = directory_key
        self._verify_directory_ref = verify_directory_ref
        self._watchers: dict[str, _ConnectionWatch] = {}

    async def _lease(self, principal: Principal) -> Lease | None:
        session = authenticated_session.get()
        if session is None or session.principal != principal:
            raise IMClientError("authentication_required", 401, "Authentication required.")
        await check_im_session(self._revocations, session)
        if principal.org_ctx.tenant_id != self._tenant_id:
            raise IMClientError("EMOBILE_DISABLED", 503, "E-Mobile is not configured.")
        binding = await self._bindings.get_browser_binding_status(principal)
        if (binding.binding_state not in {"unverified", "active"}
                or binding.binding_id is None or binding.binding_revision is None):
            return None
        key = [principal.org_ctx.tenant_id, principal.ai_user_id,
               binding.binding_id, binding.binding_revision]
        scope = hashlib.sha256(
            b"emobile\0" + session.fingerprint + json.dumps(key).encode(),
        ).hexdigest()
        return Lease(session, binding.binding_id, binding.binding_revision, scope)

    async def _invalidate(self, scope: str) -> None:
        try:
            await self._connector.call(scope, "invalidate")
        except IMClientError:
            _log.info("im stage=invalidate source=emobile result=failed code=EMOBILE_UNAVAILABLE")

    async def _revalidate(self, lease: Lease) -> None:
        try:
            await check_im_session(self._revocations, lease.session)
            current = await self._bindings.get_browser_binding_status(lease.session.principal)
            if (current.binding_id != lease.binding_id or current.binding_revision != lease.revision
                    or current.binding_state not in {"unverified", "active"}):
                raise IMClientError("EMOBILE_BINDING_CHANGED", 409, "OA binding changed.")
        except IMClientTicketExpired:
            # An in-flight request can expire after the same login has renewed.
            raise
        except IMClientError:
            await self._invalidate(lease.scope)
            raise
        check_im_ticket_deadline(lease.session)

    def _track_connection(self, lease: Lease, *, requested_start: bool = False) -> None:
        watch = self._watchers.get(lease.scope)
        if watch is None:
            watch = _ConnectionWatch(lease, requested_start=requested_start)
            self._watchers[lease.scope] = watch
            watch.task = asyncio.create_task(self._watch(watch))
        else:
            if lease.session.expires_at > watch.lease.session.expires_at:
                watch.lease = lease
            watch.requested_start |= requested_start

    async def _watch(self, watch: _ConnectionWatch) -> None:
        try:
            while True:
                await asyncio.sleep(15)
                lease = watch.lease
                try:
                    await self._revalidate(lease)
                except IMClientTicketExpired:
                    if watch.lease is lease:
                        # The connector enforces the last validated request's deadline.
                        return
        except IMClientError:
            return
        finally:
            self._watchers.pop(watch.lease.scope, None)

    async def _login(self, lease: Lease, **captcha: Any) -> dict[str, Any]:
        principal = lease.session.principal
        try:
            credential = await self._reader.load_password_for_entry(
                principal.ai_user_id, "oa", tenant_id=principal.org_ctx.tenant_id,
            )
            await verify_oa_owner(self._verifier, principal, credential)
        except SystemEntryError as error:
            _log.info("im stage=oa_owner source=emobile result=failed code=%s", error.code)
            raise IMClientError(error.code, 409, "OA binding could not be verified.") from None
        await self._revalidate(lease)
        return await self._connector.call(
            lease.scope, "login", username=credential.login_id.get_secret_value(),
            password=credential.password.get_secret_value(), tenantId=self._tenant_id,
            directoryUserId=principal.org_ctx.directory_user_id,
            expiresAt=lease.expires_ms, **captcha,
        )

    async def _map_peers(self, principal: Principal, items: list[dict[str, Any]]) -> None:
        zulip = self._zulip
        if zulip is None or self._peer_ids is None:
            return
        keys = list({
            key for item in items for key in (item.get("personKey"), item.get("senderKey")) if key
        })
        if not keys:
            return
        try:
            lease = await zulip.acquire(principal)
            candidates = await self._peer_ids(keys)
        except IMClientError:
            for item in items:
                if not item["isGroup"] and not item.get("isNotification") and item.get("personKey"):
                    item["zulipMappingPending"] = True
            return  # The independent legacy list remains usable during a new-channel outage.
        allowed = await asyncio.gather(
            *(peer_visible(zulip, lease, im_id) for im_id in candidates.values()),
            return_exceptions=True,
        )
        ids: dict[str, int] = {}
        pending_keys: set[str] = set()
        for (key, im_id), result in zip(candidates.items(), allowed, strict=True):
            if result is True:
                ids[key] = im_id
            elif isinstance(result, IMClientError):
                pending_keys.add(key)
            elif isinstance(result, BaseException):
                raise result
        for item in items:
            if not item["isGroup"] and item.get("personKey") in ids:
                item["zulipUserId"] = ids[item["personKey"]]
            if item.get("senderKey") in ids:
                item["senderZulipId"] = ids[item["senderKey"]]
            if (
                not item["isGroup"] and not item.get("isNotification")
                and item.get("personKey") in pending_keys
            ):
                item["zulipMappingPending"] = True

    @staticmethod
    async def _empty_body() -> AsyncIterator[bytes]:
        yield b""

    async def _directory_peer_route(
        self, principal: Principal, lease: Lease, *, connection: str, directoryRef: str,
    ) -> dict[str, Any]:
        session = authenticated_session.get()
        if self._verify_directory_ref is None or session is None or session != lease.session:
            raise IMClientError("EMOBILE_TARGET_UNVERIFIED", 409, "Legacy recipient is unverified.")
        key = self._verify_directory_ref(principal, session, directoryRef)
        if self._peer_ids is None:
            raise IMClientError("im_mapping_unavailable", 503, "IM mapping is unavailable.")
        try:
            candidates = await self._peer_ids([key])
        except IMClientError:
            raise IMClientError(
                "im_mapping_unavailable", 503, "IM mapping is unavailable.",
            ) from None
        if key in candidates:
            raise IMClientError("EMOBILE_TARGET_ROUTE_CHANGED", 409, "Recipient route changed.")
        result = await self._connector.call(
            lease.scope, "peer", connection=connection, personKey=key, expiresAt=lease.expires_ms,
        )
        if result["items"] == []:
            return {
                "items": [], "newOnly": bool(result.pop("newOnly", False)),
                "channel": None, "generation": result["generation"],
            }
        items = []
        for item in result["items"]:
            if (
                item.pop("personKey", None) == key and not item.get("isSelf")
                and not item.get("isGroup") and not item.get("isNotification")
            ):
                items.append(item)
        return {
            "items": items, "channel": "old" if items else None, "generation": result["generation"],
        }

    async def _peer_route(
        self, principal: Principal, lease: Lease, *, connection: str, zulipUserId: int,
    ) -> dict[str, Any]:
        zulip = self._zulip
        key = await self._directory_key(zulipUserId) if self._directory_key else None
        if key is None or zulip is None:
            raise IMClientError("EMOBILE_TARGET_UNVERIFIED", 409, "Legacy recipient is unverified.")
        new_lease = await zulip.acquire(principal)
        if not await peer_visible(zulip, new_lease, zulipUserId):
            raise IMClientError("EMOBILE_TARGET_UNVERIFIED", 409, "Legacy recipient is unverified.")
        result = await self._connector.call(
            lease.scope, "peer", connection=connection, personKey=key, expiresAt=lease.expires_ms,
        )
        if not result["items"]:
            result["channel"] = "new" if result.pop("newOnly", False) else None
            return result
        target = result["items"][0]
        target.pop("personKey")
        target["zulipUserId"] = zulipUserId
        result["channel"] = "old"
        try:
            old = await self._connector.call(
                lease.scope, "routeHistory", connection=connection, targetId=target["targetId"],
                isGroup=False, expiresAt=lease.expires_ms,
            )
            if old["generation"] != result["generation"]:
                raise IMClientError("EMOBILE_CONNECTION_CHANGED", 409, "Legacy connection changed.")
            if await self._newer_zulip_incoming(zulip, new_lease, zulipUserId, old):
                result["channel"] = "new"
        except IMClientError as error:
            if error.code in {
                "EMOBILE_CONNECTION_CHANGED", "EMOBILE_NOT_CONNECTED", "EMOBILE_BINDING_CHANGED",
                "EMOBILE_TARGET_ROUTE_CHANGED", "im_mapping_required", "authentication_required",
            } or error.http_status == 429:
                raise
            _log.info(
                "im stage=peer_route source=emobile result=history_unavailable code=%s", error.code,
            )
        return result

    async def _newer_zulip_incoming(
        self, zulip: IMClientService, lease: _RequestLease, peer_id: int, old: dict[str, Any],
    ) -> bool:
        covered_from = 0 if old["emptyConfirmed"] else old["coversFrom"]
        if covered_from is None:
            return False
        old_times = [item["timestamp"] for item in old["items"] if not item["outgoing"]]
        if any(value is None for value in old_times):
            return False
        query = urlencode({
            "anchor": "newest", "num_before": 50, "num_after": 0, "apply_markdown": "false",
            "narrow": json.dumps([{"operator": "dm", "operand": [peer_id]}]),
        }).encode()
        async with zulip.request(lease, IMClientRequest(
            kind="api", method="GET", path="/messages", query=query, headers={},
            body=self._empty_body(), session_scope=lease.scope,
        )) as response:
            if response.status != 200:
                return False
            page = json.loads(b"".join([chunk async for chunk in response.body]))
        if not page["found_newest"]:
            return False
        newest = max((item["timestamp"] * 1000 for item in page["messages"]
                      if item["sender_id"] == peer_id), default=-1)
        return newest >= covered_from and newest > max(old_times, default=-1)

    async def execute(
        self, principal: Principal, operation: str, **args: Any,
    ) -> dict[str, Any]:
        lease = await self._lease(principal)
        if lease is None:
            if operation in {"status", "start", "restart"}:
                return {
                    "phase": "unbound", "code": None, "connection": None,
                    "generation": None, "sequence": 0,
                }
            raise IMClientError("EMOBILE_BINDING_CHANGED", 409, "OA binding changed.")
        await self._revalidate(lease)
        if operation != "status":
            self._track_connection(lease, requested_start=operation in {"start", "restart"})
        if operation in {"start", "restart"}:
            result = await self._connector.call(
                lease.scope, operation, expiresAt=lease.expires_ms, **args,
            )
            if result.pop("loginRequested", False):
                result = await self._login(lease, connection=result["connection"])
        elif operation == "login":
            result = await self._login(lease, **args)
        elif operation == "directoryPeer":
            result = await self._directory_peer_route(principal, lease, **args)
        elif operation == "peer":
            result = await self._peer_route(principal, lease, **args)
        else:
            if operation == "send":
                args["text"] = legacy_text(args["text"])
                if not args["text"].strip():
                    raise IMClientError("EMOBILE_TEXT_EMPTY", 400, "No text to send.")
                await self._connector.call(
                    lease.scope, "authorizeSend", expiresAt=lease.expires_ms,
                    **{key: value for key, value in args.items() if key != "text"},
                )
                await self._revalidate(lease)
            if operation in {"prepareMedia", "submitMediaText"} and "text" in args:
                args["text"] = legacy_text(args["text"])
                if not args["text"].strip():
                    raise IMClientError("EMOBILE_TEXT_EMPTY", 400, "No text to send.")
            result = await self._connector.call(
                lease.scope, operation, expiresAt=lease.expires_ms, **args,
            )
        if operation in {"conversations", "search", "resolve", "history", "events"}:
            items = result["events" if operation == "events" else "items"]
            await self._map_peers(principal, items)
            if operation == "conversations":
                _log.info(
                    "im stage=conversation_avatars source=emobile people=%d mapped=%d",
                    sum(not item["isGroup"] for item in items),
                    sum("zulipUserId" in item for item in items),
                )
            for item in items:
                item.pop("personKey", None)
                item.pop("senderKey", None)
        await self._revalidate(lease)
        if (operation in {"start", "restart", "login", "reconnect"}
                and result.get("phase") == "verified"):
            result = await self._connector.call(
                lease.scope, "activate", generation=result["generation"],
                expiresAt=lease.expires_ms,
            )
            await self._revalidate(lease)
        if operation == "status" and result.get("connection"):
            self._track_connection(lease)
        if "phase" in result:
            result["bindingEpoch"] = hashlib.sha256(
                b"emobile/startup\0" + lease.scope.encode(),
            ).hexdigest()
        return result

    async def send_media_file(
        self, principal: Principal, body: AsyncIterator[bytes], **args: Any,
    ) -> dict[str, Any]:
        lease = await self._lease(principal)
        if lease is None:
            raise IMClientError("EMOBILE_BINDING_CHANGED", 409, "OA binding changed.")
        await self._revalidate(lease)
        self._track_connection(lease)

        async def validated_body() -> AsyncIterator[bytes]:
            async for chunk in body:
                yield chunk
            # The connector only starts the upload after receiving the full stream.
            await self._revalidate(lease)

        reference = await self._connector.upload(
            lease.scope, validated_body(), expiresAt=lease.expires_ms, **args,
        )
        await self._revalidate(lease)
        try:
            result = await self._connector.call(
                lease.scope, "submitMediaFile", expiresAt=lease.expires_ms,
                commitRef=reference, **args,
            )
        except IMClientError as error:
            if error.code == "EMOBILE_MEDIA_UNCONFIRMED":
                raise IMClientError(
                    "EMOBILE_MEDIA_UPLOADED_UNCONFIRMED", 503,
                    "File uploaded; message is unconfirmed.",
                ) from None
            raise
        await self._revalidate(lease)
        return result

    @asynccontextmanager
    async def read_attachment(
        self, principal: Principal, *, reference: str, variant: str,
    ) -> AsyncIterator[tuple[IMClientResponse, Callable[[], Awaitable[None]]]]:
        lease = await self._lease(principal)
        if lease is None:
            raise IMClientError(
                "EMOBILE_ATTACHMENT_NOT_VISIBLE", 404, "Attachment is not available.",
            )
        await self._revalidate(lease)
        self._track_connection(lease)
        async with self._connector.attachment(
            lease.scope, reference=reference, variant=variant, expiresAt=lease.expires_ms,
        ) as response:
            generation = response.headers["x-emobile-generation"]

            async def revalidate() -> None:
                await self._revalidate(lease)
                current = await self._connector.call(
                    lease.scope, "attachmentStatus", reference=reference, variant=variant,
                )
                if current["generation"] != generation:
                    raise IMClientError(
                        "EMOBILE_CONNECTION_CHANGED", 409, "E-Mobile connection changed.",
                    )

            await revalidate()
            yield response, revalidate

    async def aclose(self) -> None:
        watchers = tuple(self._watchers.items())
        for _, watch in watchers:
            watch.task.cancel()
        await asyncio.gather(*(watch.task for _, watch in watchers), return_exceptions=True)
        await asyncio.gather(*(
            self._invalidate(scope) for scope, watch in watchers if watch.requested_start
        ))
        await self._connector.aclose()
