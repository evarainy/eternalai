"""Pack paths are relative to SourceReadView.data unless prefixed with scope.

[] denotes each member of an array. No contract grants access to a source.
"""

import re
from dataclasses import dataclass
from typing import Literal

FactQuality = Literal["ok", "true_zero", "valid_empty", "unknown_value"]


@dataclass(frozen=True, slots=True)
class ExposurePolicy:
    """Use limits after authorization. Cues alone do not prove affirmative intent."""

    explicit_only: bool = False
    request_cues: tuple[str, ...] = ()
    request_topics: tuple[str, ...] = ()
    allow_card: bool = True
    allow_model: bool = True
    allow_facts: bool = True
    allow_history: bool = True
    allow_skill: bool = True
    allow_workbook_export: bool = True


def card_only(*, cues: tuple[str, ...] = (), topics: tuple[str, ...] = ()) -> ExposurePolicy:
    return ExposurePolicy(
        explicit_only=bool(cues), request_cues=cues, request_topics=topics,
        allow_model=False, allow_facts=False, allow_history=False, allow_skill=False,
        allow_workbook_export=False,
    )


_NO_DETAIL = re.compile(
    r"(?:不(?:要|用|必|需|看|查|列|给|含|展示|显示|提供|返回|输出)|无需|别|禁止|排除|勿)"
    r"[^，,。；;！？?!]{0,16}(?:名单|明细|清单|个人信息|姓名|记录|下钻|哪些人|是谁)"
    r"|(?:名单|明细|清单|记录)(?:就)?(?:不要|不用|不必|无需|别|不看|不查)"
    r"|(?:只|仅)(?:要|需|查|看|给|返回|展示|显示|统计|提供|输出)?(?:看|给我)?"
    r"[^，,。；;！？?!]{0,8}(?:汇总|统计|总数|人数|人次|数量|合计)"
    r"|(?:能否|能不能|是否支持|怎么|如何).{0,10}(?:下钻|名单|明细)"
)


def is_explicit_detail_authorized(
    user_message: str, policy: ExposurePolicy, *, has_card_action: bool = False,
) -> bool:
    """A generic list cue for another source is not consent to this one."""
    if not policy.explicit_only:
        return True
    text = "".join(user_message.split())
    if _NO_DETAIL.search(text):
        return False
    if has_card_action:
        return True
    return any(
        any(cue in clause for cue in policy.request_cues)
        and (not policy.request_topics or any(t in clause for t in policy.request_topics))
        for clause in re.split(r"[，,。；;！？?!、]|同时|另外|以及|顺便|和|并且", text)
    )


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


@dataclass(frozen=True, slots=True)
class TimeAxisRule:
    axis: str
    parameters: tuple[str, ...] = ()
    observed: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CoverageRule:
    paged: bool = False
    # Only this aggregate can bypass page completeness. Individual rows cannot.
    full_aggregate: str | None = None
    excluded_filters: tuple[str, ...] = ()
    max_days: int | None = None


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

    @property
    def parameters(self) -> tuple[str, ...]:
        paging = ("page", "page_size") if self.coverage.paged else ()
        return self.time.parameters + self.filters + paging

    @property
    def output_fields(self) -> tuple[str, ...]:
        paths = [*self.fields, *self.time.observed, *(item.field for item in self.entities)]
        for measure in self.measures:
            paths.append(measure.field)
            if measure.parent_key:
                paths.append(measure.parent_key)
            if measure.positive_denominator:
                paths.append(measure.positive_denominator)
        if self.coverage.full_aggregate:
            paths.append(self.coverage.full_aggregate)
        return tuple(dict.fromkeys(paths))


@dataclass(frozen=True, slots=True)
class DomainPack:
    domain: str
    capabilities: tuple[CapabilitySemantics, ...]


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
