"""The budget reader returns one authorized fiscal snapshot. Rates are percentage points."""

import re
from typing import TYPE_CHECKING

from app.semantics.contracts import (
    CapabilitySemantics,
    CoverageRule,
    DomainPack,
    EntityDimension,
    ExposurePolicy,
    MeasureSpec,
    TermAlias,
    TimeAxisRule,
)

if TYPE_CHECKING:
    from app.semantics.clock_time import TurnClock
    from app.semantics.kernel import AtomicFact
    from app.semantics.planner import QuestionNode


def _view(node: "QuestionNode") -> str:
    text = node.intent
    if re.search("月|季度|走势|趋势", text + node.time_scope.requested):
        return "months"
    if node.target_entities or re.search(
        r"超支|明细|分项|项目|排名|排行|排序|最[高低多少]|倒数|[前后]\s*[一二三四五六七八九十两\d]"
        r"|第.{1,5}页|本页|末页",
        text,
    ):
        return "rows"
    if re.search("表合计|指标合计|指标表总", text):
        return "total"
    return "rows" if "指标" in text else "summary"


def _gap(node: "QuestionNode", clock: "TurnClock") -> str | None:
    if not node.time_scope.requested:
        return None
    days = node.time_scope.compiled
    if days and len(days[0]) == 4:
        return None
    if days and re.search("月|季度?", node.time_scope.requested) and not re.search(
        r"\d月\d|日|号|天|周", node.time_scope.requested,
    ):
        if re.search("超支|明细|指标|分项|项目|表合计", node.intent):
            return "预算指标明细只有年度口径，不能核实分月明细。"
        return None
    return "预算只提供年度快照与月度执行数据，无法核实该时段。"


def _locks(node: "QuestionNode") -> dict[str, object]:
    result: dict[str, object] = {"view": _view(node)}
    if page := re.search(r"第\s*([1-9]\d*)\s*页", node.intent):
        result["page"] = int(page[1])
    if node.time_scope.compiled:
        result["fiscal_year"] = node.time_scope.compiled[0][:4]
    return result


def _overrun_summary(node: "QuestionNode") -> bool:
    return "超支" in node.intent and not node.target_entities


def _focus(node: "QuestionNode", atom: "AtomicFact") -> int:
    if _overrun_summary(node):
        return 0
    view = _view(node)
    root = {"rows": "items[]", "total": "total_row", "months": "months[]"}.get(view, view)
    if not atom.measure.startswith(root + "."):
        return 0
    if "超支" in node.intent:
        return 4 if atom.measure.endswith(".overrun") and atom.value != 0 else 0
    if atom.measure.endswith(".overrun"):
        return 0
    if view == "months":
        field = "exec_amount"
        if "率" in node.intent:
            field = "cumulative_rate" if "累计" in node.intent else "monthly_rate"
        return 3 if atom.measure.endswith(field) else 0
    return 3 if any(c in node.intent for m in _MEASURES if atom.measure == m.field
                    for c in m.cues) else 1


def _amounts(root: str, budget: str) -> tuple[MeasureSpec, ...]:
    return (
        MeasureSpec(root + budget, "万元", label="预算额", cues=("预算额", "预算总额")),
        MeasureSpec(root + "exec_amount", "万元", label="执行额", cues=("执行金额", "执行额")),
        MeasureSpec(root + "remaining_amount", "万元", label="结余",
                    cues=("余额", "结余", "剩余金额")),
        MeasureSpec(root + "exec_rate", "%", "ratio", label="执行率", cues=("执行率",),
                    target_terms=("指标", "项目", "分项")),
    )


_MEASURES = (
    *_amounts("summary.", "total_amount"),
    MeasureSpec("summary.remaining_rate", "%", "ratio", label="剩余率", cues=("剩余率",)),
    *_amounts("total_row.", "budget_amount"),
    *_amounts("items[].", "budget_amount"),
    MeasureSpec("items[].overrun", "万元", label="超支额", source="items[].remaining_amount",
                negative_balance=True, cues=("超支",)),
    MeasureSpec("months[].exec_amount", "万元", "sum", label="月执行额", cues=("执行额",)),
    MeasureSpec("months[].monthly_rate", "%", "ratio", label="月执行率", cues=("执行率",)),
    MeasureSpec("months[].cumulative_rate", "%", "ratio", label="累计执行率", cues=("累计",)),
)

U8 = DomainPack("u8", (
    CapabilitySemantics(
        "u8.get_budget", (TermAlias("预算", ("U8", "账套", "预算执行", "超支", "执行率")),),
        TimeAxisRule("预算年度", ("fiscal_year",), ("fiscal_year",),
                     fiscal_year="fiscal_year", month_field="months[].month"),
        filters=("view", "order_by", "descending"),
        entities=(EntityDimension("指标", "items[].name"),),
        measures=_MEASURES, fields=("schemes[]", "scope.unit", "items[].department"),
        coverage=CoverageRule(paged=True, paged_root="items", row_key="items[].zbid"),
        exposure=ExposurePolicy(), argument_locks=_locks, focus=_focus,
        summary_when=_overrun_summary,
        notes="金额单位万元，执行率为百分数。超支额取负结余的绝对值，禁止从执行率反推。",
    ),
), display_name="U8", domain_pattern="u8|预算|账套", scope_gap=_gap,
    entity_terms=("指标", "项目", "分项"),
    non_time_phrases=("当前账套",),
    generic_pattern=(
        r"(?:本|当前|全|整个|默认)?账套(?:全部)?(?:预算)?(?:指标|明细|项目)?"
        r"|(?:本页|全部|所有|今年)?(?:预算|超支)?(?:指标|明细|项目|指标明细|执行率|预算额|超支)"
    ), prompt="账套范围、页码和预算指标名不是实体。")
