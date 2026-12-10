"""HTTP contracts, schedule windows and persistence boundaries for personal checks."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal, Protocol, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StringConstraints,
    model_validator,
)

from app.ports.auth import Principal

SHANGHAI = ZoneInfo("Asia/Shanghai")
Frequency = Literal["daily", "weekly"]
TargetType = Literal["work_dispatch_progress", "zhzx_duty_status", "user_skill"]
RemindCondition = Literal["on_issue", "always"]
RunTriggerSource = Literal["scheduled", "manual"]
CheckStatus = Literal["ok", "issue_detected", "credential_invalid", "failed"]
RunStatus = Literal["queued", "running", "ok", "issue_detected", "credential_invalid",
                    "failed", "cancelled"]
InAppStatus = Literal["not_needed", "delivered", "acknowledged"]
IMStatus = Literal["not_needed", "sending", "sent", "failed", "skipped_unconfigured", "unknown"]
Weekday = Annotated[int, Field(strict=True, ge=1, le=7)]
FilterText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)]


class AIScheduleError(Exception):
    def __init__(self, code: str, status_code: int, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code
        self.message = message


class _WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DispatchTarget(_WriteModel):
    keyword: FilterText = ""


class ZhzxTarget(_WriteModel):
    unit: FilterText = ""


class UserSkillTarget(_WriteModel):
    skill_id: UUID
    skill_version: Annotated[int, Field(strict=True, ge=1)]
    input: dict[str, JsonValue] = Field(max_length=20)


_TARGETS: dict[TargetType, type[BaseModel]] = {
    "work_dispatch_progress": DispatchTarget,
    "zhzx_duty_status": ZhzxTarget,
    "user_skill": UserSkillTarget,
}


class AIScheduleWriteRequest(_WriteModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    enabled: StrictBool
    frequency: Frequency
    weekdays: list[Weekday] = Field(max_length=7)
    run_time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    target_type: TargetType
    target_config: dict[str, JsonValue]
    remind_condition: RemindCondition
    notify_in_app: StrictBool
    notify_im: StrictBool
    im_recipient_ai_user_id: Annotated[str, StringConstraints(strip_whitespace=True)] | None
    action_confirmed: StrictBool

    @model_validator(mode="after")
    def normalize(self) -> Self:
        if self.frequency == "daily":
            self.weekdays = list(range(1, 8))
        elif self.weekdays:
            self.weekdays = sorted(set(self.weekdays))
        else:
            raise ValueError("weekdays_required")
        if not self.action_confirmed or not (self.notify_in_app or self.notify_im):
            raise ValueError("notification_confirmation_required")
        if self.notify_im and not self.im_recipient_ai_user_id:
            raise ValueError("recipient_required")
        if not self.notify_im:
            self.im_recipient_ai_user_id = None
        self.target_config = _TARGETS[self.target_type].model_validate(
            self.target_config
        ).model_dump(mode="json", exclude_defaults=True)
        return self


class AIScheduleToggle(_WriteModel):
    enabled: StrictBool


class UserSkillForm(BaseModel):
    schema_: dict[str, JsonValue] = Field(validation_alias="schema", serialization_alias="schema")
    labels: dict[str, str]


class UserSkillOption(BaseModel):
    skill_id: UUID
    name: str
    purpose: str
    current_version: int
    form: UserSkillForm


class IMRecipientOption(BaseModel):
    ai_user_id: str
    display_name: str
    is_self: bool


class AIScheduleOptionsResponse(BaseModel):
    user_skills: list[UserSkillOption]
    zhzx_available: bool
    im_available: bool
    im_recipients: list[IMRecipientOption]


class AIScheduleRunView(BaseModel):
    run_id: UUID
    schedule_id: UUID
    schedule_name: str | None = None
    trigger_source: RunTriggerSource
    window_key: str
    scheduled_for: datetime | None
    data_date: date | None
    status: RunStatus
    summary: str
    metrics: dict[str, JsonValue]
    error_code: str | None
    in_app_status: InAppStatus
    im_status: IMStatus
    im_remote_message_id: str | None
    im_error_code: str | None
    acknowledged_at: datetime | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class AIScheduleView(BaseModel):
    schedule_id: UUID
    name: str
    enabled: bool
    frequency: Frequency
    weekdays: list[int]
    run_time: str
    next_run_at: datetime | None
    target_type: TargetType
    target_config: dict[str, JsonValue]
    remind_condition: RemindCondition
    notify_in_app: bool
    notify_im: bool
    im_recipient_ai_user_id: str | None
    im_recipient_display_name: str | None
    action_confirmed_at: datetime
    created_at: datetime
    updated_at: datetime
    latest_run: AIScheduleRunView | None


class AIScheduleList(BaseModel):
    items: list[AIScheduleView]


class AIScheduleRunList(BaseModel):
    items: list[AIScheduleRunView]


def next_window(weekdays: list[int], run_time: time, now: datetime) -> datetime:
    local = now.astimezone(SHANGHAI)
    for offset in range(8):
        day = local.date() + timedelta(days=offset)
        candidate = datetime.combine(day, run_time, SHANGHAI)
        if day.isoweekday() in weekdays and candidate > local:
            return candidate.astimezone(UTC)
    raise ValueError("weekdays_required")


def latest_window(weekdays: list[int], run_time: time, now: datetime) -> datetime:
    local = now.astimezone(SHANGHAI)
    for offset in range(8):
        day = local.date() - timedelta(days=offset)
        candidate = datetime.combine(day, run_time, SHANGHAI)
        if day.isoweekday() in weekdays and candidate <= local:
            return candidate.astimezone(UTC)
    raise ValueError("weekdays_required")


def window_key(instant: datetime) -> str:
    return instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:00Z")


def schedule_not_found() -> AIScheduleError:
    return AIScheduleError("ai_schedule_not_found", 404, "巡检规则不存在。")


@dataclass(frozen=True)
class ClaimedRun:
    run_id: UUID
    schedule_id: UUID
    claim_token: UUID
    tenant_id: str
    owner_ai_user_id: str
    target_type: TargetType
    target_config: dict[str, JsonValue]
    action_confirmed_at: datetime
    remind_condition: RemindCondition
    notify_in_app: bool
    notify_im: bool
    data_date: date


@dataclass(frozen=True)
class CheckResult:
    status: CheckStatus
    summary: str
    error_code: str | None = None
    metrics: Mapping[str, JsonValue] | None = None
    data_date: date | None = None


@dataclass(frozen=True)
class IMAttempt:
    attempt_id: UUID
    recipient_im_user_id: str


class AIScheduleSkillsPort(Protocol):
    async def options(self, principal: Principal) -> list[UserSkillOption]: ...
    async def refusal(self, principal: Principal, target: UserSkillTarget) -> str | None: ...


class AIScheduleSkillRunnerPort(Protocol):
    async def run_skill(
        self, run: ClaimedRun, target: UserSkillTarget,
    ) -> CheckResult: ...


class AIScheduleStorePort(Protocol):
    async def im_options(self, principal: Principal) -> tuple[bool, list[IMRecipientOption]]: ...
    async def list_schedules(self, principal: Principal) -> list[AIScheduleView]: ...
    async def require_schedule(self, principal: Principal, schedule_id: UUID) -> None: ...
    async def write(
        self, principal: Principal, request: AIScheduleWriteRequest, schedule_id: UUID | None,
    ) -> AIScheduleView: ...
    async def toggle(
        self, principal: Principal, schedule_id: UUID, enabled: bool,
    ) -> AIScheduleView: ...
    async def delete(self, principal: Principal, schedule_id: UUID) -> None: ...
    async def enqueue_manual(
        self, principal: Principal, schedule_id: UUID, key: UUID,
    ) -> AIScheduleRunView: ...
    async def get_run(self, principal: Principal, run_id: UUID) -> AIScheduleRunView: ...
    async def runs(
        self, principal: Principal, schedule_id: UUID, limit: int,
    ) -> list[AIScheduleRunView]: ...
    async def notifications(self, principal: Principal) -> list[AIScheduleRunView]: ...
    async def acknowledge(self, principal: Principal, run_id: UUID) -> AIScheduleRunView: ...
    async def enqueue_due(self, now: datetime) -> UUID | None: ...
    async def reconcile(self, now: datetime) -> int: ...
    async def claim(self, run_id: UUID) -> ClaimedRun | None: ...
    async def dispatch_counts(self, run: ClaimedRun, keyword: str) -> dict[str, int]: ...
    async def complete_check(self, run: ClaimedRun, result: CheckResult) -> IMAttempt | None: ...
    async def finish_im(
        self, run_id: UUID, attempt_id: UUID, check_status: CheckStatus,
        im_status: IMStatus, remote_message_id: str | None, error_code: str | None,
    ) -> None: ...
