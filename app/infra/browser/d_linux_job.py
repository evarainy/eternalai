"""Run-owned Chromium with a Linux subreaper and a private proof pipe."""

from __future__ import annotations

import ctypes
import json
import math
import os
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import TypedDict, cast
from uuid import uuid4

if __name__ != "__main__":
    from app.ports.browser_read_execution import BrowserReadExecutionError


class _AnchorStatus(TypedDict, total=False):
    event: str
    anchor_pid: int
    anchor_pgid: int
    root_pid: int
    root_starttime: int
    chromium_pgid: int
    code: int
    root_exit_code: int | None


def _proc_stat(pid: int) -> tuple[bytes, int, int]:
    # The command name may contain spaces or parentheses. Fields start after its last `)`.
    fields = (Path("/proc") / str(pid) / "stat").read_bytes().rsplit(b")", 1)[1].split()
    return fields[0], int(fields[1]), int(fields[19])  # state, ppid, starttime (field 22)


def _verify_root(pid: int, starttime: int | None, executable: Path) -> float:
    import psutil

    if pid <= 0:
        raise BrowserReadExecutionError("denied")
    try:
        process = psutil.Process(pid)
        resolved = Path(process.exe()).resolve()
        created = process.create_time()
        _, _, observed_starttime = _proc_stat(pid)
    except (OSError, psutil.Error):
        raise BrowserReadExecutionError("denied") from None
    if observed_starttime != starttime or resolved != executable:
        raise BrowserReadExecutionError("denied")
    return created


