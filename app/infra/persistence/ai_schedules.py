"""PostgreSQL schedule and run ledger. Writes lock the rule before any run."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import fields
from datetime import UTC, datetime, time, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import RowMapping, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import IMDeliverySettings
from app.infra.jobs.queue_sql import (
    AI_SCHEDULES_EXECUTE_TASK,
    GENERAL_QUEUE,
    QUEUE_SCHEMA,
    cancel_job,
    defer_job,
    read_job_state,
)
from app.ports.ai_schedules import (
    SHANGHAI,
    AIScheduleError,
    AIScheduleRunView,
    AIScheduleView,
    AIScheduleWriteRequest,
    CheckResult,
    CheckStatus,
    ClaimedRun,
    IMAttempt,
    IMRecipientOption,
    IMStatus,
    RunTriggerSource,
    latest_window,
    next_window,
    schedule_not_found,
    window_key,
)
from app.ports.auth import Principal
from app.ports.im_deliveries import DeliveryBinding

_TASKS = "public.ai_scheduled_tasks"
_RUNS = "public.ai_schedule_runs"
_OWNER = "tenant_id=:tenant AND owner_ai_user_id=:owner"
AI_SCHEDULE_OWNER_LIMIT = 30
AI_SCHEDULE_LIST_LIMIT = 50
_ACTION_FIELDS = (
    "notify_in_app", "notify_im", "im_recipient_ai_user_id", "remind_condition",
    "target_type", "target_config",
)
_BINDING_COLUMNS = ", ".join(field.name for field in fields(DeliveryBinding))
_IM_FIELDS = (
    "im_provider", "im_instance_id", "im_realm_id", "im_initiator_binding_id",
    "im_initiator_mapping_version", "im_recipient_binding_id", "im_recipient_mapping_version",
)
_IM_COLUMNS = ", ".join(_IM_FIELDS)
_RULE_VIEWS = f"""
    SELECT s.*, row_to_json(latest) AS latest_run FROM {_TASKS} s
    LEFT JOIN LATERAL (
        SELECT r.*, s.name AS schedule_name FROM {_RUNS} r
        WHERE r.schedule_id=s.schedule_id AND r.tenant_id=s.tenant_id
          AND r.owner_ai_user_id=s.owner_ai_user_id
        ORDER BY r.created_at DESC, r.run_id DESC LIMIT 1
    ) latest ON true
    WHERE s.tenant_id=:tenant AND s.owner_ai_user_id=:owner
"""
_RUN_VIEWS = f"""
    SELECT r.*, s.name AS schedule_name FROM {_RUNS} r
    JOIN {_TASKS} s USING (schedule_id, tenant_id, owner_ai_user_id)
    WHERE r.tenant_id=:tenant AND r.owner_ai_user_id=:owner
