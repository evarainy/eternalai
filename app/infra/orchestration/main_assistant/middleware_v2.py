"""Bounded AgentScope hooks. One instance and one evidence owner per Web turn."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from agentscope.event import ToolResultEndEvent
from agentscope.message import (
    Msg,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultState,
    UserMsg,
)
from agentscope.middleware import MiddlewareBase
from agentscope.model import ChatResponse, FinishedReason
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolChunk, ToolResponse

from app.chat_sources import (
    LOCAL_READS,
    ChatReadCancelled,
    ChatReadRequest,
    SourceBranch,
    SourceClarification,
    SourceReadView,
    chat_read_request,
    source_retention,
)
from app.infra.llm.agentscope_chat import (
    _STREAM_TEXT_EMITTER,
    COMPOUND_READ_MAX_BATCH,
    AgentScopeModelError,
    ReadGeneration,
    ToolErrorKind,
    TurnLimits,
    halt_tool_use,
    model_call_count,
    read_generation,
    reserve_tool_execution,
    tool_execution_count,
    tool_halt_reason,
)
from app.infra.orchestration.agentscope_read_tools import (
    MAX_TOOL_RESULT_BYTES,
    AgentScopeRuntimeDependencies,
    ReadToolScope,
    ToolExecutor,
    TurnReadEvidence,
    session_matches,
)
from app.infra.orchestration.agentscope_runtime.catalog import CatalogTool
from app.infra.orchestration.agentscope_runtime.im_broadcast_tool import PROPOSE_IM_BROADCAST
from app.infra.orchestration.agentscope_runtime.ledger import (
    BindingCard,
    CallSnapshot,
    Clarify,
    TurnLedger,
    current_tool_call_id,
)
from app.infra.orchestration.agentscope_runtime.toolkit import (
    EXPORT_DATASET_XLSX,
    EXPORT_OA_PENDING_REPORT,
)
from app.infra.orchestration.main_assistant.matter_context import (
    LookupIntent,
    current_grant,
    detail_authorized,
    lookup_uses_verb,
    merge_confirmed_scope,
)
from app.infra.orchestration.main_assistant.policy import allow_experiment_read, read_only
from app.infra.orchestration.main_assistant.receipts import render_receipt
from app.infra.orchestration.main_assistant.settlement import (
    _DENIED,
    blocked_tasks,
    ungrounded_claim,
)
from app.knowledge.capability_selection import canonical_json
from app.ports.capability_gateway import ExecutionResult
from app.ports.conversation_history import turn_delivery
from app.ports.trace import TraceAttemptExpectation, TraceEvent, TraceLifecyclePhase, trace_attempt
from app.semantics.capability_cards import card_for
from app.semantics.registry import exposure_for
from app.version_binding import prompt_version_binding

if TYPE_CHECKING:
    from agentscope.agent import Agent
    from agentscope.state import AgentState

_LOG = logging.getLogger("uvicorn.error.main_assistant")
_NO_RETRY = _DENIED | {
    "detail_not_requested", "experiment_restricted", "readonly_experiment_denied",
    "mcp_authorization_required",
}
_STRUCTURAL = {
    "batch_overflow", "tool_not_exposed", "exclusive_call_required", "scope_mode_required",
    "no_previous_matter", "duplicate_call", "duplicate_success_call", "pagination_not_exposed",
    "tool_input_rejected",
}
_TEMPORARY_DONE = (
    "查询已完成，结果已通过临时视图提供给本人。即使结果为空，也不要重复查询或追问。"
)
_EXPORTS = {EXPORT_DATASET_XLSX, EXPORT_OA_PENDING_REPORT}
_READ_CONTROLS = {
    "reset_tools",
    "ask_user",
    "report_unsupported",
    "clarify_branch",
    "catalog__explore",
    "compute_evidence_table",
}
_GLOBAL_ERRORS = {
    "turn_terminal",
    "session_invalid",
    "chat_session_invalid",
    "tool_use_halted",
    "tool_execution_budget_exceeded",
    "turn_timeout",
}
_FINAL_GAP = "本轮查询未全部完成，请以已返回的来源结果为准。"
_SINGLE_DAY_GAP = "本轮只查指定单日，该查询无法限定在当天，未执行。"
_READ_GAPS = {
    "single_day_required": _SINGLE_DAY_GAP,
    "detail_not_requested": "本轮未明确请求该项明细，未执行查询。",
}


def export_requested(message: str) -> bool:
    """Admission for private files only. A data query cannot authorize a job."""
    text = "".join(message.lower().split())
    if re.search(
        r"什么时候|何时|几点|能不能|可不可以|是否支持|"
        r"(?:不|别|禁止|取消|无需|能否|是否|怎么|怎样|如何|支持|已经|已|上次|正在|等待|哪些)"
        r".{0,12}(?:导出|下载|生成|excel|xlsx)|导出(?:记录|历史|功能|权限|日志|失败|过的|的|状态|进度|任务|结果|情况|详情|问题)"
        r"|(?:导出|下载|生成|excel|xlsx)[^。；;]*"
        r"(?:多久|多长的?时间|多少(?:时间|秒|分钟|小时|天)|"
        r"(?<!近)(?<!过去)几(?:秒|分钟|小时|天)|耗时|用时|怎么|怎样|如何|"
        r"方式|方法|步骤|流程|教程|指南|能否|是否|吗[。]?$|[？?])",
        text,
    ):
        return False
    return bool(
        re.search(
            r"(?:^|[，。；、,;]|并且?|然后|再|请|帮我|给我|我要|我想|麻烦)"
            r"(?:请|帮我|给我|直接|立即|现在|顺便|再|也|一并|需要)*"
            r"(?:(?:把|将).{1,50})?"
            r"(?:导出|(?:生成|下载|制作|给我|输出为|保存为|转成).{0,32}(?:excel|xlsx|表格文件))",
            text,
        )
    )


def _final(text: str) -> ChatResponse:
    return ChatResponse(
        content=[TextBlock(text=text)],
        is_last=True,
        finished_reason=FinishedReason.COMPLETED,
    )


def _error(code: str) -> ToolResponse:
    message = _SINGLE_DAY_GAP if code == "single_day_required" else f"该调用未执行（{code}）。"
    return ToolResponse(
        content=[TextBlock(text=message + "请继续其他可完成的分支。")],
        metadata={"error_code": code},
        state=ToolResultState.ERROR,
    )


@dataclass(slots=True)
class GatewayReceipt:
    turn: V2Middleware
    attempt: TraceAttemptExpectation
    proposal: bool = False
    observed: bool = False
    children: dict[str, TraceAttemptExpectation] = field(default_factory=dict)

    @property
    def run_id(self) -> str:
        return self.turn.run_id

    async def observe(self, event: TraceEvent) -> None:
        """Project only persisted lifecycle facts. Do not copy adapter payloads."""
        if self.proposal:
            # Both proposal executors record intent only *after* coordinator
            # admission. A schema/conflict refusal never reaches this point.
            if event.event_type == "intent_parsed" and not self.observed:
                await self.turn._phase(self.attempt, "dispatched")
                self.observed = True
            elif event.event_type == "capability_selected" and self.observed:
                await self.turn._phase(self.attempt, "executing")
            return
        phase = event.attributes.get("lifecycle_phase")
        if not phase:
            return
        if any(event.attributes.get(k) != v for k, v in self.attempt.model_dump().items()):
            await self.turn._phase(self.attempt, "unknown")
            return
        key = event.capability_id or ""
        if phase == "dispatched":
            attempt = self.attempt
            if self.observed:
                # The overview workflow may dispatch additional gateway reads.
                # Register each before returning control to the adapter.
                attempt = attempt.model_copy(update={"attempt_id": str(uuid4())})
                review = self.turn.deps.trace_review
                assert review is not None
                await review.record_pre_dispatch(
                    tenant_id=event.tenant_id,
                    run_id=self.run_id,
                    attempt=attempt,
                )
            self.observed = True
            self.children[key] = attempt
        child = self.children.get(key, self.attempt)
        await self.turn.deps.trace_port.record_step(
            self.run_id,
            event.task_id,
            event.session_id,
            tenant_id=event.tenant_id,
            ai_user_id=event.ai_user_id,
            capability_id=event.capability_id,
            event_type=event.event_type,
            error_code=event.error_code,
            status=event.status,
            attributes={
                **child.model_dump(),
                "branch_trace_id": event.trace_id,
                "lifecycle_phase": phase,
            },
        )


gateway_receipt: ContextVar[GatewayReceipt | None] = ContextVar("gateway_receipt", default=None)


class _CheckedDispatch:
    """The executor holds both locks here, after binding and before gateway dispatch."""

    def __init__(self, turn: V2Middleware, state: AgentState) -> None:
        self.turn = turn
        self.state = state
        delegate = turn.deps.orchestration
        self.select_capability = delegate.select_capability
        self.resolve_task_version_bindings = delegate.resolve_task_version_bindings
        self.resume_capability = delegate.resume_capability
        self.prepare_confirmation = delegate.prepare_confirmation
        self.build_response = delegate.build_response

    async def execute_capability(self, **kwargs: Any) -> ExecutionResult:
        turn = self.turn
        capability_id = kwargs["capability"].capability_id
        call_id = current_tool_call_id.get() or ""
        if (
            not await turn.active(self.state)
            or not turn.read_allowed(capability_id)
            or not detail_authorized(turn.request, capability_id, kwargs["arguments"], turn.lookup)
            or not turn._day_allowed(capability_id, kwargs["arguments"])
            or (
                call_id in turn._inherited
                and await current_grant(
                    turn.deps, turn.scope, turn.request, capability_id, kwargs["arguments"],
                    fingerprint=turn.tools[turn._names[call_id]].binding.fingerprint,
                ) is None
            )
        ):
            return ExecutionResult(
                status="denied",
                error_code="policy_denied",
                trace_id=kwargs["request_context"].request_id,
            )
        # A sibling may have sealed this scope while we waited for a source slot.
        if code := turn._blocked_code(capability_id, current_tool_call_id.get() or ""):
            return ExecutionResult(
                status="denied",
                error_code="policy_denied",
                data=SourceReadView(
                    summary="该查询本轮已受阻，未重复执行。", error_code=code,
                ).model_dump(mode="json") if capability_id in LOCAL_READS else None,
                trace_id=kwargs["request_context"].request_id,
            )
        attempt = trace_attempt.get()
        if attempt is None:
            raise RuntimeError("missing_dispatch_receipt")
        receipt = GatewayReceipt(turn, attempt)
        token = gateway_receipt.set(receipt)
        try:
            result = await turn.deps.orchestration.execute_capability(**kwargs)
            if not receipt.observed:
                # A pre-adapter policy rejection has no adapter lifecycle. A
                # successful call without gateway evidence must stay incomplete.
                await turn._phase(
                    attempt,
                    "rejected" if result.status in {"denied", "binding_required"} else "unknown",
                )
            turn._dispatched.add(attempt.attempt_id)
            return result
        finally:
            gateway_receipt.reset(token)


class V2Middleware(MiddlewareBase):
    def __init__(
        self,
        scope: ReadToolScope,
        deps: AgentScopeRuntimeDependencies,
        ledger: TurnLedger,
        request: ChatReadRequest,
        evidence: TurnReadEvidence,
        limits: TurnLimits,
        tools: dict[str, CatalogTool],
        model_name: str,
        prompt_version: str,
        knowledge_digest: str,
        deadline: float,
        strict_single_day: bool,
        run_id: str,
    ) -> None:
        self.scope, self.deps, self.ledger = scope, deps, ledger
        self.request, self.evidence, self.limits = request, evidence, limits
        self.lookup = LookupIntent.parse(request.original_message)
        self.tools, self.model_name = tools, model_name
        self.prompt_version, self.knowledge_digest = prompt_version, knowledge_digest
        self.deadline, self.strict_single_day = deadline, strict_single_day
        self.policy = request.policy
        self.run_id = run_id
        self._names: dict[str, str] = {}
        self._external: TraceAttemptExpectation | None = None
        self._driving = False
        self.exposed_names: set[str] = set()
        self.clarifications: list[SourceClarification] = []
        self.computed_from: dict[str, str] = {}
        self._rejected: dict[str, str] = {}
        self._failures: Counter[str] = Counter()
        self._sealed: dict[tuple[str, str | None], str] = {}
        self._departments: dict[str, str] = {}
        self._inherited: set[str] = set()
        self._overflow_pending: dict[tuple[str, str], str] = {}
        self._read_keys: dict[str, tuple[str, str]] = {}
        self._resolved_keys: dict[str, tuple[str, str]] = {}
        self._corrected = False
        self.control_progress: set[tuple[str, str]] = set()
        self._progress = 0
        self._idle_batches = 0
        self._dispatched: set[str] = set()
        self._attempts: dict[str, TraceAttemptExpectation] = {}
        self._logical: dict[tuple[str, str], str] = {}
        self._closing = False
        self._reserve = min(10.0, limits.turn_timeout_seconds / 10)

    def read_allowed(self, capability_id: str) -> bool:
        return bool(
            self.request.policy is self.policy
            and self.policy is not None
            and (not read_only(self.request) or allow_experiment_read(capability_id))
        )

    def read_tool(self, key: str) -> CatalogTool | None:
        return next(
            (
                item
                for item in self.tools.values()
                if key in (item.name, item.capability_id) and item.kind == "read"
            ),
            None,
        )

    def protect(self, capability_id: str) -> None:
        if source_retention(capability_id) == "temporary" and not self.request.temporary:
            self.evidence.restrict()
        if not exposure_for(capability_id).allow_skill:
            self.request.record_blocked = True

    def _day_allowed(self, capability_id: str, arguments: dict[str, Any]) -> bool:
        if not self.strict_single_day:
            return True
        day = self.evidence.single_day
        if not day:
            return False
        if capability_id in {"menjin.get_stats", "menjin.search_access"}:
            today = self.request.started_at.astimezone(ZoneInfo("Asia/Shanghai")).date()
            key = "period" if capability_id == "menjin.get_stats" else "range"
            return day == today.isoformat() and arguments.get(key) == "today"
        return self.evidence.admit_day(capability_id, arguments)

    async def blocked(self) -> frozenset[str]:
        return await blocked_tasks(
            self.deps,
            self.scope,
            self.request,
            self.ledger,
            self.evidence,
            pre_model=True,
        )

    async def authorize_export(self, task_id: str) -> bool:
        # Only the dataset selected by the validated proposal is being persisted.
        record = self.evidence.by_task.get(task_id)
        if self.request.temporary or not record or not record.dataset.permissions.allow_persist:
            return False
        return not await blocked_tasks(
            self.deps,
            self.scope,
            self.request,
            self.ledger,
            self.evidence,
            pre_model=False,
            export_task=task_id,
        )

    def _remaining(self) -> float:
        return self.deadline - asyncio.get_running_loop().time()

    async def _session(self, state: AgentState) -> None:
        if (
            chat_read_request.get() is not self.request
            or self.request.policy is not self.policy
            or self.request.session_id != self.scope.session_id
            or not session_matches(self.scope)
            or not await self.request.active()
        ):
            halt_tool_use(state, "chat_session_invalid")
            raise ChatReadCancelled("chat_session_invalid")

    async def active(self, state: AgentState) -> bool:
        await self._session(state)
        if self.ledger.terminal is not None:
            halt_tool_use(state, "turn_terminal")
        if self._remaining() <= self._reserve:
            halt_tool_use(state, "turn_timeout")
        return not self._closing and tool_halt_reason(state) is None

    async def _resolve_scope(
        self, tool: CatalogTool, args: dict[str, Any], call_id: str,
    ) -> str | None:
        properties = tool.input_schema["properties"]
        if "scope_mode" not in properties or self.request.continuation:
            return None
        mode = args.pop("scope_mode", None)
        if mode == "new":
            return None
        delivery = turn_delivery.get()
        previous = delivery.hydrated_summary if delivery else None
        cid = tool.capability_id
        if mode is None:
            if (
                previous
                and merge_confirmed_scope(previous, cid, properties, {}) is not None
                and not {"date", "date_from", "date_to", "effective_month", "as_of_date",
                         "unit", "dept", "line_name", "target_id"}.intersection(args)
            ):
                return "scope_mode_required"
            return None
        if mode != "previous" or not previous:
            return "no_previous_matter"
        merged = merge_confirmed_scope(previous, cid, properties, args)
        if merged is None:
            return "no_previous_matter"
        if not await self.request.active():
            raise ChatReadCancelled("chat_session_invalid")
        grant = await current_grant(
            self.deps, self.scope, self.request,
            previous.capability_id, previous.source_confirmed_scope,
        )
        if not grant or grant != previous.binding_version:
            _LOG.warning(
                "matter_resolution run_id=%s result=binding_changed_or_denied", self.run_id,
            )
            return "policy_denied"
        args.update(merged)
        self._inherited.add(call_id)
        _LOG.info("matter_resolution run_id=%s scope_mode=previous", self.run_id)
        return None

    def reader(self, tool: CatalogTool) -> Callable[..., Awaitable[ToolChunk]]:
        async def read(_agent_state: AgentState, **arguments: Any) -> ToolChunk:
            checked = replace(self.deps, orchestration=_CheckedDispatch(self, _agent_state))
            executor = ToolExecutor(
                self.scope,
                checked,
                self.ledger,
                tool.binding,
                tool.name,
                self.limits,
                turn_evidence=self.evidence,
                strict_provenance=True,
                strict_single_day=self.strict_single_day,
                defer_side_effects=True,
            )
            try:
                async with asyncio.timeout_at(self.deadline - self._reserve):
                    chunk = await executor.run(_agent_state, **arguments)
            except TimeoutError:
                halt_tool_use(_agent_state, "turn_timeout")
                return ToolChunk(
                    content=[TextBlock(text="查询时间已用完。")],
                    metadata={"error_code": "turn_timeout"},
                    state=ToolResultState.ERROR,
                )
            if isinstance(self.ledger.terminal, BindingCard):
                # A missing source binding never ends the other independent reads.
                self.ledger.terminal = None
            return chunk

        return read

    def classify_tool_error(
        self,
        tool_call_id: str,
        name: str,
        metadata: Mapping[str, Any],
        state: AgentState,
    ) -> ToolErrorKind:
        if self.request.invalidated or self.ledger.terminal or tool_halt_reason(state):
            return "business"
        if metadata.get("error_code") in _GLOBAL_ERRORS:
            return "business"
        # SDK validation, group discovery, and individual source errors stay local.
        return "discovery"

    async def _phase(
        self,
        attempt: TraceAttemptExpectation,
        phase: TraceLifecyclePhase,
    ) -> None:
        await self.deps.trace_port.record_step(
            self.run_id,
            self.ledger.task_id,
            self.scope.session_id,
            tenant_id=self.scope.tenant_id,
            ai_user_id=self.scope.ai_user_id,
            event_type="intent_parsed",
            status="blocked" if phase == "rejected" else ("failed" if phase == "unknown" else "ok"),
            attributes={**attempt.model_dump(), "lifecycle_phase": phase},
        )

    async def _propose(self, call: ToolCallBlock, batch_id: str) -> None:
        review = self.deps.trace_review
        if review is None:
            raise RuntimeError("trace_review_unavailable")
        fingerprint = hashlib.sha256(call.input.encode()).hexdigest()
        logical = self._logical.setdefault((call.name, fingerprint), str(uuid4()))
        turn_id = self.ledger.turn_id
        attempt = TraceAttemptExpectation(
            turn_id=f"{turn_id[:8]}-{turn_id[8:]}" if len(turn_id) == 16 else turn_id,
            logical_branch_id=logical,
            batch_id=batch_id,
            attempt_id=str(uuid4()),
        )
        await review.record_pre_dispatch(
            tenant_id=self.scope.tenant_id,
            run_id=self.run_id,
            attempt=attempt,
        )
        self._attempts[call.id] = attempt
        await self._phase(attempt, "proposed")

    async def reject_undispatched(self) -> None:
        """After the SDK has quiesced, close only attempts that never started."""
        while self._attempts:
            _, attempt = self._attempts.popitem()
            await self._phase(attempt, "rejected")

    def _blocked_code(self, cid: str, call_id: str) -> str | None:
        return self._sealed.get((cid, None)) or self._sealed.get(
            (cid, self._departments.get(call_id, ""))
        )

    def _failed_read(self, call_id: str, code: str) -> None:
        name = self._names.get(call_id, "")
        if name not in self.ledger.read_sources or code in _STRUCTURAL:
            return
        cid = self.ledger.business_tools[name]
        self._rejected[call_id] = code
        if self._blocked_code(cid, call_id):
            return
        if code == "erp_invalid_dept":
            self._sealed[cid, self._departments.get(call_id, "")] = code
        else:
            self._failures[cid] += 1
            if code in _NO_RETRY or self._failures[cid] >= 2:
                self._sealed[cid, None] = code
        if not any(ex.call_id == call_id for ex in self.ledger.executions):
            self._reject_read(call_id, code)

    def can_clarify(self, cid: str) -> bool:
        return (
            (cid, None) not in self._sealed
            and not any(
                ex.capability_id == cid and ex.execution.status == "completed"
                for ex in self.ledger.executions
            )
            and not any(
                b.capability_id == cid and b.status == "not_run"
                for b in self.ledger.blocked_read_branches
            )
        )

    def _reject_read(self, call_id: str, code: str) -> None:
        ledger = self.ledger
        name = self._names.get(call_id, "")
        if (
            name not in ledger.read_sources
            or call_id not in ledger.read_call_order
            or code == "duplicate_success_call"
        ):
            return
        branch = ledger.branch_id(call_id)
        if any(item.id == branch for item in ledger.blocked_read_branches):
            return
        tool = self.tools[name]
        ledger.blocked_read_branches.append(
            SourceBranch(
                id=branch,
                target=ledger.read_labels[tool.capability_id],
                source=ledger.read_sources[name],
                capability_id=tool.capability_id,
                capability_version=tool.binding.version,
                status="blocked",
                error_code=code,
                summary=_READ_GAPS.get(code, "该来源未能完成本次查询。"),
                retention=source_retention(tool.capability_id),
            )
        )

    async def on_check_permission(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., Awaitable[PermissionDecision]],
    ) -> PermissionDecision:
        call = input_kwargs["tool_call"]
        if input_kwargs["tool"].is_external_tool and call.id in self._rejected:
            return PermissionDecision(behavior=PermissionBehavior.DENY, message="本项未获准执行。")
        return await next_handler(**input_kwargs)

    async def on_reply(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., AsyncGenerator[Any, None]],
    ) -> AsyncGenerator[Any, None]:
        # ProposalCoordinator.drive can feed an external result back via agent.reply
        # and park a new call inside the same drive. No attempt crosses this boundary.
        if self._driving and self._external:
            await self._end_external()
        async for event in next_handler(**input_kwargs):
            if isinstance(event, ToolResultEndEvent) and event.state in {
                ToolResultState.ERROR, ToolResultState.DENIED,
            }:
                # AgentScope validates before on_acting. Account for those refusals too.
                call_id = event.tool_call_id
                if attempt := self._attempts.pop(call_id, None):
                    await self._phase(attempt, "rejected")
                    self._failed_read(call_id, self._rejected.get(call_id, "tool_input_rejected"))
            yield event
        if self._driving:
            await self._begin_external(agent)

    def _snapshot(
        self,
        index: int,
        schemas: list[dict[str, Any]],
        system_prompt: str,
    ) -> None:
        digests = {
            s["function"]["name"]: hashlib.sha256(canonical_json(s).encode()).hexdigest()
            for s in schemas
        }
        self.exposed_names.update(digests)
        self.ledger.calls[index] = CallSnapshot(
            call_index=index,
            tool_digests=digests,
            capability_fingerprints={
                key: self.tools[key].binding.fingerprint for key in digests if key in self.tools
            },
            binding=prompt_version_binding(
                resource_id="runtime.agentscope_agent",
                version=self.prompt_version,
                model=self.model_name,
                prompts=(system_prompt,),
                response_schema={
                    "tools": list(digests.items()),
                    "knowledge_items_digest": self.knowledge_digest,
                },
            ),
        )

    def _clarify_person(self, call_id: str, tool: CatalogTool) -> None:
        branch = self.ledger.branch_id(call_id)
        self.ledger.blocked_read_branches.append(
            SourceBranch(
                id=branch,
                source=self.ledger.read_sources[tool.name],
                target=self.ledger.read_labels[tool.capability_id],
                capability_id=tool.capability_id,
                capability_version=tool.binding.version,
                status="not_run",
                retention="temporary",
                summary="待补充人员查询条件。",
            )
        )
        self.clarifications.append(
            SourceClarification(
                branch_id=branch,
                question="请提供需要查询的人员姓名或业务编号。",
            )
        )

    async def _prepare(self, calls: list[ToolCallBlock], index: int) -> None:
        ledger = self.ledger
        batch = str(uuid4())
        ledger.response_tools[index] = tuple(call.name for call in calls)
        seen: set[tuple[str, str]] = set()
        pending: list[tuple[ToolCallBlock, CatalogTool, dict[str, Any] | None]] = []
        for pos, call in enumerate(calls, 1):
            if call.id in ledger.call_of:
                call.id = f"dup_{uuid4().hex[:12]}"
                self._rejected[call.id] = "duplicate_call"
            ledger.call_of[call.id] = index
            self._names[call.id] = call.name
            tool = self.tools.get(call.name)
            try:
                raw = json.loads(call.input)
            except ValueError:
                raw = None
            args = raw if isinstance(raw, dict) else None
            if call.name == "clarify_branch" and args:
                target = self.read_tool(args.get("capability_id", ""))
                if target:
                    self.protect(target.capability_id)
            if pos > COMPOUND_READ_MAX_BATCH:
                self._rejected.setdefault(call.id, "batch_overflow")
            elif call.name not in ledger.calls[index].tool_digests:
                self._rejected.setdefault(call.id, "tool_not_exposed")
            elif len(calls) > 1 and not (
                tool and tool.kind == "read"
                or call.name in {"clarify_branch", "compute_evidence_table", "catalog__explore"}
            ):
                self._rejected.setdefault(call.id, "exclusive_call_required")
            if not tool or tool.kind not in {"read", "authorization"}:
                continue
            if not self.request.continuation and lookup_uses_verb(tool.capability_id, args):
                self._rejected.setdefault(call.id, "detail_not_requested")
                continue
            self.protect(tool.capability_id)
            pending.append((call, tool, args))
            if tool.kind == "read":
                # Compare logical requests before adding server-only scope or card defaults.
                identity = dict(args) if args is not None else None
                if identity is not None and identity.get("scope_mode") == "new":
                    del identity["scope_mode"]
                encoded = canonical_json(identity) if identity is not None else call.input
                key = (tool.capability_id, hashlib.sha256(encoded.encode()).hexdigest())
                self._read_keys[call.id] = key
                if (
                    self._rejected.get(call.id) == "batch_overflow"
                    and identity is not None and identity.get("scope_mode") == "previous"
                ):
                    delivery = turn_delivery.get()
                    previous = delivery.hydrated_summary if delivery else None
                    if previous:
                        del identity["scope_mode"]
                        merged = merge_confirmed_scope(
                            previous, tool.capability_id, tool.input_schema["properties"], identity,
                        )
                        if merged is not None:
                            self._resolved_keys[call.id] = (
                                tool.capability_id,
                                hashlib.sha256(canonical_json(merged).encode()).hexdigest(),
                            )

        # Protect all siblings before awaiting, and trace original input before rewriting it.
        for call in calls:
            await self._propose(call, batch)
        for call, tool, args in pending:
            if call.id in self._rejected:
                continue
            cid = tool.capability_id
            if args is None:
                # SDK argument repair happens later and must not bypass scope or page admission.
                self._rejected[call.id] = "tool_input_rejected"
                continue
            if (
                not self.request.continuation and cid in LOCAL_READS
                and source_retention(cid) == "temporary"
                and ({"page", "page_size"} & args.keys()) - tool.input_schema["properties"].keys()
            ):
                self._rejected[call.id] = "pagination_not_exposed"
                continue
            if reason := await self._resolve_scope(tool, args, call.id):
                self._rejected[call.id] = reason
                if reason not in _STRUCTURAL:
                    ledger.admit_branch(call.id)
                continue
            if card_for(cid).scope_family == "erp":
                card = self.request.card_context
                dept = args.get("dept", card.dept if card else None)
                if isinstance(dept, str):
                    self._departments[call.id] = dept
            if code := self._blocked_code(cid, call.id):
                self._rejected[call.id] = code
                continue
            if not detail_authorized(self.request, cid, args, self.lookup):
                self._rejected[call.id] = "detail_not_requested"
                ledger.admit_branch(call.id)
                if cid == "zhyw.search_inmates" and self.can_clarify(cid):
                    self._clarify_person(call.id, tool)
            else:
                call.input = canonical_json(args)
                self._resolved_keys[call.id] = (
                    cid, hashlib.sha256(call.input.encode()).hexdigest(),
                )
                key = (cid, call.input)
                if key in seen:
                    self._rejected[call.id] = "duplicate_call"
                    continue
                seen.add(key)
                ledger.admit_branch(call.id)
            ledger.selected_sources.setdefault(ledger.read_sources[call.name], None)
        if len(calls) > COMPOUND_READ_MAX_BATCH:
            admitted_keys = self._done_read_keys()
            admitted_keys.update(
                keys[call.id] for call in calls[:COMPOUND_READ_MAX_BATCH]
                if call.id in ledger.read_call_order
                for keys in (self._read_keys, self._resolved_keys) if call.id in keys
            )
            for call in calls[COMPOUND_READ_MAX_BATCH:]:
                if self._rejected.get(call.id) == "batch_overflow":
                    overflow_key = self._read_keys.get(call.id)
                    if overflow_key is None or overflow_key in admitted_keys:
                        continue
                    if self._resolved_keys.get(call.id, overflow_key) not in admitted_keys:
                        self._overflow_pending.setdefault(overflow_key, call.id)
        rejected = Counter(self._rejected[call.id] for call in calls if call.id in self._rejected)
        if rejected:
            _LOG.warning(
                "v2_batch proposed=%d admitted=%d rejected=%d overflow=%d error_code=%s",
                len(calls), len(calls) - rejected.total(), rejected.total(),
                rejected["batch_overflow"], ",".join(sorted(rejected)),
            )

    def _done_read_keys(self) -> set[tuple[str, str]]:
        done_keys: set[tuple[str, str]] = set()
        for ex in self.ledger.executions:
            if (
                ex.execution.status == "completed" and not ex.execution.error_code
                and not (ex.envelope.data or {}).get("error_code")
            ):
                done_keys.add((ex.capability_id, ex.args_digest))
                for keys in (self._read_keys, self._resolved_keys):
                    if ex.call_id in keys:
                        done_keys.add(keys[ex.call_id])
        return done_keys

    def settle_overflow(self) -> None:
        done_keys = self._done_read_keys()
        for key, call_id in self._overflow_pending.items():
            if key in done_keys or self._resolved_keys.get(call_id, key) in done_keys:
                continue
            self.ledger.admit_branch(call_id)
            self._reject_read(call_id, "batch_overflow")
        self._overflow_pending.clear()

    def _ordered(self, msg: Msg) -> Msg:
        """Permute only result slots belonging to the same native model request."""
        content = list(msg.content)
        positions: dict[int, list[int]] = {}
        order: dict[str, int] = {}
        for i, block in enumerate(content):
            if isinstance(block, ToolCallBlock):
                order[block.id] = i
            if isinstance(block, ToolResultBlock) and block.id in order:
                batch = self.ledger.call_of.get(block.id)
                if batch is not None:
                    positions.setdefault(batch, []).append(i)
        for slots in positions.values():
            results = [content[i] for i in slots if isinstance(content[i], ToolResultBlock)]
            for i, result in zip(slots, sorted(results, key=lambda b: order[b.id]), strict=True):
                content[i] = result
        return msg.model_copy(update={"content": content})

    async def _messages(self, messages: list[Msg]) -> list[Msg]:
        """Recheck every projected task, including the parents of derived results."""
        ordered = [self._ordered(msg) for msg in messages]
        tasks = {item.call_id: item.task_id for item in self.ledger.executions}
        tasks.update(self.computed_from)
        blocked = await self.blocked()
        result: list[Msg] = []
        for msg in ordered:
            content: list[Any] = []
            for block in msg.content:
                if isinstance(block, ThinkingBlock) or (
                    msg.role == "assistant" and isinstance(block, TextBlock)
                ):
                    continue
                if not isinstance(block, (ToolCallBlock, ToolResultBlock)):
                    content.append(block)
                    continue
                task = tasks.get(block.id)
                record = self.evidence.by_task.get(task) if task else None
                tool = self.tools.get(self._names.get(block.id, ""))
                cid = tool.capability_id if tool else ""
                private = bool(
                    cid and (
                        source_retention(cid) == "temporary" or not exposure_for(cid).allow_model
                    )
                    or record and (
                        record.dataset.temporary or not record.dataset.permissions.allow_model
                    )
                )
                restricted = bool(task and (not record or task in blocked))
                if isinstance(block, ToolCallBlock):
                    if (
                        private or restricted
                        or block.id in self._rejected or block.id in self._inherited
                    ):
                        block = block.model_copy(update={"input": "{}"})
                elif block.state != ToolResultState.SUCCESS:
                    code = self._rejected.get(block.id) or block.metadata.get("error_code")
                    if not code:
                        code = (
                            "blocked" if self._blocked_code(cid, block.id)
                            else "tool_input_rejected"
                        )
                    if private and code not in _STRUCTURAL:
                        code = "blocked"
                    details: dict[str, object] = {}
                    if not private and not restricted and record and block.id in self.computed_from:
                        details = {
                            "tables": sorted(record.dataset.tables),
                            "fields": {
                                name: sorted({key for row in rows for key in row})
                                for name, rows in record.dataset.tables.items()
                            },
                            "numeric_fields": {
                                name: sorted(roles.numeric_fields.intersection(
                                    key for row in record.dataset.tables[name] for key in row
                                ))
                                for name, roles in record.dataset.table_roles.items()
                                if name in record.dataset.tables
                            },
                        }
                    output = render_receipt(code, **details)
                    if len(output.encode()) > MAX_TOOL_RESULT_BYTES:
                        output = render_receipt(code)
                    block = block.model_copy(update={"output": output})
                elif private:
                    block = block.model_copy(update={"output": _TEMPORARY_DONE})
                elif restricted or block.id not in self._names:
                    block = block.model_copy(update={"output": "结果受限，不得推断明细。"})
                elif record and block.id not in self.computed_from:
                    data = record.dataset
                    proof = data.coverage_4d
                    info: dict[str, Any] = {
                        "能力": self.ledger.read_labels.get(cid, "查询"),
                        "evidence_id": record.evidence_id,
                        "明细覆盖": "完整" if proof.complete_rows else "未证实完整",
                        "汇总字段": (
                            "已取得" if proof.summary_coverage == "complete" else "未证实完整"
                        ),
                        "视图截断": proof.model_view_truncation == "truncated",
                        "tables": [
                            {
                                "table": name, "行数": len(rows),
                                "列": sorted({key for row in rows for key in row}),
                                "全量汇总列": sorted(data.summary_fields.get(name, ())),
                            }
                            for name, rows in data.tables.items()
                        ],
                        "gaps": data.gaps,
                    }
                    if data.provenance:
                        info["参数"] = {
                            key: value for key, value in data.provenance[0].parameters.sent.items()
                            if key in {"date", "date_from", "date_to", "effective_month",
                                       "as_of_date", "row_level", "target_tier", "only_unmet"}
                        }
                    if cid == "zhzx.get_situation":
                        payload = getattr(data, "projection", {}).get("data") or {}
                        info["数据时点"] = (
                            "当日读取时点" if payload.get("is_today") else payload.get("date")
                        )
                        info["报送完整性"] = "尚未由来源证明"
                    body = block.output if isinstance(block.output, str) else "".join(
                        item.text for item in block.output if isinstance(item, TextBlock)
                    )
                    header = json.dumps(info, ensure_ascii=False)
                    output = header + "\n" + body
                    if len(output.encode()) > MAX_TOOL_RESULT_BYTES:
                        info["视图截断"] = True
                        output = json.dumps(info, ensure_ascii=False)
                        if len(output.encode()) > MAX_TOOL_RESULT_BYTES:
                            output = json.dumps({
                                "evidence_id": record.evidence_id, "视图截断": True,
                            })
                    block = block.model_copy(update={"output": output})
                content.append(block)
            if content:
                result.append(msg.model_copy(update={"content": content}))
        return result

    async def on_model_call(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., Awaitable[ChatResponse | AsyncGenerator[ChatResponse, None]]],
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        state, ledger = agent.state, self.ledger
        if ledger.terminal is not None:
            return _final(
                ledger.terminal.question if isinstance(ledger.terminal, Clarify) else "本轮已结束。"
            )
        await self._session(state)
        used = max(model_call_count(state), len(ledger.calls))
        if self._closing or used >= self.limits.max_model_calls or self._remaining() <= 0:
            ledger.model_error = (
                "turn_timeout" if self._remaining() <= 0 else "model_call_budget_exceeded"
            )
            _LOG.warning("v2_model run_id=%s error_code=%s", self.run_id, ledger.model_error)
            return _final(_FINAL_GAP)
        messages = await self._messages(input_kwargs["messages"])
        if ledger.response_tools:
            progress = len(self.control_progress) + len(self.clarifications) + sum(
                ex.execution.status == "completed" for ex in ledger.executions
            )
            self._idle_batches = self._idle_batches + 1 if progress == self._progress else 0
            self._progress = progress
            if self._idle_batches >= 2:
                last = ledger.response_tools[max(ledger.response_tools)]
                kinds = [name if name in _READ_CONTROLS else "business" for name in last]
                _LOG.warning(
                    "v2_idle_stop run_id=%s stop_reason=no_progress idle_batches=%d "
                    "control_tool=%s",
                    self.run_id, self._idle_batches, ",".join(kinds),
                )
        self._closing = (
            self._idle_batches >= 2
            or used + 1 >= self.limits.max_model_calls
            or state.cur_iter + 1 >= agent.react_config.max_iters
            or tool_execution_count(state) >= self.limits.max_tool_executions
            or self._remaining() <= self._reserve
            or tool_halt_reason(state) is not None
        )
        if self._closing:
            halt_tool_use(state, "summary_only")
            messages.append(
                UserMsg(
                    name="user",
                    content="本轮工具已停止。仅用文字总结获准证据，明确未完成部分和缺口。",
                )
            )
            input_kwargs.update(tools=[], tool_choice=None)
        bound = _STREAM_TEXT_EMITTER.get()
        if bound is not None and bound[0] is input_kwargs.get("current_model"):
            token = _STREAM_TEXT_EMITTER.set(None)
            try:
                return await self._generate(agent, input_kwargs, next_handler, messages)
            finally:
                _STREAM_TEXT_EMITTER.reset(token)
        return await self._generate(agent, input_kwargs, next_handler, messages)

    async def _generate(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., Awaitable[ChatResponse | AsyncGenerator[ChatResponse, None]]],
        messages: list[Msg],
    ) -> ChatResponse:
        state, ledger = agent.state, self.ledger
        response = await self._call_once(input_kwargs, messages, next_handler)
        if (
            not self._closing and not self._corrected and not ledger.executions
            and not ledger.blocked_read_branches and not ledger.failures
            and not self._overflow_pending and not self.clarifications
            and ledger.terminal is None and not self.request.invalidated
            and not any(isinstance(b, ToolCallBlock) for b in response.content)
            and response.finished_reason != FinishedReason.INTERRUPTED
            and input_kwargs.get("tools")
            and max(model_call_count(state), len(ledger.calls)) < self.limits.max_model_calls
            and tool_execution_count(state) < self.limits.max_tool_executions
            and self._remaining() > self._reserve and not tool_halt_reason(state)
            and ungrounded_claim(
                "".join(b.text for b in response.content if isinstance(b, TextBlock)),
                user_text=self.request.original_message,
            )
        ):
            await self._session(state)
            self._corrected = True
            _LOG.warning("v2_model run_id=%s correction=ungrounded_claim", self.run_id)
            messages.append(UserMsg(
                name="user",
                content="当前回答包含本轮尚未核实的数值或数据来源。"
                "请先使用可见的业务查询工具获取证据。无法核实时，"
                "应明确说明缺少的数据，不得推测数值或来源。",
            ))
            response = await self._call_once(input_kwargs, messages, next_handler)
        return response

    async def _call_once(
        self,
        input_kwargs: dict[str, Any],
        messages: list[Msg],
        next_handler: Callable[..., Awaitable[ChatResponse | AsyncGenerator[ChatResponse, None]]],
    ) -> ChatResponse:
        ledger = self.ledger
        started = asyncio.get_running_loop().time()
        index = len(ledger.calls) + 1
        self._snapshot(index, input_kwargs.get("tools") or [], messages[0].get_text_content() or "")
        generation = ReadGeneration()
        token = read_generation.set(generation)
        tools = input_kwargs.get("tools") or []
        code, exc_type, http_status = "none", "none", 0
        try:
            response = await next_handler(**{**input_kwargs, "messages": messages})
            if not isinstance(response, ChatResponse):
                raise RuntimeError("unexpected_streaming_response")
        except Exception as exc:
            code = exc.code if isinstance(exc, AgentScopeModelError) else "provider_error"
            cause: BaseException = exc
            # Unwrap the guard and SDK errors without logging provider messages.
            for _ in range(3):
                inner = cause.__cause__ or cause.__context__
                if inner is None:
                    break
                cause = inner
                status = getattr(cause, "status_code", None)
                if isinstance(status, int):
                    http_status = status
                    break
            exc_type = type(cause).__name__
            raise
        finally:
            read_generation.reset(token)
            log = _LOG.warning if code != "none" else _LOG.info
            log(
                "v2_model run_id=%s call_index=%d tool_count=%d schema_bytes=%d "
                "elapsed_ms=%d input_tokens=%s cached_tokens=%s "
                "finish_reason=%s output_tokens=%s error_code=%s exc_type=%s http_status=%d",
                self.run_id, index, len(tools), len(canonical_json(tools).encode()),
                round((asyncio.get_running_loop().time() - started) * 1000),
                generation.input_tokens if generation.input_tokens is not None else "unknown",
                generation.cached_tokens if generation.cached_tokens is not None else "unknown",
                generation.finish_reason, generation.output_tokens, code, exc_type, http_status,
            )
        response.content = [b for b in response.content if not isinstance(b, ThinkingBlock)]
        calls = [b for b in response.content if isinstance(b, ToolCallBlock)]
        if calls:
            if self._closing:
                for call in calls:
                    await self._propose(call, f"closing-{index}")
                    await self._phase(self._attempts.pop(call.id), "rejected")
                ledger.model_error = "tool_execution_budget_exceeded"
                _LOG.warning("v2_model run_id=%s error_code=%s", self.run_id, ledger.model_error)
                return _final(_FINAL_GAP)
            await self._prepare(calls, index)
        return response

    async def _admit(self, state: AgentState, call: ToolCallBlock) -> str | None:
        name = call.name
        if not await self.active(state):
            return "tool_use_halted"
        if call.id in self._rejected:
            return self._rejected[call.id]
        tool = self.tools.get(name)
        if (
            self.policy is None
            or read_only(self.request)
            and not (
                name in _READ_CONTROLS
                or tool
                and tool.kind == "read"
                and allow_experiment_read(tool.capability_id)
            )
        ):
            return "experiment_restricted"
        if tool and (code := self._blocked_code(tool.capability_id, call.id)):
            return code
        if tool and tool.kind == "read" and self.strict_single_day:
            try:
                args = json.loads(call.input)
            except ValueError:
                return "invalid_arguments"
            if not isinstance(args, dict) or not self._day_allowed(tool.capability_id, args):
                return "single_day_required"
        if tool_execution_count(state) >= self.limits.max_tool_executions:
            halt_tool_use(state, "tool_execution_budget_exceeded")
            return "tool_execution_budget_exceeded"
        if name in _EXPORTS:
            if (
                self.request.temporary
                or not export_requested(self.request.original_message)
                or await self.blocked()
            ):
                return "export_rejected"
        if name in _EXPORTS or name == PROPOSE_IM_BROADCAST:
            if self.request.progress and not await self.request.progress.seal():
                raise ChatReadCancelled("chat_read_cancelled")
        if not tool or tool.kind != "read":
            if not reserve_tool_execution(state, self.limits):
                halt_tool_use(state, "tool_execution_budget_exceeded")
                return "tool_execution_budget_exceeded"
        return None

    async def on_acting(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., AsyncGenerator[Any, None]],
    ) -> AsyncGenerator[Any, None]:
        call: ToolCallBlock = input_kwargs["tool_call"]
        reason = await self._admit(agent.state, call)
        attempt = self._attempts.pop(call.id)
        if reason:
            self._failed_read(call.id, reason)
            await self._phase(attempt, "rejected")
            yield _error(reason)
            return
        token = current_tool_call_id.set(call.id)
        trace_token = trace_attempt.set(attempt)
        read = call.name in self.tools and self.tools[call.name].kind == "read"
        reused = False
        try:
            if not read:
                await self._phase(attempt, "dispatched")
                await self._phase(attempt, "executing")
            async for item in next_handler(**input_kwargs):
                if isinstance(item, ToolResponse) and item.state == ToolResultState.ERROR:
                    reused = item.metadata.get("error_code") == "duplicate_success_call"
                    self._failed_read(call.id, item.metadata.get("error_code") or "internal_error")
                yield item
            if read and (reused or any(
                ex.call_id == call.id and ex.execution.status == "completed"
                and not ex.execution.error_code and not (ex.envelope.data or {}).get("error_code")
                for ex in self.ledger.executions
            )):
                self._overflow_pending.pop(self._read_keys[call.id], None)
            if not read:
                await self._phase(attempt, "returned")
            elif attempt.attempt_id not in self._dispatched:
                await self._phase(attempt, "reused" if reused else "rejected")
        except BaseException:
            await self._phase(attempt, "unknown")
            raise
        finally:
            trace_attempt.reset(trace_token)
            current_tool_call_id.reset(token)

    async def _begin_external(self, agent: Agent) -> None:
        awaiting = agent.state.get_awaiting_tool_calls(agent.name)
        if not awaiting:
            return
        call = awaiting[0]
        if (
            not self.policy
            or read_only(self.request)
            or self.request.temporary
            or not await self.active(agent.state)
            or call.id in self._rejected
            or len(awaiting) != 1
            or call.name
            not in {
                *self.ledger.write_tools,
                *self.ledger.browser_tools,
            }
        ):
            await self._phase(self._attempts.pop(call.id), "rejected")
            raise PermissionError("external_proposal_rejected")
        if self.request.progress and not await self.request.progress.seal():
            raise ChatReadCancelled("chat_read_cancelled")
        attempt = self._attempts.pop(call.id)
        self._external = attempt
        trace_attempt.set(attempt)
        gateway_receipt.set(GatewayReceipt(self, attempt, proposal=True))

    async def _end_external(self) -> None:
        receipt = gateway_receipt.get()
        assert receipt and self._external is receipt.attempt
        await self._phase(receipt.attempt, "returned" if receipt.observed else "rejected")
        self._external = None
        gateway_receipt.set(None)
        trace_attempt.set(None)

    @asynccontextmanager
    async def external_attempt(self, agent: Agent) -> AsyncIterator[None]:
        token = trace_attempt.set(None)
        gateway_token = gateway_receipt.set(None)
        self._driving = True
        try:
            await self._begin_external(agent)
            yield
        except BaseException:
            if self._external:
                await self._phase(self._external, "unknown")
            raise
        else:
            if self._external:
                await self._end_external()
        finally:
            self._external = None
            self._driving = False
            gateway_receipt.reset(gateway_token)
            trace_attempt.reset(token)

    async def run_continuation(
        self,
        state: AgentState,
        name: str,
        arguments: dict[str, Any],
    ) -> None:
        tool = self.tools[name]
        continuation = self.request.continuation
        if (
            tool.kind != "read"
            or not self.read_allowed(tool.capability_id)
            or continuation is None
            or tool.capability_id != continuation.capability_id
            or (
                (continuation.fingerprint is not None or tool.capability_id not in LOCAL_READS)
                and tool.binding.fingerprint != continuation.fingerprint
            )
            or tool.binding.version != continuation.version
            or arguments != continuation.arguments
        ):
            raise PermissionError("source_reference_stale")
        call = ToolCallBlock(id="continuation", name=name, input=canonical_json(arguments))
        self.ledger.budget_overrun = continuation.budget_overrun
        self._snapshot(
            0,
            [{"function": {"name": name, "parameters": tool.input_schema}}],
            "继续当前用户授权的同一来源读取",
        )
        await self._prepare([call], 0)
        if await self._admit(state, call):
            await self._phase(self._attempts.pop(call.id), "rejected")
            raise PermissionError("continuation_rejected")
        attempt = self._attempts.pop(call.id)
        token = current_tool_call_id.set(call.id)
        trace_token = trace_attempt.set(attempt)
        try:
            chunk = await self.reader(tool)(state, **json.loads(call.input))
            if attempt.attempt_id not in self._dispatched:
                await self._phase(attempt, "rejected")
                self._reject_read(call.id, chunk.metadata.get("error_code") or "internal_error")
        except BaseException:
            await self._phase(attempt, "unknown")
            raise
        finally:
            trace_attempt.reset(trace_token)
            current_tool_call_id.reset(token)
