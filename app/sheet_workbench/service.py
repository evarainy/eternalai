"""Bound workbook lifecycle shared by chat, HTTP and background execution."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.background_jobs import JobHandler, JobKindSpec, executed_by_worker
from app.file_artifacts import FileArtifactService
from app.ports.file_artifacts import (
    ChatAttachmentDescriptor,
    ChatAttachmentError,
    FileArtifactOwner,
)
from app.ports.sheet_workbench import (
    SessionWorkbook,
    SheetFillExecutorPort,
    SheetSize,
    SheetWorkbenchStorePort,
    Snapshot,
    WorkbookPointer,
)
from app.sheet_workbench.table_extractor import extract_tables

KIND = "sheet.fill_table"
_NAMESPACE = UUID("ed778079-b020-53c6-a615-a1f2674e9073")


class FillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: UUID
    workbook_updated_at: datetime
    dataset_id: str = Field(pattern=r"^d[1-9][0-9]*$")
    action: Literal["fill_table", "lookup_fill", "pivot_fill"]
    arguments: dict[str, Any]
    attempt: StrictInt = Field(ge=1, le=3)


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

    async def view(self, owner: FileArtifactOwner, session: str) -> SessionWorkbook | None:
        pointer = await self.store.current(owner, session)
        if pointer is None:
            return None
        try:
            (descriptor,) = await self.files.resolve_session_workbooks(
                owner, session, (pointer.latest,)
            )
        except ChatAttachmentError:
            await self.store.clear(owner, session, expected=pointer)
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
        uploaded = next(
            (a for a in reversed(attachments) if a.filename.lower().endswith(".xlsx")), None
        )
        if uploaded:
            pointer = WorkbookPointer(
                original=uploaded.artifact_id,
                latest=uploaded.artifact_id,
                version=1,
                filename=uploaded.filename,
                updated_at=datetime.now(UTC),
                sheets=[SheetSize.model_validate(s, from_attributes=True) for s in uploaded.sheets],
            )
            await self.store.replace(owner, session, pointer)
        else:
            current = await self.store.current(owner, session)
            if current is None:
                return None
            pointer = current
        try:
            content = await self.files.read_session_workbook(owner, session, pointer.latest)
        except ChatAttachmentError:
            await self.store.clear(owner, session, expected=pointer)
            if uploaded:
                raise
            return None
        tables = extract_tables(await self.executor.grid(content))
        snapshots = await self.store.snapshots(owner, session)
        return WorkbookTurn(
            owner,
            session,
            pointer,
            {t["table_id"]: t for t in tables},
            {s.dataset_id: s for s in snapshots},
        )
