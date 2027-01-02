"""Read semantics and the proof required for coverage, independent of routing."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from app.evidence.envelope import TableRoles


@dataclass(frozen=True, slots=True)
class CoverageSpec:
    strategy: Literal[
        "source_proof", "whole_statistics", "paged_items", "partition_counts", "daily_reports",
    ] = "source_proof"
    primary_table: str | None = None
    preview_tables: tuple[str, ...] = ()
    summary_fields: Mapping[str, frozenset[str]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CapabilityCard:
    summary_facts: str = ""
    param_notes: Mapping[str, str] = field(default_factory=dict)
    siblings: tuple[str, ...] = ()
    scope_family: Literal["zhzx", "erp"] | None = None
    coverage: CoverageSpec = CoverageSpec()
    table_roles: Mapping[str, TableRoles] = field(default_factory=dict)


_DEFAULT = CapabilityCard()
_WHOLE = CoverageSpec("whole_statistics")
_PAGED = CoverageSpec("paged_items", "items")
_RANGE = "区间起止日期须成对填写，单日可用 date。"
_PERIOD = "仅支持 today（今日）和 month（本月），无自定义区间。"


def _erp(facts: str, *, paged: bool = False, roles: TableRoles | None = None) -> CapabilityCard:
    return CapabilityCard(
        facts, {"dept": "省略仅默认一家分公司，多单位比较先查可见分公司目录。"},
        siblings=("erp.list_depts",), scope_family="erp",
        coverage=_PAGED if paged else CoverageSpec(),
        table_roles={"items": roles} if roles else {},
    )


_CARDS = {
    "zhyw.get_summary": CapabilityCard(
        "仅本人授权范围当前快照，不支持历史日期与分监区统计。单指标必传 metric_key。",
        {"metric_key": "单指标必填，只查明确请求的指标。"},
        siblings=("zhzx.get_situation", "zhzx.list_daily_reports"),
    ),
    "zhzx.get_situation": CapabilityCard(
        "全监及各单位单日官方汇总，registered_total 在册、in_custody_total 实际在押，"
        "units 分单位。前日对照不是多日序列。当日汇总可能仍在报送，不代表已报齐。",
        {"date": "单日汇总日期，省略为今天。"},
        siblings=("zhzx.list_daily_reports",), scope_family="zhzx",
        coverage=CoverageSpec(primary_table="units"),
        table_roles={"units": TableRoles(
            frozenset({"registered", "in_custody"}), caliber_fields=("row_level",),
            entity_fields=("unit",),
        )},
    ),
    "zhzx.list_daily_reports": CapabilityCard(
        "items 单日或区间日报明细，按日期、单位、层级及班次区分，备勤取 reserve_police。"
        "daily_totals 是独立逐日汇总，unit_count 只代表已取得单位数，报送完整性未知。",
        {"date_from": _RANGE, "date_to": _RANGE}, scope_family="zhzx",
        coverage=CoverageSpec("daily_reports", "items", summary_fields={
            "daily_totals": frozenset({"registered", "in_custody"}),
        }),
        table_roles={
            "items": TableRoles(
                frozenset({"在册", "实际在押", "registered", "actual_custody", "police_count",
                           "duty_police", "reserve_police"}),
                caliber_fields=("row_level", "period"), entity_fields=("prison", "unit"),
                time_field="date",
            ),
            "daily_totals": TableRoles(
                frozenset({"registered", "in_custody", "unit_count"}), time_field="date",
            ),
        },
    ),
    "erp.list_depts": CapabilityCard("当前可见分公司和车间目录，多单位比较以此为准。"),
    "erp.get_period": _erp("按截至日查分公司有效月、统计周和工作日历。"),
    "erp.get_task_progress": _erp("分公司月周产值、完成率和人均指标，不含逐产线达标明细。"),
    "erp.get_output_total": _erp("分公司或指定产线的区间或有效月产值、同期对比，注意过账口径。"),
    "erp.list_daily_progress": _erp(
        "逐日产值 actual_output，力争目标 daily_strive_target，超争目标 daily_stretch_target。"
        "完整逐日表（含完整7日）不传 only_unmet，按 status 统计，met_* 为已达档，"
        "below_ensure 低于保底，zero_output 零入库计未达标，"
        "in_progress、undetermined、rest_day 分别列为进行中、不可判定、休息日。"
        "仅需未达标清单才用 only_unmet=true 和 target_tier。",
        paged=True, roles=TableRoles(
            frozenset({"planned_weight", "in_count", "avg_headcount", "actual_output",
                       "daily_min_target", "daily_strive_target", "daily_stretch_target",
                       "strive_rate"}), time_field="work_date",
        ),
    ),
    "erp.list_line_progress": _erp(
        "逐产线月目标、来源和达标档，可按 line_name 筛选。est_month_per_capita 月人均预测，"
        "target_strive 力争，target_stretch 超争。",
        paged=True, roles=TableRoles(
            frozenset({"avg_headcount", "mtd_output", "target_ensure", "target_strive",
                       "target_stretch", "est_month_output", "est_month_per_capita"}),
            entity_fields=("line_name",),
        ),
    ),
    "erp.list_line_products": _erp(
        "区间或有效月内逐产线的产品构成和占比。", paged=True,
        roles=TableRoles(frozenset({"output_amount", "line_total_amount", "share_ratio"}),
                         entity_fields=("line_name", "customer_short", "product_short")),
    ),
    "erp.search_stage_targets": _erp("按创建日期区间、编号或关键词查挂牌和整改。", paged=True),
    "erp.get_duty": _erp("按日查值班与分管劳务，注意前一日回退。"),
    "erp.get_staff_counts": _erp("最新一期分公司员工分布。"),
    "menjin.get_stats": CapabilityCard(
        _PERIOD + "通行人次与当前在内人数分别表述。", {"period": _PERIOD}, coverage=_WHOLE,
    ),
    "menjin.list_gates": CapabilityCard(coverage=_WHOLE),
    "tijian.get_stats": CapabilityCard(
        "部门报名表 departments 的 count 与同活动 totals.registrations 配对计算占比。",
        coverage=_WHOLE,
    ),
    "tijian.get_event": CapabilityCard(coverage=_WHOLE),
    "work.list_assigned": CapabilityCard(
        "办理和到期统计仅限当前工作台，oa_recent 仅为近期预览。",
        coverage=CoverageSpec("partition_counts", "handling", ("oa_recent",)),
    ),
}


def card_for(capability_id: str) -> CapabilityCard:
    return _CARDS.get(capability_id, _DEFAULT)


def render_description(
    card: CapabilityCard, base_description: str, visible_ids: Collection[str],
    metric_labels: Mapping[str, str] | None = None,
) -> str:
    siblings = [name for name in card.siblings if name in visible_ids]
    description = base_description.rstrip("。") + "。" + card.summary_facts
    if "metric_key" in card.param_notes and metric_labels:
        description += "；".join(f"{k}={v}" for k, v in metric_labels.items()) + "。"
    if siblings:
        description += "关联查询为" + "、".join(siblings) + "。"
    return description


def render_parameter_descriptions(card: CapabilityCard, properties: dict[str, Any]) -> None:
    for key, note in card.param_notes.items():
        if key in properties:
            properties[key]["description"] = note
