"""Coverage of independently supplied totals, rows, fields and model views."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

FieldObservationKind = Literal[
    "present",
    "explicit_zero",
    "empty_value",
    "field_missing_or_invisible",
    "proven_row_absent",
    "unknown",
]


@dataclass(frozen=True, slots=True)
class CoverageProof4D:
    summary_coverage: Literal["complete", "partial", "unknown"] = "unknown"
    raw_row_coverage: Literal["complete", "partial_paginated", "partial_fuzzy", "unknown"] = (
        "unknown"
    )
    field_return: Literal["complete", "partial", "unknown"] = "unknown"
    model_view_truncation: Literal["none", "truncated", "unknown"] = "unknown"

    @property
    def complete_rows(self) -> bool:
        return self.raw_row_coverage == "complete" and self.field_return == "complete"


@dataclass(frozen=True, slots=True)
class FieldObservation:
    kind: FieldObservationKind
    value: object = None

    @property
    def raw_type(self) -> type[object]:
        return type(self.value)


_MISSING = object()


def classify_field_observation(
    value: object = _MISSING,
    *,
    row_present: bool | None = True,
    expected_object: bool = False,
    pages: tuple[int, ...] = (),
    has_more: bool | None = None,
    exact_match: bool = False,
    errors: int = 0,
) -> FieldObservation:
    if row_present is not True:
        if (
            row_present is False
            and expected_object
            and pages
            and has_more is False
            and exact_match
            and errors == 0
            and all(n == page for n, page in enumerate(pages, 1))
        ):
            return FieldObservation("proven_row_absent")
        return FieldObservation("unknown")
    if value is _MISSING:
        return FieldObservation("field_missing_or_invisible")
    if value is None or (isinstance(value, str) and not value.strip()):
        return FieldObservation("empty_value", value)
    if type(value) in (int, float, Decimal) and value == 0:
        return FieldObservation("explicit_zero", value)
    return FieldObservation("present", value)
