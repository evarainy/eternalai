"""Assemble ordered read branches independently of model text."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.chat_sources import (
    LOCAL_READS,
    U8_BUDGET_VIEW_FIELDS,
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
from app.infra.orchestration.agentscope_runtime.read_goals import ReadTarget, read_argument_digests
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
    elif item.execution.status == "timeout":
        status = "timeout"
    elif error in _BLOCKED or item.execution.status in {"binding_required", "denied"}:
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
        retention=source_retention(item.capability_id),
    )


def _target_branch(
    goal: ReadTarget, branch_id: str, source_by_capability: Mapping[str, str], *,
    needs_input: bool, attempted: SourceBranch | None = None,
) -> SourceBranch:
    definition = LOCAL_READS.get(goal.capability_id or "")
    source = source_by_capability.get(goal.capability_id or "", "unknown")
    label = (
        definition.spec.name if definition is not None else
        _SOURCE_TARGETS.get(goal.capability_id or "", f"问题第 {goal.part} 项")
    )
    branch = SourceBranch(
        id=branch_id, target="U8 预算超支指标" if goal.full_budget_rows else label, source=source,
        capability_id=goal.capability_id,
        capability_version=definition.spec.version if definition is not None else None,
        status="not_run",
        error_code=(
            "source_target_clarification_required" if needs_input else "source_target_not_answered"
        ),
        summary="需要补充本项查询条件" if needs_input else "原问的这一项目标尚未完成查询",
        retention=(
            source_retention(goal.capability_id) if goal.capability_id is not None else "temporary"
        ),
    )
    if attempted is not None and not needs_input:
        if (
            goal.full_budget_rows and "rows" in _budget_views_returned(attempted)
            and not _complete_budget_rows(attempted)
        ):
            branch.summary = "已返回部分预算指标，尚待核对其余指标是否超支"
        else:
            branch.status = "failed"
            branch.error_code = "adapter_payload_invalid"
            branch.summary = "已读取本账套，但未返回该投影可核对的数据"
        branch.scope = attempted.scope
        branch.observed_at = attempted.observed_at
        branch.read_at = attempted.read_at
    return branch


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


def _complete_budget_rows(branch: SourceBranch) -> bool:
    coverage = branch.coverage
    return (
        coverage is not None and coverage.page == 1 and not coverage.truncated
        and coverage.has_more is False and coverage.total is not None
        and coverage.total == coverage.returned_count
    )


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
        if target.full_budget_rows and not _complete_budget_rows(branch):
            views.discard("rows")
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


def _goal_branches(
    ledger: TurnLedger, actual: list[SourceBranch], source_by_capability: Mapping[str, str],
) -> tuple[list[SourceBranch], list[SourceBranch], str | None]:
    plan = ledger.read_targets
    assert plan is not None
    remaining = actual.copy()
    ordered: list[SourceBranch] = []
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
    if plan.overflow:
        goals.append(ReadTarget(len(plan.parts) + 1))
    clarification_branch = None
    next_id = ledger.read_branch_count + 1
    for goal in goals:
        matching = next(
            (
                branch for branch in remaining
                if not _budget_projection_target(branch, goal)
                and goal.matches(branch.capability_id or "", payload_by_branch.get(branch.id, {}))
            ),
            None,
        )
        if matching is None:
            matching = next(
                (branch for branch in actual if _budget_projection_matches(
                    branch, goal, payload_by_branch.get(branch.id, {}),
                )),
                None,
            )
        if (
            matching is None and goal.capability_id is None and len(goals) == 1
            and len(remaining) == 1 and not plan.overflow
        ):
            # Continue to support an ordinary single query without a split.
            matching = remaining[0]
        needs_input = isinstance(terminal, Clarify) and terminal.part == goal.part
        if matching is None:
            attempt = next((
                branch for branch in actual if _budget_projection_matches(
                    branch, goal, payload_by_branch.get(branch.id, {}), attempted=True,
                )
            ), None)
            if attempt is not None and attempt in remaining and not _budget_views_returned(attempt):
                remaining.remove(attempt)
            matching = _target_branch(
                goal, f"b{next_id}", source_by_capability,
                needs_input=needs_input, attempted=attempt,
            )
            next_id += 1
        elif matching in remaining:
            remaining.remove(matching)
        if needs_input and (clarification_branch is None or matching.status == "not_run"):
            clarification_branch = matching.id
        if matching not in ordered:
            ordered.append(matching)
    return ordered + remaining, ordered, clarification_branch


def source_projection(
    ledger: TurnLedger,
    *,
    temporary: bool,
    source_by_capability: Mapping[str, str],
) -> MultiSourceResult | None:
    branches = [
        _branch(item, item.branch_id, source_by_capability[item.capability_id])
        for item in ledger.executions
        if item.branch_id is not None and item.capability_id in source_by_capability
    ]
    branches.extend(ledger.blocked_read_branches)
    branches.sort(key=lambda branch: int(branch.id[1:]))
    plan = ledger.read_targets
    multi_goal = plan is not None and (len(plan.ordered()) > 1 or plan.overflow)
    clarify = ledger.terminal if isinstance(ledger.terminal, Clarify) else None
    if not branches and not (multi_goal and ledger.selected_sources):
        return None
    # Preserve the old single OA binding/card contract. Do not hide an unmet
    # goal or a clarification when real results from another goal exist.
    goal = plan.ordered()[0] if plan is not None and not multi_goal else None
    if (
        len(branches) == 1 and not ledger.compound_read and not multi_goal
        and (goal is None or goal.capability_id in {None, branches[0].capability_id})
        and clarify is None and branches[0].source == "oa"
        and branches[0].capability_id not in LOCAL_READS
        and len(ledger.executions) == 1 and len(ledger.selected_sources) <= 1
    ):
        return None

    if plan is not None:
        branches, requested, question_branch = _goal_branches(
            ledger, branches, source_by_capability,
        )
    else:
        requested, question_branch = branches, None
    question = (
        SourceClarification(
            question=sanitize_response_data(clarify.question), branch_id=question_branch,
        )
        if clarify is not None else None
    )
    complete = bool(requested) and question is None and all(
        branch.status == "completed" for branch in requested
    )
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
