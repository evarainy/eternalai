"""Published desk read declarations and the source result contract for Chat."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import AbstractSet, Any, Literal, Protocol, Self, get_args
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.ports.auth import (
    AuthenticatedSessionContext,
    Principal,
    SessionRevocationStoreError,
    SessionRevocationStorePort,
    authenticated_session,
)
from app.ports.capability_registry import CapabilitySpec, CapabilityTargetSystem
from app.ports.desk import (
    OAPendingDocumentItem,
    U8BudgetMonthItem,
    U8BudgetRow,
    U8BudgetSummary,
    U8BudgetTotalRow,
    ZhywInmateSummary,
    ZhywMetricKey,
    ZhywSummaryCounts,
    ZhywTodoItem,
)
from app.ports.desk_erp import (
    ERP_DATE_PATTERN,
    ErpDailyProgressResult,
    ErpDutyResult,
    ErpLineProductsResult,
    ErpLineProgressResult,
    ErpOutputTotalResult,
    ErpPeriodResult,
    ErpStaffCountsResult,
    ErpStageSearchResult,
    ErpTaskProgressResult,
)
from app.ports.desk_memos import DeskMemoItem
from app.ports.desk_menjin import (
    MenjinAccessRecordItem,
    MenjinGateItem,
    MenjinInPrisonResult,
    MenjinStatsResult,
)
from app.ports.desk_tijian import (
    TijianAgeGroupItem,
    TijianBreakdownItem,
    TijianDailyItem,
    TijianDepartmentCount,
    TijianEventItem,
    TijianGenderStats,
    TijianInstitutionItem,
    TijianStatsInstitutionItem,
    TijianTotals,
    mask_phone,
)
from app.ports.desk_zhzx import ZHZX_DATE_PATTERN, ZhzxCustodyDayItem, ZhzxSituationResult
from app.ports.response_envelope import ResponseEnvelope, UIComponent
from app.ports.response_projection_contract import canonical_schema_digest
from app.ports.sheet_workbench import SheetFillResultPayload
from app.ports.user_skills import RecordCall
from app.ports.work_object import DeskOARecentWork, OASyncStatusView
from app.semantics.registry import exposure_for

U8_BUDGET_VIEW_FIELDS = {
    "summary": "summary",
    "months": "months",
    "rows": "items",
    "total": "total_row",
}
BudgetOverrunScope = Literal["visible_account_set", "page"]

_TIJIAN_MAX_SAFE_INT = 9_007_199_254_740_991
SourceRetention = Literal["normal", "temporary"]


def gate_name_key(value: str) -> str:
    return "".join(value.casefold().split())


_IM_CONTENT_REQUEST = re.compile(
    r"(?:群(?!发(?!(?:布|出|送|的|过|来)))|频道|私聊|Zulip|E[- ]?Mobile)"
    r".{0,36}(?:消息|会话历史|聊天记录)",
    re.IGNORECASE,
)
_PERSONAL_NUMBER = re.compile(
    r"(?<!\d)(?:\d{17}[\dXx]|\d{15}|(?:\+?86[\s-]?)?1[3-9](?:[\s-]?\d){9})(?!\d)"
)
_HISTORY_BUSINESS_LABEL = r"批次号|单号|流水号|订单号|工单号"
_HISTORY_NUMBER = re.compile(
    rf"(?P<business_label>(?:{_HISTORY_BUSINESS_LABEL})(?:\s*(?:[:：]|为|是))?\s*)?"
    rf"(?P<number>{_PERSONAL_NUMBER.pattern})"
)
_HISTORY_BUSINESS_NUMBER_KEYS = frozenset(_HISTORY_BUSINESS_LABEL.split("|")) | {
    "batchNo", "batch_no", "orderNo", "order_no", "serialNo", "serial_no",
    "workOrderNo", "work_order_no", "number",
}
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK_DIGITS = "10X98765432"


def asks_private_messages(message: str) -> bool:
    return _IM_CONTENT_REQUEST.search(message) is not None


def parse_im_broadcast_capabilities(
    client_capabilities: dict[str, Any],
) -> tuple[bool, tuple[str, ...], bool]:
    org = client_capabilities.get("im_broadcast_org_v1", False)
    if not isinstance(org, bool):
        raise ValueError("adapter_payload_invalid")
    enabled = client_capabilities.get("im_broadcast_card_v1", False)
    files = client_capabilities.get("im_broadcast_local_files", [])
    if not isinstance(enabled, bool) or not isinstance(files, list) or len(files) > 10:
        raise ValueError("adapter_payload_invalid")
    filenames = []
    for name in files:
        if (
            not isinstance(name, str) or not 1 <= len(name.strip()) <= 120
            or re.search(r"[\x00-\x1f\x7f]", name)
        ):
            raise ValueError("adapter_payload_invalid")
        filenames.append(name.strip())
    return enabled, tuple(filenames), org


SourceBranchStatus = Literal[
    "completed", "stale", "blocked", "failed", "timeout", "cancelled", "not_run"
]
ProgressStage = Literal[
    "accepted", "discovering", "reading", "settled", "streaming",
    "computing", "checking", "segment_released",
    "finished", "cancelled",
]
ProgressControlState = Literal[
    "running", "sealed", "finished", "cancelled", "missing", "unavailable",
]


class ChatTurnProgressPort(Protocol):
    @property
    def started(self) -> bool: ...

    async def start(self) -> None: ...

    async def seal(self) -> bool: ...

    async def emit_if_active(
        self,
        stage: ProgressStage,
        *,
        segment_id: str | None = None,
        branch_id: str | None = None,
        label: str | None = None,
        source: str | None = None,
        status: str | None = None,
        text: str | None = None,
        reset: bool = False,
    ) -> None: ...


class ChatReadCancelled(RuntimeError):
    """The owner cancelled the ordinary read turn."""


class ChatReadRequestConflict(RuntimeError):
    """The progress ID already belongs to an accepted request."""


class ChatRequestProgressPort(ChatTurnProgressPort, Protocol):
    async def transition_and_emit_terminal(self, *, status: str) -> ProgressControlState: ...

    async def cancel(self) -> ProgressControlState: ...

    async def wait_cancelled(self) -> None: ...

    def events(self, request: ChatReadRequest, cursor: int) -> AsyncIterator[str]: ...


class ChatProgressStorePort(Protocol):
    def session(
        self,
        login: AuthenticatedSessionContext,
        bound_session: str,
        client_request_id: str,
        *,
        version: Literal[1, 2] = 1,
    ) -> ChatRequestProgressPort: ...


class SourceContinuation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    capability_id: str
    version: str
    arguments: dict[str, Any] = Field(repr=False)
    binding_version: str | None = Field(default=None, repr=False)
    fingerprint: str | None = Field(default=None, repr=False)
    budget_overrun: BudgetOverrunScope | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    request_id: str | None = Field(default=None, repr=False)
    branch_id: str | None = None
    action_kind: Literal["next_page", "u8_verify"] | None = None
    decision_engine: Literal["legacy_sqa", "v2"] = "legacy_sqa"


class SourceContinuationUnavailable(RuntimeError):
    """The short-lived source index or binding service is temporarily unavailable."""


class SourceContinuationStale(RuntimeError):
    """The issued reference is no longer available for this source and login."""


class SourceActionUnavailable(RuntimeError):
    """The current runtime could not prepare an otherwise valid source action."""


class SourceContinuationPort(Protocol):
    async def binding_version(
        self, login: AuthenticatedSessionContext, capability_id: str
    ) -> str | None: ...

    async def issue(
        self,
        login: AuthenticatedSessionContext,
        session_id: str,
        continuation: SourceContinuation,
        binding_version: str,
    ) -> str | None: ...

    async def resolve(
        self,
        login: AuthenticatedSessionContext,
        session_id: str,
        reference: str,
    ) -> SourceContinuation | None: ...

    async def peek(
        self,
        login: AuthenticatedSessionContext,
        session_id: str,
        reference: str,
    ) -> SourceContinuation | None: ...

    async def publish(
        self, login: AuthenticatedSessionContext, session_id: str, references: tuple[str, ...],
        *, settled_sources: tuple[str, ...] = (), started_at: float | None = None,
    ) -> bool: ...

    async def available_pages(
        self, login: AuthenticatedSessionContext, session_id: str,
    ) -> tuple[str, ...]: ...


DeskCardId = Literal[
    "todo",
    "types",
    "tasks",
    "week",
    "oa",
    "done",
    "oa_read",
    "notices",
    "apps",
    "zhyw_custody",
    "zhyw_release",
    "zhyw_key",
    "zhyw_todo",
    "zhyw_search",
    "u8_exec",
    "u8_table",
    "memo",
    "mj_stats",
    "mj_in",
    "mj_search",
    "zhzx_situation",
    "zhzx_custody",
    "erp_production",
    "erp_lines",
    "tj_exam",
]
DESK_CARD_CAPABILITIES: dict[DeskCardId, tuple[str, ...]] = {
    "todo": ("work.list_assigned", "oa.list_pending_workflows"),
    "types": ("work.list_assigned", "oa.list_pending_workflows"),
    "tasks": ("work.list_sent",),
    "week": ("work.list_assigned", "work.list_series", "oa.list_pending_workflows"),
    "oa": ("oa.list_pending_workflows", "oa.list_pending_documents"),
    "done": ("work.list_completed",),
    "oa_read": ("oa.list_pending_documents",),
    "notices": ("oa.list_system_messages", "emobile.latest_notifications"),
    "apps": ("desk.list_applications",),
    "zhyw_custody": ("zhyw.get_summary", "zhyw.drilldown"),
    "zhyw_release": ("zhyw.get_summary", "zhyw.drilldown"),
    "zhyw_key": ("zhyw.get_summary", "zhyw.drilldown"),
    "zhyw_todo": ("zhyw.list_todos",),
    "zhyw_search": ("zhyw.search_inmates",),
    "u8_exec": ("u8.get_budget",),
    "u8_table": ("u8.get_budget",),
    "memo": ("desk.list_memos",),
    "mj_stats": ("menjin.get_stats", "menjin.list_gates"),
    "mj_in": ("menjin.get_in_prison", "menjin.list_gates"),
    "mj_search": ("menjin.search_access", "menjin.list_gates"),
    "zhzx_situation": ("zhzx.get_situation",),
    "zhzx_custody": ("zhzx.list_daily_reports", "zhzx.get_situation"),
    "erp_production": (
        "erp.list_depts",
        "erp.get_period", "erp.get_task_progress", "erp.get_duty", "erp.get_staff_counts",
    ),
    "erp_lines": (
        "erp.list_depts",
        "erp.list_line_progress", "erp.list_line_products",
        "erp.list_daily_progress", "erp.search_stage_targets",
    ),
    "tj_exam": (
        "tijian.get_stats",
        "tijian.get_event",
        "tijian.list_events",
        "tijian.list_registrations",
    ),
}
_CARD_ZHYW_METRICS: dict[DeskCardId, frozenset[str]] = {
    "zhyw_custody": frozenset({
        "zy", "zc", "jyrs", "jrsy", "bzy", "zy_jwjz", "zy_jwzy", "zy_ljtq", "zy_txljtq",
        "bzy_zyjwzx", "bzy_jhzs", "bzy_tt",
    }),
    "zhyw_release": frozenset({
        "sf_0", "sf_7", "sf_30", "sf_60", "sf_90", "sf_180", "sf_bysf", "sf_bywsf", "sf_xy",
    }),
    "zhyw_key": frozenset({
        "sfsd", "slzf", "se", "shei", "sfsq", "xjf", "gj", "sh", "wq", "zc_nan_wcn", "zc_nv_wcn",
    }),
}


class DeskChatContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1]
    card_id: DeskCardId
    memo_id: UUID | None = None
    metric: ZhywMetricKey | None = None
    gate_id: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$"
    )
    period: Literal["today", "7d", "month"] | None = None
    page: int | None = Field(default=None, ge=1, le=1000, strict=True)

    date: str | None = Field(default=None, pattern=ZHZX_DATE_PATTERN)
    dept: str | None = Field(default=None, min_length=1, max_length=32)
    event_id: int | None = Field(default=None, ge=1, le=_TIJIAN_MAX_SAFE_INT, strict=True)

    @model_validator(mode="after")
    def validate_card_controls(self) -> Self:
        if self.dept is not None and self.card_id not in {"erp_production", "erp_lines"}:
            raise ValueError("dept is not a control on this card")
        if self.date is not None and self.card_id not in {"zhzx_situation", "zhzx_custody"}:
            raise ValueError("date is not a control on this card")
        if self.event_id is not None and self.card_id != "tj_exam":
            raise ValueError("event_id is only available on the tj_exam card")
        if self.memo_id is not None and self.card_id != "memo":
            raise ValueError("memo_id is only available on the memo card")
        if self.metric is not None and self.metric not in _CARD_ZHYW_METRICS.get(self.card_id, ()):
            raise ValueError("metric is not a control on this card")
        if self.gate_id is not None and self.card_id not in {"mj_stats", "mj_in", "mj_search"}:
            raise ValueError("gate is not a control on this card")
        if self.period is not None and (
            self.card_id not in {"mj_stats", "mj_search"}
            or self.card_id == "mj_stats"
            and self.period == "7d"
        ):
            raise ValueError("period is not a control on this card")
        if self.page is not None and self.card_id not in {
            "oa_read",
            "zhyw_custody",
            "zhyw_release",
            "zhyw_key",
            "zhyw_todo",
            "zhyw_search",
            "u8_table",
            "mj_search",
        }:
            raise ValueError("page is not a control on this card")
        return self


def is_card_detail_action(
    card: DeskChatContext | None, capability: str, message: str,
) -> bool:
    """A card supplies a target only for an explicit request about that card."""
    if card is None:
        return False
    if capability == "zhyw.drilldown" and card.metric is None:
        return False
    match = re.fullmatch(
        r"(?:请|帮我|展开|查看|看|一下|列出|给我|查|显示|打开)*"
        r"(?:本项|这项|这个指标|当前卡片)?的?(?:个人|人员)?"
        r"(名单|明细|人员清单|记录|具体是谁|哪些人)(?:第\d+页)?[。！？?!]?",
        "".join(message.split()),
    )
    return match is not None and match[1] in exposure_for(capability).request_cues


@dataclass(frozen=True, slots=True)
class TurnExecutionPolicy:
    lane: Literal["ordinary_web", "dedicated_lane"] = "ordinary_web"
    decision_engine: Literal["legacy_sqa", "v2"] = "legacy_sqa"
    hard_readonly_experiment: bool = False

    @property
    def experiment_isolate_memory(self) -> bool:
        return self.hard_readonly_experiment


@dataclass(slots=True)
class ChatReadRequest:
    """Scope and reuse owned by one verified ordinary Chat request."""

    login: AuthenticatedSessionContext = field(repr=False)
    session_id: str
    revocations: SessionRevocationStorePort
    card_context: DeskChatContext | None = None
    progress: ChatTurnProgressPort | None = None
    card_capabilities: frozenset[str] = frozenset()
    continuations: SourceContinuationPort | None = None
    continuation: SourceContinuation | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    snapshots: dict[str, asyncio.Task[Any]] = field(default_factory=dict, repr=False)
    temporary: bool = False
    record_blocked: bool = False
    discovering: bool = False
    used_tijian: bool = False
    invalidated: bool = False
    selected_memo: DeskMemoItem | None = field(default=None, repr=False)
    receipt_id: str = field(default_factory=lambda: uuid4().hex, repr=False)
    continuation_reference: str | None = field(default=None, repr=False)
    consumed_continuation_reference: str | None = field(default=None, repr=False)
    original_message: str = field(default="", repr=False)
    im_broadcast_turn: bool = False
    pending_skill_records: list[RecordCall] = field(default_factory=list, repr=False)
    ephemeral_sensitive_values: set[str] = field(default_factory=set, repr=False)
    # None disables discovery. Only an authorized semantic ERP read can fill this snapshot.
    erp_departments: tuple[str, ...] | None = field(default=None, repr=False)
    policy: TurnExecutionPolicy | None = None
    progress_version: Literal[1, 2] = 1

    async def issue_continuation(
        self, continuation: SourceContinuation, binding_version: str, *, branch_id: str | None,
        action: Literal["next_page", "u8_verify"],
    ) -> str | None:
        if self.continuations is None or branch_id is None:
            return None
        engine = continuation.decision_engine
        if self.continuation is not None:
            engine = self.continuation.decision_engine
        elif self.policy is not None and self.policy.lane == "ordinary_web":
            engine = self.policy.decision_engine
        return await self.continuations.issue(
            self.login, self.session_id,
            continuation.model_copy(update={
                "request_id": self.receipt_id, "branch_id": branch_id, "action_kind": action,
                "decision_engine": engine,
            }),
            binding_version,
        )

    async def active(self) -> bool:
        if (
            self.invalidated
            or authenticated_session.get() != self.login
            or self.login.expires_at <= datetime.now(UTC)
        ):
            self.invalidated = True
            return False
        try:
            if await self.revocations.is_revoked(self.login.fingerprint):
                self.invalidated = True
        except SessionRevocationStoreError:
            self.invalidated = True
        return not self.invalidated

    async def emit(
        self,
        stage: ProgressStage,
        *,
        segment_id: str | None = None,
        branch_id: str | None = None,
        label: str | None = None,
        source: str | None = None,
        status: str | None = None,
        text: str | None = None,
        reset: bool = False,
    ) -> None:
        if self.progress is not None:
            if stage in {"computing", "checking"} and self.progress_version != 2:
                return
            if stage == "segment_released" and (self.temporary or self.progress_version != 2):
                return
            if stage == "streaming" and (
                self.progress_version != 1 or (self.temporary and (text or not reset))
            ):
                return
            await self.progress.emit_if_active(
                stage,
                segment_id=segment_id,
                branch_id=branch_id,
                label=label,
                source=source,
                status=status,
                text=text,
                reset=reset,
            )


chat_read_request: ContextVar[ChatReadRequest | None] = ContextVar(
    "chat_read_request", default=None
)


@dataclass(slots=True)
class WorkerReadScope:
    """Principal and read cache for one claimed background execution."""

    principal: Principal
    session_id: str
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    snapshots: dict[str, asyncio.Task[Any]] = field(default_factory=dict, repr=False)


worker_read_request: ContextVar[WorkerReadScope | None] = ContextVar(
    "worker_read_request", default=None
)


MENJIN_FLOW_CATEGORIES = ("人员", "车辆", "物品")
SOURCE_OBSERVED_TIME_LABEL = "数据时点"
SOURCE_READ_TIME_LABEL = "读取时间"

ZHYW_METRIC_LABELS: dict[ZhywMetricKey, str] = {
    "zc": "在册",
    "zc_nan": "在册男犯",
    "zc_nan_wcn": "在册男未成年",
    "zc_nv": "在册女犯",
    "zc_nv_wcn": "在册女未成年",
    "sh": "死缓",
    "wq": "无期",
    "slzf": "三类罪犯",
    "sfsd": "涉毒犯",
    "sfsq": "涉枪犯",
    "shei": "涉黑犯",
    "se": "涉恶犯",
    "xjf": "邪教犯",
    "gj": "外籍犯",
    "zy": "在押",
    "zy_gy": "关押",
    "zy_jwjz": "监外就诊",
    "zy_jwzy": "监外住院",
    "zy_ljtq": "离监探亲",
    "zy_txljtq": "特许离监探亲",
    "bzy": "不在押",
    "bzy_zyjwzx": "暂予监外执行",
    "bzy_jhzs": "解回再审",
    "bzy_tt": "脱逃",
    "jrsy": "今日收押",
    "jrsy_xsy": "今日新收押",
    "jrsy_ysdr": "今日余刑调入",
    "sf_180": "180天内预计释放",
    "sf_90": "90天内预计释放",
    "sf_60": "60天内预计释放",
    "sf_30": "30天内预计释放",
    "sf_7": "7天内预计释放",
    "sf_0": "今日预计释放",
    "sf_bysf": "本月已释",
    "sf_bywsf": "本月待释",
    "sf_xy": "下月预计释放",
    "jyrs": "寄押",
}


class SourceCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int | None = None
    page_size: int | None = None
    total: int | None = None
    raw_count: int | None = None
    distinct_count: int | None = None
    returned_count: int | None = None
    has_more: bool | None = None
    has_more_basis: str | None = None
    truncated: bool = False


class SourceAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "u8_verify",
        "bind_oa",
        "bind_zhyw",
        "bind_u8",
        "bind_zhzx",
        "connect_emobile",
        "clarify_scope",
        "next_page",
        "open_source",
    ]
    label: str
    reference: str | None = None
    destination: str | None = Field(default=None, exclude_if=lambda value: value is None)
    resource_id: str | None = Field(default=None, exclude_if=lambda value: value is None)


class SourceReadView(BaseModel):
    """Allowlisted fields from one current projection. Never the upstream payload."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    data: dict[str, Any] | None = None
    scope: dict[str, Any] = Field(default_factory=dict)
    observed_at: str | None = None
    read_at: str | None = None
    coverage: SourceCoverage | None = None
    actions: list[SourceAction] = Field(default_factory=list)
    stale: bool = False
    error_code: str | None = None


