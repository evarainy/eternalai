"""Assemble ordered read branches independently of model text."""

from __future__ import annotations

from collections.abc import Mapping
from math import isfinite
from typing import Any, Literal, TypedDict

from app.chat_sources import (
    LOCAL_READS,
    U8_BUDGET_VIEW_FIELDS,
    ZHYW_METRIC_LABELS,
    BudgetOverrunScope,
    MultiSourceResult,
    SourceAction,
    SourceBranch,
    SourceBranchStatus,
    SourceClarification,
    SourceCoverage,
    SourceReadView,
    SourceRetention,
    mcp_page_coverage,
    source_retention,
)
from app.infra.orchestration.agentscope_runtime.ledger import (
    Clarify,
    LedgerExecution,
    Proposal,
    TurnLedger,
)
from app.infra.orchestration.agentscope_runtime.menjin_goals import (
    GATE_FLOW_TOTALS,
    GATE_STATS,
    MenjinGoal,
)
from app.infra.orchestration.agentscope_runtime.read_goals import (
    ReadProjection,
    ReadTarget,
    ReadTargetPlan,
    read_argument_digests,
)
from app.infra.sdui.response_envelope_builder import sanitize_response_data

_BUDGET_VIEW_DIGESTS = read_argument_digests({
    view: view for view in (*U8_BUDGET_VIEW_FIELDS, "all")
})
_ACTIONS = {
    "identity_unbound": SourceAction(kind="bind_oa", label="去绑定 OA"),
    "identity_revoked": SourceAction(kind="bind_oa", label="查看 OA 绑定"),
    "identity_expired": SourceAction(kind="bind_oa", label="验证 OA 会话"),
    "needs_binding_scope": SourceAction(kind="clarify_scope", label="选择查询范围"),
}
_BLOCKED = frozenset(
    {
        "identity_unbound",
        "identity_expired",
        "identity_revoked",
        "needs_binding_scope",
        "source_session_required",
        "source_account_mismatch",
        "u8_captcha_required",
        "u8_fiscal_year_unavailable",
        "u8_budget_no_scheme",
        "upstream_permission_denied",
        "source_not_configured",
    }
)
_SOURCE_LABELS = {
    "oa": "OA",
    "zhyw": "综合业务",
    "menjin": "智能门禁",
    "u8": "U8",
    "desk": "案头",
    "work": "工作事项",
    "emobile": "E-Mobile",
    "zulip": "Zulip",
    "business_platform": "业务 MCP",
}
_SOURCE_TARGETS = {
    "oa.list_pending_workflows": "OA 待办事宜",
    "oa.list_system_messages": "OA 系统消息",
}


class _BudgetOverrunItem(TypedDict):
    zbid: str
    name: str
    remaining_amount: float


class _BudgetOverrun(TypedDict):
    basis: Literal["u8_negative_remaining_amount"]
    scope: BudgetOverrunScope
    completion: Literal["complete", "partial"]
    checked_count: int
    shown_count: int
    items: list[_BudgetOverrunItem]


