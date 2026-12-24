"""Calculate comparisons only from the retained, scope-checked views of this turn."""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.chat_sources import MultiSourceResult
    from app.infra.orchestration.agentscope_runtime.read_goals import ReadGoals

CAUSE_LIMIT = "已返回的数据只能说明数值和结构差异，未记录具体管理或业务成因，无法确认实际原因。"
_FIELDS = {"zc": ("registered", "在册"), "zy": ("in_custody", "实际在押")}
_LISTS = {
    "handling": "待办分类", "week": "逐日到期", "departments": "部门",
    "breakdown": "分项", "items": "明细", "rows": "明细", "categories": "类别",
}
_METRICS = {
    "count": "数量", "total": "合计", "in_count": "进入", "out_count": "离开",
    "in_prison": "在内", "registrations": "报名", "quota": "名额", "remaining": "剩余",
    "remaining_amount": "剩余额度", "budget_amount": "预算额", "exec_amount": "执行额",
    "amount": "金额", "value": "数值", "quantity": "数量",
}
_GROUPS = {"person": "人员", "vehicle": "车辆", "item": "物品"}


def _number(value: Any) -> Decimal | None:
    if type(value) not in (int, float):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _fmt(value: Decimal) -> str:
    return format(value.normalize(), "f") if value else "0"


def _rank(values: dict[str, Decimal], *, high: bool = False, limit: int = 5) -> str:
    ordered = sorted(values, key=values.__getitem__, reverse=high)
    # Include the entire tie at the cutoff. Compare before rounding any means.
    cutoff = values[ordered[min(limit, len(ordered)) - 1]]
    ties: dict[Decimal, list[str]] = defaultdict(list)
    for i, name in enumerate(ordered):
        if i >= limit and values[name] != cutoff:
            break
        ties[values[name]].append(name)
    return "、".join(
        "、".join(names) + (" 并列各 " if len(names) > 1 else " ") + _fmt(round(n, 2))
        for n, names in ties.items()
    )


def _add_series(
    allowed: set[str], values: dict[str, Decimal], *, shares: bool = False,
) -> None:
    allowed.update(map(_fmt, values.values()))
    allowed.update(str(i) for i in range(1, len(values) + 1))
    if not values:
        return
    total = sum(values.values(), Decimal(0))
    allowed.update((_fmt(total), _fmt(max(values.values()) - min(values.values()))))
    _rounded(allowed, total / len(values))
    if shares and total and min(values.values()) >= 0:
        for value in values.values():
            _rounded(allowed, value * 100 / total, "%")


def _rounded(allowed: set[str], value: Decimal, suffix: str = "") -> None:
    allowed.add(_fmt(value) + suffix)
    for places in (1, 2):
        allowed.add(_fmt(round(value, places)) + suffix)
        allowed.add(_fmt(value.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)) + suffix)


def _trend(
    goals: ReadGoals, rows: list[dict[str, Any]], allowed: set[str], lines: list[str],
) -> None:
    by_day = {row["date"]: row for row in rows}
    scope = "全监" if goals.all_units or not goals.unit else goals.unit
    for key, (field, label) in _FIELDS.items():
        values = {
            day: n for day in goals.days
            if (n := _number(by_day.get(day, {}).get(field))) is not None and n >= 0
        }
        _add_series(allowed, values)
        if key not in goals.custody:
            continue
        daily = "，".join(f"{day} {values.get(day, '未知')}" for day in goals.days)
        detail = f"{scope}{label}（人）：{daily}。"
        start, end = goals.days[0], goals.days[-1]
        if start in values and end in values:
            change = values[end] - values[start]
            allowed.update((_fmt(change), _fmt(abs(change))))
            detail += f"首尾净变化 {change:+} 人。"
        if values:
            detail += f"已知最高日 {_rank(values, high=True, limit=1)}，"
            detail += f"最低日 {_rank(values, limit=1)}。"
        lines.append(detail)
    if goals.difference:
        for day in goals.days:
            row = by_day.get(day, {})
            registered, custody = _number(row.get("registered")), _number(row.get("in_custody"))
            if registered is not None and custody is not None:
                gap = _fmt(registered - custody)
                allowed.add(gap)
                lines.append(f"{day} 在册与在押差额 {gap} 人。")


