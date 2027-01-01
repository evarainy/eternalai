"""Set-based disclosure checks shared by model input and final delivery."""

import re
from dataclasses import dataclass
from typing import Protocol

from pydantic import ConfigDict, with_config

from app.evidence.envelope import EvidencePermissions


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True, slots=True)
class StaticExclusionRule:
    keys: frozenset[str]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True, slots=True)
class ProtectedMetricRelation:
    protected_metric: str
    whole_metric: str
    complement_metrics: tuple[str, ...]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True, slots=True)
class DisclosureRuleRegistry:
    exclusions: tuple[StaticExclusionRule, ...] = ()
    relations: tuple[ProtectedMetricRelation, ...] = ()

    @property
    def forbidden_sets(self) -> tuple[frozenset[str], ...]:
        rules = [e.keys for e in self.exclusions]
        for relation in self.relations:
            rules.append(frozenset((relation.protected_metric,)))
            rules.append(frozenset((relation.whole_metric, *relation.complement_metrics)))
        return tuple(rules)


@dataclass(frozen=True, slots=True)
class DisclosureCandidate:
    key: str
    permissions: EvidencePermissions
    scope_known: bool = True
    scope_key: str | None = ""

    def __post_init__(self) -> None:
        if self.scope_key is None or self.scope_key == "":
            object.__setattr__(self, "scope_known", False)
        elif not re.fullmatch(r"[\w.:|=-]{1,128}", self.scope_key):
            raise ValueError("invalid_disclosure_scope")


@dataclass(frozen=True, slots=True)
class DisclosureDecision:
    allowed: frozenset[str]
    blocked: frozenset[str]


@dataclass(frozen=True, slots=True)
class DisclosureBatch:
    candidates: tuple[DisclosureCandidate, ...]
    registry: DisclosureRuleRegistry
    history: frozenset[str] = frozenset()
    disclosed: frozenset[str] = frozenset()

    @property
    def scope_key(self) -> str:
        # History and decisions use bare metric names within one statistical scope.
        protected = frozenset[str]().union(*self.registry.forbidden_sets)
        scopes = {c.scope_key for c in self.candidates if c.key in protected and c.scope_key}
        if len(scopes) > 1:
            raise ValueError("mixed_disclosure_scopes")
        return next(iter(scopes), "")


class DisclosureState(Protocol):
    @property
    def registry(self) -> DisclosureRuleRegistry: ...

    async def check_and_record(
        self, batch: DisclosureBatch, *, tenant_id: str, audience: str, pre_model: bool = False
    ) -> DisclosureDecision: ...


def _check(batch: DisclosureBatch, *, pre_model: bool, state_available: bool) -> DisclosureDecision:
    keys = {c.key for c in batch.candidates}
    rules = batch.registry.forbidden_sets
    sensitive = frozenset[str]().union(*rules)
    denied = {
        c.key
        for c in batch.candidates
        if not c.permissions.allow_read
        or not (c.permissions.allow_model if pre_model else c.permissions.allow_display)
        or (c.key in sensitive and (not state_available or not c.scope_known))
    }
    combined = (keys - denied) | batch.history | batch.disclosed
    for rule in rules:
        if rule <= combined:
            denied.update(keys & rule)
    return DisclosureDecision(frozenset(keys - denied), frozenset(denied))


def check_pre_model(batch: DisclosureBatch, *, state_available: bool = True) -> DisclosureDecision:
    return _check(batch, pre_model=True, state_available=state_available)


def check_pre_disclosure(
    batch: DisclosureBatch, *, state_available: bool = True
) -> DisclosureDecision:
    return _check(batch, pre_model=False, state_available=state_available)
