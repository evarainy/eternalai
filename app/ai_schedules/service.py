"""Owner-scoped schedule management and the manual-run wait."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from uuid import UUID

from pydantic import JsonValue

from app.chat_sources import has_personal_number
from app.ports.ai_schedules import (
    AIScheduleError,
    AIScheduleOptionsResponse,
    AIScheduleRunView,
    AIScheduleSkillsPort,
    AIScheduleStorePort,
    AIScheduleView,
    AIScheduleWriteRequest,
    UserSkillTarget,
)
from app.ports.auth import Principal


def _contains_credential(value: JsonValue, marker: Callable[[str], bool]) -> bool:
    if isinstance(value, dict):
        return any(marker(key) or _contains_credential(item, marker) for key, item in value.items())
    if isinstance(value, list):
        return any(_contains_credential(item, marker) for item in value)
    return isinstance(value, str) and marker(value)


class AIScheduleService:
    def __init__(
        self, store: AIScheduleStorePort, *, skills: AIScheduleSkillsPort | None,
        zhzx_available: bool, credential_marker: Callable[[str], bool],
    ) -> None:
        self._store = store
        self._skills = skills
        self._zhzx_available = zhzx_available
        self._credential_marker = credential_marker

    async def options(self, principal: Principal) -> AIScheduleOptionsResponse:
        im_available, recipients = await self._store.im_options(principal)
        return AIScheduleOptionsResponse(
            user_skills=await self._skills.options(principal) if self._skills is not None else [],
            zhzx_available=self._zhzx_available,
            im_available=im_available,
            im_recipients=recipients,
        )

    async def write(
        self, principal: Principal, request: AIScheduleWriteRequest,
        schedule_id: UUID | None = None,
    ) -> AIScheduleView:
        if schedule_id is not None:
            await self._store.require_schedule(principal, schedule_id)
        if any(
            _contains_credential(value, self._credential_marker) or has_personal_number(value)
            for value in (request.name, request.target_config, request.im_recipient_ai_user_id)
        ):
            raise AIScheduleError(
                "ai_schedule_request_invalid", 422, "巡检规则不能包含凭据、手机号或身份证号。",
            )
        if request.target_type == "user_skill":
            target = UserSkillTarget.model_validate(request.target_config)
            refusal = (
                "user_skill_unavailable" if self._skills is None
                else await self._skills.refusal(principal, target)
            )
            if refusal == "user_skill_unavailable":
                raise AIScheduleError(refusal, 404, "功能不存在。")
            if refusal == "user_skill_input_invalid":
                raise AIScheduleError(refusal, 422, "请按当前功能参数要求重新填写后再保存。")
            if refusal is not None:
                raise AIScheduleError(refusal, 409, "请选择本人当前可用的只读功能。")
        return await self._store.write(principal, request, schedule_id)

    async def list_schedules(self, principal: Principal) -> list[AIScheduleView]:
        return await self._store.list_schedules(principal)

    async def toggle(
        self, principal: Principal, schedule_id: UUID, enabled: bool,
    ) -> AIScheduleView:
        return await self._store.toggle(principal, schedule_id, enabled)

    async def delete(self, principal: Principal, schedule_id: UUID) -> None:
        await self._store.delete(principal, schedule_id)

    async def runs(
        self, principal: Principal, schedule_id: UUID, limit: int,
    ) -> list[AIScheduleRunView]:
        return await self._store.runs(principal, schedule_id, limit)

    async def notifications(self, principal: Principal) -> list[AIScheduleRunView]:
        return await self._store.notifications(principal)

    async def acknowledge(self, principal: Principal, run_id: UUID) -> AIScheduleRunView:
        return await self._store.acknowledge(principal, run_id)

    async def run_now(
        self, principal: Principal, schedule_id: UUID, key: UUID,
    ) -> AIScheduleRunView:
        run = await self._store.enqueue_manual(principal, schedule_id, key)
        try:
            async with asyncio.timeout(10):
                while run.status in ("queued", "running"):
                    await asyncio.sleep(0.25)
                    run = await self._store.get_run(principal, run.run_id)
        except TimeoutError:
            pass  # The returned run may still be in progress.
        return run
