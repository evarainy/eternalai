"""Assemble ordered read branches independently of model text."""

from __future__ import annotations

from collections.abc import Mapping
from math import isfinite
from typing import Any, Literal, TypedDict

from app.chat_sources import (
    LOCAL_READS,
    U8_BUDGET_VIEW_FIELDS,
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
    BindingCard,
    Clarify,
    LedgerExecution,
    TurnLedger,
)
from app.infra.sdui.response_envelope_builder import sanitize_response_data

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
    "zhzx": "指挥中心",
    "erp": "ERP 生产经营",
    "tijian": "职工体检",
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
    clarify = ledger.terminal if isinstance(ledger.terminal, Clarify) else None
    if not ledger.executions and (ledger.model_error is not None or clarify is not None):
        return None
    branches.extend(ledger.blocked_read_branches)
    represented = {branch.id for branch in branches}
    for failure in ledger.failures:
        branch_id = ledger.read_call_order.get(failure.call_id)
        snapshot = ledger.snapshot_for(failure.call_id)
        if (
            branch_id is None or branch_id in represented or snapshot is None
            or failure.name not in snapshot.capability_fingerprints
        ):
            continue
        capability_id = ledger.business_tools[failure.name]
        source = source_by_capability[capability_id]
        definition = LOCAL_READS.get(capability_id)
        branches.append(SourceBranch(
            id=branch_id,
            target=definition.spec.name if definition else _SOURCE_TARGETS.get(
                capability_id, _SOURCE_LABELS.get(source, source),
            ),
            source=source, capability_id=capability_id,
            capability_version=definition.spec.version if definition else None,
            status="blocked" if failure.error_code in _BLOCKED else "failed",
            error_code=failure.error_code, summary="来源查询未执行。",
            retention=source_retention(capability_id),
        ))
        represented.add(branch_id)
    if not branches:
        return None
    # A lone legacy OA binding card keeps its original response contract.
    if len(branches) == 1 and isinstance(ledger.terminal, BindingCard):
        return None

    branches.sort(key=lambda branch: int(branch.id[1:]))
    scope = ledger.budget_overrun
    if scope is not None:
        for branch in branches:
            if (
                branch.capability_id == "u8.get_budget" and branch.status in {"completed", "stale"}
                and branch.data is not None
                and isinstance(rows := branch.data.get(U8_BUDGET_VIEW_FIELDS["rows"]), list)
                and all(isinstance(row, dict) for row in rows)
            ):
                _include_budget_overrun(branch, _budget_overrun(branch, scope))
    question = (
        SourceClarification(question=sanitize_response_data(clarify.question))
        if clarify is not None else None
    )
    complete = question is None and all(
        branch.status == "completed"
        and not (
            branch.capability_id == "menjin.search_access"
            and branch.data is not None and branch.data.get("partial") is True
        )
        for branch in branches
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
