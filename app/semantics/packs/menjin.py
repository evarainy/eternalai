"""Access totals and separately authorized personal records."""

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

_GATES = ("gate_id", "gate_name", "all_gates")
_NOW = TimeAxisRule("当前快照")
_GATE = EntityDimension("门岗", "scope.gate_name", discovery_source="menjin.list_gates")
MENJIN = DomainPack("menjin", (
    CapabilitySemantics(
        "menjin.list_gates", (TermAlias("门岗", ("门禁点位",)),), _NOW,
        entities=(EntityDimension("门岗", "items[].name"),
                  EntityDimension("门岗类型", "items[].app_type_name")),
        measures=(MeasureSpec("items[].id", "个", "count", group_by="items[].app_type_name"),),
        fields=("items[].id", "items[].name", "items[].app_type_name"),
    ),
    CapabilitySemantics(
        "menjin.get_stats", (TermAlias("进出人次", ("门禁", "进出统计", "通行情况")),),
        TimeAxisRule("今日或本月", ("period",), observed=("scope.period",)),
        filters=_GATES, entities=(_GATE,), measures=(MeasureSpec("person_in_total", "人次"),
                                  MeasureSpec("person_out_total", "人次"),
                                  MeasureSpec("vehicle_in_total", "辆次"),
                                  MeasureSpec("vehicle_out_total", "辆次"),
                                  MeasureSpec("item_in_total", "次"),
                                  MeasureSpec("item_out_total", "次")),
    ),
    CapabilitySemantics(
        "menjin.get_in_prison", (TermAlias("当前在内"),), _NOW, filters=_GATES,
        entities=(_GATE,),
        measures=(MeasureSpec("person_total", "人"), MeasureSpec("vehicle_total", "辆")),
    ),
    CapabilitySemantics(
        "menjin.search_access", (TermAlias("通行记录"),),
        TimeAxisRule("今日、近七天或本月", ("range",)), filters=(*_GATES, "name", "names"),
        coverage=CoverageRule(paged=True), fields=("batch", "partial", "person_summaries[].status"),
        exposure=card_only(
            lookup_fields=("name", "names"),
            cues=("记录", "明细", "名单", "哪些人", "人员清单", "具体是谁"),
            topics=("门禁", "门岗", "进出", "出入", "通行", "过门", "过岗"),
        ),
    ),
), display_name="门禁")
