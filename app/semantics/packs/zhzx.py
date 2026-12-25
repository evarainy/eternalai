"""Command-center snapshots and paged operational records."""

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
)

if TYPE_CHECKING:
    from app.semantics.kernel import AtomicFact
    from app.semantics.planner import QuestionNode


def _scope(card: object, clock: TurnClock) -> TimeScope:
    return TimeScope("", (getattr(card, "date", None) or clock.today.isoformat(),))


def _qualify(intent: str, message: str) -> str:
    if (re.search("监区|单位", intent) and re.search("人数|排名|较少|较低", intent)
            and not re.search("在册|在押|警力|民警|值班", intent)):
        metrics: set[str] = set(re.findall("在册|在押", message))
        if len(metrics) == 1:
            return intent + " " + metrics.pop()
    return intent


_PAGE = CoverageRule(paged=True)
_RANGE = ("date_from", "date_to")
_DATE = TimeAxisRule("记录日期", _RANGE, ("items[].date",))
_UNITS = (TermAlias("严管", ("严管监区",)), TermAlias("收教中心"))
_UNIT = EntityDimension("单位", "items[].unit", _UNITS)
_CUSTODY = (TermAlias("在押", ("实际在押",)), TermAlias("在册"))

_DUTY = re.compile("指挥长|值班|主班|备勤|警力|民警")


def _summary(node: "QuestionNode") -> bool:
    return bool(_DUTY.search(node.intent)) and (
        "指挥长" in node.intent or not node.target_entities
        and not re.search("各单位|各监区", node.intent)
    )


def _focus(n: "QuestionNode", a: "AtomicFact") -> int | None:
    m, text = a.measure, n.intent
    if _DUTY.search(text):
        if m.startswith("units[].") and (n.target_entities or re.search("各单位|各监区", text)):
            if m.endswith("duty_leader"):
                return 3 if re.search("领导|班长|主班", text) else 0
            if m.endswith("duty_police"):
                return 3 if re.search("值班警力|值班民警", text) else 0
            if m.endswith("reserve_police"):
                return 3 if "备勤" in text else 0
        if not re.search("在押|在册", text) or a.text:
            return 0
    if m.startswith("prev_"):
        return 0
    if "in_custody" in m or "registered" in m:
        if m.startswith("units[].") and re.search(
            r"在押(?:人数|数)?(?:的)?(?:前|后|排|最|倒数)|(?:前|后|最低|最高).{0,10}实际在押", text,
        ):
            return 4 if m.endswith("in_custody") else 0
        if ("在册" if "registered" in m else "在押") in text:
            return 3 if m.endswith("_total") and not re.search("各|每|最|排名|较少", text) else 2
        if re.search("在册|在押", text):
            return 0
    return None


ZHZX = DomainPack("zhzx", (
    CapabilitySemantics(
        "zhzx.get_situation", (*_CUSTODY, TermAlias("监管态势", ("指挥长", "值班警力"))),
        TimeAxisRule("单日快照", ("date",), ("date",), date_field="date"),
        entities=(EntityDimension("单位", "units[].unit", _UNITS),),
        fields=("commander", "duty_leader", "unit_leader_names", "duty_police",
                "reserve_police", "data_level"),
        focus=_focus, measures=tuple(MeasureSpec(field, "人") for field in (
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
        implicit_shared=True, summary_when=_summary,
        subject="全监",
        paired_measures=(("units[].registered", "units[].in_custody"),
                         ("registered_total", "in_custody_total")),
    ),
    CapabilitySemantics(
        "zhzx.list_daily_reports",
        (TermAlias("数据日报", ("在押趋势", "在册趋势", "日报")), *_CUSTODY),
        TimeAxisRule("逐日快照", ("date", *_RANGE), ("daily_totals[].date", "items[].date")),
        shared=True, subject="全监", unfiltered_interval="时段|早班|晚班|层级|班次",
        paired_measures=(("daily_totals[].registered", "daily_totals[].in_custody"),),
        filters=("unit", "period", "row_level"), entities=(_UNIT,),
        coverage=CoverageRule(paged=True, full_aggregate="daily_totals", aggregate_entity="unit",
                              excluded_filters=("date", "period", "row_level"), max_days=31),
        fields=("items[].row_level", "items[].registered", "items[].actual_custody", "message"),
        focus=_focus,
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
        focus=_focus, measures=(MeasureSpec("items[]", "条", "count"),),
        list_fields=("unit", "problem"),
    ),
    CapabilitySemantics(
        "zhzx.list_hazards", (TermAlias("隐患", ("销号",)),),
        TimeAxisRule("年度", ("year",), ("items[].year",)),
        filters=("responsible_unit", "is_closed"), coverage=_PAGE,
        entities=(EntityDimension("责任单位", "items[].responsible_unit", _UNITS),),
        fields=("items[].is_closed", "items[].problem", "items[].deadline"),
        focus=_focus, measures=(MeasureSpec("items[]", "条", "count"),),
        list_fields=("responsible_unit", "problem", "deadline"),
    ),
    CapabilitySemantics(
        "zhzx.list_reports", (TermAlias("协调处置", ("协调报表",)),), _DATE,
        filters=("status",), coverage=_PAGE, fields=("items[].report_type", "items[].status"),
        focus=_focus, measures=(MeasureSpec("items[]", "条", "count"),),
        list_fields=("report_type", "status"),
    ),
), display_name="指挥中心",
    entity_filters=(("unit", "监区|中心|严管|科|处"),
                    ("responsible_unit", "科|处|部|室|监区|队|院|中心")),
    entity_terms=("监区", "单位"), entity_prefix="全监", collective_pattern="全监",
    entity_pattern=(
        r"收教中心|严管(?:监区)?|第?[一二三四五六七八九十百零〇两\d]+监区"
        r"|[\u4e00-\u9fffA-Za-z0-9]{1,20}?监区"
        r"(?=报|在|本月|上月|今天|昨天|[”’\"？：]|的|有|多少|体检|报名|最近|[，。、与和及\s]|$)"
    ),
    domain_pattern="指挥中心|监管态势|监区|收教中心|严管|日报|指挥长|值班长|全监",
    snapshot_terms=("在册", "在押", "监区"), snapshot_override="zhyw",
    followup=(r"[这那该某]个?监区", "指挥长|值班|警力", "请提供要查询的监区名称。"),
    default_scope=_scope, qualify=_qualify,
    non_time_phrases=("当前单位",),
    generic_pattern=r"指挥长|值班长|(?:实际)?(?:在押|在册|待释|寄押)(?:人数|数|总数)?",
    prompt="在押、在册、日报归 zhzx，明确指定综合业务或待释归 zhyw。",
    labels=(
        ("registered_total", "在册"),
        ("in_custody_total", "实际在押"),
        ("prev_registered_total", "前日在册"),
        ("prev_in_custody_total", "前日实际在押"),
        ("registered", "在册"),
        ("in_custody", "实际在押"),
    ),
)
