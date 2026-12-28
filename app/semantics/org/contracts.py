"""Only the server-side resolution carries people and original selectors."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

OrgResolutionStatus = Literal[
    "ready", "ambiguous", "empty", "over_limit_requires_narrowing", "unavailable", "denied",
]
_Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


@dataclass(frozen=True, slots=True)
class OrgKnowledgeRules:
    principal_titles: frozenset[str]
    deputy_titles: frozenset[str]
    principal_anchor_ids: frozenset[str]
    prison_area_department_ids: frozenset[str]


class OrgSelector(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    departments: tuple[_Term, ...] = ()
    include_subdepartments: bool = Field(default=False, strict=True)
    department_category: Literal["any", "prison_area", "office"] = "any"
    role_group: Literal[
        "any", "department_heads", "department_deputies", "department_leadership", "unit_leaders",
    ] = "any"
    job_titles: tuple[_Term, ...] = ()
    person_names: tuple[_Term, ...] = Field(default=(), repr=False)


class OrgAudienceQuery(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    include: tuple[OrgSelector, ...] = Field(min_length=1)
    exclude: tuple[OrgSelector, ...] = ()
    label: str | None = Field(default=None, repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class ResolvedOrgPerson:
    user_id: str
    name: str
    department: str
    job_title: str | None
    matched_by: str
    is_unit_leader: bool = False


@dataclass(frozen=True, slots=True)
class OrgDepartmentCount:
    department: str
    count: int


@dataclass(frozen=True, slots=True)
class OrgAmbiguousFacet:
    department: str
    job_title: str | None


@dataclass(frozen=True, slots=True)
class OrgAudienceResolution:
    status: OrgResolutionStatus
    snapshot_version: int | None = None
    directory_synced_at: datetime | None = None
    directory_stale: bool = False
    queries: tuple[OrgAudienceQuery, ...] = field(default=(), repr=False)
    people: tuple[ResolvedOrgPerson, ...] = field(default=(), repr=False)
    remaining_explicit_recipients: tuple[str, ...] = field(default=(), repr=False)
    total_matched: int = 0
    excluded_self: bool = False
    unresolved_count: int = 0
    deputy_excluded_count: int = 0
    empty_head_departments: tuple[str, ...] = ()
    ambiguous_departments: tuple[str, ...] = ()
    ambiguous_facets: tuple[OrgAmbiguousFacet, ...] = ()
    department_breakdown: tuple[OrgDepartmentCount, ...] = ()
    role_breakdown: tuple[tuple[str, int], ...] = ()
    notes: tuple[str, ...] = ()
    summary: str = ""
    original_scope: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class OrgCatalogProjection:
    status: OrgResolutionStatus
    departments: tuple[OrgDepartmentCount, ...] = ()
    job_titles: tuple[tuple[str, int], ...] = ()
    groups: tuple[tuple[str, str], ...] = ()
    snapshot_version: int | None = None
    directory_synced_at: datetime | None = None
    directory_stale: bool = False
