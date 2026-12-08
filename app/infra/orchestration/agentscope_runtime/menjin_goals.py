"""Bind ordinary Chat gate queries to scope and operands in the user's request."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from app.chat_sources import DeskChatContext, gate_name_key

GATE_LIST = "menjin.list_gates"
GATE_STATS = "menjin.get_stats"
GATE_CURRENT = "menjin.get_in_prison"
GATE_ACCESS = "menjin.search_access"
SCOPED_GATE_READS = frozenset({GATE_STATS, GATE_CURRENT, GATE_ACCESS})
_CARD_READ = {"mj_stats": GATE_STATS, "mj_in": GATE_CURRENT, "mj_search": GATE_ACCESS}
_ALL_GATE_LABELS = r"所有门岗|全部门岗|全门岗|全狱(?:汇总|合计)|全监(?:狱)?(?:汇总|合计)"
_ALL_GATES = re.compile(_ALL_GATE_LABELS)
_DENIED_ALL = re.compile(rf"(?:不(?:要|用|必|是|查)|请勿|别|排除).{{0,12}}(?:{_ALL_GATE_LABELS})")
_ACCESS = re.compile(r"(?:进出|出入)(?:门|岗)?(?:核验)?记录|过(?:门|岗)记录|门禁(?:核验)?记录")
_CURRENT = re.compile(r"在内|未出|在场|现在还在|在监人员|滞留预警")
_STATS = re.compile(r"进出(?:情况|统计|分类|数量|多少|了多少|人次)|进出情况|进出.*人次")
_LEAD = re.compile(
    r"^(?:(?:请问|请|帮我|给我|告诉我|统计|查询|查一下|查看|看一下|查|看|"
    r"智能门禁|门禁|现在|目前|今天|今日|本月|近[七7]天|最近[七7]天|经过|通过|在|从|的|这个)\s*)+"
)
_NAME = re.compile(
    r"^([A-Za-z0-9\u3400-\u9fff· _-]{1,60}?(?:门岗|岗亭|卡口|通道|入口|出口|门))"
    r"(?=$|\s|的|有|还|现|目|在|未|今|本|近|昨|上|外|内|人|车|物|进|出|各|[，,（(])"
)
_GATE_ID = re.compile(r"门岗(?:编号|ID)\s*[:：=]?\s*([A-Za-z0-9_.:-]{1,64})", re.IGNORECASE)
_GATE_QUOTED = re.compile(r"门岗(?:名称)?\s*[:：]?\s*[“「\"']([^”」\"']{1,64})[”」\"']")
_ACCESS_PERSON = re.compile(
    r"^(?:姓\s*名\s*[:：]?\s*)?[“「\"']?([A-Za-z0-9\u3400-\u9fff·_-]{1,48}?)[”」\"']?"
    r"(?=\s*(?:在|从|通过|经过|今天|今日|本月|近[七7]天|最近[七7]天|的进出|进出))"
)
_PERIODS = {
    "today": re.compile(r"今天|今日|当天"),
    "7d": re.compile(r"(?:最近|近|过去)[七7]天"),
    "month": re.compile(r"本月|这个月"),
}
_OTHER_PERIOD = re.compile(
    r"昨天|昨日|前天|本周|上周|上月|去年|今年|\d{4}年|\d{1,2}月\d{1,2}[日号]|"
    r"(?:近|过去)(?:[0-689]|\d{2,}|[一二三四五六八九十]+)天"
)
_CURRENT_METRICS = {
    "外来人员": "external_person_total",
    "外部车辆": "external_vehicle_total",
    "外来车辆": "external_vehicle_total",
    "内部车辆": "internal_vehicle_total",
    "内部人员": "internal_person_total",
}


def original_gate_read(phrase: str) -> str | None:
    if _ACCESS.search(phrase) or GATE_ACCESS in phrase:
        return GATE_ACCESS
    gate_context = "门" in phrase or any(key in phrase for key in _CURRENT_METRICS)
    if (gate_context and _CURRENT.search(phrase)) or GATE_CURRENT in phrase:
        return GATE_CURRENT
    if (_STATS.search(phrase) and "门" in phrase) or GATE_STATS in phrase:
        return GATE_STATS
    return None


def _named_gate(phrase: str, *, access: bool) -> str | None:
    if quoted := _GATE_QUOTED.search(phrase):
        return quoted[1]
    text = _LEAD.sub("", phrase.strip())
    if access and (person := _ACCESS_PERSON.match(text)):
        tail = text[person.end():].strip()
        if tail.startswith(("在", "从", "通过", "经过")):
            text = _LEAD.sub("", tail)
    match = _NAME.match(text)
    return match[1].strip() if match else None


@dataclass(frozen=True, slots=True)
class MenjinGoal:
    capability_id: str
    gate_id: str | None = None
    gate_name: str | None = field(default=None, repr=False)
    all_gates: bool = False
    period: str | None = None
    name: str | None = field(default=None, repr=False)
    metrics: tuple[str, ...] = ()
    unsupported: bool = False

    @property
    def arguments(self) -> dict[str, Any] | None:
        if self.unsupported:
            return None
        arguments: dict[str, Any] = {}
        if self.gate_name is not None:
            arguments["gate_name"] = self.gate_name
            if self.gate_id is not None:
                arguments["gate_id"] = self.gate_id
        elif self.gate_id is not None:
            arguments["gate_id"] = self.gate_id
        elif self.all_gates:
            arguments["all_gates"] = True
        else:
            return None
        if self.capability_id == GATE_STATS:
            if self.period not in {"today", "month"}:
                return None
            arguments["period"] = self.period
        elif self.capability_id == GATE_ACCESS:
            if self.period not in _PERIODS or self.name is None:
                return None
            arguments.update(range=self.period, name=self.name)
        return arguments

    def agrees(self, scope: Mapping[str, Any], data: Mapping[str, Any]) -> bool:
        if self.arguments is None or scope.get("kind") != "approved_pilot":
            return False
        if self.gate_name is not None:
            observed = scope.get("gate_name")
            if (
                not isinstance(observed, str) or not scope.get("gate_id")
                or gate_name_key(observed) != gate_name_key(self.gate_name)
                or self.gate_id is not None and scope.get("gate_id") != self.gate_id
            ):
                return False
        elif self.gate_id is not None:
            if scope.get("gate_id") != self.gate_id:
                return False
        elif scope.get("gate_id") is not None or scope.get("all_gates") is not True:
            return False
        if scope.get("period" if self.capability_id == GATE_STATS else "range") != self.period:
            return False
        return all(type(data.get(key)) is int for key in self.metrics)


def gate_goals(
    capability_id: str, phrase: str, card: DeskChatContext | None,
) -> tuple[MenjinGoal, ...]:
    gate_id = match[1] if (match := _GATE_ID.search(phrase)) else None
    gate_name = _named_gate(
        _ALL_GATES.sub("", phrase), access=capability_id == GATE_ACCESS,
    )
    all_gates = _ALL_GATES.search(phrase) is not None
    if all_gates and (gate_id or gate_name):
        return (MenjinGoal(capability_id, unsupported=True),)
    if gate_id is None and gate_name is None and not all_gates and card is not None:
        gate_id = card.gate_id
    periods: list[str | None] = [key for key, pattern in _PERIODS.items() if pattern.search(phrase)]
    unsupported = _OTHER_PERIOD.search(phrase) is not None or _DENIED_ALL.search(phrase) is not None
    if capability_id == GATE_CURRENT and periods:
        unsupported = True
    if capability_id != GATE_CURRENT and not periods and card is not None and card.period:
        periods = [card.period]
    metrics = tuple(dict.fromkeys(
        value for label, value in _CURRENT_METRICS.items()
        if capability_id == GATE_CURRENT and label in phrase
    ))
    text = _LEAD.sub("", phrase.strip())
    person = _ACCESS_PERSON.match(text) if capability_id == GATE_ACCESS else None
    return tuple(
        MenjinGoal(
            capability_id, gate_id, gate_name, all_gates, period,
            person[1] if person and gate_name_key(person[1]) != gate_name_key(gate_name or "")
            else None,
            metrics, unsupported,
        )
        for period in (periods or [None])
    )


def original_gate_goals(
    parts: tuple[str, ...], card: DeskChatContext | None,
) -> dict[int, tuple[MenjinGoal, ...]]:
    known: dict[int, tuple[MenjinGoal, ...]] = {}
    for index, phrase in enumerate(parts, 1):
        capability = original_gate_read(phrase)
        previous = parts[index - 2] if index > 1 else ""
        carries_stats = (
            capability is None and _STATS.search(phrase) is not None
            and _named_gate(previous, access=False) is not None
        )
        if carries_stats:
            capability = GATE_STATS
            phrase = f"{previous} {phrase}"
        if capability is None and len(parts) == 1 and card is not None:
            capability = _CARD_READ.get(card.card_id)
        if capability is None:
            continue
        associated_card = (
            card if card is not None and _CARD_READ.get(card.card_id) == capability else None
        )
        goals = gate_goals(capability, phrase, associated_card)
        known[index] = goals
        if carries_stats:
            known[index - 1] = goals
        preceding = index - 2 if carries_stats else index - 1
        if preceding > 0 and capability == GATE_STATS:
            for period, pattern in _PERIODS.items():
                if pattern.fullmatch(parts[preceding - 1]):
                    known[preceding] = (replace(goals[0], period=period),)
    return known
