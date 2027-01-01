"""Bound workbook lifecycle shared by chat, HTTP and background execution."""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Self
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from app.background_jobs import JobHandler, JobKindSpec, executed_by_worker
from app.file_artifacts import FileArtifactService
from app.ports.background_jobs import BackgroundJobError
from app.ports.file_artifacts import (
    ChatAttachmentDescriptor,
    FileArtifactError,
    FileArtifactOwner,
)
from app.ports.sheet_workbench import (
    SessionWorkbook,
    SheetFillExecutorPort,
    SheetFillResultPayload,
    SheetSize,
    SheetWorkbenchStorePort,
    Snapshot,
    WorkbookPointer,
)
from app.sheet_workbench.schemas import params_too_large
from app.sheet_workbench.table_extractor import extract_tables

KIND = "sheet.fill_table"
_LOG = logging.getLogger("uvicorn.error.sheet_workbench")
_NAMESPACE = UUID("ed778079-b020-53c6-a615-a1f2674e9073")


class FillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: UUID
    dataset_id: str = Field(pattern=r"^d[1-9][0-9]*$")
    action: Literal["fill_table", "lookup_fill", "pivot_fill"]
    arguments: dict[str, Any]
    attempt: StrictInt = Field(ge=1, le=3)

    @model_validator(mode="after")
    def _check_size(self) -> Self:
        if params_too_large(self.model_dump(mode="json")):
            raise ValueError("sheet_fill_params_invalid")
        return self


def uploaded_workbook(
    attachments: tuple[ChatAttachmentDescriptor, ...],
) -> ChatAttachmentDescriptor | None:
    return next((a for a in reversed(attachments) if a.filename.lower().endswith(".xlsx")), None)


def job_key(owner: FileArtifactOwner, session: str, turn_id: str, attempt: int) -> UUID:
    return uuid5(_NAMESPACE, f"{owner.tenant_id}|{owner.ai_user_id}|{session}|{turn_id}|{attempt}")


def fill_kind(tenant: str, handler: JobHandler = executed_by_worker) -> JobKindSpec:
    return JobKindSpec(
        name=KIND,
        external_effect="read_only",
        allow_public_submit=False,
        parse_params=FillRequest.model_validate,
        handler=handler,
        authorize=lambda principal: principal.org_ctx.tenant_id == tenant,
    )


@dataclass
class WorkbookTurn:
    owner: FileArtifactOwner
    session: str
    pointer: WorkbookPointer
    tables: dict[str, dict[str, Any]]
    datasets: dict[str, Snapshot]


@dataclass
class SheetWorkbench:
    files: FileArtifactService
    store: SheetWorkbenchStorePort
    executor: SheetFillExecutorPort
    probe: Callable[[FileArtifactOwner, str], Awaitable[bool]] | None = None

    async def has_active_workbook(self, owner: FileArtifactOwner, session: str) -> bool:
        # Redis current() extends the session TTL. Production injects a read-only
        # presence check. Stores with a pure current() need no separate probe.
        if self.probe is not None:
            return await self.probe(owner, session)
        return await self.store.current(owner, session) is not None

    async def view(self, owner: FileArtifactOwner, session: str) -> SessionWorkbook | None:
        pointer = await self.store.current(owner, session)
        if pointer is None:
            return None
        try:
            (descriptor,) = await self.files.resolve_session_workbooks(
                owner, session, (pointer.latest,)
            )
        except FileArtifactError:
            await self.store.clear(owner, session, expected_latest=pointer.latest)
            return None
        assert descriptor.expires_at is not None
        return SessionWorkbook(
            artifact_id=pointer.latest,
            original_artifact_id=pointer.original,
            filename=pointer.filename,
            version=pointer.version,
            sheets=pointer.sheets,
            updated_at=pointer.updated_at,
            expires_at=descriptor.expires_at,
            can_undo=pointer.prev is not None,
        )

    async def prepare(
        self,
        owner: FileArtifactOwner,
        session: str,
        attachments: tuple[ChatAttachmentDescriptor, ...],
    ) -> WorkbookTurn | None:
        uploaded = uploaded_workbook(attachments)
        if uploaded:
            pointer = WorkbookPointer(
                original=uploaded.artifact_id,
                latest=uploaded.artifact_id,
                version=1,
                filename=uploaded.filename,
                updated_at=datetime.now(UTC),
                sheets=[SheetSize.model_validate(s, from_attributes=True) for s in uploaded.sheets],
            )
        else:
            current = await self.store.current(owner, session)
            if current is None:
                return None
            pointer = current
        try:
            content = await self.files.read_session_workbook(owner, session, pointer.latest)
            grid = await self.executor.grid(content)
        except (FileArtifactError, BackgroundJobError) as exc:
            # A timeout or unavailable worker does not invalidate an existing workbook.
            if uploaded or (
                isinstance(exc, BackgroundJobError) and exc.code != "sheet_run_verify_failed"
            ):
                raise
            _LOG.warning("sheet_workbench stale_pointer code=%s", exc.code)
            await self.store.clear(owner, session, expected_latest=pointer.latest)
            return None
        tables = extract_tables(grid)
        snapshots = await self.store.snapshots(owner, session)
        if uploaded:
            await self.store.replace(owner, session, pointer)
        return WorkbookTurn(
            owner,
            session,
            pointer,
            {t["table_id"]: t for t in tables},
            {s.dataset_id: s for s in snapshots},
        )

    async def advance(self, turn: WorkbookTurn, result: SheetFillResultPayload) -> bool:
        """Only the caller observing a succeeded job may advance the conversation."""
        assert result.artifact_id is not None
        (output,) = await self.files.resolve_session_workbooks(
            turn.owner, turn.session, (result.artifact_id,)
        )
        pointer = WorkbookPointer(
            original=turn.pointer.original,
            latest=output.artifact_id,
            prev=turn.pointer.latest,
            version=turn.pointer.version + 1,
            updated_at=datetime.now(UTC),
            filename=output.filename,
            sheets=[SheetSize.model_validate(s, from_attributes=True) for s in output.sheets],
        )
        return await self.store.replace(
            turn.owner, turn.session, pointer, expected_latest=turn.pointer.latest
        )
