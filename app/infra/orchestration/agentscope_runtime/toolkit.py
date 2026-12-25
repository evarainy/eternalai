"""Toolkit, control tools and middleware of one M1 turn.

Business tools live in read and write groups the model activates with
``reset_tools``; write tools and the registered browser tool are external
calls the runtime handles outside the framework, never executed here. A D
collection reply uses no toolkit (one JSON extraction). The basic group holds only the
control tools ``report_unsupported`` and ``ask_user``, each of which ends the
turn when accepted. The middleware records what
every model call actually exposed, ties each tool call to that call and ends
the turn without another provider call once a terminal outcome is recorded.
Only public AgentScope interfaces are used; ``builtin_meta_tool`` is replaced
after construction and checked (uv.lock pins the version; re-check on upgrade).

When the turn has a trusted client request id and the job service is configured, a
fixed ``export_oa_pending_report`` control tool accepts the requester's OA pending report
as a background job on the verified bound session; the model sees only fixed text.
Workbook turns use the workbench tools. The legacy proposal tool requires an
explicit sheet-fill admission and is absent from production composition.

An MCP authorization placeholder never invokes the provider. A single selection
keeps the original authorization card. An admitted compound read records only
the MCP source as blocked and allows the other independent reads to finish.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, UUID, uuid5

from agentscope.message import (
    Msg,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultState,
    UserMsg,
)
from agentscope.middleware import MiddlewareBase
from agentscope.model import ChatResponse, FinishedReason
from agentscope.permission import (
    PermissionBehavior,
    PermissionContext,
    PermissionDecision,
)
from agentscope.state import AgentState
from agentscope.tool import (
    FunctionTool,
    RegisteredTool,
    ResetTools,
    ToolBase,
    ToolChunk,
    ToolGroup,
    Toolkit,
    ToolResponse,
)
from jinja2 import Template
from pydantic import ValidationError

from app.background_jobs import (
    OA_PENDING_REPORT_KIND,
    OA_PENDING_REPORT_PARAMS,
    BackgroundJobService,
    oa_pending_report_key,
)
from app.chat_sources import (
    LOCAL_READS,
    ChatReadCancelled,
    SourceAction,
    SourceBranch,
    chat_read_request,
    source_display_data,
    source_retention,
)
from app.dataset_export import (
    CHAT_DATASET_EXPORT_KIND,
    EXPORT_DATASET_INPUT_SCHEMA,
    DatasetExportAdmission,
    DatasetExportProposal,
)
from app.infra.llm.agentscope_chat import (
    COMPOUND_READ_MAX_BATCH,
    ToolErrorKind,
    TurnLimits,
    current_turn_id,
    halt_tool_use,
    read_generation,
    tool_halt_reason,
)
from app.infra.orchestration.agentscope_read_tools import (
    AgentScopeRuntimeDependencies,
    ReadToolScope,
    ToolExecutor,
    session_matches,
)
from app.infra.orchestration.agentscope_runtime.catalog import (
    GROUP_RULES,
    CatalogTool,
    ToolCatalog,
    question_schema,
)
from app.infra.orchestration.agentscope_runtime.ledger import (
    FIRST_TURN_READ_TOOLS,
    AuthorizationRequired,
    CallSnapshot,
    Clarify,
    ReportJobSettled,
    SheetFillProposed,
    TurnLedger,
    Unsupported,
    current_tool_call_id,
)
from app.infra.orchestration.agentscope_runtime.semantic_plan import dependency_context
from app.infra.orchestration.agentscope_runtime.user_skill_turn import (
    PROPOSE_USER_SKILL,
    ProposeUserSkill,
    SavedFlowTool,
    UserSkillTurn,
    handle_user_skill_response,
)
from app.infra.orchestration.agentscope_runtime.workbench_tools import (
    RETRY_CODES,
    WORKBOOK_TOOLS,
    failure,
    fill,
    inspect_book,
)
from app.knowledge.bounded import KNOWLEDGE_SYSTEM_PROMPT
from app.knowledge.capability_selection import canonical_json
from app.ports.auth import authenticated_session
from app.ports.background_jobs import BackgroundJobError
from app.ports.runtime import chat_attachment_context, chat_client_request_id
from app.semantics.registry import DEFAULT_REGISTRY, exposure_for, is_capability_semantic_eligible
from app.semantics.render import (
    descriptive_rows,
    render_compact_tool_facts,
    render_trailing_facts_message,
)
from app.sheet_fill import PROPOSAL_INPUT_SCHEMA, SheetFillAdmission, SheetFillProposal
from app.sheet_workbench.schemas import FILL_TOOLS
from app.turn_datasets import SheetFillRejected, extract_turn_datasets
from app.version_binding import prompt_version_binding

if TYPE_CHECKING:
    from agentscope.agent import Agent
    from agentscope.model import ChatModelBase

AGENT_PROMPT_RESOURCE_ID = "runtime.agentscope_agent"
REPORT_UNSUPPORTED = "report_unsupported"
ASK_USER = "ask_user"
EXPORT_OA_PENDING_REPORT = "export_oa_pending_report"
EXPORT_DATASET_XLSX = "export_dataset_xlsx"
PROPOSE_SHEET_FILL = "propose_sheet_fill"
CONTROL_TOOLS = frozenset(
    {
        REPORT_UNSUPPORTED,
        ASK_USER,
        EXPORT_OA_PENDING_REPORT,
        EXPORT_DATASET_XLSX,
        PROPOSE_SHEET_FILL,
        *WORKBOOK_TOOLS,
        PROPOSE_USER_SKILL,
    }
)
SHEET_FILL_MAX_ATTEMPTS = 10
RESET_TOOLS = "reset_tools"
# Reset results report the activated groups and any rejected declarations.
# Usage rules reach the model through the system prompt while their group is active.
M1_TEMPLATE = (
    "{% if groups | length == 0 %}已关闭全部工具组。"
    "{% else %}已激活：{{ groups | map(attribute='name') | join('、') }}{% endif %}"
)
# Fixed answer of the synthetic final model response once the turn is terminal;
# it is not model text and never reaches the user. A Clarify terminal answers
# with its question instead, so the session history ends with that question.
TERMINAL_TEXT = "本轮已结束。"
DISCOVERY_CODES = frozenset(
    {
        "tool_not_exposed",
        "detail_not_requested",
        "reset_unknown_group",
        "reset_too_many_groups",
        "reset_budget_exceeded",
        "reset_limit_reached",
        "reset_invalid_input",
        "control_call_conflict",
        "duplicate_success_call",
        "write_proposal_conflict",
        # A rejected sheet fill or dataset export proposal: the model may correct and call again.
        "sheet_fill_proposal_rejected",
        *RETRY_CODES,
        "dataset_export_rejected",
        "user_skill_proposal_rejected",
    }
)
_RESET_COUNT_KEY = "eternalai_reset_count"
_ALLOW = PermissionDecision(behavior=PermissionBehavior.ALLOW, message="approved read")


def _log_d_input_shape(call: ToolCallBlock) -> None:
    """Fixed structural labels only, before SDK validation; no values or unknown keys."""
    try:
        arguments = json.loads(call.input)
    except ValueError:
        shape = "invalid_json"
    else:
        if not isinstance(arguments, dict):
            shape = "not_object"
        else:
            parts = []
            for field in ("category", "position", "description"):
                value = arguments.get(field)
                kind = (
                    "missing" if field not in arguments else
                    "non_string" if not isinstance(value, str) else
                    "empty" if not value.strip() else
                    "overlong" if len(value) > (100 if field == "category" else 500) else
                    "string"
                )
                parts.append(f"{field}:{kind}")
            parts.append(f"extra:{bool(set(arguments) - {'category', 'position', 'description'})}")
            shape = ",".join(parts)
    logging.getLogger("uvicorn.error.agentscope_runtime").info(
        "agentscope_d_input shape=%s turn=%s", shape, current_turn_id()
    )


@dataclass(slots=True)
class TurnToolkit:
    toolkit: Toolkit
    middleware: M1Middleware
    # Group name of every business tool name.
    group_of: Mapping[str, str]


async def build_turn_toolkit(
    catalog: ToolCatalog,
    *,
    scope: ReadToolScope,
    deps: AgentScopeRuntimeDependencies,
    ledger: TurnLedger,
    limits: TurnLimits,
    model: ChatModelBase,
    prompt_version: str,
    knowledge: Sequence[str] = (),
    knowledge_digest: str | None = None,
    authorization_recheck: Callable[[str], bool] | None = None,
    user_skill_turn: UserSkillTurn | None = None,
) -> TurnToolkit:
    """Register this turn's catalog as tool groups plus the two control tools.

    ``authorization_recheck`` re-checks, by capability id, that a selected
    placeholder is still hidden only by the missing authorization.
    """

    groups: list[ToolGroup] = []
    for group in catalog.groups:
        tools: list[ToolBase] = []
        for tool in catalog.tools:
            if tool.group != group.name:
                continue
            if tool.kind == "write":
                tools.append(ProposeWrite(tool.name, tool.description, tool.input_schema))
                continue
            if tool.kind == "browser":
                tools.append(BrowserTool(tool.name, tool.description, tool.input_schema))
                continue
            if tool.kind == "user_skill":
                # Never dispatched: the middleware decides saved-flow calls.
                tools.append(SavedFlowTool(tool.name, tool.description, tool.input_schema))
                continue
            if tool.kind == "authorization":
                tools.append(AuthorizationPlaceholder(ledger, tool, authorization_recheck))
                continue
            schema = tool.input_schema
            if ledger.semantic_turn is not None and is_capability_semantic_eligible(
                tool.capability_id, has_chat_read_request=chat_read_request.get() is not None,
            ):
                schema = question_schema(schema)
                if schema is not tool.input_schema:
                    ledger.question_tools.add(tool.name)
            executor = ToolExecutor(scope, deps, ledger, tool.binding, tool.name, limits)
            tools.append(
                FunctionTool(
                    executor.run,
                    name=tool.name,
                    description=tool.description,
                    input_schema=schema,
                    is_concurrency_safe=(
                        ledger.parallel_reads and ledger.batch_read_source(tool.name) is not None
                    ),
                    is_read_only=True,
                    is_state_injected=True,
                    permission=_ALLOW,
                )
            )
        groups.append(
            ToolGroup(
                name=group.name,
                description=group.description,
                instructions=group.instructions,
                tools=tools,
            )
        )
    controls: list[ToolBase] = [ReportUnsupported(ledger), AskUser(ledger)]
    client_request_id = chat_client_request_id.get()
    attachments = chat_attachment_context.get()
    ledger.read_labels = {
        tool.capability_id: tool.description.split("：", 1)[0]
        for tool in catalog.tools if tool.kind == "read"
    }
    read_capability_names = ledger.read_labels
    if (
        deps.report_jobs is not None
        and scope.im_source is None
        and client_request_id is not None
    ):
        controls.append(
            ExportOAPendingReport(ledger, scope, deps.report_jobs, client_request_id)
        )
        if deps.dataset_export is not None:
            controls.append(
                ExportDatasetReport(
                    ledger,
                    scope,
                    deps.report_jobs,
                    deps.dataset_export,
                    client_request_id,
                    capability_names=read_capability_names,
                )
            )
    if attachments:
        # Exposure facts only: counts and flags, never names or headers.
        _REPORT_LOGGER.info(
            "sheet_fill_tool_exposure configured=%s im_source=%s request_id=%s attachments=%d",
            deps.sheet_fill is not None, scope.im_source is not None,
            client_request_id is not None, len(attachments),
        )
    if ledger.workbook is not None and deps.report_jobs is not None:
        controls.extend(WorkbookTool(ledger, scope, deps, spec) for spec in WORKBOOK_TOOLS.values())
    elif (
        deps.sheet_fill is not None
        and scope.im_source is None
        and client_request_id is not None
        and attachments
    ):
        controls.append(
            ProposeSheetFill(
                ledger, scope, deps.sheet_fill,
                frozenset(attachment.artifact_id for attachment in attachments),
                capability_names=read_capability_names,
            )
        )
    if user_skill_turn is not None and user_skill_turn.takeover is not None:
        # Takeover turns may only read and ask; no export, fill or save tools.
        controls = [AskUser(ledger)]
    elif user_skill_turn is not None and user_skill_turn.summary is not None:
        controls.append(ProposeUserSkill(ledger, user_skill_turn, _control_conflict))
    toolkit = Toolkit(
        tools=controls,
        tool_groups=groups,
        meta_tool_response_template=M1_TEMPLATE,
    )
    reset = M1ResetTools(
        groups=toolkit.tool_groups,
        response_template=M1_TEMPLATE,
        toolkit=toolkit,
        ledger=ledger,
        limits=limits,
        model=model,
    )
    toolkit.builtin_meta_tool = RegisteredTool(tool=reset)
    if catalog.groups and await toolkit.get_tool(RESET_TOOLS) is not reset:
        raise RuntimeError("reset_tools_binding_invalid")
    group_of = {tool.name: tool.group for tool in catalog.tools}
    middleware = M1Middleware(
        catalog,
        ledger,
        group_of=group_of,
        model=model, max_tool_tokens=limits.max_tool_tokens,
        model_name=model.model,
        prompt_version=prompt_version,
        knowledge=knowledge,
        knowledge_digest=knowledge_digest,
        authorization_recheck=authorization_recheck,
        user_skill_turn=user_skill_turn,
    )
    return TurnToolkit(toolkit=toolkit, middleware=middleware, group_of=group_of)


def _error(text: str, code: str) -> ToolChunk:
    return ToolChunk(
        content=[TextBlock(text=text)],
        state=ToolResultState.ERROR,
        metadata={"error_code": code},
    )


class M1ResetTools(ResetTools):
    """reset_tools with sequential execution and checks before any state change."""

    is_concurrency_safe: bool = False

    def __init__(
        self,
        *,
        groups: list[ToolGroup],
        response_template: str,
        toolkit: Toolkit,
        ledger: TurnLedger,
        limits: TurnLimits,
        model: ChatModelBase,
    ) -> None:
        super().__init__(groups=groups, response_template=response_template)
        self._toolkit = toolkit
        self._ledger = ledger
        self._limits = limits
        self._model = model

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        read_groups = {group.name for group in self.groups if group.name != "basic"}
        async with self._ledger.reset_lock:
            if any(not isinstance(value, bool) for value in kwargs.values()):
                return _error("参数必须是布尔值。", "reset_invalid_input")
            if any(key not in read_groups for key in kwargs):
                return _error("存在未知的工具组。", "reset_unknown_group")
            target = [key for key, value in kwargs.items() if value]
            sources = self._ledger.pure_read_groups
            pure = bool(target) and all(key in sources for key in target)
            limit = COMPOUND_READ_MAX_BATCH if pure else self._limits.max_groups_per_reset
            if len(target) > limit:
                return _error(
                    f"一次最多激活 {limit} 个工具组。",
                    "reset_too_many_groups",
                )
            reply_id = _agent_state.reply_id
            record = _agent_state.middle_context.get(_RESET_COUNT_KEY)
            count = record.get(reply_id, 0) if isinstance(record, dict) else 0
            if count >= self._limits.max_resets:
                return _error("本轮切换工具组的次数已用完。", "reset_limit_reached")
            schemas = await self._toolkit.get_tool_schemas(target)
            if await self._model.count_tokens([], schemas) > self._limits.max_tool_tokens:
                return _error("所选工具组过大，请少选几组。", "reset_budget_exceeded")
            _agent_state.middle_context[_RESET_COUNT_KEY] = {reply_id: count + 1}
            _agent_state.tool_context.activated_groups.clear()
            _agent_state.tool_context.activated_groups.extend(target)
            trace = self._ledger.first_turn_read_trace
            if trace is not None and trace.reset_model_index is None:
                snapshot = self._ledger.snapshot_for(current_tool_call_id.get())
                if snapshot is not None:
                    trace.reset_model_index = snapshot.call_index
                    trace.reset_groups = len(target)
            if pure:
                for key in target:
                    self._ledger.selected_sources[sources[key]] = None
            if pure and len(target) > 1:
                self._ledger.compound_read = True
        activated = [group for group in self.groups if group.name in target]
        message = Template(self.response_template).render(groups=activated)
        return ToolChunk(
            content=[TextBlock(text=message)],
            state=ToolResultState.SUCCESS,
        )


def _control_conflict(ledger: TurnLedger, name: str) -> bool:
    """Whether a control call conflicts with the turn or with its own response.

    It conflicts once the turn has a terminal or a failure, or when the
    response that issued it also called a business tool or another control
    tool (a second call of the same control tool included). An unknown call
    id counts as a conflict.
    """

    call_id = current_tool_call_id.get()
    index = ledger.call_of.get(call_id) if call_id is not None else None
    if index is None or ledger.terminal is not None or ledger.failures:
        return True
    siblings = list(ledger.response_tools.get(index, ()))
    if name in siblings:
        siblings.remove(name)
    return any(item in ledger.business_tools or item in CONTROL_TOOLS for item in siblings)


class ProposeWrite(ToolBase):
    """External write proposal: the framework parks the call and never runs it."""

    is_external_tool: bool = True
    is_read_only: bool = False
    is_concurrency_safe: bool = False

    def __init__(self, name: str, description: str, input_schema: dict[str, Any]) -> None:
        super().__init__()
        self.name = name
        self.description = description
        self.input_schema = input_schema

    async def check_permissions(
        self,
        tool_input: dict[str, Any],
        context: PermissionContext,
    ) -> PermissionDecision:
        return PermissionDecision(
            behavior=PermissionBehavior.ALLOW,
            message="external proposal; business confirmation enforced by HumanGate",
        )


class BrowserTool(ToolBase):
    """External browser call: parked by the framework, checked and run by the runtime."""

    is_external_tool: bool = True
    is_read_only: bool = False
    is_concurrency_safe: bool = False

    def __init__(self, name: str, description: str, input_schema: dict[str, Any]) -> None:
        super().__init__()
        self.name = name
        self.description = description
        self.input_schema = input_schema

    async def check_permissions(
        self,
        tool_input: dict[str, Any],
        context: PermissionContext,
    ) -> PermissionDecision:
        return PermissionDecision(
            behavior=PermissionBehavior.ALLOW,
            message="external browser call; admission enforced by the Gateway",
        )


class _ControlTool(ToolBase):
    """Code-owned control tool without side effects: no task, no budget."""

    is_concurrency_safe: bool = False
    is_read_only: bool = True
    is_state_injected: bool = True

    def __init__(self, ledger: TurnLedger) -> None:
        super().__init__()
        self._ledger = ledger

    async def check_permissions(
        self,
        tool_input: dict[str, Any],
        context: PermissionContext,
    ) -> PermissionDecision:
        return PermissionDecision(
            behavior=PermissionBehavior.ALLOW, message="control tool without side effects"
        )


class WorkbookTool(_ControlTool):
    def __init__(self, ledger: TurnLedger, scope: ReadToolScope,
                 deps: AgentScopeRuntimeDependencies, spec: dict[str, Any]):
        super().__init__(ledger)
        self._scope = scope
        self._deps = deps
        self.name = spec["name"]
        self.description = spec["description"]
        self.input_schema = spec["parameters"]

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        ledger = self._ledger
        session = authenticated_session.get()
        book = ledger.workbook
        jobs = self._deps.report_jobs
        bench = self._deps.sheet_workbench
        assert book is not None and jobs is not None and bench is not None
        if session is None or not session_matches(self._scope):
            return _error(_SESSION_TEXT, "session_invalid")
        if _control_conflict(ledger, self.name):
            if self.name in FILL_TOOLS and ledger.terminal is None:
                ledger.sheet_outcome = failure(book.pointer.filename, "sheet_fill_params_invalid")
            return _error("工作簿工具必须单独调用。", "control_call_conflict")
        if self.name not in FILL_TOOLS:
            return await inspect_book(bench, book, self.name, kwargs)
        request = chat_read_request.get()
        if request and (request.temporary or not await request.active()):
            ledger.terminal = ledger.sheet_outcome = failure(
                book.pointer.filename, "sheet_snapshot_expired"
            )
            halt_tool_use(_agent_state, "turn_terminal")
            return _error("本轮数据不能用于填表。", "sheet_snapshot_expired")
        result = await fill(ledger, bench, jobs, session.principal, self.name, kwargs)
        if ledger.terminal is not None:
            halt_tool_use(_agent_state, "turn_terminal")
        return result


class AuthorizationPlaceholder(_ControlTool):
    """Emit a source-level authorization block only inside an admitted read turn."""

    def __init__(
        self,
        ledger: TurnLedger,
        tool: CatalogTool,
        recheck: Callable[[str], bool] | None,
    ) -> None:
        super().__init__(ledger)
        self.name = tool.name
        self.description = tool.description
        self.input_schema = tool.input_schema
        self.is_concurrency_safe = ledger.parallel_reads and tool.name in ledger.read_sources
        self._tool = tool
        self._recheck = recheck

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        ledger, tool = self._ledger, self._tool
        call_id = current_tool_call_id.get()
        snapshot = ledger.snapshot_for(call_id)
        request = chat_read_request.get()
        source = ledger.read_sources.get(tool.name)
        if (
            self.is_concurrency_safe and ledger.compound_read and source
            and call_id is not None and snapshot is not None
            and tool.name in snapshot.capability_fingerprints
            and request is not None and await request.active()
            and tool_halt_reason(_agent_state) is None
        ):
            passed = self._recheck is not None and self._recheck(tool.capability_id)
            branch = SourceBranch(
                id=ledger.branch_id(call_id), target="业务 MCP", source=source,
                capability_id=tool.capability_id, capability_version=tool.binding.version,
                status="blocked",
                error_code="mcp_authorization_required" if passed else "policy_denied",
                summary="需要先完成本人业务系统授权。" if passed else "当前登录无权查询此来源。",
                retention=source_retention(tool.capability_id),
                actions=[SourceAction(
                    kind="open_source", label="打开业务连接入口", destination="mcp_connections",
                )] if passed else [],
            )
            ledger.blocked_read_branches.append(branch)
            await request.emit("settled", branch_id=branch.id, source=source, status="blocked")
            return _error(branch.summary, branch.error_code or "policy_denied")
        if ledger.terminal is None:
            ledger.terminal = AuthorizationRequired(tool.capability_id, False)
        halt_tool_use(_agent_state, "turn_terminal")
        return _error("需要先完成业务系统授权。", "mcp_authorization_required")


class ReportUnsupported(_ControlTool):
    """Control tool: no visible group can handle this business request."""

    name: str = REPORT_UNSUPPORTED
    description: str = (
        "确认所有可见工具组都不能处理用户的业务请求时调用，表示当前不支持该请求。"
        "闲聊、解释或缺少参数时不要调用；不要和业务工具或 ask_user 同时调用。"
        "身份替换请求不要调用本工具。"
    )
    input_schema: dict[str, Any] = {  # fixed, code-owned schema
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        # No task, no execution budget, no catalog statistics.
        ledger = self._ledger
        if ledger.executions or _control_conflict(ledger, self.name):
            # Never overrides a recorded result; the model may answer instead.
            return _error("已有业务调用结果，不能再报告不支持。", "control_call_conflict")
        ledger.terminal = Unsupported()
        halt_tool_use(_agent_state, "turn_terminal")
        return ToolChunk(
            content=[TextBlock(text="已记录：当前不支持该请求。")],
            state=ToolResultState.SUCCESS,
        )


class AskUser(_ControlTool):
    """Control tool: end the turn with one explicit question to the user."""

    name: str = ASK_USER
    description: str = (
        "缺少完成请求所必需、对话中也没有有效值的信息时调用：工具必填参数缺失"
        "（用户明确表示还没定、没提供或留空的都算缺失）、需要在几个对象中选定一个、范围不明确。"
        "先对照要调用的工具的参数说明确认缺哪些必填项，把问题写进 question，一次问全，"
        "不要分多次问；不要问可选参数、无关字段或对话中已有的信息；"
        "已有候选对象时列出候选请用户选择。调用后本轮结束等待回答。"
        "没有任何工具能处理的请求用 report_unsupported，不要用本工具询问其他需求；"
        "一般回答、解释、闲聊和拒绝不合规请求都直接用文字，不要调用；"
        "不要和业务工具或 report_unsupported 同时调用。身份替换请求不要调用本工具。"
    )
    def __init__(self, ledger: TurnLedger) -> None:
        super().__init__(ledger)
        properties: dict[str, Any] = {
            "question": {"type": "string", "minLength": 1, "maxLength": 200},
        }
        self.input_schema: dict[str, Any] = {
            "type": "object", "properties": properties, "required": ["question"],
            "additionalProperties": False,
        }

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        # Unlike report_unsupported, allowed after completed executions
        # (e.g. the user has to pick one of several results).
        ledger = self._ledger
        if _control_conflict(ledger, self.name):
            return _error("当前不能向用户提问，请直接用文字回复。", "control_call_conflict")
        question = str(kwargs.get("question", "")).strip()
        if not question:
            # The SDK checks minLength before stripping: a blank question is a
            # rejected argument (pre-exec failure), never an empty Clarify.
            call_id = current_tool_call_id.get() or "none"
            ledger.record_pre_exec(call_id, self.name, "tool_input_rejected", "schema_invalid")
            return _error("question 不能为空。", "tool_input_rejected")
        ledger.terminal = Clarify(question)
        halt_tool_use(_agent_state, "turn_terminal")
        return ToolChunk(
            content=[TextBlock(text="已向用户提问，本轮结束。")],
            state=ToolResultState.SUCCESS,
        )


_REPORT_LOGGER = logging.getLogger("uvicorn.error.background_jobs")
_UNKNOWN_OUTCOME = "background_job_accept_outcome_unknown"


async def submit_oa_pending_report(
    scope: ReadToolScope, service: BackgroundJobService, client_request_id: str
) -> ReportJobSettled:
    """Accept the report on the verified bound session; one same-key retry if unknown."""

    session = authenticated_session.get()
    if session is None or not session_matches(scope):
        return ReportJobSettled("refused", "session_invalid")
    principal = session.principal
    key = oa_pending_report_key(principal, scope.session_id, client_request_id)
    for attempt in (1, 2):
        try:
            accepted = await service.submit(
                principal,
                kind=OA_PENDING_REPORT_KIND,
                params=OA_PENDING_REPORT_PARAMS,
                idempotency_key=key,
                session_id=scope.session_id,
            )
        except BackgroundJobError as error:
            if error.code == _UNKNOWN_OUTCOME and attempt == 1:
                continue
            _REPORT_LOGGER.info(
                "report_job stage=failed job=- rows=- elapsed_ms=- code=%s", error.code
            )
            if attempt == 2:
                # The first attempt's outcome is still unknown; a later failure
                # cannot prove it was never committed.
                return ReportJobSettled("unconfirmed", _UNKNOWN_OUTCOME)
            return ReportJobSettled("refused", error.code)
        job_id = str(accepted.job.job_id)
        _REPORT_LOGGER.info(
            "report_job stage=accepted job=%s rows=- elapsed_ms=- code=%s",
            job_id, "deduplicated" if accepted.deduplicated else "accepted",
        )
        return ReportJobSettled("accepted", "accepted", job_id)
    raise AssertionError("unreachable")


class ExportOAPendingReport(_ControlTool):
    """Fixed tool: queue the requester's OA pending report; the turn ends on its outcome."""

    name: str = EXPORT_OA_PENDING_REPORT
    description: str = (
        "用户要求把本人的 OA 待办导出、生成或下载为 Excel、表格或报表文件时调用。"
        "系统会在后台读取本人全部 OA 待办并生成文件，完成后在卡片中提供下载。"
        "直接调用即可，不需要先激活工具组或查询待办；不要和其他工具同时调用；调用后本轮结束。"
        "只是查看、询问或统计待办而没有要文件时不要调用。"
    )
    input_schema: dict[str, Any] = {  # fixed, code-owned schema
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }

    def __init__(
        self,
        ledger: TurnLedger,
        scope: ReadToolScope,
        service: BackgroundJobService,
        client_request_id: str,
    ) -> None:
        super().__init__(ledger)
        self._scope = scope
        self._service = service
        self._client_request_id = client_request_id

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        ledger = self._ledger
        if ledger.executions or _control_conflict(ledger, self.name):
            return _error("导出报表要单独调用，不能和其他工具一起用。", "control_call_conflict")
        # Interrupted mid-submit (turn deadline): the commit may have landed, so the
        # turn settles as unconfirmed and the original request can recover the job.
        ledger.terminal = ReportJobSettled("unconfirmed", "submit_interrupted")
        ledger.terminal = await submit_oa_pending_report(
            self._scope, self._service, self._client_request_id
        )
        halt_tool_use(_agent_state, "turn_terminal")
        return ToolChunk(
            content=[TextBlock(text="报表请求已处理，本轮结束。")],
            state=ToolResultState.SUCCESS,
        )


