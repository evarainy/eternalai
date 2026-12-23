"""Worker handler for generating a new Excel workbook from verified chat datasets."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime
from time import monotonic

from pydantic import BaseModel

from app.background_jobs import JobExecution, JobKindSpec, JobOutcome
from app.dataset_export import DatasetExportPlan, chat_dataset_export_kind
from app.infra.spreadsheets.dataset_export import (
    build_dataset_export_xlsx,
    dataset_export_filename,
    verify_dataset_export_xlsx,
)
from app.ports.background_jobs import BackgroundJobError
from app.ports.file_artifacts import (
    XLSX_MEDIA_TYPE,
    ChunkWriter,
    FileArtifactError,
    FileArtifactOwner,
)
from app.turn_datasets import SheetFillDatasetError, SheetFillDatasetStore

_LOGGER = logging.getLogger("uvicorn.error.background_jobs")


def _log(
    stage: str, job: object, *, rows: object = "-", started: float | None = None, code: str = "-"
) -> None:
    elapsed = "-" if started is None else int((monotonic() - started) * 1000)
    _LOGGER.info(
        "dataset_export stage=%s job=%s rows=%s elapsed_ms=%s code=%s",
        stage,
        job,
        rows,
        elapsed,
        code,
    )


class DatasetExportHandler:
    def __init__(
        self,
        dataset_store: SheetFillDatasetStore,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    ) -> None:
        self._dataset_store = dataset_store
        self._clock = clock

    async def __call__(self, params: BaseModel, execution: JobExecution) -> JobOutcome:
        assert isinstance(params, DatasetExportPlan)
        started = monotonic()
        try:
            return await self._run(params, execution, started)
        except BackgroundJobError as error:
            _log("failed", execution.job_id, started=started, code=error.code)
            raise
        except asyncio.CancelledError:
            _log("failed", execution.job_id, started=started, code="cancelled")
            raise
        except Exception:
            _log("failed", execution.job_id, started=started, code="handler_failed")
            raise

    async def _run(
        self, plan: DatasetExportPlan, execution: JobExecution, started: float
    ) -> JobOutcome:
        owner, outputs, job_id = execution.owner, execution.outputs, execution.job_id
        if owner is None or job_id is None or owner.session_id is None:
            raise BackgroundJobError("report_session_required")
        if outputs is None:
            raise BackgroundJobError("file_artifacts_unavailable")
        file_owner = FileArtifactOwner(tenant_id=owner.tenant_id, ai_user_id=owner.ai_user_id)
        try:
            snapshot = await self._dataset_store.load(file_owner, owner.session_id, plan.dataset_id)
        except SheetFillDatasetError as error:
            raise BackgroundJobError(error.code) from None
        if (
            snapshot is None
            or snapshot.dataset_sha256 != plan.dataset_sha256
            or len(snapshot.rows) != plan.dataset_rows
        ):
            raise BackgroundJobError("sheet_fill_dataset_expired")
        _log("dataset_read", job_id, rows=len(snapshot.rows), started=started)
        generated_at = self._clock()
        content = await asyncio.to_thread(
            build_dataset_export_xlsx, plan, snapshot.rows, generated_at=generated_at
        )
        verified = await asyncio.to_thread(verify_dataset_export_xlsx, content, plan, snapshot.rows)
        if not verified:
            raise BackgroundJobError("sheet_fill_verify_failed")

        async def write(emit: ChunkWriter) -> None:
            await emit(content)

        try:
            artifact_id = await outputs.publish(
                write, dataset_export_filename(plan.title, generated_at), XLSX_MEDIA_TYPE
            )
        except FileArtifactError as error:
            _LOGGER.warning("dataset_export_publish_failed job=%s code=%s", job_id, error.code)
            raise BackgroundJobError("report_publish_failed") from None
        _log("done", job_id, rows=len(snapshot.rows), started=started, code="ok")
        return JobOutcome(
            result_code="ok",
            result_summary={
                "artifact_id": str(artifact_id),
                "row_count": len(snapshot.rows),
                "verified": True,
            },
        )


def build_worker_dataset_export_kind(
    tenant_id: str, *, dataset_store: SheetFillDatasetStore
) -> JobKindSpec:
    return chat_dataset_export_kind(
        tenant_id,
        handler=DatasetExportHandler(dataset_store),
    )


__all__ = ("DatasetExportHandler", "build_worker_dataset_export_kind")
