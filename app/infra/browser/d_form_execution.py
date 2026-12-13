"""Pipe adapter for one zero-LLM FILL_STOP inside the existing durable Run worker.

Native browser bindings and approved values stay in local memory/stdin. The
supervisor owns its worker/driver and a new Job; explicit close releases the window.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol, cast
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncEngine

from app.browser_skill.models import BrowserOwner
from app.browser_skill.publication_contracts import BrowserPublicationManifest, canonical_json
from app.infra.browser.d_form_cli import (
    CODES,
    _runtime_environment,
    cancel_run,
    request_takeover,
    validate,
)
from app.infra.browser.d_form_diagnostics import DFormDiagnostics, diagnostic_phase
from app.infra.browser.d_form_manifest import FIELDS
from app.infra.browser.d_form_owned_browser import (
    OwnedDFormBrowser,
    OwnedOALoginContract,
    log_d_form_fence_failure,
    log_d_form_stage,
    owned_provider_digest,
)
from app.infra.browser.oa_browser_login import RunBoundOACredentialVault
from app.infra.persistence.browser.crypto import BrowserClaimProofContext
from app.infra.persistence.browser.payload_crypto import BrowserPayloadCipher
from app.ports.browser_fill_stop import (
    FillStopChecks,
    FillStopCode,
    FillStopField,
    FillStopReport,
)
from app.ports.browser_read_execution import (
    BrowserCaptureResolution,
    BrowserHandoffCheck,
    BrowserReadExecutionError,
    BrowserReadOutcome,
    BrowserWorkerCheckpoint,
)
from app.ports.browser_run_store import HandoffSeal, RunCleanup, RunSnapshot
from app.ports.browser_store import (
    BrowserLeaseClaim,
    BrowserLeaseError,
    BrowserLeaseStorePort,
    BrowserProviderExpectation,
    BrowserProviderFact,
)
from app.ports.credential_vault import BrowserAuthFact, BrowserBindingFact

# Approved bound of one D execution. The Run, lease and HumanGate all end at the
# verified EternalAI session expiry, so a start needs this window plus settlement.
_D_WINDOW_SECONDS = 300
_D_SETTLE_SECONDS = 30
_PORTAL_FENCE_INTERVAL = 20.0
_PORTAL_FENCE_MARGIN = 5.0
# Receipt action -> the form field it completes; CATEGORY_OPEN only opens the list.
_ACTION_FIELDS: tuple[tuple[str, FillStopField], ...] = (
    ("CATEGORY_SELECT", "category"),
    ("POSITION_INPUT", "position"),
    ("DESCRIPTION_INPUT", "description"),
)
ScreenPhase = Literal["preparing", "filling", "handoff"]


@dataclass(frozen=True, slots=True)
class DFormScreenTarget:
    """In-process facts the remote screen may use; never derived from a client."""

    # None while this process has not started the Run's window yet (queued or
    # browser starting): the screen waits for it; the access port judges the Run.
    task_id: str | None
    browser: OwnedDFormBrowser | None
    phase: ScreenPhase


@dataclass(frozen=True, slots=True, repr=False)
class DFormTarget:
    """Host-resolved exact Run/subject/target; never deserialized from HTTP."""

    owner: BrowserOwner
    task_id: str
    run_id: str
    binding: BrowserBindingFact
    native: Mapping[str, object] = field(repr=False)


class DFormTargetAuthority(Protocol):
    async def resolve_binding(self, run: RunSnapshot) -> BrowserBindingFact:
        """Read only current binding facts; never create or attach a resource."""
        ...


@dataclass(frozen=True, slots=True, repr=False)
class DFormOptions:
    python: Path
    receipts_root: Path
    targets: DFormTargetAuthority
    proof_context: BrowserClaimProofContext
    provider_key: str = "d_form_fill_stop"
    chromium: Path | None = field(default=None, repr=False)
    chromium_sha256: str | None = field(default=None, repr=False)
    owned_runs_root: Path | None = field(default=None, repr=False)
    login_contract: OwnedOALoginContract | None = field(default=None, repr=False)
    chromium_sandbox: bool = True


@dataclass(slots=True, repr=False)
class _State:
    run: RunSnapshot
    binding: BrowserBindingFact
    resource_ref: bytes | None
    receipt_path: Path
    event_name: str
    takeover_event_name: str = ""
    began: float = field(default_factory=time.monotonic)
    target: DFormTarget | None = None
    claim: BrowserLeaseClaim | None = None
    owned_browser: OwnedDFormBrowser | None = None
    fence_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_fence_started: float = 0.0
    cleanup_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    lease_quarantined: bool = False
    attachment_cleanup_proven: bool = False
    owned_resource_cleanup_proven: bool = False
    process: asyncio.subprocess.Process | None = None
    owned: dict[int, tuple[float, Path]] = field(default_factory=dict)
    stages: dict[int, Mapping[str, object]] = field(default_factory=dict)
    output_invalid: bool = False
    connected: bool = False
    input_sent: bool = False
    cleanup_failure_logged: bool = False
    cancelled: bool = False
    cancel_signal_sent: bool = False
    stopped: bool = False
    cleanup_proven: bool = False
    released: bool = False
    acquired_evidence: bytes | None = None
    release_evidence: bytes | None = None
    report: FillStopReport | None = None
    # Decided once from the Run's persisted MAC plan, never from request facts.
    initial_validation: bool = False
    # Trusted initial validation only: its fill proves itself (M2 semantics).
    initial_outcome: BrowserReadOutcome | None = None
    # Ordinary handoff only: a verified read-only business readback.
    readback: BrowserHandoffCheck | None = None
    takeover_write_fd: int | None = None
    # Set synchronously only after the takeover request was delivered.
    takeover_requested: bool = False
    # The worker holds a sealed handoff (set by hold_handoff, never by the screen).
    handoff_open: bool = False
    # Set before the first stop/cleanup step; the screen never reattaches after it.
    screen_closed: bool = False

    def close_takeover_pipe(self) -> None:
        fd = self.takeover_write_fd
        self.takeover_write_fd = None
        if fd is not None:
            os.close(fd)


class DFormRuntime:
    """No scheduling loop; execute is invoked once by BrowserReadWorker."""

    _diagnostic_run: tuple[str, DFormDiagnostics] | None = None

    def __init__(self, manifest: BrowserPublicationManifest, options: DFormOptions) -> None:
        if (
            options.chromium is None
            or options.chromium_sha256 is None
            or options.owned_runs_root is None
        ):
            raise ValueError("browser_fill_stop_installation_invalid")
        self.manifest, self.options = manifest, options
        self.manifest_digest = owned_provider_digest(
            manifest.digest,
            options.chromium_sha256,
            chromium_sandbox=options.chromium_sandbox,
        )
        self._states: dict[str, _State] = {}
        self._leases: BrowserLeaseStorePort | None = None
        self._cipher: BrowserPayloadCipher | None = None
        self._result_key: bytes | None = None
        self._assert_publication: Callable[[RunSnapshot], Awaitable[bool]] | None = None
        self._cleanup_authorize: Callable[[RunSnapshot], Awaitable[None]] | None = None
        self._login_vault: Callable[[RunSnapshot], RunBoundOACredentialVault] | None = None
        self._screen_closer: Callable[[str], Awaitable[None]] | None = None

    @contextmanager
    def _capture_diagnostics(
        self, run_id: str, engine: AsyncEngine, *, duration_seconds: float
    ) -> Iterator[DFormDiagnostics]:
        """Local callers pass the exact existing Run reference before execution."""
        if self._diagnostic_run is not None or run_id in self._states:
            raise ValueError("D-form diagnostics already active or Run already started")
        capture = DFormDiagnostics(engine.sync_engine, duration_seconds)
        self._diagnostic_run = run_id, capture
        try:
            yield capture
        finally:
            self._diagnostic_run = None
            capture.close("scope_ended")

    def _diagnostics_for(self, run_id: str) -> DFormDiagnostics | None:
        selected = self._diagnostic_run
        if selected is not None and selected[0] == run_id and selected[1].live:
            return selected[1]
        return None

    def install_screen_closer(self, closer: Callable[[str], Awaitable[None]]) -> None:
        """Remote screen teardown; called before stop proofs and before cleanup."""
        self._screen_closer = closer

    async def _close_screen(self, state: _State) -> None:
        state.screen_closed = True
        if self._screen_closer is not None:
            await self._screen_closer(state.run.run_id)

    async def close_handoff_screen(self, run: RunSnapshot) -> None:
        if (state := self._states.get(run.run_id)) is not None:
            state.handoff_open = False
            await self._close_screen(state)

    def screen_target(self, run_id: str) -> DFormScreenTarget | None:
        """Current phase of this process's live owned browser; None once ending."""
        state = self._states.get(run_id)
        if state is None:
            return DFormScreenTarget(None, None, "preparing")
        if (
            state.screen_closed
            or state.cancelled
            or state.released
            or state.owned_resource_cleanup_proven
        ):
            return None
        if state.owned_browser is None:
            return DFormScreenTarget(state.run.task_id, None, "preparing")
        phase: ScreenPhase = "preparing"
        if state.handoff_open:
            phase = "handoff"
        elif (
            state.input_sent
            and not state.initial_validation
            and state.process is not None
            and state.process.returncode is None
        ):
            phase = "filling"
        return DFormScreenTarget(state.run.task_id, state.owned_browser, phase)

    def request_takeover(self, run_id: str) -> bool:
        """Ask the running fill worker to stop at its next action boundary.

        True once a running ordinary fill was signalled.
        """
        state = self._states.get(run_id)
        if (
            state is None
            or state.initial_validation
            or not state.input_sent
            or state.cancelled
            or state.process is None
            or state.process.returncode is not None
        ):
            return False
        if sys.platform == "linux":
            fd = state.takeover_write_fd
            state.takeover_write_fd = None
            if fd is None:
                return False
            try:
                os.write(fd, b"T")
            except OSError:
                return False
            finally:
                os.close(fd)
        elif not request_takeover(state.takeover_event_name):
            return False
        state.takeover_requested = True
        log_d_form_stage("takeover", "started", "OK", state.began)
        return True

    def install_login_vault(
        self,
        factory: Callable[[RunSnapshot], RunBoundOACredentialVault],
    ) -> None:
        """Private host seam; no resource, credential read or login at installation."""
        self._login_vault = factory

    async def check_login_lease(self, run: RunSnapshot) -> None:
        """Mandatory trusted pre-login check; renew checks exact claim in DB.

        This does not authorize a resource or manufacture an acquired subject.
        The updated revision remains in the sole runtime owner for later fences.
        """
        state = self._state(run)
        async with state.fence_lock:
            with diagnostic_phase("login_lease_renew"):
                await self._renew_login_claim(state, run)

    async def _renew_login_claim(self, state: _State, run: RunSnapshot) -> None:
        if self._leases is None or state.claim is None or state.released or state.cancelled:
            raise BrowserLeaseError("browser_login_lease_stale")
        state.claim = await self._leases.renew(state.claim, ttl_seconds=120)

    def install(
        self,
        *,
        cipher: BrowserPayloadCipher,
        result_key: bytes,
        publication: Callable[[RunSnapshot], Awaitable[bool]],
    ) -> None:
        """publication raises unless current; True only for trusted initial validation."""
        self._cipher, self._result_key, self._assert_publication = cipher, result_key, publication

    def install_leases(self, leases: BrowserLeaseStorePort) -> None:
        self._leases = leases

    def _state(self, run: RunSnapshot) -> _State:
        state = self._states.get(run.run_id)
        if (
            state is None
            or state.run.admission != run.admission
            or state.run.worker_epoch != run.worker_epoch
        ):
            raise BrowserReadExecutionError("stale")
        return state

    def _inventory(self, state: _State) -> None:
        """Remember the worker's descendants so exit can be awaited; no allowlist."""
        import psutil

        process = state.process
        if process is None or process.returncode is not None:
            return
        for child in psutil.Process(process.pid).children(recursive=True):
            try:
                state.owned[child.pid] = (child.create_time(), Path(child.exe()).resolve())
            except psutil.NoSuchProcess:
                continue

    def _exited(self, state: _State) -> bool:
        import psutil

        if state.process is not None and state.process.returncode is None:
            return False
        for pid, (created, executable) in state.owned.items():
            try:
                process = psutil.Process(pid)
                if process.create_time() == created and Path(process.exe()).resolve() == executable:
                    return False
            except psutil.NoSuchProcess:
                continue
            except psutil.Error:
                return False
        return True

    async def _output(self, state: _State) -> None:
        assert state.process is not None and state.process.stdout is not None
        try:
            count = 0
            while line := await state.process.stdout.readline():
                count += 1
                item = (
                    validate(line.decode("utf-8", errors="strict")) if len(line) <= 2048 else None
                )
                if count > 32 or item is None:
                    state.output_invalid = True
                    continue
                log_d_form_stage(
                    f"worker_{item['stage']}",
                    "success" if item["status"] == "PASS" else "failed",
                    item["error_code"],
                    state.began,
                    capture=self._diagnostics_for(state.run.run_id),
                    worker_ms=round(item["seconds"] * 1000),
                )
                state.stages[item["stage"]] = item
                if item["stage"] == 3 and item["status"] == "PASS":
                    state.connected = True
        except Exception:
            state.output_invalid = True

    async def _fence(
        self,
        state: _State,
        checkpoint: BrowserWorkerCheckpoint,
        *,
        trace_control: bool = False,
        phase: Literal["control", "portal", "acquire", "before_input", "fill_heartbeat"] = (
            "fill_heartbeat"
        ),
    ) -> None:
        step = "control_fence_lock"

        def trace(stage: str, status: str) -> None:
            nonlocal step
            step = stage
            if trace_control:
                log_d_form_stage(stage, status, "OK", state.began)

        try:
            trace("control_fence_lock", "started")
            async with state.fence_lock:
                trace("control_fence_lock", "success")
                trace("control_fence_refresh", "started")
                started = time.monotonic()
                with diagnostic_phase(f"{phase}_refresh"):
                    state.run = await checkpoint.refresh()
                trace("control_fence_refresh", "success")
                assert self._leases is not None
                if state.claim is not None:
                    trace("control_fence_lease", "started")
                    with diagnostic_phase(f"{phase}_lease_renew"):
                        state.claim = await self._leases.renew(state.claim, ttl_seconds=120)
                    trace("control_fence_lease", "success")
                state.last_fence_started = started
        except Exception as error:
            log_d_form_fence_failure(step, error, state.began)
            raise

    async def _signal(self, state: _State) -> None:
        state.cancelled = True
        if state.process is None or state.process.returncode is not None:
            return
        if sys.platform == "win32":
            cancel_run(state.event_name)
        elif not state.cancel_signal_sent:
            state.cancel_signal_sent = True
            state.process.send_signal(signal.SIGINT)

    async def _stop(self, state: _State) -> None:
        state.close_takeover_pipe()
        # The remote screen stops taking input and detaches before any stop proof.
        await self._close_screen(state)
        if state.process is not None and state.process.stdin is not None and not state.input_sent:
            state.process.stdin.close()
        await self._signal(state)
        if state.owned_browser is not None:
            await state.owned_browser.stop_automation()
        deadline = time.monotonic() + 40
        # D's event/30-second supervisor barrier owns any helper reclamation.
        # This adapter never force-kills an unknown process or attached Chrome.
        while (
            state.process is not None
            and state.process.returncode is None
            and time.monotonic() < deadline
        ):
            import psutil

            try:
                self._inventory(state)
                await self._signal(state)
            except (psutil.Error, BrowserReadExecutionError):
                state.output_invalid = True
            await asyncio.sleep(0.1)
        state.stopped = self._exited(state)

    def _report(self, state: _State, code: FillStopCode | None = None) -> FillStopReport:
        """Project a closed receipt; never store or forward the original mapping."""
        checks = FillStopChecks()
        attempts = completed = 0
        submit_actions = 0
        verification: Literal["verified", "mismatch", "incomplete", "unknown"] = "unknown"
        status: Literal["filled_stopped", "takeover_stopped", "failed", "cancelled", "unknown"] = (
            "unknown"
        )
        error: FillStopCode = code or "RECEIPT_INVALID"
        completed_fields: tuple[FillStopField, ...] = ()
        try:
            path = state.receipt_path
            if path.is_symlink() or path.stat().st_size > 16384:
                raise ValueError
            raw = json.loads(path.read_text(encoding="utf-8"))
            if (
                type(raw) is not dict
                or raw.get("mode") != "FILL_STOP"
                or raw.get("model_requests") != 0
                or type(raw.get("model_requests")) is not int
                or type(raw.get("submit_actions")) is not int
                or raw["submit_actions"] < 0
                or raw.get("recording_enabled") is not False
                or raw.get("reporter_displayed") is not False
                or raw.get("browser_left_open") is not True
                or raw.get("error_code") not in CODES
            ):
                raise ValueError
            submit_actions = raw["submit_actions"]
            attempts, completed = raw["action_attempts"], raw["actions_completed"]
            if (
                type(attempts) is not int
                or type(completed) is not int
                or not 0 <= completed <= attempts <= 4
            ):
                raise ValueError
            values = raw["checks"]
            if type(values) is not dict or not set(values) <= {
                "CATEGORY",
                "POSITION",
                "DESCRIPTION",
            }:
                raise ValueError
            if any(type(value) is not bool for value in values.values()):
                raise ValueError
            checks = FillStopChecks(
                category=values.get("CATEGORY"),
                position=values.get("POSITION"),
                description=values.get("DESCRIPTION"),
            )
            executed = raw["executed_actions"]
            counts = raw["event_counts"]
            required = {"CATEGORY_SELECT", "POSITION_INPUT", "DESCRIPTION_INPUT"}
            if (
                type(executed) is not list
                or type(counts) is not dict
                or len(executed) != completed
                or len(set(executed)) != completed
                or not set(executed) <= required | {"CATEGORY_OPEN"}
                or set(counts) != set(executed)
                or any(type(v) is not int or not 1 <= v <= 100 for v in counts.values())
            ):
                raise ValueError
            verification = "mismatch" if False in checks.model_dump().values() else "incomplete"
            error = code or cast(FillStopCode, raw["error_code"])
            status = "cancelled" if error == "CANCELLED" else "failed"
            if (
                code is None
                and submit_actions == 0
                and raw["passed"] is True
                and error == "OK"
                and state.process is not None
                and state.process.returncode == 0
                and not state.output_invalid
                and state.connected
                and state.acquired_evidence is not None
                and state.attachment_cleanup_proven
                and all(
                    state.stages.get(i, {}).get("status") == "PASS" for i in (1, 3, 4, 5, 6, 7, 8)
                )
                and all(v is True for v in checks.model_dump().values())
                and required <= set(executed)
                and attempts == completed
            ):
                verification, status = "verified", "filled_stopped"
            elif (
                code is None
                and error == "HUMAN_TAKEOVER"
                and state.takeover_requested
                and submit_actions == 0
                and raw["passed"] is False
                and state.process is not None
                and state.process.returncode == 2
                and not state.output_invalid
                and state.connected
                and state.acquired_evidence is not None
                and state.attachment_cleanup_proven
                and all(state.stages.get(i, {}).get("status") == "PASS" for i in (1, 3, 4, 7))
                and state.stages.get(8, {}).get("error_code") == "HUMAN_TAKEOVER"
                and attempts == completed
                and not values
            ):
                # Stopped at an action boundary for the owner; nothing is verified.
                status = "takeover_stopped"
                completed_fields = tuple(
                    name for action, name in _ACTION_FIELDS if action in executed
                )
            elif error == "OK":
                error = "RECEIPT_INVALID"
        except (OSError, ValueError, KeyError, TypeError):
            error = code or "RECEIPT_INVALID"
            checks, attempts, completed = FillStopChecks(), 0, 0
            verification, status = "unknown", "unknown"
        if (
            state.output_invalid
            or state.process is None
            or state.process.returncode is None
            or 8 not in state.stages
        ):
            verification, status = "unknown", "unknown"
        if submit_actions:
            # A blocked save/submit is a failed fill-stop, never a successful receipt.
            # Preserve the observed attempts even if another receipt check failed.
            verification, status, error = "unknown", "unknown", "FORM_SUBMIT_BLOCKED"
        if status != "takeover_stopped":
            completed_fields = ()
        return FillStopReport(
            execution_status=status,
            verification=verification,
            field_checks=checks,
            actions_attempted=attempts,
            actions_completed=completed,
            submit_actions=submit_actions,
            seconds=min(7200.0, max(0.0, time.monotonic() - state.began)),
            error_code=error,
            cleanup_confirmed=(
                state.attachment_cleanup_proven and state.owned_resource_cleanup_proven
            ),
            completed_fields=completed_fields,
        )

    async def execute(
        self, run: RunSnapshot, checkpoint: BrowserWorkerCheckpoint
    ) -> BrowserReadOutcome:
        selected = self._diagnostic_run
        if selected is None or selected[0] != run.run_id or not selected[1].start():
            return await self._execute(run, checkpoint)
        capture = selected[1]
        try:
            with capture.phase("execution"):
                outcome = await self._execute(run, checkpoint)
        except asyncio.CancelledError:
            capture.close("cancelled")
            raise
        except BaseException:
            capture.close("failed")
            raise
        capture.mark("execution", outcome.verification or "unknown")
        if outcome.handoff is None:
            capture.close("execution_ended")
        return outcome

    async def _execute(
        self, run: RunSnapshot, checkpoint: BrowserWorkerCheckpoint
    ) -> BrowserReadOutcome:
        began = time.monotonic()
        current_stage = "precondition"
        log_d_form_stage(current_stage, "started", "OK", began)
        if run.run_id in self._states:
            log_d_form_stage(current_stage, "failed", "denied", began)
            raise BrowserReadExecutionError("denied")
        assert self._cipher is not None and self._result_key is not None
        assert self._leases is not None and self._assert_publication is not None
        assert self._login_vault is not None and self.options.login_contract is not None
        import psutil

        current_stage = "binding"
        log_d_form_stage(current_stage, "started", "OK", began)
        try:
            with diagnostic_phase("binding"):
                binding = await self.options.targets.resolve_binding(run)
        except asyncio.CancelledError:
            log_d_form_stage("cancel", "cancelled", "CANCELLED", began)
            raise
        except Exception as error:
            log_d_form_stage(current_stage, "failed", getattr(error, "code", "error"), began)
            raise
        log_d_form_stage(current_stage, "success", "OK", began)
        state = _State(
            run,
            binding,
            None,
            self.options.receipts_root / (uuid4().hex + ".json"),
            "Local\\EAI_D_CANCEL_" + uuid4().hex,
            "Local\\EAI_D_TAKEOVER_" + uuid4().hex,
        )
        self._states[run.run_id] = state
        output: asyncio.Task[None] | None = None
        failure: FillStopCode | None = None
        try:
            # Before any lease/resource: the verified session's own expiry bounds
            # this Run. Never extend it; ask for a new login instead.
            remaining = (run.admission.auth_expires_at - datetime.now(UTC)).total_seconds()
            if remaining < _D_WINDOW_SECONDS + _D_SETTLE_SECONDS:
                log_d_form_stage("precondition", "failed", "AUTH_WINDOW_INSUFFICIENT", began)
                state.report = FillStopReport(
                    execution_status="failed",
                    verification="incomplete",
                    field_checks=FillStopChecks(),
                    actions_attempted=0,
                    actions_completed=0,
                    seconds=min(7200.0, max(0.0, time.monotonic() - state.began)),
                    error_code="LOGIN_REQUIRED",
                    cleanup_confirmed=False,
                )
                await checkpoint.record_fill_stop(state.report)
                return BrowserReadOutcome("not_sent", "incomplete", dispatch_failure_code="denied")
            private = self._cipher.decrypt_input(run.admission)
            arguments = private.get("arguments")
            if (
                type(arguments) is not dict
                or set(arguments) != set(FIELDS)
                or any(
                    type(v) is not str or not 0 < len(v.strip()) <= 500 or "\x00" in v
                    for v in arguments.values()
                )
                or len(arguments["category"]) > 100
                or len(arguments["category"].splitlines()) != 1
            ):
                log_d_form_stage("precondition", "failed", "INPUT_INVALID", began)
                raise BrowserReadExecutionError("denied")
            current_stage = "lease"
            log_d_form_stage(current_stage, "started", "OK", began)
            with diagnostic_phase("lease_reserve"):
                state.claim = await self._leases.reserve(
                    BrowserAuthFact(
                        run.owner,
                        None,
                        run.admission.auth_fingerprint,
                        run.admission.auth_expires_at,
                        run.run_id,
                        "verified-session-v1",
                    ),
                    binding,
                    self.options.provider_key,
                    ttl_seconds=120,
                )
            with diagnostic_phase("attach_lease"):
                state.run = await checkpoint.attach_lease(
                    provider_key=self.options.provider_key,
                    provider_manifest_digest=self.manifest_digest,
                    lease_epoch=state.claim.lease_epoch,
                )
            with diagnostic_phase("start_execution"):
                state.run = await checkpoint.start_execution()
            with diagnostic_phase("reserve_fill_stop"):
                state.run = await checkpoint.reserve_fill_stop()
            with diagnostic_phase("start_acquisition"):
                state.claim = await self._leases.start_acquisition(state.claim)
            with diagnostic_phase("publication"):
                state.initial_validation = await self._assert_publication(state.run) is True
            assert self.options.chromium is not None and self.options.owned_runs_root is not None
            log_d_form_stage(current_stage, "success", "OK", began)
            current_stage = "page"
            state.owned_browser = OwnedDFormBrowser(
                chromium=self.options.chromium,
                root=self.options.owned_runs_root,
                origin=self.manifest.site.source.origin,
                contract=self.options.login_contract,
                chromium_sandbox=self.options.chromium_sandbox,
            )

            async def fence() -> None:
                await self._fence(state, checkpoint, trace_control=True, phase="control")

            async def keep_portal_alive(budget_seconds: float | None) -> None:
                now = datetime.now(UTC)
                deadline = state.run.worker_deadline
                assert state.claim is not None
                remaining = min(deadline, state.claim.deadline) if deadline is not None else now
                if (
                    budget_seconds is None
                    or time.monotonic() - state.last_fence_started >= _PORTAL_FENCE_INTERVAL
                    or (remaining - now).total_seconds() <= budget_seconds + _PORTAL_FENCE_MARGIN
                ):
                    started = time.monotonic()
                    try:
                        await self._fence(state, checkpoint, phase="portal")
                    except TimeoutError as error:
                        # A refresh timeout is a fence failure, not a portal DOM timeout.
                        raise BrowserReadExecutionError("timeout") from error
                    log_d_form_stage("portal_keepalive", "success", "OK", started)

            await state.owned_browser.create_and_login(self._login_vault(state.run), fence)
            current_stage = "portal"
            await state.owned_browser.prepare_portal(keep_portal_alive)
            native = cast(dict[str, object], state.owned_browser.native)
            state.target = DFormTarget(run.owner, run.task_id, run.run_id, binding, dict(native))
            state.resource_ref = canonical_json(
                {
                    "run": run.run_id,
                    "task": run.task_id,
                    "owner": run.owner.model_dump(mode="json"),
                    "native": dict(native),
                    "job": state.owned_browser.job.job_ref,
                    "binding_id": binding.binding_id,
                    "binding_revision": binding.binding_revision,
                    "lease_epoch": state.claim.lease_epoch,
                    "operation_id": state.claim.operation_id,
                    "holder_id": state.claim.holder_id,
                    "chromium_sha256": self.options.chromium_sha256,
                    "ownership": "created_by_this_runtime",
                }
            ).encode()
            await self._fence(state, checkpoint, trace_control=True, phase="acquire")
            state.acquired_evidence = self.options.proof_context.digest(
                "d-form-acquired.v1",
                state.resource_ref,
            )
            with diagnostic_phase("record_acquired"):
                state.claim = await self._leases.record_acquired(
                    state.claim, state.acquired_evidence
                )
            await self._fence(state, checkpoint, trace_control=True, phase="acquire")
            origin = urlsplit(self.manifest.site.source.origin)
            request = {
                "mode": "FILL_STOP",
                "binding": {
                    **native,
                    "source_port": origin.port or (443 if origin.scheme == "https" else 80),
                },
                "inputs": arguments,
                "local_gate": False,
            }
            payload = canonical_json(request).encode("utf-8")
            current_stage = "fill"
            log_d_form_stage(current_stage, "started", "OK", began)
            cli_args = [
                str(self.options.python),
                "-B",
                str(Path(__file__).with_name("d_form_cli.py")),
                "--receipt",
                str(state.receipt_path),
            ]
            takeover_read_fd = None
            if sys.platform == "linux":
                takeover_read_fd, state.takeover_write_fd = os.pipe()
                cli_args.extend(("--takeover-fd", str(takeover_read_fd)))
            else:
                cli_args.extend((
                    "--cancel-event", state.event_name,
                    "--takeover-event", state.takeover_event_name,
                ))
            try:
                state.process = await asyncio.create_subprocess_exec(
                    *cli_args,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    env=_runtime_environment(),
                    limit=2048,
                    creationflags=(
                        getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
                    ),
                    pass_fds=() if takeover_read_fd is None else (takeover_read_fd,),
                )
            finally:
                if takeover_read_fd is not None:
                    os.close(takeover_read_fd)
                    if state.process is None:
                        state.close_takeover_pipe()
            root = psutil.Process(state.process.pid)
            state.owned[root.pid] = (root.create_time(), Path(root.exe()).resolve())
            output = asyncio.create_task(self._output(state))
            await self._fence(state, checkpoint, phase="before_input")
            # One HumanGate reservation barrier immediately before the only input.
            with diagnostic_phase("assert_fill_stop_reservation"):
                await checkpoint.assert_fill_stop_reservation()
            # The server-verified Chat confirmation already covers these exact
            # inputs. Standalone D callers retain their native coordination gate.
            log_d_form_stage("chat_confirmation", "success", "OK", began)
            assert state.process.stdin is not None
            state.input_sent = True
            state.process.stdin.write(payload)
            await state.process.stdin.drain()
            state.process.stdin.close()
            while state.process.returncode is None:
                if time.monotonic() - state.began > _D_WINDOW_SECONDS:
                    failure = "EXECUTION_TIMEOUT"
                    await self._stop(state)
                    break
                if state.output_invalid:
                    failure = "RECEIPT_INVALID"
                    await self._stop(state)
                    break
                await self._fence(state, checkpoint)
                self._inventory(state)
                await asyncio.sleep(0.5)
            if state.process.returncode is not None:
                await state.process.wait()
            if output is not None:
                await asyncio.wait_for(asyncio.shield(output), 2)
            # Acquisition can finish between the last heartbeat and process exit.
            if state.connected and state.acquired_evidence is None:
                await self._fence(state, checkpoint)
            state.stopped = self._exited(state)
            state.attachment_cleanup_proven = (
                state.stopped
                and not state.output_invalid
                and state.stages.get(7, {}).get("status") == "PASS"
                and state.process.returncode in (0, 2)
            )
            current_stage = "receipt"
            log_d_form_stage(current_stage, "started", "OK", began)
            state.report = self._report(state, failure)
            log_d_form_stage(
                current_stage,
                "success" if state.report.verification == "verified" else "failed",
                state.report.error_code,
                began,
            )
            with diagnostic_phase("receipt"):
                await checkpoint.record_fill_stop(state.report)
                state.run = await checkpoint.refresh(allow_cancel=True)
            if state.report.execution_status == "takeover_stopped":
                return self._takeover_outcome(state)
            if state.report.verification != "verified":
                effect: Literal["not_sent", "acknowledged", "unknown"] = (
                    "unknown"
                    if (
                        state.report.execution_status == "unknown"
                        or state.report.actions_attempted != state.report.actions_completed
                    )
                    else ("acknowledged" if state.report.actions_completed else "not_sent")
                )
                return BrowserReadOutcome(
                    effect,
                    "mismatch" if state.report.verification == "mismatch" else "incomplete",
                    dispatch_failure_code="timeout"
                    if failure == "EXECUTION_TIMEOUT"
                    else "invalid_response",
                )
            value = {
                "mode": "FILL_STOP",
                "execution_status": "filled_stopped",
                "field_checks": state.report.field_checks.model_dump(),
                "actions_completed": state.report.actions_completed,
                "submit_actions": 0,
                "model_requests": 0,
                "seconds": state.report.seconds,
            }
            evidence, digest = self._fill_digests(state, value)
            return self._filled_outcome(state, value, evidence, digest)
        except asyncio.CancelledError:
            log_d_form_stage("cancel", "cancelled", "CANCELLED", began)
            await self._stop(state)
            raise
        except (BrowserReadExecutionError, BrowserLeaseError, psutil.Error) as error:
            failed_stage = (
                state.owned_browser.current_stage
                if (state.owned_browser is not None and current_stage in {"page", "portal"})
                else current_stage
            )
            log_d_form_stage(failed_stage, "failed", getattr(error, "code", "error"), began)
            await self._stop(state)
            if not state.input_sent:
                if (
                    state.owned_browser is not None
                    and state.owned_browser.preparation_error in CODES
                ):
                    report = FillStopReport(
                        execution_status="failed",
                        verification="incomplete",
                        field_checks=FillStopChecks(),
                        actions_attempted=0,
                        actions_completed=0,
                        seconds=min(7200.0, max(0.0, time.monotonic() - state.began)),
                        error_code=cast(FillStopCode, state.owned_browser.preparation_error),
                        cleanup_confirmed=False,
                    )
                    await checkpoint.record_fill_stop(report)
                    state.report = report
                    return BrowserReadOutcome(
                        "not_sent", "incomplete", dispatch_failure_code="invalid_response"
                    )
                raise BrowserReadExecutionError("denied") from None
            if (
                output is not None
                and state.process is not None
                and state.process.returncode is not None
            ):
                try:
                    await asyncio.wait_for(asyncio.shield(output), 2)
                except Exception:
                    state.output_invalid = True
            state.attachment_cleanup_proven = (
                self._exited(state)
                and not state.output_invalid
                and state.stages.get(7, {}).get("status") == "PASS"
                and state.process is not None
                and state.process.returncode in (0, 2)
            )
            cancelled = isinstance(error, BrowserReadExecutionError) and error.code == "cancelled"
            state.report = self._report(state, "CANCELLED" if cancelled else "AUTHORITY_LOST")
            if cancelled:
                await checkpoint.record_fill_stop(state.report)
                cancel_effect: Literal["not_sent", "acknowledged", "unknown"] = (
                    "unknown"
                    if (
                        state.report.execution_status == "unknown"
                        or state.report.actions_attempted != state.report.actions_completed
                    )
                    else ("acknowledged" if state.report.actions_completed else "not_sent")
                )
                return BrowserReadOutcome(
                    cancel_effect, "incomplete", dispatch_failure_code="cancelled"
                )
            return BrowserReadOutcome("unknown", None, dispatch_failure_code="denied")
        except Exception as error:
            failed_stage = (
                state.owned_browser.current_stage
                if (state.owned_browser is not None and current_stage in {"page", "portal"})
                else current_stage
            )
            log_d_form_stage(failed_stage, "failed", getattr(error, "code", "error"), began)
            await self._stop(state)
            if not state.input_sent:
                raise BrowserReadExecutionError("invalid_response") from None
            return BrowserReadOutcome(
                "unknown",
                None,
                dispatch_failure_code="invalid_response",
            )
        finally:
            state.close_takeover_pipe()
            if state.process is not None and state.process.stdin is not None:
                state.process.stdin.close()
            if output is not None and not output.done():
                output.cancel()
                await asyncio.gather(output, return_exceptions=True)

    def _fill_digests(self, state: _State, value: Mapping[str, object]) -> tuple[bytes, bytes]:
        assert self._result_key is not None and state.report is not None
        assert state.resource_ref is not None
        evidence = self.options.proof_context.digest(
            "d-form-verification.v1",
            canonical_json(
                {
                    "resource": hashlib.sha256(state.resource_ref).hexdigest(),
                    "report": state.report.model_dump(mode="json"),
                    "stages": state.stages,
                    "worker_epoch": state.run.worker_epoch,
                    "lease_epoch": state.run.lease_epoch,
                }
            ).encode(),
        )
        digest = hmac.digest(
            self._result_key,
            b"d-form-result-v1\x00"
            + state.run.run_id.encode()
            + b"\x00"
            + canonical_json(value).encode(),
            hashlib.sha256,
        )
        return evidence, digest

    def _takeover_outcome(self, state: _State) -> BrowserReadOutcome:
        """The owner took over mid-fill: hand the window over without any verification."""
        assert state.report is not None
        value = {
            "mode": "FILL_STOP",
            "execution_status": "takeover_stopped",
            "completed_fields": list(state.report.completed_fields),
            "actions_completed": state.report.actions_completed,
            "submit_actions": 0,
            "model_requests": 0,
            "seconds": state.report.seconds,
        }
        evidence, digest = self._fill_digests(state, value)
        return BrowserReadOutcome(
            "acknowledged",
            None,
            handoff=HandoffSeal(
                automation_evidence_digest=evidence,
                automation_result_digest=digest,
                actions_completed=state.report.actions_completed,
                field_checks=state.report.field_checks,
                takeover=True,
                completed_fields=state.report.completed_fields,
            ),
        )

    def _filled_outcome(
        self,
        state: _State,
        value: Mapping[str, object],
        evidence: bytes,
        digest: bytes,
    ) -> BrowserReadOutcome:
        """Outcome of a verified fill; the split is the Run's trusted plan purpose."""
        assert self._cipher is not None and state.report is not None
        if state.initial_validation:
            # A trusted initial validation keeps M2 semantics: the verified fill
            # is its own result ("filled and stopped", never a business
            # submission) and terminal cleanup closes the window. No seal.
            envelope = self._cipher.encrypt_result(
                state.run.admission, value, evidence_digest=evidence, result_digest=digest
            )
            state.initial_outcome = BrowserReadOutcome(
                "acknowledged", "verified", envelope, digest, evidence
            )
            return state.initial_outcome
        # Filling is not the business result: the open window is handed to the
        # user, who alone may submit. Values are never re-encrypted here.
        return BrowserReadOutcome(
            "acknowledged",
            None,
            handoff=HandoffSeal(
                automation_evidence_digest=evidence,
                automation_result_digest=digest,
                actions_completed=state.report.actions_completed,
                field_checks=state.report.field_checks,
            ),
        )

    async def check_verified_candidate(self, candidate: RunSnapshot) -> None:
        state = self._state(candidate)
        # Exactly one proof source per Run: the trusted initial-validation fill,
        # or an ordinary handoff's verified readback. Neither stands in for the other.
        outcome: BrowserReadOutcome | BrowserHandoffCheck | None
        if state.initial_validation:
            outcome = state.initial_outcome
        elif state.readback is not None and state.readback.outcome == "verified":
            outcome = state.readback
        else:
            outcome = None
        if (
            outcome is None
            or candidate.verification != "verified"
            or state.report is None
            or state.report.verification != "verified"
            or not state.attachment_cleanup_proven
            or candidate.worker_id != state.run.worker_id
            or candidate.provider_key != self.options.provider_key
            or candidate.lease_epoch != state.run.lease_epoch
            or candidate.provider_manifest_digest != self.manifest_digest
            or candidate.protected_result != outcome.result
            or candidate.result_digest != outcome.result_digest
            or candidate.verification_evidence_digest != outcome.evidence_digest
        ):
            raise BrowserReadExecutionError("denied")

    def verified_persisted(self, run: RunSnapshot) -> None:
        state = self._state(run)
        state.initial_outcome = None
        state.readback = None

    async def hold_handoff(
        self, run: RunSnapshot, checkpoint: BrowserWorkerCheckpoint
    ) -> Literal["open", "closed"]:
        """Keep the exact lease held; only an exited owned root process counts as closed.

        A live root with no visible window is not distinguishable here, so the
        handoff then continues to its deadline.
        """
        state = self._state(run)
        capture = self._diagnostics_for(run.run_id)
        try:
            async with state.fence_lock:
                if capture is None:
                    await self._renew_login_claim(state, run)
                else:
                    with capture.phase("handoff_lease_renew"):
                        await self._renew_login_claim(state, run)
        except (Exception, asyncio.CancelledError):
            state.handoff_open = False
            await self._close_screen(state)
            raise
        if state.owned_browser is None or state.owned_browser.job is None:
            raise BrowserReadExecutionError("stale")
        # Reached only after the worker sealed this handoff and saw no cancel request.
        polled = state.owned_browser.job.poll()
        if polled is not None:
            state.handoff_open = False
            await self._close_screen(state)
            return "closed"
        state.handoff_open = True
        return "open"

    async def check_handoff(
        self, run: RunSnapshot, checkpoint: BrowserWorkerCheckpoint
    ) -> BrowserHandoffCheck:
        """No approved read-only result source exists; never touch the page."""
        return BrowserHandoffCheck("unsupported")

    async def lookup_capture(
        self, run: RunSnapshot, checkpoint: BrowserWorkerCheckpoint
    ) -> BrowserCaptureResolution:
        return BrowserCaptureResolution("unsupported")

    async def send_capture(
        self, run: RunSnapshot, checkpoint: BrowserWorkerCheckpoint
    ) -> BrowserCaptureResolution:
        return BrowserCaptureResolution("unsupported")

    async def stop(self, run: RunSnapshot, checkpoint: BrowserWorkerCheckpoint) -> None:
        await checkpoint.refresh(allow_cancel=True)
        if run.run_id not in self._states and run.lease_epoch is None:
            return
        await self._stop(self._state(run))

    async def cleanup(self, run: RunSnapshot) -> RunCleanup:
        capture = self._diagnostics_for(run.run_id)
        if capture is None:
            return await self._cleanup(run)
        try:
            with capture.phase("cleanup"):
                result = await self._cleanup(run)
            capture.mark("cleanup", result)
            return result
        finally:
            capture.close("cleanup_ended")

    async def _cleanup(self, run: RunSnapshot) -> RunCleanup:
        state = self._states.get(run.run_id)
        if state is None:
            return "released" if run.lease_epoch is None else "quarantined"
        async with state.cleanup_lock:
            if state.run.admission != run.admission:
                raise BrowserReadExecutionError("stale")
            state.close_takeover_pipe()
            await self._close_screen(state)
            if (
                run.status in {"completed", "failed", "cancelled"}
                and state.owned_browser is not None
                and state.claim is not None
            ):
                if state.process is not None and state.process.returncode is None:
                    await self._stop(state)
                return await self._close_owned_state(run, state)
            return await self._cleanup_state(run, state)

    async def _cleanup_state(self, run: RunSnapshot, state: _State) -> RunCleanup:
        if state.run.admission != run.admission or self._leases is None:
            raise BrowserReadExecutionError("stale")
        if state.released:
            return "released"
        if state.process is not None and state.process.returncode is None:
            await self._stop(state)
        state.attachment_cleanup_proven = self._attachments_exited(state)
        state.cleanup_proven = (
            state.attachment_cleanup_proven and state.owned_resource_cleanup_proven
        )
        if state.claim is None:
            absent = state.owned_browser is None and state.process is None
            return "released" if absent else "quarantined"
        if state.owned_browser is None:
            # Lease store permits this only for a committed never-sent reservation.
            if await self._leases.cleanup(state.claim):
                state.released = True
                state.cleanup_proven = True
                return "released"
        if not state.cleanup_proven or state.resource_ref is None:
            if not state.lease_quarantined:
                state.claim = await self._leases.quarantine(state.claim)
                state.lease_quarantined = True
            return "quarantined"
        state.release_evidence = self.options.proof_context.digest(
            "d-form-released.v1", state.resource_ref
        )
        if not await self._leases.cleanup(state.claim, state.release_evidence):
            return "quarantined"
        state.released = True
        return "released"

    def _attachments_exited(self, state: _State) -> bool:
        """Worker, its output and every owned-browser attachment provably ended.

        The release predicate of ``_cleanup_state``; never set from a guess.
        """
        return (
            self._exited(state)
            and not state.output_invalid
            and (
                state.owned_browser is None
                or state.owned_browser.attachment_cleanup_proven
                and state.owned_browser.observer_exited
            )
            and (
                state.process is None
                or not state.input_sent
                or state.stages.get(7, {}).get("status") == "PASS"
                and state.process.returncode in (0, 2)
            )
        )

    def install_cleanup_authority(
        self,
        authorize: Callable[[RunSnapshot], Awaitable[None]],
    ) -> None:
        self._cleanup_authorize = authorize

    async def close_owned_browser(self, run: RunSnapshot) -> RunCleanup:
        """Explicit terminal cleanup, independent of the old business session."""
        state = self._state(run)
        async with state.cleanup_lock:
            return await self._close_owned_state(run, state)

    async def _close_owned_state(self, run: RunSnapshot, state: _State) -> RunCleanup:
        """Share exact-Run close/proof/release between terminal and manual cleanup."""
        if state.run.admission != run.admission:
            raise BrowserReadExecutionError("stale")
        if state.released:
            return "released"
        if (
            run.status not in {"completed", "failed", "cancelled"}
            or self._cleanup_authorize is None
            or state.owned_browser is None
            or state.claim is None
            or not self._exited(state)
        ):
            raise BrowserReadExecutionError("denied")
        stage = "cleanup_owned"
        try:
            await self._cleanup_authorize(run)
            # Idempotent: the screen normally closed already in stop.
            await self._close_screen(state)
            if not state.owned_resource_cleanup_proven:
                await state.owned_browser.close_owned()
                state.owned_resource_cleanup_proven = (
                    state.owned_browser.owned_resource_cleanup_proven
                )
                log_d_form_stage(stage, "success", "OK", state.began)
            if state.resource_ref is None:
                # Actual Job/root close proof, no fabricated native/context record.
                state.resource_ref = canonical_json(
                    {
                        "run": run.run_id,
                        "task": run.task_id,
                        "owner": run.owner.model_dump(mode="json"),
                        "binding_revision": state.binding.binding_revision,
                        "closed_creation": state.owned_browser.closed_job_identity,
                    }
                ).encode()
            await self._cleanup_authorize(run)
            if (
                state.owned_browser.created_dir is not None
                and state.owned_resource_cleanup_proven
                and self._attachments_exited(state)
            ):
                # Terminal Run, authority just re-checked, full exit proven: delete
                # the exact run directory before the lease can be reused. A failure
                # is logged and kept; it never changes the release decision below.
                await state.owned_browser.remove_created_dir()
            stage = "cleanup_release"
            result = await self._cleanup_state(run, state)
            if result == "released":
                log_d_form_stage(stage, "success", "OK", state.began)
            elif not state.cleanup_failure_logged:
                # First missing fact, in the order _cleanup_state requires them.
                reason = (
                    "ATTACHMENT_PROOF_MISSING"
                    if not state.attachment_cleanup_proven
                    else "OWNED_PROOF_MISSING"
                    if not state.owned_resource_cleanup_proven
                    else "RESOURCE_REF_MISSING"
                    if state.resource_ref is None
                    else "LEASE_RELEASE_REJECTED"
                )
                log_d_form_stage(stage, "failed", reason, state.began)
                state.cleanup_failure_logged = True
            return result
        except Exception:
            if not state.cleanup_failure_logged:
                log_d_form_stage(stage, "failed", "error", state.began)
                state.cleanup_failure_logged = True
            raise

    async def check_cancel(self, run: RunSnapshot) -> None:
        state = self._state(run)
        if (
            not state.cancelled
            or not self._exited(state)
            or state.owned_browser is not None
            and not (
                state.owned_browser.attachment_cleanup_proven
                and state.owned_browser.observer_exited
            )
        ):
            raise BrowserReadExecutionError("denied")
        log_d_form_stage("cancel_check", "success", "OK", state.began)

    def _claim_state(self, claim: BrowserLeaseClaim, resource: bytes | None) -> _State:
        state = self._states.get(claim.auth.authorization_run_id or "")
        if (
            state is None
            or state.claim is None
            or state.run.owner != claim.auth.owner
            or state.claim != claim
            or resource is not None
            and resource != state.resource_ref
        ):
            raise BrowserLeaseError("browser_fill_stop_claim_mismatch")
        return state

    async def check_subject(self, claim: BrowserLeaseClaim, resource_ref: bytes) -> None:
        state = self._claim_state(claim, resource_ref)
        if state.owned_browser is None or state.target is None:
            raise BrowserLeaseError("browser_fill_stop_subject_unknown")

    async def verify(
        self, expected: BrowserProviderExpectation, evidence: bytes
    ) -> BrowserProviderFact:
        state = self._claim_state(expected.claim, expected.resource_ref)
        if (
            expected.manifest_digest != self.manifest_digest
            or expected.challenge
            != self.options.proof_context.challenge(expected.claim, self.manifest_digest)
        ):
            raise BrowserLeaseError("browser_fill_stop_proof_mismatch")
        outcome: Literal["acquired", "released"]
        if state.acquired_evidence is not None and hmac.compare_digest(
            evidence, state.acquired_evidence
        ):
            # Acquired evidence is assigned only after resource_ref at the acquire point.
            await self.check_subject(expected.claim, cast(bytes, state.resource_ref))
            outcome = "acquired"
        elif (
            state.release_evidence is not None
            and hmac.compare_digest(evidence, state.release_evidence)
            and state.cleanup_proven
            and self._exited(state)
        ):
            outcome = "released"
        else:
            raise BrowserLeaseError("browser_fill_stop_proof_unknown")
        return BrowserProviderFact(
            expected.claim.provider_key,
            expected.claim.operation_id,
            expected.claim.holder_id,
            expected.claim.lease_epoch,
            expected.challenge,
            self.manifest_digest,
            cast(bytes, state.resource_ref),
            outcome,
        )
