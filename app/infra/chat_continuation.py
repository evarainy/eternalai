"""Encrypted, owner-scoped references for continuing a single source read."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from time import time
from typing import Any, cast

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.chat_sources import (
    LOCAL_READS,
    SourceContinuation,
    SourceContinuationUnavailable,
    continuation_source,
    mcp_paging_service,
)
from app.ports.auth import AuthenticatedSessionContext, Principal

_LOG = logging.getLogger("uvicorn.error.chat_sources")
_TTL_SECONDS = 300
_PEEK = """
if not redis.call('ZSCORE', KEYS[1], ARGV[1]) then return false end
return redis.call('GET', KEYS[2])
"""
_CLAIM = """
if not redis.call('ZSCORE', KEYS[1], ARGV[1]) then return false end
local value = redis.call('GET', KEYS[2])
if not value or value ~= ARGV[2] then return false end
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('DEL', KEYS[2])
return true
"""


class ChatContinuationStore:
    def __init__(
        self,
        redis: Redis,
        encryption_key: bytes,
        version_for: Callable[[Principal, str], Awaitable[str | None]],
    ) -> None:
        self._redis = redis
        self._claim_active = redis.register_script(_CLAIM)
        key = hmac.digest(encryption_key, b"eternalai-chat-read-continuation-v1", "sha256")
        self._cipher = AESGCM(key)
        self._version_for = version_for

    @staticmethod
    def _key(login: AuthenticatedSessionContext, session_id: str, reference: str) -> str:
        principal = login.principal
        scope = json.dumps(
            [
                principal.org_ctx.tenant_id,
                principal.ai_user_id,
                login.fingerprint.hex(),
                session_id,
                reference,
            ]
        )
        return "chat-read-continuation:" + hashlib.sha256(scope.encode()).hexdigest()

    @classmethod
    def _index(cls, login: AuthenticatedSessionContext, session_id: str) -> str:
        return cls._key(login, session_id, "index")

    @classmethod
    def _latest(cls, login: AuthenticatedSessionContext, session_id: str) -> str:
        return cls._key(login, session_id, "latest-by-source")

    async def binding_version(
        self,
        login: AuthenticatedSessionContext,
        capability_id: str,
    ) -> str | None:
        definition = LOCAL_READS.get(capability_id)
        try:
            if definition is not None:
                return await self._version_for(login.principal, definition.source)
            if service := mcp_paging_service(capability_id):
                return await self._version_for(login.principal, f"business_platform:{service}")
        except (RedisError, SQLAlchemyError, OSError, TimeoutError):
            _LOG.warning("chat_read_reference stage=binding status=unavailable")
            raise SourceContinuationUnavailable from None
        return None

    async def issue(
        self,
        login: AuthenticatedSessionContext,
        session_id: str,
        continuation: SourceContinuation,
        binding_version: str,
    ) -> str | None:
        try:
            if await self.binding_version(login, continuation.capability_id) != binding_version:
                return None
        except SourceContinuationUnavailable:
            return None
        ref = secrets.token_urlsafe(24)
        key = self._key(login, session_id, ref)
        payload = json.dumps([binding_version, continuation.model_dump()])
        nonce = secrets.token_bytes(12)
        encrypted = nonce + self._cipher.encrypt(nonce, payload.encode(), key.encode())
        try:
            if await self._redis.set(key, encrypted, nx=True, ex=_TTL_SECONDS):
                if continuation.request_id is not None or await self.publish(
                    login, session_id, (ref,),
                ):
                    return ref
        except RedisError:
            _LOG.warning("chat_read_reference stage=issue status=unavailable")
        return None

    async def publish(
        self, login: AuthenticatedSessionContext, session_id: str, references: tuple[str, ...],
        *, settled_sources: tuple[str, ...] = (), started_at: float | None = None,
    ) -> bool:
        if not references and not settled_sources:
            return True
        index, now = self._index(login, session_id), time()
        latest = self._latest(login, session_id)
        ordered_at = now if started_at is None else started_at
        try:
            next_pages: dict[str, list[str]] = {source: [] for source in settled_sources}
            for ref in references:
                key = self._key(login, session_id, ref)
                decoded = self._payload(key, await self._redis.get(key))
                if decoded is None:
                    continue
                continuation = decoded[1]
                source = continuation_source(continuation.capability_id)
                if source and continuation.action_kind == "next_page":
                    next_pages.setdefault(source, []).append(ref)
            async with self._redis.pipeline() as pipe:
                if references:
                    pipe.zremrangebyscore(index, "-inf", now)
                    pipe.zadd(index, {ref: now + _TTL_SECONDS for ref in references})
                    pipe.expire(index, _TTL_SECONDS)
                if next_pages:
                    # Keep the latest marker after its ref is consumed. Text must never
                    # roll back to an earlier read, while the earlier button still works.
                    pipe.zremrangebyscore(latest, "-inf", now - _TTL_SECONDS)
                    pipe.zadd(latest, {
                        json.dumps([source, refs, ordered_at]): ordered_at
                        for source, refs in next_pages.items()
                    })
                    pipe.expire(latest, _TTL_SECONDS)
                await pipe.execute()
        except RedisError:
            _LOG.warning("chat_read_reference stage=publish status=unavailable")
            return False
        return True

    async def available_pages(
        self, login: AuthenticatedSessionContext, session_id: str,
    ) -> tuple[str, ...]:
        found: list[str] = []
        try:
            queries = await cast(Awaitable[list[bytes]], self._redis.zrangebyscore(
                self._latest(login, session_id), time() - _TTL_SECONDS, "+inf",
            ))
            sources: set[str] = set()
            for query in reversed(queries):
                source, references, _ = json.loads(query)
                if source in sources:
                    continue
                sources.add(source)
                for ref in references:
                    continuation = await self.peek(login, session_id, ref)
                    if continuation is not None and continuation.action_kind == "next_page":
                        found.append(ref)
                        if len(found) == 2:
                            return tuple(found)
        except (RedisError, UnicodeError, ValueError):
            _LOG.warning("chat_read_reference stage=available status=unavailable")
            raise SourceContinuationUnavailable from None
        return tuple(found)

    async def resolve(
        self,
        login: AuthenticatedSessionContext,
        session_id: str,
        reference: str,
    ) -> SourceContinuation | None:
        key = self._key(login, session_id, reference)
        encrypted = await self._read_active(login, session_id, reference, key)
        if encrypted is None:
            return None
        continuation = await self._decode(login, key, encrypted)
        if continuation is None:
            return None
        try:
            claimed = await self._claim_active(
                keys=(self._index(login, session_id), key), args=(reference, encrypted),
            )
        except RedisError:
            _LOG.warning("chat_read_reference stage=claim status=unavailable")
            raise SourceContinuationUnavailable from None
        return continuation if claimed else None

    async def peek(
        self, login: AuthenticatedSessionContext, session_id: str, reference: str,
    ) -> SourceContinuation | None:
        key = self._key(login, session_id, reference)
        return await self._decode(
            login, key, await self._read_active(login, session_id, reference, key),
        )

    async def _read_active(
        self, login: AuthenticatedSessionContext, session_id: str, reference: str, key: str,
    ) -> bytes | None:
        try:
            encrypted = await cast(Awaitable[Any], self._redis.eval(
                _PEEK, 2, self._index(login, session_id), key, reference,
            ))
        except RedisError:
            _LOG.warning("chat_read_reference stage=read status=unavailable")
            raise SourceContinuationUnavailable from None
        return encrypted if isinstance(encrypted, bytes) else None

    async def _decode(
        self, login: AuthenticatedSessionContext, key: str, encrypted: object,
    ) -> SourceContinuation | None:
        decoded = self._payload(key, encrypted)
        if decoded is None:
            return None
        saved_version, continuation = decoded
        return (
            continuation.model_copy(update={"binding_version": saved_version})
            if await self.binding_version(login, continuation.capability_id) == saved_version
            else None
        )

    def _payload(self, key: str, encrypted: object) -> tuple[str, SourceContinuation] | None:
        try:
            if not isinstance(encrypted, bytes):
                return None
            saved_version, payload = json.loads(
                self._cipher.decrypt(encrypted[:12], encrypted[12:], key.encode()),
            )
            continuation = SourceContinuation.model_validate(payload)
        except (InvalidTag, RedisError, TypeError, ValueError, ValidationError):
            _LOG.warning("chat_read_reference stage=resolve status=unavailable")
            return None
        definition = LOCAL_READS.get(continuation.capability_id)
        if definition is not None:
            if definition.spec.version != continuation.version:
                return None
        elif not (mcp_paging_service(continuation.capability_id) and continuation.fingerprint):
            return None
        return (saved_version, continuation) if isinstance(saved_version, str) else None
