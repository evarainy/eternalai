"""Independent run receipts and comparison against persisted lifecycle evidence."""

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ports.trace import (
    TraceAttemptExpectation,
    TraceCompletenessReport,
    TraceReviewNote,
    TraceRunManifest,
    redact_trace_attributes,
)
from app.user_memories import sensitive_kind


def reconcile_completeness(
    manifest: TraceRunManifest,
    events: Iterable[dict[str, Any]],
) -> TraceCompletenessReport:
    expected = set(manifest.attempts)
    observed: dict[TraceAttemptExpectation, list[str]] = defaultdict(list)
    missing_identity = 0
    for event in events:
        try:
            attempt = TraceAttemptExpectation.model_validate(
                {key: event.get(key) for key in TraceAttemptExpectation.model_fields}
            )
        except ValidationError:
            missing_identity += 1
            continue
        observed[attempt].append(event.get("lifecycle_phase", "unknown"))
    invalid = set()
    for attempt, phases in observed.items():
        if phases[:1] == ["proposed"]:
            phases = phases[1:]
        if phases not in (["rejected"], ["reused"], ["dispatched", "executing", "returned"]):
            invalid.add(attempt)
    missing = expected - observed.keys()
    unexpected = observed.keys() - expected
    incomplete = bool(missing or unexpected or invalid or missing_identity)
    return TraceCompletenessReport(
        run_id=manifest.run_id,
        start_receipt=manifest.start_receipt,
        plan_digest=manifest.plan_digest,
        expected_count=len(expected),
        observed_count=len(observed),
        missing=tuple(sorted(missing, key=str)),
        unexpected=tuple(sorted(unexpected, key=str)),
        invalid=tuple(sorted(invalid, key=str)),
        unattributed_events=missing_identity,
        status=(
            "unknown"
            if manifest.finalized_at is None
            else "incomplete"
            if incomplete
            else "complete"
        ),
    )


class PostgreSQLTraceReviewStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def record_run_start(self, manifest: TraceRunManifest) -> None:
        if manifest.attempts or manifest.finalized_at is not None:
            raise ValueError("invalid_run_start")
        async with self._sessions.begin() as db:
            await db.execute(
                text("""
                INSERT INTO trace_run_manifests (tenant_id,run_id,start_receipt,plan_digest)
                VALUES (:tenant_id,:run_id,:start_receipt,:plan_digest)
            """),
                manifest.model_dump(),
            )

    async def record_pre_dispatch(
        self, *, tenant_id: str, run_id: str, attempt: TraceAttemptExpectation
    ) -> None:
        async with self._sessions.begin() as db:
            result = await db.execute(
                text("""
                UPDATE trace_run_manifests
                SET attempts=attempts || jsonb_build_array(CAST(:attempt AS jsonb))
                WHERE tenant_id=:tenant AND run_id=:run AND finalized_at IS NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM jsonb_array_elements(attempts) a
                    WHERE a->>'logical_branch_id'=:branch AND a->>'attempt_id'=:attempt_id
                  )
                RETURNING run_id
            """),
                {
                    "tenant": tenant_id,
                    "run": run_id,
                    "attempt": attempt.model_dump_json(),
                    "attempt_id": attempt.attempt_id,
                    "branch": attempt.logical_branch_id,
                },
            )
            if result.scalar_one_or_none() is None:
                raise ValueError("missing_sealed_or_duplicate_attempt")

    async def finalize_run(self, *, tenant_id: str, run_id: str) -> None:
        async with self._sessions.begin() as db:
            result = await db.execute(
                text("""
                UPDATE trace_run_manifests SET finalized_at=clock_timestamp()
                WHERE tenant_id=:tenant AND run_id=:run AND finalized_at IS NULL
                RETURNING tenant_id,run_id,start_receipt,plan_digest,attempts,finalized_at
            """),
                {"tenant": tenant_id, "run": run_id},
            )
            row = result.mappings().one_or_none()
            if row is None:
                raise ValueError("missing_or_sealed_run")
            # The update waits for all shared writer locks. Reconcile once before
            # commit so paging the sealed set never scans all events again.
            report = await self._compare(db, TraceRunManifest.model_validate(row))
            await db.execute(
                text("""
                UPDATE trace_run_manifests SET completeness_status=:status
                WHERE tenant_id=:tenant AND run_id=:run
            """),
                {"tenant": tenant_id, "run": run_id, "status": report.status},
            )

    async def reconcile_completeness(
        self, *, tenant_id: str, run_id: str
    ) -> TraceCompletenessReport:
        params = {"tenant": tenant_id, "run": run_id}
        async with self._sessions() as db:
            row = (
                (
                    await db.execute(
                        text("""
                SELECT tenant_id,run_id,start_receipt,plan_digest,attempts,finalized_at
                FROM trace_run_manifests WHERE tenant_id=:tenant AND run_id=:run
            """),
                        params,
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return TraceCompletenessReport(run_id=run_id, status="unknown")
            return await self._compare(db, TraceRunManifest.model_validate(row))

    @staticmethod
    async def _compare(db: AsyncSession, manifest: TraceRunManifest) -> TraceCompletenessReport:
        events = await db.scalars(
            text("""
                SELECT attributes FROM trace_events WHERE tenant_id=:tenant AND trace_id=:run
                AND (attributes ? 'lifecycle_phase' OR event_type IN
                    ('gateway_pre_recorded','adapter_called','gateway_post_recorded'))
                ORDER BY created_at,event_id
            """),
            {"tenant": manifest.tenant_id, "run": manifest.run_id},
        )
        return reconcile_completeness(manifest, events)

    async def add_review_note(self, note: TraceReviewNote) -> None:
        if (
            sensitive_kind(note.note)
            or redact_trace_attributes({"note": note.note})["note"] != note.note
        ):
            raise ValueError("unsafe_note")
        async with self._sessions.begin() as db:
            await db.execute(
                text("""
                INSERT INTO trace_review_notes
                    (tenant_id,run_id,note_id,author,note,created_at)
                VALUES (:tenant_id,:run_id,:note_id,:author,:note,:created_at)
            """),
                note.model_dump(),
            )

    async def list_review_notes(self, *, tenant_id: str, run_id: str) -> list[TraceReviewNote]:
        # The task's intent event links the run before its first lifecycle event or seal.
        async with self._sessions() as db:
            rows = await db.execute(
                text("""
                SELECT * FROM trace_review_notes
                WHERE tenant_id=:tenant AND run_id IN (:run, (
                    SELECT min(trace_id) FROM trace_events
                    WHERE tenant_id=:tenant AND event_type='intent_parsed'
                      AND attributes->>'decision_engine'='v2' AND attributes->>'run_id'=:run
                      AND EXISTS (
                          SELECT 1 FROM trace_run_manifests
                          WHERE tenant_id=:tenant AND run_id=:run
                      )
                    HAVING count(DISTINCT trace_id)=1
                ))
                ORDER BY created_at,note_id
            """),
                {"tenant": tenant_id, "run": run_id},
            )
            return [TraceReviewNote.model_validate(row) for row in rows.mappings()]
