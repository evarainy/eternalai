"""Safe model feedback. Neither retries nor policy decisions live here."""

import json

_RECEIPTS = {
    "batch_overflow": ("批次超限", "每批最多6项，本项未执行。", "下一批补查该项。"),
    "tool_not_exposed": ("不可用", "工具未暴露。", "只用可见工具，有工具组时先激活。"),
    "pagination_not_exposed": ("分页受限", "首屏不接受分页参数。", "移除分页参数。"),
    "tool_input_rejected": ("参数错误", "输入未通过校验。", "请按可见参数提交有效对象。"),
    "exclusive_call_required": ("调用冲突", "本项须独占。", "请单独调用。"),
    "duplicate_call": ("重复", "相同条件或调用标识重复。", "核对已有结果。"),
    "duplicate_success_call": ("重复", "相同条件已有结果。", "沿用已有结果。"),
    "needs_binding_scope": ("需选择", "绑定或查询范围不明确。", "请用户明确范围，本轮停止。"),
    "erp_invalid_dept": ("对象不匹配", "分公司无效。", "核对分公司目录，产线用产线筛选。"),
    "scope_mode_required": ("范围待确认", "须明确范围。", "传 previous 延续或 new 新查。"),
    "no_previous_matter": ("范围不兼容", "无兼容的已核实事项。", "传 new 并填写完整范围。"),
    "unknown_table": ("表名错误", "证据无此表。", "使用证据头中的表名。"),
    "unknown_field": ("列名错误", "该表缺少指定列。", "核对证据头的可用列。"),
    "numeric_field_required": ("非数值列", "需要可计算数值。", "核对数值列和比较对象。"),
    "null_value_in_numeric_field": ("空值", "数值列含空值。", "先用 filters 排除空值再算。"),
    "invalid_predicate": ("筛选错误", "比较条件不合法。", "value 和 other_field 二选一。"),
    "incompatible_measure": ("口径冲突", "对象、单位或口径不一致。", "按冲突维度分组。"),
    "partial_scope_required": ("覆盖不全", "仅能计算返回行。", "scope 设为本次返回并注明。"),
    "invalid_denominator": ("分母无效", "分母缺失或不唯一。", "指定同证据单行分母表。"),
    "zero_denominator": ("分母为零", "比例未知。", "保留原始值。"),
    "u8_captcha_required": ("需本人操作", "需要验证码。", "本人验证后再查，本轮停止。"),
    "single_day_required": ("范围受限", "无法限定在指定单日。", "仅查询指定当天。"),
    "detail_not_requested": ("明细受限", "未明确请求明细。", "停止查询该明细。"),
    "policy_denied": ("受限", "无权查询。", "本轮停止。"),
    "compute_output_too_large": ("结果过大", "超出展示限制。", "缩小范围或先聚合。"),
    "blocked": ("查询受阻", "本轮已受阻。", "勿重试，请继续其他独立查询。"),
}
_DEFAULT = ("未完成", "调用未完成。", "核对参数、字段与范围，继续其他独立查询。")


def render_receipt(code: str, **details: object) -> str:
    category, message, action = _RECEIPTS.get(code, _DEFAULT)
    return json.dumps({
        "error_code": code if code.isidentifier() and code.isascii() else "tool_input_rejected",
        "category": category, "message": message, "next_action": action,
        **{k: v for k, v in details.items() if k in {"tables", "fields", "numeric_fields"}},
    }, ensure_ascii=False)
