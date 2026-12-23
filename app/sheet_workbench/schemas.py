"""Three flat JSON tool schemas (strict additionalProperties: false) and validator."""

from __future__ import annotations

import json
from typing import Any

from app.ports.sheet_workbench import SheetNote
from app.sheet_workbench.snapshots import unsafe_text

_GROUP_GUIDANCE = (
    "若源数据集为明细行、目标表按某字段统计行数或汇总，请传 group_by 并在 values 中用 "
    '"$count" 表示计数，严禁将 ID/编号字段映射到数量列。'
)

SYSTEM_PROMPT = (
    "你是工作簿填表助手。根据用户需求、服务端已解析的候选表结构和数据快照元信息，"
    "用户明确要求填表时，先查数，再单独调用最合适的填表工具。\n"
    "工具选择规则：\n"
    "1. fill_table：默认源数据每行对应目标表一行（空白模板或覆盖 example_row 示例行）。"
    "values 填 {可写列字母: 精确源字段名}，涵盖所有要写入的数据列（含行名列和数值列），"
    "绝对不要放入 excluded_cols（序号列、公式/合计列、签名列、非锚点合并格）。"
    f"{_GROUP_GUIDANCE}"
    "若候选表含 example_row，必须传 key 为示例行匹配的行名源字段名（须已出现在 values 的值中）。"
    "若候选表含 seq_col 且需要编号，传 seq 为该序号列字母。\n"
    "2. lookup_fill：目标表有预填键列，按末级/简称回填右侧空列。"
    "传 key_col、key_field、values（不含 key_col）和 missing。\n"
    "3. pivot_fill：将长表按行名首次出现顺序分组透视求和。"
    "传 row_field、row_col（行名写入列字母，非序号列）、category_field、value_field；"
    "服务端自动匹配分类列并维护序号列、行内合计与表尾合计公式。\n"
    "严格使用候选表提供的 table_id、writable_cols 列字母和快照的精确字段名。"
    "若工具返回结构化错误，请根据 error_code、bad_field 和 valid_candidates 修正参数后重新调用。"
)

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "fill_table",
            "description": (
                "默认将宽表或明细数据集按原顺序逐行写入目标表（空白模板或覆盖示例行），"
                "自动处理扩行、序号、示例行校准、模板公式复制与表尾纵向合计。"
                f"{_GROUP_GUIDANCE}"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "table_id": {
                        "type": "string",
                        "description": "候选表 ID，例如 't1'",
                    },
                    "dataset_id": {
                        "type": "string",
                        "description": "数据快照 ID，例如 'd1'",
                    },
                    "values": {
                        "type": "object",
                        "minProperties": 1,
                        "additionalProperties": {"type": "string"},
                        "description": (
                            "列映射字典 {目标可写列字母: 源数据精确字段名}，包含要写入的全部数据列"
                            "（含行名列与数值列），不可包含序号列、公式/合计列或签名列。"
                        ),
                    },
                    "group_by": {
                        "type": ["string", "null"],
                        "description": (
                            "分组源字段名，按首次出现顺序成行。values 中该字段填分组键，"
                            '其余源字段求和。例如 group_by="app_type"，'
                            'values={"A":"app_type","B":"$count"}。'
                        ),
                    },
                    "key": {
                        "type": "string",
                        "description": (
                            "可选。若候选表含 example_row（示例行）则必填：指定用于示例行校准的"
                            "行名源字段名（须已在 values 的值中，如 '单位'）。"
                        ),
                    },
                    "seq": {
                        "type": "string",
                        "description": "序号列字母，须与 seq_col 一致。",
                    },
                    "missing": {
                        "type": "string",
                        "enum": ["blank", "zero"],
                        "description": "缺失值留空（默认）或填 0。",
                    },
                },
                "required": ["table_id", "dataset_id", "values"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_fill",
            "description": (
                "按目标表已预填的键列（prefilled_key_rows）顺序，从数据集中按部门路径末级或简称"
                "查找匹配并回填指定目标列，不改动原键列顺序，未命中按 missing 处理。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "table_id": {
                        "type": "string",
                        "description": "候选表 ID，例如 't1'",
                    },
                    "dataset_id": {
                        "type": "string",
                        "description": "数据快照 ID，例如 'd1'",
                    },
                    "key_col": {
                        "type": "string",
                        "description": "工作表中已预填键值的列字母，例如 'A'。",
                    },
                    "key_field": {
                        "type": "string",
                        "description": "数据集中用于匹配的键字段名，例如 '部门'。",
                    },
                    "values": {
                        "type": "object",
                        "minProperties": 1,
                        "additionalProperties": {"type": "string"},
                        "description": "{目标列字母: 源字段名}，不含 key_col。",
                    },
                    "missing": {
                        "type": "string",
                        "enum": ["mark", "blank"],
                        "description": "未匹配时默认标记，也可留空。",
                    },
                },
                "required": ["table_id", "dataset_id", "key_col", "key_field", "values"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pivot_fill",
            "description": (
                "按行字段首次出现顺序分组，按分类字段透视求和，"
                "自动匹配横表分类表头列写入，同时由服务端维护序号列及行内/表尾合计公式。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "table_id": {
                        "type": "string",
                        "description": "候选表 ID，例如 't1'",
                    },
                    "dataset_id": {
                        "type": "string",
                        "description": "数据快照 ID，例如 'd1'",
                    },
                    "row_field": {
                        "type": "string",
                        "description": "长表中的行分组字段名（按首次出现顺序成行），例如 '科室'。",
                    },
                    "row_col": {
                        "type": "string",
                        "description": "行分组名称写入的目标可写列字母，例如 'B'（不能是序号列）。",
                    },
                    "category_field": {
                        "type": "string",
                        "description": "透视分类字段，将匹配目标表头。",
                    },
                    "value_field": {
                        "type": "string",
                        "description": "长表中用于分组求和的数值字段名，例如 '人数'。",
                    },
                    "seq": {
                        "type": "string",
                        "description": "序号列字母，省略时自动维护。",
                    },
                    "missing": {
                        "type": "string",
                        "enum": ["blank", "zero"],
                        "description": "可选。交叉空缺值填充方式：'zero'（默认）或 'blank'。",
                    },
                },
                "required": [
                    "table_id",
                    "dataset_id",
                    "row_field",
                    "row_col",
                    "category_field",
                    "value_field",
                ],
                "additionalProperties": False,
            },
        },
    },
]

