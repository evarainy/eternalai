"""Admin Lite Registry management service."""

from __future__ import annotations

import hashlib
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast, get_args
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.admin.actions import (
    ADMIN_POLICY_CAPABILITY_BY_ACTION,
    AdminAction,
)
from app.admin.evidence import (
    AdminBindingListResponse,
    AdminBindingView,
    AdminKnowledgeDraft,
    AdminL2GrantRequest,
    AdminTaskAccountCurrentUser,
    AdminTaskAccountListResponse,
    AdminTaskAccountView,
    AdminTaskEventView,
    AdminTaskEvidenceItemView,
    AdminTaskEvidenceListResponse,
    AdminTaskView,
    AdminTraceListResponse,
    AdminTracePersistedView,
)
from app.ports.auth import PrincipalOrgContext
from app.ports.capability_registry import (
    CapabilityAutomationLevel,
    CapabilityExecutionIdentity,
    CapabilityIntentTags,
    CapabilityName,
    CapabilityOwner,
    CapabilityRegistryPort,
    CapabilityRiskLevel,
    CapabilityShortDescription,
    CapabilitySpec,
    CapabilityStatus,
    CapabilityTargetSystem,
    CapabilityType,
)
from app.ports.identity_mapping import (
    IdentityBindStatus,
    IdentityCheckResult,
    IdentityMappingMutationError,
    IdentityMappingMutationResult,
    IdentityMappingPort,
    TargetSystem,
)
from app.ports.knowledge_base import KnowledgeBasePort, KnowledgeDiff, KnowledgeVersionRecord
from app.ports.policy_guard import ManagementPlanePolicyContext, PolicyDecision, PolicyGuardPort
from app.ports.task_store import (
    TASK_STORE_QUERY_LIMIT,
    AdminTaskBrowseStorePort,
    TaskBrowseStoreError,
    TaskStatus,
    TaskStorePort,
)
from app.ports.trace import (
    TRACE_QUERY_LIMIT,
    L2DetailRecord,
    L2RetentionGrant,
    TraceCompletenessReport,
    TraceEvent,
    TraceEventStatus,
    TraceL2StorePort,
    TracePort,
    TraceQueryMode,
    TraceQueryPort,
    TraceReviewNote,
    TraceReviewStorePort,
)
from app.ports.work_object_handling import WorkObjectHandlingSelector


class AdminCapabilityCreate(BaseModel):
    """Create payload without status; the service always creates draft entries."""

    model_config = ConfigDict(extra="forbid")

    capability_id: str
    name: CapabilityName
    type: CapabilityType
    intent_tags: CapabilityIntentTags = Field(default_factory=list)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    input_schema_digest: str
    output_schema_digest: str
    risk_level: CapabilityRiskLevel
    owner: CapabilityOwner
    version: str
    short_description: CapabilityShortDescription
    target_system: CapabilityTargetSystem | None = None
    execution_identity: CapabilityExecutionIdentity
    binding_required: bool
    policy_digest: str | None = None
    automation_level: CapabilityAutomationLevel = "manual"
    displayable_argument_fields: list[str] = Field(default_factory=list)
    handles_work_objects: list[WorkObjectHandlingSelector] = Field(default_factory=list)

    def to_draft_spec(self) -> CapabilitySpec:
        return CapabilitySpec(
            **self.model_dump(mode="python"),
            status="draft",
        )


class AdminCapabilityView(BaseModel):
    """Credential-safe Registry metadata returned by Admin Lite."""

    model_config = ConfigDict(extra="forbid")

    capability_id: str
    name: str
    type: CapabilityType
    intent_tags: list[str]
    input_schema_digest: str
    output_schema_digest: str
    risk_level: CapabilityRiskLevel
    owner: str
    version: str
    status: CapabilityStatus
    short_description: str
    target_system: CapabilityTargetSystem | None
    execution_identity: CapabilityExecutionIdentity
    binding_required: bool
    automation_level: CapabilityAutomationLevel
    displayable_argument_fields: list[str]
    handles_work_objects: list[WorkObjectHandlingSelector]

    @classmethod
    def from_spec(cls, capability: CapabilitySpec) -> AdminCapabilityView:
        return cls.model_validate(
            capability.model_dump(
                include={
                    "capability_id",
                    "name",
                    "type",
                    "intent_tags",
                    "input_schema_digest",
                    "output_schema_digest",
                    "risk_level",
                    "owner",
                    "version",
                    "status",
                    "short_description",
                    "target_system",
                    "execution_identity",
                    "binding_required",
                    "automation_level",
                    "displayable_argument_fields",
                    "handles_work_objects",
                }
            )
        )


@dataclass(frozen=True)
class AdminRequestContext:
    trace_id: str
    session_id: str
    ai_user_id: str
    roles: tuple[str, ...]
    org_ctx: PrincipalOrgContext
    principal_authenticated: bool = False
    display_name: str | None = None


class AdminRoleNotAllowedError(RuntimeError):
    """Raised before Registry access when the role claim is insufficient."""


class AdminCapabilityNotFoundError(RuntimeError):
    """Raised only after an authorized Registry lookup misses."""


class AdminInvalidStatusTransitionError(RuntimeError):
    """Raised when a deprecated capability is asked to re-enter service."""


