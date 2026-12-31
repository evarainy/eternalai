"""In-memory session and gateway doubles and request data for Runtime tests."""

from __future__ import annotations

from typing import Any

from app.ports.capability_gateway import ExecutionResult, RequestOrgContext
from app.ports.task_store import SessionRecord


class ExistingSessionStore:
    async def create_session(self, record: SessionRecord) -> SessionRecord:
        return record

    async def get_session(self, session_id: str, *, tenant_id: str) -> SessionRecord | None:
        return SessionRecord(session_id=session_id, tenant_id=tenant_id)


class FixedGateway:
    def __init__(self, result: ExecutionResult) -> None:
        self.result = result

    async def execute_capability(
        self,
        task_id: str,
        session_id: str,
        ai_user_id: str,
        capability_id: str,
        arguments: dict[str, Any],
        request_context: RequestOrgContext,
    ) -> ExecutionResult:
        return self.result


class CountingGateway:
    def __init__(self, result: ExecutionResult) -> None:
        self.result = result
        self.calls = 0

    async def execute_capability(
        self,
        task_id: str,
        session_id: str,
        ai_user_id: str,
        capability_id: str,
        arguments: dict[str, Any],
        request_context: RequestOrgContext,
    ) -> ExecutionResult:
        self.calls += 1
        return self.result


def valid_handle_body() -> dict[str, Any]:
    return {
        "channel": "web",
        "session_id": "session-1",
        "message": "hello",
        "client_capabilities": {},
    }
