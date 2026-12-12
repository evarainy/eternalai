"""Export a personal or published flow as xlsx using the claimed job owner's identity."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from time import monotonic
from typing import AbstractSet, Any

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.background_jobs import (
    JobExecution,
    JobHandler,
    JobKindSpec,
    JobOutcome,
    executed_by_worker,
    oa_binding_refusal,
)
from app.chat_sources import (
    WorkerReadScope,
    has_personal_number,
    source_retention,
    worker_exportable_local_capabilities,
    worker_read_request,
)
from app.config import WorkerSettings
from app.credential_polling import OASessionKeeper, prepare_active_oa_read
from app.infra.adapters.chat_reads import DeskChatReadAdapter, erp_chat_handlers
from app.infra.adapters.oa.factory import build_oa_read_provider_adapter
from app.infra.auth.postgresql import PostgreSQLCredentialStore, PostgreSQLPrincipalRoleReader
from app.infra.gateway.capability_gateway import CapabilityGateway
from app.infra.human_gate import PostgreSQLHumanGate
from app.infra.identity.postgresql import PostgreSQLOAIdentityMapping
from app.infra.observability.postgresql_trace import PostgreSQLTraceWriter
from app.infra.orchestration.agent_adapter import AgentOrchestrationAdapter
from app.infra.persistence.capability_registry.repository import PostgreSQLCapabilityRegistry
from app.infra.persistence.task_store.postgresql import PostgreSQLTaskStore
from app.infra.persistence.user_skills import (
    PostgreSQLSharedUserSkillStore,
    PostgreSQLUserSkillSessionStore,
    PostgreSQLUserSkillStore,
)
from app.infra.policy.minimal_policy_guard import MinimalPolicyGuard
from app.infra.sdui.response_envelope_builder import ResponseEnvelopeBuilder
from app.infra.spreadsheets.user_skill_report import (
    build_user_skill_report,
    user_skill_report_filename,
    verify_user_skill_report,
)
from app.infra.user_skills.closing import UserSkillTaskCloser
from app.ports.auth import Principal, PrincipalOrgContext
from app.ports.background_jobs import BackgroundJobError
from app.ports.capability_registry import CapabilitySpec
from app.ports.desk_erp import DeskErpReaderPort
from app.ports.desk_memos import DeskMemoStorePort
from app.ports.desk_menjin import DeskMenjinReaderPort
from app.ports.desk_tijian import DeskTijianReaderPort
from app.ports.desk_zhzx import DeskZhzxReaderPort
from app.ports.file_artifacts import XLSX_MEDIA_TYPE, ChunkWriter, FileArtifactError
from app.ports.identity_mapping import IdentityMappingPort
from app.ports.user_skills import UserSkillOwner, UserSkillSource
from app.user_skills.runner import RunContext, UserSkillRunner
from app.user_skills.service import (
    UserSkillFailure,
    UserSkillService,
    _has_credential,
    is_oa_export_query,
)
from app.workflow.engine import WorkflowEngine

USER_SKILL_REPORT_KIND = "report.user_skill_xlsx"
WORKER_RUN_SECONDS = 300.0
_LOGGER = logging.getLogger("app.jobs.user_skill_report")
_IDENTITY_STOPS = {"identity_expired", "identity_revoked", "identity_unbound"}


class UserSkillReportParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    skill_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    version: int = Field(ge=1)
    input: dict[str, JsonValue] = Field(default_factory=dict, max_length=20)
    # Preserve the canonical request and fingerprint of existing personal jobs.
    skill_source: UserSkillSource = Field(default="personal", exclude_if=lambda v: v == "personal")


def user_skill_report_kind(
    tenant_id: str,
    *,
    service: UserSkillService,
    identity_mapping: IdentityMappingPort | None = None,
    handler: JobHandler = executed_by_worker,
) -> JobKindSpec:
    async def admit(principal: Principal, session_id: str | None, params: BaseModel) -> str | None:
        assert isinstance(params, UserSkillReportParams)
        if _has_credential(params.input) or has_personal_number(params.input):
            return "background_job_params_invalid"
        if session_id is None:
            return "report_session_required"
        owner = UserSkillOwner(
            tenant_id=principal.org_ctx.tenant_id, ai_user_id=principal.ai_user_id,
        )
        refusal = await service.export_refusal(
            owner, params.skill_id, params.version, skill_source=params.skill_source,
        )
        if refusal is not None:
            return refusal
        try:
            if await service.requires_oa_binding(
                owner, params.skill_id, params.version, skill_source=params.skill_source,
            ):
                return await oa_binding_refusal(identity_mapping, principal)
        except UserSkillFailure:
            return "user_skill_changed"
        return None

    return JobKindSpec(
        name=USER_SKILL_REPORT_KIND,
        external_effect="read_only",
        parse_params=lambda raw: UserSkillReportParams.model_validate(dict(raw)),
        handler=handler,
        authorize=lambda principal: principal.org_ctx.tenant_id == tenant_id,
        admit=admit,
    )


class _WorkerQueryRegistry:
    """Read-only registry restricted to the configured worker's approved queries."""

    def __init__(
        self, registry: PostgreSQLCapabilityRegistry, *,
        exportable_local: AbstractSet[str], oa_enabled: bool,
    ) -> None:
        self._registry = registry
        self._exportable_local = exportable_local
        self._oa_enabled = oa_enabled

    async def get(self, capability_id: str) -> CapabilitySpec | None:
        spec = await self._registry.get(capability_id)
        if (
            spec is None or spec.status != "active" or spec.type != "query"
            or source_retention(spec.capability_id) != "normal"
            or not (
                capability_id in self._exportable_local
                or self._oa_enabled and spec.execution_identity == "user_delegated"
                and is_oa_export_query(spec)
            )
        ):
            return None
        return spec

    async def list(
        self,
        target_system: str | None = None,
        type: str | None = None,  # noqa: A002 - port signature
        status: str | None = None,
    ) -> list[CapabilitySpec]:
        raise BackgroundJobError("background_job_kind_invalid")

    async def create(self, capability: CapabilitySpec) -> CapabilitySpec:
        raise BackgroundJobError("background_job_kind_invalid")

    async def update(self, capability_id: str, patch: dict[str, Any]) -> CapabilitySpec:
        raise BackgroundJobError("background_job_kind_invalid")

    async def disable(self, capability_id: str) -> CapabilitySpec:
        raise BackgroundJobError("background_job_kind_invalid")