class AdminTaskFilterRequiredError(RuntimeError):
    """Raised after authorization when no bounded Task filter was supplied."""


class AdminTaskBrowseUnavailableError(RuntimeError):
    """Raised after authorization when the Task browse store is unavailable."""


class AdminTaskNotFoundError(RuntimeError):
    """Raised only after an authorized Task evidence lookup misses."""


class AdminBindingQueryInvalidError(RuntimeError):
    """Raised after authorization when Binding query parameters are invalid."""


class AdminTraceFilterRequiredError(RuntimeError):
    """Raised after authorization when no bounded Trace filter was supplied."""


class AdminEvidenceUnavailable(RuntimeError):
    pass


class AdminEvidenceInvalid(RuntimeError):
    pass


class AdminRegistryService:
    """Role-guarded Registry actions with no execution-surface dependency."""

    def __init__(
        self,
        *,
        capability_registry: CapabilityRegistryPort,
        task_store: TaskStorePort,
        identity_mapping: IdentityMappingPort,
        policy_guard: PolicyGuardPort,
        trace_port: TracePort,
        trace_query: TraceQueryPort,
        knowledge_base: KnowledgeBasePort | None = None,
        trace_review: TraceReviewStorePort | None = None,
        trace_l2: TraceL2StorePort | None = None,
        task_browse_store: AdminTaskBrowseStorePort | None = None,
        account_user_id_resolver: Callable[[str], str] | None = None,
    ) -> None:
        self._capability_registry = capability_registry
        self._task_store = task_store
        self._identity_mapping = identity_mapping
        self._policy_guard = policy_guard
        self._trace_port = trace_port
        self._trace_query = trace_query
        self._knowledge = knowledge_base
        self._review = trace_review
        self._l2 = trace_l2
        self._task_browse_store = task_browse_store
        self._account_user_id_resolver = account_user_id_resolver

    async def list_capabilities(
        self,
        context: AdminRequestContext,
    ) -> list[CapabilitySpec]:
        await self._authorize("list", context)
        capabilities = await self._capability_registry.list()
        await self._record(
            action="list",
            context=context,
            status="ok",
            decision="allow",
            attributes={"result_count": len(capabilities)},
        )
        return capabilities

    async def get_capability(
        self,
        capability_id: str,
        context: AdminRequestContext,
    ) -> CapabilitySpec:
        await self._authorize("get", context, capability_id=capability_id)
        capability = await self._capability_registry.get(capability_id)
        if capability is None:
            await self._record_not_found("get", capability_id, context)
            raise AdminCapabilityNotFoundError(capability_id)
        await self._record(
            action="get",
            context=context,
            status="ok",
            decision="allow",
            capability_id=capability_id,
        )
        return capability

    async def create_capability(
        self,
        payload: AdminCapabilityCreate,
        context: AdminRequestContext,
    ) -> CapabilitySpec:
        await self._authorize("create", context, capability_id=payload.capability_id)
        created = await self._capability_registry.create(payload.to_draft_spec())
        await self._record(
            action="create",
            context=context,
            status="ok",
            decision="allow",
            capability_id=created.capability_id,
            attributes={"before_status": None, "after_status": created.status},
        )
        return created

    async def enable_capability(
        self,
        capability_id: str,
        context: AdminRequestContext,
    ) -> CapabilitySpec:
        await self._authorize("enable", context, capability_id=capability_id)
        current = await self._get_for_transition("enable", capability_id, context)
        if current.status == "deprecated":
            await self._record_invalid_transition("enable", current, context)
            raise AdminInvalidStatusTransitionError(capability_id)
        enabled = (
            current
            if current.status == "active"
            else await self._capability_registry.update(
                capability_id,
                {"status": "active"},
            )
        )
        await self._record_transition("enable", current, enabled, context)
        return enabled

    async def disable_capability(
        self,
        capability_id: str,
        context: AdminRequestContext,
    ) -> CapabilitySpec:
        await self._authorize("disable", context, capability_id=capability_id)
        current = await self._get_for_transition("disable", capability_id, context)
        if current.status == "deprecated":
            await self._record_invalid_transition("disable", current, context)
            raise AdminInvalidStatusTransitionError(capability_id)
        disabled = (
            current
            if current.status == "disabled"
            else await self._capability_registry.disable(capability_id)
        )
        await self._record_transition("disable", current, disabled, context)
        return disabled

    async def list_tasks(
        self,
        context: AdminRequestContext,
        *,
        session_id: str | None = None,
        ai_user_id: str | None = None,
    ) -> list[AdminTaskView]:
        await self._authorize("tasks_list", context)
        if session_id is None and ai_user_id is None:
            await self._record(
                action="tasks_list",
                context=context,
                status="failed",
                decision="allow",
                attributes={"reason_code": "task_filter_required"},
            )
            raise AdminTaskFilterRequiredError("session_id or ai_user_id is required")
        tasks = await self._task_store.list_tasks(
            session_id=session_id,
            ai_user_id=ai_user_id,
            tenant_id=context.org_ctx.tenant_id,
        )
        views = [AdminTaskView.from_record(task) for task in tasks[:TASK_STORE_QUERY_LIMIT]]
        await self._record(
            action="tasks_list",
            context=context,
            status="ok",
            decision="allow",
            attributes={"result_count": len(views)},
        )
        return views

    async def list_task_evidence(
        self,
        context: AdminRequestContext,
        *,
        account: str | None = None,
        session_id: str | None = None,
        status: TaskStatus | None = None,
        limit: int = 50,
    ) -> AdminTaskEvidenceListResponse:
        await self._authorize("tasks_list", context)
        if self._task_browse_store is None:
            raise AdminTaskBrowseUnavailableError

        account = account.strip() if account else None
        candidates: set[str] = set()
        if account:
            if _SURROGATE_AI_USER_ID_PATTERN.fullmatch(account):
                candidates.add(account)
            else:
                if self._account_user_id_resolver is None:
                    candidates.add(account)
                else:
                    candidates.add(self._account_user_id_resolver(account))
                if (
                    context.display_name
                    and account.casefold() == context.display_name.strip().casefold()
                ):
                    candidates.add(context.ai_user_id)

        try:
            page = await self._task_browse_store.list_recent_tasks(
                tenant_id=context.org_ctx.tenant_id,
                ai_user_ids=tuple(sorted(candidates)) if account else None,
                session_id=(session_id.strip() or None) if session_id else None,
                status=status,
                limit=limit,
            )
        except TaskBrowseStoreError:
            raise AdminTaskBrowseUnavailableError from None
        capability_names = {
            spec.capability_id: spec.name for spec in await self._capability_registry.list()
        }
        views = []
        for record in page.items:
            is_current_user = record.ai_user_id == context.ai_user_id
            views.append(
                AdminTaskEvidenceItemView(
                    task_id=record.task_id,
                    session_id=record.session_id,
                    ai_user_id=record.ai_user_id,
                    account_label=(context.display_name or None) if is_current_user else None,
                    is_current_user=is_current_user,
                    status=record.status,
                    capability_id=record.capability_id,
                    capability_name=(
                        capability_names.get(record.capability_id)
                        if record.capability_id is not None else None
                    ),
                    error_code=record.error_code,
                    event_count=record.event_count,
                    last_event_at=record.last_event_at,
                )
            )
        await self._record(
            action="tasks_list",
            context=context,
            status="ok",
            decision="allow",
            attributes={"result_count": len(views), "browse_mode": "task_evidence"},
        )
        return AdminTaskEvidenceListResponse(items=views, total=page.total)

    async def list_task_accounts(
        self, context: AdminRequestContext, *, limit: int = TASK_STORE_QUERY_LIMIT,
    ) -> AdminTaskAccountListResponse:
        await self._authorize("tasks_list", context)
        if self._task_browse_store is None:
            raise AdminTaskBrowseUnavailableError

        try:
            accounts = await self._task_browse_store.list_task_accounts(
                tenant_id=context.org_ctx.tenant_id, limit=limit,
            )
        except TaskBrowseStoreError:
            raise AdminTaskBrowseUnavailableError from None
        views = []
        for account in accounts:
            is_current_user = account.ai_user_id == context.ai_user_id
            views.append(
                AdminTaskAccountView(
                    ai_user_id=account.ai_user_id,
                    account_label=(context.display_name or None) if is_current_user else None,
                    is_current_user=is_current_user,
                    task_count=account.task_count,
                    last_event_at=account.last_event_at,
                )
            )
        await self._record(
            action="tasks_list",
            context=context,
            status="ok",
            decision="allow",
            attributes={"result_count": len(views), "browse_mode": "task_accounts"},
        )
        return AdminTaskAccountListResponse(
            items=views,
            current_user=AdminTaskAccountCurrentUser(
                ai_user_id=context.ai_user_id, account_label=context.display_name or None,
            ),
        )

    async def list_task_events(
        self,
        task_id: str,
        context: AdminRequestContext,
    ) -> list[AdminTaskEventView]:
        await self._authorize("task_events_list", context)
        task = await self._task_store.get_task(task_id)
        if task is None:
            await self._record(
                action="task_events_list",
                context=context,
                status="failed",
                decision="allow",
                attributes={"reason_code": "task_not_found"},
            )
            return []
        if task.tenant_id != context.org_ctx.tenant_id:
            await self._record(
                action="task_events_list",
                context=context,
                status="ok",
                decision="allow",
                attributes={"result_count": 0},
            )
            return []
        events = await self._task_store.list_events(task_id)
        views = [AdminTaskEventView.from_record(event) for event in events[:TASK_STORE_QUERY_LIMIT]]
        await self._record(
            action="task_events_list",
            context=context,
            status="ok",
            decision="allow",
            attributes={"result_count": len(views)},
        )
        return views

    async def list_bindings(
        self,
        ai_user_id: str | None,
        context: AdminRequestContext,
        *,
        target_system: str | None = None,
        binding_scope: str | None = None,
        account_set_id: str | None = None,
        device_domain_id: str | None = None,
    ) -> AdminBindingListResponse:
        await self._authorize("bindings_list", context)
        if ai_user_id is None or not ai_user_id.strip():
            await self._record_invalid_binding_query("ai_user_id_required", context)
            raise AdminBindingQueryInvalidError("ai_user_id is required")
        if target_system is not None and target_system not in get_args(TargetSystem):
            await self._record_invalid_binding_query("target_system_invalid", context)
            raise AdminBindingQueryInvalidError("target_system is invalid")
        tasks = await self._task_store.list_tasks(
            ai_user_id=ai_user_id,
            tenant_id=context.org_ctx.tenant_id,
        )
        target_in_tenant = bool(tasks[:TASK_STORE_QUERY_LIMIT])
        if not target_in_tenant:
            response = AdminBindingListResponse(ai_user_id=ai_user_id, items=[])
            await self._record(
                action="bindings_list",
                context=context,
                status="ok",
                decision="allow",
                attributes={"result_count": 0},
            )
            return response
        mappings = await self._identity_mapping.list_mappings(
            ai_user_id,
            target_system=cast(TargetSystem | None, target_system),
            binding_scope=binding_scope,
            account_set_id=account_set_id,
            device_domain_id=device_domain_id,
            tenant_id=context.org_ctx.tenant_id,
        )
        views = [
            AdminBindingView.from_result(mapping) for mapping in mappings[:TASK_STORE_QUERY_LIMIT]
        ]
        await self._record(
            action="bindings_list",
            context=context,
            status="ok",
            decision="allow",
            attributes={"result_count": len(views)},
        )
        return AdminBindingListResponse(ai_user_id=ai_user_id, items=views)

    @asynccontextmanager
    async def _audited(
        self, action: AdminAction, context: AdminRequestContext, target: str | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        await self._authorize(action, context)
        facts: dict[str, Any] = {}
        if target:
            facts["target_digest"] = hashlib.sha256(target.encode()).hexdigest()
        try:
            yield facts
        except (ValueError, AdminEvidenceUnavailable) as error:
            await self._record(
                action=action, context=context, status="failed", decision="allow", attributes=facts
            )
            if isinstance(error, AdminEvidenceUnavailable):
                raise
            raise AdminEvidenceInvalid("invalid_evidence_request") from None
        denied = facts.get("detail_status") in ("invisible", "expired", "not_recorded")
        await self._record(
            action=action,
            context=context,
            status="blocked" if denied else "ok",
            decision="deny" if denied else "allow",
            attributes=facts,
        )

    async def list_knowledge(self, context: AdminRequestContext) -> list[KnowledgeVersionRecord]:
        async with self._audited("knowledge_list", context):
            if self._knowledge is None:
                raise AdminEvidenceUnavailable()
            return await self._knowledge.list_versions(tenant_id=context.org_ctx.tenant_id)

    async def create_draft(
        self, context: AdminRequestContext, body: AdminKnowledgeDraft
    ) -> KnowledgeVersionRecord:
        async with self._audited("knowledge_create", context) as facts:
            if self._knowledge is None:
                raise AdminEvidenceUnavailable()
            record = await self._knowledge.create_draft(
                tenant_id=context.org_ctx.tenant_id,
                created_by=context.ai_user_id,
                entries=body.entries,
            )
            facts["version_id"] = record.version_id
            return record

    async def preview_diff(
        self, context: AdminRequestContext, version_id: str, base_version_id: str | None
    ) -> KnowledgeDiff:
        async with self._audited("knowledge_diff", context, version_id):
            if self._knowledge is None:
                raise AdminEvidenceUnavailable()
            return await self._knowledge.preview_diff(
                tenant_id=context.org_ctx.tenant_id,
                version_id=version_id,
                base_version_id=base_version_id,
            )

    async def activate_knowledge(
        self, context: AdminRequestContext, version_id: str, *, rollback: bool
    ) -> KnowledgeVersionRecord:
        async with self._audited(
            "knowledge_rollback" if rollback else "knowledge_publish", context, version_id
        ):
            if self._knowledge is None:
                raise AdminEvidenceUnavailable()
            activate = self._knowledge.rollback if rollback else self._knowledge.publish
            return await activate(tenant_id=context.org_ctx.tenant_id, version_id=version_id)

    async def _review_report(self, tenant_id: str, run_id: str) -> TraceCompletenessReport:
        if self._review is None:
            raise AdminEvidenceUnavailable()
        report = await self._review.reconcile_completeness(tenant_id=tenant_id, run_id=run_id)
        if report.status != "unknown" or report.start_receipt is not None:
            return report
        # Task traces can outlive several sealed decisions. Never pick the first of many.
        candidates: set[str] = set()
        cursor = None
        while True:
            page = await self._trace_query.list_events_page(
                tenant_id=tenant_id, trace_id=run_id, cursor=cursor
            )
            for event in page.items:
                linked = event.attributes.get("run_id")
                if (
                    event.tenant_id == tenant_id and event.trace_id == run_id
                    and event.event_type == "intent_parsed"
                    and event.attributes.get("decision_engine") == "v2"
                    and isinstance(linked, str) and linked.strip()
                ):
                    candidates.add(linked)
            if not page.has_more or len(candidates) > 1:
                break
            cursor = page.next_cursor
            if not cursor:
                return report
        if len(candidates) != 1:
            return report
        linked_report = await self._review.reconcile_completeness(
            tenant_id=tenant_id, run_id=candidates.pop()
        )
        if linked_report.status == "unknown" and linked_report.start_receipt is None:
            return report
        return linked_report

    async def completeness(
        self, context: AdminRequestContext, run_id: str
    ) -> TraceCompletenessReport:
        async with self._audited("trace_completeness", context, run_id):
            return await self._review_report(context.org_ctx.tenant_id, run_id)

    async def list_notes(self, context: AdminRequestContext, run_id: str) -> list[TraceReviewNote]:
        async with self._audited("trace_notes", context, run_id):
            if self._review is None:
                raise AdminEvidenceUnavailable()
            tenant_id = context.org_ctx.tenant_id
            report = await self._review_report(tenant_id, run_id)
            notes = await self._review.list_review_notes(tenant_id=tenant_id, run_id=run_id)
            if report.run_id == run_id:
                return notes
            # Older notes were keyed by task trace. New notes belong to the resolved run.
            current = await self._review.list_review_notes(
                tenant_id=tenant_id, run_id=report.run_id
            )
            merged = {note.note_id: note for note in (*notes, *current)}
            return sorted(merged.values(), key=lambda note: (note.created_at, note.note_id))

    async def add_note(
        self, context: AdminRequestContext, run_id: str, note: str
    ) -> TraceReviewNote:
        async with self._audited("trace_note_add", context, run_id):
            if self._review is None:
                raise AdminEvidenceUnavailable()
            report = await self._review_report(context.org_ctx.tenant_id, run_id)
            item = TraceReviewNote(
                tenant_id=context.org_ctx.tenant_id,
                run_id=report.run_id,
                note_id=uuid4().hex,
                author=context.ai_user_id,
                note=note,
                created_at=datetime.now(UTC),
            )
            await self._review.add_review_note(item)
            return item

    async def grant_l2(
        self, context: AdminRequestContext, body: AdminL2GrantRequest
    ) -> L2RetentionGrant:
        async with self._audited("l2_grant", context, body.run_id) as facts:
            if self._l2 is None:
                raise AdminEvidenceUnavailable()
            grant = L2RetentionGrant(
                tenant_id=context.org_ctx.tenant_id,
                granted_by=context.ai_user_id,
                grant_id=uuid4().hex,
                **body.model_dump(),
            )
            await self._l2.grant(grant)
            facts["grant_id"] = grant.grant_id
            return grant

    async def revoke_l2(self, context: AdminRequestContext, grant_id: str) -> None:
        async with self._audited("l2_revoke", context, grant_id):
            if self._l2 is None:
                raise AdminEvidenceUnavailable()
            await self._l2.revoke(tenant_id=context.org_ctx.tenant_id, grant_id=grant_id)

    async def read_l2(
        self, context: AdminRequestContext, grant_id: str, detail_id: str
    ) -> L2DetailRecord:
        async with self._audited("l2_read", context, grant_id) as facts:
            if self._l2 is None:
                raise AdminEvidenceUnavailable()
            detail = await self._l2.read_detail(
                tenant_id=context.org_ctx.tenant_id,
                grant_id=grant_id,
                detail_id=detail_id,
                reviewer=context.ai_user_id,
            )
            facts.update(
                detail_digest=hashlib.sha256(detail_id.encode()).hexdigest(),
                detail_status=detail.status,
            )
            return detail

    async def list_traces(
        self,
        context: AdminRequestContext,
        *,
        trace_id: str | None = None,
        task_id: str | None = None,
        session_id: str | None = None,
        cursor: str | None = None,
        query_mode: TraceQueryMode | None = None,
    ) -> AdminTraceListResponse:
        await self._authorize("traces_list", context)
        trace_id = _non_blank_filter(trace_id)
        task_id = _non_blank_filter(task_id)
        session_id = _non_blank_filter(session_id)
        if trace_id is None and task_id is None and session_id is None:
            await self._record(
                action="traces_list",
                context=context,
                status="failed",
                decision="allow",
                attributes={"reason_code": "trace_filter_required"},
            )
            raise AdminTraceFilterRequiredError("trace_id, task_id, or session_id is required")

        if query_mode is not None or cursor is not None:
            try:
                page = await self._trace_query.list_events_page(
                    tenant_id=context.org_ctx.tenant_id,
                    trace_id=trace_id,
                    task_id=task_id,
                    session_id=session_id,
                    cursor=cursor,
                    query_mode=query_mode or "in_progress",
                )
            except ValueError:
                await self._record(
                    action="traces_list",
                    context=context,
                    status="failed",
                    decision="allow",
                    attributes={"reason_code": "invalid_page"},
                )
                raise AdminEvidenceInvalid() from None
            await self._record(
                action="traces_list",
                context=context,
                status="ok",
                decision="allow",
                attributes={"result_count": len(page.items)},
            )
            return AdminTraceListResponse(
                items=[AdminTracePersistedView.from_record(e) for e in page.items],
                next_cursor=page.next_cursor,
                has_more=page.has_more,
                query_mode=page.query_mode,
                completeness_status=page.completeness_status,
            )
        if trace_id is not None:
            events = await self._trace_query.list_events_by_trace(
                trace_id,
                tenant_id=context.org_ctx.tenant_id,
                task_id=task_id,
                session_id=session_id,
            )
        elif task_id is not None:
            events = await self._trace_query.list_events_by_task(
                task_id,
                tenant_id=context.org_ctx.tenant_id,
                session_id=session_id,
            )
        else:
            assert session_id is not None
            events = await self._trace_query.list_events_by_session(
                session_id,
                tenant_id=context.org_ctx.tenant_id,
            )

        views = [AdminTracePersistedView.from_record(event) for event in events[:TRACE_QUERY_LIMIT]]
        await self._record(
            action="traces_list",
            context=context,
            status="ok",
            decision="allow",
            attributes={"result_count": len(views)},
        )
        return AdminTraceListResponse(items=views)

    async def _record_invalid_binding_query(
        self,
        reason_code: str,
        context: AdminRequestContext,
    ) -> None:
        await self._record(
            action="bindings_list",
            context=context,
            status="failed",
            decision="allow",
            attributes={"reason_code": reason_code},
        )

    async def _management_decision(
        self, action: AdminAction, context: AdminRequestContext,
    ) -> PolicyDecision:
        return await self._policy_guard.decide(
            ai_user_id=context.ai_user_id,
            capability_id=ADMIN_POLICY_CAPABILITY_BY_ACTION[action],
            arguments={},
            request_context=ManagementPlanePolicyContext(
                request_id=context.trace_id,
                tenant_id=context.org_ctx.tenant_id,
                org_id=context.org_ctx.org_id,
                department_id=context.org_ctx.department_id,
                roles=list(context.roles),
            ),
        )

    async def can_remove_shared_skill(self, context: AdminRequestContext) -> bool:
        decision = await self._management_decision("shared_skill_remove", context)
        return decision.decision == "allow"

    async def authorize_shared_skill_removal(self, context: AdminRequestContext) -> None:
        await self._authorize("shared_skill_remove", context)

    async def record_shared_skill_removal(
        self, context: AdminRequestContext, skill_id: UUID,
        published_version: int, reason_length: int,
    ) -> None:
        await self._record(
            action="shared_skill_remove", context=context, status="ok", decision="allow",
            attributes={
                "skill_id": str(skill_id),
                "published_version": published_version,
                "reason_length": reason_length,
            },
        )

    async def _authorize(
        self,
        action: AdminAction,
        context: AdminRequestContext,
        *,
        capability_id: str | None = None,
    ) -> None:
        decision = await self._management_decision(action, context)
        if decision.decision == "allow":
            return
        await self._record(
            action=action,
            context=context,
            status="blocked",
            decision=decision.decision,
            capability_id=capability_id,
            attributes={"reason_code": decision.reason_code or "policy_denied"},
        )
        raise AdminRoleNotAllowedError(decision.reason_code or "policy_denied")

    async def _get_for_transition(
        self,
        action: AdminAction,
        capability_id: str,
        context: AdminRequestContext,
    ) -> CapabilitySpec:
        capability = await self._capability_registry.get(capability_id)
        if capability is None:
            await self._record_not_found(action, capability_id, context)
            raise AdminCapabilityNotFoundError(capability_id)
        return capability

    async def _record_not_found(
        self,
        action: AdminAction,
        capability_id: str,
        context: AdminRequestContext,
    ) -> None:
        await self._record(
            action=action,
            context=context,
            status="failed",
            decision="allow",
            capability_id=capability_id,
            attributes={"reason_code": "capability_not_found"},
        )

    async def _record_invalid_transition(
        self,
        action: AdminAction,
        capability: CapabilitySpec,
        context: AdminRequestContext,
    ) -> None:
        await self._record(
            action=action,
            context=context,
            status="failed",
            decision="allow",
            capability_id=capability.capability_id,
            attributes={
                "reason_code": "invalid_status_transition",
                "before_status": capability.status,
                "after_status": capability.status,
            },
        )

    async def _record_transition(
        self,
        action: AdminAction,
        before: CapabilitySpec,
        after: CapabilitySpec,
        context: AdminRequestContext,
    ) -> None:
        await self._record(
            action=action,
            context=context,
            status="ok",
            decision="allow",
            capability_id=after.capability_id,
            attributes={
                "before_status": before.status,
                "after_status": after.status,
            },
        )

    async def _record(
        self,
        *,
        action: AdminAction,
        context: AdminRequestContext,
        status: TraceEventStatus,
        decision: str,
        capability_id: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        event_attributes: dict[str, Any] = {
            "action": action,
            "policy_capability_id": ADMIN_POLICY_CAPABILITY_BY_ACTION[action],
            "authorization_decision": decision,
            "role_claim_source": (
                "authenticated_principal"
                if context.principal_authenticated
                else "unverified_context"
            ),
            "role_claim_authenticated": context.principal_authenticated,
        }
        event_attributes.update(attributes or {})
        await self._trace_port.record_event(
            TraceEvent(
                trace_id=context.trace_id,
                task_id=f"admin-request:{context.trace_id}",
                session_id=context.session_id,
                tenant_id=context.org_ctx.tenant_id,
                ai_user_id=context.ai_user_id,
                event_type="admin_action",
                status=status,
                capability_id=capability_id,
                attributes=event_attributes,
            )
        )


class AdminBindingNotFoundError(RuntimeError):
    """Raised after an authorized binding mutation cannot resolve its target."""


class AdminBindingMutationUnavailableError(RuntimeError):
    """Raised without a storage exception chain when binding mutation fails."""


class AdminBindingMutationView(BaseModel):
    """Credential-safe binding projection returned by mutation endpoints."""

    model_config = ConfigDict(extra="forbid")

    binding_id: str
    target_system: Literal["oa"]
    execution_identity: Literal["user_delegated"]
    bind_status: Literal["revoked"]
    binding_scope: None
    account_set_id: None
    device_domain_id: None
    reason_code: Literal["identity_revoked"]

    @classmethod
    def from_result(cls, result: IdentityCheckResult) -> AdminBindingMutationView:
        if result.binding_id is None:
            raise ValueError("Binding mutation result is missing its safe reference.")
        return cls.model_validate(
            result.model_dump(
                include={
                    "binding_id",
                    "target_system",
                    "execution_identity",
                    "bind_status",
                    "binding_scope",
                    "account_set_id",
                    "device_domain_id",
                    "reason_code",
                }
            )
        )


class AdminBindingMutationResponse(BaseModel):
    """Fixed response contract for revoke and reset operations."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["revoke", "reset"]
    binding: AdminBindingMutationView
    changed: bool
    next_action: Literal["none", "reauthenticate"]


class AdminBindingMutationService:
    """Role-guarded binding mutations isolated from existing Registry behavior."""

    def __init__(
        self,
        *,
        identity_mapping: IdentityMappingPort,
        policy_guard: PolicyGuardPort,
        trace_port: TracePort,
    ) -> None:
        self._identity_mapping = identity_mapping
        self._policy_guard = policy_guard
        self._trace_port = trace_port

    async def revoke_binding(
        self,
        binding_id: str,
        context: AdminRequestContext,
    ) -> AdminBindingMutationResponse:
        return await self._mutate("revoke", binding_id, context)

    async def reset_binding(
        self,
        binding_id: str,
        context: AdminRequestContext,
    ) -> AdminBindingMutationResponse:
        return await self._mutate("reset", binding_id, context)

    async def _mutate(
        self,
        operation: Literal["revoke", "reset"],
        binding_id: str,
        context: AdminRequestContext,
    ) -> AdminBindingMutationResponse:
        action = _binding_admin_action(operation)
        next_action = _binding_next_action(operation)
        await self._authorize(
            action,
            binding_id=binding_id,
            next_action=next_action,
            context=context,
        )

        mutation_result: IdentityMappingMutationResult | None = None
        mutation_failed = False
        try:
            if operation == "revoke":
                mutation_result = await self._identity_mapping.revoke_mapping(
                    binding_id, tenant_id=context.org_ctx.tenant_id
                )
            else:
                mutation_result = await self._identity_mapping.reset_mapping(
                    binding_id, tenant_id=context.org_ctx.tenant_id
                )
        except IdentityMappingMutationError:
            mutation_failed = True

        if mutation_failed:
            await self._record(
                action=action,
                context=context,
                status="failed",
                decision="allow",
                binding_id=binding_id,
                next_action=next_action,
                reason_code="binding_mutation_unavailable",
            )
            raise AdminBindingMutationUnavailableError(
                "Binding mutation provider is unavailable."
            ) from None

        if mutation_result is None:
            await self._record(
                action=action,
                context=context,
                status="failed",
                decision="allow",
                binding_id=binding_id,
                next_action=next_action,
                reason_code="binding_not_found",
            )
            raise AdminBindingNotFoundError("Binding was not found.") from None

        if not _valid_revoked_mapping(mutation_result.mapping):
            await self._record(
                action=action,
                context=context,
                status="failed",
                decision="allow",
                binding_id=binding_id,
                next_action=next_action,
                reason_code="binding_mutation_unavailable",
            )
            raise AdminBindingMutationUnavailableError(
                "Binding mutation provider returned an invalid result."
            ) from None

        response = AdminBindingMutationResponse(
            action=operation,
            binding=AdminBindingMutationView.from_result(mutation_result.mapping),
            changed=mutation_result.changed,
            next_action=next_action,
        )
        await self._record(
            action=action,
            context=context,
            status="ok",
            decision="allow",
            binding_id=response.binding.binding_id,
            previous_bind_status=mutation_result.previous_bind_status,
            after_bind_status=response.binding.bind_status,
            changed=response.changed,
            next_action=response.next_action,
        )
        return response

    async def _authorize(
        self,
        action: AdminAction,
        *,
        binding_id: str,
        next_action: Literal["none", "reauthenticate"],
        context: AdminRequestContext,
    ) -> None:
        decision = await self._policy_guard.decide(
            ai_user_id=context.ai_user_id,
            capability_id=ADMIN_POLICY_CAPABILITY_BY_ACTION[action],
            arguments={},
            request_context=ManagementPlanePolicyContext(
                request_id=context.trace_id,
                tenant_id=context.org_ctx.tenant_id,
                org_id=context.org_ctx.org_id,
                department_id=context.org_ctx.department_id,
                roles=list(context.roles),
            ),
        )
        if decision.decision == "allow":
            return
        await self._record(
            action=action,
            context=context,
            status="blocked",
            decision=decision.decision,
            binding_id=binding_id,
            next_action=next_action,
            reason_code=decision.reason_code or "policy_denied",
        )
        raise AdminRoleNotAllowedError(decision.reason_code or "policy_denied")

    async def _record(
        self,
        *,
        action: AdminAction,
        context: AdminRequestContext,
        status: TraceEventStatus,
        decision: str,
        binding_id: str | None = None,
        previous_bind_status: IdentityBindStatus | None = None,
        after_bind_status: IdentityBindStatus | None = None,
        changed: bool | None = None,
        next_action: Literal["none", "reauthenticate"] | None = None,
        reason_code: str | None = None,
    ) -> None:
        attributes: dict[str, Any] = {
            "action": action,
            "policy_capability_id": ADMIN_POLICY_CAPABILITY_BY_ACTION[action],
            "authorization_decision": decision,
            "role_claim_source": (
                "authenticated_principal"
                if context.principal_authenticated
                else "unverified_context"
            ),
            "role_claim_authenticated": context.principal_authenticated,
        }
        safe_binding_id = _safe_binding_reference(binding_id)
        if safe_binding_id is not None:
            attributes["binding_id"] = safe_binding_id
        if previous_bind_status is not None:
            attributes["previous_bind_status"] = previous_bind_status
        if after_bind_status is not None:
            attributes["after_bind_status"] = after_bind_status
        if changed is not None:
            attributes["changed"] = changed
        if next_action is not None:
            attributes["next_action"] = next_action
        if reason_code is not None:
            attributes["reason_code"] = reason_code
        await self._trace_port.record_event(
            TraceEvent(
                trace_id=context.trace_id,
                task_id=f"admin-request:{context.trace_id}",
                session_id=context.session_id,
                tenant_id=context.org_ctx.tenant_id,
                ai_user_id=context.ai_user_id,
                event_type="admin_action",
                status=status,
                attributes=attributes,
            )
        )


class AdminRegistryServiceWithBindingMutations(AdminRegistryService):
    """Admin Registry composition that adds only the approved binding mutations."""

    def __init__(
        self,
        *,
        capability_registry: CapabilityRegistryPort,
        task_store: TaskStorePort,
        identity_mapping: IdentityMappingPort,
        policy_guard: PolicyGuardPort,
        trace_port: TracePort,
        trace_query: TraceQueryPort,
        binding_mutations: AdminBindingMutationService,
        knowledge_base: KnowledgeBasePort | None = None,
        trace_review: TraceReviewStorePort | None = None,
        trace_l2: TraceL2StorePort | None = None,
        task_browse_store: AdminTaskBrowseStorePort | None = None,
        account_user_id_resolver: Callable[[str], str] | None = None,
    ) -> None:
        super().__init__(
            capability_registry=capability_registry,
            task_store=task_store,
            identity_mapping=identity_mapping,
            policy_guard=policy_guard,
            trace_port=trace_port,
            trace_query=trace_query,
            knowledge_base=knowledge_base,
            trace_review=trace_review,
            trace_l2=trace_l2,
            task_browse_store=task_browse_store,
            account_user_id_resolver=account_user_id_resolver,
        )
        self._binding_mutations = binding_mutations

    async def revoke_binding(
        self,
        binding_id: str,
        context: AdminRequestContext,
    ) -> AdminBindingMutationResponse:
        return await self._binding_mutations.revoke_binding(binding_id, context)

    async def reset_binding(
        self,
        binding_id: str,
        context: AdminRequestContext,
    ) -> AdminBindingMutationResponse:
        return await self._binding_mutations.reset_binding(binding_id, context)


__all__ = (
    "AdminBindingMutationResponse",
    "AdminBindingMutationService",
    "AdminBindingMutationUnavailableError",
    "AdminBindingMutationView",
    "AdminBindingNotFoundError",
    "AdminBindingQueryInvalidError",
    "AdminCapabilityCreate",
    "AdminCapabilityNotFoundError",
    "AdminCapabilityView",
    "AdminInvalidStatusTransitionError",
    "AdminRegistryService",
    "AdminRegistryServiceWithBindingMutations",
    "AdminRequestContext",
    "AdminRoleNotAllowedError",
    "AdminTaskBrowseUnavailableError",
    "AdminTaskFilterRequiredError",
    "AdminTaskNotFoundError",
    "AdminTraceFilterRequiredError",
)


_SURROGATE_AI_USER_ID_PATTERN = re.compile(r"^usr_v1_[A-Za-z0-9_-]{43}$")
_OA_BINDING_ID_PATTERN = re.compile(r"^oa-session-v1:usr_v1_[A-Za-z0-9_-]{43}$")


def _binding_admin_action(
    operation: Literal["revoke", "reset"],
) -> AdminAction:
    if operation == "revoke":
        return "bindings_revoke"
    return "bindings_reset"


def _binding_next_action(
    operation: Literal["revoke", "reset"],
) -> Literal["none", "reauthenticate"]:
    if operation == "revoke":
        return "none"
    return "reauthenticate"


def _safe_binding_reference(binding_id: str | None) -> str | None:
    if binding_id is None or _OA_BINDING_ID_PATTERN.fullmatch(binding_id) is None:
        return None
    return binding_id


def _valid_revoked_mapping(mapping: IdentityCheckResult) -> bool:
    return (
        _safe_binding_reference(mapping.binding_id) is not None
        and mapping.target_system == "oa"
        and mapping.execution_identity == "user_delegated"
        and mapping.bind_status == "revoked"
        and mapping.binding_scope is None
        and mapping.account_set_id is None
        and mapping.device_domain_id is None
        and mapping.reason_code == "identity_revoked"
    )


def _non_blank_filter(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    return value
