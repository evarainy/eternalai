"""Medical examination activity totals and separately requested detail."""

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

_EVENT = TimeAxisRule("活动累计", observed=("event.start_at", "event.end_at"))
_TOTALS = (
    MeasureSpec("totals.registrations", "人"),
    MeasureSpec("totals.quota", "名额"),
    MeasureSpec("totals.remaining", "名额"),
)
_INSTITUTION = EntityDimension("机构", "institutions[].name")

TIJIAN = DomainPack("tijian", (
    CapabilitySemantics(
        "tijian.list_events", (TermAlias("体检活动"),),
        TimeAxisRule("活动列表", observed=("items[].start_at", "items[].end_at")),
        filters=("status",), fields=("items[].id", "items[].status"),
        entities=(EntityDimension("活动", "items[].title"),),
        measures=(
            MeasureSpec("items[].quota_total", "名额"),
            MeasureSpec("items[].registration_count", "人"),
            MeasureSpec("items[].remaining_total", "名额"),
        ),
    ),
    CapabilitySemantics(
        "tijian.get_event", (TermAlias("体检机构", ("机构名额",)),), _EVENT,
        filters=("event_id",), fields=("event.id", "event.title"),
        entities=(_INSTITUTION,),
        measures=(*_TOTALS, MeasureSpec("institutions[].quota", "名额"),
                  MeasureSpec("institutions[].remaining", "名额")),
    ),
    CapabilitySemantics(
        "tijian.get_stats", (TermAlias("体检", ("报名率", "体检报名", "今日新增")),),
        TimeAxisRule("活动累计", observed=(*_EVENT.observed, "daily[].date"),
                     window_measure="daily[].count"),
        filters=("event_id",),
        fields=("event.id", "event.title", "age_groups[].label", "breakdown[].institution_name",
                "breakdown[].department_name", "breakdown[].gender"),
        entities=(EntityDimension("部门", "departments[].name"), _INSTITUTION,
                  EntityDimension("年龄组", "age_groups[].label"),
                  EntityDimension("部门", "breakdown[].department_name"),
                  EntityDimension("机构", "breakdown[].institution_name"),
                  EntityDimension("性别", "breakdown[].gender")),
        measures=(
            *_TOTALS, MeasureSpec("totals.today", "人"),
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
), display_name="体检")
