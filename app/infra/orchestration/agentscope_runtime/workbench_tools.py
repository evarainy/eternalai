"""Turn-local adapters for the five workbook tools. Never expose storage or paths."""

import asyncio
import json
from typing import Any
from uuid import UUID

from agentscope.message import TextBlock, ToolResultState
from agentscope.tool import ToolChunk
from sqlalchemy.exc import SQLAlchemyError

from app.background_jobs import BackgroundJobService
from app.infra.jobs.sheet_fill_table import CORRECTIONS
from app.infra.orchestration.agentscope_runtime.ledger import TurnLedger
from app.infra.sdui.response_envelope_builder import sanitize_response_data
from app.ports.auth import Principal
from app.ports.background_jobs import ACTIVE_STATUSES, BackgroundJobError
from app.ports.file_artifacts import FileArtifactError
from app.ports.sheet_workbench import (
    SHEET_ERRORS,
    SheetFillDetails,
    SheetFillError,
    SheetFillResultPayload,
    WorkbenchUnavailable,
)
from app.sheet_workbench.schemas import FILL_TOOLS, validate_tool_call
from app.sheet_workbench.service import KIND, SheetWorkbench, WorkbookTurn, job_key
from app.sheet_workbench.snapshots import hint, unsafe_text
from app.sheet_workbench.table_extractor import render_table_summary


def _reader(name: str, description: str, fields: list[str], required: list[str]) -> dict[str, Any]:
    return dict(
        name=name,
        description=description,
        parameters={
            "type": "object",
            "additionalProperties": False,
            "required": required,
            "properties": {field: {"type": "string"} for field in fields},
        },
    )


WORKBOOK_TOOLS = {
    **FILL_TOOLS,
    "open_workbook": _reader(
        "open_workbook", "查看当前工作簿候选表，可指定 sheet 查看单表。", ["sheet"], []
    ),
    "read_range": _reader(
        "read_range",
        "补读指定 sheet 的 A1 范围 range，最多400格。",
        ["sheet", "range"],
        ["sheet", "range"],
    ),
}
RETRY_CODES = {
    *CORRECTIONS,
    "sheet_fill_params_invalid",
    "sheet_run_script_error",
    "sheet_run_verify_failed",
}


def context(book: WorkbookTurn, sheet: str | None = None) -> dict[str, Any]:
    tables = [t for t in book.tables.values() if not sheet or t["sheet"] == sheet]
    return {
        "filename": book.pointer.filename,
        "version": book.pointer.version,
        "sheets": [s.name for s in book.pointer.sheets],
        "tables": sanitize_response_data(json.loads(render_table_summary(tables))),
        "datasets": [hint(s) for s in book.datasets.values()],
    }


def failure(
    filename: str, code: str, attempt: int = 1, job_id: UUID | None = None
) -> SheetFillResultPayload:
    if code not in SHEET_ERRORS:
        code = "sheet_run_script_error"
    return SheetFillResultPayload(
        status="failed",
        engine="fill_table",
        job_id=job_id,
        filename=filename,
        error=SheetFillError(
            code=code, message=SHEET_ERRORS[code], retryable=code != "sheet_run_cancelled"
        ),
        details=SheetFillDetails(attempts=attempt),
    )


def _chunk(data: Any, error: str | None = None) -> ToolChunk:
    return ToolChunk(
        content=[TextBlock(text=json.dumps(data, ensure_ascii=False, separators=(",", ":")))],
        state=ToolResultState.ERROR if error else ToolResultState.SUCCESS,
        metadata={"error_code": error} if error else {},
    )


async def inspect_book(
    bench: SheetWorkbench, book: WorkbookTurn, name: str, args: dict[str, Any]
) -> ToolChunk:
    sheet = args.get("sheet")
    area = args.get("range")
    props = WORKBOOK_TOOLS[name]["parameters"]
    if (
        args.keys() - props["properties"].keys()
        or any(not isinstance(v, str) or not v for v in args.values())
        or any(k not in args for k in props["required"])
        or (sheet and sheet not in {s.name for s in book.pointer.sheets})
    ):
        return _chunk("请核对工作表名与范围。", "sheet_fill_params_invalid")
    if name == "open_workbook":
        return _chunk(context(book, sheet))
    try:
        content = await bench.files.read_session_workbook(
            book.owner, book.session, book.pointer.latest
        )
        grid = await bench.executor.grid(content, sheet=sheet, area=area)
        return _chunk(sanitize_response_data(grid["sheets"]))
    except (BackgroundJobError, FileArtifactError, OSError):
        return _chunk("补读失败，请核对表名、范围和文件有效期。", "sheet_fill_params_invalid")


