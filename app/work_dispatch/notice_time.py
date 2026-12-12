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
        ("suffix", _SUFFIX), ("vague", _VAGUE), ("after", _AFTER),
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


def _resolve(
    expression: str, raw: str, now: datetime, *, unqualified_reference_day: bool
) -> NoticeDue:
    today = now.date()
    monday = today - timedelta(days=today.weekday())
    dates: set[date] = set()
    weekdays: set[int] = set()
    times: set[time] = set()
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
                year = today.year
                if match["year"]:
                    year = _number(match["year"])
                elif kind == "calendar" and match["relative_year"]:
                    year += {"今年": 0, "明年": 1, "去年": -1, "前年": -2, "后年": 2}[
                        match["relative_year"]
                    ]
                dates.add(date(year, _number(match["month"]), _number(match["day"])))
            elif kind == "day":
                if match[0] == "当天":
                    same_day = True
                else:
                    dates.add(today + timedelta(days=_DAY[match[0]]))
            elif kind == "month_end":
                year, month = today.year, today.month
                if match[0].startswith("下"):
                    year, month = year + (month == 12), month % 12 + 1
                dates.add(date(year, month, monthrange(year, month)[1]))
            elif kind == "weekday":
                weekday = "一二三四五六日".index(match["weekday"].replace("天", "日"))
                week = match["week"]
                if week in {"本", "这", "下"}:
                    dates.add(monday + timedelta(days=weekday + (7 if week == "下" else 0)))
                elif not week:
                    weekdays.add(weekday)
                else:
                    unparsed = True
            elif kind == "clock":
                times.add(_clock(match))
            elif kind in {"vague", "after"}:
                unparsed = True
    except (ValueError, OverflowError):
        return NoticeDue("contradictory", raw, message="原文日期或时刻有冲突，请人工确认。")

    if same_day and not (dates or weekdays) and unqualified_reference_day:
        dates.add(today)
    if (
        len(dates) > 1 or len(weekdays) > 1 or len(times) > 1
        or (dates and weekdays and next(iter(dates)).weekday() not in weekdays)
    ):
        return NoticeDue("contradictory", raw, message="原文日期、星期或时刻有冲突，请人工确认。")
    if unparsed or not (dates or weekdays):
        return NoticeDue("ambiguous", raw, message="原文截止时间无法唯一确定，请人工确认。")

    day = next(iter(dates)) if dates else monday + timedelta(days=next(iter(weekdays)))
    at = datetime.combine(day, next(iter(times)), BEIJING) if times else None
    if not dates and (day < today or (day == today and (at is None or at <= now))):
        return NoticeDue("ambiguous", raw, message="原文星期可能指本周或下周，请人工确认。")
    date_text = day.isoformat()
    display = at.isoformat(sep=" ", timespec="minutes")[:16] if at else date_text
    if day < today or (at is not None and at <= now):
        if at is None:
            return NoticeDue(
                "past", raw, beijing_display=date_text, resolved_date=date_text,
                message=f"识别到截止日期 {date_text} 已过，原文未明确具体时分，请人工确认。",
            )
        return NoticeDue(
            "past", raw, beijing_display=display, resolved_date=date_text,
            message="识别到的截止时间已过，请人工确认。",
        )
    if at is None:
        return NoticeDue(
            "date_only", raw, beijing_display=display, resolved_date=date_text,
            message=f"识别到截止日期 {date_text}（{raw}），原文未明确具体时分，请人工确认。",
        )
    return NoticeDue("resolved", raw, at.astimezone(UTC), display, date_text)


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
