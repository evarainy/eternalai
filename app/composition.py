"""Application composition root for the Runtime implementation."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import ssl
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any
from uuid import UUID

from cryptography.exceptions import InvalidTag
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.admin.actions import (
    ADMIN_AUDIT_READ_POLICY_CAPABILITY_IDS,
    ADMIN_LITE_POLICY_CAPABILITY_IDS,
)
from app.admin.leader_roster import AdminLeaderRosterService
from app.admin.registry import (
    AdminBindingMutationService,
    AdminRegistryService,
    AdminRegistryServiceWithBindingMutations,
)
from app.ai_schedules.service import AIScheduleService
from app.api.v1.credential_bindings import CredentialBindingService
from app.api.v1.health import HealthCheck
from app.api.v1.mcp import McpApiService
from app.api.v1.work_objects import (
    OA_PENDING_WORKFLOWS_CAPABILITY_ID,
    WorkObjectService,
)
from app.background_jobs import (
    BackgroundJobService,
    build_job_kinds,
    oa_pending_report_kind,
)
from app.chat_sources import (
    COMPOSITE_READ_SOURCES,
    LOCAL_READ_OUTPUT_SCHEMAS,
    LOCAL_READS,
    SourceCoverage,
    SourceReadView,
    chat_read_request,
    worker_exportable_local_capabilities,
)
from app.config import (
    MCP_TLS_CA_OAUTH_ENDPOINTS,
    ProductionSettings,
    load_mcp_tls_context,
)
from app.credential_markers import has_credential_marker
from app.credential_polling import (
    CREDENTIAL_POLLING_TASK_TYPE,
    CredentialPollingPolicy,
    CredentialPollingScheduler,
    CredentialPollingService,
    CredentialRecoveryPolicy,
    CredentialSessionRecovery,
    OASessionKeeper,
    prepare_active_oa_read,
)
from app.dataset_export import DatasetExportAdmission, chat_dataset_export_kind
from app.db.session import make_async_session_factory
from app.dependency_checks import build_readonly_checks
from app.emobile import EMobileService
from app.evaluator import TerminalEvaluator
from app.evaluator.overview import OverviewPostconditionEvaluator
from app.evidence.disclosure_gate import DisclosureState
from app.execution_fabric.mock_adapters.oa.mock_oa_adapter import MockOAAdapter
from app.file_artifacts import FileArtifactService
from app.im_client import IMClientService
from app.im_context import IMContextService, NativeIMContext
from app.im_deliveries import IMDeliveryService
from app.infra.adapters.business_mcp.adapter import BusinessMcpAdapter
from app.infra.adapters.business_mcp.catalog import catalog as mcp_catalog
from app.infra.adapters.business_mcp.catalog import workflow_definitions as mcp_definitions
from app.infra.adapters.business_mcp.fixed_query_contracts import fixed_query_output_contracts
from app.infra.adapters.business_mcp.fixed_read_profile import (
    QUERY_TOOLS as FIXED_QUERY_TOOLS,
)
from app.infra.adapters.business_mcp.fixed_read_profile import (
    SERVICE_CONFIG_ID as FIXED_READ_SERVICE_CONFIG_ID,
)
from app.infra.adapters.business_mcp.fixed_read_profile import (
    TOOL as FIXED_READ_TOOL,
)
from app.infra.adapters.business_mcp.fixed_read_profile import (
    FixedReadCapabilityRegistry,
    load_fixed_read_profile,
    prepare_fixed_read_definition,
)
from app.infra.adapters.chat_communication import CommunicationChatReads
from app.infra.adapters.chat_mcp import McpChatReads
from app.infra.adapters.chat_platform import PlatformChatReads
from app.infra.adapters.chat_reads import DeskChatReadAdapter, SourceReadUnavailable
from app.infra.adapters.erp.reader import DeskErpReader
from app.infra.adapters.menjin.desk_menjin import DeskMenjinReader
from app.infra.adapters.oa.adapter import OAReadAdapter
from app.infra.adapters.oa.desk_oa import DeskOAReader
from app.infra.adapters.oa.factory import (
    build_live_oa_read_provider,
    build_oa_read_provider_adapter,
)
from app.infra.adapters.oa.profile import (
    LiveOAProfileTransport,
    OAUserProfileAdapter,
)
from app.infra.adapters.oa.provider import OASessionHeartbeat
from app.infra.adapters.personal_agent_live_query import OwnerSourceBindingInspector
from app.infra.adapters.tijian.desk_tijian import DeskTijianReader
from app.infra.adapters.u8.desk_u8 import DeskU8Reader
from app.infra.adapters.zhyw.desk_zhyw import DeskZhywReader
from app.infra.adapters.zhzx.desk_zhzx import DeskZhzxReader
from app.infra.auth.background import OAPasswordCredentialAcquirer
from app.infra.auth.crypto import HMACSessionToken, PrincipalSessionBinder, identity_surrogate
from app.infra.auth.oa import (
    OACredentialVerifier,
    PrincipalRoleReader,
    make_urllib_session_factory,
)
from app.infra.auth.postgresql import (
    PostgreSQLCredentialStore,
    PostgreSQLPrincipalRoleReader,
)
from app.infra.auth.secret_provider import CredentialStoreSecretProvider
from app.infra.auth.session_revocations import PostgreSQLSessionRevocationStore
from app.infra.auth.u8 import U8Login
from app.infra.chat_continuation import ChatContinuationStore
from app.infra.chat_progress import ChatProgressStore
from app.infra.communication.composition import build_im_delivery, build_personal_agents
from app.infra.communication.emobile import EMobileConnector
from app.infra.communication.zulip import ZulipCommunicationAdapter
from app.infra.disclosure_state import InMemoryDisclosureState, RedisDisclosureState
from app.infra.fixed_txt import build_document_qa_service
from app.infra.gateway.capability_gateway import CapabilityGateway
from app.infra.human_gate import PostgreSQLHumanGate
from app.infra.identity.mcp_identity import McpIdentityMapping
from app.infra.identity.postgresql import PostgreSQLOAIdentityMapping
from app.infra.job_queue.in_memory import InMemoryJobQueue
from app.infra.jobs.ai_schedules import AIScheduleSkillOptions
from app.infra.jobs.ledger import PostgreSQLBackgroundJobLedger
from app.infra.jobs.sheet_fill_table import HostExecutor
from app.infra.jobs.user_skill_report import user_skill_report_kind
from app.infra.llm.egress_guard import LLMEgressPolicy
from app.infra.llm.json_structured_output import JSONStructuredOutputProvider
from app.infra.llm.openai_compatible import OpenAICompatibleLLMProvider
from app.infra.mcp.driver import McpDriver
from app.infra.mcp.transport import BoundedOAuthHttp
from app.infra.observability.noop_trace_writer import NoopTraceWriter
from app.infra.observability.postgresql_trace import (
    PostgreSQLTraceReader,
)
from app.infra.observability.postgresql_trace import (
    PostgreSQLTraceWriter as BaseTraceWriter,
)
from app.infra.observability.trace_l2 import PostgreSQLTraceL2Store
from app.infra.observability.trace_review import PostgreSQLTraceReviewStore
from app.infra.orchestration.agent_adapter import AgentOrchestrationAdapter
from app.infra.organization_directory.oa_source import make_oa_directory_transport_factory
from app.infra.organization_directory.postgresql import PostgreSQLOrganizationDirectory
from app.infra.organization_directory.reader import read_directory_snapshot
from app.infra.organization_directory.source_binding import BoundOrganizationDirectorySourceFactory
from app.infra.organization_directory.sync_state import PostgreSQLOrganizationDirectorySync
from app.infra.organization_directory.validation import InvalidDirectorySnapshot
from app.infra.persistence.ai_schedules import PostgreSQLAIScheduleStore
from app.infra.persistence.capability_registry.repository import (
    PostgreSQLCapabilityRegistry,
)
from app.infra.persistence.chat_history import PostgreSQLConversationHistory
from app.infra.persistence.desk_memos import PostgreSQLDeskMemoStore
from app.infra.persistence.file_artifacts import build_file_artifact_service
from app.infra.persistence.im_context import PostgreSQLIMAccountBindingStore
from app.infra.persistence.knowledge_base import (
    InMemoryKnowledgeBaseStore,
    PostgreSQLKnowledgeBaseStore,
)
from app.infra.persistence.mcp.repository import PostgreSQLMcpStore
from app.infra.persistence.mcp.workflow_repository import PostgreSQLWorkflowStore
from app.infra.persistence.personal_agents import (
    PersonalAgentQueryProofCipher,
    PostgreSQLPersonalAgentStore,
)
from app.infra.persistence.task_store.postgresql import (
    PostgreSQLSessionStore,
    PostgreSQLTaskStore,
)
from app.infra.persistence.user_memories import PostgreSQLUserMemoryStore
from app.infra.persistence.user_preferences import PostgreSQLUserPreferencesStore
from app.infra.persistence.user_skills import (
    PostgreSQLSharedUserSkillStore,
    PostgreSQLUserSkillSessionStore,
    PostgreSQLUserSkillStore,
)
from app.infra.persistence.work_object.attachments import PostgreSQLWorkObjectAttachmentStore
from app.infra.persistence.work_object.leader_roster import PostgreSQLLeaderRoster
from app.infra.persistence.work_object.postgresql import PostgreSQLWorkObjectStore
from app.infra.persistence.work_object.recurrence import PostgreSQLWorkObjectSeriesStore
from app.infra.policy.minimal_policy_guard import MinimalPolicyGuard
from app.infra.sdui.response_envelope_builder import ResponseEnvelopeBuilder
from app.infra.sheet_workbench.redis_store import RedisSheetWorkbenchStore
from app.infra.system_entry.oa_login import OAEntryVerifier
from app.infra.system_entry.tickets import RedisOAEntryTickets, make_entry_redis
from app.infra.system_entry.u8_session import U8CardSessionStore
from app.infra.system_entry.zhyw import ZhywEntry
from app.infra.user_skills.closing import UserSkillTaskCloser
from app.infra.workflow.catalog import OVERVIEW_ID, production_workflow_capabilities
from app.infra.workflow.engine_adapter import WorkflowEngineAdapter
from app.infra.workflow.production import (
    validate_production_workflows,
    validate_selected_workflow,
    validate_workflow_configuration,
)
from app.knowledge import BasicKnowledge
from app.knowledge.basic_knowledge import (
    ENTERPRISE_TERM_ITEMS,
    LIVE_SYSTEM_ITEMS,
    MOCK_SYSTEM_ITEMS,
    POLICY_TEMPLATE_ITEMS,
    REPLAY_SYSTEM_ITEMS,
)
from app.mcp.connections import McpExecutionContextFactory
from app.mcp.contracts import OutputContract
from app.mcp.models import ServiceConfig
from app.mcp.oauth import OAuthConnections, PendingIdentityPolicy
from app.mcp.operations import GovernedOperations
from app.memory import SessionMemory
from app.org_audience import OrgAudienceService
from app.organization_directory_sync import (
    OrganizationDirectoryScheduler,
    OrganizationDirectorySyncService,
)
from app.personal_agents import PersonalAgentService
from app.ports.adapter import AdapterPort
from app.ports.auth import (
    AuthenticationPort,
    CredentialStoreError,
    CredentialStorePort,
    OASessionCredential,
    Principal,
    SessionRevocationStorePort,
    SessionTokenPort,
    authenticated_session,
)
from app.ports.browser_chat import BrowserOrdinarySubmissionPort
from app.ports.browser_gateway import BrowserGatewayRegistration, BrowserIntentHandoffPort
from app.ports.capability_gateway import CapabilityGatewayPort
from app.ports.capability_registry import CapabilityRegistryPort, CapabilitySpec
from app.ports.conversation_history import ConversationHistoryPort
from app.ports.credential_binding import CredentialBindingVerifierPort, OASessionRenewalPort
from app.ports.desk import DeskOAReaderPort, DeskU8ReaderPort, DeskZhywReaderPort
from app.ports.desk_erp import DeskErpReaderPort
from app.ports.desk_memos import DeskMemoStorePort
from app.ports.desk_menjin import DeskMenjinReaderPort
from app.ports.desk_tijian import DeskTijianReaderPort
from app.ports.desk_zhzx import DeskZhzxReaderPort
from app.ports.file_artifacts import FileArtifactOwner
from app.ports.human_gate import HumanGatePort
from app.ports.identity_mapping import IdentityMappingPort
from app.ports.job_queue import JobQueuePort
from app.ports.knowledge_base import KnowledgeBasePort, KnowledgeSnapshot
from app.ports.llm_provider import LLMProviderPort
from app.ports.mcp import McpSubmitPreconditionPort, McpTaskRulesPort
from app.ports.mcp_store import IdentityAssertionPort
from app.ports.organization_directory import (
    OrganizationDirectorySnapshot,
    OrganizationDirectorySourcePort,
)
from app.ports.organization_directory_sync import DirectorySourceError
from app.ports.personal_agents import LiveQuerySourceSystem
from app.ports.policy_guard import CapabilityCandidatePolicyPort
from app.ports.request_context import RequestOrgContext
from app.ports.response_projection_contract import ApprovedResponseProjection
from app.ports.runtime import RuntimePort
from app.ports.structured_output import StructuredOutputPort
from app.ports.system_entry import SystemEntryError
from app.ports.task_store import (
    AdminTaskBrowseStorePort,
    DFormCollectionStorePort,
    SessionStorePort,
    TaskStorePort,
)
from app.ports.trace import (
    TraceEvent,
    TraceL2StorePort,
    TracePort,
    TraceQueryPort,
    TraceReviewStorePort,
    trace_attempt,
)
from app.ports.user_memories import UserMemoryStore
from app.ports.user_preferences import UserPreferencesPort
from app.ports.user_profile import UserProfilePort
from app.ports.workflow_store import McpRecoveryPolicyPort
from app.runtime.document_qa import DocumentQAService
from app.runtime.runtime import RuntimeImpl
from app.semantics.registry import DEFAULT_REGISTRY, SemanticRegistry
from app.sheet_workbench.service import SheetWorkbench, fill_kind
from app.system_entry.service import SystemEntryService
from app.turn_datasets import RedisSheetFillDatasetStore
from app.user_skills.proposal import schema_at
from app.user_skills.runner import UserSkillRunner
from app.user_skills.service import UserSkillService
from app.work_dispatch.attachments import WorkObjectAttachmentService
from app.work_dispatch.desk_summary import query_desk_work
from app.work_dispatch.notice_parser import WorkDispatchNoticeParser
from app.work_dispatch.recurrence import WorkObjectSeriesScheduler, WorkObjectSeriesService
from app.work_dispatch.service import WorkDispatchService
from app.workflow.definitions import production_workflow_definitions
from app.workflow.engine import WorkflowEngine

if TYPE_CHECKING:
    from app.infra.orchestration.agentscope_runtime.personal_memory import PersonalMemory


@dataclass(frozen=True, slots=True)
class ProductionComponents:
    """Complete dependency set consumed by the FastAPI composition root."""

    runtime: RuntimeImpl
    admin_registry_service: AdminRegistryService
    work_object_service: WorkObjectService
    work_object_series_service: WorkObjectSeriesService
    work_object_series_scheduler: WorkObjectSeriesScheduler
    leader_roster_admin_service: AdminLeaderRosterService
    credential_binding_service: CredentialBindingService
    credential_polling_job_queue: JobQueuePort
    credential_polling_scheduler: CredentialPollingScheduler
    authentication: AuthenticationPort
    session_tokens: SessionTokenPort
    session_revocations: SessionRevocationStorePort
    session_binder: PrincipalSessionBinder
    session_cookie_ttl_seconds: int
    principal_role_reader: PrincipalRoleReader
    health_timeout_seconds: float
    health_checks: Mapping[str, HealthCheck]
    user_profile: UserProfilePort
    organization_directory_scheduler: OrganizationDirectoryScheduler
    diagnostic_checks: Mapping[str, HealthCheck]
    validate_workflows: Callable[[], Awaitable[None]]
    mcp_service: McpApiService
    # The browser installation must use these exact production authorities.
    browser_session_factory: async_sessionmaker[AsyncSession]
    browser_capability_registry: PostgreSQLCapabilityRegistry
    browser_policy: MinimalPolicyGuard
    browser_sessions: SessionStorePort
    browser_trace: TracePort
    browser_llm_provider: LLMProviderPort
    browser_structured_output: StructuredOutputPort
    browser_intent_model: str
    # Installs the browser handoff on the Runtime that serves chat for the
    # selected engine: (handoff, submission, *, registration, configured_d_form_model).
    install_browser_handoff: Callable[..., None]
    chat_history: ConversationHistoryPort
    user_memories: UserMemoryStore
    browser_credential_store: PostgreSQLCredentialStore | None = field(default=None, repr=False)
    browser_gateway: CapabilityGateway | None = None
    # M1 AgentScope runtime; built only when RUNTIME_ENGINE == "agentscope",
    # so AgentScope is otherwise never imported.
    agentscope_runtime: RuntimePort | None = None
    background_jobs: BackgroundJobService | None = None
    file_artifacts: FileArtifactService | None = None
    sheet_workbench: SheetWorkbench | None = None
    im_deliveries: IMDeliveryService | None = None
    close_im_deliveries: Callable[[], Awaitable[None]] | None = field(default=None, repr=False)
    im_context: IMContextService | None = None
    im_client: IMClientService | None = None
    emobile: EMobileService | None = None
    personal_agents: PersonalAgentService | None = None
    system_entry_service: SystemEntryService | None = None
    close_system_entry: Callable[[], Awaitable[None]] | None = field(default=None, repr=False)
    user_preferences: UserPreferencesPort | None = None
    user_skills: UserSkillService | None = None
    ai_schedules: AIScheduleService | None = None
    desk_oa: DeskOAReaderPort | None = None
    desk_zhyw: DeskZhywReaderPort | None = None
    desk_u8: DeskU8ReaderPort | None = None
    desk_memos: DeskMemoStorePort | None = None
    desk_menjin: DeskMenjinReaderPort | None = None
    desk_zhzx: DeskZhzxReaderPort | None = None
    desk_erp: DeskErpReaderPort | None = None
    desk_tijian: DeskTijianReaderPort | None = None
    chat_progress: ChatProgressStore | None = None
    chat_continuations: ChatContinuationStore | None = None
    platform_chat: PlatformChatReads | None = None


def build_user_skill_service(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    capability_registry: CapabilityRegistryPort,
    policy: CapabilityCandidatePolicyPort,
    task_store: TaskStorePort,
    trace_port: TracePort,
    human_gate: HumanGatePort | None,
    engine: WorkflowEngine,
    projector: AgentOrchestrationAdapter,
    evaluator: TerminalEvaluator,
    exportable_local_capabilities: frozenset[str],
    oa_export_enabled: bool,
) -> UserSkillService | None:
    """Saved flows and the tenant catalogue served by the online runtime."""

    if human_gate is None:
        return None
    read_leaves = {
        workflow_id: tuple(
            (step.step_id, step.capability_id, dict(step.static_arguments))
            for step in definition.steps
        )
        for workflow_id, definition in production_workflow_definitions().items()
        # The read workflows the AgentScope catalog exposes as read tools (READ_WORKFLOW_IDS).
        if workflow_id == OVERVIEW_ID
        and all(not step.input_mapping and step.when is None for step in definition.steps)
    }
    return UserSkillService(
        store=PostgreSQLUserSkillStore(session_factory),
        shared_store=PostgreSQLSharedUserSkillStore(session_factory),
        sessions=PostgreSQLUserSkillSessionStore(session_factory),
        runner=UserSkillRunner(
            registry=capability_registry,
            policy=policy,
            task_store=task_store,
            trace_port=trace_port,
            human_gate=human_gate,
            engine=engine,
            project_output=projector.project_leaf_data,
            closer=UserSkillTaskCloser(task_store, trace_port, evaluator),
        ),
        registry=capability_registry,
        read_workflow_leaves=read_leaves,
        exportable_local_capabilities=exportable_local_capabilities,
        oa_export_enabled=oa_export_enabled,
    )


def build_credential_store(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    encryption_key: bytes,
) -> PostgreSQLCredentialStore:
    """Build encrypted OA credential persistence with an explicit key."""

    return PostgreSQLCredentialStore(
        session_factory=session_factory,
        encryption_key=encryption_key,
    )


def build_principal_role_reader(
    *,
    session_factory: async_sessionmaker[AsyncSession],
) -> PostgreSQLPrincipalRoleReader:
    """Build the fail-closed local principal-role reader."""

    return PostgreSQLPrincipalRoleReader(session_factory=session_factory)


def build_authentication_port(
    *,
    oa_base_url: str,
    oa_timeout_seconds: float,
    credential_store: CredentialStorePort,
    role_reader: PrincipalRoleReader,
    identity_hmac_key: bytes,
    credential_ttl_seconds: int,
    tenant_id: str,
    include_login_id_proof: bool = False,
) -> AuthenticationPort:
    """Build the OA verifier without introducing a production HTTP dependency."""

    return OACredentialVerifier(
        session_factory=make_urllib_session_factory(
            base_url=oa_base_url,
            timeout_seconds=oa_timeout_seconds,
        ),
        credential_store=credential_store,
        role_reader=role_reader,
        identity_hmac_key=identity_hmac_key,
        credential_ttl_seconds=credential_ttl_seconds,
        tenant_id=tenant_id,
        include_login_id_proof=include_login_id_proof,
    )


def build_session_token_port(
    *,
    signing_key: bytes,
    ttl_seconds: int,
    tenant_id: str,
    absolute_ttl_seconds: int | None = None,
    renew_min_interval_seconds: int = 300,
) -> SessionTokenPort:
    """Build the EternalAI session-token signer with an explicit key."""

    return HMACSessionToken(
        signing_key=signing_key,
        ttl_seconds=ttl_seconds,
        tenant_id=tenant_id,
        absolute_ttl_seconds=absolute_ttl_seconds,
        renew_min_interval_seconds=renew_min_interval_seconds,
    )


def build_session_binder(
    *,
    binding_key: bytes,
) -> PrincipalSessionBinder:
    """Build the Principal-bound conversation-session binder."""

    return PrincipalSessionBinder(binding_key=binding_key)


def build_user_profile_port(
    *,
    settings: ProductionSettings,
    credential_store: CredentialStorePort,
) -> UserProfilePort:
    """Build the OA-backed identity reader for every adapter mode.

    Unlike the capability adapters this has no Contract Pack and no mock
    variant: it reads the caller's own name/department/photo with the caller's
    own OA Session. Wiring it in every mode keeps ``GET /api/v1/me`` answering
    ``authenticated`` from the signed ticket even where OA cannot be reached —
    an unreachable OA then shows up as ``org_status``, not as a 503 that would
    strand the whole workbench behind its start-up session check.
    """

    return OAUserProfileAdapter(
        secret_provider=CredentialStoreSecretProvider(
            credential_store=credential_store, tenant_id=settings.source_tenant_id
        ),
        transport=LiveOAProfileTransport(
            base_url=settings.oa_base_url,
            profile_path=settings.oa_user_profile_path,
            timeout_seconds=settings.oa_profile_timeout_seconds,
        ),
        base_url=settings.oa_base_url,
    )


def build_oa_session_keeper(
    *,
    settings: ProductionSettings,
    credential_store: PostgreSQLCredentialStore,
    authentication: AuthenticationPort,
    polling_policy: CredentialPollingPolicy,
) -> OASessionKeeper | None:
    """Live-OA heartbeat plus one-shot recovery through the stored password binding."""

    if settings.oa_read_adapter_mode != "live":
        return None
    recovery = CredentialSessionRecovery(
        binding_store=credential_store,
        tenant_id=settings.source_tenant_id,
        acquirer=OAPasswordCredentialAcquirer(
            session_factory=make_urllib_session_factory(
                base_url=settings.oa_base_url,
                timeout_seconds=settings.oa_timeout_seconds,
            ),
            authentication=authentication,
            binding_store=credential_store,
            tenant_id=settings.source_tenant_id,
        ),
        policy=polling_policy,
        recovery_policy=CredentialRecoveryPolicy(
            cooldown_seconds=settings.oa_recovery_cooldown_seconds,
            wait_seconds=settings.oa_recovery_wait_seconds,
            kick_window_seconds=settings.oa_recovery_kick_window_seconds,
        ),
    )
    tenant_id = settings.source_tenant_id

    async def load_session(ai_user_id: str) -> OASessionCredential | None:
        return await credential_store.load(ai_user_id, "oa", tenant_id=tenant_id)

    return OASessionKeeper(
        binding_store=credential_store,
        tenant_id=tenant_id,
        load_session=load_session,
        heartbeat=OASessionHeartbeat(
            base_url=settings.oa_base_url,
            heartbeat_path=settings.oa_heartbeat_path,
            timeout_seconds=settings.oa_timeout_seconds,
        ),
        recovery=recovery,
        credential_ttl_seconds=settings.oa_credential_ttl_seconds,
        heartbeat_interval_seconds=settings.oa_heartbeat_interval_seconds,
    )


def build_oa_read_adapter(
    *,
    settings: ProductionSettings,
    credential_store: CredentialStorePort,
    session_renewal: OASessionRenewalPort | None = None,
) -> AdapterPort:
    """Build the configured OA read adapter without runtime fallback."""

    _require_safe_mock_oa_configuration(settings)
    if settings.oa_read_adapter_mode == "mock":
        return MockOAAdapter()
    return build_oa_read_provider_adapter(
        settings.oa_read_settings(),
        credential_store=credential_store,
        session_renewal=session_renewal,
    )


def _require_safe_mock_oa_configuration(
    settings: ProductionSettings,
) -> None:
    environment_name = settings.environment_name.strip().casefold() or "production"
    if (
        settings.oa_read_adapter_mode == "mock"
        and environment_name != "testing"
        and not settings.phase0_mock_mode
    ):
        raise RuntimeError(
            "OA_READ_ADAPTER_MODE=mock requires ENV=testing or PHASE0_MOCK_MODE=true"
        )


def build_admin_registry_service(
    *,
    capability_registry: CapabilityRegistryPort,
    task_store: TaskStorePort,
    identity_mapping: IdentityMappingPort,
    trace_port: TracePort,
    trace_query: TraceQueryPort,
    knowledge_base: KnowledgeBasePort | None = None,
    trace_review: TraceReviewStorePort | None = None,
    trace_l2: TraceL2StorePort | None = None,
    task_browse_store: AdminTaskBrowseStorePort | None = None,
    account_user_id_resolver: Callable[[str], str] | None = None,
) -> AdminRegistryService:
    """Wire Admin Lite with the closed management-action allowlist."""
    policy_guard = MinimalPolicyGuard(
        admin_capability_ids=ADMIN_LITE_POLICY_CAPABILITY_IDS,
        audit_read_capability_ids=ADMIN_AUDIT_READ_POLICY_CAPABILITY_IDS,
    )
    binding_mutations = AdminBindingMutationService(
        identity_mapping=identity_mapping,
        policy_guard=policy_guard,
        trace_port=trace_port,
    )
    return AdminRegistryServiceWithBindingMutations(
        capability_registry=capability_registry,
        task_store=task_store,
        identity_mapping=identity_mapping,
        policy_guard=policy_guard,
        trace_port=trace_port,
        trace_query=trace_query,
        trace_review=trace_review,
        trace_l2=trace_l2,
        knowledge_base=knowledge_base
        if knowledge_base is not None
        else InMemoryKnowledgeBaseStore(),
        binding_mutations=binding_mutations,
        task_browse_store=task_browse_store,
        account_user_id_resolver=account_user_id_resolver,
    )


def build_trace_port(
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> TracePort:
    """Select Noop only for explicit test/mock environments."""
    if (
        os.environ.get("ENV", "").lower() == "testing"
        or os.environ.get("PHASE0_MOCK_MODE", "").lower() == "true"
    ):
        return NoopTraceWriter()
    return PostgreSQLTraceWriter(session_factory or make_async_session_factory())


def build_trace_query(
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> TraceQueryPort:
    """Build the bounded PostgreSQL trace query adapter."""
    return PostgreSQLTraceReader(session_factory or make_async_session_factory())


def build_runtime(
    *,
    task_store: TaskStorePort,
    session_store: SessionStorePort,
    capability_registry: CapabilityRegistryPort,
    gateway: CapabilityGatewayPort,
    trace_port: TracePort,
    llm_provider: LLMProviderPort,
    structured_output: StructuredOutputPort,
    intent_model: str,
    workflow_engine: WorkflowEngine | None = None,
    validate_workflow: Callable[[CapabilitySpec], Awaitable[None]] | None = None,
    session_memory: SessionMemory | None = None,
    semantic_knowledge: BasicKnowledge | None = None,
    evaluator: TerminalEvaluator | None = None,
    overview_evaluator: OverviewPostconditionEvaluator | None = None,
    human_gate_port: HumanGatePort | None = None,
    candidate_policy: CapabilityCandidatePolicyPort | None = None,
    capability_formatters: Mapping[str, Callable[[dict[str, Any]], str]] | None = None,
    mcp_result_profiles: Mapping[str, ServiceConfig] | None = None,
    d_form_collection_store: DFormCollectionStorePort | None = None,
    document_qa: DocumentQAService | None = None,
    approved_projections: Mapping[
        str, tuple[str, str | None, str, ApprovedResponseProjection]
    ] | None = None,
) -> RuntimeImpl:
    """Wire the frozen Runtime dependencies without adding adapter behavior."""
    resolved_human_gate = human_gate_port
    if workflow_engine is not None and resolved_human_gate is not None:
        workflow_engine.configure_human_gate_port(resolved_human_gate)
    resolved_workflow_port = (
        WorkflowEngineAdapter(workflow_engine) if workflow_engine is not None else None
    )
    response_builder = ResponseEnvelopeBuilder()
    orchestration = AgentOrchestrationAdapter(
        capability_registry=capability_registry,
        gateway=gateway,
        workflow_engine=resolved_workflow_port,
        response_builder=response_builder,
        validate_workflow=validate_workflow,
        capability_formatters=capability_formatters,
        mcp_result_profiles=mcp_result_profiles,
        approved_projections=approved_projections,
    )
    return RuntimeImpl(
        task_store=task_store,
        session_store=session_store,
        capability_registry=capability_registry,
        orchestration=orchestration,
        trace_port=trace_port,
        llm_provider=llm_provider,
        structured_output=structured_output,
        intent_model=intent_model,
        response_builder=response_builder,
        candidate_policy=(MinimalPolicyGuard() if candidate_policy is None else candidate_policy),
        workflow_engine=resolved_workflow_port,
        session_memory=session_memory or SessionMemory(),
        semantic_knowledge=semantic_knowledge or BasicKnowledge(),
        evaluator=evaluator or TerminalEvaluator(),
        overview_evaluator=overview_evaluator,
        human_gate_port=resolved_human_gate,
        d_form_collection_store=d_form_collection_store,
        document_qa=document_qa,
    )


def build_agentscope_runtime_stack(
    *,
    task_store: TaskStorePort,
    session_store: SessionStorePort,
    capability_registry: CapabilityRegistryPort,
    gateway: CapabilityGatewayPort,
    trace_port: TracePort,
    llm_provider: LLMProviderPort,
    structured_output: StructuredOutputPort,
    intent_model: str,
    model_factory: Callable[[], Any],
    workflow_engine: WorkflowEngine | None = None,
    validate_workflow: Callable[[CapabilitySpec], Awaitable[None]] | None = None,
    session_memory: SessionMemory | None = None,
    semantic_knowledge: BasicKnowledge | None = None,
    evaluator: TerminalEvaluator | None = None,
    overview_evaluator: OverviewPostconditionEvaluator | None = None,
    human_gate_port: HumanGatePort | None = None,
    candidate_policy: CapabilityCandidatePolicyPort | None = None,
    capability_formatters: Mapping[str, Callable[[dict[str, Any]], str]] | None = None,
    mcp_result_profiles: Mapping[str, ServiceConfig] | None = None,
    d_form_collection_store: DFormCollectionStorePort | None = None,
    document_qa: DocumentQAService | None = None,
    approved_projections: Mapping[
        str, tuple[str, str | None, str, ApprovedResponseProjection]
    ] | None = None,
    session_idle_ttl_seconds: int = 1800,
) -> RuntimePort:
    """The AgentScope runtime over the same wiring as ``build_runtime``.

    The legacy Runtime built here is the confirmation coordinator; the
    AgentScope path shares its workflow engine, HumanGate, registry and
    gateway. ``model_factory`` is the model seam (production, Golden, eval).
    """
    resolved_policy = MinimalPolicyGuard() if candidate_policy is None else candidate_policy
    resolved_knowledge = semantic_knowledge or BasicKnowledge()
    resolved_evaluator = evaluator or TerminalEvaluator()
    resolved_overview = overview_evaluator or OverviewPostconditionEvaluator()
    coordinator = build_runtime(
        task_store=task_store,
        session_store=session_store,
        capability_registry=capability_registry,
        gateway=gateway,
        trace_port=trace_port,
        llm_provider=llm_provider,
        structured_output=structured_output,
        intent_model=intent_model,
        workflow_engine=workflow_engine,
        validate_workflow=validate_workflow,
        session_memory=session_memory,
        semantic_knowledge=resolved_knowledge,
        evaluator=resolved_evaluator,
        overview_evaluator=resolved_overview,
        human_gate_port=human_gate_port,
        candidate_policy=resolved_policy,
        capability_formatters=capability_formatters,
        mcp_result_profiles=mcp_result_profiles,
        d_form_collection_store=d_form_collection_store,
        document_qa=document_qa,
        approved_projections=approved_projections,
    )
    runtime, _ = _build_agentscope_runtime(
        coordinator,
        task_store=task_store,
        session_store=session_store,
        capability_registry=capability_registry,
        gateway=gateway,
        trace_port=trace_port,
        workflow_engine=workflow_engine,
        validate_workflow=validate_workflow,
        knowledge=resolved_knowledge,
        evaluator=resolved_evaluator,
        overview_evaluator=resolved_overview,
        human_gate_port=human_gate_port,
        candidate_policy=resolved_policy,
        capability_formatters=capability_formatters,
        mcp_result_profiles=mcp_result_profiles,
        approved_projections=approved_projections,
        d_form_collection_store=d_form_collection_store,
        document_qa=document_qa,
        model_factory=model_factory,
        model_name=intent_model,
        semantic_qa=os.environ.get("ETERNALAI_SEMANTIC_QA", "on"),
        session_idle_ttl_seconds=session_idle_ttl_seconds,
    )
    return runtime


class PostgreSQLTraceWriter(BaseTraceWriter):
    """Preserve the production writer injection point and branch trace stream."""

    async def record_event(self, event: TraceEvent) -> None:
        await super().record_event(event)
        if trace_attempt.get() is None:
            return
        from app.infra.orchestration.main_assistant.middleware_v2 import gateway_receipt

        receipt = gateway_receipt.get()
        if receipt is None or event.trace_id == receipt.run_id:
            return
        await receipt.observe(event)


class _ChatKnowledge(PostgreSQLKnowledgeBaseStore):
    """Reuse the exact turn snapshot for the gateway's basic_terms read."""

    async def get_active_snapshot(
        self, *, tenant_id: str, departments: frozenset[str] = frozenset(),
        permissions: frozenset[str] = frozenset(),
    ) -> KnowledgeSnapshot | None:
        request = chat_read_request.get()
        if request and request.policy:
            from app.infra.orchestration.main_assistant.policy import bound_knowledge

            binding = bound_knowledge.get()
            if binding is not None:
                principal = request.login.principal
                department = principal.org_ctx.department_id
                if (
                    binding[0] is not request or principal.org_ctx.tenant_id != tenant_id
                    or departments != (frozenset([department]) if department else frozenset())
                    or permissions != frozenset(principal.roles)
                ):
                    raise PermissionError("knowledge_scope_mismatch")
                return binding[1]
        return await super().get_active_snapshot(
            tenant_id=tenant_id, departments=departments, permissions=permissions,
        )


