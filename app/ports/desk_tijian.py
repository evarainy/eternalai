"""Read-only contracts for the staff medical-exam (/api/ai/*) workbench card and Chat reads."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.ports.auth import Principal

DeskTijianStatus = Literal[
    "ok",
    "not_configured",
    "permission_denied",
    "not_found",
    "rate_limited",
    "timeout",
    "upstream_error",
    "protocol_error",
]
TijianEventStatus = Literal["draft", "published", "closed"]
TijianEventPhase = Literal["not_started", "open", "ended"]
TijianGender = Literal["男", "女"]
TijianSource = Literal["self", "admin"]


def mask_phone(phone: str) -> str:
    """Mask mobile phone numbers before projecting into Chat/history views."""

    text = phone.strip()
    if len(text) >= 7:
        return f"{text[:3]}****{text[-4:]}"
    if not text:
        return ""
    return "****"


class TijianEventSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    title: str
    status: TijianEventStatus
    phase: TijianEventPhase | None
    start_at: int
    end_at: int


class TijianEventDetail(TijianEventSummary):
    description: str
    created_at: int
    updated_at: int


class TijianEventItem(TijianEventDetail):
    institution_count: int
    quota_total: int
    registration_count: int
    remaining_total: int


class TijianEventsResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskTijianStatus
    items: list[TijianEventItem] = Field(default_factory=list)
    now: int | None = None
    portal_url: str | None = None
    synced_at: str | None = None
    message: str | None = None


class TijianInstitutionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    name: str
    address: str
    note: str
    quota: int
    sort: int
    count: int
    remaining: int


class TijianEventDetailResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskTijianStatus
    event: TijianEventDetail | None = None
    institutions: list[TijianInstitutionItem] = Field(default_factory=list)
    now: int | None = None
    portal_url: str | None = None
    synced_at: str | None = None
    message: str | None = None


class TijianTotals(BaseModel):
    model_config = ConfigDict(extra="forbid")

    registrations: int
    quota: int
    remaining: int
    today: int


class TijianStatsInstitutionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    name: str
    quota: int
    count: int
    remaining: int


class TijianDepartmentCount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    count: int


class TijianGenderStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    male: int
    female: int


class TijianAgeGroupItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    count: int


class TijianDailyItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str
    count: int


class TijianBreakdownItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    institution_id: int
    institution_name: str
    department_name: str
    gender: TijianGender
    count: int


class TijianStatsResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskTijianStatus
    event: TijianEventSummary | None = None
    totals: TijianTotals | None = None
    institutions: list[TijianStatsInstitutionItem] = Field(default_factory=list)
    departments: list[TijianDepartmentCount] = Field(default_factory=list)
    gender: TijianGenderStats | None = None
    age_groups: list[TijianAgeGroupItem] = Field(default_factory=list)
    daily: list[TijianDailyItem] = Field(default_factory=list)
    breakdown: list[TijianBreakdownItem] = Field(default_factory=list)
    now: int | None = None
    portal_url: str | None = None
    synced_at: str | None = None
    message: str | None = None


class TijianRegistrationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    event_id: int
    name: str
    gender: TijianGender
    age: int
    id_card_masked: str = Field(pattern=r"^[0-9]{6}\*{8}[0-9]{3}[0-9X]$")
    phone: str
    department_id: int | None = None
    department_name: str
    institution_id: int
    institution_name: str
    source: TijianSource
    created_at: int
    updated_at: int


class TijianRegistrationsResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskTijianStatus
    event: TijianEventSummary | None = None
    total: int = 0
    page: int = 1
    page_size: int = 50
    items: list[TijianRegistrationItem] = Field(default_factory=list)
    synced_at: str | None = None
    message: str | None = None


class DeskTijianReaderPort(Protocol):
    async def list_events(
        self,
        principal: Principal,
        *,
        status: TijianEventStatus | None = None,
    ) -> TijianEventsResult: ...

    async def get_current_event(self, principal: Principal) -> TijianEventDetailResult: ...

    async def get_event(
        self,
        principal: Principal,
        event_id: int,
    ) -> TijianEventDetailResult: ...

    async def get_stats(
        self,
        principal: Principal,
        *,
        event_id: int | None = None,
    ) -> TijianStatsResult: ...

    async def list_registrations(
        self,
        principal: Principal,
        *,
        event_id: int | None = None,
        institution_id: int | None = None,
        institution_name: str | None = None,
        department_name: str | None = None,
        gender: TijianGender | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> TijianRegistrationsResult: ...

    async def close(self) -> None: ...