def _size(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _oa_view(item: LedgerExecution) -> SourceReadView:
    data = item.envelope.data
    coverage = None
    message = item.envelope.message
    if item.execution.status == "completed" and data is not None:
        rows = data.get("workflows", data.get("messages"))
        total = _size(data.get("authoritative_count"))
        returned = _size(data.get("returned_count"))
        complete = data.get("is_complete")
        coverage = SourceCoverage(
            total=total,
            returned_count=returned,
            distinct_count=returned if item.capability_id == "oa.list_pending_workflows" else None,
            has_more=not complete if isinstance(complete, bool) else None,
            has_more_basis="source_completeness" if isinstance(complete, bool) else None,
            truncated=complete is False,
        )
        if isinstance(rows, list):
            titles = [
                row["title"]
                for row in rows[:8]
                if isinstance(row, dict) and isinstance(row.get("title"), str)
            ]
            if titles:
                message += "\n" + "\n".join(f"· {title}" for title in titles)
            if len(rows) > 8:
                message += f"\n其余 {len(rows) - 8} 条见本来源列表。"
    action = _ACTIONS.get(item.execution.error_code or "")
    return SourceReadView(
        summary=message,
        data=data if item.execution.status == "completed" else None,
        scope={"kind": "self"},
        read_at=item.read_at,
        coverage=coverage,
        actions=[action] if action is not None else [],
    )


def _mcp_view(item: LedgerExecution) -> SourceReadView:
    data = item.envelope.data if item.execution.status == "completed" else None
    reference = data.get("source_page_reference") if data is not None else None
    if data is not None and reference is not None:
        data = {key: value for key, value in data.items() if key != "source_page_reference"}
    actions: list[SourceAction] = []
    if isinstance(reference, str):
        actions.append(SourceAction(kind="next_page", label="继续查询下一页", reference=reference))
    if item.execution.error_code in {"identity_unbound", "identity_expired", "identity_revoked"}:
        actions.append(SourceAction(
            kind="open_source", label="打开业务连接入口", destination="mcp_connections",
        ))
    return SourceReadView(
        summary=item.envelope.message, data=data, read_at=item.read_at,
        coverage=mcp_page_coverage(data) if data is not None else None,
        scope={"kind": "current_business_grant"}, actions=actions,
    )


def _branch(
    item: LedgerExecution,
    branch_id: str,
    source: str,
    *, selected_memo: bool = False,
) -> SourceBranch:
    definition = LOCAL_READS.get(item.capability_id)
    if (
        definition is not None
        and item.envelope.data is not None
        and "summary" in item.envelope.data
    ):
        view = SourceReadView.model_validate(item.envelope.data)
    elif source == "business_platform":
        view = _mcp_view(item)
    else:
        view = _oa_view(item)
    error = view.error_code or item.execution.error_code
    status: SourceBranchStatus = "failed"
    if view.stale:
        status = "stale"
    elif item.execution.status == "completed":
        status = "completed"
        if (item.capability_id == "knowledge.fixed_documents" and view.data is not None
                and view.data.get("outcome") != "answered"):
            status = "not_run"
            error = "source_target_not_answered"
    elif item.execution.status == "timeout":
        status = "timeout"
    elif (
        error in _BLOCKED or item.execution.error_code in _BLOCKED
        or item.execution.status in {"binding_required", "denied"}
    ):
        status = "blocked"
    return SourceBranch(
        id=branch_id,
        target=(
            definition.spec.name
            if definition is not None
            else _SOURCE_TARGETS.get(item.capability_id, _SOURCE_LABELS.get(source, source))
        ),
        source=source,
        capability_id=item.capability_id,
        capability_version=item.capability_version,
        status=status,
        error_code=error,
        summary=view.summary,
        scope=view.scope,
        observed_at=view.observed_at,
        read_at=view.read_at or item.read_at,
        data=view.data,
        coverage=view.coverage,
        actions=view.actions,
        retention="temporary" if selected_memo and item.capability_id == "desk.list_memos"
        else source_retention(item.capability_id),
    )


def _target_branch(
    goal: ReadTarget, branch_id: str, source_by_capability: Mapping[str, str], *,
    needs_input: bool, attempted: SourceBranch | None = None, budget_incomplete: bool = False,
) -> SourceBranch:
    definition = LOCAL_READS.get(goal.capability_id or "")
    source = source_by_capability.get(goal.capability_id or "", "unknown")
    label = (
        definition.spec.name if definition is not None else
        _SOURCE_TARGETS.get(goal.capability_id or "", f"问题第 {goal.part} 项")
    )
    needs_input = needs_input or goal.ambiguous_scope or (
        goal.menjin is not None and goal.menjin.arguments is None
    )
    branch = SourceBranch(
        id=branch_id, target="U8 预算超支指标" if goal.budget_overrun else label, source=source,
        capability_id=goal.capability_id,
        capability_version=definition.spec.version if definition is not None else None,
        status="blocked" if needs_input else "not_run",
        error_code=(
            "source_target_clarification_required" if needs_input else "source_target_not_answered"
        ),
        summary="需要补充本项查询条件" if needs_input else "原问的这一项目标尚未完成查询",
        retention=(
            source_retention(goal.capability_id) if goal.capability_id is not None else "temporary"
        ),
    )
    if attempted is not None and not needs_input:
        if budget_incomplete:
            branch.summary = "还有指标未能核对，已核对结果见同一来源的答复"
        else:
            branch.status = "failed"
            branch.error_code = "adapter_payload_invalid"
            branch.summary = "已读取本账套，但未返回该投影可核对的数据"
        branch.scope = attempted.scope
        branch.observed_at = attempted.observed_at
        branch.read_at = attempted.read_at
    if goal.oa_pending_pages and not needs_input:
        branch.summary = f"本人 OA 待办的{'、'.join(goal.oa_pending_pages)}尚未核对。"
    return branch


def _unassociated_branch(goals: list[ReadTarget], branch_id: str) -> SourceBranch:
    parts = tuple(dict.fromkeys(goal.part for goal in goals))
    numbers = "、".join(str(part) for part in parts)
    return SourceBranch(
        id=branch_id, target=f"待澄清的要求（{len(parts)} 项）", source="unknown",
        capability_id=None, capability_version=None, status="blocked",
        error_code="source_target_clarification_required",
        summary=(f"原问第 {numbers} 项未能关联到已核对的来源。"
                 "请说明它们对应哪项查询，或是否需要另查。"),
        retention="temporary",
    )


def _budget_projection_target(branch: SourceBranch, target: ReadTarget) -> bool:
    return (
        target.capability_id == "u8.get_budget"
        and branch.capability_id == target.capability_id
        and branch.status in {"completed", "stale"}
        and any(key == "view" for key, _ in target.filters)
    )


def _budget_views_returned(branch: SourceBranch) -> set[str]:
    if branch.data is None:
        return set()
    returned: set[str] = set()
    for view, field in U8_BUDGET_VIEW_FIELDS.items():
        value = branch.data.get(field)
        if view in {"summary", "total"}:
            if isinstance(value, dict) and value:
                returned.add(view)
        elif isinstance(value, list) and all(isinstance(row, dict) and row for row in value):
            count = branch.coverage.returned_count if view == "rows" and branch.coverage else None
            if count is None or count == len(value):
                returned.add(view)
    if len(returned) == len(U8_BUDGET_VIEW_FIELDS):
        returned.add("all")
    return returned


def _covered_budget_rows(
    coverage: SourceCoverage | None, scope: BudgetOverrunScope, checked: int,
) -> bool:
    if (
        coverage is None or coverage.truncated or coverage.has_more_basis != "snapshot_rows"
        or coverage.page is None or coverage.page_size is None or coverage.total is None
    ):
        return False
    if scope == "visible_account_set":
        return coverage.page == 1 and coverage.has_more is False and coverage.total == checked
    first = (coverage.page - 1) * coverage.page_size
    return min(coverage.page_size, max(0, coverage.total - first)) == checked


def _budget_overrun(branch: SourceBranch, scope: BudgetOverrunScope) -> _BudgetOverrun:
    data = branch.data
    assert data is not None
    rows = data[U8_BUDGET_VIEW_FIELDS["rows"]]
    checked: set[str] = set()
    items: list[_BudgetOverrunItem] = []
    for row in rows:
        zbid, name, balance = row.get("zbid"), row.get("name"), row.get("remaining_amount")
        if (
            not isinstance(zbid, str) or not zbid.strip() or zbid in checked
            or not isinstance(name, str) or not name.strip()
            or type(balance) not in {int, float} or not isfinite(balance)
        ):
            continue
        checked.add(zbid)
        # U8's JE_YE is the source balance; the row execution ratios have different bases.
        if balance < 0:
            items.append({"zbid": zbid, "name": name, "remaining_amount": balance})

    schemes = data.get("schemes")
    complete = (
        isinstance(schemes, list) and bool(schemes) and bool(data.get("fiscal_year"))
        and branch.scope.get("kind") == "current_account_set" and bool(branch.observed_at)
        and branch.coverage is not None
        and branch.coverage.returned_count == len(rows) == len(checked)
        and _covered_budget_rows(branch.coverage, scope, len(checked))
    )
    return {
        "basis": "u8_negative_remaining_amount", "scope": scope,
        "completion": "complete" if complete else "partial", "checked_count": len(checked),
        "shown_count": len(items), "items": items,
    }


def _include_budget_overrun(branch: SourceBranch, overrun: _BudgetOverrun) -> None:
    assert branch.data is not None
    if "budget_overrun" in branch.data:
        return
    branch.data = {**branch.data, "budget_overrun": overrun}
    coverage = branch.coverage
    complete = overrun["completion"] == "complete"
    scope = "上次快照" if branch.status == "stale" else "本账套本次"
    if coverage and coverage.page is not None and (overrun["scope"] == "page" or not complete):
        scope += f"第 {coverage.page} 页"
    outcome = f"{scope}可见指标已核对 {overrun['checked_count']} 项。按 U8 指标结余为负判断，"
    if overrun["items"]:
        lines = [
            f"· {item['name']}（指标 {item['zbid']}，结余 {item['remaining_amount']:g} 万元）"
            for item in overrun["items"]
        ]
        outcome += f"列出 {overrun['shown_count']} 项超支指标：\n" + "\n".join(lines)
    elif complete:
        outcome += "该范围内无超支指标。"
    else:
        outcome += "当前还无法确认所问范围的超支指标。"
    if not complete:
        outcome += "\n所问范围尚未核对完整。"
        if (
            coverage and coverage.has_more is True and coverage.page is not None
            and coverage.page < 1000 and branch.status != "stale"
        ):
            fiscal_year = branch.data.get("fiscal_year")
            year = f"{fiscal_year} 年" if fiscal_year else "同年度"
            outcome += (
                f"可继续问“{year}本账套第 {coverage.page + 1} 页有哪些预算指标超支”，"
                "保持当前排序和每页条数。"
            )
        else:
            outcome += "可在原 U8 预算执行情况表核对剩余范围。"
    branch.summary = f"{branch.summary}\n{outcome}"


def _budget_projection_matches(
    branch: SourceBranch, target: ReadTarget, arguments: Mapping[str, str], *,
    attempted: bool = False,
) -> bool:
    if not _budget_projection_target(branch, target):
        return False
    verified = dict(arguments)
    if attempted:
        invoked = next((
            view for view, digest in _BUDGET_VIEW_DIGESTS.items()
            if digest == arguments.get("view", _BUDGET_VIEW_DIGESTS["summary"])
        ), "")
        views = set(_BUDGET_VIEW_DIGESTS) if invoked == "all" else {invoked}
        if invoked == "rows":
            views.add("total")
    else:
        views = _budget_views_returned(branch)
        if branch.coverage is not None and branch.coverage.page is not None:
            verified.update(read_argument_digests({"page": branch.coverage.page}))
    if not attempted or "fiscal_year" not in verified:
        # A returned projection needs the observed year, even when the call specified it.
        fiscal_year = (branch.data or {}).get("fiscal_year")
        verified.update(read_argument_digests({"fiscal_year": fiscal_year}))
    return any(
        target.matches("u8.get_budget", {**verified, "view": _BUDGET_VIEW_DIGESTS[view]})
        for view in views if view in _BUDGET_VIEW_DIGESTS
    )


def _budget_goal_branch(
    goal: ReadTarget, branches: list[SourceBranch], digests: Mapping[str | None, dict[str, str]],
) -> tuple[SourceBranch | None, SourceBranch | None]:
    matches = [
        branch for branch in branches
        if _budget_projection_matches(branch, goal, digests.get(branch.id, {}))
    ]
    if not matches or goal.budget_overrun is None:
        return (matches[0] if matches else None), None
    evidence = [(branch, _budget_overrun(branch, goal.budget_overrun)) for branch in matches]
    branch, overrun = max(evidence, key=lambda item: (
        item[0].status == "completed", item[1]["completion"] == "complete",
        item[1]["checked_count"],
    ))
    _include_budget_overrun(branch, overrun)
    return (branch, None) if overrun["completion"] == "complete" else (None, branch)


def _oa_pending_branch(
    goal: ReadTarget, branches: list[SourceBranch], digests: Mapping[str | None, dict[str, str]],
) -> SourceBranch | None:
    unsuccessful = None
    for branch in branches:
        if not goal.matches(branch.capability_id or "", digests.get(branch.id, {})):
            continue
        if branch.status != "completed":
            unsuccessful = unsuccessful or branch
            continue
        data = branch.data or {}
        has_items = goal.oa_pending_fact == "items" and isinstance(data.get("workflows"), list)
        total = _size(data.get("authoritative_count"))
        has_count = goal.oa_pending_fact == "count" and total is not None
        if not has_items and not has_count:
            continue
        if total is not None and (has_count or goal.oa_pending_pages):
            total_text = f"本人 OA 待办总数 {total} 件"
            if total_text not in branch.summary:
                branch.summary = f"{branch.summary}\n{total_text}"
        return branch
    return unsuccessful


def _missing_zhyw_values(metrics: tuple[str, ...], branch: SourceBranch) -> tuple[str, ...]:
    counts = (branch.data or {}).get("counts")
    if not isinstance(counts, dict):
        return metrics
    return tuple(key for key in metrics if type(counts.get(key)) is not int)


def _gate_branch_matches(
    goal: MenjinGoal, branch: SourceBranch, argument_digests: Mapping[str, str],
) -> bool:
    # A valid zero-row result also needs to prove which person's request was executed.
    return goal.agrees(branch.scope, branch.data or {}) and (
        goal.name is None
        or argument_digests.get("name") == read_argument_digests({"name": goal.name})["name"]
    )


def _project_gate_totals(branch: SourceBranch, fields: set[str]) -> None:
    data = branch.data or {}
    gate = branch.scope.get("gate_name") or "指定门岗"
    scope = (
        "当前账号可见的全部门岗" if branch.scope.get("all_gates") else f"{gate}所属管控区"
    )
    period = "今日" if branch.scope.get("period") == "today" else "本月"
    totals = "，".join(
        f"{label}进 {data[entered]} {unit}、出 {data[exited]} {unit}"
        for label, entered, exited, unit in GATE_FLOW_TOTALS if entered in fields
    )
    branch.summary = f"{scope}{period}{totals}"
    branch.data = {key: value for key, value in data.items() if key in fields or key == "period"}


def _describe_drilldown(branch: SourceBranch, plan: ReadTargetPlan) -> None:
    evidence = next((
        tool.input_schema.get("properties", {}).get("metric_key", {}).get("enum", ())
        for tool in plan.tools.values()
        if tool.capability_id == "zhyw.drilldown" and tool.kind == "read"
    ), ())
    counts = (branch.data or {}).get("counts", {})
    metrics = tuple(counts) if isinstance(counts, dict) else ()
    supported = [ZHYW_METRIC_LABELS[key] for key in metrics if key in evidence]
    if supported and len(supported) == len(metrics):
        branch.summary += "\n当前目录支持请求上述指标的下钻，查询人员名单时由来源复验权限。"
    elif supported:
        branch.summary += f"\n当前目录登记的下钻指标：{'、'.join(supported)}。人员权限由来源复验。"
    else:
        branch.summary += "\n当前对话没有可核对的人员下钻入口。"


def _goal_branches(
    ledger: TurnLedger, actual: list[SourceBranch], source_by_capability: Mapping[str, str],
) -> tuple[list[SourceBranch], list[SourceBranch], str | None, bool]:
    plan = ledger.read_targets
    assert plan is not None
    remaining = actual.copy()
    ordered: list[SourceBranch] = []
    gate_totals: dict[str, set[str] | None] = {}
    projections: dict[str, set[str]] = {}
    zhyw_metrics: dict[str, set[str]] = {}
    anchors: dict[tuple[int, str], list[tuple[ReadTarget, SourceBranch]]] = {}
    unassociated: list[ReadTarget] = []
    first_unassociated = 0
    payload_by_branch = {
        item.branch_id: ledger.read_argument_digests.get(item.call_id, {})
        for item in ledger.executions
    }
    terminal = ledger.terminal
    control_id = (
        ledger.executions[terminal.execution_index].capability_id
        if isinstance(terminal, Proposal) and ledger.handoff else None
    )
    goals = [
        goal for goal in plan.ordered()
        if control_id is None or goal.capability_id != control_id
    ]
    for branch in actual:
        scopes = [goal.menjin for goal in goals if goal.capability_id == branch.capability_id
                  and goal.menjin is not None]
        if scopes and branch.status == "completed" and not any(
            _gate_branch_matches(scope, branch, payload_by_branch.get(branch.id, {}))
            for scope in scopes
        ):
            branch.status = "failed"
            branch.error_code = "adapter_payload_invalid"
            branch.summary = "来源返回范围与原问不一致，未采用该结果"
            branch.data, branch.scope, branch.coverage, branch.actions = None, {}, None, []
    if plan.overflow:
        goals.append(ReadTarget(len(plan.parts) + 1))
    clarification_branch = None
    projections_verified = True
    next_id = ledger.read_branch_count + 1
    for goal in goals:
        partial_budget = None
        if goal.oa_pending_fact is not None:
            matching = _oa_pending_branch(goal, actual, payload_by_branch)
        elif goal.zhyw_metrics:
            received = [
                branch for branch in actual
                if branch.capability_id == goal.capability_id and branch.status == "completed"
            ]
            matching = min(
                received,
                key=lambda branch: len(_missing_zhyw_values(goal.zhyw_metrics, branch)),
                default=None,
            )
            if matching is None:
                matching = next((
                    branch for branch in remaining
                    if branch.capability_id == goal.capability_id and branch.status != "completed"
                ), None)
        elif goal.menjin is not None:
            matching = next((
                branch for branch in actual
                if branch.capability_id == goal.capability_id and branch.status == "completed"
                and _gate_branch_matches(goal.menjin, branch, payload_by_branch.get(branch.id, {}))
            ), None)
            if matching is None:
                matching = next((
                    branch for branch in remaining
                    if branch.capability_id == goal.capability_id and branch.status != "completed"
                ), None)
        else:
            matching = next((
                branch for branch in remaining
                if not _budget_projection_target(branch, goal)
                and goal.matches(branch.capability_id or "", payload_by_branch.get(branch.id, {}))
            ), None)
        if matching is None:
            matching, partial_budget = _budget_goal_branch(goal, actual, payload_by_branch)
        if (
            matching is None and goal.capability_id is None and len(goals) == 1
            and len(remaining) == 1 and not plan.overflow
        ):
            # Continue to support an ordinary single query without a split.
            matching = remaining[0]
        needs_input = isinstance(terminal, Clarify) and terminal.part == goal.part
        if matching is None and goal.capability_id is None:
            if not unassociated:
                first_unassociated = len(ordered)
            unassociated.append(goal)
            continue
        if matching is None:
            if partial_budget is not None and partial_budget in remaining:
                remaining.remove(partial_budget)
                ordered.append(partial_budget)
            attempt = partial_budget or next((
                branch for branch in actual if _budget_projection_matches(
                    branch, goal, payload_by_branch.get(branch.id, {}), attempted=True,
                )
            ), None)
            if attempt is not None and attempt in remaining and not _budget_views_returned(attempt):
                remaining.remove(attempt)
            matching = _target_branch(
                goal, f"b{next_id}", source_by_capability,
                needs_input=needs_input, attempted=attempt,
                budget_incomplete=partial_budget is not None,
            )
            next_id += 1
        elif matching in remaining:
            remaining.remove(matching)
        if matching.status == "completed":
            if goal.capability_id is not None:
                anchors.setdefault((goal.part, goal.capability_id), []).append((goal, matching))
            if goal.menjin is not None and goal.menjin.capability_id == GATE_STATS:
                if not goal.menjin.totals_only:
                    gate_totals[matching.id] = None
                elif (fields := gate_totals.setdefault(matching.id, set())) is not None:
                    fields.update(goal.menjin.metrics)
            if goal.oa_pending_pages:
                # The OA Reader's complete collection no longer contains native page boundaries.
                pages = "、".join(goal.oa_pending_pages)
                matching.summary += f"\n已取得待办清单，原生分页边界未保留，{pages}尚未核对。"
                projections_verified = False
            if goal.zhyw_metrics:
                zhyw_metrics.setdefault(matching.id, set()).update(goal.zhyw_metrics)
            if goal.zhyw_drilldown_info:
                projections.setdefault(matching.id, set()).add("drilldown")
            if goal.observed_at_required:
                projections.setdefault(matching.id, set()).add("sync_time")
        if needs_input and (clarification_branch is None or matching.status == "not_run"):
            clarification_branch = matching.id
        if matching not in ordered:
            ordered.append(matching)

    def anchor_for(claim: ReadProjection) -> tuple[ReadTarget, SourceBranch] | None:
        key = (claim.anchor_part, claim.tool.capability_id)
        if sum((goal.part, goal.capability_id) == key for goal in goals) != 1:
            return None
        candidates = anchors.get(key, ())
        if len(candidates) != 1:
            return None
        anchor, branch = candidates[0]
        if branch.capability_version != claim.tool.binding.version or not anchor.matches(
            claim.tool.capability_id, payload_by_branch.get(branch.id, {}),
        ):
            return None
        return anchor, branch

    unresolved = []
    for goal in unassociated:
        claim = plan.projections.get(goal.part)
        anchor = anchor_for(claim) if claim is not None else None
        if claim is None or anchor is None or isinstance(terminal, Clarify) and (
            terminal.part == goal.part
        ):
            unresolved.append(goal)
            continue
        queried, branch = anchor
        if claim.kind == "totals":
            fields = set(queried.menjin.metrics if queried.menjin is not None else ()) or {
                field for _, entered, exited, _ in GATE_FLOW_TOTALS for field in (entered, exited)
            }
            if not all(type((branch.data or {}).get(key)) is int for key in fields):
                unresolved.append(goal)
            elif sum(branch is match for matches in anchors.values() for _, match in matches) == 1:
                gate_totals[branch.id] = fields
            else:
                unresolved.append(goal)
        elif claim.kind in {"metrics", "unknown_values"}:
            zhyw_metrics.setdefault(branch.id, set()).update(
                claim.metrics or queried.zhyw_metrics or ZHYW_METRIC_LABELS,
            )
        else:
            projections.setdefault(branch.id, set()).add(claim.kind)
    if unresolved:
        branch = _unassociated_branch(unresolved, f"b{next_id}")
        ordered.insert(first_unassociated, branch)
        if isinstance(terminal, Clarify) and any(goal.part == terminal.part for goal in unresolved):
            clarification_branch = branch.id
    for branch in ordered:
        if fields := gate_totals.get(branch.id):
            _project_gate_totals(branch, fields)
        display = projections.get(branch.id, ())
        if metrics := zhyw_metrics.get(branch.id):
            if missing := _missing_zhyw_values(tuple(metrics), branch):
                names = "、".join(
                    label for key, label in ZHYW_METRIC_LABELS.items() if key in missing
                )
                branch.summary += (
                    f"\n所问 {len(metrics)} 项取得 {len(metrics) - len(missing)} 项数值，"
                    f"{names}仍缺值。"
                )
                projections_verified = False
        if "sync_time" in display:
            if branch.observed_at:
                branch.summary += f"\n本次来源快照采集时间：{branch.observed_at}。"
            else:
                branch.summary += "\n未取得这份来源快照的采集时间。"
                projections_verified = False
        if "read_time" in display:
            if branch.read_at:
                branch.summary += f"\n本次读取时间：{branch.read_at}。"
            else:
                branch.summary += "\n本次读取时间未能核对。"
                projections_verified = False
        if "business_time" in display:
            branch.summary += "\n来源未提供业务数据的生效时间。"
            if branch.observed_at and "sync_time" not in display:
                branch.summary += f"已显示的快照时点是本次采集时间 {branch.observed_at}。"
            projections_verified = False
        if "source_status" in display:
            branch.summary += "\n来源状态：已读取。"
        if "drilldown" in display:
            _describe_drilldown(branch, plan)
    return ordered + remaining, ordered, clarification_branch, projections_verified


def source_projection(
    ledger: TurnLedger,
    *,
    temporary: bool,
    source_by_capability: Mapping[str, str],
    selected_memo: bool = False,
) -> MultiSourceResult | None:
    branches = [
        _branch(
            item, item.branch_id, source_by_capability[item.capability_id],
            selected_memo=selected_memo,
        )
        for item in ledger.executions
        if item.branch_id is not None and item.capability_id in source_by_capability
    ]
    branches.extend(ledger.blocked_read_branches)
    branches.sort(key=lambda branch: int(branch.id[1:]))
    plan = ledger.read_targets
    goals = plan.ordered() if plan is not None else ()
    multi_goal = plan is not None and (len(goals) > 1 or plan.overflow)
    clarify = ledger.terminal if isinstance(ledger.terminal, Clarify) else None
    scope_required = any(
        goal.menjin is not None or goal.zhyw_metrics or goal.oa_pending_pages for goal in goals
    )
    if not branches and not (
        scope_required or (temporary and goals) or (multi_goal and ledger.selected_sources)
    ):
        return None
    # Preserve the old single OA binding/card contract. Do not hide an unmet
    # goal or a clarification when real results from another goal exist.
    goal = goals[0] if goals and not multi_goal else None
    if (
        len(branches) == 1 and not ledger.compound_read and not multi_goal
        and (goal is None or goal.capability_id in {None, branches[0].capability_id})
        and (goal is None or goal.oa_pending_fact != "count" or branches[0].status != "completed")
        and (goal is None or not (goal.oa_handling_classes or goal.oa_pending_pages))
        and clarify is None and branches[0].source == "oa"
        and branches[0].capability_id not in LOCAL_READS
        and len(ledger.executions) == 1 and len(ledger.selected_sources) <= 1
    ):
        return None

    if plan is not None:
        branches, requested, question_branch, projections_verified = _goal_branches(
            ledger, branches, source_by_capability,
        )
    else:
        requested, question_branch = branches, None
        projections_verified = True
    question = (
        SourceClarification(
            question=sanitize_response_data(clarify.question), branch_id=question_branch,
        )
        if clarify is not None else None
    )
    complete = projections_verified and bool(requested) and question is None and all(
        branch.status == "completed" for branch in requested
    )
    if any(goal.oa_handling_classes for goal in goals):
        for branch in requested:
            if branch.capability_id == "oa.list_pending_workflows" and branch.status == "completed":
                branch.summary += (
                    "\nOA 提供流程状态和类型编号，审批及办理分类尚无经核对的对应关系。"
                )
                complete = False
    usable = any(branch.status in {"completed", "stale"} for branch in branches)
    retained: SourceRetention = (
        "temporary"
        if (
            temporary or question is not None
            or any(branch.retention == "temporary" for branch in branches)
        )
        else "normal"
    )
    return MultiSourceResult(
        completion="complete" if complete else "partial" if usable else "none",
        branches=branches,
        retention=retained,
        clarification=question,
    )
