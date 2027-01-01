"""Tenant-owned versioned declarative knowledge."""

from datetime import datetime
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

KnowledgeEntryKind = Literal[
    "unit_overview", "department_profile", "domain_glossary", "system_catalog", "source_lineage"
]
KnowledgeVersionStatus = Literal["draft", "published", "archived"]
Identifier = Annotated[str, Field(pattern=r"^[\w.-]{1,96}$")]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class KnowledgeEntry(_Frozen):
    entry_id: Identifier
    kind: KnowledgeEntryKind
    title: str = Field(min_length=1, max_length=128)
    content: str = Field(max_length=2000)
    departments: tuple[Identifier, ...] = ()
    required_permissions: tuple[Identifier, ...] = ()


class KnowledgeVersionRecord(_Frozen):
    tenant_id: str
    version_id: str
    digest: str
    status: KnowledgeVersionStatus
    entries: tuple[KnowledgeEntry, ...]
    created_by: str
    created_at: datetime
    published_at: datetime | None = None
    active: bool = False


class KnowledgeSnapshot(_Frozen):
    tenant_id: str
    version_id: str
    digest: str
    visible_entries: tuple[KnowledgeEntry, ...]


class KnowledgeEntryDiff(_Frozen):
    entry_id: str
    before: KnowledgeEntry | None
    after: KnowledgeEntry | None


class KnowledgeDiff(_Frozen):
    base_version_id: str | None
    version_id: str
    changes: tuple[KnowledgeEntryDiff, ...]


class KnowledgeBaseError(ValueError):
    """Invalid fact or version transition."""


class KnowledgeBasePort(Protocol):
    async def create_draft(
        self, *, tenant_id: str, created_by: str, entries: tuple[KnowledgeEntry, ...]
    ) -> KnowledgeVersionRecord: ...

    async def list_versions(self, *, tenant_id: str) -> list[KnowledgeVersionRecord]: ...

    async def get_version(self, *, tenant_id: str, version_id: str) -> KnowledgeVersionRecord: ...

    async def preview_diff(
        self, *, tenant_id: str, version_id: str, base_version_id: str | None = None
    ) -> KnowledgeDiff: ...

    async def publish(self, *, tenant_id: str, version_id: str) -> KnowledgeVersionRecord: ...

    async def rollback(self, *, tenant_id: str, version_id: str) -> KnowledgeVersionRecord: ...

    async def get_active_snapshot(
        self,
        *,
        tenant_id: str,
        departments: frozenset[str] = frozenset(),
        permissions: frozenset[str] = frozenset(),
    ) -> KnowledgeSnapshot | None: ...
