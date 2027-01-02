"""Untruncated, authorized evidence. Identifiers are valid only in the issuing turn."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import uuid4

from app.evidence.coverage import CoverageProof4D


@dataclass(frozen=True, slots=True)
class ParameterProvenance:
    requested: Mapping[str, object]
    sent: Mapping[str, object]
    effective: Mapping[str, object] | None


@dataclass(frozen=True, slots=True)
class SubRequestProvenance:
    source: str
    parameters: ParameterProvenance
    observed_at: datetime | None
    read_at: datetime


@dataclass(frozen=True, slots=True)
class EvidencePermissions:
    allow_read: bool = False
    allow_model: bool = False
    allow_compute: bool = False
    allow_display: bool = False
    allow_persist: bool = False


@dataclass(frozen=True, slots=True)
class TableRoles:
    numeric_fields: frozenset[str] = frozenset()
    uom_fields: tuple[str, ...] = ()
    caliber_fields: tuple[str, ...] = ()
    entity_fields: tuple[str, ...] = ()
    time_field: str | None = None


@dataclass(frozen=True, slots=True)
class EvidenceDataset:
    source: str
    scope: str
    version: str
    rows: tuple[Mapping[str, object], ...] = field(repr=False)
    coverage_4d: CoverageProof4D
    permissions: EvidencePermissions
    temporary: bool = False
    provenance: tuple[SubRequestProvenance, ...] = ()
    measure_kind: Literal["stock", "flow", "unknown"] = "unknown"
    gaps: tuple[str, ...] = ()
    tables: Mapping[str, tuple[Mapping[str, object], ...]] = field(default_factory=dict, repr=False)
    summary_fields: Mapping[str, frozenset[str]] = field(default_factory=dict)
    table_roles: Mapping[str, TableRoles] = field(default_factory=dict)
    primary_table: str | None = None


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    evidence_id: str
    tenant_id: str
    ai_user_id: str
    session_id: str
    turn_id: str
    dataset: EvidenceDataset


class TurnEvidenceStore:
    def __init__(self, *, tenant_id: str, ai_user_id: str, session_id: str, turn_id: str):
        self._owner = tenant_id, ai_user_id, session_id, turn_id
        self._records: dict[str, EvidenceRecord] = {}

    def add(self, dataset: EvidenceDataset) -> str:
        if not dataset.permissions.allow_read:
            raise PermissionError("evidence_not_readable")
        ref = uuid4().hex
        self._records[ref] = EvidenceRecord(ref, *self._owner, dataset)
        return ref

    def get(
        self,
        evidence_id: str,
        *,
        tenant_id: str,
        ai_user_id: str,
        session_id: str,
        turn_id: str,
        source: str,
        scope: str,
        version: str,
    ) -> EvidenceRecord:
        record = self._records.get(evidence_id)
        if (
            record is None
            or self._owner != (tenant_id, ai_user_id, session_id, turn_id)
            or (record.dataset.source, record.dataset.scope, record.dataset.version)
            != (source, scope, version)
        ):
            raise PermissionError("evidence_scope_mismatch")
        return record
