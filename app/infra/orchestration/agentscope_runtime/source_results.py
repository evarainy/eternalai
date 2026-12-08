"""Assemble ordered read branches independently of model text."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.chat_sources import (
    LOCAL_READS,
    MultiSourceResult,
    SourceAction,
    SourceBranch,
    SourceBranchStatus,
    SourceCoverage,
    SourceReadView,
    SourceRetention,
    mcp_page_coverage,
    source_retention,
)
from app.infra.orchestration.agentscope_runtime.ledger import LedgerExecution, TurnLedger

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
    if not branches:
        return None
    # Preserve the old single OA binding/card contract. Single new sources use
    # the v1 projection so their source-specific data and actions are available.
    if (
        len(branches) == 1
        and not ledger.compound_read
        and branches[0].source == "oa"
        and branches[0].capability_id not in LOCAL_READS
        and len(ledger.executions) == 1
        and len(ledger.selected_sources) <= 1
    ):
        return None
    seen = {branch.source for branch in branches}
    for index, source in enumerate(ledger.selected_sources, ledger.read_branch_count + 1):
        if source not in seen:
            branches.append(
                SourceBranch(
                    id=f"b{index}",
                    target=_SOURCE_LABELS.get(source, source),
                    source=source,
                    capability_id=None,
                    capability_version=None,
                    status="not_run",
                    summary="已选来源尚未完成查询",
                )
            )
    order = {source: index for index, source in enumerate(ledger.selected_sources)}
    branches.sort(key=lambda branch: (order.get(branch.source, len(order)), int(branch.id[1:])))
    complete = all(branch.status == "completed" for branch in branches)
    usable = any(branch.status in {"completed", "stale"} for branch in branches)
    retained: SourceRetention = (
        "temporary"
        if temporary or any(branch.retention == "temporary" for branch in branches)
        else "normal"
    )
    return MultiSourceResult(
        completion="complete" if complete else "partial" if usable else "none",
        branches=branches,
        retention=retained,
    )
