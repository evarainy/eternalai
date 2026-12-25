"""Medical examination activity totals and separately requested detail."""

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
    card_only,
)

if TYPE_CHECKING:
    from app.semantics.kernel import AtomicFact
    from app.semantics.planner import QuestionNode


def _qualify(intent: str, message: str) -> str:
    from app.semantics.planner import RANK_LIMIT

    if (re.search("科室|部门", intent) and not RANK_LIMIT.search(intent)
            and not re.search("各科室|各部门|全部", intent)):
        limits = [rank for part in re.split("同时|另外|以及|[，,；;。]", message)
                  if re.search("科室|部门", part) and not re.search("医院|机构|年龄", part)
                  for rank in RANK_LIMIT.finditer(part)]
        if len(limits) == 1:
            return intent + " " + limits[0][0] + "名"
    return intent


_EVENT = TimeAxisRule("活动累计", event_year=True, observed=("event.start_at", "event.end_at"))
_TOTALS = (
    MeasureSpec("totals.registrations", "人"),
    MeasureSpec("totals.quota", "名额"),
    MeasureSpec("totals.remaining", "名额"),
)
_INSTITUTION = EntityDimension("机构", "institutions[].name")


def _focus(n: "QuestionNode", a: "AtomicFact") -> int | None:
    m, text = a.measure, n.intent
    if re.search("名额|剩余|还剩|余量", text):
        by_institution = bool(n.target_entities or re.search("机构|医院", text))
        if m.startswith("institutions") != by_institution and not m.startswith("items"):
            return 0
        if m.endswith((".remaining", ".remaining_total")):
            return 3 if re.search("剩|余量", text) else 0
        if m.endswith((".quota", ".quota_total")):
            return 3 if "总名额" in text or "名额" in text.partition("剩")[0] else 0
        if not re.search("报名", text):
            return 0
    if m == "totals.today" and n.time_scope.is_today:
        return 3
    if m == "breakdown[].count":
        return 3 if re.search("交叉|分项|按性别|男女分别", text) else 0
    if m.startswith("departments"):
        return 3 if n.target_entities or re.search(
            r"科|部门|排名|(?:前|后|倒数)\s*[\d一二三四五六七八九十]+\s*名", text,
        ) else 0
    if m.startswith("institutions"):
        return 3 if n.target_entities or re.search("机构|医院", text) else 0
    if m.startswith("age_groups"):
        return 3 if "年龄" in text else 0
    if m.startswith("gender"):
        return 3 if re.search("性别|男|女", text) else 0
    if m == "daily[].count":
        return 3 if n.time_scope.compiled or re.search("逐日|每日|趋势", text) else 0
    if m == "totals.registrations":
        return 2
    if m == "totals.rate_pct" and "率" in text:
        return 3
    return None


TIJIAN = DomainPack("tijian", (
    CapabilitySemantics(
        "tijian.list_events", (TermAlias("体检活动"),),
        TimeAxisRule("活动列表", event_year=True, observed=("items[].start_at", "items[].end_at")),
        filters=("status",), fields=("items[].id", "items[].status"),
        entities=(EntityDimension("活动", "items[].title"),),
        focus=_focus, measures=(
            MeasureSpec("items[].quota_total", "名额"),
            MeasureSpec("items[].registration_count", "人"),
            MeasureSpec("items[].remaining_total", "名额"),
        ),
    ),
    CapabilitySemantics(
        "tijian.get_event", (TermAlias("体检机构", ("机构名额",)),), _EVENT,
        filters=("event_id",), fields=("event.id", "event.title"),
        entities=(_INSTITUTION,),
        focus=_focus, measures=(*_TOTALS, MeasureSpec("institutions[].quota", "名额"),
                  MeasureSpec("institutions[].remaining", "名额")),
    ),
    CapabilitySemantics(
        "tijian.get_stats", (TermAlias("体检", ("报名率", "体检报名", "今日新增")),),
        TimeAxisRule("活动累计", event_year=True, observed=(*_EVENT.observed, "daily[].date"),
                     window_measure="daily[].count", today_measure="totals.today"),
        filters=("event_id",),
        fields=("event.id", "event.title", "age_groups[].label", "breakdown[].institution_name",
                "breakdown[].department_name", "breakdown[].gender"),
        entities=(EntityDimension("部门", "departments[].name"), _INSTITUTION,
                  EntityDimension("年龄组", "age_groups[].label"),
                  EntityDimension("部门", "breakdown[].department_name"),
                  EntityDimension("机构", "breakdown[].institution_name"),
                  EntityDimension("性别", "breakdown[].gender")),
        focus=_focus, measures=(
            *_TOTALS, MeasureSpec("totals.today", "人", axis="今日新增"),
            MeasureSpec("totals.rate_pct", "%", "ratio", positive_denominator="totals.quota"),
            MeasureSpec("departments[].count", "人", "sum", share_total="totals.registrations",
                        cues=("报名人数", "人数", "报名数", "报名"),
                        target_terms=("部门", "科室", "科")),
            MeasureSpec("institutions[].count", "人", "sum"),
            MeasureSpec("daily[].count", "人", "sum", date_field="daily[].date", axis="每日新增"),
            MeasureSpec("gender.male", "人"), MeasureSpec("gender.female", "人"),
            MeasureSpec("age_groups[].count", "人", "sum"),
            MeasureSpec("breakdown[].count", "人", "sum"),
        ),
        notes=(
            "quota <= 0 时 rate_pct 为 None，质量 unknown_value。部门人数是活动累计报名人数，"
            "占比以同活动总报名人数为分母，同人数并列。月内新增只可按完整的每日统计筛选，"
            "不能把活动累计当月度数据，也不能跨维度相加。"
        ),
        shared=True,
    ),
    CapabilitySemantics(
        "tijian.list_registrations", (TermAlias("体检名单", ("报名名单", "报名明细")),),
        _EVENT, filters=("event_id", "institution_id", "institution_name", "department_name",
                         "gender", "keyword"),
        entities=(EntityDimension("部门", "items[].department_name"),
                  EntityDimension("机构", "items[].institution_name")),
        coverage=CoverageRule(paged=True),
        exposure=card_only(
            lookup_fields=("keyword",),
            cues=("名单", "明细", "人员清单", "谁报名", "哪些人", "都有谁", "具体是谁"),
            topics=("体检", "报名"),
        ),
        notes="名单只供明确请求后的卡片展示，否定请求不准入。",
    ),
), display_name="体检",
    entity_filters=(("department_name", "科|处|部|室|监区|队|院"),),
    entity_terms=("科室", "部门", "机构"), entity_prefix="体检", collective_pattern="各科",
    entity_pattern=(
        r"办公室|纪检监察室|特警队|[\u4e00-\u9fffA-Za-z0-9]{1,20}?(?:科室|科|处|部|医院)"
        r"(?=报|在|本月|上月|今天|昨天|[”’\"？：]|的|有|多少|体检|报名|最近|[，。、与和及\s]|$)"
    ),
    domain_pattern="体检",
    qualify=_qualify, event_terms="新增|逐日|每日",
    generic_pattern="总报名人数|职工体检|体检活动|报名率",
    labels=(
        ("registrations", "体检报名"),
        ("registration_count", "报名人数"),
        ("quota", "名额"),
        ("quota_total", "总名额"),
        ("remaining", "剩余名额"),
        ("remaining_total", "剩余名额"),
        ("today", "今日新增报名"),
        ("rate_pct", "报名率"),
        ("male", "男性报名"),
        ("female", "女性报名"),
        ("count", "报名人数"),
    ),
)
