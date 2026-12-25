"""Turn-local arithmetic over declared fields only. Indices refer to the immutable atomic tuple."""

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import groupby
from typing import Any

from app.semantics.clock_time import TimeScope
from app.semantics.contracts import CapabilitySemantics, FactQuality, MeasureSpec
from app.semantics.coverage import (
    CoverageProof,
    SemanticRead,
    aggregate_exempt,
    calendar_days,
    fiscal_months,
    match_entities,
    narrowed_empty,
    prove_coverage,
    related,
    values,
)
from app.semantics.entities import normalize_entity
from app.semantics.planner import RANK_LIMIT, QuestionNode, QuestionPlan, default_department
from app.semantics.registry import DEFAULT_REGISTRY, SemanticRegistry


@dataclass(frozen=True, slots=True)
class AtomicFact:
    question_id: str
    branch_id: str
    entity: str | None
    time_scope: TimeScope
    measure: str
    value: Decimal | None
    unit: str
    quality: FactQuality
    capability_id: str
    time_axis: str
    day: str | None = None
    parent: str | None = None
    dimensions: tuple[str, ...] = ()
    text: str | None = None
    state: str | None = None


@dataclass(frozen=True, slots=True)
class DerivedFact:
    question_id: str
    operation: str
    measure: str
    value: Decimal
    unit: str
    source_fact_indices: tuple[int, ...]
    coverage_status: str
    time_axis: str
    entities: tuple[str, ...] = ()
    dates: tuple[str, ...] = ()
    rank: int | None = None
    tied: bool = False
    omitted_unknown_entities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SemanticFacts:
    atomic: tuple[AtomicFact, ...] = ()
    derived: tuple[DerivedFact, ...] = ()
    coverage: tuple[CoverageProof, ...] = ()
    unlocked_nodes: tuple[tuple[str, str], ...] = ()

    def answered(self, question_id: str) -> bool:
        proofs = [p for p in self.coverage if p.question_id == question_id]
        # A table total may already be complete while the requested rows are not.
        return any(p.complete for p in proofs) and not any(
            p.status == "partial_paginated" for p in proofs
        )


def _number(value: Any) -> Decimal | None:
    if type(value) not in (float, int, Decimal):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _interval(read: SemanticRead, spec: CapabilitySemantics) -> tuple[str, ...]:
    if not spec.time.interval:
        return ()
    start, end = (related(read, {}, key) for key in spec.time.interval)
    if not start or not end:
        return ()
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        return ()
    if (last - first).days > 365:
        return ()
    return tuple((first + timedelta(days=i)).isoformat() for i in range((last-first).days+1))


