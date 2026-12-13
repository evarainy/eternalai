"""Resolve notice deadlines against the original text and a Beijing clock."""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from app.ports.work_object_search import SEARCH_WHITESPACE

BEIJING = ZoneInfo("Asia/Shanghai")
DueStatus = Literal["resolved", "none", "past", "date_only", "ambiguous", "contradictory"]

_DIGIT_CHARS = "0123456789零〇一二两三四五六七八九十"
_NUMBER = rf"[{_DIGIT_CHARS}]+"
_YEAR = r"[0-9零〇一二三四五六七八九]{4}"
_EXPLICIT_DATE = (
    rf"(?:(?P<year>{_YEAR})年|(?P<relative_year>今年|明年|去年|前年|后年))?"
    rf"(?P<month>{_NUMBER})月(?P<day>{_NUMBER})[日号]"
)
_NUMERIC_DATE = rf"(?P<year>{_YEAR})[-/](?P<month>{_NUMBER})[-/](?P<day>{_NUMBER})"
_DAY = {"今天": 0, "今日": 0, "当天": 0, "明天": 1, "明日": 1, "后天": 2}
_MONTH_END = r"本月[底末]|月底|下月[底末]"
_WEEKDAY = r"(?:(?P<week>[本这下上])个?)?(?:周|星期|礼拜)(?P<weekday>[一二三四五六日天])"
_PERIODS = {
    "凌晨": range(0, 6), "早上": range(5, 12), "早晨": range(5, 12),
    "上午": range(6, 12), "中午": range(11, 14), "下午": range(12, 19),
    "傍晚": range(17, 20), "晚上": range(18, 24), "晚间": range(18, 24),
}
_PERIOD = "|".join(_PERIODS)
_CLOCK = (
    rf"(?P<period>{_PERIOD})?(?P<hour>{_NUMBER})"
    rf"(?:[:：](?P<colon_minute>[0-9]{{2}})(?![0-9:：])"
    rf"|[点时](?:(?P<flag>半|整)|(?P<minute>{_NUMBER})分)?(?![0-9零〇一二两三四五六七八九十]))"
)
_SUFFIX = r"以前|之前|截止|前(?!后)"
_WORKDAY_EDGE = rf"上午下班|(?:下午)?下班|中午(?=(?:{_SUFFIX}))"
_WORKDAY_EDGE_SPECS: dict[str, tuple[time, str, range]] = {
    "上午下班": (time(12, 0), "上午下班前", range(11, 14)),
    "下班": (time(17, 0), "下班前", range(12, 22)),
    "下午下班": (time(17, 0), "下午下班前", range(12, 22)),
    "中午": (time(12, 0), "中午前", range(11, 14)),
}
# Keep incomplete qualifiers attached, so a shorter model excerpt cannot bypass them.
_VAGUE = (
    rf"{_YEAR}年(?:{_NUMBER}月)?|{_NUMBER}月|今年|明年|去年|前年|后年|"
    rf"[本这下上]个?(?:周|星期|礼拜|月)|"
    rf"[本这下上](?=[本这下上]+个?(?:周|星期|礼拜|月)|[{_DIGIT_CHARS}]|"
    rf"{'|'.join(_DAY)}|今年|明年|去年|前年|后年)|{_PERIOD}|大后天|近期|尽快"
)
_AFTER = r"前后|左右|以后|之后|后"
_TOKENS = {
    kind: re.compile(pattern)
    for kind, pattern in (
        ("calendar", _EXPLICIT_DATE), ("numeric", _NUMERIC_DATE), ("day", "|".join(_DAY)),
        ("month_end", _MONTH_END), ("weekday", _WEEKDAY), ("clock", _CLOCK),
        ("workday_edge", _WORKDAY_EDGE), ("suffix", _SUFFIX), ("vague", _VAGUE), ("after", _AFTER),
    )
}
_TOKEN = {
    kind: re.sub(r"\(\?P<\w+>", "(?:", pattern.pattern) for kind, pattern in _TOKENS.items()
}
_ATOM = rf"(?>{'|'.join(_TOKEN.values())})"
_START = "|".join(pattern for kind, pattern in _TOKEN.items() if kind not in {"suffix", "after"})
_GROUP = rf"[（(](?:{_ATOM} *)++[）)]"
_EXPRESSION = re.compile(rf"(?:{_GROUP}|(?>{_START}))(?: *(?:{_ATOM}|{_GROUP}))*")
_WRAPPERS = re.compile(r"[（）()]")
_DIGITS = str.maketrans("零〇一二两三四五六七八九", "001223456789")


