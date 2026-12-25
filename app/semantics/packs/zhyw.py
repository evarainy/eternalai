"""Owner-scoped snapshot metrics and card-only personal reads."""

from typing import Any, get_args

from app.ports.desk import ZhywMetricKey
from app.semantics.contracts import (
    CapabilitySemantics,
    CoverageRule,
    DomainPack,
    MeasureSpec,
    TermAlias,
    TimeAxisRule,
    card_only,
)

_NOW = TimeAxisRule("当前快照")
_METRIC = "metric_key"
SUMMARY = CapabilitySemantics(
    "zhyw.get_summary", (TermAlias("综合业务汇总", ("押犯态势", "释放预警", "待释")),), _NOW,
    filters=(_METRIC,),
    measures=tuple(MeasureSpec(f"counts.{key}", "人") for key in get_args(ZhywMetricKey)),
    fields=("metric_labels",),
)
ZHYW = DomainPack("zhyw", (
    SUMMARY,
    CapabilitySemantics(
        "zhyw.list_todos", (TermAlias("综合业务待办"),), _NOW, coverage=CoverageRule(paged=True),
        measures=(MeasureSpec("items[]", "项", "count"),),
        fields=("items[].proc_inst_name", "items[].create_time"),
    ),
    CapabilitySemantics(
        "zhyw.search_inmates", (TermAlias("罪犯快查"),), _NOW,
        filters=("query", "page"), fields=("items[].jq_name",), exposure=card_only(),
    ),
    CapabilitySemantics(
        "zhyw.drilldown", (TermAlias("指标名单"),), _NOW, filters=(_METRIC,),
        coverage=CoverageRule(paged=True), fields=("items[].jq_name",),
        exposure=card_only(
            cues=("名单", "明细", "人员清单", "具体是谁", "哪些人", "都有谁",
                  "列出罪犯", "列出犯人"),
            topics=("综合业务", "罪犯", "犯人", "押犯", "在押", "在册", "寄押", "收押", "待释",
                    "已释", "释放", "重点罪", "涉毒", "涉枪", "涉黑", "涉恶", "死缓", "无期"),
        ),
    ),
), display_name="综合业务")


def project_summary(
    arguments: dict[str, Any], keys: tuple[str, ...], *, share: bool,
) -> tuple[str, ...]:
    """One metric goes to the gateway. Multiple keys slice the same snapshot locally."""
    if share and "zc" not in keys:
        keys += ("zc",)
    if len(keys) == 1:
        arguments[_METRIC] = keys[0]
    elif keys:
        arguments.pop(_METRIC, None)
    return keys
