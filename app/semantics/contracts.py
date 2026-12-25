"""Pack paths are relative to SourceReadView.data unless prefixed with scope.

[] denotes each member of an array. No contract grants access to a source.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from app.semantics.clock_time import TimeScope, TurnClock
    from app.semantics.kernel import AtomicFact
    from app.semantics.planner import QuestionNode

FactQuality = Literal["ok", "true_zero", "valid_empty", "unknown_value"]


@dataclass(frozen=True, slots=True)
class ExposurePolicy:
    """Use limits after authorization. Cues alone do not prove affirmative intent."""

    explicit_only: bool = False
    request_cues: tuple[str, ...] = ()
    request_topics: tuple[str, ...] = ()
    lookup_fields: tuple[str, ...] = ()
    allow_card: bool = True
    allow_model: bool = True
    allow_facts: bool = True
    allow_history: bool = True
    allow_skill: bool = True
    allow_workbook_export: bool = True


def card_only(
    *, cues: tuple[str, ...] = (), topics: tuple[str, ...] = (),
    lookup_fields: tuple[str, ...] = (),
) -> ExposurePolicy:
    return ExposurePolicy(
        explicit_only=bool(cues), request_cues=cues, request_topics=topics,
        lookup_fields=lookup_fields,
        allow_model=False, allow_facts=False, allow_history=False, allow_skill=False,
        allow_workbook_export=False,
    )


_NO_DETAIL = re.compile(
    r"(?:不(?:要|用|必|需|看|查|列|给|含|展示|显示|提供|返回|输出)|无需|别(?!忘|漏)|禁止|排除|勿)"
    r"[^，,。；;！？?!]{0,16}(?:名单|明细|清单|个人信息|姓名|记录|下钻|哪些人|是谁)"
    r"|(?:名单|明细|清单|记录)(?:就)?(?:不要|不用|不必|无需|别(?!忘|漏)|不看|不查)"
    r"|(?<!不)(?<!不要)(?:只|仅)(?:要|需|查|看|给|返回|展示|显示|统计|提供|输出)?(?:看|给我)?"
    r"[^，,。；;！？?!]{0,8}(?:汇总|统计|总数|人数|人次|数量|合计)"
    r"|(?:能否|能不能|是否支持|怎么|如何).{0,10}下钻"
)
DETAIL_CLAUSES = re.compile(r"[，,。；;！？?!、]|同时|另外|以及|顺便|和|并且")


def excludes_detail(message: str) -> bool:
    return bool(_NO_DETAIL.search("".join(message.split())))


def _named_lookup(message: str, policy: ExposurePolicy, arguments: Mapping[str, object]) -> bool:
    values: list[object] = []
    for field in policy.lookup_fields:
        if field not in arguments:
            continue
        value = arguments[field]
        if field == "names":
            if not isinstance(value, list) or not value:
                return False
            values.extend(value)
        else:
            values.append(value)
    return bool(values) and all(
        isinstance(v, str) and bool(v.strip()) and v in message for v in values
    )


def is_explicit_detail_authorized(
    user_message: str, policy: ExposurePolicy, *, has_card_action: bool = False,
    arguments: Mapping[str, object] | None = None,
) -> bool:
    """A generic list cue for another source is not consent to this one."""
    if not policy.explicit_only:
        return True
    # Packs are built from these contracts. Resolve their topics only at query time.
    from app.semantics.packs import DEFAULT_PACKS

    requested = _named_lookup(user_message, policy, arguments or {})
    for clause in DETAIL_CLAUSES.split("".join(user_message.split())):
        topic = any(t in clause for t in policy.request_topics)
        if not topic and any(
            t in clause for pack in DEFAULT_PACKS for spec in pack.capabilities
            for t in spec.exposure.request_topics
        ):
            continue
        # An unqualified refusal such as “不要个人名单” also covers the preceding request.
        if _NO_DETAIL.search(clause):
            return False
        if topic or has_card_action or not policy.request_topics:
            requested |= any(cue in clause for cue in policy.request_cues)
    return requested


@dataclass(frozen=True, slots=True)
class TermAlias:
    term: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EntityDimension:
    name: str
    field: str
    aliases: tuple[TermAlias, ...] = ()
    discovery_source: str | None = None


@dataclass(frozen=True, slots=True)
class MeasureSpec:
    field: str
    unit: str
    aggregation: Literal["value", "sum", "unique_parent_sum", "ratio", "count"] = "value"
    # Deduplicate within the same authorized scope and time window, never by amount.
    parent_key: str | None = None
    positive_denominator: str | None = None
    scale: int = 1
    date_field: str | None = None
    axis: str | None = None
    share_total: str | None = None
    count_if: tuple[str, ...] = ()
    cues: tuple[str, ...] = ()
    target_terms: tuple[str, ...] = ()
    exclude_states: tuple[str, ...] = ()
    text: bool = False
    group_by: str | None = None
    label: str = ""
    source: str | None = None
    negative_balance: bool = False
    state_field: str | None = None
    observed_interval: tuple[str, str] | None = None


@dataclass(frozen=True, slots=True)
class TimeAxisRule:
    axis: str
    parameters: tuple[str, ...] = ()
    observed: tuple[str, ...] = ()
    date_field: str | None = None
    interval: tuple[str, str] | None = None
    # A bounded user window cannot be inferred from an all-time snapshot.
    window_measure: str | None = None
    month_snapshot: bool = False
    fiscal_year: str | None = None
    month_field: str | None = None
    event_year: bool = False
    week_fields: tuple[str, ...] = ()
    today_measure: str | None = None


@dataclass(frozen=True, slots=True)
class CoverageRule:
    paged: bool = False
    # Only this aggregate can bypass page completeness. Individual rows cannot.
    full_aggregate: str | None = None
    excluded_filters: tuple[str, ...] = ()
    max_days: int | None = None
    collective_cues: tuple[str, ...] = ()
    aggregate_entity: str | None = None
    narrowing_filters: tuple[str, ...] = ()
    paged_root: str = ""
    row_key: str | None = None


@dataclass(frozen=True, slots=True)
class CapabilitySemantics:
    capability_id: str
    terms: tuple[TermAlias, ...]
    time: TimeAxisRule
    filters: tuple[str, ...] = ()
    entities: tuple[EntityDimension, ...] = ()
    measures: tuple[MeasureSpec, ...] = ()
    fields: tuple[str, ...] = ()
    coverage: CoverageRule = CoverageRule()
    exposure: ExposurePolicy = ExposurePolicy()
    notes: str = ""
    directory_cues: tuple[str, ...] = ()
    shared: bool = False
    implicit_shared: bool = False
    reference_domain: str = ""
    detail_topic: str = ""
    conflicts: tuple[tuple[str, tuple[str, ...]], ...] = ()
    argument_locks: Callable[["QuestionNode"], dict[str, object]] | None = None
    unfiltered_interval: str = ""
    summary_when: Callable[["QuestionNode"], bool] | None = None
    list_fields: tuple[str, ...] = ()
    subject: str = ""
    paired_measures: tuple[tuple[str, str], ...] = ()
    focus: Callable[["QuestionNode", "AtomicFact"], int | None] | None = None

    @property
    def parameters(self) -> tuple[str, ...]:
        paging = ("page", "page_size") if self.coverage.paged else ()
        return self.time.parameters + self.filters + paging

    def source_path(self, field: str) -> str:
        return next((m.source for m in self.measures if m.field == field and m.source), field)

    @property
    def output_fields(self) -> tuple[str, ...]:
        paths = [*self.fields, *self.time.observed, *(item.field for item in self.entities)]
        if self.time.date_field:
            paths.append(self.time.date_field)
        if self.time.interval:
            paths.extend(self.time.interval)
        if self.time.window_measure:
            paths.append(self.time.window_measure)
        for path in (self.time.fiscal_year, self.time.month_field, self.coverage.row_key):
            if path:
                paths.append(path)
        for measure in self.measures:
            paths.append(measure.field)
            if measure.state_field:
                paths.append(measure.state_field)
            if measure.observed_interval:
                paths.extend(measure.observed_interval)
            if measure.group_by:
                paths.append(measure.group_by)
            if measure.date_field:
                paths.append(measure.date_field)
            if measure.share_total:
                paths.append(measure.share_total)
            if measure.parent_key:
                paths.append(measure.parent_key)
            if measure.positive_denominator:
                paths.append(measure.positive_denominator)
        if self.coverage.full_aggregate:
            paths.append(self.coverage.full_aggregate)
        return tuple(dict.fromkeys(self.source_path(path) for path in paths))


@dataclass(frozen=True, slots=True)
class DomainPack:
    domain: str
    capabilities: tuple[CapabilitySemantics, ...]
    # Non-local reads can be promoted without changing their model contract.
    discovery_terms: tuple[tuple[str, TermAlias], ...] = ()
    display_name: str = ""
    domain_pattern: str = ""
    entity_pattern: str = ""
    entity_terms: tuple[str, ...] = ()
    entity_prefix: str = ""
    collective_pattern: str = ""
    non_time_phrases: tuple[str, ...] = ()
    entity_filters: tuple[tuple[str, str], ...] = ()
    generic_pattern: str = ""
    prompt: str = ""
    priority: tuple[str, ...] = ()
    named_priority: tuple[str, ...] = ()
    scope_gap: Callable[["QuestionNode", "TurnClock"], str | None] | None = None
    default_scope: Callable[[object, "TurnClock"], "TimeScope"] | None = None
    qualify: Callable[[str, str], str] | None = None
    default_filter: tuple[str, str, str] | None = None
    nested_entity: tuple[str, str] | None = None
    snapshot_terms: tuple[str, ...] = ()
    snapshot_override: str = ""
    followup: tuple[str, str, str] | None = None
    compare_months: bool = False
    event_terms: str = ""
    labels: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class EvidenceLink:
    """One question's projection. Other questions may share the physical calls."""

    question_id: str
    accepted_call_ids: tuple[str, ...]
    execution_ids: tuple[str, ...]
    branch_ids: tuple[str, ...]
    verified_fields: tuple[str, ...]
    fact_ids: tuple[str, ...]
    coverage: str | None = None
    unanswered_reason: str | None = None
