"""Assemble ordered read branches independently of model text."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, timedelta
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
    gate_name_key,
    mcp_page_coverage,
    source_branch_text,
    source_retention,
)
from app.infra.orchestration.agentscope_runtime.fact_analysis import (
    CAUSE_LIMIT,
    PARTIAL_NOTICE,
    extract_and_compute,
    is_partial_coverage,
    verify_analytical_reply,
)
from app.infra.orchestration.agentscope_runtime.ledger import (
    BindingCard,
    Clarify,
    LedgerExecution,
    TurnLedger,
)
from app.infra.orchestration.agentscope_runtime.read_goals import (
    CUSTODY,
    PERSON,
    SITUATION,
    SUMMARY,
    TREND,
    ReadGoals,
)
from app.infra.sdui.response_envelope_builder import sanitize_response_data
from app.semantics.entities import gate_candidate, resolve_entity
from app.semantics.registry import DEFAULT_REGISTRY, exposure_for
from app.semantics.render import descriptive_rows, verify_and_render_fra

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
    elif item.execution.status == "completed" and not error:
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


def _include_budget_pages(ledger: TurnLedger, branches: list[SourceBranch]) -> set[str]:
    """Use the row proof for page continuity and identity, then verify the snapshot."""
    scope = ledger.budget_overrun
    if scope is None:
        return set()
    pages = {
        b.id: b for b in branches
        if b.capability_id == "u8.get_budget" and b.status in {"completed", "stale"}
        and b.data is not None
        and isinstance(rows := b.data.get(U8_BUDGET_VIEW_FIELDS["rows"]), list)
        and all(isinstance(row, dict) for row in rows)
    }
    covered: set[str] = set()
    if scope == "visible_account_set":
        for proof in ledger.semantic_facts.coverage:
            if (proof.measure != "items[].overrun" or not proof.complete
                    or len(proof.branch_ids) < 2 or not set(proof.branch_ids) <= pages.keys()):
                continue
            group = [pages[bid] for bid in proof.branch_ids]
            first = group[0]
            if any(b.status != "completed" or b.observed_at != first.observed_at
                   or (b.data or {}).get("schemes") != (first.data or {}).get("schemes")
                   for b in group):
                continue
            checks = [_budget_overrun(b, "page") for b in group]
            if any(c["completion"] != "complete" for c in checks):
                continue
            items = [item for check in checks for item in check["items"]]
            _include_budget_overrun(first, {
                "basis": "u8_negative_remaining_amount", "scope": scope,
                "completion": "complete", "checked_count": sum(c["checked_count"] for c in checks),
                "shown_count": len(items), "items": items,
            })
            covered.update(proof.branch_ids)
    for branch in pages.values():
        if branch.id not in covered:
            _include_budget_overrun(branch, _budget_overrun(branch, scope))
    return covered


def _branch_completed(branch: SourceBranch) -> bool:
    return branch.status == "completed" and not (
        branch.capability_id == "menjin.search_access"
        and branch.data is not None and branch.data.get("partial") is True
    )


def _scope_cards(ledger: TurnLedger, branches: list[SourceBranch]) -> None:
    """Apply the admitted plan to cards before FRA. Do not expose unrelated unit rows."""
    plan = ledger.active_plan()
    for branch in branches:
        if branch.status != "completed" or branch.error_code or not branch.data:
            continue
        ids = {qid for cid, read in ledger.physical_reads.items() if read.branch_id == branch.id
               for qid in ledger.question_refs[cid]}
        nodes = [n for n in plan.executable if n.id in ids]
        if not nodes:
            continue
        data = branch.data
        if branch.capability_id == SITUATION:
            day = data.get("date")
            if day != branch.scope.get("date") or not any(
                not n.time_scope.compiled or day in n.time_scope.compiled for n in nodes
            ):
                _outside_scope(branch, "本次未取得指定日期的监管态势。")
                continue
            if all(n.target_entities for n in nodes):
                dimension = DEFAULT_REGISTRY.capabilities[SITUATION].entities[0]
                rows = data.get("units") or []
                names = {
                    m.candidates[0] for n in nodes for name in n.target_entities
                    if (m := resolve_entity(name, rows, dimension)).status == "exact"
                }
                if not names:
                    _outside_scope(branch, "未匹配到准确单位，人数未知。")
                    continue
                branch.data = {"date": day, "units": [u for u in rows if u["unit"] in names]}
                for key in ("commander", "duty_leader", "duty_police", "reserve_police"):
                    if data.get(key):
                        branch.data[key] = data[key]
                branch.summary = f"{day} 指定单位监管态势"
        elif branch.capability_id == TREND:
            scope = branch.scope
            unit = scope.get("unit")
            dimension = DEFAULT_REGISTRY.capabilities[TREND].entities[0]
            if not any(
                (not n.target_entities and not unit)
                or (isinstance(unit, str) and any(
                    resolve_entity(name, [unit], dimension).status == "exact"
                    for name in n.target_entities
                )) for n in nodes
            ):
                _outside_scope(branch, "未取得指定单位的逐日汇总。")
                continue
            window = nodes[0].time_scope
            days = window.month_days or window.compiled
            if days and not (
                (scope.get("date_from"), scope.get("date_to")) == (days[0], days[-1])
                or len(days) == 1 and scope.get("date") == days[0]
            ):
                _outside_scope(branch, "未取得指定日期的逐日汇总。")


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
    covered = _include_budget_pages(ledger, branches)
    question = (
        SourceClarification(question=sanitize_response_data(clarify.question))
        if clarify is not None else None
    )
    if ledger.semantic_turn:
        _scope_cards(ledger, branches)
    if ledger.person_lookup:
        # A misrouted tool can echo the lookup in any free-text field. Only retain
        # a fresh, independently scoped aggregate rebuilt from typed fields.
        for index, branch in enumerate(branches):
            goals = ledger.goals
            data = branch.data or {}
            day = data.get("date")
            if (branch.capability_id == SITUATION and branch.retention == "normal"
                    and branch.status == "completed" and not branch.error_code
                    and goals and goals.custody and not goals.unit and not goals.all_units
                    and isinstance(day, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
                    and day == branch.scope.get("date") and day in goals.days
                    and not data.get("message")):
                summary, missing = _custody_line(goals, f"{day} 全监", data, total=True)
                if not missing:
                    branches[index] = SourceBranch(
                        id=branch.id, source=branch.source, target=LOCAL_READS[SITUATION].spec.name,
                        capability_id=SITUATION, capability_version=branch.capability_version,
                        status="completed", summary=summary, scope={"date": day},
                    )
                    continue
            branch.retention = "temporary"
    if ledger.semantic_turn and not temporary:
        for branch in branches:
            if (branch.capability_id != "menjin.list_gates" or branch.status != "completed"
                    or branch.error_code or is_partial_coverage(branch)):
                continue
            gates = [row for row in (branch.data or {}).get("items", [])
                     if isinstance(row.get("name"), str)]
            for node in ledger.active_plan().executable:
                if "menjin" not in node.domains or len(node.target_entities) != 1:
                    continue
                needle = gate_name_key(node.target_entities[0])
                matches = [g["name"] for g in gates if gate_name_key(g["name"]) == needle] or [
                    g["name"] for g in gates
                    if gate_candidate(needle, g["name"], g.get("app_type_name"))
                ]
                if len(matches) > 1:
                    prompt = "匹配到多个门岗：" + "、".join(matches) + "。请确认要查询的门岗。"
                    branch.summary = sanitize_response_data(prompt)
                    question = SourceClarification(
                        question=branch.summary if len(branch.summary) <= 200 else
                        "匹配到多个门岗，请从门岗列表中确认完整名称。", branch_id=branch.id,
                    )
                    break
    complete = question is None and all(
        _branch_completed(branch) and (branch.id in covered or not is_partial_coverage(branch))
        for branch in branches
    )
    if ledger.semantic_turn and any(
        p.status == "partial_paginated" for p in ledger.semantic_facts.coverage
    ):
        complete = False
    usable = any(
        branch.status == "completed"
        or branch.status == "stale" and branch.capability_id != "u8.get_budget"
        for branch in branches
    )
    retained: SourceRetention = (
        "temporary"
        if (
            temporary or ledger.person_lookup or question is not None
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


def missing_custody(ledger: TurnLedger) -> tuple[str, ...]:
    """Only successful, same-day prison totals can trigger a single secondary read."""
    goals = ledger.goals
    if (
        goals is None or not goals.reference or goals.days != (ledger.clock.today.isoformat(),)
        or ledger.terminal is not None or ledger.staged is not None or ledger.model_error
        or ledger.failures or ledger.blocked_read_branches or ledger.supplement is not None
    ):
        return ()
    missing: set[str] | None = None
    covered: set[str] = set()
    for item in ledger.executions:
        if item.capability_id not in {SITUATION, SUMMARY}:
            continue
        if item.execution.status != "completed" or not item.projected:
            return ()
        view = SourceReadView.model_validate(item.projected)
        if view.stale or view.error_code or view.data is None:
            return ()
        data = view.data
        if item.capability_id == SUMMARY:
            # A limited summary covers only the keys it actually returned, including nulls.
            covered.update(data["counts"])
        elif data.get("date") == goals.days[0] and view.scope.get("date") == goals.days[0]:
            if data.get("message"):
                # Includes denial or unreadable board even when the duty half succeeded.
                return ()
            absent = {key for key in goals.custody if data.get(CUSTODY[key] + "_total") is None}
            missing = absent if missing is None else missing & absent
    return tuple(key for key in goals.custody if missing and key in missing - covered)


_CUSTODY_LABEL = {"zc": "在册", "zy": "实际在押"}
_POLICE_LABEL = {
    "commander": "指挥长", "duty_leader": "值班长", "duty_police": "值班警力",
    "reserve_police": "备勤警力", "unit_leader_names": "各单位主班领导",
}


def _custody_line(
    goals: ReadGoals, label: str, row: dict[str, Any], *, total: bool = False,
) -> tuple[str, set[str]]:
    counts = {
        key: _size(row.get(CUSTODY[key] + ("_total" if total else "")))
        for key in goals.custody
    }
    parts = [
        f"{_CUSTODY_LABEL[key]} {value} 人" if value is not None else f"{_CUSTODY_LABEL[key]}未知"
        for key, value in counts.items()
    ]
    if goals.difference:
        registered, custody = counts.get("zc"), counts.get("zy")
        parts.append(
            f"差额 {registered - custody} 人"
            if registered is not None and custody is not None else "差额未知"
        )
    return f"{label} " + "，".join(parts), {key for key in counts if counts[key] is None}


def _outside_scope(branch: SourceBranch, notice: str) -> None:
    # The client renders data and continuation actions independently of the summary.
    branch.status = "not_run"
    branch.summary = notice
    branch.data = branch.coverage = None
    branch.actions = []
    branch.scope = {}


def _situation(
    goals: ReadGoals, branch: SourceBranch, data: dict[str, Any],
) -> tuple[list[str], set[str]]:
    day = data.get("date")
    if day not in goals.situation_days or day != branch.scope.get("date"):
        return [], set()
    lines: list[str] = []
    missing: set[str] = set()
    if goals.custody and (len(goals.days) == 1 or goals.all_units):
        if goals.unit:
            units = data.get("units", [])
            if goals.named_units or not goals.all_units:
                requested = goals.named_units or (goals.unit,)
                units = [row for row in units if row.get("unit") in requested]
                if units and set(requested) - {u["unit"] for u in units}:
                    missing.add("units")
                    lines.append(f"{day} 部分指定单位未匹配，人数未知。")
            if not units or len(units) > 1 and not goals.all_units:
                if not goals.police:
                    return [], set()
                missing.update(goals.custody)
                lines.append(f"{day} 未匹配到准确单位，人数未知。")
                units = []
            # Keep any separate duty goal without showing prison totals as unit counts.
            branch.data = {
                "date": day, "units": units,
                **{field: data.get(field) for field in goals.police},
            }
            absent_from_all = set(goals.custody)
            for row in units:
                line, absent = _custody_line(goals, f"{day} {row['unit']}", row)
                lines.append(line)
                absent_from_all.intersection_update(absent)
            missing.update(absent_from_all)
        else:
            line, missing = _custody_line(goals, f"{day} 全监", data, total=True)
            lines.append(line)
    for field in goals.police:
        value = data.get(field)
        if not value:
            missing.add(field)
        if isinstance(value, list):
            value = "、".join(value)
        lines.append(f"{day} {_POLICE_LABEL[field]} {value or '未知'}")
    if not lines:
        lines.append(branch.summary)
    if data.get("message"):
        lines.append(data["message"])
    return lines, missing


def _trend(goals: ReadGoals, branch: SourceBranch, data: dict[str, Any]) -> tuple[list[str], bool]:
    scope = branch.scope
    unit = None if goals.all_units else goals.unit
    if (
        not goals.days or scope.get("date_from") != goals.days[0]
        or scope.get("date_to") != goals.days[-1] or scope.get("unit") != unit
        or scope.get("period") or scope.get("row_level") or scope.get("date")
        or data.get("message")
    ):
        return [], False
    rows = {row["date"]: row for row in data.get("daily_totals", ())}
    lines: list[str] = []
    complete = True
    for day in goals.days:
        line, missing = _custody_line(goals, f"{day} {unit or '全监'}", rows.get(day, {}))
        lines.append(line)
        if missing:
            complete = False
    return lines, complete


def _relative_windows(
    goals: ReadGoals, sources: MultiSourceResult,
) -> tuple[ReadGoals, ReadGoals]:
    """Prefer today's window independently for daily totals and unit snapshots."""
    if not goals.relative_span or not goals.custody:
        return goals, goals
    shifted = replace(goals, days=tuple(
        (date.fromisoformat(day) - timedelta(days=1)).isoformat() for day in goals.days
    ))
    snapshots: set[str] = set()
    exact_trend = shifted_trend = False
    for branch in sources.branches:
        if branch.status != "completed" or branch.retention != "normal" or branch.error_code:
            continue
        data = branch.data or {}
        if branch.capability_id == TREND:
            if branch.scope.get("date_to") == goals.days[-1]:
                exact_trend |= bool(_trend(goals, branch, data)[0])
            elif len(data.get("daily_totals", ())) == len(shifted.days):
                shifted_trend |= _trend(shifted, branch, data)[1]
        elif branch.capability_id == SITUATION and not data.get("message"):
            day = data.get("date")
            if day and day == branch.scope.get("date") and (not goals.unit or data.get("units")):
                snapshots.add(day)
    shifted_units = goals.days[-1] not in snapshots and snapshots.issuperset(shifted.days)
    return (
        shifted if shifted_trend and not exact_trend else goals,
        shifted if shifted_units else goals,
    )


