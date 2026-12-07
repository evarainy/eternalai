"""Storage contract for the authenticated caller's desk memos."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.ports.auth import Principal

DESK_MEMO_CONTENT_MAX_LEN = 500
DESK_MEMO_TAG_MAX_LEN = 20
DESK_MEMO_LIMIT = 200


class DeskMemoItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    content: str
    tag: str = ""
    done: bool = False
    created_at: datetime
    updated_at: datetime


class DeskMemoStoreError(RuntimeError):
    pass


class DeskMemoLimitError(RuntimeError):
    pass


class DeskMemoStorePort(Protocol):
    async def list_memos(self, principal: Principal) -> list[DeskMemoItem]: ...

    async def create_memo(
        self, principal: Principal, *, content: str, tag: str = "",
    ) -> DeskMemoItem: ...

    async def update_memo(
        self,
        principal: Principal,
        memo_id: UUID,
        *,
        content: str | None = None,
        tag: str | None = None,
        done: bool | None = None,
    ) -> DeskMemoItem | None: ...

    async def delete_memo(self, principal: Principal, memo_id: UUID) -> bool: ...