def _collect_turn_datasets(
    ledger: TurnLedger, capability_names: Mapping[str, str]
) -> tuple[bool, list[tuple[int, str, str, dict[str, Any], bool]]]:
    request = chat_read_request.get()
    temporary = request is not None and request.temporary
    selected_memo = request is not None and request.selected_memo is not None
    eligible: list[tuple[int, str, str, dict[str, Any], bool]] = []
    if not temporary:
        def _order_key(pair: tuple[int, Any]) -> tuple[int, int]:
            fallback_idx, exec_item = pair
            branch = exec_item.branch_id or ledger.read_call_order.get(exec_item.call_id)
            if branch and branch.startswith("b") and branch[1:].isdigit():
                return (0, int(branch[1:]))
            return (1, fallback_idx)

        ordered = [item for _, item in sorted(enumerate(ledger.executions), key=_order_key)]
        max_branch = max(
            (
                int(branch[1:])
                for item in ordered
                if (branch := item.branch_id or ledger.read_call_order.get(item.call_id))
                and branch.startswith("b")
                and branch[1:].isdigit()
            ),
            default=0,
        )
        next_fallback = max_branch + 1
        for item in ordered:
            branch = item.branch_id or ledger.read_call_order.get(item.call_id)
            if branch and branch.startswith("b") and branch[1:].isdigit():
                call_index = int(branch[1:])
            else:
                call_index = next_fallback
                next_fallback += 1
            capability = item.capability_id
            if (
                item.execution.status != "completed"
                or item.projected is None
                or capability not in capability_names
                or source_retention(capability) == "temporary"
                or not exposure_for(capability).allow_workbook_export
                or (selected_memo and capability == "desk.list_memos")
            ):
                continue
            eligible.append((
                call_index,
                capability,
                capability_names[capability],
                source_display_data(item.projected),
                capability in LOCAL_READS,
            ))
    return temporary, eligible


