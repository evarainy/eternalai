"""Read-only intelligent access-control contract for the workbench."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.ports.auth import Principal

DeskMenjinStatus = Literal["ok", "timeout", "upstream_error", "protocol_error", "not_configured"]
MenjinPeriod = Literal["today", "month"]
MenjinSearchRange = Literal["today", "7d", "month"]


class MenjinGateItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    status: str = ""


class MenjinGatesResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskMenjinStatus
    items: list[MenjinGateItem] = Field(default_factory=list)
    synced_at: str | None = None
    message: str | None = None


class MenjinCategoryFlowItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    name: str
    group: Literal["person", "vehicle"]
    in_count: int
    out_count: int
    in_prison: int
    is_alarm: bool = False


class MenjinStatsResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskMenjinStatus
    period: MenjinPeriod
    gate_id: str | None = None
    person_in_total: int = 0
    person_out_total: int = 0
    person_in_prison_total: int = 0
    vehicle_in_total: int = 0
    vehicle_out_total: int = 0
    vehicle_in_prison_total: int = 0
    categories: list[MenjinCategoryFlowItem] = Field(default_factory=list)
    synced_at: str | None = None
    message: str | None = None


class MenjinInPrisonCategoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    name: str
    group: Literal["person", "vehicle"]
    total: int
    is_alarm: bool = False


class MenjinInPrisonResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskMenjinStatus
    gate_id: str | None = None
    person_total: int = 0
    internal_person_total: int = 0
    external_person_total: int = 0
    vehicle_total: int = 0
    internal_vehicle_total: int = 0
    external_vehicle_total: int = 0
    categories: list[MenjinInPrisonCategoryItem] = Field(default_factory=list)
    synced_at: str | None = None
    message: str | None = None


class MenjinAccessRecordItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_key: str
    object_id: str
    name: str
    type_code: str
    type_label: str
    person_code: str | None = None
    org_name: str | None = None
    in_time: str | None = None
    in_gate: str | None = None
    out_time: str | None = None
    out_gate: str | None = None
    staying: bool
    in_guider: str | None = None
    out_guider: str | None = None
    remark: str | None = None


class MenjinAccessSearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskMenjinStatus
    items: list[MenjinAccessRecordItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    total_pages: int = 0
    synced_at: str | None = None
    message: str | None = None


class DeskMenjinReaderPort(Protocol):
    async def list_gates(self, principal: Principal) -> MenjinGatesResult: ...

    async def get_stats(
        self, principal: Principal, *, period: MenjinPeriod, gate_id: str | None = None,
    ) -> MenjinStatsResult: ...

    async def get_in_prison(
        self, principal: Principal, *, gate_id: str | None = None,
    ) -> MenjinInPrisonResult: ...

    async def search_access(
        self,
        principal: Principal,
        *,
        name: str,
        search_range: MenjinSearchRange = "today",
        gate_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> MenjinAccessSearchResult: ...
