"""Read contracts for the workbench OA cards."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.ports.auth import Principal

DeskOAStatus = Literal[
    "ok", "unbound", "expired", "permission_denied", "timeout", "upstream_error",
    "protocol_error", "not_configured",
]


class OAPendingDocumentItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_ref: str
    title: str
    drafter: str | None = None
    drafted_at: str | None = None
    link: str | None = None


class OAPendingDocumentsResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskOAStatus
    items: list[OAPendingDocumentItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 10
    page_count: int = 0
    synced_at: str | None = None
    message: str | None = None


class OASystemMessageItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str
    title: str
    content: str
    source_name: str
    occurred_at: str
    business_state: str
    link: str | None = None


class OASystemMessagesResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DeskOAStatus
    items: list[OASystemMessageItem] = Field(default_factory=list)
    has_more: bool = False
    synced_at: str | None = None
    message: str | None = None


class DeskOAReaderPort(Protocol):
    async def list_pending_documents(
        self, principal: Principal, *, page: int = 1,
    ) -> OAPendingDocumentsResult: ...

    async def list_system_messages_first_page(
        self, principal: Principal,
    ) -> OASystemMessagesResult: ...