class ExportDatasetReport(_ControlTool):
    """Fixed tool: generate a new downloadable Excel workbook from verified turn query data."""

    name: str = EXPORT_DATASET_XLSX
    description: str = (
        "用户要求把本轮查到的业务数据导出、生成或下载为新的 Excel 表格文件时调用。"
        "先在本轮调用相关只读查询工具拿到真实数据，再单独调用本工具。"
        "支持用 transform 做分组汇总（group_by + aggregations）、"
        "行转列透视（pivot）和排序（sort_by）。"
        "columns 指定要导出的字段名（field，须来自真实结果或 transform 后字段）"
        "和中文列标题（label）。"
        "默认自动加序号列（include_seq=true）；"
        "汇总统计表可将 include_total_row 设为 true 自动在表尾汇总各数值列。"
        "只导出本人 OA 待办时用 export_oa_pending_report；"
        "若要求填回工作簿，请用当前开放的填表工具，校验失败请修正参数，不要改用本工具；"
        "只是查看回答不需要文件时不要调用。"
        "不要和其他工具同时调用；参数校验未通过会返回可用字段，可修正后重试。"
    )
    input_schema: dict[str, Any] = EXPORT_DATASET_INPUT_SCHEMA

    def __init__(
        self,
        ledger: TurnLedger,
        scope: ReadToolScope,
        service: BackgroundJobService,
        admission: DatasetExportAdmission,
        client_request_id: str,
        *,
        capability_names: Mapping[str, str],
    ) -> None:
        super().__init__(ledger)
        self._scope = scope
        self._service = service
        self._admission = admission
        self._client_request_id = client_request_id
        self._capability_names = capability_names
        self._attempts = 0

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        ledger = self._ledger
        if _control_conflict(ledger, self.name):
            return _error("导出表格要单独调用，不能和其他工具一起用。", "control_call_conflict")
        self._attempts += 1
        if self._attempts > SHEET_FILL_MAX_ATTEMPTS:
            return _error(
                "本轮导出表格重试次数已用完，请向用户说明原因。", "dataset_export_exhausted"
            )
        session = authenticated_session.get()
        if session is None or not session_matches(self._scope):
            return _error(_SESSION_TEXT, "session_invalid")
        try:
            proposal = DatasetExportProposal.model_validate(kwargs)
        except ValidationError:
            return _error(_PROPOSAL_FORMAT_TEXT, "dataset_export_rejected")
        temporary, eligible = _collect_turn_datasets(ledger, self._capability_names)
        try:
            plan = await self._admission.prepare(
                session.principal,
                self._scope.session_id,
                proposal,
                datasets=extract_turn_datasets(eligible),
                blocked_temporary=temporary,
                dataset_calls={index: capability for index, capability, *_ in eligible},
                idempotency_seed=self._client_request_id,
            )
        except SheetFillRejected as rejected:
            _REPORT_LOGGER.info(
                "dataset_export stage=rejected job=- rows=- elapsed_ms=- code=%s", rejected.code
            )
            return _error(rejected.message, "dataset_export_rejected")
        principal = session.principal
        key = uuid5(
            NAMESPACE_URL,
            f"eternalai:dataset-export:{principal.org_ctx.tenant_id}:{principal.ai_user_id}"
            f":{self._scope.session_id}:{self._client_request_id}",
        )
        ledger.terminal = ReportJobSettled("unconfirmed", "submit_interrupted")
        params = plan.model_dump(mode="json")
        for attempt in (1, 2):
            try:
                accepted = await self._service.submit(
                    principal,
                    kind=CHAT_DATASET_EXPORT_KIND,
                    params=params,
                    idempotency_key=key,
                    session_id=self._scope.session_id,
                )
            except BackgroundJobError as error:
                if error.code == _UNKNOWN_OUTCOME and attempt == 1:
                    continue
                _REPORT_LOGGER.info(
                    "dataset_export stage=failed job=- rows=- elapsed_ms=- code=%s", error.code
                )
                ledger.terminal = (
                    ReportJobSettled("unconfirmed", _UNKNOWN_OUTCOME)
                    if attempt == 2
                    else ReportJobSettled("refused", error.code)
                )
                break
            job_id = str(accepted.job.job_id)
            _REPORT_LOGGER.info(
                "dataset_export stage=accepted job=%s rows=%s elapsed_ms=- code=%s",
                job_id,
                plan.dataset_rows,
                "deduplicated" if accepted.deduplicated else "accepted",
            )
            ledger.terminal = ReportJobSettled(
                "accepted",
                "accepted",
                job_id,
                accepted_message="已开始生成 Excel 表格，生成后可在下方卡片下载。",
            )
            break
        halt_tool_use(_agent_state, "turn_terminal")
        return ToolChunk(
            content=[TextBlock(text="Excel 导出任务已提交，本轮结束。")],
            state=ToolResultState.SUCCESS,
        )


