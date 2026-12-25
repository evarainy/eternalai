"""Command-center snapshots and paged operational records."""

from app.semantics.contracts import (
    CapabilitySemantics,
    CoverageRule,
    DomainPack,
    EntityDimension,
    MeasureSpec,
    TermAlias,
    TimeAxisRule,
)

_PAGE = CoverageRule(paged=True)
_RANGE = ("date_from", "date_to")
_DATE = TimeAxisRule("记录日期", _RANGE, ("items[].date",))
_UNITS = (TermAlias("严管", ("严管监区",)), TermAlias("收教中心"))
_UNIT = EntityDimension("单位", "items[].unit", _UNITS)
_CUSTODY = (TermAlias("在押", ("实际在押",)), TermAlias("在册"))

ZHZX = DomainPack("zhzx", (
    CapabilitySemantics(
        "zhzx.get_situation", (*_CUSTODY, TermAlias("监管态势", ("指挥长", "值班警力"))),
        TimeAxisRule("单日快照", ("date",), ("date",), date_field="date"),
        entities=(EntityDimension("单位", "units[].unit", _UNITS),),
        fields=("commander", "duty_leader", "unit_leader_names", "duty_police",
                "reserve_police", "data_level"),
        measures=tuple(MeasureSpec(field, "人") for field in (
            "registered_total", "in_custody_total", "prev_registered_total",
            "prev_in_custody_total",
        )) + (
            MeasureSpec("units[].registered", "人", date_field="date", cues=("在册",),
                        target_terms=("监区", "单位")),
            MeasureSpec("units[].in_custody", "人", date_field="date", cues=("在押",),
                        target_terms=("监区", "单位")),
            MeasureSpec("units[].duty_leader", "值班领导", text=True, cues=("值班", "主班")),
            MeasureSpec("units[].duty_police", "值班警力", text=True, cues=("值班", "警力")),
            MeasureSpec("units[].reserve_police", "备勤警力", text=True, cues=("备勤", "警力")),
        ),
        notes="全监总数与单位行分开。同日同范围比较在册和在押，快照差额不能推算收押或出监人数。",
    ),
    CapabilitySemantics(
        "zhzx.list_daily_reports",
        (TermAlias("数据日报", ("在押趋势", "在册趋势", "日报")), *_CUSTODY),
        TimeAxisRule("逐日快照", ("date", *_RANGE), ("daily_totals[].date", "items[].date")),
        filters=("unit", "period", "row_level"), entities=(_UNIT,),
        coverage=CoverageRule(paged=True, full_aggregate="daily_totals", aggregate_entity="unit",
                              excluded_filters=("date", "period", "row_level"), max_days=31),
        fields=("items[].row_level", "items[].registered", "items[].actual_custody", "message"),
        measures=(MeasureSpec("daily_totals[].registered", "人", date_field="daily_totals[].date"),
                  MeasureSpec("daily_totals[].in_custody", "人",
                              date_field="daily_totals[].date")),
        notes="仅日期区间、单位精确匹配且逐日有证据时豁免聚合分页。缺日缺值不补零，存量不跨日求和。",
    ),
    CapabilitySemantics(
        "zhzx.get_duty_roster", (TermAlias("值班表", ("月度值班",)),),
        TimeAxisRule("排班日期", ("year", "month", "date"), ("items[].rows[].date",)),
        filters=("prison",), entities=(EntityDimension("监狱", "items[].prison"),),
        fields=("items[].rows[].commander", "items[].rows[].leaders", "items[].rows[].officers"),
    ),
    CapabilitySemantics(
        "zhzx.list_duty_logs", (TermAlias("值班日志"),), _DATE, coverage=_PAGE,
        fields=("items[].duty_leader", "items[].duty_police"),
    ),
    CapabilitySemantics(
        "zhzx.list_supervision", (TermAlias("督察", ("督导",)),), _DATE,
        filters=("status", "unit", "approval_status"), entities=(_UNIT,), coverage=_PAGE,
        fields=("items[].status", "items[].approval_status", "items[].problem"),
        measures=(MeasureSpec("items[]", "条", "count"),),
    ),
    CapabilitySemantics(
        "zhzx.list_hazards", (TermAlias("隐患", ("销号",)),),
        TimeAxisRule("年度", ("year",), ("items[].year",)),
        filters=("responsible_unit", "is_closed"), coverage=_PAGE,
        entities=(EntityDimension("责任单位", "items[].responsible_unit", _UNITS),),
        fields=("items[].is_closed", "items[].problem", "items[].deadline"),
        measures=(MeasureSpec("items[]", "条", "count"),),
    ),
    CapabilitySemantics(
        "zhzx.list_reports", (TermAlias("协调处置", ("协调报表",)),), _DATE,
        filters=("status",), coverage=_PAGE, fields=("items[].report_type", "items[].status"),
        measures=(MeasureSpec("items[]", "条", "count"),),
    ),
), display_name="指挥中心")
