"""Resolve a union of queries against one authorized view and one active roster."""

import json
from collections import Counter, defaultdict
from dataclasses import replace

from app.ports.organization_directory import (
    OrganizationDirectoryReadView,
    OrganizationUserMembership,
)
from app.semantics.contracts import EntityDimension
from app.semantics.entities import normalize_entity, resolve_entity
from app.semantics.org.contracts import (
    OrgAmbiguousFacet,
    OrgAudienceQuery,
    OrgAudienceResolution,
    OrgCatalogProjection,
    OrgDepartmentCount,
    OrgKnowledgeRules,
    OrgSelector,
    ResolvedOrgPerson,
)
from app.semantics.org.titles import parse_job_title

_GROUPS = {
    "any": "不限岗位",
    "department_heads": "部门正职",
    "department_deputies": "部门副职",
    "department_leadership": "部门正副职",
    "unit_leaders": "单位领导（需单独确认）",
}
_DEPARTMENT = EntityDimension("department", "display_name")


def _terms(values: tuple[str, ...]) -> str:
    return "、".join(json.dumps(value, ensure_ascii=False) for value in values)


def _describe_selector(selector: OrgSelector) -> str:
    parts = ["部门" + _terms(selector.departments) if selector.departments else "全部部门"]
    if selector.include_subdepartments:
        parts.append("含下级部门")
    elif selector.departments:
        parts.append("不含下级部门")
    if selector.department_category != "any":
        parts.append("仅监区" if selector.department_category == "prison_area" else "仅机关科室")
    if selector.role_group != "any":
        parts.append(_GROUPS[selector.role_group])
    if selector.job_titles:
        parts.append("岗位" + _terms(selector.job_titles))
    if selector.person_names:
        parts.append("点名" + _terms(selector.person_names))
    return "（" + "，".join(parts) + "）"


def _original_scope(queries: tuple[OrgAudienceQuery, ...], recipients: tuple[str, ...]) -> str:
    scopes = []
    for query in queries:
        label = f"标签{json.dumps(query.label, ensure_ascii=False)}，" if query.label else ""
        scope = label + "包括" + "或".join(map(_describe_selector, query.include))
        if query.exclude:
            scope += "，排除" + "或".join(map(_describe_selector, query.exclude))
        scopes.append(scope)
    if recipients:
        scopes.append("另点名" + _terms(recipients))
    return "；".join(scopes)


def build_org_catalog(
    view: OrganizationDirectoryReadView, rules: OrgKnowledgeRules, *, stale: bool = False,
) -> OrgCatalogProjection:
    departments: dict[str, set[str]] = defaultdict(set)
    titles: dict[str, set[str]] = defaultdict(set)
    for row in view.memberships:
        departments[row.department_id].add(row.user_id)
        for title in parse_job_title(row.job_title, row.job_title_name, rules).titles:
            titles[title].add(row.user_id)
    return OrgCatalogProjection(
        status="ready",
        departments=tuple(
            OrgDepartmentCount(d.display_name, len(departments[d.department_id]))
            for d in view.departments
        ),
        job_titles=tuple((title, len(users)) for title, users in sorted(titles.items())),
        groups=tuple(_GROUPS.items()), snapshot_version=view.snapshot_version,
        directory_synced_at=view.last_success_at, directory_stale=stale,
    )


