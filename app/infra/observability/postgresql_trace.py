"""PostgreSQL TracePort and TraceQueryPort implementations."""

from __future__ import annotations

import base64
import hmac
import json
import secrets
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ports.capability_gateway import ErrorCode
from app.ports.trace import (
    TRACE_QUERY_LIMIT,
    SanitizerHookFn,
    TraceCompletenessStatus,
    TraceEvent,
    TraceEventStatus,
    TraceEventType,
    TracePage,
    TracePersistedEvent,
    TraceQueryMode,
    redact_trace_attributes,
)


class TraceSanitizationError(RuntimeError):
    """Raised when trace attributes cannot be sanitized before persistence."""


class PostgreSQLTraceWriter:
    """Persist every semantic TraceEvent exactly once."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        enforce_run_finalization: bool = False,
    ) -> None:
        self._session_factory = session_factory
        self._enforce_run_finalization = enforce_run_finalization
        self._sanitizer: SanitizerHookFn = redact_trace_attributes

    def set_sanitizer(self, hook: SanitizerHookFn) -> None:
        self._sanitizer = hook

    async def record_event(self, event: TraceEvent) -> None:
        await self._persist_event(event, uuid4().hex, once=False)

    async def record_event_once(self, event: TraceEvent, idempotency_key: str) -> None:
        if not idempotency_key:
            raise TraceSanitizationError("trace idempotency key is empty")
        await self._persist_event(event, idempotency_key, once=True)

    async def _persist_event(self, event: TraceEvent, event_id: str, *, once: bool) -> None:
        attributes = self._sanitize_attributes(event.attributes)
        if attributes is None:
            raise TraceSanitizationError("trace attribute sanitization failed")

        async with self._session_factory() as session:
            if self._enforce_run_finalization:
                # Share locks allow concurrent writes but serialize with finalization.
                result = await session.execute(
                    text("""
                    SELECT finalized_at FROM trace_run_manifests
                    WHERE tenant_id=:tenant AND run_id=:run FOR SHARE
                    """),
                    {"tenant": event.tenant_id, "run": event.trace_id},
                )
                if result.scalar_one_or_none() is not None:
                    raise ValueError("trace_run_sealed")
            await session.execute(
                text(
                    "INSERT INTO trace_events"
                    " (event_id, trace_id, task_id, session_id, tenant_id, ai_user_id,"
                    " event_type, status,"
                    " capability_id, error_code, attributes, created_at)"
                    " VALUES"
                    " (:event_id, :trace_id, :task_id, :session_id, :tenant_id,"
                    " :ai_user_id, :event_type,"
                    " :status, :capability_id, :error_code,"
                    " CAST(:attributes AS JSONB), :created_at)"
                    + (" ON CONFLICT (event_id) DO NOTHING" if once else "")
                ),
                {
                    "event_id": event_id,
                    "trace_id": event.trace_id,
                    "task_id": event.task_id,
                    "session_id": event.session_id,
                    "tenant_id": event.tenant_id,
                    "ai_user_id": event.ai_user_id,
                    "event_type": event.event_type,
                    "status": event.status,
                    "capability_id": event.capability_id,
                    "error_code": event.error_code,
                    "attributes": json.dumps(attributes),
                    "created_at": datetime.now(UTC),
                },
            )
            if once:
                row = (
                    (
                        await session.execute(
                            text(
                                "SELECT trace_id, task_id, session_id, tenant_id, ai_user_id, "
                                "event_type, status, capability_id, error_code, attributes "
                                "FROM trace_events WHERE event_id = :event_id"
                            ),
                            {"event_id": event_id},
                        )
                    )
                    .mappings()
                    .one()
                )
                expected = event.model_dump()
                expected["attributes"] = attributes
                if dict(row) != expected:
                    raise TraceSanitizationError("trace idempotency conflict")
            await session.commit()

    def _sanitize_attributes(
        self,
        attributes: dict[str, Any],
    ) -> dict[str, Any] | None:
        try:
            custom_sanitized = self._sanitizer(attributes)
            return redact_trace_attributes(custom_sanitized)
        except Exception:
            return None

    async def start_task_trace(
        self,
        trace_id: str,
        task_id: str,
        session_id: str,
        *,
        tenant_id: str,
        ai_user_id: str,
    ) -> None:
        del tenant_id, ai_user_id
        return None

    async def record_step(
        self,
        trace_id: str,
        task_id: str,
        session_id: str,
        *,
        tenant_id: str,
        ai_user_id: str,
        event_type: TraceEventType,
        status: TraceEventStatus,
        capability_id: str | None = None,
        error_code: ErrorCode | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        await self.record_event(
            TraceEvent(
                trace_id=trace_id,
                task_id=task_id,
                session_id=session_id,
                tenant_id=tenant_id,
                ai_user_id=ai_user_id,
                event_type=event_type,
                status=status,
                capability_id=capability_id,
                error_code=error_code,
                attributes=attributes or {},
            )
        )

    async def record_policy_decision(
        self,
        trace_id: str,
        task_id: str,
        session_id: str,
        *,
        tenant_id: str,
        ai_user_id: str,
        status: TraceEventStatus,
        capability_id: str | None = None,
        error_code: ErrorCode | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        await self.record_event(
            TraceEvent(
                trace_id=trace_id,
                task_id=task_id,
                session_id=session_id,
                tenant_id=tenant_id,
                ai_user_id=ai_user_id,
                event_type="policy_checked",
                status=status,
                capability_id=capability_id,
                error_code=error_code,
                attributes=attributes or {},
            )
        )

    async def record_gateway_call(
        self,
        trace_id: str,
        task_id: str,
        session_id: str,
        *,
        tenant_id: str,
        ai_user_id: str,
        status: TraceEventStatus,
        capability_id: str | None = None,
        error_code: ErrorCode | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        await self.record_event(
            TraceEvent(
                trace_id=trace_id,
                task_id=task_id,
                session_id=session_id,
                tenant_id=tenant_id,
                ai_user_id=ai_user_id,
                event_type="gateway_pre_recorded",
                status=status,
                capability_id=capability_id,
                error_code=error_code,
                attributes=attributes or {},
            )
        )

    async def finalize_task_trace(
        self,
        trace_id: str,
        task_id: str,
        session_id: str,
        *,
        tenant_id: str,
        ai_user_id: str,
        status: TraceEventStatus,
        capability_id: str | None = None,
        error_code: ErrorCode | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        del tenant_id, ai_user_id
        return None


class PostgreSQLTraceReader:
    """Read bounded persisted trace events through parameterized queries."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], *, cursor_key: bytes | None = None
    ) -> None:
        self._session_factory = session_factory
        self._cursor_key = cursor_key or secrets.token_bytes(32)

    async def list_events_page(
        self,
        *,
        tenant_id: str,
        trace_id: str | None = None,
        task_id: str | None = None,
        session_id: str | None = None,
        limit: int = TRACE_QUERY_LIMIT,
        cursor: str | None = None,
        query_mode: TraceQueryMode = "in_progress",
    ) -> TracePage:
        if query_mode not in ("in_progress", "finalized"):
            raise ValueError("invalid_query_mode")
        if not any((trace_id, task_id, session_id)):
            raise ValueError("trace_filter_required")
        size = max(1, min(limit, TRACE_QUERY_LIMIT))
        params: dict[str, Any] = {"tenant_id": tenant_id, "limit": size + 1}
        filters = ["tenant_id=:tenant_id"]
        for key, value in (
            ("trace_id", trace_id),
            ("task_id", task_id),
            ("session_id", session_id),
        ):
            if value is not None:
                filters.append(f"{key}=:{key}")
                params[key] = value
        binding = json.dumps(
            ["trace-page-v1", tenant_id, trace_id, task_id, session_id, query_mode]
        ).encode()
        watermark = None
        if cursor is not None:
            raw = base64.b64decode(cursor, altchars=b"-_", validate=True)
            signature, body = raw[:32], raw[32:]
            if not hmac.compare_digest(
                signature, hmac.digest(self._cursor_key, binding + body, "sha256")
            ):
                raise ValueError("invalid_cursor")
            watermark, created, event = json.loads(body)
            filters.append("(created_at,event_id) > (:created,:event)")
            params.update(created=datetime.fromisoformat(created), event=event)
        status: TraceCompletenessStatus = "in_progress"
        if query_mode == "finalized":
            if not trace_id:
                raise ValueError("finalized_trace_id_required")
            async with self._session_factory() as db:
                seal = (
                    await db.execute(
                        text("""
                    SELECT finalized_at, completeness_status FROM trace_run_manifests
                    WHERE tenant_id=:tenant_id AND run_id=:trace_id
                """),
                        params,
                    )
                ).one_or_none()
            if seal is None or seal[0] is None:
                return TracePage(
                    items=[],
                    query_mode="in_progress",
                    completeness_status="unknown" if seal is None else "in_progress",
                )
            if cursor is not None and watermark != seal[0].isoformat():
                raise ValueError("invalid_watermark")
            watermark = seal[0].isoformat()
            status = seal[1] or "unknown"
        if query_mode == "in_progress":
            watermark = watermark or datetime.now(UTC).isoformat()
            filters.append("created_at <= :watermark")
            params["watermark"] = datetime.fromisoformat(watermark)
        async with self._session_factory() as db:
            rows = (
                await db.execute(
                    text(
                        "SELECT * FROM trace_events WHERE "
                        + " AND ".join(filters)
                        + " ORDER BY created_at,event_id LIMIT :limit"
                    ),
                    params,
                )
            ).all()
        items = [_persisted_event_from_row(row) for row in rows[:size]]
        next_cursor = None
        if len(rows) > size:
            last = items[-1]
            body = json.dumps([watermark, last.created_at.isoformat(), last.event_id]).encode()
            signature = hmac.digest(self._cursor_key, binding + body, "sha256")
            next_cursor = base64.urlsafe_b64encode(signature + body).decode()
        return TracePage(
            items=items,
            next_cursor=next_cursor,
            has_more=next_cursor is not None,
            query_mode=query_mode,
            completeness_status=status,
        )

    async def list_events_by_trace(
        self,
        trace_id: str,
        *,
        tenant_id: str,
        task_id: str | None = None,
        session_id: str | None = None,
        limit: int = TRACE_QUERY_LIMIT,
    ) -> list[TracePersistedEvent]:
        return await self._list_events(
            trace_id=trace_id,
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            limit=limit,
        )

    async def list_events_by_task(
        self,
        task_id: str,
        *,
        tenant_id: str,
        trace_id: str | None = None,
        session_id: str | None = None,
        limit: int = TRACE_QUERY_LIMIT,
    ) -> list[TracePersistedEvent]:
        return await self._list_events(
            trace_id=trace_id,
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            limit=limit,
        )

    async def list_events_by_session(
        self,
        session_id: str,
        *,
        tenant_id: str,
        trace_id: str | None = None,
        task_id: str | None = None,
        limit: int = TRACE_QUERY_LIMIT,
    ) -> list[TracePersistedEvent]:
        return await self._list_events(
            trace_id=trace_id,
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            limit=limit,
        )

    async def _list_events(
        self,
        *,
        tenant_id: str,
        trace_id: str | None,
        task_id: str | None,
        session_id: str | None,
        limit: int,
    ) -> list[TracePersistedEvent]:
        filters: list[str] = []
        parameters: dict[str, str | int] = {
            "tenant_id": tenant_id,
            "limit": max(1, min(limit, TRACE_QUERY_LIMIT)),
        }
        for column, value in (
            ("trace_id", trace_id),
            ("task_id", task_id),
            ("session_id", session_id),
        ):
            if value is not None:
                filters.append(f"{column} = :{column}")
                parameters[column] = value
        if not filters:
            raise ValueError("at least one trace filter is required")
        filters.insert(0, "tenant_id = :tenant_id")

        query = (
            "SELECT event_id, trace_id, task_id, session_id, tenant_id, ai_user_id,"
            " event_type, status,"
            " capability_id, error_code, attributes, created_at"
            " FROM trace_events WHERE "
            + " AND ".join(filters)
            + " ORDER BY created_at ASC, event_id ASC LIMIT :limit"
        )
        async with self._session_factory() as session:
            rows = (await session.execute(text(query), parameters)).fetchall()
        return [_persisted_event_from_row(row) for row in rows]


def _persisted_event_from_row(row: Any) -> TracePersistedEvent:
    mapping = row._mapping
    attributes = mapping["attributes"]
    if isinstance(attributes, str):
        attributes = json.loads(attributes)
    return TracePersistedEvent(
        event_id=mapping["event_id"],
        trace_id=mapping["trace_id"],
        task_id=mapping["task_id"],
        session_id=mapping["session_id"],
        tenant_id=mapping["tenant_id"],
        ai_user_id=mapping["ai_user_id"],
        event_type=mapping["event_type"],
        status=mapping["status"],
        capability_id=mapping["capability_id"],
        error_code=mapping["error_code"],
        attributes=attributes,
        created_at=mapping["created_at"],
    )


__all__ = (
    "PostgreSQLTraceReader",
    "PostgreSQLTraceWriter",
    "TraceSanitizationError",
)
