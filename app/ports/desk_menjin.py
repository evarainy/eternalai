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
    is_primary: bool = False
    app_type_name: str | None = None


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
    group: Literal["person", "vehicle", "item"]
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
    inmate_in_prison: int = 0
    item_in_total: int = 0
    item_out_total: int = 0
    item_in_prison_total: int = 0
    categories: list[MenjinCategoryFlowItem] = Field(default_factory=list)
    synced_at: str | None = None
    message: str | None = None


class MenjinInPrisonCategoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    name: str
    group: Literal["person", "vehicle", "item"]
    total: int
    is_alarm: bool = False


class MenjinInPrisonResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskMenjinStatus
    gate_id: str | None = None
    person_total: int = 0
    staff_and_visitor_total: int = 0
    internal_person_total: int = 0
    external_person_total: int = 0
    inmate_total: int = 0
    vehicle_total: int = 0
    internal_vehicle_total: int = 0
    external_vehicle_total: int = 0
    item_total: int = 0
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
    duration_minutes: int | None = None
    in_verifier: str | None = None
    out_verifier: str | None = None
    in_approvers: list[str] = Field(default_factory=list)
    out_approvers: list[str] = Field(default_factory=list)
    leave_way: str | None = None
    voucher_type: str | None = None
    approve_status: str | None = None
    in_checked: bool = False
    out_checked: bool = False
    hand_checked: bool = False
    bring_tools: list[str] = Field(default_factory=list)
    bring_tool_person: str | None = None
    person_num: int | None = None
    driver_name: str | None = None
    vehicle_type: str | None = None
    car_use_type: str | None = None


class MenjinAccessSearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskMenjinStatus
    items: list[MenjinAccessRecordItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    total_pages: int = 0
    raw_count: int | None = None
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