def _work_peak(branch: SourceBranch, field: Literal["handling", "week"]) -> tuple[str, bool]:
    rows = (branch.data or {}).get(field)
    if not isinstance(rows, list):
        return "未取得待办统计，无法核实最多项。", False
    coverage = branch.coverage
    complete = coverage is not None and not is_partial_coverage(branch)
    key = "date" if field == "week" else "label"
    counts: dict[str, int | None] = {}
    for row in rows:
        label = row.get(key)
        if not label:
            complete = False
            continue
        counts[label] = _size(row.get("count")) if label not in counts else None
    verified = {label: count for label, count in counts.items() if count is not None}
    complete = complete and len(verified) == len(rows)
    if field == "week":
        try:
            start = date.fromisoformat(branch.scope["business_date"])
        except (KeyError, TypeError, ValueError):
            return "未取得准确业务日期，无法核实未来 7 天的到期分布。", False
        days = [(start + timedelta(days=i)).isoformat() for i in range(7)]
        complete = complete and set(verified) == set(days)
        verified = {day: verified[day] for day in days if day in verified}
        title = "未来 7 天逐日到期"
    else:
        if coverage and coverage.returned_count is not None:
            complete = complete and sum(verified.values()) == coverage.returned_count
        title = "待办分类"
    details = "，".join(f"{label} {count} 件" for label, count in verified.items())
    if not complete:
        return f"{title}未完整统计，无法确定最多项。" + (
            f"已核实部分为{details}。" if details else ""
        ), False
    peak = max(verified.values(), default=0)
    if peak:
        leaders = [label for label, count in verified.items() if count == peak]
        result = "、".join(leaders) + (
            f"并列最多，各 {peak} 件。" if len(leaders) > 1 else f"最多，共 {peak} 件。"
        )
    else:
        result = "未来 7 天均无到期事项。" if field == "week" else "当前没有待办事项。"
    return result + (f"\n{title}为{details}。" if details else ""), True


