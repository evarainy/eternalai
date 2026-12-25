"""Proofs over already authorized, settled read projections. No I/O."""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from app.semantics.contracts import CapabilitySemantics, MeasureSpec
from app.semantics.entities import resolve_entity
from app.semantics.planner import QuestionNode


@dataclass(frozen=True, slots=True)
class SemanticRead:
    question_id: str
    branch_id: str
    capability_id: str
    view: Mapping[str, Any]
    page_scope: str = ""
    filters: tuple[str, ...] = ()

    @property
    def scope(self) -> dict[str, Any]:
        return self.view.get("scope") or {}

    @property
    def data(self) -> dict[str, Any]:
        return self.view.get("data") or {}

    @property
    def paging(self) -> dict[str, Any]:
        coverage = self.view.get("coverage")
        if isinstance(coverage, dict):
            return coverage
        return self.data if "page" in self.data else {}


@dataclass(frozen=True, slots=True)
class CoverageProof:
    question_id: str
    measure: str
    requested_scope: tuple[str, ...]
    time_axis: str
    status: str
    missing_entities: tuple[str, ...] = ()
    missing_dates: tuple[str, ...] = ()
    page: int | None = None
    has_more: bool | None = None
    truncated: bool = False
    reason: str | None = None
    branch_ids: tuple[str, ...] = ()
    capability_id: str = ""
    omitted_unknown_entities: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return self.status == "complete"


def values(read: SemanticRead, path: str) -> Iterator[tuple[dict[str, Any], Any]]:
    """Retain each array ancestor so keys and measures always come from the same row."""
    root = read.view if path.startswith(("scope.", "coverage.")) else read.data
    parts = path.split(".")

    def walk(obj: Any, index: int, parents: dict[str, Any]) -> Iterator[tuple[dict[str, Any], Any]]:
        if index == len(parts):
            yield parents, obj
            return
        part = parts[index]
        key = part.removesuffix("[]")
        if not isinstance(obj, Mapping) or key not in obj:
            return
        if part.endswith("[]"):
            prefix = ".".join(parts[:index+1])
            for row in obj[key] or ():
                yield from walk(row, index+1, {**parents, prefix: row})
        else:
            yield from walk(obj[key], index+1, parents)

    yield from walk(root, 0, {})


def related(read: SemanticRead, row: dict[str, Any], path: str) -> Any:
    prefix, _, suffix = path.rpartition("[]")
    if not prefix:
        return next((value for _, value in values(read, path)), None)
    parent = row.get(prefix + "[]")
    if not suffix:
        return parent
    return parent.get(suffix[1:]) if isinstance(parent, dict) else None


def match_entities(
    node: QuestionNode, spec: CapabilitySemantics, reads: Sequence[SemanticRead],
) -> tuple[dict[str, str], tuple[str, ...]]:
    matched: dict[str, str] = {}
    ambiguous: list[str] = []
    for target in node.target_entities:
        hits: set[str] = set()
        fuzzy = False
        for dim in spec.entities:
            names = [v for r in reads for _, v in values(r, dim.field) if isinstance(v, str)]
            # The daily board validates an exact unit across all pages. The first
            # raw page alone may contain only longer names from the fuzzy search.
            selector = spec.coverage.aggregate_entity
            if selector and dim.field.endswith("." + selector):
                names.extend(
                    unit for r in reads if isinstance(unit := r.scope.get(selector), str)
                    and any(aggregate_exempt(spec, m, r) for m in spec.measures)
                )
            match = resolve_entity(target, names, dim)
            if match.status == "exact":
                hits.update(match.candidates)
            fuzzy |= match.status == "ambiguous"
        if len(hits) == 1:
            matched[target] = hits.pop()
        elif hits or fuzzy:
            ambiguous.append(target)
    return matched, tuple(ambiguous)


