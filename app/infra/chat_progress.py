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
_TRANSITION = """
local state = redis.call('GET', KEYS[1])
if state ~= ARGV[1] then return state or 'missing' end
redis.call('SET', KEYS[1], ARGV[2], 'KEEPTTL')
return ARGV[2]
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
            self._redis, "chat-progress:" + hashlib.sha256(scope).hexdigest()
        )


class ChatProgressSession:
    def __init__(self, redis: Redis, key: str) -> None:
        self._redis = redis
        self._events_key = key + ":events"
        self._state_key = key + ":state"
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
        await self.emit("accepted", status="running")

    async def emit(
        self,
        stage: ProgressStage,
        *,
        branch_id: str | None = None,
        source: str | None = None,
        status: str | None = None,
        text: str | None = None,
        reset: bool = False,
    ) -> None:
        if not self.started:
            return
        event: dict[str, Any] = {"version": 1, "stage": stage, "at": datetime.now(UTC).isoformat()}
        event.update(
            {
                key: value
                for key, value in {
                    "branch_id": branch_id,
                    "source": source,
                    "status": status,
                }.items()
                if value is not None
            }
        )
        if text:
            event["text"] = text
        if reset:
            event["reset"] = True
        try:
            async with self._redis.pipeline() as pipe:
                pipe.rpush(self._events_key, json.dumps(event, ensure_ascii=False))
                pipe.expire(self._events_key, _TTL)
                await pipe.execute()
        except RedisError:
            _LOG.warning("chat_progress stage=emit status=unavailable")

    async def cancel(self) -> ProgressControlState:
        return await self._transition("cancelled")

    async def finish(self) -> ProgressControlState:
        if not self.started:
            return "missing"
        return await self._transition("finished")

    async def seal(self) -> bool:
        return await self.finish() != "cancelled"

    async def _transition(self, state: Literal["finished", "cancelled"]) -> ProgressControlState:
        try:
            value = await cast(
                Awaitable[Any],
                self._redis.eval(_TRANSITION, 1, self._state_key, "running", state),
            )
        except RedisError:
            _LOG.warning("chat_progress stage=transition status=unavailable")
            return "unavailable"
        if value in (b"cancelled", "cancelled"):
            return "cancelled"
        if value in (b"finished", "finished"):
            return "finished"
        return "missing"

    async def wait_cancelled(self) -> None:
        while True:
            try:
                value = await self._redis.get(self._state_key) if self.started else None
            except RedisError:
                _LOG.warning("chat_progress stage=watch status=unavailable")
                value = None
            if value in (b"cancelled", "cancelled"):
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