class SourceBranch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    target: str
    source: str
    capability_id: str | None
    capability_version: str | None
    status: SourceBranchStatus
    error_code: str | None = None
    summary: str
    scope: dict[str, Any] = Field(default_factory=dict)
    observed_at: str | None = None
    read_at: str | None = None
    data: dict[str, Any] | None = None
    coverage: SourceCoverage | None = None
    actions: list[SourceAction] = Field(default_factory=list)
    retention: SourceRetention = "normal"
    display_meta: dict[str, Any] | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False,
    )


class SourceClarification(BaseModel):
    """One current-login question, optionally attached to an original target."""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    question: str = Field(min_length=1, max_length=200)
    branch_id: str | None = Field(default=None, exclude_if=lambda value: value is None)


class MultiSourceResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["multi_source_result"] = "multi_source_result"
    version: Literal[1] = 1
    completion: Literal["complete", "partial", "none"]
    branches: list[SourceBranch]
    retention: SourceRetention
    sheet_fill_result: SheetFillResultPayload | None = Field(
        default=None, exclude_if=lambda v: v is None,
    )
    clarification: SourceClarification | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    confirmation_data: dict[str, Any] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


def source_branch_text(branch: SourceBranch) -> str:
    line = f"{branch.target}：{branch.summary}"
    timestamp = branch.observed_at or branch.read_at
    if timestamp is not None:
        label = (
            SOURCE_OBSERVED_TIME_LABEL if branch.observed_at is not None else SOURCE_READ_TIME_LABEL
        )
        return f"{line}（{label} {timestamp}）"
    return line