def _extra_text(text: str | None) -> str:
    # Only a separately delimited creative passage may follow the verified facts.
    passage = re.search(r"(?m)^【(创作|分析)】\s*(.+)\Z", text or "", re.S)
    if passage and not re.search(
        r"\d|[零〇一二三四五六七八九十百千万两]+[余多]?[人名辆次%]|"
        r"身份证|编号|姓名|(?:罪犯|犯人).{0,8}(?:监区|状态|释放)|联系方式|"
        r"(?:在押|在册|寄押|收押|释放|值班警力).{0,8}[零〇一二三四五六七八九十百千万两]", passage[2]
    ):
        return passage[0]
    return "附加创作或分析未能安全分离，本次仅展示已核实的结果。"


def _analytical_answer(
    goals: ReadGoals, sources: MultiSourceResult, text: str | None, gaps: list[str],
) -> str:
    allowed, digest = extract_and_compute(goals, sources)
    partial = any(
        is_partial_coverage(b) for b in sources.branches
        if b.status == "completed" and b.retention == "normal" and not b.error_code
    )
    verified = verify_analytical_reply(text, allowed, goals)
    logging.getLogger("uvicorn.error.agentscope_runtime").info(
        "agentscope_analysis verified=%s branches=%d gaps=%d",
        verified, len(sources.branches), len(gaps),
    )
    if verified and text:
        parts = [text.strip()]
        if goals.work_peak:
            parts[:0] = [
                b.summary for b in sources.branches
                if b.capability_id == "work.list_assigned" and b.status == "completed"
            ]
        if partial:
            parts.insert(0, PARTIAL_NOTICE)
        if goals.ask_cause and not re.search(
            r"无法确认|不能确定|无法确定|未记录|未提供.{0,8}原因", text
        ):
            parts.append(CAUSE_LIMIT)
    else:
        parts = [digest]
    if gaps:
        parts.append("以下内容未核实：" + "、".join(dict.fromkeys(gaps)) + "。")
    return "\n".join(parts)


