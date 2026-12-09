"""Personal read and token lifecycle contracts for the command center."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, SecretStr

from app.ports.auth import CredentialSnapshot, Principal
from app.ports.credential_binding import PasswordBindingCredential

DeskZhzxStatus = Literal[
    "ok", "unbound", "expired", "permission_denied", "timeout",
    "upstream_error", "protocol_error", "not_configured",
]
ZhzxRowLevel = Literal["prison", "district"]
ZHZX_DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def clean_person_name(value: str) -> str:
    return re.sub(r"[（(][^()（）]*[）)]", "", value).strip()


def zhzx_today() -> date:
    return datetime.now(_SHANGHAI).date()


class ZhzxUnitItem(BaseModel):
    unit: str
    duty_leader: str | None = None
    leader_names: list[str] = Field(default_factory=list)
    registered: int | None = None
    in_custody: int | None = None
    duty_police: str | None = None
    reserve_police: str | None = None
    row_level: str | None = None


class ZhzxSituationResult(BaseModel):
    status: DeskZhzxStatus
    date: str
    is_today: bool
    registered_total: int | None = None
    in_custody_total: int | None = None
    prev_registered_total: int | None = None
    prev_in_custody_total: int | None = None
    commander: str | None = None
    duty_leader: str | None = None
    duty_police: str | None = None
    reserve_police: str | None = None
    roster_leaders: list[str] = Field(default_factory=list)
    roster_officers: list[str] = Field(default_factory=list)
    units: list[ZhzxUnitItem] = Field(default_factory=list)
    data_level: Literal["prison", "district", "none"] = "none"
    portal_url: str | None = None
    synced_at: str | None = None
    message: str | None = None


class ZhzxCustodyDayItem(BaseModel):
    date: str
    registered: int | None
    in_custody: int | None
    duty_leader: str | None = None
    unit_count: int = 0


class ZhzxCustodyTrendResult(BaseModel):
    status: DeskZhzxStatus
    date_from: str
    date_to: str
    unit: str | None = None
    days: list[ZhzxCustodyDayItem] = Field(default_factory=list)
    synced_at: str | None = None
    message: str | None = None


class ZhzxPageResult(BaseModel):
    status: DeskZhzxStatus
    items: list[dict[str, Any]] = Field(default_factory=list)
    total: int | None = None
    page: int
    page_size: int
    has_more: bool = False
    daily_totals: list[ZhzxCustodyDayItem] = Field(default_factory=list)
    synced_at: str | None = None
    message: str | None = None


class ZhzxRosterResult(BaseModel):
    status: DeskZhzxStatus
    year: int
    month: int
    prison: str | None = None
    items: list[dict[str, Any]] = Field(default_factory=list)
    total: int = 0
    synced_at: str | None = None
    message: str | None = None


@dataclass(frozen=True, slots=True)
class ZhzxToken:
    value: SecretStr = field(repr=False)
    expires_at: datetime


class ZhzxSessionLifecyclePort(Protocol):
    async def verify_and_login(self, credential: PasswordBindingCredential) -> ZhzxToken: ...

    async def save_bound_session(self, binding: CredentialSnapshot, token: ZhzxToken) -> None: ...

    async def clear_bound_session(self, principal: Principal) -> None: ...

    async def revoke_token(
        self, token: ZhzxToken, *, principal: Principal | None = None,
    ) -> None: ...


class DeskZhzxReaderPort(Protocol):
    async def get_situation(
        self, principal: Principal, target_date: date | None = None,
    ) -> ZhzxSituationResult: ...

    async def get_custody_trend(
        self, principal: Principal, *, date_from: date, date_to: date, unit: str | None = None,
    ) -> ZhzxCustodyTrendResult: ...

    async def list_daily_reports(
        self, principal: Principal, *,
        date: str | None = None, date_from: str | None = None, date_to: str | None = None,
        unit: str | None = None, period: str | None = None, row_level: ZhzxRowLevel | None = None,
        page: int = 1, page_size: int = 20,
    ) -> ZhzxPageResult: ...

    async def get_duty_roster(
        self, principal: Principal, *,
        year: int | None = None, month: int | None = None, prison: str | None = None,
        date: str | None = None,
    ) -> ZhzxRosterResult: ...

    async def list_duty_logs(
        self, principal: Principal, *, date_from: str | None = None, date_to: str | None = None,
        page: int = 1, page_size: int = 20,
    ) -> ZhzxPageResult: ...

    async def list_supervision(
        self, principal: Principal, *, status: str | None = None,
        approval_status: str | None = None, unit: str | None = None,
        date_from: str | None = None, date_to: str | None = None,
        page: int = 1, page_size: int = 20,
    ) -> ZhzxPageResult: ...

    async def list_hazards(
        self, principal: Principal, *, year: int | None = None,
        is_closed: Literal["是", "否"] | None = None, responsible_unit: str | None = None,
        page: int = 1, page_size: int = 20,
    ) -> ZhzxPageResult: ...

    async def list_reports(
        self, principal: Principal, *, status: str | None = None,
        date_from: str | None = None, date_to: str | None = None,
        page: int = 1, page_size: int = 20,
    ) -> ZhzxPageResult: ...

    async def close(self) -> None: ...
