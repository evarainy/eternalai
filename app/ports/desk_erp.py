"""Read-only ERP workbench and Chat contracts."""

from __future__ import annotations

from datetime import date
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from app.ports.auth import Principal

ERP_DATE_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
ERP_AVATAR_PATTERN = r"^[A-Za-z0-9._-]{1,120}$"

DeskErpStatus = Literal["ok", "not_configured", "invalid_dept", "timeout", "upstream_error"]
ErpScopeMode = Literal["posted", "all_valid"]
ErpDailyStatus = Literal[
    "met_stretch", "met_strive", "met_ensure", "below_ensure",
    "zero_output", "in_progress", "undetermined", "rest_day",
]
ErpTargetTier = Literal["ensure", "strive", "stretch"]
ErpDutyMode = Literal["today", "yesterday_fallback"]


class ErpInvalidQuery(ValueError):
    """Dates or selectors do not form a valid ERP query."""

class ErpDeptsResult(BaseModel):
    status: DeskErpStatus
    items: list[str] = Field(default_factory=list)
    default_dept: str | None = None
    message: str | None = None


class ErpPeriodData(BaseModel):
    current_date: str
    dashboard_title: str
    latest_work_date: str | None = None
    effective_month: str | None = None
    effective_month_label: str | None = None
    month_start_date: str | None = None
    month_end_date: str | None = None
    month_planned_workdays: float | None = None
    month_elapsed_planned_workdays: float | None = None
    month_worked_days: int = 0
    prev_month_start_date: str | None = None
    prev_month_end_date: str | None = None
    prev_month_planned_workdays: float | None = None
    week_start_date: str | None = None
    week_worked_days: int = 0
    current_week_start_date: str | None = None
    prev_week_start_date: str | None = None
    prev_week_end_date: str | None = None
    prev_week_worked_days: int = 0
    red_yellow_ratio: float = 0.9


class ErpPeriodResult(BaseModel):
    status: DeskErpStatus
    dept: str
    data: ErpPeriodData | None = None
    synced_at: str | None = None
    message: str | None = None


class ErpTaskProgressData(BaseModel):
    dept: str
    project: str | None = None
    effective_month: str | None = None
    latest_work_date: str | None = None
    target_ensure: float | None = None
    target_strive: float | None = None
    target_stretch: float | None = None
    month_min_task_total: float | None = None
    month_strive_task_total: float | None = None
    week_task: float | None = None
    weekly_actual: float = 0.0
    weekly_progress_rate: float | None = None
    latest_day_output: float = 0.0
    week_to_latest_output: float = 0.0
    realtime_week_output: float = 0.0
    prev_week_output: float = 0.0
    month_to_latest_output: float = 0.0
    realtime_month_output: float = 0.0
    prev_month_output: float = 0.0
    latest_day_headcount: float | None = None
    week_avg_headcount: float | None = None
    prev_week_avg_headcount: float | None = None
    month_avg_headcount: float | None = None
    prev_month_avg_headcount: float | None = None
    est_month_per_capita: float | None = None
    prev_month_per_capita: float | None = None
    est_month_mom_rate: float | None = None
    week_daily_per_capita: float | None = None
    prev_week_daily_per_capita: float | None = None
    week_daily_wow_rate: float | None = None
    latest_day_per_capita: float | None = None
    month_per_capita: float | None = None
    month_progress_rate: float | None = None
    daily_notice: str | None = None


class ErpTaskProgressResult(BaseModel):
    status: DeskErpStatus
    dept: str
    data: ErpTaskProgressData | None = None
    synced_at: str | None = None
    message: str | None = None


class ErpOutputSegment(BaseModel):
    label: str
    date_from: str
    date_to: str
    scope: ErpScopeMode
    line_name: str | None = None
    output_amount: float = 0.0
    record_count: int = 0
    worked_days: int = 0


class ErpOutputTotalResult(BaseModel):
    status: DeskErpStatus
    dept: str
    primary: ErpOutputSegment | None = None
    compare: ErpOutputSegment | None = None
    diff_amount: float | None = None
    change_rate: float | None = None
    synced_at: str | None = None
    message: str | None = None


class ErpLineProductItem(BaseModel):
    line_name: str
    customer_short: str
    product_short: str
    output_amount: float
    line_total_amount: float | None = None
    share_ratio: float | None = None


