"""Only protected relation keys are shared. Model input does not mark delivery."""

import hashlib
import json
import logging
from dataclasses import replace
from time import monotonic

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.evidence.disclosure_gate import (
    DisclosureBatch,
    DisclosureDecision,
    DisclosureRuleRegistry,
    check_pre_disclosure,
    check_pre_model,
)


class InMemoryDisclosureState:
    def __init__(
        self,
        ttl_seconds: int = 3600,
        *,
        registry: DisclosureRuleRegistry = DisclosureRuleRegistry(),
    ) -> None:
        self.registry = registry
        self._ttl = ttl_seconds
        self._seen: dict[tuple[str, str, str], tuple[float, frozenset[str]]] = {}

    async def check_and_record(
        self, batch: DisclosureBatch, *, tenant_id: str, audience: str, pre_model: bool = False
    ) -> DisclosureDecision:
        key = (tenant_id, audience, batch.scope_key)
        now = monotonic()
        expiry, known = self._seen.get(key, (0, frozenset()))
        if expiry <= now:
            known = frozenset()
        merged = replace(batch, disclosed=batch.disclosed | known)
        if pre_model:
            return check_pre_model(merged)
        decision = check_pre_disclosure(merged)
        protected = decision.allowed & frozenset[str]().union(*batch.registry.forbidden_sets)
        if protected:
            self._seen[key] = (now + self._ttl, known | protected)
        return decision


_CHECK = """
local rules, candidates, known = cjson.decode(ARGV[1]), cjson.decode(ARGV[2]), {}
for _, k in ipairs(cjson.decode(ARGV[3])) do known[k] = true end
for _, k in ipairs(candidates) do known[k] = true end
local blocked = {}
for _, rule in ipairs(rules) do
    local conflict = true
    for _, k in ipairs(rule) do
        if not known[k] and redis.call('SISMEMBER', KEYS[1], k) == 0 then
            conflict = false
            break
        end
    end
    if conflict then
        for _, k in ipairs(rule) do blocked[k] = true end
    end
end
local denied, stored = {}, false
for _, k in ipairs(candidates) do
    if blocked[k] then
        table.insert(denied, k)
    elseif ARGV[4] == 'record' then
        redis.call('SADD', KEYS[1], k)
        stored = true
    end
end
if stored then redis.call('EXPIRE', KEYS[1], ARGV[5]) end
return denied
"""


class RedisDisclosureState:
    def __init__(
        self,
        redis: Redis,
        ttl_seconds: int = 3600,
        *,
        registry: DisclosureRuleRegistry = DisclosureRuleRegistry(),
    ) -> None:
        self.registry = registry
        self._script = redis.register_script(_CHECK)
        self._ttl = ttl_seconds

    async def check_and_record(
        self, batch: DisclosureBatch, *, tenant_id: str, audience: str, pre_model: bool = False
    ) -> DisclosureDecision:
        check = check_pre_model if pre_model else check_pre_disclosure
        # Evaluate permissions once. Lua must see the same eligible set as the
        # in-process gate, without counting denied inputs as past disclosures.
        local = check(replace(batch, registry=DisclosureRuleRegistry()))
        rules = batch.registry.forbidden_sets
        sensitive = frozenset[str]().union(*rules)
        unknown = {c.key for c in batch.candidates if not c.scope_known} & sensitive
        local = DisclosureDecision(local.allowed - unknown, local.blocked | unknown)
        if not local.allowed & sensitive:
            return local
        scope = batch.scope_key
        identity = [tenant_id, audience, scope]
        owner = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        try:
            result = await self._script(
                keys=["xpa:disclosure:" + owner],
                args=[
                    json.dumps([sorted(rule) for rule in rules]),
                    json.dumps(sorted(local.allowed & sensitive)),
                    json.dumps(sorted((batch.history | batch.disclosed) & sensitive)),
                    "check" if pre_model else "record",
                    self._ttl,
                ],
            )
        except RedisError:
            logging.getLogger(__name__).warning("disclosure_state_unavailable")
            return check(batch, state_available=False)
        denied = {k.decode() if isinstance(k, bytes) else k for k in result}
        return DisclosureDecision(local.allowed - denied, local.blocked | denied)
