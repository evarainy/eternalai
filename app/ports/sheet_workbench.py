"""Shared workbook contracts. Worker input contains references, never workbook bytes."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Protocol, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from app.ports.file_artifacts import FileArtifactOwner

SHEET_ERRORS = {
    "sheet_workbook_missing": "当前对话没有可用的表格文件，请重新上传 .xlsx 后再试。",
    "sheet_workbook_expired": "当前表格文件已过期或不可用，请重新上传后再试。",
    "sheet_snapshot_expired": "本轮查询数据快照已失效，请重新查询后再填表。",
    "sheet_run_timeout": "表格处理超时，请减少单次处理范围或稍后重试。",
    "sheet_run_script_error": "自动填表脚本多次重试后仍未通过，请补充表头或填写规则说明后重试。",
    "sheet_run_verify_failed": (
        "生成结果未通过安全与结构核验，未输出文件，请检查表格结构或调整要求后重试。"
    ),
    "sheet_run_sandbox_unavailable": "表格执行环境暂不可用，请稍后重试或联系管理员。",
    "sheet_run_limit_reached": "进行中的后台任务已达上限，请等待已有任务完成后再试。",
    "sheet_run_cancelled": "本次填表任务已取消。",
    "sheet_run_publish_failed": "表格已生成但保存文件失败，请稍后重试。",
}


class _StrictSheetModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SheetDiffSummary(_StrictSheetModel):
    sheets_modified: list[str] = Field(default_factory=list, max_length=64)
    cells_changed: StrictInt = Field(ge=0)
    rows_inserted: StrictInt = Field(default=0, ge=0)
    rows_deleted: StrictInt = Field(default=0, ge=0)
    formulas_written: StrictInt = Field(default=0, ge=0)
    cells_cleared: StrictInt = Field(default=0, ge=0)


class SheetSourceRef(_StrictSheetModel):
    dataset_id: str = Field(min_length=1, max_length=32)  # 如 "d1"
    label: str = Field(min_length=1, max_length=120)  # 如 "职工体检汇总统计 · breakdown"
    row_count: StrictInt | None = Field(default=None, ge=0)
    truncated: StrictBool = False
    observed_at: str | None = Field(default=None, max_length=64)


class SheetNote(_StrictSheetModel):
    title: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=400)


SheetWarningCode = Literal[
    "non_cell_objects_present",  # 原表含图片/图形/图表，副本中非单元格对象可能变化或丢失
    "source_truncated",  # 业务查询结果存在分页或截断，未覆盖全量
    "sample_row_mismatch",  # 示例行校准与实际查询值存在差异
    "unmatched_items",  # 存在未匹配键/列名
    "declared_constants",  # 存在模型声明常量写入（已记录在明细）
    "empty_dataset",  # 对应数据集为空，目标区域保留空白
]


class SheetWarning(_StrictSheetModel):
    code: SheetWarningCode
    message: str = Field(min_length=1, max_length=240)


class SampleCalibration(_StrictSheetModel):
    sheet: str = Field(min_length=1, max_length=31)
    key_label: str = Field(min_length=1, max_length=80)
    matched: StrictBool
    summary: str = Field(min_length=1, max_length=240)


class SheetFillError(_StrictSheetModel):
    code: str = Field(min_length=1, max_length=64)  # 稳定错误码（闭集，见下表）
    message: str = Field(
        min_length=1, max_length=300
    )  # 脱敏用户可读说明，严禁含 traceback/路径/凭据
    retryable: StrictBool = True


class HeaderMappingItem(_StrictSheetModel):
    sheet: str = Field(min_length=1, max_length=31)
    source_name: str = Field(min_length=1, max_length=80)
    column: str = Field(pattern=r"^[A-Z]{1,3}$")
    header: str = Field(max_length=80)


class DeclaredConstant(_StrictSheetModel):
    sheet: str = Field(min_length=1, max_length=31)
    cell: str = Field(pattern=r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")
    value_preview: str = Field(max_length=120)
    reason: str = Field(min_length=1, max_length=160)


class UnmatchedItem(_StrictSheetModel):
    sheet: str = Field(min_length=1, max_length=31)
    kind: Literal["key", "header", "column"]
    label: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=160)


class CellChangeSample(_StrictSheetModel):
    sheet: str = Field(min_length=1, max_length=31)
    cell: str = Field(pattern=r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")
    before: str | None = Field(default=None, max_length=120)
    after: str | None = Field(default=None, max_length=120)


class SheetFillDetails(_StrictSheetModel):
    header_mapping: list[HeaderMappingItem] = Field(default_factory=list, max_length=100)
    constants: list[DeclaredConstant] = Field(default_factory=list, max_length=30)
    unmatched: list[UnmatchedItem] = Field(default_factory=list, max_length=50)
    sample_cells: list[CellChangeSample] = Field(default_factory=list, max_length=20)
    attempts: StrictInt = Field(default=1, ge=1, le=5)
    elapsed_ms: StrictInt | None = Field(default=None, ge=0)


class SheetFillResultPayload(_StrictSheetModel):
    version: Literal[1] = 1
    status: Literal["published", "failed"]
    engine: Literal["run_python", "fill_table"]
    job_id: UUID | None = None
    artifact_id: UUID | None = None
    filename: str = Field(min_length=1, max_length=255)
    workbook_version: StrictInt | None = Field(default=None, ge=1)
    summary: SheetDiffSummary | None = None
    sources_used: list[SheetSourceRef] = Field(default_factory=list, max_length=20)
    notes: list[SheetNote] = Field(default_factory=list, max_length=20)
    warnings: list[SheetWarning] = Field(default_factory=list, max_length=10)
    sample_calibration: SampleCalibration | None = None
    error: SheetFillError | None = None
    details: SheetFillDetails = Field(default_factory=SheetFillDetails)

    @model_validator(mode="after")
    def _validate_status_invariants(self) -> Self:
        if self.status == "published":
            if self.artifact_id is None or self.summary is None or self.error is not None:
                raise ValueError(
                    "published sheet_fill_result requires artifact_id, summary and no error"
                )
        else:
            if self.artifact_id is not None or self.error is None:
                raise ValueError("failed sheet_fill_result requires error and null artifact_id")
        return self


class SheetSize(_StrictSheetModel):
    name: str
    max_row: int | None
    max_column: int | None


class WorkbookPointer(_StrictSheetModel):
    original: UUID
    latest: UUID
    prev: UUID | None = None
    version: int = Field(ge=1)
    updated_at: datetime
    filename: str
    sheets: list[SheetSize]


class SessionWorkbook(_StrictSheetModel):
    artifact_id: UUID
    original_artifact_id: UUID
    filename: str
    version: int
    sheets: list[SheetSize]
    updated_at: datetime
    expires_at: datetime
    can_undo: bool


class Snapshot(SheetSourceRef):
    fields: list[str]
    samples: list[dict[str, Any]]
    rows: list[dict[str, Any]] = Field(repr=False)


class WorkbenchUnavailable(Exception):
    """Session state could not be read or authenticated."""


class SheetWorkbenchStorePort(Protocol):
    async def current(self, owner: FileArtifactOwner, session: str) -> WorkbookPointer | None: ...

    async def replace(
        self,
        owner: FileArtifactOwner,
        session: str,
        pointer: WorkbookPointer,
        *,
        expected_latest: UUID | None = None,
    ) -> bool: ...

    async def clear(
        self, owner: FileArtifactOwner, session: str, *, expected_latest: UUID | None = None
    ) -> None: ...

    async def save_result(
        self, owner: FileArtifactOwner, session: str, result: SheetFillResultPayload
    ) -> None: ...

    async def load_result(
        self, owner: FileArtifactOwner, session: str, job_id: UUID
    ) -> SheetFillResultPayload: ...

    async def save(
        self, owner: FileArtifactOwner, session: str, snapshot: Snapshot
    ) -> Snapshot: ...

    async def snapshots(
        self, owner: FileArtifactOwner, session: str, dataset: str | None = None
    ) -> list[Snapshot]: ...


class SheetFillExecutorPort(Protocol):
    async def grid(
        self, book: bytes, *, sheet: str | None = None, area: str | None = None
    ) -> dict[str, Any]: ...

    async def execute(
        self, book: bytes, table: dict[str, Any], params: dict[str, Any], snapshot: Snapshot
    ) -> tuple[bytes, dict[str, Any], list[SheetSize]]: ...