def _units(
    goals: ReadGoals, matrix: dict[str, dict[str, dict[str, Decimal]]],
    allowed: set[str], lines: list[str],
) -> None:
    days = sorted(matrix)
    last = matrix[days[-1]]
    for columns in matrix.values():
        for key, values in columns.items():
            _add_series(allowed, values, shares=key != "gap")
    for key in goals.custody:
        field, label = _FIELDS[key]
        series = {day: matrix[day][field] for day in days}
        if last[field]:
            lines.append(
                f"{days[-1]} {label}（人）最低：{_rank(last[field])}；"
                f"最高：{_rank(last[field], high=True)}。"
            )
        if len(days) < 2:
            continue
        means = {
            name: sum((series[d][name] for d in days), Decimal(0)) / len(days)
            for name in last[field] if all(name in series[d] for d in days)
        }
        if means:
            for mean in means.values():
                _rounded(allowed, mean)
            lines.append(
                f"已取 {len(days)} 天{label}日均（人）最低：{_rank(means)}；"
                f"最高：{_rank(means, high=True)}。"
            )
        changes = {
            name: value - series[days[0]][name] for name, value in last[field].items()
            if name in series[days[0]]
        }
        allowed.update(_fmt(n) for n in changes.values())
        drops = {name: -n for name, n in changes.items() if n < 0}
        allowed.update(map(_fmt, drops.values()))
        if drops:
            lines.append(
                f"{days[0]} 至 {days[-1]} {label}降幅最大（人）：{_rank(drops, high=True)}。"
            )
        elif changes:
            lines.append("首尾可比单位均未减少。")
    if last["gap"] and "zy" in goals.custody:
        lines.append(f"同日在册减实际在押，差额最大（人）：{_rank(last['gap'], high=True)}。")
        if "zc" not in goals.custody:
            lines.append(f"在册基数最低（人）：{_rank(last['registered'])}。人数少与近期减少需分开看。")


def _lists(data: dict[str, Any], allowed: set[str], lines: list[str]) -> None:
    for key, title in _LISTS.items():
        rows = data.get(key)
        if not isinstance(rows, list):
            continue
        groups: dict[tuple[str, str], dict[str, Decimal]] = defaultdict(dict)
        unknown: set[tuple[str, str]] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            label = next((row[k] for k in (
                "label", "name", "date", "department", "department_name", "category",
                "unit", "gate_name", "line_name", "title",
            ) if row.get(k)), None)
            if key == "breakdown" and row.get("department_name"):
                label = "/".join(str(row[k]) for k in (
                    "institution_name", "department_name", "gender",
                ) if row.get(k))
            if not label:
                continue
            group = _GROUPS.get(row.get("group", ""), "") if key == "categories" else ""
            if (rate := _number(row.get("exec_rate"))) is not None:
                _rounded(allowed, rate, "%")
            for metric, caption in _METRICS.items():
                if metric not in row:
                    continue
                n = _number(row[metric])
                if n is None:
                    unknown.add((group, caption))
                    continue
                values = groups[group, caption]
                name = str(label)
                if name in values:
                    name = f"{name}（第{len(values) + 1}项）"
                values[name] = n
        for group, caption in sorted(unknown):
            lines.append(f"{group}{title}{caption}有未知值，仅比较已知项。")
        for (group, caption), values in groups.items():
            _add_series(allowed, values, shares=True)
            spread = max(values.values()) - min(values.values())
            total = sum(values.values(), Decimal(0))
            share = ""
            if total and min(values.values()) >= 0:
                share = f"，单项最高占已知合计 {max(values.values()) * 100 / total:.1f}%"
            lines.append(
                f"{group}{title}{caption}：最高 {_rank(values, high=True)}，最低 {_rank(values)}，"
                f"极差 {_fmt(spread)}{share}。"
            )


