"""Isolated host child process: python -I fill_table_child.py.

Pure Python + Phase A sheet_kit (zero Docker, zero pandas).
JSON instruction on stdin. File paths belong to the host-created private directory.
"""

from __future__ import annotations

import json
import math
import re
import sys
from io import BytesIO
from pathlib import Path
from typing import Any

from openpyxl import load_workbook  # type: ignore[import-untyped]
from openpyxl.cell.cell import MergedCell  # type: ignore[import-untyped]
from openpyxl.utils.cell import column_index_from_string  # type: ignore[import-untyped]
from openpyxl.utils.exceptions import IllegalCharacterError  # type: ignore[import-untyped]

SPREADSHEETS = Path(__file__).resolve().parent
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


class ReadbackError(Exception):
    """Only fixed internal reason codes may cross the process boundary."""


def _newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


class StructuredError(Exception):
    def __init__(
        self,
        error_code: str,
        bad_field: str,
        message: str,
        valid_candidates: Any = None,
    ) -> None:
        super().__init__(message)
        self.payload: dict[str, Any] = {
            "result": "sheet_fill_error",
            "error_code": error_code,
            "bad_field": bad_field,
            "message": message,
        }
        if valid_candidates is not None:
            self.payload["valid_candidates"] = valid_candidates


def _parse_number(val: Any, field_name: str) -> int | float:
    if val is None or val == "":
        return 0
    if isinstance(val, bool):
        raise StructuredError(
            "non_numeric_value",
            "value_field",
            f"字段 '{field_name}' 包含布尔值，无法求和。",
        )
    if isinstance(val, (int, float)):
        return val
    s = str(val).strip().replace(",", "")
    if not s:
        return 0
    try:
        f = float(s)
    except ValueError as exc:
        raise StructuredError(
            "non_numeric_value",
            "value_field",
            "字段中存在非数值内容，无法求和。",
        ) from exc
    return int(f) if f.is_integer() and "." not in s else f


def _group_rows(
    rows: list[dict[str, Any]], group_by: str, values: dict[str, str]
) -> list[dict[str, Any]]:
    sums = set(values.values()) - {group_by, "$count"}
    groups: dict[tuple[type[Any], Any], dict[str, Any]] = {}
    for row in rows:
        key = row.get(group_by)
        group = groups.setdefault((type(key), key), {group_by: key, "$count": 0})
        group["$count"] += 1
        for field in sums:
            group[field] = group.get(field, 0) + _parse_number(row.get(field), field)
    return list(groups.values())


def _write_row_totals(
    t: Any,
    row_count: int,
    value_cols: list[str],
    row_total_cols: list[str],
    keep_formula: tuple[str, ...],
    excluded_cols: set[str],
    footer_sum: bool,
) -> None:
    if row_count <= 0 or len(value_cols) < 2:
        return
    ordered = sorted(value_cols, key=column_index_from_string)
    contiguous = column_index_from_string(ordered[-1]) - column_index_from_string(
        ordered[0]
    ) + 1 == len(ordered)
    for total_col in row_total_cols:
        if total_col in keep_formula or total_col in excluded_cols:
            continue
        for r in range(t.first, t.first + row_count):
            expr = (
                f"=SUM({ordered[0]}{r}:{ordered[-1]}{r})"
                if contiguous
                else "=SUM(" + ",".join(f"{c}{r}" for c in ordered) + ")"
            )
            t.formula(f"{total_col}{r}", expr)
        if footer_sum and t.footers:
            footer = t.ws[f"{total_col}{t.footers[0]}"]
            if isinstance(footer, MergedCell) or footer.value is not None:
                continue
            t.formula(
                footer.coordinate,
                f"=SUM({total_col}{t.first}:{total_col}{t.footers[0] - 1})",
            )


