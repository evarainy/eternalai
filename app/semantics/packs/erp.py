"""ERP values retain the department and time basis of the original read."""

from app.semantics.contracts import (
    CapabilitySemantics,
    CoverageRule,
    DomainPack,
    EntityDimension,
    MeasureSpec,
    TermAlias,
    TimeAxisRule,
)

# DeskErpReaderPort.list_depts returns items: list[str]. It is not a chat tool.
# Never substitute default_dept for a requested workshop or for all departments.
_DEPT = EntityDimension("分公司/车间", "scope.dept", discovery_source="erp.list_depts")
_LINE = EntityDimension("产线", "items[].line_name")
_PAGE = CoverageRule(paged=True)
_RANGE = ("date_from", "date_to")
_MONTH = ("as_of_date", "effective_month")


def _products(prefix: str) -> tuple[MeasureSpec, ...]:
    return (
        MeasureSpec(prefix + "output_amount", "元", "sum"),
        MeasureSpec(prefix + "line_total_amount", "元", "unique_parent_sum",
                    parent_key=prefix + "line_name"),
        MeasureSpec(prefix + "share_ratio", "%", "ratio", scale=100),
    )


ERP = DomainPack("erp", (
    CapabilitySemantics(
        "erp.get_period", (TermAlias("生产期间", ("有效月", "出工天数")),),
        TimeAxisRule("工作日历", ("as_of_date",), ("data.current_date", "data.effective_month")),
        filters=("dept",), entities=(_DEPT,),
        measures=(MeasureSpec("data.month_planned_workdays", "天"),
                  MeasureSpec("data.month_worked_days", "天")),
    ),
    CapabilitySemantics(
        "erp.get_task_progress", (TermAlias("任务进度", ("月周任务", "人均产值")),),
        TimeAxisRule("月周任务", _MONTH, ("data.effective_month", "data.latest_work_date")),
        filters=("dept",), entities=(_DEPT,),
        measures=(
            MeasureSpec("data.realtime_month_output", "元"),
            MeasureSpec("data.weekly_actual", "元"),
            MeasureSpec("data.est_month_per_capita", "元/人"),
            MeasureSpec("data.month_progress_rate", "%", "ratio", scale=100),
            MeasureSpec("data.weekly_progress_rate", "%", "ratio", scale=100),
        ),
    ),
    CapabilitySemantics(
        "erp.get_output_total", (TermAlias("产值", ("区间产值",)),),
        TimeAxisRule("区间对比", (*_RANGE, "effective_month", "compare_date_from",
                                  "compare_date_to", "compare_effective_month"),
                     ("primary.date_from", "primary.date_to", "compare.date_from",
                      "compare.date_to")),
        filters=("dept", "line_name", "scope"), entities=(_DEPT,),
        fields=("primary.line_name", "primary.scope", "compare.scope"),
        measures=(MeasureSpec("primary.output_amount", "元"),
                  MeasureSpec("compare.output_amount", "元"), MeasureSpec("diff_amount", "元"),
                  MeasureSpec("change_rate", "%", "ratio", scale=100)),
    ),
    CapabilitySemantics(
        "erp.list_daily_progress", (TermAlias("逐日达标", ("达标", "未达标", "零入库")),),
        TimeAxisRule("生产日", _RANGE, ("items[].work_date", "scope.business_date")),
        filters=("dept", "planned_only", "target_tier", "only_unmet"),
        entities=(_DEPT,), coverage=_PAGE, fields=("items[].status",),
        measures=(MeasureSpec("items[].actual_output", "元", "sum"),
                  MeasureSpec("items[].strive_rate", "%", "ratio", scale=100),
                  MeasureSpec("undetermined_days", "天")),
        notes="in_progress 当日尚未结算，不判达标或未达标。rest_day、undetermined 单列。",
    ),
    CapabilitySemantics(
        "erp.list_line_progress", (TermAlias("产线", ("产线进度",)), TermAlias("车间")),
        TimeAxisRule("有效月", _MONTH, ("effective_month",)),
        filters=("dept", "line_name"), entities=(_DEPT, _LINE), coverage=_PAGE,
        fields=("items[].achieved_tier", "items[].target_source"),
        measures=(
            MeasureSpec("items[].mtd_output", "元", "sum"),
            MeasureSpec("items[].avg_headcount", "人"),
            MeasureSpec("items[].est_month_per_capita", "元/人"),
            *_products("items[].products[]."),
        ),
    ),
    CapabilitySemantics(
        "erp.list_line_products", (TermAlias("产品构成", ("产线产品",)),),
        TimeAxisRule("入库区间", (*_RANGE, "effective_month"), _RANGE),
        filters=("dept", "line_name", "scope", "product_keyword", "customer_keyword"),
        entities=(_DEPT, _LINE), coverage=_PAGE,
        fields=("scope", "items[].product_short", "items[].customer_short"),
        measures=(MeasureSpec("line_total_amount", "元"), *_products("items[].")),
        notes="同一分公司、日期区间和入库口径下，每条产线总额只计一次，不与产品额相加。",
    ),
    CapabilitySemantics(
        "erp.search_stage_targets", (TermAlias("挂牌", ("整改对策",)),),
        TimeAxisRule("挂牌创建日期", (*_RANGE, "measure_days"), ("items[].created_at",)),
        filters=("dept", "keyword", "target_id"), entities=(_DEPT,), coverage=_PAGE,
        measures=(MeasureSpec("items[].id", "项", "count"),),
    ),
    CapabilitySemantics(
        "erp.get_duty", (TermAlias("分公司值班", ("分管劳务",)),),
        TimeAxisRule("值班日期", ("date",),
                     ("duty_leader.source_date", "labor_deputy.source_date")),
        filters=("dept", "mode"), entities=(_DEPT,),
        fields=("duty_leader.name", "labor_deputy.name"),
    ),
    CapabilitySemantics(
        "erp.get_staff_counts", (TermAlias("员工分布", ("在册员工", "开工人数")),),
        TimeAxisRule("最新快照", observed=("snapshot_date",)),
        filters=("dept",), entities=(_DEPT,),
        measures=tuple(MeasureSpec(field, "人") for field in (
            "registered", "working", "hospitalized", "outside", "on_duty", "auxiliary", "new_staff",
        )),
    ),
))
