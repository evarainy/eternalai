"""Local pipe worker + closed-output supervisor for d_form_flow.py."""

import asyncio
import json
import logging
import math
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from types import FrameType
from typing import IO, TYPE_CHECKING, Literal, Protocol, TextIO, TypedDict, cast


class _WindowsProcedure(Protocol):
    argtypes: list[object]
    restype: object

    def __call__(self, *args: object) -> int | None: ...


class _WindowsKernel(Protocol):
    GetSystemDirectoryW: _WindowsProcedure
    CreateEventW: _WindowsProcedure
    OpenEventW: _WindowsProcedure
    SetEvent: _WindowsProcedure
    WaitForSingleObject: _WindowsProcedure
    CloseHandle: _WindowsProcedure


class _StageMessage(TypedDict):
    stage: int
    status: Literal["PASS", "FAIL"]
    seconds: float
    error_code: str

WALL_LIMIT = 1800
CANCEL_GRACE = 30
EVENT_PATTERN = re.compile(r"Local\\EAI_D_CANCEL_[0-9a-f]{32}\Z")
# Host-requested human takeover: the worker stops at its next action boundary.
TAKEOVER_PATTERN = re.compile(r"Local\\EAI_D_TAKEOVER_[0-9a-f]{32}\Z")


def windows_events() -> _WindowsKernel:
    import ctypes

    kernel = cast(_WindowsKernel, getattr(ctypes, "WinDLL")("kernel32", use_last_error=True))
    kernel.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
    kernel.CreateEventW.restype = ctypes.c_void_p
    kernel.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    kernel.OpenEventW.restype = ctypes.c_void_p
    kernel.SetEvent.argtypes = [ctypes.c_void_p]
    kernel.SetEvent.restype = ctypes.c_int
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int
    return kernel


def cancel_run(event_name: str) -> bool:
    # Windows TerminateProcess does not deliver Python SIGTERM. A caller must
    # set this transient, task-scoped event for graceful cancellation instead.
    return _set_named_event(event_name, EVENT_PATTERN)


def request_takeover(event_name: str) -> bool:
    """False until the supervisor has created the exact event; never creates it."""
    return _set_named_event(event_name, TAKEOVER_PATTERN)


def _set_named_event(event_name: str, pattern: re.Pattern[str]) -> bool:
    if sys.platform != "win32" or not pattern.fullmatch(event_name):
        return False
    kernel = windows_events()
    handle = kernel.OpenEventW(0x2, False, event_name)
    if not handle:
        return False
    try:
        return bool(kernel.SetEvent(handle))
    finally:
        kernel.CloseHandle(handle)


STAGES = set(range(1, 9))
STATUSES = {"PASS", "FAIL"}
# Kept independent of the browser runtime so the supervisor imports no browser.
CODES = {
    "OK",
    "CONFIG_FAILED",
    "SESSION_BUSY",
    "LOGIN_REQUIRED",
    "PAGE_CHANGED",
    "UNEXPECTED_DIALOG",
    "DOWNLOAD_BLOCKED",
    "EGRESS_BLOCKED",
    "SOURCE_URL_PARSE",
    "SOURCE_URL_CREDENTIALS",
    "SOURCE_URL_SCHEME",
    "SOURCE_URL_HOST",
    "SOURCE_URL_PORT",
    "SOURCE_ORIGIN_MISMATCH",
    "SOURCE_SET_CHANGED",
    "CONTROL_MISSING",
    "CONTROL_AMBIGUOUS",
    "CONTROL_CHANGED",
    "PAGE_STATE_MISMATCH",
    "ACTION_TIMEOUT",
    "OBSERVE_TIMEOUT",
    "CONNECT_TIMEOUT",
    "RESULT_MISMATCH",
    "FORM_SUBMIT_BLOCKED",
    "REPORTER_MISSING",
    "REPORTER_AMBIGUOUS",
    "REPORTER_INVALID",
    "CANCELLED",
    "HUMAN_TAKEOVER",
    "CLEANUP_FAILED",
    "REQUEST_GUARD_FAILED",
    "PREP_FAILED",
    "PAGE_CONTEXT_EVENT",
    "PAGE_MAIN_FRAME_NAV",
    "PAGE_CHILD_FRAME_NAV",
    "PAGE_TARGET_CLOSED",
    "PAGE_CONTEXT_SET_CHANGED",
    "PAGE_FRAME_SET_CHANGED",
    "WINDOW_PREP_FAILED",
    "WINDOW_LOOKUP_FAILED",
    "WINDOW_SET_FAILED",
    "WINDOW_VERIFY_FAILED",
}


