"""One authorized material snapshot, analyzed as the verified IM requester."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from app.ports.auth import Principal
from app.ports.capability_registry import CapabilitySpec
from app.ports.personal_agents import (
    AuthorizedMaterial,
    AuthorizedQueryGrant,
    InboxContext,
    LiveQuerySourceSystem,
)
from app.ports.request_context import RequestOrgContext


@dataclass(frozen=True, slots=True)
class PublishedMaterialRequest:
    inbox_id: UUID
    principal: Principal
    target_agent_id: UUID
    grant_id: UUID
    material_version: int
    content_sha256: bytes
    question: str = field(repr=False)
    material: str = field(repr=False)
    org_context: RequestOrgContext


@dataclass(frozen=True, slots=True)
class PublishedMaterialAnswer:
    text: str = field(repr=False)
    result_code: str
    material_version: int
    content_sha256: bytes


@dataclass(frozen=True, slots=True)
class LiveQueryGrantSpec:
    grant: AuthorizedQueryGrant
    capability: CapabilitySpec


@dataclass(frozen=True, slots=True)
class LiveQueryRequest:
    context: InboxContext
    question: str = field(repr=False)
    authorized_query_grants: tuple[AuthorizedQueryGrant, ...]
    authorized_material: AuthorizedMaterial | None = None


@dataclass(frozen=True, slots=True)
class LiveQueryAnswer:
    text: str = field(repr=False)
    result_code: str
    used_material: bool
    used_query_grant_ids: tuple[UUID, ...]
    used_source_systems: tuple[LiveQuerySourceSystem, ...]
    succeeded_calls: int
    failed_calls: int
    partial_note: str | None = None
    stale_source_systems: tuple[LiveQuerySourceSystem, ...] = ()
    live_source_systems: tuple[LiveQuerySourceSystem, ...] | None = None


class PersonalAgentRuntimeError(RuntimeError):
    """A symbolic failure, with no provider response or material text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class PersonalAgentRuntimePort(Protocol):
    async def answer_published_material(
        self, request: PublishedMaterialRequest,
    ) -> PublishedMaterialAnswer: ...

    async def answer_live_query(self, request: LiveQueryRequest) -> LiveQueryAnswer: ...