@asynccontextmanager
async def worker_skill_scope(
    owner: UserSkillOwner, session_id: str, role_reader: PostgreSQLPrincipalRoleReader,
) -> AsyncIterator[Principal]:
    roles = await role_reader.list_roles(owner.ai_user_id, tenant_id=owner.tenant_id)
    principal = Principal(
        ai_user_id=owner.ai_user_id, display_name="", roles=roles,
        org_ctx=PrincipalOrgContext(tenant_id=owner.tenant_id),
    )
    token = worker_read_request.set(WorkerReadScope(principal, session_id))
    try:
        yield principal
    finally:
        worker_read_request.reset(token)


async def worker_skill_oa_refusal(
    principal: Principal,
    identity_mapping: IdentityMappingPort,
    keeper: OASessionKeeper | None,
) -> str | None:
    if keeper is not None:
        tenant_id, ai_user_id = principal.org_ctx.tenant_id, principal.ai_user_id
        observed = await keeper.observe(tenant_id=tenant_id, ai_user_id=ai_user_id)
        if (
            observed is not None and observed.binding_state == "active"
            and observed.session_expires_at is not None
            and observed.session_expires_at <= datetime.now(UTC)
        ):
            prepared = await prepare_active_oa_read(
                keeper, tenant_id=tenant_id, ai_user_id=ai_user_id, trigger="local_expiry",
            )
            if prepared in {"rejected", "captcha_required", "browser_bound", "suspended"}:
                return "oa_session_expired"
    refusal = await oa_binding_refusal(identity_mapping, principal)
    return "oa_session_expired" if refusal == "oa_unbound" else refusal


def worker_skill_identity_error(payload: Mapping[str, Any], code: str | None) -> str | None:
    if code == "needs_binding_scope":
        return code
    if code not in _IDENTITY_STOPS:
        return None
    capability_id = payload.get("failed_capability_id", "")
    if payload.get("failed_target_system") == "oa" or capability_id in {
        "oa.list_pending_workflows", "oa.list_system_messages",
    }:
        return "oa_session_expired"
    if isinstance(capability_id, str) and capability_id.startswith("zhzx."):
        return "zhzx_credential_invalid"
    return "credential_invalid"


