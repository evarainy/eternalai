"""Authorization and inbox contracts for personal-agent IM answers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.ports.auth import Principal
from app.ports.communication import DeliveryMessage, InboundEvent
from app.ports.im_deliveries import DeliveryBinding, DeliveryRecord, DeliveryState

REFUSAL_TEXT = "不具备有效授权或资料已失效，无法代答"

LiveQuerySourceSystem = Literal["u8", "oa", "zhyw", "zhzx", "menjin", "erp", "tijian"]
QuerySourceStatus = Literal["ready", "bound", "session_required", "unbound", "not_configured"]
QuerySourceScopeKind = Literal["owner_binding", "system_scope"]
AnswerMode = Literal["material", "live_query", "hybrid"]
QueryGrantStatus = Literal["active", "expired", "revoked", "binding_changed"]


class PersonalAgentError(Exception):
    def __init__(self, code: str, status_code: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code


class PublishMaterial(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1)
    body: str = Field(min_length=1, repr=False)
    expires_at: AwareDatetime


class GrantMaterial(BaseModel):
    model_config = ConfigDict(extra="forbid")
    material_version: int = Field(gt=0)
    grantee_ai_user_id: str = Field(min_length=1)
    expires_at: AwareDatetime


class AgentView(BaseModel):
    agent_id: UUID
    display_name: str
    bot_user_id: str
    status: Literal["active", "disabled"]


class MaterialView(BaseModel):
    version: int
    title: str
    body: str = Field(repr=False)
    content_sha256: str
    published_at: datetime
    expires_at: datetime
    withdrawn_at: datetime | None


class GranteeView(BaseModel):
    ai_user_id: str
    display_name: str
    im_user_id: str | None = None
    department_ids: list[str] = Field(default_factory=list)
    department_names: list[str] = Field(default_factory=list)
    department_name: str | None = None
    job_title: str | None = None


class GrantView(BaseModel):
    grant_id: UUID
    material_version: int
    grantee_ai_user_id: str
    grantee_display_name: str
    expires_at: datetime
    revoked_at: datetime | None
    grantee_department_name: str | None = None
    grantee_im_user_id: str | None = None


class QueryCapabilityOption(BaseModel):
    capability_id: str
    name: str
    description: str


class QuerySourceView(BaseModel):
    source_system: LiveQuerySourceSystem
    name: str
    description: str
    binding_required: bool
    scope_kind: QuerySourceScopeKind
    owner_status: QuerySourceStatus
    capabilities: list[QueryCapabilityOption]
    scope_constraint_schema: dict[str, Any]


class GrantLiveQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    grantee_ai_user_id: str = Field(min_length=1)
    source_system: LiveQuerySourceSystem
    allowed_capabilities: list[str] = Field(min_length=1)
    scope_constraints: dict[str, str] = Field(default_factory=dict)
    expires_at: AwareDatetime


class QueryGrantView(BaseModel):
    grant_id: UUID
    grantee_ai_user_id: str
    grantee_display_name: str
    grantee_department_name: str | None = None
    grantee_im_user_id: str | None = None
    source_system: LiveQuerySourceSystem
    allowed_capabilities: list[str]
    scope_constraints: dict[str, str]
    status: QueryGrantStatus
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class OwnerSourceBindingSnapshot:
    owner_source_binding_version: str
    oa_login_id_proof: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class AuthorizedQueryGrant:
    grant_id: UUID
    agent_id: UUID
    source_system: LiveQuerySourceSystem
    allowed_capabilities: tuple[str, ...]
    scope_constraints: dict[str, str]
    owner_source_binding_version: str = field(repr=False)
    owner_binding_proof_encrypted: bytes | None = field(repr=False)


class QuerySourceCatalogPort(Protocol):
    async def list_sources(self, principal: Principal) -> list[QuerySourceView]: ...


class OwnerSourceBindingPort(Protocol):
    async def resolve_owner_binding_for_grant(
        self, principal: Principal, source_system: LiveQuerySourceSystem,
    ) -> OwnerSourceBindingSnapshot: ...


class ReplyView(BaseModel):
    delivery_id: UUID
    reply_slot: Literal["private", "group_status"]
    state: DeliveryState
    result_code: str | None
    remote_message_id: str | None


class DelegationView(BaseModel):
    target_agent_id: UUID
    target_agent_display_name: str


class RequestView(BaseModel):
    inbox_id: UUID
    agent_display_name: str
    state: Literal["queued", "running", "completed", "refused", "failed"]
    result_code: str | None
    received_at: datetime
    updated_at: datetime
    deliveries: list[ReplyView]
    delegation: DelegationView | None = None
    answer_mode: AnswerMode | None = None


class AgentRecordView(BaseModel):
    inbox_id: UUID
    requester_ai_user_id: str | None = None
    requester_display_name: str
    requester_department_name: str | None = None
    requester_im_user_id: str | None = None
    requester_binding_changed: bool = False
    is_owner_self: bool
    conversation_kind: Literal["private", "group"]
    trigger_kind: Literal["direct_message", "mention"]
    delegated_from_agent_display_name: str | None = None
    state: Literal["queued", "running", "completed", "refused", "failed"]
    answer_mode: AnswerMode | None = None
    result_code: str | None = None
    received_at: datetime
    updated_at: datetime
    question_text: str | None = Field(default=None, repr=False)
    reply_text: str | None = Field(default=None, repr=False)
    delivery_state: DeliveryState | None = None


@dataclass(frozen=True, slots=True)
class AgentRecordRow:
    inbox_id: UUID
    inbound_event: InboundEvent
    requester_ai_user_id: str | None
    requester_display_name: str
    requester_department_name: str | None
    requester_im_user_id: str | None
    requester_binding_changed: bool
    is_owner_self: bool
    delegated_from_agent_display_name: str | None
    state: Literal["queued", "running", "completed", "refused", "failed"]
    answer_mode: AnswerMode | None
    result_code: str | None
    received_at: datetime
    updated_at: datetime
    delivery_state: DeliveryState | None
    delivery_id: UUID | None
    raw_card_content: str | None = field(repr=False)


@dataclass(frozen=True)
class PersonalAgent:
    agent_id: UUID
    tenant_id: str
    owner_binding_id: UUID
    owner_binding_version: bytes = field(repr=False)
    provider: str
    im_instance_id: str
    realm_id: str
    bot_user_id: str
    display_name: str
    status: str


@dataclass(frozen=True)
class DelegationContext:
    target_agent: PersonalAgent
    target_owner: DeliveryBinding


@dataclass(frozen=True)
class InboxContext:
    inbox_id: UUID
    agent: PersonalAgent
    actor: DeliveryBinding
    owner: DeliveryBinding
    actor_binding_version: bytes = field(repr=False)
    event: InboundEvent
    grant_id: UUID | None
    state: str
    delegation: DelegationContext | None = None
    query_grant_ids: tuple[UUID, ...] = ()
    used_material_grant_id: UUID | None = None
    used_query_grant_ids: tuple[UUID, ...] = ()
    answer_mode: AnswerMode | None = None

    @property
    def execution_agent(self) -> PersonalAgent:
        return self.agent if self.delegation is None else self.delegation.target_agent

    @property
    def execution_owner(self) -> DeliveryBinding:
        return self.owner if self.delegation is None else self.delegation.target_owner


@dataclass(frozen=True, slots=True)
class OwnerNotificationContext:
    inbox: InboxContext
    actor_display_name: str
    actor_department_name: str | None
    delegated_from_agent_display_name: str | None
    delivery_state: DeliveryState
    delivery_result_code: str | None
    card_content: str = field(repr=False)


@dataclass(frozen=True)
class AuthorizedMaterial:
    grant_id: UUID
    material: MaterialView = field(repr=False)


@dataclass(frozen=True, slots=True)
class ChatMaterialGrant:
    agent_id: UUID
    agent_display_name: str
    grant_id: UUID = field(repr=False)
    title: str
    version: int
    expires_at: datetime
    digest: bytes = field(repr=False)
    body: str | None = field(repr=False)


@dataclass(frozen=True)
class ReceiveResult:
    inbox_id: UUID | None
    result_code: str


class AgentReplyPort(Protocol):
    async def claim_reply(
        self, delivery_id: UUID,
    ) -> tuple[DeliveryRecord, DeliveryMessage] | None: ...

    async def notify_owner(self, record: DeliveryRecord) -> None: ...


class PersonalAgentStorePort(Protocol):
    async def agents(self, principal: Principal) -> list[AgentView]: ...
    async def agent(self, agent_id: UUID) -> PersonalAgent: ...
    async def materials(self, principal: Principal, agent_id: UUID) -> list[MaterialView]: ...
    async def publish(
        self, principal: Principal, agent_id: UUID, request: PublishMaterial,
    ) -> MaterialView: ...
    async def grants(self, principal: Principal, agent_id: UUID) -> list[GrantView]: ...
    async def owned_agent(self, principal: Principal, agent_id: UUID) -> PersonalAgent: ...
    async def recipients(
        self, principal: Principal, agent_id: UUID, *,
        query: str | None = None, department_id: str | None = None,
    ) -> list[GranteeView]: ...
    async def list_query_grants(
        self, principal: Principal, agent_id: UUID,
    ) -> list[QueryGrantView]: ...
    async def grant_live_query(
        self, principal: Principal, agent_id: UUID, request: GrantLiveQuery,
        owner_binding: OwnerSourceBindingSnapshot,
    ) -> QueryGrantView: ...
    async def revoke_query_grant(
        self, principal: Principal, agent_id: UUID, grant_id: UUID,
    ) -> QueryGrantView: ...
    async def grant(
        self, principal: Principal, agent_id: UUID, request: GrantMaterial,
    ) -> GrantView: ...
    async def revoke(
        self, principal: Principal, agent_id: UUID, grant_id: UUID,
    ) -> GrantView: ...
    async def withdraw(
        self, principal: Principal, agent_id: UUID, version: int,
    ) -> MaterialView: ...
    async def requests(self, principal: Principal) -> list[RequestView]: ...
    async def records(
        self, principal: Principal, agent_id: UUID, *,
        requester_ai_user_id: str | None = None, exclude_owner_self: bool = False,
        before_received_at: datetime | None = None, before_inbox_id: UUID | None = None,
        limit: int = 50,
    ) -> tuple[str, list[AgentRecordRow], bool]: ...
    async def owner_notification(
        self, inbox_id: UUID, delivery_id: UUID,
    ) -> OwnerNotificationContext | None: ...
    async def existing(
        self, agent: PersonalAgent, event: InboundEvent,
    ) -> ReceiveResult | None: ...
    async def inbound_actor(
        self, agent: PersonalAgent, event: InboundEvent,
    ) -> DeliveryBinding | None: ...
    async def delegation_agents(
        self, actor: DeliveryBinding, bot_ids: frozenset[str],
    ) -> tuple[PersonalAgent, PersonalAgent] | None: ...
    async def accept(
        self, agent_id: UUID, event: InboundEvent, *, delegate_agent_id: UUID | None = None,
    ) -> ReceiveResult: ...
    async def claim_inbox(self, inbox_id: UUID) -> InboxContext | None: ...
    async def material(self, context: InboxContext) -> AuthorizedMaterial | None: ...
    async def authorized_query_grants(
        self, context: InboxContext,
    ) -> tuple[AuthorizedQueryGrant, ...]: ...
    async def is_query_grant_active(self, context: InboxContext, grant_id: UUID) -> bool: ...
    async def enqueue_status(
        self, context: InboxContext, delivery_id: UUID, message: DeliveryMessage,
    ) -> None: ...
    async def complete(
        self, context: InboxContext, delivery_id: UUID, answer: DeliveryMessage | None,
        refusal: DeliveryMessage, result_code: str, *,
        used_material_grant_id: UUID | None = None,
        used_query_grant_ids: tuple[UUID, ...] = (),
        answer_mode: AnswerMode | None = None,
    ) -> None: ...
    async def fail(self, inbox_id: UUID, code: str) -> None: ...
    async def reply_context(self, delivery_id: UUID) -> InboxContext | None: ...
    async def claim_reply(
        self, context: InboxContext, delivery_id: UUID, *, source_valid: bool,
        refusal: DeliveryMessage,
    ) -> tuple[DeliveryRecord, DeliveryMessage] | None: ...
    async def maintain_inbox(self) -> None: ...
