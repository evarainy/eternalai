"""Chat query-result Excel export: generate a clean new .xlsx from verified turn datasets.

Reuses the same-turn dataset extraction, transform engine and encrypted Redis snapshot
store so the model never supplies cell values: only verified read-tool results reach the
generated workbook.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from app.background_jobs import JobHandler, JobKindSpec, executed_by_worker
from app.ports.auth import Principal
from app.ports.file_artifacts import FileArtifactOwner
from app.turn_datasets import (
    DATASET_MAX_BYTES,
    DATASET_MAX_ROWS,
    TRANSFORM_INPUT_SCHEMA,
    SheetFillDatasetError,
    SheetFillDatasetStore,
    SheetFillRejected,
    SheetFillTransform,
    StoredSheetFillDataset,
    TurnDataset,
    dataset_json,
    missing_field_pivot_hint,
    select_and_transform_dataset,
)

CHAT_DATASET_EXPORT_KIND = "report.chat_dataset_xlsx"
MAX_EXPORT_COLUMNS = 60
# Bounded under PostgreSQL CHECK (pg_column_size(params) <= 8192) with JSONB overhead.
_MAX_PLAN_JSON_BYTES = 5632
_EXPORT_DATASET_TTL_SECONDS = 86400
_SHA256_HEX = r"^[0-9a-f]{64}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DatasetExportColumn(_Strict):
    field: StrictStr = Field(min_length=1, max_length=64)
    label: StrictStr = Field(min_length=1, max_length=65)


class DatasetExportProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: StrictStr = Field(min_length=1, max_length=80)
    capability_id: StrictStr | None = None
    dataset_path: StrictStr | None = None
    call_index: StrictInt | None = Field(default=None, ge=1)
    transform: SheetFillTransform | None = None
    columns: list[DatasetExportColumn] = Field(min_length=1, max_length=MAX_EXPORT_COLUMNS)
    include_seq: StrictBool = True
    include_total_row: StrictBool = False


class DatasetExportPlan(_Strict):
    export_version: Literal[1] = 1
    title: StrictStr = Field(min_length=1, max_length=80)
    source_label: StrictStr = Field(min_length=1, max_length=120)
    dataset_id: StrictStr = Field(pattern=r"^[A-Za-z0-9_-]{16,64}$")
    dataset_sha256: StrictStr = Field(pattern=_SHA256_HEX)
    dataset_rows: StrictInt = Field(ge=1, le=DATASET_MAX_ROWS)
    dataset_truncated: StrictBool
    columns: tuple[DatasetExportColumn, ...] = Field(min_length=1, max_length=MAX_EXPORT_COLUMNS)
    include_seq: StrictBool = True
    include_total_row: StrictBool = False


EXPORT_DATASET_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "minLength": 1,
            "maxLength": 80,
            "description": "导出的 Excel 表格标题和文件名（如：26年度职工体检各科室分机构统计表）",
        },
        "capability_id": {
            "type": "string",
            "description": "只读查询的能力标识，仅一次合资格执行时可省略",
        },
        "dataset_path": {
            "type": "string",
            "description": "结果中的数据集路径（如 breakdown、departments、items），唯一时可省略",
        },
        "call_index": {
            "type": "integer",
            "minimum": 1,
            "description": "查询序号，从 1 开始；同一工具本轮调用多次时必填",
        },
        "transform": TRANSFORM_INPUT_SCHEMA,
        "columns": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_EXPORT_COLUMNS,
            "description": (
                "要导出的列顺序：field 必须是数据集（或 transform 整理后）"
                "实际存在的字段名，label 为表头中文名"
            ),
            "items": {
                "type": "object",
                "properties": {
                    "field": {"type": "string", "minLength": 1, "maxLength": 64},
                    "label": {"type": "string", "minLength": 1, "maxLength": 65},
                },
                "required": ["field", "label"],
                "additionalProperties": False,
            },
        },
        "include_seq": {
            "type": "boolean",
            "default": True,
            "description": "是否在首列自动增加“序号”列（1..N），默认 true",
        },
        "include_total_row": {
            "type": "boolean",
            "default": False,
            "description": (
                "是否在表尾自动增加“合计”汇总行并对所有数值列求和，"
                "汇总统计表建议设为 true"
            ),
        },
    },
    "required": ["title", "columns"],
    "additionalProperties": False,
}


def parse_dataset_export_plan(raw: Mapping[str, Any]) -> BaseModel:
    return DatasetExportPlan.model_validate(dict(raw))


def _export_plan_sha256(plan: DatasetExportPlan) -> str:
    encoded = json.dumps(
        plan.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    if len(encoded) > _MAX_PLAN_JSON_BYTES:
        raise SheetFillRejected(
            "sheet_fill_plan_too_large", "导出列配置超过大小限制，请减少列数后重试。"
        )
    return hashlib.sha256(encoded).hexdigest()


class DatasetExportAdmission:
    """Prepares and admits verified turn-dataset Excel export jobs."""

    def __init__(self, *, dataset_store: SheetFillDatasetStore) -> None:
        self._dataset_store = dataset_store

    async def prepare(
        self,
        principal: Principal,
        session_id: str,
        proposal: DatasetExportProposal,
        *,
        datasets: tuple[TurnDataset, ...],
        blocked_temporary: bool,
        dataset_calls: Mapping[int, str],
        idempotency_seed: str | None = None,
        authorize_export: Callable[[int], Awaitable[bool]] | None = None,
    ) -> DatasetExportPlan:
        if blocked_temporary:
            raise SheetFillRejected("sheet_fill_proposal_invalid", "受限临时来源不支持导出保存。")
        if not any(dataset.rows for dataset in datasets):
            raise SheetFillRejected(
                "sheet_fill_proposal_invalid",
                "本轮没有可导出的非空查询结果，请先调用只读查询工具获取数据。",
            )
        title = proposal.title.strip()
        if not title:
            raise SheetFillRejected("sheet_fill_proposal_invalid", "导出表格标题不能为空。")
        dataset, source_label = select_and_transform_dataset(
            datasets=datasets,
            calls=dataset_calls,
            capability_id=proposal.capability_id,
            dataset_path=proposal.dataset_path,
            call_index=proposal.call_index,
            transform=proposal.transform,
        )
        missing = [col.field for col in proposal.columns if col.field not in dataset.fields]
        if missing:
            available = "、".join(dataset.fields[:50])
            pivot_hint = next(
                (
                    hint
                    for ds in datasets
                    if (hint := missing_field_pivot_hint(ds, missing)) is not None
                ),
                None,
            )
            detail = f"导出列字段不存在：{', '.join(missing[:5])}。"
            if pivot_hint:
                detail += pivot_hint
            raise SheetFillRejected(
                "sheet_fill_proposal_invalid",
                f"{detail}可用字段：{available}",
            )
        fields = tuple(dict.fromkeys(col.field for col in proposal.columns))
        rows = tuple({name: row.get(name) for name in fields} for row in dataset.rows)
        encoded = dataset_json(fields, rows)
        if len(encoded) > DATASET_MAX_BYTES:
            raise SheetFillRejected(
                "sheet_fill_dataset_too_large", "查询数据超过导出大小限制，请缩小范围后重试。"
            )
        dataset_sha256 = hashlib.sha256(encoded).hexdigest()
        if idempotency_seed is not None:
            seed_bytes = json.dumps(
                {
                    "tenant": principal.org_ctx.tenant_id,
                    "user": principal.ai_user_id,
                    "session": session_id,
                    "request": idempotency_seed,
                    "title": title,
                    "source_label": source_label,
                    "dataset_sha256": dataset_sha256,
                    "columns": [col.model_dump(mode="json") for col in proposal.columns],
                    "include_seq": proposal.include_seq,
                    "include_total_row": proposal.include_total_row,
                },
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
            dataset_id = hashlib.sha256(seed_bytes).hexdigest()[:32]
        else:
            dataset_id = secrets.token_urlsafe(24)
        plan = DatasetExportPlan(
            title=title,
            source_label=source_label,
            dataset_id=dataset_id,
            dataset_sha256=dataset_sha256,
            dataset_rows=len(rows),
            dataset_truncated=dataset.truncated,
            columns=tuple(proposal.columns),
            include_seq=proposal.include_seq,
            include_total_row=proposal.include_total_row,
        )
        digest = _export_plan_sha256(plan)
        owner = FileArtifactOwner(principal.org_ctx.tenant_id, principal.ai_user_id)
        if authorize_export is not None and not await authorize_export(dataset.call_index):
            raise SheetFillRejected("export_rejected", "所选查询结果受限，未保存或导出。")
        try:
            await self._dataset_store.save(
                owner,
                session_id,
                dataset_id,
                StoredSheetFillDataset(digest, dataset_sha256, source_label, fields, rows),
                ttl=_EXPORT_DATASET_TTL_SECONDS,
            )
        except SheetFillDatasetError as error:
            if idempotency_seed is not None and error.code == "sheet_fill_dataset_unavailable":
                try:
                    existing = await self._dataset_store.load(owner, session_id, dataset_id)
                    if (
                        existing is not None
                        and hmac.compare_digest(existing.plan_sha256, digest)
                        and existing.dataset_sha256 == dataset_sha256
                        and existing.source_label == source_label
                        and len(existing.rows) == len(rows)
                        and await self._dataset_store.touch(
                            owner, session_id, dataset_id, ttl=_EXPORT_DATASET_TTL_SECONDS
                        )
                    ):
                        return plan
                except SheetFillDatasetError:
                    pass
            raise SheetFillRejected(error.code, "查询数据暂时无法保存，请稍后重试。") from None
        return plan

    async def admit(
        self, principal: Principal, session_id: str | None, params: BaseModel
    ) -> str | None:
        if session_id is None:
            return "report_session_required"
        assert isinstance(params, DatasetExportPlan)
        try:
            digest = _export_plan_sha256(params)
        except SheetFillRejected as rejected:
            return rejected.code
        owner = FileArtifactOwner(principal.org_ctx.tenant_id, principal.ai_user_id)
        try:
            stored = await self._dataset_store.load(owner, session_id, params.dataset_id)
            if (
                stored is None
                or stored.dataset_sha256 != params.dataset_sha256
                or not hmac.compare_digest(stored.plan_sha256, digest)
                or stored.source_label != params.source_label
                or len(stored.rows) != params.dataset_rows
            ):
                return "sheet_fill_dataset_expired"
            if not await self._dataset_store.touch(
                owner, session_id, params.dataset_id, ttl=_EXPORT_DATASET_TTL_SECONDS
            ):
                return "sheet_fill_dataset_expired"
        except SheetFillDatasetError as error:
            return error.code
        return None


def chat_dataset_export_kind(
    tenant_id: str,
    *,
    admission: DatasetExportAdmission | None = None,
    handler: JobHandler = executed_by_worker,
) -> JobKindSpec:
    return JobKindSpec(
        name=CHAT_DATASET_EXPORT_KIND,
        external_effect="none",
        parse_params=parse_dataset_export_plan,
        handler=handler,
        authorize=lambda principal: principal.org_ctx.tenant_id == tenant_id,
        admit=None if admission is None else admission.admit,
    )


__all__ = (
    "CHAT_DATASET_EXPORT_KIND",
    "EXPORT_DATASET_INPUT_SCHEMA",
    "DatasetExportAdmission",
    "DatasetExportColumn",
    "DatasetExportPlan",
    "DatasetExportProposal",
    "chat_dataset_export_kind",
    "parse_dataset_export_plan",
)