def execute() -> tuple[dict[str, Any], bytes]:
    sys.path.insert(0, str(SPREADSHEETS))
    import sheet_kit as kit  # type: ignore[import-not-found]
    from sheet_kit import io, log

    request = json.load(sys.stdin.buffer)
    content = Path("input.xlsx").read_bytes()
    table_spec: dict[str, Any] = request["table_spec"]
    params: dict[str, Any] = request["params"]
    snapshots: dict[str, list[dict[str, Any]]] = request["snapshots"]
    action: str = params["action"]
    dataset_id: str = params["dataset_id"]

    io.initialize(content, snapshots)
    wb = kit.open()
    t = wb.table(
        table_spec["sheet"],
        header_rows=tuple(table_spec["header_rows"]),
        first_row=int(table_spec["first_row"]),
        footer_rows=tuple(table_spec["footer_rows"]),
        cols=table_spec["cols"],
    )

    rows = kit.records(dataset_id)
    for record in rows:
        for field, text in record.items():
            if isinstance(text, str):
                record[field] = _INVALID_XML.sub("", text)

    if action == "fill_table":
        values: dict[str, str] = dict(params["values"])
        if params.get("group_by") is not None:
            rows = _group_rows(rows, params["group_by"], values)
        key_field: str | None = params.get("key")
        kit_key: dict[str, str] | None = None
        kit_values: dict[str, str] = dict(values)
        if key_field is not None:
            key_cols = [c for c, f in values.items() if f == key_field]
            if len(key_cols) != 1:
                raise StructuredError(
                    "invalid_key_field",
                    "key",
                    f"key='{key_field}' 无法唯一映射到 values 中的列。",
                    list(values.values()),
                )
            k_col = key_cols[0]
            kit_key = {k_col: key_field}
            del kit_values[k_col]

        eff_seq = params.get("seq")
        if eff_seq is None and table_spec.get("seq_col") and table_spec["seq_col"] not in values:
            eff_seq = table_spec["seq_col"]

        template_row = table_spec.get("example_row_num")
        keep_formula = (
            tuple(table_spec.get("template_formula_cols", [])) if template_row is not None else ()
        )
        footer_sum = bool(table_spec.get("footer_rows")) and bool(table_spec.get("auto_footer_sum"))

        t.fill(
            rows,
            key=kit_key,
            values=kit_values,
            seq=eff_seq,
            template_row=template_row,
            keep_formula=keep_formula,
            missing=params.get("missing", "blank"),
            footer_sum=footer_sum,
        )
        # If table has a non-template row_total_col and >=2 numeric filled columns, fill row sums.
        if rows and table_spec.get("row_total_cols"):
            numeric_cols = [
                col
                for col, fld in kit_values.items()
                if any(
                    isinstance(r.get(fld), (int, float)) and not isinstance(r.get(fld), bool)
                    for r in rows
                )
            ]
            _write_row_totals(
                t,
                len(rows),
                numeric_cols,
                list(table_spec.get("row_total_cols", [])),
                keep_formula,
                set(values.keys()),
                footer_sum,
            )

    elif action == "lookup_fill":
        t.lookup(
            rows,
            key_col=params["key_col"],
            key_field=params["key_field"],
            values=params["values"],
            missing=params.get("missing", "mark"),
        )
        last_evt = log.kit_log[-1] if log.kit_log else {}
        if rows and last_evt.get("matched", 0) == 0:
            fields = list(rows[0].keys()) if rows else []
            raise StructuredError(
                "lookup_zero_matches",
                "key_field",
                "匹配到 0 行，请核对键列与键字段。",
                fields,
            )

    elif action == "pivot_fill":
        row_field: str = params["row_field"]
        row_col: str = params["row_col"]
        category_field: str = params["category_field"]
        value_field: str = params["value_field"]
        eff_seq = params.get("seq")
        if eff_seq is None and table_spec.get("seq_col") and table_spec["seq_col"] != row_col:
            eff_seq = table_spec["seq_col"]

        # Pure-Python first-appearance pivot aggregation (zero pandas).
        grouped: dict[tuple[type[Any], Any], dict[str, int | float]] = {}
        categories: list[str] = []
        seen_cats: set[str] = set()
        for rec in rows:
            rk = rec.get(row_field)
            if rk is None or (isinstance(rk, str) and not rk.strip()):
                continue
            ck_raw = rec.get(category_field)
            if ck_raw is None:
                continue
            ck = str(ck_raw).strip()
            if not ck:
                continue
            if ck not in seen_cats:
                seen_cats.add(ck)
                categories.append(ck)
            num = _parse_number(rec.get(value_field), value_field)
            bucket = grouped.setdefault((type(rk), rk), {})
            bucket[ck] = bucket.get(ck, 0) + num

        if rows and (not grouped or not categories):
            raise StructuredError(
                "pivot_empty_groups",
                "row_field",
                "透视分组结果为空，请核对 row_field 与 category_field。",
                list(rows[0].keys()),
            )

        cand_cols = [c for c in table_spec["writable_cols"] if c != row_col and c != eff_seq]
        leaf_map = {c: table_spec["leaf_headers"].get(c, "") for c in cand_cols}
        full_headers = t.headers()
        full_map = {c: full_headers.get(c, "") for c in cand_cols}
        leaf_vals = [v for v in leaf_map.values() if v]
        header_map_for_match = (
            leaf_map
            if len(leaf_vals) == len(set(leaf_vals)) and len(leaf_vals) == len(cand_cols)
            else full_map
        )

        matched = kit.match(categories, header_map_for_match)
        unmatched_cats = [c for c in categories if c not in matched]
        if not matched or unmatched_cats or len(set(matched.values())) != len(categories):
            raise StructuredError(
                "pivot_category_unmatched",
                "category_field",
                "分类取值无法唯一匹配到候选表头列。",
                full_map,
            )

        value_map = {
            col: cat
            for cat, col in sorted(matched.items(), key=lambda kv: column_index_from_string(kv[1]))
        }
        pivoted_rows = [
            {"__row": rk, **{"v:" + k: v for k, v in vals.items()}}
            for (_, rk), vals in grouped.items()
        ]
        value_map = {col: "v:" + cat for col, cat in value_map.items()}

        template_row = table_spec.get("example_row_num")
        keep_formula = (
            tuple(table_spec.get("template_formula_cols", [])) if template_row is not None else ()
        )
        footer_sum = bool(table_spec.get("footer_rows")) and bool(table_spec.get("auto_footer_sum"))

        t.fill(
            pivoted_rows,
            key={row_col: "__row"},
            values=value_map,
            seq=eff_seq,
            template_row=template_row,
            keep_formula=keep_formula,
            missing=params.get("missing", "zero"),
            footer_sum=footer_sum,
        )
        _write_row_totals(
            t,
            len(pivoted_rows),
            list(value_map.keys()),
            list(table_spec.get("row_total_cols", [])),
            keep_formula,
            {row_col, *value_map.keys()},
            footer_sum,
        )
    else:
        raise StructuredError("unknown_action", "action", f"不支持的操作 '{action}'。")

    for note in params.get("notes", []):
        kit.note(note["title"], note["text"])
    kit.save()
    if io.output is None:
        raise ReadbackError("kit_save_missing")
    report, book = io.output
    event = next(e for e in report["kit_log"] if e["op"] in {"fill", "lookup"})
    source = pivoted_rows if action == "pivot_fill" else rows
    expected = len(source)
    if event["op"] == "fill" and event["count"] != expected:
        raise ReadbackError("row_count_mismatch")
    targets = event.get("rows", range(t.first, t.first + expected))
    saved = load_workbook(BytesIO(book), data_only=False)
    check = saved[t.ws.title]
    for row in targets:
        for col in event["fields"]:
            address = f"{col}{row}"
            if event["op"] == "fill":
                value = source[row - t.first].get(event["fields"][col])
                if value is None and col not in event["keys"] and (
                    params.get("missing", "zero" if action == "pivot_fill" else "blank") == "zero"
                ):
                    value = 0
                if isinstance(value, (float, int)) and abs(value) > 10**15:
                    value = str(value)
            else:
                value = t.ws[address].value
            actual = check[address].value
            if isinstance(value, str) and isinstance(actual, str):
                value, actual = _newlines(value), _newlines(actual)
            if value == "" and actual is None:
                continue
            if isinstance(value, float) and type(actual) in (float, int):
                if math.isclose(value, actual, rel_tol=1e-14):
                    continue
            if value != actual or isinstance(value, bool) != isinstance(actual, bool):
                raise ReadbackError("cell_readback_mismatch")
    sheets = [
        dict(name=ws.title, max_row=ws.max_row, max_column=ws.max_column) for ws in saved.worksheets
    ]
    saved.close()
    mapping = dict(params.get("values", {}))
    if action == "pivot_fill":
        mapping = {row_col: row_field, **{col: value_field for col in value_map}}
    return {"result": "ok", **report, "sheets": sheets, "mapping": mapping}, book


def main() -> None:
    if sys.platform == "linux":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024**2, 1536 * 1024**2))
        resource.setrlimit(resource.RLIMIT_CPU, (28, 30))
        resource.setrlimit(resource.RLIMIT_FSIZE, (20 * 1024**2, 20 * 1024**2))
    try:
        result, content = execute()
        Path("output.xlsx").write_bytes(content)
    except StructuredError as exc:
        result = exc.payload
    except ReadbackError as exc:
        result = {"result": "sheet_fill_error", "error_code": exc.args[0]}
    except IllegalCharacterError:
        result = {"result": "sheet_fill_error", "error_code": "illegal_character"}
    sys.stdout.buffer.write(json.dumps(result, allow_nan=False, default=str).encode())


if __name__ == "__main__":
    main()