def _departments(
    view: OrganizationDirectoryReadView, selector: OrgSelector, rules: OrgKnowledgeRules,
) -> set[str] | OrgAudienceResolution:
    names = {d.department_id: d.display_name for d in view.departments}
    selected: set[str] = set()
    for term in selector.departments:
        match = resolve_entity(term, names.values(), _DEPARTMENT)
        hits = {key for key, name in names.items() if name.strip() in match.candidates}
        if not hits:
            # resolve_entity intentionally avoids guessing numeric abbreviations.
            key = normalize_entity(term)
            partial = tuple(name for name in names.values() if key in normalize_entity(name))
            if len(partial) > 1:
                return OrgAudienceResolution("ambiguous", ambiguous_departments=partial)
            return OrgAudienceResolution("empty", notes=("未找到指定部门，请核对部门全称。",))
        if match.status != "exact" or len(hits) != 1:
            return OrgAudienceResolution("ambiguous", ambiguous_departments=match.candidates)
        selected.update(hits)
    if not selector.departments:
        selected.update(names)
    elif selector.include_subdepartments:
        children: dict[str, list[str]] = defaultdict(list)
        for dep in view.departments:
            if dep.parent_department_id:
                children[dep.parent_department_id].append(dep.department_id)
        pending = list(selected)
        while pending:
            for child in children[pending.pop()]:
                if child not in selected:
                    pending.append(child)
                    selected.add(child)
    if selector.department_category == "prison_area":
        selected.intersection_update(rules.prison_area_department_ids)
    elif selector.department_category == "office":
        selected.difference_update(rules.prison_area_department_ids)
    return selected


def _ambiguity(
    rows: list[OrganizationUserMembership], departments: dict[str, str],
) -> OrgAudienceResolution:
    facets = tuple(dict.fromkeys(
        OrgAmbiguousFacet(departments.get(r.department_id, "未归属部门"), r.job_title_name)
        for r in rows
    ))
    return OrgAudienceResolution("ambiguous", ambiguous_facets=facets)


