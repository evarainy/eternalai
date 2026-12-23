"""Isolated verifier: python -I verify_child.py base.xlsx out.xlsx < claims.json.

stdin: {"report": <runner header>, "sources": {"d1": <trusted metadata>}}.
Treat all runner claims as untrusted; compute cell statistics from the two packages.
Only changed cell formulas are checked, not workbook defined names. The host must
validate the schema and size of forwarded notes, unmatched, header_mapping and constants.
"""

from __future__ import annotations

import json
import posixpath
import re
import sys
import unicodedata
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from defusedxml import ElementTree as ET  # type: ignore[import-untyped]
from openpyxl import load_workbook  # type: ignore[import-untyped]
from openpyxl.formula import Tokenizer  # type: ignore[import-untyped]
from openpyxl.utils.cell import (  # type: ignore[import-untyped]
    column_index_from_string,
    coordinate_to_tuple,
    get_column_letter,
    range_boundaries,
)

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import inspect_child as intake  # type: ignore[import-not-found]
    from sheet_kit.refs import translate_edit  # type: ignore[import-not-found]
else:
    from . import inspect_child as intake
    from .sheet_kit.refs import translate_edit

_BANNED = re.compile(
    r"(?<![A-Z0-9_])(?:WEBSERVICE|FILTERXML|HYPERLINK|RTD|CALL|REGISTER(?:\.ID)?|"
    r"EXEC|IMAGE|INDIRECT)\("
)
_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
Cells = dict[tuple[int, int], tuple[str, Any]]
Span = tuple[int, int, int, int]


class Invalid(Exception):
    pass


def _safe_formula(expr: str) -> None:
    normalized = unicodedata.normalize("NFKC", expr).upper()
    normalized = normalized.replace("_XLFN.", "").replace("_XLWS.", "")
    text = "".join(normalized.split())
    if any(x in text for x in ("[", "|", "://", "\\\\")) or re.search(r"[A-Z]:[\\/]", text):
        raise Invalid("sheet_formula_unsafe")
    for token in Tokenizer(text).items:
        if token.type == "FUNC" and _BANNED.search(token.value):
            raise Invalid("sheet_formula_unsafe")


@dataclass
class Facts:
    sheets: dict[str, Cells] = field(default_factory=dict)
    merges: dict[str, list[Span]] = field(default_factory=dict)
    external: Counter[tuple[str, str]] = field(default_factory=Counter)
    links: set[tuple[str, str, str, str]] = field(default_factory=set)
    recalc: bool = False
    objects: bool = False


def _relations(
    archive: zipfile.ZipFile, workbook: Any, facts: Facts
) -> dict[str, dict[str, str]]:
    targets: dict[str, dict[str, str]] = {}
    external = []
    for path in archive.namelist():
        if not path.lower().endswith(".rels"):
            continue
        parts = targets[path] = {}
        for rel in intake._parse(archive, path):
            ident = rel.attrib["Id"]
            if ident in parts:
                raise Invalid("sheet_relationship_duplicate")
            target = rel.attrib["Target"]
            parts[ident] = target
            if rel.get("TargetMode", "").strip().lower() == "external":
                external.append((path, target))
    # Worksheet part numbers can change on save. Resolve their owners by workbook r:id.
    owners = {}
    for sheet in workbook.findall(intake._SHEET_NS + "sheets/" + intake._SHEET_NS + "sheet"):
        target = targets["xl/_rels/workbook.xml.rels"][sheet.attrib[_REL_ID]]
        folder, file = posixpath.split(intake._part_name("xl", target))
        owners[f"{folder}/_rels/{file}.rels"] = "sheet:" + sheet.attrib["name"]
    for path, target in external:
        facts.external[owners.get(path, path), target] += 1
    return targets


def _structure(ws: Any, facts: Facts, targets: dict[str, dict[str, str]]) -> None:
    folder, file = posixpath.split(ws._worksheet_path)
    rels = targets.get(f"{folder}/_rels/{file}.rels", {})
    spans: list[Span] = []
    facts.merges[ws.title] = spans
    with ws._get_source() as stream:
        for _, node in ET.iterparse(stream, forbid_dtd=True):
            if node.tag == intake._SHEET_NS + "hyperlink":
                ident = node.get(_REL_ID)
                target = rels[ident] if ident else ""
                facts.links.add((ws.title, node.attrib["ref"], target, node.get("location", "")))
            elif node.tag == intake._SHEET_NS + "mergeCell":
                left, top, right, bottom = range_boundaries(node.attrib["ref"])
                if not (1 <= left <= right <= 16384 and 1 <= top <= bottom <= 1048576):
                    raise Invalid("sheet_merge_bounds")
                if len(spans) >= 500 or any(
                    x <= right and left <= r and t <= bottom and top <= b for x, t, r, b in spans
                ):
                    raise Invalid("sheet_merge_invalid")
                spans.append((left, top, right, bottom))
            node.clear()


