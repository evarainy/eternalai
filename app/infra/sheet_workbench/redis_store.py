"""Expiring conversation state and independently expiring encrypted job results."""

import hmac
import json
import os
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.ports.file_artifacts import FileArtifactOwner
from app.ports.sheet_workbench import (
    SheetFillResultPayload,
    Snapshot,
    WorkbenchUnavailable,
    WorkbookPointer,
)

_TTL = 24 * 3600

# A concurrent upload, clear or faster worker invalidates an outstanding publication.
_CHANGE = """
if ARGV[1] ~= '' and redis.call('HGET', KEYS[1], 'latest') ~= ARGV[1] then return 0 end
if ARGV[2] == '' then return redis.call('DEL', KEYS[1]) end
redis.call('HSET', KEYS[1], 'book', ARGV[2], 'latest', ARGV[3])
redis.call('EXPIRE', KEYS[1], ARGV[4])
return 1
"""
_SAVE = """
local n = tonumber(redis.call('HGET', KEYS[1], 'count') or 0) + 1
if n ~= tonumber(ARGV[1]) then return n end
redis.call('HSET', KEYS[1], 'count', n, 'd'..n, ARGV[2], 'meta'..n, ARGV[3])
redis.call('EXPIRE', KEYS[1], ARGV[4])
return 0
"""
_READ = """
redis.call('EXPIRE', KEYS[1], ARGV[2])
if ARGV[1] ~= '' then return redis.call('HGET', KEYS[1], ARGV[1]) end
local n = tonumber(redis.call('HGET', KEYS[1], 'count') or 0)
local result = {}
for i = math.max(1,n-19),n do
    table.insert(result,i)
    table.insert(result,redis.call('HGET', KEYS[1], 'meta'..i))
end
return result
"""


class RedisSheetWorkbenchStore:
    def __init__(self, redis: Redis, mac_key: bytes):
        self._redis = redis
        self._scope_key = hmac.digest(mac_key, b"sheet-workbench-v1:scope", "sha256")
        self._cipher = AESGCM(hmac.digest(mac_key, b"sheet-workbench-v1:aead", "sha256"))

    def _scope(self, owner: FileArtifactOwner, session: str) -> str:
        scope = json.dumps([owner.tenant_id, owner.ai_user_id, session]).encode()
        return "sheet:workbench:" + hmac.digest(self._scope_key, scope, "sha256").hex()

    def _latest(self, key: str, artifact: UUID | None) -> bytes:
        if artifact is None:
            return b""
        return hmac.digest(self._scope_key, key.encode() + artifact.bytes, "sha256")

    def _seal(self, key: str, data: str) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._cipher.encrypt(nonce, data.encode(), key.encode())

    def _open[T: (Snapshot, WorkbookPointer, SheetFillResultPayload)](
        self, model: type[T], key: str, data: bytes | None
    ) -> T:
        if data is None:
            raise WorkbenchUnavailable
        try:
            return model.model_validate_json(
                self._cipher.decrypt(data[:12], data[12:], key.encode())
            )
        except (ValueError, InvalidTag) as exc:
            raise WorkbenchUnavailable from exc

    async def _eval(self, script: str, key: str, *args: str | bytes) -> Any:
        try:
            execute: Callable[..., Awaitable[Any]] = self._redis.execute_command
            return await execute("EVAL", script, 1, key, *args, _TTL)
        except RedisError as exc:
            raise WorkbenchUnavailable from exc

    async def current(self, owner: FileArtifactOwner, session: str) -> WorkbookPointer | None:
        key = self._scope(owner, session)
        value = await self._eval(_READ, key, "book")
        return self._open(WorkbookPointer, key, value) if value else None

    async def replace(
        self,
        owner: FileArtifactOwner,
        session: str,
        pointer: WorkbookPointer,
        *,
        expected_latest: UUID | None = None,
    ) -> bool:
        key = self._scope(owner, session)
        return bool(await self._eval(
            _CHANGE, key, self._latest(key, expected_latest),
            self._seal(key, pointer.model_dump_json()), self._latest(key, pointer.latest),
        ))

    async def clear(
        self, owner: FileArtifactOwner, session: str, *, expected_latest: UUID | None = None
    ) -> None:
        key = self._scope(owner, session)
        await self._eval(_CHANGE, key, self._latest(key, expected_latest), b"", b"")

    async def save_result(
        self, owner: FileArtifactOwner, session: str, result: SheetFillResultPayload
    ) -> None:
        assert result.job_id is not None
        key = f"{self._scope(owner, session)}:result:{result.job_id}"
        try:
            if not await self._redis.set(key, self._seal(key, result.model_dump_json()), ex=_TTL):
                raise WorkbenchUnavailable
        except RedisError as exc:
            raise WorkbenchUnavailable from exc

    async def load_result(
        self, owner: FileArtifactOwner, session: str, job_id: UUID
    ) -> SheetFillResultPayload:
        key = f"{self._scope(owner, session)}:result:{job_id}"
        try:
            raw = await self._redis.get(key)
        except RedisError as exc:
            raise WorkbenchUnavailable from exc
        return self._open(SheetFillResultPayload, key, raw)

    async def save(self, owner: FileArtifactOwner, session: str, snapshot: Snapshot) -> Snapshot:
        key = self._scope(owner, session)
        index = int(await self._eval(_READ, key, "count") or 0) + 1
        # Parallel reads can claim the same index. Seal for the actual dN before publishing.
        while True:
            dataset = f"d{index}"
            item = snapshot.model_copy(update={"dataset_id": dataset})
            meta = item.model_copy(update={"rows": []})
            conflict = await self._eval(
                _SAVE, key, str(index),
                self._seal(f"{key}:{dataset}:rows", item.model_dump_json()),
                self._seal(f"{key}:{dataset}:meta", meta.model_dump_json()),
            )
            if not conflict:
                return item
            index = conflict

    async def snapshots(
        self, owner: FileArtifactOwner, session: str, dataset: str | None = None
    ) -> list[Snapshot]:
        key = self._scope(owner, session)
        if dataset is not None:
            raw = await self._eval(_READ, key, dataset)
            if not raw:
                return []
            return [self._open(Snapshot, f"{key}:{dataset}:rows", raw)]
        pairs = iter(await self._eval(_READ, key, ""))
        return [
            self._open(Snapshot, f"{key}:d{index}:meta", raw)
            for index, raw in zip(pairs, pairs, strict=True)
        ]
