"""Version changes replace a tenant pointer without copying previous editions."""

import json
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.knowledge.declarative import (
    build_snapshot,
    compute_knowledge_digest,
    diff_versions,
    validate_declarative_entry,
)
from app.ports.knowledge_base import (
    KnowledgeBaseError,
    KnowledgeBasePort,
    KnowledgeDiff,
    KnowledgeEntry,
    KnowledgeSnapshot,
    KnowledgeVersionRecord,
)


def _draft(
    tenant_id: str, created_by: str, entries: tuple[KnowledgeEntry, ...]
) -> KnowledgeVersionRecord:
    facts = tuple(validate_declarative_entry(e) for e in entries)
    if not facts or len({e.entry_id for e in facts}) != len(facts):
        raise KnowledgeBaseError("empty_or_duplicate_entries")
    return KnowledgeVersionRecord(
        tenant_id=tenant_id,
        version_id=uuid4().hex,
        created_by=created_by,
        created_at=datetime.now(UTC),
        status="draft",
        entries=facts,
        digest=compute_knowledge_digest(facts),
    )


class _Versions(KnowledgeBasePort):
    async def _active(self, tenant_id: str) -> KnowledgeVersionRecord | None:
        raise NotImplementedError

    async def preview_diff(
        self, *, tenant_id: str, version_id: str, base_version_id: str | None = None
    ) -> KnowledgeDiff:
        before = (
            await self.get_version(tenant_id=tenant_id, version_id=base_version_id)
            if base_version_id is not None
            else await self._active(tenant_id)
        )
        return diff_versions(
            before, await self.get_version(tenant_id=tenant_id, version_id=version_id)
        )

    async def get_active_snapshot(
        self,
        *,
        tenant_id: str,
        departments: frozenset[str] = frozenset(),
        permissions: frozenset[str] = frozenset(),
    ) -> KnowledgeSnapshot | None:
        current = await self._active(tenant_id)
        return (
            build_snapshot(
                current, tenant_id=tenant_id, departments=departments, permissions=permissions
            )
            if current
            else None
        )


class InMemoryKnowledgeBaseStore(_Versions):
    def __init__(self) -> None:
        self._versions: dict[tuple[str, str], KnowledgeVersionRecord] = {}
        self._pointers: dict[str, str] = {}

    async def create_draft(
        self, *, tenant_id: str, created_by: str, entries: tuple[KnowledgeEntry, ...]
    ) -> KnowledgeVersionRecord:
        record = _draft(tenant_id, created_by, entries)
        self._versions[tenant_id, record.version_id] = record
        return record

    async def list_versions(self, *, tenant_id: str) -> list[KnowledgeVersionRecord]:
        return [
            await self.get_version(tenant_id=t, version_id=v)
            for t, v in reversed(self._versions)
            if t == tenant_id
        ]

    async def get_version(self, *, tenant_id: str, version_id: str) -> KnowledgeVersionRecord:
        record = self._versions.get((tenant_id, version_id))
        if record is None:
            raise KnowledgeBaseError("version_not_found")
        return record.model_copy(update={"active": self._pointers.get(tenant_id) == version_id})

    async def _active(self, tenant_id: str) -> KnowledgeVersionRecord | None:
        pointer = self._pointers.get(tenant_id)
        return await self.get_version(tenant_id=tenant_id, version_id=pointer) if pointer else None

    async def publish(self, *, tenant_id: str, version_id: str) -> KnowledgeVersionRecord:
        record = await self.get_version(tenant_id=tenant_id, version_id=version_id)
        if record.status != "draft":
            raise KnowledgeBaseError("draft_required")
        self._versions[tenant_id, version_id] = record.model_copy(
            update={"status": "published", "published_at": datetime.now(UTC)}
        )
        return await self.rollback(tenant_id=tenant_id, version_id=version_id)

    async def rollback(self, *, tenant_id: str, version_id: str) -> KnowledgeVersionRecord:
        record = await self.get_version(tenant_id=tenant_id, version_id=version_id)
        if record.status != "published":
            raise KnowledgeBaseError("published_version_required")
        self._pointers[tenant_id] = version_id
        return record.model_copy(update={"active": True})