@dataclass(frozen=True)
class NoticeDue:
    status: DueStatus
    raw_expression: str | None = None
    due_at: datetime | None = None
    beijing_display: str | None = None
    resolved_date: str | None = None
    message: str | None = None


def _number(value: str) -> int:
    if "十" in value:
        tens, units = value.split("十")
        return 10 * int(tens.translate(_DIGITS) or "1") + int(units.translate(_DIGITS) or "0")
    return int(value.translate(_DIGITS))


def _clock(match: re.Match[str]) -> time:
    hour = _number(match["hour"])
    minute = _number(match["colon_minute"] or match["minute"] or "0")
    if match["flag"] == "半":
        minute = 30
    if period := match["period"]:
        allowed = _PERIODS[period]
        if hour not in allowed and 1 <= hour < 12 and hour + 12 in allowed:
            hour += 12
        if hour not in allowed:
            raise ValueError("hour conflicts with period")
    return time(hour, minute)


def _resolve_yearless_date(
    month: int, day_num: int, today_year: int, relative_weekdays: set[tuple[int, date]]
) -> date:
    if relative_weekdays:
        years = {
            (rel_date + timedelta(days=delta)).year
            for _, rel_date in relative_weekdays
            for delta in (-7, 0, 7)
        }
        matched: list[date] = []
        for year in sorted(years):
            try:
                candidate = date(year, month, day_num)
            except ValueError:
                continue
            if all(
                candidate.weekday() == wd and abs((candidate - rel_date).days) <= 7
                for wd, rel_date in relative_weekdays
            ):
                matched.append(candidate)
        if len(matched) == 1:
            return matched[0]
    return date(today_year, month, day_num)