class UserSkillReportHandler:
    def __init__(
        self,
        service: UserSkillService,
        *,
        session_keeper: OASessionKeeper | None,
        identity_mapping: IdentityMappingPort,
        role_reader: PostgreSQLPrincipalRoleReader,
        clock: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    ) -> None:
        self._service = service
        self._keeper = session_keeper
        self._identity_mapping = identity_mapping
        self._role_reader = role_reader
        self._clock = clock

    async def __call__(self, params: BaseModel, execution: JobExecution) -> JobOutcome:
        started = monotonic()
        try:
            return await self._run(params, execution, started)
        except BackgroundJobError as error:
            _log("failed", execution, started, code=error.code)
            raise
        except asyncio.CancelledError:
            _log("failed", execution, started, code="cancelled")
            raise
        except Exception:
            _log("failed", execution, started, code="handler_failed")
            raise

    async def _run(self, params: BaseModel, execution: JobExecution, started: float) -> JobOutcome:
        assert isinstance(params, UserSkillReportParams)
        if _has_credential(params.input) or has_personal_number(params.input):
            raise BackgroundJobError("background_job_params_invalid")
        owner, outputs, job_id = execution.owner, execution.outputs, execution.job_id
        if owner is None or job_id is None or owner.session_id is None:
            raise BackgroundJobError("report_session_required")
        if outputs is None:
            raise BackgroundJobError("file_artifacts_unavailable")
        skill_owner = UserSkillOwner(tenant_id=owner.tenant_id, ai_user_id=owner.ai_user_id)
        refusal = await self._service.export_refusal(
            skill_owner, params.skill_id, params.version, skill_source=params.skill_source,
        )
        if refusal is not None:
            raise BackgroundJobError(refusal)
        try:
            async with worker_skill_scope(
                skill_owner, owner.session_id, self._role_reader,
            ) as principal:
                if await self._service.requires_oa_binding(
                    skill_owner, params.skill_id, params.version, skill_source=params.skill_source,
                ):
                    refusal = await worker_skill_oa_refusal(
                        principal, self._identity_mapping, self._keeper,
                    )
                    if refusal is not None:
                        raise BackgroundJobError(refusal)
                ctx = RunContext(
                    tenant_id=owner.tenant_id, ai_user_id=owner.ai_user_id,
                    session_id=owner.session_id, channel="web", entry="worker",
                    deadline=asyncio.get_running_loop().time() + WORKER_RUN_SECONDS,
                    roles=principal.roles, job_id=str(job_id),
                )
                if params.skill_source == "shared":
                    payload, failed, code = await self._service.run_shared(
                        ctx, params.skill_id, params.version, params.input, max_rows=None,
                    )
                else:
                    payload, failed, code = await self._service.run_saved(
                        (owner.tenant_id, owner.ai_user_id, owner.session_id),
                        skill_owner, ctx, params.skill_id, params.version, params.input,
                        max_rows=None,
                    )
        except UserSkillFailure as failure:
            raise BackgroundJobError(
                "user_skill_changed" if failure.status == 409 else "user_skill_unavailable"
            ) from None
        if payload.get("temporary") or not payload.get("exportable", True):
            raise BackgroundJobError("user_skill_export_unsupported")
        if payload.get("kind") != "result":
            raise BackgroundJobError("background_job_params_invalid")
        if (identity_error := worker_skill_identity_error(payload, code)) is not None:
            raise BackgroundJobError(identity_error)
        if failed:
            raise BackgroundJobError("user_skill_run_failed")
        tables = payload["tables"]
        generated_at = self._clock()
        rows = sum(len(table["rows"]) for table in tables)
        content = await asyncio.to_thread(
            build_user_skill_report,
            tables,
            name=payload["name"],
            inputs=payload["inputs"],
            queried_at=generated_at,
        )
        if not await asyncio.to_thread(verify_user_skill_report, content, tables):
            raise BackgroundJobError("report_verify_failed")
        _log("verify", execution, started, rows=rows)

        async def write(emit: ChunkWriter) -> None:
            await emit(content)

        try:
            artifact_id = await outputs.publish(
                write, user_skill_report_filename(payload["name"], generated_at), XLSX_MEDIA_TYPE
            )
        except FileArtifactError as error:
            _LOGGER.warning("user_skill_report publish_failed job=%s code=%s", job_id, error.code)
            raise BackgroundJobError("report_publish_failed") from None
        _log("done", execution, started, rows=rows, code="ok")
        return JobOutcome(
            result_code="ok",
            result_summary={
                "artifact_id": str(artifact_id),
                "row_count": rows,
                "verified": True,
                "status": payload["status"],
            },
        )


