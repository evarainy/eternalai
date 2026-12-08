"""Encrypted, owner-scoped references for continuing a single source read."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
from collections.abc import Awaitable, Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.chat_sources import LOCAL_READS, SourceContinuation, mcp_paging_service
from app.ports.auth import AuthenticatedSessionContext, Principal

_LOG = logging.getLogger("uvicorn.error.chat_sources")
_TTL_SECONDS = 300


class ChatContinuationStore:
    def __init__(
        self,
        redis: Redis,
        encryption_key: bytes,
        version_for: Callable[[Principal, str], Awaitable[str | None]],
    ) -> None:
        self._redis = redis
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

    async def binding_version(
        self,
        login: AuthenticatedSessionContext,
        capability_id: str,
    ) -> str | None:
        definition = LOCAL_READS.get(capability_id)
        if definition is not None:
            return await self._version_for(login.principal, definition.source)
        if service := mcp_paging_service(capability_id):
            return await self._version_for(login.principal, f"business_platform:{service}")
        return None

    async def issue(
        self,
        login: AuthenticatedSessionContext,
        session_id: str,
        continuation: SourceContinuation,
        binding_version: str,
    ) -> str | None:
        if await self.binding_version(login, continuation.capability_id) != binding_version:
            return None
        ref = secrets.token_urlsafe(24)
        key = self._key(login, session_id, ref)
        payload = json.dumps([binding_version, continuation.model_dump()])
        nonce = secrets.token_bytes(12)
        encrypted = nonce + self._cipher.encrypt(nonce, payload.encode(), key.encode())
        try:
            if await self._redis.set(key, encrypted, nx=True, ex=_TTL_SECONDS):
                return ref
        except RedisError:
            _LOG.warning("chat_read_reference stage=issue status=unavailable")
        return None

    async def resolve(
        self,
        login: AuthenticatedSessionContext,
        session_id: str,
        reference: str,
    ) -> SourceContinuation | None:
        key = self._key(login, session_id, reference)
        try:
            encrypted = await self._redis.get(key)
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
        return (
            continuation.model_copy(update={"binding_version": saved_version})
            if await self.binding_version(login, continuation.capability_id) == saved_version
            else None
        )
