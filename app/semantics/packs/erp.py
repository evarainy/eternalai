"""ERP values retain the department and time basis of the original read."""

import re
from typing import TYPE_CHECKING

from app.semantics.contracts import (
    CapabilitySemantics,
    CoverageRule,
    DomainPack,
    EntityDimension,
    MeasureSpec,
    TermAlias,
    TimeAxisRule,
)

if TYPE_CHECKING:
    from app.semantics.kernel import AtomicFact
    from app.semantics.planner import QuestionNode

# DeskErpReaderPort.list_depts returns items: list[str].
# Never substitute default_dept for a requested workshop or for all departments.
ERP_DIRECTORY = "erp.list_depts"
_DEPT = EntityDimension("分公司/车间", "scope.dept", discovery_source=ERP_DIRECTORY)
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


_OUTPUT_COMPARE = re.compile("对比|比较|相比|环比|同比|变化率|对照|差额|比上")


def _focus(n: "QuestionNode", a: "AtomicFact") -> int | None:
    m, text = a.measure, n.intent
    if a.capability_id == "erp.get_task_progress" and "周" in text:
        if m == "data.weekly_actual":
            return 3 if re.search("产值|产量|实际", text) else 0
        if m == "data.weekly_progress_rate":
            return 3 if re.search("进度|完成率", text) else 0
        if "月" not in text:
            return 0
    if a.capability_id == "erp.get_output_total" and (
        n.comparison or _OUTPUT_COMPARE.search(text)
    ):
        return 3
    if a.capability_id == "erp.list_line_progress":
        if ".products[]" in m and not re.search("产品|构成|占比", text):
            return 0
        if m == "items[].avg_headcount" and not re.search("人数|人头", text):
            return 0
        if m == "items[].est_month_per_capita" and not re.search("人均|进度", text):
            return 0
    if a.capability_id in {"erp.list_line_products", "erp.list_line_progress"} and "占比" in text:
        if m.endswith(".share_ratio"):
            return 3
        # A missing sibling column is not a gap in the reported ratio.
        if not re.search("金额|总额|人数|人均|产量|产值(?!占比)", text):
            return 0
    if a.capability_id == "erp.list_daily_progress":
        if m == "items[].strive_rate":
            return 3 if not a.state and re.search("率|百分比", text) else 0
        if m == "items[].status":
            return 3 if re.search("达|档|力争|超争|入库|逐日|每天|每日|状态|判定", text) else 0
        if m == "undetermined_days":
            return 3 if re.search("待定|未定", text) else 0
        return 3
    return None


