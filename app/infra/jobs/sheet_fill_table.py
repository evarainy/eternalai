"""Trusted, fixed Python entrypoints for the sheet.fill_table worker and grid reader."""

import asyncio
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any

from pydantic import BaseModel, ValidationError

from app.background_jobs import JobExecution, JobOutcome
from app.ports.background_jobs import BackgroundJobError
from app.ports.file_artifacts import (
    XLSX_MEDIA_TYPE,
    ChunkWriter,
    FileArtifactError,
    FileArtifactOwner,
)
from app.ports.sheet_workbench import (
    CellChangeSample,
    HeaderMappingItem,
    SampleCalibration,
    SheetDiffSummary,
    SheetFillDetails,
    SheetFillResultPayload,
    SheetSize,
    SheetSourceRef,
    SheetWarning,
    Snapshot,
    UnmatchedItem,
    WorkbenchUnavailable,
)
from app.sheet_workbench.schemas import validate_tool_call
from app.sheet_workbench.service import FillRequest, SheetWorkbench
from app.sheet_workbench.snapshots import preview
from app.sheet_workbench.table_extractor import extract_tables

_LOG = logging.getLogger("uvicorn.error.background_jobs")
_SCRIPTS = Path(__file__).resolve().parents[1] / "spreadsheets"
_VERIFY = "sheet_run_verify_failed"
_SCRIPT = "sheet_run_script_error"
_ENVIRONMENT = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH")
_CHILD_ERRORS = {
    "kit_save_missing", "row_count_mismatch", "cell_readback_mismatch", "illegal_character",
}
CORRECTIONS = {
    "lookup_zero_matches": ("key_field", "未匹配任何行，请重新选择键字段。"),
    "pivot_category_unmatched": ("category_field", "无法唯一匹配表头，请核对分类字段。"),
    "pivot_empty_groups": ("row_field", "分组为空，请核对行字段。"),
    "non_numeric_value": ("value_field", "请使用数值字段求和。"),
}


async def _child(
    folder: str, script: str, *args: str, data: dict[str, Any] | None = None, failure: str = _VERIFY
) -> dict[str, Any]:
    try:
        payload = json.dumps(data, allow_nan=False).encode()
    except ValueError as exc:
        _LOG.warning("sheet.fill_table stage=encode error=%s", type(exc).__name__)
        raise BackgroundJobError(failure) from None
    try:
        proc = subprocess.Popen(
            [sys.executable, "-I", str(_SCRIPTS / script), *args],
            cwd=folder,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={k: os.environ[k] for k in _ENVIRONMENT if k in os.environ},
        )
    except OSError as exc:
        raise BackgroundJobError("sheet_run_sandbox_unavailable") from exc
    # Windows workers use SelectorEventLoop. Keep a single reader until the child is reaped.
    work = asyncio.create_task(asyncio.to_thread(proc.communicate, payload))
    try:
        async with asyncio.timeout(30):
            output, _ = await asyncio.shield(work)
    except (TimeoutError, asyncio.CancelledError) as exc:
        proc.kill()
        await asyncio.wait({work})
        if error := work.exception():
            _LOG.warning("sheet.fill_table stage=reap error=%s", type(error).__name__)
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise BackgroundJobError("sheet_run_timeout") from None
    if proc.returncode:
        _LOG.warning("sheet.fill_table child=%s reason=child_exit", script)
        raise BackgroundJobError(failure)
    try:
        result: dict[str, Any] = json.loads(output)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        _LOG.warning("sheet.fill_table child=%s error=%s", script, type(exc).__name__)
        raise BackgroundJobError(failure) from None
    if result["result"] != "ok":
        code = result.get("error_code")
        if code in _CHILD_ERRORS:
            _LOG.warning("sheet.fill_table child=%s reason=%s", script, code)
        raise BackgroundJobError(code if code in CORRECTIONS else failure)
    return result