_PROPOSAL_FORMAT_TEXT = "提案参数格式不正确，请按工具 schema 重新提交。"
_ATTACHMENT_TEXT = "attachment_id 不是本轮附件，请使用 attachments 里的 attachment_id。"
_SESSION_TEXT = "登录状态已变化，本轮不能提交填表提案。"


class ProposeSheetFill(_ControlTool):
    """Fixed tool: propose mapping this turn's xlsx attachment onto approved fields.

    A valid proposal becomes the plan of a confirmation card and ends the turn; the model
    never supplies cell values, and nothing is queued until the user confirms the card.
    """

    name: str = PROPOSE_SHEET_FILL
    description: str = (
        "用户要求把本轮上传的 Excel 表格填好、补全或回填时调用，提交“列 → 字段”的映射提案。"
        "attachments 给出 attachment_id、工作表名、行数、表头（列字母 → 列名）、"
        "表头末行 header_row_end 和表内行内容 rows。"
        "可用来源：oa_pending（本人 OA 待办，key_column 为待办标题所在列；可填 status 状态、"
        "received_at 接收时间、created_at 创建时间、workflow_type_id 流程类型编号、"
        "todo_id 待办编号）；"
        "document（固定文档问答，key_column 为问题所在列；可填 quote 文档原文）；"
        "dataset（本轮可导出的只读查询结果，先调用相关查询工具，再单独调用本工具）。"
        "dataset 用 mode=append 按行填入，省略 key_column 和 key_field。"
        "用 mode=lookup 按已有索引列回填，指定 key_column 和结果中的 key_field。"
        "填写字段用实际结果字段名。结果有多个数据集或多次查询时，用 capability_id、dataset_path、"
        "call_index 指定来源。"
        "若明细需整理后再填，用 transform 的 group_by + aggregations 分组求和、计数或取极值。"
        "pivot 将字段值转成列，可同时用 aggregations 生成合计列。sort_by 按字段排序，可单独使用。"
        "fills 和 key_field 引用整理后的字段，透视列用实际列名。由系统计算，模型不得心算。"
        "若表头同时含多个维度列，应选用同时包含这些维度字段的交叉明细数据集"
        "并用 group_by + aggregations 合并多余维度，不要为同一工作表拆成多个映射。"
        "逐个处理表头非空且行数大于 header_row_end 的工作表，缺少可用来源、没有可填列"
        "或用户明确说不填的列入 skipped_sheets。"
        "每个工作表最多一个映射，fills 的列必须是表头非空的空白待填列。"
        "first_row 默认 header_row_end + 1。非 append 的 last_row 默认工作表末行。"
        "指定的目标行范围全为空白时可以用 append，省略 last_row 则按整理后的数据行数自动对齐。"
        "表头后有示例行或预置序号行需替换重填时，传 replace_existing=true（默认 false），"
        "first_row 设为示例行号；表头有“序号”列时传 seq_column（如 A）自动填 1..N"
        "（不要把序号列放进 fills）；"
        "若 rows 显示底部已有合计/总计行（如第 6 行含“合计”），传 footer_row=该行号，"
        "系统会自动把合计行整体下移并计算各数值列总计。"
        "按已有姓名/科室/单号等索引键回填时，用 lookup 并提供 key_column 和 key_field。"
        "系统校验通过后会给用户一张确认卡，用户确认后才在后台按方案填写"
        "（默认只填空白格，replace_existing=true 时替换示例/预置行）；"
        "不需要先查询 OA 待办或文档，取数由系统在确认后完成；"
        "不要和其他工具同时调用；校验未通过会返回原因，可修正后重试。"
    )
    input_schema: dict[str, Any] = PROPOSAL_INPUT_SCHEMA

    def __init__(
        self,
        ledger: TurnLedger,
        scope: ReadToolScope,
        admission: SheetFillAdmission,
        attachment_ids: frozenset[UUID],
        *,
        capability_names: Mapping[str, str],
    ) -> None:
        super().__init__(ledger)
        self._scope = scope
        self._admission = admission
        self._attachment_ids = attachment_ids
        self._capability_names = capability_names
        self._attempts = 0

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        ledger = self._ledger
        # Earlier read-only executions in this turn do not block a proposal: it executes
        # nothing and only ends the turn with a card. Siblings in the same response still do.
        if _control_conflict(ledger, self.name):
            return _error("填表提案要单独调用，不能和其他工具一起用。", "control_call_conflict")
        self._attempts += 1
        if self._attempts > SHEET_FILL_MAX_ATTEMPTS:
            return _error("本轮填表提案次数已用完，请让用户补充说明后重试。",
                          "sheet_fill_attempts_exhausted")
        session = authenticated_session.get()
        if session is None or not session_matches(self._scope):
            return _error(_SESSION_TEXT, "session_invalid")
        try:
            proposal = SheetFillProposal.model_validate(kwargs)
        except ValidationError:
            return self._rejected("sheet_fill_proposal_invalid", _PROPOSAL_FORMAT_TEXT)
        if proposal.attachment_id not in self._attachment_ids:
            return self._rejected("sheet_fill_proposal_invalid", _ATTACHMENT_TEXT)
        try:
            if any(mapping.source == "dataset" for mapping in proposal.mappings):
                temporary, eligible = _collect_turn_datasets(ledger, self._capability_names)
                plan, has_objects = await self._admission.propose_checked(
                    session.principal, self._scope.session_id, proposal,
                    datasets=extract_turn_datasets(eligible), blocked_temporary=temporary,
                    dataset_calls={index: capability for index, capability, *_ in eligible},
                )
            else:
                plan, has_objects = await self._admission.propose_checked(
                    session.principal, self._scope.session_id, proposal,
                )
        except SheetFillRejected as rejected:
            return self._rejected(rejected.code, rejected.message)
        _REPORT_LOGGER.info(
            "sheet_fill stage=proposed job=- rows=%s filled=- marked=- elapsed_ms=- code=ok"
            " sheets=%s skipped=%s transformed=%s",
            sum(mapping.last_row - mapping.first_row + 1 for mapping in plan.mappings),
            len(plan.mappings),
            len(plan.skipped_sheets),
            sum(mapping.transform is not None for mapping in proposal.mappings),
        )
        ledger.terminal = SheetFillProposed(
            plan.model_dump(mode="json"), has_non_cell_objects=has_objects
        )
        halt_tool_use(_agent_state, "turn_terminal")
        return ToolChunk(
            content=[TextBlock(text="填表提案已生成确认卡，本轮结束。")],
            state=ToolResultState.SUCCESS,
        )

    def _rejected(self, code: str, message: str) -> ToolChunk:
        self._ledger.sheet_fill_rejected_reason = message
        _REPORT_LOGGER.info(
            "sheet_fill stage=rejected job=- rows=- filled=- marked=- elapsed_ms=- code=%s",
            code,
        )
        return _error(message, "sheet_fill_proposal_rejected")


