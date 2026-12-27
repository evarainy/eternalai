"""Build and read-back verify a clean Excel workbook from a verified chat dataset."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from io import BytesIO

import xlsxwriter  # type: ignore[import-untyped]
from openpyxl import load_workbook  # type: ignore[import-untyped]

from app.dataset_export import DatasetExportPlan
from app.turn_datasets import format_decimal, parse_decimal, sum_decimals

NOTE_SHEET = "数据来源说明"
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
_SHEET_FORBIDDEN = re.compile(r"[\[\]:*?/\\]")
_FILENAME_FORBIDDEN = re.compile(r'[\\/:*?"<>|]')
_NUMERIC_CELL = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+)?$")


def _sheet_name(title: str) -> str:
    cleaned = _SHEET_FORBIDDEN.sub("_", title).strip()
    if not cleaned or cleaned == NOTE_SHEET:
        return "查询结果"
    return cleaned[:28]


def _parse_numeric(text: str) -> int | float | None:
    if _NUMERIC_CELL.fullmatch(text) is None:
        return None
    if len(text.lstrip("-").replace(".", "")) > 15:
        return None
    if "." in text:
        val = float(text)
        if not math.isfinite(val):
            return None
        return 0.0 if val == 0 else val
    int_val = int(text)
    return 0 if int_val == 0 else int_val


def _column_totals(
    plan: DatasetExportPlan, rows: Sequence[Mapping[str, str | None]]
) -> list[str | None]:
    totals: list[str | None] = []
    for col in plan.columns:
        nums = []
        all_numeric = True
        for row in rows:
            raw = row.get(col.field)
            if raw is None or not raw.strip():
                continue
            stripped = raw.strip()
            if _NUMERIC_CELL.fullmatch(stripped) is None:
                all_numeric = False
                break
            dec = parse_decimal(stripped)
            if dec is None:
                all_numeric = False
                break
            nums.append(dec)
        totals.append(format_decimal(sum_decimals(nums)) if all_numeric and nums else None)
    return totals


def _display_width(text: str) -> int:
    return sum(2 if ord(ch) > 127 else 1 for ch in text)


def build_dataset_export_xlsx(
    plan: DatasetExportPlan,
    rows: Sequence[Mapping[str, str | None]],
    *,
    generated_at: datetime,
) -> bytes:
    buffer = BytesIO()
    workbook = xlsxwriter.Workbook(
        buffer,
        {
            "in_memory": True,
            "strings_to_formulas": False,
            "strings_to_numbers": False,
            "strings_to_urls": False,
        },
    )
    title_fmt = workbook.add_format(
        {
            "bold": True,
            "font_size": 14,
            "align": "center",
            "valign": "vcenter",
            "bg_color": "#EEF4FA",
            "border": 1,
        }
    )
    header_fmt = workbook.add_format(
        {
            "bold": True,
            "align": "center",
            "valign": "vcenter",
            "bg_color": "#F5F7FA",
            "border": 1,
        }
    )
    text_fmt = workbook.add_format({"border": 1, "valign": "vcenter"})
    num_fmt = workbook.add_format({"border": 1, "align": "right", "valign": "vcenter"})
    seq_fmt = workbook.add_format({"border": 1, "align": "center", "valign": "vcenter"})
    total_label_fmt = workbook.add_format(
        {"bold": True, "border": 1, "align": "center", "valign": "vcenter", "bg_color": "#FAFAFA"}
    )
    total_num_fmt = workbook.add_format(
        {"bold": True, "border": 1, "align": "right", "valign": "vcenter", "bg_color": "#FAFAFA"}
    )

    sheet = workbook.add_worksheet(_sheet_name(plan.title))
    col_offset = 1 if plan.include_seq else 0
    total_cols = col_offset + len(plan.columns)
    widths = [8] * total_cols

    sheet.set_row(0, 28)
    if total_cols > 1:
        sheet.merge_range(0, 0, 0, total_cols - 1, plan.title, title_fmt)
    else:
        sheet.write_string(0, 0, plan.title, title_fmt)

    sheet.set_row(1, 22)
    if plan.include_seq:
        sheet.write_string(1, 0, "序号", header_fmt)
        widths[0] = 8
    for idx, col in enumerate(plan.columns):
        sheet.write_string(1, col_offset + idx, col.label, header_fmt)
        widths[col_offset + idx] = max(widths[col_offset + idx], _display_width(col.label) + 4)

    for row_num, row in enumerate(rows, start=1):
        excel_row = row_num + 1
        if plan.include_seq:
            sheet.write_number(excel_row, 0, row_num, seq_fmt)
        for idx, col in enumerate(plan.columns):
            raw = row.get(col.field)
            text = "" if raw is None else raw
            widths[col_offset + idx] = max(widths[col_offset + idx], _display_width(text) + 3)
            numeric = _parse_numeric(text) if text else None
            if numeric is not None:
                sheet.write_number(excel_row, col_offset + idx, numeric, num_fmt)
            else:
                sheet.write_string(excel_row, col_offset + idx, text, text_fmt)

    if plan.include_total_row:
        totals = _column_totals(plan, rows)
        footer_row = len(rows) + 2
        if plan.include_seq:
            sheet.write_string(footer_row, 0, "合计", total_label_fmt)
        for idx, total_text in enumerate(totals):
            col_idx = col_offset + idx
            if not plan.include_seq and idx == 0 and total_text is None:
                sheet.write_string(footer_row, col_idx, "合计", total_label_fmt)
                continue
            if total_text is None:
                sheet.write_string(footer_row, col_idx, "", total_label_fmt)
            else:
                numeric = _parse_numeric(total_text)
                if numeric is not None:
                    sheet.write_number(footer_row, col_idx, numeric, total_num_fmt)
                else:
                    sheet.write_string(footer_row, col_idx, total_text, total_num_fmt)
                widths[col_idx] = max(widths[col_idx], _display_width(total_text) + 3)

    for idx, width in enumerate(widths):
        sheet.set_column(idx, idx, min(max(width, 10), 42))

    note = workbook.add_worksheet(NOTE_SHEET)
    lines = [
        f"表格标题：{plan.title}",
        f"数据来源：{plan.source_label}",
        f"导出行数：{len(rows)}",
        f"生成时间：{generated_at.strftime(_TIME_FORMAT)}",
        (
            "完整性提示：源系统返回存在分页或截断，仅导出当前已获取部分。"
            if plan.dataset_truncated
            else "完整性提示：数据来自系统实时只读查询结果，未经模型手工改写。"
        ),
    ]
    for row_idx, line in enumerate(lines):
        note.write_string(row_idx, 0, line)
    note.set_column(0, 0, 68)
    workbook.close()
    return buffer.getvalue()


def verify_dataset_export_xlsx(
    content: bytes, plan: DatasetExportPlan, rows: Sequence[Mapping[str, str | None]]
) -> bool:
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=False)
    try:
        sheet = workbook[_sheet_name(plan.title)]
        col_offset = 1 if plan.include_seq else 0
        expected_headers = (["序号"] if plan.include_seq else []) + [
            col.label for col in plan.columns
        ]
        sheet_rows = sheet.iter_rows(values_only=True)
        next(sheet_rows, None)  # Title
        headers = next(sheet_rows, None)
        if headers is None or list(headers[: len(expected_headers)]) != expected_headers:
            return False
        for idx, data_row in enumerate(rows):
            actual = next(sheet_rows, None)
            if actual is None or len(actual) < len(expected_headers):
                return False
            if plan.include_seq and actual[0] != idx + 1:
                return False
            for col_idx, col in enumerate(plan.columns):
                raw = data_row.get(col.field)
                text = "" if raw is None else raw
                expected: object = _parse_numeric(text) if text else ""
                if expected is None:
                    expected = text
                cell_value = actual[col_offset + col_idx]
                actual_val = "" if cell_value is None else cell_value
                if actual_val != expected:
                    return False
        if plan.include_total_row:
            actual_footer = next(sheet_rows, None)
            if actual_footer is None or len(actual_footer) < len(expected_headers):
                return False
            totals = _column_totals(plan, rows)
            if plan.include_seq and actual_footer[0] != "合计":
                return False
            for col_idx, total_text in enumerate(totals):
                actual_cell = actual_footer[col_offset + col_idx]
                actual_val = "" if actual_cell is None else actual_cell
                if not plan.include_seq and col_idx == 0 and total_text is None:
                    if actual_val != "合计":
                        return False
                    continue
                if total_text is None:
                    if actual_val != "":
                        return False
                else:
                    expected_total: object = _parse_numeric(total_text)
                    if expected_total is None:
                        expected_total = total_text
                    if actual_val != expected_total:
                        return False
        return next(sheet_rows, None) is None
    finally:
        workbook.close()


def dataset_export_filename(title: str, generated_at: datetime) -> str:
    safe = _FILENAME_FORBIDDEN.sub("_", title).strip() or "查询结果"
    return f"{safe[:40]}_{generated_at:%Y%m%d_%H%M}.xlsx"


__all__ = (
    "build_dataset_export_xlsx",
    "dataset_export_filename",
    "verify_dataset_export_xlsx",
)