class HostExecutor:
    async def grid(
        self, book: bytes, *, sheet: str | None = None, area: str | None = None
    ) -> dict[str, Any]:
        with TemporaryDirectory() as folder:
            Path(folder, "input.xlsx").write_bytes(book)
            args = [f"--sheet={sheet}"] if sheet else []
            if area:
                args.append(f"--range={area}")
            return await _child(folder, "inspect_child.py", "--grid", "input.xlsx", *args)

    async def execute(
        self, book: bytes, table: dict[str, Any], params: dict[str, Any], snapshot: Snapshot
    ) -> tuple[bytes, dict[str, Any], list[SheetSize]]:
        with TemporaryDirectory() as folder:
            Path(folder, "input.xlsx").write_bytes(book)
            report = await _child(
                folder,
                "fill_table_child.py",
                failure=_SCRIPT,
                data={
                    "table_spec": table,
                    "params": params,
                    "snapshots": {snapshot.dataset_id: snapshot.rows},
                },
            )
            proof = await _child(
                folder,
                "verify_child.py",
                "input.xlsx",
                "output.xlsx",
                data={"report": report, "sources": {snapshot.dataset_id: snapshot.label}},
            )
            if not proof["diff"]["changed"] or snapshot.dataset_id not in proof["sources"]:
                raise BackgroundJobError(_VERIFY)
            proof["mapping"] = report["mapping"]
            sheets = [SheetSize.model_validate(s) for s in report["sheets"]]
            return Path(folder, "output.xlsx").read_bytes(), proof, sheets


def _details(table: dict[str, Any], proof: dict[str, Any], attempt: int) -> SheetFillDetails:
    return SheetFillDetails(
        attempts=attempt,
        header_mapping=[
            HeaderMappingItem(
                sheet=table["sheet"],
                source_name=preview(name)[:80],
                column=col,
                header=preview(table["headers"][col])[:80],
            )
            for col, name in list(proof["mapping"].items())[:100]
        ],
        unmatched=[
            UnmatchedItem(
                sheet=u["sheet"],
                kind="key",
                label=preview(u["name"]),
                reason="匹配不唯一" if u["matches"] else "未找到匹配项",
            )
            for u in proof["unmatched"][:50]
        ],
        sample_cells=[
            CellChangeSample(
                sheet=s["sheet"],
                cell=s["cell"],
                before=preview(s["before"][1]) if s["before"] else None,
                after=preview(s["after"][1]) if s["after"] else None,
            )
            for s in proof["diff"]["sample"][:20]
        ],
    )


def _calibrate(proof: dict[str, Any], params: FillRequest) -> SampleCalibration | None:
    if not proof["examples"]:
        return None
    example = proof["examples"][0]
    row = example["matched_row"]
    diffs = [col for col, pair in example["fields"].items() if pair["example"] != pair["actual"]]
    msg = "示例行键未唯一匹配。"
    if row and diffs:
        changes = []
        for col in diffs:
            pair = example["fields"][col]
            before = preview(pair["example"][1]) if pair["example"] else "空"
            after = preview(pair["actual"][1]) if pair["actual"] else "空"
            changes.append(f"{col} 列 {before} → {after}")
        msg = f"匹配第 {row} 行，" + "，".join(changes)
    elif row:
        msg = f"匹配第 {row} 行，示例值一致。"
    return SampleCalibration(
        sheet=example["sheet"],
        matched=row is not None and not diffs,
        key_label=params.arguments.get("key") or params.arguments["row_field"],
        summary=msg[:240],
    )