class ErpLineProductsResult(BaseModel):
    status: DeskErpStatus
    dept: str
    date_from: str | None = None
    date_to: str | None = None
    scope: ErpScopeMode = "all_valid"
    line_total_amount: float | None = None
    items: list[ErpLineProductItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    has_more: bool = False
    synced_at: str | None = None
    message: str | None = None


class ErpLineProgressItem(BaseModel):
    line_name: str
    avg_headcount: float | None = None
    mtd_output: float = 0.0
    target_ensure: float | None = None
    target_strive: float | None = None
    target_stretch: float | None = None
    target_source: Literal["line", "dept", "none"] = "none"
    est_month_output: float | None = None
    est_month_per_capita: float | None = None
    achieved_tier: ErpTargetTier | None = None
    owner_name: str | None = None
    owner_avatar_file: str | None = None
    products: list[ErpLineProductItem] = Field(default_factory=list)


class ErpLineProgressResult(BaseModel):
    status: DeskErpStatus
    dept: str
    effective_month: str | None = None
    items: list[ErpLineProgressItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    has_more: bool = False
    synced_at: str | None = None
    message: str | None = None


class ErpDailyProgressItem(BaseModel):
    work_date: str
    date_label: str
    effective_month: str | None = None
    planned_weight: float = 0.0
    is_planned_workday: bool = False
    in_count: int = 0
    avg_headcount: float | None = None
    actual_output: float = 0.0
    daily_min_target: float | None = None
    daily_strive_target: float | None = None
    daily_stretch_target: float | None = None
    strive_rate: float | None = None
    status: ErpDailyStatus = "undetermined"
    owners: str | None = None


class ErpDailyProgressResult(BaseModel):
    status: DeskErpStatus
    dept: str
    date_from: str
    date_to: str
    business_date: str | None = None
    items: list[ErpDailyProgressItem] = Field(default_factory=list)
    undetermined_days: int = 0
    total: int = 0
    page: int = 1
    page_size: int = 20
    has_more: bool = False
    synced_at: str | None = None
    message: str | None = None


class ErpMeasureItem(BaseModel):
    measure_id: int
    target_id: int
    submitted_at: str
    content: str


class ErpStageTargetItem(BaseModel):
    id: int
    stage_goal: str | None = None
    problem_desc: str | None = None
    improvement_plan: str | None = None
    start_time: str | None = None
    created_at: str | None = None
    last_update_time: str | None = None
    matched_fields: list[str] = Field(default_factory=list)
    recent_measures: list[ErpMeasureItem] = Field(default_factory=list)


class ErpStageSearchResult(BaseModel):
    status: DeskErpStatus
    dept: str
    active_customer_initials: str = ""
    items: list[ErpStageTargetItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 10
    has_more: bool = False
    synced_at: str | None = None
    message: str | None = None


class ErpLeaderItem(BaseModel):
    name: str
    role: str
    avatar_file: str | None = None
    source_date: str | None = None


class ErpDutyResult(BaseModel):
    status: DeskErpStatus
    dept: str
    duty_leader: ErpLeaderItem | None = None
    labor_deputy: ErpLeaderItem | None = None
    synced_at: str | None = None
    message: str | None = None


class ErpStaffCountsResult(BaseModel):
    status: DeskErpStatus
    dept: str
    snapshot_date: str | None = None
    registered: int | None = None
    working: int | None = None
    hospitalized: int | None = None
    outside: int | None = None
    on_duty: int | None = None
    auxiliary: int | None = None
    new_staff: int | None = None
    synced_at: str | None = None
    message: str | None = None


class ErpDashboardResult(BaseModel):
    status: DeskErpStatus
    dept: str
    available_depts: list[str] = Field(default_factory=list)
    period: ErpPeriodData | None = None
    task_progress: ErpTaskProgressData | None = None
    lines: list[ErpLineProgressItem] = Field(default_factory=list)
    daily_progress: list[ErpDailyProgressItem] = Field(default_factory=list)
    stage_targets: list[ErpStageTargetItem] = Field(default_factory=list)
    active_customer_initials: str = ""
    duty_leader: ErpLeaderItem | None = None
    labor_deputy: ErpLeaderItem | None = None
    staff_counts: ErpStaffCountsResult | None = None
    synced_at: str | None = None
    message: str | None = None

class ErpAvatarUnavailable(RuntimeError):
    """An avatar could not be retrieved from the configured origin."""


class DeskErpReaderPort(Protocol):
    async def list_depts(self, principal: Principal) -> ErpDeptsResult: ...

    async def get_dashboard(
        self, principal: Principal, *, dept: str | None = None, as_of_date: date | None = None,
    ) -> ErpDashboardResult: ...

    async def get_avatar(self, principal: Principal, *, filename: str) -> tuple[bytes, str]: ...

    async def get_period(
        self, principal: Principal, *, dept: str | None = None, as_of_date: date | None = None,
    ) -> ErpPeriodResult: ...

    async def get_task_progress(
        self, principal: Principal, *, dept: str | None = None, as_of_date: date | None = None,
        effective_month: date | None = None,
    ) -> ErpTaskProgressResult: ...

    async def get_output_total(
        self, principal: Principal, *, dept: str | None = None, date_from: date | None = None,
        date_to: date | None = None, effective_month: date | None = None,
        line_name: str | None = None, scope: ErpScopeMode = "all_valid",
        compare_date_from: date | None = None, compare_date_to: date | None = None,
        compare_effective_month: date | None = None,
    ) -> ErpOutputTotalResult: ...

    async def list_daily_progress(
        self, principal: Principal, *, dept: str | None = None, date_from: date | None = None,
        date_to: date | None = None, planned_only: bool = False,
        target_tier: ErpTargetTier = "strive", only_unmet: bool = False,
        page: int = 1, page_size: int = 20,
    ) -> ErpDailyProgressResult: ...

    async def list_line_progress(
        self, principal: Principal, *, dept: str | None = None,
        effective_month: date | None = None, as_of_date: date | None = None,
        line_name: str | None = None, page: int = 1, page_size: int = 20,
    ) -> ErpLineProgressResult: ...

    async def list_line_products(
        self, principal: Principal, *, dept: str | None = None, line_name: str | None = None,
        date_from: date | None = None, date_to: date | None = None,
        effective_month: date | None = None, product_keyword: str | None = None,
        customer_keyword: str | None = None, scope: ErpScopeMode = "all_valid",
        page: int = 1, page_size: int = 20,
    ) -> ErpLineProductsResult: ...

    async def search_stage_targets(
        self, principal: Principal, *, dept: str | None = None, keyword: str | None = None,
        date_from: date | None = None, date_to: date | None = None, target_id: int | None = None,
        measure_days: int = 7, page: int = 1, page_size: int = 10,
    ) -> ErpStageSearchResult: ...

    async def get_duty(
        self, principal: Principal, *, dept: str | None = None, target_date: date | None = None,
        mode: ErpDutyMode = "yesterday_fallback",
    ) -> ErpDutyResult: ...

    async def get_staff_counts(
        self, principal: Principal, *, dept: str | None = None,
    ) -> ErpStaffCountsResult: ...

    async def close(self) -> None: ...
