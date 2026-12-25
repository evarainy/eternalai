"""Owner-scoped snapshot metrics and card-only personal reads."""

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, get_args

from app.ports.desk import ZhywMetricKey
from app.semantics.clock_time import TurnClock
from app.semantics.contracts import (
    CapabilitySemantics,
    CoverageRule,
    DomainPack,
    MeasureSpec,
    TermAlias,
    TimeAxisRule,
    card_only,
)

if TYPE_CHECKING:
    from app.semantics.planner import QuestionNode


def _gap(node: "QuestionNode", clock: TurnClock) -> str | None:
    if node.target_entities and stock_keys(node.intent) and not re.search("名单|明细", node.intent):
        return "综合业务仅提供本人范围当前快照，无法核实指定单位。"
    if not node.time_scope.requested:
        return None
    if node.time_scope.compiled != (clock.today.isoformat(),) and not (
        "待释" in node.intent and node.time_scope.requested in {"本月", "这个月", "这月"}
    ):
        return "综合业务仅提供当前快照，不支持历史日期查询。"
    return None


def _locks(node: "QuestionNode") -> dict[str, object]:
    if "待释" in node.intent:
        if node.time_scope.requested in {"本月", "这个月", "这月"}:
            return {"metric_key": "sf_bywsf"}
        if node.time_scope.requested in {"今日", "今天", "当日"}:
            return {"metric_key": "sf_0"}
    return {}


_NOW = TimeAxisRule("当前快照")
_METRIC = "metric_key"
SUMMARY = CapabilitySemantics(
    "zhyw.get_summary", (TermAlias("综合业务汇总", ("押犯态势", "释放预警", "待释")),), _NOW,
    filters=(_METRIC,),
    measures=tuple(MeasureSpec(f"counts.{key}", "人") for key in get_args(ZhywMetricKey)),
    fields=("metric_labels",), reference_domain="zhzx", argument_locks=_locks,
)
ZHYW = DomainPack("zhyw", (
    SUMMARY,
    CapabilitySemantics(
        "zhyw.list_todos", (TermAlias("综合业务待办"),), _NOW, coverage=CoverageRule(paged=True),
        measures=(MeasureSpec("items[]", "项", "count"),),
        fields=("items[].proc_inst_name", "items[].create_time"),
        list_fields=("proc_inst_name",),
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
        detail_topic="待释", argument_locks=_locks,
    ),
), display_name="综合业务",
    domain_pattern=(
        r"综合业务|待释|释放预警|罪犯快查"
        r"|(?<!全监)(?<!各监区)(?<!各单位)(?:罪犯|(?<!罪)犯人|服刑人员|押犯|囚犯|在押人员)"
        r"(?!的?情况|[^，,；;。！？!?]*(?:人数|多少|几[人名]|总[量数]|统计|汇总|分布|占比|比例"
        r"|差[额距值]|相差|排名|排行|排序|最[高低多少]|较[少多高低]|对比|比较|趋势|走势|变化"
        r"|波动|增[加长]|降|减少|分析|名单|列表|明细|监区|单位))"
        r"(?=[\w：:])"
    ),
    scope_gap=_gap,
    generic_pattern=r"(?:待释|在押|在册|寄押|已释)?(?:人员|罪犯|犯人)",
)


def stock_keys(intent: str) -> tuple[str, ...]:
    return tuple(key for label, key in (("在册", "zc"), ("在押", "zy")) if label in intent)


def summary_keys(
    node: "QuestionNode", labels: Mapping[str, str],
) -> tuple[tuple[str, ...], bool]:
    text = node.intent
    keys = dict.fromkeys(stock_keys(text))
    keys.update(dict.fromkeys(k for k, v in labels.items() if v in text))
    if "待释" in text or "释放" in text:
        locked = _locks(node).get("metric_key")
        if locked:
            keys[str(locked)] = None
        else:
            keys.update(dict.fromkeys("sf_" + n for n in re.findall(r"(180|90|60|30|7)天", text)))
    share = bool(re.search("占比|比例|占在册", text) and re.search("重点罪|三类罪犯", text))
    if share and "重点罪" in text:
        keys.update(dict.fromkeys(("sfsd", "slzf", "se", "shei", "sfsq", "xjf", "gj")))
    return tuple(keys), share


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