def _cells(ws: Any, spans: list[Span]) -> Cells:
    # The padded read-only iterator hides duplicate coordinates and out-of-order rows.
    # Use its 3.1.5 parser directly so every stored formula is accounted for.
    from openpyxl.worksheet._reader import WorkSheetParser  # type: ignore[import-untyped]

    cells: Cells = {}
    active: list[Span] = []
    upcoming = sorted(spans, key=lambda x: x[1], reverse=True)
    with ws._get_source() as source:
        parser = WorkSheetParser(
            source,
            ws._shared_strings,
            data_only=False,
            epoch=ws.parent.epoch,
            date_formats=ws.parent._date_formats,
            timedelta_formats=ws.parent._timedelta_formats,
        )
        previous = 0
        for n, row in parser.parse():
            if not previous < n <= 1048576:
                raise Invalid("sheet_row_invalid")
            previous = n
            while upcoming and upcoming[-1][1] <= n:
                active.append(upcoming.pop())
            active = [span for span in active if span[3] >= n]
            for cell in row:
                col = cell["column"]
                if cell["row"] != n or not 1 <= col <= 16384 or (n, col) in cells:
                    raise Invalid("sheet_cell_invalid")
                if cell["value"] is None:
                    continue
                if any(
                    left <= col <= right and (n, col) != (top, left)
                    for left, top, right, _ in active
                ):
                    raise Invalid("sheet_merge_nonanchor")
                value = getattr(cell["value"], "text", cell["value"])
                if cell["data_type"] == "f" and not isinstance(value, str):
                    raise Invalid("sheet_formula_unsupported")
                cells[n, col] = cell["data_type"], value
    return cells


def _read(path: str) -> Facts:
    checked = intake.inspect(path)
    if checked["result"] != "ok":
        raise Invalid(str(checked["result"]))
    facts = Facts()
    with zipfile.ZipFile(path) as archive:
        facts.objects = intake.unsupported_objects(archive.namelist())
        workbook = intake._parse(archive, "xl/workbook.xml")
        targets = _relations(archive, workbook, facts)
        calc = workbook.find(intake._SHEET_NS + "calcPr")
        facts.recalc = calc is not None and calc.get("fullCalcOnLoad") in ("1", "true")
    with open(path, "rb") as handle:
        book = load_workbook(handle, read_only=True, data_only=False)
        try:
            for ws in book.worksheets:
                _structure(ws, facts, targets)
                facts.sheets[ws.title] = _cells(ws, facts.merges[ws.title])
        finally:
            book.close()
    return facts


def _diff(base: Facts, out: Facts) -> dict[str, Any]:
    if base.sheets.keys() != out.sheets.keys():
        raise Invalid("sheet_structure_changed")
    if out.external - base.external or out.links - base.links:
        raise Invalid("sheet_link_changed")
    changed = cleared = formulas = 0
    formula_change = False
    sample: list[dict[str, Any]] = []
    for sheet, old in base.sheets.items():
        new = out.sheets[sheet]
        for coord in old.keys() | new.keys():
            before, after = old.get(coord), new.get(coord)
            if before == after:
                continue
            changed += 1
            if before and before[0] == "f":
                formula_change = True
            if after is None:
                cleared += 1
            elif after[0] == "f":
                _safe_formula(after[1])
                formulas += 1
                formula_change = True
            if len(sample) < 12:
                row, col = coord
                sample.append(
                    dict(
                        sheet=sheet,
                        cell=f"{get_column_letter(col)}{row}",
                        before=before,
                        after=after,
                    )
                )
    if formula_change and not out.recalc:
        raise Invalid("sheet_recalc_required")
    return dict(changed=changed, cleared=cleared, formulas=formulas, sample=sample)


