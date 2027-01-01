import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from typing import AsyncIterator, Literal

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.middleware.base import RequestResponseEndpoint

from app.admin.d_form import AdminDFormManagementService
from app.admin.leader_roster import AdminLeaderRosterService
from app.admin.registry import AdminRegistryService
from app.ai_schedules.service import AIScheduleService
from app.api.v1.admin import make_router as make_admin_router
from app.api.v1.ai_schedules import make_ai_schedules_router
from app.api.v1.auth import (
    PrincipalRoleLister,
    make_require_principal,
    make_require_session,
)
from app.api.v1.auth import (
    make_router as make_auth_router,
)
from app.api.v1.background_jobs import make_router as make_background_jobs_router
from app.api.v1.browser_runs import make_router as make_browser_runs_router
from app.api.v1.browser_screen import make_router as make_browser_screen_router
from app.api.v1.conversations import make_router as make_conversations_router
from app.api.v1.credential_bindings import CredentialBindingService
from app.api.v1.credential_bindings import make_router as make_credential_binding_router
from app.api.v1.csrf import (
    make_csrf_protected_principal,
    make_require_csrf,
)
from app.api.v1.desk import DESK_RESPONSE_HEADERS
from app.api.v1.desk import make_router as make_desk_router
from app.api.v1.file_artifacts import make_router as make_file_artifacts_router
from app.api.v1.health import HealthCheck
from app.api.v1.health import make_router as make_health_router
from app.api.v1.im_client import make_router as make_im_client_router
from app.api.v1.im_context import make_router as make_im_context_router
from app.api.v1.im_deliveries import make_router as make_im_deliveries_router
from app.api.v1.im_inbound import make_router as make_im_inbound_router
from app.api.v1.mcp import McpApiService
from app.api.v1.mcp import make_router as make_mcp_router
from app.api.v1.me import make_router as make_me_router
from app.api.v1.memories import make_router as make_memories_router
from app.api.v1.my_skills import make_router as make_my_skills_router
from app.api.v1.personal_agents import make_router as make_personal_agents_router
from app.api.v1.runtime import make_router as make_runtime_router
from app.api.v1.shared_skills import make_router as make_shared_skills_router
from app.api.v1.system_entry import make_router as make_system_entry_router
from app.api.v1.user_preferences import make_router as make_user_preferences_router
from app.api.v1.work_object_series import make_router as make_work_object_series_router
from app.api.v1.work_objects import WorkObjectService
from app.api.v1.work_objects import make_router as make_work_object_router
from app.background_jobs import BackgroundJobService
from app.browser_skill.supervisor import BrowserWorkerSupervisor
from app.chat_sources import SourceContinuationPort
from app.composition import ProductionComponents, build_production_components
from app.config import ProductionSettings
from app.credential_polling import CredentialPollingScheduler
from app.emobile import EMobileService
from app.file_artifacts import FileArtifactService
from app.im_client import IMClientService
from app.im_context import IMContextService
from app.im_deliveries import IMDeliveryService
from app.infra.adapters.browser.adapter import BrowserCapabilityAdapter
from app.infra.browser.composition import BrowserVerticalComponents
from app.infra.browser.d_form_bootstrap import DFormManagement
from app.infra.browser.d_form_installation import (
    DFormInstallationDependencies,
    build_d_form_installation,
)
from app.infra.browser.local_installation import (
    LocalBrowserInstallationDependencies,
    build_production_browser_vertical,
)
from app.infra.browser.multi_installation import BrowserVerticalCollection
from app.infra.chat_progress import ChatProgressStore
from app.infra.persistence.browser.chat_handoff import PostgreSQLBrowserIntentHandoff
from app.mcp.models import McpFailure
from app.organization_directory_sync import OrganizationDirectoryScheduler
from app.personal_agents import PersonalAgentService
from app.ports.auth import (
    AuthenticationPort,
    Principal,
    SessionRevocationStorePort,
    SessionTokenPort,
)
from app.ports.browser_chat import (
    BrowserChatError,
    BrowserChatPort,
    BrowserRunAccessPort,
    BrowserSubmissionPort,
)
from app.ports.browser_fill_stop import DFormManagementPort
from app.ports.browser_gateway import BrowserGatewayRegistration
from app.ports.browser_screen import BrowserScreenPort
from app.ports.conversation_history import ConversationHistoryPort
from app.ports.desk import DeskOAReaderPort, DeskU8ReaderPort, DeskZhywReaderPort
from app.ports.desk_erp import DeskErpReaderPort
from app.ports.desk_memos import DeskMemoStorePort
from app.ports.desk_menjin import DeskMenjinReaderPort
from app.ports.desk_tijian import DeskTijianReaderPort
from app.ports.desk_zhzx import DeskZhzxReaderPort
from app.ports.runtime import RuntimePort
from app.ports.user_memories import UserMemoryStore
from app.ports.user_preferences import UserPreferencesPort
from app.ports.user_profile import UserProfilePort
from app.sheet_workbench.service import SheetWorkbench
from app.system_entry.service import SystemEntryService
from app.user_skills.service import UserSkillService
from app.work_dispatch.desk_summary import query_desk_work
from app.work_dispatch.recurrence import WorkObjectSeriesScheduler, WorkObjectSeriesService

