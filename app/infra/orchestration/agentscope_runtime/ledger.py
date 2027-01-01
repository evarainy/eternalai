"""Per-turn ledger shared by the M1 executor, toolkit middleware and runtime.

The ledger is the only place a turn's executions, failures and terminal
outcome are recorded; the runtime summarizes it once when the turn ends.
Values stay in process memory and are never logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Collection, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, cast

from app.chat_sources import (
    ZHYW_METRIC_LABELS,
    ChatReadRequest,
    chat_read_request,
    is_card_detail_action,
    source_retention,
)
from app.infra.orchestration.agentscope_runtime.read_goals import PERSON
from app.ports.capability_gateway import ExecutionResult
from app.ports.evaluation import BusinessVerification
from app.ports.human_gate import VersionBinding
from app.ports.response_envelope import ResponseEnvelope
from app.ports.runtime import StagedWaiting
from app.ports.sheet_workbench import SheetFillResultPayload
from app.semantics.clock_time import TimeScope, TurnClock
from app.semantics.contracts import EvidenceLink, is_explicit_detail_authorized
from app.semantics.coverage import SemanticRead
from app.semantics.kernel import SemanticFacts, compute_facts
from app.semantics.planner import QuestionPlan, compile_read_arguments
from app.semantics.registry import DEFAULT_REGISTRY, exposure_for
from app.semantics.render import FactRegistry, needs_source_summary

if TYPE_CHECKING:
    from agentscope.message import ToolCallBlock

    from app.chat_sources import BudgetOverrunScope, SourceBranch
    from app.infra.llm.agentscope_chat import ReadGeneration, ToolErrorKind
    from app.infra.orchestration.agentscope_read_tools import TaskClose, TurnReadEvidence
    from app.infra.orchestration.agentscope_runtime.read_goals import ReadGoals
    from app.semantics.org.contracts import OrgAudienceResolution
    from app.sheet_workbench.service import WorkbookTurn

ExecutionMode = Literal["attach", "own"]
FailureKind = Literal["execution", "pre_exec"]
# Why a call was rejected before the executor core ran: the SDK refused its
# arguments (schema_invalid) or the executor refused it (execution_rejected).
PreExecReason = Literal["schema_invalid", "execution_rejected"]

# Bit order of the first-turn read trial's trace fields.
FIRST_TURN_READ_TOOLS = (
    "oa__list_pending_workflows",
    "zhyw__get_summary",
    "menjin__get_in_prison",
    "menjin__get_stats",
    "u8__get_budget",
    "oa__list_pending_documents",
    "menjin__list_gates",
    "zhzx__get_situation",
    "zhzx__list_daily_reports",
    "tijian__get_stats",
    "tijian__get_event",
    "erp__get_task_progress",
    "erp__list_line_progress",
    "erp__get_duty",
)


def first_turn_read_mask(names: Collection[str]) -> int:
    return sum(1 << index for index, name in enumerate(FIRST_TURN_READ_TOOLS) if name in names)


# Set and restore the ID per call so concurrent reads keep distinct contexts.
current_tool_call_id: ContextVar[str | None] = ContextVar(
    "eternalai_m1_tool_call_id", default=None
)


@dataclass(frozen=True, slots=True)
class LedgerExecution:
    """One business execution whose core ran (attach or own task)."""

    task_id: str
    mode: ExecutionMode
    capability_id: str
    execution: ExecutionResult
    envelope: ResponseEnvelope
    raw_execution: ExecutionResult = field(repr=False, compare=False)
    verification: BusinessVerification | None = field(default=None, repr=False, compare=False)
    projected: dict[str, Any] | None = field(default=None, repr=False, compare=False)
    # sha256 of the canonical SDK-parsed arguments; argument values are not kept.
    args_digest: str = ""
    page_scope: str = ""
    filters: tuple[str, ...] = ()
    # Capability fingerprint in the exposure snapshot of the issuing call.
    exposed_fingerprint: str = ""
    call_id: str = ""
    branch_id: str | None = None
    capability_version: str = ""
    read_at: str | None = None


@dataclass(frozen=True, slots=True)
class LedgerFailure:
    kind: FailureKind
    call_id: str
    name: str
    # Actual symbolic code; may be outside ErrorCode (e.g. tool_input_rejected).
    error_code: str
    execution_index: int | None = None
    pre_exec_reason: PreExecReason | None = None


@dataclass(frozen=True, slots=True)
class BindingCard:
    """Gateway asked for a binding; the card of that execution ends the turn."""

    execution_index: int


@dataclass(frozen=True, slots=True)
class Proposal:
    """A write proposal waits for user confirmation; its card ends the turn."""

    execution_index: int


@dataclass(frozen=True, slots=True)
class BrowserSettled:
    """The browser coordinator decided the turn (card, admission or its failure).

    ``close`` is None when the store or the handoff already wrote the task
    state (collection card, admission); otherwise the turn closes it once.
    """

    envelope: ResponseEnvelope
    close: TaskClose | None = None


@dataclass(frozen=True, slots=True)
class Unsupported:
    """The model reported that no visible group can handle the request."""


@dataclass(frozen=True, slots=True)
class AuthorizationRequired:
    """The model selected an MCP authorization placeholder; nothing was executed.

    ``recheck_passed`` is the session/owner recheck made when the call was
    seen: False ends the turn on the ordinary denial path, without the hint.
    """

    capability_id: str
    recheck_passed: bool


@dataclass(frozen=True, slots=True)
class ReportJobSettled:
    """The fixed OA pending report tool decided the turn; nothing else ran.

    ``outcome`` is accepted (``job_id`` set), unconfirmed (the ledger commit outcome is
    unknown after one same-key retry) or refused (``code`` is the closed refusal code).
    """

    outcome: Literal["accepted", "unconfirmed", "refused"]
    code: str
    job_id: str | None = None
    accepted_message: str | None = None


@dataclass(frozen=True, slots=True)
class IMBroadcastAttachment:
    artifact_id: str
    filename: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class IMBroadcastProposal:
    proposal_id: str
    recipients: tuple[str, ...] = field(repr=False)
    text: str = field(repr=False)
    attachments: tuple[IMBroadcastAttachment, ...]
    resolved_recipients: tuple[dict[str, Any], ...] = field(default=(), repr=False)
    audience_meta: dict[str, Any] | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class IMBroadcastProposed:
    proposal: IMBroadcastProposal


@dataclass(frozen=True, slots=True)
class UserSkillSettled:
    """A personal flow decided the turn: proposal, input form, choice or result.

    ``payload`` is the ``data.user_skill`` object; nothing else of the turn ran.
    ``failed`` maps to a failed reply and turn task with ``error_code``.
    """

    payload: dict[str, Any] = field(repr=False)
    failed: bool = False
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class UserSkillExposure:
    """One saved flow exposed as a tool this turn, locked to its version."""

    skill_id: str
    version: int
    definition_digest: bytes = field(repr=False)
    name: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Clarify:
    """The model asked the user for missing information with ask_user."""

    question: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class CallSnapshot:
    """What one model call actually exposed, and the binding it ran under."""

    call_index: int
    # Exposed tool name -> function schema digest, in exposure order.
    tool_digests: Mapping[str, str]
    # Exposed business tool name -> capability fingerprint.
    capability_fingerprints: Mapping[str, str]
    binding: VersionBinding


@dataclass(slots=True)
class FirstTurnReadTrace:
    enabled: bool
    admitted_mask: int
    reset_model_index: int | None = None
    reset_groups: int | None = None

    def attributes(self, ledger: TurnLedger) -> dict[str, bool | int | None]:
        def exposure(index: int) -> int | None:
            # A response observed by the middleware confirms the model reached this schema.
            call = ledger.calls.get(index)
            return (
                first_turn_read_mask(call.capability_fingerprints)
                if call is not None and index in ledger.response_tools else None
            )

        return {
            "enabled": self.enabled,
            "admitted_mask": self.admitted_mask,
            "first_model_mask": exposure(1),
            "post_reset_model_mask": (
                exposure(self.reset_model_index + 1) if self.reset_model_index is not None else None
            ),
            "reset_calls": sum(
                names.count("reset_tools") for names in ledger.response_tools.values()
            ),
            "first_reset_groups": self.reset_groups,
        }


@dataclass(slots=True)
class ClosingTask:
    task_id: str
    future: asyncio.Future[None]


@dataclass(slots=True)
class TurnLedger:
    response_id: str
    task_id: str
    trace_id: str
    turn_id: str
    # Business tool name -> capability id for this turn's catalog.
    business_tools: Mapping[str, str]
    # Value-free catalog statistics written with intent_parsed.
    catalog_attributes: Mapping[str, Any]
    executions: list[LedgerExecution] = field(default_factory=list)
    failures: list[LedgerFailure] = field(default_factory=list)
    terminal: (
        BindingCard | Proposal | Unsupported | Clarify | BrowserSettled
        | AuthorizationRequired | ReportJobSettled | UserSkillSettled
        | SheetFillResultPayload | IMBroadcastProposed
        | None
    ) = None
    model_error: str | None = None
    workbook: WorkbookTurn | None = field(default=None, repr=False)
    sheet_outcome: SheetFillResultPayload | None = field(default=None, repr=False)
    sheet_attempts: int = 0
    im_broadcast_attempts: int = 0
    org_resolution_attempts: int = 0
    org_resolutions: dict[str, OrgAudienceResolution] = field(default_factory=dict, repr=False)
    read_labels: dict[str, str] = field(default_factory=dict)
    calls: dict[int, CallSnapshot] = field(default_factory=dict)
    call_of: dict[str, int] = field(default_factory=dict)
    response_tools: dict[int, tuple[str, ...]] = field(default_factory=dict)
    closes: dict[str, ClosingTask] = field(default_factory=dict)
    unclosed: list[str] = field(default_factory=list)
    # Set synchronously by the executor when a call takes the turn task.
    turn_task_claimed: bool = False
    reset_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Write tool name -> capability id; a subset of business_tools.
    write_tools: Mapping[str, str] = field(default_factory=dict)
    # Browser tool name -> capability id; a subset of business_tools (M2 §3.3).
    browser_tools: Mapping[str, str] = field(default_factory=dict)
    # MCP authorization placeholder name -> capability id; a subset of
    # business_tools that never has an executor.
    authorization_tools: Mapping[str, str] = field(default_factory=dict)
    # Personal flows exposed this turn (tool name -> locked version); empty when off.
    user_skill_tools: Mapping[str, UserSkillExposure] = field(default_factory=dict)
    # Waiting proposal staged with the coordinator but not yet published.
    staged: StagedWaiting | None = None
    # Bounded futures the session waits for before rollback and release.
    interrupt: asyncio.Future[bool] | None = None
    abandon: asyncio.Future[None] | None = None
    # Set once the proposal is published: the coordinator alone closes the
    # turn task from then on.
    handoff: bool = False
    # A fixed-document turn: no agent or model; the turn close carries its failures.
    document_route: bool = False
    # For ordinary web Chat, callable native query tools and their registered source.
    read_sources: dict[str, str] = field(default_factory=dict)
    pure_read_groups: dict[str, str] = field(default_factory=dict)
    selected_sources: dict[str, None] = field(default_factory=dict)
    budget_overrun: BudgetOverrunScope | None = None
    first_turn_read_trace: FirstTurnReadTrace | None = None
    clock: TurnClock = field(default_factory=TurnClock)
    semantic_turn: QuestionPlan | None = None
    semantic_facts: SemanticFacts = field(default_factory=SemanticFacts, repr=False)
    fact_registry: FactRegistry | None = field(default=None, repr=False)
    tool_bytes_before: int = 0
    tool_bytes_after: int = 0
    measured_calls: set[str] = field(default_factory=set)
    direct_answers: set[str] = field(default_factory=set)
    rejected_dependencies: set[str] = field(default_factory=set)
    repeated_locks: set[str] = field(default_factory=set)
    duplicate_limit: bool = False
    failed_arguments: dict[tuple[str, str], str] = field(default_factory=dict, repr=False)
    repeated_failures: set[tuple[str, str]] = field(default_factory=set, repr=False)
    batch_progress: bool = False
    unlocked_this_batch: bool = False
    discoveries: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)
    dependency_hints: dict[str, str] = field(default_factory=dict)
    planning_calls: int = 0
    question_tools: set[str] = field(default_factory=set)
    rejected_questions: dict[str, ToolErrorKind] = field(default_factory=dict)
    rejected_question_capabilities: set[str] = field(default_factory=set)
    duplicate_successes: dict[tuple[str, str], int] = field(default_factory=dict)
    question_refs: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Logical call -> actual execution. A read owns one unique task_id.
    physical_reads: dict[str, LedgerExecution] = field(default_factory=dict, repr=False)
    read_summaries: dict[str, str] = field(default_factory=dict, repr=False)
    read_times: dict[tuple[str, str], TimeScope] = field(default_factory=dict)
    goals: ReadGoals | None = None
    person_lookup: bool = False
    unrestricted_evidence: set[TurnReadEvidence] = field(
        default_factory=set, repr=False, init=False,
    )
    stream_muted: bool = False
    replace_warm_history: bool = False
    rejected_details: dict[str, ToolErrorKind] = field(default_factory=dict)
    rejected_capabilities: set[str] = field(default_factory=set)
    generation: ReadGeneration | None = None
    supplement: tuple[str, CallSnapshot] | None = None
    blocked_read_branches: list[SourceBranch] = field(default_factory=list)
    read_call_order: dict[str, str] = field(default_factory=dict)
    read_branch_count: int = 0
    read_locks: dict[str, asyncio.Semaphore] = field(default_factory=dict)
    call_locks: dict[tuple[str, str], asyncio.Lock] = field(default_factory=dict)
    compound_read: bool = False
    parallel_reads: bool = False

    def reconcile_facts(self, valid_branches: set[str] | None = None) -> None:
        if not self.semantic_turn:
            return
        # Iterate admission order, not parallel completion order. A shared execution
        # contributes at most once per question, even when reused in another batch.
        reads: dict[tuple[str, str], SemanticRead] = {}
        for cid, ids in self.question_refs.items():
            item = self.physical_reads.get(cid)
            if (not item or not item.branch_id or item.execution.status != "completed"
                    or valid_branches is not None and item.branch_id not in valid_branches
                    or item.execution.error_code or not item.projected):
                continue
            spec = DEFAULT_REGISTRY.get(item.capability_id)
            if not spec or not spec.exposure.allow_facts or not spec.measures:
                continue
            for qid in ids:
                reads[qid, item.task_id] = SemanticRead(
                    qid, item.branch_id, item.capability_id, item.projected,
                    item.page_scope, item.filters,
                )
        previous = dict(self.semantic_facts.unlocked_nodes)
        self.semantic_facts = compute_facts(
            self.semantic_turn, tuple(reads.values()), discoveries=self.discoveries,
        )
        if self.fact_registry is not None:
            self.direct_answers = {
                qid for item in self.executions
                if item.branch_id and item.execution.status == "completed"
                and not item.execution.error_code and not (item.projected or {}).get("error_code")
                and not (item.projected or {}).get("stale")
                and (valid_branches is None or item.branch_id in valid_branches)
                for qid in self.summary_questions(item.branch_id, item.capability_id)
            }
            self.fact_registry.register(
                self.semantic_facts, self.active_plan(),
                {str(k): v for k, v in ZHYW_METRIC_LABELS.items()},
            )
            if self.fact_registry.claims:
                self.stream_muted = True
        self.unlocked_this_batch = any(
            qid not in previous and not self.question_answered(qid)
            for qid, _ in self.semantic_facts.unlocked_nodes
        )

    def summary_questions(
        self, branch_id: str, capability: str, *, include_partial: bool = False,
    ) -> tuple[str, ...]:
        """Use admitted references first. Frozen/unpacked reads have no question_ref."""
        policy = exposure_for(capability)
        if (not policy.allow_model or not policy.allow_history or not policy.allow_facts
                or source_retention(capability) != "normal"):
            return ()
        refs = {qid for cid, item in self.physical_reads.items() if item.branch_id == branch_id
                for qid in self.question_refs[cid]}
        domain = capability.partition(".")[0]
        nodes = [n for n in self.active_plan().executable
                 if (n.id in refs if refs else domain in n.domains)]
        if not refs and len(nodes) > 1:
            nodes = [n for n in nodes if capability in DEFAULT_REGISTRY.lookup_terms(n.intent)]
        direct = []
        for node in nodes:
            proofs = [p for p in self.semantic_facts.coverage
                      if p.question_id == node.id and branch_id in p.branch_ids]
            if any(p.status in {"missing_entity", "ambiguous_entity", "partial_scope"}
                   or not include_partial and p.status == "partial_paginated"
                   for p in proofs):
                continue
            if needs_source_summary(node, capability) or (
                capability == "work.list_sent" and not proofs
            ):
                direct.append(node.id)
        return tuple(direct)

    def question_answered(self, qid: str) -> bool:
        if qid in self.direct_answers or self.semantic_facts.answered(qid):
            return True
        if not self.semantic_turn or not any(n.id == qid for n in self.active_plan().executable):
            return False
        for cid, item in self.physical_reads.items():
            if qid not in self.question_refs[cid]:
                continue
            spec = DEFAULT_REGISTRY.get(item.capability_id)
            if (spec and (not spec.exposure.allow_facts or not spec.measures)
                    and item.execution.status == "completed" and not item.execution.error_code
                    and not (item.projected or {}).get("error_code")):
                return True
        return False

    def batch_halt_reason(self) -> str | None:
        # Only evaluate after all sibling reads have settled and unlocked their children.
        if self.repeated_locks.difference(dict(self.semantic_facts.unlocked_nodes)):
            return "dependency_locked"
        if self.repeated_failures and not (self.batch_progress and self.unlocked_this_batch):
            return "duplicate_failure_limit"
        if self.duplicate_limit and not self.batch_progress:
            return "duplicate_success_limit"
        return None

    def active_plan(self) -> QuestionPlan:
        assert self.semantic_turn is not None
        unlocked = dict(self.semantic_facts.unlocked_nodes)
        return replace(self.semantic_turn, nodes=tuple(
            replace(n, depends_on=(), target_entities=(unlocked[n.id],))
            if n.id in unlocked else n for n in self.semantic_turn.nodes
        ))

    def evidence_links(self) -> dict[str, EvidenceLink]:
        links = {}
        for node in self.semantic_turn.nodes if self.semantic_turn else ():
            calls = tuple(k for k, ids in self.question_refs.items() if node.id in ids)
            reads = [self.physical_reads[k] for k in calls if k in self.physical_reads]
            reason = node.gap
            proofs = [p for p in self.semantic_facts.coverage if p.question_id == node.id]
            if node.depends_on and node.id not in dict(self.semantic_facts.unlocked_nodes):
                reason = "dependency_locked"
            elif not reads and self.semantic_facts.answered(node.id):
                branches = {bid for p in proofs if p.complete for bid in p.branch_ids}
                calls = tuple(k for k, item in self.physical_reads.items()
                              if item.branch_id in branches)
                reads = [self.physical_reads[k] for k in calls]
            elif not reads:
                reason = reason or "not_run"
            elif all(item.execution.status != "completed" for item in reads):
                reason = reads[0].execution.error_code or reads[0].execution.status
            links[node.id] = EvidenceLink(
                node.id, calls, tuple(dict.fromkeys(item.task_id for item in reads)),
                tuple(dict.fromkeys(item.branch_id for item in reads if item.branch_id)),
                tuple(dict.fromkeys(p.measure for p in proofs if p.complete)), (),
                coverage=next((p.status for p in proofs if not p.complete),
                              "complete" if proofs else None),
                unanswered_reason=reason,
            )
        return links

    def link_read(self, call_id: str, item: LedgerExecution) -> None:
        succeeded = (item.execution.status == "completed" and not item.execution.error_code
                     and not (item.projected or {}).get("error_code"))
        if succeeded:
            self.batch_progress = True
        if call_id not in self.question_refs:
            return
        key = (item.capability_id, item.args_digest)
        error = (item.envelope.data or {}).get("error_code") or item.execution.error_code
        if item.args_digest and not succeeded and error:
            if self.failed_arguments.get(key) == error:
                self.repeated_failures.add(key)
            self.failed_arguments[key] = error
        else:
            self.failed_arguments.pop(key, None)
            self.repeated_failures.discard(key)
        self.physical_reads[call_id] = item
        if item.branch_id:
            self.read_call_order[call_id] = item.branch_id
        if not succeeded or not item.projected:
            return
        request = chat_read_request.get()
        if (request and request.erp_departments and item.capability_id.startswith("erp.")
                and not item.projected.get("stale")):
            self.discoveries["erp.list_depts"] = request.erp_departments
        spec = DEFAULT_REGISTRY.get(item.capability_id)
        view = item.projected
        observed: list[str] = []
        for path in spec.time.observed if spec else ():
            values = [view if path.startswith("scope.") else view.get("data")]
            for part in path.split("."):
                values = [v.get(part.removesuffix("[]")) for v in values if isinstance(v, dict)]
                if part.endswith("[]"):
                    values = [row for rows in values if isinstance(rows, list) for row in rows]
            observed.extend(v for v in values if isinstance(v, str))
        for node in cast(QuestionPlan, self.semantic_turn).nodes:
            if node.id in self.question_refs[call_id]:
                self.read_times[node.id, item.task_id] = replace(
                    node.time_scope, observed=tuple(dict.fromkeys(observed)),
                    freshness="stale" if view.get("stale") else "fresh",
                )

    def protect_read(self, request: ChatReadRequest, capability_id: str) -> None:
        if capability_id == PERSON and not self.person_lookup:
            self.person_lookup = True
            for evidence in self.unrestricted_evidence:
                evidence.restrict()
            self.unrestricted_evidence.clear()
        if source_retention(capability_id) == "temporary":
            request.temporary = True
        if not exposure_for(capability_id).allow_skill:
            request.record_blocked = True

    def preflight_batch(
        self, calls: list[ToolCallBlock], request: ChatReadRequest, exposed: Collection[str],
    ) -> None:
        """Set retention before any sibling can start, even under parallel dispatch."""
        admitted = 0
        self.rejected_details.clear()
        self.rejected_questions.clear()
        self.dependency_hints.clear()
        self.repeated_locks.clear()
        self.duplicate_limit = self.batch_progress = False
        rejected: set[str] = set()
        plan = self.active_plan() if self.semantic_turn else None
        for call in calls:
            capability = self.business_tools.get(call.name, "")
            policy = exposure_for(capability)
            if policy.explicit_only:
                message = request.original_message
                card = request.card_context
                on_card = capability in request.card_capabilities
                try:
                    args = json.loads(call.input)
                except ValueError:
                    args = None  # Leave malformed input for the SDK to reject.
                if not is_explicit_detail_authorized(
                    message, policy, has_card_action=on_card,
                    arguments=args if isinstance(args, dict) else None,
                ):
                    self.rejected_details[call.id] = (
                        "business" if capability in self.rejected_capabilities else "discovery"
                    )
                    self.rejected_capabilities.add(capability)
                    # Never replay proposed free-text filters in the SDK's warm context.
                    call.input = _rejected_input(capability, args)
                    logging.getLogger("uvicorn.error.agentscope_runtime").info(
                        "preflight_batch_rejected capability_id=%s reason=detail_not_requested "
                        "batch_size=%d", capability, len(calls),
                    )
                    continue
                if call.name not in exposed:
                    continue
                if (
                    on_card and card is not None and card.metric is not None
                    and is_card_detail_action(card, capability, message) and isinstance(args, dict)
                ):
                    # The SDK checks required arguments before invoking the executor.
                    # An explicit “this item” action locks the selected metric.
                    args["metric_key"] = card.metric
                    call.input = json.dumps(args)
            if (plan and call.name in exposed and call.name in self.read_sources
                    and call.name not in self.authorization_tools):
                try:
                    payload = json.loads(call.input)
                except ValueError:
                    payload = None
                if isinstance(payload, dict):
                    # The only consumer of the model-only field. SDK, recording, paging
                    # and execution all see the very same business arguments.
                    refs = payload.pop("question_ref", None)
                    if call.name in self.question_tools:
                        requested = refs if isinstance(refs, list) else [refs]
                        domain = capability.split(".")[0]
                        unbound = refs is None and not any(
                            domain in n.domains for n in plan.executable
                        )
                        locked = [n for n in plan.nodes if n.depends_on and (
                            n.id in requested or unbound and domain in n.domains
                        )]
                        if locked:
                            keys = {n.id for n in locked}
                            repeated = bool(keys & self.rejected_dependencies)
                            rejected.update(keys)
                            self.repeated_locks.update(keys & self.rejected_dependencies)
                            self.rejected_questions[call.id] = (
                                "business" if repeated else "discovery"
                            )
                            prerequisites = dict.fromkeys(d for n in locked for d in n.depends_on)
                            self.dependency_hints[call.id] = (
                                f"请先完成{'、'.join(prerequisites)}，覆盖完整且目标唯一后，"
                                "等下一批解锁再查。无法确定时请报告缺项。"
                            )
                            call.input = json.dumps(payload, ensure_ascii=False)
                            continue
                        ids = compile_read_arguments(
                            plan, capability, payload, refs,
                            registry=DEFAULT_REGISTRY,
                            custody_reference=bool(self.goals and self.goals.reference),
                        )
                        if not ids:
                            repeated = capability in self.rejected_question_capabilities
                            self.rejected_questions[call.id] = (
                                "business" if repeated else "discovery"
                            )
                            self.rejected_question_capabilities.add(capability)
                            call.input = json.dumps(payload, ensure_ascii=False)
                            continue
                        self.question_refs[call.id] = ids
                    call.input = json.dumps(payload, ensure_ascii=False)
            self.protect_read(request, capability)
            if call.name in self.read_sources:
                self.admit_branch(call.id)
                if call.name in exposed:
                    self.selected_sources.setdefault(self.read_sources[call.name], None)
                    admitted += 1
        self.rejected_dependencies.update(rejected)
        if self.parallel_reads and admitted > 1:
            self.compound_read = True

    def read_evidence(self) -> dict[str, Any]:
        assert self.generation is not None
        if self.semantic_turn:
            targets = list(dict.fromkeys(
                cap for node in self.active_plan().executable
                for cap in DEFAULT_REGISTRY.lookup_terms(node.intent)
            ))
            targets.extend(item.capability_id for item in self.physical_reads.values()
                           if item.capability_id not in targets)
        else:
            assert self.goals is not None
            targets = list(self.goals.capabilities)
        if self.goals and self.goals.reference and "zhyw.get_summary" not in targets:
            targets.append("zhyw.get_summary")
        admitted = {cap: name for name, cap in self.business_tools.items()
                    if name in self.read_sources and name not in self.authorization_tools}
        return {
            "targets": {
                cap: {
                    "available": cap in admitted,
                    "exposed": any(
                        admitted.get(cap) in call.capability_fingerprints
                        for index, call in self.calls.items()
                        if index in self.response_tools
                        or index == len(self.calls) and self.generation.finish_reason is not None
                    ),
                    "selected": any(
                        admitted.get(cap) in names for names in self.response_tools.values()
                    ),
                    "executed": any(item.capability_id == cap for item in self.executions),
                }
                for cap in targets
            },
            "supplement": self.supplement is not None,
            "finish_reason": self.generation.finish_reason,
            "output_tokens": self.generation.output_tokens,
            "repeated": self.generation.repeated,
        }

    def batch_read_source(self, name: str) -> str | None:
        if self.business_tools.get(name) == "platform.action_entry":
            return None
        return self.read_sources.get(name)

    def branch_id(self, call_id: str) -> str:
        return self.read_call_order[call_id]

    def admit_branch(self, call_id: str) -> None:
        self.read_branch_count += 1
        self.read_call_order[call_id] = f"b{self.read_branch_count}"

    def snapshot_for(self, call_id: str | None) -> CallSnapshot | None:
        """Exposure snapshot of the model call that issued ``call_id``."""

        if call_id is None:
            return None
        if self.supplement is not None and call_id == self.supplement[0]:
            return self.supplement[1]
        index = self.call_of.get(call_id)
        return None if index is None else self.calls.get(index)

    def record_pre_exec(
        self, call_id: str, name: str, error_code: str, reason: PreExecReason
    ) -> None:
        self.failures.append(
            LedgerFailure("pre_exec", call_id, name, error_code, pre_exec_reason=reason)
        )


def _rejected_input(capability: str, args: object) -> str:
    """Keep only a valid required enum for SDK schema validation before on_acting."""
    if capability == "zhyw.drilldown" and isinstance(args, dict):
        key = args.get("metric_key")
        if isinstance(key, str) and key in ZHYW_METRIC_LABELS:
            return json.dumps({"metric_key": key})
    return "{}"


__all__ = (
    "AuthorizationRequired",
    "BindingCard",
    "BrowserSettled",
    "CallSnapshot",
    "Clarify",
    "ClosingTask",
    "ExecutionMode",
    "IMBroadcastAttachment",
    "IMBroadcastProposal",
    "IMBroadcastProposed",
    "LedgerExecution",
    "LedgerFailure",
    "PreExecReason",
    "Proposal",
    "ReportJobSettled",
    "TurnLedger",
    "UserSkillExposure",
    "UserSkillSettled",
    "Unsupported",
    "current_tool_call_id",
)
