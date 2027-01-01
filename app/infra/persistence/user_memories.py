"""PostgreSQL memory store with atomic limits and tombstone-aware deduplication."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import RowMapping, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ports.user_memories import (
    MEMORY_LIMIT,
    MemoryCandidate,
    MemoryCategory,
    MemoryOwner,
    MemoryReconciliationAction,
    UserMemory,
    UserMemoryStoreError,
)
from app.user_memories import normalize, validated_content

_LOG = logging.getLogger("uvicorn.error.personal_memory")
_OWNER = "tenant_id = :tenant_id AND ai_user_id = :ai_user_id"
_REQUEST = _OWNER + " AND session_id = :session_id AND client_request_id = :client_request_id"
# The request table and last_request_seq are created in the same migration.
_HAS_RECONCILIATION = text(
    "SELECT to_regclass(format('%I.user_memory_requests', current_schema())) IS NOT NULL"
)
_NEXT = text(
    "SELECT GREATEST("
    f"COALESCE((SELECT MAX(last_request_seq) FROM user_memories WHERE {_OWNER}), 0), "
    f"COALESCE((SELECT MAX(request_seq) FROM user_memory_requests WHERE {_OWNER}), 0)) + 1"
)
_LIVE = _OWNER + " AND deleted_at IS NULL"
_LIVE_ID = _LIVE + " AND id = :id"
_FIELDS = "id, category, content, user_edited, created_at, updated_at"
_SOFT_DELETE = text(
    "UPDATE user_memories SET deleted_at = clock_timestamp(), "
    f"updated_at = clock_timestamp(), last_request_seq = :seq WHERE {_LIVE_ID} RETURNING id"
)
_SOURCE_ARRAY = "ARRAY[CAST(:source_digest AS text)]"
_SOURCE_EXISTS = text(
    f"SELECT EXISTS (SELECT 1 FROM user_memories WHERE {_OWNER} "
    f"AND source_digests @> {_SOURCE_ARRAY})"
)
# Attach the source to duplicates even when all live slots are taken.
_INSERT_SQL = (
    "WITH duplicate AS ("
    f"UPDATE user_memories SET source_digests = source_digests || {_SOURCE_ARRAY} "
    f"WHERE {_OWNER} AND category = :category AND normalized = :normalized "
    f"AND NOT (source_digests @> {_SOURCE_ARRAY}) RETURNING id) "
    "INSERT INTO user_memories (id, tenant_id, ai_user_id, category, content, "
    "normalized, source_session_id, source_digests{column}) "
    "SELECT :id, :tenant_id, :ai_user_id, :category, :content, "
    f":normalized, :session_id, {_SOURCE_ARRAY}{{value}} "
    "WHERE :has_slot AND NOT EXISTS (SELECT 1 FROM duplicate) "
    "ON CONFLICT ON CONSTRAINT uq_user_memories_owner_category_normalized DO NOTHING "
    "RETURNING id"
)
_ATTACH_OR_INSERT = text(_INSERT_SQL.format(column=", last_request_seq", value=", :seq"))
_LEGACY_INSERT = text(_INSERT_SQL.format(column="", value=""))


async def _lock_owner(session: AsyncSession, owner: MemoryOwner) -> bool:
    """Lock this owner and check capabilities in this transaction's schema only."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": json.dumps(["user_memories", owner.tenant_id, owner.ai_user_id])},
    )
    return bool(await session.scalar(_HAS_RECONCILIATION))


async def _next_seq(session: AsyncSession, owner: MemoryOwner) -> int:
    # The owner lock covers both this read and the mutation that records its result.
    return int((await session.execute(_NEXT, asdict(owner))).scalar_one())


