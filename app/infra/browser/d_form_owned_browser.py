"""One Run-owned browser and normal OA login; no IO at import.

The host supplies the run fence and navigation contract. No attached-browser
fallback, cookie restoration, tracing, retry, model call, save or business submission.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import shutil
import stat
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from app.browser_skill.site_rules import canonical_origin
from app.infra.browser.d_form_cli import CODES
from app.infra.browser.d_form_diagnostics import (
    DFormDiagnostics,
    active_diagnostics,
    diagnostic_phase,
)
from app.infra.browser.d_linux_job import _OwnedLinuxJob, _verify_root
from app.infra.browser.oa_browser_login import RunBoundOACredentialVault
from app.ports.browser_read_execution import BrowserReadExecutionError
from app.ports.credential_binding import PasswordBindingCredential

if TYPE_CHECKING:
    from app.infra.browser.d_portal_flow import PortalFence

_logger = logging.getLogger("uvicorn.error.d_form")
_D_FORM_LOG_STAGES = frozenset(
    {
        "configuration",
        "binding",
        "installation",
        "precondition",
        "lease",
        "page",
        "control",
        "submit",
        "identity",
        "portal",
        "fill",
        "receipt",
        "cancel",
        "cancel_check",
        "failure",
        "browser_start",
        "chromium_port_wait",
        "login_driver",
        "credential",
        "login_response",
        "credential_login_id",
        "credential_password",
        "control_login_id_wait",
        "control_password_wait",
        "control_submit_wait",
        "control_fence_lock",
        "control_fence_refresh",
        "control_fence_lease",
        "control_guard_denied",
        "portal_stop",
        "portal_entry",
        "portal_keepalive",
        "management_caller",
        "management_binding",
        "management_grant",
        "management_read",
        "management_prepare",
        "management_activate",
        "management_operation",
        "publication_prepare",
        "publication_activate",
        "publication_read",
        "chat_confirmation",
        "takeover",
        "cleanup_owned",
        "cleanup_release",
        "cleanup_profile",
        "worker_1",
        "worker_2",
        "worker_3",
        "worker_4",
        "worker_5",
        "worker_6",
        "worker_7",
        "worker_8",
    }
)
_D_FORM_LOG_STATUSES = frozenset(
    {
        "started",
        "success",
        "failed",
        "cancelled",
        "pending",
        "unavailable",
        "ready",
        "received",
    }
)
_D_FORM_LOG_CODES = frozenset(CODES) | frozenset(
    {
        "unsupported",
        "denied",
        "stale",
        "cancelled",
        "timeout",
        "invalid_response",
        "unavailable",
        "error",
        "RECEIPT_INVALID",
        "EXECUTION_TIMEOUT",
        "AUTHORITY_LOST",
        "d_form_config_missing",
        "d_form_binding_unavailable",
        "browser_login_response_invalid",
        "browser_login_subject_mismatch",
        "browser_binding_stale",
        "browser_binding_inactive",
        "browser_binding_revision_mismatch",
        "browser_fill_stop_scope_denied",
        "browser_login_run_stale",
        "browser_login_lease_stale",
        "browser_credential_grant_invalid",
        "browser_credential_purpose_invalid",
        "browser_auth_expired",
        "browser_session_authorization_invalid",
        "browser_owner_or_binding_mismatch",
        "d_form_authorization_denied",
        "d_form_authorization_missing",
        "d_form_review_pending",
        "d_form_resource_scope_denied",
        "d_form_subject_proof_unavailable",
        "d_form_subject_mismatch",
        "store_error",
        "value_error",
        "os_error",
        "browser_publication_already_prepared",
        "browser_publication_capability_changed",
        "browser_publication_capability_unavailable",
        "browser_publication_conflict",
        "browser_publication_denied",
        "browser_publication_head_changed",
        "browser_publication_head_required",
        "browser_publication_inactive",
        "browser_publication_initial_invalid",
        "browser_publication_manifest_invalid",
        "browser_publication_not_found",
        "browser_publication_reference_invalid",
        "browser_publication_registry_unavailable",
        "browser_publication_review_denied",
        "browser_publication_review_required",
        "browser_publication_review_unavailable",
        "browser_publication_revision_conflict",
        "browser_publication_revision_invalid",
        "browser_publication_rollback_source_invalid",
        "browser_publication_source_denied",
        "browser_publication_storage_invalid",
        "browser_publication_store_unavailable",
        "browser_publication_version_conflict",
        # Fixed reasons of the kept owned-browser refusals; one code per refusal point.
        "ROUTE_ORIGIN_DENIED",
        "VIOLATION_FOREIGN_NAVIGATION",
        "VIOLATION_UNCLASSIFIED",
        "LOGIN_STOP_VISIBLE",
        "CONTROL_PASSWORD_TYPE",
        "CDP_PORT_TIMEOUT",
        "CDP_TARGET_TIMEOUT",
        # Fixed browser_start sub-step that raised; details go to d_form_browser_failure.
        "BROWSER_START_DIRS",
        "BROWSER_START_JOB_CREATE",
        "BROWSER_START_JOB_ROOT",
        "BROWSER_START_JOB_BIND",
        "BROWSER_START_JOB_RESUME",
        "BROWSER_START_PORT_FILE",
        "BROWSER_START_DRIVER",
        "BROWSER_START_CDP_CONNECT",
        "BROWSER_START_CDP_CONTEXT",
        "BROWSER_START_GUARD",
        # Fixed reason a terminal cleanup kept the lease out of release.
        "ATTACHMENT_PROOF_MISSING",
        "OWNED_PROOF_MISSING",
        "RESOURCE_REF_MISSING",
        "LEASE_RELEASE_REJECTED",
        "AUTOMATION_STOP_FAILED",
        "JOB_HANDLE_CLOSE_FAILED",
        # Fixed reasons the exact run directory was kept; errno/winerror logged apart.
        "PROFILE_DIR_BOUNDARY_DENIED",
        "PROFILE_DIR_REMOVE_FAILED",
        "PORTAL_ENTRY_HTTP",
        "PORTAL_ENTRY_NAV_MISMATCH",
        "AUTH_WINDOW_INSUFFICIENT",
        "INPUT_INVALID",
        # Fixed store/authority refusals reachable from one fence; never free text.
        "browser_run_stale",
        "browser_run_worker_stale",
        "browser_run_not_found",
        "browser_run_checkpoint_stale",
        "browser_lease_stale",
        "browser_lease_required",
        "browser_write_confirmation_expired",
        "browser_write_confirmation_missing",
        "browser_write_confirmation_mismatch",
        "browser_write_confirmation_unapproved",
        "browser_write_preparation_missing",
        "browser_write_send_unreserved",
        "browser_fill_stop_dispatch_stale",
        "browser_fill_stop_publication_stale",
        "browser_owner_authorization_invalid",
        "browser_authority_transaction_required",
        "browser_policy_denied",
        "browser_capability_type_invalid",
        "browser_authorization_evidence_invalid",
        "browser_authorization_unavailable",
    }
)
_D_FORM_FENCE_FAILURE_TYPES = frozenset(
    {
        "BrowserRunStoreError",
        "BrowserReadExecutionError",
        "BrowserLeaseError",
        "BrowserAuthorizationError",
        "BrowserPublicationError",
        "ProgrammingError",
        "DBAPIError",
        "OperationalError",
        "IntegrityError",
        "InterfaceError",
        "SQLAlchemyError",
        "TimeoutError",
        "ValueError",
        "TypeError",
        "OSError",
        "AssertionError",
    }
)
_D_FORM_BROWSER_FAILURE_STEPS = frozenset(
    {
        "dirs",
        "job_create",
        "job_root",
        "job_bind",
        "job_resume",
        "port_file",
        "driver",
        "cdp_connect",
        "cdp_context",
        "guard",
        "driver_unroute",
        "driver_stop",
    }
)
_D_FORM_JOB_FAILURE_STEPS = frozenset({"job_create", "job_root", "job_bind", "job_resume"})
# Playwright exception names carry a "playwright." prefix, apart from the builtin TimeoutError.
_D_FORM_BROWSER_FAILURE_TYPES = _D_FORM_FENCE_FAILURE_TYPES | frozenset(
    {
        "FileNotFoundError",
        "FileExistsError",
        "PermissionError",
        "NotADirectoryError",
        "IsADirectoryError",
        "UnicodeDecodeError",
        "IndexError",
        "KeyError",
        "NotImplementedError",
        "ConnectionError",
        "ConnectionRefusedError",
        "ConnectionResetError",
        "playwright.Error",
        "playwright.TimeoutError",
        "playwright.TargetClosedError",
    }
)
# Fixed Stop codes for the portal preparation failure diagnosis only.
_D_FORM_PORTAL_STOP_CODES = frozenset(CODES) - {"OK"}
# Same fixed portal suffix as the Referer in app/infra/auth/oa.py:187; it is only
# joined to this owner's approved origin, never to an HTTP client base URL.
_PORTAL_ENTRY_PATH = "/wui/index.html"
_LOGIN_POST_PATH = "/api/hrm/login/checkLogin"


def log_d_form_stage(
    stage: str,
    status: str,
    code: object,
    began: float,
    *,
    capture: DFormDiagnostics | None = None,
    worker_ms: int | None = None,
) -> None:
    """Only closed protocol facts; never exception text or original worker output."""
    safe_stage = stage if type(stage) is str and stage in _D_FORM_LOG_STAGES else "failure"
    safe_status = status if type(status) is str and status in _D_FORM_LOG_STATUSES else "failed"
    safe_code = code if type(code) is str and code in _D_FORM_LOG_CODES else "error"
    elapsed_ms = max(0, int((time.monotonic() - began) * 1000))
    capture = capture or active_diagnostics()
    if capture is not None:
        if worker_ms is None:
            capture.mark(safe_stage, safe_status, source_elapsed_ms=elapsed_ms)
        else:
            capture.mark(safe_stage, safe_status, worker_duration_ms=worker_ms)
    _logger.info(
        "d_form stage=%s status=%s code=%s elapsed_ms=%d",
        safe_stage,
        safe_status,
        safe_code,
        elapsed_ms,
    )


def log_d_form_fence_failure(stage: str, error: BaseException, began: float) -> None:
    """One failed fence step: closed type/code/sqlstate, never exception text or values."""
    try:
        name = type(error).__name__
        code: object = getattr(error, "code", None)
        if name == "BrowserPublicationError":
            # Publication errors carry their fixed code in args, as in bootstrap.
            code = error.args[0] if len(error.args) == 1 else None
        sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
        _logger.info(
            "d_form_fence_failure stage=%s exception_type=%s error_code=%s "
            "sqlstate=%s elapsed_ms=%d",
            stage if type(stage) is str and stage in _D_FORM_LOG_STAGES else "failure",
            name if name in _D_FORM_FENCE_FAILURE_TYPES else "UnknownException",
            code if type(code) is str and code in _D_FORM_LOG_CODES else "error",
            sqlstate
            if type(sqlstate) is str
            and len(sqlstate) == 5
            and all(char in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ" for char in sqlstate)
            else "none",
            max(0, int((time.monotonic() - began) * 1000)),
        )
    except Exception:
        pass  # A diagnostic failure must not replace the fence exception.


def _closed_int(value: object) -> str:
    return str(value) if type(value) is int else "none"


# The only directory this runtime creates per run, directly under the owned root.
OWNED_RUNS_ROOT_NAME = "owned-resource-runs"
_RUN_DIRECTORY = re.compile(r"run-[0-9a-f]{32}")


def _is_link_or_reparse(path: Path) -> bool:
    """Symlink, junction or any other reparse point; never followed."""
    status = os.lstat(path)
    return stat.S_ISLNK(status.st_mode) or bool(
        getattr(status, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def log_d_form_browser_failure(step: str, error: BaseException, began: float, job: Any) -> None:
    """One failed browser_start sub-step: closed fields only, never text, paths or values."""
    try:
        last_error = "none"
        if step in _D_FORM_JOB_FAILURE_STEPS:
            try:
                import ctypes

                # Same thread, no await since the failing call; auxiliary only.
                last_error = _closed_int(getattr(ctypes, "get_last_error")())
            except Exception:
                pass  # Not available off Windows: keep the closed fallback.
        root_exit = "none"
        try:
            if job is not None and getattr(job, "resumed", False) is True:
                status = job.poll()  # Non-blocking; None while the root still runs.
                root_exit = "running" if status is None else _closed_int(status)
        except Exception:
            pass  # A closed or missing root handle keeps the other fields.
        kind = type(error)
        name = kind.__name__
        if kind.__module__.split(".", 1)[0] == "playwright":
            name = "playwright." + name
        code: object = getattr(error, "code", None)
        _logger.info(
            "d_form_browser_failure step=%s exception_type=%s error_code=%s errno=%s "
            "winerror=%s last_error=%s root_exit=%s elapsed_ms=%d",
            step if type(step) is str and step in _D_FORM_BROWSER_FAILURE_STEPS else "unknown",
            name if name in _D_FORM_BROWSER_FAILURE_TYPES else "UnknownException",
            code if type(code) is str and code in _D_FORM_LOG_CODES else "error",
            _closed_int(getattr(error, "errno", None)),
            _closed_int(getattr(error, "winerror", None)),
            last_error,
            root_exit,
            max(0, int((time.monotonic() - began) * 1000)),
        )
    except Exception:
        pass  # A diagnostic failure must not replace the start exception.


Fence = Callable[[], Awaitable[None]]


async def find_target_page(
    browser: Any, target_id: str, skip: Any = None
) -> tuple[Any, Any] | None:
    """One pass over attached pages: the (context, page) whose CDP target is target_id."""
    for wrapper in browser.contexts:
        for page in wrapper.pages:
            if page is skip:
                continue
            session = await wrapper.new_cdp_session(page)
            try:
                info = (await session.send("Target.getTargetInfo"))["targetInfo"]
            finally:
                await session.detach()
            if info.get("targetId") == target_id:
                return wrapper, page
    return None


BLOCK_SERVICE_WORKERS = """(() => {
 if (!navigator.serviceWorker) return;
 Object.defineProperty(ServiceWorkerContainer.prototype, 'register', {
   configurable: false, writable: false,
   value: async function() { throw new DOMException('Registration blocked', 'SecurityError'); }
 });
})()"""


@dataclass(frozen=True, slots=True, repr=False)
class OwnedOALoginContract:
    """Small trusted host input, never accepted from Chat or an HTTP command.

    Values must come from a deployment's sanitized contract. Optional supplied
    stop selectors cover captcha, MFA, SSO and warning controls; none is inferred.
    """

    login_path: str
    login_id: str
    password: str
    submit: str
    stops: Mapping[str, str] = field(repr=False)

    def __post_init__(self) -> None:
        for value in (self.login_path,):
            parsed = urlsplit(value)
            if (
                not value.startswith("/")
                or value.startswith("//")
                or parsed.netloc
                or parsed.scheme
                or parsed.query
                or parsed.fragment
                or "\\" in value
                or any(ord(c) < 32 for c in value)
                or len(value) > 2048
            ):
                raise ValueError("browser_login_contract_invalid")
        if not set(self.stops) <= {"captcha", "mfa", "sso", "warning"} or any(
            type(v) is not str or not 0 < len(v) <= 512 or "\x00" in v
            for v in (self.login_id, self.password, self.submit, *self.stops.values())
        ):
            raise ValueError("browser_login_contract_invalid")
        # Detach host mutable input once, before any await.
        object.__setattr__(self, "stops", MappingProxyType(dict(self.stops)))


def owned_provider_digest(
    publication: str, chromium_sha256: str, *, chromium_sandbox: bool = True
) -> bytes:
    from app.browser_skill.publication_contracts import canonical_json

    payload: dict[str, object] = {
        "mode": "FILL_STOP",
        "publication_digest": publication,
        "wall_seconds": 1800,
        "model_requests": 0,
        "browser_lifecycle": "owned_job_fill_stop_retained_v1",
        "chromium_sha256": chromium_sha256,
        "cleanup": "attachment_exit_and_exact_job_empty_before_release",
        "backend_exit": "kill_on_job_close_unsubmitted_fields_may_be_lost",
    }
    if sys.platform == "linux":
        payload.update(
            browser_lifecycle="owned_linux_subreaper_fill_stop_retained_v1",
            cleanup="attachment_exit_and_exact_subreaper_empty_before_release",
            backend_exit="kill_on_anchor_eof_unsubmitted_fields_may_be_lost",
        )
        if chromium_sandbox is False:
            payload["chromium_sandbox"] = False
    elif sys.platform != "win32":
        raise ValueError("browser_owned_platform_unsupported")
    return hashlib.sha256(canonical_json(payload).encode()).digest()


def _create_owned_job() -> Any:
    if sys.platform == "win32":
        from app.infra.browser.d_windows_query import _OwnedWindowsJob

        return _OwnedWindowsJob()
    if sys.platform == "linux":
        return _OwnedLinuxJob()
    raise BrowserReadExecutionError("unsupported")


def validate_owned_paths(chromium: Path, root: Path, digest: str, receipts: Path) -> None:
    workspace = Path(__file__).resolve().parents[3]
    if (
        not chromium.is_absolute()
        or not root.is_absolute()
        or root.is_symlink()
        or not receipts.is_absolute()
        or not root.is_dir()
        or not chromium.is_file()
        or chromium.is_symlink()
        or len(digest) != 64
        or any(c not in "0123456789abcdef" for c in digest)
        or root.resolve().is_relative_to(workspace)
        or root.resolve().is_relative_to(receipts.resolve())
        or receipts.resolve().is_relative_to(root.resolve())
    ):
        raise ValueError("browser_owned_configuration_invalid")


class OwnedDFormBrowser:
    """Registered in runtime state before the first resource-creating await.

    Native ownership survives FILL_STOP. Explicit cleanup or backend exit
    terminates the browser through its Windows Job or Linux subreaper.
    """

    def __init__(
        self,
        *,
        chromium: Path,
        root: Path,
        origin: str,
        contract: OwnedOALoginContract,
        chromium_sandbox: bool = True,
    ) -> None:
        self.chromium, self.root = chromium, root
        self.origin, self.contract = canonical_origin(origin), contract
        self.chromium_sandbox = chromium_sandbox
        self.job: Any = None
        self.playwright: Any = None
        self._driver_start: asyncio.Task[Any] | None = None
        self._driver_stop: asyncio.Task[None] | None = None
        self._automation_stop_requested = False
        self._portal_cleanup_lock = asyncio.Lock()
        self._login_http_route: Callable[[Any], Awaitable[None]] | None = None
        self.browser: Any = None
        self.context: Any = None
        self.page: Any = None
        self.native: dict[str, object] | None = None
        self.attachment_cleanup_proven = False
        # Separate proof for the remote screen's observer driver; only its real
        # stop sets it back. Never covers an automation-driver failure.
        self.observer_exited = True
        # A remote-screen button release failed in this window: no observer reattaches
        # for the rest of this Run (CDP disconnect does not release a held button).
        self.observer_input_fault = False
        # Set synchronously before the first driver start; never cleared afterwards.
        self.driver_start_attempted = False
        self.owned_resource_cleanup_proven = False
        self.identity_verified = False
        self.violation = False
        self._violation_seen = asyncio.Event()
        self._first_violation_code: str | None = None
        self.port = 0
        self.context_id: str | None = None
        self.target_id: str | None = None
        self.portal: Any = None
        self.preparation_error: str | None = None
        self.closed_job_identity: dict[str, object] | None = None
        # The exact run directory this instance created; set right after its mkdir.
        self.created_dir: Path | None = None
        self.created_dir_removed = False
        self.current_stage = "browser_start"
        self.began = time.monotonic()

    def _stage(self, stage: str, status: str = "started", code: object = "OK") -> None:
        self.current_stage = stage
        log_d_form_stage(stage, status, code, self.began)

    def _mark_violation(self, code: str) -> None:
        if not self.violation:
            self._first_violation_code = code
        self.violation = True
        self._violation_seen.set()

    async def _unless_violation(self, call: Awaitable[Any]) -> Any:
        """Return an established violation to the caller instead of waiting out a timeout."""
        work = asyncio.ensure_future(call)
        stop = asyncio.ensure_future(self._violation_seen.wait())
        try:
            await asyncio.wait((work, stop), return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                raise BrowserReadExecutionError("denied")
            return work.result()
        finally:
            for pending in (work, stop):
                if not pending.done():
                    pending.cancel()
            await asyncio.gather(work, stop, return_exceptions=True)

    def _violation_stop(self, *stages: str) -> None:
        # Route callbacks only record the first code; emit it once here (closed codes).
        self.preparation_error = "REQUEST_GUARD_FAILED"
        log_d_form_stage(
            "control_guard_denied",
            "failed",
            self._first_violation_code or "VIOLATION_UNCLASSIFIED",
            self.began,
        )
        for stage in stages:
            self._stage(stage, "failed", "REQUEST_GUARD_FAILED")

    async def _log_login_snapshot(self) -> None:
        ready_state = "unknown"
        matches: int | None = None
        visible: bool | None = None

        async def collect() -> None:
            nonlocal ready_state, matches, visible
            state = await self.page.evaluate("() => document.readyState")
            if type(state) is str and state in {"loading", "interactive", "complete"}:
                ready_state = state
            control = self.page.locator(self.contract.login_id)
            matches = await control.count()
            if matches == 0:
                visible = False
            elif matches == 1:
                visible = await control.is_visible()

        try:
            await asyncio.wait_for(collect(), 1)
        except Exception:
            pass  # An unavailable snapshot must preserve the original timeout.
        _logger.info(
            "d_form_control_snapshot ready_state=%s login_matches=%s login_visible=%s",
            ready_state,
            matches,
            visible,
        )

    async def _check_stops(self) -> None:
        """Configured captcha/MFA/SSO/warning controls stop before any credential use."""
        for selector in self.contract.stops.values():
            loc = self.page.locator(selector)
            for index in range(await loc.count()):
                if await loc.nth(index).is_visible():
                    self._stage("credential", "failed", "LOGIN_STOP_VISIBLE")
                    raise BrowserReadExecutionError("denied")

    async def protect_context(self, browser: Any, context: Any) -> Any:
        """Apply native download denial and registration blocking before navigation."""
        root = await browser.new_browser_cdp_session()
        await root.send(
            "Browser.setDownloadBehavior",
            {"behavior": "deny", "browserContextId": self.context_id},
        )
        # Same mechanism used by the installed driver's serviceWorkers='block',
        # with an immutable rejection. Bypassing a SW cache alone is insufficient.
        await context.add_init_script(BLOCK_SERVICE_WORKERS)
        return root

    def _start_login_driver(self, began: float) -> asyncio.Task[Any]:
        from playwright.async_api import async_playwright

        capture = active_diagnostics()

        async def start() -> Any:
            driver = await async_playwright().start()
            log_d_form_stage("login_driver", "success", "OK", began, capture=capture)
            return driver

        if self._automation_stop_requested:
            raise BrowserReadExecutionError("denied")
        # Register the actual start before another task can request cleanup.
        # Cancelling Playwright.start() itself can orphan the spawned Node process.
        log_d_form_stage("login_driver", "started", "OK", began)
        self.driver_start_attempted = True
        self.attachment_cleanup_proven = False
        self._driver_start = asyncio.create_task(start())
        return self._driver_start

    async def create_and_login(self, vault: RunBoundOACredentialVault, fence: Fence) -> None:
        """Exactly one private consumer and one matching main-frame login POST."""
        import psutil
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError

        self._stage("browser_start")
        await fence()
        step = "dirs"
        linux = sys.platform == "linux"
        try:
            folder = self.root / ("run-" + uuid4().hex)
            mode = 0o700 if linux else 0o777
            folder.mkdir(mode=mode)
            # Before any other mkdir or await: a partial start can still be reclaimed.
            self.created_dir = folder
            if linux:
                os.chmod(folder, 0o700)
            profile = folder / "profile"
            profile.mkdir(mode=mode)
            inherited: tuple[str, ...]
            private_dirs: tuple[tuple[str, str], ...]
            if linux:
                inherited = (
                    "PATH", "LD_LIBRARY_PATH", "FONTCONFIG_FILE", "FONTCONFIG_PATH",
                    "LANG", "LC_ALL", "TZ",
                )
                private_dirs = (
                    ("TMPDIR", "temp"), ("TEMP", "temp"), ("TMP", "temp"),
                    ("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                    ("XDG_CACHE_HOME", "cache"), ("XDG_RUNTIME_DIR", "runtime"),
                )
                launch_args = [
                    "--headless=new",
                    "--disable-gpu",
                    "--window-size=1280,800",
                    "--screen-info={1280x800}",
                    "--disable-field-trial-config",
                ]
                if self.chromium_sandbox is False:
                    launch_args.append("--no-sandbox")
            else:
                inherited = ("SystemRoot", "WINDIR", "COMSPEC")
                private_dirs = (
                    ("TEMP", "temp"), ("TMP", "temp"),
                    ("LOCALAPPDATA", "local"), ("APPDATA", "app"),
                )
                # Keep an occluded Windows window painting for remote screen and input.
                launch_args = [
                    "--disable-backgrounding-occluded-windows",
                    "--disable-renderer-backgrounding",
                    "--disable-features=CalculateNativeWinOcclusion",
                    "--start-maximized",
                ]
            environment = {key: os.environ[key] for key in inherited if key in os.environ}
            for key, name in private_dirs:
                destination = folder / name
                destination.mkdir(mode=mode, exist_ok=True)
                environment[key] = str(destination)
            step = "job_create"
            job = self.job = _create_owned_job()  # Publish ownership before native operations.
            if linux:
                await asyncio.to_thread(job.create_job)
            else:
                job.create_job()
            step = "job_root"
            job.create_root(
                self.chromium,
                [
                    str(self.chromium),
                    "--remote-debugging-address=127.0.0.1",
                    "--remote-debugging-port=0",
                    "--user-data-dir=" + str(profile),
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-background-networking",
                    "--disable-component-update",
                    "--disable-sync",
                    "--disable-extensions",
                    "--disable-breakpad",
                    "--disable-crash-reporter",
                    *launch_args,
                    "about:blank",
                ],
                environment,
                folder,
                visible=not linux,
            )
            step = "job_bind"
            job.bind_root()
            step = "job_resume"
            if linux:
                await asyncio.to_thread(job.resume)
            else:
                job.resume()
            step = "driver"
            await fence()
            driver_began = time.monotonic()
            driver_start = self._start_login_driver(driver_began)
            step = "port_file"
            # Chromium writes "<port>\n<browser path>" while the driver starts independently.
            began_wait = time.monotonic()
            deadline = began_wait + 25
            active_port = profile / "DevToolsActivePort"
            lines: list[str] = []
            while len(lines) < 2:
                if driver_start.done() and driver_start.exception() is not None:
                    step = "driver"
                    driver_start.result()
                if self._automation_stop_requested:
                    raise BrowserReadExecutionError("denied")
                if time.monotonic() >= deadline:
                    self._stage("browser_start", "failed", "CDP_PORT_TIMEOUT")
                    raise BrowserReadExecutionError("timeout")
                await asyncio.sleep(0.1)
                if active_port.is_file():
                    lines = active_port.read_text(encoding="ascii").splitlines()
            self.port = int(lines[0])
            log_d_form_stage("chromium_port_wait", "success", "OK", began_wait)
            step = "driver"
            try:
                driver = await asyncio.wait_for(
                    asyncio.shield(driver_start), max(0, driver_began + 30 - time.monotonic())
                )
            except TimeoutError:
                log_d_form_stage("login_driver", "failed", "timeout", driver_began)
                raise
            await fence()
            if self._automation_stop_requested:
                raise BrowserReadExecutionError("denied")
            self.playwright = driver
            step = "cdp_connect"
            # Exact browser endpoint: no HTTP discovery request, so a host HTTP proxy
            # never sits between the driver and this loopback port.
            self.browser = await self.playwright.chromium.connect_over_cdp(
                "ws://127.0.0.1:" + lines[0] + lines[1],
                timeout=10000,
            )
            step = "cdp_context"
            # Replace this new Job's empty startup page with one page in a new context.
            startup = self.browser.contexts[0].pages[0]
            root = await self.browser.new_browser_cdp_session()
            created = await root.send("Target.createBrowserContext", {"disposeOnDetach": False})
            self.context_id = created["browserContextId"]
            created = await root.send(
                "Target.createTarget",
                {
                    "url": "about:blank",
                    "browserContextId": self.context_id,
                    "newWindow": True,
                    "background": False,
                },
            )
            self.target_id = created["targetId"]
            await root.detach()
            deadline = time.monotonic() + 10
            while self.page is None:
                found = await find_target_page(self.browser, self.target_id, startup)
                if found is not None:
                    self.context, self.page = found
                if self.page is None:
                    if time.monotonic() >= deadline:
                        self._stage("browser_start", "failed", "CDP_TARGET_TIMEOUT")
                        raise BrowserReadExecutionError("timeout")
                    await asyncio.sleep(0.1)
            await startup.close()
            step = "guard"
            protected = await self.protect_context(self.browser, self.context)
            await protected.detach()
            host = urlsplit(self.origin).hostname

            async def route(item: Any) -> None:
                # Only the configured OA host (baseline 4); its own requests pass unchanged.
                request = item.request
                if urlsplit(request.url).hostname == host:
                    await item.continue_()
                    return
                if request.is_navigation_request() and request.frame is self.page.main_frame:
                    # Leaving the OA site, not a blocked resource of an OA page.
                    if not self.violation:
                        log_d_form_stage(
                            self.current_stage, "failed", "ROUTE_ORIGIN_DENIED", self.began
                        )
                    self._mark_violation("VIOLATION_FOREIGN_NAVIGATION")
                await item.abort()

            async def websocket(item: Any) -> None:
                await item.close()  # Context routes do not cover WebSockets; none is opened.

            self._login_http_route = route
            await self.context.route("**/*", route)
            await self.context.route_web_socket("**/*", websocket)
        except Exception as error:
            log_d_form_browser_failure(step, error, self.began, self.job)
            try:
                self._stage("browser_start", "failed", "BROWSER_START_" + step.upper())
            except Exception:
                pass  # A diagnostic failure must not replace the start exception.
            raise
        self._stage("browser_start", "success")
        self._stage("page")
        try:
            response = await self._unless_violation(
                self.page.goto(
                    self.origin + self.contract.login_path,
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
            )
        except (TimeoutError, PlaywrightTimeoutError):
            await self._log_login_snapshot()
            self._stage("page", "failed", "timeout")
            raise
        except BrowserReadExecutionError:
            if self.violation:
                self._violation_stop("page")
            raise
        self._stage("page", "success")
        if response is not None and (capture := active_diagnostics()) is not None:
            capture.request_timing("login_document", response.request)
        self._stage("control")
        controls = [
            self.page.locator(s)
            for s in (
                self.contract.login_id,
                self.contract.password,
                self.contract.submit,
            )
        ]
        current_step = "control_login_id_wait"

        async def wait_for_controls() -> None:
            nonlocal current_step
            stages = ("control_login_id_wait", "control_password_wait", "control_submit_wait")
            for stage, control in zip(stages, controls):
                current_step = stage
                self._stage(stage)
                await self._unless_violation(control.wait_for(state="visible", timeout=30000))
                self._stage(stage, "success")

        try:
            await asyncio.wait_for(wait_for_controls(), 30)
        except (TimeoutError, PlaywrightTimeoutError):
            await self._log_login_snapshot()
            self._stage(current_step, "failed", "OBSERVE_TIMEOUT")
            self._stage("control", "failed", "OBSERVE_TIMEOUT")
            raise
        except BrowserReadExecutionError:
            if self.violation:
                self._violation_stop(current_step, "control")
            raise
        # Credentials go only into one visible, enabled control of each kind.
        for control in controls:
            count = await control.count()
            if count != 1:
                self._stage(
                    "control",
                    "failed",
                    "CONTROL_MISSING" if count == 0 else "CONTROL_AMBIGUOUS",
                )
                raise BrowserReadExecutionError("denied")
            if not await control.is_visible() or not await control.is_enabled():
                self._stage("control", "failed", "CONTROL_CHANGED")
                raise BrowserReadExecutionError("denied")
        if await controls[1].get_attribute("type") != "password":
            self._stage("control", "failed", "CONTROL_PASSWORD_TYPE")
            raise BrowserReadExecutionError("denied")
        self._stage("control", "success")

        async def consume(credential: PasswordBindingCredential) -> None:
            await self._check_stops()
            self._stage("credential", "success")
            self._stage("credential_login_id")
            await controls[0].fill(credential.login_id.get_secret_value(), timeout=5000)
            self._stage("credential_login_id", "success")
            self._stage("credential_password")
            await controls[1].fill(credential.password.get_secret_value(), timeout=5000)
            self._stage("credential_password", "success")
            await fence()  # One run fence before the only credential POST.
            self._stage("submit")
            async with self.page.expect_response(
                lambda response: (
                    response.request.method == "POST"
                    and urlsplit(response.url).path == _LOGIN_POST_PATH
                ),
                timeout=15000,
            ) as pending:
                await controls[2].click(timeout=5000, no_wait_after=True)
                self._stage("submit", "success")
                self._stage("login_response")
            response = await pending.value
            self._stage("login_response", "received")
            self._stage("identity")
            await vault.verify_login_response(response=response)
            if (capture := active_diagnostics()) is not None:
                capture.request_timing("login_post", response.request)
            self.identity_verified = True
            self._stage("identity", "success")

        self._stage("credential")
        with diagnostic_phase("credential_flow"):
            await asyncio.wait_for(vault.consume_login(consume), 45)
        if linux:
            executable = self.chromium.resolve()
            pid = self.job.pid
            root_created = _verify_root(pid, self.job._root_starttime, executable)
        else:
            process = psutil.Process(self.job.pid)
            pid, root_created = process.pid, process.create_time()
            executable = self.chromium.resolve()
        site = urlsplit(self.origin)
        self.native = {
            "pid": pid,
            "created": root_created,
            "executable": str(executable),
            "profile": str(profile),
            "profile_root": str(folder),
            "port": self.port,
            "context_id": self.context_id,
            "target_id": self.target_id,
            "host": site.hostname,
            "scheme": site.scheme,
        }

    async def prepare_portal(self, fence: PortalFence) -> None:
        """Reuse the approved information/menu/unique-form contract, never fill.

        Its navigation actions are independent of the later three-field receipt.
        An exact preparation failure stops the worker before any field input.
        """
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError

        from app.infra.browser.d_form_flow import Stop
        from app.infra.browser.d_portal_flow import PortalFlow, PortalStep

        assert self.native is not None
        if self._automation_stop_requested or self.violation:
            raise BrowserReadExecutionError("denied")
        reuse_login = self.playwright is not None
        login_route = self._login_http_route
        if reuse_login and (not self.identity_verified or login_route is None):
            raise BrowserReadExecutionError("denied")
        self._stage("portal")
        site = urlsplit(self.origin)

        def emit(step: int, status: str, seconds: float, code: str) -> None:
            stage = PortalStep(step).name.lower()
            elapsed_ms = int(seconds * 1000)
            if (capture := active_diagnostics()) is not None:
                capture.mark(f"portal_{stage}", status, duration_ms=elapsed_ms)
            _logger.info(
                "d_form_portal step=%s status=%s code=%s elapsed_ms=%d",
                stage,
                status,
                code if code in CODES else "PREP_FAILED",
                elapsed_ms,
            )

        def publish_target(target_id: str) -> None:
            self.target_id = target_id

        self.portal = PortalFlow(
            {
                "mode": "READ_REPORTER",
                "inputs": None,
                "local_gate": True,
                "binding": {
                    **self.native,
                    "source_port": site.port or (443 if site.scheme == "https" else 80),
                },
            },
            emit,
            asyncio.Event(),
            fence,
            publish_target,
        )
        if reuse_login:
            # The matched target still belongs to this Run. Portal cleanup now owns the driver.
            self.portal.pw, self.portal.browser = self.playwright, self.browser
            self.playwright = self._driver_start = None
        self.attachment_cleanup_proven = False
        preparation_error: str | None = None
        failure: Literal["invalid_response", "timeout"] = "invalid_response"
        try:
            try:
                await fence(None)
                await self.portal.measure(
                    PortalStep.CONNECT, asyncio.wait_for(self.portal.connect(), 20)
                )
                self.browser, self.context, self.page = (
                    self.portal.browser,
                    self.portal.context,
                    self.portal.page,
                )
                if reuse_login:
                    # The portal's HTTP and WebSocket routes now take precedence, and
                    # the existing context keeps its download and service-worker guards.
                    assert login_route is not None
                    await self.context.unroute("**/*", login_route)
                    self._login_http_route = None
                else:
                    protection = await self.protect_context(self.browser, self.context)
                    self.portal.sessions.append(protection)
                await fence(45)
                if self.violation or self._automation_stop_requested:
                    raise BrowserReadExecutionError("denied")
                await self.portal.measure(
                    PortalStep.ENTRY, asyncio.wait_for(self.enter_portal_once(), 45)
                )
                await fence(0)
                await asyncio.wait_for(self.portal.prepare_page(), 60)
            except Stop as error:
                code = error.code
                preparation_error = code if code in _D_FORM_PORTAL_STOP_CODES else "PREP_FAILED"
            except (TimeoutError, PlaywrightTimeoutError):
                preparation_error, failure = "PREP_FAILED", "timeout"
            except PlaywrightError:
                preparation_error = "PREP_FAILED"
            # Attempted while still in this worker, before potentially slow driver shutdown.
            # An authority error here propagates before preparation_error can be published.
            await fence(20)
        finally:
            await self._cleanup_portal()
        if preparation_error is not None:
            self.preparation_error = preparation_error
            self._stage("portal_stop", "failed", preparation_error)
            raise BrowserReadExecutionError(failure)
        if not self.attachment_cleanup_proven:
            self.preparation_error = "CLEANUP_FAILED"
            self._stage("portal", "failed", "CLEANUP_FAILED")
            raise BrowserReadExecutionError("denied")
        if self._automation_stop_requested:
            raise BrowserReadExecutionError("denied")
        self.native = {**self.native, "target_id": self.portal.binding.target_id}
        self.target_id = self.portal.binding.target_id
        self._stage("portal", "success")

    async def enter_portal_once(self) -> None:
        """Reuse the verified target's portal document, or make the fixed GET once."""
        from playwright.async_api import Error as PlaywrightError

        from app.infra.browser.d_form_flow import Stop

        portal = self.portal
        page = portal.page
        entry_url = self.origin + _PORTAL_ENTRY_PATH
        portal.entry_attempted = True
        capture = active_diagnostics()
        mode = "identity_unverified"
        fixed_get_attempted = False
        log_d_form_stage("portal_entry", "started", "OK", self.began)
        try:
            if self.identity_verified:
                mode = "probe_stopped"
                mode = await portal.classify_entry(entry_url)
                if mode in ("already_ready", "home_committed"):
                    if capture is not None:
                        capture.mark("portal_navigation", mode)
                    log_d_form_stage("portal_entry", "success", "OK", self.began)
                    return
            if portal.cancel.is_set() or self._automation_stop_requested:
                raise Stop("CANCELLED")
            if portal.violation or self.violation:
                raise Stop(portal.violation or "PAGE_CHANGED")
            if capture is not None:
                capture.mark("portal_navigation", "fixed_entry_started")
            fixed_get_attempted = True
            response = await page.goto(
                entry_url,
                wait_until="domcontentloaded",
                timeout=30000,
            )
            if response is None or response.status >= 400:
                log_d_form_stage("portal_entry", "failed", "PORTAL_ENTRY_HTTP", self.began)
                raise Stop("PREP_FAILED")
            if capture is not None:
                capture.request_timing("portal_document", response.request)
            await portal.sources(portal.page, portal.cdp)
        except PlaywrightError:
            log_d_form_stage("portal_entry", "failed", "PORTAL_ENTRY_NAV_MISMATCH", self.began)
            raise Stop(portal.violation or "PREP_FAILED") from None
        finally:
            portal.entry_settled = True
            _logger.info(
                "d_form_portal control=entry mode=%s fixed_get_attempted=%s",
                mode,
                fixed_get_attempted,
            )
        log_d_form_stage("portal_entry", "success", "OK", self.began)

    async def _stop_login_driver(self) -> None:
        try:
            # A late start is only allowed to stop. Never connect it to Chromium.
            driver = self.playwright
            if driver is None and self._driver_start is not None:
                driver = await self._driver_start
            if driver is None:
                return
            if self.context is not None:
                try:
                    await asyncio.wait_for(self.context.unroute_all(behavior="ignoreErrors"), 3)
                except Exception as error:
                    # A failed route drain does not prevent disconnecting the driver.
                    log_d_form_browser_failure("driver_unroute", error, self.began, self.job)
            await driver.stop()
        except Exception as error:
            log_d_form_browser_failure("driver_stop", error, self.began, self.job)
            return
        # The caller may already have timed out. Only this actual stop proves exit.
        self.playwright = None
        self._driver_start = None
        self._login_http_route = None
        self.attachment_cleanup_proven = True

    async def _cleanup_portal(self) -> None:
        # The workflow and an external stop may both reach cleanup for the same driver.
        async with self._portal_cleanup_lock:
            if not self.attachment_cleanup_proven:
                self.attachment_cleanup_proven = await self.portal.cleanup()
                if self.attachment_cleanup_proven:
                    self._login_http_route = None

    async def stop_automation(self) -> None:
        """Disconnect the private Playwright driver, preserving this Job/window."""
        self._automation_stop_requested = True
        if self.portal is not None:
            self.portal.cancel.set()
            await self._cleanup_portal()
            return
        if self.playwright is not None or self._driver_start is not None:
            # Both the initial stop and terminal cleanup join the same real stop.
            if self._driver_stop is None:
                self._driver_stop = asyncio.create_task(self._stop_login_driver())
            try:
                await asyncio.wait_for(asyncio.shield(self._driver_stop), 10)
            except TimeoutError as error:
                log_d_form_browser_failure("driver_stop", error, self.began, self.job)
                return  # Attachment state unknown: the caller quarantines the lease.
        if self.portal is None and self.playwright is None and not self.driver_start_attempted:
            # No driver start was ever attempted and no portal exists: nothing attached.
            self.attachment_cleanup_proven = True

    async def remove_created_dir(self) -> bool:
        """Delete only the exact directory this instance created; True once it is gone.

        The caller must first prove the terminal Run's cleanup authority and that
        every attachment and the owned Job exited. The target must be a
        ``run-<32 hex>`` direct child of the trusted root whose resolved last
        segment is ``owned-resource-runs``; the root itself, an escape, or a
        symlink/junction/reparse target is refused. Links inside are removed,
        never followed. "Already absent" counts only after those checks.
        """
        target = self.created_dir
        if target is None:
            return False
        if self.created_dir_removed:
            return True
        try:
            root = self.root.resolve(strict=True)
            if (
                root.name != OWNED_RUNS_ROOT_NAME
                or target.parent != self.root
                or _RUN_DIRECTORY.fullmatch(target.name) is None
                or _is_link_or_reparse(self.root)
            ):
                self._profile_cleanup_failed("PROFILE_DIR_BOUNDARY_DENIED")
                return False
            try:
                if _is_link_or_reparse(target) or target.resolve(strict=True).parent != root:
                    self._profile_cleanup_failed("PROFILE_DIR_BOUNDARY_DENIED")
                    return False
            except FileNotFoundError:
                self.created_dir_removed = True
                log_d_form_stage("cleanup_profile", "success", "OK", self.began)
                return True
            await asyncio.to_thread(shutil.rmtree, target)
            if os.path.lexists(target):
                self._profile_cleanup_failed("PROFILE_DIR_REMOVE_FAILED")
                return False
        except OSError as error:
            # e.g. a file still held open on Windows; the directory stays as it is.
            self._profile_cleanup_failed("PROFILE_DIR_REMOVE_FAILED", error)
            return False
        self.created_dir_removed = True
        log_d_form_stage("cleanup_profile", "success", "OK", self.began)
        return True

    def _profile_cleanup_failed(self, code: str, error: OSError | None = None) -> None:
        log_d_form_stage("cleanup_profile", "failed", code, self.began)
        _logger.info(
            "d_form_profile_cleanup status=failed code=%s errno=%s winerror=%s",
            code,
            _closed_int(getattr(error, "errno", None)),
            _closed_int(getattr(error, "winerror", None)),
        )

    async def close_owned(self) -> None:
        """Caller must independently authorize this exact Run's cleanup first."""
        await self.stop_automation()
        job = self.job
        if job is not None:
            deadline = time.monotonic() + 10
            if sys.platform == "linux":
                await asyncio.to_thread(job.stop_and_wait, deadline)
            else:
                job.stop_and_wait(deadline)
            self.closed_job_identity = {"job": job.job_ref}
            handles_closed = (
                await asyncio.to_thread(job.close_handles)
                if sys.platform == "linux" else job.close_handles()
            )
            if not handles_closed:
                self._stage("cleanup_owned", "failed", "JOB_HANDLE_CLOSE_FAILED")
                raise BrowserReadExecutionError("denied")
        self.owned_resource_cleanup_proven = True
