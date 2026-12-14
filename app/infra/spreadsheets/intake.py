"""Run the xlsx inspection child and accept only a bounded result (FOUNDATION_PLAN §3.4).

The child gets only the variables an interpreter needs to start, never credentials. This
strips the environment only: the child still runs as the same OS user (J5, debt Q3).
``inspect_workbook`` blocks; callers run it in a thread. ``subprocess.run`` kills the
child when the timeout expires.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from app.ports.file_artifacts import FileArtifactError, SheetSampleRow, WorkbookHeaders

INSPECTION_TIMEOUT_SECONDS = 20.0
_CHILD = Path(__file__).with_name("inspect_child.py").resolve()
_ENVIRONMENT = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH")
_MAX_OUTPUT_BYTES = 16 * 1024
_MAX_SHEETS = 64
_MAX_SHEET_NAME = 31
_MAX_INSPECTION_BYTES = 6 * 1024
_MAX_HEADER_OUTPUT_BYTES = 4 * 1024 * 1024
_HEADER_SCAN_ROWS = 10
_SAMPLE_SCAN_ROWS = 200
_MAX_SAMPLE_ROWS = 100
_HEADER_COLUMNS = 100
_HEADER_CELL_CHARACTERS = 65  # 64 plus the truncation mark
_SAMPLE_CELL_CHARACTERS = 201  # 200 plus the truncation mark
_COLUMN_RE = re.compile(r"^[A-Z]{1,2}$")
_REJECTIONS = frozenset(
    {
        "chat_upload_type_invalid",
        "chat_upload_encrypted",
        "chat_upload_macro_or_external",
        "chat_upload_zip_limit",
        "chat_upload_unreadable",
    }
)


def _dimension(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError
    return value


def _sheets(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list) or len(value) > _MAX_SHEETS:
        raise ValueError
    sheets: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"name", "max_row", "max_column"}:
            raise ValueError
        name = item["name"]
        if type(name) is not str or not 0 < len(name) <= _MAX_SHEET_NAME:
            raise ValueError
        sheets.append(
            {
                "name": name,
                "max_row": _dimension(item["max_row"]),
                "max_column": _dimension(item["max_column"]),
            }
        )
    return sheets


def inspect_workbook(
    path: Path, timeout: float = INSPECTION_TIMEOUT_SECONDS
) -> dict[str, object]:
    """Return ``{"sheets": [...]}`` or raise ``FileArtifactError(<§3.4 code>)``."""

    environment = {name: os.environ[name] for name in _ENVIRONMENT if name in os.environ}
    try:
        completed = subprocess.run(
            [sys.executable, "-I", str(_CHILD), str(path)],
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise FileArtifactError("chat_upload_inspection_timeout") from None
    try:
        if completed.returncode != 0 or len(completed.stdout) > _MAX_OUTPUT_BYTES:
            raise ValueError
        output = json.loads(completed.stdout.decode("utf-8"))
        if not isinstance(output, dict):
            raise ValueError
        result = output.get("result")
        if result in _REJECTIONS and set(output) == {"result"}:
            raise FileArtifactError(str(result))
        if result != "ok" or set(output) != {"result", "sheets"}:
            raise ValueError
        inspection: dict[str, object] = {"sheets": _sheets(output["sheets"])}
    except (ValueError, TypeError):
        raise FileArtifactError("chat_upload_unreadable") from None
    # The column is bounded by a CHECK (pg_column_size <= 8192); refuse before sealing.
    if len(json.dumps(inspection, ensure_ascii=False).encode("utf-8")) > _MAX_INSPECTION_BYTES:
        raise FileArtifactError("chat_upload_zip_limit")
    return inspection


def _run_child(arguments: list[str], timeout: float) -> bytes:
    environment = {name: os.environ[name] for name in _ENVIRONMENT if name in os.environ}
    completed = subprocess.run(
        [sys.executable, "-I", str(_CHILD), *arguments],
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        raise ValueError
    return completed.stdout


def _parse_sample_rows(raw: object) -> tuple[SheetSampleRow, ...]:
    if not isinstance(raw, list) or len(raw) > _MAX_SAMPLE_ROWS:
        raise ValueError
    parsed: list[SheetSampleRow] = []
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) != {"row", "cells"}:
            raise ValueError
        row_num, cells = entry["row"], entry["cells"]
        if (
            type(row_num) is not int
            or not 1 <= row_num <= _SAMPLE_SCAN_ROWS
            or not isinstance(cells, dict)
            or not 1 <= len(cells) <= _HEADER_COLUMNS
        ):
            raise ValueError
        pairs: list[tuple[str, str]] = []
        for col, text in cells.items():
            if (
                type(col) is not str
                or _COLUMN_RE.fullmatch(col) is None
                or type(text) is not str
                or len(text) > _SAMPLE_CELL_CHARACTERS
            ):
                raise ValueError
            pairs.append((col, text))
        parsed.append(SheetSampleRow(row=row_num, cells=tuple(pairs)))
    return tuple(parsed)


def read_workbook_headers(
    path: Path, timeout: float = INSPECTION_TIMEOUT_SECONDS, *, multi_row: bool = False
) -> WorkbookHeaders:
    """Read headers of an already inspected upload; blocks, run it in a thread.

    Defaults to row 1. The multi-row mode also returns the last row of each header and
    non-empty title/content rows in the scanned window.
    Raises ``FileArtifactError("chat_upload_unreadable")`` for any malformed child result
    and ``FileArtifactError("chat_upload_inspection_timeout")`` on timeout.
    """

    mode = "--multi-headers" if multi_row else "--headers"
    required_keys = {"name", "cells", "header_row_end"} if multi_row else {"name", "cells"}
    allowed_keys = required_keys | (
        {"sample_rows", "sample_rows_truncated"} if multi_row else set()
    )
    try:
        stdout = _run_child([mode, str(path)], timeout)
        if len(stdout) > _MAX_HEADER_OUTPUT_BYTES:
            raise ValueError
        output = json.loads(stdout.decode("utf-8"))
        if (
            not isinstance(output, dict)
            or output.get("result") != "ok"
            or set(output) != {"result", "headers", "objects"}
            or type(output["objects"]) is not bool
            or not isinstance(output["headers"], list)
            or len(output["headers"]) > _MAX_SHEETS
        ):
            raise ValueError
        headers: dict[str, tuple[str, ...]] = {}
        header_row_ends: dict[str, int] = {}
        sample_rows: dict[str, tuple[SheetSampleRow, ...]] = {}
        sample_rows_truncated: dict[str, bool] = {}
        for item in output["headers"]:
            if (
                not isinstance(item, dict)
                or not required_keys <= set(item) <= allowed_keys
            ):
                raise ValueError
            name, cells = item["name"], item["cells"]
            if (
                type(name) is not str
                or not 0 < len(name) <= _MAX_SHEET_NAME
                or name in headers
                or not isinstance(cells, list)
                or len(cells) > _HEADER_COLUMNS
                or any(
                    type(cell) is not str or len(cell) > _HEADER_CELL_CHARACTERS
                    for cell in cells
                )
            ):
                raise ValueError
            headers[name] = tuple(cells)
            if multi_row:
                end = item["header_row_end"]
                if type(end) is not int or not 1 <= end <= _HEADER_SCAN_ROWS:
                    raise ValueError
                header_row_ends[name] = end
                if "sample_rows" in item:
                    sample_rows[name] = _parse_sample_rows(item["sample_rows"])
                if "sample_rows_truncated" in item:
                    trunc = item["sample_rows_truncated"]
                    if type(trunc) is not bool:
                        raise ValueError
                    sample_rows_truncated[name] = trunc
    except subprocess.TimeoutExpired:
        raise FileArtifactError("chat_upload_inspection_timeout") from None
    except (ValueError, TypeError):
        raise FileArtifactError("chat_upload_unreadable") from None
    return WorkbookHeaders(
        headers=headers,
        unsupported_objects=output["objects"],
        header_row_ends=header_row_ends,
        sample_rows=sample_rows,
        sample_rows_truncated=sample_rows_truncated,
    )


def read_workbook_multi_headers(
    path: Path, timeout: float = INSPECTION_TIMEOUT_SECONDS
) -> WorkbookHeaders:
    return read_workbook_headers(path, timeout=timeout, multi_row=True)


__all__ = (
    "INSPECTION_TIMEOUT_SECONDS", "inspect_workbook", "read_workbook_headers",
    "read_workbook_multi_headers",
)
