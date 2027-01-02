"""Bounded operations on the authorized rows, never on model text or saved excerpts."""

import operator
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from time import monotonic
from typing import Literal

from app.evidence.coverage import CoverageProof4D
from app.evidence.envelope import EvidenceRecord, TableRoles

ComputeScope = Literal["complete", "partial_returned_only"]
Aggregate = Literal["sum", "count", "avg", "min", "max", "distinct_count"]
Row = Mapping[str, object]
Filters = Row | Sequence[Row]
_COMPARE = {"lt": operator.lt, "lte": operator.le, "gt": operator.gt, "gte": operator.ge}
_LEGACY = TableRoles(
    caliber_fields=("metric", "measure", "basis", "caliber"), uom_fields=("unit",),
    entity_fields=("object_id",), time_field="observed_at",
)


@dataclass(frozen=True, slots=True)
class ComputeEvidence:
    evidence_refs: tuple[str, ...]
    compute_scope: ComputeScope
    coverage_4d: CoverageProof4D
    gaps: tuple[str, ...]
    result_rows: tuple[Row, ...]


def _number(value: object, *, allow_decimal_string: bool = False) -> Decimal:
    if value is None:
        raise ValueError("null_value_in_numeric_field")
    if (
        allow_decimal_string and isinstance(value, str) and len(value) <= 64
        and re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value)
    ):
        return Decimal(value)
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError("numeric_field_required")
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("non_finite_value")
    return number


def _typed(value: object) -> tuple[type[object], object]:
    if isinstance(value, (dict, list)):
        raise ValueError("scalar_field_required")
    return type(value), value


def _predicates(filters: Filters | None) -> list[tuple[str, str, str | None, object]]:
    if filters is None:
        return []
    if isinstance(filters, Mapping):
        return [(key, "eq", None, value) for key, value in filters.items()]
    predicates: list[tuple[str, str, str | None, object]] = []
    for item in filters:
        if not isinstance(item, Mapping):
            raise ValueError("invalid_predicate")
        key, op, other = item.get("field"), item.get("op"), item.get("other_field")
        if (
            not isinstance(key, str) or not isinstance(op, str)
            or (op not in ("eq", "ne") and op not in _COMPARE)
            or ("value" in item) == ("other_field" in item)
            or ("other_field" in item and not isinstance(other, str))
            or item.keys() - {"field", "op", "other_field", "value"}
        ):
            raise ValueError("invalid_predicate")
        predicates.append((key, op, other if isinstance(other, str) else None, item.get("value")))
    return predicates


def _aggregate(
    rows: list[Row], field: str, op: Aggregate, roles: TableRoles,
) -> int | Decimal:
    if op == "count":
        return len(rows)
    if op == "distinct_count":
        return len({_typed(row[field]) for row in rows})
    numbers = [
        _number(row[field], allow_decimal_string=field in roles.numeric_fields) for row in rows
    ]
    if op == "min":
        return min(numbers)
    if op == "max":
        return max(numbers)
    if op in ("sum", "avg"):
        total = sum(numbers, Decimal(0))
        return total if op == "sum" else total / len(numbers)
    raise ValueError("invalid_aggregate")


def _time(row: Row, roles: TableRoles) -> datetime:
    value = row.get(roles.time_field or "observed_at")
    if not isinstance(value, (str, datetime)):
        raise ValueError("missing_observation_time")
    return datetime.fromisoformat(value) if isinstance(value, str) else value


def _aligned_pair(rows: list[Row], roles: TableRoles) -> tuple[Row, Row]:
    if len(rows) != 2:
        raise ValueError("two_observations_required")
    first, second = (_time(row, roles) for row in rows)
    if first.utcoffset() != second.utcoffset():
        raise ValueError("unaligned_observation_times")
    earlier, later = rows if first <= second else reversed(rows)
    keys = (("measure", "unit", "object_id") if roles is _LEGACY
            else roles.uom_fields + roles.caliber_fields + roles.entity_fields)
    for key in keys:
        if earlier.get(key) in (None, "") or _typed(earlier[key]) != _typed(later.get(key)):
            raise ValueError("incompatible_measure")
    start, end = _time(earlier, roles), _time(later, roles)
    if start >= end or start.time() != end.time() or start.utcoffset() != end.utcoffset():
        raise ValueError("unaligned_observation_times")
    return earlier, later


