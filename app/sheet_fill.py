"""Chat sheet filling: plan v1, same-turn datasets and shared admission.

The model maps attachment columns to source fields. Admission binds the plan to the
attachment and any query snapshots, then the worker resolves values and fills blank cells.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import MAX_EMAX, MIN_EMIN, Context, Decimal, InvalidOperation, Overflow, localcontext
from typing import Annotated, Any, Literal, Protocol, Self, TypedDict, cast
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    model_serializer,
    model_validator,
)
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.background_jobs import (
    JobHandler,
    JobKindSpec,
    OASessionProbe,
    executed_by_worker,
    oa_binding_refusal,
)
from app.credential_polling import OASessionKeeper
from app.file_artifacts import FileArtifactService
from app.ports.auth import Principal
from app.ports.file_artifacts import (
    ChatAttachmentError,
    ChatInputInspection,
    FileArtifactError,
    FileArtifactOwner,
)
from app.ports.identity_mapping import IdentityMappingPort
from app.runtime.document_qa import DocumentQAService

SHEET_FILL_KIND = "sheet.fill_xlsx"
SheetFillSource = Literal["oa_pending", "document"]
SheetFillField = Literal[
    "status", "received_at", "created_at", "workflow_type_id", "todo_id", "quote"
]
# source -> (lookup key, fillable fields); a server constant the model can only pick from.
FIELD_CATALOG: Mapping[str, tuple[str, tuple[str, ...]]] = {
    "oa_pending": ("title", ("status", "received_at", "created_at", "workflow_type_id", "todo_id")),
    "document": ("question", ("quote",)),
}
MAX_MAPPINGS = 16
MAX_LEGACY_FILLS = 5
MAX_FILLS = 50
MAX_PIVOT_COLUMNS = 60
DATASET_MAX_ROWS = 10000
DATASET_MAX_BYTES = 8 * 1024 * 1024
# Bounded under PostgreSQL CHECK (pg_column_size(params) <= 8192) with JSONB overhead.
MAX_PLAN_JSON_BYTES = 5632
_PROPOSED_DATASET_TTL_SECONDS = 1800
_ADMITTED_DATASET_TTL_SECONDS = 86400
_DATASET_KEY_PREFIX = "sheet-fill-dataset:v1:"
_DATASET_NONCE_BYTES = 12
OA_MAX_ROWS = 2000
DOCUMENT_MAX_QUESTIONS = 30
MAX_EXCEL_ROW = 1048576
_COLUMN = re.compile(r"^[A-Z]{1,2}$")
_GROUPED_NUMBER = re.compile(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_HEADER_COLUMNS = 100
_SHA256_HEX = r"^[0-9a-f]{64}$"
_ILLEGAL_CELL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f]+")

# Fixed, recoverable texts for the model; they never echo user data.
_SOURCE_CHANGED_MESSAGE = "附件已失效或不属于本次对话，请让用户重新上传后再试。"
_INVALID_MESSAGES = {
    "sheet": "工作表名称不在该附件中，请使用 attachments 里的工作表名称。",
    "duplicate_sheet": (
        "每个工作表只能有一个映射。若需同时填入多个维度的字段，"
        "请选择同时包含这些字段的单一明细数据集并用 transform 整理。"
    ),
    "source": (
        "source 只能是 oa_pending（本人 OA 待办）、document（固定文档问答）"
        "或 dataset（本轮只读查询结果）。"
    ),
    "rows": (
        "行范围需满足 header_row_end + 1 ≤ first_row ≤ last_row ≤ 工作表行数。"
        "目标数据行范围全为空白时可用 source=dataset 且 mode=append 按行填入。"
    ),
    "key_column": "key_column 必须是表头非空的列字母。",
    "fill_column": "fills 的列必须是表头非空的列字母，互不重复且不能等于 key_column。",
    "field": "field 不在所选来源的可填字段内。",
    "dataset_rows": (
        "行范围需满足 header_row_end < first_row ≤ last_row。"
        f"每表最多填写 {DATASET_MAX_ROWS} 行，append 不能超过数据集行数。"
    ),
    "dataset_keys": "lookup 必须指定 key_column 和 key_field，append 请省略这两项。",
    "append_options": (
        "seq_column、replace_existing 和 footer_row 仅适用于 source=dataset 且 mode=append。"
    ),
    "seq_column": "seq_column 必须是表头非空的列字母，且不能与 fills 或 key_column 重复。",
    "footer_row": (
        "footer_row 必须满足 first_row ≤ footer_row ≤ 工作表原末行，"
        "且填写后末行不能超出工作表上限。"
    ),
    "transform_source": "transform 仅适用于 source=dataset。",
    "attachment": "attachment_id 不是本轮附件。",
    "skipped": "skipped_sheets 只能列该附件里没有放进 mappings 的工作表名称，且不能重复。",
    "coverage": (
        "attachments 中还有表头非空且行数大于 header_row_end 的工作表未处理。"
        "用匹配的数据来源放进 mappings，没有可用来源、没有可填列或用户明确说不填的"
        "列入 skipped_sheets，再重新调用。"
    ),
}
_SIZE_UNKNOWN_MESSAGE = "该工作表的行列数未知，暂不能填写；请让用户另存后重新上传。"
_TOO_MANY_ROWS_MESSAGE = (
    "数据行超过上限：OA 待办每表最多 2000 行，文档问答每次合计最多 30 个问题；请缩小行范围。"
)
_PLAN_TOO_LARGE_MESSAGE = "填表方案超过大小限制，请减少工作表或列映射后重试。"
_DATASET_TOO_LARGE_MESSAGE = "查询数据超过大小限制，请减少来源行数或字段后重试。"
_DATASET_UNAVAILABLE_MESSAGE = "查询数据暂时无法保存，请稍后重试。"


class SheetFillRejected(Exception):
    """A refusal with a closed code and a model-facing message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class TurnDataset:
    call_index: int
    capability_id: str
    dataset_path: str
    source_label: str
    fields: tuple[str, ...]
    rows: tuple[dict[str, str | None], ...] = field(repr=False)
    truncated: bool


@dataclass(frozen=True)
class StoredSheetFillDataset:
    plan_sha256: str
    dataset_sha256: str
    source_label: str
    fields: tuple[str, ...]
    rows: tuple[dict[str, str | None], ...] = field(repr=False)


class SheetFillDatasetError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class SheetFillDatasetStore(Protocol):
    async def save(
        self, owner: FileArtifactOwner, session_id: str, dataset_id: str,
        dataset: StoredSheetFillDataset, *, ttl: int,
    ) -> None: ...

    async def load(
        self, owner: FileArtifactOwner, session_id: str, dataset_id: str,
    ) -> StoredSheetFillDataset | None: ...

    async def touch(
        self, owner: FileArtifactOwner, session_id: str, dataset_id: str, *, ttl: int,
    ) -> bool: ...


def column_index(letters: str) -> int:
    index = 0
    for character in letters:
        index = index * 26 + (ord(character) - ord("A") + 1)
    return index


# ---- Plan v1 (job params; the confirmation card shows and resubmits it) --------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SheetFillTarget(_Strict):
    column: StrictStr = Field(pattern=r"^[A-Z]{1,2}$")
    header: StrictStr = Field(min_length=1, max_length=65)
    field: SheetFillField


class SheetFillMapping(_Strict):
    sheet: StrictStr = Field(min_length=1, max_length=31)
    first_row: StrictInt = Field(ge=2, le=MAX_EXCEL_ROW)
    last_row: StrictInt = Field(ge=2, le=MAX_EXCEL_ROW)
    source: SheetFillSource
    key_column: StrictStr = Field(pattern=r"^[A-Z]{1,2}$")
    key_header: StrictStr = Field(min_length=1, max_length=65)
    fills: tuple[SheetFillTarget, ...] = Field(min_length=1, max_length=MAX_LEGACY_FILLS)


class SheetFillDatasetTarget(_Strict):
    column: StrictStr = Field(pattern=r"^[A-Z]{1,2}$")
    header: StrictStr = Field(min_length=1, max_length=65)
    field: StrictStr = Field(min_length=1, max_length=64)