def _log(
    stage: str, execution: JobExecution, started: float, *, rows: int | None = None, code: str = "-"
) -> None:
    _LOGGER.info(
        "user_skill_report stage=%s job=%s rows=%s elapsed_ms=%d code=%s",
        stage,
        execution.job_id,
        "-" if rows is None else rows,
        int((monotonic() - started) * 1000),
        code,
    )


def build_worker_user_skill_service(
    settings: WorkerSettings,
    sessions: async_sessionmaker[AsyncSession],
    *,
    zhzx: DeskZhzxReaderPort | None,
    menjin: DeskMenjinReaderPort | None,
    erp: DeskErpReaderPort | None,
    tijian: DeskTijianReaderPort | None,
    memos: DeskMemoStorePort,
) -> UserSkillService:
    """Assemble a gateway backed by the worker's configured read-only sources."""
    oa = settings.oa_report
    exportable_local = worker_exportable_local_capabilities({
        source for source, reader in {
            "zhzx": zhzx, "menjin": menjin, "erp": erp, "tijian": tijian, "desk": memos,
        }.items() if reader is not None
    })
    view = _WorkerQueryRegistry(
        PostgreSQLCapabilityRegistry(sessions),
        exportable_local=exportable_local, oa_enabled=oa is not None,
    )
    policy = MinimalPolicyGuard()
    trace = PostgreSQLTraceWriter(sessions)
    tasks = PostgreSQLTaskStore(sessions)
    human_gate = PostgreSQLHumanGate(sessions)
    adapters = {}
    if oa is not None:
        credential_store = PostgreSQLCredentialStore(
            session_factory=sessions, encryption_key=oa.credential_encryption_key,
        )
        adapters["oa"] = build_oa_read_provider_adapter(
            oa.oa_read, credential_store=credential_store,
        )
    gateway = CapabilityGateway(
        capability_registry=view,
        identity_mapping=PostgreSQLOAIdentityMapping(session_factory=sessions),
        policy_guard=policy,
        trace_port=trace,
        adapters=adapters,
        human_gate_port=human_gate,
        tenant_id=settings.source_tenant_id,
        allow_worker_local_reads=True,
    )
    gateway.install_local_reads(DeskChatReadAdapter(
        oa=None, zhyw=None, menjin=menjin, u8=None, zhzx=zhzx, tijian=tijian,
        memos=memos, additional=erp_chat_handlers(erp),
    ))
    gateway.assert_production_wiring()
    engine = WorkflowEngine(
        definitions={},
        capability_registry=view,
        gateway=gateway,
        task_store=tasks,
        trace_port=trace,
        human_gate_port=human_gate,
    )
    projector = AgentOrchestrationAdapter(
        capability_registry=view,
        gateway=gateway,
        workflow_engine=None,
        response_builder=ResponseEnvelopeBuilder(),
        confirmation_barrier=True,
    )
    _LOGGER.info(
        "user_skill.sources entry=worker exportable_local_count=%d oa_export_enabled=%s",
        len(exportable_local), oa is not None,
    )
    return UserSkillService(
        store=PostgreSQLUserSkillStore(sessions),
        shared_store=PostgreSQLSharedUserSkillStore(sessions),
        sessions=PostgreSQLUserSkillSessionStore(sessions),
        runner=UserSkillRunner(
            registry=view,
            policy=policy,
            task_store=tasks,
            trace_port=trace,
            human_gate=human_gate,
            engine=engine,
            project_output=projector.project_leaf_data,
            closer=UserSkillTaskCloser(tasks, trace),
        ),
        registry=view,
        read_workflow_leaves={},
        exportable_local_capabilities=exportable_local,
        oa_export_enabled=oa is not None,
    )


def build_worker_user_skill_report_kind(
    settings: WorkerSettings,
    sessions: async_sessionmaker[AsyncSession],
    *,
    service: UserSkillService,
    session_keeper: OASessionKeeper | None,
) -> JobKindSpec:
    identity_mapping = PostgreSQLOAIdentityMapping(session_factory=sessions)
    return user_skill_report_kind(
        settings.source_tenant_id,
        service=service,
        identity_mapping=identity_mapping,
        handler=UserSkillReportHandler(
            service, session_keeper=session_keeper, identity_mapping=identity_mapping,
            role_reader=PostgreSQLPrincipalRoleReader(session_factory=sessions),
        ),
    )


__all__ = (
    "USER_SKILL_REPORT_KIND",
    "UserSkillReportHandler",
    "build_worker_user_skill_report_kind",
    "build_worker_user_skill_service",
    "user_skill_report_kind",
)