def _compact_results(ledger: TurnLedger, messages: Sequence[Msg]) -> list[Msg]:
    """Copy only changed messages and blocks. Warm history retains the original results."""
    projected = list(messages)
    registry = ledger.fact_registry
    if not registry or not registry.claims:
        return projected
    for index in reversed(range(len(messages))):
        message = messages[index]
        if message.role == "user":
            break
        content = list(message.content)
        changed = False
        for position, block in enumerate(content):
            if not isinstance(block, ToolResultBlock):
                continue
            item = ledger.physical_reads.get(block.id)
            if not item or not item.branch_id or item.task_id not in ledger.read_summaries:
                continue
            original = ledger.read_summaries[item.task_id]
            view = item.projected or {}
            compact = render_compact_tool_facts(
                registry, item.branch_id, view.get("coverage") or view.get("data"),
            )
            if compact:
                data = view.get("data") or {}
                extra = []
                if item.capability_id == "tijian.list_events":
                    extra = [f"活动 {r['id']} {r.get('title', '')} {r.get('status', '')}"
                             for r in data.get("items", []) if r.get("id") is not None]
                elif ledger.summary_questions(item.branch_id, item.capability_id):
                    extra = descriptive_rows(item.capability_id, data)
                    if item.capability_id == "zhzx.get_situation":
                        extra.extend(f"{label} {data[field]}" for field, label in (
                            ("commander", "指挥长"), ("duty_leader", "值班长"),
                            ("duty_police", "值班警力"), ("reserve_police", "备勤警力"),
                        ) if data.get(field))
                        if names := data.get("unit_leader_names"):
                            extra.append(f"主班领导 {'、'.join(names)}")
                if extra:
                    compact += "\n" + "；".join(extra)
                content[position] = block.model_copy(update={"output": [TextBlock(text=compact)]})
                changed = True
            if block.id not in ledger.measured_calls:
                ledger.measured_calls.add(block.id)
                ledger.tool_bytes_before += len(original.encode())
                ledger.tool_bytes_after += len((compact or original).encode())
        if changed:
            projected[index] = message.model_copy(update={"content": content})
    return projected


