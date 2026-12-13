"""Private, in-memory observation of one explicitly selected local D-form Run."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import event
from sqlalchemy.engine import Engine, ExceptionContext, ExecutionContext

if TYPE_CHECKING:
    from playwright.async_api import Request

_MAX_EVENTS = 256
_Capture = tuple["DFormDiagnostics", asyncio.Task[Any] | None, str]
_active: ContextVar[_Capture | None] = ContextVar("d_form_diagnostics", default=None)


@dataclass
class _SQLTiming:
    count: int = 0
    done: int = 0
    failed: int = 0
    ns: int = 0


def active_diagnostics() -> DFormDiagnostics | None:
    bound = _active.get()
    # A copied asyncio context in a sibling/child Task isn't an execution grant.
    if bound is None or not bound[0].live:
        return None
    try:
        task = asyncio.current_task()
    except RuntimeError:
        return None  # asyncio.to_thread can copy the context without an event loop.
    return bound[0] if task is bound[1] else None


@contextmanager
def diagnostic_phase(phase: str) -> Iterator[None]:
    capture = active_diagnostics()
    if capture is None:
        yield
    else:
        with capture.phase(phase):
            yield


class DFormDiagnostics:
    """Receives closed stage names and numeric observations from trusted call sites."""

    def __init__(self, engine: Engine, duration_seconds: float) -> None:
        loop = asyncio.get_running_loop()
        if not 0 < duration_seconds <= 300:
            raise ValueError("invalid D-form diagnostics duration")
        self._engine = engine
        self._expires = time.monotonic_ns() + int(duration_seconds * 1e9)
        self._started = 0
        self._stopped = ""
        self._events: list[dict[str, int | str]] = []
        self._overflow = 0
        self._sql: dict[str, _SQLTiming] = {}
        self._phase_ns: dict[str, tuple[int, int]] = {}
        self._open_sql: dict[int, tuple[_SQLTiming, int]] = {}
        self._timer: asyncio.TimerHandle | None = None
        listeners = (
            ("before_cursor_execute", self._before_sql),
            ("after_cursor_execute", self._after_sql),
            ("handle_error", self._failed_sql),
        )
        self._listeners: list[tuple[str, Callable[..., None]]] = []
        try:
            for name, callback in listeners:
                event.listen(engine, name, callback)
                self._listeners.append((name, callback))
        except BaseException:
            self.close("listener_failed")
            raise
        self._timer = loop.call_later(duration_seconds, self.close, "expired")

    @property
    def closed(self) -> bool:
        return bool(self._stopped)

    @property
    def live(self) -> bool:
        return bool(self._started and not self.closed and time.monotonic_ns() < self._expires)

    def start(self) -> bool:
        if self._started or self.closed or time.monotonic_ns() >= self._expires:
            return False
        self._started = time.monotonic_ns()
        return True

    @contextmanager
    def phase(self, phase: str) -> Iterator[None]:
        started = time.monotonic_ns()
        token = _active.set((self, asyncio.current_task(), phase))
        try:
            yield
        finally:
            _active.reset(token)
            if self.live:
                count, ns = self._phase_ns.get(phase, (0, 0))
                self._phase_ns[phase] = (count + 1, ns + time.monotonic_ns() - started)

    def mark(self, stage: str, status: str, **counters: int) -> None:
        if not self.live:
            return
        if len(self._events) == _MAX_EVENTS:
            self._overflow += 1
            return
        self._events.append(
            {
                "stage": stage,
                "status": status,
                "offset_ms": (time.monotonic_ns() - self._started) // 1_000_000,
                **counters,
            }
        )

    def request_timing(self, stage: str, request: Request) -> None:
        if not self.live:
            return
        timing = request.timing
        metrics = {}
        for name, earlier, later in (
            ("request_to_first_byte_ms", timing.get("requestStart"), timing.get("responseStart")),
            ("first_to_last_byte_ms", timing.get("responseStart"), timing.get("responseEnd")),
        ):
            if (
                earlier is not None
                and later is not None
                and 0 <= earlier <= later
                and math.isfinite(later)
            ):
                metrics[name] = round(later - earlier)
        self.mark(stage, "timing" if metrics else "timing_unavailable", **metrics)

    def close(self, reason: str) -> None:
        if self.closed:
            return
        self._stopped = reason
        if self._timer is not None:
            self._timer.cancel()
        for name, callback in self._listeners:
            event.remove(self._engine, name, callback)
        self._listeners.clear()
        # Abandoned attempts remain visible as count minus done and failed.
        self._open_sql.clear()

    def summary(self) -> dict[str, object]:
        return {
            "started": bool(self._started),
            "stopped": self._stopped,
            "events": [item.copy() for item in self._events],
            "overflow_events": self._overflow,
            "phases": {
                phase: {"count": count, "elapsed_us": ns // 1_000}
                for phase, (count, ns) in self._phase_ns.items()
            },
            "sql": {
                phase: {
                    "count": stats.count,
                    "done": stats.done,
                    "failed": stats.failed,
                    "elapsed_us": stats.ns // 1_000,
                }
                for phase, stats in self._sql.items()
            },
        }

    def _before_sql(
        self, _conn: object, _cursor: object, _statement: object, _params: object,
        context: ExecutionContext | None, _many: bool,
    ) -> None:
        bound = _active.get()
        if bound is None or bound[0] is not self or active_diagnostics() is None:
            return
        stats = self._sql.setdefault(bound[2], _SQLTiming())
        stats.count += 1
        if context is not None:
            self._open_sql[id(context)] = stats, time.monotonic_ns()

    def _after_sql(
        self, _conn: object, _cursor: object, _statement: object, _params: object,
        context: ExecutionContext | None, _many: bool,
    ) -> None:
        self._finish_sql(context, failed=False)

    def _failed_sql(self, error_context: ExceptionContext) -> None:
        self._finish_sql(error_context.execution_context, failed=True)

    def _finish_sql(self, context: object, *, failed: bool) -> None:
        if active_diagnostics() is not self:
            return
        started = self._open_sql.pop(id(context), None)
        if started is not None:
            timing, before = started
            timing.ns += time.monotonic_ns() - before
            timing.failed += int(failed)
            timing.done += int(not failed)
