"""One in-memory ledger per single-use runner. Claims are verified on the host."""

from typing import Any

kit_log: list[dict[str, Any]] = []
notes: list[dict[str, str]] = []
unmatched: list[dict[str, Any]] = []
header_mapping: dict[str, str] = {}
sources_used: list[str] = []


def reset() -> None:
    kit_log.clear()
    notes.clear()
    unmatched.clear()
    header_mapping.clear()
    sources_used.clear()


def note(title: str, text: str) -> None:
    notes.append({"title": title, "text": text})


def const(value: Any, reason: str) -> Any:
    kit_log.append({"op": "const", "value": value, "reason": reason})
    return value


def report() -> dict[str, Any]:
    return dict(
        kit_log=kit_log.copy(),
        notes=notes.copy(),
        unmatched=unmatched.copy(),
        header_mapping=header_mapping.copy(),
        sources_used=sources_used.copy(),
    )