_EMPTY_CSRF_ALLOWED_ORIGINS: frozenset[str] = frozenset()
_DESK_PREFIX = "/api/v1/desk"


def _response_headers(request: Request) -> dict[str, str]:
    path = request.scope["path"]
    root_path = request.scope.get("root_path", "")
    if root_path and path.startswith(f"{root_path}/"):
        path = path.removeprefix(root_path)
    if path == _DESK_PREFIX or path.startswith(f"{_DESK_PREFIX}/"):
        return DESK_RESPONSE_HEADERS
    if any(
        path == prefix or path.startswith(f"{prefix}/")
        for prefix in ("/api/v1/my-skills", "/api/v1/shared-skills")
    ):
        return {"Cache-Control": "no-store"}
    return {}


def create_app(
    runtime: RuntimePort | None = None,
    admin_registry_service: AdminRegistryService | None = None,
    work_object_service: WorkObjectService | None = None,
    credential_binding_service: CredentialBindingService | None = None,
    *,
    decision_engine: Literal["legacy_sqa", "v2"] = "legacy_sqa",
    hard_readonly_experiment: bool = False,
    desk_oa: DeskOAReaderPort | None = None,
    desk_zhyw: DeskZhywReaderPort | None = None,
    desk_u8: DeskU8ReaderPort | None = None,
    desk_memos: DeskMemoStorePort | None = None,
    desk_menjin: DeskMenjinReaderPort | None = None,
    desk_zhzx: DeskZhzxReaderPort | None = None,
    desk_erp: DeskErpReaderPort | None = None,
    desk_tijian: DeskTijianReaderPort | None = None,
    system_entry_service: SystemEntryService | None = None,
    close_system_entry: Callable[[], Awaitable[None]] | None = None,
    user_profile: UserProfilePort | None = None,
    user_preferences: UserPreferencesPort | None = None,
    user_skills: UserSkillService | None = None,
    ai_schedules: AIScheduleService | None = None,
    chat_history: ConversationHistoryPort | None = None,
    chat_progress: ChatProgressStore | None = None,
    chat_continuations: SourceContinuationPort | None = None,
    user_memories: UserMemoryStore | None = None,
    authentication: AuthenticationPort | None = None,
    session_tokens: SessionTokenPort | None = None,
    session_revocations: SessionRevocationStorePort | None = None,
    session_binder: Callable[[Principal, str], str] | None = None,
    session_cookie_ttl_seconds: int | None = None,
    session_cookie_secure: bool = True,
    session_role_lister: PrincipalRoleLister | None = None,
    session_restore_scope: Callable[[Principal], str] | None = None,
    csrf_allowed_origins: frozenset[str] = _EMPTY_CSRF_ALLOWED_ORIGINS,
    health_checks: dict[str, HealthCheck] | None = None,
    health_timeout_seconds: float = 5.0,
    credential_polling_scheduler: CredentialPollingScheduler | None = None,
    organization_directory_scheduler: OrganizationDirectoryScheduler | None = None,
    work_object_series_service: WorkObjectSeriesService | None = None,
    work_object_series_scheduler: WorkObjectSeriesScheduler | None = None,
    leader_roster_admin: AdminLeaderRosterService | None = None,
    diagnostic_checks: dict[str, HealthCheck] | None = None,
    validate_workflows: Callable[[], Awaitable[None]] | None = None,
    mcp_service: McpApiService | None = None,
    browser_chat: BrowserChatPort | None = None,
    browser_run_access: BrowserRunAccessPort | None = None,
    browser_worker_supervisor: BrowserWorkerSupervisor | None = None,
    browser_submission: BrowserSubmissionPort | None = None,
    browser_management: DFormManagementPort | None = None,
    browser_screen: BrowserScreenPort | None = None,
    background_sync_disabled_receipt: bool = False,
    directory_sync_enabled: bool = False,
    d_form_execution_without_sync: bool = False,
    background_job_service: BackgroundJobService | None = None,
    file_artifact_service: FileArtifactService | None = None,
    sheet_workbench: SheetWorkbench | None = None,
    im_delivery_service: IMDeliveryService | None = None,
    personal_agent_service: PersonalAgentService | None = None,
    close_im_deliveries: Callable[[], Awaitable[None]] | None = None,
    im_context: IMContextService | None = None,
    im_client: IMClientService | None = None,
    emobile: EMobileService | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_application: FastAPI) -> AsyncIterator[None]:
        credential_started = organization_started = browser_started = series_started = False
        try:
            if d_form_execution_without_sync and not background_sync_disabled_receipt:
                raise RuntimeError("browser_d_form_execution_without_sync_invalid")
            if background_sync_disabled_receipt:
                worker_valid = (
                    type(browser_worker_supervisor) is BrowserWorkerSupervisor
                    if d_form_execution_without_sync else browser_worker_supervisor is None
                )
                if (credential_polling_scheduler is not None
                        or (organization_directory_scheduler is not None) != directory_sync_enabled
                        or not worker_valid
                        or validate_workflows is None):
                    raise RuntimeError("browser_background_sync_installation_invalid")
                print(json.dumps({
                    "event": ("d_form_execution_without_sync" if d_form_execution_without_sync
                              else "background_sync_disabled"),
                    "credential_polling": "not_installed",
                    "organization_directory": (
                        "installed" if organization_directory_scheduler is not None
                        else "not_installed"
                    ),
                    "browser_worker": ("installed" if d_form_execution_without_sync
                                       else "not_installed"),
                }), flush=True)
            if validate_workflows is not None:
                await validate_workflows()
            if credential_polling_scheduler is not None:
                await credential_polling_scheduler.start()
                credential_started = True
            if organization_directory_scheduler is not None:
                await organization_directory_scheduler.start()
                organization_started = True
            if work_object_series_scheduler is not None:
                work_object_series_scheduler.start()
                series_started = True
            if browser_worker_supervisor is not None:
                await browser_worker_supervisor.start()
                browser_started = True
            if background_sync_disabled_receipt:
                print(json.dumps({
                    "event": "lifecycle_ready", "workflow_validation": "passed",
                    **({"mode": "d_form_execution_without_sync", "browser_worker": "started"}
                       if d_form_execution_without_sync else {}),
                }), flush=True)
            yield
        finally:
            try:
                try:
                    if series_started and work_object_series_scheduler is not None:
                        await work_object_series_scheduler.stop()
                finally:
                    try:
                        # Viewers and observer drivers end before Run workers stop.
                        if browser_screen is not None:
                            await browser_screen.aclose()
                    finally:
                        if browser_started and browser_worker_supervisor is not None:
                            await browser_worker_supervisor.stop()
            finally:
                try:
                    if organization_started and organization_directory_scheduler is not None:
                        await organization_directory_scheduler.stop()
                finally:
                    try:
                        if credential_started and credential_polling_scheduler is not None:
                            await credential_polling_scheduler.stop()
                    finally:
                        try:
                            if close_im_deliveries is not None:
                                await close_im_deliveries()
                        finally:
                            try:
                                if im_client is not None:
                                    await im_client.aclose()
                            finally:
                                try:
                                    if emobile is not None:
                                        await emobile.aclose()
                                finally:
                                    if close_system_entry is not None:
                                        await close_system_entry()

    application = FastAPI(title="EternalAI", version="0.1.0", lifespan=lifespan)

    @application.middleware("http")
    async def private_response_headers(
        request: Request, call_next: RequestResponseEndpoint,
    ) -> Response:
        response = await call_next(request)
        response.headers.update(_response_headers(request))
        return response

    @application.exception_handler(500)
    async def server_error(request: Request, _exc: Exception) -> Response:
        # Starlette renders unhandled 500s outside user middleware.
        return PlainTextResponse(
            "Internal Server Error", status_code=500, headers=_response_headers(request),
        )

    @application.exception_handler(BrowserChatError)
    async def browser_chat_failure_handler(
        _request: object,
        exc: BrowserChatError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={"detail": {"code": exc.code, "message": "Browser request is unavailable."}},
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )

    @application.exception_handler(McpFailure)
    async def mcp_failure_handler(_request: object, _exc: McpFailure) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"detail": {"code": "mcp_action_unavailable"}},
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    require_principal = make_require_principal(session_tokens, session_revocations)
    require_csrf = make_require_csrf(csrf_allowed_origins)
    csrf_protected_principal = make_csrf_protected_principal(
        require_principal,
        require_csrf,
    )
    application.include_router(
        make_mcp_router(mcp_service, csrf_protected_principal), prefix="/api/v1/mcp"
    )
    application.include_router(
        make_desk_router(
            desk_oa,
            csrf_protected_principal,
            desk_zhyw=desk_zhyw,
            desk_u8=desk_u8,
            desk_memos=desk_memos,
            desk_menjin=desk_menjin,
            desk_zhzx=desk_zhzx,
            desk_erp=desk_erp,
            desk_tijian=desk_tijian,
            desk_work=partial(query_desk_work, work_object_service)
            if work_object_service
            else None,
        ),
        prefix=_DESK_PREFIX,
    )
    resolved_diagnostics = dict(diagnostic_checks or {})
    if background_job_service is not None:
        # Diagnostic only: a stopped worker never makes the API unhealthy.
        resolved_diagnostics["background_worker"] = background_job_service.worker_alive
    application.include_router(
        make_health_router(
            health_checks,
            timeout_seconds=health_timeout_seconds,
            diagnostic_checks=resolved_diagnostics,
        ),
        prefix="/api/v1",
    )
    application.include_router(
        make_background_jobs_router(
            background_job_service, csrf_protected_principal, session_binder=session_binder
        ),
        prefix="/api/v1/background-jobs",
    )
    application.include_router(
        make_file_artifacts_router(
            file_artifact_service, csrf_protected_principal, session_binder=session_binder
        ),
        prefix="/api/v1/file-artifacts",
    )
    application.include_router(
        make_im_deliveries_router(im_delivery_service, csrf_protected_principal),
        prefix="/api/v1/im-deliveries",
    )
    application.include_router(
        make_ai_schedules_router(ai_schedules, csrf_protected_principal),
        prefix="/api/v1/ai-schedules",
    )
    application.include_router(
        make_personal_agents_router(personal_agent_service, csrf_protected_principal),
        prefix="/api/v1/personal-agents",
    )
    application.include_router(
        make_im_inbound_router(personal_agent_service), prefix="/api/v1/im-inbound",
    )
    application.include_router(
        make_auth_router(
            authentication,
            session_tokens,
            require_csrf=require_csrf,
            session_revocations=session_revocations,
            session_cookie_ttl_seconds=session_cookie_ttl_seconds,
            session_cookie_secure=session_cookie_secure,
            role_lister=session_role_lister,
        ),
        prefix="/api/v1/auth",
    )
    application.include_router(
        make_runtime_router(
            runtime,
            csrf_protected_principal,
            session_binder,
            browser_chat=browser_chat,
            im_context=im_context,
            chat_attachments=file_artifact_service,
            chat_history=chat_history,
            session_revocations=session_revocations,
            sheet_workbench=sheet_workbench,
            decision_engine=decision_engine,
            hard_readonly_experiment=hard_readonly_experiment,
            dedicated_probe=getattr(runtime, "dedicated_probe", None),
            chat_progress=chat_progress,
            chat_continuations=chat_continuations,
            desk_memos=desk_memos,
            user_skills=user_skills,
        ),
        prefix="/api/v1/runtime",
    )
    application.include_router(
        make_im_context_router(im_context, csrf_protected_principal, session_binder),
        prefix="/api/v1/im-context",
    )
    application.include_router(
        make_im_client_router(im_client, csrf_protected_principal, emobile=emobile),
        prefix="/api/v1/im-client",
    )
    application.include_router(
        make_browser_runs_router(
            browser_run_access if browser_run_access is not None else browser_chat,
            csrf_protected_principal,
            session_binder,
            submission=browser_submission,
        ),
        prefix="/api/v1",
    )
    application.include_router(
        make_browser_screen_router(
            browser_screen,
            make_require_session(session_tokens, session_revocations),
            session_binder,
            csrf_allowed_origins,
        ),
        prefix="/api/v1",
    )
    admin_d_form_management = (
        AdminDFormManagementService(browser_management)
        if browser_management is not None else None
    )
    application.include_router(
        make_admin_router(
            admin_registry_service, csrf_protected_principal,
            d_form_management=admin_d_form_management,
            leader_roster=leader_roster_admin,
        ),
        prefix="/api/v1/admin",
    )
    application.include_router(
        make_work_object_router(work_object_service, csrf_protected_principal),
        prefix="/api/v1/work-objects",
    )
    application.include_router(
        make_work_object_series_router(work_object_series_service, csrf_protected_principal),
        prefix="/api/v1/work-object-series",
    )
    application.include_router(
        make_me_router(
            user_profile,
            csrf_protected_principal,
            browser_chat=browser_chat,
            restore_scope=session_restore_scope,
        ),
        prefix="/api/v1/me",
    )
    application.include_router(
        make_user_preferences_router(
            user_preferences, csrf_protected_principal, restore_scope=session_restore_scope,
        ),
        prefix="/api/v1/preferences",
    )
    application.include_router(
        make_my_skills_router(
            user_skills, csrf_protected_principal, session_binder=session_binder,
            session_revocations=session_revocations,
        ),
        prefix="/api/v1/my-skills",
    )
    application.include_router(
        make_shared_skills_router(
            user_skills, csrf_protected_principal, admin=admin_registry_service,
            user_profile=user_profile, session_binder=session_binder,
            session_revocations=session_revocations,
        ),
        prefix="/api/v1",
    )
    application.include_router(
        make_conversations_router(
            chat_history, csrf_protected_principal, session_binder, sheet_workbench
        ),
        prefix="/api/v1/conversations",
    )
    application.include_router(
        make_memories_router(user_memories, csrf_protected_principal),
        prefix="/api/v1/memories",
    )
    application.include_router(
        make_credential_binding_router(
            credential_binding_service,
            csrf_protected_principal,
        ),
        prefix="/api/v1/credential-bindings",
    )
    application.include_router(
        make_system_entry_router(
            system_entry_service, csrf_protected_principal, restore_scope=session_restore_scope,
        ),
        prefix="/api/v1/system-entry",
    )
    return application


