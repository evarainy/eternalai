"""Server-side table structure auto-extractor from inspect_child.py --grid JSON.

Pure stdlib + openpyxl.utils.cell (no pandas, no hardcoded workbook templates).
Extracts candidate table specs (table_id, sheet, header_rows, first_row, footer_rows,
headers, leaf_headers, writable_cols, excluded_cols, example_row, prefilled_key_rows)
for LLM tool grounding and deterministic host execution.
"""

from __future__ import annotations

import json
import unicodedata
from typing import Any

from openpyxl.utils.cell import (  # type: ignore[import-untyped]
    column_index_from_string,
    get_column_letter,
    range_boundaries,
)

_HEADER_SCAN_MAX_ROW = 10
_SEQ_KEYWORDS = frozenset({"序号", "编号", "序", "no", "no.", "#"})
_FOOTER_EXACT = frozenset(
    {
        "合计",
        "总计",
        "小计",
        "汇总",
        "总和",
        "平均",
        "均值",
        "total",
        "subtotal",
        "grandtotal",
        "sum",
    }
)
_FOOTER_PREFIXES = ("合计", "总计", "小计", "汇总")
_ROW_TOTAL_KEYWORDS = frozenset(
    {"合计", "总计", "小计", "总数", "总额", "总人数", "总金额", "汇总", "total", "sum"}
)
_SIGNATURE_EXACT = frozenset(
    {
        "签名",
        "签字",
        "签收",
        "盖章",
        "手签",
        "签收人",
        "本人签名",
        "领用人签名",
        "领用人签字",
        "领取人签名",
        "经手人签字",
    }
)
_SIGNATURE_SUBSTRINGS = ("签名", "签字", "签收", "盖章", "手签")


def _norm(value: object) -> str:
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    text = "".join(text.split())
    return text.strip(":：()（）[]【】")


def _cell_at(
    rows: dict[int, dict[int, list[Any]]],
    merges: list[tuple[int, int, int, int]],
    row: int,
    col: int,
) -> list[Any] | None:
    cell = rows.get(row, {}).get(col)
    if cell is not None:
        return cell
    for c1, r1, c2, r2 in merges:
        if r1 <= row <= r2 and c1 <= col <= c2:
            return rows.get(r1, {}).get(c1)
    return None


def _detect_title_and_headers(
    rows: dict[int, dict[int, list[Any]]],
    merges: list[tuple[int, int, int, int]],
    max_row: int,
) -> tuple[list[int], list[int]]:
    scan_limit = min(max_row, _HEADER_SCAN_MAX_ROW)
    nonempty: list[tuple[int, set[int]]] = [
        (r, set(rows[r].keys())) for r in range(1, scan_limit + 1) if r in rows and rows[r]
    ]
    if not nonempty:
        return [], [1]

    title_rows: list[int] = []
    start = nonempty[0][0]
    for (row, cols), (next_row, next_cols) in zip(nonempty[:2], nonempty[1:], strict=False):
        horiz = [(c1, c2) for c1, r1, c2, r2 in merges if r1 == row == r2 and c1 < c2]
        if len(horiz) == 1:
            c1, c2 = horiz[0]
            if min(cols) < c1 or max(cols) > c2:
                break
            if sum(c1 <= c <= c2 for c in next_cols) < 2:
                break
            title_rows.append(row)
            start = next_row
            continue
        has_vert_merge = any(r1 == row and r2 > row and c1 in cols for c1, r1, _c2, r2 in merges)
        if not horiz and not has_vert_merge and len(cols) == 1 and len(next_cols) >= 2:
            only_col = next(iter(cols))
            if rows[row][only_col][0] == "s":
                title_rows.append(row)
                start = next_row
                continue
        break

    end = start
    while True:
        extended = end
        for c1, r1, c2, r2 in merges:
            if start <= r1 <= end < r2 <= scan_limit:
                anchor = rows.get(r1, {}).get(c1)
                if anchor is not None and str(anchor[1]).strip():
                    extended = max(extended, r2)
            elif r1 == end == r2 and c1 < c2 and end + 1 <= scan_limit:
                next_cells = rows.get(end + 1, {})
                under = [next_cells[c] for c in range(c1, c2 + 1) if c in next_cells]
                has_non_string = any(cell[0] != "s" for cell in next_cells.values())
                if len(under) >= 2 and not has_non_string:
                    extended = max(extended, end + 1)
        if extended == end:
            break
        end = extended

    return title_rows, list(range(start, end + 1))


def _is_footer_row(
    row: int,
    row_cells: dict[int, list[Any]],
    min_col: int,
    first_row: int,
) -> str | None:
    if not row_cells:
        return None
    left_cols = sorted(row_cells.keys())
    for col in left_cols:
        if col > min_col + 1:
            break
        kind, val = row_cells[col][0], row_cells[col][1]
        if kind == "s":
            text = str(val).strip()
            normed = _norm(text)
            if normed in _FOOTER_EXACT or (
                len(normed) <= 8 and any(normed.startswith(p) for p in _FOOTER_PREFIXES)
            ):
                return text
    # Fallback: a row with vertical SUM formulas referencing first_row and no text key
    has_vsum = any(
        cell[0] == "f"
        and "SUM(" in str(cell[1]).upper()
        and f"{first_row}:" in str(cell[1]).replace("$", "")
        for cell in row_cells.values()
    )
    if has_vsum and row > first_row:
        return "合计"
    return None


