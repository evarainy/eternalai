"""Ordinary Chat projections from the same services as the authenticated platform UI."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from fastapi import HTTPException

from app.admin.leader_roster import AdminLeaderRosterError, AdminLeaderRosterService
from app.admin.registry import AdminRequestContext
from app.background_jobs import BackgroundJobService
from app.chat_sources import SourceAction, SourceCoverage, SourceReadView, chat_read_request
from app.conversation_paging import decode_history_cursor, encode_history_cursor
from app.file_artifacts import FileArtifactService
from app.im_deliveries import IMDeliveryService
from app.infra.adapters.chat_reads import AdditionalRead, SourceReadUnavailable, erp_chat_handlers
from app.knowledge import BasicKnowledge
from app.knowledge.declarative import as_basic_knowledge
from app.ports.auth import Principal
from app.ports.background_jobs import BackgroundJobError
from app.ports.browser_chat import BrowserChatError, BrowserRunAccessPort
from app.ports.conversation_history import ConversationHistoryError, ConversationHistoryPort
from app.ports.desk_erp import DeskErpReaderPort
from app.ports.desk_memos import DeskMemoItem, DeskMemoStorePort
from app.ports.file_artifacts import ChatAttachmentError, FileArtifactError
from app.ports.im_deliveries import IMDeliveryError
from app.ports.knowledge_base import KnowledgeBasePort
from app.ports.organization_directory import OrganizationDirectoryReadError
from app.ports.organization_directory_sync import OrganizationDirectorySyncPort
from app.ports.runtime import chat_attachment_context
from app.ports.user_memories import MemoryOwner, UserMemoryStore, UserMemoryStoreError
from app.ports.user_preferences import UserPreferencesError, UserPreferencesPort
from app.ports.user_profile import UserProfilePort
from app.ports.user_skills import UserSkillError, UserSkillOwner
from app.ports.work_object_dispatch import WorkDispatchError
from app.system_entry.service import SystemEntryService
from app.user_memories import sensitive_kind
from app.user_skills.service import UserSkillService

if TYPE_CHECKING:
    from app.api.v1.credential_bindings import CredentialBindingService
    from app.api.v1.work_objects import WorkObjectService, WorkObjectView

_SELF = {"kind": "self"}
_HISTORY_SESSION = re.compile(r"sid_v1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_MESSAGE_CURSOR = re.compile(r"messages-([1-9][0-9]{0,8})-([0-9a-f]{16})")
_WORK_ACTIONS = frozenset(
    {
        "change_work_status",
        "edit_work_remark",
        "manage_work_attachment",
    }
)
_MATERIAL_NAME = re.compile(
    r"(?:根据|依据|查阅|查看|阅读|引用)\s*"
    r"(?:(?:我获准的|我有权查看的|已授权的|有权的)\s*)?"
    r"(?:《([^》]{1,100})》|[“「]([^”」]{1,100})[”」]|([^，,。！？；:：]{1,100}?)(?:的)?资料)"
)


def _listed(
    title: str,
    rows: list[dict[str, Any]],
    *,
    total: int | None = None,
    has_more: bool | None = None,
    cursor: str | int | None = None,
) -> SourceReadView:
    data: dict[str, Any] = {"items": rows}
    if cursor is not None:
        data["next_cursor"] = cursor
    return SourceReadView(
        summary=f"{title}，本次返回 {len(rows)} 条",
        data=data,
        scope=_SELF,
        coverage=SourceCoverage(
            total=total,
            returned_count=len(rows),
            has_more=has_more,
            has_more_basis="source_cursor" if cursor is not None else None,
            truncated=total is not None and total > len(rows),
        ),
    )


def _handoff(label: str, destination: str, resource: str | None = None) -> SourceAction:
    return SourceAction(
        kind="open_source", label=label, destination=destination, resource_id=resource
    )


def _blocked(code: str, summary: str) -> SourceReadUnavailable:
    return SourceReadUnavailable("permission_denied", code=code, summary=summary)


def _work_row(item: WorkObjectView) -> dict[str, Any]:
    keys = {
        "work_object_id",
        "state_authority",
        "source_system",
        "source_kind",
        "status",
        "source_title",
        "source_received_at",
        "source_fetched_at",
        "source_status",
        "title",
        "due_at",
        "completed_at",
        "series_id",
    }
    return item.model_dump(mode="json", include=keys)


@dataclass(slots=True)
class PlatformChatReads:
    work: WorkObjectService
    profile: UserProfilePort
    credentials: CredentialBindingService
    entries: SystemEntryService
    directory: OrganizationDirectorySyncPort
    directory_max_age: int
    leaders: AdminLeaderRosterService
    history: ConversationHistoryPort
    memory: UserMemoryStore
    preferences: UserPreferencesPort
    files: FileArtifactService | None
    jobs: BackgroundJobService
    memos: DeskMemoStorePort
    knowledge: BasicKnowledge
    fixed_document: AdditionalRead
    skills: UserSkillService | None
    deliveries: IMDeliveryService | None
    material_answer: Callable[
        [Principal, UUID | None, str | None, str | None], Awaitable[SourceReadView],
    ]
    browser: BrowserRunAccessPort | None = None
    desk_erp: DeskErpReaderPort | None = None
    knowledge_base: KnowledgeBasePort | None = None

    def handlers(self) -> dict[str, AdditionalRead]:
        reads: dict[str, AdditionalRead] = {
            "work.item_detail": self.item_detail,
            "work.item_history": self.item_history,
            "work.item_attachments": self.item_attachments,
            "work.series_history": self.series_history,
            "directory.dispatch_candidates": self.dispatch_candidates,
            "directory.snapshot_status": self.directory_status,
            "directory.dispatch_leaders": self.leader_roster,
            "identity.self_profile": self.self_profile,
            "identity.bindings": self.binding_status,
            "delivery.records": self.delivery_records,
            "delivery.recipients": self.delivery_recipients,
            "browser_runs.current": self.browser_status,
            "browser_runs.artifacts": self.browser_status,
            "files.chat_artifacts": self.attachments,
            "files.sheet_intake": self.sheets,
            "files.jobs_status": self.job_status,
            "history.conversations": self.conversations,
            "history.memories": self.memories,
            "history.preferences": self.user_preferences,
            "history.my_skills": self.my_skills,
            "knowledge.fixed_documents": self.fixed_document,
            "knowledge.basic_terms": self.basic_terms,
            "knowledge.assistant_material": self.assistant_material,
            "platform.action_entry": self.action_entry,
        }
        reads.update(erp_chat_handlers(self.desk_erp))
        return {key: self._bounded_read(handler) for key, handler in reads.items()}

    @staticmethod
    def _bounded_read(handler: AdditionalRead) -> AdditionalRead:
        async def read(
            principal: Principal, args: dict[str, Any], context: dict[str, Any]
        ) -> SourceReadView:
            try:
                return await handler(principal, args, context)
            except WorkDispatchError as error:
                code = error.code
                status_code = getattr(error, "status_code", None)
                if status_code == 403 or code in {
                    "permission_denied",
                    "work_object_forbidden",
                    "work_object_action_forbidden",
                    "directory_scope_denied",
                    "directory_membership_missing",
                    "directory_membership_ambiguous",
                    "cross_department_dispatch_denied",
                    "not_department_head",
                    "dispatch_target_membership_ambiguous",
                    "dispatch_target_forbidden",
                }:
                    raise _blocked(code, "当前权限无法完成这一查询。") from None
                if status_code == 404 or code in {"not_found", "work_object_not_found"}:
                    code = "work_object_not_found"
                    message = "在本人可见事项中找不到该条记录。"
                elif code == "work_object_lifecycle_unsupported":
                    message = "仅内部手工交办事项支持读取流转历史和附件。"
                elif code == "organization_directory_stale":
                    message = "现有组织快照已过期，暂时不能按目录计算派发范围。"
                else:
                    message = "当前无法完成此查询。"
                raise SourceReadUnavailable("upstream_error", code=code, summary=message) from None
            except (
                AdminLeaderRosterError,
                BrowserChatError,
                IMDeliveryError,
                ChatAttachmentError,
                FileArtifactError,
                BackgroundJobError,
                OrganizationDirectoryReadError,
            ) as error:
                raise _blocked(error.code, "原系统未提供有权的对象或当前服务不可用。") from None
            except HTTPException as error:
                detail = error.detail
                http_code = detail.get("code") if isinstance(detail, dict) else None
                raise _blocked(
                    http_code if isinstance(http_code, str) else "platform_access_unavailable",
                    "本人服务状态当前不可查询。",
                ) from None
            except (
                ConversationHistoryError,
                UserMemoryStoreError,
                UserPreferencesError,
                UserSkillError,
            ):
                raise SourceReadUnavailable("upstream_error") from None

        return read

    async def _find(
        self, principal: Principal, args: dict[str, Any]
    ) -> WorkObjectView | SourceReadView:
        if args.get("work_object_id") is not None:
            item = await self.work.get_for_principal(args["work_object_id"], principal)
            if item is None:
                raise SourceReadUnavailable(
                    "upstream_error",
                    code="work_object_not_found",
                    summary="在本人可见事项中找不到该条记录。",
                )
            return item
        if not args.get("query"):
            raise _blocked("work_object_reference_required", "请指定事项标题或编号。")
        response = await self.work.list_for_principal(principal, search_term=args["query"])
        if len(response.items) == 1 and not response.limit_exceeded:
            return response.items[0]
        return _listed(
            "本人可见的候选事项",
            [_work_row(item) for item in response.items[:20]],
            total=None if response.limit_exceeded else len(response.items),
            has_more=response.limit_exceeded or len(response.items) > 20,
        )

    async def item_detail(
        self, principal: Principal, args: dict[str, Any], _: dict[str, Any]
    ) -> SourceReadView:
        item = await self._find(principal, args)
        if isinstance(item, SourceReadView):
            return item
        data = _work_row(item)
        if item.state_authority == "internal" and item.source_kind == "manual_dispatch":
            life = await self.work.dispatch.get_lifecycle_for_principal(
                item.work_object_id, principal
            )
            data.update(
                life.model_dump(
                    mode="json",
                    include={
                        "version",
                        "available_commands",
                        "unavailable_reason",
                        "accepted_at",
                    },
                )
            )
        return SourceReadView(
            summary="已读取本人可见的事项详情",
            data=data,
            scope=_SELF,
            actions=[_handoff("打开事项", "work_object", item.work_object_id)],
        )

    async def item_history(
        self, principal: Principal, args: dict[str, Any], _: dict[str, Any]
    ) -> SourceReadView:
        item = await self._find(principal, args)
        if isinstance(item, SourceReadView):
            return item
        ref = item.work_object_id
        view, limit = args.get("view", "events"), args.get("limit", 20)
        if view == "remark":
            value = await self.work.dispatch.get_remark(ref, principal)
            return SourceReadView(
                summary="已读取事项当前备注",
                data=value.model_dump(
                    mode="json", include={"text", "version", "updated_at", "editable"}
                ),
                scope=_SELF,
            )
        if view == "remark_history":
            remarks = await self.work.dispatch.list_remark_history(
                ref,
                principal,
                cursor=args.get("cursor"),
                limit=limit,
            )
            return _listed(
                "事项备注历史",
                [
                    row.model_dump(mode="json", include={"remark_version", "text", "occurred_at"})
                    for row in remarks.items
                ],
                has_more=remarks.next_cursor is not None,
                cursor=remarks.next_cursor,
            )
        events = await self.work.dispatch.list_lifecycle_events_for_principal(
            ref,
            principal,
            after_version=args.get("after_version"),
            limit=limit,
        )
        return _listed(
            "事项流转事件",
            [
                row.model_dump(
                    mode="json",
                    include={
                        "operation",
                        "from_status",
                        "to_status",
                        "occurred_at",
                        "result_version",
                    },
                )
                for row in events.items
            ],
            has_more=events.next_after_version is not None,
            cursor=events.next_after_version,
        )

    async def item_attachments(
        self, principal: Principal, args: dict[str, Any], _: dict[str, Any]
    ) -> SourceReadView:
        item = await self._find(principal, args)
        if isinstance(item, SourceReadView):
            return item
        if self.work.attachments is None:
            raise SourceReadUnavailable("not_configured")
        records = await self.work.attachments.list_for_task(principal, item.work_object_id)
        result = _listed(
            "事项附件",
            [
                row.model_dump(
                    mode="json",
                    include={
                        "attachment_id",
                        "filename",
                        "size_bytes",
                        "media_type",
                        "purpose",
                        "visibility",
                        "created_at",
                        "version",
                    },
                )
                for row in records[:30]
            ],
            total=len(records),
        )
        result.actions = [_handoff("打开事项附件", "work_object", item.work_object_id)]
        return result

    async def series_history(
        self, principal: Principal, args: dict[str, Any], _: dict[str, Any]
    ) -> SourceReadView:
        series = self.work.series
        if series is None:
            raise SourceReadUnavailable("not_configured")
        ref = UUID(args["series_id"])
        limit, cursor = args.get("limit", 20), args.get("cursor")
        if args.get("view") == "occurrences":
            occurrences = await series.occurrences(principal, ref, cursor=cursor, limit=limit)
            return _listed(
                "周期事项发生记录",
                [row.model_dump(mode="json") for row in occurrences.items],
                has_more=occurrences.next_cursor is not None,
                cursor=occurrences.next_cursor,
            )
        history = await series.history(principal, ref, cursor=cursor, limit=limit)
        return _listed(
            "周期事项变更",
            [
                row.model_dump(
                    mode="json",
                    include={
                        "version": True,
                        "operation": True,
                        "occurred_at": True,
                        "snapshot": {"enabled", "next_due_at", "timezone", "weekdays"},
                    },
                )
                for row in history.items
            ],
            has_more=history.next_cursor is not None,
            cursor=history.next_cursor,
        )

    async def dispatch_candidates(
        self,
        principal: Principal,
        args: dict[str, Any],
        _: dict[str, Any],
    ) -> SourceReadView:
        kind: Literal["user", "department"] = (
            "user" if args.get("kind") == "person" else "department"
        )
        page = await self.work.dispatch.list_dispatch_options(
            principal,
            kind=kind,
            query=args.get("query", ""),
            department_id=args.get("department_id"),
            cursor=args.get("cursor"),
            limit=args.get("limit", 20),
        )
        rows = [
            {key: row[key] for key in ("display_name", "department_display_name") if key in row}
            for row in page.items
        ]
        result = _listed(
            "本人可选的交办范围", rows, has_more=page.has_more, cursor=page.next_cursor
        )
        assert result.data is not None
        result.data.update(page.model_dump(exclude={"items", "next_cursor"}))
        result.actions = [_handoff("打开交办表单", "work_dispatch")]
        return result

    async def directory_status(
        self, principal: Principal, _: dict[str, Any], __: dict[str, Any]
    ) -> SourceReadView:
        if principal.org_ctx.tenant_id != "default" or principal.org_ctx.directory_user_id is None:
            raise _blocked("directory_scope_denied", "当前登录无组织目录授权。")
        info = await self.directory.read_status()
        data = info.model_dump(
            mode="json",
            include={
                "snapshot_version",
                "source_fetched_at",
                "last_success_at",
                "last_attempt_status",
                "last_error_code",
            },
        )
        last = info.last_success_at
        state = (
            "missing"
            if last is None
            else (
                "stale"
                if (info.observed_at - last).total_seconds() > self.directory_max_age
                else "fresh"
            )
        )
        data["freshness"] = state
        label = {"missing": "尚无已发布快照", "stale": "已过新鲜度期限", "fresh": "在新鲜度期限内"}[
            state
        ]
        return SourceReadView(
            summary=f"组织目录版本 {info.snapshot_version}，{label}",
            data=data,
            observed_at=info.source_fetched_at.isoformat() if info.source_fetched_at else None,
            scope={"kind": "authorized_directory_metadata"},
            stale=state == "stale",
            error_code="organization_directory_stale" if state == "stale" else None,
        )

    async def leader_roster(
        self, principal: Principal, _: dict[str, Any], context: dict[str, Any]
    ) -> SourceReadView:
        rows = await self.leaders.list_entries(
            AdminRequestContext(
                trace_id=context["trace_id"],
                session_id=context["chat_read_session"],
                ai_user_id=principal.ai_user_id,
                roles=principal.roles,
                org_ctx=principal.org_ctx,
                principal_authenticated=True,
            )
        )
        result = _listed(
            "现有交办领导名册",
            [
                entry.model_dump(
                    mode="json",
                    include={
                        "role",
                        "display_name",
                        "department_display_name",
                        "created_at",
                        "revoked_at",
                    },
                )
                for entry in rows.items[:30]
            ],
            total=len(rows.items),
        )
        result.scope = {
            "kind": "admin",
            "directory_status": (
                "organization_directory_stale"
                if rows.directory_stale
                else rows.directory_unavailable_code
            ),
        }
        if rows.directory_stale:
            result.stale = True
            result.observed_at = (
                rows.directory_last_synced_at.isoformat()
                if rows.directory_last_synced_at is not None
                else None
            )
            result.summary += "（组织目录超过刷新周期，当前沿用本地目录，请核对近期人员变动）"
        return result

    async def self_profile(
        self, principal: Principal, _: dict[str, Any], __: dict[str, Any]
    ) -> SourceReadView:
        profile = await self.profile.get_profile(principal.ai_user_id)
        data = profile.model_dump(
            mode="json",
            include={
                "org_status": True,
                "org": {"unit_name", "department_name"},
                "avatar_available": True,
            },
        )
        data["display_name"] = principal.display_name
        return SourceReadView(summary="已读取本人资料与所属组织状态", data=data, scope=_SELF)

    async def binding_status(
        self, principal: Principal, args: dict[str, Any], _: dict[str, Any]
    ) -> SourceReadView:
        items = []
        target = args.get("target")
        for system in ("oa", "u8"):
            if target is None or target == system:
                row = await self.credentials.get(principal, system)
                items.append(
                    row.model_dump(
                        mode="json",
                        include={
                            "target_system",
                            "bound",
                            "poll_status",
                            "card_session_status",
                            "updated_at",
                        },
                    )
                )
        if target in {None, "zhyw"}:
            zhyw = await self.entries.zhyw_binding(principal)
            items.append(
                {"target_system": "zhyw", "bound": zhyw.bound, "configured": zhyw.configured}
            )
        if target == "browser":
            browser = await self.credentials.browser_binding_status(principal)
            items.append(
                browser.model_dump(mode="json", include={"target_system", "binding_state"})
            )
        return _listed("本人绑定状态", items, total=len(items))

    async def delivery_records(
        self, principal: Principal, args: dict[str, Any], _: dict[str, Any]
    ) -> SourceReadView:
        if self.deliveries is None:
            raise SourceReadUnavailable("not_configured")
        ref = args.get("delivery_id")
        records = (
            [await self.deliveries.get(principal, UUID(ref))]
            if ref
            else await self.deliveries.list(principal)
        )
        rows = [
            row.model_dump(
                mode="json",
                include={
                    "delivery_id": True,
                    "viewer_role": True,
                    "state": True,
                    "created_at": True,
                    "confirmed_at": True,
                    "accepted_at": True,
                    "updated_at": True,
                    "result_code": True,
                    "verifications": {"__all__": {"result", "created_at"}},
                    "file": {
                        "artifact_id",
                        "filename",
                        "size_bytes",
                        "grant_expires_at",
                        "grant_revoked_at",
                    },
                },
            )
            for row in records[: args.get("limit", 20)]
        ]
        result = _listed("本人送核记录", rows, total=len(records))
        reviewed_id = str(records[0].delivery_id) if ref and records else None
        result.actions = [_handoff("打开送核记录", "im_deliveries", reviewed_id)]
        return result

    async def delivery_recipients(
        self, principal: Principal, _: dict[str, Any], __: dict[str, Any]
    ) -> SourceReadView:
        if self.deliveries is None:
            raise SourceReadUnavailable("not_configured")
        recipients = await self.deliveries.recipients(principal)
        return _listed(
            "本人可选的送核接收人",
            [{"display_name": item.display_name} for item in recipients[:30]],
            total=len(recipients),
        )

    async def browser_status(
        self, principal: Principal, args: dict[str, Any], context: dict[str, Any]
    ) -> SourceReadView:
        if self.browser is None:
            raise SourceReadUnavailable("not_configured")
        view = await self.browser.get(
            principal,
            context["chat_read_session"],
            args["task_id"],
            args["run_id"],
        )
        run = view.run
        return SourceReadView(
            summary=f"指定浏览器任务状态 {run.status}",
            data=run.model_dump(
                mode="json",
                include={
                    "run_id": True,
                    "task_id": True,
                    "status": True,
                    "state_revision": True,
                    "result": {"business", "error_code"},
                    "artifacts": True,
                },
            ),
            scope=_SELF,
            actions=[_handoff("打开浏览器运行", "browser_run", run.run_id)],
        )

    async def _attachments(
        self,
        principal: Principal,
        args: dict[str, Any],
        context: dict[str, Any],
        *,
        headers: bool,
    ) -> SourceReadView:
        if self.files is None:
            raise SourceReadUnavailable("not_configured")
        ref = args.get("artifact_id")
        selected = chat_attachment_context.get()
        ids = [UUID(ref)] if ref is not None else [item.artifact_id for item in selected]
        if not ids:
            raise _blocked(
                "chat_attachment_reference_required", "请从本会话选择文件或指定文件引用。"
            )
        results = await self.files.resolve_chat_attachments(
            principal,
            context["chat_read_session"],
            ids,
            with_headers=headers,
            multi_row_headers=False,
        )
        return _listed(
            "当前会话获准附件",
            [
                {
                    "artifact_id": str(item.artifact_id),
                    "filename": item.filename,
                    "sheets": [
                        {
                            "name": sheet.name,
                            "max_row": sheet.max_row,
                            "max_column": sheet.max_column,
                            **(
                                {"header": list(sheet.header)}
                                if headers and sheet.header is not None
                                else {}
                            ),
                        }
                        for sheet in item.sheets
                    ],
                }
                for item in results
            ],
            total=len(results),
        )

    async def attachments(
        self, principal: Principal, args: dict[str, Any], context: dict[str, Any]
    ) -> SourceReadView:
        return await self._attachments(principal, args, context, headers=False)

    async def sheets(
        self, principal: Principal, args: dict[str, Any], context: dict[str, Any]
    ) -> SourceReadView:
        return await self._attachments(principal, args, context, headers=True)

    async def job_status(
        self, principal: Principal, args: dict[str, Any], _: dict[str, Any]
    ) -> SourceReadView:
        ref, limit = args.get("job_id"), args.get("limit", 20)
        records = (
            [await self.jobs.get(principal, UUID(ref))]
            if ref
            else await self.jobs.list(principal, limit)
        )
        rows = []
        actions = []
        for record in records:
            summary = record.result_summary or {}
            if args.get("reports_only") and "report" not in record.kind:
                continue
            item = record.model_dump(
                mode="json",
                include={
                    "job_id",
                    "kind",
                    "status",
                    "result_code",
                    "created_at",
                    "started_at",
                    "finished_at",
                },
            )
            fields = {
                "artifact_id",
                "row_count",
                "verified",
                "reading_status",
                "source_observed_at",
            }
            item["report"] = {key: summary[key] for key in fields & summary.keys()}
            rows.append(item)
            artifact = summary.get("artifact_id")
            if record.status == "succeeded" and isinstance(artifact, str):
                try:
                    resource = str(UUID(artifact))
                except ValueError:
                    continue
                actions.append(_handoff("下载本人报表", "file_download", resource))
        result = _listed("本人后台任务", rows, has_more=None)
        result.actions = actions
        return result

    async def conversations(
        self, principal: Principal, args: dict[str, Any], _: dict[str, Any]
    ) -> SourceReadView:
        request = chat_read_request.get()
        if request and request.policy and request.policy.experiment_isolate_memory:
            if args.get("conversation_id") != request.session_id:
                raise _blocked("experiment_memory_isolated", "实验期间仅可读取当前会话。")
        owner = UserSkillOwner(
            tenant_id=principal.org_ctx.tenant_id, ai_user_id=principal.ai_user_id
        )
        limit = args.get("limit", 20)
        ref = args.get("conversation_id")
        cursor = args.get("cursor")
        if ref:
            try:
                ref = ref if _HISTORY_SESSION.fullmatch(ref) else str(UUID(ref))
            except ValueError:
                raise _blocked(
                    "session_not_found", "该会话引用无效，请从本人历史列表选择。",
                ) from None
            conversation = await self.history.messages(owner, ref)
            if conversation is None:
                raise _blocked("session_not_found", "在本人的保存记录中找不到该会话。")
            scope = sha256(ref.encode()).hexdigest()[:16]
            before_message = _MESSAGE_CURSOR.fullmatch(cursor) if cursor is not None else None
            end = int(before_message[1]) if before_message else len(conversation.messages)
            if cursor is not None and (
                before_message is None
                or before_message[2] != scope
                or end > len(conversation.messages)
            ):
                raise _blocked(
                    "conversation_cursor_invalid", "该消息页位置已失效，请重新打开会话。",
                )
            start = max(0, end - limit)
            rows = [
                {"role": row.role, "text": row.text, "created_at": row.created_at.isoformat()}
                for row in conversation.messages[start:end]
            ]
            return _listed(
                "本人的指定会话历史", rows, total=len(conversation.messages),
                has_more=start > 0, cursor=f"messages-{start}-{scope}" if start > 0 else None,
            )
        try:
            before = None if cursor is None else decode_history_cursor(cursor)
        except ValueError:
            raise _blocked(
                "conversation_cursor_invalid", "会话列表页位置无效，请重新查询。",
            ) from None
        conversations = await self.history.list(owner, before, limit + 1)
        next_cursor = None
        if len(conversations) > limit:
            last = conversations[limit - 1]
            next_cursor = encode_history_cursor(last.summary.updated_at, last.id)
        return _listed(
            "本人的历史会话",
            [
                {
                    "conversation_id": row.summary.session_id,
                    "title": row.summary.title,
                    "updated_at": row.summary.updated_at.isoformat(),
                }
                for row in conversations[:limit]
            ],
            has_more=next_cursor is not None, cursor=next_cursor,
        )

    async def memories(
        self, principal: Principal, args: dict[str, Any], _: dict[str, Any]
    ) -> SourceReadView:
        request = chat_read_request.get()
        if request and request.policy and request.policy.experiment_isolate_memory:
            raise _blocked("experiment_memory_isolated", "实验期间不可读取个人记忆。")
        rows = await self.memory.list_active(
            MemoryOwner(principal.org_ctx.tenant_id, principal.ai_user_id)
        )
        category = args.get("category")
        selected = [
            row for row in rows
            if (category is None or row.category == category)
            and sensitive_kind(row.content) is None
        ]
        return _listed(
            "本人记忆",
            [
                {
                    "category": row.category,
                    "content": row.content,
                    "user_edited": row.user_edited,
                    "updated_at": row.updated_at.isoformat(),
                }
                for row in selected[: args.get("limit", 20)]
            ],
            total=len(selected),
        )

    async def user_preferences(
        self, principal: Principal, _: dict[str, Any], __: dict[str, Any]
    ) -> SourceReadView:
        value = await self.preferences.read(principal)
        return SourceReadView(
            summary="已读取本人工作台偏好",
            data=value.model_dump(mode="json"),
            scope=_SELF,
        )

    async def my_skills(
        self, principal: Principal, _: dict[str, Any], __: dict[str, Any]
    ) -> SourceReadView:
        if self.skills is None:
            raise SourceReadUnavailable("not_configured")
        records = await self.skills.list(
            UserSkillOwner(
                tenant_id=principal.org_ctx.tenant_id,
                ai_user_id=principal.ai_user_id,
            )
        )
        return _listed(
            "本人已保存功能",
            [
                {
                    key: row[key]
                    for key in ("skill_id", "name", "state", "current_version", "exportable")
                }
                for row in records[:30]
            ],
            total=len(records),
        )

    async def basic_terms(
        self, principal: Principal, args: dict[str, Any], __: dict[str, Any]
    ) -> SourceReadView:
        knowledge = self.knowledge
        request = chat_read_request.get()
        if (
            self.knowledge_base is not None
            and request
            and request.policy
            and request.policy.decision_engine == "v2"
        ):
            department = principal.org_ctx.department_id
            snapshot = await self.knowledge_base.get_active_snapshot(
                tenant_id=principal.org_ctx.tenant_id,
                departments=frozenset([department]) if department else frozenset(),
                permissions=frozenset(principal.roles),
            )
            knowledge = as_basic_knowledge(knowledge, snapshot)
        facts = list(knowledge.context_items(args["question"], ()))
        return SourceReadView(
            summary="读取已定义的业务知识" if facts else "当前术语目录没有匹配记录。",
            data={"items": facts},
        )

    async def assistant_material(
        self, principal: Principal, args: dict[str, Any], _: dict[str, Any]
    ) -> SourceReadView:
        request = chat_read_request.get()
        original = request.original_message if request is not None else args.get("question", "")
        match = _MATERIAL_NAME.search(original)
        label = next((value.strip() for value in match.groups() if value), None) if match else None
        stated_ref = args.get("agent_id")
        ref = (
            UUID(stated_ref) if stated_ref and label is None
            and (request is None or stated_ref in original) else None
        )
        question = args.get("question") or (original if label is not None else None)
        return await self.material_answer(principal, ref, question, label)

    async def action_entry(
        self, principal: Principal, args: dict[str, Any], context: dict[str, Any],
    ) -> SourceReadView:
        operation = args["operation"]
        resource = args.get("resource_id")
        destination = operation
        data = {"operation": operation}
        if operation in _WORK_ACTIONS:
            if not resource or await self.work.get_for_principal(resource, principal) is None:
                raise _blocked("work_object_not_found", "请指定本人可见的工作事项。")
            destination = "work_object"
        elif operation in {"confirm_delivery", "verify_delivery"}:
            if self.deliveries is None:
                raise SourceReadUnavailable("not_configured")
            if not resource:
                raise _blocked("im_delivery_not_found", "请指定本人可见的送核记录。")
            try:
                receipt = await self.deliveries.get(principal, UUID(resource))
            except ValueError:
                raise _blocked("im_delivery_not_found", "送核记录引用无效。") from None
            role = "initiator" if operation == "confirm_delivery" else "recipient"
            if receipt.viewer_role != role:
                raise _blocked("im_delivery_role_denied", "当前送核记录没有此操作权限。")
            resource = str(receipt.delivery_id)
            data["viewer_role"] = receipt.viewer_role
            destination = "im_deliveries"
        elif operation == "prepare_delivery":
            if self.deliveries is None:
                raise SourceReadUnavailable("not_configured")
            destination = "im_deliveries"
            resource = None
        elif operation in {"create_memo", "edit_memo", "complete_memo", "remove_memo"}:
            if operation == "create_memo":
                resource = None
            else:
                selected = context.get("chat_read_memo")
                if isinstance(selected, DeskMemoItem):
                    if resource is not None and resource != str(selected.id):
                        raise _blocked("desk_memo_not_found", "请使用此次选中的本人备忘。")
                    resource = str(selected.id)
                memo = next((
                    row for row in await self.memos.list_memos(principal) if str(row.id) == resource
                ), None)
                if memo is None:
                    raise _blocked("desk_memo_not_found", "请指定本人的备忘录。")
                resource = str(memo.id)
            destination = "desk_memos"
        elif operation == "assign_work":
            await self.work.dispatch.list_dispatch_options(principal, kind="user", limit=1)
            destination = "work_dispatch"
        elif operation == "send_message":
            # The original inbox chooses the recipient and validates sending.
            resource = None
        return SourceReadView(
            summary="请从对应页面办理，沿用该页面的权限、参数和确认规则。",
            data=data,
            actions=[_handoff("打开办理入口", destination, resource)],
        )
