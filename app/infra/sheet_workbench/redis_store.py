"""One expiring Redis hash per owner and bound conversation."""

import hmac
import json
import os
from collections.abc import Awaitable, Callable
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.ports.file_artifacts import FileArtifactOwner
from app.ports.sheet_workbench import Snapshot, WorkbenchUnavailable, WorkbookPointer

_TTL = 24 * 3600

# A concurrent upload, clear or faster worker invalidates an outstanding publication.
_CHANGE = """
if ARGV[1] ~= '' and redis.call('HGET', KEYS[1], 'book') ~= ARGV[1] then return 0 end
if ARGV[2] == '' then return redis.call('DEL', KEYS[1]) end
redis.call('HSET', KEYS[1], 'book', ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""
_SAVE = """
local n = redis.call('HINCRBY', KEYS[1], 'count', 1)
redis.call('HSET', KEYS[1], 'd'..n, ARGV[1], 'meta'..n, ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return n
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
        self._key = hmac.digest(mac_key, b"sheet-workbench-v1", "sha256")
        self._cipher = AESGCM(self._key)

    def _scope(self, owner: FileArtifactOwner, session: str) -> str:
        scope = json.dumps([owner.tenant_id, owner.ai_user_id, session]).encode()
        return "sheet:workbench:" + hmac.digest(self._key, scope, "sha256").hex()

    def _seal(self, key: str, data: str) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._cipher.encrypt(nonce, data.encode(), key.encode())

    def _open[T: (Snapshot, WorkbookPointer)](self, model: type[T], key: str, data: bytes) -> T:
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

    async def _change(
        self, key: str, pointer: WorkbookPointer | None, expected: WorkbookPointer | None
    ) -> bool:
        old = b""
        if expected is not None:
            old = await self._eval(_READ, key, "book")
            if not old or self._open(WorkbookPointer, key, old) != expected:
                return False
        new = self._seal(key, pointer.model_dump_json()) if pointer else b""
        return bool(await self._eval(_CHANGE, key, old, new))

    async def replace(
        self,
        owner: FileArtifactOwner,
        session: str,
        pointer: WorkbookPointer,
        *,
        expected: WorkbookPointer | None = None,
    ) -> bool:
        return await self._change(self._scope(owner, session), pointer, expected)

    async def clear(
        self, owner: FileArtifactOwner, session: str, *, expected: WorkbookPointer | None = None
    ) -> None:
        await self._change(self._scope(owner, session), None, expected)

    async def save(self, owner: FileArtifactOwner, session: str, snapshot: Snapshot) -> Snapshot:
        key = self._scope(owner, session)
        data = self._seal(key + ":rows", snapshot.model_dump_json())
        meta = self._seal(key + ":meta", snapshot.model_copy(update={"rows": []}).model_dump_json())
        index = await self._eval(_SAVE, key, data, meta)
        return snapshot.model_copy(update={"dataset_id": f"d{index}"})

    async def snapshots(
        self, owner: FileArtifactOwner, session: str, dataset: str | None = None
    ) -> list[Snapshot]:
        key = self._scope(owner, session)
        if dataset is not None:
            raw = await self._eval(_READ, key, dataset)
            if not raw:
                return []
            item = self._open(Snapshot, key + ":rows", raw)
            return [item.model_copy(update={"dataset_id": dataset})]
        pairs = iter(await self._eval(_READ, key, ""))
        return [
            self._open(Snapshot, key + ":meta", raw).model_copy(update={"dataset_id": f"d{index}"})
            for index, raw in zip(pairs, pairs, strict=True)
        ]
