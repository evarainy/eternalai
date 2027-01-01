"""Read-only AgentScope tools over the existing orchestration and Gateway seams.

Each business tool call runs the existing task core: version manifest, Gateway
execution, required postconditions, approved projection and terminal status.
In the M1 runtime the first executed call of a turn runs on the turn task and
later calls get their own task. Identity comes only from the verified request
session; the model supplies business arguments only.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from collections.abc import Callable, Collection
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime
from functools import partial
from hashlib import sha256
from hmac import compare_digest
from time import monotonic
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

from agentscope.message import TextBlock, ToolResultState
from agentscope.state import AgentState
from agentscope.tool import ToolChunk
from pydantic import ValidationError

from app.chat_sources import (
    LOCAL_READ_OUTPUT_SCHEMAS,
    LOCAL_READS,
    BudgetOverrunScope,
    ChatReadCancelled,
    ChatReadRequest,
    SourceAction,
    SourceContinuation,
    SourceContinuationUnavailable,
    SourceReadView,
    chat_read_request,
    effective_output_schema,
    mcp_page_coverage,
    mcp_paging_service,
    source_display_data,
    source_retention,
)
from app.evaluator import TerminalBusinessStatus, TerminalEvaluator
from app.evaluator.overview import OverviewPostconditionEvaluator, evaluate_required_postconditions
from app.evaluator.trace import terminal_evaluation_attributes
from app.evidence.attempt import EvidenceSink, evidence_attempt
from app.evidence.coverage import FieldObservation, classify_field_observation
from app.evidence.disclosure_gate import DisclosureState
from app.evidence.envelope import (
    EvidenceDataset,
    EvidencePermissions,
    EvidenceRecord,
    TurnEvidenceStore,
)
from app.infra.llm.agentscope_chat import (
    TurnLimits,
    current_turn_id,
    halt_tool_use,
    reserve_tool_execution,
    tool_halt_reason,
    turn_seconds_remaining,
)
from app.infra.orchestration.agentscope_runtime.catalog import READ_WORKFLOW_IDS
from app.infra.orchestration.agentscope_runtime.ledger import (
    BindingCard,
    CallSnapshot,
    ClosingTask,
    ExecutionMode,
    LedgerExecution,
    LedgerFailure,
    TurnLedger,
    current_tool_call_id,
)
from app.infra.sdui.response_envelope_builder import ResponseEnvelopeBuilder, sanitize_response_data
from app.knowledge import BasicKnowledge
from app.knowledge.capability_selection import (
    CandidateBinding,
    canonical_json,
    capability_fingerprint,
)
from app.ports.agent_orchestration import (
    AgentOrchestrationPort,
    AgentResponseContext,
    ConfirmationPreview,
)
from app.ports.auth import AuthenticatedSessionContext, authenticated_session
from app.ports.capability_gateway import ExecutionResult, ExecutionStatus
from app.ports.capability_registry import CapabilityRegistryPort, CapabilitySpec
from app.ports.conversation_history import ConversationHistoryPort
from app.ports.error_codes import ErrorCode
from app.ports.evaluation import BusinessVerification, EvaluationScope
from app.ports.file_artifacts import FileArtifactOwner
from app.ports.human_gate import (
    HumanGateConflictError,
    HumanGatePort,
    TaskVersionBindingManifest,
    VersionBindingMismatchError,
    build_task_version_binding_manifest,
)
from app.ports.im_context import AuthorizedIMContext, IMContextError
from app.ports.knowledge_base import KnowledgeBasePort
from app.ports.policy_guard import CapabilityCandidatePolicyPort
from app.ports.request_context import RequestOrgContext
from app.ports.response_envelope import ResponseEnvelope
from app.ports.response_projection_contract import (
    ApprovedResponseProjectionError,
    ProjectionContractSnapshot,
)
from app.ports.runtime import ConfirmationCoordinatorPort, chat_attachment_context
from app.ports.sheet_workbench import Snapshot, WorkbenchUnavailable
from app.ports.task_store import (
    DFormCollectionStorePort,
    SessionStorePort,
    TaskEventRecord,
    TaskRecord,
    TaskStatus,
    TaskStorePort,
)
from app.ports.trace import TraceL2StorePort, TracePort, TraceReviewStorePort, trace_attempt
from app.ports.user_skills import RecordCall, RecordExclusion
from app.runtime.document_qa import DocumentQAService
from app.runtime.response_projection import project_response_data
from app.semantics.packs import zhyw
from app.semantics.registry import DEFAULT_REGISTRY, exposure_for
from app.sheet_workbench.snapshots import extract, hint
from app.turn_datasets import _dataset_paths
from app.user_skills.proposal import private_strings, temporary_argument_redactions

if TYPE_CHECKING:
    from agentscope.model import ChatModelBase

    from app.background_jobs import BackgroundJobService
    from app.dataset_export import DatasetExportAdmission
    from app.infra.orchestration.agentscope_runtime.personal_memory import PersonalMemory
    from app.org_audience import OrgAudienceService
    from app.sheet_workbench.service import SheetWorkbench
    from app.user_skills.service import UserSkillService

MAX_TOOL_RESULT_BYTES = 32768
_TRUNCATE_INITIAL_KEEP = 64
_CONCURRENT_READ_SOURCES = frozenset({"menjin", "zhzx", "u8", "oa", "zhyw", "erp", "tijian"})
_READ_FAILED_TEXT = "读取失败。"
_CLOSE_TIMEOUT_SECONDS = 5.0
_PENDING_CLOSES: set[asyncio.Future[None]] = set()
_HALTED_TEXT = "本轮已停止工具调用，请先向用户澄清。"
# Code-owned completion hint added to every completed result the model sees.
_WORKBOOK_NOTE = (
    "查询成功。要求填表时必须接着单独调用 fill_table、lookup_fill 或 pivot_fill，"
    "使用下方数据集和精确字段名，不能只用文字结束。口径有差异时用 notes 说明。"
    "如仅查询则直接回答，另导出新文件用 export_dataset_xlsx。"
)
_COMPLETED_NOTE = (
    "查询已成功。如果用户要求把结果导出为新的 Excel 文件，请按本轮实际开放的导出工具单独调用"
    "（仅导出本人 OA 待办用 export_oa_pending_report，其余业务数据用 export_dataset_xlsx）；"
    "如已满足用户这次的请求，请直接回答，不要再调用工具。"
    "用户之后的消息如果是新的查询、要求刷新、给出新条件或要看还没读过的页，须重新调用工具；"
    "只是复述或解释已有结果时可以直接回答。"
)
_ATTACHMENT_COMPLETED_NOTE = (
    "查询已成功。如果用户要求导出为新的 Excel 文件，请按本轮实际开放的导出工具单独调用"
    "（仅导出本人 OA 待办用 export_oa_pending_report，其余业务数据用 export_dataset_xlsx）；"
    "如果用户只是查询核对而不需要生成表格，请直接如实回答。"
)
_DUPLICATE_TEXT = "本轮已用相同参数成功查询过，结果见上文，请直接回答。"

# Server-log convention shared with uvicorn.error.mcp_stages; code-owned values only.
_TOOL_LOGGER = logging.getLogger("uvicorn.error.agentscope_read_tools")


@dataclass(frozen=True, slots=True)
class AgentScopeRuntimeDependencies:
    """Production instances the M1 runtime and its executor reuse."""

    capability_registry: CapabilityRegistryPort
    candidate_policy: CapabilityCandidatePolicyPort
    orchestration: AgentOrchestrationPort
    task_store: TaskStorePort
    session_store: SessionStorePort
    trace_port: TracePort
    human_gate: HumanGatePort
    response_builder: ResponseEnvelopeBuilder
    knowledge: BasicKnowledge
    terminal_evaluator: TerminalEvaluator
    overview_evaluator: OverviewPostconditionEvaluator
    model_factory: Callable[[], ChatModelBase]
    model_name: str
    session_idle_ttl_seconds: int
    # Deterministic confirmation entry points shared with the legacy runtime.
    confirmations: ConfirmationCoordinatorPort
    # M2: D admission only, through an orchestration without the confirmation
    # barrier; never given to the read or write-proposal executors.
    browser_orchestration: AgentOrchestrationPort | None = None
    d_form_collection_store: DFormCollectionStorePort | None = None
    document_qa: DocumentQAService | None = None
    # (ai_user_id, capability_id, context) -> the candidate is policy-hidden only
    # because this user has not authorized its MCP service (placeholder only).
    mcp_authorization_hint: Callable[[str, str, RequestOrgContext], bool] | None = None
    # Accepts the fixed OA pending report job; None hides the report tool.
    report_jobs: BackgroundJobService | None = None
    sheet_workbench: SheetWorkbench | None = None
    # Prepares verified query-result Excel export jobs; None hides export_dataset_xlsx.
    dataset_export: DatasetExportAdmission | None = None
    # Personal saved flows; None hides recording, the save tool and saved-flow tools.
    user_skills: UserSkillService | None = None
    chat_history: ConversationHistoryPort | None = None
    personal_memory: PersonalMemory | None = None
    first_turn_reads: bool = False
    semantic_qa: str = "on"
    chat_decision_engine: str = "legacy_sqa"
    knowledge_base: KnowledgeBasePort | None = None
    disclosure_state: DisclosureState | None = None
    trace_review: TraceReviewStorePort | None = None
    trace_l2: TraceL2StorePort | None = None
    org_audience: OrgAudienceService | None = None


@dataclass(frozen=True, slots=True)
class ReadToolScope:
    tenant_id: str
    ai_user_id: str
    session_id: str
    channel: Literal["web", "cli", "api", "mock"]
    # Verified login-ticket fingerprint; compared, never logged.
    fingerprint: bytes = field(repr=False)
    im_source: AuthorizedIMContext | None = field(default=None, repr=False)

    @classmethod
    def from_session(
        cls,
        session: AuthenticatedSessionContext,
        *,
        bound_session_id: str,
        channel: Literal["web", "cli", "api", "mock"] = "web",
    ) -> ReadToolScope:
        """Derive the scope from a verified session and a binder-bound session id."""

        return cls(
            tenant_id=session.principal.org_ctx.tenant_id,
            ai_user_id=session.principal.ai_user_id,
            session_id=bound_session_id,
            channel=channel,
            fingerprint=session.fingerprint,
        )


def session_matches(scope: ReadToolScope) -> bool:
    """Whether the request's verified login is still the one the turn started with."""

    session = authenticated_session.get()
    return (
        session is not None
        and session.principal.ai_user_id == scope.ai_user_id
        and session.principal.org_ctx.tenant_id == scope.tenant_id
        and session.expires_at > datetime.now(UTC)
        and bool(scope.fingerprint)
        and compare_digest(session.fingerprint, scope.fingerprint)
    )


