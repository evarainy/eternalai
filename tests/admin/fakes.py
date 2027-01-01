"""In-memory ports for Admin service and API tests."""

from __future__ import annotations

from typing import Any, Literal

from app.ports.capability_registry import CapabilitySpec
from app.ports.identity_mapping import IdentityMappingMutationError, IdentityMappingMutationResult
from app.ports.task_store import TaskEventRecord, TaskRecord
from app.ports.trace import TraceEvent, TracePage


class RecordingRegistry:
    def __init__(self, items: list[CapabilitySpec] | None = None) -> None:
        self.items = {item.capability_id: item for item in items or []}
        self.calls: list[tuple[str, str | None]] = []

    async def create(self, capability: CapabilitySpec) -> CapabilitySpec:
        self.calls.append(("create", capability.capability_id))
        self.items[capability.capability_id] = capability
        return capability

    async def get(self, capability_id: str) -> CapabilitySpec | None:
        self.calls.append(("get", capability_id))
        return self.items.get(capability_id)

    async def list(
        self,
        target_system: str | None = None,
        type: str | None = None,
        status: str | None = None,
    ) -> list[CapabilitySpec]:
        self.calls.append(("list", None))
        return list(self.items.values())

    async def update(
        self,
        capability_id: str,
        patch: dict[str, Any],
    ) -> CapabilitySpec:
        self.calls.append(("update", capability_id))
        updated = self.items[capability_id].model_copy(update=patch)
        self.items[capability_id] = updated
        return updated

    async def disable(self, capability_id: str) -> CapabilitySpec:
        self.calls.append(("disable", capability_id))
        disabled = self.items[capability_id].model_copy(update={"status": "disabled"})
        self.items[capability_id] = disabled
        return disabled


class RecordingTrace:
    def __init__(self) -> None:
        self.events: list[TraceEvent] = []

    async def record_event(self, event: TraceEvent) -> None:
        self.events.append(event)


class EmptyTaskStore:
    def __init__(self, subject: Literal["Registry tests", "Registry routes"]) -> None:
        self.subject = subject

    async def create_task(self, record: TaskRecord) -> TaskRecord:
        return record

    async def get_task(self, task_id: str) -> TaskRecord | None:
        return None

    async def update_status(
        self,
        task_id: str,
        status: str,
        error_code: str | None = None,
    ) -> TaskRecord:
        raise AssertionError(f"{self.subject} must not update Tasks")

    async def append_event(self, task_id: str, event: TaskEventRecord) -> None:
        raise AssertionError(f"{self.subject} must not append Task events")

    async def list_tasks(
        self,
        *,
        session_id: str | None = None,
        ai_user_id: str | None = None,
        tenant_id: str | None = None,
    ) -> list[TaskRecord]:
        return []

    async def list_events(self, task_id: str) -> list[TaskEventRecord]:
        return []


class EmptyTraceQuery:
    async def list_events_page(self, **kwargs: Any) -> TracePage:
        return TracePage(items=[])

    async def list_events_by_trace(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []

    async def list_events_by_task(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []

    async def list_events_by_session(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []


class RecordingMutationPort:
    def __init__(
        self,
        outcome: IdentityMappingMutationResult | IdentityMappingMutationError | None,
    ) -> None:
        self.outcome = outcome
        self.calls: list[tuple[str, str]] = []

    async def revoke_mapping(
        self, binding_id: str, *, tenant_id: str
    ) -> IdentityMappingMutationResult | None:
        self.calls.append(("revoke", binding_id))
        return self._result()

    async def reset_mapping(
        self, binding_id: str, *, tenant_id: str
    ) -> IdentityMappingMutationResult | None:
        self.calls.append(("reset", binding_id))
        return self._result()

    def _result(self) -> IdentityMappingMutationResult | None:
        if isinstance(self.outcome, IdentityMappingMutationError):
            raise self.outcome
        return self.outcome
