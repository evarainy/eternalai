"""Shanghai wall time and deterministic calendar operations for read planning."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

_SHANGHAI = ZoneInfo("Asia/Shanghai")
DATE_PATTERN = re.compile(r"(?:(\d{4})[-年/.])?(\d{1,2})[-月/.](\d{1,2})[日号]?")
RELATIVE_SPAN = re.compile(r"(?:最近|近|过去)(\d+|七|三)天")


@dataclass(frozen=True, slots=True)
class TurnClock:
    now: datetime = field(default_factory=lambda: datetime.now(_SHANGHAI))

    @property
    def today(self) -> date:
        return self.now.date()

    def recent_days(self, count: int, *, include_today: bool = True) -> tuple[str, ...]:
        end = self.today if include_today else self.today - timedelta(days=1)
        return _ending_on(end, count)

    def month_days(self, *, previous: bool = False) -> tuple[str, ...]:
        end = self.today.replace(day=1) - timedelta(days=1) if previous else self.today
        return _ending_on(end, end.day)


@dataclass(frozen=True, slots=True)
class TimeScope:
    """Keep requested wording, compiled dates and returned dates separate.

    An event-wide read has no compiled dates. Its axis comes from the pack.
    """

    requested: str
    compiled: tuple[str, ...]
    observed: tuple[str, ...] = ()
    freshness: Literal["fresh", "stale"] | None = None


def _ending_on(anchor: date, count: int) -> tuple[str, ...]:
    if not 1 <= count <= 31:
        return ()
    return tuple((anchor - timedelta(days=i)).isoformat() for i in reversed(range(count)))


def parse_days(text: str, card_date: str | None, today: date) -> tuple[str, ...]:
    """Comparable dates only. An unresolved time must never default to a current snapshot."""
    try:
        dates = [
            date(int(year) if year else today.year, int(month), int(day))
            for year, month, day in DATE_PATTERN.findall(text)
        ]
        if len(dates) == 1 and (
            end := re.search(r"月\d{1,2}[日号]?[至到~～](\d{1,2})[日号]", text)
        ):
            dates.append(dates[0].replace(day=int(end[1])))
        if not dates:
            dates = [
                today - timedelta(days=offset) for offset, pattern in enumerate(
                    ("今天|今日|当前|目前|现在|实时", "昨天|昨日", "前天|前日")
                ) if re.search(pattern, text)
            ]
        anchor = dates[-1] if dates else (
            date.fromisoformat(card_date) if card_date else today
        )
        span = RELATIVE_SPAN.search(text)
        if span:
            count = int(span[1].replace("七", "7").replace("三", "3"))
        elif re.search(r"近一周|这一周|过去一周|最近一周", text):
            count = 7
        elif "本周" in text:
            count = anchor.weekday() + 1
        elif len(dates) == 2 and re.search(r"至|到|[~～]", text):
            count = (dates[1] - dates[0]).days + 1
        elif len(dates) < 2 and re.search(
            r"历史|过去|近期|上周|上月|去年|明天|逐日|趋势|走势", text
        ):
            return ()
        elif dates:
            return tuple(sorted({day.isoformat() for day in dates}))
        elif re.search(r"本月|\d+[号日天]", text):
            return ()
        else:
            count = 1
        return _ending_on(anchor, count)
    except (ValueError, OverflowError):
        return ()