class _ChatWorkbenchStore(RedisSheetWorkbenchStore):
    async def has_active_workbook(self, owner: FileArtifactOwner, session: str) -> bool:
        # current() refreshes the TTL. A routing probe must leave it untouched.
        return bool(await self._eval(
            "return redis.call('HEXISTS', KEYS[1], 'book')", self._scope(owner, session)
        ))


def _build_agentscope_runtime(
    coordinator: RuntimeImpl,
    *,
    task_store: TaskStorePort,
    session_store: SessionStorePort,
    capability_registry: CapabilityRegistryPort,
    gateway: CapabilityGatewayPort,
    trace_port: TracePort,
    workflow_engine: WorkflowEngine | None,
    validate_workflow: Callable[[CapabilitySpec], Awaitable[None]] | None,
    knowledge: BasicKnowledge,
    evaluator: TerminalEvaluator,
    overview_evaluator: OverviewPostconditionEvaluator,
    human_gate_port: HumanGatePort | None,
    candidate_policy: CapabilityCandidatePolicyPort,
    capability_formatters: Mapping[str, Callable[[dict[str, Any]], str]] | None,
    mcp_result_profiles: Mapping[str, ServiceConfig] | None,
    approved_projections: Mapping[
        str, tuple[str, str | None, str, ApprovedResponseProjection]
    ] | None,
    d_form_collection_store: DFormCollectionStorePort | None,
    document_qa: DocumentQAService | None,
    model_factory: Callable[[], Any],
    model_name: str,
    session_idle_ttl_seconds: int,
    mcp_authorization_hint: Callable[[str, str, RequestOrgContext], bool] | None = None,
    report_jobs: BackgroundJobService | None = None,
    sheet_workbench: SheetWorkbench | None = None,
    dataset_export: DatasetExportAdmission | None = None,
    user_skills: UserSkillService | None = None,
    chat_history: ConversationHistoryPort | None = None,
    personal_memory: PersonalMemory | None = None,
    org_audience: OrgAudienceService | None = None,
    first_turn_reads: bool = False,
    semantic_qa: str = "on",
    knowledge_base: KnowledgeBasePort | None = None,
    trace_review: TraceReviewStorePort | None = None,
    trace_l2: TraceL2StorePort | None = None,
    disclosure_state: DisclosureState | None = None,
    chat_decision_engine: str = "legacy_sqa",
    active_l2_grant: Callable[[str, str], Awaitable[str | None]] | None = None,
) -> tuple[RuntimePort, Callable[..., None]]:
    """The single wiring of the AgentScope path; AgentScope is imported only here.

    Returns the runtime and its browser handoff installer.
    """
    from app.infra.orchestration.agentscope_read_tools import AgentScopeRuntimeDependencies
    from app.infra.orchestration.agentscope_runtime import build_agentscope_runtime

    if human_gate_port is None:
        raise ValueError("The AgentScope runtime requires a HumanGate port")
    # Same engine as the coordinator, so a proposal resumes on its checkpoint;
    # the barrier keeps every unconfirmed write leaf from being sent.
    orchestration = AgentOrchestrationAdapter(
        capability_registry=capability_registry,
        gateway=gateway,
        workflow_engine=(
            WorkflowEngineAdapter(workflow_engine) if workflow_engine is not None else None
        ),
        response_builder=ResponseEnvelopeBuilder(),
        validate_workflow=validate_workflow,
        capability_formatters=capability_formatters,
        mcp_result_profiles=mcp_result_profiles,
        approved_projections=approved_projections,
        confirmation_barrier=True,
    )
    # Barrier-free instance for D admission only (M2 §3.5): handed solely to the
    # browser coordinator; the shared barrier above is not relaxed.
    browser_orchestration = AgentOrchestrationAdapter(
        capability_registry=capability_registry,
        gateway=gateway,
        workflow_engine=(
            WorkflowEngineAdapter(workflow_engine) if workflow_engine is not None else None
        ),
        response_builder=ResponseEnvelopeBuilder(),
        validate_workflow=validate_workflow,
        capability_formatters=capability_formatters,
        mcp_result_profiles=mcp_result_profiles,
        approved_projections=approved_projections,
        confirmation_barrier=False,
    )
    runtime = build_agentscope_runtime(
        AgentScopeRuntimeDependencies(
            capability_registry=capability_registry,
            candidate_policy=candidate_policy,
            orchestration=orchestration,
            task_store=task_store,
            session_store=session_store,
            trace_port=trace_port,
            human_gate=human_gate_port,
            response_builder=ResponseEnvelopeBuilder(),
            knowledge=knowledge,
            terminal_evaluator=evaluator,
            overview_evaluator=overview_evaluator,
            model_factory=model_factory,
            model_name=model_name,
            session_idle_ttl_seconds=session_idle_ttl_seconds,
            confirmations=coordinator,
            browser_orchestration=browser_orchestration,
            d_form_collection_store=d_form_collection_store,
            document_qa=document_qa,
            mcp_authorization_hint=mcp_authorization_hint,
            report_jobs=report_jobs,
            sheet_workbench=sheet_workbench,
            dataset_export=dataset_export,
            user_skills=user_skills,
            chat_history=chat_history,
            personal_memory=personal_memory,
            org_audience=org_audience,
            first_turn_reads=first_turn_reads,
            semantic_qa=semantic_qa,
            chat_decision_engine=chat_decision_engine,
            knowledge_base=knowledge_base
            if knowledge_base is not None
            else InMemoryKnowledgeBaseStore(),
            disclosure_state=disclosure_state or InMemoryDisclosureState(),
            trace_review=trace_review,
            trace_l2=trace_l2,
        )
    )
    runtime.active_l2_grant = active_l2_grant
    return runtime, runtime.install_browser


