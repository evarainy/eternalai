"""Access totals and separately authorized personal records."""

import re
from typing import TYPE_CHECKING

from app.semantics.clock_time import TimeScope, TurnClock
from app.semantics.contracts import (
    CapabilitySemantics,
    CoverageRule,
    DomainPack,
    EntityDimension,
    MeasureSpec,
    TermAlias,
    TimeAxisRule,
    card_only,
)

if TYPE_CHECKING:
    from app.semantics.kernel import AtomicFact
    from app.semantics.planner import QuestionNode


def _scope(card: object, clock: TurnClock) -> TimeScope:
    days = {"today": (clock.today.isoformat(),), "7d": clock.recent_days(7),
            "month": clock.month_days()}
    return TimeScope("", days.get(getattr(card, "period", None) or "", ()))


def _gap(node: "QuestionNode", clock: TurnClock) -> str | None:
    if not node.time_scope.requested:
        return None
    scope = node.time_scope
    if scope.compiled == (clock.today.isoformat(),):
        return None
    if re.search("在内|滞留|未出", node.intent):
        return "门禁在内人数仅支持当前快照，无法核实该历史时段。"
    if scope.requested in {"本月", "这个月", "这月"} or (
        re.search("记录|明细", node.intent) and scope.compiled == clock.recent_days(7)
    ):
        return None
    return "门禁进出统计仅支持今日或本月，不支持所问时段。通行明细另支持近7天。"


_CONFLICTS = (("gate_name", ("gate_id", "all_gates")),)
_GATES = ("gate_id", "gate_name", "all_gates")
_NOW = TimeAxisRule("当前快照")
_GATE = EntityDimension("门岗", "scope.gate_name", discovery_source="menjin.list_gates")


def _focus(n: "QuestionNode", a: "AtomicFact") -> int | None:
    m, text = a.measure, n.intent
    if m.startswith("vehicle_"):
        return 3 if "车" in text else 0
    if m.startswith("item_"):
        return 3 if "物" in text else 0
    return 3 if "人" in text else 1


MENJIN = DomainPack("menjin", (
    CapabilitySemantics(
        "menjin.list_gates", (TermAlias("门岗", ("门禁点位",)),), _NOW,
        entities=(EntityDimension("门岗", "items[].name"),
                  EntityDimension("门岗类型", "items[].app_type_name")),
        measures=(MeasureSpec("items[].id", "个", "count", group_by="items[].app_type_name"),),
        fields=("items[].id", "items[].name", "items[].app_type_name"),
        shared=True,
    ),
    CapabilitySemantics(
        "menjin.get_stats", (TermAlias("进出人次", ("门禁", "进出统计", "通行情况")),),
        TimeAxisRule("今日或本月", ("period",), observed=("scope.period",)), focus=_focus,
        conflicts=_CONFLICTS, filters=_GATES, entities=(_GATE,),
        measures=(MeasureSpec("person_in_total", "人次"),
                                  MeasureSpec("person_out_total", "人次"),
                                  MeasureSpec("vehicle_in_total", "辆次"),
                                  MeasureSpec("vehicle_out_total", "辆次"),
                                  MeasureSpec("item_in_total", "次"),
                                  MeasureSpec("item_out_total", "次")),
    ),
    CapabilitySemantics(
        "menjin.get_in_prison", (TermAlias("当前在内"),), _NOW, filters=_GATES,
        conflicts=_CONFLICTS,
        entities=(_GATE,),
        measures=(MeasureSpec("person_total", "人"), MeasureSpec("vehicle_total", "辆")),
    ),
    CapabilitySemantics(
        "menjin.search_access", (TermAlias("通行记录"),),
        TimeAxisRule("今日、近七天或本月", ("range",)),
        conflicts=_CONFLICTS, filters=(*_GATES, "name", "names"),
        coverage=CoverageRule(paged=True), fields=("batch", "partial", "person_summaries[].status"),
        exposure=card_only(
            lookup_fields=("name", "names"),
            cues=("记录", "明细", "名单", "哪些人", "人员清单", "具体是谁"),
            topics=("门禁", "门岗", "进出", "出入", "通行", "过门", "过岗"),
        ),
    ),
), display_name="门禁",
    entity_filters=(("gate_name", "门|门岗"),),
    entity_terms=("门岗",), entity_pattern=r"[a-zA-Z]+门(?:岗)?|[东南西北]门(?:岗)?",
    domain_pattern="门禁|门岗|ab门|通行",
    scope_gap=_gap, default_scope=_scope, named_priority=("menjin.list_gates",),
    generic_pattern=r"在内人数|门岗类型|应用类型|(?:当前账号)?可见(?:的)?门岗",
    labels=(
        ("items[].id", "门岗"),
        ("vehicle_in_total", "车辆进入"),
        ("vehicle_out_total", "车辆离开"),
        ("item_in_total", "物品进入"),
        ("item_out_total", "物品离开"),
        ("person_in_total", "进入"),
        ("person_out_total", "离开"),
        ("person_total", "在内人员"),
        ("vehicle_total", "在内车辆"),
    ),
)
