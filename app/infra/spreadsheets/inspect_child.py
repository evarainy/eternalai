"""xlsx inspection child (FOUNDATION_PLAN §3.4 steps 1-4).

Runs as ``python -I inspect_child.py <path>`` with a minimal environment. It imports only
the standard library, defusedxml and openpyxl (never the ``app`` package) and writes one
ASCII JSON object to stdout: ``{"result": "ok", "sheets": [...]}`` or
``{"result": "<chat_upload_* code>"}``. openpyxl 3.1.5 switches its ``fromstring`` and
``iterparse`` to defusedxml when defusedxml is installed.

``python -I inspect_child.py --headers <path>`` reads an already inspected upload: row 1
of every worksheet (first 100 columns, each text cut to 64 characters plus "…") and
whether the package holds DrawingML, charts, pivots or media that an openpyxl round trip
would drop: ``{"result": "ok", "headers": [{"name", "cells"}], "objects": bool}``.
``python -I inspect_child.py --multi-headers <path>`` also detects merged headers and
includes a ``header_row_end`` for each worksheet.
"""

from __future__ import annotations

import json
import posixpath
import sys
import zipfile
from typing import Any
from xml.etree.ElementTree import Element

import defusedxml.ElementTree as SafeET  # type: ignore[import-untyped]

MAX_ENTRIES = 2000
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_ENTRY_BYTES = 50 * 1024 * 1024
MAX_RATIO = 1000
MAX_SHEETS = 64
READ_CHUNK = 64 * 1024
_CFB_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ENCRYPTED_STREAM = "EncryptedPackage".encode("utf-16-le")
_MAIN = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
_CT_NS = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_OFFICE_DOCUMENT = "/officeDocument"
_HYPERLINK = "/hyperlink"
_REQUIRED = ("[Content_Types].xml", "_rels/.rels", "xl/workbook.xml")
_FORBIDDEN_PREFIXES = ("xl/externallinks/", "xl/embeddings/", "xl/activex/", "customui/")
_FORBIDDEN_NAMES = ("xl/connections.xml",)
# A part is forbidden for what it declares to be, wherever in the package it is stored.
# Relationship types are compared by last segment: Transitional and Strict differ in the prefix.
_FORBIDDEN_RELATIONSHIPS = frozenset(
    {
        "oleobject",
        "package",
        "externallink",
        "externallinklong",
        "externallinkpath",
        "xlexternallinkpath",
        "xlpathmissing",
        "xlstartup",
        "xlalternatestartup",
        "xllibrary",
        "control",
        "ctrlprop",
        "activexcontrol",
        "activexcontrolbinary",
        "vbaproject",
        "vbaprojectsignature",
        "xlmacrosheet",
        "xlintlmacrosheet",
        "connections",
        "extensibility",
    }
)
_FORBIDDEN_TYPE_MARKERS = (
    "macroenabled",
    "macrosheet",
    "vbaproject",
    "oleobject",
    "activex",
    "externallink",
    "controlproperties",
    "spreadsheetml.connections",
    "customui",
)
# Whole documents embedded as package parts; the workbook's own main type is a different value.
_FORBIDDEN_TYPES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.ms-excel",
        "application/msword",
        "application/vnd.ms-powerpoint",
    }
)