_SELECT = """
    SELECT v.*, a.version_id IS NOT NULL AS active FROM knowledge_versions v
    LEFT JOIN knowledge_active_versions a USING (tenant_id, version_id)
    WHERE v.tenant_id=:tenant
"""


class PostgreSQLKnowledgeBaseStore(_Versions):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create_draft(
        self, *, tenant_id: str, created_by: str, entries: tuple[KnowledgeEntry, ...]
    ) -> KnowledgeVersionRecord:
        record = _draft(tenant_id, created_by, entries)
        async with self._sessions.begin() as db:
            await db.execute(
                text("""
                INSERT INTO knowledge_versions
                    (tenant_id, version_id, digest, status, entries, created_by, created_at)
                VALUES (:tenant_id,:version_id,:digest,:status,
                        CAST(:entries AS jsonb),:created_by,:created_at)
            """),
                {
                    **record.model_dump(),
                    "entries": json.dumps(record.model_dump(mode="json")["entries"]),
                },
            )
        return record

    async def list_versions(self, *, tenant_id: str) -> list[KnowledgeVersionRecord]:
        async with self._sessions() as db:
            rows = await db.execute(
                text(_SELECT + " ORDER BY created_at DESC, v.version_id"), {"tenant": tenant_id}
            )
            return [KnowledgeVersionRecord.model_validate(row) for row in rows.mappings()]

    async def get_version(self, *, tenant_id: str, version_id: str) -> KnowledgeVersionRecord:
        async with self._sessions() as db:
            row = (
                (
                    await db.execute(
                        text(_SELECT + " AND v.version_id=:version"),
                        {"tenant": tenant_id, "version": version_id},
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise KnowledgeBaseError("version_not_found")
            return KnowledgeVersionRecord.model_validate(row)

    async def _active(self, tenant_id: str) -> KnowledgeVersionRecord | None:
        async with self._sessions() as db:
            row = (
                (
                    await db.execute(
                        text(_SELECT + " AND a.version_id IS NOT NULL"), {"tenant": tenant_id}
                    )
                )
                .mappings()
                .one_or_none()
            )
            return KnowledgeVersionRecord.model_validate(row) if row else None

    async def publish(self, *, tenant_id: str, version_id: str) -> KnowledgeVersionRecord:
        return await self._activate(tenant_id, version_id, publish=True)

    async def rollback(self, *, tenant_id: str, version_id: str) -> KnowledgeVersionRecord:
        return await self._activate(tenant_id, version_id, publish=False)

    async def _activate(
        self, tenant_id: str, version_id: str, *, publish: bool
    ) -> KnowledgeVersionRecord:
        params = {"tenant": tenant_id, "version": version_id}
        async with self._sessions.begin() as db:
            if publish:
                row = (
                    (
                        await db.execute(
                            text("""
                    UPDATE knowledge_versions SET status='published', published_at=now()
                    WHERE tenant_id=:tenant AND version_id=:version AND status='draft'
                    RETURNING *
                """),
                            params,
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
            else:
                row = (
                    (
                        await db.execute(
                            text("""
                    SELECT * FROM knowledge_versions
                    WHERE tenant_id=:tenant AND version_id=:version AND status='published'
                """),
                            params,
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
            if row is None:
                raise KnowledgeBaseError("invalid_version_transition")
            await db.execute(
                text("""
                INSERT INTO knowledge_active_versions VALUES (:tenant,:version)
                ON CONFLICT (tenant_id) DO UPDATE SET version_id=excluded.version_id
            """),
                params,
            )
            return KnowledgeVersionRecord.model_validate({**row, "active": True})
