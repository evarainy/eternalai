"""Short-lived ordinary Chat progress shared across API processes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable
from datetime import UTC, datetime
from typing import Any, Literal, cast

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.chat_sources import (
    ChatReadRequest,
    ChatReadRequestConflict,
    ProgressControlState,
    ProgressStage,
)
from app.ports.auth import AuthenticatedSessionContext

_LOG = logging.getLogger("uvicorn.error.chat_sources")
_TTL = 360
_POLL = 0.25
_STREAM_POLL = 0.05
_EMIT_IF_ACTIVE = """
local state = redis.call('GET', KEYS[1])
if state ~= 'running' or redis.call('EXISTS', KEYS[2]) == 1 then return 0 end
redis.call('RPUSH', KEYS[3], ARGV[1])
redis.call('PEXPIRE', KEYS[3], redis.call('PTTL', KEYS[1]))
return 1
"""
# A cancel request vetoes seal and further releases. Only the request owner
# publishes its terminal event, after the runtime task has stopped.
_CONTROL = """
local state = redis.call('GET', KEYS[1])
if state ~= 'running' then return state or 'missing' end
if redis.call('EXISTS', KEYS[2]) == 1 then return 'cancelled' end
if ARGV[1] == 'cancelled' then
    redis.call('SET', KEYS[2], '1', 'PX', math.max(1, redis.call('PTTL', KEYS[1])))
else
    redis.call('SET', KEYS[1], 'sealed', 'KEEPTTL')
end
return ARGV[1]
"""
_TERMINAL = """
local state = redis.call('GET', KEYS[1])
if state ~= 'running' and state ~= 'sealed' then return state or 'missing' end
local terminal, event = 'finished', ARGV[2]
if ARGV[1] == 'cancelled' or redis.call('EXISTS', KEYS[2]) == 1 then
    terminal, event = 'cancelled', ARGV[3]
end
redis.call('RPUSH', KEYS[3], event)
redis.call('PEXPIRE', KEYS[3], redis.call('PTTL', KEYS[1]))
redis.call('SET', KEYS[1], terminal, 'KEEPTTL')
return terminal
"""


class ChatProgressStore:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def aclose(self) -> None:
        await self._redis.aclose()

    def session(
        self,
        login: AuthenticatedSessionContext,
        bound_session: str,
        client_request_id: str,
        *,
        version: Literal[1, 2] = 1,
    ) -> ChatProgressSession:
        principal = login.principal
        scope = json.dumps(
            [
                principal.org_ctx.tenant_id,
                principal.ai_user_id,
                bound_session,
                login.fingerprint.hex(),
                client_request_id,
            ]
        ).encode()
        return ChatProgressSession(
            self._redis, "chat-progress:" + hashlib.sha256(scope).hexdigest(), version
        )


class ChatProgressSession:
    def __init__(self, redis: Redis, key: str, version: Literal[1, 2] = 1) -> None:
        self._redis = redis
        self._version = version
        self._events_key = key + ":events"
        self._state_key = key + ":state"
        self._cancel_key = key + ":cancel"
        self.started = False

    async def start(self) -> None:
        if self.started:
            return
        try:
            # A duplicate POST never appends to an older request's progress.
            self.started = bool(await self._redis.set(self._state_key, "running", nx=True, ex=_TTL))
        except RedisError:
            _LOG.warning("chat_progress stage=start status=unavailable")
            return
        if not self.started:
            raise ChatReadRequestConflict("chat_progress_id_already_used")
        await self.emit_if_active("accepted", status="running")

    def _event(self, stage: ProgressStage, **fields: Any) -> str:
        event = {"version": self._version, "stage": stage, "at": datetime.now(UTC).isoformat()}
        event.update({key: value for key, value in fields.items() if value is not None})
        return json.dumps(event, ensure_ascii=False)

    async def emit_if_active(
        self,
        stage: ProgressStage,
        *,
        segment_id: str | None = None,
        branch_id: str | None = None,
        label: str | None = None,
        source: str | None = None,
        status: str | None = None,
        text: str | None = None,
        reset: bool = False,
    ) -> None:
        if not self.started or stage in {"finished", "cancelled"}:
            return
        if stage == "segment_released" and (self._version != 2 or not segment_id or not text):
            return
        if stage == "streaming" and self._version != 1:
            return
        if stage not in {"streaming", "segment_released"} and text:
            return
        event = self._event(
            stage, branch_id=branch_id, source=source, status=status, text=text or None,
            reset=reset or None, segment_id=segment_id, label=label,
        )
        try:
            await cast(Awaitable[Any], self._redis.eval(
                _EMIT_IF_ACTIVE, 3, self._state_key, self._cancel_key, self._events_key, event,
            ))
        except RedisError:
            _LOG.warning("chat_progress stage=emit status=unavailable")

    async def cancel(self) -> ProgressControlState:
        return await self._transition(_CONTROL, "cancelled")

    async def transition_and_emit_terminal(self, *, status: str) -> ProgressControlState:
        if not self.started:
            return "missing"
        return await self._transition(
            _TERMINAL, status, self._event("finished", status=status),
            self._event("cancelled", status="cancelled"),
        )

    async def seal(self) -> bool:
        return not self.started or await self._transition(_CONTROL, "sealed") == "sealed"

    async def _transition(self, script: str, *args: str) -> ProgressControlState:
        try:
            value = await cast(
                Awaitable[Any],
                self._redis.eval(
                    script, 3, self._state_key, self._cancel_key, self._events_key, *args,
                ),
            )
        except RedisError:
            _LOG.warning("chat_progress stage=transition status=unavailable")
            return "unavailable"
        if value in (b"cancelled", "cancelled"):
            return "cancelled"
        if value in (b"finished", "finished"):
            return "finished"
        if value in (b"sealed", "sealed"):
            return "sealed"
        return "missing"

    async def wait_cancelled(self) -> None:
        while True:
            try:
                value = await self._redis.get(self._cancel_key) if self.started else None
            except RedisError:
                _LOG.warning("chat_progress stage=watch status=unavailable")
                value = None
            if value is not None:
                return
            await asyncio.sleep(_POLL)

    async def events(self, request: ChatReadRequest, cursor: int) -> AsyncIterator[str]:
        now = asyncio.get_running_loop().time
        deadline, heartbeat, next_check = now() + _TTL, now(), now()
        streaming = False
        while now() < deadline:
            if now() >= next_check:
                if not await request.active():
                    return
                next_check = now() + 1
            try:
                rows = await cast(
                    Awaitable[list[bytes]], self._redis.lrange(self._events_key, cursor, -1)
                )
            except RedisError:
                _LOG.warning("chat_progress stage=subscribe status=unavailable")
                return
            for raw in rows:
                cursor += 1
                event = json.loads(raw)
                event["seq"] = cursor
                streaming = event["stage"] == "streaming"
                payload = json.dumps(event, ensure_ascii=False)
                yield f"id: {cursor}\nevent: chat_progress\ndata: {payload}\n\n"
                if event["stage"] in {"finished", "cancelled"}:
                    return
            if not rows and cursor > 0:
                try:
                    tail = await cast(
                        Awaitable[list[bytes]],
                        self._redis.lrange(self._events_key, cursor - 1, -1),
                    )
                except RedisError:
                    return
                if len(tail) > 1:
                    continue
                if tail and json.loads(tail[0])["stage"] in {"finished", "cancelled"}:
                    return
            if now() >= heartbeat:
                yield ": keep-alive\n\n"
                heartbeat = now() + 10
            await asyncio.sleep(_STREAM_POLL if (rows or streaming) else _POLL)