class Rejected(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _check_container(path: str) -> None:
    with open(path, "rb") as handle:
        head = handle.read(len(_CFB_MAGIC))
        if head != _CFB_MAGIC:
            return
        # Password-protected OOXML is an OLE compound file carrying EncryptedPackage;
        # any other compound file (.xls, .et, .doc) is simply the wrong type.
        if _ENCRYPTED_STREAM in handle.read():
            raise Rejected("chat_upload_encrypted")
    raise Rejected("chat_upload_type_invalid")


def _check_entries(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    infos = archive.infolist()
    if len(infos) > MAX_ENTRIES:
        raise Rejected("chat_upload_zip_limit")
    entries: dict[str, zipfile.ZipInfo] = {}
    declared_total = 0
    for info in infos:
        name = info.filename
        if info.flag_bits & 0x1:
            raise Rejected("chat_upload_encrypted")
        if (
            "\\" in name
            or name.startswith("/")
            or ".." in name.split("/")
            or (len(name) > 1 and name[1] == ":")
            or name in entries
        ):
            raise Rejected("chat_upload_unreadable")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Rejected("chat_upload_unreadable")
        declared_total += info.file_size
        if info.file_size > MAX_ENTRY_BYTES or declared_total > MAX_TOTAL_BYTES:
            raise Rejected("chat_upload_zip_limit")
        if info.file_size > MAX_RATIO * max(info.compress_size, 1):
            raise Rejected("chat_upload_zip_limit")
        entries[name] = info
    for required in _REQUIRED:
        if required not in entries:
            raise Rejected("chat_upload_type_invalid")
    for name in entries:
        lowered = name.lower()
        if (
            "vbaproject" in lowered
            or "customui" in lowered
            or lowered.startswith(_FORBIDDEN_PREFIXES)
            or lowered in _FORBIDDEN_NAMES
        ):
            raise Rejected("chat_upload_macro_or_external")
    return entries


def _inflate_all(archive: zipfile.ZipFile, entries: dict[str, zipfile.ZipInfo]) -> None:
    """Count what actually inflates, independent of the declared sizes (and check CRCs)."""

    total = 0
    for info in entries.values():
        produced = 0
        with archive.open(info) as member:
            while chunk := member.read(READ_CHUNK):
                produced += len(chunk)
                total += len(chunk)
                if produced > MAX_ENTRY_BYTES or total > MAX_TOTAL_BYTES:
                    raise Rejected("chat_upload_zip_limit")
                if produced > MAX_RATIO * max(info.compress_size, 1):
                    raise Rejected("chat_upload_zip_limit")


def _parse(archive: zipfile.ZipFile, name: str) -> Any:
    with archive.open(name) as member:
        return SafeET.parse(member, forbid_dtd=True).getroot()


def _part_name(base_dir: str, target: str) -> str:
    joined = target.lstrip("/") if target.startswith("/") else posixpath.join(base_dir, target)
    return posixpath.normpath(joined)


def _check_parts(archive: zipfile.ZipFile, entries: dict[str, zipfile.ZipInfo]) -> None:
    overrides: dict[str, str] = {}
    defaults: dict[str, str] = {}
    for element in _parse(archive, "[Content_Types].xml"):
        content_type = element.get("ContentType", "")
        lowered = content_type.strip().lower()
        if lowered in _FORBIDDEN_TYPES or any(
            marker in lowered for marker in _FORBIDDEN_TYPE_MARKERS
        ):
            raise Rejected("chat_upload_macro_or_external")
        if element.tag == _CT_NS + "Override":
            overrides[element.get("PartName", "").lstrip("/")] = content_type
        elif element.tag == _CT_NS + "Default":
            defaults[element.get("Extension", "").lower()] = content_type

    main_part = None
    for rels_name in [name for name in entries if name.lower().endswith(".rels")]:
        # "xl/_rels/workbook.xml.rels" describes targets relative to "xl".
        source_dir = posixpath.dirname(posixpath.dirname(rels_name))
        for relationship in _parse(archive, rels_name).iter(_REL_NS + "Relationship"):
            kind = relationship.get("Type", "").strip()
            if kind.rstrip("/").rsplit("/", 1)[-1].lower() in _FORBIDDEN_RELATIONSHIPS:
                raise Rejected("chat_upload_macro_or_external")
            if relationship.get("TargetMode", "").strip().lower() == "external":
                if not kind.endswith(_HYPERLINK):
                    raise Rejected("chat_upload_macro_or_external")
                continue
            if rels_name == "_rels/.rels" and kind.endswith(_OFFICE_DOCUMENT):
                main_part = _part_name(source_dir, relationship.get("Target", ""))
    if main_part is None or main_part not in entries:
        raise Rejected("chat_upload_type_invalid")
    extension = posixpath.splitext(main_part)[1].lstrip(".").lower()
    if overrides.get(main_part, defaults.get(extension, "")) != _MAIN:
        raise Rejected("chat_upload_type_invalid")

    sheets = _parse(archive, main_part).find(_SHEET_NS + "sheets")
    if sheets is not None and len(sheets.findall(_SHEET_NS + "sheet")) > MAX_SHEETS:
        raise Rejected("chat_upload_zip_limit")


def _sheet_head_size(sheet: Any) -> None:
    """Read only the head of a sheet: <dimension> precedes <sheetData> when present.

    openpyxl's own lookup waits for the *end* of <sheetData> when <dimension> is missing,
    which parses the whole sheet; a missing size stays None here instead.
    """

    from openpyxl.utils.cell import range_boundaries  # type: ignore[import-untyped]

    source = sheet._get_source()
    try:
        for _event, element in SafeET.iterparse(source, events=("start",), forbid_dtd=True):
            if element.tag == _SHEET_NS + "dimension":
                (
                    sheet._min_column,
                    sheet._min_row,
                    sheet._max_column,
                    sheet._max_row,
                ) = range_boundaries(element.get("ref", ""))
                return
            if element.tag == _SHEET_NS + "sheetData":
                return
    finally:
        source.close()


def _read_sheets(path: str) -> list[dict[str, object]]:
    from openpyxl import load_workbook  # type: ignore[import-untyped]
    from openpyxl.reader import excel  # type: ignore[import-untyped]

    class HeadSizedWorksheet(excel.ReadOnlyWorksheet):  # type: ignore[misc]
        _get_size = _sheet_head_size

    # openpyxl 3.1.5 builds read-only sheets through this module-level name.
    excel.ReadOnlyWorksheet = HeadSizedWorksheet
    # A path would be checked by extension (".part" is refused); a file object is not.
    with open(path, "rb") as handle:
        workbook = load_workbook(handle, read_only=True, data_only=False)
        try:
            sheets: list[dict[str, object]] = []
            for name in workbook.sheetnames:
                sheet = workbook[name]
                # Read-only sheets report the stored <dimension>, None when it is absent;
                # chartsheets have no cells. Nothing is scanned to compute a size.
                sheets.append(
                    {
                        "name": name,
                        "max_row": getattr(sheet, "max_row", None),
                        "max_column": getattr(sheet, "max_column", None),
                    }
                )
        finally:
            workbook.close()
    if len(sheets) > MAX_SHEETS:
        raise Rejected("chat_upload_zip_limit")
    return sheets


HEADER_COLUMNS = 100
HEADER_CELL_CHARACTERS = 64
SAMPLE_CELL_CHARACTERS = 200
_HEADER_SCAN_ROWS = 10
_SAMPLE_SCAN_ROWS = 200
_MAX_SAMPLE_ROWS = 100
_MAX_WORKBOOK_SAMPLE_BYTES = 2 * 1024 * 1024
TRUNCATION_MARK = "…"
# Parts an openpyxl load/save would drop or rewrite. Legacy VML drawings only carry cell
# comments here (controls are refused at upload) and openpyxl rewrites those itself.
_UNSUPPORTED_OBJECT_PREFIXES = (
    "xl/drawings/",
    "xl/charts/",
    "xl/pivottables/",
    "xl/pivotcache/",
    "xl/media/",
    "xl/ctrlprops/",
)


def unsupported_objects(names: list[str]) -> bool:
    for name in names:
        lowered = name.lower()
        if lowered.startswith(_UNSUPPORTED_OBJECT_PREFIXES) and not (
            lowered.startswith("xl/drawings/")
            and (lowered.endswith(".vml") or lowered.endswith(".vml.rels"))
        ):
            return True
    return False


def cell_text(value: object) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _header_text(value: object) -> str:
    text = cell_text(value)
    if len(text) > HEADER_CELL_CHARACTERS:
        return text[:HEADER_CELL_CHARACTERS] + TRUNCATION_MARK
    return text


def _sample_text(value: object) -> str:
    text = cell_text(value)
    if len(text) > SAMPLE_CELL_CHARACTERS:
        return text[:SAMPLE_CELL_CHARACTERS] + TRUNCATION_MARK
    return text


def _header_merges(sheet: Any) -> set[tuple[int, int, int, int]]:
    from openpyxl.utils.cell import range_boundaries

    # Ranges use (first row, first column, last row, last column). Keep an overflow
    # row so the header scan can detect a merge it cannot follow within its window.
    merges: set[tuple[int, int, int, int]] = set()
    stack: list[Element] = []
    with sheet._get_source() as source:
        for event, element in SafeET.iterparse(source, events=("start", "end"), forbid_dtd=True):
            if event == "start":
                stack.append(element)
                continue
            stack.pop()
            if (
                element.tag == _SHEET_NS + "mergeCell"
                and len(stack) == 2 and stack[-1].tag == _SHEET_NS + "mergeCells"
            ):
                col, row, last_col, last_row = range_boundaries(element.get("ref", ""))
                if 1 <= row <= _HEADER_SCAN_ROWS and col <= HEADER_COLUMNS:
                    merges.add((row, col, min(last_row, _HEADER_SCAN_ROWS + 1), last_col))
            # Detach completed nodes so sheetData never retains a list of scanned rows.
            if stack:
                stack[-1].remove(element)
            element.clear()
    return merges


def _header_start(
    nonempty_columns: list[set[int]], merges: set[tuple[int, int, int, int]],
) -> int:
    nonempty = [(row, columns) for row, columns in enumerate(nonempty_columns) if columns]
    start = 1
    for (row, columns), (next_row, next_columns) in zip(nonempty[:2], nonempty[1:]):
        horizontal = [
            (col, last_col)
            for first_row, col, last_row, last_col in merges
            if first_row == row == last_row and col < last_col
        ]
        if len(horizontal) == 1:
            first_col, last_col = horizontal[0]
            if min(columns) < first_col or max(columns) > min(last_col, HEADER_COLUMNS):
                break
            if sum(first_col <= col <= last_col for col in next_columns) < 2:
                break
            start = next_row
            continue
        if not horizontal and len(columns) == 1 and len(next_columns) >= 2:
            start = next_row
            continue
        break
    return start


def _has_grouped_header(
    start: int, end: int, nonempty_columns: list[set[int]],
    merges: set[tuple[int, int, int, int]],
) -> bool:
    by_anchor = {
        (row, col): (last_row, last_col)
        for row, col, last_row, last_col in merges
        if start <= row <= end
    }
    unlocked: dict[int, list[tuple[int, int]]] = {start: [(1, HEADER_COLUMNS)]}
    has_group = False
    for row in range(start, end + 1):
        allowed = unlocked.get(row, [])
        for col in nonempty_columns[row]:
            parent_rights = [right for left, right in allowed if left <= col <= right]
            if len(parent_rights) != 1:
                return False
            merge = by_anchor.get((row, col))
            if merge is None:
                if row < end:
                    return False
                continue
            last_row, last_col = merge
            if last_col > parent_rights[0]:
                return False
            if last_row == end:
                continue
            if last_row >= end or col >= last_col:
                return False
            child_columns = range(col, last_col + 1)
            next_row = last_row + 1
            if sum(child in nonempty_columns[next_row] for child in child_columns) < 2:
                return False
            has_group = True
            unlocked.setdefault(next_row, []).append((col, last_col))
    return has_group


def _column_letter(index: int) -> str:
    letters: list[str] = []
    value = index
    while value > 0:
        value, remainder = divmod(value - 1, 26)
        letters.append(chr(ord("A") + remainder))
    return "".join(reversed(letters))


def _row_cells(raw: list[list[str]], row_index: int) -> dict[str, str]:
    return {
        _column_letter(col): _sample_text(raw[row_index][col])
        for col in range(1, HEADER_COLUMNS + 1)
        if raw[row_index][col].strip()
    }


def _sample_rows(
    raw: list[list[str]], header_start: int, header_end: int, *, beyond_scan: bool = False,
) -> tuple[list[dict[str, object]], bool]:
    """Return non-empty title/content rows in the scan window and whether rows were truncated."""

    samples: list[dict[str, object]] = []
    truncated = beyond_scan
    for row_index in range(1, min(header_start, len(raw))):
        row_cells = _row_cells(raw, row_index)
        if row_cells:
            samples.append({"row": row_index, "cells": row_cells})
    for row_index in range(header_end + 1, len(raw)):
        row_cells = _row_cells(raw, row_index)
        if not row_cells:
            continue
        if len(samples) >= _MAX_SAMPLE_ROWS:
            truncated = True
            break
        samples.append({"row": row_index, "cells": row_cells})
    # Keep the last non-empty row in the scanned window so footer rows (e.g. 合计) stay visible.
    last_nonempty = next(
        (
            row_index
            for row_index in range(len(raw) - 1, header_end, -1)
            if any(raw[row_index][col].strip() for col in range(1, HEADER_COLUMNS + 1))
        ),
        None,
    )
    if (
        last_nonempty is not None
        and samples
        and all(entry["row"] != last_nonempty for entry in samples)
    ):
        row_cells = _row_cells(raw, last_nonempty)
        if row_cells:
            samples[-1] = {"row": last_nonempty, "cells": row_cells}
            truncated = True
    return samples, truncated


def _multi_header(sheet: Any) -> tuple[list[str], int, list[dict[str, object]], bool]:
    merges = _header_merges(sheet)
    raw = [[""] * (HEADER_COLUMNS + 1) for _ in range(_SAMPLE_SCAN_ROWS + 1)]
    nonempty_columns: list[set[int]] = [set() for _ in range(_HEADER_SCAN_ROWS + 1)]
    # A stored dimension can omit populated cells to the right of the header window.
    sheet.reset_dimensions()
    rows = sheet.iter_rows(
        min_row=1, max_row=_SAMPLE_SCAN_ROWS + 1, min_col=1, values_only=True,
    )
    beyond_scan = False
    for index, row in enumerate(rows, start=1):
        if index > _SAMPLE_SCAN_ROWS:
            beyond_scan = True
            break
        for col, value in enumerate(row, start=1):
            text = cell_text(value)
            if col <= HEADER_COLUMNS:
                raw[index][col] = text
            if index <= _HEADER_SCAN_ROWS and text.strip():
                nonempty_columns[index].add(col)

    first_row = [_header_text(text) for text in raw[1][1:]]
    start = end = _header_start(nonempty_columns, merges)
    while True:
        extended = end
        for row, col, last_row, _ in merges:
            if not start <= row <= end < last_row:
                continue
            if last_row > _HEADER_SCAN_ROWS:
                s_rows, s_trunc = _sample_rows(raw, 1, 1, beyond_scan=beyond_scan)
                return first_row, 1, s_rows, s_trunc
            # A blank merged anchor supplies no header text for the rows below.
            if col in nonempty_columns[row]:
                extended = max(extended, last_row)
        if extended == end:
            break
        end = extended
    if end == start:
        if start > 1:
            header_row = [_header_text(text) for text in raw[start][1:]]
            s_rows, s_trunc = _sample_rows(raw, start, start, beyond_scan=beyond_scan)
            return header_row, start, s_rows, s_trunc
        s_rows, s_trunc = _sample_rows(raw, 1, 1, beyond_scan=beyond_scan)
        return first_row, 1, s_rows, s_trunc
    if not _has_grouped_header(start, end, nonempty_columns, merges):
        s_rows, s_trunc = _sample_rows(raw, 1, 1, beyond_scan=beyond_scan)
        return first_row, 1, s_rows, s_trunc

    expanded = [row.copy() for row in raw[: _HEADER_SCAN_ROWS + 1]]
    for row, col, last_row, last_col in merges:
        if start <= row <= end:
            right = min(last_col, HEADER_COLUMNS)
            values = [raw[row][col]] * (right - col + 1)
            for index in range(row, min(last_row, end) + 1):
                expanded[index][col:right + 1] = values

    cells: list[str] = []
    for col in range(1, HEADER_COLUMNS + 1):
        parts: list[str] = []
        for row in range(start, end + 1):
            value = expanded[row][col]
            if value.strip() and (not parts or parts[-1] != value):
                parts.append(value)
        cells.append(_header_text("/".join(parts)))
    s_rows, s_trunc = _sample_rows(raw, start, end, beyond_scan=beyond_scan)
    return cells, end, s_rows, s_trunc


def read_headers(path: str, *, multi_row_headers: bool = False) -> dict[str, object]:
    from openpyxl import load_workbook
    from openpyxl.reader import excel

    class HeadSizedWorksheet(excel.ReadOnlyWorksheet):  # type: ignore[misc]
        _get_size = _sheet_head_size

    excel.ReadOnlyWorksheet = HeadSizedWorksheet
    try:
        with zipfile.ZipFile(path) as archive:
            objects = unsupported_objects(archive.namelist())
        headers: list[dict[str, object]] = []
        with open(path, "rb") as handle:
            workbook = load_workbook(handle, read_only=True, data_only=False)
            try:
                sample_bytes_left = _MAX_WORKBOOK_SAMPLE_BYTES
                for name in workbook.sheetnames[:MAX_SHEETS]:
                    sheet = workbook[name]
                    cells: list[str] = []
                    header_end = 1
                    samples: list[dict[str, object]] = []
                    samples_truncated = False
                    if multi_row_headers:
                        if hasattr(sheet, "_get_source"):
                            cells, header_end, samples, samples_truncated = _multi_header(sheet)
                    elif hasattr(sheet, "iter_rows"):
                        for row in sheet.iter_rows(
                            min_row=1, max_row=1, min_col=1, max_col=HEADER_COLUMNS,
                            values_only=True,
                        ):
                            cells = [_header_text(value) for value in row]
                    while cells and not cells[-1].strip():
                        cells.pop()
                    header: dict[str, object] = {"name": name, "cells": cells}
                    if multi_row_headers:
                        header["header_row_end"] = header_end
                        if samples:
                            fitted: list[dict[str, object]] = []
                            if sample_bytes_left > 0:
                                tail = samples[-1] if len(samples) > 1 else None
                                tail_size = (
                                    len(json.dumps(tail, ensure_ascii=False).encode("utf-8"))
                                    if tail is not None else 0
                                )
                                for idx, entry in enumerate(samples):
                                    size = len(
                                        json.dumps(entry, ensure_ascii=False).encode("utf-8")
                                    )
                                    reserve = (
                                        tail_size
                                        if tail is not None and idx < len(samples) - 1
                                        else 0
                                    )
                                    if size + reserve <= sample_bytes_left:
                                        fitted.append(entry)
                                        sample_bytes_left -= size
                                    elif (
                                        tail is not None
                                        and tail not in fitted
                                        and tail_size <= sample_bytes_left
                                    ):
                                        fitted.append(tail)
                                        sample_bytes_left -= tail_size
                                        break
                                    else:
                                        break
                            if len(fitted) < len(samples):
                                samples_truncated = True
                            if fitted:
                                header["sample_rows"] = fitted
                        if samples_truncated:
                            header["sample_rows_truncated"] = True
                    headers.append(header)
            finally:
                workbook.close()
        return {"result": "ok", "headers": headers, "objects": objects}
    except Exception:
        return {"result": "chat_upload_unreadable"}


def inspect(path: str) -> dict[str, object]:
    try:
        _check_container(path)
        with zipfile.ZipFile(path) as archive:
            entries = _check_entries(archive)
            _check_parts(archive, entries)
            _inflate_all(archive, entries)
        return {"result": "ok", "sheets": _read_sheets(path)}
    except Rejected as rejected:
        return {"result": rejected.code}
    except zipfile.BadZipFile:
        return {"result": "chat_upload_type_invalid"}
    except Exception:
        # Malformed XML, forbidden DTDs or entities, bad CRCs, openpyxl failures.
        return {"result": "chat_upload_unreadable"}


_GRID_LIMIT = 256 * 1024


def _compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _grid_merges(sheet: Any) -> list[str]:
    merges: list[str] = []
    stack: list[Element] = []
    with sheet._get_source() as source:
        for event, element in SafeET.iterparse(source, events=("start", "end"), forbid_dtd=True):
            if event == "start":
                stack.append(element)
                continue
            stack.pop()
            if element.tag == _SHEET_NS + "mergeCell":
                if len(merges) >= 500:
                    raise Rejected("sheet_grid_merge_limit")
                merges.append(element.attrib["ref"])
            if stack:
                stack[-1].remove(element)
            element.clear()
    return merges


def render_grid(sheet: dict[str, Any], limit: int | None = None) -> str:
    """Compact prompt for a sheet, with absolute coordinates for follow-up reads."""
    from openpyxl.utils.cell import range_boundaries

    full = _compact(sheet)
    if sheet["nonempty"] <= 800 and len(full) <= 9000 and (
        limit is None or len(full.encode()) <= limit
    ):
        return full
    tail = set(sorted(sheet["rows"], key=int)[-5:])
    return _compact(
        {
            **sheet,
            "truncated": True,
            "merges": [m for m in sheet["merges"] if range_boundaries(m)[1] <= 15],
            "rows": {
                r: cells for r, cells in sheet["rows"].items() if int(r) <= 15 or r in tail
            },
        }
    )


def _grid_sheet(sheet: Any, bounds: tuple[int, int, int, int] | None) -> dict[str, Any]:
    from openpyxl.utils.cell import range_boundaries

    merges = _grid_merges(sheet)
    height, width = sheet.max_row or 0, sheet.max_column or 0
    for ref in merges:
        _, _, right, bottom = range_boundaries(ref)
        height, width = max(height, bottom), max(width, right)
    sheet.reset_dimensions()
    left, top, right, bottom = bounds or (1, 1, 16384, 1048576)
    rows: dict[int, dict[str, list[Any]]] = {}
    count = 0
    truncated = False
    # Read sparse rows without padding to the (sometimes stale) stored dimension.
    for index, row in enumerate(sheet.iter_rows(), 1):
        height, width = max(height, index), max(width, len(row))
        if not top <= index <= bottom:
            continue
        cells: dict[str, list[Any]] = {}
        for cell in row[left - 1 : right]:
            if cell.value is None:
                continue
            count += 1
            if not bounds and len(cells) >= 800:
                truncated = True
                continue
            kind, value = cell.data_type, cell.value
            if kind == "d":
                value = str(value)
            elif kind == "f":
                value = str(getattr(value, "text", value))
            elif kind not in ("b", "n"):
                kind, value = "s", str(value)
            if isinstance(value, str) and len(value) > 64:
                value = value[:64]
                truncated = True
            item = [kind, value]
            fmt = cell.number_format
            if fmt and fmt != "General":
                item.append(fmt[:64])
            cells[_column_letter(cell.column)] = item
        if cells:
            rows[index] = cells
            if not bounds and count > 800:
                truncated = True
                # Rows arrive in order. Only nonempty rows advance the tail window.
                for old in list(rows)[:-5]:
                    if old > 15:
                        del rows[old]
    return dict(
        name=sheet.title,
        dims=[height, width],
        merges=merges,
        nonempty=count,
        rows=rows,
        truncated=truncated,
    )


def read_grid(path: str, sheet: str | None, area: str | None) -> dict[str, Any]:
    from openpyxl import load_workbook
    from openpyxl.utils.cell import range_boundaries

    bounds = None
    if area:
        try:
            left, top, right, bottom = range_boundaries(area)
            if not (
                1 <= left <= right <= 16384
                and 1 <= top <= bottom <= 1048576
                and (right - left + 1) * (bottom - top + 1) <= 400
            ):
                raise Rejected("sheet_grid_range")
            bounds = left, top, right, bottom
        except (ValueError, TypeError) as exc:
            raise Rejected("sheet_grid_range") from exc
    checked = inspect(path)
    if checked["result"] != "ok":
        return checked
    with open(path, "rb") as handle:
        book = load_workbook(handle, read_only=True, data_only=False)
        try:
            sheets = [ws for ws in book.worksheets if sheet is None or sheet == ws.title]
            if not sheets:
                raise Rejected("sheet_grid_sheet")
            grids: list[dict[str, Any]] = []
            remaining = _GRID_LIMIT - 64
            for ws in sheets:
                grid = _grid_sheet(ws, bounds)
                budget = remaining // (len(sheets) - len(grids))
                if not bounds and len(_compact(grid).encode()) > budget:
                    grid = json.loads(render_grid(grid, limit=budget))
                    # Thin very wide summaries evenly, keeping narrow rows such as titles.
                    while len(_compact(grid).encode()) > budget:
                        widest = max((len(row) for row in grid["rows"].values()), default=0)
                        if widest <= 1:
                            break
                        for cells in grid["rows"].values():
                            for col in list(cells)[widest // 2 :]:
                                del cells[col]
                        grid["truncated"] = True
                remaining -= len(_compact(grid).encode()) + 1
                if remaining < 0:
                    raise Rejected("sheet_grid_output_limit")
                grids.append(grid)
            return {"result": "ok", "sheets": grids}
        finally:
            book.close()


def _grid_main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--grid", required=True)
    parser.add_argument("--sheet")
    parser.add_argument("--range")
    args = parser.parse_args()
    try:
        result = read_grid(args.grid, args.sheet, args.range)
        payload = _compact(result).encode()
        if len(payload) > _GRID_LIMIT:
            raise Rejected("sheet_grid_output_limit")
    except Rejected as exc:
        payload = _compact({"result": exc.code}).encode()
    except Exception:
        payload = b'{"result":"chat_upload_unreadable"}'
    sys.stdout.buffer.write(payload)
    return 0


def main() -> int:
    if sys.argv[1:2] == ["--grid"]:
        return _grid_main()
    if len(sys.argv) == 3 and sys.argv[1] == "--headers":
        result = read_headers(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--multi-headers":
        result = read_headers(sys.argv[2], multi_row_headers=True)
    elif len(sys.argv) == 2:
        result = inspect(sys.argv[1])
    else:
        return 2
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