def _resolve(
    expression: str, raw: str, now: datetime, *, unqualified_reference_day: bool
) -> NoticeDue:
    today = now.date()
    monday = today - timedelta(days=today.weekday())
    calendar_dates: set[date] = set()
    yearless_calendar: list[tuple[int, int]] = []
    fixed_dates: set[date] = set()
    relative_weekdays: set[tuple[int, date]] = set()
    bare_weekdays: set[int] = set()
    times: set[time] = set()
    clock_periods: set[str | None] = set()
    workday_edges: list[tuple[str, time, str, range]] = []
    same_day = False
    unparsed = False
    text = _WRAPPERS.sub("", expression)
    position = 0
    try:
        while position < len(text):
            for kind, pattern in _TOKENS.items():
                if match := pattern.match(text, position):
                    break
            else:
                unparsed = True
                break
            position = match.end()
            if text[position:position + 1] == " ":
                position += 1
            if kind in {"calendar", "numeric"}:
                if kind == "numeric" and "-" in match[0] and "/" in match[0]:
                    unparsed = True
                    continue
                month, day_num = _number(match["month"]), _number(match["day"])
                if match["year"]:
                    calendar_dates.add(date(_number(match["year"]), month, day_num))
                elif kind == "calendar" and match["relative_year"]:
                    year = today.year + {
                        "今年": 0, "明年": 1, "去年": -1, "前年": -2, "后年": 2
                    }[match["relative_year"]]
                    calendar_dates.add(date(year, month, day_num))
                else:
                    yearless_calendar.append((month, day_num))
            elif kind == "day":
                if match[0] == "当天":
                    same_day = True
                else:
                    fixed_dates.add(today + timedelta(days=_DAY[match[0]]))
            elif kind == "month_end":
                year, month = today.year, today.month
                if match[0].startswith("下"):
                    year, month = year + (month == 12), month % 12 + 1
                fixed_dates.add(date(year, month, monthrange(year, month)[1]))
            elif kind == "weekday":
                weekday = "一二三四五六日".index(match["weekday"].replace("天", "日"))
                week = match["week"]
                if week in {"本", "这", "下"}:
                    relative_weekdays.add(
                        (weekday, monday + timedelta(days=weekday + (7 if week == "下" else 0)))
                    )
                elif not week:
                    bare_weekdays.add(weekday)
                else:
                    unparsed = True
            elif kind == "clock":
                times.add(_clock(match))
                clock_periods.add(match["period"])
            elif kind == "workday_edge":
                edge_time, edge_label, allowed = _WORKDAY_EDGE_SPECS[match[0]]
                workday_edges.append((match[0], edge_time, edge_label, allowed))
            elif kind in {"vague", "after"}:
                unparsed = True
        for month, day_num in yearless_calendar:
            calendar_dates.add(
                _resolve_yearless_date(month, day_num, today.year, relative_weekdays)
            )
    except (ValueError, OverflowError):
        return NoticeDue("contradictory", raw, message="原文日期或时刻有冲突，请人工确认。")

    if (
        same_day
        and not (calendar_dates or fixed_dates or relative_weekdays or bare_weekdays)
        and unqualified_reference_day
    ):
        fixed_dates.add(today)

    conflict = NoticeDue("contradictory", raw, message="原文日期、星期或时刻有冲突，请人工确认。")
    explicit_dates = calendar_dates | fixed_dates
    all_weekdays = bare_weekdays | {wd for wd, _ in relative_weekdays}
    edge_times = {edge[1] for edge in workday_edges}
    if len(explicit_dates) > 1 or len(all_weekdays) > 1 or len(times) > 1 or len(edge_times) > 1:
        return conflict

    align_note: str | None = None
    if explicit_dates:
        day = next(iter(explicit_dates))
        if bare_weekdays and day.weekday() not in bare_weekdays:
            return conflict
        aligned_explicit = any(rel_date != day for _, rel_date in relative_weekdays)
        if fixed_dates and aligned_explicit:
            return conflict
        for wd, rel_date in relative_weekdays:
            if day.weekday() != wd or abs((day - rel_date).days) > 7:
                return conflict
        if aligned_explicit:
            align_note = f"已按原文明确日期 {day.isoformat()} 解析"
        has_anchored_date = True
    elif relative_weekdays:
        rel_dates = {rel_date for _, rel_date in relative_weekdays}
        if len(rel_dates) > 1:
            return conflict
        day = next(iter(rel_dates))
        has_anchored_date = True
    elif bare_weekdays:
        day = monday + timedelta(days=next(iter(bare_weekdays)))
        has_anchored_date = False
    else:
        return NoticeDue("ambiguous", raw, message="原文截止时间无法唯一确定，请人工确认。")

    if unparsed:
        return NoticeDue("ambiguous", raw, message="原文截止时间无法唯一确定，请人工确认。")

    notes: list[str] = [align_note] if align_note else []
    if times and workday_edges:
        chosen_time = next(iter(times))
        morning_clock = clock_periods == {"上午"}
        for token_text, _, _, allowed in workday_edges:
            effective_allowed = (
                range(11, 14) if token_text == "下班" and morning_clock else allowed
            )
            if chosen_time.hour not in effective_allowed:
                return conflict
    elif workday_edges:
        _, chosen_time, edge_label, _ = workday_edges[0]
        times.add(chosen_time)
        notes.append(
            f"「{edge_label}」已按默认 {chosen_time.strftime('%H:%M')} 预填，如实际时刻不同请调整"
        )

    at = datetime.combine(day, next(iter(times)), BEIJING) if times else None
    if not has_anchored_date and (day < today or (day == today and (at is None or at <= now))):
        return NoticeDue("ambiguous", raw, message="原文星期可能指本周或下周，请人工确认。")
    date_text = day.isoformat()
    display = at.isoformat(sep=" ", timespec="minutes")[:16] if at else date_text
    if day < today or (at is not None and at <= now):
        prefix = f"{align_note}；" if align_note else ""
        if at is None:
            return NoticeDue(
                "past", raw, beijing_display=date_text, resolved_date=date_text,
                message=(
                    f"{prefix}识别到截止日期 {date_text} 已过，"
                    "原文未明确具体时分，请人工确认。"
                ),
            )
        return NoticeDue(
            "past", raw, beijing_display=display, resolved_date=date_text,
            message=f"{prefix}识别到的截止时间已过，请人工确认。",
        )
    if at is None:
        return NoticeDue(
            "date_only", raw, beijing_display=display, resolved_date=date_text,
            message=f"识别到截止日期 {date_text}（{raw}），原文未明确具体时分，请人工确认。",
        )
    note_message = f"{'；'.join(notes)}。" if notes else None
    return NoticeDue("resolved", raw, at.astimezone(UTC), display, date_text, message=note_message)