ERP = DomainPack("erp", (
    CapabilitySemantics(
        "erp.list_depts", (TermAlias("分公司目录", ("各车间", "全厂")),),
        TimeAxisRule("当前目录"), entities=(EntityDimension("分公司/车间", "items[]"),),
        focus=_focus, measures=(MeasureSpec("items[]", "个", "count"),),
        directory_cues=("目录", "清单", "列表", "有哪些", "哪些分公司", "哪些车间",
                        "多少个分公司", "多少个车间", "几家分公司"),
    ),
    CapabilitySemantics(
        "erp.get_period", (TermAlias("生产期间", ("有效月", "出工天数")),),
        TimeAxisRule("工作日历", ("as_of_date",), ("data.current_date", "data.effective_month")),
        coverage=CoverageRule(collective_cues=_ALL),
        filters=("dept",), entities=(_DEPT,),
        focus=_focus, measures=(MeasureSpec("data.month_planned_workdays", "天"),
                  MeasureSpec("data.month_worked_days", "天")),
    ),
    CapabilitySemantics(
        "erp.get_task_progress", (TermAlias("任务进度", ("月周任务", "人均产值")),),
        TimeAxisRule("月周任务", _MONTH, ("data.effective_month", "data.latest_work_date"),
                     month_snapshot=True, week_fields=("data.weekly_",)),
        coverage=CoverageRule(collective_cues=_ALL),
        filters=("dept",), entities=(_DEPT,),
        focus=_focus, measures=(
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
        focus=_focus, measures=(MeasureSpec("primary.output_amount", "元", cues=("产值", "产量"),
                              target_terms=("车间", "分公司")),
                  MeasureSpec("compare.output_amount", "元",
                              observed_interval=("compare.date_from", "compare.date_to")),
                  MeasureSpec("diff_amount", "元"),
                  MeasureSpec("change_rate", "%", "ratio", scale=100)),
    ),
    CapabilitySemantics(
        "erp.list_daily_progress", (TermAlias("逐日达标", ("达标", "未达标", "零入库")),),
        TimeAxisRule("生产日", _RANGE, ("items[].work_date", "scope.business_date")),
        filters=("dept", "planned_only", "target_tier", "only_unmet"),
        entities=(_DEPT,), coverage=_PAGE, fields=("items[].status",),
        focus=_focus, measures=(MeasureSpec("items[].actual_output", "元", "sum",
                              date_field="items[].work_date", cues=("产值", "产量"),
                              target_terms=("车间", "分公司")),
                  MeasureSpec("items[].strive_rate", "%", "ratio", scale=100,
                              state_field="items[].status",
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
        focus=_focus, measures=(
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
        focus=_focus, measures=(MeasureSpec("line_total_amount", "元"), *_products("items[].")),
        notes="同一分公司、日期区间和入库口径下，每条产线总额只计一次，不与产品额相加。",
        list_fields=("line_name", "product_short", "customer_short"),
    ),
    CapabilitySemantics(
        "erp.search_stage_targets", (TermAlias("挂牌", ("整改对策",)),),
        TimeAxisRule("挂牌创建日期", (*_RANGE, "measure_days"), ("items[].created_at",)),
        filters=("dept", "keyword", "target_id"), entities=(_DEPT,), coverage=_PAGE,
        focus=_focus, measures=(MeasureSpec("items[].id", "项", "count"),),
    ),
    CapabilitySemantics(
        "erp.get_duty", (TermAlias("分公司值班", ("分管劳务",)),),
        TimeAxisRule("值班日期", ("date",),
                     ("duty_leader.source_date", "labor_deputy.source_date")),
        filters=("dept", "mode"), entities=(_DEPT,),
        coverage=CoverageRule(collective_cues=_ALL),
        focus=_focus,
        measures=(MeasureSpec("duty_leader.name", "值班领导", text=True, cues=("值班", "主班")),
                  MeasureSpec("labor_deputy.name", "分管劳务", text=True, cues=("分管", "劳务"))),
    ),
    CapabilitySemantics(
        "erp.get_staff_counts", (TermAlias("员工分布", ("在册员工", "开工人数")),),
        TimeAxisRule("最新快照", observed=("snapshot_date",)),
        coverage=CoverageRule(collective_cues=_ALL),
        filters=("dept",), entities=(_DEPT,),
        focus=_focus, measures=tuple(MeasureSpec(field, "人") for field in (
            "registered", "working", "hospitalized", "outside", "on_duty", "auxiliary", "new_staff",
        )),
    ),
), display_name="ERP",
    entity_filters=(("dept", "分公司|车间"), ("line_name", r"产线|[一二三四五六七八九十\d]线")),
    entity_terms=("分公司", "车间", "产线"), entity_prefix="ERP", collective_pattern="全厂",
    entity_pattern=(
        r"第?[一二三四五六七八九十百零〇两\d]+(?:分公司|车间|产线)"
        r"|[\u4e00-\u9fffA-Za-z0-9]{1,20}?(?:分公司|车间|产线|[一二三四五六七八九十]线)"
        r"(?=报|在|本月|上月|今天|昨天|[”’\"？：]|的|有|多少|产值|进度|最近|哪条产线"
        r"|[\d一二三四五六七八九十]+号?产线|[，。、与和及\s]|$)"
    ),
    domain_pattern="erp|分公司|车间|产线|产值",
    default_filter=("dept", "当前分公司|默认分公司",
                    r"全厂|跨分公司|(?:各|所有|全部|每个|哪[个家]?)(?:车间|分公司)"
                    r"|(?:车间|分公司)(?:间|排名|排行)"),
    nested_entity=(r"(?:分公司|车间)$", r"(?:产线|[一二三四五六七八九十\d]线)$"),
    priority=("erp.list_line_progress", "erp.get_output_total", "erp.get_task_progress",
              "erp.list_daily_progress", "erp.list_line_products", "erp.list_depts"),
    compare_months=True,
    non_time_phrases=("当前分公司", "当前车间", "当前产线", "实时产值"),
    generic_pattern=r"(?:ERP)?(?:当前|默认)分公司|(?:人均|实时|月)?产值|达标天数|达标"
                    r"|完成率|任务进度|产线进度|产品构成",
    labels=(
        ("month_planned_workdays", "计划工作日"),
        ("month_worked_days", "已工作天数"),
        ("realtime_month_output", "本月实时产值"),
        ("weekly_actual", "本周产值"),
        ("month_progress_rate", "月任务进度"),
        ("weekly_progress_rate", "周任务进度"),
        ("output_amount", "产值"),
        ("compare.output_amount", "对照期产值"),
        ("diff_amount", "产值差额"),
        ("change_rate", "变化率"),
        ("actual_output", "实际产值"),
        ("strive_rate", "力争档完成率"),
        ("status", "达标天数"),
        ("undetermined_days", "待定天数"),
        ("mtd_output", "月累计产值"),
        ("avg_headcount", "平均人数"),
        ("est_month_per_capita", "预估月人均产值"),
        ("line_total_amount", "产线总额"),
        ("share_ratio", "产值占比"),
        ("working", "开工"),
        ("hospitalized", "住院"),
        ("outside", "外出"),
        ("on_duty", "在岗"),
        ("auxiliary", "辅助"),
        ("new_staff", "新增员工"),
    ),
)