def resolve_org_audience(
    view: OrganizationDirectoryReadView, queries: tuple[OrgAudienceQuery, ...],
    rules: OrgKnowledgeRules, *, exclude_user_id: str, active_leader_ids: frozenset[str],
    recipients: tuple[str, ...] = (), stale: bool = False,
) -> OrgAudienceResolution:
    departments = {d.department_id: d.display_name for d in view.departments}
    by_name: dict[str, list[OrganizationUserMembership]] = defaultdict(list)
    for row in view.memberships:
        if row.display_name:
            by_name[row.display_name].append(row)
    parsed = {
        row: parse_job_title(row.job_title, row.job_title_name, rules)
        for row in view.memberships
    }
    head_scope: set[str] = set()
    filled: set[str] = set()
    deputies: set[str] = set()
    notes: set[str] = set()
    matches: dict[str, list[tuple[OrganizationUserMembership, str]]] = defaultdict(list)
    for query in queries:
        included: list[tuple[OrganizationUserMembership, str]] = []
        excluded: set[str] = set()
        query_heads: set[str] = set()
        query_filled: set[str] = set()
        query_deputies: set[tuple[str, str]] = set()
        for index, selector in enumerate((*query.include, *query.exclude)):
            negative = index >= len(query.include)
            scope = _departments(view, selector, rules)
            if isinstance(scope, OrgAudienceResolution):
                return replace(scope, snapshot_version=view.snapshot_version)
            group: str = selector.role_group
            heads = group == "department_heads" and not negative
            if heads:
                query_heads.update(scope)
            elif (
                negative and not selector.person_names and not selector.job_titles
                and group in {"any", "department_heads", "department_leadership"}
            ):
                query_heads.difference_update(scope)
            wanted = {"".join(t.split()) for t in selector.job_titles}
            matched_names: dict[str, list[OrganizationUserMembership]] = defaultdict(list)
            for row, title in parsed.items():
                if row.department_id not in scope:
                    continue
                if wanted and wanted.isdisjoint(title.titles):
                    continue
                if group in {"department_heads", "department_deputies", "department_leadership"}:
                    notes.update(title.notes)
                if heads:
                    if title.role == "principal":
                        query_filled.add(row.department_id)
                    elif title.role == "deputy" and (
                        row.user_id != exclude_user_id and row.user_id not in active_leader_ids
                    ):
                        query_deputies.add((row.department_id, row.user_id))
                if (
                    (group == "department_heads" and title.role != "principal")
                    or (group == "department_deputies" and title.role != "deputy")
                    or (
                        group == "department_leadership"
                        and title.role not in {"principal", "deputy"}
                    )
                    or (group == "unit_leaders" and row.user_id not in active_leader_ids)
                ):
                    continue
                if selector.person_names:
                    if not row.display_name or row.display_name not in selector.person_names:
                        continue
                    matched_names[row.display_name].append(row)
                if negative:
                    excluded.add(row.user_id)
                else:
                    included.append((row, group))
            for rows in matched_names.values():
                if len({m.user_id for m in rows}) > 1:
                    return _ambiguity(rows, departments)
            if any(name not in matched_names for name in selector.person_names):
                return OrgAudienceResolution("empty", notes=("指定范围内未找到点名人员。",))
        # Each exclusion applies only to this query, before unioning the references.
        head_scope.update(query_heads)
        filled.update(query_filled & query_heads)
        deputies.update(
            uid for department, uid in query_deputies
            if department in query_heads and uid not in excluded
        )
        for row, group in included:
            if row.user_id not in excluded:
                matches[row.user_id].append((row, group))

    excluded_self = matches.pop(exclude_user_id, None) is not None
    # Only an explicit unit-leader hit can retain a roster member, even across unions.
    for leader_id in active_leader_ids.intersection(matches):
        hits = [(m, g) for m, g in matches[leader_id] if g == "unit_leaders"]
        if hits:
            matches[leader_id] = hits
        else:
            del matches[leader_id]
    people: list[ResolvedOrgPerson] = []
    roles: Counter[str] = Counter()
    unresolved = 0
    for user_id, hits in sorted(matches.items()):
        row, group = hits[0]
        if not row.display_name:
            unresolved += 1
            continue
        concurrent = len({m.department_id for m, _ in hits}) > 1
        if concurrent:
            notes.add("兼职人员按首次命中部门合并计数。")
        people.append(ResolvedOrgPerson(
            user_id, row.display_name, departments[row.department_id], row.job_title_name,
            _GROUPS[group] + ("（含兼职）" if concurrent else ""), user_id in active_leader_ids,
        ))
        roles[parsed[row].role] += 1

    remaining: list[str] = []
    counts = Counter(person.department for person in people)
    for name in dict.fromkeys(recipients):
        rows = by_name.get(name, [])
        ids = {r.user_id for r in rows}
        matched = not ids.isdisjoint(matches)
        leader = not ids.isdisjoint(active_leader_ids)
        if len(ids) > 1 and (matched or exclude_user_id in ids or leader):
            return _ambiguity(rows, departments)
        if matched:
            continue
        if exclude_user_id in ids:
            excluded_self = True
            continue
        if leader:
            notes.add("已排除未通过单位领导群体明确纳入的名册成员。")
            continue
        remaining.append(name)
        if len(ids) == 1:
            deputies.difference_update(ids)
        department = departments.get(rows[0].department_id) if len(ids) == 1 else None
        counts[department or "其他点名"] += 1

    total = len(people) + len(remaining)
    breakdown = tuple(
        OrgDepartmentCount(name, count)
        for name, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    )
    if total > 80:
        return OrgAudienceResolution(
            "over_limit_requires_narrowing", snapshot_version=view.snapshot_version,
            total_matched=total, department_breakdown=breakdown,
        )
    return OrgAudienceResolution(
        "ready" if total else "empty", view.snapshot_version, view.last_success_at, stale,
        queries=queries, people=tuple(people), remaining_explicit_recipients=tuple(remaining),
        total_matched=total + unresolved, excluded_self=excluded_self, unresolved_count=unresolved,
        deputy_excluded_count=len(deputies.difference(matches)),
        empty_head_departments=tuple(sorted(departments[d] for d in head_scope - filled)),
        department_breakdown=breakdown, role_breakdown=tuple(sorted(roles.items())),
        notes=tuple(sorted(notes)),
        summary="、".join(dict.fromkeys(_GROUPS[s.role_group] for q in queries for s in q.include)),
        original_scope=_original_scope(queries, recipients),
    )
