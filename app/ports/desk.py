"""Read contracts for the workbench cards."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.ports.auth import Principal
from app.ports.credential_binding import PasswordBindingCredential
from app.ports.system_entry import U8CaptchaAnswer

DeskOAStatus = Literal[
    "ok", "unbound", "expired", "permission_denied", "timeout", "upstream_error",
    "protocol_error", "not_configured",
]


class OAPendingDocumentItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_ref: str
    title: str
    drafter: str | None = None
    drafted_at: str | None = None
    link: str | None = None


class OAPendingDocumentsResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskOAStatus
    items: list[OAPendingDocumentItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 10
    page_count: int = 0
    synced_at: str | None = None
    message: str | None = None


class OASystemMessageItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str
    title: str
    content: str
    source_name: str
    occurred_at: str
    business_state: str
    link: str | None = None


class OASystemMessagesResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskOAStatus
    items: list[OASystemMessageItem] = Field(default_factory=list)
    has_more: bool = False
    synced_at: str | None = None
    message: str | None = None


class DeskOAReaderPort(Protocol):
    async def list_pending_documents(
        self, principal: Principal, *, page: int = 1,
    ) -> OAPendingDocumentsResult: ...

    async def list_system_messages_first_page(
        self, principal: Principal,
    ) -> OASystemMessagesResult: ...


DeskZhywStatus = Literal[
    "ok", "unbound", "oa_login_required", "account_mismatch", "permission_denied",
    "timeout", "upstream_error", "protocol_error", "not_configured",
]
ZhywMetricKey = Literal[
    "zc", "zc_nan", "zc_nan_wcn", "zc_nv", "zc_nv_wcn", "sh", "wq", "slzf", "sfsd", "sfsq",
    "shei", "se", "xjf", "gj", "zy", "zy_gy", "zy_jwjz", "zy_jwzy", "zy_ljtq", "zy_txljtq",
    "bzy", "bzy_zyjwzx", "bzy_jhzs", "bzy_tt", "jrsy", "jrsy_xsy", "jrsy_ysdr", "sf_180",
    "sf_90", "sf_60", "sf_30", "sf_7", "sf_0", "sf_bysf", "sf_bywsf", "sf_xy", "jyrs",
]


class ZhywSummaryCounts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    zc: int | None = None
    zc_nan: int | None = None
    zc_nan_wcn: int | None = None
    zc_nv: int | None = None
    zc_nv_wcn: int | None = None
    sh: int | None = None
    wq: int | None = None
    slzf: int | None = None
    sfsd: int | None = None
    sfsq: int | None = None
    shei: int | None = None
    se: int | None = None
    xjf: int | None = None
    gj: int | None = None
    zy: int | None = None
    zy_gy: int | None = None
    zy_jwjz: int | None = None
    zy_jwzy: int | None = None
    zy_ljtq: int | None = None
    zy_txljtq: int | None = None
    bzy: int | None = None
    bzy_zyjwzx: int | None = None
    bzy_jhzs: int | None = None
    bzy_tt: int | None = None
    jrsy: int | None = None
    jrsy_xsy: int | None = None
    jrsy_ysdr: int | None = None
    sf_180: int | None = None
    sf_90: int | None = None
    sf_60: int | None = None
    sf_30: int | None = None
    sf_7: int | None = None
    sf_0: int | None = None
    sf_bysf: int | None = None
    sf_bywsf: int | None = None
    sf_xy: int | None = None
    jyrs: int | None = None


class ZhywSummaryResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskZhywStatus
    scope_label: str | None = None
    counts: ZhywSummaryCounts | None = None
    synced_at: str | None = None
    message: str | None = None


class ZhywTodoItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    proc_inst_id: str | None = None
    proc_inst_name: str
    proc_def_name: str | None = None
    create_time: str | None = None
    start_dept_name: str | None = None
    handle_path: str | None = None
    handle_url: str | None = None


class ZhywTodosResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskZhywStatus
    items: list[ZhywTodoItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    page_count: int = 0
    synced_at: str | None = None
    message: str | None = None


class ZhywInmateSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    xm: str
    bh: str | None = None
    zj_hm_masked: str | None = None
    jq_name: str | None = None
    zf_zt1_label: str | None = None
    zf_zt2_label: str | None = None
    release_date: str | None = None
    profile_url: str | None = None


class ZhywInmateListResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskZhywStatus
    items: list[ZhywInmateSummary] = Field(default_factory=list)
    total: int | None = None
    page: int = 1
    page_size: int = 20
    has_more: bool = False
    raw_count: int | None = None
    scope_label: str | None = None
    synced_at: str | None = None
    message: str | None = None


class DeskZhywReaderPort(Protocol):
    async def get_summary(self, principal: Principal) -> ZhywSummaryResult: ...

    async def list_todos(
        self, principal: Principal, *, page: int = 1, page_size: int = 20,
    ) -> ZhywTodosResult: ...

    async def search_inmates(
        self, principal: Principal, *, query: str, page: int = 1,
    ) -> ZhywInmateListResult: ...

    async def drilldown(
        self, principal: Principal, *, metric_key: ZhywMetricKey, page: int = 1,
        page_size: int = 20,
    ) -> ZhywInmateListResult: ...


DeskU8Status = Literal[
    "live", "stale_captcha_required", "captcha_required", "unbound", "timeout",
    "upstream_error", "protocol_error", "not_configured",
]
U8BudgetNameSource = Literal["xmmc", "xm", "abstract", "unknown"]


class U8BudgetSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_amount: float
    exec_amount: float
    remaining_amount: float
    exec_rate: float
    remaining_rate: float


class U8BudgetMonthItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month: int = Field(ge=1, le=12)
    exec_amount: float
    monthly_rate: float | None = None
    cumulative_rate: float | None = None


class U8BudgetRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    zbid: str
    name: str
    name_source: U8BudgetNameSource
    department: str | None = None
    function_subject: str | None = None
    budget_amount: float
    exec_amount: float
    remaining_amount: float
    exec_rate: float


class U8BudgetTotalRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    budget_amount: float
    exec_amount: float
    remaining_amount: float
    exec_rate: float | None = None


class U8BudgetSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fiscal_year: str
    company_code: str | None = None
    company_name: str | None = None
    account_set_code: str | None = None
    account_set_name: str | None = None
    unit: Literal["万元"] = "万元"
    schemes: list[str] = Field(default_factory=list)
    summary: U8BudgetSummary
    months: list[U8BudgetMonthItem] = Field(default_factory=list)
    rows: list[U8BudgetRow] = Field(default_factory=list)
    total_row: U8BudgetTotalRow
    synced_at: str


class U8BudgetResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskU8Status
    data: U8BudgetSnapshot | None = None
    synced_at: str | None = None
    message: str | None = None


class U8SessionCreateResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ready"] = "ready"


class DeskU8ReaderPort(Protocol):
    async def get_budget(
        self, principal: Principal, *, expected_binding_version: str | None = None,
    ) -> U8BudgetResult: ...

    async def create_session(
        self, principal: Principal, *, captcha: U8CaptchaAnswer,
    ) -> U8SessionCreateResult: ...


class U8CardSessionLifecyclePort(Protocol):
    async def login_for_binding(
        self, credential: PasswordBindingCredential, *, captcha: U8CaptchaAnswer | None,
    ) -> tuple[SecretStr, int]: ...

    async def save_bound_session_locked(
        self, principal: Principal, *, binding_id: str, binding_revision: int,
        token: SecretStr, expire_seconds: int, previous_binding_id: str | None,
        previous_binding_revision: int | None,
    ) -> None: ...

    async def clear_binding_artifacts_locked(
        self, principal: Principal, *, binding_id: str, binding_revision: int,
    ) -> None: ...