def _extract(
    node: QuestionNode, spec: CapabilitySemantics, measure: MeasureSpec,
    reads: Sequence[SemanticRead], matched: dict[str, str],
) -> list[AtomicFact]:
    result: list[AtomicFact] = []
    date_field = measure.date_field or spec.time.date_field
    scope = node.time_scope
    days = set(calendar_days(scope.month_days or scope.compiled)) if date_field else set()
    for read in reads:
        interval = _interval(read, spec)
        for row, raw in values(read, spec.source_path(measure.field)):
            if isinstance(raw, list) and measure.aggregation == "value":
                raw = len(raw)
            dims = tuple(str(v) for dim in spec.entities
                         if (v := related(read, row, dim.field)) is not None and v != "")
            selector = spec.coverage.aggregate_entity
            if selector and measure.field.startswith(f"{spec.coverage.full_aggregate}[]."):
                if read.scope.get(selector) in matched.values():
                    dims = (read.scope[selector],)
            if node.target_entities and not set(dims).intersection(matched.values()):
                continue
            day = related(read, row, date_field) if date_field else None
            if spec.time.month_field and spec.time.fiscal_year and (
                month := related(read, row, spec.time.month_field)
            ) is not None:
                day = f"{related(read, row, spec.time.fiscal_year)}-{month:02}"
                if fiscal_months(node) and day not in fiscal_months(node):
                    continue
            if day and days and day not in days:
                continue
            observed = (day,) if day else interval
            if measure.field == spec.time.today_measure and scope.is_today:
                observed = scope.compiled
            if not observed and not date_field and not spec.time.interval:
                observed = tuple(dict.fromkeys(
                    v for path in spec.time.observed if "[]" not in path
                    for _, v in values(read, path) if isinstance(v, str)
                ))
            time = replace(node.time_scope, observed=observed,
                           freshness="stale" if read.view.get("stale") else "fresh")
            value = _number(raw)
            text = raw if measure.text and isinstance(raw, str) and raw.strip() else None
            state = raw if measure.count_if and isinstance(raw, str) else None
            if value is not None and measure.negative_balance:
                value = max(-value, Decimal(0))
            if measure.state_field:
                status = related(read, row, measure.state_field)
                if status in measure.exclude_states:
                    state = status
                    value = None
            if measure.aggregation == "count" and raw is not None:
                value = Decimal(int(not measure.count_if or raw in measure.count_if))
                if state in measure.exclude_states:
                    value = None
            if measure.positive_denominator:
                denominator = _number(related(read, row, measure.positive_denominator))
                if denominator is None or denominator <= 0:
                    value = None
            if value is not None:
                value *= measure.scale
            parent = related(read, row, measure.parent_key) if measure.parent_key else None
            if measure.parent_key and not parent:
                value = None
            quality: FactQuality = (
                "ok" if text else "unknown_value" if value is None
                else "true_zero" if value == 0 else "ok"
            )
            entity = dims[-1] if dims else None
            if measure.group_by:
                label = related(read, row, measure.group_by)
                entity = label.strip() if isinstance(label, str) and label.strip() else "未标注"
            unit = measure.unit
            if unit == "万元" and re.search("(?<!万)元(?:为单位|表示|计|$)|换算成元", node.intent):
                unit = "元"
                if value is not None:
                    value *= 10000
            result.append(AtomicFact(
                node.id, read.branch_id, entity, time, measure.field,
                value, unit, quality, spec.capability_id, measure.axis or spec.time.axis,
                day, parent, dims, text, state,
            ))
    return result


def _ranking(intent: str) -> tuple[str, int] | None:
    match = RANK_LIMIT.search(intent)
    low = re.search(r"最少|最低|最小|较少|较低|倒数|最差|垫底|升序|从低到高|从少到多", intent)
    high = re.search(r"最多|最高|最大|领先|最好|第一(?!监区|分公司|车间|产线)|降序", intent)
    if not (match or low or high or re.search("排名|排行|排序|名次", intent)):
        return None
    ascending = match[1] in {"后", "倒数", "最低", "最少"} if match else bool(low)
    count = normalize_entity(match[2]) if match else ""
    k = int(count) if count.isdecimal() and len(count) < 5 else 5
    return ("rank_bottom_k" if ascending else "rank_top_k", k)


