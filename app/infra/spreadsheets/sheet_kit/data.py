"""Snapshots are keyed by the turn-local dataset ID."""

from typing import Any

from .log import sources_used

snapshots: dict[str, list[dict[str, Any]]] = {}


def records(source: str) -> list[dict[str, Any]]:
    rows = snapshots[source]
    if source not in sources_used:
        sources_used.append(source)
    return [row.copy() for row in rows]
