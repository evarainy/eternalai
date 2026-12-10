"""Scheduled scanning, read-only checks and one-attempt IM delivery."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, date, datetime
from time import monotonic
from uuid import UUID

from app.ports.ai_schedules import (
    AIScheduleError,
    AIScheduleSkillRunnerPort,
    AIScheduleStorePort,
    CheckResult,
    ClaimedRun,
    DispatchTarget,
    IMStatus,
    UserSkillTarget,
    ZhzxTarget,
)
from app.ports.auth import Principal, PrincipalOrgContext
from app.ports.communication import CommunicationDeliveryPort
from app.ports.desk_zhzx import DeskZhzxReaderPort, ZhzxSituationResult

_LOG = logging.getLogger(__name__)
_TARGET_LABELS = {
    "work_dispatch_progress": "交办进度",
    "zhzx_duty_status": "指挥中心值班",
    "user_skill": "我的功能",
}
_STATUS_LABELS = {"ok": "核查正常", "issue_detected": "发现问题", "failed": "核查失败"}


def _duty_result(situation: ZhzxSituationResult, unit: str) -> CheckResult:
    day = date.fromisoformat(situation.date)
    if situation.status in ("unbound", "expired"):
        return CheckResult("credential_invalid", "请重新绑定本人指挥中心账号。",
                           "credential_invalid", data_date=day)
    if situation.status == "permission_denied":
        return CheckResult("failed", "指挥中心部分数据不可见。",
                           "zhzx_partial_permission", data_date=day)
    if situation.status != "ok":
        return CheckResult("failed", "指挥中心查询失败。",
                           f"zhzx_{situation.status}", data_date=day)
    partial_denied = "没有此模块的查询权限" in (situation.message or "")
    if unit:
        row = next((item for item in situation.units if item.unit == unit), None)
        if row is not None:
            leader, police = row.duty_leader, row.duty_police
        elif situation.data_level == "none" or (not situation.units and partial_denied):
            return CheckResult("failed", "指挥中心部分数据不可见。",
                               "zhzx_partial_permission", data_date=day)
        else:
            leader, police = None, None
    else:
        leader, police = situation.duty_leader, situation.duty_police
        if (not leader or not police) and (
            situation.data_level == "none" or (not situation.units and partial_denied)
        ):
            return CheckResult("failed", "指挥中心部分数据不可见。",
                               "zhzx_partial_permission", data_date=day)
    if not leader or not police:
        return CheckResult("issue_detected", "值班领导或值班警力缺报。", data_date=day)
    return CheckResult("ok", "值班领导和值班警力均已填报。", data_date=day)


class AIScheduleExecutor:
    def __init__(
        self, store: AIScheduleStorePort, *, zhzx: DeskZhzxReaderPort | None,
        skills: AIScheduleSkillRunnerPort | None,
        sender: CommunicationDeliveryPort | None, sender_bot_id: str | None,
    ) -> None:
        self._store = store
        self._zhzx = zhzx
        self._skills = skills
        self._sender = sender
        self._sender_bot_id = sender_bot_id

    async def scan_due(self) -> None:
        now = datetime.now(UTC)
        scanned = 0
        for _ in range(20):
            if await self._store.enqueue_due(now) is None:
                break
            scanned += 1
        interrupted = await self._store.reconcile(now)
        _LOG.info("ai_schedule_scan due_count=%s interrupted_count=%s", scanned, interrupted)

    async def execute_run(self, run_id: UUID) -> None:
        started = monotonic()
        run = await self._store.claim(run_id)
        if run is None:
            return
        _LOG.info("ai_schedule_claim run_id=%s schedule_id=%s", run_id, run.schedule_id)
        try:
            result = await self._check(run)
        except AIScheduleError as error:
            result = CheckResult("failed", "巡检执行失败。", error.code)
        except Exception:
            result = CheckResult("failed", "巡检执行失败。", "ai_schedule_check_failed")
        attempt = await self._store.complete_check(run, result)
        _LOG.info(
            "ai_schedule_check run_id=%s status=%s code=%s duration_ms=%s",
            run_id, result.status, result.error_code, int((monotonic() - started) * 1000),
        )
        if attempt is None:
            return
        assert self._sender is not None and self._sender_bot_id is not None
        day = result.data_date or run.data_date
        text = "｜".join((_TARGET_LABELS[run.target_type], day.isoformat(),
                         _STATUS_LABELS[result.status]))
        im_status: IMStatus = "failed"
        remote_id = None
        error_code: str | None = "im_prepare_failed"
        try:
            message = self._sender.prepare_agent_reply(
                delivery_id=run_id, sender_bot_id=self._sender_bot_id,
                recipient_im_user_id=attempt.recipient_im_user_id, text=text,
            )
            im_status, error_code = "unknown", "im_send_unknown"
            # The shared adapter adds a delivery footer. This notification uses only fixed text.
            delivery = await self._sender.send_message_once(replace(message, card_content=text))
            if delivery.state == "accepted":
                im_status, remote_id, error_code = "sent", delivery.remote_message_id, None
            elif delivery.state == "known_rejected":
                im_status, error_code = "failed", delivery.result_code
            else:
                error_code = delivery.result_code
        except Exception:
            # A send that may have reached Zulip is never retried.
            pass
        await self._store.finish_im(
            run_id, attempt.attempt_id, result.status, im_status, remote_id, error_code,
        )
        _LOG.info("ai_schedule_im run_id=%s status=%s code=%s", run_id, im_status, error_code)

    async def _check(self, run: ClaimedRun) -> CheckResult:
        if run.target_type == "work_dispatch_progress":
            dispatch = DispatchTarget.model_validate(run.target_config)
            counts = await self._store.dispatch_counts(run, dispatch.keyword)
            pending, overdue, review = (
                counts["pending_receipts"], counts["overdue"], counts["pending_acceptance"]
            )
            return CheckResult(
                "issue_detected" if pending or overdue or review else "ok",
                f"待回执 {pending} 条，已超期 {overdue} 项，待验收 {review} 项。",
                metrics=counts,
            )
        if run.target_type == "zhzx_duty_status":
            if self._zhzx is None:
                return CheckResult("failed", "指挥中心查询未配置。", "zhzx_not_configured")
            target = ZhzxTarget.model_validate(run.target_config)
            principal = Principal(
                ai_user_id=run.owner_ai_user_id, display_name="", roles=(),
                org_ctx=PrincipalOrgContext(tenant_id=run.tenant_id, directory_user_id=None),
            )
            situation = await self._zhzx.get_situation(principal, run.data_date)
            return _duty_result(situation, target.unit)
        if self._skills is None:
            return CheckResult("failed", "OA 只读功能未配置。", "user_skill_unavailable")
        return await self._skills.run_skill(run, UserSkillTarget.model_validate(run.target_config))
