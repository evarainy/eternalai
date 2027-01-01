"""Owner-scoped access to a conversation's visible history."""

from __future__ import annotations

import re
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.ports.response_envelope import ResponseEnvelope, ResponseEnvelopeStatus
from app.ports.sheet_workbench import Snapshot
from app.ports.user_skills import RecordCall, UserSkillOwner

MessageRole = Literal["user", "assistant"]
HistoryCursor = tuple[datetime, UUID]


# The web client's local session id (``crypto.randomUUID`` shape, versions 1-8, RFC variant);
# only such an id can resume a saved conversation. Same rule as web/src/features/browser/api.ts.
_CLIENT_SESSION_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", re.IGNORECASE
)


def continuable_client_session_id(value: str | None) -> str | None:
    """``value`` unchanged when the web client can resume under it, else None (view-only)."""
    return value if value is not None and _CLIENT_SESSION_ID.fullmatch(value) else None


class ConversationHistoryError(Exception):
    """Storage operation failed."""


class MatterSummary(BaseModel):
    """Internal context of a delivered normal branch. Never a replayable response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    capability_id: str
    source_confirmed_scope: dict[str, Any]
    observed_at: str | None = None
    first_line: str = ""
    correction: str | None = None
    knowledge_version_id: str
    binding_version: str | None = None


class PendingTurnWrites(Protocol):
    def take_pending(self, *, persist: bool) -> tuple[list[RecordCall], list[Snapshot]]: ...


@dataclass(slots=True, repr=False)
class TurnDelivery:
    """Shared with the runtime task until the API resolves the cancellation race."""

    degraded: bool = False
    hydrated_summary: MatterSummary | None = None
    grants: dict[str, str] = field(default_factory=dict)
    matter_summary: MatterSummary | None = None
    pending_writes: PendingTurnWrites | None = None
    submit_memory: Callable[[], None] | None = None


turn_delivery: ContextVar[TurnDelivery | None] = ContextVar("turn_delivery", default=None)


@dataclass(frozen=True, slots=True)
class ConversationSummary:
    session_id: str
    client_session_id: str | None
    title: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ConversationListItem:
    id: UUID
    summary: ConversationSummary


@dataclass(frozen=True, slots=True)
class HistoryCard:
    component_type: str
    title: str | None = None


@dataclass(frozen=True, slots=True)
class HistoryEnvelope:
    status: ResponseEnvelopeStatus
    message: str
    ui: HistoryCard
    data: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class ConversationMessage:
    role: MessageRole
    text: str
    envelope: HistoryEnvelope | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ConversationMessages:
    session_id: str
    title: str
    messages: list[ConversationMessage]
    report_job_ids: list[UUID] = field(default_factory=list)


class ConversationHistoryPort(Protocol):
    async def is_deleted(self, owner: UserSkillOwner, session_id: str) -> bool: ...

    async def append_turn(
        self,
        owner: UserSkillOwner,
        session_id: str,
        request_id: str | None,
        user_text: str,
        envelope: ResponseEnvelope,
        *,
        client_session_id: str | None,
        matter_summary: MatterSummary | None = None,
    ) -> None: ...

    async def latest_matter_summary(
        self, owner: UserSkillOwner, session_id: str
    ) -> MatterSummary | None: ...

    async def recent_turns(
        self, owner: UserSkillOwner, session_id: str, limit: int
    ) -> list[tuple[MessageRole, str]]: ...

    async def list(
        self, owner: UserSkillOwner, before: HistoryCursor | None, limit: int
    ) -> list[ConversationListItem]: ...

    async def messages(
        self, owner: UserSkillOwner, session_id: str
    ) -> ConversationMessages | None: ...

    async def rename(
        self, owner: UserSkillOwner, session_id: str, title: str
    ) -> ConversationSummary | None: ...

    async def delete(self, owner: UserSkillOwner, session_id: str) -> bool: ...
