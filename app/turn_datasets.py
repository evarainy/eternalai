"""Same-turn query snapshots, dataset selection and transformations for Excel output."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import MAX_EMAX, MIN_EMIN, Context, Decimal, InvalidOperation, Overflow, localcontext
from typing import Annotated, Any, Literal, Protocol, cast

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.ports.file_artifacts import FileArtifactOwner

MAX_PIVOT_COLUMNS = 60
DATASET_MAX_ROWS = 10000
DATASET_MAX_BYTES = 8 * 1024 * 1024
_DATASET_KEY_PREFIX = "sheet-fill-dataset:v1:"
_DATASET_NONCE_BYTES = 12
_GROUPED_NUMBER = re.compile(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_SHA256_HEX = r"^[0-9a-f]{64}$"
_ILLEGAL_CELL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f]+")
_DATASET_TOO_LARGE_MESSAGE = "查询数据超过大小限制，请减少来源行数或字段后重试。"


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


def _canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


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


_TRANSFORM_FIELD_SCHEMA = {"type": "string", "minLength": 1, "maxLength": 64}
TRANSFORM_INPUT_SCHEMA = {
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


def _transform_summary(transform: SheetFillTransform, labels: Mapping[str, str]) -> str:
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
    datasets: tuple[TurnDataset, ...],
    calls: Mapping[int, str],
    *,
    capability_id: str | None,
    dataset_path: str | None,
    call_index: int | None,
) -> TurnDataset:
    if capability_id is None and len(calls) != 1:
        raise _dataset_rejection("本轮有多次查询，请指定 capability_id。", datasets)
    capability_id = (
        next(iter(calls.values())) if capability_id is None else capability_id.replace("__", ".")
    )
    indexes = {
        index for index, capability in calls.items()
        if capability == capability_id and (call_index is None or index == call_index)
    }
    if len(indexes) > 1:
        raise _dataset_rejection("该查询执行了多次，请指定 call_index。", datasets)
    candidates = [
        dataset for dataset in datasets if dataset.call_index in indexes
        and (dataset_path is None or dataset.dataset_path == dataset_path)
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

    dataset = _select_dataset(
        datasets, calls, capability_id=capability_id,
        dataset_path=dataset_path, call_index=call_index,
    )
    source_label = dataset.source_label
    if transform is not None:
        dataset = _apply_transform(dataset, transform)
        summary = _transform_summary(transform, {})
        if summary:
            text = f"{source_label} · {summary}"
            source_label = text if len(text) <= 120 else text[:119] + "…"
    return dataset, source_label