def validate(line: str) -> _StageMessage | None:
    try:
        item = json.loads(line)
        if type(item) is not dict or set(item) != {"stage", "status", "seconds", "error_code"}:
            return None
        if type(item["stage"]) is not int or item["stage"] not in STAGES:
            return None
        if item["status"] not in STATUSES or item["error_code"] not in CODES:
            return None
        value = item["seconds"]
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 7200:
            return None
        if item["status"] == "PASS" and item["error_code"] != "OK":
            return None
        if item["status"] == "FAIL" and item["error_code"] == "OK":
            return None
        return cast(_StageMessage, item)
    except BaseException:
        return None


def emit(stage: int, status: str, seconds: float, code: str) -> None:
    item = dict(stage=stage, status=status, seconds=round(seconds, 3), error_code=code)
    os.write(1, (json.dumps(item) + "\n").encode())


def _runtime_environment() -> dict[str, str]:
    keys: tuple[str, ...]
    if sys.platform == "linux":
        keys = (
            "PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LD_LIBRARY_PATH", "FONTCONFIG_FILE",
            "FONTCONFIG_PATH", "LANG", "LC_ALL", "TZ",
        )
    else:
        keys = ("SystemRoot", "WINDIR", "COMSPEC", "PATH", "TEMP", "TMP")
    environment = {key: os.environ[key] for key in keys if key in os.environ}
    environment.update(
        PYTHON_DOTENV_DISABLED="1", OTEL_SDK_DISABLED="true", ANONYMIZED_TELEMETRY="false"
    )
    return environment


def guard_environment() -> None:
    essential = _runtime_environment()
    os.environ.clear()
    os.environ.update(essential)
    logging.disable(logging.CRITICAL)

    class Sink:
        def write(self, text: str) -> int:
            return len(text)

        def flush(self) -> None:
            pass

        def isatty(self) -> bool:
            return False

    sys.stdout = cast(TextIO, Sink())
    sys.stderr = cast(TextIO, Sink())


async def worker(
    request_path: str, event_name: str, takeover_name: str = "", *, takeover_fd: int | None = None
) -> int:
    # This file name is a local receipt destination; the request itself arrives
    # on stdin. Never persist parameters, bindings, names or exception details.
    guard_environment()
    cancel = asyncio.Event()
    takeover = asyncio.Event()
    loop = asyncio.get_running_loop()

    def stop(_signum: int, _frame: FrameType | None) -> None:
        loop.call_soon_threadsafe(cancel.set)

    for code in (signal.SIGINT, signal.SIGTERM):
        signal.signal(code, stop)

    if TYPE_CHECKING:
        from app.infra.browser.d_form_flow import Flow, Stop
    else:
        from d_form_flow import Flow, Stop

    watcher = None
    event_handle = None
    takeover_handle = None
    kernel = None
    if sys.platform == "win32":
        kernel = windows_events()
        event_handle = kernel.OpenEventW(0x100000, False, event_name)
        if takeover_name:
            takeover_handle = kernel.OpenEventW(0x100000, False, takeover_name)
        if not event_handle or takeover_name and not takeover_handle:
            emit(1, "FAIL", 0, "CONFIG_FAILED")
            return 2

        async def watch() -> None:
            while not cancel.is_set():
                state = kernel.WaitForSingleObject(event_handle, 0)
                if state == 0:
                    cancel.set()
                    return
                if state != 258:
                    cancel.set()
                    return
                if takeover_handle and not takeover.is_set():
                    # Only a cooperative stop request; never interrupts an action.
                    if kernel.WaitForSingleObject(takeover_handle, 0) == 0:
                        takeover.set()
                await asyncio.sleep(0.1)

        watcher = asyncio.create_task(watch())

    def read_takeover(fd: int) -> None:
        data = os.read(fd, 1)
        if data == b"T":
            takeover.set()
        if data in (b"T", b""):
            loop.remove_reader(fd)

    try:
        if takeover_fd is not None:
            os.set_inheritable(takeover_fd, False)
            os.set_blocking(takeover_fd, False)
            loop.add_reader(takeover_fd, read_takeover, takeover_fd)
        request = json.loads(sys.stdin.buffer.read())
        flow = Flow(request, emit, cancel, takeover)
        # Python worker sockets can only reach its task-owned loopback CDP or
        # its own asyncio listener. No model service is on this allowance.
        import psutil

        def audit(event: str, args: tuple[object, ...]) -> None:
            if event == "socket.connect":
                address = args[1]
                if isinstance(address, tuple) and address[:2] == ("127.0.0.1", flow.binding.port):
                    return
                if (
                    isinstance(address, tuple)
                    and address[0] == "127.0.0.1"
                    and any(
                        c.status == psutil.CONN_LISTEN and (c.laddr.ip, c.laddr.port) == address[:2]
                        for c in psutil.Process().net_connections(kind="tcp")
                    )
                ):
                    return
                raise RuntimeError("EGRESS_BLOCKED")
            if event == "socket.getaddrinfo" and args[0] not in (None, "127.0.0.1"):
                raise RuntimeError("EGRESS_BLOCKED")

        sys.addaudithook(audit)
        emit(1, "PASS", 0, "OK")
        summary = await flow.run()
        with Path(request_path).open("w", encoding="utf-8") as output:
            output.write(json.dumps(summary))
        return 0 if summary["passed"] else 2
    except Stop as error:
        emit(1, "FAIL", 0, error.code)
        return 2
    except BaseException:
        emit(1, "FAIL", 0, "PREP_FAILED")
        return 2
    finally:
        if takeover_fd is not None:
            loop.remove_reader(takeover_fd)
            os.close(takeover_fd)
        if watcher:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        if event_handle:
            kernel.CloseHandle(event_handle)
        if takeover_handle:
            kernel.CloseHandle(takeover_handle)


