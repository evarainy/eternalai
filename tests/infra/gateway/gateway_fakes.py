"""Fail fast if a gateway dispatches to a blocked or non-target adapter."""

from __future__ import annotations

from typing import Any

from app.ports.adapter import AdapterResult


class SentinelAdapter:
    def __init__(self) -> None:
        self.call_count = 0

    async def execute(
        self,
        capability_id: str,
        arguments: dict[str, Any],
        execution_context: dict[str, Any],
    ) -> AdapterResult:
        self.call_count += 1
        raise AssertionError("adapter must not be called on short-circuit path")
