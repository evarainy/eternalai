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

# DeskErpReaderPort.list_depts returns items: list[str].
# Never substitute default_dept for a requested workshop or for all departments.
_DEPT = EntityDimension("分公司/车间", "scope.dept", discovery_source="erp.list_depts")
_LINE = EntityDimension("产线", "items[].line_name")
_ALL = ("全厂", "各分公司", "各车间", "各产线", "所有分公司", "所有车间", "全部产线")
_COMPANY = ("车间", "分公司")
_PAGE = CoverageRule(paged=True, collective_cues=_ALL, narrowing_filters=(
    "line_name", "product_keyword", "customer_keyword", "only_unmet", "planned_only",
))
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
        "erp.list_depts", (TermAlias("分公司目录", ("各车间", "全厂")),),
        TimeAxisRule("当前目录"), entities=(EntityDimension("分公司/车间", "items[]"),),
        measures=(MeasureSpec("items[]", "个", "count"),),
        directory_cues=("目录", "清单", "列表", "有哪些", "哪些分公司", "哪些车间",
                        "多少个分公司", "多少个车间", "几家分公司"),
    ),
    CapabilitySemantics(
        "erp.get_period", (TermAlias("生产期间", ("有效月", "出工天数")),),
        TimeAxisRule("工作日历", ("as_of_date",), ("data.current_date", "data.effective_month")),
        coverage=CoverageRule(collective_cues=_ALL),
        filters=("dept",), entities=(_DEPT,),
        measures=(MeasureSpec("data.month_planned_workdays", "天"),
                  MeasureSpec("data.month_worked_days", "天")),
    ),
    CapabilitySemantics(
        "erp.get_task_progress", (TermAlias("任务进度", ("月周任务", "人均产值")),),
        TimeAxisRule("月周任务", _MONTH, ("data.effective_month", "data.latest_work_date"),
                     month_snapshot=True),
        coverage=CoverageRule(collective_cues=_ALL),
        filters=("dept",), entities=(_DEPT,),
        measures=(
            MeasureSpec("data.realtime_month_output", "元", cues=("产值", "产量"),
                        target_terms=_COMPANY),
            MeasureSpec("data.weekly_actual", "元"),
            MeasureSpec("data.est_month_per_capita", "元/人", cues=("人均产值", "人均"),
                        target_terms=_COMPANY),
            MeasureSpec("data.month_progress_rate", "%", "ratio", scale=100,
                        cues=("进度", "完成率", "进度率"), target_terms=_COMPANY),
            MeasureSpec("data.weekly_progress_rate", "%", "ratio", scale=100),
        ),
    ),
    CapabilitySemantics(
        "erp.get_output_total", (TermAlias("产值", ("区间产值",)),),
        TimeAxisRule("区间对比", (*_RANGE, "effective_month", "compare_date_from",
                                  "compare_date_to", "compare_effective_month"),
                     ("primary.date_from", "primary.date_to", "compare.date_from",
                      "compare.date_to"), interval=("primary.date_from", "primary.date_to")),
        filters=("dept", "line_name", "scope"),
        entities=(_DEPT, EntityDimension("产线", "primary.line_name")),
        coverage=CoverageRule(collective_cues=_ALL, narrowing_filters=("line_name",)),
        fields=("primary.line_name", "primary.scope", "compare.scope"),
        measures=(MeasureSpec("primary.output_amount", "元", cues=("产值", "产量"),
                              target_terms=("车间", "分公司")),
                  MeasureSpec("compare.output_amount", "元"), MeasureSpec("diff_amount", "元"),
                  MeasureSpec("change_rate", "%", "ratio", scale=100)),
    ),
    CapabilitySemantics(
        "erp.list_daily_progress", (TermAlias("逐日达标", ("达标", "未达标", "零入库")),),
        TimeAxisRule("生产日", _RANGE, ("items[].work_date", "scope.business_date")),
        filters=("dept", "planned_only", "target_tier", "only_unmet"),
        entities=(_DEPT,), coverage=_PAGE, fields=("items[].status",),
        measures=(MeasureSpec("items[].actual_output", "元", "sum",
                              date_field="items[].work_date", cues=("产值", "产量"),
                              target_terms=("车间", "分公司")),
                  MeasureSpec("items[].strive_rate", "%", "ratio", scale=100,
                              exclude_states=("in_progress", "rest_day", "undetermined"),
                              date_field="items[].work_date", cues=("完成率",),
                              target_terms=("车间", "分公司")),
                  MeasureSpec("items[].status", "天", "count", date_field="items[].work_date",
                              count_if=("met_ensure", "met_strive", "met_stretch"),
                              cues=("达标天数", "达标"), target_terms=("车间", "分公司"),
                              exclude_states=("in_progress", "rest_day", "undetermined")),
                  MeasureSpec("undetermined_days", "天")),
        notes="in_progress 当日尚未结算，不判达标或未达标。rest_day、undetermined 单列。",
    ),
    CapabilitySemantics(
        "erp.list_line_progress", (TermAlias("产线", ("产线进度",)),),
        TimeAxisRule("有效月", _MONTH, ("effective_month",), month_snapshot=True),
        filters=("dept", "line_name"), entities=(_DEPT, _LINE), coverage=_PAGE,
        fields=("items[].target_source",),
        measures=(
            MeasureSpec("items[].mtd_output", "元", "sum", cues=("产值", "产量"),
                        target_terms=("产线",)),
            MeasureSpec("items[].avg_headcount", "人"),
            MeasureSpec("items[].est_month_per_capita", "元/人", cues=("人均产值", "人均"),
                        target_terms=("产线",)),
            MeasureSpec("items[].achieved_tier", "达标档位", text=True,
                        cues=("档", "达标", "力争", "超争", "保底", "进度")),
            *_products("items[].products[]."),
        ),
    ),
    CapabilitySemantics(
        "erp.list_line_products", (TermAlias("产品构成", ("产线产品",)),),
        TimeAxisRule("入库区间", (*_RANGE, "effective_month"), _RANGE, interval=_RANGE),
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
        coverage=CoverageRule(collective_cues=_ALL),
        measures=(MeasureSpec("duty_leader.name", "值班领导", text=True, cues=("值班", "主班")),
                  MeasureSpec("labor_deputy.name", "分管劳务", text=True, cues=("分管", "劳务"))),
    ),
    CapabilitySemantics(
        "erp.get_staff_counts", (TermAlias("员工分布", ("在册员工", "开工人数")),),
        TimeAxisRule("最新快照", observed=("snapshot_date",)),
        coverage=CoverageRule(collective_cues=_ALL),
        filters=("dept",), entities=(_DEPT,),
        measures=tuple(MeasureSpec(field, "人") for field in (
            "registered", "working", "hospitalized", "outside", "on_duty", "auxiliary", "new_staff",
        )),
    ),
), display_name="ERP")
