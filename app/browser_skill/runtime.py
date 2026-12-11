"""Bounded durable READ_ONLY worker. Provider/model IO never runs in a DB transaction."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from app.browser_skill.models import (
    ActionCommand,
    BrowserOwner,
    DispatchReceipt,
    PageEvidence,
    ReadSpec,
    ScopeStamp,
)
from app.browser_skill.repair import FormalRepairObservation, RepairFailureReason
from app.browser_skill.site_rules import SiteStepRule
from app.browser_skill.trajectory import RunTeachingStep
from app.ports.browser_fill_stop import FillStopReport
from app.ports.browser_profile_store import BrowserProfileStorePort
from app.ports.browser_read_execution import (
    BrowserCaptureResolution,
    BrowserHandoffCheck,
    BrowserReadExecutionError,
    BrowserReadExecutionPort,
)
from app.ports.browser_run_store import (
    BrowserRunStoreError,
    BrowserRunStorePort,
    HandoffRecord,
    HandoffSeal,
    RunSnapshot,
    checked_run_id,
)
from app.ports.browser_store import BrowserLeaseError
from app.ports.credential_vault import BrowserAuthorizationError

# Frozen M3 worker constants, not configuration.
HANDOFF_POLL_SECONDS = 3
HANDOFF_CHECK_TIMEOUT_SECONDS = 30
# Concurrent cancel/check requests are monotonic and finite; re-decide on fresh facts.
_HANDOFF_REDECIDE = frozenset({"browser_run_cancel_requested", "browser_run_stale"})
# Before the seal the only concurrent writer is the owner's one-time cancel
# request; a few fresh re-reads settle it, anything beyond is a real conflict.
_SEAL_REDECIDE_ATTEMPTS = 3


def _handoff_candidate(run: RunSnapshot) -> bool:
    return (
        run.status in {"waiting_user", "running"}
        and run.phase in {"waiting_user", "verifying"}
        and run.effect == "acknowledged"
        and run.verification is None
    )


def _handoff_recoverable(run: RunSnapshot, record: HandoffRecord | None) -> bool:
    """Same decision for a re-claimed and an interrupted Run; never re-fill."""
    return (
        record is not None
        and record.run_id == run.run_id
        and record.sealed_revision <= run.state_revision
        and _handoff_candidate(run)
    )


class _BrowserReadDeferred(BrowserReadExecutionError):
    """Internal pre-resource scheduling signal; no public protocol/status change."""

    def __init__(self) -> None:
        super().__init__("unavailable")


class _Checkpoint:
    def __init__(self, store: BrowserRunStorePort, run: RunSnapshot, ttl: int) -> None:
        self.store, self.run, self.ttl = store, run, ttl
        self.refresh_calls = 0
        self._write_reservation: tuple[ActionCommand, int] | None = None

    async def refresh(self, *, allow_cancel: bool = False) -> RunSnapshot:
        old = self.run
        self.refresh_calls = min(10000, self.refresh_calls + 1)
        try:
            current = await self.store.refresh_worker(old, ttl_seconds=self.ttl)
        except BrowserRunStoreError as error:
            if error.code == "browser_run_checkpoint_stale":
                raise BrowserReadExecutionError("stale") from None
            raise
        if (
            current.worker_id != old.worker_id
            or current.worker_epoch != old.worker_epoch
            or current.admission != old.admission
            or current.status not in {"running", "waiting_user"}
        ):
            raise BrowserReadExecutionError("stale")
        # The store has read, fenced and renewed this exact worker in one closed
        # transaction. Keep the application identity and cancellation boundary.
        self.run = current
        if self.run.cancel_requested and not allow_cancel:
            raise BrowserReadExecutionError("cancelled")
        return self.run

    async def attach_lease(
        self,
        *,
        provider_key: str,
        provider_manifest_digest: bytes,
        lease_epoch: int,
    ) -> RunSnapshot:
        await self.refresh()
        self.run = await self.store.attach_lease(
            self.run,
            provider_key=provider_key,
            provider_manifest_digest=provider_manifest_digest,
            lease_epoch=lease_epoch,
        )
        return self.run

    async def start_execution(self) -> RunSnapshot:
        await self.refresh()
        if self.run.lease_epoch is None:
            raise BrowserReadExecutionError("denied")
        self.run = await self.store.advance(self.run, phase="running", effect=self.run.effect)
        return self.run

    async def record_step(
        self,
        command: ActionCommand,
        rule: SiteStepRule,
        scope: ScopeStamp,
        receipt: DispatchReceipt,
        policy_digest: str,
        sequence: int,
    ) -> RunTeachingStep:
        """One current worker/lease fence and durable audit per actual receipt."""
        if command.step.effect == "may_write" and self._write_reservation != (command, sequence):
            raise BrowserReadExecutionError("denied")
        await self.refresh()
        self.run, step = await self.store.record_step(
            self.run,
            command=command,
            rule=rule,
            scope=scope,
            receipt=receipt,
            policy_digest=policy_digest,
            sequence=sequence,
        )
        if command.step.effect == "may_write":
            self._write_reservation = None
        return step

    async def reserve_fill_stop(self) -> RunSnapshot:
        await self.refresh()
        self.run = await self.store.reserve_fill_stop(self.run)
        return self.run

    async def assert_fill_stop_reservation(self) -> None:
        await self.refresh()
        await self.store.assert_fill_stop_reservation(self.run)

    async def record_fill_stop(self, report: FillStopReport) -> None:
        await self.refresh(allow_cancel=True)
        await self.store.record_fill_stop(self.run, report)

    async def record_failed_step(
        self,
        rule: SiteStepRule,
        scope: ScopeStamp,
        policy_digest: str,
        sequence: int,
        reason: RepairFailureReason,
        observations: tuple[FormalRepairObservation, ...],
    ) -> None:
        if self._write_reservation is not None:
            raise BrowserReadExecutionError("denied")
        await self.refresh()
        self.run, _ = await self.store.record_failed_step(
            self.run,
            rule=rule,
            scope=scope,
            policy_digest=policy_digest,
            sequence=sequence,
            reason=reason,
            observations=observations,
        )

    async def reserve_write_dispatch(
        self,
        command: ActionCommand,
        rule: SiteStepRule,
        spec: ReadSpec,
        sequence: int,
    ) -> None:
        """Consume the persisted HumanGate decision under this worker's fence."""
        if self._write_reservation is not None:
            raise BrowserReadExecutionError("denied")
        await self.refresh()
        self.run = await self.store.reserve_write_dispatch(
            self.run,
            command=command,
            rule=rule,
            spec=spec,
            sequence=sequence,
        )
        self._write_reservation = (command, sequence)

    async def record_traversal_terminal(
        self,
        pages: tuple[PageEvidence, ...],
        sequence: int,
    ) -> None:
        await self.refresh()
        self.run = await self.store.record_traversal_terminal(
            self.run,
            pages=pages,
            sequence=sequence,
        )

    async def assert_write_reservation(
        self,
        command: ActionCommand,
    ) -> None:
        """Recheck the same durable send reservation at the final barrier."""
        reservation = self._write_reservation
        if reservation is None or reservation[0] != command:
            raise BrowserReadExecutionError("denied")
        await self.refresh()
        await self.store.assert_write_reservation(
            self.run,
            command=command,
            sequence=reservation[1],
        )