def supervisor(
    receipt_path: str | Path,
    request_bytes: bytes,
    cancel_event_name: str | None = None,
    takeover_event_name: str | None = None,
    *,
    takeover_fd: int | None = None,
) -> int:
    receipt_path = Path(receipt_path)
    child: subprocess.Popen[bytes] | None = None
    kernel = None
    event_handle = None
    takeover_handle = None
    event_name = ""
    takeover_name = ""
    owned: dict[int, tuple[float, Path]] = {}
    cancel_requested = False
    worker_ready = False
    cancel_forwarded = False
    cancelled_at: float | None = None

    def signal_cancel(_signum: int, _frame: FrameType | None) -> None:
        nonlocal cancel_requested
        cancel_requested = True

    def remember() -> None:
        if child is None or child.poll() is not None:
            return
        try:
            parent = psutil.Process(child.pid)
            if child.pid not in owned or parent.create_time() != owned[child.pid][0]:
                return
            for process in parent.children(recursive=True):
                try:
                    owned[process.pid] = (process.create_time(), Path(process.exe()).resolve())
                except psutil.NoSuchProcess:
                    pass
        except psutil.NoSuchProcess:
            pass

    def reclaim() -> bool:
        clean = True
        stopped: list[psutil.Process] = []
        # Only recorded descendants of this exact worker, with identical
        # creation time and executable, can be killed (never a reused PID).
        for pid, (created, executable) in reversed(list(owned.items())):
            try:
                process = psutil.Process(pid)
                if process.create_time() != created or Path(process.exe()).resolve() != executable:
                    clean = False
                    continue
                process.kill()
                stopped.append(process)
            except psutil.NoSuchProcess:
                pass
            except BaseException:
                clean = False
        if stopped:
            _, alive = psutil.wait_procs(stopped, timeout=5)
            if alive:
                clean = False
        return clean

    def request_cancel() -> bool:
        if kernel is not None and event_handle:
            return bool(kernel.SetEvent(event_handle))
        if child is not None and child.poll() is None:
            child.send_signal(signal.SIGTERM)
        return True

    def cancel_and_wait() -> bool:
        nonlocal cancelled_at
        clean = True
        try:
            remember()
            if cancelled_at is None:
                cancelled_at = time.perf_counter()
                clean = request_cancel()
            deadline = cancelled_at + CANCEL_GRACE
            if child is not None:
                while child.poll() is None and time.perf_counter() < deadline:
                    remember()
                    time.sleep(0.1)
                if child.poll() is None:
                    clean = False
        except BaseException:
            clean = False
        # Reclaim any proven helper/driver left behind even if worker exited.
        return reclaim() and clean

    try:
        previous = {
            code: signal.signal(code, signal_cancel) for code in (signal.SIGINT, signal.SIGTERM)
        }
        import psutil

        if sys.platform == "win32":
            import ctypes

            kernel = windows_events()
            event_name = cancel_event_name or "Local\\EAI_D_CANCEL_" + uuid.uuid4().hex
            event_handle = kernel.CreateEventW(None, True, False, event_name)
            if not event_handle or ctypes.get_last_error() == 183:
                emit(1, "FAIL", 0, "CONFIG_FAILED")
                return 2
            if takeover_event_name is not None:
                # Created before the worker exists; the host can set it only afterwards.
                takeover_name = takeover_event_name
                takeover_handle = kernel.CreateEventW(None, True, False, takeover_name)
                if not takeover_handle or ctypes.get_last_error() == 183:
                    emit(1, "FAIL", 0, "CONFIG_FAILED")
                    return 2

        worker_args = [
            sys.executable, "-B", str(Path(__file__).resolve()), "--worker", str(receipt_path),
        ]
        if takeover_fd is not None:
            worker_args.extend(("--takeover-fd", str(takeover_fd)))
        else:
            worker_args.extend((event_name, takeover_name))
        try:
            child = subprocess.Popen(
                worker_args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=(
                    getattr(subprocess, "CREATE_NO_WINDOW") if sys.platform == "win32" else 0
                ),
                pass_fds=() if takeover_fd is None else (takeover_fd,),
            )
        finally:
            if takeover_fd is not None:
                os.close(takeover_fd)
        process = psutil.Process(child.pid)
        owned[child.pid] = (process.create_time(), Path(process.exe()).resolve())
        messages: queue.Queue[_StageMessage | None] = queue.Queue(maxsize=32)
        # PIPE is passed for both streams in the Popen call directly above.
        child_stdin = cast(IO[bytes], child.stdin)
        child_stdout = cast(IO[bytes], child.stdout)

        def io() -> None:
            try:
                child_stdin.write(request_bytes)
                child_stdin.close()
                for line in child_stdout:
                    item = validate(line.decode("utf-8", errors="replace"))
                    if item is not None:
                        messages.put(item)
            except BaseException:
                pass
            finally:
                messages.put(None)

        threading.Thread(target=io, daemon=True).start()
        last = None
        start = time.perf_counter()
        while True:
            remember()
            if cancel_requested:
                if cancelled_at is None:
                    cancelled_at = time.perf_counter()
                if not cancel_forwarded and (kernel is not None or worker_ready):
                    request_cancel()
                    cancel_forwarded = True
            if (
                cancelled_at is None
                and kernel is not None
                and event_handle
                and kernel.WaitForSingleObject(event_handle, 0) == 0
            ):
                cancelled_at = time.perf_counter()
            deadline = start + WALL_LIMIT if cancelled_at is None else cancelled_at + CANCEL_GRACE
            if time.perf_counter() >= deadline:
                clean = cancel_and_wait()
                if not clean:
                    emit(7, "FAIL", 0, "CLEANUP_FAILED")
                emit(
                    8,
                    "FAIL",
                    time.perf_counter() - start,
                    "CANCELLED" if clean else "CLEANUP_FAILED",
                )
                return 2
            try:
                item = messages.get(timeout=0.1)
            except queue.Empty:
                continue
            if item is None:
                break
            if item["stage"] == 1 and item["status"] == "PASS":
                worker_ready = True
            last = item
            emit(
                stage=item["stage"],
                status=item["status"],
                seconds=item["seconds"],
                code=item["error_code"],
            )
        code = child.wait(timeout=5)
        if not reclaim():
            emit(7, "FAIL", 0, "CLEANUP_FAILED")
            emit(8, "FAIL", time.perf_counter() - start, "CLEANUP_FAILED")
            return 2
        return (
            0
            if code == 0 and last is not None and last["stage"] == 8 and last["status"] == "PASS"
            else 2
        )
    except BaseException:
        clean = child is None or cancel_and_wait()
        if not clean:
            emit(7, "FAIL", 0, "CLEANUP_FAILED")
        emit(8, "FAIL", 0, "CANCELLED" if clean else "CLEANUP_FAILED")
        return 2
    finally:
        if kernel is not None:
            if event_handle:
                kernel.CloseHandle(event_handle)
            if takeover_handle:
                kernel.CloseHandle(takeover_handle)
        for code, handler in locals().get("previous", {}).items():
            signal.signal(code, handler)