def extract_sheet_table(sheet_grid: dict[str, Any], table_id: str) -> dict[str, Any] | None:
    if sheet_grid.get("nonempty", 0) == 0:
        return None
    dims = sheet_grid.get("dims", [0, 0])
    max_row, max_col = int(dims[0]), int(dims[1])
    if max_row < 1 or max_col < 1:
        return None

    rows: dict[int, dict[int, list[Any]]] = {}
    for r_str, cells in sheet_grid.get("rows", {}).items():
        r_idx = int(r_str)
        rows[r_idx] = {
            column_index_from_string(c_let): cell_val for c_let, cell_val in cells.items()
        }

    merges: list[tuple[int, int, int, int]] = [
        range_boundaries(ref) for ref in sheet_grid.get("merges", [])
    ]

    title_rows, header_rows = _detect_title_and_headers(rows, merges, max_row)
    title_texts: list[str] = []
    for tr in title_rows:
        for col in sorted(rows.get(tr, {})):
            text = str(rows[tr][col][1]).strip()
            if text:
                title_texts.append(text)
    title = " / ".join(title_texts) if title_texts else None

    # Determine table column span from headers + merges in header rows + data rows.
    active_cols: set[int] = set()
    for r in header_rows:
        active_cols.update(rows.get(r, {}).keys())
        for c1, r1, c2, r2 in merges:
            if r1 <= r <= r2:
                active_cols.update(range(c1, c2 + 1))
    for r, r_cells in rows.items():
        if r not in title_rows:
            active_cols.update(r_cells.keys())
    if not active_cols:
        return None
    min_col, tbl_max_col = min(active_cols), max(active_cols)
    col_indices = list(range(min_col, tbl_max_col + 1))
    col_letters = [get_column_letter(c) for c in col_indices]

    # Build full headers (multi-row joined by '/') and leaf headers.
    headers: dict[str, str] = {}
    leaf_headers: dict[str, str] = {}
    for c_idx, c_let in zip(col_indices, col_letters, strict=True):
        parts: list[str] = []
        for hr in header_rows:
            cell = _cell_at(rows, merges, hr, c_idx)
            if cell is not None:
                txt = str(cell[1]).strip()
                if txt and (not parts or parts[-1] != txt):
                    parts.append(txt)
        headers[c_let] = "/".join(parts)
        leaf_headers[c_let] = parts[-1] if parts else ""

    first_row = header_rows[-1] + 1

    # Detect footer rows from bottom upward (within rows >= first_row).
    footer_rows: list[int] = []
    footer_labels: dict[str, str] = {}
    for r in sorted(r for r in rows if r >= first_row):
        label = _is_footer_row(r, rows.get(r, {}), min_col, first_row)
        if label is not None:
            footer_rows.append(r)
            footer_labels[str(r)] = label

    data_end_excl = footer_rows[0] if footer_rows else max_row + 1
    populated_data_rows = [r for r in sorted(rows) if first_row <= r < data_end_excl and rows[r]]

    # Classify columns by semantic header roles.
    seq_col: str | None = None
    row_total_cols: list[str] = []
    signature_cols: list[str] = []
    for c_idx, c_let in zip(col_indices, col_letters, strict=True):
        leaf_norm = _norm(leaf_headers[c_let])
        if seq_col is None and leaf_norm in _SEQ_KEYWORDS:
            seq_col = c_let
            continue
        if leaf_norm in _SIGNATURE_EXACT or any(sub in leaf_norm for sub in _SIGNATURE_SUBSTRINGS):
            signature_cols.append(c_let)
            continue
        if c_idx > min_col and leaf_norm in _ROW_TOTAL_KEYWORDS:
            row_total_cols.append(c_let)

    # Detect non-anchor merged columns in data rows (especially template row).
    non_anchor_cols: list[str] = []
    for c1, r1, c2, r2 in merges:
        if first_row <= r1 < data_end_excl and c2 > c1:
            for c in range(c1 + 1, c2 + 1):
                let = get_column_letter(c)
                if let in col_letters and let not in non_anchor_cols:
                    non_anchor_cols.append(let)

    # Distinguish prefilled key rows (for lookup_fill) vs replaceable example row (for fill_table).
    seq_idx = column_index_from_string(seq_col) if seq_col else None
    prefilled_key_rows: dict[str, Any] | None = None
    example_row_num: int | None = None
    example_row_preview: dict[str, Any] | None = None
    template_formula_cols: list[str] = []

    if len(populated_data_rows) >= 2:
        has_any_formula = any(
            cell[0] == "f" for r in populated_data_rows for cell in rows[r].values()
        )
        non_seq_col_sets = [{c for c in rows[r] if c != seq_idx} for r in populated_data_rows]
        if (
            not has_any_formula
            and all(len(s) == 1 for s in non_seq_col_sets)
            and len({next(iter(s)) for s in non_seq_col_sets}) == 1
        ):
            only_col = next(iter(non_seq_col_sets[0]))
            if all(rows[r][only_col][0] == "s" for r in populated_data_rows):
                key_col_let = get_column_letter(only_col)
                prefilled_key_rows = {
                    "col": key_col_let,
                    "header": headers.get(key_col_let, ""),
                    "row_range": [populated_data_rows[0], populated_data_rows[-1]],
                    "count": len(populated_data_rows),
                    "sample_keys": [rows[r][only_col][1] for r in populated_data_rows[:6]],
                }

    if prefilled_key_rows is None and populated_data_rows and populated_data_rows[0] == first_row:
        first_cells = rows[first_row]
        first_non_seq = {c: v for c, v in first_cells.items() if c != seq_idx}
        first_formulas = [
            get_column_letter(c) for c, v in sorted(first_cells.items()) if v[0] == "f"
        ]
        rest_only_seq = all(all(c == seq_idx for c in rows[r]) for r in populated_data_rows[1:])
        if rest_only_seq and (len(first_non_seq) >= 2 or len(first_formulas) >= 1):
            example_row_num = first_row
            template_formula_cols = first_formulas
            example_row_preview = {
                get_column_letter(c): v[1] for c, v in sorted(first_cells.items())
            }
            for fc in template_formula_cols:
                if fc not in row_total_cols:
                    row_total_cols.append(fc)

    # Assemble excluded_cols & writable_cols.
    excluded_cols: dict[str, str] = {}
    if seq_col:
        excluded_cols[seq_col] = "seq_col(序号列，勿放入values，可用seq参数)"
    for letter in template_formula_cols:
        excluded_cols[letter] = "template_formula_col(行公式列，服务端自动复制维护)"
    for letter in row_total_cols:
        excluded_cols.setdefault(letter, "row_total_col(行合计列，服务端自动生成公式)")
    for letter in signature_cols:
        excluded_cols.setdefault(letter, "signature_col(签名/签收列，留空勿填)")
    for letter in non_anchor_cols:
        excluded_cols.setdefault(letter, "merged_non_anchor_col(非锚点合并格，禁止写入)")

    writable_cols = [c for c in col_letters if c not in excluded_cols]
    cols_range = f"{col_letters[0]}:{col_letters[-1]}"

    return {
        "table_id": table_id,
        "sheet": sheet_grid["name"],
        "title": title,
        "dims": dims,
        "truncated": sheet_grid.get("truncated", False),
        "header_rows": header_rows,
        "first_row": first_row,
        "footer_rows": footer_rows,
        "footer_labels": footer_labels,
        "auto_footer_sum": bool(footer_rows),
        "cols": cols_range,
        "all_cols": col_letters,
        "headers": headers,
        "leaf_headers": leaf_headers,
        "writable_cols": writable_cols,
        "seq_col": seq_col,
        "template_formula_cols": template_formula_cols,
        "row_total_cols": row_total_cols,
        "signature_cols": signature_cols,
        "non_anchor_cols": non_anchor_cols,
        "excluded_cols": excluded_cols,
        "example_row_num": example_row_num,
        "example_row_preview": example_row_preview,
        "prefilled_key_rows": prefilled_key_rows,
        "existing_data_row_count": len(populated_data_rows),
        "merges": sheet_grid.get("merges", []),
    }