def _pages_complete(reads: Sequence[SemanticRead], paged: bool) -> bool:
    pages = [r.paging for r in reads]
    if any(p.get("truncated") for p in pages):
        return False
    if not any(p.get("page") is not None for p in pages):
        return not paged and all(
            not p.get("has_more") and (
                p.get("total") is None or p.get("returned_count") == p["total"]
            ) for p in pages
        )
    if any(p.get("page") is None for p in pages) or len({r.page_scope for r in reads}) > 1:
        return False
    pages.sort(key=lambda p: p["page"])
    if [p["page"] for p in pages] != list(range(1, len(pages)+1)):
        return False
    if (len({p.get("page_size") for p in pages}) > 1
            or len({p.get("total") for p in pages}) > 1
            or any(p.get("has_more") is not True for p in pages[:-1])):
        return False
    last = pages[-1]
    if last.get("has_more"):
        return False
    total = last.get("total")
    if total is None:
        return last.get("has_more") is False
    counts = [r.paging.get("returned_count", len(r.data.get("items") or [])) for r in reads]
    return all(c is not None for c in counts) and sum(counts) == total


def aggregate_exempt(spec: CapabilitySemantics, measure: MeasureSpec, read: SemanticRead) -> bool:
    rule = spec.coverage
    key = rule.full_aggregate
    return bool(
        key and measure.field.startswith(key + "[].") and read.data.get(key)
        and (read.paging.get("page") or 1) == 1
        and not read.paging.get("truncated") and not read.data.get("message")
        and not any(k in read.filters or read.scope.get(k) for k in rule.excluded_filters)
    )


def calendar_days(compiled: tuple[str, ...]) -> tuple[str, ...]:
    if len(compiled) != 1 or len(compiled[0]) != 4:
        return compiled
    year = int(compiled[0])
    first = date(year, 1, 1)
    return tuple((first + timedelta(days=i)).isoformat()
                 for i in range((date(year, 12, 31) - first).days + 1))


def fiscal_months(node: QuestionNode) -> tuple[str, ...]:
    return tuple(dict.fromkeys(d[:7] for d in node.time_scope.compiled if len(d) >= 7))


def narrowed_empty(read: SemanticRead, spec: CapabilitySemantics) -> bool:
    return bool(set(read.filters).intersection(spec.coverage.narrowing_filters)
                and read.data.get("items") == [] and read.paging.get("total") == 0
                and not read.view.get("stale"))