def _derive(
    node: QuestionNode, measure: MeasureSpec, atoms: list[AtomicFact],
    indices: list[int], denominator: int | None, *, registry: SemanticRegistry,
    directory: bool = False,
) -> list[DerivedFact]:
    if measure.text:
        return []
    indices = [i for i in indices if atoms[i].state not in measure.exclude_states]
    if not indices:
        return []
    first = atoms[indices[0]]
    output: list[DerivedFact] = []

    def emit(op: str, value: Decimal, ids: Sequence[int], *, unit: str = first.unit,
             names: tuple[str, ...] = (), dates: tuple[str, ...] = (),
             rank: int | None = None, tied: bool = False) -> None:
        output.append(DerivedFact(
            node.id, op, measure.field, value, unit, tuple(ids), "complete",
            first.time_axis, names, dates, rank, tied,
        ))

    def total(ids: Sequence[int]) -> Decimal:
        return sum((v for i in ids if (v := atoms[i].value) is not None), Decimal(0))

    if measure.aggregation == "unique_parent_sum":
        parents: dict[str | None, int] = {}
        for i in indices:
            parents.setdefault(atoms[i].parent, i)
        indices = list(parents.values())
    if measure.aggregation in {"count", "sum", "unique_parent_sum"}:
        emit(measure.aggregation, total(indices), indices)
    if directory and not measure.group_by:
        return output

    by_entity: dict[str, list[int]] = defaultdict(list)
    by_day: dict[str, list[int]] = defaultdict(list)
    for i in indices:
        atom = atoms[i]
        if atom.entity:
            by_entity[atom.entity].append(i)
        if atom.day:
            by_day[atom.day].append(i)
    if measure.group_by:
        for name, ids in by_entity.items():
            emit("distribution", total(ids), ids, names=(name,))
            if total(indices) and re.search("占|比例", node.intent):
                emit("share", total(ids) * 100 / total(indices), indices, unit="%", names=(name,))
        if by_entity and re.search("极差|相差", node.intent):
            counts = [total(ids) for ids in by_entity.values()]
            emit("range", max(counts) - min(counts), indices)
        return output
    if (not measure.count_if and len(by_day) >= 2
            and all(len(ids) == 1 for ids in by_day.values())
            and (measure.aggregation != "sum" or re.search("变化|走势|趋势|最|峰|谷", node.intent)
                 or all(len(day) == 10 for day in by_day))):
        days = sorted(by_day)
        start, end = days[0], days[-1]
        for op, extreme in (("peak", max), ("trough", min)):
            amount = extreme(total(ids) for ids in by_day.values())
            ties = tuple(d for d in days if total(by_day[d]) == amount)
            emit(op, amount, [by_day[d][0] for d in ties], dates=ties, tied=len(ties) > 1)
        before = total(by_day[start])
        change = total(by_day[end]) - before
        pair = by_day[start] + by_day[end]
        emit("change", change, pair, dates=(start, end))
        if before:
            emit("change_rate", change * 100 / before, pair, dates=(start, end), unit="%")
    if not by_entity:
        return output
    if len(by_day) > 1 and measure.aggregation not in {"sum", "count"}:
        if measure.aggregation != "value" or not _ranking(node.intent):
            return output
        by_entity.clear()
        for i in by_day[max(by_day)]:
            if snapshot_entity := atoms[i].entity:
                by_entity[snapshot_entity].append(i)
        if len(by_entity) < 2:
            return output
    if (len(by_entity) == 1 and default_department(node, registry)
            and measure.date_field and not measure.share_total):
        return output  # Daily extrema are not a ranking of the one department's total.
    if len(by_entity) == 1 and not measure.share_total and not (
        measure.target_terms and not node.target_entities and measure.date_field
    ):
        return output
    if measure.aggregation in {"value", "ratio"} and any(len(v) > 1 for v in by_entity.values()):
        return output
    amounts = {name: total(ids) for name, ids in by_entity.items()}
    if len(amounts) == 2:
        a, b = amounts
        emit("difference", amounts[a]-amounts[b], by_entity[a]+by_entity[b], names=(a, b))
    ranking = _ranking(node.intent)
    rankings: tuple[tuple[str, int], ...]
    if not ranking or (len(amounts) == 1 and node.target_entities):
        rankings = ()
    elif (re.search("最高|最多|最大", node.intent) and re.search("最低|最少|最小", node.intent)
          and not RANK_LIMIT.search(node.intent)):
        rankings = (("rank_top_k", 1), ("rank_bottom_k", 1))
    else:
        rankings = (ranking,)
    for operation, k in rankings:
        ordered = sorted(amounts, key=amounts.__getitem__, reverse=operation == "rank_top_k")
        position = 1
        for amount, group in groupby(ordered, key=amounts.__getitem__):
            names = tuple(group)
            if position <= k:
                emit(operation, amount, [i for name in names for i in by_entity[name]],
                     names=names, rank=position, tied=len(names) > 1)
            position += len(names)
    if (measure.aggregation in {"sum", "count", "unique_parent_sum"} and not measure.count_if
            and (len(amounts) > 1 or measure.share_total)):
        base = [denominator] if denominator is not None else indices
        divisor = total(base)
        for name, ids in by_entity.items():
            emit("distribution", amounts[name], ids, names=(name,))
            if divisor > 0 and (not measure.share_total or denominator is not None):
                emit("share", amounts[name] * 100 / divisor,
                     list(dict.fromkeys(ids + base)), unit="%", names=(name,))
    return output


