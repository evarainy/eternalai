"""Run personal read flows and ZHZX checks with the claimed schedule owner."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, get_args

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai_schedules.executor import AIScheduleExecutor
from app.chat_sources import has_personal_number
from app.config import WorkerSettings
from app.credential_polling import OASessionKeeper
from app.infra.auth.postgresql import PostgreSQLPrincipalRoleReader
from app.infra.identity.postgresql import PostgreSQLOAIdentityMapping
from app.infra.jobs.user_skill_report import (
    WORKER_RUN_SECONDS,
    worker_skill_identity_error,
    worker_skill_oa_refusal,
    worker_skill_scope,
)
from app.infra.persistence.ai_schedules import PostgreSQLAIScheduleStore
from app.ports.ai_schedules import CheckResult, ClaimedRun, UserSkillOption, UserSkillTarget
from app.ports.auth import Principal
from app.ports.communication import CommunicationDeliveryPort
from app.ports.desk_zhzx import DeskZhzxReaderPort
from app.ports.error_codes import ErrorCode
from app.ports.identity_mapping import IdentityMappingPort
from app.ports.user_skills import UserSkillOwner

if TYPE_CHECKING:
    from app.user_skills.service import UserSkillService

_CREDENTIAL_LABELS = {
    "oa_session_expired": "请重新绑定本人 OA 账号。",
    "oa_unavailable": "暂时无法核验本人 OA 绑定。",
    "zhzx_credential_invalid": "请重新绑定本人指挥中心账号。",
    "credential_invalid": "请重新绑定本人在该来源的账号。",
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


class _WorkerSkillRunner:
    def __init__(
        self, service: UserSkillService, session_keeper: OASessionKeeper | None,
        identity_mapping: IdentityMappingPort, role_reader: PostgreSQLPrincipalRoleReader,
    ) -> None:
        self._service = service
        self._keeper = session_keeper
        self._identity_mapping = identity_mapping
        self._role_reader = role_reader

    async def run_skill(self, run: ClaimedRun, target: UserSkillTarget) -> CheckResult:
        from app.user_skills.runner import RunContext
        from app.user_skills.service import UserSkillFailure, _has_credential

        if _has_credential(target.input) or has_personal_number(target.input):
            return CheckResult(
                "failed", "巡检功能的输入包含受限信息。", "ai_schedule_request_invalid",
            )
        owner = UserSkillOwner(tenant_id=run.tenant_id, ai_user_id=run.owner_ai_user_id)
        refusal = await self._service.export_refusal(
            owner, str(target.skill_id), target.skill_version,
        )
        if refusal is not None:
            return CheckResult("failed", "本人功能已变更或不可用。", refusal)
        session_id = f"ai-schedule:{run.run_id}"
        try:
            async with worker_skill_scope(owner, session_id, self._role_reader) as principal:
                if await self._service.requires_oa_binding(
                    owner, str(target.skill_id), target.skill_version,
                ):
                    refusal = await worker_skill_oa_refusal(
                        principal, self._identity_mapping, self._keeper,
                    )
                    if refusal is not None:
                        return CheckResult(
                            "credential_invalid", _CREDENTIAL_LABELS[refusal], refusal,
                        )
                ctx = RunContext(
                    tenant_id=owner.tenant_id, ai_user_id=owner.ai_user_id,
                    session_id=session_id, channel="web", entry="worker",
                    deadline=asyncio.get_running_loop().time() + WORKER_RUN_SECONDS,
                    roles=principal.roles, job_id=str(run.run_id),
                )
                payload, failed, code = await self._service.run_saved(
                    (owner.tenant_id, owner.ai_user_id, session_id), owner, ctx,
                    str(target.skill_id), target.skill_version, target.input, max_rows=0,
                )
        except UserSkillFailure as error:
            code = "user_skill_changed" if error.status == 409 else "user_skill_unavailable"
            return CheckResult("failed", "本人功能已变更或不可用。", code)
        if payload.get("temporary") or not payload.get("exportable", True):
            return CheckResult(
                "failed", "巡检功能的结果仅供临时查询。", "user_skill_export_unsupported",
            )
        identity_error = worker_skill_identity_error(payload, code)
        if identity_error == "needs_binding_scope":
            return CheckResult("failed", "请选择本人绑定的查询范围。", identity_error)
        if identity_error is not None:
            return CheckResult(
                "credential_invalid", _CREDENTIAL_LABELS[identity_error], identity_error,
            )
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
    user_skill_service: UserSkillService | None, zhzx: DeskZhzxReaderPort | None,
) -> AIScheduleExecutor:
    im = settings.im_delivery if sender is not None else None
    store = PostgreSQLAIScheduleStore(sessions, im)
    skills = (
        _WorkerSkillRunner(
            user_skill_service, session_keeper,
            PostgreSQLOAIdentityMapping(session_factory=sessions),
            PostgreSQLPrincipalRoleReader(session_factory=sessions),
        )
        if user_skill_service is not None else None
    )
    return AIScheduleExecutor(
        store, zhzx=zhzx, skills=skills, sender=sender,
        sender_bot_id=im.sender_bot_id if im is not None else None,
    )