def prove_coverage(
    node: QuestionNode, spec: CapabilitySemantics, measure: MeasureSpec,
    reads: Sequence[SemanticRead], *, observed: set[str], matched: Mapping[str, str],
    ambiguous: tuple[str, ...] = (), missing_scope: tuple[str, ...] = (),
    unknown: bool = False, incomplete_scope: bool = False,
) -> CoverageProof:
    """All pages in a group must share the physical query except its page number."""
    rule = spec.coverage
    scope = node.time_scope
    missing = tuple(e for e in node.target_entities if e not in matched) + missing_scope
    event_year = (spec.time.window_measure and scope.requested == "今年"
                  and not re.search("新增|逐日|每日", node.intent))
    expected = () if event_year else calendar_days(scope.compiled) if (
        measure.date_field or spec.time.date_field or spec.time.interval
    ) else scope.compiled if node.gap else ()
    fiscal = spec.time.fiscal_year
    monthly = spec.time.month_field and measure.field.startswith(
        spec.time.month_field.partition(".")[0] + "."
    )
    if fiscal and monthly:
        expected = fiscal_months(node)
        if not expected and len(scope.compiled) == 1 and len(scope.compiled[0]) == 4:
            expected = tuple(f"{scope.compiled[0]}-{i:02}" for i in range(1, 13))
    dates = tuple(d for d in expected if d not in observed)
    if rule.narrowing_filters and not dates and not unknown and len(reads) > 1:
        # A second, narrower empty check supplies no rows or dates. It cannot
        # invalidate an independently complete proof for this very same scope.
        full = [r for r in reads if not set(r.filters).intersection(rule.narrowing_filters)]
        if full and _pages_complete(full, rule.paged) and all(
            r in full or (narrowed_empty(r, spec) and r.scope == full[0].scope and all(
                r.data.get(k) == full[0].data.get(k) for k in spec.time.parameters
            )) for r in reads
        ):
            reads = full
    paged = rule.paged and (not rule.paged_root or measure.field.startswith(rule.paged_root + "[]"))
    keys = [v for r in reads for _, v in values(r, rule.row_key)] if paged and rule.row_key else []
    last = max(reads, key=lambda r: r.paging.get("page") or 0)
    status = "complete"
    reason = None
    if not spec.exposure.allow_facts:
        status = "restricted"
    elif node.gap or (scope.requested and not scope.compiled) or (
        rule.max_days and len(scope.compiled) > rule.max_days
    ):
        status, reason = "unsupported_window", node.gap
    elif fiscal and any(
        not (year := related(r, {}, fiscal)) or scope.compiled and year != scope.compiled[0][:4]
        for r in reads
    ):
        status, reason = "partial_scope", "different_fiscal_year"
    elif paged and rule.row_key and (
        len(keys) != sum(len(r.data.get(rule.paged_root, ())) for r in reads)
        or not all(keys) or len(set(keys)) != len(keys)
        or any(r.paging.get("returned_count") is not None
               and r.paging["returned_count"] != len(r.data.get(rule.paged_root, ()))
               for r in reads)
    ):
        status, reason = "partial_scope", "unverified_rows"
    elif not _pages_complete(reads, paged) and not (
        len(reads) == 1 and aggregate_exempt(spec, measure, last)
        and expected and not dates and not unknown
    ):
        status = "partial_paginated"
    elif ambiguous or any(e not in matched for e in node.target_entities):
        status = "ambiguous_entity" if ambiguous else "missing_entity"
    elif incomplete_scope or missing_scope:
        status, reason = "partial_scope", "collective_scope_unverified"
    elif rule.aggregate_entity and any(
        r.data.get("message") or (
            (r.scope.get(rule.aggregate_entity) or node.target_entities)
            and r.scope.get(rule.aggregate_entity) not in matched.values()
        )
        for r in reads
    ):
        status = "partial_scope"
    elif any(
        k in r.filters and not any(
            v in matched.values() for dim in spec.entities if dim.field.split(".")[-1] == k
            for _, v in values(r, dim.field)
        ) for r in reads for k in rule.narrowing_filters
    ):
        status = "partial_scope"
    elif (spec.time.month_snapshot and len(scope.compiled) > 1
          and not (scope.requested == "本周" and measure.field.startswith(spec.time.week_fields))
          and scope.requested not in {"本月", "这个月", "这月", "上月", "上个月"}):
        status, reason = "unsupported_window", "monthly_snapshot_only"
    elif event_year and not all(
        str((r.data.get("event") or {}).get("start_at", "")).startswith(scope.compiled[0] + "-")
        for r in reads
    ):
        status, reason = "unsupported_window", "event_year_unverified"
    elif scope.compiled and spec.time.window_measure and (
        (measure.field == spec.time.window_measure) == bool(event_year)
    ):
        status, reason = "partial_scope", "different_time_axis"
    elif rule.full_aggregate and any(
        k in r.filters or r.scope.get(k) for k in rule.excluded_filters for r in reads
    ):
        status = "partial_scope"
    elif spec.time.interval and expected and observed - set(expected):
        status, reason = "partial_scope", "different_interval"
    elif dates:
        status = "missing_dates"
    elif any(r.view.get("stale") for r in reads):
        status = "stale"
    elif unknown:
        status = "unknown_value"
    if status != "complete" and not reason:
        reason = status
    return CoverageProof(
        node.id, measure.field, node.target_entities, measure.axis or spec.time.axis,
        status, missing, dates, last.paging.get("page"), last.paging.get("has_more"),
        any(r.paging.get("truncated") for r in reads), reason,
        tuple(r.branch_id for r in reads), spec.capability_id,
    )