def _optional_str_argument(arguments: dict[str, Any], key: str) -> str | None:
    value = arguments.get(key)
    return None if value is None else str(value)


def _task_status(status: ExecutionStatus) -> TaskStatus:
    # Same mapping as the current Runtime's task status projection.
    if status == "completed":
        return "completed"
    if status == "no_capability_found":
        return "no_capability_found"
    if status == "waiting_user":
        return "waiting_user"
    return "failed"


_NOT_EXPOSED_TEXT = "该工具未在本次调用中提供，请先激活对应工具组。"
_CALL_UNKNOWN_TEXT = "当前工具调用无法定位，请重新提问。"
_SESSION_INVALID_TEXT = "当前登录会话无效。"


@dataclass(frozen=True, slots=True)
class TaskClose:
    """Terminal writes of one task: status, terminal event, evaluation, finalize."""

    task_id: str
    trace_id: str
    capability_id: str | None
    execution: ExecutionResult
    raw_execution: ExecutionResult | None = None
    verification: BusinessVerification | None = None
    # Only the turn task records response_envelope_created, once, first.
    envelope_created: bool = False
    # Value-free attributes of response_envelope_created.
    response_attributes: dict[str, Any] | None = None


def close_once(
    ledger: TurnLedger,
    deps: AgentScopeRuntimeDependencies,
    scope: ReadToolScope,
    close: TaskClose,
) -> ClosingTask:
    """Start the single bounded close of a task, or return the one already started.

    The deadline lives inside the close itself, so it holds after a waiter is
    cancelled; the module-level set keeps the close referenced until it ends.
    """

    existing = ledger.closes.get(close.task_id)
    if existing is not None:
        return existing
    progress = _CloseProgress(
        close.task_id, close.trace_id, close.capability_id or "none", monotonic(),
        allowed=frozenset(ledger.business_tools.values()),
    )
    future = asyncio.ensure_future(_bounded_m1_close(deps, scope, close, progress))
    _PENDING_CLOSES.add(future)
    future.add_done_callback(partial(_finish_close, progress))
    closing = ClosingTask(close.task_id, future)
    ledger.closes[close.task_id] = closing
    return closing


async def write_waiting_marks(
    deps: AgentScopeRuntimeDependencies,
    scope: ReadToolScope,
    task_id: str,
    trace_id: str,
    *,
    error_code: ErrorCode | None = None,
) -> None:
    """Waiting marks of a proposal, written before it may be published.

    Same order as the legacy waiting terminal: envelope event, then the
    waiting status; no terminal event, evaluation or finalize.
    """

    await deps.trace_port.record_step(
        trace_id, task_id, scope.session_id,
        tenant_id=scope.tenant_id, ai_user_id=scope.ai_user_id,
        event_type="response_envelope_created", status="ok",
    )
    await deps.task_store.update_status(task_id, "waiting_user", error_code)


async def await_close(closing: ClosingTask, remaining: float | None) -> bool:
    """Wait for a close within min(5 s, remaining turn time); never cancels it."""

    wait = _CLOSE_TIMEOUT_SECONDS if remaining is None else min(_CLOSE_TIMEOUT_SECONDS, remaining)
    try:
        await asyncio.wait_for(asyncio.shield(closing.future), wait)
    except asyncio.CancelledError:
        if not closing.future.done():
            _log_close_wait(closing.task_id, "turn_cancelled")
        raise
    except Exception:
        # Timed out or the close itself failed; _finish_close logs how it ends.
        if not closing.future.done():
            _log_close_wait(closing.task_id, "turn_budget")
        return False
    return True


async def _bounded_m1_close(
    deps: AgentScopeRuntimeDependencies,
    scope: ReadToolScope,
    close: TaskClose,
    progress: _CloseProgress,
) -> None:
    async with asyncio.timeout(_CLOSE_TIMEOUT_SECONDS):
        await _write_close(deps, scope, close, progress)


async def _write_close(
    deps: AgentScopeRuntimeDependencies,
    scope: ReadToolScope,
    close: TaskClose,
    progress: _CloseProgress,
) -> None:
    # Same order as the legacy Runtime terminal: envelope event, task status,
    # terminal event, evaluation, finalize.
    execution = close.execution
    ids = (close.trace_id, close.task_id, scope.session_id)
    if close.envelope_created:
        await deps.trace_port.record_step(
            *ids, tenant_id=scope.tenant_id, ai_user_id=scope.ai_user_id,
            event_type="response_envelope_created", status="ok",
            attributes=close.response_attributes,
        )
    status = _task_status(execution.status)
    await deps.task_store.update_status(close.task_id, status, execution.error_code)
    progress.phase = "trace_step"
    if execution.status != "waiting_user":
        completed = execution.status == "completed"
        await deps.trace_port.record_step(
            *ids, tenant_id=scope.tenant_id, ai_user_id=scope.ai_user_id,
            event_type="task_completed" if completed else "task_failed",
            status="ok" if completed else "failed",
            capability_id=close.capability_id, error_code=execution.error_code,
        )
        progress.phase = "evaluation"
        evaluation_status, attributes = terminal_evaluation_attributes(
            deps.terminal_evaluator,
            business_status=cast(TerminalBusinessStatus, execution.status),
            error_code=execution.error_code,
            capability_id=close.capability_id,
            raw_execution=close.raw_execution,
            business_verification=close.verification,
        )
        await deps.trace_port.record_step(
            *ids, tenant_id=scope.tenant_id, ai_user_id=scope.ai_user_id,
            event_type="evaluation_recorded", status=evaluation_status,
            capability_id=close.capability_id, error_code=execution.error_code,
            attributes=attributes,
        )
    progress.phase = "trace_finalize"
    await deps.trace_port.finalize_task_trace(
        *ids, tenant_id=scope.tenant_id, ai_user_id=scope.ai_user_id,
        status=(
            "ok" if status in {"completed", "waiting_user"}
            else "blocked" if status == "no_capability_found" else "failed"
        ),
        capability_id=close.capability_id, error_code=execution.error_code,
    )


@dataclass(frozen=True, slots=True)
class _CallKey:
    """What makes two calls of one tool strictly the same in a turn."""

    # Capability fingerprint in the exposure snapshot of the issuing call.
    fingerprint: str
    # Digest includes the internal summary projection when one is requested.
    args_digest: str
    effective_keys: tuple[str, ...] = ()
    page_scope: str = ""
    filters: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class ReadEvidenceDataset(EvidenceDataset):
    """Complete display facts and the primary table, never a saved workbook excerpt."""

    attempt_id: str
    projection: dict[str, Any]
    field_observations: tuple[dict[str, FieldObservation], ...]
    row_absence: FieldObservation | None
    display_meta: dict[str, Any]

    def as_temporary(self) -> ReadEvidenceDataset:
        return replace(
            self, temporary=True, display_meta={},
            permissions=replace(
                self.permissions, allow_model=False, allow_compute=False, allow_persist=False,
            ),
        )


