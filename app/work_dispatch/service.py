"""Internal work dispatch orchestration over organization and persistence ports."""

from __future__ import annotations

import base64
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from app.organization_directory_access import (
    DEFAULT_MAX_AGE_S,
    DirectoryAccessError,
    FreshDirectoryView,
    read_fresh_directory_view,
)
from app.ports.auth import Principal
from app.ports.dispatch_leader_roster import LeaderRosterError, LeaderRosterReadPort
from app.ports.organization_directory import (
    OrganizationDepartment,
    OrganizationDirectoryPort,
    OrganizationUserMembership,
)
from app.ports.trace import TraceEvent, TracePort
from app.ports.work_object import (
    DispatchKind,
    DispatchReceipt,
    InternalWorkObjectRecord,
    ReminderChoice,
    WorkObjectStorePort,
)
from app.ports.work_object_dispatch import (
    DepartmentEligibility,
    DispatchOptionsView,
    DispatchRequest,
    DispatchResult,
    DispatchSubject,
    HandlingRelationRecord,
    PreparedDispatch,
    WorkDispatchError,
    dispatch_public_item,
    fingerprint,
    target_key,
)
from app.ports.work_object_lifecycle import (
    AssignCommand,
    LifecycleCommand,
    LifecycleEventsView,
    LifecycleMutationResult,
    LifecycleView,
    ReassignCommand,
    RemarkHistoryPage,
    RemarkMutationResult,
    RemarkView,
)
from app.ports.work_object_scope import (
    AuthorizedWorkObjectScope,
    is_department_head,
    is_leader,
    may_dispatch_to,
)
from app.ports.work_object_search import SEARCH_WHITESPACE, normalize_search_value
from app.work_dispatch.notice_parser import ExtractedNotice, WorkDispatchNoticeParser
from app.work_dispatch.notice_time import BEIJING, resolve_notice_due

_LOGGER = logging.getLogger(__name__)
_MIN_HEADLESS_DEPARTMENT_MEMBERS = 2
_ALL_DEPARTMENTS = frozenset({
    "各部门", "全部部门", "所有部门", "各单位", "全部单位", "全监各部门", "各内设机构",
    "各科室及监区", "各监区及科室", "各科室、监区", "各监区、科室",
})
_ISSUE_MESSAGES = {
    "ambiguous": "目录中有多个匹配对象，请人工选择。",
    "unmatched": "授权目录中未找到匹配对象，请人工核对。",
    "unauthorized": "当前账号无权交办给该对象。",
    "unselectable": "匹配对象当前不可选，请人工核对目录。",
}


def _department_eligibility_from_members(
    members: list[OrganizationUserMembership], fresh: FreshDirectoryView
) -> DepartmentEligibility:
    raw_heads = [member for member in members if is_department_head(member)]
    if raw_heads:
        if all(len(fresh.memberships[head.user_id]) == 1 for head in raw_heads):
            return "headed"
        return "head_ambiguous"
    single_members = [member for member in members if len(fresh.memberships[member.user_id]) == 1]
    if len(single_members) >= _MIN_HEADLESS_DEPARTMENT_MEMBERS:
        return "member_pool"
    return "head_missing"


def _department_eligibility_map(fresh: FreshDirectoryView) -> dict[str, DepartmentEligibility]:
    by_department: dict[str, list[OrganizationUserMembership]] = {}
    for member in fresh.view.memberships:
        by_department.setdefault(member.department_id, []).append(member)
    return {
        department_id: _department_eligibility_from_members(
            by_department.get(department_id, []), fresh
        )
        for department_id in fresh.departments
    }


def _department_dispatch_eligibility(
    department_id: str, fresh: FreshDirectoryView
) -> DepartmentEligibility:
    members = [
        member for member in fresh.view.memberships if member.department_id == department_id
    ]
    return _department_eligibility_from_members(members, fresh)


