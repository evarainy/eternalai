"""Pack paths are relative to SourceReadView.data unless prefixed with scope.

[] denotes each member of an array. No contract grants access to a source.
"""

from dataclasses import dataclass
from typing import Literal

FactQuality = Literal["ok", "true_zero", "valid_empty", "unknown_value"]


@dataclass(frozen=True, slots=True)
class ExposurePolicy:
    """Use limits after authorization. Cues alone do not prove affirmative intent."""

    explicit_only: bool = False
    request_cues: tuple[str, ...] = ()
    allow_card: bool = True
    allow_model: bool = True
    allow_facts: bool = True
    allow_history: bool = True
    allow_skill: bool = True
    allow_workbook_export: bool = True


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
    aggregation: Literal["value", "sum", "unique_parent_sum", "avg", "ratio", "count"] = "value"
    comparable: bool = True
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