def extract_and_compute(goals: ReadGoals, sources: MultiSourceResult) -> tuple[set[str], str]:
    allowed: set[str] = set()
    lines: list[str] = []
    matrix: dict[str, dict[str, dict[str, Decimal]]] = {}
    truncated = False
    for branch in sources.branches:
        if branch.status != "completed" or branch.retention != "normal" or branch.error_code:
            continue
        data = branch.data or {}
        truncated |= bool(branch.coverage and branch.coverage.truncated)
        cap = branch.capability_id
        if cap == "zhzx.list_daily_reports":
            _trend(goals, data.get("daily_totals", []), allowed, lines)
        elif cap == "zhzx.get_situation" and goals.all_units and data.get("units"):
            columns: dict[str, dict[str, Decimal]] = {"registered": {}, "in_custody": {}, "gap": {}}
            matrix[data["date"]] = columns
            for row in data["units"]:
                name = row["unit"]
                for field in ("registered", "in_custody"):
                    if (n := _number(row.get(field))) is not None and n >= 0:
                        columns[field][name] = n
                if name in columns["registered"] and name in columns["in_custody"]:
                    columns["gap"][name] = columns["registered"][name] - columns["in_custody"][name]
            if len(columns["gap"]) < len(data["units"]):
                lines.append(f"{data['date']} 部分单位人数或差额未知，比较仅含已知值。")
        else:
            lines.append(branch.summary)
            if cap == "zhzx.get_situation":
                data = next(iter(data.get("units", [])), {}) if goals.unit else {
                    key: data.get(key + "_total") for key, _ in _FIELDS.values()
                }
                registered = _number(data.get("registered"))
                custody = _number(data.get("in_custody"))
                if registered is not None and custody is not None:
                    allowed.add(_fmt(registered - custody))
            if goals.share and cap == "zhyw.get_summary":
                counts = data.get("counts", {})
                denominator = _number(counts.get("zc"))
                if denominator:
                    for key, value in counts.items():
                        if key != "zc" and (n := _number(value)) is not None:
                            _rounded(allowed, n * 100 / denominator, "%")
            for obj in (data, data.get("counts", {}), data.get("totals", {})):
                if isinstance(obj, dict):
                    for key, value in obj.items():
                        n = _number(value)
                        if not key.endswith("_id") and key != "id" and n is not None:
                            allowed.add(_fmt(n) + ("%" if key.endswith("_pct") else ""))
            _lists(data, allowed, lines)
    if matrix:
        _units(goals, matrix, allowed, lines)
    if truncated:
        lines.insert(0, "返回结果已截断，未覆盖全量，以下比较仅限已返回数据。")
    if goals.ask_cause:
        lines.append(CAUSE_LIMIT)
    return allowed, "\n".join(lines)


_CONTEXT = re.compile(
    r"\d{4}[-年/.]\d{1,2}[-月/.]\d{1,2}[日号]?|\d{1,2}月\d{1,2}[日号]|"
    r"\d+\s*(?:天|分?监区|监舍)|(?:第|(?<!目)(?<!当)前|后|倒数|[Tt][Oo][Pp])\s*\d+(?![\d.])|[Uu]8"
)
_NUMBER = re.compile(r"([+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*([%％]?)")


def verify_analytical_reply(text: str | None, allowed_numbers: set[str], goals: ReadGoals) -> bool:
    if not text or not text.strip() or len(text) > 4000 or not allowed_numbers:
        return False
    if goals.outside_summary(text) or (
        "sf_bysf" not in goals.summary and re.search(r"本月已(?:经)?释|sf_bysf", text)
    ):
        return False
    if goals.ask_cause and re.search(r"(?:可能|推测|猜测).{0,8}(?:因为|由于|导致|有关|造成)", text):
        return False
    body = _CONTEXT.sub(" ", text)
    if re.search(
        r"身份证|犯号|联系方式|姓名|百分之|"
        r"[零〇一二三四五六七八九十百千万两]+[余多]?[人名辆次件%]|\d[万亿]", body
    ):
        return False
    for value, percent in _NUMBER.findall(body):
        n = Decimal(value.replace(",", "").replace("−", "-"))
        if _fmt(n) + ("%" if percent else "") not in allowed_numbers:
            return False
    return True