def _target(node: QuestionNode, derived: list[DerivedFact], atoms: list[AtomicFact],
            proofs: list[CoverageProof], registry: SemanticRegistry) -> str | None:
    # A unique minimum/maximum is meaningful only for the requested metric and dimension.
    if not re.search("最低|最少|最小|最高|最多|最大|第一(?!监区|分公司|车间|产线)", node.intent):
        if len(node.target_entities) == 1:
            completed = {(bid, p.measure) for p in proofs if p.question_id == node.id
                         and p.complete for bid in p.branch_ids}
            exact = {a.entity for a in atoms if a.question_id == node.id and a.entity
                     and (a.branch_id, a.measure) in completed
                     and normalize_entity(a.entity) == normalize_entity(node.target_entities[0])
                     and registry.capabilities[a.capability_id].exposure.allow_model}
            if len(exact) == 1:
                return exact.pop()
        return None
    candidates: list[DerivedFact] = []
    specificity = 0
    for fact in derived:
        if fact.question_id != node.id or fact.rank != 1:
            continue
        atom = atoms[fact.source_fact_indices[0]]
        spec = registry.capabilities[atom.capability_id]
        measure = next(m for m in spec.measures if m.field == fact.measure)
        score = max((len(c) for c in measure.cues if c in node.intent), default=0)
        if (score and score >= specificity and spec.exposure.allow_model
                and any(t in node.intent for t in measure.target_terms)):
            if score > specificity:
                candidates.clear()
                specificity = score
            candidates.append(fact)
    if len(candidates) == 1 and not candidates[0].tied:
        return candidates[0].entities[0]
    return None


def _measure_batch(
    node: QuestionNode, spec: CapabilitySemantics, measure: MeasureSpec,
    group: list[SemanticRead], matched: dict[str, str],
) -> list[AtomicFact]:
    # Full-window aggregates repeat on each raw page. Project them just once.
    rule = spec.coverage
    nonpaged = rule.paged_root and not measure.field.startswith(rule.paged_root + "[]")
    if rule.paged_root and not any(measure.field.split(".")[0].removesuffix("[]") in r.data
                                   for r in group):
        return []
    source = group[:1] if nonpaged or aggregate_exempt(spec, measure, group[0]) else group
    batch = _extract(node, spec, measure, source, matched)
    if batch:
        return batch
    root = measure.field.split(".")[0].removesuffix("[]")
    missing_target = bool(set(node.target_entities) - matched.keys())
    # Skip unrelated columns (e.g. global totals for a single named unit).
    if not missing_target and not spec.coverage.paged:
        if node.target_entities and not any(
            dim.field.startswith(root + "[]") or dim.field.startswith("scope.")
            for dim in spec.entities
        ):
            return []
        requested_series = (
            measure.date_field and node.time_scope.compiled and any(root in r.data for r in group)
            and (not measure.cues or any(cue in node.intent for cue in measure.cues))
        )
        if measure.aggregation != "count" and not requested_series:
            return []
    empty = (measure.aggregation == "count" and not node.target_entities
             and all(r.data.get(root) == [] for r in group))
    return [AtomicFact(
        node.id, group[0].branch_id, next(iter(node.target_entities), None), node.time_scope,
        measure.field, Decimal(0) if empty else None, measure.unit,
        "valid_empty" if empty else "unknown_value", spec.capability_id,
        measure.axis or spec.time.axis,
    )]