class FillTableHandler:
    def __init__(self, service: SheetWorkbench):
        self.service = service

    async def __call__(self, params: BaseModel, execution: JobExecution) -> JobOutcome:
        assert isinstance(params, FillRequest)
        try:
            return await self._run(params, execution)
        except asyncio.CancelledError:
            _LOG.info("sheet.fill_table result=cancelled")
            raise
        except BackgroundJobError as exc:
            _LOG.warning("sheet.fill_table result=failed code=%s", exc.code)
            raise
        except ValidationError as exc:
            _LOG.warning("sheet.fill_table stage=validation error=%s", type(exc).__name__)
            raise BackgroundJobError(_VERIFY) from None
        except (WorkbenchUnavailable, OSError) as exc:
            _LOG.warning("sheet.fill_table stage=execution error=%s", type(exc).__name__)
            raise BackgroundJobError("sheet_run_sandbox_unavailable") from None

    async def _run(self, params: FillRequest, execution: JobExecution) -> JobOutcome:
        started = monotonic()
        actor, outputs = execution.owner, execution.outputs
        if not actor or not actor.session_id or not outputs or not execution.job_id:
            raise BackgroundJobError("sheet_run_publish_failed")
        owner = FileArtifactOwner(actor.tenant_id, actor.ai_user_id)
        session = actor.session_id
        store = self.service.store
        pointer = await store.current(owner, session)
        if pointer is None:
            raise BackgroundJobError("sheet_workbook_missing")
        if pointer.latest != params.artifact_id:
            raise BackgroundJobError("sheet_workbook_expired")
        try:
            book = await self.service.files.read_session_workbook(owner, session, pointer.latest)
        except FileArtifactError:
            raise BackgroundJobError("sheet_workbook_expired") from None
        found = await store.snapshots(owner, session, params.dataset_id)
        if not found:
            raise BackgroundJobError("sheet_snapshot_expired")
        snapshot = found[0]
        executor = self.service.executor
        tables = {t["table_id"]: t for t in extract_tables(await executor.grid(book))}
        args = params.arguments
        if validate_tool_call(
            params.model_dump(mode="json"), tables, {params.dataset_id: snapshot.fields}
        ):
            raise BackgroundJobError(_SCRIPT)
        table = tables[args["table_id"]]
        output, proof, sheets = await executor.execute(
            book,
            table,
            {"action": params.action, **args},
            snapshot,
        )
        diff = proof["diff"]
        summary = SheetDiffSummary(
            sheets_modified=[table["sheet"]],
            cells_changed=diff["changed"],
            rows_inserted=diff["inserted"],
            formulas_written=diff["formulas"],
            cells_cleared=diff["cleared"],
        )
        details = _details(table, proof, params.attempt)
        calibration = _calibrate(proof, params)
        warnings: list[SheetWarning] = []
        if proof["objects"]:
            warnings.append(
                SheetWarning(
                    code="non_cell_objects_present", message="图片、图形或图表可能变化或丢失。"
                )
            )
        if snapshot.truncated:
            warnings.append(
                SheetWarning(code="source_truncated", message="仅使用已返回的部分数据。")
            )
        if calibration and not calibration.matched:
            warnings.append(SheetWarning(code="sample_row_mismatch", message=calibration.summary))
        if proof["unmatched"]:
            warnings.append(
                SheetWarning(
                    code="unmatched_items", message=f"未匹配 {len(proof['unmatched'])} 项。"
                )
            )
        source = SheetSourceRef.model_validate(
            snapshot.model_dump(include=set(SheetSourceRef.model_fields))
        )
        filename = pointer.filename

        async def write(chunk: ChunkWriter) -> None:
            await chunk(output)

        try:
            artifact = await outputs.publish(
                write,
                filename,
                XLSX_MEDIA_TYPE,
                inspection={"sheets": [s.model_dump() for s in sheets]},
            )
        except (FileArtifactError, OSError):
            raise BackgroundJobError("sheet_run_publish_failed") from None
        version = pointer.version + 1
        elapsed = int((monotonic() - started) * 1000)
        result = SheetFillResultPayload(
            engine="fill_table",
            status="published",
            job_id=execution.job_id,
            artifact_id=artifact,
            workbook_version=version,
            filename=filename,
            summary=summary,
            sources_used=[source],
            notes=proof["notes"],
            warnings=warnings,
            sample_calibration=calibration,
            details=details.model_copy(update={"elapsed_ms": elapsed}),
        )
        await store.save_result(owner, session, result)
        _LOG.info(
            "sheet.fill_table result=published changed=%d elapsed_ms=%d",
            summary.cells_changed,
            elapsed,
        )
        return JobOutcome(
            "ok",
            {
                "artifact_id": str(artifact),
                "filename": filename,
                "workbook_version": version,
                "cells_changed": summary.cells_changed,
            },
        )
