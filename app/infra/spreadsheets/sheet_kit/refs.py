"""Same-sheet A1 edits. Structural shifts also move absolute references."""

import re
from copy import copy
from typing import Any

from openpyxl.formula import Tokenizer  # type: ignore[import-untyped]
from openpyxl.worksheet.cell_range import CellRange  # type: ignore[import-untyped]

from .log import kit_log
from .write import formula

_A1 = re.compile(r"(\$?[a-zA-Z]{1,3}\$?)([1-9]\d*)")


def _shift_ref(value: str, sheet: str, at: int, delta: int, first: int, in_sum: bool) -> str:
    name, sep, address = value.rpartition("!")
    if sep and name.strip("'").replace("''", "'").casefold() != sheet.casefold():
        return value
    parts = address.split(":")
    refs = [_A1.fullmatch(part) for part in parts]
    if len(parts) > 2 or any(m is None for m in refs):
        return value
    coords = [(m[1], int(m[2])) for m in refs if m]
    if len(coords) == 2 and delta > 0 and in_sum:
        (left, start), (right, end) = coords
        if (
            left.replace("$", "").upper() == right.replace("$", "").upper()
            and start == first
            and end == at - 1
        ):
            return f"{name}{sep}{left}{start}:{right}{end + delta}"
    moved = []
    for i, (col, row) in enumerate(coords):
        if row >= at:
            if delta < 0 and row < at - delta:
                if len(coords) == 1 or (coords[0][1] >= at and coords[1][1] < at - delta):
                    return "#REF!"
                row = at if i == 0 else at - 1
            else:
                row += delta
        moved.append(f"{col}{row}")
    return name + sep + ":".join(moved)


def translate_edit(expr: str, sheet: str, at: int, delta: int, first: int) -> str:
    tokens = Tokenizer(expr)
    stack: list[str] = []
    for tok in tokens.items:
        if tok.subtype == "OPEN":
            stack.append(tok.value.upper())
        elif tok.subtype == "CLOSE":
            stack.pop()
        elif tok.subtype == "RANGE":
            tok.value = _shift_ref(tok.value, sheet, at, delta, first, stack[-1:] == ["SUM("])
    return str(tokens.render())


def edit_rows(ws: Any, at: int, delta: int, first: int, template: int | None = None) -> None:
    """Positive delta inserts before at, negative delta deletes from at."""
    pending = []
    for merged in list(ws.merged_cells.ranges):
        if merged.max_row < at:
            continue
        span = CellRange(str(merged))
        ws.unmerge_cells(str(merged))
        if delta > 0:
            if span.min_row >= at:
                span.min_row += delta
            span.max_row += delta
        else:
            start = span.min_row if span.min_row < at else max(at, span.min_row + delta)
            end = max(at - 1, span.max_row + delta)
            if start > end or (start == end and span.min_col == span.max_col):
                continue
            span.min_row, span.max_row = start, end
        pending.append(str(span))

    if delta > 0:
        ws.insert_rows(at, delta)
    else:
        if any(at <= c.row < at - delta and c.data_type == "f" for c in ws._cells.values()):
            ws.parent.calculation.fullCalcOnLoad = True
        ws.delete_rows(at, -delta)
    dims = ws.row_dimensions
    for row in sorted(list(dims), reverse=delta > 0):
        if row < at:
            continue
        dim = dims.pop(row)
        if row + delta >= at:
            dim.index = row + delta
            dims[dim.index] = dim
    if template in dims:
        for row in range(at, at + delta):
            dim = copy(dims[template])
            dim.index = row
            dims[row] = dim

    for cell in ws._cells.values():
        if cell.data_type == "f" and isinstance(cell.value, str):
            updated = translate_edit(cell.value, ws.title, at, delta, first)
            if updated != cell.value:
                formula(cell, updated)
    for ref in pending:
        ws.merge_cells(ref)
    kit_log.append(
        dict(
            op="insert" if delta > 0 else "delete",
            sheet=ws.title,
            at=at,
            count=abs(delta),
            first=first,
        )
    )