def resolve_notice_due(text: str, due_expression: str | None, now_beijing: datetime) -> NoticeDue:
    whitespace = set(SEARCH_WHITESPACE)
    needle = "".join(char for char in (due_expression or "") if char not in whitespace)
    if not needle:
        return NoticeDue("none")
    offsets = [index for index, char in enumerate(text) if char not in whitespace]
    compact = "".join(text[index] for index in offsets)
    matches = list(re.finditer(rf"(?={re.escape(needle)})", compact))
    if not matches:
        return NoticeDue(
            "ambiguous", due_expression, message="模型摘录的截止时间与原文不符，请人工确认。"
        )

    # Preserve spaces between numbers when lexing, e.g. the day and hour in 12-18 17:00.
    lexical_chars: list[str] = []
    source_indices: list[int] = []
    lexical_indices: list[int] = []
    for index, offset in enumerate(offsets):
        char = text[offset]
        if (
            index and offset > offsets[index - 1] + 1
            and compact[index - 1] in _DIGIT_CHARS and char in _DIGIT_CHARS
        ):
            lexical_chars.append(" ")
            source_indices.append(offsets[index - 1] + 1)
        lexical_indices.append(len(lexical_chars))
        lexical_chars.append(char)
        source_indices.append(offset)
    lexical = "".join(lexical_chars)
    expressions = iter(_EXPRESSION.finditer(lexical))
    expression = next(expressions, None)
    result: NoticeDue | None = None
    for match in matches:
        start = lexical_indices[match.start()]
        end = lexical_indices[match.start() + len(needle) - 1] + 1
        while expression is not None and expression.end() <= start:
            expression = next(expressions, None)
        covered = expression is not None and expression.start() <= start and end <= expression.end()
        if covered and expression is not None:
            start, end = expression.span()
        raw = text[source_indices[start]:source_indices[end - 1] + 1]
        # A bare 当天 can use the reference day. An adjacent event needs its own date.
        reference_day = not start or lexical[start - 1] in "于在请须应要：:"
        current = (
            _resolve(lexical[start:end], raw, now_beijing, unqualified_reference_day=reference_day)
            if covered
            else NoticeDue("ambiguous", raw, message="原文截止时间无法唯一确定，请人工确认。")
        )
        if result is not None and (
            result.status, result.due_at, result.beijing_display
        ) != (current.status, current.due_at, current.beijing_display):
            return NoticeDue(
                "ambiguous", due_expression, message="原文有多处截止时间解释，请人工确认。"
            )
        result = current if result is None else result
    assert result is not None
    return result