async def fill(
    ledger: TurnLedger,
    bench: SheetWorkbench,
    jobs: BackgroundJobService,
    principal: Principal,
    name: str,
    args: dict[str, Any],
) -> ToolChunk:
    book = ledger.workbook
    assert book is not None
    if ledger.sheet_attempts >= 3:
        return _chunk("本轮填表次数已用完。", "sheet_fill_exhausted")
    ledger.sheet_attempts += 1
    attempt = ledger.sheet_attempts
    filename = book.pointer.filename
    fields = {k: d.fields for k, d in book.datasets.items()}
    params = {
        "action": name,
        "arguments": args,
        "dataset_id": args.get("dataset_id"),
        "artifact_id": str(book.pointer.latest),
        "attempt": attempt,
    }
    error = validate_tool_call(params, book.tables, fields)
    job_id = None
    code = "sheet_fill_params_invalid"
    if not error and any(unsafe_text(v) for v in args.values() if isinstance(v, str)):
        error = dict(
            error_code=code, bad_field="arguments", message="请勿传入凭据。", valid_candidates=[]
        )
    if not error:
        # Preserve a failed outcome even if the enclosing turn deadline fires during polling.
        ledger.sheet_outcome = failure(filename, "sheet_run_timeout", attempt)
        try:
            accepted = await jobs.submit(
                principal,
                kind=KIND,
                internal=True,
                session_id=book.session,
                idempotency_key=job_key(book.owner, book.session, ledger.turn_id, attempt),
                params=params,
            )
            job = accepted.job
            job_id = job.job_id
            ledger.sheet_outcome = failure(filename, "sheet_run_timeout", attempt, job_id)
            async with asyncio.timeout(100):
                while job.status in ACTIVE_STATUSES:
                    await asyncio.sleep(0.4)
                    job = await jobs.get(principal, job_id)
            if job.status == "succeeded":
                result = await bench.store.load_result(book.owner, book.session, job_id)
                if (
                    result.status != "published" or result.job_id != job_id
                    or str(result.artifact_id) != (job.result_summary or {}).get("artifact_id")
                    or result.workbook_version != book.pointer.version + 1
                ):
                    code = "sheet_run_verify_failed"
                elif await bench.advance(book, result):
                    ledger.sheet_outcome = ledger.terminal = result
                    return _chunk("已核验并生成填表副本。")
                else:
                    code = "sheet_workbook_expired"
            else:
                code = (
                    "sheet_run_cancelled"
                    if job.status == "cancelled"
                    else (job.result_code or "sheet_run_script_error")
                )
        except (asyncio.CancelledError, TimeoutError) as exc:
            if job_id is not None:
                await jobs.cancel(principal, job_id)
            if isinstance(exc, asyncio.CancelledError):
                raise
            code = "sheet_run_timeout"
        except BackgroundJobError as exc:
            code = {
                "background_job_limit_reached": "sheet_run_limit_reached",
                "background_job_accept_failed": "sheet_run_sandbox_unavailable",
                "background_job_params_invalid": "sheet_fill_params_invalid",
            }.get(exc.code, exc.code)
        except FileArtifactError:
            code = "sheet_workbook_expired"
        except (WorkbenchUnavailable, SQLAlchemyError):
            code = "sheet_run_sandbox_unavailable"
        bad, message = CORRECTIONS.get(
            code, ("arguments", SHEET_ERRORS.get(code, SHEET_ERRORS["sheet_run_script_error"]))
        )
        choices = (
            sanitize_response_data(book.tables[args["table_id"]]["headers"])
            if code == "pivot_category_unmatched" else fields[args["dataset_id"]]
        )
        if code == "non_numeric_value" and args.get("group_by") is not None:
            bad, message = "values", '求和请映射数值字段，统计行数请用 "$count"。'
            choices = [*choices, "$count"]
        error = dict(error_code=code, bad_field=bad, message=message, valid_candidates=choices)
    result = failure(filename, code, attempt, job_id)
    ledger.sheet_outcome = result
    if attempt >= 3 or code not in RETRY_CODES:
        ledger.terminal = result
    return _chunk(error, code)
