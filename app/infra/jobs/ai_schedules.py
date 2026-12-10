"""Adapt existing personal OA reads, ZHZX and the configured Zulip sender."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import TYPE_CHECKING, get_args

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai_schedules.executor import AIScheduleExecutor
from app.config import WorkerSettings
from app.credential_polling import OASessionKeeper, prepare_active_oa_read
from app.infra.persistence.ai_schedules import PostgreSQLAIScheduleStore
from app.ports.ai_schedules import CheckResult, ClaimedRun, UserSkillOption, UserSkillTarget
from app.ports.auth import Principal
from app.ports.communication import CommunicationDeliveryPort
from app.ports.error_codes import ErrorCode
from app.ports.user_skills import UserSkillOwner

if TYPE_CHECKING:
    from app.infra.adapters.zhzx.desk_zhzx import DeskZhzxReader
    from app.user_skills.service import UserSkillService

_IDENTITY_STOPS = {
    "identity_expired", "identity_revoked", "identity_unbound", "needs_binding_scope",
}
_SKILL_ERROR_CODES = frozenset(get_args(ErrorCode))


def _owner(principal: Principal) -> UserSkillOwner:
    return UserSkillOwner(tenant_id=principal.org_ctx.tenant_id, ai_user_id=principal.ai_user_id)


class AIScheduleSkillOptions:
    def __init__(self, service: UserSkillService) -> None:
        self._service = service

    async def options(self, principal: Principal) -> list[UserSkillOption]:
        items = await self._service.list(_owner(principal))
        return [
            UserSkillOption.model_validate(item) for item in items
            if item["state"] == "usable" and item["exportable"]
        ]

    async def refusal(self, principal: Principal, target: UserSkillTarget) -> str | None:
        owner = _owner(principal)
        code = await self._service.export_refusal(
            owner, str(target.skill_id), target.skill_version,
        )
        if code is not None:
            return code
        current = await self._service.current(owner, str(target.skill_id))
        if current is None:
            return "user_skill_unavailable"
        if current.state != "usable" or current.current_version != target.skill_version:
            return "user_skill_changed"
        from app.user_skills.definition import UserSkillDefinition
        from app.user_skills.runner import InputInvalid, check_inputs

        clean = {name: value for name, value in target.input.items() if value not in (None, "")}
        try:
            check_inputs(UserSkillDefinition.model_validate(current.payload.definition), clean)
        except InputInvalid:
            return "user_skill_input_invalid"
        return None


def _credential_invalid() -> CheckResult:
    return CheckResult("credential_invalid", "请重新绑定本人 OA 账号。", "credential_invalid")


class _WorkerSkillRunner:
    def __init__(self, service: UserSkillService, session_keeper: OASessionKeeper | None) -> None:
        self._service = service
        self._keeper = session_keeper

    async def run_skill(self, run: ClaimedRun, target: UserSkillTarget) -> CheckResult:
        from app.infra.jobs.user_skill_report import WORKER_RUN_SECONDS
        from app.user_skills.runner import RunContext
        from app.user_skills.service import UserSkillFailure

        owner = UserSkillOwner(tenant_id=run.tenant_id, ai_user_id=run.owner_ai_user_id)
        refusal = await self._service.export_refusal(
            owner, str(target.skill_id), target.skill_version,
        )
        if refusal is not None:
            return CheckResult("failed", "本人功能已变更或不可用。", refusal)
        if self._keeper is not None:
            observed = await self._keeper.observe(
                tenant_id=owner.tenant_id, ai_user_id=owner.ai_user_id,
            )
            if (
                observed is not None
                and observed.binding_state == "active"
                and observed.session_expires_at is not None
                and observed.session_expires_at <= datetime.now(UTC)
            ):
                prepared = await prepare_active_oa_read(
                    self._keeper, tenant_id=owner.tenant_id, ai_user_id=owner.ai_user_id,
                    trigger="local_expiry",
                )
                if prepared in ("rejected", "captcha_required", "browser_bound", "suspended"):
                    return _credential_invalid()
        session_id = f"ai-schedule:{run.run_id}"
        ctx = RunContext(
            tenant_id=owner.tenant_id, ai_user_id=owner.ai_user_id,
            session_id=session_id, channel="web", entry="worker",
            deadline=asyncio.get_running_loop().time() + WORKER_RUN_SECONDS,
            job_id=str(run.run_id),
        )
        try:
            payload, failed, code = await self._service.run_saved(
                (owner.tenant_id, owner.ai_user_id, session_id), owner, ctx,
                str(target.skill_id), target.skill_version, target.input, max_rows=0,
            )
        except UserSkillFailure as error:
            code = "user_skill_changed" if error.status == 409 else "user_skill_unavailable"
            return CheckResult("failed", "本人功能已变更或不可用。", code)
        if code in _IDENTITY_STOPS:
            return _credential_invalid()
        if payload.get("kind") != "result":
            return CheckResult("failed", "巡检功能需要补充输入。", "needs_input")
        if payload.get("check_failed"):
            return CheckResult("issue_detected", "巡检功能的业务检查未通过。", "check_failed")
        if failed or payload["status"] != "completed":
            return CheckResult(
                "failed", "巡检功能未完整执行。",
                code if code in _SKILL_ERROR_CODES else "user_skill_run_failed",
            )
        return CheckResult("ok", "巡检功能执行完成。")


def build_worker_ai_schedules(
    settings: WorkerSettings, sessions: async_sessionmaker[AsyncSession], *,
    session_keeper: OASessionKeeper | None, sender: CommunicationDeliveryPort | None,
    user_skill_service: UserSkillService | None,
) -> tuple[AIScheduleExecutor, DeskZhzxReader | None]:
    im = settings.im_delivery if sender is not None else None
    store = PostgreSQLAIScheduleStore(sessions, im)
    skills = (
        _WorkerSkillRunner(user_skill_service, session_keeper)
        if user_skill_service is not None else None
    )
    reader = None
    if settings.credential_encryption_key is not None:
        from app.infra.adapters.zhzx.desk_zhzx import DeskZhzxReader
        from app.infra.auth.postgresql import PostgreSQLCredentialStore

        credentials = PostgreSQLCredentialStore(
            session_factory=sessions, encryption_key=settings.credential_encryption_key,
        )
        reader = DeskZhzxReader(
            base_url=settings.zhzx_base_url, timeout_seconds=settings.zhzx_timeout_seconds,
            binding_store=credentials, password_reader=credentials,
        )
    return AIScheduleExecutor(
        store, zhzx=reader, skills=skills, sender=sender,
        sender_bot_id=im.sender_bot_id if im is not None else None,
    ), reader