class M1Middleware(MiddlewareBase):
    """Outermost layer: terminal short-circuit, exposure snapshots, call ids."""

    def __init__(
        self,
        catalog: ToolCatalog,
        ledger: TurnLedger,
        *,
        group_of: Mapping[str, str],
        model: ChatModelBase,
        max_tool_tokens: int,
        model_name: str,
        prompt_version: str,
        knowledge: Sequence[str] = (),
        knowledge_digest: str | None = None,
        authorization_recheck: Callable[[str], bool] | None = None,
        user_skill_turn: UserSkillTurn | None = None,
    ) -> None:
        self._catalog = catalog
        self._authorization_recheck = authorization_recheck
        self._user_skill_turn = user_skill_turn
        # Bounded once per turn by the runtime; never part of AgentState.
        self._knowledge = tuple(knowledge)
        self._knowledge_digest = knowledge_digest
        self._ledger = ledger
        self._group_of = group_of
        self._read_model, self._tool_budget = model, max_tool_tokens
        self._model_name = model_name
        self._prompt_version = prompt_version
        self._fingerprints = {tool.name: tool.binding.fingerprint for tool in catalog.tools}
        self._call_index = 0
        self._reconciled_call = 0
        self._grouped_toolkit: Toolkit | None = None
        self._initial_read_names: frozenset[str] = frozenset()

    async def expose_first_turn_reads(
        self, agent: Agent, model: ChatModelBase, max_tool_tokens: int,
        *, priority: tuple[str, ...] = (), include_defaults: bool = True,
    ) -> None:
        grouped = agent.toolkit
        basic, *groups = grouped.tool_groups
        eligible = {
            tool.name for tool in self._catalog.tools
            if tool.name in self._ledger.read_sources
            and tool.kind == "read" and tool.binding.capability_type == "query"
        }
        tools = {tool.name: tool for group in groups for tool in group.tools}
        active = agent.state.tool_context.activated_groups
        preferred = [
            tool.name for capability in priority for tool in self._catalog.tools
            if tool.capability_id == capability
        ]
        defaults = FIRST_TURN_READ_TOOLS if include_defaults else ()
        ordered = [
            name for name in dict.fromkeys((*preferred, *defaults))
            if name in eligible and name in tools and self._group_of[name] not in active
        ]
        plan = self._ledger.semantic_turn
        if (not self._call_index and plan and any(
            "menjin" in n.domains and n.target_entities for n in plan.executable
        ) and any(self._ledger.business_tools.get(n) == "menjin.list_gates" for n in ordered)):
            ordered = [name for name in ordered if self._ledger.business_tools.get(name)
                       not in {"menjin.get_stats", "menjin.get_in_prison"}]
        while ordered:
            names = frozenset(ordered)
            initial = Toolkit(
                tools=[*basic.tools, *(tools[name] for name in ordered)],
                tool_groups=[
                    ToolGroup(
                        name=group.name, description=group.description,
                        instructions=group.instructions,
                        tools=[tool for tool in group.tools if tool.name not in names],
                    )
                    for group in groups
                ],
                meta_tool_response_template=M1_TEMPLATE,
            )
            # Reset validates the next model's schemas against the original grouped toolkit.
            initial.builtin_meta_tool = grouped.builtin_meta_tool
            schemas = await initial.get_tool_schemas(active)
            if await model.count_tokens([], schemas) <= max_tool_tokens:
                self._grouped_toolkit = grouped
                self._initial_read_names = names
                agent.toolkit = initial
                return
            ordered.pop()

    def is_read_response(
        self, calls: list[ToolCallBlock], exposed: frozenset[str],
    ) -> bool:
        ledger = self._ledger
        names = [call.name for call in calls]
        if not names:
            return False
        if len(names) > 1:
            # Inactive catalog reads can only yield SDK discovery errors. Never mix
            # unknown tools, actions or controls into a parallel read batch.
            return any(name in exposed for name in names) and all(
                ledger.batch_read_source(name) is not None for name in names
            )
        if names[0] not in exposed:
            return False
        if names[0] in WORKBOOK_TOOLS and ledger.workbook is not None:
            return True
        if names == [RESET_TOOLS] and ledger.compound_read:
            try:
                requested = json.loads(calls[0].input)
            except ValueError:
                return False
            if not isinstance(requested, dict):
                return False
            return all(
                type(value) is bool and (not value or key in ledger.pure_read_groups)
                for key, value in requested.items()
            )
        if (
            names in ([ASK_USER], [PROPOSE_SHEET_FILL], [EXPORT_DATASET_XLSX])
            and ledger.compound_read
            and ledger.executions
        ):
            # One terminal follow-up may use the remaining read turn after compound reads.
            return True
        return ledger.batch_read_source(names[0]) is not None

    async def on_system_prompt(self, agent: Agent, current_prompt: str) -> str:
        if self._grouped_toolkit is not None:
            if self._call_index:
                # The SDK reads the next tool schemas after this prompt hook runs.
                agent.toolkit = self._grouped_toolkit
                self._grouped_toolkit = None
                self._initial_read_names = frozenset()
            else:
                current_prompt += (
                    "\n首轮已提供的只读工具可直接调用，其他工具仍从目录选组。"
                )
        ledger = self._ledger
        gate_directory = any(
            item.capability_id == "menjin.list_gates" and item.execution.status == "completed"
            for item in ledger.executions
        )
        if self._call_index and ledger.semantic_turn and (gate_directory or any(
            n.depends_on or any(p.priority and p.domain in n.domains
                                for p in DEFAULT_REGISTRY.packs)
            for n in ledger.semantic_turn.nodes
        )):
            ledger.reconcile_facts()
            self._reconciled_call = self._call_index + 1
            unlocked = dict(ledger.semantic_facts.unlocked_nodes)
            request = chat_read_request.get()
            priority: list[str] = []
            for node in ledger.active_plan().executable:
                if gate_directory and "menjin" in node.domains and node.target_entities:
                    priority.extend(("menjin.get_stats", "menjin.get_in_prison"))
                if ledger.question_answered(node.id):
                    continue
                for pack in DEFAULT_REGISTRY.packs:
                    if pack.domain in node.domains:
                        priority.extend(pack.priority)
                if node.id not in unlocked:
                    continue
                if "zhzx" in node.domains and len(node.time_scope.compiled) > 1:
                    priority.append("zhzx.list_daily_reports")
                priority.extend(t.capability_id for t in self._catalog.tools
                                if t.capability_id.partition(".")[0] in node.domains
                                and exposure_for(t.capability_id).allow_model)
            if request and request.card_context:
                priority = [c for c in priority if c in request.card_capabilities]
            if priority:
                await self.expose_first_turn_reads(
                    agent, self._read_model, self._tool_budget,
                    priority=tuple(dict.fromkeys(priority)), include_defaults=False,
                )
        active = agent.state.tool_context.activated_groups
        promoted = (
            {self._group_of[name] for name in self._initial_read_names}
            if self._ledger.semantic_turn is not None else set()
        )
        texts = [
            f'<group name="{group.name}">{group.instructions}</group>'
            for group in self._catalog.groups
            if group.instructions and (group.name in promoted or group.name in active)
        ]
        prompt = current_prompt
        if texts:
            block = "\n".join(texts)
            prompt = f"{prompt}\n<tool-instructions>\n{block}\n</tool-instructions>"
        if self._knowledge:
            payload = json.dumps(
                {"semantic_system_knowledge": list(self._knowledge)},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            prompt = f"{prompt}\n<knowledge>\n{KNOWLEDGE_SYSTEM_PROMPT}\n{payload}\n</knowledge>"
        return prompt

    async def on_model_call(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., Awaitable[ChatResponse | AsyncGenerator[ChatResponse, None]]],
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        ledger = self._ledger
        if ledger.terminal is not None:
            # Before every guard check, including the SDK's forced summary
            # call at max_iters: no provider call, no budget, no snapshot.
            terminal = ledger.terminal
            text = terminal.question if isinstance(terminal, Clarify) else TERMINAL_TEXT
            return ChatResponse(
                content=[TextBlock(text=text)],
                is_last=True,
                finished_reason=FinishedReason.COMPLETED,
            )
        self._call_index += 1
        index = self._call_index
        if ledger.semantic_turn and index > 1:
            if self._reconciled_call != index:
                ledger.reconcile_facts()
            reason = ledger.batch_halt_reason()
            if reason:
                halt_tool_use(agent.state, reason)
            tail = dependency_context(ledger)
            if ledger.fact_registry and ledger.fact_registry.claims:
                input_kwargs = {**input_kwargs, "messages": _compact_results(
                    ledger, input_kwargs["messages"],
                )}
                instructions = render_trailing_facts_message(
                    ledger.fact_registry, ledger.semantic_turn, ledger.semantic_facts,
                    ledger.direct_answers,
                )
                tail = f"{tail}\n{instructions}" if tail else instructions
            if tail:
                input_kwargs = {**input_kwargs, "messages": [
                    *input_kwargs["messages"], UserMsg(name="user", content=tail),
                ]}
            if tool_halt_reason(agent.state) in {
                "duplicate_success_limit", "duplicate_failure_limit", "dependency_locked",
            }:
                input_kwargs = {**input_kwargs, "tools": [], "tool_choice": None}
        tools: list[dict[str, Any]] = input_kwargs.get("tools") or []
        digests: dict[str, str] = {}
        for tool in tools:
            function = tool.get("function")
            name = function.get("name") if isinstance(function, dict) else None
            if isinstance(name, str):
                digests[name] = hashlib.sha256(canonical_json(tool).encode("utf-8")).hexdigest()
        messages = input_kwargs["messages"]
        system_prompt = (messages[0].get_text_content() or "") if messages else ""
        binding = prompt_version_binding(
            resource_id=AGENT_PROMPT_RESOURCE_ID,
            version=self._prompt_version,
            model=self._model_name,
            prompts=(system_prompt,),
            response_schema={
                "tools": [[name, digest] for name, digest in digests.items()],
                "group_rules": GROUP_RULES,
                "knowledge_items_digest": self._knowledge_digest,
            },
        )
        ledger.calls[index] = CallSnapshot(
            call_index=index,
            tool_digests=digests,
            capability_fingerprints={
                name: self._fingerprints[name] for name in digests if name in self._fingerprints
            },
            binding=binding,
        )
        generation = ledger.generation
        if generation is not None:
            generation.finish_reason = generation.output_tokens = None
        token = read_generation.set(generation)
        try:
            response = await next_handler(**input_kwargs)
        finally:
            read_generation.reset(token)
        if isinstance(response, ChatResponse):
            calls = [block for block in response.content if isinstance(block, ToolCallBlock)]
            if any(c.name == EXPORT_DATASET_XLSX for c in calls):
                ledger.fact_registry = None
            request = chat_read_request.get()
            if request is not None:
                ledger.preflight_batch(calls, request, digests)
            names: list[str] = []
            for block in calls:
                ledger.call_of[block.id] = index
                names.append(block.name)
                if block.name == "browser__form__fill_stop" and block.name in ledger.browser_tools:
                    _log_d_input_shape(block)
            ledger.response_tools[index] = tuple(names)
            if (
                request is not None
                and request.progress is not None
                and any(
                    name in {
                        EXPORT_OA_PENDING_REPORT,
                        EXPORT_DATASET_XLSX,
                        PROPOSE_SHEET_FILL,
                        *FILL_TOOLS,
                        PROPOSE_USER_SKILL,
                    }
                    or name in ledger.browser_tools
                    or name in ledger.user_skill_tools
                    for name in names
                )
                and not await request.progress.seal()
            ):
                raise ChatReadCancelled("chat_read_cancelled")
            user_skill_turn = self._user_skill_turn
            if user_skill_turn is not None and any(
                name in ledger.user_skill_tools for name in names
            ):
                # Whole response: decided before any of its calls is dispatched.
                ledger.terminal = await handle_user_skill_response(
                    user_skill_turn, ledger, calls,
                )
                return ChatResponse(
                    content=[TextBlock(text=TERMINAL_TEXT)],
                    is_last=True,
                    id=response.id,
                    usage=response.usage,
                    finished_reason=FinishedReason.COMPLETED,
                )
            selected = next((name for name in names if name in ledger.authorization_tools), None)
            if selected is not None and selected in digests and ledger.parallel_reads and (
                ledger.compound_read or len(names) > 1
                or (ledger.executions and len(ledger.selected_sources) > 1)
            ):
                ledger.compound_read = True
                return response
            if selected is not None:
                # The legacy single-authorization path dispatches no model calls.
                capability_id = ledger.authorization_tools[selected]
                recheck = self._authorization_recheck
                passed = recheck is not None and recheck(capability_id)
                ledger.terminal = AuthorizationRequired(capability_id, passed)
                logging.getLogger("uvicorn.error.agentscope_runtime").info(
                    "agentscope_mcp_authorization recheck=%s calls=%s turn=%s",
                    int(passed), len(names), current_turn_id(),
                )
                return ChatResponse(
                    content=[TextBlock(text=TERMINAL_TEXT)],
                    is_last=True,
                    id=response.id,
                    usage=response.usage,
                    finished_reason=FinishedReason.COMPLETED,
                )
        return response

    async def on_acting(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., AsyncGenerator[Any, None]],
    ) -> AsyncGenerator[Any, None]:
        call_id = input_kwargs["tool_call"].id
        if call_id in self._ledger.dependency_hints:
            yield ToolResponse(
                content=[TextBlock(text=self._ledger.dependency_hints[call_id])],
                state=ToolResultState.ERROR, metadata={"error_code": "dependency_locked"},
            )
            return
        if call_id in self._ledger.rejected_questions:
            yield ToolResponse(
                content=[TextBlock(text="子问条件不匹配。请用 question_ref 指明可执行子问编号。")],
                state=ToolResultState.ERROR, metadata={"error_code": "question_not_executable"},
            )
            return
        if call_id in self._ledger.rejected_details:
            yield ToolResponse(
                content=[TextBlock(text="用户未明确要求此项明细或已拒绝。请仅使用获准的汇总，勿重试。")],
                state=ToolResultState.ERROR, metadata={"error_code": "detail_not_requested"},
            )
            return
        token = current_tool_call_id.set(call_id)
        try:
            async for item in next_handler(**input_kwargs):
                yield item
        finally:
            current_tool_call_id.reset(token)

    def classify_tool_error(
        self,
        tool_call_id: str,
        name: str,
        metadata: Mapping[str, Any],
        state: AgentState,
    ) -> ToolErrorKind:
        """Split ERROR results into discovery errors and business errors."""

        ledger = self._ledger
        code = metadata.get("error_code")
        # SDK argument validation can fail before on_acting.
        if tool_call_id in ledger.rejected_questions:
            if tool_call_id in ledger.dependency_hints:
                # The guard stops execution immediately for business errors. Defer
                # dependency and duplicate limits to the next model boundary.
                return "discovery"
            return ledger.rejected_questions[tool_call_id]
        if tool_call_id in ledger.rejected_details:
            return ledger.rejected_details[tool_call_id]
        if code == "duplicate_success_limit":
            return "discovery"
        if code in DISCOVERY_CODES or name == RESET_TOOLS:
            return "discovery"
        request = chat_read_request.get()
        if (
            code is not None
            and name in ledger.read_sources
            and (request is None or not request.invalidated)
        ):
            # A callable source can reject independently of its peers.
            return "discovery"
        if code is not None:
            # Executor or Gateway outcome; the executor already recorded it.
            return "business"
        if name in WORKBOOK_TOOLS and name not in FILL_TOOLS and ledger.workbook is not None:
            return "discovery"
        # SDK input rejection happens before WorkbookTool.call; retain the failed card.
        if name in FILL_TOOLS and ledger.workbook is not None and ledger.terminal is None:
            ledger.sheet_attempts += 1
            ledger.sheet_outcome = failure(
                ledger.workbook.pointer.filename, "sheet_fill_params_invalid",
                ledger.sheet_attempts,
            )
            if ledger.sheet_attempts >= 3:
                ledger.terminal = ledger.sheet_outcome
                return "business"
            return "discovery"
        # No metadata: the framework refused the call before the tool ran.
        if name not in ledger.business_tools and name not in CONTROL_TOOLS:
            return "discovery"
        if name in ledger.business_tools:
            snapshot = ledger.snapshot_for(tool_call_id)
            if (
                snapshot is None
                or name not in snapshot.tool_digests
                or (
                    self._group_of.get(name) not in state.tool_context.activated_groups
                    and name not in self._initial_read_names
                )
            ):
                return "discovery"
        # An exposed tool whose arguments the SDK rejected.
        logging.getLogger("uvicorn.error.agentscope_runtime").info(
            "agentscope_write_rejected code=schema_invalid stage=framework_validation turn=%s",
            current_turn_id(),
        )
        ledger.record_pre_exec(tool_call_id, name, "tool_input_rejected", "schema_invalid")
        return "discovery" if name in ledger.read_sources else "business"


__all__ = (
    "AGENT_PROMPT_RESOURCE_ID",
    "ASK_USER",
    "CONTROL_TOOLS",
    "DISCOVERY_CODES",
    "EXPORT_DATASET_XLSX",
    "EXPORT_OA_PENDING_REPORT",
    "PROPOSE_SHEET_FILL",
    "M1_TEMPLATE",
    "REPORT_UNSUPPORTED",
    "RESET_TOOLS",
    "TERMINAL_TEXT",
    "M1Middleware",
    "AskUser",
    "AuthorizationPlaceholder",
    "BrowserTool",
    "ExportDatasetReport",
    "ExportOAPendingReport",
    "M1ResetTools",
    "ProposeSheetFill",
    "ProposeWrite",
    "ReportUnsupported",
    "TurnToolkit",
    "build_turn_toolkit",
    "submit_oa_pending_report",
)