def _movement(sheet: str, old: Cells, new: Cells, events: list[dict[str, Any]]) -> int:
    """Replay structural claims on existing anchors, including moved footer formulas."""
    anchors = old.copy()
    moved: set[tuple[int, int]] = set()
    inserted = 0
    for event in events:
        op = event["op"]
        if op == "cell":
            key = coordinate_to_tuple(event["cell"])
            anchors.pop(key, None)
            moved.discard(key)
            continue
        if op in ("fill", "lookup"):
            cols = {column_index_from_string(col) for col in event["fields"]}
            if event.get("seq"):
                cols.add(column_index_from_string(event["seq"]))
            rows = (
                range(event["first"], event["first"] + event["count"])
                if op == "fill"
                else set(event["rows"])
            )
            written = {(r, c) for r, c in anchors if r in rows and c in cols}
            for key in written:
                del anchors[key]
            moved.difference_update(written)
            continue
        at, count = event["at"], event["count"]
        if not (1 <= at <= 1048576 and 1 <= count <= 1048576):
            raise Invalid("sheet_invalid_move")
        delta = count if op == "insert" else -count
        updated: Cells = {}
        shifted = set()
        for (row, col), (kind, value) in anchors.items():
            if at <= row < at - delta:
                continue
            dest = (row + delta if row >= at else row, col)
            if row >= at or (row, col) in moved:
                shifted.add(dest)
            if kind == "f":
                value = translate_edit(value, sheet, at, delta, event["first"])
            updated[dest] = kind, value
        if delta > 0:
            inserted += count
        anchors, moved = updated, shifted
    if any(anchors[key] != new.get(key) for key in moved):
        raise Invalid("sheet_move_mismatch")
    return inserted


def _calibration(old: Cells, new: Cells, event: dict[str, Any]) -> dict[str, Any]:
    row = event["template"]
    keys = [column_index_from_string(k) for k in event["keys"]]

    def key(cells: Cells, index: int) -> list[Any]:
        return [cells.get((index, c), (None, None))[1] for c in keys]

    original = key(old, row)
    hits = [
        r
        for r, c in new
        if keys
        and c == keys[0]
        and event["first"] <= r < event["first"] + event["count"]
        and key(new, r) == original
    ]
    found = hits[0] if len(hits) == 1 else None
    fields = {}
    for col in event["fields"]:
        index = column_index_from_string(col)
        fields[col] = {
            "example": old.get((row, index)),
            "actual": new.get((found, index)) if found else None,
        }
    return dict(
        sheet=event["sheet"],
        example_row=row,
        key=original,
        matched_row=found,
        matches=len(hits),
        fields=fields,
    )


def verify(base_path: str, out_path: str, claims: dict[str, Any]) -> dict[str, Any]:
    if Path(out_path).stat().st_size > 20 * 1024 * 1024:
        raise Invalid("sheet_output_limit")
    base, out = _read(base_path), _read(out_path)
    diff = _diff(base, out)
    report = claims["report"]
    sources = claims["sources"]
    if report["result"] != "ok" or any(s not in sources for s in report["sources_used"]):
        raise Invalid("sheet_source_invalid")
    moves: dict[str, list[dict[str, Any]]] = {}
    examples = []
    constants = []
    for event in report["kit_log"]:
        if event["op"] == "const":
            constants.append(dict(value=event["value"], reason=event["reason"]))
            continue
        name = event["sheet"]
        if name not in base.sheets:
            raise Invalid("sheet_unknown")
        if event["op"] in ("insert", "delete", "fill", "lookup", "cell"):
            moves.setdefault(name, []).append(event)
        if event["op"] == "fill" and event["template"] is not None:
            examples.append(_calibration(base.sheets[name], out.sheets[name], event))
    diff["inserted"] = sum(
        _movement(name, base.sheets[name], out.sheets[name], events)
        for name, events in moves.items()
        if any(event["op"] in ("insert", "delete") for event in events)
    )
    return dict(
        result="ok",
        diff=diff,
        objects=base.objects or out.objects,
        examples=examples,
        sources={s: sources[s] for s in report["sources_used"]},
        constants=constants,
        unmatched=report["unmatched"],
        notes=report["notes"],
        header_mapping=report["header_mapping"],
    )


def main() -> None:
    try:
        result = verify(sys.argv[1], sys.argv[2], json.load(sys.stdin.buffer))
        payload = json.dumps(result, ensure_ascii=False, default=str, allow_nan=False).encode()
    except Invalid as exc:
        payload = json.dumps({"result": str(exc)}).encode()
    except Exception:
        # Malformed OOXML, formula tokens or untrusted ledger. Never echo cell contents on error.
        payload = b'{"result":"sheet_verify_invalid"}'
    sys.stdout.buffer.write(payload)


if __name__ == "__main__":
    main()
