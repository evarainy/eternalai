"""Table mappings are {Excel column: record field}; rows are one-based."""

import re
from collections.abc import Iterable, Mapping
from copy import copy
from typing import Any

from openpyxl.cell.cell import MergedCell  # type: ignore[import-untyped]
from openpyxl.formula.translate import Translator  # type: ignore[import-untyped]
from openpyxl.utils import (  # type: ignore[import-untyped]
    column_index_from_string,
    get_column_letter,
)

from .log import kit_log, unmatched
from .match import candidates, normalized
from .refs import edit_rows
from .write import formula, write


def _columns(cols: str) -> list[str]:
    left, _, right = cols.partition(":")
    return [
        get_column_letter(i)
        for i in range(column_index_from_string(left), column_index_from_string(right or left) + 1)
    ]


def _unit(value: object) -> str:
    return re.split(r"[/\\>→]+", normalized(value).rstrip("/\\>→"))[-1]


class Table:
    def __init__(
        self,
        ws: Any,
        header_rows: Iterable[int],
        first_row: int,
        footer_rows: Iterable[int],
        cols: str,
    ):
        self.ws = ws
        self.header_rows = tuple(header_rows)
        self.first = first_row
        self.footers = sorted(footer_rows)
        self.columns = _columns(cols)
        if first_row < 1 or (self.footers and self.footers[0] < first_row):
            raise ValueError("invalid_table_bounds")

    def headers(self, cols: str | None = None) -> dict[str, str]:
        result = {}
        for col in _columns(cols) if cols else self.columns:
            parts: list[str] = []
            for row in self.header_rows:
                coord = f"{col}{row}"
                cell = self.ws[coord]
                for span in self.ws.merged_cells.ranges:
                    if coord in span:
                        cell = self.ws.cell(span.min_row, span.min_col)
                        break
                if cell.value is not None and (not parts or parts[-1] != str(cell.value)):
                    parts.append(str(cell.value))
            result[col] = "/".join(parts)
        return result

    def set(self, cell: str, value: Any) -> None:
        target = self.ws[cell]
        write(target, value)
        kit_log.append(dict(op="cell", sheet=self.ws.title, cell=target.coordinate))

    def formula(self, cell: str, expr: str) -> None:
        target = self.ws[cell]
        formula(target, expr)
        kit_log.append(dict(op="cell", sheet=self.ws.title, cell=target.coordinate))

    def delete_rows(self, start: int, count: int) -> None:
        if start < 1 or count < 1 or start + count - 1 > self.ws.max_row:
            raise ValueError("invalid_delete")
        edit_rows(self.ws, start, -count, self.first)
        self.footers = [
            r - count if r >= start else r for r in self.footers if not start <= r < start + count
        ]
        self.first -= min(count, max(0, self.first - start))

    def _end(self) -> int:
        return self.footers[0] if self.footers else max(self.first, self.ws.max_row + 1)

    def fill(
        self,
        data: Iterable[Mapping[str, Any]],
        *,
        values: Mapping[str, str],
        key: Mapping[str, str] | tuple[str, str] | None = None,
        seq: str | None = None,
        template_row: int | None = None,
        keep_formula: Iterable[str] = (),
        missing: str = "blank",
        footer_sum: bool = False,
    ) -> None:
        """Fill from first_row. Explicit template_row denotes a replaceable example."""
        rows = list(data)
        if missing not in ("blank", "zero"):
            raise ValueError("invalid_missing")
        keys = {key[0]: key[1]} if isinstance(key, tuple) else dict(key or {})
        fields = {**keys, **values}
        keep = tuple(keep_formula)
        at = self._end()
        if template_row is not None and not self.first <= template_row < at:
            raise ValueError("invalid_template")
        extra = self.first + len(rows) - at
        if extra > 0 and self.footers:
            edit_rows(self.ws, at, extra, self.first, template_row)
            self.footers = [r + extra for r in self.footers]
        kit_log.append(
            dict(
                op="fill",
                seq=seq,
                sheet=self.ws.title,
                first=self.first,
                count=len(rows),
                template=template_row,
                keys=keys,
                fields=fields,
            )
        )
        numeric: set[str] = set()
        if template_row is not None:
            self._copy_template(template_row, len(rows), keep)
        for index, record in enumerate(rows, 1):
            row = self.first + index - 1
            if seq:
                write(self.ws[f"{seq}{row}"], index)
            for col, field in fields.items():
                value = record.get(field)
                if value is None and missing == "zero" and col not in keys:
                    value = 0
                cell = self.ws[f"{col}{row}"]
                write(cell, value)
                if footer_sum and cell.data_type == "n" and cell.value is not None:
                    numeric.add(col)
        if rows and footer_sum and self.footers:
            for col in [*values, *keep]:
                footer = self.ws[f"{col}{self.footers[0]}"]
                if isinstance(footer, MergedCell) or footer.value is not None:
                    continue
                # A retained row SUM is numeric even though its cached value is unavailable.
                if col in keep and template_row is not None:
                    source = self.ws[f"{col}{template_row}"]
                    if source.data_type == "f" and source.value.upper().startswith("=SUM("):
                        numeric.add(col)
                if col in numeric:
                    self.formula(
                        footer.coordinate, f"=SUM({col}{self.first}:{col}{self.footers[0] - 1})"
                    )

    def _copy_template(self, template: int, count: int, keep: tuple[str, ...]) -> None:
        ws = self.ws
        spans = [
            (m.min_col, m.max_col)
            for m in ws.merged_cells.ranges
            if m.min_row == m.max_row == template
            and get_column_letter(m.min_col) in self.columns
            and get_column_letter(m.max_col) in self.columns
        ]
        for col in self.columns:
            source = ws[f"{col}{template}"]
            if isinstance(source, MergedCell):
                continue
            if col not in keep or not count:
                self.set(source.coordinate, None)
                source.hyperlink = None
            elif source.data_type != "f":
                raise ValueError("missing_template_formula")
        for row in range(self.first, self.first + count):
            if row == template:
                continue
            if template in ws.row_dimensions:
                ws.row_dimensions[row].height = ws.row_dimensions[template].height
            for left, right in spans:
                ws.merge_cells(start_row=row, end_row=row, start_column=left, end_column=right)
            for col in self.columns:
                source = ws[f"{col}{template}"]
                dest = ws[f"{col}{row}"]
                if isinstance(dest, MergedCell):
                    continue
                dest._style = copy(source._style)
                if col in keep:
                    self.formula(
                        dest.coordinate,
                        Translator(source.value, origin=source.coordinate).translate_formula(
                            dest.coordinate
                        ),
                    )

    def lookup(
        self,
        data: Iterable[Mapping[str, Any]],
        *,
        key_col: str,
        key_field: str,
        values: Mapping[str, str],
        missing: str = "mark",
    ) -> None:
        if missing not in ("mark", "blank"):
            raise ValueError("invalid_missing")
        rows = list(data)
        names = {str(i): _unit(row.get(key_field)) for i, row in enumerate(rows)}
        # Keep every exact hit so duplicate units remain ambiguous.
        exact: dict[str, list[str]] = {}
        for index, name in names.items():
            if name:
                exact.setdefault(name, []).append(index)
        written = []
        matched = 0
        for row in range(self.first, self._end()):
            key = self.ws[f"{key_col}{row}"].value
            unit = _unit(key)
            if not unit:
                continue
            written.append(row)
            hits = exact.get(unit) or candidates(unit, names, fuzzy=False)
            if len(hits) != 1:
                unmatched.append(dict(sheet=self.ws.title, row=row, name=key, matches=len(hits)))
                for col in values:
                    write(self.ws[f"{col}{row}"], "未匹配" if missing == "mark" else None)
                continue
            matched += 1
            for col, field in values.items():
                write(self.ws[f"{col}{row}"], rows[int(hits[0])].get(field))
        kit_log.append(
            dict(
                op="lookup", sheet=self.ws.title, matched=matched, fields=dict(values), rows=written
            )
        )