class TurnReadEvidence:
    """Shared by the turn's executors. Settlement drains or discards pending writes."""

    def __init__(
        self, scope: ReadToolScope, turn_id: str, *, single_day: str | None = None,
    ) -> None:
        self.owner = scope.tenant_id, scope.ai_user_id, scope.session_id, turn_id
        self.store = self._empty_store()
        self.single_day = single_day
        self.by_task: dict[str, EvidenceRecord] = {}
        self.pending_skill_records: list[RecordCall] = []
        self.pending_snapshots: list[Snapshot] = []

    def _empty_store(self) -> TurnEvidenceStore:
        tenant, user, session, turn = self.owner
        return TurnEvidenceStore(
            tenant_id=tenant, ai_user_id=user, session_id=session, turn_id=turn,
        )

    def restrict(self) -> None:
        # A later batch introduced a person lookup. Retire the previous IDs and
        # synchronously replace both lookup paths under the same turn owner.
        self.store = self._empty_store()
        for task_id, record in self.by_task.items():
            self.add(task_id, cast(ReadEvidenceDataset, record.dataset).as_temporary())
        self.take_pending(persist=False)

    def add(self, task_id: str, dataset: ReadEvidenceDataset) -> None:
        tenant, user, session, turn = self.owner
        self.by_task[task_id] = self.store.get(
            self.store.add(dataset), tenant_id=tenant, ai_user_id=user, session_id=session,
            turn_id=turn, source=dataset.source, scope=dataset.scope, version=dataset.version,
        )

    def take_pending(
        self, *, persist: bool,
    ) -> tuple[list[RecordCall], list[Snapshot]]:
        records, snapshots = self.pending_skill_records, self.pending_snapshots
        self.pending_skill_records, self.pending_snapshots = [], []
        return (records, snapshots) if persist else ([], [])

    def admit_day(self, capability_id: str, arguments: dict[str, Any]) -> bool:
        # An as-of date can select a whole month or week. Only accept a
        # day filter actually supported by the source.
        spec = DEFAULT_REGISTRY.get(capability_id)
        if spec is None or capability_id == "zhzx.get_duty_roster":
            return False
        if {"as_of_date", "effective_month"} & arguments.keys() or any(
            key.startswith("compare_") for key in arguments
        ):
            return False
        if capability_id == "erp.get_duty" and arguments.get("mode") != "today":
            return False
        if capability_id == "erp.search_stage_targets" and (
            arguments.get("measure_days") != 0 or arguments.get("keyword")
        ):
            return False
        day = arguments.get("date")
        if "date_from" in arguments or "date_to" in arguments:
            if (
                not {"date_from", "date_to"}.issubset(spec.time.parameters)
                or "date" in arguments or arguments.get("date_from") != arguments.get("date_to")
            ):
                return False
            day = arguments.get("date_from")
        elif "date" not in spec.time.parameters:
            return False
        if not isinstance(day, str):
            return False
        try:
            if date.fromisoformat(day).isoformat() != day:
                return False
        except ValueError:
            return False
        if self.single_day is None:
            self.single_day = day
        return self.single_day == day


def _daily_compute_row(row: dict[str, Any]) -> dict[str, Any]:
    # The table engine reserves "unit" for measurement units. Here it names
    # a business object; the unchanged source row remains in projection.
    result = dict(row)
    unit = result.pop("unit", None)
    result["observed_at"] = row.get("date")
    basis = (row.get("row_level"), row.get("period"))
    result["basis"] = canonical_json(basis)
    if unit or row.get("prison"):
        result["object_id"] = canonical_json((row.get("prison"), unit, *basis))
    return result


def _summary_only(capability_id: str) -> bool:
    return capability_id in LOCAL_READS and capability_id not in LOCAL_READ_OUTPUT_SCHEMAS


def shanghai_timestamp(value: str | None) -> str | None:
    """Localize only offset-aware instants, leaving business dates and labels intact."""
    if not value:
        return value
    try:
        instant = datetime.fromisoformat(value)
    except ValueError:
        return value
    return instant.astimezone(ZoneInfo("Asia/Shanghai")).isoformat() if instant.tzinfo else value


def _read_evidence(
    capability: CapabilitySpec, projection: dict[str, Any], sink: EvidenceSink,
    *, temporary: bool, confirmed: dict[str, Any], strict_provenance: bool = False,
) -> ReadEvidenceDataset:
    capability_id = capability.capability_id
    exposure = exposure_for(capability_id)
    model_allowed = exposure.allow_model and not temporary
    summary_only = _summary_only(capability_id)
    if summary_only:
        sink.gaps.append("来源未提供可验证的明细投影，本轮证据仅含摘要和读取状态。")
    payload = projection.get("data") if capability_id in LOCAL_READS else projection
    if strict_provenance and capability_id == "zhzx.get_situation" and isinstance(payload, dict):
        payload = {k: v for k, v in payload.items() if k != "data_level"}
    proof = sink.coverage
    paging = projection.get("coverage") or {}
    if isinstance(paging, dict) and (
        paging.get("has_more") is True or paging.get("truncated") is True
        or isinstance(paging.get("page"), int) and paging["page"] > 1
    ):
        proof = replace(proof, raw_row_coverage="partial_paginated")
    rows: tuple[dict[str, Any], ...] = ()
    observations: tuple[dict[str, FieldObservation], ...] = ()
    daily = capability_id == "zhzx.list_daily_reports"
    if isinstance(payload, dict):
        if daily:
            fields = effective_output_schema(capability)["properties"]["data"]["properties"][
                "items"
            ]["items"]["properties"]
            items = payload.get("items", [])
            observations = tuple({
                key: classify_field_observation(item[key]) if key in item
                else classify_field_observation()
                for key in fields
            } for item in items)
            if items:
                proof = replace(
                    proof, field_return="complete" if all(
                        fields.keys() <= item.keys() for item in items
                    ) else "partial",
                )
            rows = tuple(_daily_compute_row(item) for item in items)
        elif isinstance(payload.get("items"), list):
            rows = tuple(item for item in payload["items"] if isinstance(item, dict))
        else:
            rows = next((tuple(items) for _, items in _dataset_paths(payload) if items), ())
    tables: dict[str, tuple[dict[str, Any], ...]] = {}
    summary_fields: dict[str, frozenset[str]] = {}
    if strict_provenance and model_allowed and exposure.allow_facts and isinstance(payload, dict):
        tables = {path: tuple(items) for path, items in _dataset_paths(payload)}
        if daily:
            tables["items"] = rows
            if proof.summary_coverage == "complete" and tables.get("daily_totals"):
                # Only these two measures come from the dashboard. Other columns
                # (including unit_count) still depend on the raw daily rows.
                summary_fields["daily_totals"] = frozenset({"registered", "in_custody"})
        elif capability_id in {
            "tijian.get_stats", "tijian.get_event", "menjin.list_gates", "menjin.get_stats",
        } and not paging:
            # These validated responses contain whole statistical tables, not page excerpts.
            proof = replace(proof, raw_row_coverage="complete", field_return="complete")
        elif capability_id == "work.list_assigned":
            # The separate OA preview is never a whole table, even for a complete work list.
            tables.pop("oa_recent", None)
            rows = tables.get("handling", ())
            total = paging.get("total")
            if (
                paging.get("has_more") is False and paging.get("truncated") is False
                and total is not None and total == paging.get("returned_count")
                and "handling" in tables and all("count" in row for row in rows)
                and sum(row["count"] for row in rows) == total
            ):
                proof = replace(
                    proof, raw_row_coverage="complete", field_return="complete",
                    summary_coverage="complete",
                )
        elif capability_id.startswith("erp.") and "items" in tables and paging:
            complete = (
                paging.get("page") == 1 and paging.get("has_more") is False
                and not paging.get("truncated") and paging.get("total") == len(rows)
                and paging.get("returned_count") == len(rows)
            )
            proof = replace(
                proof, raw_row_coverage="complete" if complete else "partial_paginated",
                field_return="complete",
            )
    meta: dict[str, Any] = {"coverage_4d": asdict(proof)}
    if exposure.allow_card and not temporary and observations:
        meta["field_observations"] = [
            {
                key: {"kind": obs.kind} if obs.kind == "field_missing_or_invisible"
                else {"kind": obs.kind, "value": obs.value}
                for key, obs in row.items()
            }
            for row in observations
        ]
    if sink.row_absence is not None:
        meta["row_absence"] = sink.row_absence.kind
    if sink.match_mode is not None:
        meta["match_mode"] = sink.match_mode
    if sink.summary_confirmed_scope:
        meta["summary_confirmed_scope"] = sink.summary_confirmed_scope
    if confirmed:
        meta["source_confirmed_scope"] = confirmed
        differences = sorted(
            key for key in confirmed.keys() & sink.requested.keys()
            if sink.requested[key] != confirmed[key]
        )
        if differences:
            meta["parameter_differences"] = differences
    if sink.gaps:
        meta["gaps"] = sanitize_response_data(sink.gaps)
    return ReadEvidenceDataset(
        source=capability_id, version=capability.version,
        scope=sha256(canonical_json([sink.requested, confirmed]).encode()).hexdigest(),
        rows=rows, tables=tables, summary_fields=summary_fields,
        coverage_4d=proof, provenance=tuple(sink.provenance),
        permissions=EvidencePermissions(
            allow_read=True, allow_model=model_allowed,
            allow_compute=model_allowed and exposure.allow_facts and not summary_only,
            allow_display=exposure.allow_card,
            allow_persist=exposure.allow_history and not temporary and not summary_only,
        ),
        temporary=temporary, measure_kind="stock" if daily else "unknown",
        gaps=tuple(sink.gaps), attempt_id=sink.attempt_id, projection=projection,
        field_observations=observations, row_absence=sink.row_absence,
        display_meta=meta if exposure.allow_card and not temporary else {},
    )


@dataclass(frozen=True, slots=True)
class _TaskOutcome:
    execution: ExecutionResult
    raw_execution: ExecutionResult
    verification: BusinessVerification | None
    envelope: ResponseEnvelope
    text: str
    evidence: ReadEvidenceDataset | None = field(default=None, repr=False)
    snapshots: tuple[Snapshot, ...] = field(default=(), repr=False)


