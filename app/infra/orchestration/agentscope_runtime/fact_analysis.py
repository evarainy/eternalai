"""Calculate comparisons only from the retained, scope-checked views of this turn."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any

from app.semantics.registry import exposure_for

if TYPE_CHECKING:
    from app.chat_sources import MultiSourceResult, SourceBranch
    from app.infra.orchestration.agentscope_runtime.read_goals import ReadGoals

CAUSE_LIMIT = "已返回的数据只能说明数值和结构差异，未记录具体管理或业务成因，无法确认实际原因。"
PARTIAL_NOTICE = "返回结果未覆盖全量，以下比较仅限已返回数据。"
_FIELDS = {"zc": ("registered", "在册"), "zy": ("in_custody", "实际在押")}
# Display captions only. Unfamiliar columns still participate under their original names.
_LABELS = {
    "handling": "待办分类", "week": "逐日到期", "departments": "部门",
    "breakdown": "分项", "items": "明细", "rows": "明细", "categories": "类别",
    "institutions": "机构", "age_groups": "年龄段", "daily": "逐日", "months": "月度",
    "summary": "汇总", "total_row": "合计", "gender": "性别", "male": "男", "female": "女",
    "overdue": "超期", "today": "今日", "tomorrow": "明日", "without_due": "未定期限",
    "oa_total": "OA 待办总数", "gate_types": "门岗应用类型",
    "mtd_output": "月累计产值", "est_month_output": "预估月产值",
    "est_month_per_capita": "预估月人均", "avg_headcount": "平均人数",
    "actual_output": "实际产值", "output_amount": "产值", "total_amount": "总金额",
    "exec_rate": "执行率", "remaining_rate": "剩余率", "monthly_rate": "月执行率",
    "cumulative_rate": "累计执行率", "registration_count": "报名人数",
    "quota_total": "总名额", "remaining_total": "剩余名额",
    "count": "数量", "total": "合计", "in_count": "进入", "out_count": "离开",
    "in_prison": "在内", "registrations": "报名", "quota": "名额", "remaining": "剩余",
    "remaining_amount": "剩余额度", "budget_amount": "预算额", "exec_amount": "执行额",
    "amount": "金额", "value": "数值", "quantity": "数量",
}
_GROUPS = {"person": "人员", "vehicle": "车辆", "item": "物品"}
_META = re.compile(
    r"(?:^|_)(?:ids?|zbid|code|no|index|seq|sequence|serial|sort|rank|order|page|page_size|"
    r"oa_sync|revision|returned_count|authoritative_count|raw_count|distinct_count|total_pages|"
    r"has_more|truncated|cursor|offset|limit|status_code|elapsed_ms|"
    r"year|month|day|date|time|timestamp|at|row_num|row_number|date_from|date_to|serial_number|"
    r"seq_no|position|序号|编号|编码|日期|时间)$|(?:Id|ID|Code|Time|Date|Index)$"
)
_MONEY = re.compile(r"(?:amount|output|per_capita|price|cost|budget|revenue|task|target|金额|产值)")
_SCALE = {"元": 1, "万元": 10000, "亿元": 100000000}


def is_partial_coverage(branch: SourceBranch) -> bool:
    coverage = branch.coverage
    # Daily totals span the entire query. Only the raw items are paginated.
    aggregated = branch.capability_id == "zhzx.list_daily_reports" and bool(
        (branch.data or {}).get("daily_totals")
    )
    return bool(coverage and (coverage.truncated or (coverage.has_more and not aggregated)))


def _number(value: Any) -> Decimal | None:
    if type(value) not in (int, float, Decimal):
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
    allowed: set[str], values: dict[str, Decimal], *, shares: bool = False, unit: str = "",
) -> None:
    if not values:
        return
    numbers = list(values.values())
    allowed.add(str(len(numbers)))
    total = sum(numbers, Decimal(0))
    mean = total / len(numbers)
    _rounded(allowed, mean)
    if unit in _SCALE and len(numbers) > 1:
        allowed.add(_fmt(round(mean, 2)) + unit)
    for n in (*numbers, total, max(numbers) - min(numbers), mean):
        _record(allowed, n, unit)
    for before, after in zip(numbers, numbers[1:], strict=False):
        _change(allowed, before, after, unit)
    if len(numbers) > 2:
        _change(allowed, numbers[0], numbers[-1], unit)
    if shares and total and min(numbers) >= 0:
        for value in numbers:
            _rounded(allowed, value * 100 / total, "%")


def _rounded(allowed: set[str], value: Decimal, suffix: str = "") -> None:
    allowed.add(_fmt(value) + suffix)
    for places in (0, 1, 2):
        allowed.add(_fmt(round(value, places)) + suffix)
        allowed.add(_fmt(value.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)) + suffix)


def _record(allowed: set[str], value: Decimal, unit: str) -> None:
    allowed.add(_fmt(value))
    if unit == "%":
        _rounded(allowed, value, "%")
    elif unit in _SCALE:
        # Changing the display scale must not change the amount.
        for target, scale in _SCALE.items():
            converted = value * _SCALE[unit] / scale
            allowed.add(_fmt(converted) + target)
            if unit == "元" and target == "万元":
                for places in (1, 2):
                    rounded = converted.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
                    allowed.add(_fmt(rounded) + target)


def _change(allowed: set[str], before: Decimal, after: Decimal, unit: str) -> None:
    delta = after - before
    for value in (delta, abs(delta)):
        _record(allowed, value, unit)
        if before:
            _rounded(allowed, value * 100 / before, "%")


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
        _add_series(allowed, values, shares=True)
        if key not in goals.custody:
            continue
        daily = "，".join(f"{day} {values.get(day, '未知')}" for day in goals.days)
        detail = f"{scope}{label}（人）：{daily}。"
        start, end = goals.days[0], goals.days[-1]
        if start in values and end in values:
            change = values[end] - values[start]
            detail += f"首尾净变化 {change:+} 人。"
        if values:
            detail += f"已知最高日 {_rank(values, high=True, limit=1)}，"
            detail += f"最低日 {_rank(values, limit=1)}。"
        lines.append(detail)
    for day in goals.days:
        row = by_day.get(day, {})
        registered, custody = _number(row.get("registered")), _number(row.get("in_custody"))
        if registered is not None and custody is not None:
            gap = _fmt(registered - custody)
            allowed.add(gap)
            if goals.difference:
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


def _dimension(row: dict[str, Any], key: str, position: int) -> str:
    if key == "breakdown" and row.get("department_name"):
        return "/".join(str(row[k]) for k in (
            "institution_name", "department_name", "gender",
        ) if row.get(k))
    for field in (
        "label", "name", "unit", "line_name", "institution", "institution_name",
        "department", "department_name", "category", "gate_name", "title",
        "age_group", "date", "work_date", "month",
    ):
        if type(row.get(field)) in (str, int) and row[field]:
            return str(row[field])
    return next((
        v for k, v in row.items()
        if isinstance(v, str) and v and k != "group" and not _META.search(k)
    ), f"第{position}项")


def _collect(
    data: dict[str, Any], allowed: set[str], lines: list[str],
    money: str, erp: bool, title: str = "",
) -> None:
    """Compare like columns within one list, never across branches or sibling lists."""
    scalars = []
    if isinstance(data.get("unit"), str) and data["unit"] in _SCALE:
        money = data["unit"]
    for key, value in data.items():
        if _META.search(key):
            continue
        label = _LABELS.get(key, key)
        if isinstance(value, dict):
            _collect(value, allowed, lines, money, erp, label)
        elif isinstance(value, list):
            allowed.add(str(len(value)))
            _compare_rows(key, value, allowed, lines, money, erp)
        elif (n := _number(value)) is not None:
            unit = _metric_unit(key, money)
            if erp and unit == "%":
                n *= 100
            _record(allowed, n, unit)
            scalars.append(f"{label} {_fmt(n)}{unit}")
    if scalars:
        lines.append((f"{title}：" if title else "") + "，".join(scalars) + "。")


def _metric_unit(key: str, money: str) -> str:
    if key.endswith(("_rate", "_pct", "_ratio")) or key in {"rate", "pct", "ratio"}:
        return "%"
    return money if _MONEY.search(key) or key == "weekly_actual" else ""


def _compare_rows(
    key: str, rows: list[Any], allowed: set[str], lines: list[str], money: str, erp: bool,
) -> None:
    title = _LABELS.get(key, key)
    groups: dict[tuple[str, str], dict[str, Decimal]] = defaultdict(dict)
    unknown: set[tuple[str, str]] = set()
    for i, item in enumerate(rows, 1):
        if isinstance(item, list):
            _collect({key: item}, allowed, lines, money, erp)
            continue
        row = item if isinstance(item, dict) else {key: item}
        name = _dimension(row, key, i)
        group = _GROUPS.get(row.get("group", ""), "") if key == "categories" else ""
        for metric, value in row.items():
            if _META.search(metric):
                continue
            if isinstance(value, (dict, list)):
                _collect({metric: value}, allowed, lines, money, erp, name)
            elif value is None:
                unknown.add((group, metric))
            elif (n := _number(value)) is not None:
                values = groups[group, metric]
                values[name if name not in values else f"{name}（第{i}项）"] = n
    if key in {"overdue", "today", "tomorrow"}:
        lines.append(f"{title} {len(rows)} 件。")
    for group, metric in sorted(unknown - groups.keys()):
        if metric in _LABELS:
            lines.append(f"{group}{title}{_LABELS[metric]}未知。")
    for (group, metric), values in groups.items():
        unit = _metric_unit(metric, money)
        if erp and unit == "%":
            values = {k: v * 100 for k, v in values.items()}
        _add_series(allowed, values, shares=unit != "%", unit=unit)
        caption = _LABELS.get(metric, metric) if metric != key else ""
        spread = max(values.values()) - min(values.values())
        total = sum(values.values(), Decimal(0))
        share = ""
        if unit != "%" and total and min(values.values()) >= 0:
            share = f"，单项最高占已知合计 {max(values.values()) * 100 / total:.1f}%"
        note = "有未知值，仅比较已知项，" if (group, metric) in unknown else ""
        lines.append(
            f"{group}{title}{caption}{f'（{unit}）' if unit else ''}：{note}"
            f"最高 {_rank(values, high=True)}，最低 {_rank(values)}，"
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
        cap = branch.capability_id or ""
        if not exposure_for(cap).allow_facts:
            continue
        data = branch.data or {}
        truncated |= is_partial_coverage(branch)
        if cap in {"work.list_assigned", "oa.list_pending_workflows"} and branch.coverage:
            for count in (branch.coverage.returned_count, branch.coverage.total):
                if count is not None:
                    allowed.add(str(count))
        if cap == "oa.list_pending_workflows" and isinstance(data.get("workflows"), list):
            # The source summary may already contain the titles appended by _oa_view.
            workflows = data["workflows"]
            allowed.add(str(len(workflows)))
            details = [f"OA 待办本次返回 {len(workflows)} 件。"]
            details.extend(f"· {row['title']}" for row in workflows[:8] if row.get("title"))
            if len(workflows) > 8:
                details.append(f"其余 {len(workflows) - 8} 条见本来源列表。")
            lines.append("\n".join(details))
            continue
        if cap == "menjin.list_gates" and data.get("items"):
            types = Counter(row.get("app_type_name") or "未标注" for row in data["items"])
            data = {"gate_types": [{"label": k, "count": v} for k, v in types.items()]}
        # The daily query is verified against the requested dates and aggregate level only.
        if cap == "zhzx.list_daily_reports":
            rows = [r for r in data.get("daily_totals", []) if r["date"] in goals.days]
            _trend(goals, rows, allowed, lines)
            data = {"daily_totals": rows}
        elif (
            cap == "zhzx.get_situation" and goals.custody and goals.all_units and data.get("units")
        ):
            if goals.police:
                lines.append(branch.summary)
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
                counts = next(iter(data.get("units", [])), {}) if goals.unit else {
                    key: data.get(key + "_total") for key, _ in _FIELDS.values()
                }
                registered = _number(counts.get("registered"))
                custody = _number(counts.get("in_custody"))
                if registered is not None and custody is not None:
                    allowed.add(_fmt(registered - custody))
            if goals.share and cap == "zhyw.get_summary":
                counts = data.get("counts", {})
                denominator = _number(counts.get("zc"))
                if denominator:
                    for key, value in counts.items():
                        if key != "zc" and (n := _number(value)) is not None:
                            _rounded(allowed, n * 100 / denominator, "%")
        money = "万元" if cap == "u8.get_budget" else "元"
        if branch.scope.get("unit") in _SCALE:
            money = branch.scope["unit"]
        # These views already have a scoped, human-readable digest.
        specialized = cap in {"zhzx.get_situation", "zhzx.list_daily_reports", "zhyw.get_summary"}
        _collect(data, allowed, [] if specialized else lines, money, cap.startswith("erp."))
    if matrix:
        _units(goals, matrix, allowed, lines)
    if truncated:
        lines.insert(0, PARTIAL_NOTICE)
    if goals.ask_cause:
        lines.append(CAUSE_LIMIT)
    return allowed, "\n".join(dict.fromkeys(lines))


_CONTEXT = re.compile(
    r"(?m)^[ \t]*\d+(?:[.)、](?!\d))|(?:^[ \t]*|[；;。\s])[（(][1-9][）)]|"
    r"(?<!\d)\d{4}[-/.]\d{1,2}[-/.]\d{1,2}[日号]?|"
    r"(?<!\d)\d{4}\s*年|(?<!\d)\d{1,2}\s*[月日号]|"
    r"(?<![\d.])(?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12]\d|3[01])(?![\d.人名件辆次%％元])|"
    r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?|"
    r"\d+\s*[-~～]\s*\d+\s*岁|\d+\s*(?:天|分?监区|监舍)|"
    r"(?:倒数第?|第|(?<!目)(?<!当)前|后)\s*[零〇一二三四五六七八九十百\d]+\s*[名个位家项类条]|"
    r"(?:第|倒数|(?i:top))\s*\d+(?![\d.])|[Uu]8"
)
_NUMBER = re.compile(
    r"((?:(?<!\d)[+−-])?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*([%％]|[万亿]?元)?"
)
_SPECULATION = re.compile(
    r"(?<!无法)(?<!不能)(?<!不要)(?<!严禁)(?<!不得)(?<!未)(?<!不)"
    r"(?:可能|推测|猜测).{0,8}(?:因为|由于|导致|有关|造成)"
)


def verify_analytical_reply(text: str | None, allowed_numbers: set[str], goals: ReadGoals) -> bool:
    if not text or not text.strip() or not allowed_numbers:
        return False
    if goals.outside_summary(text) or (
        "sf_bysf" not in goals.summary and re.search(r"本月已(?:经)?释|sf_bysf", text)
    ):
        return False
    if goals.ask_cause and _SPECULATION.search(text):
        return False
    body = _CONTEXT.sub(" ", text)
    if re.search(
        r"百分之|[零〇一二三四五六七八九十百千万两]+[余多]?[人名辆次件%]|\d\s*[万亿](?!元)", body
    ):
        return False
    for value, unit in _NUMBER.findall(body):
        n = Decimal(value.replace(",", "").replace("−", "-"))
        if _fmt(n) + unit.replace("％", "%") not in allowed_numbers:
            return False
    return True
