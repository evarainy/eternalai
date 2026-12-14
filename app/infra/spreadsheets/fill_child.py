"""Sheet fill child: two passes over one confirmed upload (P2-SHEET-FILL-001).

Runs as ``python -I fill_child.py`` with a minimal environment and imports only the
standard library and openpyxl (never the ``app`` package). stdin carries a 4-byte
big-endian JSON length, the JSON command, then the original workbook bytes; stdout
carries a 4-byte JSON length, the JSON result, then (``fill`` only) the result workbook.
Nothing touches the disk and nothing is printed besides the protocol; stderr is dropped
by the parent.

* ``extract``: checks the bytes against the plan digest and returns, per mapping and row,
  the lookup key text (empty for append) and whether each target cell is blank.
* ``fill``: checks the digest again, writes each text into a still blank target cell as a
  string (``data_type='s'``, so "=..." never becomes a formula), shades marks, saves to
  memory, reopens the result read-only and verifies every written cell (value and string
  type) and every non-blank target cell (value and type unchanged).

Writable blank cells have ``value is None or value == ""`` and are outside merged ranges.
Results are closed codes only, never cell text.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import sys
import warnings
import zipfile
from copy import copy
from datetime import UTC, date, datetime, time, timedelta
from io import BytesIO
from typing import Any

MAX_KEY_CHARACTERS = 2048
MAX_CELL_CHARACTERS = 32767
MARK_COLOR = "FFFFF2CC"
_HEADER = struct.Struct(">I")
_PLAIN = (str, int, float, bool, datetime, date, time, timedelta, type(None))
_NUMERIC_CELL = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+)?$")
# Same object rule as inspect_child --headers (VML comment drawings are kept by openpyxl).
_UNSUPPORTED_OBJECT_PREFIXES = (
    "xl/drawings/",
    "xl/charts/",
    "xl/pivottables/",
    "xl/pivotcache/",
    "xl/media/",
    "xl/ctrlprops/",
)


class Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _column_index(letters: str) -> int:
    if not (1 <= len(letters) <= 2 and letters.isascii() and letters.isupper()):
        raise Refused("invalid")
    index = 0
    for character in letters:
        index = index * 26 + (ord(character) - ord("A") + 1)
    return index


def _unsupported_objects(content: bytes) -> bool:
    with zipfile.ZipFile(BytesIO(content)) as archive:
        for name in archive.namelist():
            lowered = name.lower()
            if lowered.startswith(_UNSUPPORTED_OBJECT_PREFIXES) and not (
                lowered.startswith("xl/drawings/")
                and (lowered.endswith(".vml") or lowered.endswith(".vml.rels"))
            ):
                return True
    return False


def _peek(sheet: Any, row: int, column: int) -> Any:
    """The stored cell without creating one; None when the cell does not exist."""

    return sheet._cells.get((row, column))


def _is_merged(cell: Any) -> bool:
    from openpyxl.cell.cell import MergedCell  # type: ignore[import-untyped]

    return isinstance(cell, MergedCell)


def _blank(cell: Any, *, merge_anchor: bool = False) -> bool:
    if merge_anchor:
        return False
    if cell is None:
        return True
    if _is_merged(cell):
        return False
    return cell.value is None or cell.value == ""


def _snapshot(value: Any, data_type: str) -> tuple[str, Any]:
    return data_type, value if isinstance(value, _PLAIN) else type(value).__name__


def _text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def normalize_text(text: str) -> str:
    """What a worksheet string can hold: no XML-illegal controls, "\\n" line ends."""

    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    normalized: str = ILLEGAL_CHARACTERS_RE.sub(
        "", text.replace("\r\n", "\n").replace("\r", "\n")
    )
    return normalized


def _load(command: dict[str, Any], content: bytes) -> Any:
    if hashlib.sha256(content).hexdigest() != command["sha256"]:
        raise Refused("source_changed")
    if _unsupported_objects(content):
        raise Refused("fidelity")
    from openpyxl import load_workbook  # type: ignore[import-untyped]

    return load_workbook(BytesIO(content), data_only=False)


def _parse_numeric(text: str) -> int | float | None:
    """Convert plain finite numbers (<= 15 digits, no leading zero) to numeric cell values."""

    if _NUMERIC_CELL.fullmatch(text) is None:
        return None
    digits = text.lstrip("-").replace(".", "")
    if len(digits) > 15:
        return None
    if "." in text:
        number = float(text)
        if not math.isfinite(number):
            return None
        return 0.0 if number == 0 else number
    int_val = int(text)
    return 0 if int_val == 0 else int_val


def _cell_style(cell: Any) -> dict[str, Any] | None:
    if cell is None or not getattr(cell, "has_style", False):
        return None
    return {
        "font": copy(cell.font),
        "border": copy(cell.border),
        "fill": copy(cell.fill),
        "alignment": copy(cell.alignment),
        "number_format": cell.number_format,
    }


def _apply_style(cell: Any, style: dict[str, Any] | None) -> None:
    if style is None:
        return
    cell.font = copy(style["font"])
    cell.border = copy(style["border"])
    cell.fill = copy(style["fill"])
    cell.alignment = copy(style["alignment"])
    cell.number_format = style["number_format"]


def _mappings(command: dict[str, Any], workbook: Any) -> list[dict[str, Any]]:
    mappings: list[dict[str, Any]] = []
    for item in command["mappings"]:
        sheet_name = item["sheet"]
        if sheet_name not in workbook.sheetnames:
            raise Refused("source_changed")
        sheet = workbook[sheet_name]
        if not hasattr(sheet, "_cells"):
            raise Refused("source_changed")
        first, last = int(item["first_row"]), int(item["last_row"])
        if not 2 <= first <= last:
            raise Refused("invalid")
        key_column = item.get("key_column")
        seq_column = item.get("seq_column")
        replace_existing = bool(item.get("replace_existing", False))
        footer_row_raw = item.get("footer_row")
        footer_row = int(footer_row_raw) if footer_row_raw is not None else None
        if footer_row is not None and not first <= footer_row <= max(sheet.max_row or 0, first):
            raise Refused("invalid")
        columns = [_column_index(column) for column in item["columns"]]
        seq_index = _column_index(seq_column) if seq_column is not None else None
        all_columns = [*columns, seq_index] if seq_index is not None else list(columns)
        mappings.append(
            {
                "sheet": sheet,
                "name": sheet_name,
                "first": first,
                "last": last,
                "key": _column_index(key_column) if key_column is not None else None,
                "seq": seq_index,
                "columns": columns,
                "all_columns": all_columns,
                "replace_existing": replace_existing,
                "footer_row": footer_row,
                "merge_anchors": {(r.min_row, r.min_col) for r in sheet.merged_cells.ranges},
            }
        )
    return mappings


def _validate_relocation_merges(
    sheet: Any, first: int, last: int, footer_row: int | None
) -> None:
    """Refuse merged ranges that straddle the footer split or lie in replaced data rows."""

    for merged in sheet.merged_cells.ranges:
        if footer_row is not None:
            if first <= merged.max_row and merged.min_row < footer_row:
                raise Refused("append_nonempty")
        elif merged.min_row <= last and merged.max_row >= first:
            raise Refused("append_nonempty")


def _check_gap_blank(
    sheet: Any, last: int, footer_row: int | None, merge_anchors: set[tuple[int, int]]
) -> None:
    """Refuse shrinking a footer upward over non-blank content outside [first, last]."""

    if footer_row is None or last >= footer_row - 1:
        return
    for (row_index, column), cell in sheet._cells.items():
        if last < row_index < footer_row and not _blank(
            cell, merge_anchor=(row_index, column) in merge_anchors
        ):
            raise Refused("append_nonempty")


def extract(command: dict[str, Any], content: bytes) -> dict[str, Any]:
    workbook = _load(command, content)
    result: list[dict[str, Any]] = []
    for mapping in _mappings(command, workbook):
        sheet = mapping["sheet"]
        merge_anchors = mapping["merge_anchors"]
        replace_existing = mapping["replace_existing"]
        footer_row = mapping["footer_row"]
        if mapping["key"] is None:
            if replace_existing or footer_row is not None:
                _validate_relocation_merges(sheet, mapping["first"], mapping["last"], footer_row)
                _check_gap_blank(sheet, mapping["last"], footer_row, merge_anchors)
            if not replace_existing:
                limit = footer_row - 1 if footer_row is not None else mapping["last"]
                for (row_index, column), cell in sheet._cells.items():
                    if mapping["first"] <= row_index <= limit and not _blank(
                        cell, merge_anchor=(row_index, column) in merge_anchors
                    ):
                        raise Refused("append_nonempty")
        rows: list[dict[str, Any]] = []
        for row in range(mapping["first"], mapping["last"] + 1):
            if mapping["key"] is None and (
                replace_existing or (footer_row is not None and row >= footer_row)
            ):
                rows.append(
                    {
                        "row": row,
                        "key": "",
                        "key_too_long": False,
                        "blank": [True] * len(mapping["columns"]),
                    }
                )
                continue
            key_cell = _peek(sheet, row, mapping["key"]) if mapping["key"] is not None else None
            key = "" if key_cell is None or _is_merged(key_cell) else _text(key_cell.value)
            key_too_long = len(key) > MAX_KEY_CHARACTERS and bool(key.strip())
            rows.append(
                {
                    "row": row,
                    "key": key[:MAX_KEY_CHARACTERS],
                    "key_too_long": key_too_long,
                    "blank": [
                        _blank(
                            _peek(sheet, row, column), merge_anchor=(row, column) in merge_anchors
                        )
                        for column in mapping["columns"]
                    ],
                }
            )
        result.append({"sheet": mapping["name"], "rows": rows})
    return {"result": "ok", "mappings": result}


def _save_in_memory(workbook: Any) -> bytes:
    """``Workbook.save`` without touching the disk.

    openpyxl 3.1.5 ``ExcelWriter.write_worksheet`` serialises each sheet into a
    ``NamedTemporaryFile(delete=False)`` and zips it from the path; a killed child would
    leave that file behind. ``WorksheetWriter`` accepts a ``BytesIO`` target, so the sheet
    XML and the ZIP archive both stay in memory here.
    """

    from openpyxl.drawing.spreadsheet_drawing import (  # type: ignore[import-untyped]
        SpreadsheetDrawing,
    )
    from openpyxl.worksheet._writer import WorksheetWriter  # type: ignore[import-untyped]
    from openpyxl.writer.excel import ExcelWriter  # type: ignore[import-untyped]

    class MemoryExcelWriter(ExcelWriter):  # type: ignore[misc]
        def write_worksheet(self, ws: Any) -> None:
            # Same steps as ExcelWriter.write_worksheet (non write-only branch).
            ws._drawing = SpreadsheetDrawing()
            ws._drawing.charts = ws._charts
            ws._drawing.images = ws._images
            writer = WorksheetWriter(ws, out=BytesIO())
            writer.write()
            ws._rels = writer._rels
            self._archive.writestr(ws.path[1:], writer.read())
            self.manifest.append(ws)

    output = BytesIO()
    workbook.properties.modified = datetime.now(UTC).replace(tzinfo=None)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        MemoryExcelWriter(workbook, archive).write_data()
    return output.getvalue()


def _prepare_append_layout(
    mapping: dict[str, Any], footer_write_cols: set[int]
) -> None:
    """Safely clear example rows, clone template row styles, and relocate a footer block.

    Never calls ``worksheet.insert_rows``: merges are unmerged first, footer rows are
    snapshotted and relocated explicitly, and shifted merges are re-applied cleanly.
    """

    sheet = mapping["sheet"]
    first, last = mapping["first"], mapping["last"]
    footer_row = mapping["footer_row"]
    replace_existing = mapping["replace_existing"]
    if not replace_existing and footer_row is None:
        return
    _validate_relocation_merges(sheet, first, last, footer_row)
    _check_gap_blank(sheet, last, footer_row, mapping["merge_anchors"])
    orig_max_row = sheet.max_row or first
    style_cols = max(sheet.max_column or 0, max(mapping["all_columns"]))

    template_styles = {
        col: _cell_style(_peek(sheet, first, col)) for col in range(1, style_cols + 1)
    }
    template_height = sheet.row_dimensions[first].height

    footer_merges: list[tuple[int, int, int, int]] = []
    footer_rows: list[tuple[int, Any, list[tuple[int, Any, str, dict[str, Any] | None]]]] = []
    if footer_row is not None:
        to_unmerge = [r for r in list(sheet.merged_cells.ranges) if r.min_row >= footer_row]
        for merged in to_unmerge:
            footer_merges.append(
                (merged.min_row, merged.min_col, merged.max_row, merged.max_col)
            )
            sheet.unmerge_cells(str(merged))
        for row_idx in range(footer_row, orig_max_row + 1):
            row_height = sheet.row_dimensions[row_idx].height
            saved_cells: list[tuple[int, Any, str, dict[str, Any] | None]] = []
            for col in range(1, style_cols + 1):
                cell = _peek(sheet, row_idx, col)
                if cell is not None and not _is_merged(cell):
                    saved_cells.append((col, cell.value, cell.data_type, _cell_style(cell)))
            footer_rows.append((row_idx, row_height, saved_cells))
        for row_idx in range(footer_row, orig_max_row + 1):
            for col in range(1, style_cols + 1):
                sheet._cells.pop((row_idx, col), None)
            sheet.row_dimensions[row_idx].height = None

    if replace_existing:
        for row_idx in range(first, last + 1):
            for col in range(1, style_cols + 1):
                cell = _peek(sheet, row_idx, col)
                if cell is not None and not _is_merged(cell):
                    cell.value = None
        for row_idx in range(first, last + 1):
            if template_height is not None:
                sheet.row_dimensions[row_idx].height = template_height
            for col in range(1, style_cols + 1):
                style = template_styles[col]
                if style is not None:
                    _apply_style(sheet.cell(row=row_idx, column=col), style)
    elif footer_row is not None and last >= footer_row:
        for row_idx in range(footer_row, last + 1):
            if template_height is not None:
                sheet.row_dimensions[row_idx].height = template_height
            for col in range(1, style_cols + 1):
                style = template_styles[col]
                if style is not None:
                    _apply_style(sheet.cell(row=row_idx, column=col), style)

    if footer_row is not None:
        delta = (last + 1) - footer_row
        footer_merge_cols = {
            col
            for min_r, min_c, max_r, max_c in footer_merges
            if min_r <= footer_row <= max_r
            for col in range(min_c, max_c + 1)
        }
        for orig_row, row_height, saved_cells in footer_rows:
            dest_row = orig_row + delta
            if row_height is not None:
                sheet.row_dimensions[dest_row].height = row_height
            for col, value, data_type, style in saved_cells:
                dest_cell = sheet.cell(row=dest_row, column=col)
                is_stale_formula = (
                    orig_row == footer_row
                    and col not in footer_merge_cols
                    and data_type == "f"
                )
                is_stale_total = (
                    orig_row == footer_row
                    and col in footer_write_cols
                    and col not in footer_merge_cols
                    and (
                        (isinstance(value, (int, float)) and not isinstance(value, bool))
                        or (
                            isinstance(value, str)
                            and _parse_numeric(value.strip()) is not None
                        )
                    )
                )
                if value is not None and not (is_stale_formula or is_stale_total):
                    dest_cell.value = value
                    if data_type == "s" and isinstance(value, str):
                        dest_cell.data_type = "s"
                _apply_style(dest_cell, style)
        for min_r, min_c, max_r, max_c in footer_merges:
            sheet.merge_cells(
                start_row=min_r + delta,
                start_column=min_c,
                end_row=max_r + delta,
                end_column=max_c,
            )
        new_bottom = orig_max_row + delta
        if new_bottom < orig_max_row:
            for row_idx in range(new_bottom + 1, orig_max_row + 1):
                sheet.row_dimensions[row_idx].height = None
                for col in range(1, style_cols + 1):
                    sheet._cells.pop((row_idx, col), None)

    mapping["merge_anchors"] = {(r.min_row, r.min_col) for r in sheet.merged_cells.ranges}


def fill(command: dict[str, Any], content: bytes) -> tuple[dict[str, Any], bytes]:
    from openpyxl import load_workbook
    from openpyxl.styles import PatternFill  # type: ignore[import-untyped]

    workbook = _load(command, content)
    mappings = _mappings(command, workbook)
    by_sheet = {mapping["name"]: mapping for mapping in mappings}

    footer_writes_by_sheet: dict[str, set[int]] = {}
    for write in command["writes"]:
        if write.get("footer"):
            footer_writes_by_sheet.setdefault(write["sheet"], set()).add(
                _column_index(write["column"])
            )
    for mapping in mappings:
        if mapping["key"] is None:
            _prepare_append_layout(
                mapping, footer_writes_by_sheet.get(mapping["name"], set())
            )

    # Non-blank target cells must survive unchanged (value and type).
    kept: dict[tuple[str, int, int], tuple[str, Any]] = {}
    for mapping in mappings:
        if mapping["replace_existing"] and mapping["key"] is None:
            continue
        sheet = mapping["sheet"]
        for row in range(mapping["first"], mapping["last"] + 1):
            for column in mapping["all_columns"]:
                cell = _peek(sheet, row, column)
                if not _blank(cell):
                    kept[(mapping["name"], row, column)] = _snapshot(cell.value, cell.data_type)

    mark_fill = PatternFill(fill_type="solid", start_color=MARK_COLOR, end_color=MARK_COLOR)
    written: dict[tuple[str, int, int], tuple[Any, str]] = {}
    skipped: list[int] = []
    for index, write in enumerate(command["writes"]):
        target = by_sheet.get(write["sheet"])
        row, column = int(write["row"]), _column_index(write["column"])
        is_footer = bool(write.get("footer", False))
        if target is None or type(write["mark"]) is not bool:
            raise Refused("invalid")
        if is_footer:
            valid_row = target["footer_row"] is not None and row == target["last"] + 1
            valid_col = column in target["columns"]
        else:
            valid_row = target["first"] <= row <= target["last"]
            valid_col = column in target["all_columns"]
        if not valid_row or not valid_col or (write["sheet"], row, column) in written:
            raise Refused("invalid")
        text = normalize_text(write["text"])
        if not text or len(text) > MAX_CELL_CHARACTERS:
            raise Refused("invalid")
        sheet = target["sheet"]
        if not _blank(
            _peek(sheet, row, column), merge_anchor=(row, column) in target["merge_anchors"]
        ):
            skipped.append(index)
            continue
        cell = sheet.cell(row=row, column=column)
        numeric_value = (
            _parse_numeric(text)
            if not write["mark"] and write.get("numeric", True)
            else None
        )
        if numeric_value is not None:
            cell.value = numeric_value
            written[(write["sheet"], row, column)] = (numeric_value, "n")
        else:
            cell.value = text
            # openpyxl infers "f" for "=..." and "e" for error literals; force a plain string.
            cell.data_type = "s"
            written[(write["sheet"], row, column)] = (text, "s")
        if write["mark"]:
            cell.fill = mark_fill

    result = _save_in_memory(workbook)

    reopened = load_workbook(BytesIO(result), read_only=True, data_only=False)
    checked = 0
    try:
        for mapping in mappings:
            columns = mapping["all_columns"]
            low, high = min(columns), max(columns)
            max_verify_row = (
                mapping["last"] + 1 if mapping["footer_row"] is not None else mapping["last"]
            )
            for row_index, cells in enumerate(
                reopened[mapping["name"]].iter_rows(
                    min_row=mapping["first"], max_row=max_verify_row,
                    min_col=low, max_col=high,
                ),
                start=mapping["first"],
            ):
                for column in columns:
                    cell = cells[column - low]
                    key = (mapping["name"], row_index, column)
                    if key in written:
                        expected_val, expected_type = written[key]
                        if cell.value != expected_val or cell.data_type != expected_type:
                            raise Refused("verify_failed")
                        checked += 1
                    elif key in kept:
                        if _snapshot(cell.value, cell.data_type) != kept[key]:
                            raise Refused("verify_failed")
    finally:
        reopened.close()
    if checked != len(written):
        raise Refused("verify_failed")
    return {"result": "ok", "written": len(written), "skipped": skipped}, result


def _read_input() -> tuple[dict[str, Any], bytes]:
    data = sys.stdin.buffer.read()
    (length,) = _HEADER.unpack_from(data)
    command = json.loads(data[_HEADER.size:_HEADER.size + length].decode("utf-8"))
    if not isinstance(command, dict):
        raise Refused("invalid")
    return command, data[_HEADER.size + length:]


def _write_output(result: dict[str, Any], content: bytes = b"") -> None:
    encoded = json.dumps(result, ensure_ascii=True).encode("ascii")
    sys.stdout.buffer.write(_HEADER.pack(len(encoded)) + encoded + content)
    sys.stdout.buffer.flush()


def main() -> int:
    warnings.simplefilter("ignore")
    try:
        command, content = _read_input()
        mode = command.get("mode")
        if mode == "extract":
            _write_output(extract(command, content))
        elif mode == "fill":
            _write_output(*fill(command, content))
        else:
            raise Refused("invalid")
    except Refused as refused:
        _write_output({"result": refused.code})
    except Exception:
        # Malformed package or XML, openpyxl failures, bad commands: never their text.
        _write_output({"result": "unreadable"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