def _groups(
    reads: Sequence[SemanticRead], spec: CapabilitySemantics,
) -> Iterable[list[SemanticRead]]:
    groups: dict[tuple[Any, ...], list[SemanticRead]] = defaultdict(list)
    for r in reads:
        # The executor supplies an argument fingerprint excluding page. Also
        # distinguish observed scopes, including defaults selected by a reader.
        scope = tuple(sorted((k, str(v)) for k, v in r.scope.items()
                             if k not in ("page", "page_size") and k != spec.time.date_field))
        fiscal = related(r, {}, spec.time.fiscal_year) if spec.time.fiscal_year else None
        key = (r.page_scope, scope, _interval(r, spec), fiscal,
               tuple(k for k in spec.coverage.narrowing_filters if k in r.filters))
        groups[key].append(r)
    for group in groups.values():
        yield sorted(group, key=lambda r: r.paging.get("page") or 0)


def _custody_differences(
    atoms: list[AtomicFact], proofs: list[CoverageProof], registry: SemanticRegistry,
) -> Iterable[DerivedFact]:
    """Only subtract paired stock measures from the same verified snapshot."""
    complete = {(p.question_id, bid, p.measure) for p in proofs if p.complete
                for bid in p.branch_ids}
    pairs: dict[tuple[object, ...], dict[str, int]] = defaultdict(dict)
    for i, atom in enumerate(atoms):
        if (atom.value is None or not atom.day
                or (atom.question_id, atom.branch_id, atom.measure) not in complete):
            continue
        for left, right in registry.capabilities[atom.capability_id].paired_measures:
            if atom.measure in {left, right}:
                key = (atom.question_id, atom.branch_id, atom.entity, atom.day, left, right)
                pairs[key][atom.measure] = i
    for pair_key, pair in pairs.items():
        if len(pair) == 2:
            i, j = pair[str(pair_key[-2])], pair[str(pair_key[-1])]
            a, b = atoms[i], atoms[j]
            assert a.value is not None and b.value is not None
            yield DerivedFact(
                a.question_id, "custody_gap", "custody_gap", a.value - b.value, a.unit,
                (i, j), "complete", a.time_axis, (a.entity,) if a.entity else (),
                a.time_scope.observed,
            )


