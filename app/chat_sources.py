"""Published desk read declarations and the source result contract for Chat."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.ports.auth import (
    AuthenticatedSessionContext,
    SessionRevocationStoreError,
    SessionRevocationStorePort,
    authenticated_session,
)
from app.ports.capability_registry import CapabilitySpec, CapabilityTargetSystem
from app.ports.desk import ZhywMetricKey
from app.ports.response_envelope import ResponseEnvelope, UIComponent
from app.ports.response_projection_contract import canonical_schema_digest

SourceRetention = Literal["normal", "temporary"]
SourceBranchStatus = Literal[
    "completed", "stale", "blocked", "failed", "timeout", "cancelled", "not_run"
]
ProgressStage = Literal["accepted", "discovering", "reading", "settled", "finished", "cancelled"]
ProgressControlState = Literal["running", "finished", "cancelled", "missing", "unavailable"]


class ChatTurnProgressPort(Protocol):
    async def start(self) -> None: ...

    async def seal(self) -> bool: ...

    async def emit(
        self,
        stage: ProgressStage,
        *,
        branch_id: str | None = None,
        source: str | None = None,
        status: str | None = None,
    ) -> None: ...


class ChatReadCancelled(RuntimeError):
    """The owner cancelled the ordinary read turn."""


class ChatReadRequestConflict(RuntimeError):
    """The progress ID already belongs to an accepted request."""


class ChatRequestProgressPort(ChatTurnProgressPort, Protocol):
    @property
    def started(self) -> bool: ...

    async def finish(self) -> ProgressControlState: ...

    async def cancel(self) -> ProgressControlState: ...

    async def wait_cancelled(self) -> None: ...

    def events(self, request: ChatReadRequest, cursor: int) -> AsyncIterator[str]: ...


class ChatProgressStorePort(Protocol):
    def session(
        self,
        login: AuthenticatedSessionContext,
        bound_session: str,
        client_request_id: str,
    ) -> ChatRequestProgressPort: ...


class SourceContinuation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    capability_id: str
    version: str
    arguments: dict[str, Any] = Field(repr=False)
    binding_version: str | None = Field(default=None, repr=False)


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
}


class DeskChatContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1]
    card_id: DeskCardId
    metric: ZhywMetricKey | None = None
    gate_id: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$"
    )
    period: Literal["today", "7d", "month"] | None = None
    page: int | None = Field(default=None, ge=1, le=1000, strict=True)

    @model_validator(mode="after")
    def validate_card_controls(self) -> Self:
        if self.metric is not None and self.card_id not in {
            "zhyw_custody",
            "zhyw_release",
            "zhyw_key",
        }:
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
    discovering: bool = False
    invalidated: bool = False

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
        branch_id: str | None = None,
        source: str | None = None,
        status: str | None = None,
    ) -> None:
        if self.progress is not None:
            await self.progress.emit(stage, branch_id=branch_id, source=source, status=status)


chat_read_request: ContextVar[ChatReadRequest | None] = ContextVar(
    "chat_read_request", default=None
)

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
        "connect_emobile",
        "clarify_scope",
        "next_page",
    ]
    label: str
    reference: str | None = None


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


class MultiSourceResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["multi_source_result"] = "multi_source_result"
    version: Literal[1] = 1
    completion: Literal["complete", "partial", "none"]
    branches: list[SourceBranch]
    retention: SourceRetention
    confirmation_data: dict[str, Any] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


def history_projection(
    message: str,
    result: ResponseEnvelope,
    *,
    temporary: bool,
) -> tuple[str, ResponseEnvelope]:
    summary = "本轮含仅临时展示的来源，受限内容未保存。"
    if not result.data or result.data.get("kind") != "multi_source_result":
        if not temporary:
            return message, result
        data = None
    else:
        projected = MultiSourceResult.model_validate(result.data)
        temporary = temporary or projected.retention == "temporary"
        if not temporary:
            safe = [
                branch.model_copy(
                    update={
                        "actions": [
                            action.model_copy(update={"reference": None})
                            for action in branch.actions
                        ]
                    }
                )
                for branch in projected.branches
            ]
            return message, result.model_copy(
                update={
                    "data": projected.model_copy(update={"branches": safe}).model_dump(mode="json"),
                }
            )
        branches = [
            branch.model_copy(update={"actions": []})
            for branch in projected.branches
            if branch.retention == "normal"
        ]
        if branches:
            summary = "\n".join([summary, *(branch.summary for branch in branches)])
        data = projected.model_copy(
            update={
                "branches": branches,
                "completion": "partial" if branches else "none",
                "confirmation_data": None,
            }
        ).model_dump(mode="json")
    return "受限来源查询", result.model_copy(
        update={
            "message": summary,
            "fallback_text": summary,
            "data": data,
            "trace_summary": None,
            "ui": UIComponent(component_type="none"),
        }
    )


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
            execution_identity="system_scope" if target == "menjin" else "user_delegated",
            binding_required=target in {"oa", "zhyw", "u8"} or source == "emobile",
        ),
        source,
        retention,
    )


LOCAL_READS = {
    item.spec.capability_id: item
    for item in (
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
            "今天或本月的人员、车辆和物品进出人次。",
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
            "按姓名和门岗查今日、近七天或本月进出记录。",
            source="menjin",
            target="menjin",
            properties={
                **_GATE_ARGUMENTS,
                **_PAGE_ARGUMENTS,
                "name": _NAME_ARGUMENT,
                "range": {"type": "string", "enum": ["today", "7d", "month"]},
            },
            required=("name",),
            retention="temporary",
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
        ),
        _read(
            "emobile.latest_notifications",
            "E-Mobile 最新通知",
            "读取旧版 IM 应用通知的最新摘要。",
            source="emobile",
            target=None,
            retention="temporary",
        ),
    )
}

COMPOSITE_READ_SOURCES = {
    "oa.list_pending_workflows": "oa",
    "oa.list_system_messages": "oa",
    **{key: definition.source for key, definition in LOCAL_READS.items()},
}


def expected_desk_chat_capabilities() -> tuple[CapabilitySpec, ...]:
    return tuple(read.spec.model_copy(deep=True) for read in LOCAL_READS.values())