class ToolExecutor:
    """Run one business tool of the M1 catalog on the turn task or its own task.

    The first call that passes every pre-check claims the turn task (attach);
    the runtime closes that task. Every later call creates, runs and closes
    its own task (own). Results go to the turn ledger; the runtime summarizes.
    """

    def __init__(
        self,
        scope: ReadToolScope,
        deps: AgentScopeRuntimeDependencies,
        ledger: TurnLedger,
        binding: CandidateBinding,
        name: str,
        limits: TurnLimits,
        *,
        turn_evidence: TurnReadEvidence | None = None,
        strict_provenance: bool = False,
        strict_single_day: bool = False,
        defer_side_effects: bool = False,
    ) -> None:
        self._scope = scope
        self._deps = deps
        self._ledger = ledger
        self._binding = binding
        # The type the registry must still report: query, or a read workflow.
        self.capability_type = binding.capability_type
        self._name = name
        self._limits = limits
        self._allowed = frozenset(ledger.business_tools.values())
        self.turn_evidence = turn_evidence or TurnReadEvidence(scope, ledger.turn_id)
        if self.turn_evidence.owner != (
            scope.tenant_id, scope.ai_user_id, scope.session_id, ledger.turn_id,
        ):
            raise PermissionError("evidence_scope_mismatch")
        self._strict_provenance = strict_provenance
        self._strict_single_day = strict_single_day
        self._defer_side_effects = defer_side_effects

    async def run(self, _agent_state: AgentState, **arguments: Any) -> ToolChunk:
        ledger = self._ledger
        if tool_halt_reason(_agent_state) is not None:
            # A consequence of an earlier failure or terminal; not recorded again.
            self._log("halted", "tool_use_halted", 0.0)
            return _chunk(_HALTED_TEXT, error_code="tool_use_halted")
        call_id = current_tool_call_id.get()
        snapshot = ledger.snapshot_for(call_id)
        if call_id is None or snapshot is None:
            return self._reject(call_id or "none", "internal_error", _CALL_UNKNOWN_TEXT)
        if self._name not in snapshot.capability_fingerprints:
            # Activated and called in the same response: the framework allows
            # it, but the model never saw this tool. A discovery error.
            self._log("not_exposed", "tool_not_exposed", 0.0)
            return _chunk(_NOT_EXPOSED_TEXT, error_code="tool_not_exposed")
        source = ledger.read_sources.get(self._name)
        if source is None:
            return await self._run_read(_agent_state, call_id, snapshot, arguments)
        request = chat_read_request.get()
        if request is not None and not await request.active():
            return self._reject(call_id, "chat_session_invalid", _SESSION_INVALID_TEXT)
        return await self._run_read(_agent_state, call_id, snapshot, arguments, source=source)

    async def supplement_custody(
        self, state: AgentState, snapshot: CallSnapshot, missing: tuple[str, ...],
    ) -> None:
        arguments = {"metric_key": missing[0]} if len(missing) == 1 else {}
        await self.rule_read(state, snapshot, "zhzx", arguments)

    async def rule_read(
        self, state: AgentState, snapshot: CallSnapshot, domain: str, arguments: dict[str, Any],
    ) -> None:
        """One rule-driven read using a real exposure, never a model tool call."""
        ledger = self._ledger
        request = chat_read_request.get()
        if request is None or not await request.active():
            raise ChatReadCancelled("chat_session_invalid")
        source = ledger.read_sources[self._name]
        call_id = f"rule:{uuid4()}"
        ledger.supplement = (call_id, snapshot)
        if ledger.semantic_turn:
            ledger.question_refs[call_id] = tuple(
                n.id for n in ledger.semantic_turn.executable if domain in n.domains
            )
        ledger.admit_branch(call_id)
        ledger.selected_sources.setdefault(source, None)
        token = current_tool_call_id.set(call_id)
        try:
            await self._run_read(state, call_id, snapshot, arguments, source=source)
        finally:
            current_tool_call_id.reset(token)

    async def _run_read(
        self, state: AgentState, call_id: str, snapshot: CallSnapshot,
        arguments: dict[str, Any], *, source: str | None = None,
    ) -> ToolChunk:
        ledger = self._ledger
        request = chat_read_request.get()
        if request is not None and source == "tijian":
            request.used_tijian = True
        if request is not None and request.card_context is not None and ledger.supplement is None:
            if self._binding.capability_id in request.card_capabilities:
                arguments = self._card_arguments(arguments, request.card_context.model_dump())
        goals = ledger.goals
        effective_keys: tuple[str, ...] = ()
        if (
            not self._strict_provenance
            and self._binding.capability_id == zhyw.SUMMARY.capability_id
            and ledger.supplement is None
            and goals is not None and goals.clarify is None
            and not (ledger.semantic_turn and "metric_key" in arguments and len(goals.summary) > 1)
        ):
            effective_keys = zhyw.project_summary(
                arguments, goals.summary or goals.background_keys, share=goals.share,
            )
        identity = (arguments, effective_keys) if effective_keys else arguments
        spec = DEFAULT_REGISTRY.get(self._binding.capability_id) if ledger.semantic_turn else None
        # Keep only a non-page fingerprint and filter names, never the argument payload.
        selectors = {k: v for k, v in arguments.items() if k != "page"} if spec else {}
        call = _CallKey(
            snapshot.capability_fingerprints[self._name],
            sha256(canonical_json(identity).encode("utf-8")).hexdigest(),
            effective_keys,
            sha256(canonical_json(selectors).encode()).hexdigest()
            if spec and not spec.time.date_field else "",
            tuple(k for k in selectors if selectors[k] not in (None, "", False))
            if spec else (),
        )
        call_lock = ledger.call_locks.setdefault(
            (call.fingerprint, call.args_digest), asyncio.Lock(),
        )
        capacity = 4 if source in _CONCURRENT_READ_SOURCES else 1
        source_slot = (
            ledger.read_locks.setdefault(source, asyncio.Semaphore(capacity))
            if source is not None else nullcontext()
        )
        async with call_lock, source_slot:
            previous = next((
                item for item in ledger.executions if item.execution.status == "completed"
                and item.capability_id == self._binding.capability_id
                and item.exposed_fingerprint == call.fingerprint
                and item.args_digest == call.args_digest
            ), None)
            if previous is not None:
                if ledger.semantic_turn and set(ledger.question_refs.get(call_id, ())).difference(
                    q for cid, read in ledger.physical_reads.items() if read is previous
                    for q in ledger.question_refs[cid]
                ):
                    ledger.link_read(call_id, previous)
                    return _chunk(
                        ledger.read_summaries[previous.task_id], error_code=None,
                        task_id=previous.task_id,
                    )
                # Strictly the same arguments already completed in this turn:
                # a stop signal for the model; no task, no budget, no failure.
                self._log("duplicate", "duplicate_success_call", 0.0)
                if ledger.semantic_turn:
                    key = (previous.capability_id, call.args_digest)
                    ledger.duplicate_successes[key] = ledger.duplicate_successes.get(key, 0) + 1
                    if ledger.duplicate_successes[key] >= 2:
                        ledger.duplicate_limit = True
                        return _chunk(
                            "同参数已有真实结果，禁止重查。请总结已有结果，空结果和缺项如实说明。",
                            error_code="duplicate_success_limit",
                        )
                return _chunk(_DUPLICATE_TEXT, error_code="duplicate_success_call")
            if not reserve_tool_execution(
                state, self._limits,
                compound_read=(
                    ledger.compound_read and ledger.batch_read_source(self._name) is not None
                ),
            ):
                return self._reject(call_id, "tool_execution_budget_exceeded", _HALTED_TEXT)
            if not self._session_matches():
                return self._reject(call_id, "internal_error", _SESSION_INVALID_TEXT)
            if source is not None and request is not None:
                branch_id = ledger.branch_id(call_id)
                await request.emit("reading", branch_id=branch_id, source=source, status="running")
                # Read branches own their query tasks. The turn task stays available
                # for an ordinary confirmation proposal after the reads.
                chunk = await self._own(state, call_id, snapshot, arguments, call)
                item = next(
                    (item for item in reversed(ledger.executions) if item.call_id == call_id), None
                )
                status = item.execution.status if item is not None else "failed"
                await request.emit("settled", branch_id=branch_id, source=source, status=status)
                return chunk
            # Claimed synchronously, with no await since the check.
            if not ledger.turn_task_claimed:
                ledger.turn_task_claimed = True
                return await self._attach(state, call_id, snapshot, arguments, call)
            return await self._own(state, call_id, snapshot, arguments, call)

    def _card_arguments(self, supplied: dict[str, Any], card: dict[str, Any]) -> dict[str, Any]:
        definition = LOCAL_READS.get(self._binding.capability_id)
        if definition is None:
            return supplied
        properties = definition.spec.input_schema["properties"]
        arguments = dict(supplied)
        if self._ledger.semantic_turn and "dept" in properties and card.get("dept"):
            arguments.setdefault("dept", card["dept"])
        metric = card.get("metric")
        goals = self._ledger.goals
        if (
            self._binding.capability_id == "zhyw.get_summary" and goals
            and (goals.custody or goals.summary and goals.summary != (metric,))
        ):
            metric = None
        values = (
            ("metric_key", metric), ("page", card.get("page")),
            ("date", card.get("date") if not {"date_from", "date_to"} & arguments.keys() else None),
            ("event_id", card.get("event_id")),
            ("range" if "range" in properties else "period", card.get("period")),
        )
        for name, value in values:
            if value is not None and name in properties:
                arguments.setdefault(name, value)
        if (
            "gate_id" in properties and card.get("gate_id") is not None
            and "gate_name" not in arguments and arguments.get("all_gates") is not True
        ):
            arguments.setdefault("gate_id", card["gate_id"])
        return arguments

    async def run_claimed(
        self,
        state: AgentState,
        call_id: str,
        snapshot: CallSnapshot,
        arguments: dict[str, Any],
    ) -> ToolChunk:
        """Run a call the caller already checked and claimed the turn task for."""

        call = _CallKey(
            snapshot.capability_fingerprints[self._name],
            sha256(canonical_json(arguments).encode("utf-8")).hexdigest(),
        )
        return await self._attach(state, call_id, snapshot, arguments, call)

    async def _stage_card(
        self,
        task_id: str,
        trace_id: str,
        response_id: str,
        capability: CapabilitySpec,
        arguments: dict[str, Any],
        execution: ExecutionResult,
        manifest: TaskVersionBindingManifest,
        snapshot: CallSnapshot,
        projection: ProjectionContractSnapshot,
    ) -> tuple[str, ExecutionResult, ConfirmationPreview | None]:
        """Response id, execution and confirmation card of a result; reads have no card."""

        return response_id, execution, None

    def _reject(self, call_id: str, error_code: str, text: str) -> ToolChunk:
        self._ledger.record_pre_exec(call_id, self._name, error_code, "execution_rejected")
        self._log("rejected", error_code, 0.0)
        return _chunk(text, error_code=error_code)

    def _session_matches(self) -> bool:
        return session_matches(self._scope)

    async def _attach(
        self,
        state: AgentState,
        call_id: str,
        snapshot: CallSnapshot,
        arguments: dict[str, Any],
        call: _CallKey,
    ) -> ToolChunk:
        scope, deps, ledger = self._scope, self._deps, self._ledger
        binding = self._binding
        started = monotonic()
        attributes: dict[str, Any] = {
            "result": "valid",
            "match": "capability",
            "intent_fingerprint": sha256(binding.capability_id.encode("utf-8")).hexdigest(),
            **ledger.catalog_attributes,
        }
        if binding.target_system is not None:
            attributes["target_system"] = binding.target_system
        attributes["capability_type"] = binding.capability_type
        # The SDK would hand str(exc) to the model; the runtime closes the
        # turn task on every exit, including cancellation.
        try:
            await deps.trace_port.record_step(
                ledger.trace_id, ledger.task_id, scope.session_id,
                tenant_id=scope.tenant_id, ai_user_id=scope.ai_user_id,
                event_type="intent_parsed", status="ok", attributes=attributes,
            )
            outcome = await self._run_with_read_deadline(
                ledger.task_id, ledger.trace_id, ledger.response_id, snapshot, arguments,
                call.effective_keys,
            )
        except Exception:
            ledger.failures.append(
                LedgerFailure("execution", call_id, self._name, "internal_error")
            )
            self._log("failed", "internal_error", started, task_id=ledger.task_id)
            return _chunk(_READ_FAILED_TEXT, error_code="internal_error", task_id=ledger.task_id)
        await self._record_for_user_skill(arguments, outcome)
        return self._record(state, call_id, call, "attach", ledger.task_id, outcome, started)

    async def _own(
        self,
        state: AgentState,
        call_id: str,
        snapshot: CallSnapshot,
        arguments: dict[str, Any],
        call: _CallKey,
    ) -> ToolChunk:
        # Every await from task creation to terminal close sits inside this
        # boundary. The task id exists before the create call, so every exit
        # closes it: a create that never committed fails safely in the close.
        scope, deps, ledger = self._scope, self._deps, self._ledger
        capability_id = self._binding.capability_id
        task_id, trace_id = str(uuid4()), str(uuid4())
        started = monotonic()
        outcome: _TaskOutcome | None = None
        try:
            await deps.task_store.create_task(
                TaskRecord(
                    task_id=task_id,
                    session_id=scope.session_id,
                    ai_user_id=scope.ai_user_id,
                    tenant_id=scope.tenant_id,
                    status="running",
                    trace_id=trace_id,
                    capability_id=capability_id,
                )
            )
            await deps.trace_port.start_task_trace(
                trace_id, task_id, scope.session_id,
                tenant_id=scope.tenant_id, ai_user_id=scope.ai_user_id,
            )
            await deps.trace_port.record_step(
                trace_id, task_id, scope.session_id,
                tenant_id=scope.tenant_id, ai_user_id=scope.ai_user_id,
                event_type="task_created", status="ok",
                attributes={
                    "turn_task_id": ledger.task_id, "turn_id": current_turn_id(),
                    **({"read_rule": "erp_directory" if capability_id.startswith("erp.")
                        else "missing_custody"} if ledger.supplement else {}),
                },
            )
            outcome = await self._run_with_read_deadline(
                task_id, trace_id, str(uuid4()), snapshot, arguments, call.effective_keys,
            )
        except asyncio.CancelledError:
            execution = outcome.execution if outcome else _failed("internal_error", trace_id)
            closing = close_once(
                ledger, deps, scope, TaskClose(task_id, trace_id, capability_id, execution)
            )
            await await_close(closing, turn_seconds_remaining())
            self._log("cancelled", "internal_error", started, task_id=task_id, trace_id=trace_id)
            raise
        except Exception:
            outcome = None
        if outcome is None:
            outcome = self._failed_outcome(task_id, trace_id, str(uuid4()), "internal_error",
                                           _READ_FAILED_TEXT)
        closing = close_once(
            ledger, deps, scope,
            TaskClose(
                task_id, trace_id, capability_id, outcome.execution,
                raw_execution=outcome.raw_execution, verification=outcome.verification,
            ),
        )
        if not await await_close(closing, turn_seconds_remaining()):
            # A failed terminal write is reported as a failure, never as success.
            outcome = self._failed_outcome(
                task_id, trace_id, outcome.envelope.response_id, "internal_error",
                _READ_FAILED_TEXT,
            )
        if ledger.supplement is None:
            await self._record_for_user_skill(arguments, outcome)
        return self._record(
            state, call_id, call, "own", task_id, outcome, started, trace_id=trace_id
        )

    async def _record_for_user_skill(
        self, arguments: dict[str, Any], outcome: _TaskOutcome
    ) -> None:
        """Keep a completed ordinary-chat read for a later save; never affects the call."""

        service, scope = self._deps.user_skills, self._scope
        request = chat_read_request.get()
        if (
            service is None or scope.im_source is not None
            or request is not None and request.record_blocked
            or not exposure_for(self._binding.capability_id).allow_skill
        ):
            return
        data = outcome.envelope.data
        binding = self._binding
        temporary = source_retention(binding.capability_id) == "temporary"
        if (
            self._defer_side_effects and binding.capability_id == "desk.list_memos"
            and request is not None and request.selected_memo is not None
        ):
            return
        if temporary and binding.capability_id not in LOCAL_READS:
            if request is not None:
                for name in temporary_argument_redactions(arguments, ()):
                    request.ephemeral_sensitive_values.update(private_strings(arguments[name]))
            return
        failed = outcome.execution.status != "completed" or not isinstance(data, dict)
        if temporary and failed and request is not None:
            request.ephemeral_sensitive_values.update(private_strings(arguments))
        reason: RecordExclusion | None = None
        if binding.capability_id.startswith(("zulip.", "emobile.")):
            reason = "im_source"
        elif "cursor" in arguments:
            reason = "cursor_paging"
        elif failed:
            reason = "query_failed"
        record_data = (
            {key: value for key, value in source_display_data(data).items() if key != "actions"}
            if reason is None else {}
        )
        call = RecordCall(
            current_turn_id(), binding.capability_id, binding.capability_type, binding.fingerprint,
            arguments if reason is None else {}, record_data,
            reason_code=reason,
        )
        if self._defer_side_effects:
            if not temporary and not (request and request.temporary):
                self.turn_evidence.pending_skill_records.append(call)
        elif request is not None:
            request.pending_skill_records.append(call)
        else:
            try:
                await service.record_calls((scope.tenant_id, scope.ai_user_id, scope.session_id),
                                           [call])
            except Exception as exc:
                _TOOL_LOGGER.info("user_skill.record_failed error=%s", type(exc).__name__)

    def _record(
        self,
        state: AgentState,
        call_id: str,
        call: _CallKey,
        mode: ExecutionMode,
        task_id: str,
        outcome: _TaskOutcome,
        started: float,
        *,
        trace_id: str = "none",
    ) -> ToolChunk:
        ledger, execution = self._ledger, outcome.execution
        index = len(ledger.executions)
        completed = execution.status == "completed"
        if completed and outcome.evidence is not None:
            evidence = outcome.evidence
            if ledger.person_lookup:
                evidence = evidence.as_temporary()
            elif not evidence.temporary:
                ledger.unrestricted_evidence.add(self.turn_evidence)
                self.turn_evidence.pending_snapshots.extend(outcome.snapshots)
            self.turn_evidence.add(task_id, evidence)
        ledger.executions.append(
            LedgerExecution(
                task_id=task_id,
                mode=mode,
                capability_id=self._binding.capability_id,
                execution=execution,
                envelope=outcome.envelope,
                raw_execution=outcome.raw_execution,
                verification=outcome.verification,
                projected=outcome.envelope.data if completed else None,
                args_digest=call.args_digest,
                page_scope=call.page_scope, filters=call.filters,
                exposed_fingerprint=call.fingerprint,
                call_id=call_id, branch_id=ledger.read_call_order.get(call_id),
                capability_version=self._binding.version,
                read_at=datetime.now(UTC).isoformat(),
            )
        )
        self._log(execution.status, execution.error_code or "none", started,
                  task_id=task_id, trace_id=trace_id)
        if ledger.semantic_turn:
            ledger.link_read(call_id, ledger.executions[index])
            if completed:
                ledger.read_summaries[task_id] = outcome.text
        if self._strict_provenance and self._binding.capability_id in LOCAL_READS:
            # The validated view carries the source-specific reason, distinct from gateway status.
            source_code = (outcome.envelope.data or {}).get("error_code")
            if source_code:
                return _chunk(outcome.text, error_code=source_code, task_id=task_id)
        if completed:
            return _chunk(outcome.text, error_code=None, task_id=task_id)
        code = execution.error_code or execution.status
        request = chat_read_request.get()
        if self._name in ledger.read_sources and (request is None or not request.invalidated):
            # Independent failures are represented by this retained branch. A
            # lone legacy OA binding still renders its fixed card on settlement.
            if (
                self._binding.capability_id not in LOCAL_READS
                and not ledger.compound_read and execution.status == "binding_required"
                and ledger.terminal is None and len(ledger.selected_sources) <= 1
            ):
                ledger.terminal = BindingCard(index)
            return _chunk(outcome.text, error_code=code, task_id=task_id)
        ledger.failures.append(LedgerFailure("execution", call_id, self._name, code, index))
        if execution.status == "binding_required" and ledger.terminal is None:
            # The binding card ends the turn: no further model reasoning.
            ledger.terminal = BindingCard(index)
            halt_tool_use(state, "turn_terminal")
        return _chunk(outcome.text, error_code=code, task_id=task_id)

    def _failed_outcome(
        self,
        task_id: str,
        trace_id: str,
        response_id: str,
        error_code: ErrorCode,
        text: str,
    ) -> _TaskOutcome:
        execution = (
            ExecutionResult(status="timeout", error_code=error_code, trace_id=trace_id)
            if error_code == "adapter_timeout" else _failed(error_code, trace_id)
        )
        envelope = self._deps.orchestration.build_response(
            context=self._context(response_id, task_id, trace_id),
            execution=execution,
            projection=None,
        )
        return _TaskOutcome(execution, execution, None, envelope, text)

    def _context(self, response_id: str, task_id: str, trace_id: str) -> AgentResponseContext:
        return AgentResponseContext(
            response_id=response_id, task_id=task_id, session_id=self._scope.session_id,
            trace_id=trace_id, capability_id=self._binding.capability_id,
        )

    async def _run_with_read_deadline(
        self, task_id: str, trace_id: str, response_id: str, snapshot: CallSnapshot,
        arguments: dict[str, Any], effective_keys: tuple[str, ...],
    ) -> _TaskOutcome:
        remaining = turn_seconds_remaining()
        if self._name not in self._ledger.read_sources or remaining is None:
            return await self._run_task(
                task_id, trace_id, response_id, snapshot, arguments, effective_keys,
            )
        # Settle the source's task and ledger before the work deadline cancels the batch.
        try:
            async with asyncio.timeout(max(0.0, remaining - min(1.0, remaining / 5))):
                return await self._run_task(
                    task_id, trace_id, response_id, snapshot, arguments, effective_keys,
                )
        except TimeoutError:
            return self._failed_outcome(
                task_id, trace_id, response_id, "adapter_timeout", "来源查询超时。",
            )

    async def _run_task(
        self,
        task_id: str,
        trace_id: str,
        response_id: str,
        snapshot: CallSnapshot,
        arguments: dict[str, Any],
        effective_keys: tuple[str, ...],
    ) -> _TaskOutcome:
        # Neither mode records response_envelope_created or closes here.
        scope, deps = self._scope, self._deps
        capability_id = self._binding.capability_id
        selection = await deps.orchestration.select_capability(
            capability_id=capability_id, target_system=None, capability_type=None
        )
        if (
            selection is None
            or selection.rule != "exact_id"
            or selection.capability.type != self.capability_type
            or not _matches_binding(selection.capability, self._binding)
            or capability_fingerprint(selection.capability)
            != snapshot.capability_fingerprints[self._name]
        ):
            return self._failed_outcome(
                task_id, trace_id, response_id, "capability_candidate_stale",
                "能力定义已变化，请重新提问。",
            )
        capability = selection.capability.model_copy(deep=True)
        projection = ProjectionContractSnapshot.from_capability(capability)
        try:
            resolved = await deps.orchestration.resolve_task_version_bindings(
                capability=capability, intent_version_binding=snapshot.binding
            )
            manifest = build_task_version_binding_manifest(
                task_id=task_id, bindings=resolved.bindings, locked_at=datetime.now(UTC)
            )
            # A workflow projects through its workflow binding, as in the legacy Runtime.
            resource_type = "workflow" if capability.type == "workflow" else "tool"
            matching = tuple(
                binding for binding in manifest.bindings
                if binding.resource_type == resource_type and binding.resource_id == capability_id
            )
            if not projection.matches(capability) or matching != (resolved.projection_binding,):
                raise VersionBindingMismatchError("projection binding differs from capability")
            await deps.human_gate.bind_task(manifest)
        except (HumanGateConflictError, VersionBindingMismatchError, ValueError):
            return self._failed_outcome(
                task_id, trace_id, response_id, "internal_error", "版本绑定失败。"
            )
        await deps.task_store.append_event(
            task_id,
            TaskEventRecord(
                event_id=str(uuid4()),
                task_id=task_id,
                event_type="capability_selected",
                timestamp=datetime.now(UTC),
                payload={"capability_id": capability_id, "selection_rule": "exact_id"},
            ),
        )
        await deps.trace_port.record_step(
            trace_id, task_id, scope.session_id,
            tenant_id=scope.tenant_id, ai_user_id=scope.ai_user_id,
            event_type="capability_selected", status="ok", capability_id=capability_id,
            attributes={
                "intent_fingerprint": sha256(capability_id.encode("utf-8")).hexdigest(),
                "selection_rule": "exact_id",
            },
        )
        request_context = RequestOrgContext(
            request_id=trace_id,
            channel=scope.channel,
            tenant_id=scope.tenant_id,
            account_set_id=_optional_str_argument(arguments, "account_set_id"),
            resource_scope=_optional_str_argument(arguments, "resource_scope"),
            device_domain_id=_optional_str_argument(arguments, "device_domain_id"),
        )
        current_request = chat_read_request.get()
        if current_request is not None and not await current_request.active():
            return self._failed_outcome(
                task_id, trace_id, response_id, "policy_denied", _SESSION_INVALID_TEXT,
            )
        ref_binding = None
        continuation = current_request.continuation if current_request is not None else None
        if (continuation is not None and current_request is not None
                and current_request.consumed_continuation_reference is not None):
            # Claiming a reference already rechecked the live binding just before this read.
            ref_binding = continuation.binding_version
        elif (
            current_request is not None and current_request.continuations is not None
            and (capability_id in LOCAL_READS or mcp_paging_service(capability_id))
        ):
            try:
                ref_binding = await current_request.continuations.binding_version(
                    current_request.login, capability_id,
                )
            except SourceContinuationUnavailable:
                # The source gateway still authorizes the current read. No pager is issued.
                pass
        if continuation is not None and continuation.binding_version != ref_binding:
            return self._failed_outcome(
                task_id, trace_id, response_id, "capability_candidate_stale",
                "来源绑定已改变，请重新查询。",
            )
        sink = None
        if capability.type == "query" or capability_id in READ_WORKFLOW_IDS:
            if (
                self._strict_single_day and capability_id.startswith(("zhzx.", "erp."))
                and not self.turn_evidence.admit_day(capability_id, arguments)
            ):
                return self._failed_outcome(
                    task_id, trace_id, response_id, "invalid_arguments",
                    "本轮限定单日，只能查询指定日期。",
                )
            attempt = trace_attempt.get()
            sink = EvidenceSink(
                attempt_id=attempt.attempt_id if attempt else uuid4().hex,
                requested=copy.deepcopy(arguments), strict_single_day=self._strict_single_day,
            )
        try:
            if scope.im_source is not None:
                source_session = authenticated_session.get()
                if source_session is None or not session_matches(scope):
                    raise IMContextError("im_session_revoked", 401)
                if (capability.capability_id != "oa.list_pending_workflows"
                        or capability.type != "query" or capability.target_system != "oa"
                        or capability.execution_identity != "user_delegated"):
                    raise IMContextError("im_capability_not_read_only", 403)
                await scope.im_source.authority.check_session(
                    source_session.principal, scope.session_id,
                )
            token = evidence_attempt.set(sink)
            try:
                execution = await deps.orchestration.execute_capability(
                    task_id=task_id,
                    session_id=scope.session_id,
                    ai_user_id=scope.ai_user_id,
                    capability=capability,
                    arguments=arguments,
                    request_context=request_context,
                )
            finally:
                evidence_attempt.reset(token)
        except VersionBindingMismatchError:
            execution = _failed("internal_error", trace_id)
        if current_request is not None and not await current_request.active():
            return self._failed_outcome(
                task_id, trace_id, response_id, "policy_denied", _SESSION_INVALID_TEXT,
            )
        if (
            ref_binding is not None and current_request is not None
            and current_request.continuations is not None
        ):
            try:
                live_binding = await current_request.continuations.binding_version(
                    current_request.login, capability_id,
                )
            except SourceContinuationUnavailable:
                return self._failed_outcome(
                    task_id, trace_id, response_id, "adapter_error",
                    "暂时无法复验来源绑定，请稍后重试。",
                )
            if live_binding != ref_binding:
                return self._failed_outcome(
                    task_id, trace_id, response_id, "capability_candidate_stale",
                    "来源绑定已改变，请重新查询。",
                )
        response_id, execution, confirmation = await self._stage_card(
            task_id, trace_id, response_id, capability, arguments, execution, manifest,
            snapshot, projection,
        )
        raw_execution = execution
        execution, verification = evaluate_required_postconditions(
            execution,
            scope=EvaluationScope(
                task_id, trace_id, scope.session_id, scope.tenant_id, scope.ai_user_id
            ),
            capability_id=capability_id,
            version=capability.version,
            evaluator=deps.overview_evaluator,
        )
        context = self._context(response_id, task_id, trace_id)
        definition = LOCAL_READS.get(capability_id)
        branch_id = self._ledger.read_call_order.get(current_tool_call_id.get() or "continuation")
        full_projection: dict[str, Any] | None = None
        confirmed = {
            key: sanitize_response_data(value)
            for key, value in (sink.confirmed_scope.items() if sink else ())
            if key in {
                "date", "date_from", "date_to", "year", "month", "unit", "period", "row_level",
                "page", "page_size", "dept",
            } and type(value) in (str, int)
        }
        try:
            if definition is not None and execution.data is not None:
                view = SourceReadView.model_validate(execution.data)
                if execution.status == "completed" and capability_id in LOCAL_READ_OUTPUT_SCHEMAS:
                    # Project before the legacy summary slice or any live navigation handles.
                    approved = project_response_data(
                        view.model_dump(mode="json"), effective_output_schema(capability),
                    )
                    if approved is not None and "data" in approved:
                        full_projection = cast(dict[str, Any], sanitize_response_data(approved))
                        if self._strict_provenance:
                            view.data = dict(full_projection["data"])
                            full_projection["scope"] = confirmed
                    elif self._strict_provenance:
                        raise ApprovedResponseProjectionError("unsupported_value")
                    else:
                        _TOOL_LOGGER.warning("read_evidence result=projection_rejected")
                elif execution.status == "completed":
                    # SourceReadView validates only the wrapper for these local reads.
                    full_projection = sanitize_response_data(view.model_dump(
                        mode="json",
                        include={"summary", "coverage", "observed_at", "read_at", "stale"},
                    ))
                if effective_keys and view.data is not None:
                    counts = view.data["counts"]
                    labels = view.data["metric_labels"]
                    counts = {key: counts[key] for key in effective_keys if key in counts}
                    view.data["counts"] = counts
                    view.data["metric_labels"] = {key: labels[key] for key in counts}
                    view.summary = "；".join(
                        f"{labels[key]} {value} 人" if value is not None else f"{labels[key]}未知"
                        for key, value in counts.items()
                    ) or "综合业务当前快照未提供所问范围的指标。"
                cursor = view.data.pop("next_cursor", None) if view.data is not None else None
                next_arguments = arguments
                if capability_id == "zulip.history" and "target_name" in arguments:
                    # The Reader resolved the name under the owner's lease. Subsequent
                    # pages stay on that object and need no new display-name lookup.
                    selected_scope = {
                        key: view.scope.pop(key)
                        for key in ("channel_id", "peer_ids") if key in view.scope
                    }
                    if selected_scope:
                        next_arguments = {
                            key: value for key, value in arguments.items() if key != "target_name"
                        } | selected_scope
                if current_request is not None and ref_binding is not None:
                    await self._issue_actions(
                        current_request, capability, next_arguments, view, ref_binding,
                        cursor=cursor,
                        budget_overrun=(
                            self._ledger.budget_overrun if capability_id == "u8.get_budget"
                            and isinstance((view.data or {}).get("items"), list) else None
                        ),
                        branch_id=branch_id,
                    )
                if self._strict_provenance:
                    # The pager above needs the reader's resolved identifiers, but an
                    # echoed filter is never evidence of the effective source scope.
                    view.scope = confirmed
                envelope = deps.response_builder.build_message(
                    response_id, task_id, scope.session_id, view.summary, view.summary, trace_id,
                    status="completed" if execution.status == "completed" else "blocked",
                    data=view.model_dump(mode="json"),
                )
            else:
                envelope = deps.orchestration.build_response(
                    context=context, execution=execution, projection=projection,
                    confirmation=confirmation,
                    business_verification=verification if verification.rule_id else None,
                )
        except (ApprovedResponseProjectionError, ValidationError):
            execution = _failed("adapter_payload_invalid", trace_id)
            envelope = deps.orchestration.build_response(
                context=context, execution=execution, projection=projection
            )
        # The model sees the builder-sanitized message, never fallback text.
        model_data = envelope.data
        model_message = envelope.message
        exposure = exposure_for(capability_id)
        # source_projection can rebuild an independent custody total for a person
        # lookup. The original dataset here still contains the restricted rows.
        temporary = (
            self._ledger.person_lookup or source_retention(capability_id) == "temporary"
            or (capability_id == "desk.list_memos" and current_request is not None
                and current_request.selected_memo is not None)
        )
        if not exposure.allow_model or temporary:
            fields = {"coverage", "total", "total_count"}
            if exposure.allow_model:
                fields.update(("observed_at", "read_at", "stale"))
            model_data = {k: v for k, v in (model_data or {}).items() if k in fields}
            model_message = (
                "来源已返回仅供本人临时浏览的结果，详情请查看卡片。"
                if execution.status == "completed" else "临时来源查询未完成，请查看卡片。"
            )
        elif model_data is not None:
            model_data = {
                key: value for key, value in source_display_data(model_data).items()
                if key != "actions"
            }
        workbook = self._ledger.workbook
        bench = deps.sheet_workbench
        hints: list[str] = []
        pending_snapshots: list[Snapshot] = []
        snapshot_failed = False
        if (
            bench is not None and execution.status == "completed" and model_data
            and scope.channel == "web" and scope.im_source is None
            and capability_id in self._ledger.read_labels
            and exposure.allow_workbook_export
            and not temporary
            and (current_request is None or not current_request.temporary)
        ):
            owner = FileArtifactOwner(scope.tenant_id, scope.ai_user_id)
            try:
                for dataset in extract(
                    capability_id, self._ledger.read_labels[capability_id], model_data
                ):
                    if self._defer_side_effects:
                        pending_snapshots.append(dataset)
                        continue
                    saved = await bench.store.save(owner, scope.session_id, dataset)
                    if workbook is not None:
                        workbook.datasets[saved.dataset_id] = saved.model_copy(update={"rows": []})
                        hints.append(hint(saved))
            except WorkbenchUnavailable:
                _TOOL_LOGGER.warning("sheet_snapshot result=unavailable")
                snapshot_failed = True
                if workbook is not None:
                    hints.append("本次数据快照不可用，无法据此填表。")
        if self._strict_provenance:
            if temporary or not exposure.allow_model:
                model_data = None
            elif execution.status == "completed":
                if model_data:
                    for key in ("observed_at", "read_at"):
                        if isinstance(model_data.get(key), str):
                            model_data[key] = shanghai_timestamp(model_data[key])
                if capability_id == "work.list_assigned":
                    model_message += "。办理和到期统计范围仅限工作台待办，oa_recent 仅为近期预览。"
                if capability_id == "zhzx.get_situation" and model_data:
                    situation = model_data.get("data")
                    if isinstance(situation, dict):
                        level = situation.get("data_level", "")
                        model_data["data"] = {
                            k: v for k, v in situation.items() if k != "data_level"
                        }
                        model_message += {
                            "none": "。当前没有可用的业务明细。",
                            "prison": "。全监口径。",
                            "district": "。监区口径。",
                        }.get(level, "")
                if sink and sink.summary_confirmed_scope:
                    model_message = (
                        "仅汇总确认口径 " + canonical_json(sink.summary_confirmed_scope)
                        + "。" + model_message
                    )
                if confirmed:
                    model_message = (
                        "来源确认口径 " + canonical_json(confirmed) + "。" + model_message
                    )
        elif self._ledger.semantic_turn and execution.status == "completed" and not temporary:
            spec = DEFAULT_REGISTRY.get(capability_id)
            if spec and spec.exposure.allow_model:
                effective = {k: arguments[k] for k in (*spec.time.parameters, "metric_key")
                             if k in arguments}
                if effective:
                    model_message = "生效口径 " + canonical_json(effective) + "。" + model_message
        text = _model_text(
            execution, model_message, model_data, capability_id, allowed=self._allowed,
            workbook=workbook is not None, hints=hints, snapshot_failed=snapshot_failed, sink=sink,
        )
        evidence = None
        if (
            sink is not None and execution.status == "completed" and not execution.error_code
            and envelope.status == "completed" and envelope.data is not None
        ):
            if definition is None:
                full_projection = envelope.data
            if full_projection is not None:
                facts = source_display_data(full_projection)
                facts.pop("actions", None)
                evidence = _read_evidence(
                    capability, facts, sink, temporary=temporary, confirmed=confirmed,
                    strict_provenance=self._strict_provenance,
                )
        if (
            current_request is not None and current_request.continuations is not None
            and ref_binding is not None and execution.status == "completed"
            and envelope.data is not None and mcp_paging_service(capability_id)
        ):
            coverage = mcp_page_coverage(envelope.data)
            if coverage and coverage.has_more and coverage.page and coverage.page < 100000:
                reference = await current_request.issue_continuation(
                    SourceContinuation(
                        capability_id=capability_id, version=capability.version,
                        fingerprint=self._binding.fingerprint,
                        arguments={**arguments, "page": coverage.page + 1},
                    ),
                    ref_binding, branch_id=branch_id, action="next_page",
                )
                if reference is not None:
                    envelope = envelope.model_copy(update={
                        "data": {**envelope.data, "source_page_reference": reference},
                    })
        return _TaskOutcome(
            execution, raw_execution, verification, envelope, text, evidence,
            tuple(pending_snapshots),
        )

    @staticmethod
    async def _issue_actions(
        request: ChatReadRequest, capability: CapabilitySpec, arguments: dict[str, Any],
        view: SourceReadView, binding_version: str, *, cursor: Any = None,
        budget_overrun: BudgetOverrunScope | None = None,
        branch_id: str | None = None,
    ) -> None:
        store = request.continuations
        assert store is not None
        coverage = view.coverage
        properties = capability.input_schema["properties"]
        page_maximum = properties.get("page", {}).get("maximum")
        page_max = page_maximum if type(page_maximum) is int else 1000
        next_input = None
        if not view.stale and coverage is not None and coverage.has_more:
            if (
                isinstance(cursor, str) and "cursor" in properties
                and cursor != arguments.get("cursor")
            ):
                next_input = {**arguments, "cursor": cursor}
            elif type(cursor) is int and "after_version" in properties:
                next_input = {**arguments, "after_version": cursor}
            elif (
                "page" in properties and coverage.page is not None
                and 0 < coverage.page < page_max
            ):
                next_input = {**arguments, "page": coverage.page + 1}
                if capability.capability_id == "tijian.list_registrations" and view.data:
                    # The first page may have let the upstream select the event.
                    next_input["event_id"] = view.data["event"]["id"]
                if (
                    capability.capability_id.startswith("erp.")
                    and isinstance(view.scope.get("dept"), str) and view.scope["dept"]
                ):
                    next_input["dept"] = view.scope["dept"]
        if next_input is not None:
            if budget_overrun is not None and view.data and "fiscal_year" in view.data:
                next_input["fiscal_year"] = view.data["fiscal_year"]
            continuation = SourceContinuation(
                capability_id=capability.capability_id, version=capability.version,
                arguments=next_input, budget_overrun="page" if budget_overrun else None,
            )
            ref = await request.issue_continuation(
                continuation, binding_version, branch_id=branch_id, action="next_page",
            )
            if ref is not None:
                view.actions.append(
                    SourceAction(kind="next_page", label="继续查询下一页", reference=ref)
                )
        for action in view.actions:
            if action.kind == "u8_verify":
                continuation = SourceContinuation(
                    capability_id=capability.capability_id, version=capability.version,
                    arguments=arguments, budget_overrun=budget_overrun,
                )
                action.reference = await request.issue_continuation(
                    continuation, binding_version, branch_id=branch_id, action="u8_verify",
                )

    def _log(
        self,
        result: str,
        error_code: str,
        started: float,
        *,
        task_id: str = "none",
        trace_id: str = "none",
    ) -> None:
        _log(result, self._binding.capability_id, error_code, started,
             task_id=task_id, trace_id=trace_id, allowed=self._allowed)