def main() -> int:
    args = sys.argv
    takeover_fd = None
    if (
        sys.platform == "linux" and len(args) == 5
        and args[1] in ("--receipt", "--worker") and args[3] == "--takeover-fd"
    ):
        try:
            takeover_fd = int(args[4])
        except ValueError:
            takeover_fd = 0
        if takeover_fd <= 2:
            emit(1, "FAIL", 0, "CONFIG_FAILED")
            return 2
        if args[1] == "--worker":
            return asyncio.run(worker(args[2], "", takeover_fd=takeover_fd))
        args = args[:3]
    if len(args) == 5 and args[1] == "--worker":
        return asyncio.run(worker(args[2], args[3], args[4]))
    if len(args) == 3 and args[1] == "--cancel":
        result = cancel_run(args[2])
        emit(7, "PASS" if result else "FAIL", 0, "OK" if result else "CONFIG_FAILED")
        return 0 if result else 2
    if (
        len(args) not in (3, 5, 7)
        or args[1] != "--receipt"
        or len(args) >= 5
        and args[3] != "--cancel-event"
        or len(args) == 7
        and (args[5] != "--takeover-event" or not TAKEOVER_PATTERN.fullmatch(args[6]))
    ):
        emit(1, "FAIL", 0, "CONFIG_FAILED")
        return 2
    try:
        return supervisor(
            Path(args[2]).resolve(),
            sys.stdin.buffer.read(),
            args[4] if len(args) >= 5 else None,
            args[6] if len(args) == 7 else None,
            takeover_fd=takeover_fd,
        )
    except BaseException:
        emit(1, "FAIL", 0, "PREP_FAILED")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
