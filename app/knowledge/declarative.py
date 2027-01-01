"""Immutable facts only. No execution or tool selection semantics."""

import hashlib
import json
import re
import unicodedata

from app.knowledge.basic_knowledge import BasicKnowledge, KnowledgeItem, sanitize_knowledge_text
from app.ports.knowledge_base import (
    KnowledgeBaseError,
    KnowledgeDiff,
    KnowledgeEntry,
    KnowledgeEntryDiff,
    KnowledgeSnapshot,
    KnowledgeVersionRecord,
)
from app.user_memories import sensitive_kind

_FORBIDDEN = re.compile(
    r"合并报送|拆问|选源|路由规则|优先(?:查|用|选)|调用工具|如果.+(?:则|就)|"
    r"(?:来源|数据源|工具|路由|拆分|查询|调用|source|tool|route|split)\s*[:：]|"
    r"(?:在押|备勤|金额|人数|人次|数量|合计|总数)\D{0,6}\d|[+*]|\d\s*-\s*\d|"
    r"(?:公式|计算|比值|人均|效率|比例|等于)[\w:：]+/\w|"
    r"(?:为|是|按)\w+/\w|"
    r"(?:数|量|额|率|次|值|价|时长|面积|重量|分)\s*/\s*\w+(?:数|量|额|率|次|值|价|时长|面积|重量|分)|"
    r"(?:产值|总和|工时)\s*/|/\s*工时|"
    r"\d\s*/\s*\d|(?:合计|总数|人数|金额|数量|人次|分子|分母)\s*/|"
    r"/\s*(?:合计|总数|人数|金额|数量|人次|分子|分母)|"
    r"(?<![a-z0-9_])(?:[a-z]|\d+)\s*/\s*(?:[a-z]|\d+)(?![a-z0-9_])|"
    r"[{}$=<>\x60]|[a-z_]\w*\([^)]*\)|"
    r"\b(?:if|then|else|route|select|split|when|source_rule|tool_call)\b|"
    r"密码|密钥|身份证|警号|手机号|凭据|口令|api[_ -]?key|pin\d|"
    r"\d{6,}|\d+(?:\.\d+)?\s*(?:人|元|万|件|笔|次|名|%|个|条)",
    re.I,
)


def validate_declarative_entry(entry: KnowledgeEntry) -> KnowledgeEntry:
    for value in (entry.title, entry.content):
        normalized = unicodedata.normalize("NFKC", value)
        compact = "".join(normalized.split())
        if (
            sanitize_knowledge_text(compact) == "[REDACTED]"
            or sanitize_knowledge_text(normalized) == "[REDACTED]"
            or sensitive_kind(normalized) is not None
            or _FORBIDDEN.search(normalized)
            or _FORBIDDEN.search(compact)
            or any(unicodedata.category(c) == "Cf" for c in value)
        ):
            raise KnowledgeBaseError("unsafe_knowledge_entry")
    if not entry.content:
        if entry.kind != "department_profile":
            raise KnowledgeBaseError("empty_fact")
        return entry.model_copy(update={"content": "职责未知"})
    return entry


def compute_knowledge_digest(entries: tuple[KnowledgeEntry, ...]) -> str:
    canonical = json.dumps(
        [e.model_dump(mode="json") for e in entries], sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def project_visible_knowledge(
    version: KnowledgeVersionRecord,
    *,
    tenant_id: str,
    departments: frozenset[str] = frozenset(),
    permissions: frozenset[str] = frozenset(),
) -> tuple[KnowledgeEntry, ...]:
    if version.tenant_id != tenant_id:
        raise KnowledgeBaseError("tenant_mismatch")
    return tuple(
        e
        for e in version.entries
        if (not e.departments or departments.intersection(e.departments))
        and permissions.issuperset(e.required_permissions)
    )


def build_snapshot(
    version: KnowledgeVersionRecord,
    *,
    tenant_id: str,
    departments: frozenset[str] = frozenset(),
    permissions: frozenset[str] = frozenset(),
) -> KnowledgeSnapshot:
    if compute_knowledge_digest(version.entries) != version.digest:
        raise KnowledgeBaseError("knowledge_digest_mismatch")
    return KnowledgeSnapshot(
        tenant_id=tenant_id,
        version_id=version.version_id,
        digest=version.digest,
        visible_entries=project_visible_knowledge(
            version, tenant_id=tenant_id, departments=departments, permissions=permissions
        ),
    )


def diff_versions(
    before: KnowledgeVersionRecord | None, after: KnowledgeVersionRecord
) -> KnowledgeDiff:
    if before and before.tenant_id != after.tenant_id:
        raise KnowledgeBaseError("tenant_mismatch")
    old = {e.entry_id: e for e in before.entries} if before else {}
    new = {e.entry_id: e for e in after.entries}
    return KnowledgeDiff(
        base_version_id=before.version_id if before else None,
        version_id=after.version_id,
        changes=tuple(
            KnowledgeEntryDiff(entry_id=k, before=old.get(k), after=new.get(k))
            for k in sorted(old.keys() | new.keys())
            if old.get(k) != new.get(k)
        ),
    )


def as_basic_knowledge(base: BasicKnowledge, snapshot: KnowledgeSnapshot | None) -> BasicKnowledge:
    if snapshot is None:
        return base
    return BasicKnowledge(
        static_items=base.static_items
        + tuple(
            KnowledgeItem(category="enterprise_term", keywords=(e.title,), content=e.content)
            for e in snapshot.visible_entries
        )
    )