def _install_legacy_browser_handoff(
    runtime: RuntimeImpl,
    handoff: BrowserIntentHandoffPort,
    submission: BrowserOrdinarySubmissionPort,
    *,
    registration: BrowserGatewayRegistration,
    configured_d_form_model: str | None = None,
    d_form_category_options: tuple[str, ...] | None = None,
) -> None:
    # The legacy Runtime's checks predate the registration argument, and it
    # keeps its explicit-category collection: configured candidates are unused.
    del registration, d_form_category_options
    runtime.install_browser_handoff(
        handoff, submission, configured_d_form_model=configured_d_form_model
    )


def reconcile_semantic_packs(registry: SemanticRegistry = DEFAULT_REGISTRY) -> dict[str, int]:
    """Check local declarations only. Never list tenant capabilities or execute a read."""
    registry.validate_against_capabilities(LOCAL_READS.keys())
    counts: dict[str, int] = {}
    for pack in registry.packs:
        for key, _ in pack.discovery_terms:
            if COMPOSITE_READ_SOURCES.get(key) != pack.domain:
                raise ValueError(f"unknown_semantic_discovery_source: {key}")
        expected = {key for key in LOCAL_READS if key.startswith(pack.domain + ".")}
        missing = expected - registry.capabilities.keys()
        if missing:
            raise ValueError(f"missing_semantic_capabilities: {sorted(missing)}")
        for spec in pack.capabilities:
            key = spec.capability_id
            parameters = LOCAL_READS[key].spec.input_schema["properties"]
            mismatch = set(spec.parameters) ^ parameters.keys()
            if mismatch:
                raise ValueError(f"semantic_parameters_mismatch: {key} {sorted(mismatch)}")
            schema = LOCAL_READ_OUTPUT_SCHEMAS.get(key, LOCAL_READS[key].spec.output_schema)
            for output in spec.output_fields:
                at_root = output.startswith(("scope.", "coverage."))
                path: list[str | int] = [] if at_root else ["data"]
                for part in output.split("."):
                    path.append(part.removesuffix("[]"))
                    if part.endswith("[]"):
                        path.append(0)
                if not schema_at(schema, path):
                    raise ValueError(f"unknown_semantic_field: {key} {output}")
        counts[pack.domain] = len(pack.capabilities)
    return counts


