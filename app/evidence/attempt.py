"""Attempt-local metadata collected alongside a gateway-validated read."""

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from app.evidence.coverage import CoverageProof4D, FieldObservation
from app.evidence.envelope import SubRequestProvenance


@dataclass(slots=True, repr=False)
class EvidenceSink:
    attempt_id: str
    requested: dict[str, Any]
    strict_single_day: bool
    provenance: list[SubRequestProvenance] = field(default_factory=list)
    coverage: CoverageProof4D = field(default_factory=CoverageProof4D)
    confirmed_scope: dict[str, Any] = field(default_factory=dict)
    gaps: list[str] = field(default_factory=list)
    match_mode: str | None = None
    row_absence: FieldObservation | None = None
    summary_confirmed_scope: dict[str, str] = field(default_factory=dict)


evidence_attempt: ContextVar[EvidenceSink | None] = ContextVar("evidence_attempt", default=None)
