"""PostgreSQL storage for personal desk memos."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ports.auth import Principal
from app.ports.desk_memos import (
    DESK_MEMO_LIMIT,
    DeskMemoItem,
    DeskMemoLimitError,
    DeskMemoStoreError,
)

_OWNER = "tenant_id = :tenant_id AND ai_user_id = :ai_user_id"
_OWNED_MEMO = f"{_OWNER} AND id = :id"
_FIELDS = "id, content, tag, done, created_at, updated_at"


def _owner_params(principal: Principal) -> dict[str, str]:
    return {"tenant_id": principal.org_ctx.tenant_id, "ai_user_id": principal.ai_user_id}


class PostgreSQLDeskMemoStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        try:
            async with self._sessions.begin() as session:
                yield session
        except (OSError, SQLAlchemyError) as exc:
            raise DeskMemoStoreError(type(exc).__name__) from None

    async def list_memos(self, principal: Principal) -> list[DeskMemoItem]:
        async with self._transaction() as session:
            result = await session.execute(
                text(f"SELECT {_FIELDS} FROM desk_memos WHERE {_OWNER} "
                     "ORDER BY created_at DESC, id DESC LIMIT :limit"),
                {**_owner_params(principal), "limit": DESK_MEMO_LIMIT},
            )
            return [DeskMemoItem.model_validate(row) for row in result.mappings()]

    async def create_memo(
        self, principal: Principal, *, content: str, tag: str = "",
    ) -> DeskMemoItem:
        owner = _owner_params(principal)
        async with self._transaction() as session:
            # The insert takes a fresh snapshot after acquiring the owner's lock.
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": json.dumps(["desk_memos", owner["tenant_id"], owner["ai_user_id"]])},
            )
            result = await session.execute(
                text("INSERT INTO desk_memos (id, tenant_id, ai_user_id, content, tag) "
                     "SELECT :id, :tenant_id, :ai_user_id, :content, :tag "
                     f"WHERE (SELECT count(*) FROM desk_memos WHERE {_OWNER}) < :limit "
                     f"RETURNING {_FIELDS}"),
                {**owner, "id": uuid4(), "content": content, "tag": tag, "limit": DESK_MEMO_LIMIT},
            )
            row = result.mappings().one_or_none()
            if row is None:
                raise DeskMemoLimitError
            return DeskMemoItem.model_validate(row)

    async def update_memo(
        self,
        principal: Principal,
        memo_id: UUID,
        *,
        content: str | None = None,
        tag: str | None = None,
        done: bool | None = None,
    ) -> DeskMemoItem | None:
        changes = {
            field: value
            for field, value in {"content": content, "tag": tag, "done": done}.items()
            if value is not None
        }
        assignments = [f"{field} = :{field}" for field in changes]
        assignments.append("updated_at = clock_timestamp()")
        async with self._transaction() as session:
            result = await session.execute(
                text(f"UPDATE desk_memos SET {', '.join(assignments)} "
                     f"WHERE {_OWNED_MEMO} RETURNING {_FIELDS}"),
                {**_owner_params(principal), "id": memo_id, **changes},
            )
            row = result.mappings().one_or_none()
            return None if row is None else DeskMemoItem.model_validate(row)

    async def delete_memo(self, principal: Principal, memo_id: UUID) -> bool:
        async with self._transaction() as session:
            result = await session.execute(
                text(f"DELETE FROM desk_memos WHERE {_OWNED_MEMO} RETURNING id"),
                {**_owner_params(principal), "id": memo_id},
            )
            return result.scalar_one_or_none() is not None
