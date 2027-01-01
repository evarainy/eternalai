"""Background worker process: ``python -m app.worker``.

A separate process from the 18005 API with no HTTP listener. It loads only
``WorkerSettings`` (database, Redis, health timeout, directory age, concurrency, self-check
hold limit, file artifact root and MAC key), plus optional IM Bot and reader configuration.
When personal agents are enabled it loads the published-material and live-query runtime with
its dedicated readers. When an OA read mode is
configured it registers the OA pending-workflow report kind over a minimal read-only OA
Gateway and one shared keeper for verified-expiry recovery of eligible active bindings.
With file artifacts it registers workbook filling and dataset export. The workbook is
parsed only in an isolated child. The loop is psycopg + Selector.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import AsyncExitStack
from datetime import datetime
from functools import partial

from sqlalchemy.engine import make_url

from app.background_jobs import JobExecution, build_job_kinds
from app.config import WorkerSettings
from app.db.session import make_async_engine, make_async_session_factory
from app.dependency_checks import build_readonly_checks
from app.event_loop import make_event_loop
from app.infra.adapters.chat_reads import DeskChatReadAdapter, erp_chat_handlers
from app.infra.adapters.erp.reader import DeskErpReader
from app.infra.adapters.menjin.desk_menjin import DeskMenjinReader
from app.infra.adapters.oa.factory import build_live_oa_read_provider
from app.infra.adapters.personal_agent_live_query import PersonalAgentLiveQueryAdapter
from app.infra.adapters.tijian.desk_tijian import DeskTijianReader
from app.infra.adapters.u8.desk_u8 import DeskU8Reader
from app.infra.adapters.zhyw.desk_zhyw import DeskZhywReader
from app.infra.adapters.zhzx.desk_zhzx import DeskZhzxReader
from app.infra.auth.postgresql import PostgreSQLCredentialStore
from app.infra.auth.u8 import U8Login
from app.infra.communication.composition import build_im_delivery, build_personal_agents
from app.infra.jobs.execution import BackgroundJobRunner
from app.infra.jobs.ledger import PostgreSQLBackgroundJobLedger
from app.infra.jobs.procrastinate_app import (
    AI_SCHEDULES_CONTEXT_KEY,
    FILE_ARTIFACTS_CONTEXT_KEY,
    IM_DELIVERY_CONTEXT_KEY,
    PERSONAL_AGENT_CONTEXT_KEY,
    RUNNER_CONTEXT_KEY,
    SESSIONS_CONTEXT_KEY,
    build_procrastinate_app,
    psycopg_conninfo,
)
from app.infra.jobs.queue_sql import GENERAL_QUEUE, MAINTENANCE_QUEUE
from app.infra.jobs.sheet_fill_table import FillTableHandler, HostExecutor
from app.infra.llm.egress_guard import LLMEgressPolicy
from app.infra.observability.trace_l2 import PostgreSQLTraceL2Store
from app.infra.organization_directory.postgresql import PostgreSQLOrganizationDirectory
from app.infra.organization_directory.sync_state import PostgreSQLOrganizationDirectorySync
from app.infra.persistence.capability_registry.repository import PostgreSQLCapabilityRegistry
from app.infra.persistence.desk_memos import PostgreSQLDeskMemoStore
from app.infra.persistence.file_artifacts import build_file_artifact_service
from app.infra.persistence.personal_agents import (
    PersonalAgentQueryProofCipher,
    PostgreSQLPersonalAgentStore,
)
from app.infra.sheet_workbench.redis_store import RedisSheetWorkbenchStore
from app.infra.system_entry.tickets import make_entry_redis
from app.infra.system_entry.u8_session import U8CardSessionStore
from app.infra.system_entry.zhyw import ZhywEntry
from app.organization_directory_sync import OrganizationDirectorySyncService
from app.ports.organization_directory import (
    OrganizationDirectorySnapshot,
    OrganizationDirectorySourcePort,
)
from app.sheet_workbench.service import SheetWorkbench, fill_kind

_LOGGER = logging.getLogger("uvicorn.error.background_jobs")
SHUTDOWN_GRACEFUL_TIMEOUT_SECONDS = 30.0


def psycopg_database_url(database_url: str) -> str:
    """The worker always uses psycopg (Selector loop), whatever the API driver is."""

    return make_url(database_url).set(drivername="postgresql+psycopg").render_as_string(
        hide_password=False
    )


async def _no_source_reader(
    _source: OrganizationDirectorySourcePort, _fetched_at: datetime
) -> OrganizationDirectorySnapshot:
    raise RuntimeError("organization_directory_source_not_installed")


async def run_worker(settings: WorkerSettings) -> None:
    database_url = psycopg_database_url(settings.database_url)
    resources = AsyncExitStack()
    try:
        engine = make_async_engine(database_url)
        resources.push_async_callback(engine.dispose)
        sessions = make_async_session_factory(engine)
        egress_policy = LLMEgressPolicy.from_config(settings.llm_approved_endpoints)
        file_artifacts = build_file_artifact_service(settings.file_artifacts, sessions)
        delivery_service, delivery_client = build_im_delivery(
            settings.im_delivery, sessions, settings.personal_agents, files=file_artifacts,
        )
        if delivery_client is not None:
            resources.push_async_callback(delivery_client.aclose)
        checks = build_readonly_checks(
            database_url=database_url,
            redis_url=settings.redis_url,
            timeout_seconds=settings.health_timeout_seconds,
            directory_max_age_s=settings.organization_directory_max_age_s,
            organization_directory=PostgreSQLOrganizationDirectory(sessions),
            directory_sync=OrganizationDirectorySyncService(
                store=PostgreSQLOrganizationDirectorySync(sessions),
                reader=_no_source_reader,
                source_opener=None,
                max_age_s=settings.organization_directory_max_age_s,
            ),
        )
        kinds = build_job_kinds(settings.self_check_max_hold_seconds)
        oa_session_keeper = None
        worker_user_skills = None
        if settings.oa_report is not None:
            from app.infra.jobs.oa_pending_report import (
                build_worker_oa_pending_report_kind,
                build_worker_oa_session_keeper,
            )

            oa_session_keeper = build_worker_oa_session_keeper(settings.oa_report, sessions)
            report = build_worker_oa_pending_report_kind(
                settings.oa_report, sessions, session_keeper=oa_session_keeper
            )
            kinds[report.name] = report

        zhzx = None
        credentials = None
        encryption_key = settings.credential_encryption_key
        if encryption_key is not None:
            credentials = PostgreSQLCredentialStore(
                session_factory=sessions, encryption_key=encryption_key,
            )
            zhzx = DeskZhzxReader(
                base_url=settings.zhzx_base_url, timeout_seconds=settings.zhzx_timeout_seconds,
                binding_store=credentials, password_reader=credentials,
            )
            resources.push_async_callback(zhzx.close)
        menjin = None
        if settings.menjin is not None:
            menjin = DeskMenjinReader(settings=settings.menjin)
            resources.push_async_callback(menjin.close)
        erp = None
        if settings.erp is not None:
            erp = DeskErpReader(settings=settings.erp)
            resources.push_async_callback(erp.close)
        tijian = None
        if settings.tijian is not None:
            tijian = DeskTijianReader(settings=settings.tijian)
            resources.push_async_callback(tijian.close)
        memos = PostgreSQLDeskMemoStore(sessions)

        personal_service = None
        if settings.personal_agents is not None and delivery_service is not None:
            from app.infra.llm.agentscope_chat import build_chat_model
            from app.infra.orchestration.agentscope_runtime.personal_agent import (
                AgentScopePersonalAgentRuntime,
            )

            u8 = None
            zhyw = None
            u8_enabled = (
                settings.u8_base_url is not None and settings.u8_rsa_public_key_path is not None
            )
            zhyw_enabled = (
                settings.zhyw_base_url is not None and settings.zhyw_sso_key is not None
                and settings.identity_hmac_key is not None
            )
            if (
                credentials is not None and encryption_key is not None
                and (u8_enabled or zhyw_enabled)
            ):
                source_redis = make_entry_redis(settings.redis_url)
                resources.push_async_callback(source_redis.aclose)
                if settings.u8_base_url is not None and settings.u8_rsa_public_key_path is not None:
                    u8_login = U8Login(
                        base_url=settings.u8_base_url,
                        public_key_path=settings.u8_rsa_public_key_path,
                        timeout=settings.oa_timeout_seconds,
                    )
                    u8 = DeskU8Reader(
                        sessions=U8CardSessionStore(
                            redis=source_redis, encryption_key=encryption_key,
                            binding_store=credentials, u8_login=u8_login,
                        ),
                        password_reader=credentials, u8_login=u8_login,
                    )
                if (
                    settings.zhyw_base_url is not None and settings.zhyw_sso_key is not None
                    and settings.identity_hmac_key is not None
                ):
                    zhyw = DeskZhywReader(
                        entry=ZhywEntry(
                            redis=source_redis, base_url=settings.zhyw_base_url,
                            signing_key=settings.zhyw_sso_key,
                            identity_key=settings.identity_hmac_key,
                            encryption_key=encryption_key,
                        ),
                        timeout_seconds=settings.oa_timeout_seconds,
                    )
            oa = (
                build_live_oa_read_provider(settings.oa_report.oa_read)
                if settings.oa_report is not None and oa_session_keeper is not None
                and settings.oa_report.oa_read.source_tenant_id == "default" else None
            )
            proof_cipher = (
                PersonalAgentQueryProofCipher(encryption_key)
                if encryption_key is not None else None
            )
            personal_store = PostgreSQLPersonalAgentStore(sessions, proof_cipher=proof_cipher)
            query_adapter = PersonalAgentLiveQueryAdapter(
                registry=PostgreSQLCapabilityRegistry(sessions), credentials=credentials,
                reads=DeskChatReadAdapter(
                    oa=None, zhyw=zhyw, menjin=menjin, u8=None, zhzx=zhzx, tijian=tijian,
                    memos=memos, additional=erp_chat_handlers(erp),
                ),
                u8=u8, oa=oa, oa_keeper=oa_session_keeper, proof_cipher=proof_cipher,
            )
            personal_runtime = AgentScopePersonalAgentRuntime(
                partial(
                    build_chat_model, base_url=settings.personal_agents.llm_base_url,
                    model=settings.personal_agents.llm_model,
                    egress_policy=egress_policy,
                ),
                live_queries=query_adapter, store=personal_store,
            )
            personal_service = build_personal_agents(
                settings.personal_agents, personal_store, delivery_service.sender, personal_runtime,
            )
        if delivery_service is not None:
            delivery_service.set_agent_replies(personal_service)

        if settings.source_tenant_id:
            from app.infra.jobs.user_skill_report import (
                build_worker_user_skill_report_kind,
                build_worker_user_skill_service,
            )

            worker_user_skills = build_worker_user_skill_service(
                settings, sessions, zhzx=zhzx, menjin=menjin, erp=erp, tijian=tijian, memos=memos,
            )
            export = build_worker_user_skill_report_kind(
                settings, sessions, service=worker_user_skills, session_keeper=oa_session_keeper,
            )
            kinds[export.name] = export
        if file_artifacts is not None:
            from app.infra.jobs.dataset_export import build_worker_dataset_export_kind
            from app.turn_datasets import RedisSheetFillDatasetStore

            assert settings.file_artifacts is not None
            sheet_fill_dataset_store = RedisSheetFillDatasetStore(
                make_entry_redis(settings.redis_url), settings.file_artifacts.mac_key,
            )
            resources.push_async_callback(sheet_fill_dataset_store.aclose)
            workbench_redis = make_entry_redis(settings.redis_url)
            resources.push_async_callback(workbench_redis.aclose)
            workbench = SheetWorkbench(
                file_artifacts,
                RedisSheetWorkbenchStore(workbench_redis, settings.file_artifacts.mac_key),
                HostExecutor(),
            )
            table_kind = fill_kind(settings.source_tenant_id, FillTableHandler(workbench))
            kinds[table_kind.name] = table_kind
            dataset_export = build_worker_dataset_export_kind(
                settings.source_tenant_id, dataset_store=sheet_fill_dataset_store,
            )
            kinds[dataset_export.name] = dataset_export
        from app.infra.jobs.ai_schedules import build_worker_ai_schedules

        ai_schedules = build_worker_ai_schedules(
            settings, sessions, session_keeper=oa_session_keeper,
            user_skill_service=worker_user_skills, zhzx=zhzx,
            sender=delivery_service.sender if delivery_service is not None else None,
        )
        runner = BackgroundJobRunner(
            PostgreSQLBackgroundJobLedger(sessions),
            kinds,
            JobExecution(
                checks={**checks.health, **checks.diagnostics},
                check_timeout_seconds=settings.health_timeout_seconds,
            ),
            job_outputs=None if file_artifacts is None else file_artifacts.job_outputs,
        )
        app = build_procrastinate_app(psycopg_conninfo(database_url))

        if settings.trace_l2_enabled:
            @app.periodic(
                cron="*/5 * * * *", periodic_id="l2_expiry", queueing_lock="trace_l2.expire"
            )
            @app.task(name="trace_l2.expire", queue=MAINTENANCE_QUEUE, retry=False)
            async def expire_l2(timestamp: int) -> None:
                audit = await PostgreSQLTraceL2Store(sessions).destroy_expired_details()
                _LOGGER.info(
                    "trace_l2_expiry destroyed_count=%d verified=%s",
                    audit.destroyed_count,
                    audit.verified_zero_remaining,
                )
                if not audit.verified_zero_remaining:
                    raise RuntimeError("trace_l2_destruction_incomplete")

        async with app.open_async():
            _LOGGER.info(
                "background_worker_started queues=%s,%s concurrency=%s",
                GENERAL_QUEUE,
                MAINTENANCE_QUEUE,
                settings.concurrency,
            )
            await app.run_worker_async(
                queues=[GENERAL_QUEUE, MAINTENANCE_QUEUE],
                concurrency=settings.concurrency,
                shutdown_graceful_timeout=SHUTDOWN_GRACEFUL_TIMEOUT_SECONDS,
                delete_jobs="never",
                # Windows: asyncio.Runner turns Ctrl+C into cancelling this task, which
                # the official worker handles as a graceful stop.
                install_signal_handlers=sys.platform != "win32",
                additional_context={
                    RUNNER_CONTEXT_KEY: runner,
                    SESSIONS_CONTEXT_KEY: sessions,
                    FILE_ARTIFACTS_CONTEXT_KEY: file_artifacts,
                    IM_DELIVERY_CONTEXT_KEY: delivery_service,
                    PERSONAL_AGENT_CONTEXT_KEY: personal_service,
                    AI_SCHEDULES_CONTEXT_KEY: ai_schedules,
                },
            )
    finally:
        await resources.aclose()
        _LOGGER.info("background_worker_stopped")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    settings = WorkerSettings.from_env()
    database_url = psycopg_database_url(settings.database_url)
    with asyncio.Runner(loop_factory=lambda: make_event_loop(database_url=database_url)) as runner:
        try:
            runner.run(run_worker(settings))
        except (KeyboardInterrupt, asyncio.CancelledError):
            _LOGGER.info("background_worker_interrupted")


if __name__ == "__main__":
    main()