def _with_coverage_notice(text: str | None, coverage_only: bool) -> str | None:
    if coverage_only and text and PARTIAL_NOTICE not in text:
        return f"{PARTIAL_NOTICE}\n{text}"
    return text


def requires_fact_check(sources: MultiSourceResult) -> bool:
    """Discovery terms alone do not turn a free list into a typed read."""
    return any(
        branch.capability_id and (spec := DEFAULT_REGISTRY.get(branch.capability_id))
        and (spec.measures or spec.list_fields or spec.summary_when)
        for branch in sources.branches if branch.status in {"completed", "stale"}
    )


def semantic_answer(
    ledger: TurnLedger, sources: MultiSourceResult, draft: str | None,
) -> str | None:
    """Apply the final card scope before accepting references from the model."""
    registry = ledger.fact_registry
    if not registry or not ledger.semantic_turn or sources.retention != "normal":
        return None
    if sources.completion == "none" and any(
        b.status == "stale" and b.capability_id == "u8.get_budget" for b in sources.branches
    ):
        return None
    valid = {b.id for b in sources.branches
             if b.status == "completed" and not b.error_code and b.retention == "normal"}
    invalid_dept = {b.id for b in sources.branches if b.error_code == "erp_invalid_dept"}
    rejected = any(a.branch_id not in valid for a in ledger.semantic_facts.atomic)
    if rejected:
        # A projected branch may have been ruled out by the scope checks above.
        # Recompute rather than keeping a delta whose second operand was rejected.
        ledger.reconcile_facts(valid)
    if not (registry.claims or ledger.semantic_facts.coverage or invalid_dept or rejected
            or ledger.repeated_failures or requires_fact_check(sources)):
        return None
    plan = ledger.active_plan()
    nodes = {node.id: node for node in plan.nodes}
    summaries: dict[str, list[str]] = {}
    for branch in sources.branches:
        if branch.id not in valid or not branch.capability_id:
            continue
        for qid in ledger.summary_questions(
            branch.id, branch.capability_id, include_partial=True,
        ):
            data = branch.data or {}
            if (branch.capability_id == "u8.get_budget" and ledger.budget_overrun
                    and "budget_overrun" not in data):
                continue
            rows = descriptive_rows(branch.capability_id, data)
            if branch.capability_id == SITUATION:
                intent = nodes[qid].intent.replace("值班领导", "值班长")
                for key, label in _POLICE_LABEL.items():
                    value = data.get(key)
                    if isinstance(value, list):
                        value = "、".join(value)
                    if label.removeprefix("各单位") in intent and value:
                        rows.append(f"{label} {value}")
            lines = [source_branch_text(branch)]
            lines.extend(row for row in rows if row and row not in branch.summary)
            summaries.setdefault(qid, []).append("\n".join(lines))
    ledger.direct_answers = set(summaries).difference(
        p.question_id for p in ledger.semantic_facts.coverage if p.status == "partial_paginated"
    )
    # An unpacked read can accompany a typed query without any model-side reference.
    # Keep the authorized source's own summary separate from every typed claim.
    siblings = [
        source_branch_text(branch) for branch in sources.branches
        if branch.id in valid and branch.capability_id
        and not DEFAULT_REGISTRY.get(branch.capability_id)
        and not ledger.summary_questions(branch.id, branch.capability_id)
        and source_retention(branch.capability_id) == "normal"
        and exposure_for(branch.capability_id).allow_model
    ]
    if not (registry.claims or invalid_dept or ledger.semantic_facts.coverage
            or rejected or ledger.repeated_failures or summaries):
        return None
    gaps: dict[str, str] = {}
    for cid, item in ledger.physical_reads.items():
        if (item.branch_id in invalid_dept
                or (item.capability_id, item.args_digest) in ledger.repeated_failures):
            for qid in ledger.question_refs[cid]:
                if not ledger.question_answered(qid):
                    gaps[qid] = (
                        "未找到匹配的有效分公司或车间，请核对名称。"
                        if item.branch_id in invalid_dept else "来源查询失败，未取得可核实结果。"
                    )
    answered = {claim.question for claim in registry.claims.values()}
    if sources.completion == "complete" and any(
        n.domains and n.id not in answered and not ledger.question_answered(n.id)
        for n in plan.nodes
    ):
        sources.completion = "partial"
    answer = verify_and_render_fra(
        draft, registry, plan, gaps=gaps, summaries=summaries,
    )
    ledger.replace_warm_history = True
    count = sum(k.startswith("F") for k in registry.claims)
    logging.getLogger("uvicorn.error.agentscope_runtime").info(
        "semantic_fra_rendered facts_count=%d derived_count=%d model_draft_adopted=%s "
        "placeholder_hits=%d r2_auto_bound=%d dropped_sentences=%d repaired_subquestions=%d "
        "tool_bytes_before=%d tool_bytes_after=%d r5_direction_warnings=%d",
        count, len(registry.claims) - count, answer.model_draft_adopted,
        answer.placeholder_hits, answer.r2_auto_bound, answer.dropped_sentences,
        answer.repaired_subquestions, ledger.tool_bytes_before, ledger.tool_bytes_after,
        answer.r5_direction_warnings,
    )
    return "\n".join(dict.fromkeys((answer.text, *siblings)))