def source_display_data(value: Any) -> Any:
    """Keep display facts for model and history without live navigation handles."""
    if isinstance(value, dict):
        return {
            key: source_display_data(item) for key, item in value.items()
            if key not in {"notification_link", "download_url", "source_page_reference"}
        }
    if isinstance(value, list):
        return [source_display_data(item) for item in value]
    return value


def _personal_number_key(number: str) -> str:
    normalized = re.sub(r"[\s+-]", "", number).upper()
    return normalized[-11:] if len(normalized) == 13 else normalized


def _mask_personal_number(number: str) -> str:
    normalized = _personal_number_key(number)
    if len(normalized) == 11:
        return mask_phone(normalized)
    if len(normalized) == 15:
        return f"{normalized[:6]}*****{normalized[-4:]}"
    try:
        date(int(number[6:10]), int(number[10:12]), int(number[12:14]))
    except ValueError:
        return number
    checksum = sum(
        int(digit) * weight for digit, weight in zip(number[:17], _ID_WEIGHTS, strict=True)
    )
    if number[-1].upper() != _ID_CHECK_DIGITS[checksum % 11]:
        return number
    return f"{number[:6]}********{number[-4:]}"


def has_personal_number(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(
            has_personal_number(key) or has_personal_number(item) for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(has_personal_number(item) for item in value)
    return isinstance(value, (str, int)) and _PERSONAL_NUMBER.search(str(value)) is not None


def mask_personal_numbers(value: str) -> str:
    def mask(match: re.Match[str]) -> str:
        number = match[0]
        masked = _mask_personal_number(number)
        # Inputs matching the lookup pattern are sensitive even with an invalid checksum.
        return masked if masked != number else f"{number[:6]}********{number[-4:]}"

    return _PERSONAL_NUMBER.sub(mask, value)


def _redact_history_number(match: re.Match[str]) -> str:
    if match["business_label"] is not None:
        return match[0]
    return _mask_personal_number(match["number"])


def _redact_history_value(
    value: Any, legacy_redactions: dict[str, str] | None = None, *, key: str | None = None,
) -> Any:
    if isinstance(value, str):
        if legacy_redactions is not None:
            return _PERSONAL_NUMBER.sub(
                lambda match: legacy_redactions.get(_personal_number_key(match[0]), match[0]),
                value,
            )
        return _HISTORY_NUMBER.sub(_redact_history_number, value)
    if isinstance(value, dict):
        return {
            item_key: _redact_history_value(item, legacy_redactions, key=item_key)
            for item_key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_history_value(item, legacy_redactions) for item in value]
    if type(value) is int and key not in _HISTORY_BUSINESS_NUMBER_KEYS:
        number = str(value)
        if _PERSONAL_NUMBER.fullmatch(number) is not None:
            if legacy_redactions is not None:
                return legacy_redactions.get(_personal_number_key(number), value)
            redacted = _mask_personal_number(number)
            if redacted != number:
                return redacted
    return value


_IM_BROADCAST_REQUEST = "IM 群发请求"
_IM_BROADCAST_PENDING = "IM 群发待补充确认"
_IM_BROADCAST_PROPOSED = "已生成 IM 群发确认卡，请在原页面核对。"


def is_im_broadcast_history_placeholder(question: str, answer: str) -> bool:
    return question == _IM_BROADCAST_REQUEST and answer in (
        _IM_BROADCAST_PENDING, _IM_BROADCAST_PROPOSED,
    )


def history_projection(
    message: str,
    result: ResponseEnvelope,
    *,
    temporary: bool,
    tijian_context: bool = False,
    im_broadcast_turn: bool = False,
) -> tuple[str, ResponseEnvelope]:
    proposal = (result.data or {}).get("im_broadcast_proposal")
    if proposal is not None or im_broadcast_turn:
        stored = None
        notice = _IM_BROADCAST_PENDING
        if proposal is not None:
            count = len(proposal.get("recipients", [])) + len(
                proposal.get("resolved_recipients", [])
            )
            stored = {"im_broadcast_summary": {"recipient_count": count}}
            notice = _IM_BROADCAST_PROPOSED
        return _IM_BROADCAST_REQUEST, result.model_copy(update={
            "message": notice, "fallback_text": notice, "data": stored, "trace_summary": None,
            "ui": UIComponent(component_type="none"),
        })
    projected = (
        MultiSourceResult.model_validate(result.data)
        if result.data and result.data.get("kind") == "multi_source_result" else None
    )
    data = None
    summary = "本轮含仅临时展示的来源，受限内容未保存。"
    if projected is not None:
        clarification = projected.clarification
        restricted_ids = {
            branch.id for branch in projected.branches
            if branch.retention == "temporary"
            or (branch.capability_id is not None
                and source_retention(branch.capability_id) == "temporary")
            or (clarification is not None and clarification.branch_id == branch.id)
        }
        temporary = (
            temporary or projected.retention == "temporary" or clarification is not None
            or bool(restricted_ids)
        )
        if temporary:
            # Rebuild only independently delivered summaries. The original card, its
            # metadata and the response shell can all contain the private question.
            def history_time(value: str | None) -> str | None:
                if value is None or not re.fullmatch(r"[0-9T Z:+.\-]+", value):
                    return None
                try:
                    datetime.fromisoformat(value)
                except ValueError:
                    return None
                return value

            # Even a completed sibling can echo private names in its summary or target.
            local_summaries = {
                "menjin.get_stats", "menjin.get_in_prison", "menjin.list_gates",
                "zhzx.get_situation", "zhzx.get_duty_roster", "zhzx.list_duty_logs",
                "zhzx.list_supervision", "zhzx.list_hazards", "zhzx.list_reports",
                "zhyw.get_summary", "zhyw.list_todos", "tijian.list_events",
                "erp.list_depts", "oa.list_pending_documents", "desk.list_memos",
                "work.list_assigned", "work.list_sent", "work.list_series",
                "work.list_completed", "u8.get_budget", "zhzx.list_daily_reports",
            }
            oa_titles = {
                "oa.list_pending_workflows": "OA 待办事宜",
                "oa.list_system_messages": "OA 系统消息",
            }
            branches: list[SourceBranch] = []
            for branch in projected.branches:
                capability = branch.capability_id
                if (
                    branch.id in restricted_ids or branch.status != "completed"
                    or branch.error_code is not None or capability is None
                    or COMPOSITE_READ_SOURCES.get(capability) != branch.source
                    or capability not in local_summaries and capability not in oa_titles
                ):
                    continue
                safe_summary = "来源查询已完成。"
                coverage = branch.coverage
                if coverage is not None:
                    if coverage.total is not None and coverage.total >= 0:
                        safe_summary = f"来源共 {coverage.total} 条"
                    elif coverage.returned_count is not None and coverage.returned_count >= 0:
                        safe_summary = f"本次返回 {coverage.returned_count} 条"
                definition = LOCAL_READS.get(capability)
                branches.append(SourceBranch(
                    id=f"b{len(branches) + 1}",
                    target=definition.spec.name if definition else oa_titles[capability],
                    source=branch.source,
                    capability_id=capability,
                    capability_version=definition.spec.version if definition is not None else None,
                    status="completed",
                    summary=mask_personal_numbers(safe_summary),
                    observed_at=history_time(branch.observed_at),
                    read_at=history_time(branch.read_at),
                ))
            if branches:
                summary = "\n".join([summary, *(source_branch_text(branch) for branch in branches)])
            data = MultiSourceResult(
                completion="partial" if branches else "none",
                retention="temporary",
                branches=branches,
            ).model_dump(mode="json")
        else:
            branches = [
                branch.model_copy(update={
                    "data": source_display_data(branch.data),
                    "actions": [
                        action.model_copy(update={"reference": None, "resource_id": None})
                        if action.destination in {
                            "emobile_attachment", "zulip_attachment", "file_download",
                        }
                        else action.model_copy(update={"reference": None})
                        for action in branch.actions
                    ],
                })
                for branch in projected.branches
            ]
            data = projected.model_copy(update={"branches": branches}).model_dump(mode="json")
    if temporary:
        # Preserve the lookup masking applied to retained branches of temporary turns.
        redactions: dict[str, str] = {}
        if (
            tijian_context or "体检" in message
            or (
                projected is not None
                and any(branch.source == "tijian" for branch in projected.branches)
            )
        ):
            redactions = {
                _personal_number_key(number): mask_personal_numbers(number)
                for number in _PERSONAL_NUMBER.findall(message)
            }
        if redactions:
            summary = _redact_history_value(summary, redactions)
        return "受限来源查询", result.model_copy(update={
            "message": summary,
            "fallback_text": summary,
            "data": _redact_history_value(data, redactions) if redactions else data,
            "trace_summary": None,
            "ui": UIComponent(component_type="none"),
        })
    if projected is None:
        data = result.data
    return _HISTORY_NUMBER.sub(_redact_history_number, message), result.model_copy(update={
        "message": _redact_history_value(result.message),
        "fallback_text": _redact_history_value(result.fallback_text),
        "data": _redact_history_value(data),
    })


@dataclass(frozen=True, slots=True)
class SourceReadDefinition:
    spec: CapabilitySpec
    source: str
    retention: SourceRetention = "normal"


_PAGE = {"type": "integer", "minimum": 1, "maximum": 1000}
_PAGE_SIZE = {"type": "integer", "minimum": 1, "maximum": 50}
_PAGE_ARGUMENTS = {"page": _PAGE, "page_size": _PAGE_SIZE}
_GATE_ARGUMENTS = {
    "gate_id": {"type": "string", "minLength": 1, "maxLength": 64},
    "gate_name": {"type": "string", "minLength": 1, "maxLength": 64},
    "all_gates": {"type": "boolean", "description": "明确要求全部门岗时传 true"},
}
_METRIC_ARGUMENT = {"type": "string", "enum": list(get_args(ZhywMetricKey))}
_NAME_ARGUMENT = {"type": "string", "minLength": 1, "maxLength": 80, "pattern": r"\S"}


def _read(
    capability_id: str,
    name: str,
    description: str,
    *,
    source: str,
    target: CapabilityTargetSystem | None,
    properties: dict[str, Any] | None = None,
    required: tuple[str, ...] = (),
    retention: SourceRetention = "normal",
) -> SourceReadDefinition:
    inputs = {
        "type": "object",
        "properties": properties or {},
        "required": list(required),
        "additionalProperties": False,
    }
    outputs = SourceReadView.model_json_schema()
    return SourceReadDefinition(
        CapabilitySpec(
            capability_id=capability_id,
            name=name,
            type="query",
            intent_tags=[capability_id],
            input_schema=inputs,
            output_schema=outputs,
            input_schema_digest=canonical_schema_digest(inputs),
            output_schema_digest=canonical_schema_digest(outputs),
            risk_level="low",
            owner="eternalai-platform",
            version="1.0.0",
            status="active",
            short_description=description,
            target_system=target,
            execution_identity=(
                "system_scope"
                if target == "menjin" or source in {"erp", "tijian"}
                else "user_delegated"
            ),
            binding_required=target in {"oa", "zhyw", "u8", "zhzx"} or source == "emobile",
        ),
        source,
        retention,
    )


_ID = {"type": "string", "minLength": 1, "maxLength": 96, "pattern": "^[A-Za-z0-9_-]+$"}
_UUID = {
    "type": "string",
    "pattern": "^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$",
}
_HISTORY_ID = {
    "type": "string", "minLength": 1, "maxLength": 256,
    "pattern": rf"^(?:sid_v1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|{_UUID['pattern'][1:-1]})$",
}
_TEXT = {"type": "string", "minLength": 1, "maxLength": 300, "pattern": r"\S"}
_CURSOR = {"type": "string", "minLength": 1, "maxLength": 2048}
_LIMIT = {"type": "integer", "minimum": 1, "maximum": 30}
_ACTION_DESTINATIONS = {
    "assign_work", "change_work_status", "edit_work_remark", "manage_work_attachment",
    "manage_work_series", "create_memo", "edit_memo", "complete_memo", "remove_memo",
    "prepare_delivery", "confirm_delivery", "verify_delivery", "publish_artifact",
    "manage_memory", "manage_history", "manage_preferences", "manage_skill",
    "manage_assistant", "send_message",
}


def _platform_read(
    capability_id: str,
    label: str,
    description: str,
    properties: dict[str, Any] | None = None,
    *,
    required: tuple[str, ...] = (),
    retention: SourceRetention = "normal",
) -> SourceReadDefinition:
    return _read(
        capability_id, label, description, target=None,
        source=capability_id.split(".", 1)[0], properties=properties,
        required=required, retention=retention,
    )


PLATFORM_READS = (
    _platform_read(
        "work.item_detail", "工作事项详情", "查看本人有权事项、期限和当前可用办理动作。",
        {"work_object_id": _ID, "query": _TEXT},
    ),
    _platform_read(
        "work.item_history", "事项流转和备注", "读取指定事项的事件、当前备注与备注历史。",
        {"work_object_id": _ID, "query": _TEXT, "limit": _LIMIT, "cursor": _CURSOR,
         "after_version": {"type": "integer", "minimum": 0},
         "view": {"type": "string", "enum": ["events", "remark", "remark_history"]}},
    ),
    _platform_read(
        "work.item_attachments", "事项附件", "查看指定获准事项的附件元数据和下载入口。",
        {"work_object_id": _ID, "query": _TEXT},
    ),
    _platform_read(
        "work.series_history", "周期事项历史", "查询本人周期安排的变更和已发生事项。",
        {"series_id": _UUID, "limit": _LIMIT, "cursor": _CURSOR,
         "view": {"type": "string", "enum": ["history", "occurrences"]}},
        required=("series_id",),
    ),
    _platform_read(
        "directory.dispatch_candidates", "任务交办候选", "按本人交办权限查询可选部门、监区和人员。",
        {"kind": {"type": "string", "enum": ["department", "person", "prison_area"]},
         "query": _TEXT, "department_id": _ID, "cursor": _CURSOR, "limit": _LIMIT},
        required=("kind",),
    ),
    _platform_read(
        "directory.snapshot_status", "组织目录快照", "已配置租户的目录版本、取数时间和新鲜度。",
    ),
    _platform_read(
        "directory.dispatch_leaders", "交办领导名册", "按现有管理权限查询交办领导名单。",
    ),
    _platform_read(
        "identity.self_profile", "本人组织和资料", "本人单位、科室、OA资料状态和头像可用性。",
    ),
    _platform_read(
        "identity.bindings", "本人连接绑定状态", "查看本人账号及浏览器绑定状态。",
        {"target": {"type": "string", "enum": ["oa", "u8", "zhyw", "browser"]}},
    ),
    _platform_read(
        "delivery.records", "IM 送核记录", "查看本人发起或收到的送核及核实结果。",
        {"delivery_id": _UUID, "limit": _LIMIT},
    ),
    _platform_read(
        "delivery.recipients", "送核候选接收人", "查看原送核服务当前允许的接收人。",
    ),
    _platform_read(
        "browser_runs.current", "浏览器任务状态", "读取本人当前对话的指定浏览器任务和值守状态。",
        {"task_id": _ID, "run_id": _ID}, required=("task_id", "run_id"),
    ),
    _platform_read(
        "browser_runs.artifacts", "浏览器任务产物", "查看指定本人浏览器运行的获准产物。",
        {"task_id": _ID, "run_id": _ID}, required=("task_id", "run_id"),
    ),
    _platform_read(
        "files.chat_artifacts", "当前对话文件", "查看已选或有引用的本会话文件，继续访问原件。",
        {"artifact_id": _UUID},
    ),
    _platform_read(
        "files.sheet_intake", "对话表格结构", "查看当前附件的表名、尺寸及允许的首行列名。",
        {"artifact_id": _UUID},
    ),
    _platform_read(
        "files.jobs_status", "我的后台任务", "本人后台任务及已生成报表的状态、行数和下载入口。",
        {"job_id": _UUID, "limit": _LIMIT, "reports_only": {"type": "boolean"}},
    ),
    _platform_read(
        "history.conversations", "本人对话历史", "查看本人的历史会话或已保存的指定会话内容。",
        {
            "conversation_id": _HISTORY_ID,
            "limit": _LIMIT,
            "cursor": {"type": "string", "minLength": 1, "maxLength": 128},
        },
    ),
    _platform_read(
        "history.memories", "本人记忆", "按类别查看本人的已保存记忆。",
        {"category": _TEXT, "limit": _LIMIT},
    ),
    _platform_read(
        "history.preferences", "本人工作台偏好", "读取本人的工作台布局和外观设置。",
    ),
    _platform_read(
        "knowledge.fixed_documents", "固定文档查阅", "按有权资料回答指定制度问题并给出核验出处。",
        {"question": _TEXT}, required=("question",),
    ),
    _platform_read(
        "knowledge.basic_terms", "基础业务术语", "查业务术语、适用限制或规范名称。",
        {"question": _TEXT}, required=("question",),
    ),
    _platform_read(
        "knowledge.assistant_material", "已授权个人助手资料", "按当前读者有效授权查看发布资料。",
        {"agent_id": _UUID, "question": _TEXT}, retention="temporary",
    ),
    _platform_read(
        "history.my_skills", "我的已保存功能", "查看本人已发布功能、版本及启用状态。",
    ),
    _platform_read(
        "platform.action_entry", "在原页面办理", "定位已有安全操作入口，仍由原表单和确认规则办理。",
        {"operation": {"type": "string", "enum": sorted(_ACTION_DESTINATIONS)},
         "resource_id": _ID},
        required=("operation",),
    ),
)


_ZULIP_SCOPE = {
    "channel_id": {"type": "integer", "minimum": 1, "maximum": 2147483647},
    "topic": _TEXT,
    "peer_ids": {
        "type": "array", "minItems": 1, "maxItems": 20,
        "items": {"type": "integer", "minimum": 1, "maximum": 2147483647},
    },
}
_IM_CURSOR = {"type": "string", "pattern": r"^[0-9]{1,20}$"}
_EMOBILE_TARGET = {
    "target_id": {"type": "string", "minLength": 1, "maxLength": 256},
    "is_group": {"type": "boolean"},
    "cursor": _IM_CURSOR,
}

INTEGRATION_READS = (
    _platform_read(
        "zulip.conversations", "Zulip 本人会话和话题",
        "列出本人近期可见会话，或列出指定频道当前话题。",
        {"channel_id": _ZULIP_SCOPE["channel_id"], "limit": _LIMIT, "cursor": _IM_CURSOR},
    ),
    _platform_read(
        "zulip.history", "Zulip 会话历史与搜索",
        "在本人可见的指定频道话题或私聊参与者范围内读取或搜索消息。选一种范围。",
        {
            **_ZULIP_SCOPE, "target_name": _TEXT, "query": _TEXT,
            "cursor": _IM_CURSOR, "limit": _LIMIT,
        },
        retention="temporary",
    ),
    _platform_read(
        "zulip.attachments", "Zulip 会话附件",
        "查找指定频道话题或私聊本人可见的附件，打开前由原文件服务再次验证。",
        {
            **_ZULIP_SCOPE, "query": _TEXT, "limit": _LIMIT,
            "cursor": {"type": "string", "pattern": r"^[0-9]{1,20}(?::[0-9]{1,20}:[0-9]{1,7})?$"},
        },
    ),
    _platform_read(
        "emobile.conversations", "E-Mobile 本人会话", "读取已连接的本人可见会话。",
        {"cursor": _IM_CURSOR},
    ),
    _platform_read(
        "emobile.contacts", "E-Mobile 联系人与群", "按名称搜索本人可见的联系人及群。",
        {"query": _TEXT}, required=("query",),
    ),
    _platform_read(
        "emobile.history", "E-Mobile 会话历史和页内搜索",
        "对已可见的指定会话读取一页，按需匹配页内正文。",
        {**_EMOBILE_TARGET, "target_name": _TEXT, "query": _TEXT}, retention="temporary",
    ),
    _platform_read(
        "emobile.notification_history", "E-Mobile 通知历史与卡片",
        "读取已可见的指定应用通知及原通知卡片。可按消息编号查看当前页内详情。",
        {
            "target_id": _EMOBILE_TARGET["target_id"], "target_name": _TEXT,
            "cursor": _IM_CURSOR, "message_id": _ID,
        },
    ),
    _platform_read(
        "emobile.attachments", "E-Mobile 会话附件",
        "在已可见的指定会话读取一页附件资料，由原文件服务验证后打开。",
        _EMOBILE_TARGET, required=("target_id", "is_group"),
    ),
    _platform_read(
        "mcp_status.connections", "业务 MCP 本人连接",
        "查看本人连接状态和本环境实际装配的服务。",
    ),
    _platform_read(
        "mcp_status.operations", "业务 MCP 本人操作记录",
        "读取本人已授权的受控操作状态，或查看一个操作的原办理入口。",
        {"operation_id": _ID},
    ),
)

_ZHZX_DATE = {"type": "string", "pattern": ZHZX_DATE_PATTERN}
_ZHZX_DATE_RANGE = {"date_from": _ZHZX_DATE, "date_to": _ZHZX_DATE}
_ZHZX_YEAR = {"type": "integer", "minimum": 1, "maximum": 9999}
_ZHZX_PAGE = {
    "page": _PAGE, "page_size": {"type": "integer", "minimum": 1, "maximum": 200},
}
_TIJIAN_ID = {"type": "integer", "minimum": 1, "maximum": _TIJIAN_MAX_SAFE_INT}

_ERP_DEPT = {
    "dept": {"type": "string", "minLength": 1, "maxLength": 32, "description": "分公司名称"},
}
_ERP_DATE = {"type": "string", "pattern": ERP_DATE_PATTERN, "description": "公历日期 YYYY-MM-DD"}
_ERP_MONTH = {**_ERP_DATE, "description": "ERP 有效月份的月首日期"}
_ERP_DATE_RANGE = {"date_from": _ERP_DATE, "date_to": _ERP_DATE}
_ERP_LINE = {
    "line_name": {"type": "string", "minLength": 1, "maxLength": 50, "description": "产线名称"},
}
_ERP_SCOPE = {"scope": {
    "type": "string", "enum": ["posted", "all_valid"],
    "description": "posted 只含已过账，all_valid 含全部有效入库，默认 all_valid",
}}
_ERP_READS = (
    _platform_read(
        "erp.list_depts", "ERP 分公司目录", "查询可用分公司和车间，查全厂前先查目录。",
    ),
    _platform_read(
        "erp.get_period", "ERP 生产统计期间", "查询有效月、计划与实际出工天数和周一至周日统计周。",
        {**_ERP_DEPT, "as_of_date": _ERP_DATE},
    ),
    _platform_read(
        "erp.get_task_progress", "ERP 月周任务和产值",
        "查询任务、月周产值、完成率、人均产值及同期对比。",
        {**_ERP_DEPT, "as_of_date": _ERP_DATE, "effective_month": _ERP_MONTH},
    ),
    _platform_read(
        "erp.get_output_total", "ERP 区间产值和对比",
        "按日期区间或有效月统计产值，可指定同口径的对比区间。",
        {
            **_ERP_DEPT, **_ERP_DATE_RANGE, **_ERP_LINE, **_ERP_SCOPE,
            "effective_month": _ERP_MONTH, "compare_date_from": _ERP_DATE,
            "compare_date_to": _ERP_DATE, "compare_effective_month": _ERP_MONTH,
        },
    ),
    _platform_read(
        "erp.list_daily_progress", "ERP 逐日达标进度",
        "按工作日历查逐日产值和达标情况，含半天班和零入库日。",
        {
            **_ERP_DEPT, **_ERP_DATE_RANGE, **_PAGE_ARGUMENTS,
            "planned_only": {"type": "boolean", "description": "仅列计划工作日"},
            "target_tier": {"type": "string", "enum": ["ensure", "strive", "stretch"],
                            "description": "筛选未达标的目标档，默认力争"},
            "only_unmet": {"type": "boolean", "description": "只列已结算且明确未达指定档的日期"},
        },
    ),
    _platform_read(
        "erp.list_line_progress", "ERP 产线进度",
        "查产线产值、人数、月目标、人均预测、负责人及产品构成。",
        {
            **_ERP_DEPT, **_ERP_LINE, **_PAGE_ARGUMENTS, "effective_month": _ERP_MONTH,
            "as_of_date": _ERP_DATE,
        },
    ),
    _platform_read(
        "erp.list_line_products", "ERP 产线产品构成",
        "查产线内客户和产品的产值及其占全线产值的比例。",
        {
            **_ERP_DEPT, **_ERP_LINE, **_ERP_DATE_RANGE, **_ERP_SCOPE, **_PAGE_ARGUMENTS,
            "effective_month": _ERP_MONTH,
            "product_keyword": {**_TEXT, "description": "产品简称关键词"},
            "customer_keyword": {**_TEXT, "description": "客户简称关键词"},
        },
    ),
    _platform_read(
        "erp.search_stage_targets", "ERP 挂牌目标与整改",
        "按编号、创建日期或关键词查活跃挂牌，关键词覆盖历史整改对策。",
        {
            **_ERP_DEPT, **_ERP_DATE_RANGE, **_PAGE_ARGUMENTS,
            "keyword": {**_TEXT, "description": "挂牌或整改内容关键词"},
            "target_id": {"type": "integer", "minimum": 1, "maximum": 2147483647},
            "measure_days": {"type": "integer", "minimum": 0, "maximum": 366,
                             "description": "附带近期对策的天数，默认七天"},
        },
    ),
    _platform_read(
        "erp.get_duty", "ERP 值班与分管劳务",
        "查指定日期的值班领导和分管劳务副职，默认允许回退至前一日。",
        {
            **_ERP_DEPT, "date": _ERP_DATE,
            "mode": {"type": "string", "enum": ["today", "yesterday_fallback"]},
        },
    ),
    _platform_read(
        "erp.get_staff_counts", "ERP 员工分布",
        "查最新一期在册、开工、住院、外出、值班、辅岗和新员工人数。",
        _ERP_DEPT,
    ),
)

LOCAL_READS = {
    item.spec.capability_id: item
    for item in (
        *_ERP_READS,
        _read(
            "oa.list_pending_documents",
            "OA 待阅公文",
            "本人待阅公文总数、当前页与拟稿信息。",
            source="oa",
            target="oa",
            properties={"page": _PAGE},
        ),
        _read(
            "zhyw.get_summary",
            "综合业务押犯态势",
            "在押、在册、寄押、重点类别和释放预警人数。",
            source="zhyw",
            target="zhyw",
            properties={"metric_key": _METRIC_ARGUMENT},
        ),
        _read(
            "zhyw.list_todos",
            "综合业务待办",
            "本人综合业务待办流程、总数及分页。",
            source="zhyw",
            target="zhyw",
            properties=_PAGE_ARGUMENTS,
        ),
        _read(
            "zhyw.search_inmates",
            "综合业务人员查询",
            "按姓名或业务编号查询本人范围内的人员。",
            source="zhyw",
            target="zhyw",
            properties={"query": _NAME_ARGUMENT, "page": _PAGE},
            required=("query",),
            retention="temporary",
        ),
        _read(
            "zhyw.drilldown",
            "综合业务指标下钻",
            "展开在押、寄押、分类或释放指标的人员名单。",
            source="zhyw",
            target="zhyw",
            properties={**_PAGE_ARGUMENTS, "metric_key": _METRIC_ARGUMENT},
            required=("metric_key",),
            retention="temporary",
        ),
        _read(
            "menjin.list_gates",
            "智能门禁门岗",
            "读取当前试点可见的门岗名称和分组。",
            source="menjin",
            target="menjin",
        ),
        _read(
            "menjin.get_stats",
            "智能门禁期间进出统计",
            f"今天或本月的{'、'.join(MENJIN_FLOW_CATEGORIES[:-1])}和"
            f"{MENJIN_FLOW_CATEGORIES[-1]}进出人次。",
            source="menjin",
            target="menjin",
            properties={
                **_GATE_ARGUMENTS,
                "period": {"type": "string", "enum": ["today", "month"]},
            },
        ),
        _read(
            "menjin.get_in_prison",
            "智能门禁当前在内",
            "门岗当前在内的外来人员、内部人员和车辆。",
            source="menjin",
            target="menjin",
            properties=_GATE_ARGUMENTS,
        ),
        _read(
            "menjin.search_access",
            "智能门禁人员进出记录",
            "单人用 name，多人用 names（最多 50 人），查今日、近七天或本月进出记录。",
            source="menjin",
            target="menjin",
            properties={
                **_GATE_ARGUMENTS,
                **_PAGE_ARGUMENTS,
                "name": _NAME_ARGUMENT,
                "names": {"type": "array", "items": _NAME_ARGUMENT, "minItems": 1, "maxItems": 50},
                "range": {"type": "string", "enum": ["today", "7d", "month"]},
            },
        ),
        _read(
            "zhzx.get_situation",
            "指挥中心监管态势",
            "指定日期或今天的在册在押、指挥长、值班长、警力和各单位主班领导姓名。",
            source="zhzx", target="zhzx",
            properties={"date": _ZHZX_DATE},
        ),
        _read(
            "zhzx.list_daily_reports",
            "指挥中心数据日报",
            "按日期、单位和层级查日报，日期区间返回按日去重的在册与实际在押人数。",
            source="zhzx", target="zhzx",
            properties={
                **_ZHZX_PAGE, **_ZHZX_DATE_RANGE, "date": _ZHZX_DATE,
                "unit": _TEXT, "period": _TEXT,
                "row_level": {"type": "string", "enum": ["district", "prison"]},
            },
        ),
        _read(
            "zhzx.get_duty_roster",
            "指挥中心月度值班表",
            "查某月或某日的指挥长、带班领导和值班人员。",
            source="zhzx", target="zhzx",
            properties={
                "year": _ZHZX_YEAR, "month": {"type": "integer", "minimum": 1, "maximum": 12},
                "prison": _TEXT, "date": _ZHZX_DATE,
            },
        ),
        _read(
            "zhzx.list_duty_logs",
            "指挥中心值班日志",
            "按值班开始日期查账号可见的监区值班日志。",
            source="zhzx", target="zhzx",
            properties={**_ZHZX_PAGE, **_ZHZX_DATE_RANGE},
        ),
        _read(
            "zhzx.list_supervision",
            "指挥中心督察督导",
            "按日期、整改状态、审批状态和单位查督察督导记录。",
            source="zhzx", target="zhzx",
            properties={
                **_ZHZX_PAGE, **_ZHZX_DATE_RANGE, "status": _TEXT, "unit": _TEXT,
                "approval_status": {
                    "type": "string", "enum": ["auto", "approved", "pending", "rejected"],
                },
            },
        ),
        _read(
            "zhzx.list_hazards",
            "指挥中心问题隐患",
            "按年份、销号状态和责任单位查隐患清单。",
            source="zhzx", target="zhzx",
            properties={
                **_ZHZX_PAGE, "year": _ZHZX_YEAR, "responsible_unit": _TEXT,
                "is_closed": {"type": "string", "enum": ["是", "否"]},
            },
        ),
        _read(
            "zhzx.list_reports",
            "指挥中心协调处置报表",
            "按日期和处置状态查协调报表。",
            source="zhzx", target="zhzx",
            properties={**_ZHZX_PAGE, **_ZHZX_DATE_RANGE, "status": _TEXT},
        ),
        _read(
            "u8.get_budget",
            "U8 预算执行",
            "本账套预算总览、月度走势、指标排名和表合计。",
            source="u8",
            target="u8",
            properties={
                **_PAGE_ARGUMENTS,
                "view": {"type": "string", "enum": ["summary", "months", "rows", "total", "all"]},
                "order_by": {
                    "type": "string",
                    "enum": ["budget_amount", "exec_amount", "remaining_amount", "exec_rate"],
                },
                "descending": {"type": "boolean"},
                "fiscal_year": {"type": "string", "pattern": "^[0-9]{4}$"},
            },
        ),
        _read(
            "desk.list_memos",
            "我的备忘录",
            "按完成状态和标签查看本人的案头备忘。",
            source="desk",
            target=None,
            properties={"done": {"type": "boolean"}, "tag": {"type": "string", "maxLength": 20}},
        ),
        _read(
            "desk.list_applications",
            "常用应用与绑定状态",
            "查看系统入口是否可用及本人绑定状态。",
            source="desk",
            target=None,
        ),
        _read(
            "work.list_assigned",
            "工作台到期与待办分类",
            "今日、超期、明天、未来七天及办理方式统计。",
            source="work",
            target=None,
        ),
        _read(
            "work.list_sent",
            "我交办的事项",
            "查看本人交办未办结事项、承办进度及截止时间。",
            source="work",
            target=None,
        ),
        _read(
            "work.list_completed",
            "工作台近三十天办结",
            "显示已办结的内部事项及按期办结分母。",
            source="work",
            target=None,
        ),
        _read(
            "work.list_series",
            "周期事项",
            "查看本人可见的周期计划与下次到期时间。",
            source="work",
            target=None,
            properties={"cursor": _CURSOR},
        ),
        _read(
            "emobile.latest_notifications",
            "E-Mobile 最新通知",
            "读取旧版 IM 应用通知的最新摘要。",
            source="emobile",
            target=None,
            properties={"cursor": _IM_CURSOR},
        ),
        _read(
            "tijian.list_events",
            "职工体检活动列表",
            "按状态查看全部体检活动及各活动总名额、已报和剩余名额。",
            source="tijian",
            target=None,
            properties={"status": {"type": "string", "enum": ["draft", "published", "closed"]}},
        ),
        _read(
            "tijian.get_event",
            "职工体检活动与机构名额",
            "当前已发布或指定体检活动详情、起止时间及各机构地址、备注和剩余名额。",
            source="tijian",
            target=None,
            properties={"event_id": _TIJIAN_ID},
        ),
        _read(
            "tijian.get_stats",
            "职工体检汇总统计",
            "体检活动总名额、已报名、剩余、今日新增及机构、部门、性别、年龄、每日和交叉统计。",
            source="tijian",
            target=None,
            properties={"event_id": _TIJIAN_ID},
        ),
        _read(
            "tijian.list_registrations",
            "职工体检报名名单查询",
            "按姓名、手机号、身份证、部门、机构或性别分页查体检报名名单。",
            source="tijian",
            target=None,
            properties={
                "event_id": _TIJIAN_ID,
                "institution_id": _TIJIAN_ID,
                "institution_name": _TEXT,
                "department_name": _TEXT,
                "gender": {"type": "string", "enum": ["男", "女"]},
                "keyword": _TEXT,
                "page": _TIJIAN_ID,
                "page_size": _TIJIAN_ID,
            },
        ),
        *PLATFORM_READS,
        *INTEGRATION_READS,
    )
}


# The registered capability schemas stay pinned to the existing gateway contract.
# These are the fields emitted by the source adapters and the work desk reader.
_STRING = {"type": "string"}
_INTEGER = {"type": "integer"}
_ZHZX_RAW_COUNT = {"type": ["integer", "string", "null"]}
_NUMBER = {"type": "number"}
_BOOLEAN = {"type": "boolean"}


def _object_schema(optional: tuple[str, ...] = (), /, **properties: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": [key for key in properties if key not in optional],
        "additionalProperties": False,
    }


def _array_schema(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": items}


def _nullable_schema(value: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [value, {"type": "null"}]}


def _model_schema(
    model: type[BaseModel], *, include: frozenset[str] | None = None,
    exclude: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    schema = model.model_json_schema(mode="serialization")
    properties = schema["properties"]
    names = (properties.keys() if include is None else include) - exclude
    schema["properties"] = {key: value for key, value in properties.items() if key in names}
    # The adapters serialize these model fields including their defaults.
    schema["required"] = list(schema["properties"])
    schema["additionalProperties"] = False
    for definition in schema.get("$defs", {}).values():
        if definition.get("type") == "object":
            definition["required"] = list(definition["properties"])
            definition["additionalProperties"] = False
    return schema


def _items_schema(item: dict[str, Any]) -> dict[str, Any]:
    return _object_schema(items=_array_schema(item))


_ERP_VIEW_FIELDS = frozenset({"status", "dept", "synced_at", "message", "business_date"})
_MENJIN_VIEW_FIELDS = frozenset({"status", "message", "synced_at", "gate_id"})
_ZHZX_SITUATION_SCHEMA = _model_schema(
    ZhzxSituationResult, exclude=frozenset({"status", "synced_at", "portal_url"}),
)
_ZHZX_SITUATION_SCHEMA["properties"]["unit_leader_names"] = {
    **_array_schema(_STRING), "title": "各单位主班领导",
}
_ZHZX_SITUATION_SCHEMA["required"].append("unit_leader_names")
_ZHZX_DAILY_ROW = _object_schema(
    (
        "prison", "unit", "row_level", "period", "在册", "实际在押",
        "registered", "actual_custody", "police_count",
        "duty_leader", "duty_police", "reserve_police",
    ),
    date=_STRING, prison=_nullable_schema(_STRING), unit=_nullable_schema(_STRING),
    row_level=_nullable_schema(_STRING), period=_nullable_schema(_STRING),
    在册=_ZHZX_RAW_COUNT, 实际在押=_ZHZX_RAW_COUNT,
    registered=_ZHZX_RAW_COUNT, actual_custody=_ZHZX_RAW_COUNT, police_count=_ZHZX_RAW_COUNT,
    duty_leader=_nullable_schema(_STRING), duty_police=_ZHZX_RAW_COUNT,
    reserve_police=_ZHZX_RAW_COUNT,
)
_ZHZX_ROSTER_ROW = _object_schema(
    ("commander", "leaders", "officers"),
    date=_STRING, commander=_nullable_schema(_STRING), leaders=_array_schema(_STRING),
    officers=_array_schema(_STRING),
)
_MENJIN_ACCESS_ITEM = _model_schema(
    MenjinAccessRecordItem,
    include=frozenset({
        "name", "type_label", "org_name", "in_time", "in_gate", "out_time", "out_gate", "staying",
        "duration_minutes", "person_num",
    }),
)
_ZHYW_PEOPLE = _items_schema(_model_schema(
    ZhywInmateSummary,
    include=frozenset({"xm", "bh", "jq_name", "zf_zt1_label", "zf_zt2_label", "release_date"}),
))
_TIJIAN_EVENT_FIELDS = {
    "id": _INTEGER, "title": _STRING, "status": _STRING, "status_label": _STRING,
    "phase": _nullable_schema(_STRING), "phase_label": _STRING,
    "start_at": _STRING, "end_at": _STRING,
}
_TIJIAN_EVENT_COUNTS = _model_schema(
    TijianEventItem,
    include=frozenset({
        "institution_count", "quota_total", "registration_count", "remaining_total",
    }),
)["properties"]
_TIJIAN_EVENT = _object_schema(**_TIJIAN_EVENT_FIELDS)
_TIJIAN_TOTALS = {"registrations": _INTEGER, "quota": _INTEGER, "remaining": _INTEGER}
_WORK_ROW = {
    "id": _STRING, "title": _STRING, "due_at": _nullable_schema(_STRING),
    "source": _STRING, "handling_action": _STRING,
}
_WORK_DUE = _array_schema(_object_schema(**_WORK_ROW))

_ERP_READ_MODELS: dict[str, type[BaseModel]] = {
    "erp.get_period": ErpPeriodResult,
    "erp.get_task_progress": ErpTaskProgressResult,
    "erp.get_output_total": ErpOutputTotalResult,
    "erp.list_daily_progress": ErpDailyProgressResult,
    "erp.list_line_progress": ErpLineProgressResult,
    "erp.list_line_products": ErpLineProductsResult,
    "erp.search_stage_targets": ErpStageSearchResult,
    "erp.get_duty": ErpDutyResult,
    "erp.get_staff_counts": ErpStaffCountsResult,
}

_LOCAL_READ_DATA_SCHEMAS = {
    "erp.list_depts": _object_schema(items=_array_schema(_STRING)),
    "zhzx.get_situation": _ZHZX_SITUATION_SCHEMA,
    "zhzx.list_daily_reports": _object_schema(
        items=_array_schema(_ZHZX_DAILY_ROW),
        daily_totals=_array_schema(_model_schema(ZhzxCustodyDayItem)),
        message=_nullable_schema(_STRING),
    ),
    "zhzx.get_duty_roster": _items_schema(
        _object_schema(("prison",), prison=_STRING, rows=_array_schema(_ZHZX_ROSTER_ROW)),
    ),
    "zhzx.list_duty_logs": _items_schema(_object_schema(
        ("date", "duty_leader", "duty_police"),
        date=_STRING, duty_leader=_nullable_schema(_STRING), duty_police=_nullable_schema(_STRING),
    )),
    "zhzx.list_supervision": _items_schema(_object_schema(
        ("date", "unit", "status", "approval_status", "problem"),
        date=_STRING, unit=_STRING, status=_STRING, approval_status=_STRING, problem=_STRING,
    )),
    "zhzx.list_hazards": _items_schema(_object_schema(
        ("year", "responsible_unit", "problem", "measure", "deadline", "is_closed"),
        year=_INTEGER, responsible_unit=_STRING, problem=_STRING, measure=_STRING,
        deadline=_STRING, is_closed=_STRING,
    )),
    "zhzx.list_reports": _items_schema(_object_schema(
        ("date", "report_type", "status"),
        date=_STRING, report_type=_STRING, status=_STRING,
    )),
    "menjin.list_gates": _items_schema(_model_schema(MenjinGateItem)),
    "menjin.get_stats": _model_schema(MenjinStatsResult, exclude=_MENJIN_VIEW_FIELDS),
    "menjin.get_in_prison": _model_schema(MenjinInPrisonResult, exclude=_MENJIN_VIEW_FIELDS),
    "menjin.search_access": _object_schema(
        ("batch", "partial", "query_names", "person_summaries"),
        items=_array_schema(_MENJIN_ACCESS_ITEM), batch=_BOOLEAN, partial=_BOOLEAN,
        query_names=_array_schema(_STRING),
        person_summaries=_array_schema(_object_schema(
            name=_STRING, status=_STRING, returned_count=_INTEGER, total=_nullable_schema(_INTEGER),
            page=_nullable_schema(_INTEGER), page_size=_nullable_schema(_INTEGER),
            total_pages=_nullable_schema(_INTEGER), has_more=_BOOLEAN,
            error_code=_nullable_schema(_STRING),
        )),
    ),
    **{
        capability_id: _model_schema(model, exclude=_ERP_VIEW_FIELDS)
        for capability_id, model in _ERP_READ_MODELS.items()
    },
    "tijian.list_events": _object_schema(
        tijian_kind=_STRING, items=_array_schema(_object_schema(
            **_TIJIAN_EVENT_FIELDS, description=_STRING, **_TIJIAN_EVENT_COUNTS,
        )),
    ),
    "tijian.get_event": _object_schema(
        ("totals",),
        tijian_kind=_STRING,
        event=_nullable_schema(_object_schema(**_TIJIAN_EVENT_FIELDS, description=_STRING)),
        totals=_object_schema(**_TIJIAN_TOTALS),
        institutions=_array_schema(_model_schema(TijianInstitutionItem)),
    ),
    "tijian.get_stats": _object_schema(
        ("totals", "institutions", "departments", "gender", "age_groups",
                  "daily", "breakdown"),
        tijian_kind=_STRING, event=_nullable_schema(_TIJIAN_EVENT),
        totals=_object_schema(
            **_model_schema(TijianTotals)["properties"], rate_pct=_nullable_schema(_NUMBER),
        ),
        institutions=_array_schema(_model_schema(TijianStatsInstitutionItem)),
        departments=_array_schema(_model_schema(TijianDepartmentCount)),
        gender=_nullable_schema(_model_schema(TijianGenderStats)),
        age_groups=_array_schema(_model_schema(TijianAgeGroupItem)),
        daily=_array_schema(_model_schema(TijianDailyItem)),
        breakdown=_array_schema(_model_schema(TijianBreakdownItem)),
    ),
    "tijian.list_registrations": _object_schema(
        tijian_kind=_STRING, event=_nullable_schema(_TIJIAN_EVENT),
        items=_array_schema(_object_schema(
            id=_INTEGER, name=_STRING, gender=_STRING, age=_INTEGER,
            department_name=_STRING, institution_name=_STRING, id_card_masked=_STRING,
            phone=_STRING, source=_STRING, created_at=_STRING,
        )),
    ),
    "oa.list_pending_documents": _items_schema(_model_schema(
        OAPendingDocumentItem, include=frozenset({"title", "drafter", "drafted_at"}),
    )),
    "desk.list_memos": _items_schema(_model_schema(
        DeskMemoItem, include=frozenset({"content", "tag", "done", "created_at", "updated_at"}),
    )),
    "work.list_assigned": _object_schema(
        due=_object_schema(overdue=_WORK_DUE, today=_WORK_DUE, tomorrow=_WORK_DUE),
        week=_array_schema(_object_schema(date=_STRING, count=_INTEGER)),
        without_due=_INTEGER,
        handling=_array_schema(_object_schema(action=_STRING, label=_STRING, count=_INTEGER)),
        oa_sync=_model_schema(OASyncStatusView),
        oa_total=_nullable_schema(_INTEGER),
        oa_recent=_array_schema(_model_schema(DeskOARecentWork)),
    ),
    "work.list_sent": _object_schema(
        items=_array_schema(_object_schema(
            **_WORK_ROW, completed=_INTEGER, assigned=_INTEGER, status=_STRING, is_overdue=_BOOLEAN,
        )),
        active=_INTEGER, overdue=_INTEGER, due_today=_INTEGER,
    ),
    "work.list_completed": _object_schema(
        items=_array_schema(_object_schema(**_WORK_ROW, completed_at=_nullable_schema(_STRING))),
        completed=_INTEGER, with_due=_INTEGER, on_time=_INTEGER,
    ),
    "work.list_series": _items_schema(_object_schema(
        series_id=_STRING, enabled=_BOOLEAN, next_due_at=_nullable_schema(_STRING),
        timezone=_STRING, title=_STRING,
    )),
    "u8.get_budget": _object_schema(
        ("summary", "months", "total_row", "items", "order_by", "descending"),
        fiscal_year=_STRING, schemes=_array_schema(_STRING),
        summary=_model_schema(U8BudgetSummary),
        months=_array_schema(_model_schema(U8BudgetMonthItem)),
        total_row=_model_schema(U8BudgetTotalRow), items=_array_schema(_model_schema(U8BudgetRow)),
        order_by=_nullable_schema(_STRING), descending=_nullable_schema(_BOOLEAN),
    ),
    "zhyw.get_summary": _object_schema(
        counts={**_model_schema(ZhywSummaryCounts), "required": []},
        metric_labels=_object_schema(
            tuple(ZHYW_METRIC_LABELS), **dict.fromkeys(ZHYW_METRIC_LABELS, _STRING),
        ),
    ),
    "zhyw.list_todos": _items_schema(_model_schema(
        ZhywTodoItem, include=frozenset({
            "proc_inst_name", "proc_def_name", "create_time", "start_dept_name",
        }),
    )),
    "zhyw.search_inmates": _ZHYW_PEOPLE,
    "zhyw.drilldown": _ZHYW_PEOPLE,
}

_SOURCE_SCOPE_FIELDS = {
    "erp": {"dept": _STRING, "business_date": _STRING},
    "menjin": {
        "gate_id": _nullable_schema(_STRING), "gate_name": _nullable_schema(_STRING),
        "all_gates": _BOOLEAN, "period": _STRING, "aggregation": _STRING,
        "person_flow_unit": _STRING,
        "range": _STRING, "query_name": _STRING, "query_names": _array_schema(_STRING),
        "batch": _BOOLEAN,
    },
    "tijian": {"label": _STRING},
    "work": {
        "business_date": _STRING, "window_days": _INTEGER, "source": _STRING,
        "from": _STRING, "to": _STRING,
    },
    "u8": {
        "unit": _STRING, "company_code": _STRING, "company_name": _STRING,
        "account_set_code": _STRING, "account_set_name": _STRING,
        "departments": _array_schema(_STRING),
    },
    "zhyw": {"unit": _STRING, "label": _nullable_schema(_STRING), "metric_key": _STRING},
}


def _source_output_schema(capability_id: str, data: dict[str, Any]) -> dict[str, Any]:
    declaration = LOCAL_READS[capability_id]
    root = SourceReadView.model_json_schema()
    root["$defs"].update(data.get("$defs", {}))
    root["properties"]["data"] = {key: value for key, value in data.items() if key != "$defs"}
    root["required"].append("data")
    scope = _SOURCE_SCOPE_FIELDS.get(declaration.source, {})
    if declaration.source == "zhzx":
        scope = {"date": _STRING, "year": _INTEGER, "month": _INTEGER,
                 **declaration.spec.input_schema["properties"]}
    root["properties"]["scope"] = _object_schema(tuple(scope), kind=_STRING, **scope)
    return root


LOCAL_READ_OUTPUT_SCHEMAS: dict[str, dict[str, Any]] = {
    capability_id: _source_output_schema(capability_id, data)
    for capability_id, data in _LOCAL_READ_DATA_SCHEMAS.items()
}


def effective_output_schema(spec: CapabilitySpec) -> dict[str, Any]:
    return LOCAL_READ_OUTPUT_SCHEMAS.get(spec.capability_id, spec.output_schema)


WORKER_EXPORTABLE_LOCAL_CAPABILITIES: frozenset[str] = frozenset({
    "zhzx.get_situation", "zhzx.list_daily_reports", "zhzx.get_duty_roster",
    "zhzx.list_duty_logs", "zhzx.list_supervision", "zhzx.list_hazards", "zhzx.list_reports",
    "erp.get_period", "erp.get_task_progress", "erp.get_output_total", "erp.list_daily_progress",
    "erp.list_line_progress", "erp.list_line_products", "erp.search_stage_targets",
    "erp.get_duty", "erp.get_staff_counts",
    "tijian.list_events", "tijian.get_event", "tijian.get_stats",
    "menjin.list_gates", "menjin.get_stats", "menjin.get_in_prison",
    "desk.list_memos",
})


def worker_exportable_local_capabilities(configured_sources: AbstractSet[str]) -> frozenset[str]:
    return frozenset(
        capability_id for capability_id in WORKER_EXPORTABLE_LOCAL_CAPABILITIES
        if LOCAL_READS[capability_id].source in configured_sources
        and source_retention(capability_id) == "normal"
    )


COMPOSITE_READ_SOURCES = {
    "oa.list_pending_workflows": "oa",
    "oa.list_system_messages": "oa",
    **{key: definition.source for key, definition in LOCAL_READS.items()},
}


def expected_desk_chat_capabilities() -> tuple[CapabilitySpec, ...]:
    return tuple(read.spec.model_copy(deep=True) for read in LOCAL_READS.values())


def source_retention(capability_id: str) -> SourceRetention:
    declaration = LOCAL_READS.get(capability_id)
    if declaration is not None:
        # History keeps normal siblings even on a temporary turn.
        if not exposure_for(capability_id).allow_history:
            return "temporary"
        return declaration.retention
    if (
        capability_id.startswith("business.")
        and not capability_id.endswith(".business_context_get")
    ):
        return "temporary"
    return "normal"


def mcp_paging_service(capability_id: str) -> str | None:
    sections = capability_id.split(".")
    if len(sections) == 3 and sections[0] == "business" and sections[2] in {
        "person_find", "talk_tasks_list",
    }:
        return sections[1]
    return None


def continuation_source(capability_id: str) -> str | None:
    if definition := LOCAL_READS.get(capability_id):
        return definition.source
    if service := mcp_paging_service(capability_id):
        return f"business_platform:{service}"
    return None


def mcp_page_coverage(data: dict[str, Any]) -> SourceCoverage | None:
    def count(value: Any) -> int | None:
        return value if type(value) is int and value >= 0 else None

    page, size, total = (
        count(data.get("page")), count(data.get("pageSize")), count(data.get("total")),
    )
    rows = data.get("items", data.get("tasks"))
    returned = len(rows) if isinstance(rows, list) else None
    more = data.get("hasMore")
    basis = "source_has_more" if isinstance(more, bool) else None
    if basis is None and total is not None and page and size:
        more, basis = page * size < total, "source_total"
    if page is None and returned is None and total is None:
        return None
    return SourceCoverage(
        page=page, page_size=size, total=total, returned_count=returned,
        has_more=more if isinstance(more, bool) else None, has_more_basis=basis,
    )
