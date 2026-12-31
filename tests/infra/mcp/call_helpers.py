"""Build the synthetic context call before the caller schedules or awaits it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from app.infra.mcp.driver import McpDriver
from app.mcp.contracts import input_digest, safety_digest
from app.ports.mcp import McpAuthorizationContext


def call_business_context(
    driver: McpDriver,
    context: McpAuthorizationContext,
    *,
    write: bool = False,
    before_send: Callable[[], Awaitable[None]] | None = None,
) -> Coroutine[Any, Any, dict[str, Any]]:
    tool = "business_context_get"
    return driver.call(
        context,
        tool,
        {},
        input_digest=input_digest(tool),
        safety_digest=safety_digest(tool),
        write=write,
        before_send=before_send,
    )
