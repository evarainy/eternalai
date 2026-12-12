"""Encrypted Redis state for U8 cards, scoped to the current password binding."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import random
import secrets
import time
from collections.abc import AsyncIterator
from typing import AsyncContextManager, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.infra.auth.u8 import U8CardApiError, U8Login
from app.ports.auth import CredentialStoreError, Principal
from app.ports.credential_binding import CredentialBindingStorePort, PasswordBindingCredential
from app.ports.desk import U8BudgetSnapshot
from app.ports.system_entry import SystemEntryError, U8CaptchaAnswer

_LOG = logging.getLogger("uvicorn.error.desk_u8")
_SESSION_PREFIX = "eternalai:system-entry:u8:session:v1:"
_SNAPSHOT_PREFIX = "eternalai:desk:u8:budget-snapshot:v1:"
_SNAPSHOT_TTL = 7 * 86400
_SCAN_LIMIT = 50


class U8BindingScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    tenant_id: str
    ai_user_id: str
    binding_id: str
    binding_revision: int

    @property
    def binding_version(self) -> str:
        return f"{self.binding_id}:{self.binding_revision}"

    def redis_key(self, prefix: str) -> str:
        identity = [self.tenant_id, self.ai_user_id, self.binding_id, self.binding_revision]
        return prefix + hashlib.sha256(json.dumps(identity).encode()).hexdigest()


class _SessionPayload(U8BindingScope):
    # Older encrypted sessions still include updated_at.
    model_config = ConfigDict(extra="ignore")

    token: SecretStr = Field(min_length=1)
    pending_token: SecretStr | None = Field(default=None, min_length=1)
    token_generation: str = Field(min_length=1)
    next_refresh_at: float = Field(allow_inf_nan=False)
    expire_seconds: int = Field(ge=300, le=86400)

    def scope(self) -> U8BindingScope:
        return U8BindingScope(
            tenant_id=self.tenant_id, ai_user_id=self.ai_user_id,
            binding_id=self.binding_id, binding_revision=self.binding_revision,
        )


class _SnapshotPayload(U8BindingScope):
    snapshot: U8BudgetSnapshot


def _encrypt(cipher: AESGCM, key: str, payload: dict[str, object]) -> bytes:
    nonce = secrets.token_bytes(12)
    return nonce + cipher.encrypt(nonce, json.dumps(payload).encode(), key.encode())


class U8CardSessionStore:
    def __init__(
        self, *, redis: Redis, encryption_key: bytes,
        binding_store: CredentialBindingStorePort, u8_login: U8Login,
    ) -> None:
        self._redis = redis
        self._binding_store = binding_store
        self._u8_login = u8_login
        self._session_cipher = AESGCM(
            hmac.digest(encryption_key, b"eternalai-u8-desk-session-v1", "sha256"),
        )
        self._snapshot_cipher = AESGCM(
            hmac.digest(encryption_key, b"eternalai-u8-desk-snapshot-v1", "sha256"),
        )
        self._scan: AsyncIterator[bytes] | None = None

    def poll_lock(self, tenant_id: str, ai_user_id: str) -> AsyncContextManager[bool]:
        return self._binding_store.poll_lock(ai_user_id, "u8", tenant_id=tenant_id)

    async def current_scope(self, tenant_id: str, ai_user_id: str) -> U8BindingScope | None:
        binding = await self._binding_store.get_password_binding(
            ai_user_id, "u8", tenant_id=tenant_id,
        )
        snapshot = await self._binding_store.snapshot(ai_user_id, "u8", tenant_id=tenant_id)
        if snapshot.absent or not binding.bound:
            return None
        return U8BindingScope(
            tenant_id=tenant_id, ai_user_id=ai_user_id, binding_id=snapshot.binding_id,
            binding_revision=snapshot.binding_revision,
        )

    async def get_session(self, scope: U8BindingScope) -> _SessionPayload | None:
        return await self._read_session(scope.redis_key(_SESSION_PREFIX))

    async def has_session(self, scope: U8BindingScope) -> bool:
        return bool(await self._redis.exists(scope.redis_key(_SESSION_PREFIX)))

    async def _read_session(self, key: str) -> _SessionPayload | None:
        encrypted = await self._redis.get(key)
        if encrypted is None:
            return None
        try:
            return _SessionPayload.model_validate_json(self._session_cipher.decrypt(
                encrypted[:12], encrypted[12:], key.encode(),
            ))
        except (InvalidTag, ValueError):
            _LOG.warning("op=session status=invalid stage=cache_read")
            return None

    async def get_snapshot(self, scope: U8BindingScope) -> U8BudgetSnapshot | None:
        key = scope.redis_key(_SNAPSHOT_PREFIX)
        encrypted = await self._redis.get(key)
        if encrypted is None:
            return None
        try:
            payload = _SnapshotPayload.model_validate_json(self._snapshot_cipher.decrypt(
                encrypted[:12], encrypted[12:], key.encode(),
            ))
            return payload.snapshot
        except (InvalidTag, ValueError):
            _LOG.warning("op=budget status=invalid stage=cache_read")
            return None

    async def _write_session_locked(
        self, scope: U8BindingScope, token: SecretStr, expire_seconds: int, *,
        new_scope: bool = False,
    ) -> None:
        now = time.time()
        delay = (
            max(60.0, expire_seconds * 0.45) if expire_seconds < 2400 else random.uniform(960, 1200)
        )
        session = _SessionPayload(
            tenant_id=scope.tenant_id, ai_user_id=scope.ai_user_id, binding_id=scope.binding_id,
            binding_revision=scope.binding_revision, token=token,
            token_generation=secrets.token_hex(16),
            next_refresh_at=now + delay, expire_seconds=expire_seconds,
        )
        await self._set_session_locked(session, new_scope=new_scope)

    async def _set_session_locked(
        self, session: _SessionPayload, *, new_scope: bool = False,
    ) -> None:
        key = session.redis_key(_SESSION_PREFIX)
        payload = session.model_dump(mode="json", exclude={"token", "pending_token"})
        payload["token"] = session.token.get_secret_value()
        if session.pending_token is not None:
            payload["pending_token"] = session.pending_token.get_secret_value()
        if not await self._redis.set(
            key, _encrypt(self._session_cipher, key, payload),
            ex=min(max(session.expire_seconds, 1800), 86400), nx=new_scope,
        ):
            raise SystemEntryError("entry_unavailable")

    async def save_session_locked(
        self, scope: U8BindingScope, token: SecretStr, expire_seconds: int,
    ) -> None:
        if await self.current_scope(scope.tenant_id, scope.ai_user_id) != scope:
            raise SystemEntryError("entry_not_bound")
        await self._write_session_locked(scope, token, expire_seconds)

    async def publish_snapshot(
        self, scope: U8BindingScope, generation: str, snapshot: U8BudgetSnapshot,
    ) -> None:
        async with self.poll_lock(scope.tenant_id, scope.ai_user_id) as acquired:
            if not acquired:
                _LOG.warning("op=budget status=busy stage=cache_publish")
                return
            if await self.current_scope(scope.tenant_id, scope.ai_user_id) != scope:
                return
            current = await self.get_session(scope)
            if current is None or current.token_generation != generation:
                return
            key = scope.redis_key(_SNAPSHOT_PREFIX)
            payload = {
                **scope.model_dump(mode="json"), "snapshot": snapshot.model_dump(mode="json"),
            }
            if not await self._redis.set(
                key, _encrypt(self._snapshot_cipher, key, payload), ex=_SNAPSHOT_TTL,
            ):
                _LOG.warning("op=budget status=unavailable stage=cache_publish")

    async def delete_session_if_matching(
        self, scope: U8BindingScope, generation: str,
    ) -> tuple[Literal["deleted", "busy"], None] | tuple[Literal["rotated"], _SessionPayload]:
        async with self.poll_lock(scope.tenant_id, scope.ai_user_id) as acquired:
            if not acquired:
                _LOG.warning("op=budget status=busy stage=session_expiry")
                return "busy", None
            if await self.current_scope(scope.tenant_id, scope.ai_user_id) != scope:
                return "deleted", None
            current = await self.get_session(scope)
            if current is None:
                return "deleted", None
            if current.pending_token is not None:
                # The old token can be rejected while the new token awaits verification.
                return "busy", None
            if current.token_generation != generation:
                return "rotated", current
            await self._redis.delete(scope.redis_key(_SESSION_PREFIX))
            return "deleted", None

    async def _delete_generation_locked(self, scope: U8BindingScope, generation: str) -> None:
        current = await self.get_session(scope)
        if current is not None and current.token_generation == generation:
            await self._redis.delete(scope.redis_key(_SESSION_PREFIX))

    async def login_for_binding(
        self, credential: PasswordBindingCredential, *, captcha: U8CaptchaAnswer | None,
    ) -> tuple[SecretStr, int]:
        return await self._u8_login.login_with_session(credential, captcha=captcha)

    async def save_bound_session_locked(
        self, principal: Principal, *, binding_id: str, binding_revision: int,
        token: SecretStr, expire_seconds: int, previous_binding_id: str | None,
        previous_binding_revision: int | None,
    ) -> None:
        scope = U8BindingScope(
            tenant_id=principal.org_ctx.tenant_id, ai_user_id=principal.ai_user_id,
            binding_id=binding_id, binding_revision=binding_revision,
        )
        if await self.current_scope(scope.tenant_id, scope.ai_user_id) != scope:
            raise SystemEntryError("entry_not_bound")
        # A committed binding revision starts a new scope.
        try:
            await self._write_session_locked(scope, token, expire_seconds, new_scope=True)
        finally:
            if previous_binding_id is not None and previous_binding_revision is not None:
                try:
                    await self.clear_binding_artifacts_locked(
                        principal, binding_id=previous_binding_id,
                        binding_revision=previous_binding_revision,
                    )
                except (RedisError, SQLAlchemyError, CredentialStoreError):
                    _LOG.warning("op=bind status=unavailable stage=old_session_cleanup")

    async def clear_binding_artifacts_locked(
        self, principal: Principal, *, binding_id: str, binding_revision: int,
    ) -> None:
        scope = U8BindingScope(
            tenant_id=principal.org_ctx.tenant_id, ai_user_id=principal.ai_user_id,
            binding_id=binding_id, binding_revision=binding_revision,
        )
        if await self.current_scope(scope.tenant_id, scope.ai_user_id) != scope:
            await self._delete_artifacts_locked(scope)

    async def _delete_artifacts_locked(self, scope: U8BindingScope) -> None:
        await self._redis.delete(
            scope.redis_key(_SESSION_PREFIX), scope.redis_key(_SNAPSHOT_PREFIX),
        )

    async def keepalive_due_sessions(self) -> int:
        # Continue the scan on the next tick so a large keyspace cannot starve later keys.
        if self._scan is None:
            self._scan = self._redis.scan_iter(match=_SESSION_PREFIX + "*", count=100)
        refreshed = 0
        for _ in range(_SCAN_LIMIT):
            try:
                key = await anext(self._scan)
            except StopAsyncIteration:
                self._scan = None
                break
            except RedisError:
                self._scan = None
                raise
            try:
                session = await self._read_session(key.decode("ascii"))
                if session is not None and time.time() >= session.next_refresh_at:
                    refreshed += await self._keepalive_one(session)
            except (
                UnicodeError, RedisError, SQLAlchemyError, CredentialStoreError, SystemEntryError,
            ):
                _LOG.warning("op=keepalive status=unavailable stage=cache_or_binding")
        return refreshed

    async def _keepalive_one(self, session: _SessionPayload) -> bool:
        scope = session.scope()
        async with self.poll_lock(scope.tenant_id, scope.ai_user_id) as acquired:
            if not acquired:
                return False
            active_scope = await self.current_scope(scope.tenant_id, scope.ai_user_id)
            current = await self.get_session(scope)
            if current is None or current.token_generation != session.token_generation:
                return False
            if active_scope != scope:
                await self._delete_artifacts_locked(scope)
                return False
            if time.time() < current.next_refresh_at:
                return False

            started = time.monotonic()
            try:
                candidate = current.pending_token
                if candidate is None:
                    candidate = await self._u8_login.request_refresh_token(current.token)
                    await self._set_session_locked(
                        current.model_copy(update={"pending_token": candidate}),
                    )
                await self._u8_login.get_context(candidate)
            except U8CardApiError as exc:
                _LOG.info("op=keepalive status=%s stage=refresh elapsed_ms=%d",
                          exc.kind, (time.monotonic() - started) * 1000)
                if (exc.kind == "captcha_required"
                        and await self.current_scope(scope.tenant_id, scope.ai_user_id) == scope):
                    await self._delete_generation_locked(scope, current.token_generation)
                return False

            if await self.current_scope(scope.tenant_id, scope.ai_user_id) != scope:
                return False
            latest = await self.get_session(scope)
            if latest is None or latest.token_generation != current.token_generation:
                return False
            await self._write_session_locked(scope, candidate, current.expire_seconds)
            _LOG.info("op=keepalive status=ready stage=refresh elapsed_ms=%d",
                      (time.monotonic() - started) * 1000)
            return True