async def _align_edited_key(
    session: AsyncSession, owner: MemoryOwner, category: MemoryCategory, key: str, seq: int,
) -> list[UUID] | None:
    """Resolve only this key after older PATCH versions changed content alone."""
    params = {**asdict(owner), "category": category, "key": key}
    scope = _OWNER + " AND category = :category"
    rows = await session.execute(
        text(f"SELECT id, content, normalized, last_request_seq FROM user_memories WHERE {scope} "
             "AND (user_edited OR normalized = :key) AND normalized NOT LIKE ' merged %' "
             "ORDER BY deleted_at IS NULL DESC, last_request_seq DESC, updated_at DESC, id"),
        params,
    )
    matches: list[UUID] = []
    occupied = None
    for row in rows:
        actual = normalize(row.content)
        if actual == key:
            if row.last_request_seq > seq:
                return None
            matches.append(row.id)
        if row.normalized == key:
            occupied = row

    if occupied is not None:
        if occupied.id in matches:
            return matches
        # A stale key can also mask a genuinely new fact. If another row
        # already owns the edited wording, keep this one addressable by id.
        await session.execute(
            text("UPDATE user_memories SET normalized = CASE WHEN EXISTS "
                 f"(SELECT 1 FROM user_memories WHERE {scope} AND normalized = :actual) "
                 f"THEN ' legacy ' || id::text ELSE :actual END WHERE {scope} AND id = :id"),
            {**params, "id": occupied.id, "actual": normalize(occupied.content)},
        )
    if matches:
        await session.execute(
            text(f"UPDATE user_memories SET normalized = :key WHERE {scope} AND id = :id"),
            {**params, "id": matches[0]},
        )
    return matches


def _memory(row: RowMapping) -> UserMemory:
    return UserMemory(
        row["id"], row["category"], row["content"],
        row["user_edited"], row["created_at"], row["updated_at"],
    )


class PostgreSQLUserMemoryStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        try:
            async with self._sessions.begin() as session:
                yield session
        except (OSError, SQLAlchemyError) as error:
            raise UserMemoryStoreError(type(error).__name__) from None

    async def list_active(self, owner: MemoryOwner) -> list[UserMemory]:
        async with self._transaction() as session:
            result = await session.execute(
                text(f"SELECT {_FIELDS} FROM user_memories WHERE {_LIVE} "
                     "ORDER BY updated_at DESC, id DESC"),
                asdict(owner),
            )
            return [_memory(row) for row in result.mappings()]

    async def update(self, owner: MemoryOwner, memory_id: UUID, content: str) -> UserMemory | None:
        content = validated_content(content)
        async with self._transaction() as session:
            params = {**asdict(owner), "id": memory_id, "normalized": normalize(content)}
            if not await _lock_owner(session, owner):
                result = await session.execute(
                    text("UPDATE user_memories SET content = :content, user_edited = true, "
                         f"updated_at = clock_timestamp() WHERE {_LIVE_ID} RETURNING {_FIELDS}"),
                    {**params, "content": content},
                )
                row = result.mappings().one_or_none()
                return None if row is None else _memory(row)
            # PATCH must preserve the UI's id. Retire the duplicate's key in a
            # namespace that normalize() can never produce (leading whitespace).
            target = (await session.execute(
                text(f"SELECT category FROM user_memories WHERE {_LIVE_ID}"),
                params,
            )).mappings().one_or_none()
            if target is None:
                return None
            seq = await _next_seq(session, owner)
            params.update(category=target["category"], seq=seq)
            matches = await _align_edited_key(
                session, owner, target["category"], params["normalized"], seq,
            )
            await session.execute(
                text("UPDATE user_memories SET normalized = ' merged ' || id::text, "
                     "deleted_at = clock_timestamp(), updated_at = clock_timestamp(), "
                     f"last_request_seq = :seq WHERE {_OWNER} AND category = :category "
                     "AND id = ANY(:matches) AND id <> :id"),
                {**params, "matches": matches},
            )
            result = await session.execute(
                text("UPDATE user_memories SET content = :content, normalized = :normalized, "
                     "user_edited = true, deleted_at = NULL, last_request_seq = :seq, "
                     f"updated_at = clock_timestamp() WHERE {_OWNER} AND id = :id "
                     f"RETURNING {_FIELDS}"),
                {**params, "content": content},
            )
            return _memory(result.mappings().one())

    async def delete(self, owner: MemoryOwner, memory_id: UUID) -> bool:
        async with self._transaction() as session:
            params = {**asdict(owner), "id": memory_id}
            if await _lock_owner(session, owner):
                params["seq"] = await _next_seq(session, owner)
                result = await session.execute(_SOFT_DELETE, params)
            else:
                result = await session.execute(
                    text("UPDATE user_memories SET deleted_at = clock_timestamp(), "
                         f"updated_at = clock_timestamp() WHERE {_LIVE_ID} RETURNING id"),
                    params,
                )
            return result.scalar_one_or_none() is not None

    async def has_source(self, owner: MemoryOwner, source_digest: str) -> bool:
        async with self._transaction() as session:
            result = await session.execute(
                _SOURCE_EXISTS, {**asdict(owner), "source_digest": source_digest}
            )
            return bool(result.scalar_one())

    async def reserve_request(
        self, owner: MemoryOwner, session_id: str, client_request_id: str,
    ) -> int | None:
        async with self._transaction() as session:
            if not await _lock_owner(session, owner):
                _LOG.info("memory.skip operation=reserve reason=schema_unavailable")
                return None
            # A failed/cancelled extraction remains skipped and cannot be replayed.
            result = await session.execute(
                text("INSERT INTO user_memory_requests "
                     "(tenant_id, ai_user_id, session_id, client_request_id, request_seq) "
                     "VALUES (:tenant_id, :ai_user_id, :session_id, :client_request_id, :seq) "
                     "ON CONFLICT (tenant_id, ai_user_id, session_id, client_request_id) "
                     "DO NOTHING RETURNING request_seq"),
                {
                    **asdict(owner), "session_id": session_id,
                    "client_request_id": client_request_id,
                    "seq": await _next_seq(session, owner),
                },
            )
            seq = result.scalar_one_or_none()
            if seq is None:
                _LOG.info("memory.skip reason=request_replayed")
                return None
            return int(seq)

    async def apply_reconciliation(
        self,
        owner: MemoryOwner,
        session_id: str,
        client_request_id: str,
        request_seq: int,
        actions: list[MemoryReconciliationAction],
        *,
        snapshot: list[UserMemory] | None = None,
    ) -> int | None:
        params = {
            **asdict(owner), "session_id": session_id,
            "client_request_id": client_request_id, "seq": request_seq,
        }
        async with self._transaction() as session:
            if not await _lock_owner(session, owner):
                _LOG.info("memory.skip operation=apply reason=schema_unavailable")
                return 0
            eligible = await session.scalar(
                text(f"SELECT 1 FROM user_memory_requests WHERE {_REQUEST} "
                     "AND request_seq = :seq AND outcome = 'skipped'"),
                params,
            )
            if not eligible:
                return 0

            # Only untargeted category confirmations fence the whole category.
            # Mixed batches can also have an applied outcome with a category fence.
            newer = await session.execute(
                text("SELECT DISTINCT unnest(noop_categories) FROM user_memory_requests "
                     f"WHERE {_OWNER} AND request_seq > :seq "
                     "AND cardinality(noop_categories) > 0"),
                params,
            )
            protected = set(newer.scalars())
            pending = [item for item in actions if item.category not in protected]
            if actions and not pending:
                return 0
            if snapshot is not None and pending:
                # Two workers may both start from an empty list. If the older one
                # committed first, the newer one must compare against its result.
                seen = {(item.id, item.updated_at) for item in snapshot}
                affected = {item.category for item in pending}
                current = await session.execute(
                    text(f"SELECT id, category, updated_at FROM user_memories WHERE {_LIVE} "
                         "AND last_request_seq < :seq"),
                    params,
                )
                if any(
                    row.category in affected and (row.id, row.updated_at) not in seen
                    for row in current
                ):
                    return None

            changed = 0
            has_noop = not actions
            for action in sorted(pending, key=lambda item: item.action == "noop"):
                result = await self._apply_action(session, owner, session_id, request_seq, action)
                changed += result == "applied"
                has_noop = has_noop or result == "noop"
            noops = sorted({
                item.category for item in pending
                if item.action == "noop" and item.target_id is None and item.explicit
            })
            outcome = "applied" if changed else "noop" if has_noop else "skipped"
            await session.execute(
                text("UPDATE user_memory_requests SET outcome = :outcome, "
                     f"noop_categories = :noops WHERE {_REQUEST} AND request_seq = :seq"),
                {**params, "outcome": outcome, "noops": noops},
            )
            return changed

    @staticmethod
    async def _apply_action(
        session: AsyncSession,
        owner: MemoryOwner,
        session_id: str,
        seq: int,
        action: MemoryReconciliationAction,
    ) -> Literal["applied", "noop", "skipped"]:
        params = {
            **asdict(owner), "category": action.category, "id": action.target_id,
            "seq": seq, "session_id": session_id,
        }
        category = _OWNER + " AND category = :category"
        if action.action == "noop":
            if action.target_id is None and not action.explicit:
                return "noop"
            condition = " AND id = :id" if action.target_id is not None else ""
            await session.execute(
                text(f"UPDATE user_memories SET last_request_seq = :seq WHERE {category} "
                     f"AND last_request_seq < :seq{condition}"),
                params,
            )
            return "noop"

        content = validated_content(action.content or "")
        params.update(content=content, normalized=normalize(content))
        if action.target_id is None and await session.scalar(
            text(f"SELECT 1 FROM user_memories WHERE {category} "
                 "AND last_request_seq > :seq LIMIT 1"),
            params,
        ):
            return "skipped"
        matches = await _align_edited_key(
            session, owner, action.category, params["normalized"], seq,
        )
        if matches is None:
            return "skipped"
        rows = (await session.execute(
            text("SELECT id, normalized, deleted_at, user_edited, last_request_seq "
                 f"FROM user_memories WHERE {category} AND normalized NOT LIKE ' merged %' "
                 "AND (id = :id OR normalized = :normalized)"),
            params,
        )).mappings().all()
        target = next((row for row in rows if row["id"] == action.target_id), None)
        match = next((row for row in rows if row["normalized"] == params["normalized"]), None)
        if action.target_id is not None and (target is None or action.action == "add"):
            return "skipped"
        if any(row["last_request_seq"] >= seq for row in rows):
            return "skipped"
        if action.action == "add" and match is not None and match["deleted_at"] is None:
            # A duplicate is a confirmation, not an edit to the user's wording.
            await session.execute(
                text(f"UPDATE user_memories SET last_request_seq = :seq WHERE {_LIVE_ID}"),
                {**params, "id": match["id"]},
            )
            return "noop"
        explicit_change = action.explicit and action.action in ("update", "supersede")
        if any(row["deleted_at"] or row["user_edited"] for row in rows) and not explicit_change:
            return "skipped"
        if target is None and action.action != "add":
            if action.action != "supersede" or not explicit_change:
                return "skipped"
            # Never infer a live target from its category. With live peers, a
            # targetless restoration must identify an exact tombstone by value.
            if match is not None and match["deleted_at"] is None:
                return "skipped"
            if match is None and await session.scalar(
                text(f"SELECT 1 FROM user_memories WHERE {_LIVE} AND category = :category LIMIT 1"),
                params,
            ):
                return "skipped"

        # The unique constraint includes deleted rows. Reuse a matching row
        # instead of inserting a duplicate or updating another row into its key.
        destination = match if match is not None else target
        if target is not None and target is not destination and target["deleted_at"] is None:
            await session.execute(_SOFT_DELETE, params)
        elif destination is None or destination["deleted_at"] is not None:
            count = (await session.execute(
                text(f"SELECT count(*) FROM user_memories WHERE {_LIVE}"), params,
            )).scalar_one()
            if count >= MEMORY_LIMIT:
                return "skipped"

        if destination is None:
            await session.execute(
                text("INSERT INTO user_memories (id, tenant_id, ai_user_id, category, content, "
                     "normalized, source_session_id, source_digests, last_request_seq) "
                     "VALUES (:id, :tenant_id, :ai_user_id, :category, :content, :normalized, "
                     ":session_id, ARRAY[]::text[], :seq)"),
                {**params, "id": uuid4()},
            )
        else:
            await session.execute(
                text("UPDATE user_memories SET content = :content, normalized = :normalized, "
                     "deleted_at = NULL, user_edited = false, last_request_seq = :seq, "
                     "updated_at = clock_timestamp(), source_session_id = :session_id "
                     f"WHERE {category} AND id = :id"),
                {**params, "id": destination["id"]},
            )
        return "applied"

    async def add(
        self,
        owner: MemoryOwner,
        session_id: str,
        source_digest: str,
        candidates: list[MemoryCandidate],
    ) -> int:
        params = {**asdict(owner), "source_digest": source_digest, "session_id": session_id}
        async with self._transaction() as session:
            migrated = await _lock_owner(session, owner)
            if (await session.execute(_SOURCE_EXISTS, params)).scalar_one():
                return 0
            if migrated:
                params["seq"] = await _next_seq(session, owner)
            live = await session.execute(
                text("SELECT count(*) FROM user_memories WHERE " + _LIVE), params
            )
            slots = MEMORY_LIMIT - live.scalar_one()
            added = 0
            for candidate in candidates:
                if migrated:
                    await _align_edited_key(
                        session, owner, candidate.category, candidate.normalized, params["seq"],
                    )
                inserted = await session.execute(
                    _ATTACH_OR_INSERT if migrated else _LEGACY_INSERT,
                    {**params, **asdict(candidate), "id": uuid4(), "has_slot": added < slots},
                )
                added += inserted.scalar_one_or_none() is not None
            return added