def create_production_app(
    settings: ProductionSettings | None = None,
    *,
    browser_vertical: BrowserVerticalComponents | BrowserVerticalCollection | None = None,
    browser_installation: Callable[
        [ProductionComponents],
        LocalBrowserInstallationDependencies
        | tuple[LocalBrowserInstallationDependencies, ...]
        | DFormInstallationDependencies,
    ]
    | None = None,
    production_components: ProductionComponents | None = None,
    browser_gateway_registration: BrowserGatewayRegistration | None = None,
    browser_management: DFormManagement | None = None,
    background_sync_enabled: bool = True,
    organization_directory_sync_enabled: bool | None = None,
    d_form_execution_without_sync: bool = False,
    _application_factory: Callable[..., FastAPI] | None = None,
    _local_vertical_builder: Callable[..., BrowserVerticalComponents | BrowserVerticalCollection]
    | None = None,
    _component_builder: Callable[[ProductionSettings], ProductionComponents] | None = None,
) -> FastAPI:
    """Create the fail-fast production application with no optional dependency gaps."""

    directory_sync_enabled = (
        background_sync_enabled
        if organization_directory_sync_enabled is None
        else organization_directory_sync_enabled
    )
    if d_form_execution_without_sync and (
        background_sync_enabled or settings is None
        or browser_vertical is not None or browser_installation is None
        or type(production_components) is not ProductionComponents
    ):
        raise RuntimeError("browser_d_form_execution_without_sync_invalid")
    resolved_settings = ProductionSettings.from_environment() if settings is None else settings
    if (
        resolved_settings.browser.enabled
        and browser_vertical is None
        and browser_installation is None
        and browser_management is None
    ):
        raise RuntimeError("browser_vertical_installation_required")
    if (
        browser_vertical is not None or browser_installation is not None
    ) and not resolved_settings.browser.enabled:
        raise RuntimeError("browser_vertical_enablement_required")
    if browser_vertical is not None and browser_installation is not None:
        raise RuntimeError("browser_vertical_installation_ambiguous")
    absolute_ttl = resolved_settings.session_absolute_ttl_seconds
    logging.getLogger("uvicorn.error.auth_session").info(
        "auth_session_config idle_ttl_s=%s absolute_ttl_s=%s renew_min_interval_s=%s",
        resolved_settings.session_cookie_ttl_seconds,
        "off" if absolute_ttl is None else absolute_ttl,
        resolved_settings.session_renew_min_interval_seconds,
    )
    if not resolved_settings.session_cookie_secure:
        logging.getLogger(__name__).warning(
            "session_cookie_secure_disabled key=%s",
            "SESSION_COOKIE_SECURE",
        )
    component_builder = (
        build_production_components if _component_builder is None else _component_builder
    )
    components = (
        component_builder(resolved_settings)
        if production_components is None
        else production_components
    )
    if browser_management is not None and (
        browser_management.components is not components
        or browser_management.loaded.settings is not resolved_settings
        or not resolved_settings.browser.enabled
    ):
        raise RuntimeError("browser_production_authority_mismatch")
    if isinstance(browser_vertical, BrowserVerticalCollection) or (
        browser_vertical is not None and browser_vertical._seed.source_kind == "registered_site"
    ):
        raise RuntimeError("browser_production_installation_required")
    # Trusted D category candidates; only the AgentScope runtime consumes them.
    d_form_category_options: tuple[str, ...] | None = None
    if browser_installation is not None:
        supplied = browser_installation(components)
        if (d_form_execution_without_sync
                and type(supplied) is not DFormInstallationDependencies):
            raise RuntimeError("browser_d_form_execution_without_sync_invalid")
        if isinstance(supplied, DFormInstallationDependencies):
            if (
                supplied.session_factory is not components.browser_session_factory
                or supplied.capability_registry is not components.browser_capability_registry
                or supplied.session_binder is not components.session_binder
                or supplied.policy is not components.browser_policy
                or supplied.sessions is not components.browser_sessions
                or supplied.trace is not components.browser_trace
                or components.browser_intent_model != resolved_settings.llm_model
            ):
                raise RuntimeError("browser_production_authority_mismatch")
            browser_vertical = build_d_form_installation(supplied)
            d_form_category_options = supplied.category_options
            if browser_management is not None:
                browser_management.install_vertical(browser_vertical)
            if browser_gateway_registration is None:
                seed = browser_vertical._seed
                browser_gateway_registration = BrowserGatewayRegistration(
                    tenant_id=supplied.binding.tenant_id,
                    user_id=supplied.binding.ai_user_id,
                    capability_id=seed.capability.capability_id,
                    capability_version=seed.capability.version,
                    skill_id=seed.skill.skill_id,
                    skill_version=seed.skill.version,
                    source_kind="registered_site",
                    effect="fill_stop",
                )
        else:
            builder = (
                build_production_browser_vertical
                if _local_vertical_builder is None
                else _local_vertical_builder
            )
            browser_vertical = builder(components, resolved_settings, supplied)
    if browser_gateway_registration is not None:
        registered = browser_gateway_registration
        if (
            not isinstance(browser_vertical, BrowserVerticalComponents)
            or browser_vertical._seed.source_kind != registered.source_kind
            or (
                registered.effect == "read_only"
                and (
                    browser_vertical._seed.effect != "read_only"
                    or browser_vertical._seed.execution_mode != "browser_async_v1"
                )
            )
            or (
                registered.effect == "fill_stop"
                and (
                    browser_vertical._seed.effect != "controlled_write"
                    or browser_vertical._seed.execution_mode != "d_form_fill_stop_v1"
                )
            )
            or browser_vertical._tenant_id != registered.tenant_id
            or browser_vertical._seed.capability.target_system != "oa"
            or browser_vertical._seed.capability.capability_id != registered.capability_id
            or browser_vertical._seed.capability.version != registered.capability_version
            or browser_vertical._seed.skill.skill_id != registered.skill_id
            or browser_vertical._seed.skill.version != registered.skill_version
            or browser_vertical.chat is None
            or components.browser_gateway is None
        ):
            raise RuntimeError("browser_gateway_installation_invalid")
        components.browser_gateway.install_browser_dispatch(
            registered,
            BrowserCapabilityAdapter(registered, browser_vertical.submission),
        )
        components.install_browser_handoff(
            PostgreSQLBrowserIntentHandoff(components.browser_session_factory),
            browser_vertical.submission,
            registration=registered,
            configured_d_form_model=resolved_settings.llm_model,
            d_form_category_options=(
                d_form_category_options if registered.effect == "fill_stop" else None
            ),
        )
    browser_supervisor = None
    if (
        isinstance(browser_vertical, BrowserVerticalComponents)
        and browser_vertical._seed.execution_mode == "d_form_fill_stop_v1"
    ):
        # The existing supervisor is the sole application execution loop.
        browser_supervisor = BrowserWorkerSupervisor(
            browser_vertical.run_business_ready,
            cleanup_ready=browser_vertical.cleanup_ready,
            start_resources=browser_vertical.start_resources,
            stop_resources=browser_vertical.stop_resources,
        )
    if (d_form_execution_without_sync
            and type(browser_supervisor) is not BrowserWorkerSupervisor):
        raise RuntimeError("browser_d_form_execution_without_sync_invalid")
    if (
        getattr(resolved_settings, "hard_readonly_experiment", False)
        and resolved_settings.runtime_engine != "agentscope"
    ):
        raise RuntimeError("hard_readonly_requires_agentscope")
    runtime: RuntimePort = components.runtime
    if resolved_settings.runtime_engine == "agentscope":
        if components.agentscope_runtime is None:
            raise RuntimeError("runtime_engine_installation_invalid")
        runtime = components.agentscope_runtime
    if components.platform_chat is not None and browser_vertical is not None:
        components.platform_chat.browser = browser_vertical.submission
    logging.getLogger("uvicorn.error.runtime").info(
        "runtime_engine_selected engine=%s decision_config=%s trace_l2_enabled=%s "
        "approved_llm_endpoints=%d",
        resolved_settings.runtime_engine,
        getattr(resolved_settings, "chat_decision_engine", "legacy_sqa"),
        getattr(resolved_settings, "trace_l2_enabled", False),
        len(getattr(resolved_settings, "llm_approved_endpoints", ())),
    )
    application_factory = create_app if _application_factory is None else _application_factory
    return application_factory(
        runtime=runtime,
        decision_engine=getattr(resolved_settings, "chat_decision_engine", "legacy_sqa"),
        hard_readonly_experiment=getattr(resolved_settings, "hard_readonly_experiment", False),
        admin_registry_service=components.admin_registry_service,
        work_object_service=components.work_object_service,
        work_object_series_service=components.work_object_series_service,
        leader_roster_admin=components.leader_roster_admin_service,
        work_object_series_scheduler=(
            components.work_object_series_scheduler if background_sync_enabled else None
        ),
        credential_binding_service=components.credential_binding_service,
        system_entry_service=components.system_entry_service,
        desk_oa=components.desk_oa,
        desk_zhyw=components.desk_zhyw,
        desk_u8=components.desk_u8,
        desk_memos=components.desk_memos,
        chat_progress=components.chat_progress,
        chat_continuations=components.chat_continuations,
        desk_menjin=components.desk_menjin,
        desk_zhzx=components.desk_zhzx,
        desk_erp=components.desk_erp,
        desk_tijian=components.desk_tijian,
        close_system_entry=components.close_system_entry,
        user_profile=components.user_profile,
        user_preferences=components.user_preferences,
        user_skills=components.user_skills,
        ai_schedules=components.ai_schedules,
        chat_history=components.chat_history,
        user_memories=components.user_memories,
        authentication=components.authentication,
        session_tokens=components.session_tokens,
        session_revocations=components.session_revocations,
        session_binder=components.session_binder.bind,
        session_cookie_ttl_seconds=components.session_cookie_ttl_seconds,
        session_cookie_secure=resolved_settings.session_cookie_secure,
        session_role_lister=components.principal_role_reader.list_roles,
        session_restore_scope=components.session_binder.restore_scope,
        csrf_allowed_origins=resolved_settings.csrf_allowed_origins,
        health_checks=dict(components.health_checks),
        health_timeout_seconds=components.health_timeout_seconds,
        credential_polling_scheduler=(
            components.credential_polling_scheduler if background_sync_enabled else None
        ),
        organization_directory_scheduler=(
            components.organization_directory_scheduler if directory_sync_enabled else None
        ),
        diagnostic_checks=dict(components.diagnostic_checks),
        validate_workflows=components.validate_workflows,
        mcp_service=components.mcp_service,
        browser_chat=browser_vertical.chat if browser_vertical is not None else None,
        browser_run_access=(browser_vertical.submission if browser_vertical is not None else None),
        browser_submission=(browser_vertical.submission if browser_vertical is not None else None),
        browser_worker_supervisor=browser_supervisor,
        browser_management=browser_management,
        browser_screen=(
            browser_vertical.screen
            if isinstance(browser_vertical, BrowserVerticalComponents)
            else None
        ),
        background_job_service=components.background_jobs,
        file_artifact_service=components.file_artifacts,
        sheet_workbench=getattr(components, "sheet_workbench", None),
        im_delivery_service=components.im_deliveries,
        close_im_deliveries=components.close_im_deliveries,
        im_context=components.im_context,
        im_client=components.im_client,
        emobile=components.emobile,
        personal_agent_service=components.personal_agents,
        **({"background_sync_disabled_receipt": True} if not background_sync_enabled else {}),
        **(
            {"directory_sync_enabled": True}
            if directory_sync_enabled and not background_sync_enabled else {}
        ),
        **({"d_form_execution_without_sync": True} if d_form_execution_without_sync else {}),
    )


__all__ = ("create_app", "create_production_app")