class WorkDispatchService:
    def __init__(
        self,
        *,
        store: WorkObjectStorePort,
        organization_directory: OrganizationDirectoryPort | None = None,
        leader_roster: LeaderRosterReadPort | None = None,
        trace_port: TracePort | None = None,
        clock: Callable[[], datetime] | None = None,
        id_factory: Callable[[], str] | None = None,
        directory_max_age_s: int = DEFAULT_MAX_AGE_S,
        monotonic: Callable[[], float] = time.monotonic,
        notice_parser: WorkDispatchNoticeParser | None = None,
    ) -> None:
        self._store = store
        self._organization_directory = organization_directory
        self._leader_roster = leader_roster
        self._trace_port = trace_port
        self._clock = clock or (lambda: datetime.now(UTC))
        self._id_factory = id_factory or (lambda: uuid4().hex)
        self._directory_max_age_s = directory_max_age_s
        self._monotonic = monotonic
        self._notice_parser = notice_parser

    @staticmethod
    def subject(principal: Principal) -> DispatchSubject:
        return DispatchSubject(
            principal.org_ctx.tenant_id, principal.ai_user_id, principal.org_ctx.directory_user_id
        )

    async def _fresh(self, subject: DispatchSubject) -> FreshDirectoryView:
        if self._organization_directory is None or subject.tenant_id != "default":
            raise WorkDispatchError("organization_directory_unavailable")
        try:
            return await read_fresh_directory_view(
                self._organization_directory,
                max_age_s=self._directory_max_age_s,
                monotonic=self._monotonic,
                allow_stale=True,
            )
        except DirectoryAccessError as exc:
            raise WorkDispatchError(exc.code) from None

    async def _leaders(self, subject: DispatchSubject) -> frozenset[str]:
        # Only leader-dependent paths read the roster; its failure never means "no leaders".
        if self._leader_roster is None:
            raise WorkDispatchError("leader_roster_unavailable")
        try:
            return await self._leader_roster.active_leader_directory_user_ids(subject.tenant_id)
        except LeaderRosterError as exc:
            _LOGGER.warning("work_dispatch stage=leader_roster code=%s", exc.code)
            raise WorkDispatchError("leader_roster_unavailable") from None

    @staticmethod
    def _recheck(fresh: FreshDirectoryView) -> bool:
        try:
            return fresh.recheck()
        except DirectoryAccessError as exc:
            raise WorkDispatchError(exc.code) from None

    @staticmethod
    def _member(subject: DispatchSubject, fresh: FreshDirectoryView) -> OrganizationUserMembership:
        members = fresh.memberships.get(subject.directory_user_id or "", [])
        if len(members) > 1:
            raise WorkDispatchError("directory_membership_ambiguous")
        if not members or members[0].department_id not in fresh.departments:
            raise WorkDispatchError("directory_membership_missing")
        return members[0]

    @staticmethod
    def _scope(
        subject: DispatchSubject, fresh: FreshDirectoryView | None = None
    ) -> AuthorizedWorkObjectScope:
        member = None
        responsible_department_ids: frozenset[str] = frozenset()
        claimable_department_ids: frozenset[str] = frozenset()
        if fresh is not None:
            members = fresh.memberships.get(subject.directory_user_id or "", [])
            if len(members) == 1 and members[0].department_id in fresh.departments:
                member = members[0]
                eligibility = _department_dispatch_eligibility(member.department_id, fresh)
                if eligibility == "headed" and is_department_head(member):
                    responsible_department_ids = frozenset({member.department_id})
                elif eligibility == "member_pool":
                    claimable_department_ids = frozenset({member.department_id})
        return AuthorizedWorkObjectScope(
            principal_tenant_id=subject.tenant_id,
            principal_ai_user_id=subject.ai_user_id,
            principal_directory_user_id=subject.directory_user_id,
            principal_department_id=None if member is None else member.department_id,
            responsible_department_ids=responsible_department_ids,
            directory_snapshot_version=None if fresh is None else fresh.view.snapshot_version,
            valid_until=None,
            claimable_department_ids=claimable_department_ids,
        )

    async def _read_scope(
        self, subject: DispatchSubject
    ) -> tuple[AuthorizedWorkObjectScope, str | None, FreshDirectoryView | None]:
        if self._organization_directory is None or subject.tenant_id != "default":
            return self._scope(subject), None, None
        try:
            fresh = await self._fresh(subject)
        except WorkDispatchError as exc:
            if exc.code in {"organization_directory_missing", "organization_directory_stale"}:
                return self._scope(subject), exc.code, None
            raise
        scope = self._scope(subject, fresh)
        try:
            self._member(subject, fresh)
        except WorkDispatchError as exc:
            if exc.code in {"directory_membership_missing", "directory_membership_ambiguous"}:
                return scope, exc.code, fresh
            raise
        return scope, None, fresh

    async def build_scope_for_subject(self, subject: DispatchSubject) -> AuthorizedWorkObjectScope:
        scope, _, _ = await self._read_scope(subject)
        return scope

    async def build_scope(self, principal: Principal) -> AuthorizedWorkObjectScope:
        # No directory adapter means no head privilege; authenticated direct identity survives.
        if self._organization_directory is None:
            return self._scope(self.subject(principal))
        return await self.build_scope_for_subject(self.subject(principal))

    @staticmethod
    def _validate_targets(
        subject: DispatchSubject,
        request: DispatchRequest,
        fresh: FreshDirectoryView,
        leaders: frozenset[str],
    ) -> None:
        actor = WorkDispatchService._member(subject, fresh)
        # Check the whole batch's authority before resolving any target's existence.
        for target in request.targets:
            if not may_dispatch_to(
                actor,
                leader_directory_user_ids=leaders,
                target_kind=target.kind,
                target_department_id=target.department_id,
                target_directory_user_id=target.directory_user_id
                if target.kind == "user"
                else None,
            ):
                raise WorkDispatchError(
                    "cross_department_dispatch_denied"
                    if is_department_head(actor) or is_leader(actor, leaders)
                    else "not_department_head"
                )
        for target in request.targets:
            if target.department_id not in fresh.departments:
                raise WorkDispatchError("dispatch_target_department_missing")
            if target.kind == "user":
                members = fresh.memberships.get(target.directory_user_id, [])
                if len(members) > 1:
                    raise WorkDispatchError("dispatch_target_membership_ambiguous")
                if not members or members[0].department_id != target.department_id:
                    raise WorkDispatchError("dispatch_target_membership_missing")
            else:
                eligibility = _department_dispatch_eligibility(target.department_id, fresh)
                if eligibility == "head_missing":
                    raise WorkDispatchError("dispatch_department_head_missing")
                if eligibility == "head_ambiguous":
                    raise WorkDispatchError("dispatch_department_head_ambiguous")

    async def prepare_dispatch(
        self,
        subject: DispatchSubject,
        *,
        request: DispatchRequest,
        idempotency_key: UUID,
        scheduled_at: datetime | None = None,
    ) -> PreparedDispatch:
        fresh = await self._fresh(subject)
        self._validate_targets(subject, request, fresh, await self._leaders(subject))
        scope = self._scope(subject, fresh)
        now = self._clock()
        groups = (
            [[t] for t in request.targets]
            if request.dispatch_mode == "independent"
            else [request.targets]
        )
        records: list[InternalWorkObjectRecord] = []
        relations: list[HandlingRelationRecord] = []
        items = []
        for targets in groups:
            lead = targets[0] if request.dispatch_mode == "independent" else request.lead_target
            assert lead is not None
            work_id = self._id_factory()
            record = InternalWorkObjectRecord(
                work_object_id=work_id,
                state_authority="internal",
                source_system="eternalai",
                source_kind="manual_dispatch",
                source_ref=None,
                source_title=None,
                source_status=None,
                source_received_at=None,
                source_created_at=None,
                source_workflow_type_id=None,
                source_fetched_at=None,
                assignee_ai_user_id=None,
                assignee_display_name=fresh.departments[lead.department_id].display_name
                if lead.kind == "department"
                else None,
                tenant_id=subject.tenant_id,
                owner_department_id=lead.department_id,
                initiator_ai_user_id=subject.ai_user_id,
                target_kind=lead.kind,
                assignee_directory_user_id=lead.directory_user_id if lead.kind == "user" else None,
                title=request.title,
                kind=request.kind,
                requirement=request.requirement,
                receipt_requirement=request.receipt_requirement,
                due_at=request.due_at,
                reminder_choices=request.reminder_choices,
                status="assigned" if lead.kind == "user" else "department_pending",
                version=1,
                dispatch_model_version=2,
                dispatch_mode=request.dispatch_mode,
                completion_mode=request.completion_mode,
                handling_mark=None,
                handling_marked_by_ai_user_id=None,
                handling_marked_at=None,
                task_record_id=None,
                created_at=now,
                updated_at=now,
            )
            records.append(record)
            for target in targets:
                relations.append(
                    HandlingRelationRecord(
                        relation_id=uuid4(),
                        tenant_id=subject.tenant_id,
                        work_object_id=work_id,
                        target_kind=target.kind,
                        target_department_id=target.department_id,
                        target_directory_user_id=target.directory_user_id
                        if target.kind == "user"
                        else None,
                        role="single"
                        if request.dispatch_mode == "independent"
                        else ("lead" if target_key(target) == target_key(lead) else "collaborator"),
                        assignee_directory_user_id=target.directory_user_id
                        if target.kind == "user"
                        else None,
                        status="assigned" if target.kind == "user" else "department_pending",
                        created_at=now,
                        updated_at=now,
                    )
                )
            items.append(dispatch_public_item(record.model_dump(mode="json")))
        self._recheck(fresh)
        fp = fingerprint(request.model_dump(mode="json"))
        receipt = DispatchReceipt(
            tenant_id=subject.tenant_id,
            initiator_ai_user_id=subject.ai_user_id,
            idempotency_key=idempotency_key,
            request_fingerprint=fp,
            result={"items": items, "created_count": len(items), "replayed": False},
            authorization_summary={"department_id": scope.principal_department_id},
            created_at=now,
        )
        return PreparedDispatch(
            subject,
            scope,
            request,
            fp,
            tuple(records),
            tuple(relations),
            receipt,
            tuple(request.attachment_ids),
            fresh.view.snapshot_version,
            scope.valid_until,
            scheduled_at,
        )

    async def _audit(
        self, subject: DispatchSubject, operation: str, *, reason: str | None = None
    ) -> None:
        if self._trace_port is None:
            raise WorkDispatchError("work_object_audit_unavailable")
        correlation_id = self._id_factory()
        try:
            await self._trace_port.record_event(
                TraceEvent(
                    trace_id=correlation_id,
                    task_id="dispatch:" + correlation_id,
                    session_id="dispatch:" + correlation_id,
                    tenant_id=subject.tenant_id,
                    ai_user_id=subject.ai_user_id,
                    event_type="user_action",
                    status="ok" if reason is None else "blocked",
                    error_code=None,
                    capability_id=None,
                    attributes={
                        "operation": operation,
                        "stage": "authorized" if reason is None else "denied",
                        **({"reason_code": reason} if reason is not None else {}),
                    },
                )
            )
        except Exception:
            _LOGGER.warning("work_dispatch stage=audit code=work_object_audit_unavailable")
            raise WorkDispatchError("work_object_audit_unavailable") from None

    async def _replay_receipt(
        self, principal: Principal, receipt: DispatchReceipt
    ) -> DispatchResult:
        scope = await self.build_scope(principal)
        try:
            return await self._store.replay_dispatch_receipt(receipt, scope)
        except WorkDispatchError as exc:
            if exc.code not in {"organization_directory_missing", "organization_directory_stale"}:
                raise
        return await self._store.replay_dispatch_receipt(
            receipt, self._scope(self.subject(principal))
        )

    async def dispatch_for_principal(
        self, principal: Principal, *, request: DispatchRequest, idempotency_key: UUID
    ) -> DispatchResult:
        started = self._monotonic()
        subject = self.subject(principal)
        try:
            receipt = await self._store.get_dispatch_receipt(
                tenant_id=subject.tenant_id,
                initiator_ai_user_id=subject.ai_user_id,
                idempotency_key=idempotency_key,
            )
            if receipt is not None:
                if receipt.request_fingerprint != fingerprint(request.model_dump(mode="json")):
                    raise WorkDispatchError("idempotency_key_reused")
                result = await self._replay_receipt(principal, receipt)
            else:
                prepared = await self.prepare_dispatch(
                    subject, request=request, idempotency_key=idempotency_key
                )
                await self._audit(prepared.subject, "dispatch")
                result = await self._store.create_prepared_dispatch(prepared)
        except WorkDispatchError as exc:
            if exc.code == "work_object_audit_unavailable":
                winner = await self._store.get_dispatch_receipt(
                    tenant_id=subject.tenant_id,
                    initiator_ai_user_id=subject.ai_user_id,
                    idempotency_key=idempotency_key,
                )
                if winner is None:
                    raise
                if winner.request_fingerprint != fingerprint(request.model_dump(mode="json")):
                    raise WorkDispatchError("idempotency_key_reused") from None
                result = await self._replay_receipt(principal, winner)
            else:
                if exc.code in {
                    "directory_membership_missing",
                    "directory_membership_ambiguous",
                    "not_department_head",
                    "cross_department_dispatch_denied",
                    "dispatch_target_membership_ambiguous",
                }:
                    await self._audit(subject, "dispatch", reason=exc.code)
                _LOGGER.warning(
                    "work_dispatch stage=dispatch code=%s elapsed_ms=%d",
                    exc.code,
                    int((self._monotonic() - started) * 1000),
                )
                raise
        _LOGGER.info(
            "work_dispatch stage=%s count=%d replayed=%s elapsed_ms=%d",
            "replayed" if result.replayed else "committed",
            result.created_count,
            result.replayed,
            int((self._monotonic() - started) * 1000),
        )
        return result

    async def parse_notice_for_principal(self, principal: Principal, text: str) -> dict[str, Any]:
        started = self._monotonic()
        text = text.strip(SEARCH_WHITESPACE)
        try:
            if not text:
                raise WorkDispatchError("dispatch_parse_request_invalid")
            if self._notice_parser is None:
                raise WorkDispatchError("dispatch_parse_unavailable")
            subject = self.subject(principal)
            if subject.tenant_id != "default":
                raise WorkDispatchError("directory_scope_denied")
            fresh = await self._fresh(subject)
            actor = self._member(subject, fresh)
            leaders = await self._leaders(subject)
            can_delegate = is_department_head(actor) or is_leader(actor, leaders)

            now_beijing = self._clock().astimezone(BEIJING)
            extracted = await self._notice_parser.extract(text, now_beijing)
            due = resolve_notice_due(text, extracted.due_expression, now_beijing)
            targets, warnings = _match_notice_targets(text, extracted, fresh, actor, leaders)
            directory_stale = self._recheck(fresh)
        except WorkDispatchError as exc:
            _LOGGER.warning(
                "work_dispatch stage=parse_notice code=%s text_len=%d elapsed_ms=%d",
                exc.code, len(text), int((self._monotonic() - started) * 1000),
            )
            raise

        draft = {
            "title": _draft_text(extracted.title, 200),
            "kind": None if extracted.kind == "unknown" else extracted.kind,
            "requirement": _draft_text(extracted.requirement, 10000),
            "receipt_requirement": _draft_text(extracted.receipt_requirement, 2000),
        }
        unrecognized = [field for field, value in draft.items() if value is None]
        if due.due_at is None:
            unrecognized.append("due_at")
        if not targets["matched"]:
            unrecognized.append("targets")
        _LOGGER.info(
            "work_dispatch stage=parse_notice status=%s due_status=%s scope=%s matched=%d "
            "issues=%d text_len=%d snapshot_version=%d elapsed_ms=%d",
            "ok", due.status, targets["scope"], len(targets["matched"]), len(targets["issues"]),
            len(text), fresh.view.snapshot_version, int((self._monotonic() - started) * 1000),
        )
        return {
            "reference_time_beijing": now_beijing.isoformat(timespec="seconds"),
            "draft": draft,
            "due": asdict(due),
            "targets": targets,
            "unrecognized_fields": unrecognized,
            "warnings": warnings,
            "snapshot_version": fresh.view.snapshot_version,
            "can_dispatch_departments": can_delegate,
            "can_dispatch_others": can_delegate,
            "can_self_dispatch": True,
            "directory_stale": directory_stale,
            "directory_last_synced_at": fresh.view.last_success_at,
        }

    async def list_dispatch_options(
        self,
        principal: Principal,
        *,
        kind: Literal["user", "department"],
        query: str = "",
        cursor: str | None = None,
        department_id: str | None = None,
        limit: int = 50,
    ) -> DispatchOptionsView:
        subject = self.subject(principal)
        if subject.tenant_id != "default":
            raise WorkDispatchError("directory_scope_denied")
        fresh = await self._fresh(subject)
        actor = self._member(subject, fresh)
        if kind not in {"user", "department"} or not 1 <= limit <= 100:
            raise WorkDispatchError("dispatch_options_request_invalid")
        leaders = await self._leaders(subject)
        leader = is_leader(actor, leaders)
        if kind == "department" and not (is_department_head(actor) or leader):
            raise WorkDispatchError("not_department_head")
        if kind == "user" and department_id is not None:
            if department_id != actor.department_id and not leader:
                raise WorkDispatchError(
                    "cross_department_dispatch_denied"
                    if is_department_head(actor)
                    else "not_department_head"
                )
            if department_id not in fresh.departments:
                raise WorkDispatchError("dispatch_target_department_missing")
        needle = query.strip().casefold()
        options = []
        unselectable: set[str] = set()
        if kind == "user":
            for member in fresh.view.memberships:
                if department_id and member.department_id != department_id:
                    continue
                if not may_dispatch_to(
                    actor,
                    leader_directory_user_ids=leaders,
                    target_kind="user",
                    target_department_id=member.department_id,
                    target_directory_user_id=member.user_id,
                ):
                    continue
                display_name = member.display_name or member.user_id
                dept = fresh.departments.get(member.department_id)
                if (
                    needle
                    and needle not in display_name.casefold()
                    and (dept is None or needle not in dept.display_name.casefold())
                ):
                    continue
                if len(fresh.memberships[member.user_id]) != 1 or dept is None:
                    unselectable.add(member.user_id)
                    continue
                options.append(
                    {
                        "kind": "user",
                        "directory_user_id": member.user_id,
                        "department_id": member.department_id,
                        "display_name": display_name,
                        "department_display_name": dept.display_name,
                    }
                )
        else:
            eligibility = _department_eligibility_map(fresh)
            for department in fresh.view.departments:
                if not may_dispatch_to(
                    actor,
                    leader_directory_user_ids=leaders,
                    target_kind="department",
                    target_department_id=department.department_id,
                ):
                    continue
                if needle and needle not in department.display_name.casefold():
                    continue
                if eligibility[department.department_id] not in {"headed", "member_pool"}:
                    unselectable.add(department.department_id)
                    continue
                options.append(
                    {
                        "kind": "department",
                        "department_id": department.department_id,
                        "department_display_name": department.display_name,
                    }
                )
        options.sort(key=lambda o: (o["department_id"], o.get("directory_user_id", "")))
        offset = 0
        if cursor:
            try:
                raw = base64.urlsafe_b64decode(cursor.encode()).decode()
                version, offset_text, cursor_kind = raw.split(":")
                offset = int(offset_text)
                if cursor_kind != kind or offset < 0:
                    raise ValueError
                if int(version) != fresh.view.snapshot_version:
                    raise WorkDispatchError("organization_directory_snapshot_changed")
            except (ValueError, UnicodeError):
                raise WorkDispatchError("dispatch_options_request_invalid") from None
        page = options[offset : offset + limit]
        next_cursor = (
            None
            if offset + limit >= len(options)
            else base64.urlsafe_b64encode(
                f"{fresh.view.snapshot_version}:{offset + limit}:{kind}".encode()
            ).decode()
        )
        is_stale = self._recheck(fresh)
        return DispatchOptionsView(
            kind=kind,
            items=page,
            next_cursor=next_cursor,
            has_more=next_cursor is not None,
            unselectable_count=len(unselectable),
            snapshot_version=fresh.view.snapshot_version,
            can_dispatch_departments=is_department_head(actor) or leader,
            can_dispatch_others=is_department_head(actor) or leader,
            directory_stale=is_stale,
            directory_last_synced_at=fresh.view.last_success_at,
        )

    async def get_lifecycle_for_principal(
        self,
        work_object_id: str,
        principal: Principal,
        *,
        on_directory_state: Callable[[bool, datetime | None], None] | None = None,
    ) -> LifecycleView:
        subject = self.subject(principal)
        scope, reason, fresh = await self._read_scope(subject)
        try:
            view = await self._store.get_dispatch_lifecycle(work_object_id, scope)
        except WorkDispatchError as exc:
            if exc.code not in {"organization_directory_missing", "organization_directory_stale"}:
                raise
            _LOGGER.info(
                "work_dispatch stage=read_scope_expired resource=lifecycle code=%s", exc.code
            )
            reason = exc.code
            view = await self._store.get_dispatch_lifecycle(
                work_object_id, self._scope(subject)
            )
        if reason is not None and not view.frozen:
            view = view.model_copy(
                update={
                    "available_commands": [],
                    "unavailable_reason": reason,
                    "relations": [
                        relation.model_copy(update={"available_commands": []})
                        for relation in view.relations
                    ],
                }
            )
        if on_directory_state is not None:
            if fresh is not None and self._recheck(fresh):
                on_directory_state(True, fresh.view.last_success_at)
            else:
                on_directory_state(False, None)
        return view

    async def command_lifecycle_for_principal(
        self,
        work_object_id: str,
        principal: Principal,
        *,
        command: LifecycleCommand,
        if_match: str,
        idempotency_key: UUID,
    ) -> LifecycleMutationResult:
        subject = self.subject(principal)
        fresh = await self._fresh(subject)
        member = self._member(subject, fresh)
        scope = self._scope(subject, fresh)
        record = await self._store.get_for_scope(work_object_id, scope)
        if record is None:
            raise WorkDispatchError("work_object_not_found")
        if (
            not isinstance(record, InternalWorkObjectRecord)
            or record.source_kind != "manual_dispatch"
        ):
            raise WorkDispatchError("work_object_lifecycle_unsupported")
        legacy_conversion_relation = None
        if record.dispatch_model_version is None and record.status not in {
            "completed",
            "withdrawn",
        }:
            legacy_conversion_relation = self._prepare_legacy_relation(record, scope, fresh)
        replacement = None
        replacement_department_name = None
        if isinstance(command, AssignCommand):
            memberships = fresh.memberships.get(command.directory_user_id, [])
            if len(memberships) > 1:
                raise WorkDispatchError("dispatch_target_membership_ambiguous")
            if not memberships or memberships[0].department_id != member.department_id:
                raise WorkDispatchError("work_object_action_forbidden")
        if isinstance(command, ReassignCommand):
            if (record.dispatch_mode or "independent") == "independent" and len(
                command.targets
            ) != 1:
                raise WorkDispatchError("work_object_lifecycle_request_invalid")
            request = DispatchRequest(
                kind=cast(DispatchKind, record.kind),
                title=cast(str, record.title),
                requirement=cast(str, record.requirement),
                receipt_requirement=cast(str, record.receipt_requirement),
                due_at=record.due_at,
                reminder_choices=cast(list[ReminderChoice], record.reminder_choices),
                targets=command.targets,
                dispatch_mode=record.dispatch_mode or "independent",
                completion_mode=record.completion_mode or "submit_completes",
                lead_target=command.lead_target,
            )
            prepared = await self.prepare_dispatch(
                subject, request=request, idempotency_key=idempotency_key
            )
            replacement_department_name = prepared.records[0].assignee_display_name
            replacement = tuple(
                r.model_copy(update={"work_object_id": work_object_id}) for r in prepared.relations
            )
        existing_event = await self._store.get_lifecycle_event_for_scope(
            work_object_id,
            scope,
            actor_ai_user_id=subject.ai_user_id,
            idempotency_key=idempotency_key,
        )
        if existing_event is None:
            await self._audit(subject, command.operation)
        self._recheck(fresh)
        result = await self._store.command_dispatch_lifecycle(
            work_object_id,
            scope,
            command=command,
            expected_etag=if_match,
            idempotency_key=idempotency_key,
            request_fingerprint=fingerprint(command.model_dump(mode="json")),
            event_id=uuid4(),
            now=self._clock(),
            replacement_relations=replacement,
            replacement_department_name=replacement_department_name,
            legacy_conversion_relation=legacy_conversion_relation,
            department_eligibility=(
                _department_eligibility_map(fresh) if command.operation == "submit" else None
            ),
        )
        _LOGGER.info(
            "work_dispatch stage=lifecycle operation=%s task_id=%s replayed=%s",
            command.operation,
            work_object_id,
            result.replayed,
        )
        return result

    @staticmethod
    def _prepare_legacy_relation(
        record: InternalWorkObjectRecord,
        scope: AuthorizedWorkObjectScope,
        fresh: FreshDirectoryView,
    ) -> HandlingRelationRecord:
        department = record.owner_department_id
        if department not in fresh.departments:
            raise WorkDispatchError("work_object_legacy_conversion_blocked")
        assignee = record.assignee_directory_user_id
        if record.target_kind == "user":
            # Legacy user accept already bound accepted AI to this explicit directory target.
            # Preserve that historical pair even when the initiator performs this mutation.
            members = fresh.memberships.get(assignee or "", [])
            if len(members) != 1 or members[0].department_id != department:
                raise WorkDispatchError("work_object_legacy_conversion_blocked")
        else:
            if _department_dispatch_eligibility(department, fresh) not in {"headed", "member_pool"}:
                raise WorkDispatchError("work_object_legacy_conversion_blocked")
            assignee = None
            if record.accepted_by_ai_user_id is not None:
                if (
                    record.accepted_by_ai_user_id != scope.principal_ai_user_id
                    or scope.principal_department_id != department
                ):
                    raise WorkDispatchError("work_object_legacy_conversion_blocked")
                assignee = scope.principal_directory_user_id
        return HandlingRelationRecord(
            relation_id=uuid5(
                NAMESPACE_URL,
                "eternalai:legacy:" + str(record.tenant_id) + ":" + record.work_object_id,
            ),
            tenant_id=scope.principal_tenant_id,
            work_object_id=record.work_object_id,
            target_kind=cast(Literal["user", "department"], record.target_kind),
            target_department_id=department,
            target_directory_user_id=record.assignee_directory_user_id
            if record.target_kind == "user"
            else None,
            role="single",
            assignee_directory_user_id=assignee,
            assignee_ai_user_id=record.accepted_by_ai_user_id,
            status="in_progress"
            if record.accepted_at
            else "assigned"
            if assignee
            else "department_pending",
            accepted_at=record.accepted_at,
            accepted_by_ai_user_id=record.accepted_by_ai_user_id,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    async def list_lifecycle_events_for_principal(
        self,
        work_object_id: str,
        principal: Principal,
        *,
        after_version: int | None = None,
        limit: int = 50,
    ) -> LifecycleEventsView:
        scope = await self.build_scope(principal)
        try:
            return await self._store.get_dispatch_events(
                work_object_id, scope, after_version=after_version or 0, limit=limit
            )
        except WorkDispatchError as exc:
            if exc.code not in {"organization_directory_missing", "organization_directory_stale"}:
                raise
            _LOGGER.info("work_dispatch stage=read_scope_expired resource=events code=%s", exc.code)
        return await self._store.get_dispatch_events(
            work_object_id,
            self._scope(self.subject(principal)),
            after_version=after_version or 0,
            limit=limit,
        )

    async def get_remark(self, work_object_id: str, principal: Principal) -> RemarkView:
        scope = await self.build_scope(principal)
        try:
            return await self._store.get_remark(work_object_id, scope)
        except WorkDispatchError as exc:
            if exc.code not in {"organization_directory_missing", "organization_directory_stale"}:
                raise
            _LOGGER.info("work_dispatch stage=read_scope_expired resource=remark code=%s", exc.code)
        return await self._store.get_remark(work_object_id, self._scope(self.subject(principal)))

    async def edit_remark(
        self,
        work_object_id: str,
        principal: Principal,
        *,
        text: str,
        if_match: str,
        idempotency_key: UUID,
    ) -> RemarkMutationResult:
        if len(text) > 2000:
            raise WorkDispatchError("work_object_lifecycle_request_invalid")
        return await self._store.edit_remark(
            work_object_id,
            await self.build_scope(principal),
            text=text,
            expected_etag=if_match,
            idempotency_key=idempotency_key,
            request_fingerprint=fingerprint({"text": text}),
            now=self._clock(),
        )

    async def list_remark_history(
        self,
        work_object_id: str,
        principal: Principal,
        *,
        cursor: str | None = None,
        limit: int = 50,
    ) -> RemarkHistoryPage:
        try:
            before = None if cursor is None else int(base64.urlsafe_b64decode(cursor).decode())
        except (ValueError, UnicodeError):
            raise WorkDispatchError("work_object_lifecycle_request_invalid") from None
        scope = await self.build_scope(principal)
        try:
            return await self._store.list_remark_history(
                work_object_id, scope, before_version=before, limit=limit
            )
        except WorkDispatchError as exc:
            if exc.code not in {"organization_directory_missing", "organization_directory_stale"}:
                raise
            _LOGGER.info(
                "work_dispatch stage=read_scope_expired resource=remark_history code=%s", exc.code
            )
        return await self._store.list_remark_history(
            work_object_id, self._scope(self.subject(principal)), before_version=before, limit=limit
        )


def _draft_text(value: str | None, limit: int) -> str | None:
    cleaned = (value or "").strip(SEARCH_WHITESPACE)[:limit].rstrip(SEARCH_WHITESPACE)
    if not cleaned or cleaned.casefold() == "null":
        return None
    return cleaned


def _unique_mentions(values: Iterable[str]) -> dict[str, str]:
    mentions: dict[str, str] = {}
    for value in values:
        if normalized := normalize_search_value(value):
            mentions.setdefault(normalized, value.strip(SEARCH_WHITESPACE))
    return mentions


def _department_option(department: OrganizationDepartment) -> dict[str, str]:
    return {
        "kind": "department",
        "department_id": department.department_id,
        "department_display_name": department.display_name,
    }


def _match_department(
    mention: str,
    departments: dict[str, OrganizationDepartment],
    selectable: set[str],
    can_dispatch: bool,
) -> tuple[str, list[OrganizationDepartment]]:
    exact = []
    partial = []
    for department in departments.values():
        name = normalize_search_value(department.display_name)
        if mention == name:
            exact.append(department)
        elif len(mention) >= 2 and mention in name:
            partial.append(department)
    if len(exact) > 1:
        return "ambiguous", exact
    if exact:
        status = "matched" if exact[0].department_id in selectable else "unselectable"
        return status, exact
    allowed = [department for department in partial if department.department_id in selectable]
    if len(allowed) > 1:
        return "ambiguous", allowed
    if allowed:
        return "matched", allowed
    if partial:
        return "unselectable", partial
    return ("unmatched" if can_dispatch else "unauthorized"), []


def _target_issue(
    kind: str, mention: str, status: str, candidates: Iterable[dict[str, str]] = ()
) -> dict[str, Any]:
    return {
        "target_kind": kind,
        "mention": mention,
        "status": status,
        "message": _ISSUE_MESSAGES[status],
        "candidates": sorted(
            candidates, key=lambda item: (item["department_id"], item.get("directory_user_id", ""))
        )[:10],
    }


def _match_notice_users(
    extracted: ExtractedNotice,
    fresh: FreshDirectoryView,
    actor: OrganizationUserMembership,
    leaders: frozenset[str],
    hint_departments: Iterable[OrganizationDepartment],
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    by_name: dict[str, list[OrganizationUserMembership]] = {}
    for member in fresh.view.memberships:
        name = normalize_search_value(member.display_name or "")
        if name and may_dispatch_to(
            actor,
            leader_directory_user_ids=leaders,
            target_kind="user",
            target_department_id=member.department_id,
            target_directory_user_id=member.user_id,
        ):
            by_name.setdefault(name, []).append(member)
    department_names = {
        dept.department_id: normalize_search_value(dept.display_name) for dept in hint_departments
    }
    can_dispatch_others = is_department_head(actor) or is_leader(actor, leaders)
    matched = []
    issues = []
    seen = set()
    for target in extracted.target_users:
        name = normalize_search_value(target.name)
        hint = normalize_search_value(target.department_hint or "")
        key = (name, hint)
        if not name or key in seen:
            continue
        seen.add(key)
        members = by_name.get(name, [])
        if hint:
            department_ids = {key for key, name in department_names.items() if hint == name}
            if not department_ids:
                department_ids = {key for key, name in department_names.items() if hint in name}
            members = [member for member in members if member.department_id in department_ids]
        distinct_user_ids = {member.user_id for member in members}
        options = []
        multi_member = False
        for member in members:
            if len(fresh.memberships[member.user_id]) != 1:
                multi_member = True
            elif department := fresh.departments.get(member.department_id):
                options.append({
                    "kind": "user",
                    "directory_user_id": member.user_id,
                    "department_id": member.department_id,
                    "display_name": cast(str, member.display_name),
                    "department_display_name": department.display_name,
                })
        if len(distinct_user_ids) > 1:
            issues.append(_target_issue("user", target.name, "ambiguous", options))
        elif len(options) == 1:
            matched.append(options[0])
        else:
            status = "unselectable" if multi_member else (
                "unmatched" if can_dispatch_others else "unauthorized"
            )
            issues.append(_target_issue("user", target.name, status))
    return matched, issues


def _match_notice_targets(
    text: str,
    extracted: ExtractedNotice,
    fresh: FreshDirectoryView,
    actor: OrganizationUserMembership,
    leaders: frozenset[str],
) -> tuple[dict[str, Any], list[str]]:
    can_dispatch = is_department_head(actor) or is_leader(actor, leaders)
    scope = extracted.target_scope
    if scope == "none" and (extracted.target_departments or extracted.target_users):
        scope = "explicit"
    warnings: list[str] = []
    issues: list[dict[str, Any]] = []
    matched: list[dict[str, str]] = []
    destinations = _unique_mentions(extracted.destination_departments)
    excluded_destinations: list[str] = []
    unselectable_count = 0
    departments = {
        department_id: department
        for department_id, department in fresh.departments.items()
        if may_dispatch_to(
            actor,
            leader_directory_user_ids=leaders,
            target_kind="department",
            target_department_id=department_id,
        )
    }
    eligibility = _department_eligibility_map(fresh)
    selectable = {
        dept_id for dept_id in departments if eligibility[dept_id] in {"headed", "member_pool"}
    }

    def match_department(mention: str) -> tuple[str, list[OrganizationDepartment]]:
        return _match_department(mention, departments, selectable, can_dispatch)

    def department_issue(mention: str, status: str, found: list[OrganizationDepartment]) -> None:
        candidates = (
            (_department_option(dept) for dept in found if dept.department_id in selectable)
            if status == "ambiguous"
            else ()
        )
        issues.append(_target_issue("department", mention, status, candidates))

    if scope == "explicit":
        for normalized, mention in _unique_mentions(extracted.target_departments).items():
            status, found = match_department(normalized)
            if status == "matched":
                matched.append(_department_option(found[0]))
            else:
                department_issue(mention, status, found)
        hint_departments = departments.values() if can_dispatch else (
            fresh.departments[actor.department_id],
        )
        users, user_issues = _match_notice_users(extracted, fresh, actor, leaders, hint_departments)
        matched.extend(users)
        issues.extend(user_issues)
    elif scope == "all_departments":
        expression = (extracted.all_departments_expression or "").strip(SEARCH_WHITESPACE)
        normalized = normalize_search_value(expression).replace(" ", "")
        normalized_text = normalize_search_value(text).replace(" ", "")
        has_all_phrase = normalized in _ALL_DEPARTMENTS or any(
            phrase in normalized for phrase in _ALL_DEPARTMENTS
        )
        has_unparsed_exclusion = (
            not extracted.excluded_departments
            and any(marker in normalized for marker in ("除", "不含", "不包括"))
        )
        if not can_dispatch:
            issues.append(_target_issue("department", expression or "各部门", "unauthorized"))
            scope = "none"
        elif (
            not has_all_phrase
            or normalized not in normalized_text
            or has_unparsed_exclusion
        ):
            issues.append({
                **_target_issue("department", expression or "各部门", "unmatched"),
                "message": "原文未能确认全单位承办范围，请人工选择部门。",
            })
            scope = "none"
        else:
            excluded: set[str] = set()
            for normalized, mention in _unique_mentions(extracted.excluded_departments).items():
                status, found = match_department(normalized)
                if status in {"matched", "unselectable"} and len(found) == 1:
                    excluded.add(found[0].department_id)
                else:
                    issues.append({
                        **_target_issue("department", mention, status),
                        "message": (
                            f"原文要求排除的部门「{mention}」存在多个候选，"
                            "已停止全选，请人工选择承办部门。"
                            if status == "ambiguous"
                            else f"原文要求排除的部门「{mention}」无法唯一确定，"
                            "已停止全选，请人工选择承办部门。"
                        ),
                    })
                    scope = "none"
            if scope == "all_departments":
                destination_ids = set()
                for normalized, mention in destinations.items():
                    status, found = match_department(normalized)
                    if status == "matched":
                        dept = found[0]
                        if dept.department_id not in destination_ids:
                            destination_ids.add(dept.department_id)
                            excluded_destinations.append(dept.display_name)
                            warnings.append(
                                f"已自动排除报送目的地「{dept.display_name}」（仅作报送去向，"
                                "未列为承办部门）；如该部门仍需一并办理，可在下方目录补充选择。"
                            )
                    elif status == "ambiguous":
                        warnings.append(
                            f"报送目的地「{mention}」在目录中对应多个部门，"
                            "未自动排除，请人工核对是否移除。"
                        )
                excluded.update(destination_ids)
                remaining = selectable - excluded
                matched = [_department_option(departments[key]) for key in remaining]
                unselectable_count = len(departments.keys() - selectable - excluded)
                if not matched:
                    warnings.append("排除报送目的地或指定范围后无剩余可交办部门，请人工选择。")
                if unselectable_count:
                    warnings.append(
                        f"目录中有 {unselectable_count} 个部门当前不满足承接条件"
                        "（如有效成员不足 2 人或负责人归属冲突），"
                        "未自动选中，请人工核对。"
                    )

    unique = {(item["department_id"], item.get("directory_user_id", "")): item for item in matched}
    selected = [unique[key] for key in sorted(unique)[:100]]
    truncated = len(unique) > 100
    if truncated:
        label = "可交办部门" if scope == "all_departments" else "可交办对象"
        warnings.append(f"已选中前 100 个{label}，另有 {len(unique) - 100} 个未纳入，请人工核对。")
    if extracted.needs_department_head_review:
        selected_departments = [
            item["department_id"] for item in selected if item["kind"] == "department"
        ]
        if any(eligibility[dept_id] == "member_pool" for dept_id in selected_departments):
            warnings.append(
                "交给有负责人部门的任务将由部门负责人分配并审核，"
                "无负责人部门将由本部门成员认领办理；原文审核与报送要求已保留在办理要求中。"
            )
        elif selected_departments:
            warnings.append(
                "交给部门的任务将先由部门负责人分配，承办人提交后进入部门审核；"
                "原文审核与报送要求已保留在办理要求中。"
            )
    return {
        "scope": scope,
        "matched": selected,
        "issues": issues,
        "reporting_destinations": list(destinations.values()),
        "excluded_destinations": excluded_destinations,
        "unselectable_department_count": unselectable_count,
        "total_selectable_department_count": (
            len(unique) if scope == "all_departments" else len(selected)
        ),
        "truncated": truncated,
    }, warnings