def coverage_only_partial(sources: MultiSourceResult) -> bool:
    return (
        sources.completion == "partial" and sources.clarification is None
        and all(_branch_completed(b) and not b.error_code for b in sources.branches)
        and any(is_partial_coverage(b) for b in sources.branches)
    )


def evidence_answer(
    ledger: TurnLedger, sources: MultiSourceResult, text: str | None,
) -> tuple[str | None, bool]:
    """Return the checked answer and whether only data coverage is partial."""

    goals = ledger.goals
    if goals is None:
        coverage_only = coverage_only_partial(sources)
        return _with_coverage_notice(text, coverage_only), coverage_only
    goals, situation_goals = _relative_windows(goals, sources)
    matched: set[str] = set()
    periods: set[str] = set()
    metrics: set[str] = set()
    missing: set[str] = set()
    lines: list[str] = []
    summaries: list[SourceBranch] = []
    situations: dict[str, SourceBranch] = {}
    ignored: set[str] = set()
    if goals.all_units:
        # Keep the latest successful read per date. The ledger retains every execution.
        for branch in sources.branches:
            data = branch.data or {}
            day = data.get("date", "")
            if (
                branch.capability_id == SITUATION and branch.status == "completed"
                and not branch.error_code and day in situation_goals.situation_days
                and day == branch.scope.get("date")
                and data.get("units")
            ):
                if day in situations:
                    ignored.add(situations[day].id)
                situations[day] = branch
    # Other reads can answer independent parts of a mixed request even when the
    # recognizer has no goal for them. Only rule out competing inmate lookups.
    inmate_reads = {PERSON, SITUATION, TREND, SUMMARY}
    inmate_goals = inmate_reads.intersection(goals.capabilities)
    for branch in sources.branches:
        cap = branch.capability_id
        if branch.id in ignored or branch.status != "completed" or branch.error_code or not cap:
            continue
        data = branch.data or {}
        if cap == SUMMARY and (goals.custody or SUMMARY in goals.capabilities):
            summaries.append(branch)
            continue
        if cap not in goals.capabilities:
            if (inmate_goals or goals.analytical) and cap in inmate_reads:
                _outside_scope(branch, "该来源未查询本轮所问的人员或统计范围。")
            continue
        scoped = situation_goals if cap == SITUATION else goals
        if cap == SITUATION:
            facts, absent = _situation(scoped, branch, data)
            if not facts:
                _outside_scope(branch, goals.clarify or "本次未取得指定日期或单位的监管态势。")
                continue
            missing.update(absent)
            branch.summary = "；".join(facts)
        elif cap == TREND:
            facts, complete = _trend(scoped, branch, data)
            if not facts:
                _outside_scope(
                    branch,
                    data.get("message") or goals.clarify or "未取得指定日期和单位的逐日汇总。",
                )
                continue
            if not complete:
                missing.add(TREND)
            branch.summary = "\n".join(facts)
        elif cap == "work.list_assigned" and goals.work_peak:
            branch.summary, complete = _work_peak(branch, goals.work_peak)
            if not complete:
                missing.add(cap)
        elif cap == "menjin.get_stats":
            periods.add(branch.scope.get("period", ""))
        elif cap == PERSON:
            coverage = branch.coverage
            if coverage and coverage.returned_count and coverage.returned_count > 1:
                branch.summary += " 请在本次结果中确认要查看的人员。"
        matched.add(cap)
        if branch.retention == "normal":
            lines.append(source_branch_text(branch))
    if TREND in matched or (SITUATION in matched and TREND not in goals.capabilities):
        ignored.update(
            b.id for b in sources.branches
            if b.capability_id == TREND and b.status == "not_run" and not b.error_code
        )
    if ignored:
        sources.branches = [b for b in sources.branches if b.id not in ignored]
    labels = {str(k): label for k, label in ZHYW_METRIC_LABELS.items()}
    for branch in summaries:
        counts = (branch.data or {}).get("counts", {})
        requested = set(goals.summary)
        if goals.background_keys:
            requested.update(k for k in goals.background_keys if _size(counts.get(k)) is not None)
        elif SUMMARY in goals.capabilities and not requested:
            requested.update(counts.keys() - goals.custody)
        if not goals.background_keys and goals.reference and SITUATION in matched and not any(
            b.capability_id == SITUATION and (b.data or {}).get("message")
            for b in sources.branches
        ):
            requested.update(missing & CUSTODY.keys())
        keys = [key for key in counts if key in requested]
        if not keys:
            _outside_scope(branch, "综合业务当前快照未提供所问范围的指标。")
            continue
        branch.data = {
            "counts": {key: counts[key] for key in keys},
            "metric_labels": {key: labels[key] for key in keys},
        }
        values = []
        for key in keys:
            value = _size(counts[key])
            if value is not None:
                metrics.add(key)
            detail = f"{labels[key]} {value} 人" if value is not None else f"{labels[key]}未知"
            if goals.share and key != "zc":
                denominator = _size(counts.get("zc"))
                if denominator and value is not None:
                    detail += f"（占本来源在册 {value / denominator:.1%}）"
                else:
                    detail += "（同口径占比未知）"
                    missing.add("share")
            values.append(detail)
        scope = branch.scope.get("label") or "本人权限范围"
        prefix = f"综合业务当前快照（{scope}）"
        if goals.background_keys:
            prefix = "综合业务当前快照（本人权限范围，仅供参考）"
        elif goals.custody or goals.clarify:
            prefix += "，仅供参考"
        if (
            SUMMARY in goals.capabilities and not goals.clarify
            and (not goals.summary or set(keys) & set(goals.summary))
        ):
            matched.add(SUMMARY)
        if not goals.background_keys and goals.reference and set(keys) & missing:
            prefix = "指挥中心该项暂无数据，以下为" + prefix
        branch.summary = prefix + "，" + "，".join(values)
        lines.append(source_branch_text(branch))
    unmet = [cap for cap in goals.capabilities if cap not in matched]
    missing_days = (
        [day for day in situation_goals.situation_days if day not in situations]
        if goals.analytical and goals.all_units and len(goals.days) > 1 and goals.custody else []
    )
    incomplete = bool(
        unmet or missing or set(goals.summary) - metrics or set(goals.periods) - periods
        or goals.clarify or missing_days
    )
    if incomplete:
        sources.completion = "partial" if matched else "none"
    next_branch = ledger.read_branch_count
    for cap in unmet:
        if any(b.capability_id == cap and b.status != "completed" for b in sources.branches):
            continue
        source = LOCAL_READS[cap].source if cap in LOCAL_READS else "oa"
        target = LOCAL_READS[cap].spec.name if cap in LOCAL_READS else _SOURCE_TARGETS[cap]
        notice = goals.clarify or "本次未完成查询，未取得与所问条件匹配的结果。"
        next_branch += 1
        sources.branches.append(SourceBranch(
            id=f"b{next_branch}",
            source=source, target=target, capability_id=cap, capability_version=None,
            status="not_run", summary=notice, retention=source_retention(cap),
        ))
    coverage_only = not incomplete and coverage_only_partial(sources)
    if goals.work_peak and "work.list_assigned" in missing:
        # Keep _work_peak's coverage verdict instead of reranking an invalid series.
        if goals.ask_cause:
            lines.append(CAUSE_LIMIT)
    elif goals.analytical and matched and not goals.clarify and sources.retention == "normal":
        gaps = [f"{day} 单位明细" for day in missing_days]
        gaps.extend(b.target for b in sources.branches if b.status != "completed" or b.error_code)
        gaps.extend(labels[k] for k in goals.summary if k not in metrics)
        gaps.extend(
            "今日门禁" if p == "today" else "本月门禁" for p in goals.periods if p not in periods
        )
        gaps.extend(_CUSTODY_LABEL.get(k) or _POLICE_LABEL.get(k) or {
            TREND: "逐日汇总", "units": "部分指定单位", "share": "同口径占比",
            "work.list_assigned": "待办最多项",
        }[k] for k in sorted(missing))
        return _analytical_answer(goals, sources, text, gaps), coverage_only
    if sources.completion != "complete" and not coverage_only:
        lines.extend(
            source_branch_text(branch) for branch in sources.branches
            if branch.status != "completed" and branch.retention == "normal"
        )
        if incomplete:
            lines.append("部分指标或所问范围未核实，缺项未知。")
    elif text and not (
        goals.custody or goals.summary or goals.creative or goals.police or goals.work_peak
    ):
        return _with_coverage_notice(text, coverage_only), coverage_only
    if goals.creative and matched:
        if missing and not metrics and len(missing) == len(goals.custody) and goals.custody:
            lines.append("没有可核实的人数，无法据此得出实际分析结论。")
        else:
            lines.append(_extra_text(text))
    return "\n".join(lines), coverage_only
