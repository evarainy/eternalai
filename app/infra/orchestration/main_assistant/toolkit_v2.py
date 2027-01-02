"""Per-turn, policy-visible tools. The model alone selects groups and capabilities."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from agentscope.message import TextBlock, ToolResultState
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.state import AgentState
from agentscope.tool import (
    FunctionTool,
    RegisteredTool,
    ResetTools,
    ToolBase,
    ToolChunk,
    ToolGroup,
    Toolkit,
)

from app.chat_sources import (
    COMPOSITE_READ_SOURCES,
    LOCAL_READS,
    ZHYW_METRIC_LABELS,
    ChatReadRequest,
    SourceAction,
    SourceBranch,
    SourceClarification,
    source_retention,
)
from app.evidence.table_compute import run_table_compute
from app.infra.llm.agentscope_chat import TurnLimits
from app.infra.orchestration.agentscope_read_tools import (
    MAX_TOOL_RESULT_BYTES,
    AgentScopeRuntimeDependencies,
    ReadToolScope,
    TurnReadEvidence,
)
from app.infra.orchestration.agentscope_runtime.catalog import (
    G_MAX,
    GROUP_BY_TARGET,
    LOCAL_GROUP_BY_SOURCE,
    READ_WORKFLOW_IDS,
    WRITE_GROUP_BY_TARGET,
    CatalogGroup,
    CatalogTool,
    ToolCatalog,
    ToolKind,
    VisibleCatalog,
)
from app.infra.orchestration.agentscope_runtime.im_broadcast_tool import (
    IMBroadcastTurnContext,
    ListOrgStructure,
    ProposeIMBroadcast,
    ResolveOrgRecipients,
)
from app.infra.orchestration.agentscope_runtime.ledger import TurnLedger, current_tool_call_id
from app.infra.orchestration.agentscope_runtime.toolkit import (
    CONTROL_TOOLS,
    M1_TEMPLATE,
    AskUser,
    BrowserTool,
    ExportDatasetReport,
    ExportOAPendingReport,
    ProposeWrite,
    ReportUnsupported,
)
from app.infra.orchestration.main_assistant.middleware_v2 import (
    V2Middleware,
    export_requested,
)
from app.infra.orchestration.main_assistant.policy import allow_experiment_read, read_only
from app.knowledge.capability_selection import (
    CandidateBinding,
    ToolDefinitionRejected,
    canonical_json,
    capability_fingerprint,
    project_tool_input_schema,
    validate_tool_text,
)
from app.ports.capability_registry import (
    CAPABILITY_NAME_MAX_LENGTH,
    CAPABILITY_SHORT_DESCRIPTION_MAX_LENGTH,
)
from app.ports.runtime import chat_client_request_id
from app.semantics.capability_cards import (
    card_for,
    render_description,
    render_parameter_descriptions,
)
from app.semantics.contracts import is_explicit_detail_authorized
from app.semantics.registry import exposure_for

if TYPE_CHECKING:
    from agentscope.model import ChatModelBase

_RESERVED = CONTROL_TOOLS | {
    "catalog__explore",
    "clarify_branch",
    "compute_evidence_table",
    "reset_tools",
}
_ALLOW = PermissionDecision(behavior=PermissionBehavior.ALLOW, message="approved read")


_LOG = logging.getLogger("uvicorn.error.main_assistant")


def _group_description(tools: list[CatalogTool]) -> str:
    return "、".join(t.description.partition("：")[0] for t in tools)


def build_catalog_v2(visible: VisibleCatalog, *, readonly: bool) -> ToolCatalog:
    """Reuse the projection and binding contract without legacy selection instructions."""
    candidates = [(spec, False) for spec in visible.capabilities]
    if not readonly:
        candidates.extend((spec, True) for spec in visible.authorization_required)
    excluded: Counter[str] = Counter()
    names = Counter(spec.capability_id.replace(".", "__") for spec, _ in candidates)
    groups: dict[str, list[CatalogTool]] = defaultdict(list)
    for spec, placeholder in candidates:
        cid = spec.capability_id
        kind: ToolKind = (
            "authorization"
            if placeholder
            else ("read" if spec.type == "query" or cid in READ_WORKFLOW_IDS else "write")
        )
        if readonly and (kind != "read" or not allow_experiment_read(cid)):
            excluded["experiment_restricted"] += 1
            continue
        name = cid.replace(".", "__")
        if name in _RESERVED or names[name] != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
            excluded["tool_name_invalid"] += 1
            continue
        if kind == "write":
            group = WRITE_GROUP_BY_TARGET.get(spec.target_system)
        else:
            group = GROUP_BY_TARGET.get(spec.target_system, "general_query")
            if spec.target_system is None:
                group = LOCAL_GROUP_BY_SOURCE.get(cid.partition(".")[0], group)
        if not group:
            excluded["group_unmapped"] += 1
            continue
        try:
            validate_tool_text(spec.name, max_chars=CAPABILITY_NAME_MAX_LENGTH)
            validate_tool_text(
                spec.short_description,
                max_chars=CAPABILITY_SHORT_DESCRIPTION_MAX_LENGTH,
            )
            schema = project_tool_input_schema(spec.input_schema)
            if kind == "read":
                card = card_for(cid)
                properties = schema["properties"]
                render_parameter_descriptions(card, properties)
                if card.scope_family:
                    properties["scope_mode"] = {
                        "type": "string", "enum": ["previous", "new"],
                        "description": "延续已核实范围传 previous，仅填更正项；新查询传 new。",
                    }
                if cid in LOCAL_READS and source_retention(cid) == "temporary":
                    for key in ("page", "page_size"):
                        if key not in spec.input_schema.get("required", ()):
                            properties.pop(key, None)
                schema = project_tool_input_schema(schema)
        except ToolDefinitionRejected as rejected:
            excluded[rejected.reason] += 1
            continue
        groups[group].append(
            CatalogTool(
                name=name,
                capability_id=cid,
                group=group,
                description=f"{spec.name}：{spec.short_description}",
                input_schema=schema,
                schema_digest=hashlib.sha256(canonical_json(schema).encode()).hexdigest(),
                binding=CandidateBinding(
                    capability_id=cid,
                    version=spec.version,
                    fingerprint=capability_fingerprint(spec),
                    capability_type=spec.type,
                    target_system=spec.target_system,
                    intent_tags=tuple(spec.intent_tags),
                ),
                kind=kind,
            )
        )
    tools: list[CatalogTool] = []
    listing: list[CatalogGroup] = []
    for base, entries in sorted(groups.items()):
        entries.sort(key=lambda x: x.capability_id)
        for index in range(0, len(entries), G_MAX):
            group = base if not index else f"{base}_{index // G_MAX + 1}"
            chunk = [replace(item, group=group) for item in entries[index : index + G_MAX]]
            tools.extend(chunk)
            listing.append(
                CatalogGroup(
                    group,
                    _group_description(chunk),
                    None,
                    tuple(item.name for item in chunk),
                )
            )
    return ToolCatalog(
        tuple(tools), tuple(listing), len(candidates), tuple(sorted(excluded.items()))
    )


def _result(text: str, error: str | None = None) -> ToolChunk:
    return ToolChunk(
        content=[TextBlock(text=text)],
        state=ToolResultState.ERROR if error else ToolResultState.SUCCESS,
        metadata={"error_code": error} if error else {},
    )


_COMPUTE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["evidence_id", "operation"],
    "properties": {
        "evidence_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
        "operation": {"enum": ["filter", "group_by", "aggregate", "delta", "pct_change", "rank"]},
        "field": {"type": "string", "minLength": 1},
        "table": {"type": "string", "minLength": 1},
        "denominator_table": {"type": "string", "minLength": 1},
        "denominator_field": {"type": "string", "minLength": 1},
        "filters": {"oneOf": [
            {"type": "object"},
            {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["field", "op"],
                "properties": {
                    "field": {"type": "string"},
                    "op": {"enum": ["eq", "ne", "lt", "lte", "gt", "gte"]},
                    "value": {"type": ["string", "number", "boolean", "null"]},
                    "other_field": {"type": "string"},
                },
                "oneOf": [{"required": ["value"]}, {"required": ["other_field"]}],
            }},
        ]},
        "group_by": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
        "aggregate": {"enum": ["sum", "count", "avg", "min", "max", "distinct_count"]},
        "scope": {"enum": ["完整", "本次返回"]},
        "top": {"type": "integer", "minimum": 1},
        "descending": {"type": "boolean"},
    },
}


@dataclass(slots=True)
class TurnToolkitV2:
    toolkit: Toolkit
    middleware: V2Middleware
    catalog_mode: Literal["flat", "grouped"]
    tool_tokens: int


class _ResetGroups(ResetTools):
    """Leave activation to AgentScope, with the same count and schema-size budgets."""

    is_concurrency_safe = False

    def __init__(self, toolkit: Toolkit, model: ChatModelBase, turn: V2Middleware) -> None:
        super().__init__(groups=toolkit.tool_groups, response_template=M1_TEMPLATE)
        self.toolkit, self.model, self.turn = toolkit, model, turn
        self.count = 0

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        limits = self.turn.limits
        async with self.turn.ledger.reset_lock:
            if self.count >= limits.max_resets:
                return _result("工具组切换次数已用完。", "reset_limit_reached")
            target = [name for name, active in kwargs.items() if active is True]
            if len(target) > limits.max_groups_per_reset:
                return _result("请减少同时激活的组。", "reset_too_many_groups")
            schemas = await self.toolkit.get_tool_schemas(target)
            if await self.model.count_tokens([], schemas) > limits.max_tool_tokens:
                return _result("工具定义过大，请减少激活的组。", "reset_budget_exceeded")
            if not await self.turn.active(_agent_state):
                return _result("本轮工具调用已停止。", "tool_use_halted")
            previous = set(_agent_state.tool_context.activated_groups)
            result = await super().call(_agent_state, **kwargs)
            if result.state == ToolResultState.SUCCESS:
                self.count += 1
                self.turn.control_progress.update(
                    ("activate_tool_group", name)
                    for name in _agent_state.tool_context.activated_groups
                    if name not in previous
                )
            return result


def _conflict(ledger: TurnLedger, name: str) -> bool:
    index = ledger.call_of.get(current_tool_call_id.get() or "")
    return (
        index is None or ledger.terminal is not None or ledger.response_tools.get(index) != (name,)
    )


def _authorization(
    tool: CatalogTool,
    ledger: TurnLedger,
    recheck: Callable[[str], bool] | None,
) -> FunctionTool:
    async def explain(**kwargs: Any) -> ToolChunk:
        call_id = current_tool_call_id.get()
        if not call_id:
            return _result("无法核实当前查询。", "policy_denied")
        allowed = bool(recheck and recheck(tool.capability_id))
        code = "mcp_authorization_required" if allowed else "policy_denied"
        summary = "请先完成本人业务系统授权。" if allowed else "当前登录无权查询此来源。"
        ledger.blocked_read_branches.append(
            SourceBranch(
                id=ledger.branch_id(call_id),
                target=ledger.read_labels[tool.capability_id],
                source=ledger.read_sources[tool.name],
                capability_id=tool.capability_id,
                capability_version=tool.binding.version,
                status="blocked",
                error_code=code,
                retention=source_retention(tool.capability_id),
                summary=summary,
                actions=[
                    SourceAction(
                        kind="open_source",
                        label="打开业务连接入口",
                        destination="mcp_connections",
                    )
                ]
                if allowed
                else [],
            )
        )
        return _result(summary, code)

    return FunctionTool(
        explain,
        name=tool.name,
        description=tool.description,
        input_schema=tool.input_schema,
        is_read_only=True,
        permission=_ALLOW,
    )


def _internal_tools(
    catalog: ToolCatalog, middleware: V2Middleware, actions: list[ToolGroup],
) -> list[ToolBase]:
    ledger, evidence = middleware.ledger, middleware.evidence

    async def explore(group: str | None = None) -> ToolChunk:
        if group is None and actions:
            middleware.control_progress.add(("catalog__explore", ""))
            return _result(canonical_json({"groups": {
                **{g.name: g.description for g in catalog.groups},
                **{g.name: g.description for g in actions},
            }}))
        for action in actions:
            if group == action.name:
                middleware.control_progress.add(("catalog__explore", group))
                entries = [
                    {"name": item.name, "description": item.description} for item in action.tools
                ]
                middleware.exposed_names.update(item.name for item in action.tools)
                return _result(canonical_json({"tools": entries}))
        if (group is None and len(catalog.tools) > G_MAX) or (
            group is not None and not any(t.group == group for t in catalog.tools)
        ):
            groups = {item.name: item.description for item in catalog.groups if item.tool_names}
            if groups:
                middleware.control_progress.add(("catalog__explore", ""))
            return _result(canonical_json({"groups": groups}))
        entries = [
            {
                "group": t.group,
                "name": t.name,
                "capability_id": t.capability_id,
                "kind": t.kind,
                "description": t.description,
            }
            for t in catalog.tools
            if group is None or group == t.group
        ]
        if entries:
            middleware.control_progress.add(("catalog__explore", group or ""))
            middleware.exposed_names.update(entry["name"] for entry in entries)
        return _result(canonical_json({"tools": entries}))

    async def clarify(capability_id: str, question: str) -> ToolChunk:
        call_id = current_tool_call_id.get()
        tool = middleware.read_tool(capability_id)
        if not tool or not call_id or not question.strip():
            return _result("请指定可见的查询和该分支缺少的信息。", "invalid_clarification")
        batch = ledger.response_tools.get(ledger.call_of[call_id], ())
        if tool.name in batch or not middleware.can_clarify(tool.capability_id):
            return _result("该能力已有调用、已追问或已受阻，不要再追问。")
        middleware.protect(tool.capability_id)
        ledger.admit_branch(call_id)
        branch_id = ledger.branch_id(call_id)
        ledger.blocked_read_branches.append(
            SourceBranch(
                id=branch_id,
                target=ledger.read_labels[tool.capability_id],
                source=ledger.read_sources[tool.name],
                capability_id=tool.capability_id,
                capability_version=tool.binding.version,
                status="not_run",
                summary="待补充查询条件。",
                retention=source_retention(tool.capability_id),
            )
        )
        middleware.clarifications.append(
            SourceClarification(question=question.strip(), branch_id=branch_id)
        )
        return _result(f"已为 {branch_id} 记录局部追问。请继续其余可独立完成的查询。")

    async def compute(evidence_id: str, **options: Any) -> ToolChunk:
        task = next(
            (key for key, rec in evidence.by_task.items() if rec.evidence_id == evidence_id), None
        )
        call_id = current_tool_call_id.get()
        if not task or not call_id or task in await middleware.blocked():
            return _result("本轮没有可用的对应证据。", "evidence_unavailable")
        middleware.computed_from[call_id] = task
        dataset = evidence.by_task[task].dataset
        tenant, user, session, turn = evidence.owner
        try:
            record = evidence.store.get(
                evidence_id,
                tenant_id=tenant,
                ai_user_id=user,
                session_id=session,
                turn_id=turn,
                source=dataset.source,
                scope=dataset.scope,
                version=dataset.version,
            )
            if "group_by" in options:
                options["group_by"] = tuple(options["group_by"])
            await middleware.request.emit("computing", label="计算已授权数据")
            if "scope" in options:
                options["scope"] = {"完整": "complete", "本次返回": "partial_returned_only"}[
                    options["scope"]
                ]
            result = run_table_compute(record, **options)
        except (PermissionError, ValueError, TimeoutError) as exc:
            code = str(exc)
            if not re.fullmatch(r"[a-z_]{1,64}", code):
                raise
            return _result("计算未完成。", code)
        text = json.dumps(
            {
                "evidence_id": evidence_id,
                "operation": options["operation"],
                "table": options.get("table", dataset.primary_table),
                "field": options.get("field", "value"), "group_by": options.get("group_by", ()),
                "filters": options.get("filters", {}), "compute_scope": result.compute_scope,
                "gaps": result.gaps,
                "计算范围": "完整" if result.compute_scope == "complete" else "仅按本次返回",
                "result_rows": result.result_rows,
                "说明": "分母为零，变化率未知。" if "zero_denominator" in result.gaps else "",
            },
            ensure_ascii=False, default=str, allow_nan=False,
        )
        if len(text.encode()) > MAX_TOOL_RESULT_BYTES:
            return _result("计算结果过大，请缩小范围或先聚合。", "compute_output_too_large")
        digest = hashlib.sha256(canonical_json((evidence_id, options)).encode()).hexdigest()
        middleware.control_progress.add(("compute_evidence_table", digest))
        return _result(text)

    return [
        FunctionTool(
            explore,
            name="catalog__explore",
            description="小目录全列。大目录先列组，传 group 展开。用 reset_tools 激活。",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {"group": {"type": "string"}},
            },
            is_read_only=True,
            permission=_ALLOW,
        ),
        FunctionTool(
            clarify,
            name="clarify_branch",
            description="仅为缺必要条件的一个分支追问，capability_id 填目录中能力标识或工具名。"
            "不影响其他分支。提问勿包含个人明细或凭据。",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["capability_id", "question"],
                "properties": {
                    "capability_id": {"type": "string", "minLength": 1, "maxLength": 128},
                    "question": {"type": "string", "minLength": 1, "maxLength": 200},
                },
            },
            is_read_only=True,
            is_concurrency_safe=False,
            permission=_ALLOW,
        ),
        FunctionTool(
            compute,
            name="compute_evidence_table",
            description="table 选本轮证据表，filters 用等值字典或比较条件数组，"
            "数组内全部满足，空值不命中。部分页需指定范围为本次返回。"
            "排名或筛选可传同证据单行分母表 denominator_table 和数值列 denominator_field，"
            "返回 field 占比百分数 share_pct。差值与变化率要求两行统计时点及口径对齐。",
            input_schema=_COMPUTE_SCHEMA,
            is_read_only=True,
            permission=_ALLOW,
        ),
    ]


async def build_turn_toolkit_v2(
    *,
    catalog: ToolCatalog,
    scope: ReadToolScope,
    deps: AgentScopeRuntimeDependencies,
    ledger: TurnLedger,
    limits: TurnLimits,
    model: ChatModelBase,
    prompt_version: str,
    knowledge_digest: str,
    deadline: float,
    request: ChatReadRequest,
    evidence: TurnReadEvidence,
    strict_single_day: bool,
    run_id: str,
    im_broadcast: IMBroadcastTurnContext | None = None,
    authorization_recheck: Callable[[str], bool] | None = None,
) -> TurnToolkitV2:
    policy = request.policy
    if policy is None:
        raise PermissionError("missing_turn_policy")
    readonly = read_only(request)
    if readonly and any(
        item.kind != "read" or not allow_experiment_read(item.capability_id)
        for item in catalog.tools
    ):
        raise PermissionError("experiment_catalog_invalid")
    hidden = {
        t.name for t in catalog.tools
        if t.kind == "read"
        and (exposure := exposure_for(t.capability_id)).explicit_only
        and not exposure.lookup_fields
        and not request.continuation
        and not is_explicit_detail_authorized(
            request.original_message, exposure,
            has_card_action=t.capability_id in request.card_capabilities,
        )
    }
    if hidden:
        visible = tuple(t for t in catalog.tools if t.name not in hidden)
        kept = []
        for group in catalog.groups:
            selected = [t for t in visible if t.name in group.tool_names]
            if selected:
                kept.append(replace(
                    group, tool_names=tuple(t.name for t in selected),
                    description=_group_description(selected),
                ))
        catalog = replace(catalog, tools=visible, groups=tuple(kept))
    ledger.business_tools = {t.name: t.capability_id for t in catalog.tools}
    ledger.write_tools = {t.name: t.capability_id for t in catalog.tools if t.kind == "write"}
    ledger.browser_tools = {t.name: t.capability_id for t in catalog.tools if t.kind == "browser"}
    ledger.authorization_tools = {
        t.name: t.capability_id for t in catalog.tools if t.kind == "authorization"
    }
    ledger.catalog_attributes = catalog.trace_attributes()
    ledger.parallel_reads = True
    by_name = {t.name: t for t in catalog.tools}
    visible_ids = {t.capability_id for t in catalog.tools if t.kind == "read"}
    labels: dict[str, str] = {key: label for key, label in ZHYW_METRIC_LABELS.items()}
    for tool in catalog.tools:
        if tool.kind == "read":
            by_name[tool.name] = replace(tool, description=render_description(
                card_for(tool.capability_id), tool.description, visible_ids, labels,
            ))
        if tool.kind in {"read", "authorization"}:
            source = COMPOSITE_READ_SOURCES.get(
                tool.capability_id,
                tool.binding.target_system or tool.capability_id.partition(".")[0],
            )
            ledger.read_sources[tool.name] = (
                "business_platform" if source == "mcp_status" else source
            )
            ledger.read_labels[tool.capability_id] = tool.description.partition("：")[0]
    middleware = V2Middleware(
        scope,
        deps,
        ledger,
        request,
        evidence,
        limits,
        by_name,
        model.model,
        prompt_version,
        knowledge_digest,
        deadline,
        strict_single_day,
        run_id,
    )
    registered: dict[str, ToolBase] = {}
    for group in catalog.groups:
        for name in group.tool_names:
            tool = by_name[name]
            if tool.kind == "read":
                registered[name] = FunctionTool(
                    middleware.reader(tool),
                    name=name,
                    description=tool.description,
                    input_schema=tool.input_schema,
                    is_concurrency_safe=True,
                    is_read_only=True,
                    is_state_injected=True,
                    permission=_ALLOW,
                )
            elif tool.kind == "authorization":
                registered[name] = _authorization(tool, ledger, authorization_recheck)
            elif tool.kind in {"write", "browser"}:
                cls = ProposeWrite if tool.kind == "write" else BrowserTool
                registered[name] = cls(name, tool.description, tool.input_schema)
            else:
                raise PermissionError("unsupported_tool_kind")
    actions: list[ToolGroup] = []
    exports: list[ToolBase] = []
    client_request_id = chat_client_request_id.get()
    if (
        not readonly
        and not request.temporary
        and scope.channel == "web"
        and not scope.im_source
        and client_request_id
        and deps.report_jobs
        and export_requested(request.original_message)
    ):
        exports.append(ExportOAPendingReport(ledger, scope, deps.report_jobs, client_request_id))
        if deps.dataset_export:
            exports.append(
                ExportDatasetReport(
                    ledger,
                    scope,
                    deps.report_jobs,
                    deps.dataset_export,
                    client_request_id,
                    capability_names=ledger.read_labels,
                    authorize_export=middleware.authorize_export,
                )
            )
        actions.append(ToolGroup(
            name="report_export", description="导出本人私密表格", tools=exports,
        ))
    if not readonly and im_broadcast is not None and not request.temporary:
        broadcast: list[ToolBase] = []
        if im_broadcast.org_audience is not None:
            broadcast.extend(
                [
                    ListOrgStructure(ledger, scope, im_broadcast, _conflict),
                    ResolveOrgRecipients(ledger, scope, im_broadcast, _conflict),
                ]
            )
        broadcast.append(ProposeIMBroadcast(ledger, scope, im_broadcast, _conflict))
        actions.append(ToolGroup(
            name="im_broadcast", description="收件人查询与群发确认", tools=broadcast,
        ))

    async def build(flat: bool) -> TurnToolkitV2:
        basic: list[ToolBase] = [AskUser(ledger), ReportUnsupported(ledger)]
        grouped = [t for t in by_name.values() if not flat or t.kind != "read"]
        names = {item.name for item in grouped}
        groups = list(actions)
        listing = []
        for group in catalog.groups:
            members = [by_name[n] for n in group.tool_names if n in names]
            if not members:
                continue
            description = _group_description(members)
            listing.append(replace(
                group, description=description, tool_names=tuple(t.name for t in members),
            ))
            groups.append(ToolGroup(
                name=group.name, description=description, instructions=group.instructions,
                tools=[registered[t.name] for t in members],
            ))
        internal = _internal_tools(
            replace(catalog, tools=tuple(grouped), groups=tuple(listing)), middleware, actions,
        )
        basic.extend(t for t in internal if groups or t.name != "catalog__explore")
        if flat:
            basic.extend(
                registered[item.name]
                for item in sorted(by_name.values(), key=lambda t: t.capability_id)
                if item.kind == "read"
            )
        kit = Toolkit(tools=basic, tool_groups=groups, meta_tool_response_template=M1_TEMPLATE)
        if groups:
            reset = _ResetGroups(kit, model, middleware)
            kit.builtin_meta_tool = RegisteredTool(tool=reset)
            if await kit.get_tool("reset_tools") is not reset:
                raise RuntimeError("reset_tools_binding_invalid")
        schemas = await kit.get_tool_schemas()
        tokens = await model.count_tokens([], schemas)
        _LOG.info(
            "v2_catalog catalog_mode=%s tool_count=%d schema_bytes=%d tool_tokens=%d",
            "flat" if flat else "grouped", len(schemas),
            len(json.dumps(schemas, ensure_ascii=False).encode()), tokens,
        )
        return TurnToolkitV2(kit, middleware, "flat" if flat else "grouped", tokens)

    candidate = await build(True)
    if candidate.tool_tokens > limits.max_tool_tokens:
        candidate = await build(False)
        if candidate.tool_tokens > limits.max_tool_tokens:
            raise ValueError("tool_catalog_budget_exceeded")
    return candidate