def _log_close_wait(task_id: str, reason: str) -> None:
    _TOOL_LOGGER.info(
        "agentscope_read_tool_close result=waiting reason=%s turn=%s task=%s",
        reason, current_turn_id(), task_id,
    )


def _finish_close(progress: _CloseProgress, task: asyncio.Future[None]) -> None:
    # Drop the strong reference and retrieve any failure, which asyncio's
    # default handler would otherwise log with its exception text; log only
    # the phase, a symbolic reason, the exception class and the real duration.
    _PENDING_CLOSES.discard(task)
    if task.cancelled():
        _log_close(progress, "failed", "cancelled", "none")
        return
    error = task.exception()
    if error is None:
        progress.phase = "done"
        _log_close(progress, "ok", "none", "none")
    elif isinstance(error, TimeoutError):
        _log_close(progress, "failed", "timeout", "TimeoutError")
    else:
        _log_close(progress, "failed", "storage_error", type(error).__name__)


def _matches_binding(capability: CapabilitySpec, binding: CandidateBinding) -> bool:
    return (
        capability.status == "active"
        and capability.capability_id == binding.capability_id
        and capability.version == binding.version
        and capability_fingerprint(capability) == binding.fingerprint
    )


def _failed(error_code: ErrorCode, trace_id: str) -> ExecutionResult:
    return ExecutionResult(status="failed", error_code=error_code, trace_id=trace_id)


