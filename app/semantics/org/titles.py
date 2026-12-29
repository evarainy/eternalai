"""Classify complete title terms, never substrings or annotations."""

import re
from dataclasses import dataclass
from typing import Literal

from app.semantics.org.contracts import OrgKnowledgeRules


@dataclass(frozen=True, slots=True)
class ParsedJobTitle:
    role: Literal["none", "principal", "deputy", "other"]
    titles: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def parse_job_title(
    job_title_id: str | None, raw_name: str | None, rules: OrgKnowledgeRules,
) -> ParsedJobTitle:
    anchor = job_title_id in rules.principal_anchor_ids
    if raw_name is None:
        if anchor:
            return ParsedJobTitle("principal", notes=("岗位名缺失，按正职岗位编号识别。",))
        return ParsedJobTitle("none" if job_title_id is None else "other")
    name = re.sub(r"[(（][^()（）]*[)）]", "", raw_name)
    titles = tuple(filter(None, ("".join(t.split()) for t in re.split(r"[、/,，]", name))))
    if job_title_id is None:
        return ParsedJobTitle("none", titles, ("缺少岗位编号，未认定职务。",) if raw_name else ())
    principal = not rules.principal_titles.isdisjoint(titles)
    deputy = not rules.deputy_titles.isdisjoint(titles)
    if deputy:
        notes = ("岗位信息冲突，未按正职纳入。",) if anchor or principal else ()
        return ParsedJobTitle("deputy", titles, notes)
    if principal:
        return ParsedJobTitle("principal", titles)
    notes = ("岗位编号与名称不符，未按正职纳入。",) if anchor else ()
    return ParsedJobTitle("other", titles, notes)