if sys.platform == "linux":

    def _reap_children(root: subprocess.Popen[bytes] | None) -> bool:
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:  # ECHILD: no child is left for the subreaper.
                return True
            if pid == 0:
                return False
            if root is not None and pid == root.pid:
                root.returncode = os.waitstatus_to_exitcode(status)

    def _drain_children(
        root: subprocess.Popen[bytes] | None, anchor_pid: int, anchor_pgid: int
    ) -> None:
        # start_new_session made the root its group leader. An unreaped root pins the ID.
        if root is not None and root.returncode is None and root.pid != anchor_pgid:
            with suppress(ProcessLookupError):
                os.killpg(root.pid, signal.SIGKILL)
        while True:
            for entry in Path("/proc").iterdir():
                if not entry.name.isdecimal():
                    continue
                pid = int(entry.name)
                try:
                    state, parent, _ = _proc_stat(pid)
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    continue
                if parent == anchor_pid and state not in (b"Z", b"X", b"x"):
                    with suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGKILL)
            if _reap_children(root):
                return
            time.sleep(0.02)

    def _write_status(message: _AnchorStatus) -> None:
        # Write directly so a broken status pipe leaves no buffered shutdown flush.
        os.write(sys.stdout.fileno(), json.dumps(message).encode() + b"\n")

    def _anchor_main() -> int:
        os.setsid()
        if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
            return 2
        anchor_pid, anchor_pgid = os.getpid(), os.getpgrp()
        root: subprocess.Popen[bytes] | None = None
        with os.fdopen(sys.stdin.fileno(), "rb", buffering=0, closefd=False) as control:
            try:
                _write_status({
                    "event": "ready", "anchor_pid": anchor_pid, "anchor_pgid": anchor_pgid,
                })
                line = control.readline()
                if not line:
                    return 0
                launch = json.loads(line)
                if launch["cmd"] == "stop":
                    return 0
                if launch["cmd"] != "launch":
                    raise ValueError("invalid_anchor_command")
                root = subprocess.Popen(
                    launch["args"],
                    executable=launch["executable"],
                    env=launch["env"],
                    cwd=launch["cwd"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    close_fds=True,
                )
                _write_status({
                    "event": "started",
                    "root_pid": root.pid,
                    "root_starttime": _proc_stat(root.pid)[2],
                    "chromium_pgid": root.pid,
                })
                poller = select.poll()
                poller.register(control, select.POLLIN)
                while True:
                    if poller.poll(50):
                        line = control.readline()
                        if not line or json.loads(line)["cmd"] == "stop":
                            break
                        raise ValueError("invalid_anchor_command")
                    previous = root.returncode
                    _reap_children(root)
                    if previous is None and root.returncode is not None:
                        _write_status({"event": "root_exited", "code": root.returncode})
            except BrokenPipeError:
                pass  # The parent disappeared. Drain even if it never received `started`.
            finally:
                _drain_children(root, anchor_pid, anchor_pgid)
                with suppress(BrokenPipeError):
                    _write_status({
                        "event": "drained",
                        "root_exit_code": None if root is None else root.returncode,
                    })
        return 0


class _OwnedLinuxJob:
    def __init__(self) -> None:
        self.job_ref = f"linux-subreaper-v1-{uuid4().hex}"
        self._lock = threading.Lock()
        self._closing = False
        self._anchor: subprocess.Popen[bytes] | None = None
        self._launch: tuple[Path, list[str], Mapping[str, str], Path] | None = None
        self.pid = 0
        self._root_starttime: int | None = None
        self.resumed = False
        self._root_exit_code: int | None = None
        self._drain_reported = False
        self._drained = False
        self._stdout_eof = False
        self._status_buf = bytearray()

    def _check_closing(self) -> None:
        if self._closing:
            raise BrowserReadExecutionError("cancelled")

    def create_job(self) -> None:
        with self._lock:
            self._check_closing()
            anchor_env = {
                key: os.environ[key]
                for key in ("PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LD_LIBRARY_PATH",
                            "LANG", "LC_ALL", "TZ")
                if key in os.environ
            }
            self._anchor = subprocess.Popen(
                [sys.executable, "-B", str(Path(__file__).resolve()), "--anchor"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                env=anchor_env,
            )
            self._wait_event("ready", time.monotonic() + 5, starting=True)

    def create_root(
        self,
        executable: Path,
        args: list[str],
        environment: Mapping[str, str],
        cwd: Path,
        *,
        visible: bool = True,
    ) -> None:
        if not executable.is_absolute() or not executable.is_file() or not args:
            raise BrowserReadExecutionError("denied")
        self._launch = (executable, args, environment, cwd)

    def bind_root(self) -> None:
        with self._lock:
            if self._anchor is None or self._anchor.poll() is not None:
                raise BrowserReadExecutionError("denied")

    def resume(self) -> None:
        with self._lock:
            self._check_closing()
            assert self._anchor is not None and self._anchor.stdin is not None
            assert self._launch is not None
            executable, args, environment, cwd = self._launch
            command = json.dumps({
                "cmd": "launch",
                "executable": str(executable),
                "args": args,
                "env": dict(environment),
                "cwd": str(cwd),
            }).encode() + b"\n"
            self._check_closing()
            try:
                self._anchor.stdin.write(command)
                self._anchor.stdin.flush()
            except OSError:
                raise BrowserReadExecutionError("denied") from None
            started = self._wait_event("started", time.monotonic() + 10, starting=True)
            pid, starttime = started["root_pid"], started["root_starttime"]
            _verify_root(pid, starttime, executable.resolve())
            self._check_closing()
            self.pid, self._root_starttime = pid, starttime
            self.resumed = True

    def _read_event(self, timeout: float) -> _AnchorStatus | None:
        if sys.platform != "linux":
            raise BrowserReadExecutionError("denied")
        assert self._anchor is not None and self._anchor.stdout is not None
        pipe = self._anchor.stdout
        if pipe.closed:
            self._stdout_eof = True
            raise EOFError
        line, separator, rest = self._status_buf.partition(b"\n")
        if not separator:
            poller = select.poll()
            poller.register(pipe, select.POLLIN)
            if not poller.poll(math.ceil(timeout * 1000)):
                return None
            data = os.read(pipe.fileno(), 4096)
            if not data:
                self._stdout_eof = True
                raise EOFError
            self._status_buf.extend(data)
            line, separator, rest = self._status_buf.partition(b"\n")
            if not separator:
                return None
        self._status_buf = rest
        message = cast(_AnchorStatus, json.loads(line))
        if message["event"] == "root_exited":
            self._root_exit_code = message["code"]
        elif message["event"] == "drained":
            self._drain_reported = True
        return message

    def _wait_event(
        self, event: str, deadline: float, *, starting: bool = False
    ) -> _AnchorStatus:
        try:
            while (remaining := deadline - time.monotonic()) > 0:
                if starting:
                    self._check_closing()
                message = self._read_event(min(remaining, 0.05))
                if message is not None and message["event"] == event:
                    if starting:
                        self._check_closing()
                    return message
        except (EOFError, OSError):
            if starting:
                self._check_closing()
        raise BrowserReadExecutionError("denied")

    def poll(self) -> int | None:
        with self._lock:
            anchor = self._anchor
            if anchor is not None:
                try:
                    while self._read_event(0) is not None:
                        pass
                except (EOFError, OSError):
                    if self._root_exit_code is None:
                        raise BrowserReadExecutionError("denied") from None
            if self._root_exit_code is not None:
                return self._root_exit_code
            if anchor is None or anchor.poll() is not None or not self.resumed:
                raise BrowserReadExecutionError("denied")
            try:
                state, _, starttime = _proc_stat(self.pid)
            except (FileNotFoundError, ProcessLookupError):
                pass  # Wait briefly for the subreaper to deliver the actual exit status.
            except OSError:
                raise BrowserReadExecutionError("denied") from None
            else:
                if starttime != self._root_starttime:
                    raise BrowserReadExecutionError("denied")
                if state not in (b"Z", b"X", b"x"):
                    return None
            return self._wait_event("root_exited", time.monotonic() + 0.25)["code"]

    def _close_pipes(self) -> None:
        if self._anchor is not None:
            assert self._anchor.stdin is not None and self._anchor.stdout is not None
            try:
                with suppress(BrokenPipeError):
                    self._anchor.stdin.close()
            finally:
                self._anchor.stdout.close()

    def stop_and_wait(self, deadline: float) -> None:
        self._closing = True
        with self._lock:
            if self._drained:
                return
            anchor = self._anchor
            if anchor is None:
                self._drained = True
                return
            assert anchor.stdin is not None and anchor.stdout is not None
            try:
                if not anchor.stdin.closed:
                    try:
                        with suppress(BrokenPipeError):
                            anchor.stdin.write(b'{"cmd":"stop"}\n')
                            anchor.stdin.flush()
                    finally:
                        with suppress(BrokenPipeError):
                            anchor.stdin.close()
                # If waiting for exit timed out, the previous call already read the proof.
                if not self._drain_reported:
                    try:
                        self._wait_event("drained", deadline)
                    except BrowserReadExecutionError:
                        if self._stdout_eof or anchor.poll() is not None:
                            if anchor.poll() is None:
                                with suppress(subprocess.TimeoutExpired):
                                    anchor.wait(
                                        timeout=min(0.5, max(0.0, deadline - time.monotonic()))
                                    )
                            if anchor.poll() is not None:
                                self._close_pipes()
                        raise
                if anchor.wait(timeout=max(0.0, deadline - time.monotonic())) != 0:
                    self._close_pipes()
                    raise BrowserReadExecutionError("denied")
                self._drained = True
                anchor.stdout.close()
            except (OSError, subprocess.TimeoutExpired):
                raise BrowserReadExecutionError("denied") from None

    def close_handles(self) -> bool:
        with self._lock:
            exited = self._anchor is None or self._anchor.poll() is not None
            if self._drained:
                self._close_pipes()
            return self._drained and exited


if __name__ == "__main__" and sys.platform == "linux" and sys.argv[1:] == ["--anchor"]:
    raise SystemExit(_anchor_main())