def build_production_components(
    settings: ProductionSettings,
    *,
    llm_provider: LLMProviderPort | None = None,
    structured_output: StructuredOutputPort | None = None,
    authentication: AuthenticationPort | None = None,
    credential_binding_verifier: CredentialBindingVerifierPort | None = None,
    identity_mapping: IdentityMappingPort | None = None,
    adapters: Mapping[str, AdapterPort] | None = None,
    trace_port: TracePort | None = None,
    health_checks: Mapping[str, HealthCheck] | None = None,
    mcp_contracts: Mapping[tuple[str, str], OutputContract] | None = None,
    mcp_identity_policy: IdentityAssertionPort | None = None,
    mcp_recovery_policies: Mapping[tuple[str, str], McpRecoveryPolicyPort] | None = None,
    mcp_isolated_test_contracts: bool = False,
    mcp_task_rules: McpTaskRulesPort | None = None,
    mcp_submit_preconditions: Mapping[tuple[str, str], McpSubmitPreconditionPort] | None = None,
) -> ProductionComponents:
    """Build the real database/auth/runtime composition with explicit test seams."""

    counts = reconcile_semantic_packs()
    logging.getLogger(__name__).info("semantic_packs_validated counts=%s", counts)
    if adapters is None:
        _require_safe_mock_oa_configuration(settings)
    if settings.oa_read_adapter_mode == "live" and (
        identity_mapping is not None or adapters is not None
    ):
        raise RuntimeError(
            "Live OA composition does not allow identity mapping or adapter overrides"
        )

    session_factory = make_async_session_factory(database_url=settings.database_url)
    chat_history = PostgreSQLConversationHistory(session_factory)
    user_memories = PostgreSQLUserMemoryStore(session_factory)
    task_store = PostgreSQLTaskStore(session_factory)
    session_store = PostgreSQLSessionStore(session_factory)
    capability_registry = PostgreSQLCapabilityRegistry(session_factory)
    human_gate_port = PostgreSQLHumanGate(session_factory)
    if human_gate_port is None:
        raise RuntimeError("workflow_configuration_invalid")
    credential_store = build_credential_store(
        session_factory=session_factory,
        encryption_key=settings.credential_encryption_key,
    )
    resolved_trace_port = (
        PostgreSQLTraceWriter(
            session_factory,
            enforce_run_finalization=(
                settings.chat_decision_engine == "v2" or settings.trace_l2_enabled
            ),
        )
        if trace_port is None
        else trace_port
    )
    trace_query = PostgreSQLTraceReader(session_factory, cursor_key=settings.session_signing_key)
    knowledge_base = _ChatKnowledge(session_factory)
    trace_review = PostgreSQLTraceReviewStore(session_factory)

    async def active_l2_grant(tenant_id: str, run_id: str) -> str | None:
        # The store rechecks authorization under lock immediately before writing.
        async with session_factory() as db:
            grant = await db.scalar(sql_text("""
                SELECT grant_id FROM trace_l2_grants
                WHERE tenant_id=:tenant AND run_id=:run AND revoked_at IS NULL
                AND expires_at > clock_timestamp() ORDER BY expires_at, grant_id LIMIT 1
            """), {"tenant": tenant_id, "run": run_id})
            return str(grant) if grant is not None else None


    if settings.trace_l2_enabled and settings.trace_l2_key in (
        settings.session_binding_key,
        settings.credential_encryption_key,
        settings.session_signing_key,
        settings.identity_hmac_key,
    ):
        raise ValueError("independent_l2_key_required")
    trace_l2 = PostgreSQLTraceL2Store(
        session_factory, enabled=settings.trace_l2_enabled, key=settings.trace_l2_key
    )
    egress_policy = LLMEgressPolicy.from_config(settings.llm_approved_endpoints)
    resolved_identity_mapping = (
        PostgreSQLOAIdentityMapping(session_factory=session_factory)
        if identity_mapping is None
        else identity_mapping
    )
    principal_role_reader = build_principal_role_reader(session_factory=session_factory)
    resolved_authentication = (
        build_authentication_port(
            oa_base_url=settings.oa_base_url,
            oa_timeout_seconds=settings.oa_timeout_seconds,
            credential_store=credential_store,
            role_reader=principal_role_reader,
            identity_hmac_key=settings.identity_hmac_key,
            credential_ttl_seconds=settings.oa_credential_ttl_seconds,
            tenant_id=settings.source_tenant_id,
            include_login_id_proof=(
                settings.zhyw_base_url is not None and settings.zhyw_sso_key is not None
            ),
        )
        if authentication is None
        else authentication
    )
    credential_polling_policy = CredentialPollingPolicy(
        interval_seconds=settings.credential_poll_interval_seconds,
        maximum_backoff_seconds=settings.credential_poll_maximum_backoff_seconds,
        work_start_hour=settings.credential_poll_work_start_hour,
        work_end_hour=settings.credential_poll_work_end_hour,
        timezone_name=settings.credential_poll_timezone,
        global_concurrency=settings.credential_poll_global_concurrency,
        scheduler_tick_seconds=settings.credential_poll_scheduler_tick_seconds,
    )
    # Authentication and polling policy are built first: the OA read adapter and
    # the keepalive endpoint share one keeper (heartbeat + recovery state).
    oa_session_keeper = build_oa_session_keeper(
        settings=settings,
        credential_store=credential_store,
        authentication=resolved_authentication,
        polling_policy=credential_polling_policy,
    )

    async def prepare_oa_read(tenant_id: str, ai_user_id: str) -> bool:
        session = authenticated_session.get()
        if (
            oa_session_keeper is None
            or session is None
            or session.expires_at <= datetime.now(UTC)
            or (session.principal.org_ctx.tenant_id, session.principal.ai_user_id)
            != (tenant_id, ai_user_id)
        ):
            return False
        result = await prepare_active_oa_read(
            oa_session_keeper, tenant_id=tenant_id, ai_user_id=ai_user_id, trigger="local_expiry"
        )
        return result in {"alive", "recovered", "refreshed_by_other"}

    resolved_adapters: dict[str, AdapterPort]
    desk_oa: DeskOAReaderPort | None = None
    if settings.oa_read_adapter_mode == "live":
        live_provider = build_live_oa_read_provider(settings.oa_read_settings())
        secret_provider = CredentialStoreSecretProvider(
            credential_store=credential_store, tenant_id=settings.source_tenant_id,
        )
        resolved_adapters = {
            "oa": OAReadAdapter(
                live_provider, secret_provider=secret_provider, session_renewal=oa_session_keeper,
            )
        }
        desk_oa = DeskOAReader(
            tenant_id=settings.source_tenant_id,
            identity_mapping=resolved_identity_mapping,
            secret_provider=secret_provider,
            provider=live_provider,
            session_renewal=oa_session_keeper,
        )
    elif adapters is None:
        resolved_adapters = {
            "oa": build_oa_read_adapter(
                settings=settings,
                credential_store=credential_store,
                session_renewal=oa_session_keeper,
            )
        }
    else:
        resolved_adapters = dict(adapters)
    mcp_profiles = {p.service_config_id: p for p in settings.mcp_services}
    mcp_tls_contexts: dict[tuple[str, int, str], ssl.SSLContext] = {}
    oauth_tls_contexts: dict[str, ssl.SSLContext] = {}
    if settings.mcp_tls_ca is not None:
        context = load_mcp_tls_context(settings.mcp_tls_ca.ca_file)
        mcp_tls_contexts[settings.mcp_tls_ca.service_key] = context
        oauth_tls_contexts = {endpoint: context for endpoint in MCP_TLS_CA_OAUTH_ENDPOINTS}
    fixed_read_service = mcp_profiles.get(FIXED_READ_SERVICE_CONFIG_ID)
    prepared_fixed_read = (
        prepare_fixed_read_definition(fixed_read_service)
        if fixed_read_service is not None
        else None
    )
    supplied_mcp_contracts = {
        **(fixed_query_output_contracts() if fixed_read_service is not None else {}),
        **(mcp_contracts or {}),
    }
    fixed_query_contracts = {
        tool: contract
        for (service, tool), contract in supplied_mcp_contracts.items()
        if service == FIXED_READ_SERVICE_CONFIG_ID and tool in FIXED_QUERY_TOOLS
    }
    fixed_read = load_fixed_read_profile(
        mcp_profiles, os.environ.get("MCP_FIXED_READ_APPROVAL_JSON"),
        tls_contexts=mcp_tls_contexts,
        prepared=prepared_fixed_read,
        read_contracts=fixed_query_contracts,
    )
    if mcp_isolated_test_contracts:
        from urllib.parse import urlsplit

        from sqlalchemy.engine import make_url

        test_database = make_url(settings.database_url)
        # CI's pytest-xdist workers use eternalai_test_gw<N> on the same fixed instance.
        if (test_database.host, test_database.port) != ("127.0.0.1", 15432) or not (
            re.fullmatch(r"eternalai_test(?:_gw[0-9]+)?", test_database.database or "")
        ) or any(
            urlsplit(profile.endpoint).hostname not in {"127.0.0.1", "::1"}
            for profile in mcp_profiles.values()
        ):
            raise RuntimeError("mcp_isolated_contract_boundary_invalid")
    session_revocations = PostgreSQLSessionRevocationStore(session_factory)
    native_im_context = None
    im_client = None
    if settings.zulip is not None:
        adapter = ZulipCommunicationAdapter(settings.zulip)
        binding_store = PostgreSQLIMAccountBindingStore(session_factory)
        native_im_context = NativeIMContext(
            binding_store, adapter, adapter,
            provider="zulip", im_instance_id=settings.zulip.im_instance_id,
            realm_id=settings.zulip.realm_id, im_origin=settings.zulip.origin,
            helper_url=settings.zulip.helper_url, host_origin=settings.zulip.host_origin,
        )
        im_client = IMClientService(
            binding_store, adapter, session_revocations, provider="zulip",
            im_instance_id=settings.zulip.im_instance_id, realm_id=settings.zulip.realm_id,
        )
    mcp_store = PostgreSQLMcpStore(
        session_factory, settings.credential_encryption_key, session_revocations
    )
    workflow_store = PostgreSQLWorkflowStore(mcp_store)
    mcp_contexts = McpExecutionContextFactory(mcp_store, workflow_store, human_gate_port)
    # The fixed service receives reads only through its approved profile.
    mcp_outputs = {
        key: contract for key, contract in (mcp_contracts or {}).items()
        if key[0] != FIXED_READ_SERVICE_CONFIG_ID
        or key[1] not in (FIXED_READ_TOOL, *FIXED_QUERY_TOOLS)
    }
    if fixed_read is not None:
        mcp_outputs[(fixed_read.service.service_config_id, FIXED_READ_TOOL)] = (
            fixed_read.output_contract
        )
        mcp_outputs.update({
            (fixed_read.service.service_config_id, tool): read.output_contract
            for tool, read in fixed_read.approved_reads.items()
        })
    mcp_driver = McpDriver(mcp_profiles, mcp_store, tls_contexts=mcp_tls_contexts)
    if mcp_profiles:
        resolved_adapters["business_platform"] = BusinessMcpAdapter(
            mcp_driver,
            mcp_store,
            mcp_outputs,
            workflows=workflow_store,
            profiles=mcp_profiles,
            isolated_test_contracts=mcp_isolated_test_contracts,
            task_rules=mcp_task_rules,
            submit_preconditions=dict(mcp_submit_preconditions or {}),
            fixed_read=fixed_read,
        )
        if resolved_identity_mapping is None:
            raise RuntimeError("Production CapabilityGateway wiring is incomplete")
        resolved_identity_mapping = McpIdentityMapping(resolved_identity_mapping, mcp_store)
    governed_definitions = {
        key: value
        for profile in mcp_profiles.values()
        for key, value in mcp_definitions(profile).items()
    }
    governed_manifests = {
        key: value.policy for key, value in governed_definitions.items() if value.policy is not None
    }
    def permits_mcp_candidate(
        user: str, capability: str, context: RequestOrgContext,
    ) -> bool:
        parts = capability.split(".")
        profile = mcp_profiles.get(parts[1]) if len(parts) >= 3 else None
        if profile is None or not profile.enabled or profile.tenant_id != context.tenant_id:
            return False
        if fixed_read is not None:
            return fixed_read.permits_candidate(
                ai_user_id=user, capability_id=capability, request_context=context,
            )
        return profile.service_config_id != FIXED_READ_SERVICE_CONFIG_ID

    policy_guard = MinimalPolicyGuard(
        governed_outer_ids=governed_manifests,
        governed_leaf_ids=[policy.leaf_capability_id for policy in governed_manifests.values()],
        mcp_candidate_allowed=permits_mcp_candidate,
    )
    gateway = CapabilityGateway(
        capability_registry=capability_registry,
        identity_mapping=resolved_identity_mapping,
        policy_guard=policy_guard,
        trace_port=resolved_trace_port,
        adapters=resolved_adapters,
        human_gate_port=human_gate_port,
        unbound_task_capability_ids=frozenset({OA_PENDING_WORKFLOWS_CAPABILITY_ID}),
        tenant_id=settings.source_tenant_id,
        mcp_contexts=mcp_contexts,
        oa_read_preparation=prepare_oa_read,
        mcp_profiles=mcp_profiles,
        mcp_scope_allowed=(
            lambda tenant, user, capability, service, tool: (
                fixed_read is not None
                and fixed_read.tool_for_capability(capability) == tool
                and fixed_read.permits(
                    tenant_id=tenant, user_id=user, service_config_id=service, tool=tool
                )
            )
        )
        if fixed_read is not None
        else None,
    )
    gateway.assert_production_wiring()
    definitions = deepcopy(production_workflow_definitions())
    descriptors = {
        item.capability_id: item.model_copy(deep=True)
        for item in production_workflow_capabilities()
    }
    # Configuring a service never publishes or activates Registry entries.
    for profile in mcp_profiles.values():
        capabilities, _ = mcp_catalog(
            profile,
            {
                tool: contract
                for (service, tool), contract in mcp_outputs.items()
                if service == profile.service_config_id
            },
        )
        for capability in capabilities:
            if capability.type == "workflow" and capability.status == "active":
                descriptors[capability.capability_id] = capability
                definitions[capability.capability_id] = governed_definitions[
                    capability.capability_id
                ]
    governed_operations = GovernedOperations(
        workflow_store,
        mcp_contexts,
        human_gate_port,
        gateway,
        policy_guard,
        governed_manifests,
        mcp_recovery_policies,
        mcp_submit_preconditions,
        capability_registry,
    )
    validate_workflow_configuration(definitions, descriptors)
    terminal_evaluator = TerminalEvaluator()
    workflow_engine = WorkflowEngine(
        definitions=definitions,
        capability_registry=capability_registry,
        gateway=gateway,
        task_store=task_store,
        trace_port=resolved_trace_port,
        human_gate_port=human_gate_port,
        governed_operations=governed_operations if mcp_profiles else None,
        evaluator=terminal_evaluator,
    )
    if workflow_engine is None:
        raise RuntimeError("workflow_configuration_invalid")
    validate_workflows = partial(
        validate_production_workflows,
        registry=capability_registry,
        definitions=definitions,
        descriptors=descriptors,
    )
    validate_workflow = partial(
        validate_selected_workflow,
        registry=capability_registry,
        definitions=definitions,
        descriptors=descriptors,
    )
    workflow_engine.configure_governed_validation(validate_workflow)
    production_llm = OpenAICompatibleLLMProvider(
        egress_policy=egress_policy,
        base_url=settings.llm_base_url,
        timeout_seconds=min(settings.llm_timeout_seconds, 120)
        if settings.browser.enabled
        else settings.llm_timeout_seconds,
        max_tokens=settings.llm_max_tokens,
        temperature=settings.llm_temperature,
        top_p=settings.llm_top_p,
        top_k=settings.llm_top_k,
        enable_thinking=settings.llm_enable_thinking,
    )
    resolved_llm = production_llm if llm_provider is None else llm_provider
    resolved_structured_output = (
        JSONStructuredOutputProvider() if structured_output is None else structured_output
    )
    document_settings = settings.fixed_document
    document_qa = (
        build_document_qa_service(
            document_settings, llm_provider=resolved_llm,
            structured_output=resolved_structured_output, model=settings.llm_model,
        )
        if document_settings is not None else None
    )
    overview_evaluator = OverviewPostconditionEvaluator()
    capability_formatters: Mapping[str, Callable[[dict[str, Any]], str]] | None = (
        {
            fixed_read.capability.capability_id: fixed_read.format_result,
            **{
                read.capability.capability_id: partial(fixed_read.format_query_result, tool)
                for tool, read in fixed_read.approved_reads.items()
            },
        }
        if fixed_read is not None
        else None
    )
    mcp_result_profiles = (
        {
            fixed_read.capability.capability_id: fixed_read.service,
            **{
                read.capability.capability_id: fixed_read.service
                for read in fixed_read.approved_reads.values()
            },
        }
        if fixed_read is not None
        else None
    )
    # Process-local, code-owned rules for approved fixed reads only.
    approved_projections = (
        {
            read.capability.capability_id: (
                read.capability.version,
                read.capability.policy_digest,
                read.capability.output_schema_digest,
                read.projection,
            )
            for read in fixed_read.approved_reads.values()
            if read.projection is not None
        }
        if fixed_read is not None
        else None
    )
    knowledge_items = (
        ENTERPRISE_TERM_ITEMS
        + {
            "mock": MOCK_SYSTEM_ITEMS,
            "live": LIVE_SYSTEM_ITEMS,
            "replay": REPLAY_SYSTEM_ITEMS,
        }[settings.oa_read_adapter_mode]
        + POLICY_TEMPLATE_ITEMS
    )
    basic_knowledge = BasicKnowledge(static_items=knowledge_items)
    runtime = build_runtime(
        task_store=task_store,
        d_form_collection_store=task_store,
        session_store=session_store,
        capability_registry=capability_registry,
        gateway=gateway,
        trace_port=resolved_trace_port,
        llm_provider=resolved_llm,
        structured_output=resolved_structured_output,
        intent_model=settings.llm_model,
        document_qa=document_qa,
        workflow_engine=workflow_engine,
        validate_workflow=validate_workflow,
        overview_evaluator=overview_evaluator,
        evaluator=terminal_evaluator,
        semantic_knowledge=basic_knowledge,
        human_gate_port=human_gate_port,
        candidate_policy=policy_guard,
        capability_formatters=capability_formatters,
        mcp_result_profiles=mcp_result_profiles,
        approved_projections=approved_projections,
    )
    # Accepted here; executed only by a worker configured with an OA read mode.
    report_kind = oa_pending_report_kind(
        settings.source_tenant_id, identity_mapping=resolved_identity_mapping
    )
    file_artifacts = build_file_artifact_service(settings.file_artifacts, session_factory)
    workbench_redis = None
    sheet_workbench = None
    if file_artifacts is not None and settings.file_artifacts is not None:
        workbench_redis = make_entry_redis(settings.redis_url)
        workbook_store = _ChatWorkbenchStore(workbench_redis, settings.file_artifacts.mac_key)
        sheet_workbench = SheetWorkbench(
            file_artifacts, workbook_store, HostExecutor(),
            probe=workbook_store.has_active_workbook,
        )
    sheet_fill_dataset_store = (
        RedisSheetFillDatasetStore(
            make_entry_redis(settings.redis_url), settings.file_artifacts.mac_key,
        )
        if settings.file_artifacts is not None else None
    )
    dataset_export = (
        DatasetExportAdmission(dataset_store=sheet_fill_dataset_store)
        if sheet_fill_dataset_store is not None else None
    )
    desk_menjin = (
        DeskMenjinReader(settings=settings.menjin) if settings.menjin is not None else None
    )
    desk_erp: DeskErpReaderPort | None = (
        DeskErpReader(settings=settings.erp) if settings.erp is not None else None
    )
    desk_zhzx = DeskZhzxReader(
        base_url=settings.zhzx_base_url, timeout_seconds=settings.zhzx_timeout_seconds,
        binding_store=credential_store, password_reader=credential_store,
    )
    desk_tijian = (
        DeskTijianReader(settings=settings.tijian) if settings.tijian is not None else None
    )
    desk_memo_store = PostgreSQLDeskMemoStore(session_factory)
    exportable_local = worker_exportable_local_capabilities({
        source for source, reader in {
            "zhzx": desk_zhzx, "menjin": desk_menjin, "erp": desk_erp, "tijian": desk_tijian,
            "desk": desk_memo_store,
        }.items() if reader is not None
    })
    oa_export_enabled = settings.oa_read_adapter_mode != "mock"
    user_skills: UserSkillService | None = None
    if settings.runtime_engine == "agentscope":
        logging.getLogger(__name__).info(
            "user_skill.sources entry=web exportable_local_count=%d oa_export_enabled=%s",
            len(exportable_local), oa_export_enabled,
        )
        user_skills = build_user_skill_service(
            session_factory=session_factory,
            capability_registry=capability_registry,
            policy=policy_guard,
            task_store=task_store,
            trace_port=resolved_trace_port,
            human_gate=human_gate_port,
            engine=workflow_engine,
            projector=AgentOrchestrationAdapter(
                capability_registry=capability_registry,
                gateway=gateway,
                workflow_engine=None,
                response_builder=ResponseEnvelopeBuilder(),
                capability_formatters=capability_formatters,
                mcp_result_profiles=mcp_result_profiles,
                approved_projections=approved_projections,
                confirmation_barrier=True,
            ),
            evaluator=terminal_evaluator,
            exportable_local_capabilities=exportable_local,
            oa_export_enabled=oa_export_enabled,
        )
    job_kinds = {
        **build_job_kinds(settings.background_self_check_max_hold_seconds),
        report_kind.name: report_kind,
    }
    if sheet_workbench is not None:
        table_kind = fill_kind(settings.source_tenant_id)
        job_kinds[table_kind.name] = table_kind
    if dataset_export is not None:
        dataset_export_kind = chat_dataset_export_kind(
            settings.source_tenant_id, admission=dataset_export
        )
        job_kinds[dataset_export_kind.name] = dataset_export_kind
    if user_skills is not None:
        export_kind = user_skill_report_kind(
            settings.source_tenant_id, service=user_skills,
            identity_mapping=resolved_identity_mapping,
        )
        job_kinds[export_kind.name] = export_kind
    background_jobs = BackgroundJobService(
        PostgreSQLBackgroundJobLedger(session_factory), job_kinds
    )
    organization_directory = PostgreSQLOrganizationDirectory(session_factory)
    leader_roster = PostgreSQLLeaderRoster(session_factory)
    peer_ids = (
        binding_store.visible_peer_candidates(
            tenant_id=settings.source_tenant_id,
            im_instance_id=settings.zulip.im_instance_id,
            realm_id=settings.zulip.realm_id,
        ) if settings.zulip is not None else None
    )
    org_audience = OrgAudienceService(
        directory=organization_directory,
        directory_max_age_s=settings.organization_directory_max_age_s,
        leader_roster=leader_roster,
        visible_peer_candidates=peer_ids if settings.source_tenant_id == "default" else None,
        im_client=im_client,
        encryption_key=settings.credential_encryption_key,
    )
    chat_redis = (
        make_entry_redis(settings.redis_url) if settings.runtime_engine == "agentscope" else None
    )
    disclosure_state: DisclosureState = (
        RedisDisclosureState(chat_redis, registry=settings.disclosure_rules)
        if chat_redis is not None else InMemoryDisclosureState(registry=settings.disclosure_rules)
    )
    # The M1 AgentScope runtime reuses the same production instances and
    # result mappings; with the legacy engine AgentScope is never imported.
    agentscope_runtime: RuntimePort | None = None
    install_browser_handoff: Callable[..., None] = partial(
        _install_legacy_browser_handoff, runtime
    )
    if settings.runtime_engine == "agentscope":
        from app.infra.llm.agentscope_chat import build_chat_model
        from app.infra.orchestration.agentscope_runtime.personal_memory import PersonalMemory

        chat_model_factory = partial(
            build_chat_model,
            base_url=settings.llm_base_url,
            model=settings.llm_model,
            egress_policy=egress_policy,
        )
        agentscope_runtime, install_browser_handoff = _build_agentscope_runtime(
            runtime,
            task_store=task_store,
            session_store=session_store,
            capability_registry=capability_registry,
            gateway=gateway,
            trace_port=resolved_trace_port,
            workflow_engine=workflow_engine,
            validate_workflow=validate_workflow,
            knowledge=basic_knowledge,
            knowledge_base=knowledge_base,
            disclosure_state=disclosure_state,
            trace_review=trace_review,
            trace_l2=trace_l2,
            chat_decision_engine=settings.chat_decision_engine,
            active_l2_grant=active_l2_grant if settings.trace_l2_enabled else None,
            evaluator=terminal_evaluator,
            overview_evaluator=overview_evaluator,
            human_gate_port=human_gate_port,
            candidate_policy=policy_guard,
            capability_formatters=capability_formatters,
            mcp_result_profiles=mcp_result_profiles,
            approved_projections=approved_projections,
            d_form_collection_store=task_store,
            document_qa=document_qa,
            model_factory=chat_model_factory,
            model_name=settings.llm_model,
            session_idle_ttl_seconds=settings.session_cookie_ttl_seconds,
            report_jobs=background_jobs,
            sheet_workbench=sheet_workbench,
            dataset_export=dataset_export,
            user_skills=user_skills,
            chat_history=chat_history,
            org_audience=org_audience,
            first_turn_reads=settings.agentscope_first_turn_reads,
            semantic_qa=settings.semantic_qa,
            personal_memory=PersonalMemory(
                user_memories, chat_model_factory, settings.session_binding_key
            ),
            # Placeholders only for candidates the policy hid solely because
            # this user has not authorized the fixed MCP service.
            mcp_authorization_hint=(
                (
                    lambda user, capability, context: fixed_read.authorization_hint(
                        ai_user_id=user, capability_id=capability, request_context=context
                    )
                )
                if fixed_read is not None
                else None
            ),
        )
    resolved_binding_verifier = credential_binding_verifier
    if resolved_binding_verifier is None:
        if not isinstance(resolved_authentication, OACredentialVerifier):
            raise RuntimeError(
                "A custom authentication port requires a non-persisting credential binding verifier"
            )
        resolved_binding_verifier = resolved_authentication
    session_tokens = build_session_token_port(
        signing_key=settings.session_signing_key,
        ttl_seconds=settings.session_cookie_ttl_seconds,
        tenant_id=settings.source_tenant_id,
        absolute_ttl_seconds=settings.session_absolute_ttl_seconds,
        renew_min_interval_seconds=settings.session_renew_min_interval_seconds,
    )
    session_binder = build_session_binder(binding_key=settings.session_binding_key)
    identity_hmac_key = settings.identity_hmac_key
    admin_registry_service = build_admin_registry_service(
        capability_registry=(
            FixedReadCapabilityRegistry(capability_registry, mcp_store, fixed_read)
            if fixed_read is not None
            else capability_registry
        ),
        task_store=task_store,
        identity_mapping=resolved_identity_mapping,
        trace_port=resolved_trace_port,
        trace_query=trace_query,
        knowledge_base=knowledge_base,
        trace_review=trace_review,
        trace_l2=trace_l2,
        task_browse_store=task_store,
        account_user_id_resolver=lambda login_id: identity_surrogate(
            login_id, key=identity_hmac_key,
        ),
    )
    directory_source_factory = BoundOrganizationDirectorySourceFactory(
        ai_user_id=settings.organization_directory_sync_source_ai_user_id,
        polling_store=credential_store,
        acquirer=OAPasswordCredentialAcquirer(
            session_factory=make_urllib_session_factory(
                base_url=settings.oa_base_url,
                timeout_seconds=settings.oa_timeout_seconds,
            ),
            authentication=resolved_authentication,
            binding_store=credential_store,
            tenant_id=settings.source_tenant_id,
        ),
        credential_store=credential_store,
        transport_factory=(
            make_oa_directory_transport_factory(
                base_url=settings.oa_base_url,
                timeout_seconds=settings.oa_timeout_seconds,
                profile_path=settings.oa_user_profile_path,
                unit_id=settings.organization_directory_unit_id,
                unit_name=settings.organization_directory_unit_name,
                virtual_company_id=settings.organization_directory_virtual_company_id,
            )
            if settings.oa_read_adapter_mode == "live"
            and settings.organization_directory_sync_source_ai_user_id is not None
            else None
        ),
        tenant_id=settings.source_tenant_id,
    )
    directory_sync_state = PostgreSQLOrganizationDirectorySync(session_factory)

    async def directory_reader(
        source: OrganizationDirectorySourcePort,
        fetched_at: datetime,
    ) -> OrganizationDirectorySnapshot:
        try:
            return await read_directory_snapshot(source=source, fetched_at=fetched_at)
        except InvalidDirectorySnapshot:
            raise DirectorySourceError("snapshot_invalid") from None

    directory_sync_service = OrganizationDirectorySyncService(
        store=directory_sync_state,
        reader=directory_reader,
        source_opener=directory_source_factory,
        max_age_s=settings.organization_directory_max_age_s,
    )
    directory_scheduler = OrganizationDirectoryScheduler(directory_sync_service)
    work_object_store = PostgreSQLWorkObjectStore(session_factory)
    # The shared dispatch service also serves reassign and every recurrence path.
    work_dispatch_service = WorkDispatchService(
        store=work_object_store, organization_directory=organization_directory,
        leader_roster=leader_roster,
        directory_max_age_s=settings.organization_directory_max_age_s,
        trace_port=resolved_trace_port,
        notice_parser=WorkDispatchNoticeParser(
            resolved_llm, resolved_structured_output, settings.llm_model
        ),
    )
    leader_roster_admin_service = AdminLeaderRosterService(
        roster=leader_roster,
        organization_directory=organization_directory,
        policy_guard=MinimalPolicyGuard(
            admin_capability_ids=ADMIN_LITE_POLICY_CAPABILITY_IDS,
            audit_read_capability_ids=ADMIN_AUDIT_READ_POLICY_CAPABILITY_IDS,
        ),
        directory_max_age_s=settings.organization_directory_max_age_s,
    )
    work_attachment_service = WorkObjectAttachmentService(
        PostgreSQLWorkObjectAttachmentStore(session_factory),
        work_dispatch_service,
        file_artifacts=file_artifacts,
    )
    work_series_service = WorkObjectSeriesService(
        PostgreSQLWorkObjectSeriesStore(session_factory), work_dispatch_service,
    )
    work_series_scheduler = WorkObjectSeriesScheduler(work_series_service)
    work_object_service = WorkObjectService(
        store=work_object_store, gateway=gateway, capability_registry=capability_registry,
        organization_directory=organization_directory,
        directory_max_age_s=settings.organization_directory_max_age_s,
        trace_port=resolved_trace_port, dispatch_service=work_dispatch_service,
        attachment_service=work_attachment_service, series_service=work_series_service,
    )
    u8_login = (
        U8Login(
            base_url=settings.u8_base_url, public_key_path=settings.u8_rsa_public_key_path,
            timeout=settings.oa_timeout_seconds,
        ) if settings.u8_rsa_public_key_path is not None else None
    )
    u8_redis = None
    u8_session_store = None
    desk_u8: DeskU8ReaderPort | None = None
    if u8_login is not None:
        u8_redis = make_entry_redis(settings.redis_url)
        u8_session_store = U8CardSessionStore(
            redis=u8_redis, encryption_key=settings.credential_encryption_key,
            binding_store=credential_store, u8_login=u8_login,
        )
        desk_u8 = DeskU8Reader(
            sessions=u8_session_store, password_reader=credential_store, u8_login=u8_login,
        )
    oa_tickets = None
    if settings.oa_bridge_public_base is not None:
        oa_tickets = RedisOAEntryTickets(
            redis_url=settings.redis_url, encryption_key=settings.credential_encryption_key,
        )
    zhyw_redis = None
    zhyw_entry = None
    desk_zhyw: DeskZhywReaderPort | None = None
    if settings.zhyw_base_url is not None and settings.zhyw_sso_key is not None:
        zhyw_redis = make_entry_redis(settings.redis_url)
        zhyw_entry = ZhywEntry(
            redis=zhyw_redis, base_url=settings.zhyw_base_url, signing_key=settings.zhyw_sso_key,
            identity_key=settings.identity_hmac_key,
            encryption_key=settings.credential_encryption_key,
        )
        desk_zhyw = DeskZhywReader(entry=zhyw_entry, timeout_seconds=settings.oa_timeout_seconds)

    chat_progress = ChatProgressStore(chat_redis) if chat_redis is not None else None

    async def continuation_binding(principal: Principal, source: str) -> str | None:
        tenant, user = principal.org_ctx.tenant_id, principal.ai_user_id
        try:
            if source == "u8" and u8_session_store is not None:
                scope = await u8_session_store.current_scope(tenant, user)
                return f"{scope.binding_id}:{scope.binding_revision}" if scope is not None else None
            if source == "oa" or source == "zhzx":
                binding = await credential_store.snapshot(user, source, tenant_id=tenant)
                return (
                    f"{binding.binding_id}:{binding.binding_revision}"
                    if not binding.absent
                    else None
                )
            if source == "zhyw" and zhyw_entry is not None:
                _, digest = await zhyw_entry.verify_and_digest_binding(principal)
                return digest
            if source in {"zulip", "emobile"}:
                return await communication_chat.binding_version(principal, source)
            if source.startswith("business_platform:"):
                service = source.removeprefix("business_platform:")
                profile = mcp_profiles.get(service)
                session = authenticated_session.get()
                if (
                    profile is None or not profile.enabled or profile.tenant_id != tenant
                    or session is None or session.principal != principal
                ):
                    return None
                connection = await mcp_store.connection(
                    tenant_id=tenant, user_id=user, service_config_id=service,
                )
                if (
                    connection is None or connection.state != "ACTIVE"
                    or connection.login_session_fingerprint != session.fingerprint.hex()
                    or connection.service_config_version != profile.service_config_version
                    or not connection.identity_evidence or connection.expires_at is None
                    or connection.expires_at <= datetime.now(UTC)
                ):
                    return None
                return (
                    f"{connection.connection_id}:{connection.service_config_version}:"
                    f"{connection.binding_epoch}:{connection.grant_epoch}"
                )
            if source in {"work", "directory", "files", "history"}:
                # Reading the next page rechecks the bound login and the same resource ACL.
                return "owner-scoped"
            if source == "menjin" and settings.menjin is not None:
                return f"pilot:{tenant}"
            if source == "erp" and settings.erp is not None:
                return f"erp:{tenant}"
            if source == "tijian" and settings.tijian is not None:
                return f"tijian:{tenant}"
        except (CredentialStoreError, SystemEntryError, InvalidTag, ValueError):
            return None
        return None

    chat_continuations = (
        ChatContinuationStore(chat_redis, settings.credential_encryption_key, continuation_binding)
        if chat_redis is not None else None
    )

    async def close_system_entry() -> None:
        try:
            try:
                if oa_tickets is not None:
                    await oa_tickets.aclose()
            finally:
                try:
                    if chat_progress is not None:
                        await chat_progress.aclose()
                finally:
                    try:
                        if sheet_fill_dataset_store is not None:
                            await sheet_fill_dataset_store.aclose()
                    finally:
                        if workbench_redis is not None:
                            await workbench_redis.aclose()
        finally:
            try:
                if zhyw_redis is not None:
                    await zhyw_redis.aclose()
            finally:
                try:
                    if u8_redis is not None:
                        await u8_redis.aclose()
                finally:
                    try:
                        if desk_menjin is not None:
                            await desk_menjin.close()
                    finally:
                        try:
                            if desk_tijian is not None:
                                await desk_tijian.close()
                        finally:
                            try:
                                await desk_zhzx.close()
                            finally:
                                if desk_erp is not None:
                                    await desk_erp.close()

    oa_entry_verifier = OAEntryVerifier(resolved_binding_verifier)
    system_entry_service = SystemEntryService(
        reader=credential_store, oa_verifier=oa_entry_verifier,
        oa_tickets=oa_tickets, oa_bridge_base=settings.oa_bridge_public_base,
        u8_login=u8_login, u8_base=settings.u8_base_url, zhyw=zhyw_entry,
    )
    emobile = None
    if settings.emobile_socket_path is not None:
        emobile = EMobileService(
            connector=EMobileConnector(settings.emobile_socket_path),
            bindings=credential_store, reader=credential_store, verifier=oa_entry_verifier,
            revocations=session_revocations, tenant_id=settings.source_tenant_id, zulip=im_client,
            peer_ids=peer_ids,
            verify_directory_ref=org_audience.verify_directory_ref,
            directory_key=(
                binding_store.directory_key_for_peer(
                    tenant_id=settings.source_tenant_id,
                    im_instance_id=settings.zulip.im_instance_id,
                    realm_id=settings.zulip.realm_id,
                ) if settings.zulip is not None else None
            ),
        )
    im_context = (
        IMContextService(session_revocations, native=native_im_context, emobile=emobile)
        if native_im_context is not None or emobile is not None else None
    )
    credential_binding_service = CredentialBindingService(
        store=credential_store,
        verifier=resolved_binding_verifier,
        oa_session_keeper=oa_session_keeper,
        u8_login=u8_login,
        u8_session_lifecycle=u8_session_store,
        zhzx_session=desk_zhzx,
    )

    async def read_applications(principal: Principal) -> SourceReadView:
        oa, u8, zhyw = await asyncio.gather(
            credential_binding_service.get(principal, "oa"),
            credential_binding_service.get(principal, "u8"),
            system_entry_service.zhyw_binding(principal),
        )
        configured = system_entry_service.availability()
        return SourceReadView(
            summary="已读取系统目录及本人的 OA、U8 和综合业务绑定状态",
            scope={"kind": "self"},
            data={
                "items": [
                    {
                        "id": "oa",
                        "name": "OA 办公",
                        "entry_configured": configured["oa"],
                        "bound": oa.bound,
                    },
                    {
                        "id": "u8",
                        "name": "财务系统",
                        "entry_configured": configured["u8"],
                        "bound": u8.bound,
                        "card_session_status": u8.card_session_status,
                    },
                    {
                        "id": "zhyw",
                        "name": "综合业务平台",
                        "entry_configured": zhyw.configured,
                        "bound": zhyw.bound,
                    },
                    {"id": "data_platform", "name": "数据中台", "kind": "directory_entry"},
                    {"id": "case_platform", "name": "执法办案平台", "kind": "directory_entry"},
                ]
            },
        )

    communication_chat = CommunicationChatReads(
        im_client, emobile, zulip_origin=settings.zulip.origin if settings.zulip else None,
    )

    user_profile = build_user_profile_port(
        settings=settings,
        credential_store=credential_store,
    )
    session_factory_for_background = make_urllib_session_factory(
        base_url=settings.oa_base_url,
        timeout_seconds=settings.oa_timeout_seconds,
    )
    credential_polling_service = CredentialPollingService(
        binding_store=credential_store,
        acquirer=OAPasswordCredentialAcquirer(
            session_factory=session_factory_for_background,
            authentication=resolved_authentication,
            binding_store=credential_store,
            tenant_id=settings.source_tenant_id,
        ),
        work_objects=work_object_service,
        policy=credential_polling_policy,
        tenant_id=settings.source_tenant_id,
        session_keeper=oa_session_keeper,
    )

    async def run_credential_polling_job(payload: dict[str, Any]) -> int:
        if payload:
            raise ValueError("credential polling job payload must be empty")
        if u8_session_store is None:
            return await credential_polling_service.run_due()
        oa_result, u8_result = await asyncio.gather(
            credential_polling_service.run_due(), u8_session_store.keepalive_due_sessions(),
            return_exceptions=True,
        )
        if isinstance(u8_result, BaseException):
            logging.getLogger("uvicorn.error.desk_u8").warning(
                "op=keepalive status=unavailable stage=scan",
            )
            if not isinstance(u8_result, Exception):
                raise u8_result
        if isinstance(oa_result, BaseException):
            raise oa_result
        if isinstance(u8_result, Exception):
            raise RuntimeError("U8 keepalive scan failed") from None
        return oa_result + u8_result

    credential_polling_job_queue: JobQueuePort = InMemoryJobQueue(
        handlers={CREDENTIAL_POLLING_TASK_TYPE: run_credential_polling_job},
        max_terminal_records=1,
    )

    credential_polling_scheduler = CredentialPollingScheduler(
        job_queue=credential_polling_job_queue,
        tick_seconds=credential_polling_policy.scheduler_tick_seconds,
    )
    readonly_checks = build_readonly_checks(
        database_url=settings.database_url,
        redis_url=settings.redis_url,
        timeout_seconds=settings.health_timeout_seconds,
        directory_max_age_s=settings.organization_directory_max_age_s,
        organization_directory=organization_directory,
        directory_sync=directory_sync_service,
    )
    resolved_health_checks: Mapping[str, HealthCheck]
    if health_checks is None:
        resolved_health_checks = {
            **readonly_checks.health,
            "vllm": partial(
                production_llm.check_health,
                settings.llm_model,
                timeout_seconds=settings.health_timeout_seconds,
            ),
        }
    else:
        resolved_health_checks = dict(health_checks)
    im_deliveries, delivery_client = build_im_delivery(
        settings.im_delivery, session_factory, settings.personal_agents, files=file_artifacts,
    )
    personal_store = PostgreSQLPersonalAgentStore(
        session_factory, proof_cipher=(
            PersonalAgentQueryProofCipher(settings.credential_encryption_key)
            if settings.personal_agents is not None else None
        ),
    )
    personal_agents = None
    if im_deliveries is not None and settings.personal_agents is not None:
        configured_sources: dict[LiveQuerySourceSystem, bool] = {
            "u8": u8_session_store is not None,
            "oa": (
                settings.oa_read_adapter_mode == "live" and settings.source_tenant_id == "default"
            ),
            "zhyw": zhyw_entry is not None,
            "zhzx": True,
            "menjin": desk_menjin is not None,
            "erp": desk_erp is not None,
            "tijian": desk_tijian is not None,
        }
        query_inspector = OwnerSourceBindingInspector(
            credentials=credential_store, u8_sessions=u8_session_store, zhyw=zhyw_entry,
            configured_sources=frozenset(system for system, enabled in configured_sources.items()
                                         if enabled),
        )
        personal_agents = build_personal_agents(
            settings.personal_agents, personal_store, im_deliveries.sender,
            query_catalog=query_inspector, owner_bindings=query_inspector,
        )
    if im_deliveries is not None:
        im_deliveries.set_agent_replies(personal_agents)

    async def read_personal_material(
        principal: Principal, agent_id: UUID | None, question: str | None, label: str | None,
    ) -> SourceReadView:
        selected = agent_id is not None or label is not None
        wants_answer = selected and question is not None
        if question is not None and not selected:
            raise SourceReadUnavailable(
                "needs_binding_scope", code="personal_agent_material_required",
                summary="请用完整资料标题或本人的助手显示名来指定资料。",
            )
        rows = await personal_store.chat_materials(
            principal, agent_id, with_body=False, label=label,
        )
        if selected and not rows:
            if await personal_store.chat_materials(
                principal, agent_id, with_body=False, label=label, expired=True,
            ):
                raise SourceReadUnavailable(
                    "permission_denied", code="personal_agent_grant_expired",
                    summary="本人的这项资料授权已过期，请从原入口重新取得授权。",
                )
            raise SourceReadUnavailable(
                "permission_denied", code="personal_agent_grant_unavailable",
                summary="当前登录没有有效的该资料授权。授权过期、撤回或换绑后需重新取得授权。",
            )
        if selected and len(rows) > 1:
            raise SourceReadUnavailable(
                "needs_binding_scope", code="personal_agent_material_ambiguous",
                summary="有多项本人的资料授权符合条件，请用完整且唯一的资料标题。",
            )
        data: dict[str, Any] = {
            "items": [
                {
                    "agent_id": str(item.agent_id),
                    "agent_name": item.agent_display_name,
                    "title": item.title,
                    "version": item.version,
                    "expires_at": item.expires_at.isoformat(),
                }
                for item in rows[:30]
            ],
        }
        if wants_answer and len(rows) == 1:
            if settings.runtime_engine != "agentscope" or settings.personal_agents is None:
                raise SourceReadUnavailable(
                    "not_configured", code="personal_agent_runtime_unavailable",
                    summary="存在有效授权，但此试点暂未装配资料问答运行时。",
                )
            from app.infra.orchestration.agentscope_runtime.personal_agent import (
                AgentScopePersonalAgentRuntime,
            )
            from app.ports.personal_agent_runtime import PersonalAgentRuntimeError

            selected_material = rows[0]
            current_rows = await personal_store.chat_materials(
                principal, selected_material.agent_id, label=label,
                version=selected_material.version, with_body=True,
            )
            material = next((item for item in current_rows if (
                item.grant_id, item.version, item.digest
            ) == (
                selected_material.grant_id, selected_material.version, selected_material.digest
            )), None)
            if material is None or material.body is None:
                raise SourceReadUnavailable(
                    "permission_denied", code="personal_agent_grant_changed",
                    summary="查询期间资料授权已失效。",
                )
            assert question is not None
            try:
                answer = await AgentScopePersonalAgentRuntime(chat_model_factory).answer_material(
                    question, material.body, deadline=asyncio.get_running_loop().time() + 40,
                )
            except PersonalAgentRuntimeError as error:
                raise SourceReadUnavailable(
                    "upstream_error", code=error.code, summary="未能取得资料代答。",
                ) from None
            current = await personal_store.chat_materials(
                principal, material.agent_id, label=label,
                version=material.version, with_body=False,
            )
            if not any(
                (item.grant_id, item.version, item.digest)
                == (material.grant_id, material.version, material.digest) for item in current
            ):
                raise SourceReadUnavailable(
                    "permission_denied", code="personal_agent_grant_changed",
                    summary="查询期间资料授权已失效。",
                )
            data["answer"] = answer
        return SourceReadView(
            summary=(
                str(data["answer"]) if "answer" in data
                else f"当前有效的资料授权匹配 {len(rows[:30])} 条"
            ),
            data=data, scope={"kind": "current_material_grant"},
            coverage=SourceCoverage(
                returned_count=len(rows[:30]), has_more=len(rows) > 30,
                has_more_basis="bounded_grant_list",
            ),
        )

    async def read_fixed_document(
        principal: Principal, args: dict[str, Any], context: dict[str, Any]
    ) -> SourceReadView:
        if document_qa is None:
            raise SourceReadUnavailable("not_configured")
        tenant, user = principal.org_ctx.tenant_id, principal.ai_user_id
        if not document_qa.permits(tenant_id=tenant, ai_user_id=user):
            raise SourceReadUnavailable(
                "permission_denied", code="document_scope_denied",
                summary="本登录未获准读取固定资料。",
            )
        result = await document_qa.answer(
            question=args["question"],
            tenant_id=tenant,
            ai_user_id=user,
            deadline=asyncio.get_running_loop().time() + 35,
            trace_id=context["trace_id"],
        )
        if result.outcome == "failed":
            raise SourceReadUnavailable(
                "timeout" if result.error_code == "adapter_timeout" else "upstream_error",
                code=result.reason,
                summary=result.message,
            )
        return SourceReadView(
            summary=result.message,
            data={
                "answer": result.message,
                "version": result.version,
                "outcome": result.outcome,
                "citations": list(result.verbatim),
            },
            scope={"kind": "authorized_document"},
        )

    user_preferences = PostgreSQLUserPreferencesStore(session_factory)
    platform_chat = PlatformChatReads(
        work=work_object_service,
        profile=user_profile,
        credentials=credential_binding_service,
        entries=system_entry_service,
        directory=directory_sync_state,
        directory_max_age=settings.organization_directory_max_age_s,
        leaders=leader_roster_admin_service,
        history=chat_history,
        memory=user_memories,
        preferences=user_preferences,
        files=file_artifacts,
        jobs=background_jobs,
        memos=desk_memo_store,
        knowledge=basic_knowledge,
        knowledge_base=knowledge_base,
        fixed_document=read_fixed_document,
        skills=user_skills,
        deliveries=im_deliveries,
        material_answer=read_personal_material,
        desk_erp=desk_erp,
    )
    mcp_service = McpApiService(
        OAuthConnections(
            mcp_profiles,
            mcp_store,
            BoundedOAuthHttp(tls_contexts=oauth_tls_contexts),
            session_revocations,
            fixed_read or mcp_identity_policy or PendingIdentityPolicy(),
            cancel_authorization=mcp_store.cancel_authorization,
            authorization_probe=(fixed_read.probe_authorization if fixed_read else None),
            issuer_parameter_supported=(
                {
                    fixed_read.service.service_config_id: (
                        fixed_read.approval.issuer_parameter_supported
                    )
                }
                if fixed_read
                else None
            ),
            authorization_allowed=(
                lambda profile, session: fixed_read.permits_authorization(profile, session)
            )
            if fixed_read is not None
            else (
                lambda profile, session: (
                    profile.service_config_id != FIXED_READ_SERVICE_CONFIG_ID
                )
            ),
            # One lock and one attempt record, both owned by fixed_read.
            authorization_lock=fixed_read.authorization_lock if fixed_read else None,
            claim_authorization_attempt=(
                fixed_read.claim_authorization_attempt if fixed_read else None
            ),
            authorization_transaction_attempt=(
                fixed_read.authorization_transaction_attempt if fixed_read else None
            ),
        ),
        governed_operations,
        WorkflowEngineAdapter(workflow_engine),
        bind_authorization_owner=(
            partial(
                fixed_read.bind_authorization_owner,
                revocations=session_revocations,
                store=mcp_store,
            )
            if fixed_read is not None
            else None
        ),
        complete_authorization_owner=(
            partial(
                fixed_read.complete_authorization_owner,
                store=mcp_store,
                revocations=session_revocations,
            )
            if fixed_read is not None
            else None
        ),
    )
    gateway.install_local_reads(DeskChatReadAdapter(
        oa=desk_oa, zhyw=desk_zhyw, menjin=desk_menjin, u8=desk_u8, zhzx=desk_zhzx,
        tijian=desk_tijian,
        memos=desk_memo_store, work=partial(query_desk_work, work_object_service),
        applications=read_applications,
        additional={
            **platform_chat.handlers(),
            **communication_chat.handlers(),
            **McpChatReads(mcp_service).handlers(),
        },
    ))
    return ProductionComponents(
        personal_agents=personal_agents,
        ai_schedules=AIScheduleService(
            PostgreSQLAIScheduleStore(
                session_factory, settings.im_delivery if im_deliveries is not None else None,
            ),
            skills=AIScheduleSkillOptions(user_skills) if user_skills is not None else None,
            zhzx_available=desk_zhzx is not None,
            credential_marker=has_credential_marker,
        ),
        im_deliveries=im_deliveries,
        close_im_deliveries=delivery_client.aclose if delivery_client is not None else None,
        agentscope_runtime=agentscope_runtime,
        browser_gateway=gateway,
        browser_session_factory=session_factory,
        browser_capability_registry=capability_registry,
        browser_policy=policy_guard,
        browser_sessions=session_store,
        browser_trace=resolved_trace_port,
        browser_llm_provider=resolved_llm,
        browser_structured_output=resolved_structured_output,
        browser_intent_model=settings.llm_model,
        install_browser_handoff=install_browser_handoff,
        browser_credential_store=credential_store,
        mcp_service=mcp_service,
        validate_workflows=validate_workflows,
        runtime=runtime,
        admin_registry_service=admin_registry_service,
        work_object_service=work_object_service,
        work_object_series_service=work_series_service,
        work_object_series_scheduler=work_series_scheduler,
        leader_roster_admin_service=leader_roster_admin_service,
        credential_binding_service=credential_binding_service,
        system_entry_service=system_entry_service,
        desk_oa=desk_oa,
        desk_zhyw=desk_zhyw,
        desk_u8=desk_u8,
        desk_menjin=desk_menjin,
        desk_zhzx=desk_zhzx,
        desk_erp=desk_erp,
        desk_tijian=desk_tijian,
        chat_progress=chat_progress,
        chat_continuations=chat_continuations,
        platform_chat=platform_chat,
        close_system_entry=close_system_entry,
        credential_polling_job_queue=credential_polling_job_queue,
        credential_polling_scheduler=credential_polling_scheduler,
        authentication=resolved_authentication,
        session_tokens=session_tokens,
        session_revocations=session_revocations,
        session_binder=session_binder,
        session_cookie_ttl_seconds=settings.session_cookie_ttl_seconds,
        principal_role_reader=principal_role_reader,
        health_timeout_seconds=settings.health_timeout_seconds,
        health_checks=resolved_health_checks,
        organization_directory_scheduler=directory_scheduler,
        diagnostic_checks=dict(readonly_checks.diagnostics),
        user_profile=user_profile,
        user_preferences=user_preferences,
        desk_memos=desk_memo_store,
        user_skills=user_skills,
        chat_history=chat_history,
        user_memories=user_memories,
        background_jobs=background_jobs,
        file_artifacts=file_artifacts,
        sheet_workbench=sheet_workbench,
        im_context=im_context,
        im_client=im_client,
        emobile=emobile,
    )


__all__ = (
    "ProductionComponents",
    "build_agentscope_runtime_stack",
    "build_authentication_port",
    "build_admin_registry_service",
    "build_credential_store",
    "build_oa_read_adapter",
    "build_oa_session_keeper",
    "build_production_components",
    "build_principal_role_reader",
    "build_runtime",
    "build_session_binder",
    "build_session_token_port",
    "build_user_profile_port",
    "build_trace_port",
    "build_trace_query",
)
