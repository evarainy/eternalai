"""Read-only first-turn hints. Eligibility does not authorize execution."""

import re
from collections.abc import Collection
from types import MappingProxyType

from app.semantics.contracts import CapabilitySemantics, DomainPack, ExposurePolicy, TermAlias
from app.semantics.packs import DEFAULT_PACKS, SUMMARY_TERMS

# Derived offline from capability_id values in the 34 Golden fixtures.
# Production images never open test fixtures.
FROZEN_GOLDEN_CAPABILITIES = frozenset({
    "ivms.get_device_online_status",
    "oa.b4.human_gate",
    "oa.b4.human_gate.confirmed",
    "oa.b4.policy.confirm",
    "oa.b4.policy.confirm_later",
    "oa.b4.policy.confirmed",
    "oa.b4.policy.denied",
    "oa.b4.policy.later",
    "oa.b4.resume_audit",
    "oa.b4.timeout.later",
    "oa.b4.timeout.unstable",
    "oa.get_workflow_status",
    "oa.list_pending_workflows",
    "oa.search_pending_workflows",
    "oa.submit_leave_request",
    "oa.submit_leave_request.confirmed_mock",
    "oa.workflow.b4_human_gate",
    "oa.workflow.b4_policy_confirm",
    "oa.workflow.b4_policy_deny",
    "oa.workflow.b4_retry_timeout",
    "oa_pending_query",
    "u8.b4.branch.never",
    "u8.b4.document.lookup",
    "u8.b4.vendor.balance",
    "u8.get_document_status",
    "u8.get_salary_summary",
    "u8.get_vendor_balance_summary",
    "u8.workflow.b4_io_branch",
})


class SemanticRegistry:
    def __init__(
        self, packs: tuple[DomainPack, ...] = DEFAULT_PACKS,
        summary_terms: tuple[tuple[str, TermAlias], ...] = (),
    ) -> None:
        self.packs = packs
        self.non_time_phrases = tuple(t for p in packs for t in p.non_time_phrases)
        self.objects = "|".join(dict.fromkeys(
            re.escape(term) for p in packs for term in p.entity_terms
        )) or "对象"
        self.entity = re.compile("|".join(p.entity_pattern for p in packs if p.entity_pattern)
                                 or r"(?!)")
        self.collective = re.compile("|".join((
            rf"所有|全部|(?:各|每个|每一)(?:{self.objects})",
            *(p.collective_pattern for p in packs if p.collective_pattern),
        )))
        self.by_domain = MappingProxyType({p.domain: p for p in packs})
        names = {p.domain: p.display_name or p.domain for p in packs}
        for key, _ in summary_terms:
            domain = key.partition(".")[0]
            names.setdefault(domain, domain)
        self.domain_names = MappingProxyType(names)
        capabilities: dict[str, CapabilitySemantics] = {}
        terms: dict[str, list[str]] = {}
        for key, alias in summary_terms:
            for name in (alias.term, *alias.aliases):
                terms.setdefault(name.casefold(), []).append(key)
        for pack in packs:
            for key, alias in pack.discovery_terms:
                for name in (alias.term, *alias.aliases):
                    terms.setdefault(name.casefold(), []).append(key)
            for spec in pack.capabilities:
                key = spec.capability_id
                if key in capabilities or not key.startswith(pack.domain + "."):
                    raise ValueError(f"invalid_semantic_capability: {key}")
                capabilities[key] = spec
                for term in spec.terms:
                    for name in (term.term, *term.aliases):
                        terms.setdefault(name.casefold(), []).append(key)
        self.capabilities = MappingProxyType(capabilities)
        self._terms = {term: tuple(ids) for term, ids in terms.items()}

    def domains(self, text: str) -> tuple[str, ...]:
        text = "".join(text.split())
        explicit = [p.domain for p in self.packs if p.domain_pattern
                    and re.search(p.domain_pattern, text, re.I)]
        hints = [key.partition(".")[0] for key in self.lookup_terms(text)]
        domains = dict.fromkeys((*explicit, *hints))
        for pack in self.packs:
            override = self.by_domain.get(pack.snapshot_override)
            if not override or pack.domain not in domains or override.domain not in domains:
                continue
            if pack.display_name in text or override.display_name not in text:
                continue
            parts = re.split(r"[，,。？！；;!?]|另外|顺便|同时", text)
            if not any(override.display_name not in part and (
                any(term in part for term in pack.snapshot_terms)
                or (pack.domain_pattern and re.search(pack.domain_pattern, part, re.I))
            ) for part in parts):
                domains.pop(pack.domain)
        return tuple(domains)

    def get(self, capability_id: str) -> CapabilitySemantics | None:
        return self.capabilities.get(capability_id)

    def lookup_terms(self, text: str) -> tuple[str, ...]:
        """Prefer specific terms. The full visible catalog remains available."""
        question = text.casefold()
        matches = sorted((term for term in self._terms if term in question), key=len, reverse=True)
        return tuple(dict.fromkeys(key for term in matches for key in self._terms[term]))

    def validate_against_capabilities(self, known_capability_ids: Collection[str]) -> None:
        missing = self.capabilities.keys() - set(known_capability_ids)
        if missing:
            raise ValueError(f"unknown_semantic_capabilities: {sorted(missing)}")


DEFAULT_REGISTRY = SemanticRegistry(summary_terms=SUMMARY_TERMS)
_DEFAULT_EXPOSURE = ExposurePolicy()


def exposure_for(capability_id: str) -> ExposurePolicy:
    spec = DEFAULT_REGISTRY.get(capability_id)
    return spec.exposure if spec else _DEFAULT_EXPOSURE


def is_semantic_qa_enabled(setting: str) -> bool:
    return setting == "on"


def is_capability_semantic_eligible(
    capability_id: str, *, has_chat_read_request: bool,
    frozen_golden_ids: Collection[str] = FROZEN_GOLDEN_CAPABILITIES,
    registry: SemanticRegistry = DEFAULT_REGISTRY,
) -> bool:
    return (
        has_chat_read_request and capability_id not in frozen_golden_ids
        and capability_id in registry.capabilities
    )