def _workbook_summary(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _workbook_summary(item) for key, item in value.items()}
    if isinstance(value, list):
        if len(value) > 5:
            return {"_omitted": True, "total_items": len(value)}
        return [_workbook_summary(item) for item in value]
    return value


def _model_text(
    execution: ExecutionResult,
    message: str,
    data: dict[str, Any] | None,
    capability_id: str = "other",
    *,
    allowed: Collection[str],
    workbook: bool = False,
    hints: list[str] | None = None,
    snapshot_failed: bool = False,
    sink: EvidenceSink | None = None,
) -> str:
    # Only the approved projection reaches the model, never raw provider data.
    # The completion note precedes data so truncation never cuts it.
    payload: dict[str, Any] = {"status": execution.status, "message": message}
    if execution.error_code is not None:
        payload["error_code"] = execution.error_code
    has_attachments = bool(chat_attachment_context.get())
    if execution.status == "completed":
        payload["note"] = _WORKBOOK_NOTE if workbook else (
            _ATTACHMENT_COMPLETED_NOTE if has_attachments else _COMPLETED_NOTE
        )
    payload["data"] = data
    if hints:
        payload["datasets"] = hints
    text = json.dumps(payload, ensure_ascii=False, default=str)
    size_before = size = len(text.encode("utf-8"))
    if workbook and hints and not snapshot_failed:
        payload["data"] = _workbook_summary(data)
        text = json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":"))
        size = len(text.encode("utf-8"))
    truncated = size > MAX_TOOL_RESULT_BYTES
    if sink is not None:
        sink.coverage = replace(
            sink.coverage,
            model_view_truncation="truncated" if truncated or payload["data"] != data else "none",
        )
    final_text = text
    if truncated:
        projected = copy.deepcopy(payload["data"]) or {}
        payload["data"] = projected
        payload["message"] = message[:500]
        payload["truncated"] = True
        payload["truncation_note"] = "结果已截断，未展示部分不得推断"
        overview_fields = (
            {"unit_leader_names", "daily_totals"} if capability_id.startswith("zhzx.") else set()
        )
        lists = [
            (key, value) for container in (projected, projected.get("data"))
            if isinstance(container, dict)
            for key, value in container.items() if isinstance(value, list)
        ]
        rows = [value for key, value in lists if key not in overview_fields]
        overview = [value for key, value in lists if key in overview_fields]
        for group in rows:
            del group[_TRUNCATE_INITIAL_KEEP:]
        final_text = json.dumps(payload, ensure_ascii=False, default=str)
        while len(final_text.encode("utf-8")) > MAX_TOOL_RESULT_BYTES and (
            any(rows) or any(overview)
        ):
            largest = max(rows if any(rows) else overview, key=len)
            del largest[len(largest) // 2:]
            final_text = json.dumps(payload, ensure_ascii=False, default=str)
        if len(final_text.encode("utf-8")) > MAX_TOOL_RESULT_BYTES:
            payload["data"] = {
                key: projected[key] for key in ("coverage", "observed_at", "read_at")
                if key in projected
            }
            final_text = json.dumps(payload, ensure_ascii=False, default=str)
    # Symbolic sizes only: no content reaches the log.
    counts = [len(v) for v in data.values() if isinstance(v, list)] if data else []
    _TOOL_LOGGER.info(
        "agentscope_read_tool model_text capability=%s items=%s bytes_before=%s "
        "bytes_after=%s truncated=%s turn=%s",
        capability_id if capability_id in allowed else "other",
        max(counts) if counts else "na",
        size_before,
        len(final_text.encode("utf-8")),
        truncated,
        current_turn_id(),
    )
    return final_text


def _chunk(text: str, *, error_code: str | None, task_id: str | None = None) -> ToolChunk:
    # Metadata stays inside the agent (the formatter never sends it to the
    # model); the task id lets in-process judging pair a call with its read.
    metadata = {} if task_id is None else {"task_id": task_id}
    if error_code is None:
        return ToolChunk(
            content=[TextBlock(text=text)], state=ToolResultState.SUCCESS, metadata=metadata
        )
    return ToolChunk(
        content=[TextBlock(text=text)],
        state=ToolResultState.ERROR,
        metadata={**metadata, "error_code": error_code},
    )


def _log(
    result: str,
    capability_id: str,
    error_code: str,
    started: float,
    *,
    task_id: str = "none",
    trace_id: str = "none",
    allowed: Collection[str],
) -> None:
    # Code-owned values only: approved capability id, status, error code,
    # timing and the turn/task/trace ids that tie this line to its records.
    _TOOL_LOGGER.info(
        "agentscope_read_tool result=%s capability=%s error=%s elapsed_ms=%s "
        "turn=%s task=%s trace=%s",
        result,
        capability_id if capability_id in allowed else "other",
        error_code,
        round((monotonic() - started) * 1000) if started else 0,
        current_turn_id(),
        task_id,
        trace_id,
    )


@dataclass(slots=True)
class _CloseProgress:
    task_id: str
    trace_id: str
    capability_id: str
    started: float
    # Capability ids that may appear in close log lines.
    allowed: frozenset[str]
    # Write in progress: task_status -> trace_step [-> evaluation]
    # -> trace_finalize -> done.
    phase: str = "task_status"


def _log_close(progress: _CloseProgress, result: str, reason: str, error_class: str) -> None:
    # A failure in phase task_status means the task row keeps its running
    # status (known storage-fault limitation); later phases mean the task row
    # was already closed and only Trace writes are missing.
    _TOOL_LOGGER.info(
        "agentscope_read_tool_close result=%s phase=%s reason=%s error_class=%s "
        "elapsed_ms=%s capability=%s turn=%s task=%s trace=%s",
        result,
        progress.phase,
        reason,
        error_class,
        round((monotonic() - progress.started) * 1000),
        progress.capability_id if progress.capability_id in progress.allowed else "other",
        current_turn_id(),
        progress.task_id,
        progress.trace_id,
    )


__all__ = (
    "AgentScopeRuntimeDependencies",
    "ReadToolScope",
    "TaskClose",
    "ToolExecutor",
    "await_close",
    "close_once",
    "session_matches",
    "write_waiting_marks",
)