def _pair_differences(
    plan: QuestionPlan, atoms: list[AtomicFact], proofs: list[CoverageProof],
) -> Iterable[DerivedFact]:
    """A peer comparison may have been split into two independently bound reads."""
    peers = {n.id: n for n in plan.executable if len(n.target_entities) == 1}
    complete = {(p.question_id, bid, p.measure) for p in proofs if p.complete
                for bid in p.branch_ids}
    buckets: dict[tuple[Any, ...], dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for i, a in enumerate(atoms):
        if (a.question_id in peers and a.value is not None and a.entity
                and (a.question_id, a.branch_id, a.measure) in complete):
            node = peers[a.question_id]
            key = (node.domains, a.capability_id, a.measure, a.time_scope.compiled,
                   a.time_scope.observed, a.time_axis, a.unit, a.dimensions[:-1])
            buckets[key][a.entity].append(i)
    for pair in buckets.values():
        if len(pair) != 2 or any(
            len({atoms[i].value for i in ids}) != 1
            or len({atoms[i].question_id for i in ids}) != len(ids)
            for ids in pair.values()
        ):
            continue
        i, j = (ids[0] for ids in pair.values())
        a, b = atoms[i], atoms[j]
        if a.question_id != b.question_id:
            assert a.value is not None and b.value is not None
            yield DerivedFact(
                a.question_id, "difference", a.measure, a.value-b.value, a.unit, (i, j),
                "complete", a.time_axis, tuple(pair), a.time_scope.observed,
            )


def collective_request(
    node: QuestionNode, spec: CapabilitySemantics, registry: SemanticRegistry = DEFAULT_REGISTRY,
) -> bool:
    cues = spec.coverage.collective_cues
    if default_department(node, registry):
        return False
    return not node.target_entities and bool(cues) and (
        any(c in node.intent for c in cues) or _ranking(node.intent) is not None
    )


def directory_only(
    node: QuestionNode, spec: CapabilitySemantics, plan: QuestionPlan,
    available: Mapping[str, list[SemanticRead]], registry: SemanticRegistry,
) -> bool:
    if any(node.id in other.depends_on for other in plan.nodes):
        return False
    if not any(c in node.intent for c in spec.directory_cues) or _ranking(node.intent):
        return False
    # “全厂” also scopes pure directory questions. Only business reads or terms disqualify them.
    return not any(
        s.capability_id in available
        or any(label in node.intent for t in s.terms for label in (t.term, *t.aliases))
        or any(c in node.intent for m in s.measures for c in m.cues)
        for s in registry.capabilities.values()
        if any(d.discovery_source == spec.capability_id for d in s.entities)
    )


def _reuse_target(
    node: QuestionNode, atoms: list[AtomicFact], proofs: list[CoverageProof],
    registry: SemanticRegistry,
) -> AtomicFact | None:
    """A follow-up scalar can already be present in the parent's full breakdown."""
    if len(node.depends_on) != 1 or re.search(
        "率|占比|排名|变化|趋势|明细|名单|对比|新增|分布|男|女|机构|未报|剩余|名额|年龄"
        "|产线|产品|客户|各|每|清单|谁|哪些人|姓名|周",
        node.intent,
    ):
        return None
    candidates = []
    for atom in atoms:
        if (atom.question_id != node.depends_on[0] or atom.value is None
                or (atom.entity,) != node.target_entities
                or atom.capability_id.split(".")[0] not in node.domains
                or atom.time_scope.compiled != node.time_scope.compiled):
            continue
        spec = registry.capabilities[atom.capability_id]
        measure = next(m for m in spec.measures if m.field == atom.measure)
        if (spec.exposure.allow_model and measure.target_terms
                and any(c in node.intent for c in measure.cues)
                and any(p.complete and p.question_id == atom.question_id
                        and atom.branch_id in p.branch_ids and p.measure == atom.measure
                        for p in proofs)):
            candidates.append(atom)
    return candidates[0] if len(candidates) == 1 else None


def compute_facts(
    plan: QuestionPlan, reads: Sequence[SemanticRead], *,
    registry: SemanticRegistry = DEFAULT_REGISTRY,
    discoveries: Mapping[str, tuple[str, ...]] | None = None,
) -> SemanticFacts:
    atoms: list[AtomicFact] = []
    derived: list[DerivedFact] = []
    proofs: list[CoverageProof] = []
    targets: dict[str, str] = {}
    unlocked: list[tuple[str, str]] = []
    for node in plan.nodes:
        if node.depends_on and not node.gap:
            names = {targets.get(key) for key in node.depends_on}
            target = next(iter(names)) if len(names) == 1 else None
            if target and (not node.target_entities or node.target_entities == (target,)):
                unlocked.append((node.id, target))
                node = replace(node, target_entities=(target,))
                if not any(r.question_id == node.id for r in reads):
                    reused = _reuse_target(node, atoms, proofs, registry)
                    if reused:
                        atoms.append(replace(reused, question_id=node.id))
                        proofs.append(CoverageProof(
                            node.id, reused.measure, (target,), reused.time_axis, "complete",
                            branch_ids=(reused.branch_id,), capability_id=reused.capability_id,
                        ))
                        targets[node.id] = target
                        continue
            else:
                continue
        if node.gap:
            requested = [
                (key, m.field, m.axis or s.time.axis)
                for key in registry.lookup_terms(node.intent)
                if (s := registry.get(key)) and s.exposure.allow_facts
                and key.split(".")[0] in node.domains for m in s.measures
            ]
            for key, field, axis in requested or [("", "*", node.time_scope.requested)]:
                proofs.append(CoverageProof(
                    node.id, field, node.target_entities, axis, "unsupported_window",
                    missing_dates=node.time_scope.compiled, reason=node.gap, capability_id=key,
                ))
            continue
        available: dict[str, list[SemanticRead]] = defaultdict(list)
        for read in reads:
            spec = registry.get(read.capability_id)
            if (read.question_id == node.id and spec and spec.exposure.allow_facts
                    and not read.view.get("error_code")):
                available[read.capability_id].append(read)
        for capability, results in available.items():
            spec = registry.capabilities[capability]
            if spec.directory_cues and not directory_only(node, spec, plan, available, registry):
                continue
            missing_scope: tuple[str, ...] = ()
            incomplete_scope = False
            collective = collective_request(node, spec, registry)
            if collective:
                for dim in spec.entities:
                    if not dim.discovery_source:
                        continue
                    directory = registry.capabilities[dim.discovery_source]
                    expected = {
                        name for r in available.get(dim.discovery_source, ())
                        if not (r.view.get("stale") or r.paging.get("has_more")
                                or r.paging.get("truncated") or (r.paging.get("page") or 1) > 1)
                        for _, name in values(r, directory.entities[0].field)
                    }
                    from_context = not expected
                    if from_context and discoveries:
                        expected.update(discoveries.get(dim.discovery_source, ()))
                    seen = {name for r in results for _, name in values(r, dim.field)}
                    missing_scope = tuple(sorted(expected - seen))
                    incomplete_scope = (not expected or not seen.issubset(expected)
                                        or from_context and bool(missing_scope))
            groups = list(_groups(results, spec))
            narrowing = set(spec.coverage.narrowing_filters)
            groups.sort(key=lambda g: bool(narrowing.intersection(g[0].filters)))
            proven: set[tuple[object, ...]] = set()
            gathered: dict[str, list[int]] = defaultdict(list)
            complete_groups: dict[str, int] = defaultdict(int)
            redundant: dict[str, int] = defaultdict(int)
            for group in groups:
                matched, ambiguous = match_entities(node, spec, group)
                totals: dict[str, int] = {}
                for measure in spec.measures:
                    if (measure.field == spec.time.window_measure and node.time_scope.is_today
                            and not node.target_entities and spec.time.today_measure
                            and any(_number(v) is not None
                                    for _, v in values(group[0], spec.time.today_measure))):
                        continue
                    scope_key = (
                        measure.field, str(sorted(group[0].scope.items())),
                        *(group[0].data.get(k) for k in spec.time.parameters
                          if k in {"date_from", "date_to"}),
                    )
                    if scope_key in proven and all(narrowed_empty(r, spec) for r in group):
                        redundant[measure.field] += 1
                        continue
                    if measure.text and not any(t in node.intent for t in measure.cues):
                        continue
                    if node.target_entities and any(
                        m.share_total == measure.field for m in spec.measures
                    ):
                        # Preserve the global divisor and its provenance without claiming
                        # coverage of a named entity from an event-wide scalar.
                        scalar = _extract(
                            replace(node, target_entities=()), spec, measure, group, {},
                        )
                        if len(scalar) == 1 and scalar[0].value is not None:
                            totals[measure.field] = len(atoms)
                            atoms.extend(scalar)
                        continue
                    # A unit ranking is a snapshot even when the same question includes
                    # a multi-day prison trend. Prove it against its own day's rows.
                    scope_node, source = node, group
                    if (spec.time.date_field and measure.target_terms and not node.target_entities
                            and measure.aggregation == "value" and _ranking(node.intent)
                            and len(node.time_scope.compiled) > 1):
                        snapshots = [(r, related(r, {}, spec.time.date_field)) for r in group]
                        days = [d for _, d in snapshots if d in node.time_scope.compiled]
                        if not days:
                            continue
                        day = max(days)
                        source = [r for r, d in snapshots if d == day]
                        scope_node = replace(
                            node, time_scope=replace(node.time_scope, compiled=(day,)),
                        )
                    batch = _measure_batch(scope_node, spec, measure, source, matched)
                    if not batch:
                        continue
                    observed = {d for a in batch for d in a.time_scope.observed}
                    unknown = any(a.quality == "unknown_value" and a.state not in
                                  measure.exclude_states for a in batch)
                    if measure.date_field or spec.time.month_field and any(a.day for a in batch):
                        unknown |= len({(a.day, a.entity) for a in batch}) != len(batch)
                    if measure.share_total:
                        denom = totals.get(measure.share_total)
                        if denom is not None:
                            divisor = atoms[denom].value
                            if divisor is not None:
                                unknown |= sum(a.value or 0 for a in batch) > divisor
                    if measure.parent_key:
                        parents = {(a.parent, a.value) for a in batch}
                        unknown |= len(parents) != len({a.parent for a in batch})
                    proof = prove_coverage(
                        scope_node, spec, measure, source, observed=observed, matched=matched,
                        ambiguous=ambiguous, missing_scope=missing_scope, unknown=unknown,
                        incomplete_scope=incomplete_scope,
                    )
                    if measure.observed_interval:
                        dates = tuple(v for k in measure.observed_interval
                                      if (v := related(source[0], {}, k)))
                        batch = [replace(a, time_scope=replace(a.time_scope, observed=dates))
                                 for a in batch]
                    indices = list(range(len(atoms), len(atoms)+len(batch)))
                    atoms.extend(batch)
                    # Only the unreported rows of a single snapshot may be
                    # omitted. Never infer a total or a time series from a subset.
                    if (proof.status == "unknown_value" and measure.aggregation == "value"
                            and measure.target_terms and not node.target_entities
                            and not collective and len(observed) == 1
                            and len({a.entity for a in batch if a.entity}) == len(batch)):
                        omitted = tuple(a.entity for a in batch if a.entity and a.value is None)
                        known = [i for i in indices if atoms[i].value is not None]
                        nulls = sum(
                            raw is None for r in source for _, raw in values(r, measure.field)
                        )
                        if omitted and known and len(omitted) == nulls:
                            proof = replace(proof, omitted_unknown_entities=omitted)
                            derived.extend(
                                replace(f, coverage_status=proof.status,
                                        omitted_unknown_entities=omitted)
                                for f in _derive(
                                    node, measure, atoms, known, None, registry=registry,
                                )
                                if f.rank is not None
                            )
                    proofs.append(proof)
                    if proof.complete:
                        if not set(source[0].filters).intersection(spec.coverage.narrowing_filters):
                            proven.add(scope_key)
                        if collective and measure.target_terms:
                            gathered[measure.field].extend(indices)
                            complete_groups[measure.field] += 1
                            continue
                        if len(batch) == 1:
                            totals[measure.field] = indices[0]
                        derived.extend(_derive(
                            node, measure, atoms, indices, totals.get(measure.share_total or ""),
                            registry=registry, directory=bool(spec.directory_cues),
                        ))
            for measure in spec.measures:
                count = complete_groups[measure.field]
                if count and count + redundant[measure.field] == len(groups):
                    derived.extend(_derive(
                        node, measure, atoms, gathered[measure.field], None, registry=registry,
                    ))
        resolved = _target(node, derived, atoms, proofs, registry)
        if resolved:
            targets[node.id] = resolved
    derived.extend(_pair_differences(plan, atoms, proofs))
    derived.extend(_custody_differences(atoms, proofs, registry))
    return SemanticFacts(tuple(atoms), tuple(derived), tuple(proofs), tuple(unlocked))