def run_table_compute(
    record: EvidenceRecord,
    *,
    operation: Literal["filter", "group_by", "aggregate", "delta", "pct_change", "rank"],
    field: str = "value",
    table: str | None = None,
    denominator_table: str | None = None,
    denominator_field: str | None = None,
    filters: Filters | None = None,
    group_by: tuple[str, ...] = (),
    aggregate: Aggregate = "count",
    scope: ComputeScope = "complete",
    top: int | None = None,
    descending: bool = True,
    max_rows: int = 50000,
    timeout_seconds: float = 2.0,
) -> ComputeEvidence:
    deadline = monotonic() + min(timeout_seconds, 2.0)

    def check_time() -> None:
        if monotonic() >= deadline:
            raise TimeoutError("compute_deadline")

    dataset = record.dataset
    rights = dataset.permissions
    if (
        dataset.temporary
        or not rights.allow_read
        or not rights.allow_model
        or not rights.allow_compute
    ):
        raise PermissionError("compute_not_allowed")
    if table is not None and table not in dataset.tables:
        raise ValueError("unknown_table")
    selected = dataset.rows if table is None else dataset.tables[table]
    table = table or dataset.primary_table
    roles = dataset.table_roles.get(table or "", _LEGACY)
    predicates = _predicates(filters)
    predicate_fields: set[str] = set()
    for key, _, other, _ in predicates:
        predicate_fields.add(key)
        if other is not None:
            predicate_fields.add(other)
    fields = set(group_by)
    if (
        operation in ("rank", "delta", "pct_change")
        or operation == "aggregate" and aggregate != "count"
        or denominator_field
    ):
        fields.add(field)
    proof = dataset.coverage_4d
    # Filter, group_by and rank return whole rows, including detail-derived columns.
    measures = dataset.summary_fields.get(table, frozenset()) if table else frozenset()
    summary_only = (
        operation == "aggregate" and field in measures
        and fields | predicate_fields <= measures | {"date"}
    )
    gaps = [] if summary_only else list(dataset.gaps)
    if not summary_only and not proof.complete_rows:
        gaps.append("incomplete_rows_or_fields")
    if gaps and scope != "partial_returned_only":
        raise ValueError("partial_scope_required")
    if len(selected) > min(max_rows, 50000):
        raise ValueError("compute_row_limit")
    if top is not None and top < 1:
        raise ValueError("invalid_rank_limit")

    decimal_field = field in roles.numeric_fields

    def number(row: Row) -> Decimal:
        return _number(row[field], allow_decimal_string=decimal_field)

    groups: dict[tuple[tuple[type[object], object], ...], list[Row]] = defaultdict(list)
    missing_pred = set(predicate_fields)
    missing_target = set(fields)
    for row in selected:
        check_time()
        missing_pred.difference_update(row.keys())
        missing_target.difference_update(row.keys())
        if not predicate_fields <= row.keys():
            continue
        matched = True
        for key, op, other, constant in predicates:
            left, right = row[key], row[other] if other is not None else constant
            if left is None or (other is not None and right is None):
                if "null_values_excluded" not in gaps:
                    gaps.append("null_values_excluded")
                matched = False
            elif op in ("eq", "ne") and (right is None or key not in roles.numeric_fields):
                matched &= (_typed(left) == _typed(right)) == (op == "eq")
            else:
                a_num = _number(left, allow_decimal_string=key in roles.numeric_fields)
                b_num = _number(right, allow_decimal_string=(other or key) in roles.numeric_fields)
                if op in ("eq", "ne"):
                    matched &= (a_num == b_num) == (op == "eq")
                else:
                    matched &= _COMPARE[op](a_num, b_num)
        if not matched:
            continue
        if not fields <= row.keys():
            raise ValueError("unknown_field")
        groups[tuple(_typed(row[k]) for k in group_by)].append(row)
    if selected and missing_pred:
        raise ValueError("unknown_field")
    if selected and not groups:
        declared = (
            roles.numeric_fields | set(roles.entity_fields) | set(roles.caliber_fields)
            | set(roles.uom_fields) | ({roles.time_field} if roles.time_field else set())
        )
        if missing_target - declared:
            raise ValueError("unknown_field")
    output: list[Row] = []
    for rows in groups.values():
        check_time()
        label = {k: rows[0][k] for k in group_by}
        if operation in ("aggregate", "rank", "delta", "pct_change"):
            for key in roles.caliber_fields + roles.uom_fields:
                expected = _typed(rows[0].get(key))
                if any(_typed(row.get(key)) != expected for row in rows):
                    raise ValueError("incompatible_measure")
        if operation == "filter":
            output.extend(rows)
        elif operation == "group_by":
            output.append({**label, "rows": tuple(rows)})
        elif operation == "aggregate":
            if aggregate == "sum" and len(rows) > 1 and (
                dataset.measure_kind == "stock"
                or (dataset.measure_kind == "unknown" and any("observed_at" in r for r in rows))
            ):
                if len({_time(r, roles) for r in rows}) != 1:
                    raise ValueError("stock_sum_across_times")
            output.append({**label, aggregate: _aggregate(rows, field, aggregate, roles)})
        elif operation in ("delta", "pct_change"):
            a, b = _aligned_pair(rows, roles)
            baseline = number(a)
            delta = number(b) - baseline
            result: Decimal | None = delta
            if operation == "pct_change":
                result = delta * 100 / baseline if baseline else None
                if not baseline:
                    gaps.append("zero_denominator")
            output.append({**label, operation: result})
        elif operation == "rank":
            ordered = sorted(rows, key=number, reverse=descending)
            previous = None
            rank = 0
            for index, item in enumerate(ordered, 1):
                check_time()
                value = number(item)
                if value != previous:
                    rank = index
                    previous = value
                if top is not None and rank > top:
                    break
                output.append({**item, "rank": rank})
        else:
            raise ValueError("invalid_operation")
    if denominator_table is not None or denominator_field is not None:
        if not denominator_table or not denominator_field or operation not in ("filter", "rank"):
            raise ValueError("invalid_denominator")
        totals = dataset.tables.get(denominator_table, ())
        if len(totals) != 1 or denominator_field not in totals[0]:
            raise ValueError("invalid_denominator")
        if (
            denominator_field not in dataset.summary_fields.get(denominator_table, ())
            and (not proof.complete_rows or dataset.gaps)
        ):
            raise ValueError("invalid_denominator")
        denominator_roles = dataset.table_roles.get(denominator_table, _LEGACY)
        denominator = _number(
            totals[0][denominator_field],
            allow_decimal_string=denominator_field in denominator_roles.numeric_fields,
        )
        if not denominator:
            raise ValueError("zero_denominator")
        for pos, item in enumerate(output):
            check_time()
            output[pos] = {**item, "share_pct": number(item) * 100 / denominator}
    check_time()
    return ComputeEvidence((record.evidence_id,), scope, proof, tuple(gaps), tuple(output))