"""


def _scope(principal: Principal) -> dict[str, str]:
    return {"tenant": principal.org_ctx.tenant_id, "owner": principal.ai_user_id}


async def _row(
    session: AsyncSession, sql: str, **params: Any,
) -> RowMapping | None:
    return (await session.execute(text(sql), params)).mappings().one_or_none()


async def _rows(session: AsyncSession, sql: str, **params: Any) -> list[RowMapping]:
    return list((await session.execute(text(sql), params)).mappings())


def _run_not_found() -> AIScheduleError:
    return AIScheduleError("ai_schedule_run_not_found", 404, "巡检记录不存在。")


class PostgreSQLAIScheduleStore:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], im_delivery: IMDeliverySettings | None,
    ) -> None:
        self._sessions = sessions
        self._im = im_delivery
        self._recipient_labels = dict(im_delivery.recipients) if im_delivery is not None else {}

    @asynccontextmanager
    async def _session(self, *, write: bool = False) -> AsyncIterator[AsyncSession]:
        try:
            async with self._sessions() as session:
                yield session
                if write:
                    await session.commit()
        except SQLAlchemyError:
            raise AIScheduleError(
                "ai_schedule_store_unavailable", 503, "巡检服务暂不可用。",
            ) from None

    async def _own_rule(
        self, session: AsyncSession, principal: Principal, schedule_id: UUID, *, lock: bool = False,
    ) -> RowMapping:
        clause = " FOR UPDATE" if lock else ""
        rule = await _row(
            session, f"SELECT * FROM {_TASKS} WHERE schedule_id=:id AND {_OWNER}" + clause,
            id=schedule_id, **_scope(principal),
        )
        if rule is None:
            raise schedule_not_found()
        return rule

    async def _lock_parent(self, session: AsyncSession, run_id: UUID) -> RowMapping | None:
        return await _row(
            session, f"SELECT * FROM {_TASKS} WHERE schedule_id="
            f"(SELECT schedule_id FROM {_RUNS} WHERE run_id=:id) FOR UPDATE",
            id=run_id,
        )

    async def _bindings(
        self, session: AsyncSession, tenant: str, users: list[str], *, lock: bool = False,
    ) -> dict[str, DeliveryBinding]:
        if self._im is None or tenant != "default":
            return {}
        clause = " FOR SHARE" if lock else ""
        rows = await _rows(
            session,
            f"SELECT {_BINDING_COLUMNS} FROM public.im_account_bindings "
            "WHERE tenant_id=:tenant AND ai_user_id=ANY(CAST(:users AS text[])) "
            "AND provider='zulip' AND im_instance_id=:instance AND realm_id=:realm "
            "AND status='active' ORDER BY binding_id" + clause,
            tenant=tenant, users=users, instance=self._im.im_instance_id, realm=self._im.realm_id,
        )
        return {row["ai_user_id"]: DeliveryBinding(**dict(row)) for row in rows}

    async def _binding_pair(
        self, session: AsyncSession, tenant: str, owner: str, recipient: str,
    ) -> tuple[DeliveryBinding, DeliveryBinding] | None:
        if recipient != owner and recipient not in self._recipient_labels:
            return None
        bindings = await self._bindings(session, tenant, [owner, recipient], lock=True)
        if owner not in bindings or recipient not in bindings:
            return None
        return bindings[owner], bindings[recipient]

    @staticmethod
    def _snapshot(owner: DeliveryBinding, recipient: DeliveryBinding) -> dict[str, Any]:
        return dict(zip(_IM_FIELDS, (
            owner.provider, owner.im_instance_id, owner.realm_id,
            owner.binding_id, owner.version, recipient.binding_id, recipient.version,
        ), strict=True))

    async def im_options(self, principal: Principal) -> tuple[bool, list[IMRecipientOption]]:
        directory_user_id = principal.org_ctx.directory_user_id
        if principal.org_ctx.tenant_id != "default" or not directory_user_id:
            return False, []
        owner = principal.ai_user_id
        labels = {**self._recipient_labels, owner: principal.display_name or "本人"}
        async with self._session() as session:
            bindings = await self._bindings(session, principal.org_ctx.tenant_id, list(labels))
        owner_binding = bindings.get(owner)
        if owner_binding is None or owner_binding.directory_user_id != directory_user_id:
            return False, []
        return True, [
            IMRecipientOption(ai_user_id=user, display_name=labels[user], is_self=user == owner)
            for user in (owner, *(user for user in self._recipient_labels if user != owner))
            if user in bindings
        ]

    def _view(self, row: RowMapping, principal: Principal) -> AIScheduleView:
        recipient = row["im_recipient_ai_user_id"]
        return AIScheduleView.model_validate(dict(
            row, run_time=row["run_time"].strftime("%H:%M"),
            im_recipient_display_name=(
                principal.display_name or "本人" if recipient == principal.ai_user_id
                else self._recipient_labels.get(recipient)
            ),
        ))

    async def _rule_view(
        self, session: AsyncSession, principal: Principal, schedule_id: UUID,
    ) -> AIScheduleView:
        row = await _row(
            session, _RULE_VIEWS + " AND s.schedule_id=:id", id=schedule_id, **_scope(principal),
        )
        assert row is not None
        return self._view(row, principal)

    async def list_schedules(self, principal: Principal) -> list[AIScheduleView]:
        async with self._session() as session:
            rows = await _rows(
                session, _RULE_VIEWS + " ORDER BY s.created_at DESC, s.schedule_id DESC LIMIT :lim",
                lim=AI_SCHEDULE_LIST_LIMIT, **_scope(principal),
            )
        return [self._view(row, principal) for row in rows]

    async def require_schedule(self, principal: Principal, schedule_id: UUID) -> None:
        async with self._session() as session:
            await self._own_rule(session, principal, schedule_id)

    async def _verify_im_write(
        self, session: AsyncSession, principal: Principal, recipient: str | None,
    ) -> dict[str, Any]:
        directory_user_id = principal.org_ctx.directory_user_id
        if self._im is None or principal.org_ctx.tenant_id != "default":
            raise AIScheduleError("im_unconfigured", 409, "当前环境未配置 IM 提醒。")
        if not directory_user_id or not recipient:
            raise AIScheduleError("im_binding_changed", 409, "IM 绑定或收件授权不可用。")
        pair = await self._binding_pair(
            session, principal.org_ctx.tenant_id, principal.ai_user_id, recipient,
        )
        if pair is None or pair[0].directory_user_id != directory_user_id:
            raise AIScheduleError("im_binding_changed", 409, "IM 绑定或收件授权不可用。")
        return self._snapshot(*pair)

    async def write(
        self, principal: Principal, request: AIScheduleWriteRequest, schedule_id: UUID | None,
    ) -> AIScheduleView:
        async with self._session(write=True) as session:
            current = (
                await self._own_rule(session, principal, schedule_id, lock=True)
                if schedule_id is not None else None
            )
            now = datetime.now(UTC)
            run_time = time.fromisoformat(request.run_time)
            changed = current is None or any(
                (
                    json.dumps(current[key], sort_keys=True)
                    != json.dumps(request.target_config, sort_keys=True)
                    if key == "target_config" else current[key] != getattr(request, key)
                )
                for key in _ACTION_FIELDS
            )
            snapshot: dict[str, Any] = dict.fromkeys(_IM_FIELDS)
            if request.notify_im:
                snapshot = await self._verify_im_write(
                    session, principal, request.im_recipient_ai_user_id,
                )
                if current is not None and any(
                    current[key] != value for key, value in snapshot.items()
                ):
                    changed = True
            due = None
            if request.enabled:
                if current is None or not current["enabled"] or (
                    (current["frequency"], current["weekdays"], current["run_time"])
                    != (request.frequency, request.weekdays, run_time)
                ):
                    due = next_window(request.weekdays, run_time, now)
                else:
                    due = current["next_run_at"]
            rule_id = schedule_id or uuid4()
            params = {
                **request.model_dump(exclude={"action_confirmed"}), **snapshot, **_scope(principal),
                "id": rule_id, "run_time": run_time, "next_run_at": due, "now": now,
                "target_config": json.dumps(request.target_config, ensure_ascii=False),
                "confirmed": now,
            }
            if current is None:
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                    {
                        "key": json.dumps([
                            "ai_scheduled_tasks", principal.org_ctx.tenant_id, principal.ai_user_id,
                        ]),
                    },
                )
                total = int(
                    (
                        await session.execute(
                            text(f"SELECT count(*) FROM {_TASKS} WHERE {_OWNER}"),
                            _scope(principal),
                        )
                    ).scalar_one()
                )
                if total >= AI_SCHEDULE_OWNER_LIMIT:
                    raise AIScheduleError(
                        "ai_schedule_limit_reached", 409, "巡检规则数量已达上限。",
                    )
                await session.execute(text(f"""
                    INSERT INTO {_TASKS} (
                        schedule_id, tenant_id, owner_ai_user_id, name, enabled, frequency,
                        weekdays, run_time, next_run_at, target_type, target_config,
                        remind_condition, notify_in_app, notify_im, im_recipient_ai_user_id,
                        {_IM_COLUMNS}, action_confirmed_at, created_at, updated_at
                    ) VALUES (
                        :id, :tenant, :owner, :name, :enabled, :frequency,
                        CAST(:weekdays AS smallint[]), :run_time, :next_run_at, :target_type,
                        CAST(:target_config AS jsonb), :remind_condition,
                        :notify_in_app, :notify_im,
                        :im_recipient_ai_user_id, {", ".join(":" + key for key in _IM_FIELDS)},
                        :confirmed, :now, :now
                    )
                """), params)
            else:
                if not changed:
                    params["confirmed"] = current["action_confirmed_at"]
                await session.execute(text(f"""
                    UPDATE {_TASKS} SET name=:name, enabled=:enabled, frequency=:frequency,
                        weekdays=CAST(:weekdays AS smallint[]), run_time=:run_time,
                        next_run_at=:next_run_at, target_type=:target_type,
                        target_config=CAST(:target_config AS jsonb),
                        remind_condition=:remind_condition,
                        notify_in_app=:notify_in_app, notify_im=:notify_im,
                        im_recipient_ai_user_id=:im_recipient_ai_user_id,
                        {", ".join(f"{key}=:{key}" for key in _IM_FIELDS)},
                        action_confirmed_at=:confirmed, updated_at=:now
                    WHERE schedule_id=:id
                """), params)
                if changed:
                    await self._cancel_queued(session, rule_id, scheduled_only=False)
                elif current["enabled"] and not request.enabled:
                    await self._cancel_queued(session, rule_id, scheduled_only=True)
            return await self._rule_view(session, principal, rule_id)

    async def toggle(
        self, principal: Principal, schedule_id: UUID, enabled: bool,
    ) -> AIScheduleView:
        async with self._session(write=True) as session:
            rule = await self._own_rule(session, principal, schedule_id, lock=True)
            if rule["enabled"] != enabled:
                if enabled and rule["notify_im"]:
                    await self._verify_im_write(
                        session, principal, rule["im_recipient_ai_user_id"],
                    )
                now = datetime.now(UTC)
                due = next_window(rule["weekdays"], rule["run_time"], now) if enabled else None
                await session.execute(text(
                    f"UPDATE {_TASKS} SET enabled=:enabled, next_run_at=:due, updated_at=:now "
                    "WHERE schedule_id=:id"
                ), {"enabled": enabled, "due": due, "now": now, "id": schedule_id})
                if not enabled:
                    await self._cancel_queued(session, schedule_id, scheduled_only=True)
            return await self._rule_view(session, principal, schedule_id)

    async def delete(self, principal: Principal, schedule_id: UUID) -> None:
        async with self._session(write=True) as session:
            await self._own_rule(session, principal, schedule_id, lock=True)
            active = await _row(
                session, f"SELECT run_id FROM {_RUNS} WHERE schedule_id=:id "
                "AND (status='running' OR im_status='sending') LIMIT 1", id=schedule_id,
            )
            if active is not None:
                raise AIScheduleError(
                    "ai_schedule_run_in_progress", 409, "巡检进行中，请稍后删除。",
                )
            await self._cancel_queued(session, schedule_id, scheduled_only=False)
            await session.execute(
                text(f"DELETE FROM {_TASKS} WHERE schedule_id=:id"), {"id": schedule_id},
            )

    async def _cancel_queued(
        self, session: AsyncSession, schedule_id: UUID, *, scheduled_only: bool,
    ) -> None:
        clause = " AND trigger_source='scheduled'" if scheduled_only else ""
        queued = await _rows(
            session, f"UPDATE {_RUNS} SET status='cancelled', finished_at=clock_timestamp() "
            "WHERE schedule_id=:id AND status='queued'" + clause + " RETURNING queue_job_id",
            id=schedule_id,
        )
        for row in queued:
            if row["queue_job_id"] is not None:
                await cancel_job(session, row["queue_job_id"], abort=False)

    async def _enqueue(
        self, session: AsyncSession, schedule_id: UUID, source: RunTriggerSource, key: str,
        scheduled_for: datetime | None = None,
    ) -> UUID:
        inserted = await _row(
            session, f"""
            INSERT INTO {_RUNS} (
                run_id, schedule_id, tenant_id, owner_ai_user_id, trigger_source, window_key,
                scheduled_for, action_confirmed_at, status
            )
            SELECT :run_id, schedule_id, tenant_id, owner_ai_user_id, :source, :key,
                   CAST(:scheduled_for AS timestamptz), action_confirmed_at, 'queued'
            FROM {_TASKS} WHERE schedule_id=:id
            ON CONFLICT (schedule_id, trigger_source, window_key) DO NOTHING RETURNING run_id
            """,
            run_id=uuid4(), id=schedule_id, source=source, key=key, scheduled_for=scheduled_for,
        )
        if inserted is None:
            existing = await _row(
                session, f"SELECT run_id FROM {_RUNS} WHERE schedule_id=:id "
                "AND trigger_source=:source AND window_key=:key", id=schedule_id, source=source,
                key=key,
            )
            assert existing is not None
            return cast(UUID, existing["run_id"])
        run_id = cast(UUID, inserted["run_id"])
        job_id = await defer_job(
            session, queue_name=GENERAL_QUEUE, task_name=AI_SCHEDULES_EXECUTE_TASK,
            args={"run_id": str(run_id)},
        )
        await session.execute(
            text(f"UPDATE {_RUNS} SET queue_job_id=:job WHERE run_id=:id"),
            {"job": job_id, "id": run_id},
        )
        return run_id

    async def enqueue_due(self, now: datetime) -> UUID | None:
        async with self._session(write=True) as session:
            rule = await _row(
                session, f"SELECT schedule_id, weekdays, run_time FROM {_TASKS} "
                "WHERE enabled AND next_run_at<=:now ORDER BY next_run_at, schedule_id "
                "LIMIT 1 FOR UPDATE SKIP LOCKED", now=now,
            )
            if rule is None:
                return None
            weekdays, run_time = rule["weekdays"], rule["run_time"]
            due = latest_window(weekdays, run_time, now)
            await session.execute(
                text(f"UPDATE {_TASKS} SET next_run_at=:next WHERE schedule_id=:id"),
                {"next": next_window(weekdays, run_time, now), "id": rule["schedule_id"]},
            )
            return await self._enqueue(
                session, rule["schedule_id"], "scheduled", window_key(due), scheduled_for=due,
            )

    async def enqueue_manual(
        self, principal: Principal, schedule_id: UUID, key: UUID,
    ) -> AIScheduleRunView:
        async with self._session(write=True) as session:
            rule = await self._own_rule(session, principal, schedule_id, lock=True)
            existing = await _row(
                session, f"SELECT run_id FROM {_RUNS} WHERE schedule_id=:id "
                "AND trigger_source='manual' AND window_key=:key",
                id=schedule_id, key=str(key),
            )
            if existing is not None:
                return await self._get_run(session, principal, cast(UUID, existing["run_id"]))
            if rule["notify_im"]:
                await self._verify_im_write(session, principal, rule["im_recipient_ai_user_id"])
            run_id = await self._enqueue(session, schedule_id, "manual", str(key))
            return await self._get_run(session, principal, run_id)

    async def _get_run(
        self, session: AsyncSession, principal: Principal, run_id: UUID,
    ) -> AIScheduleRunView:
        row = await _row(session, _RUN_VIEWS + " AND r.run_id=:id", id=run_id, **_scope(principal))
        if row is None:
            raise _run_not_found()
        return AIScheduleRunView.model_validate(row)

    async def get_run(self, principal: Principal, run_id: UUID) -> AIScheduleRunView:
        async with self._session() as session:
            return await self._get_run(session, principal, run_id)

    async def runs(
        self, principal: Principal, schedule_id: UUID, limit: int,
    ) -> list[AIScheduleRunView]:
        async with self._session() as session:
            await self._own_rule(session, principal, schedule_id)
            rows = await _rows(
                session, _RUN_VIEWS + " AND r.schedule_id=:id "
                "ORDER BY r.created_at DESC, r.run_id DESC LIMIT :limit",
                id=schedule_id, limit=limit, **_scope(principal),
            )
        return [AIScheduleRunView.model_validate(row) for row in rows]

    async def notifications(self, principal: Principal) -> list[AIScheduleRunView]:
        async with self._session() as session:
            rows = await _rows(
                session, _RUN_VIEWS + " AND r.in_app_status='delivered' "
                "ORDER BY r.created_at DESC, r.run_id DESC LIMIT 20", **_scope(principal),
            )
        return [AIScheduleRunView.model_validate(row) for row in rows]

    async def acknowledge(self, principal: Principal, run_id: UUID) -> AIScheduleRunView:
        async with self._session(write=True) as session:
            row = await _row(
                session, f"UPDATE {_RUNS} SET in_app_status='acknowledged', "
                "acknowledged_at=COALESCE(acknowledged_at, clock_timestamp()) "
                f"WHERE run_id=:id AND {_OWNER} AND in_app_status IN ('delivered','acknowledged') "
                "RETURNING run_id", id=run_id, **_scope(principal),
            )
            if row is None:
                raise _run_not_found()
            return await self._get_run(session, principal, run_id)

    async def claim(self, run_id: UUID) -> ClaimedRun | None:
        async with self._session(write=True) as session:
            rule = await self._lock_parent(session, run_id)
            if rule is None:
                return None
            queued = await _row(
                session, f"SELECT * FROM {_RUNS} WHERE run_id=:id AND status='queued' FOR UPDATE",
                id=run_id,
            )
            if queued is None:
                return None
            if (
                queued["action_confirmed_at"] != rule["action_confirmed_at"]
                or (queued["trigger_source"] == "scheduled" and not rule["enabled"])
            ):
                await session.execute(
                    text(f"UPDATE {_RUNS} SET status='cancelled', finished_at=clock_timestamp() "
                         "WHERE run_id=:id AND status='queued'"),
                    {"id": run_id},
                )
                return None
            now, token = datetime.now(UTC), uuid4()
            row = await _row(
                session, f"UPDATE {_RUNS} SET status='running', started_at=:now, "
                "claim_token=:token WHERE run_id=:id AND status='queued' RETURNING *",
                now=now, token=token, id=run_id,
            )
            if row is None:
                return None
            base_instant = now
            if rule["target_type"] == "zhzx_duty_status" and row["scheduled_for"] is not None:
                base_instant = row["scheduled_for"]
            return ClaimedRun(
                run_id=run_id, schedule_id=row["schedule_id"], claim_token=token,
                tenant_id=row["tenant_id"], owner_ai_user_id=row["owner_ai_user_id"],
                target_type=rule["target_type"], target_config=rule["target_config"],
                action_confirmed_at=row["action_confirmed_at"],
                remind_condition=rule["remind_condition"], notify_in_app=rule["notify_in_app"],
                notify_im=rule["notify_im"],
                data_date=base_instant.astimezone(SHANGHAI).date(),
            )

    async def dispatch_counts(self, run: ClaimedRun, keyword: str) -> dict[str, int]:
        async with self._session() as session:
            row = await _row(session, """
                SELECT COUNT(DISTINCT w.work_object_id) AS total,
                       COUNT(r.relation_id) AS pending_receipts,
                       COUNT(DISTINCT w.work_object_id) FILTER (
                           WHERE w.due_at < now() AND w.status <> 'awaiting_acceptance'
                       ) AS overdue,
                       COUNT(DISTINCT w.work_object_id) FILTER (
                           WHERE w.status='awaiting_acceptance'
                       ) AS pending_acceptance
                FROM public.work_objects w
                LEFT JOIN public.work_object_handling_relations r
                    ON r.tenant_id=w.tenant_id AND r.work_object_id=w.work_object_id
                    AND r.superseded_at IS NULL AND r.submitted_at IS NULL
                WHERE w.tenant_id=:tenant AND w.initiator_ai_user_id=:owner
                  AND w.state_authority='internal' AND w.source_kind='manual_dispatch'
                  AND w.status IN ('assigned','department_pending','in_progress',
                                   'awaiting_department_review','awaiting_acceptance')
                  AND strpos(lower(w.title), lower(:keyword)) > 0
            """, tenant=run.tenant_id, owner=run.owner_ai_user_id, keyword=keyword)
        assert row is not None
        return dict(row)

    async def complete_check(self, run: ClaimedRun, result: CheckResult) -> IMAttempt | None:
        async with self._session(write=True) as session:
            rule = await _row(
                session, f"SELECT * FROM {_TASKS} WHERE schedule_id=:id FOR UPDATE",
                id=run.schedule_id,
            )
            if rule is None:
                return None
            active = await _row(
                session, f"SELECT run_id FROM {_RUNS} WHERE run_id=:id "
                "AND status='running' AND claim_token=:token AND im_status='not_needed' FOR UPDATE",
                id=run.run_id, token=run.claim_token,
            )
            if active is None:
                return None
            credential_invalid = result.status == "credential_invalid"
            remind = (
                result.status in ("ok", "issue_detected")
                and (run.remind_condition == "always" or result.status == "issue_detected")
            )
            in_app = credential_invalid or (remind and run.notify_in_app)
            attempt = None
            im_status, im_code = "not_needed", None
            if not credential_invalid and remind and (run.notify_im or rule["notify_im"]):
                if rule["action_confirmed_at"] != run.action_confirmed_at:
                    im_status, im_code = "failed", "im_action_changed"
                elif self._im is None:
                    im_status, im_code = "skipped_unconfigured", "im_unconfigured"
                else:
                    pair = await self._binding_pair(
                        session, run.tenant_id, run.owner_ai_user_id,
                        rule["im_recipient_ai_user_id"],
                    )
                    if pair is None or any(
                        rule[key] != value for key, value in self._snapshot(*pair).items()
                    ):
                        im_status, im_code = "failed", "im_binding_changed"
                    else:
                        im_status = "sending"
                        attempt = IMAttempt(uuid4(), pair[1].im_user_id)
            now = datetime.now(UTC)
            await session.execute(text(f"""
                UPDATE {_RUNS} SET status=:status, finished_at=:finished, data_date=:day,
                    summary=:summary, metrics=CAST(:metrics AS jsonb), error_code=:error_code,
                    in_app_status=:in_app_status, im_status=:im_status, im_error_code=:im_code,
                    im_attempt_id=:attempt, im_attempt_started_at=:attempt_started
                WHERE run_id=:id AND status='running' AND claim_token=:token
            """), {
                "id": run.run_id, "token": run.claim_token,
                "day": result.data_date or run.data_date,
                "status": "running" if attempt else result.status,
                "finished": None if attempt else now,
                "summary": result.summary, "metrics": json.dumps(dict(result.metrics or {})),
                "error_code": result.error_code,
                "in_app_status": "delivered" if in_app else "not_needed",
                "im_status": im_status, "im_code": im_code,
                "attempt": attempt.attempt_id if attempt else None,
                "attempt_started": now if attempt else None,
            })
            return attempt

    async def finish_im(
        self, run_id: UUID, attempt_id: UUID, check_status: CheckStatus,
        im_status: IMStatus, remote_message_id: str | None, error_code: str | None,
    ) -> None:
        async with self._session(write=True) as session:
            await session.execute(text(f"""
                UPDATE {_RUNS} SET status=:status, finished_at=clock_timestamp(),
                    im_status=:im_status, im_remote_message_id=:remote_id, im_error_code=:code
                WHERE run_id=:id AND im_attempt_id=:attempt AND im_status='sending'
            """), {
                "status": check_status, "im_status": im_status, "remote_id": remote_message_id,
                "code": error_code, "id": run_id, "attempt": attempt_id,
            })

    async def reconcile(self, now: datetime) -> int:
        stale = now - timedelta(minutes=6)
        async with self._session() as session:
            candidates = await _rows(session, f"""
                SELECT r.run_id FROM {_RUNS} r
                LEFT JOIN {QUEUE_SCHEMA}.procrastinate_jobs q ON q.id=r.queue_job_id
                WHERE (r.status='running' AND r.started_at<:stale)
                   OR (r.status='queued' AND q.status IS DISTINCT FROM 'todo')
            """, stale=stale)
        interrupted = 0
        for candidate in candidates:
            async with self._session(write=True) as session:
                run_id = candidate["run_id"]
                if await self._lock_parent(session, run_id) is None:
                    continue
                row = await _row(
                    session, f"SELECT * FROM {_RUNS} WHERE run_id=:id FOR UPDATE", id=run_id,
                )
                if row is None:
                    continue
                if row["status"] == "queued":
                    queue_id = row["queue_job_id"]
                    queue = (
                        await read_job_state(session, queue_id) if queue_id is not None else None
                    )
                    if queue is not None and not queue.finished and not (
                        queue.status == "doing" and queue.started_at is not None
                        and now - queue.started_at >= timedelta(minutes=2)
                    ):
                        continue
                    claim_condition = "status='queued'"
                elif row["status"] != "running" or row["started_at"] >= stale:
                    continue
                else:
                    claim_condition = "status='running' AND claim_token=:token"
                changed = await _row(session, f"""
                    UPDATE {_RUNS} SET status='failed', finished_at=:now,
                        summary='巡检执行中断。', error_code='worker_interrupted',
                        im_error_code=CASE WHEN im_status='sending' THEN 'worker_interrupted'
                                           ELSE im_error_code END,
                        im_status=CASE WHEN im_status='sending' THEN 'unknown' ELSE im_status END
                    WHERE run_id=:id AND {claim_condition}
                    RETURNING run_id
                """, now=now, id=run_id, token=row["claim_token"])
                interrupted += int(changed is not None)
        return interrupted