_NOTES = {
    "type": "array",
    "maxItems": 20,
    "description": "表头口径与实际来源不一致时，明确标注两者差异。",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["title", "text"],
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 80},
            "text": {"type": "string", "minLength": 1, "maxLength": 400},
        },
    },
}
FILL_TOOLS = {tool["function"]["name"]: tool["function"] for tool in TOOLS}
for spec in FILL_TOOLS.values():
    spec["parameters"]["properties"]["notes"] = _NOTES


def params_too_large(params: dict[str, Any]) -> bool:
    return len(json.dumps(params, ensure_ascii=False, separators=(",", ":")).encode()) > 5632


def validate_tool_call(
    params: dict[str, Any],
    tables: dict[str, dict[str, Any]],
    datasets: dict[str, list[str]],
) -> dict[str, Any] | None:
    """Return actionable corrections only. Never accept a caller-provided range or formula."""

    def error(code: str, field: str, message: str, choices: Any) -> dict[str, Any]:
        return dict(error_code=code, bad_field=field, message=message, valid_candidates=choices)

    name, args = params["action"], params["arguments"]
    schema = FILL_TOOLS[name]["parameters"]
    properties = schema["properties"]
    for key in args.keys() - properties.keys():
        return error("unexpected_fields", key, "请去掉多余参数。", list(properties))
    for key in schema["required"]:
        if key not in args:
            return error("missing_required_field", key, "请补充必填参数。", schema["required"])
    if params_too_large(params):
        return error("sheet_fill_params_invalid", "notes", "请精简备注或列映射后重试。", [])
    for key, value in args.items():
        if key in ("values", "notes") or (key == "group_by" and value is None):
            continue
        choices = properties[key].get("enum")
        if not isinstance(value, str) or not value.strip() or (choices and value not in choices):
            return error("invalid_argument", key, "请使用有效的字符串参数。", choices or [])
    if "notes" in args:
        notes = args["notes"]
        try:
            if not isinstance(notes, list) or len(notes) > 20:
                raise ValueError
            for item in notes:
                note = SheetNote.model_validate(item)
                if any(unsafe_text(s) for s in (note.title, note.text)):
                    raise ValueError
        except ValueError:
            return error("invalid_notes", "notes", "请填写脱敏口径说明。", ["title", "text"])

    table = tables.get(args["table_id"])
    if table is None:
        return error("invalid_table_id", "table_id", "请选择候选表。", list(tables))
    fields = datasets.get(args["dataset_id"])
    if fields is None:
        return error("invalid_dataset_id", "dataset_id", "请选择可用数据集。", list(datasets))
    group_by = args.get("group_by")
    if group_by is not None and (group_by not in fields or group_by == "$count"):
        return error("unknown_source_field", "group_by", "请使用精确源字段名。", fields)
    writable = table["writable_cols"]
    if "seq" in args and args["seq"] != table["seq_col"]:
        return error("invalid_seq_col", "seq", "请使用表内序号列或省略。", [table["seq_col"]])
    for field in ("row_field", "category_field", "value_field", "key_field"):
        if field in args and args[field] not in fields:
            return error("unknown_source_field", field, "请使用精确源字段名。", fields)
    if name == "pivot_fill":
        if args["row_col"] not in writable:
            return error("invalid_row_col", "row_col", "请选择可写行名列。", writable)
        if len({args["row_field"], args["category_field"], args["value_field"]}) != 3:
            return error("duplicate_pivot_fields", "category_field", "透视字段不可重复。", fields)
        return None

    key_col = args.get("key_col")
    if name == "lookup_fill":
        if not table["existing_data_row_count"]:
            return error(
                "no_existing_rows_for_lookup",
                "table_id",
                "没有预填键行。",
                ["fill_table", "pivot_fill"],
            )
        prefilled = table["prefilled_key_rows"]
        if key_col not in table["all_cols"] or (prefilled and key_col != prefilled["col"]):
            return error(
                "invalid_key_col",
                "key_col",
                "请选择预填键列。",
                [prefilled["col"]] if prefilled else writable,
            )
    values = args["values"]
    if not isinstance(values, dict) or not values:
        return error("invalid_values", "values", "请传非空列映射。", writable)
    value_fields = [*fields, "$count"] if group_by is not None else fields
    for col, field_name in values.items():
        if col == key_col or col not in writable:
            return error(
                "key_col_in_values" if col == key_col else "column_not_writable",
                f"values.{col}",
                "不可覆盖此列。",
                [c for c in writable if c != key_col],
            )
        if not isinstance(field_name, str) or field_name not in value_fields:
            return error("unknown_source_field", f"values.{col}", "请选择源字段。", value_fields)
    if name == "fill_table" and ("key" in args or table["example_row_num"] is not None):
        if list(values.values()).count(args.get("key")) != 1:
            return error(
                "invalid_key_field",
                "key",
                "示例行键须唯一对应 values 中的字段。",
                list(values.values()),
            )
    return None