class BrowserReadWorker:
    """One claimed Run per call; default-off and no hidden polling/runtime re-entry."""

    def __init__(
        self,
        store: BrowserRunStorePort,
        execution: BrowserReadExecutionPort,
        profiles: BrowserProfileStorePort,
        *,
        worker_id: str,
        enabled: bool = False,
        ttl_seconds: int = 60,
        record_diagnostic: Callable[[RunSnapshot, dict[str, str | int]], Awaitable[None]]
        | None = None,
        capture_profiles: bool = True,
    ) -> None:
        checked_run_id(worker_id)
        if type(enabled) is not bool or type(ttl_seconds) is not int or not 5 <= ttl_seconds <= 300:
            raise ValueError("browser_worker_configuration_invalid")
        self._store, self._execution, self._profiles = store, execution, profiles
        self._worker_id, self._enabled, self._ttl = worker_id, enabled, ttl_seconds
        self._record_diagnostic = record_diagnostic
        self._capture_profiles = capture_profiles
        self.shutdown_unsettled = False
        self.shutdown_unsettled_runs: dict[str, RunSnapshot] = {}

    async def run_next(self, owner: BrowserOwner) -> RunSnapshot | None:
        if not self._enabled:
            return None
        run = await self._store.claim_next(owner, worker_id=self._worker_id, ttl_seconds=self._ttl)
        if run is None:
            return None
        return await self._run_claimed(run)

    async def _run_claimed(self, run: RunSnapshot) -> RunSnapshot:
        """Internal continuation for a store-claimed Run; retain every existing fence."""
        if not self._enabled or run.worker_id != self._worker_id:
            raise BrowserReadExecutionError("denied")
        checkpoint = _Checkpoint(self._store, run, self._ttl)
        origin = stage_started = time.monotonic()
        stage: str | None = "checkpoint"
        diagnostic: dict[str, str | int] = {}
        deferred = interrupted = False

        def mark(next_stage: str | None, result: str = "ok") -> None:
            nonlocal stage, stage_started
            now = time.monotonic()
            if stage is not None:
                prefix = "worker_" + stage
                diagnostic.update(
                    {
                        prefix + "_start_ms": max(
                            0, min(300000, int((stage_started - origin) * 1000))
                        ),
                        prefix + "_end_ms": max(0, min(300000, int((now - origin) * 1000))),
                        prefix + "_duration_ms": max(
                            0, min(300000, int((now - stage_started) * 1000))
                        ),
                        prefix + "_parent": "worker_claimed",
                        prefix + "_result": result,
                    }
                )
            stage, stage_started = next_stage, now

        try:
            await checkpoint.refresh(allow_cancel=True)
            if await self._recover_handoff(checkpoint):
                mark("handoff_recovery")
                return checkpoint.run
            if checkpoint.run.verification != "verified":
                if (
                    checkpoint.run.phase in {"running", "verifying", "waiting_user"}
                    or checkpoint.run.effect != "not_sent"
                ):
                    mark("recovery")
                    # A crash can lose the in-memory send receipt. An old
                    # not_sent column is not proof that started work was never
                    # sent; never enter the factory or replay its Skill.
                    if checkpoint.run.phase is None:
                        raise BrowserReadExecutionError("stale")
                    checkpoint.run = await self._store.advance(
                        checkpoint.run,
                        phase=checkpoint.run.phase,
                        effect="unknown",
                    )
                    if checkpoint.run.cancel_requested:
                        mark("cancel")
                        return await self._cancel(checkpoint)
                    mark("finalize")
                    checkpoint.run = await self._store.finalize(
                        checkpoint.run,
                        status="failed",
                        error_code="browser_effect_unknown",
                        dispatch_failure_code="effect_unknown",
                    )
                    return checkpoint.run
                if checkpoint.run.cancel_requested:
                    mark("cancel")
                    return await self._cancel(checkpoint)
                if checkpoint.run.phase == "queued":
                    checkpoint.run = await self._store.advance(
                        checkpoint.run,
                        phase="acquiring",
                        effect=checkpoint.run.effect,
                    )
                try:
                    mark("adapter_execution")
                    outcome = await self._execution.execute(checkpoint.run, checkpoint)
                except _BrowserReadDeferred:
                    mark("deferred", "deferred")
                    await checkpoint.refresh(allow_cancel=True)
                    if checkpoint.run.cancel_requested:
                        mark("cancel")
                        return await self._cancel(checkpoint)
                    if (
                        checkpoint.run.phase != "acquiring"
                        or checkpoint.run.lease_epoch is not None
                        or checkpoint.run.provider_key is not None
                        or checkpoint.run.effect != "not_sent"
                        or checkpoint.run.verification == "verified"
                    ):
                        raise BrowserReadExecutionError("stale") from None
                    # Keep the active acquiring Run and its current worker TTL.
                    # A later expired claim may retry only pre-resource work.
                    deferred = True
                    return checkpoint.run
                except BrowserReadExecutionError as error:
                    mark("execution_failure", "failed")
                    await checkpoint.refresh(allow_cancel=True)
                    if checkpoint.run.cancel_requested:
                        mark("cancel")
                        return await self._cancel(checkpoint)
                    mark("finalize")
                    checkpoint.run = await self._store.finalize(
                        checkpoint.run,
                        status="failed",
                        error_code="browser_effect_unknown"
                        if checkpoint.run.effect == "unknown"
                        else "browser_read_execution_failed",
                        dispatch_failure_code=error.code,
                    )
                    return checkpoint.run
                if outcome.handoff is not None:
                    mark("handoff")
                    record = await self._seal_handoff(checkpoint, outcome.handoff)
                    if record is None:
                        mark("cancel")
                        return await self._cancel(checkpoint)
                    return await self._hold_handoff(checkpoint, record)
                mark(
                    "result_settlement",
                    "verified" if outcome.verification == "verified" else "failed",
                )
                await checkpoint.refresh(allow_cancel=True)
                effect = "unknown" if checkpoint.run.effect == "unknown" else outcome.effect
                if checkpoint.run.cancel_requested:
                    if checkpoint.run.phase is None:
                        raise BrowserReadExecutionError("stale")
                    checkpoint.run = await self._store.advance(
                        checkpoint.run,
                        phase=checkpoint.run.phase,
                        effect=effect,
                    )
                if checkpoint.run.cancel_requested and outcome.verification != "verified":
                    mark("cancel")
                    return await self._cancel(checkpoint)
                if not checkpoint.run.cancel_requested:
                    checkpoint.run = await self._store.advance(
                        checkpoint.run,
                        phase="verifying",
                        effect=effect,
                    )
                if outcome.verification == "verified":
                    mark("persist_verified")
                    assert outcome.result is not None
                    assert outcome.result_digest is not None and outcome.evidence_digest is not None
                    checkpoint.run = await self._store.persist_verified(
                        checkpoint.run,
                        result=outcome.result,
                        result_digest=outcome.result_digest,
                        evidence_digest=outcome.evidence_digest,
                    )
                    self._execution.verified_persisted(checkpoint.run)
                else:
                    mark("finalize")
                    checkpoint.run = await self._store.finalize(
                        checkpoint.run,
                        status="failed",
                        error_code="browser_effect_unknown"
                        if effect == "unknown"
                        else "browser_verification_failed",
                        verification=outcome.verification,
                        dispatch_failure_code=outcome.dispatch_failure_code,
                    )
                    return checkpoint.run
            # This branch intentionally never opens an execution, runs a query,
            # or calls a verifier for an already durable verified result.
            mark("capture")
            if self._capture_profiles:
                await self._settle_capture(checkpoint)
            mark("finalize")
            checkpoint.run = await self._store.finalize(checkpoint.run, status="completed")
            return checkpoint.run
        except asyncio.CancelledError:
            interrupted = True
            try:
                async with asyncio.timeout(50):
                    await self._settle_interrupted(checkpoint)
            except Exception:
                # The durable Run and lease remain recoverable. Never claim that
                # cancellation itself proves no dispatch or resource cleanup.
                self.shutdown_unsettled = True
                self.shutdown_unsettled_runs[checkpoint.run.run_id] = checkpoint.run
            raise
        finally:
            # Cleanup is separately authorized, can outlive auth expiry and
            # cannot overwrite a verified business outcome or replay the query.
            # No cleanup assertion is inferred from a disconnect or exception.
            worker_result = (
                "interrupted"
                if interrupted
                else "deferred"
                if deferred
                else checkpoint.run.status
                if checkpoint.run.status in {"completed", "failed", "cancelled"}
                else "error"
            )
            mark("cleanup", worker_result)
            cleanup_result = "skipped"
            try:
                if interrupted or checkpoint.run.status in {"completed", "failed", "cancelled"}:
                    cleanup = await self._execution.cleanup(checkpoint.run)
                    if cleanup != "pending":
                        await self._store.record_cleanup(checkpoint.run, cleanup=cleanup)
                    cleanup_result = cleanup
            except Exception:
                cleanup_result = "failed"
                if interrupted:
                    self.shutdown_unsettled = True
                    self.shutdown_unsettled_runs[checkpoint.run.run_id] = checkpoint.run
                pass  # Existing pending/quarantined state remains the truthful obligation.
            mark(None, cleanup_result)
            claimed_ms = max(0, min(300000, int((time.monotonic() - origin) * 1000)))
            diagnostic.update(
                {
                    "browser_completion_scope": "worker_claimed",
                    "browser_worker_outcome": worker_result,
                    "browser_timing_clock": "monotonic_relative_ms",
                    "browser_stage_offsets_origin": "worker_claimed",
                    "worker_claimed_start_ms": 0,
                    "worker_claimed_end_ms": claimed_ms,
                    "worker_claimed_duration_ms": claimed_ms,
                    "worker_claimed_result": worker_result,
                    "worker_refresh_calls": checkpoint.refresh_calls,
                }
            )
            if self._record_diagnostic is not None:
                try:
                    await asyncio.wait_for(
                        self._record_diagnostic(checkpoint.run, diagnostic),
                        timeout=1.0,
                    )
                except Exception:
                    logging.getLogger(__name__).warning(
                        "browser_worker_diagnostic_trace_unavailable"
                    )

    async def _settle_interrupted(self, checkpoint: _Checkpoint) -> None:
        """Persist an interrupted claim without repeating a possibly sent Skill."""
        await checkpoint.refresh(allow_cancel=True)
        run = checkpoint.run
        if run.status in {"completed", "failed", "cancelled"}:
            return
        if await self._recover_handoff(checkpoint):
            return
        if run.verification == "verified":
            if not self._capture_profiles:
                checkpoint.run = await self._store.finalize(run, status="completed")
                return
            # A durable verified result stays authoritative. The local capture
            # obligation is settled as quarantined when shutdown interrupts it.
            if run.capture_status == "not_requested":
                checkpoint.run = await self._store.prepare_capture(run)
                run = checkpoint.run
            if run.capture_status not in {"promoted", "failed", "quarantined"}:
                checkpoint.run = await self._store.transition_capture(
                    run,
                    status="quarantined",
                )
            checkpoint.run = await self._store.finalize(
                checkpoint.run,
                status="completed",
            )
            return
        if run.phase in {"running", "verifying", "waiting_user"} or run.effect != "not_sent":
            if run.phase is None:
                raise BrowserReadExecutionError("stale")
            checkpoint.run = await self._store.advance(
                run,
                phase=run.phase,
                effect="unknown",
            )
        if checkpoint.run.cancel_requested:
            checkpoint.run = await self._cancel(checkpoint)
            return
        effect_unknown = checkpoint.run.effect == "unknown"
        checkpoint.run = await self._store.finalize(
            checkpoint.run,
            status="failed",
            error_code="browser_effect_unknown"
            if effect_unknown
            else "browser_read_execution_failed",
            dispatch_failure_code="effect_unknown" if effect_unknown else "cancelled",
        )

    async def _recover_handoff(self, checkpoint: _Checkpoint) -> bool:
        """A sealed handoff without its holder ends as interrupted, never cancelled.

        Without an in-process stop proof a pending cancel request stays an
        unconfirmed fact; the window is never reopened or refilled.
        """
        run = checkpoint.run
        if not _handoff_candidate(run):
            return False
        record = await self._store.load_handoff(run.owner, run.task_id, run.run_id)
        if not _handoff_recoverable(run, record):
            return False
        checkpoint.run = await self._store.finalize_handoff(run, reason="interrupted")
        return True

    async def _seal_handoff(
        self,
        checkpoint: _Checkpoint,
        seal: HandoffSeal,
    ) -> HandoffRecord | None:
        """Seal the filled form, re-deciding on fresh facts after a concurrent cancel.

        None: a cancel request won before the seal. The effect is recorded as
        the known acknowledged fill and the caller cancels inside this claim,
        whose in-process state can still stop and clean up. Never re-executes.

        Every revision-fenced write from the D outcome to the seal or the cancel
        win (the claim refresh, either advance, enter_handoff) is inside one
        bounded re-decision; only the store's revision conflict is re-read. A
        lost claim, expired grant or any other error still propagates.
        """
        attempts = 0
        while True:
            try:
                checkpoint.run = await checkpoint.refresh(allow_cancel=True)
                if checkpoint.run.cancel_requested:
                    if checkpoint.run.phase is None:
                        raise BrowserReadExecutionError("stale")
                    checkpoint.run = await self._store.advance(
                        checkpoint.run,
                        phase=checkpoint.run.phase,
                        effect="acknowledged",
                    )
                    return None
                checkpoint.run = await self._store.advance(
                    checkpoint.run,
                    phase="verifying",
                    effect="acknowledged",
                )
                checkpoint.run, record = await self._store.enter_handoff(checkpoint.run, seal)
                return record
            except BrowserRunStoreError as error:
                attempts += 1
                if error.code != "browser_run_stale" or attempts >= _SEAL_REDECIDE_ATTEMPTS:
                    raise

    async def _hold_handoff(self, checkpoint: _Checkpoint, record: HandoffRecord) -> RunSnapshot:
        """Hold one sealed handoff in this claim until a single terminal winner.

        Revoke screen control when this claim stops holding the handoff.
        Terminal resource cleanup remains with the worker's finally block.
        """
        try:
            while True:
                try:
                    checkpoint.run = await checkpoint.refresh(allow_cancel=True)
                    if checkpoint.run.verification == "verified":
                        # A durable verified result already won; a later cancel
                        # request cannot change it. Only the terminal write remains.
                        checkpoint.run = await self._store.finalize(
                            checkpoint.run,
                            status="completed",
                        )
                        return checkpoint.run
                    if checkpoint.run.cancel_requested:
                        return await self._cancel(checkpoint)
                    if await self._execution.hold_handoff(checkpoint.run, checkpoint) == "closed":
                        checkpoint.run = await self._store.finalize_handoff(
                            checkpoint.run,
                            reason="window_closed",
                        )
                        return checkpoint.run
                    if checkpoint.run.phase == "verifying":
                        check = await self._run_check(checkpoint)
                        checkpoint.run = await checkpoint.refresh(allow_cancel=True)
                        if checkpoint.run.cancel_requested:
                            return await self._cancel(checkpoint)
                        if check.outcome == "verified":
                            assert check.result is not None
                            assert check.result_digest is not None
                            assert check.evidence_digest is not None
                            checkpoint.run = await self._store.persist_verified(
                                checkpoint.run,
                                result=check.result,
                                result_digest=check.result_digest,
                                evidence_digest=check.evidence_digest,
                                reject_cancel=True,
                            )
                            self._execution.verified_persisted(checkpoint.run)
                            checkpoint.run = await self._store.finalize(
                                checkpoint.run,
                                status="completed",
                            )
                            return checkpoint.run
                        checkpoint.run = await self._store.settle_handoff_check(
                            checkpoint.run,
                            check.outcome,
                        )
                        continue
                    if datetime.now(UTC) >= record.deadline:
                        checkpoint.run = await self._store.finalize_handoff(
                            checkpoint.run,
                            reason="deadline",
                        )
                        return checkpoint.run
                    await asyncio.sleep(HANDOFF_POLL_SECONDS)
                except BrowserRunStoreError as error:
                    if error.code in _HANDOFF_REDECIDE:
                        continue
                    if error.code == "browser_handoff_not_expired":
                        # The local clock ran ahead of the database; wait one poll.
                        await asyncio.sleep(HANDOFF_POLL_SECONDS)
                        continue
                    raise
                except (BrowserAuthorizationError, BrowserLeaseError):
                    return checkpoint.run
        finally:
            close_handoff = getattr(self._execution, "close_handoff_screen", None)
            if close_handoff is not None:
                await close_handoff(checkpoint.run)

    async def _run_check(self, checkpoint: _Checkpoint) -> BrowserHandoffCheck:
        try:
            async with asyncio.timeout(HANDOFF_CHECK_TIMEOUT_SECONDS):
                return await self._execution.check_handoff(checkpoint.run, checkpoint)
        except TimeoutError:
            return BrowserHandoffCheck("unavailable")
        except BrowserReadExecutionError as error:
            if error.code in {"unavailable", "timeout"}:
                return BrowserHandoffCheck("unavailable")
            raise

    async def _cancel(self, checkpoint: _Checkpoint) -> RunSnapshot:
        stage = "refresh"
        try:
            await checkpoint.refresh(allow_cancel=True)
            stage = "stop"
            await self._execution.stop(checkpoint.run, checkpoint)
            stage = "refresh_after_stop"
            await checkpoint.refresh(allow_cancel=True)
            # Store's independent authority checks actual termination/barrier proof.
            stage = "acknowledge"
            checkpoint.run = await self._store.acknowledge_cancel(checkpoint.run)
            stage = "finalize"
            checkpoint.run = await self._store.finalize(
                checkpoint.run,
                status="failed" if checkpoint.run.effect == "unknown" else "cancelled",
                error_code="browser_effect_unknown"
                if checkpoint.run.effect == "unknown"
                else "browser_cancelled",
                dispatch_failure_code=(
                    "effect_unknown" if checkpoint.run.effect == "unknown" else None
                ),
            )
            return checkpoint.run
        except Exception as error:
            # Fixed metadata only: never exception text, SQL, parameters or owner values.
            code = type(error).__name__
            if code not in {
                "BrowserRunStoreError",
                "BrowserReadExecutionError",
                "BrowserLeaseError",
                "ProgrammingError",
                "DBAPIError",
                "TimeoutError",
                "ValueError",
            }:
                code = "unexpected_error"
            sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
            if sqlstate in {"42P08", "42P18", "42703", "42P01", "55P03", "40P01"}:
                code = "database_" + sqlstate
            try:
                logging.getLogger(__name__).warning(
                    "browser_cancel_failure stage=%s code=%s",
                    stage,
                    code,
                )
            except Exception:
                pass  # Preserve the cancellation failure if diagnostics are unavailable.
            raise

    async def _settle_capture(self, checkpoint: _Checkpoint) -> None:
        await checkpoint.refresh(allow_cancel=True)
        if checkpoint.run.capture_status in {"promoted", "failed", "quarantined"}:
            return
        if checkpoint.run.capture_status == "not_requested":
            if checkpoint.run.cancel_requested:
                return
            checkpoint.run = await self._store.prepare_capture(checkpoint.run)
        try:
            await checkpoint.refresh()
            async with asyncio.timeout(15):
                resolution = await self._execution.lookup_capture(checkpoint.run, checkpoint)
            await checkpoint.refresh()
            if resolution.status == "absent" and checkpoint.run.capture_status == "prepared":
                # Commit the operation and send marker BEFORE provider IO. A crash
                # from this point can only recover by lookup, never send again.
                checkpoint.run = await self._store.transition_capture(checkpoint.run, status="sent")
                await checkpoint.refresh()
                async with asyncio.timeout(15):
                    resolution = await self._execution.send_capture(checkpoint.run, checkpoint)
                await checkpoint.refresh()
            if resolution.status == "found":
                await self._promote(checkpoint, resolution)
            else:
                checkpoint.run = await self._store.transition_capture(
                    checkpoint.run,
                    status="failed" if resolution.status == "failed" else "quarantined",
                )
        except BrowserRunStoreError:
            raise  # A failed fence must never be recovered by taking a newer worker's claim.
        except Exception:
            await checkpoint.refresh(allow_cancel=True)
            if checkpoint.run.capture_status not in {"promoted", "failed", "quarantined"}:
                checkpoint.run = await self._store.transition_capture(
                    checkpoint.run,
                    status="quarantined",
                )

    async def _promote(self, checkpoint: _Checkpoint, found: BrowserCaptureResolution) -> None:
        context, generation = found.context, found.generation
        assert context is not None and generation is not None and found.evidence is not None
        assert found.expected_profile_revision is not None
        run = checkpoint.run
        fact = generation.fact
        if (
            context.run_id != run.run_id
            or context.task_id != run.task_id
            or context.worker_epoch != run.worker_epoch
            or context.claim.auth.owner != run.owner
            or context.claim.lease_epoch != run.lease_epoch
            or context.claim.binding.binding_id != run.admission.binding_id
            or context.claim.binding.target_system != run.admission.target_system
            or context.claim.binding.binding_revision != run.admission.binding_revision
            or context.claim.provider_key != run.provider_key
            or fact.capture_operation_id != run.capture_operation_id
            or fact.provider_key != run.provider_key
            or fact.lease_epoch != run.lease_epoch
            or fact.manifest_digest != run.provider_manifest_digest
            or fact.binding_revision != run.admission.binding_revision
        ):
            raise BrowserReadExecutionError("denied")
        if run.capture_status != "validated":
            await self._profiles.record_validated(
                context,
                generation,
                found.evidence,
                expected_profile_revision=found.expected_profile_revision,
            )
            # Profile operations atomically update Run revision/capture state.
            await checkpoint.refresh()
        await self._profiles.promote(
            context,
            fact.generation_id,
            expected_profile_revision=found.expected_profile_revision,
        )
        await checkpoint.refresh()
        if checkpoint.run.capture_status != "promoted":
            raise BrowserReadExecutionError("invalid_response")

    async def cleanup(self, run: RunSnapshot) -> RunSnapshot:
        """Independent reconciler entry; no worker claim or business execution."""
        cleanup = await self._execution.cleanup(run)
        if cleanup == "pending":
            return run
        return await self._store.record_cleanup(run, cleanup=cleanup)