def extract_tables(grid_payload: dict[str, Any]) -> list[dict[str, Any]]:
    tables: list[dict[str, Any]] = []
    idx = 1
    for sheet_grid in grid_payload.get("sheets", []):
        spec = extract_sheet_table(sheet_grid, f"t{idx}")
        if spec is not None:
            tables.append(spec)
            idx += 1
    return tables


def render_table_summary(tables: list[dict[str, Any]]) -> str:
    """Compact, human- and LLM-readable candidate table JSON summary."""
    compact_list: list[dict[str, Any]] = []
    for t in tables:
        item: dict[str, Any] = {
            "table_id": t["table_id"],
            "sheet": t["sheet"],
            "truncated": t["truncated"],
            "dims": t["dims"],
        }
        if t["title"]:
            item["title"] = t["title"]
        item["header_rows"] = t["header_rows"]
        item["first_row"] = t["first_row"]
        item["footer_rows"] = t["footer_rows"]
        if t["footer_labels"]:
            item["footer_labels"] = t["footer_labels"]
        item["headers"] = t["headers"]
        item["writable_cols"] = t["writable_cols"]
        if t["seq_col"]:
            item["seq_col"] = t["seq_col"]
        if t["excluded_cols"]:
            item["excluded_cols"] = t["excluded_cols"]
        if t["example_row_num"] is not None:
            item["example_row"] = {
                "row": t["example_row_num"],
                "cells": t["example_row_preview"],
            }
        if t["prefilled_key_rows"] is not None:
            item["prefilled_key_rows"] = t["prefilled_key_rows"]
        else:
            item["existing_data_row_count"] = t["existing_data_row_count"]
        compact_list.append(item)
    return json.dumps(compact_list, ensure_ascii=False, separators=(",", ":"))
