"""Bounded operations on the authorized rows, never on model text or saved excerpts."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from time import monotonic
from typing import Literal

from app.evidence.coverage import CoverageProof4D
from app.evidence.envelope import EvidenceRecord

ComputeScope = Literal["complete", "partial_returned_only"]
Aggregate = Literal["sum", "count", "avg", "min", "max", "distinct_count"]
Row = Mapping[str, object]


@dataclass(frozen=True, slots=True)
class ComputeEvidence:
    evidence_refs: tuple[str, ...]
    compute_scope: ComputeScope
    coverage_4d: CoverageProof4D
    gaps: tuple[str, ...]
    result_rows: tuple[Row, ...]


def _number(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError("numeric_field_required")
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("non_finite_value")
    return number


def _typed(value: object) -> tuple[type[object], object]:
    return type(value), value


def _aggregate(rows: list[Row], field: str, op: Aggregate) -> int | Decimal:
    if op == "count":
        return len(rows)
    if op == "distinct_count":
        return len({_typed(row[field]) for row in rows})
    numbers = [_number(row[field]) for row in rows]
    if op == "min":
        return min(numbers)
    if op == "max":
        return max(numbers)
    if op in ("sum", "avg"):
        total = sum(numbers, Decimal(0))
        return total if op == "sum" else total / len(numbers)
    raise ValueError("invalid_aggregate")


def _time(row: Row) -> datetime:
    value = row.get("observed_at")
    if not isinstance(value, (str, datetime)):
        raise ValueError("missing_observation_time")
    return datetime.fromisoformat(value) if isinstance(value, str) else value


def _aligned_pair(rows: list[Row]) -> tuple[Row, Row]:
    if len(rows) != 2:
        raise ValueError("two_observations_required")
    earlier, later = sorted(rows, key=_time)
    for key in ("measure", "unit", "object_id"):
        if earlier.get(key) in (None, "") or _typed(earlier[key]) != _typed(later.get(key)):
            raise ValueError("incompatible_measure")
    start, end = _time(earlier), _time(later)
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
    filters: Mapping[str, object] | None = None,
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
    proof = dataset.table_coverage.get(table, dataset.coverage_4d) if table else dataset.coverage_4d
    # Filter, group_by and rank return whole rows, including detail-derived columns.
    measures = dataset.summary_fields.get(table, frozenset()) if table else frozenset()
    summary_only = (
        operation == "aggregate" and field in measures
        and {*group_by, *(filters or {})} <= measures | {"date"}
    )
    gaps = list(dataset.gaps)
    if not proof.complete_rows:
        gaps.append("incomplete_rows_or_fields")
    if gaps and not summary_only and scope != "partial_returned_only":
        raise ValueError("partial_scope_required")
    if len(selected) > min(max_rows, 50000):
        raise ValueError("compute_row_limit")
    if top is not None and top < 1:
        raise ValueError("invalid_rank_limit")

    groups: dict[tuple[tuple[type[object], object], ...], list[Row]] = defaultdict(list)
    for row in selected:
        check_time()
        if filters and not all(
            k in row and _typed(row[k]) == _typed(v) for k, v in filters.items()
        ):
            continue
        groups[tuple(_typed(row[k]) for k in group_by)].append(row)
    output: list[Row] = []
    for rows in groups.values():
        check_time()
        label = {k: rows[0][k] for k in group_by}
        if operation in ("aggregate", "rank", "delta", "pct_change"):
            for key in ("metric", "measure", "unit", "basis", "caliber"):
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
                if len({_time(r) for r in rows}) != 1:
                    raise ValueError("stock_sum_across_times")
            output.append({**label, aggregate: _aggregate(rows, field, aggregate)})
        elif operation in ("delta", "pct_change"):
            a, b = _aligned_pair(rows)
            baseline = _number(a[field])
            delta = _number(b[field]) - baseline
            result: Decimal | None = delta
            if operation == "pct_change":
                result = delta * 100 / baseline if baseline else None
                if not baseline:
                    gaps.append("zero_denominator")
            output.append({**label, operation: result})
        elif operation == "rank":
            ordered = sorted(rows, key=lambda r: _number(r[field]), reverse=descending)
            previous = None
            rank = 0
            for index, item in enumerate(ordered, 1):
                check_time()
                value = _number(item[field])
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
        denominator_proof = dataset.table_coverage.get(denominator_table, dataset.coverage_4d)
        if (
            denominator_field not in dataset.summary_fields.get(denominator_table, ())
            and (not denominator_proof.complete_rows or dataset.gaps)
        ):
            raise ValueError("invalid_denominator")
        denominator = _number(totals[0][denominator_field])
        if not denominator:
            raise ValueError("zero_denominator")
        for pos, item in enumerate(output):
            check_time()
            output[pos] = {**item, "share_pct": _number(item[field]) * 100 / denominator}
    check_time()
    return ComputeEvidence((record.evidence_id,), scope, proof, tuple(gaps), tuple(output))