class SheetFillDatasetMapping(_Strict):
    source: Literal["dataset"]
    mode: Literal["lookup", "append"]
    sheet: StrictStr = Field(min_length=1, max_length=31)
    first_row: StrictInt = Field(ge=2, le=MAX_EXCEL_ROW)
    last_row: StrictInt = Field(ge=2, le=MAX_EXCEL_ROW)
    source_label: StrictStr = Field(min_length=1, max_length=120)
    dataset_id: StrictStr = Field(pattern=r"^[A-Za-z0-9_-]{16,64}$")
    dataset_sha256: StrictStr = Field(pattern=_SHA256_HEX)
    dataset_rows: StrictInt = Field(ge=1, le=DATASET_MAX_ROWS)
    dataset_truncated: StrictBool
    key_column: StrictStr | None = Field(default=None, pattern=r"^[A-Z]{1,2}$")
    key_header: StrictStr | None = Field(default=None, min_length=1, max_length=65)
    key_field: StrictStr | None = Field(default=None, min_length=1, max_length=64)
    seq_column: StrictStr | None = Field(default=None, pattern=r"^[A-Z]{1,2}$")
    seq_header: StrictStr | None = Field(default=None, min_length=1, max_length=65)
    replace_existing: StrictBool = False
    footer_row: StrictInt | None = Field(default=None, ge=2, le=MAX_EXCEL_ROW)
    fills: tuple[SheetFillDatasetTarget, ...] = Field(min_length=1, max_length=MAX_FILLS)

    @model_validator(mode="after")
    def _validate_mapping(self) -> Self:
        columns = {fill.column for fill in self.fills}
        if (
            len(columns) != len(self.fills)
            or self.key_column in columns
            or self.seq_column in columns
        ):
            raise ValueError("duplicate columns")
        if (self.seq_column is None) != (self.seq_header is None):
            raise ValueError("seq column and header must match")
        row_count = self.last_row - self.first_row + 1
        if not 1 <= row_count <= DATASET_MAX_ROWS:
            raise ValueError("invalid row range")
        if self.mode == "lookup":
            if self.key_column is None or self.key_header is None or self.key_field is None:
                raise ValueError("lookup key required")
            if (
                self.seq_column is not None
                or self.replace_existing
                or self.footer_row is not None
            ):
                raise ValueError("append options forbidden for lookup")
        elif (
            self.model_fields_set & {"key_column", "key_header", "key_field"}
            or row_count > self.dataset_rows
        ):
            raise ValueError("invalid append mapping")
        if self.footer_row is not None and (
            self.footer_row < self.first_row or self.last_row + 1 > MAX_EXCEL_ROW
        ):
            raise ValueError("invalid footer row")
        return self

    @model_serializer(mode="wrap")
    def _omit_append_keys(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if self.mode == "append":
            for name in ("key_column", "key_header", "key_field"):
                data.pop(name, None)
        if self.seq_column is None:
            data.pop("seq_column", None)
            data.pop("seq_header", None)
        if not self.replace_existing:
            data.pop("replace_existing", None)
        if self.footer_row is None:
            data.pop("footer_row", None)
        return data


SheetFillPlanMapping = Annotated[
    SheetFillMapping | SheetFillDatasetMapping, Field(discriminator="source")
]


class SheetFillPlan(_Strict):
    plan_version: Literal[1]
    artifact_id: UUID
    sha256: StrictStr = Field(pattern=_SHA256_HEX)
    filename: StrictStr = Field(min_length=1, max_length=255)
    mappings: tuple[SheetFillPlanMapping, ...] = Field(min_length=1, max_length=MAX_MAPPINGS)
    skipped_sheets: tuple[StrictStr, ...] = Field(default=(), max_length=100)

    @model_serializer(mode="wrap")
    def _omit_no_skipped(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # The dump feeds the job's idempotency fingerprint: a plan without skipped sheets
        # must serialize exactly as before the field existed, so earlier confirmations
        # still replay instead of conflicting.
        data: dict[str, Any] = handler(self)
        if not self.skipped_sheets:
            data.pop("skipped_sheets", None)
        return data


def parse_sheet_fill_plan(raw: Mapping[str, Any]) -> BaseModel:
    return SheetFillPlan.model_validate(dict(raw))


def _canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _plan_json(plan: SheetFillPlan) -> bytes:
    encoded = _canonical_json(plan.model_dump(mode="json"))
    if len(encoded) > MAX_PLAN_JSON_BYTES:
        raise SheetFillRejected("sheet_fill_plan_too_large", _PLAN_TOO_LARGE_MESSAGE)
    return encoded


def plan_digest(plan: SheetFillPlan) -> str:
    return hashlib.sha256(_plan_json(plan)).hexdigest()


class _DatasetPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_sha256: StrictStr = Field(pattern=_SHA256_HEX)
    source_label: StrictStr = Field(min_length=1, max_length=120)
    fields: tuple[StrictStr, ...] = Field(min_length=1)
    rows: tuple[dict[str, StrictStr | None], ...] = Field(min_length=1, max_length=DATASET_MAX_ROWS)


class RedisSheetFillDatasetStore:
    def __init__(self, redis: Redis, mac_key: bytes) -> None:
        self._redis = redis
        self._cipher = AESGCM(hmac.digest(mac_key, b"eternalai-sheet-fill-dataset-v1", "sha256"))

    @staticmethod
    def _key(owner: FileArtifactOwner, session_id: str, dataset_id: str) -> str:
        parts = [owner.tenant_id, owner.ai_user_id, session_id, dataset_id]
        return _DATASET_KEY_PREFIX + hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()

    async def save(
        self, owner: FileArtifactOwner, session_id: str, dataset_id: str,
        dataset: StoredSheetFillDataset, *, ttl: int,
    ) -> None:
        key = self._key(owner, session_id, dataset_id)
        payload = json.dumps({
            "plan_sha256": dataset.plan_sha256,
            "source_label": dataset.source_label,
            "fields": dataset.fields,
            "rows": dataset.rows,
        }, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        nonce = secrets.token_bytes(_DATASET_NONCE_BYTES)
        encrypted = nonce + self._cipher.encrypt(nonce, payload, key.encode("ascii"))
        try:
            saved = await self._redis.set(key, encrypted, ex=ttl, nx=True)
        except RedisError:
            raise SheetFillDatasetError("sheet_fill_dataset_unavailable") from None
        if not saved:
            raise SheetFillDatasetError("sheet_fill_dataset_unavailable")

    async def load(
        self, owner: FileArtifactOwner, session_id: str, dataset_id: str,
    ) -> StoredSheetFillDataset | None:
        key = self._key(owner, session_id, dataset_id)
        try:
            encrypted = await self._redis.get(key)
        except RedisError:
            raise SheetFillDatasetError("sheet_fill_dataset_unavailable") from None
        if not isinstance(encrypted, bytes) or len(encrypted) < _DATASET_NONCE_BYTES:
            return None
        try:
            payload = _DatasetPayload.model_validate_json(self._cipher.decrypt(
                encrypted[:_DATASET_NONCE_BYTES], encrypted[_DATASET_NONCE_BYTES:],
                key.encode("ascii"),
            ))
        except (InvalidTag, ValidationError):
            return None
        return StoredSheetFillDataset(
            plan_sha256=payload.plan_sha256,
            dataset_sha256=hashlib.sha256(dataset_json(payload.fields, payload.rows)).hexdigest(),
            source_label=payload.source_label,
            fields=payload.fields,
            rows=payload.rows,
        )

    async def touch(
        self, owner: FileArtifactOwner, session_id: str, dataset_id: str, *, ttl: int,
    ) -> bool:
        try:
            return bool(await self._redis.expire(self._key(owner, session_id, dataset_id), ttl))
        except RedisError:
            raise SheetFillDatasetError("sheet_fill_dataset_unavailable") from None

    async def aclose(self) -> None:
        await self._redis.aclose()


def dataset_json(
    fields: tuple[str, ...], rows: tuple[dict[str, str | None], ...],
) -> bytes:
    return _canonical_json({"fields": fields, "rows": rows})


_SCALAR_TYPES = (str, int, float, type(None))  # bool is an int, with its own display text.


def _is_cell_value(value: object) -> bool:
    if isinstance(value, list):
        return all(isinstance(item, _SCALAR_TYPES) for item in value)
    return isinstance(value, _SCALAR_TYPES)


def _cell_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, list):
        return "、".join(text for item in value if (text := _cell_text(item)) is not None) or None
    # Preserve lookup keys. The workbook child normalizes text when writing cells.
    text = str(value)
    return text if text and _ILLEGAL_CELL_CHARACTERS.fullmatch(text) is None else None


def _record_list(value: object) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(row, dict) for row in value)


def _dataset_paths(payload: dict[str, Any]) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    root: dict[str, Any] = {}
    for name, value in payload.items():
        if name == "actions":
            continue
        if _record_list(value):
            yield name, value
        elif isinstance(value, list) and not value:
            yield name, []
        elif isinstance(value, dict):
            members = {key: item for key, item in value.items() if key != "actions"}
            for key, item in members.items():
                if _record_list(item):
                    yield f"{name}.{key}", item
                elif isinstance(item, list) and not item:
                    yield f"{name}.{key}", []
            if (
                members
                and all(_is_cell_value(item) for item in members.values())
                and any(_cell_text(item) is not None for item in members.values())
            ):
                yield name, [members]
        elif not name.endswith("_kind") and _is_cell_value(value):
            root[name] = value
    if root:
        yield "root", [root]


def extract_turn_datasets(
    executions: Sequence[tuple[int, str, str, dict[str, Any], bool]],
) -> tuple[TurnDataset, ...]:
    """Extract datasets from already eligible, display-sanitized projections."""

    datasets: list[TurnDataset] = []
    for call_index, capability_id, capability_name, projected, is_read_view in executions:
        payload = (
            projected.get("data")
            if is_read_view or {"summary", "data"} <= projected.keys()
            else projected
        )
        if not isinstance(payload, dict):
            continue
        coverage = projected.get("coverage")
        truncated = projected.get("is_complete") is False or (
            isinstance(coverage, dict)
            and (coverage.get("has_more") is True or coverage.get("truncated") is True)
        )
        for path, records in _dataset_paths(payload):
            label = capability_name if path in {"items", "root"} else f"{capability_name}（{path}）"
            rows = tuple(
                {
                    name: _cell_text(value) for name, value in record.items()
                    if name != "actions" and 1 <= len(name) <= 64 and _is_cell_value(value)
                }
                for record in records[:DATASET_MAX_ROWS]
            )
            if not any(value is not None for row in rows for value in row.values()):
                datasets.append(TurnDataset(
                    call_index, capability_id, path, label[:120], (), (), truncated,
                ))
                continue
            fields = tuple(dict.fromkeys(name for row in rows for name in row))
            datasets.append(TurnDataset(
                call_index, capability_id, path, label[:120], fields, rows,
                truncated or len(records) > DATASET_MAX_ROWS,
            ))
    return tuple(datasets)


# ---- Model proposal (tool input; checked field by field with fixed texts) ------------


class SheetFillProposalFill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    column: StrictStr = Field(max_length=8)
    field: StrictStr = Field(max_length=64)


class SheetFillTransformAggregation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_field: StrictStr = Field(min_length=1, max_length=64)
    op: Literal["sum", "count", "min", "max"]
    field: StrictStr | None = Field(default=None, min_length=1, max_length=64)


class SheetFillTransformPivot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    column_field: StrictStr = Field(min_length=1, max_length=64)
    value_field: StrictStr | None = Field(default=None, min_length=1, max_length=64)
    agg: Literal["sum", "count"]
    fill_zero: StrictBool = True


class SheetFillTransformSort(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: StrictStr = Field(min_length=1, max_length=64)
    descending: StrictBool = False


class SheetFillTransform(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_by: list[Annotated[StrictStr, Field(min_length=1, max_length=64)]] = Field(
        default_factory=list, max_length=16,
    )
    aggregations: list[SheetFillTransformAggregation] = Field(default_factory=list, max_length=30)
    pivot: SheetFillTransformPivot | None = None
    sort_by: SheetFillTransformSort | None = None


class SheetFillProposalMapping(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sheet: StrictStr = Field(max_length=64)
    first_row: StrictInt | None = None
    last_row: StrictInt | None = None
    source: StrictStr = Field(max_length=32)
    key_column: StrictStr | None = Field(default=None, max_length=8)
    mode: Literal["append", "lookup"] | None = None
    capability_id: StrictStr | None = None
    dataset_path: StrictStr | None = None
    call_index: StrictInt | None = None
    key_field: StrictStr | None = Field(default=None, max_length=64)
    seq_column: StrictStr | None = Field(default=None, max_length=8)
    replace_existing: StrictBool = False
    footer_row: StrictInt | None = None
    fills: list[SheetFillProposalFill] = Field(min_length=1, max_length=MAX_FILLS)
    transform: SheetFillTransform | None = None


class SheetFillProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attachment_id: UUID
    mappings: list[SheetFillProposalMapping] = Field(min_length=1, max_length=MAX_MAPPINGS)
    # Sheets the model deliberately leaves blank, preserved in the confirmation plan.
    skipped_sheets: list[StrictStr] = Field(default_factory=list, max_length=100)


_TRANSFORM_FIELD_SCHEMA = {"type": "string", "minLength": 1, "maxLength": 64}
_TRANSFORM_INPUT_SCHEMA = {
    "type": "object",
    "description": "仅用于 dataset，先整理再映射，fills 和 key_field 使用整理后的字段名",
    "properties": {
        "group_by": {"type": "array", "maxItems": 16, "items": _TRANSFORM_FIELD_SCHEMA},
        "aggregations": {
            "type": "array",
            "maxItems": 30,
            "items": {
                "type": "object",
                "properties": {
                    "as_field": _TRANSFORM_FIELD_SCHEMA,
                    "op": {"type": "string", "enum": ["sum", "count", "min", "max"]},
                    "field": {
                        **_TRANSFORM_FIELD_SCHEMA,
                        "description": (
                            "参与聚合的字段名；op 为 sum/min/max 时必填，"
                            "count 省略时计行数、提供时计非空值数"
                        ),
                    },
                },
                "required": ["as_field", "op"],
                "additionalProperties": False,
            },
        },
        "pivot": {
            "type": "object",
            "properties": {
                "column_field": _TRANSFORM_FIELD_SCHEMA,
                "value_field": {
                    **_TRANSFORM_FIELD_SCHEMA,
                    "description": (
                        "透视汇总值字段名；agg 为 sum 时必填，"
                        "count 省略时计行数、提供时计非空值数"
                    ),
                },
                "agg": {"type": "string", "enum": ["sum", "count"]},
                "fill_zero": {"type": "boolean", "default": True},
            },
            "required": ["column_field", "agg"],
            "additionalProperties": False,
        },
        "sort_by": {
            "type": "object",
            "properties": {
                "field": _TRANSFORM_FIELD_SCHEMA,
                "descending": {"type": "boolean", "default": False},
            },
            "required": ["field"],
            "additionalProperties": False,
        },
    },
    "additionalProperties": False,
}


TRANSFORM_INPUT_SCHEMA = _TRANSFORM_INPUT_SCHEMA

PROPOSAL_INPUT_SCHEMA: dict[str, Any] = {  # fixed, code-owned schema
    "type": "object",
    "properties": {
        "attachment_id": {
            "type": "string", "description": "attachments 中的 attachment_id",
        },
        "mappings": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_MAPPINGS,
            "items": {
                "type": "object",
                "properties": {
                    "sheet": {"type": "string", "description": "工作表名称"},
                    "first_row": {
                        "type": "integer", "minimum": 2,
                        "description": "表头之后的起始行，可省略，默认 header_row_end + 1",
                    },
                    "last_row": {
                        "type": "integer", "minimum": 2,
                        "description": "append 默认按数据集行数填入，其余来源默认工作表末行",
                    },
                    "source": {
                        "type": "string", "enum": ["oa_pending", "document", "dataset"],
                    },
                    "key_column": {
                        "type": "string", "description": "查找键所在列字母，如 A，append 省略",
                    },
                    "mode": {
                        "type": "string", "enum": ["append", "lookup"],
                        "description": "提供 key_column 默认 lookup，省略则默认 append",
                    },
                    "capability_id": {
                        "type": "string",
                        "description": "只读查询的能力标识，仅一次合资格执行时可省略",
                    },
                    "dataset_path": {
                        "type": "string",
                        "description": "结果中的数据集路径，如 items 或 root，唯一时可省略",
                    },
                    "call_index": {
                        "type": "integer", "minimum": 1,
                        "description": "查询序号，从 1 开始。同一工具在本轮调用多次时必填",
                    },
                    "key_field": {
                        "type": "string", "maxLength": 64, "minLength": 1,
                        "description": "lookup 用此字段匹配工作表 key_column，append 省略",
                    },
                    "seq_column": {
                        "type": "string",
                        "description": (
                            "仅 append：自动写入 1..N 序号的列字母"
                            "（如表头有“序号”列则传 A），不要放入 fills"
                        ),
                    },
                    "replace_existing": {
                        "type": "boolean", "default": False,
                        "description": (
                            "仅 append：rows 中存在示例行或预置序号行需替换重填时"
                            "设为 true，系统会复制首行样式"
                        ),
                    },
                    "footer_row": {
                        "type": "integer", "minimum": 2,
                        "description": (
                            "仅 append：表尾已有合计/总计行（如第 6 行含“合计”）时"
                            "填该行号，系统会将其整体下移并自动汇总各数值列"
                        ),
                    },
                    "transform": _TRANSFORM_INPUT_SCHEMA,
                    "fills": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_FILLS,
                        "items": {
                            "type": "object",
                            "properties": {
                                "column": {"type": "string", "description": "要填写的列字母"},
                                "field": {
                                    "type": "string", "minLength": 1, "maxLength": 64,
                                    "description": "来源中实际存在的字段名",
                                },
                            },
                            "required": ["column", "field"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["sheet", "source", "fills"],
                "additionalProperties": False,
            },
        },
        "skipped_sheets": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "缺少可用来源、没有可填写的列，或用户明确说不填的工作表名称。"
                "表头非空且行数大于 header_row_end 的工作表都必须出现在 mappings 或这里"
            ),
        },
    },
    "required": ["attachment_id", "mappings"],
    "additionalProperties": False,
}


def _invalid(reason: str) -> SheetFillRejected:
    return SheetFillRejected("sheet_fill_proposal_invalid", _INVALID_MESSAGES[reason])


def _header_at(header: tuple[str, ...], letters: str) -> str | None:
    if _COLUMN.fullmatch(letters) is None:
        return None
    index = column_index(letters)
    if index > min(len(header), _HEADER_COLUMNS):
        return None
    text = header[index - 1]
    return text if text.strip() else None


class _DatasetReference(TypedDict):
    source_label: str
    dataset_id: str
    dataset_sha256: str
    dataset_rows: int
    dataset_truncated: bool


def _dataset_mode(item: SheetFillProposalMapping) -> Literal["append", "lookup"]:
    return item.mode or ("lookup" if item.key_column is not None else "append")


def validate_plan(
    proposal: SheetFillProposal,
    inspection: ChatInputInspection,
    *,
    dataset_refs: Mapping[str, _DatasetReference] | None = None,
) -> SheetFillPlan:
    """Pure check of a proposal against one inspected attachment; raises SheetFillRejected."""

    descriptor = inspection.descriptor
    if proposal.attachment_id != descriptor.artifact_id:
        raise _invalid("attachment")
    sheets = {sheet.name: sheet for sheet in descriptor.sheets}
    seen: set[str] = set()
    questions = 0
    mappings: list[SheetFillPlanMapping] = []
    for item in proposal.mappings:
        sheet = sheets.get(item.sheet)
        if sheet is None:
            raise _invalid("sheet")
        if item.sheet in seen:
            raise _invalid("duplicate_sheet")
        seen.add(item.sheet)
        if sheet.max_row is None or sheet.max_column is None or sheet.header is None:
            raise SheetFillRejected("sheet_fill_sheet_size_unknown", _SIZE_UNKNOWN_MESSAGE)
        if item.source != "dataset" and item.transform is not None:
            raise _invalid("transform_source")
        ref = dataset_refs.get(item.sheet) if dataset_refs is not None else None
        mode = _dataset_mode(item) if item.source == "dataset" else None
        catalog = FIELD_CATALOG.get(item.source)
        if catalog is None and (mode is None or ref is None):
            raise _invalid("source")
        if catalog is not None and len(item.fills) > MAX_LEGACY_FILLS:
            raise _invalid("fill_column")
        header_end = sheet.header_row_end
        first = header_end + 1 if item.first_row is None else item.first_row
        max_row = sheet.max_row
        if mode == "append":
            assert ref is not None
            max_row = min(first + ref["dataset_rows"] - 1, MAX_EXCEL_ROW)
        last = max_row if item.last_row is None else item.last_row
        if not header_end + 1 <= first <= last <= max_row:
            raise _invalid("dataset_rows" if mode == "append" else "rows")
        rows = last - first + 1
        if mode is not None and rows > DATASET_MAX_ROWS:
            raise _invalid("dataset_rows")
        if item.source == "oa_pending" and rows > OA_MAX_ROWS:
            raise SheetFillRejected("sheet_fill_too_many_rows", _TOO_MANY_ROWS_MESSAGE)
        if item.source == "document":
            questions += rows

        key_column = item.key_column.strip().upper() if item.key_column is not None else None
        key_header = _header_at(sheet.header, key_column) if key_column is not None else None
        seq_column = item.seq_column.strip().upper() if item.seq_column is not None else None
        seq_header = _header_at(sheet.header, seq_column) if seq_column is not None else None
        if mode != "append" and (
            seq_column is not None or item.replace_existing or item.footer_row is not None
        ):
            raise _invalid("append_options")
        if mode == "append":
            if key_column is not None or item.key_field is not None:
                raise _invalid("dataset_keys")
            if seq_column is not None and seq_header is None:
                raise _invalid("seq_column")
            if item.footer_row is not None and (
                not first <= item.footer_row <= sheet.max_row
                or last + 1 > MAX_EXCEL_ROW
            ):
                raise _invalid("footer_row")
        elif key_header is None:
            raise _invalid("key_column")
        elif mode == "lookup" and item.key_field is None:
            raise _invalid("dataset_keys")

        targets: list[dict[str, str]] = []
        columns = {c for c in (key_column, seq_column) if c is not None}
        for fill in item.fills:
            column = fill.column.strip().upper()
            header = _header_at(sheet.header, column)
            if header is None or column in columns:
                raise _invalid("fill_column")
            columns.add(column)
            if catalog is not None and fill.field not in catalog[1]:
                raise _invalid("field")
            targets.append({"column": column, "header": header, "field": fill.field})
        if mode is not None:
            assert ref is not None
            keys = {"key_column": key_column, "key_header": key_header, "key_field": item.key_field}
            append_extra: dict[str, Any] = {}
            if mode == "append":
                if seq_column is not None and seq_header is not None:
                    append_extra["seq_column"] = seq_column
                    append_extra["seq_header"] = seq_header
                if item.replace_existing:
                    append_extra["replace_existing"] = True
                if item.footer_row is not None:
                    append_extra["footer_row"] = item.footer_row
            mappings.append(SheetFillDatasetMapping.model_validate({
                "sheet": item.sheet, "first_row": first, "last_row": last,
                "source": "dataset", "mode": mode, "fills": targets, **ref,
                **(keys if mode == "lookup" else append_extra),
            }))
        else:
            assert key_column is not None and key_header is not None
            mappings.append(SheetFillMapping(
                sheet=item.sheet, first_row=first, last_row=last,
                source=cast(SheetFillSource, item.source),  # checked against FIELD_CATALOG
                key_column=key_column, key_header=key_header,
                fills=tuple(SheetFillTarget.model_validate(target) for target in targets),
            ))
    if questions > DOCUMENT_MAX_QUESTIONS:
        raise SheetFillRejected("sheet_fill_too_many_rows", _TOO_MANY_ROWS_MESSAGE)
    mapped = {mapping.sheet for mapping in mappings}
    skipped = proposal.skipped_sheets
    if len(set(skipped)) != len(skipped) or any(
        name not in sheets or name in mapped for name in skipped
    ):
        raise _invalid("skipped")
    return SheetFillPlan(
        plan_version=1,
        artifact_id=descriptor.artifact_id,
        sha256=inspection.sha256,
        filename=descriptor.filename,
        mappings=tuple(mappings),
        skipped_sheets=tuple(proposal.skipped_sheets),
    )


def _require_coverage(proposal: SheetFillProposal, inspection: ChatInputInspection) -> None:
    """Every sheet whose recorded size (the row count the model sees) exceeds the header end
    and whose header is not blank is either mapped or explicitly skipped. The recorded size
    may count formatted blank rows; such a sheet is simply listed in ``skipped_sheets``."""

    named = {item.sheet for item in proposal.mappings} | set(proposal.skipped_sheets)
    for sheet in inspection.descriptor.sheets:
        has_rows = sheet.max_row is not None and sheet.max_row > sheet.header_row_end
        has_header = sheet.header is not None and any(text.strip() for text in sheet.header)
        if has_rows and has_header and sheet.name not in named:
            raise _invalid("coverage")


def proposal_from_plan(plan: SheetFillPlan) -> SheetFillProposal:
    return SheetFillProposal(
        attachment_id=plan.artifact_id,
        skipped_sheets=list(plan.skipped_sheets),
        mappings=[
            SheetFillProposalMapping(
                sheet=mapping.sheet,
                first_row=mapping.first_row,
                last_row=mapping.last_row,
                source=mapping.source,
                key_column=mapping.key_column,
                mode=mapping.mode if mapping.source == "dataset" else None,
                key_field=mapping.key_field if mapping.source == "dataset" else None,
                seq_column=mapping.seq_column if mapping.source == "dataset" else None,
                replace_existing=(
                    mapping.replace_existing if mapping.source == "dataset" else False
                ),
                footer_row=mapping.footer_row if mapping.source == "dataset" else None,
                fills=[
                    SheetFillProposalFill(column=fill.column, field=fill.field)
                    for fill in mapping.fills
                ],
            )
            for mapping in plan.mappings
        ],
    )


def _dataset_fields(mapping: SheetFillDatasetMapping | SheetFillProposalMapping) -> set[str]:
    fields = {fill.field for fill in mapping.fills}
    if mapping.key_field is not None:
        fields.add(mapping.key_field)
    return fields


def _dataset_rejection(message: str, datasets: Sequence[TurnDataset]) -> SheetFillRejected:
    lines: list[str] = []
    for dataset in datasets[:12]:
        if dataset.rows:
            fields = "、".join(dataset.fields[:50]) + ("…" if len(dataset.fields) > 50 else "")
            lines.append(
                f"[#{dataset.call_index}] {dataset.capability_id} / {dataset.dataset_path}"
                f"（{len(dataset.rows)}行，字段：{fields}）"
            )
        else:
            lines.append(
                f"[#{dataset.call_index}] {dataset.capability_id} / {dataset.dataset_path}（0行）"
            )
    schema = "\n".join(lines)
    return SheetFillRejected(
        "sheet_fill_proposal_invalid", f"{message}\n{schema}" if schema else message,
    )


_DatasetRow = dict[str, str | None]


def parse_decimal(text: str) -> Decimal | None:
    text = text.strip()
    if "_" in text:
        return None
    if "," in text:
        if _GROUPED_NUMBER.fullmatch(text) is None:
            return None
        text = text.replace(",", "")
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def format_decimal(value: Decimal) -> str:
    if value.is_zero():
        return "0"
    exponent = cast(int, value.as_tuple().exponent)
    if max(value.adjusted() + 1, -exponent) > DATASET_MAX_BYTES:
        raise SheetFillRejected("sheet_fill_dataset_too_large", _DATASET_TOO_LARGE_MESSAGE)
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def sum_decimals(values: Iterable[Decimal]) -> Decimal:
    numbers = [value for value in values if not value.is_zero()]
    if not numbers:
        return Decimal(0)
    # Align the inputs at their smallest exponent and leave room for a carry per row count.
    exponent = min(cast(int, value.as_tuple().exponent) for value in numbers)
    span = max(value.adjusted() for value in numbers) - exponent + 1
    if span > DATASET_MAX_BYTES:
        raise SheetFillRejected("sheet_fill_dataset_too_large", _DATASET_TOO_LARGE_MESSAGE)
    precision = span + len(str(len(numbers)))
    with localcontext(Context(prec=precision, Emin=MIN_EMIN, Emax=MAX_EMAX)):
        try:
            return sum(numbers[1:], numbers[0])
        except Overflow:
            raise SheetFillRejected(
                "sheet_fill_dataset_too_large", _DATASET_TOO_LARGE_MESSAGE,
            ) from None


def _numeric_keys(values: Iterable[str]) -> dict[str, Decimal] | None:
    numbers: dict[str, Decimal] = {}
    for value in values:
        number = parse_decimal(value)
        if number is None:
            return None
        numbers[value] = number
    return numbers


def _column_values(rows: Sequence[_DatasetRow], name: str) -> Iterator[str]:
    return (value for row in rows if (value := row.get(name)) is not None and value.strip())


def _aggregate(
    rows: Sequence[_DatasetRow],
    name: str | None,
    op: Literal["sum", "count", "min", "max"],
    dataset: TurnDataset,
    numeric_keys: Mapping[str, Decimal] | None = None,
) -> str | None:
    if name is None:
        return str(len(rows))
    values = list(_column_values(rows, name))
    if op == "count":
        return str(len(values))
    if not values:
        return None
    if op == "sum":
        numbers = _numeric_keys(values)
        if numbers is None:
            raise _dataset_rejection(f"字段 {name} 含有非数字值，不能求和。", (dataset,))
        return format_decimal(sum_decimals(numbers[value] for value in values))
    extreme = min if op == "min" else max
    if numeric_keys is not None:
        return format_decimal(extreme(numeric_keys[value] for value in values))
    return extreme(values)


def _sort_dataset(dataset: TurnDataset, sort: SheetFillTransformSort) -> TurnDataset:
    if sort.field not in dataset.fields:
        raise _dataset_rejection("sort_by.field 必须是整理后的可用字段。", (dataset,))
    present: list[tuple[str, _DatasetRow]] = []
    missing: list[_DatasetRow] = []
    for row in dataset.rows:
        value = row.get(sort.field)
        if value is None or not value.strip():
            missing.append(row)
        else:
            present.append((value, row))
    numbers = _numeric_keys(value for value, _ in present)
    present.sort(
        key=lambda entry: entry[0] if numbers is None else numbers[entry[0]],
        reverse=sort.descending,
    )
    return replace(dataset, rows=tuple(row for _, row in present) + tuple(missing))


def _apply_transform(dataset: TurnDataset, transform: SheetFillTransform) -> TurnDataset:
    group_by = transform.group_by
    pivot = transform.pivot
    sort = transform.sort_by
    if not (group_by or transform.aggregations or pivot is not None):
        if sort is None:
            raise _dataset_rejection("transform 至少需要一项整理规则。", (dataset,))
        return _sort_dataset(dataset, sort)

    group_fields = set(group_by)
    if len(group_fields) != len(group_by) or not group_fields.issubset(dataset.fields):
        raise _dataset_rejection("group_by 必须使用可用字段且不能重复。", (dataset,))
    aggregations: dict[str, SheetFillTransformAggregation] = {}
    for aggregation in transform.aggregations:
        name = aggregation.as_field.strip()
        if not name or name in group_fields or name in aggregations:
            raise _dataset_rejection("as_field 不能为空或与其他输出字段重名。", (dataset,))
        if aggregation.field not in dataset.fields and (
            aggregation.op != "count" or aggregation.field is not None
        ):
            raise _dataset_rejection("aggregation.field 必须是可用字段，计行数可省略。", (dataset,))
        aggregations[name] = aggregation
    extreme_fields = {
        aggregation.field for aggregation in aggregations.values()
        if aggregation.op in {"min", "max"}
    }
    numeric_keys: dict[str | None, dict[str, Decimal] | None] = {
        name: _numeric_keys(_column_values(dataset.rows, name))
        for name in extreme_fields if name is not None
    }

    pivot_columns: tuple[str, ...] = ()
    if pivot is not None:
        if pivot.column_field not in dataset.fields or pivot.column_field in group_fields:
            raise _dataset_rejection("pivot.column_field 必须是可用的非分组字段。", (dataset,))
        if pivot.value_field not in dataset.fields and (
            pivot.agg != "count" or pivot.value_field is not None
        ):
            raise _dataset_rejection("pivot.value_field 必须是可用字段，计行数可省略。", (dataset,))
        pivot_columns = tuple(dict.fromkeys(
            value.strip() for value in _column_values(dataset.rows, pivot.column_field)
        ))
        if not 1 <= len(pivot_columns) <= MAX_PIVOT_COLUMNS:
            raise _dataset_rejection(f"透视需要 1 至 {MAX_PIVOT_COLUMNS} 个非空列名。", (dataset,))
        if any(
            len(name) > 64 or name in group_fields or name in aggregations
            for name in pivot_columns
        ):
            raise _dataset_rejection("透视列名不可超过 64 字符或与其他输出字段重名。", (dataset,))

    groups: dict[tuple[str | None, ...], list[_DatasetRow]] = {}
    for row in dataset.rows:
        key = tuple(
            (value.strip() or None) if value is not None else None
            for value in (row.get(name) for name in group_by)
        )
        groups.setdefault(key, []).append(row)
    output: list[_DatasetRow] = []
    total_chars = 0
    for key, rows in groups.items():
        result = dict(zip(group_by, key, strict=True))
        if pivot is not None:
            buckets: dict[str, list[_DatasetRow]] = {}
            for row in rows:
                if column := (row.get(pivot.column_field) or "").strip():
                    buckets.setdefault(column, []).append(row)
            for column in pivot_columns:
                bucket = buckets.get(column)
                if bucket is None:
                    result[column] = "0" if pivot.fill_zero else None
                else:
                    value = _aggregate(bucket, pivot.value_field, pivot.agg, dataset)
                    result[column] = "0" if value is None and pivot.fill_zero else value
        for name, aggregation in aggregations.items():
            result[name] = _aggregate(
                rows, aggregation.field, aggregation.op, dataset,
                numeric_keys.get(aggregation.field),
            )
        total_chars += sum(len(value) for value in result.values() if value is not None)
        if total_chars > DATASET_MAX_BYTES:
            raise SheetFillRejected("sheet_fill_dataset_too_large", _DATASET_TOO_LARGE_MESSAGE)
        output.append(result)
    fields = (*group_by, *pivot_columns, *aggregations)
    effective = replace(dataset, fields=fields, rows=tuple(output))
    return _sort_dataset(effective, sort) if sort is not None else effective


def _transform_summary(
    transform: SheetFillTransform, item: SheetFillProposalMapping, header: tuple[str, ...],
) -> str:
    columns = [(fill.field, fill.column) for fill in item.fills]
    if item.key_field is not None and item.key_column is not None:
        columns.insert(0, (item.key_field, item.key_column))
    labels: dict[str, str] = {}
    for name, column in columns:
        if title := _header_at(header, column.strip().upper()):
            labels.setdefault(name, title.rsplit(" / ", 1)[-1])

    operations = {"sum": "求和", "count": "计数", "min": "取最小值", "max": "取最大值"}
    parts: list[str] = []
    if transform.group_by:
        groups = "、".join(labels.get(name, name) for name in transform.group_by)
        parts.append(f"按{groups}分组")
    if transform.pivot is not None:
        name = transform.pivot.column_field
        parts.append(f"按{labels.get(name, name)}透视{operations[transform.pivot.agg]}")
    for aggregation in transform.aggregations:
        name = aggregation.as_field.strip()
        parts.append(f"{labels.get(name, name)}{operations[aggregation.op]}")
    if transform.sort_by is not None:
        name = transform.sort_by.field
        direction = "降序" if transform.sort_by.descending else "升序"
        parts.append(f"按{labels.get(name, name)}{direction}")
    return "，".join(parts)


def _select_dataset(
    item: SheetFillProposalMapping,
    datasets: tuple[TurnDataset, ...],
    calls: Mapping[int, str],
) -> TurnDataset:
    if item.capability_id is None and len(calls) != 1:
        raise _dataset_rejection("本轮有多次查询，请指定 capability_id。", datasets)
    capability_id = (
        next(iter(calls.values())) if item.capability_id is None
        else item.capability_id.replace("__", ".")
    )
    indexes = {
        index for index, capability in calls.items()
        if capability == capability_id and (item.call_index is None or index == item.call_index)
    }
    if len(indexes) > 1:
        raise _dataset_rejection("该查询执行了多次，请指定 call_index。", datasets)
    candidates = [
        dataset for dataset in datasets if dataset.call_index in indexes
        and (item.dataset_path is None or dataset.dataset_path == item.dataset_path)
    ]
    if not candidates:
        raise _dataset_rejection("所选查询或数据集为空或不存在，请核对来源和路径。", datasets)
    if len(candidates) > 1:
        raise _dataset_rejection(
            "所选查询有多个结果，请指定唯一的 dataset_path 和 call_index。", candidates,
        )
    selected = candidates[0]
    if not selected.rows:
        raise _dataset_rejection("所选查询或数据集为空，不能用于填表。", datasets)
    return selected


_SOURCE_REFUSAL_MESSAGES = {
    "oa_unbound": "用户尚未在软件中心授权 OA，不能用 OA 待办填表；请提示用户先授权 OA。",
    "oa_session_expired": "OA 登录已失效，不能用 OA 待办填表；请提示用户到软件中心重新授权 OA。",
    "oa_unavailable": "OA 暂不可用，不能用 OA 待办填表；请提示用户稍后重试。",
    "sheet_fill_document_forbidden": "当前用户不能使用固定文档问答填表。",
}


class SheetFillAdmission:
    """Checks shared by the chat proposal tool and the job admission (API process)."""

    def __init__(
        self,
        *,
        files: FileArtifactService,
        identity_mapping: IdentityMappingPort | None,
        document_qa: DocumentQAService | None,
        oa_session_probe: OASessionProbe | None = None,
        oa_session_keeper: OASessionKeeper | None = None,
        dataset_store: SheetFillDatasetStore | None = None,
    ) -> None:
        self._files = files
        self._identity_mapping = identity_mapping
        self._document_qa = document_qa
        self._oa_session_probe = oa_session_probe
        self._oa_session_keeper = oa_session_keeper
        self._dataset_store = dataset_store

    async def _inspect(
        self, principal: Principal, session_id: str, artifact_id: UUID
    ) -> ChatInputInspection:
        owner = FileArtifactOwner(
            tenant_id=principal.org_ctx.tenant_id, ai_user_id=principal.ai_user_id
        )
        try:
            return await self._files.inspect_chat_input(owner, session_id, artifact_id)
        except (ChatAttachmentError, FileArtifactError):
            raise SheetFillRejected(
                "sheet_fill_source_changed", _SOURCE_CHANGED_MESSAGE
            ) from None

    async def _source_refusal(
        self,
        principal: Principal,
        plan: SheetFillPlan,
        *,
        session_probe: OASessionProbe | None = None,
        session_keeper: OASessionKeeper | None = None,
    ) -> str | None:
        sources = {mapping.source for mapping in plan.mappings}
        if "document" in sources and (
            self._document_qa is None
            or not self._document_qa.permits(
                tenant_id=principal.org_ctx.tenant_id, ai_user_id=principal.ai_user_id
            )
        ):
            return "sheet_fill_document_forbidden"
        if "oa_pending" in sources:
            return await oa_binding_refusal(
                self._identity_mapping, principal, session_probe=session_probe,
                session_keeper=session_keeper,
            )
        return None

    async def propose(
        self, principal: Principal, session_id: str, proposal: SheetFillProposal, *,
        datasets: tuple[TurnDataset, ...] = (), blocked_temporary: bool = False,
        dataset_calls: Mapping[int, str] | None = None,
    ) -> SheetFillPlan:
        plan, _ = await self.propose_checked(
            principal, session_id, proposal,
            datasets=datasets, blocked_temporary=blocked_temporary, dataset_calls=dataset_calls,
        )
        return plan

    async def propose_checked(
        self, principal: Principal, session_id: str, proposal: SheetFillProposal, *,
        datasets: tuple[TurnDataset, ...] = (), blocked_temporary: bool = False,
        dataset_calls: Mapping[int, str] | None = None,
    ) -> tuple[SheetFillPlan, bool]:
        dataset_items = [
            (index, item)
            for index, item in enumerate(proposal.mappings)
            if item.source == "dataset"
        ]
        if dataset_items:
            if self._dataset_store is None:
                raise SheetFillRejected(
                    "sheet_fill_dataset_unavailable", _DATASET_UNAVAILABLE_MESSAGE,
                )
            if blocked_temporary:
                raise _dataset_rejection("受限临时来源不支持填表保存。", ())
            if not any(dataset.rows for dataset in datasets):
                raise _dataset_rejection("本轮没有可用的非空数据集，请先调用可导出的只读查询。", ())
        inspection = await self._inspect(principal, session_id, proposal.attachment_id)
        calls = dataset_calls or {}
        headers = {sheet.name: sheet.header for sheet in inspection.descriptor.sheets}
        effective_datasets: list[TurnDataset] = []
        effective_by_sheet: dict[str, TurnDataset] = {}
        raw_by_sheet: dict[str, TurnDataset] = {}
        item_by_sheet: dict[str, SheetFillProposalMapping] = {}
        refs: dict[str, _DatasetReference] = {}
        snapshots: dict[str, tuple[tuple[str, ...], tuple[dict[str, str | None], ...]]] = {}
        for mapping_index, item in dataset_items:
            raw_dataset = _select_dataset(item, datasets, calls)
            dataset = raw_dataset
            source_label = dataset.source_label
            if item.transform is not None:
                dataset = _apply_transform(dataset, item.transform)
                summary = _transform_summary(item.transform, item, headers.get(item.sheet) or ())
                text = f"{source_label} · {summary}"
                source_label = text if len(text) <= 120 else text[:119] + "…"
            effective_datasets.append(dataset)
            effective_by_sheet[item.sheet] = dataset
            raw_by_sheet[item.sheet] = raw_dataset
            item_by_sheet[item.sheet] = item
            fields = tuple(sorted(_dataset_fields(item)))
            missing_fields = [name for name in fields if name not in dataset.fields]
            if missing_fields:
                pivot_hint = missing_field_pivot_hint(raw_dataset, missing_fields)
                base_msg = (
                    f"mappings[{mapping_index}] 的字段不在整理后的可用字段内。"
                    if item.transform is not None
                    else _INVALID_MESSAGES["field"]
                )
                message = f"{base_msg}{pivot_hint}" if pivot_hint else base_msg
                raise _dataset_rejection(message, (dataset,))
            rows = tuple({name: row.get(name) for name in fields} for row in dataset.rows)
            encoded = dataset_json(fields, rows)
            if len(encoded) > DATASET_MAX_BYTES:
                raise SheetFillRejected(
                    "sheet_fill_dataset_too_large", _DATASET_TOO_LARGE_MESSAGE,
                )
            refs[item.sheet] = {
                "source_label": source_label,
                "dataset_id": secrets.token_urlsafe(24),
                "dataset_sha256": hashlib.sha256(encoded).hexdigest(),
                "dataset_rows": len(rows),
                "dataset_truncated": dataset.truncated,
            }
            snapshots[item.sheet] = (fields, rows)
        try:
            plan = validate_plan(proposal, inspection, dataset_refs=refs)
        except SheetFillRejected as rejected:
            if dataset_items and rejected.code == "sheet_fill_proposal_invalid":
                available: Sequence[TurnDataset] = datasets
                if any(item.transform is not None for _, item in dataset_items):
                    seen_sources = {(ds.call_index, ds.dataset_path) for ds in effective_datasets}
                    available = effective_datasets + [
                        ds
                        for ds in datasets
                        if (ds.call_index, ds.dataset_path) not in seen_sources
                    ]
                raise _dataset_rejection(rejected.message, available) from None
            raise
        _require_coverage(proposal, inspection)
        sheets_by_name = {sheet.name: sheet for sheet in inspection.descriptor.sheets}
        for mapping in plan.mappings:
            if mapping.source != "dataset":
                continue
            sheet_ds = effective_by_sheet[mapping.sheet]
            raw_ds = raw_by_sheet[mapping.sheet]
            proposal_item = item_by_sheet[mapping.sheet]
            hints: list[str] = []
            seen_fields: set[str] = set()
            dup_field: str | None = None
            for fill in mapping.fills:
                if fill.field in seen_fields:
                    dup_field = fill.field
                    break
                seen_fields.add(fill.field)
            if (
                dup_field is not None
                and (proposal_item.transform is None or proposal_item.transform.pivot is None)
                and len(raw_ds.fields) >= 3
            ):
                hints.append(
                    f"多列映射到了同一字段「{dup_field}」，"
                    "请用 transform（group_by + pivot）把分类值透视为独立列，"
                    "并用透视后的具体列名分别映射到各列"
                )
            sheet_info = sheets_by_name[mapping.sheet]
            if sheet_info.sample_rows:
                footer_hint = next(
                    (
                        row.row
                        for row in reversed(sheet_info.sample_rows)
                        if mapping.first_row <= row.row
                        and any(
                            re.sub(r"\s+", "", text).rstrip("：:") in {"合计", "总计", "小计"}
                            for _, text in row.cells
                        )
                    ),
                    None,
                )
                if mapping.mode == "lookup" and mapping.key_column is not None:
                    sample_complete = (
                        sheet_info.max_row is not None
                        and mapping.last_row <= 200
                        and not sheet_info.sample_rows_truncated
                    )
                    in_range = [
                        row
                        for row in sheet_info.sample_rows
                        if mapping.first_row <= row.row <= mapping.last_row
                    ]
                    if sample_complete and in_range:
                        fill_cols = [fill.column for fill in mapping.fills]
                        has_fillable = any(
                            bool(dict(row.cells).get(mapping.key_column, "").strip())
                            and any(
                                not dict(row.cells).get(col, "").strip() for col in fill_cols
                            )
                            for row in in_range
                        )
                        if not has_fillable:
                            lookup_hint = (
                                f"工作表「{mapping.sheet}」目标行中的 {mapping.key_column} 列"
                                "仅有示例行（目标列已有内容）或缺少待查键值，lookup 会填出 0 格；"
                                "请改用 mode=append、replace_existing=true"
                                "（省略 key_column 和 key_field，按行重填全部数据）"
                            )
                            if footer_hint is not None:
                                lookup_hint += f"，并设置 footer_row={footer_hint}"
                            hints.append(lookup_hint)
                elif mapping.mode == "append":
                    data_end = (
                        min(mapping.last_row, mapping.footer_row - 1)
                        if mapping.footer_row is not None
                        else mapping.last_row
                    )
                    occupied = [
                        row.row
                        for row in sheet_info.sample_rows
                        if mapping.first_row <= row.row <= data_end
                    ]
                    if occupied and not mapping.replace_existing:
                        occ_hint = (
                            f"工作表「{mapping.sheet}」第 {occupied[0]} 行已有示例或预置内容，"
                            "直接 append 会失败。"
                            "若需替换示例行并按行重填，请设置 replace_existing=true"
                        )
                        if footer_hint is not None and mapping.footer_row is None:
                            occ_hint += (
                                f"；第 {footer_hint} 行像是底部合计行，"
                                f"请同时设置 footer_row={footer_hint}"
                            )
                        hints.append(occ_hint)
                    elif footer_hint is not None and mapping.footer_row is None:
                        hints.append(
                            f"工作表「{mapping.sheet}」第 {footer_hint} 行像是底部合计行，"
                            f"请设置 footer_row={footer_hint} 以保留并自动下移合计行"
                        )
            if hints:
                raise _dataset_rejection("；".join(hints) + "。", (sheet_ds,))
        digest = plan_digest(plan) if refs else ""
        refused = await self._source_refusal(
            principal, plan, session_probe=self._oa_session_probe,
            session_keeper=self._oa_session_keeper,
        )
        if refused is not None:
            raise SheetFillRejected(refused, _SOURCE_REFUSAL_MESSAGES[refused])
        if refs:
            assert self._dataset_store is not None
            owner = FileArtifactOwner(principal.org_ctx.tenant_id, principal.ai_user_id)
            for sheet, ref in refs.items():
                fields, rows = snapshots[sheet]
                try:
                    await self._dataset_store.save(
                        owner, session_id, ref["dataset_id"],
                        StoredSheetFillDataset(
                            digest, ref["dataset_sha256"], ref["source_label"], fields, rows,
                        ),
                        ttl=_PROPOSED_DATASET_TTL_SECONDS,
                    )
                except SheetFillDatasetError as error:
                    raise SheetFillRejected(error.code, _DATASET_UNAVAILABLE_MESSAGE) from None
        return plan, inspection.unsupported_objects

    async def admit(
        self, principal: Principal, session_id: str | None, params: BaseModel
    ) -> str | None:
        if session_id is None:
            return "report_session_required"
        assert isinstance(params, SheetFillPlan)
        dataset_mappings = tuple(
            mapping for mapping in params.mappings if mapping.source == "dataset"
        )
        refs: dict[str, _DatasetReference] = {
            mapping.sheet: {
                "source_label": mapping.source_label,
                "dataset_id": mapping.dataset_id,
                "dataset_sha256": mapping.dataset_sha256,
                "dataset_rows": mapping.dataset_rows,
                "dataset_truncated": mapping.dataset_truncated,
            }
            for mapping in dataset_mappings
        }
        try:
            encoded = _plan_json(params) if dataset_mappings else None
            inspection = await self._inspect(principal, session_id, params.artifact_id)
            if inspection.sha256 != params.sha256:
                return "sheet_fill_source_changed"
            plan = validate_plan(proposal_from_plan(params), inspection, dataset_refs=refs)
        except SheetFillRejected as rejected:
            if rejected.code == "sheet_fill_proposal_invalid":
                return "sheet_fill_source_changed"
            return rejected.code
        if plan != params:
            # Header texts, file name or defaults differ from what the card showed.
            return "sheet_fill_source_changed"
        if refusal := await self._source_refusal(principal, plan):
            return refusal
        if dataset_mappings:
            assert encoded is not None
            if self._dataset_store is None:
                return "sheet_fill_dataset_unavailable"
            owner = FileArtifactOwner(principal.org_ctx.tenant_id, principal.ai_user_id)
            actual_plan_sha256 = hashlib.sha256(encoded).hexdigest()
            try:
                for mapping in dataset_mappings:
                    stored = await self._dataset_store.load(owner, session_id, mapping.dataset_id)
                    if (
                        stored is None
                        or stored.dataset_sha256 != mapping.dataset_sha256
                        or not hmac.compare_digest(stored.plan_sha256, actual_plan_sha256)
                        or stored.source_label != mapping.source_label
                        or len(stored.rows) != mapping.dataset_rows
                    ):
                        return "sheet_fill_dataset_expired"
                for mapping in dataset_mappings:
                    if not await self._dataset_store.touch(
                        owner, session_id, mapping.dataset_id, ttl=_ADMITTED_DATASET_TTL_SECONDS,
                    ):
                        return "sheet_fill_dataset_expired"
            except SheetFillDatasetError as error:
                return error.code
        return None


def sheet_fill_kind(
    tenant_id: str,
    *,
    admission: SheetFillAdmission | None = None,
    handler: JobHandler = executed_by_worker,
) -> JobKindSpec:
    """Read-only for external systems; the worker registers it without an admission."""

    return JobKindSpec(
        name=SHEET_FILL_KIND,
        external_effect="read_only",
        parse_params=parse_sheet_fill_plan,
        handler=handler,
        authorize=lambda principal: principal.org_ctx.tenant_id == tenant_id,
        admit=None if admission is None else admission.admit,
    )


def missing_field_pivot_hint(
    raw_dataset: TurnDataset, missing: Sequence[str]
) -> str | None:
    """Detect when missing target fields are actually values of a categorical column."""

    missing_set = {name.strip() for name in missing if name.strip()}
    if not missing_set:
        return None
    for col_name in raw_dataset.fields:
        values = {v.strip() for v in _column_values(raw_dataset.rows, col_name)}
        matched = [name for name in missing if name.strip() in values]
        if matched:
            sample = "、".join(matched[:4])
            return (
                f"字段「{sample}」实际是原数据「{col_name}」列的取值而非列名，"
                f"请在 transform 中设置 pivot（column_field=\"{col_name}\"，"
                f"并将 \"{col_name}\" 从 group_by 移出）将其透视为独立列。"
            )
    return None


def select_and_transform_dataset(
    *,
    datasets: tuple[TurnDataset, ...],
    calls: Mapping[int, str],
    capability_id: str | None,
    dataset_path: str | None,
    call_index: int | None,
    transform: SheetFillTransform | None,
) -> tuple[TurnDataset, str]:
    """Select one turn dataset and apply an optional transform; raises SheetFillRejected."""

    probe = SheetFillProposalMapping(
        sheet="_",
        source="dataset",
        mode="append",
        capability_id=capability_id,
        dataset_path=dataset_path,
        call_index=call_index,
        transform=transform,
        fills=[SheetFillProposalFill(column="A", field="_")],
    )
    dataset = _select_dataset(probe, datasets, calls)
    source_label = dataset.source_label
    if transform is not None:
        dataset = _apply_transform(dataset, transform)
        summary = _transform_summary(transform, probe, ())
        if summary:
            text = f"{source_label} · {summary}"
            source_label = text if len(text) <= 120 else text[:119] + "…"
    return dataset, source_label


__all__ = (
    "DATASET_MAX_BYTES",
    "DATASET_MAX_ROWS",
    "DOCUMENT_MAX_QUESTIONS",
    "FIELD_CATALOG",
    "OA_MAX_ROWS",
    "PROPOSAL_INPUT_SCHEMA",
    "RedisSheetFillDatasetStore",
    "SHEET_FILL_KIND",
    "TRANSFORM_INPUT_SCHEMA",
    "SheetFillAdmission",
    "SheetFillDatasetError",
    "SheetFillDatasetStore",
    "SheetFillMapping",
    "SheetFillPlan",
    "SheetFillProposal",
    "SheetFillRejected",
    "SheetFillTarget",
    "SheetFillTransform",
    "StoredSheetFillDataset",
    "TurnDataset",
    "column_index",
    "dataset_json",
    "extract_turn_datasets",
    "format_decimal",
    "missing_field_pivot_hint",
    "parse_decimal",
    "parse_sheet_fill_plan",
    "proposal_from_plan",
    "select_and_transform_dataset",
    "sheet_fill_kind",
    "sum_decimals",
    "validate_plan",
)
