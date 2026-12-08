"""Bind ordinary Chat gate queries to scope and operands in the user's request."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from app.chat_sources import MENJIN_FLOW_CATEGORIES, DeskChatContext, gate_name_key

GATE_LIST = "menjin.list_gates"
GATE_STATS = "menjin.get_stats"
GATE_CURRENT = "menjin.get_in_prison"
GATE_ACCESS = "menjin.search_access"
SCOPED_GATE_READS = frozenset({GATE_STATS, GATE_CURRENT, GATE_ACCESS})
_CARD_READ = {"mj_stats": GATE_STATS, "mj_in": GATE_CURRENT, "mj_search": GATE_ACCESS}
_ALL_GATE_LABELS = r"所有门岗|全部门岗|全门岗|全狱(?:汇总|合计)|全监(?:狱)?(?:汇总|合计)"
_ALL_GATES = re.compile(_ALL_GATE_LABELS)
_GATE_DENIAL = r"(?:不(?:要|用|必|是|查)|请勿|别|排除)"
_DENIED_ALL = re.compile(rf"{_GATE_DENIAL}.{{0,12}}(?:{_ALL_GATE_LABELS})")
_GATE_EXCLUSION = re.compile(rf"{_GATE_DENIAL}|不含")
_ACCESS = re.compile(r"(?:进出|出入)(?:门|岗)?(?:核验)?记录|过(?:门|岗)记录|门禁(?:核验)?记录")
_ACCESS_COMMAND = re.compile(
    rf"(?:(?:请|帮我|查阅|查询|查一下|查看|查|看)\s*)*(?:{_ACCESS.pattern})"
)
_CURRENT = re.compile(r"在内|监内|未出|在场|现在还在|在监人员|滞留预警")
_CURRENT_COUNT = re.compile(r"(?:人数|数量|数|多少[人辆]?|几[个人辆])[吗呢]?$")
_LIST_VIEW = r"(?:列出?|查(?:询|看)?|看|提供|显示)"
_OMIT_LIST = re.compile(rf"(?:{_GATE_DENIAL}|不需要|无需)\s*(?:{_LIST_VIEW}\s*)?(?:人员)?名单")
_LIST_REQUEST = re.compile(
    rf"{_LIST_VIEW}[^，,；;。！？!?（）()]{{0,24}}?名单(?=$|[\s，,；;。！？!?（）()]|并|再)"
    r"|名单[吗呢]?[）)]?(?=\s*(?:$|并|再|以及|和|与))"
)
_LIST_FOLLOWUP = re.compile(r"[，,]|并且?|再|以及|和|与")
_STATS = re.compile(r"进出(?:情况|统计|分类|数量|多少|了多少|人次)|进出情况|进出.*人次")
_FLOW_DIRECTIONS = re.compile(
    r"(?P<first>[进出])门\s*(?P<join>和|与|以及|[、，,])\s*(?!(?P=first))[进出]门"
)
_TOTALS_ONLY = re.compile(r"(?:请|再|并)?(?:只|仅)(?:报|看|列出|显示)?(?:总数|合计)")
_FLOW_RESULT = re.compile(
    rf"\s*的?(?P<subject>人车|人员|车辆|物品)?的?(?:合计|统计|总数|人次|数量|多少)?"
    rf"\s*(?P<totals>{_TOTALS_ONLY.pattern})?\s*"
)
_LEAD = re.compile(
    r"^(?:(?:请问|请|帮我|给我|告诉我|统计|查询|查一下|查看|看一下|查|看|"
    r"智能门禁|门禁|现在|目前|今天|今日|本月|近[七7]天|最近[七7]天|经过|通过|在|从|的|这个)\s*)+"
)
_GATE_NAME = r"^([A-Za-z0-9\u3400-\u9fff· _-]{1,60}?(?:门岗|岗亭|卡口|通道|入口|出口|门))"
_POSTPOSED_GATE_EXCLUSION = re.compile(rf"{_GATE_NAME}\s*不(?:计|算)(?:入)?$")
_NAME = re.compile(
    _GATE_NAME + r"(?=$|\s|的|有|还|现|目|在|未|今|本|近|昨|上|外|内|人|车|物|进|出|各|[，,（(])"
)
_GATE_ID = re.compile(r"门岗(?:编号|ID)\s*[:：=]?\s*([A-Za-z0-9_.:-]{1,64})", re.IGNORECASE)
_GATE_QUOTED = re.compile(r"门岗(?:名称)?\s*[:：]?\s*[“「\"']([^”」\"']{1,64})[”」\"']")
_AGGREGATE_GATE_SCOPE = re.compile(
    rf"(?P<quoted>{_GATE_QUOTED.pattern})|(?:全狱|全监(?:狱)?)的?门禁"
    r"|范围\s*[:：]\s*(?:全狱|全监(?:狱)?)(?=[\s，,；;]|$)"
)
_RANGE_LABEL = re.compile(r"^范围\s*[:：]\s*")
_PERIODS = {
    "today": re.compile(r"今天|今日|当天"),
    "7d": re.compile(r"(?:最近|近|过去)[七7]天"),
    "month": re.compile(r"本月|这个月"),
}
_FLOW_PERIOD_SUFFIX = re.compile(
    rf"(?:{'|'.join(pattern.pattern for pattern in _PERIODS.values())})(?:的)?\s*$"
)
_OTHER_PERIOD = re.compile(
    r"昨天|昨日|前天|本周|上周|上月|去年|今年|\d{4}年|\d{1,2}月\d{1,2}[日号]|"
    r"(?:近|过去)(?:[0-689]|\d{2,}|[一二三四五六八九十]+)天"
)
_ACCESS_GATE_START = re.compile(r"\s+|[，,：:]|经过|通过|在|从|的")
_ACCESS_GATE_JOINED = re.compile(_GATE_NAME + r"(?=[A-Za-z\u3400-\u9fff“「\"])")
_ACCESS_LINK_TRAILING = re.compile(r"(?:\s|[，,：:]|在|从|经过|通过|的)+$")
_ACCESS_GATE_LABEL = re.compile(r"门岗(?:名称)?\s*[:：]\s*")
_ACCESS_LABEL = re.compile(r"^(?:人员姓名|访客姓名|姓名|来访人员?|访客|人员)\s*(?:[:：=]|为)?\s*")
_ACCESS_DATE_LABEL = re.compile(r"(?:时间|日期|期间)\s*[:：]\s*")
_ACCESS_NAME = re.compile(r"[A-Za-z0-9\u3400-\u9fff·_ -]{1,48}")
_ACCESS_AMBIGUOUS = re.compile(
    r"^(?:所有|全部|哪些|哪位|多少|外来人员|内部人员|相关人员)|"
    r"^.{2,}(?:和|或|与|以及|还有).{2,}$|(?:人员|等人|一行)$"
)
_CURRENT_METRICS = {
    "外来人员": "external_person_total",
    "外部车辆": "external_vehicle_total",
    "外来车辆": "external_vehicle_total",
    "内部车辆": "internal_vehicle_total",
    "内部人员": "internal_person_total",
}
GATE_FLOW_TOTALS = (
    ("人员", "person_in_total", "person_out_total", "人次"),
    ("车辆", "vehicle_in_total", "vehicle_out_total", "车次"),
    ("物品", "item_in_total", "item_out_total", "次"),
)


def original_gate_read(phrase: str) -> str | None:
    if _ACCESS.search(phrase) or GATE_ACCESS in phrase:
        return GATE_ACCESS
    gate_context = "门" in phrase or any(key in phrase for key in _CURRENT_METRICS)
    if (gate_context and _CURRENT.search(phrase)) or GATE_CURRENT in phrase:
        return GATE_CURRENT
    if (_STATS.search(phrase) and "门" in phrase) or GATE_STATS in phrase or _paired_flow(phrase):
        return GATE_STATS
    return None


def _direction_pairs(phrase: str) -> tuple[re.Match[str], ...]:
    quoted = tuple(_GATE_QUOTED.finditer(phrase))
    return tuple(
        pair for pair in _FLOW_DIRECTIONS.finditer(phrase)
        if not any(name.start() <= pair.start() < name.end() for name in quoted)
    )


def gate_flow_separators(phrase: str) -> frozenset[int]:
    """Keep a pair of directions intact when splitting the original question."""
    return frozenset(pair.start("join") for pair in _direction_pairs(phrase))


def gate_totals_view(fragment: str) -> bool:
    return _TOTALS_ONLY.fullmatch(fragment.strip()) is not None


def _paired_flow(phrase: str) -> tuple[re.Match[str], re.Match[str]] | None:
    for pair in _direction_pairs(phrase):
        prefix = _FLOW_PERIOD_SUFFIX.sub("", phrase[:pair.start()])
        scope = _aggregate_scope(prefix)
        gate_context = (
            _ALL_GATES.search(scope) or _GATE_ID.search(scope) or _named_gate(scope)
            or "门禁" in prefix
        )
        tail = re.split(r"[，,；;。！？!?]", phrase[pair.end():], maxsplit=1)[0]
        if gate_context and (fields := _FLOW_RESULT.fullmatch(tail)):
            return pair, fields
    return None


def _aggregate_scope(phrase: str) -> str:
    return _AGGREGATE_GATE_SCOPE.sub(
        lambda match: match[0] if match["quoted"] is not None else "全部门岗", phrase,
    )


def _period_qualifier(phrase: str) -> bool:
    period = _ACCESS_DATE_LABEL.sub("", phrase).strip()
    return any(pattern.fullmatch(period) for pattern in (*_PERIODS.values(), _OTHER_PERIOD))


def has_gate_scope(phrase: str) -> bool:
    scope = _aggregate_scope(phrase)
    return bool(_ALL_GATES.search(scope) or _GATE_ID.search(scope) or _named_gate(scope))


def gate_scope_continuation(fragment: str, following_separator: str) -> bool:
    """Recognize a scope modifier, including a period leading one side of a coordinated fact."""
    return (
        _period_qualifier(fragment) or fragment in MENJIN_FLOW_CATEGORIES
        or _gate_exclusion_qualifier(fragment)
        or following_separator in {"和", "与", "以及", "、"}
        and any(pattern.match(fragment) for pattern in _PERIODS.values())
    )


def continues_gate_aggregate(current: str, fragment: str, reads: frozenset[str]) -> bool:
    """Keep only adjacent scope, period and metric fragments of a gate aggregate."""
    aggregates = reads.intersection((GATE_STATS, GATE_CURRENT))
    if not aggregates or re.match(rf"^(?:请)?{_GATE_DENIAL}", current.strip()):
        return False
    flow_field = fragment.removeprefix("按").strip() in MENJIN_FLOW_CATEGORIES
    flow_unit = fragment.removesuffix("呢") in {unit for _, _, _, unit in GATE_FLOW_TOTALS}
    period = _period_qualifier(fragment)
    read = original_gate_read(current)
    if read in aggregates:
        scope = _RANGE_LABEL.sub("", _aggregate_scope(fragment.strip()))
        return bool(
            _ALL_GATES.fullmatch(scope)
            or read == GATE_STATS and (period or flow_field or flow_unit)
            or _gate_exclusion_qualifier(fragment)
            or read == GATE_CURRENT and (
                fragment in _CURRENT_METRICS or _OMIT_LIST.fullmatch(fragment.strip(" （(）)"))
            )
        )
    if read is not None:
        return False
    remainder, scopes = _ALL_GATES.subn("", _aggregate_scope(current))
    fields = _LEAD.sub("", remainder.strip()).split()
    if not scopes or not all(
        word.removeprefix("按") in MENJIN_FLOW_CATEGORIES or _period_qualifier(word)
        for word in fields
    ):
        return False
    if flow_field or period:
        return GATE_STATS in aggregates
    combined = f"{current} {fragment}"
    read = original_gate_read(combined)
    if read is None or read not in aggregates or (
        read == GATE_CURRENT and (fields or not _CURRENT_COUNT.search(fragment))
    ):
        return False
    # A later clause with its own gate scope is an independent request.
    separate = gate_goals(read, fragment, None)
    if any(goal.gate_id or goal.gate_name or goal.all_gates for goal in separate):
        return False
    return all(goal.all_gates and not goal.unsupported for goal in gate_goals(read, combined, None))


def _named_gate(phrase: str) -> str | None:
    if quoted := _GATE_QUOTED.search(phrase):
        return quoted[1]
    match = _NAME.match(_LEAD.sub("", phrase.strip()))
    return match[1].strip() if match else None


def _excludes_gate(phrase: str) -> bool:
    for match in _GATE_EXCLUSION.finditer(phrase):
        operand = phrase[match.end():].lstrip(" ：:").rstrip(" ）)")
        if _GATE_ID.match(operand) or _named_gate(operand) is not None:
            return True
    return any(
        _POSTPOSED_GATE_EXCLUSION.fullmatch(fragment.strip())
        for fragment in re.split(r"[，,]+", phrase)
    )


def _gate_exclusion_qualifier(fragment: str) -> bool:
    if _POSTPOSED_GATE_EXCLUSION.fullmatch(fragment.strip()):
        return True
    if match := _GATE_EXCLUSION.search(fragment):
        prefix = fragment[:match.start()].rstrip(" （(")
        return (
            prefix in {"", "但", "但是"} or gate_totals_view(prefix)
        ) and _excludes_gate(fragment)
    return False


def _access_person(remaining: str) -> str | None:
    text = _ACCESS_LINK_TRAILING.sub("", remaining).strip(" ，,：:。！？?")
    text = _ACCESS_LABEL.sub("", _LEAD.sub("", text)).strip()
    quoted = len(text) >= 2 and (text[0], text[-1]) in {
        ("“", "”"), ("「", "」"), ('"', '"'), ("'", "'"),
    }
    if quoted:
        text = text[1:-1].strip()
    else:
        text = re.sub(r"(?:先生|女士|同志)$", "", text).strip()
        if _ACCESS_AMBIGUOUS.search(text) or _named_gate(text):
            return None
        if " " in text and re.search(r"[\u3400-\u9fff]", text):
            return None
    return text if _ACCESS_NAME.fullmatch(text) else None


def _access_operands(phrase: str) -> tuple[str | None, str | None, bool]:
    """Remove the independently recognized scope before recognizing one person's name."""
    text = phrase
    for pattern in (_ACCESS_COMMAND, _GATE_ID, _ALL_GATES, _ACCESS_DATE_LABEL, *_PERIODS.values()):
        text = pattern.sub(" ", text)
    text = _LEAD.sub("", text.strip())
    quoted = {match[1] for match in _GATE_QUOTED.finditer(text)}
    if quoted:
        if len(quoted) != 1:
            return None, None, True
        return next(iter(quoted)), _access_person(_GATE_QUOTED.sub(" ", text)), False

    text = _ACCESS_GATE_LABEL.sub("", text)
    # A date, preposition or separator can put the gate before or after the person.
    # A plausible gate span alone is insufficient: the residue must identify one person.
    scopes: dict[tuple[str, str], tuple[str, str]] = {}
    has_gate_span = False
    for offset in (0, *(match.end() for match in _ACCESS_GATE_START.finditer(text))):
        tail = _LEAD.sub("", text[offset:])
        match = _NAME.match(tail) or _ACCESS_GATE_JOINED.match(tail)
        if match is None:
            continue
        has_gate_span = True
        gate_name = match[1].strip()
        if _ACCESS_AMBIGUOUS.search(gate_name):
            continue
        start = len(text) - len(tail)
        name = _access_person(f"{text[:start]} {text[start + match.end(1):]}")
        if name is not None:
            scopes[gate_name_key(gate_name), name.casefold()] = gate_name, name
    if len(scopes) == 1:
        gate_name, name = next(iter(scopes.values()))
        return gate_name, name, False
    if scopes or has_gate_span:
        return None, None, True
    return None, _access_person(text), False


def _access_qualifier(phrase: str) -> bool:
    date = _ACCESS_DATE_LABEL.sub("", phrase, count=1).strip()
    if any(pattern.fullmatch(date) for pattern in _PERIODS.values()):
        return True
    text = _LEAD.sub("", phrase.strip())
    return bool(
        _GATE_ID.fullmatch(text) or _GATE_QUOTED.fullmatch(text)
        or _ALL_GATES.fullmatch(text) or _NAME.fullmatch(_ACCESS_GATE_LABEL.sub("", text))
        or _ACCESS_LABEL.match(text) and _access_person(text)
    )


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
    totals_only: bool = False
    alarm_required: bool = False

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
        if self.alarm_required:
            categories = data.get("categories")
            if not isinstance(categories, list) or not all(
                isinstance(item, dict) and type(item.get("is_alarm")) is bool for item in categories
            ):
                return False
        return all(type(data.get(key)) is int for key in self.metrics)


def gate_goals(
    capability_id: str, phrase: str, card: DeskChatContext | None,
) -> tuple[MenjinGoal, ...]:
    remaining: tuple[MenjinGoal, ...] = ()
    if capability_id == GATE_CURRENT:
        phrase = _OMIT_LIST.sub("", phrase)
        if _LIST_REQUEST.search(phrase):
            remaining = (MenjinGoal(capability_id, unsupported=True),)
            if _excludes_gate(phrase):
                return remaining
            for link in _LIST_FOLLOWUP.finditer(phrase):
                before = phrase[:link.start()].rstrip(" （(")
                after = phrase[link.end():].strip()
                if _CURRENT_COUNT.search(before) and _LIST_REQUEST.search(after):
                    phrase = before
                    break
                if _LIST_REQUEST.search(before) and _CURRENT_COUNT.search(after):
                    if has_gate_scope(after):
                        phrase = after
                    break
            else:
                return remaining
    if capability_id in (GATE_STATS, GATE_CURRENT) and original_gate_read(phrase) == capability_id:
        phrase = _aggregate_scope(phrase)
    scope_phrase = phrase
    paired = _paired_flow(phrase) if capability_id == GATE_STATS else None
    if paired is not None:
        pair, _ = paired
        # The date and directions are not a gate name. Scope checks still use the original clause.
        prefix = _FLOW_PERIOD_SUFFIX.sub("", phrase[:pair.start()])
        scope_phrase = f"{prefix} {phrase[pair.end():]}"
    gate_id = match[1] if (match := _GATE_ID.search(phrase)) else None
    if capability_id == GATE_ACCESS:
        gate_name, name, ambiguous = _access_operands(phrase)
    else:
        gate_name, name, ambiguous = _named_gate(_ALL_GATES.sub("", scope_phrase)), None, False
    all_gates = _ALL_GATES.search(phrase) is not None
    excluded_gate = (all_gates or capability_id in (GATE_STATS, GATE_CURRENT)) and _excludes_gate(
        phrase,
    )
    if excluded_gate or all_gates and (gate_id or gate_name):
        return (MenjinGoal(capability_id, unsupported=True),)
    if gate_id is None and gate_name is None and not all_gates and card is not None:
        gate_id = card.gate_id
        # On the in-prison card the unset selector is the visible-gates aggregate.
        all_gates = (
            gate_id is None and card.card_id == "mj_in" and capability_id == GATE_CURRENT
            and _CURRENT.search(phrase) is not None
        )
    periods: list[str | None] = [key for key, pattern in _PERIODS.items() if pattern.search(phrase)]
    unsupported = ambiguous or any(
        pattern.search(phrase) for pattern in (_OTHER_PERIOD, _DENIED_ALL)
    )
    if capability_id == GATE_ACCESS and len(periods) > 1:
        unsupported = True
    if capability_id == GATE_CURRENT and periods:
        unsupported = True
    if capability_id != GATE_CURRENT and not periods and card is not None and card.period:
        periods = [card.period]
    metrics = tuple(dict.fromkeys(
        value for label, value in _CURRENT_METRICS.items()
        if capability_id == GATE_CURRENT and label in phrase
    ))
    totals_only = capability_id == GATE_STATS and (
        paired is not None and paired[1]["totals"] is not None
        or any(gate_totals_view(fragment) for fragment in re.split(r"[，,]+", phrase))
    )
    if paired is not None or totals_only:
        subject = paired[1]["subject"] if paired is not None else None
        groups: tuple[str, ...] = (subject,) if subject else MENJIN_FLOW_CATEGORIES
        if subject == "人车":
            groups = MENJIN_FLOW_CATEGORIES[:2]
        metrics = tuple(
            key for group, entered, exited, _ in GATE_FLOW_TOTALS if group in groups
            for key in (entered, exited)
        )
    return tuple(
        MenjinGoal(
            capability_id, gate_id, gate_name, all_gates, period, name, metrics, unsupported,
            totals_only=totals_only,
            alarm_required=capability_id == GATE_CURRENT and "滞留预警" in phrase,
        )
        for period in (periods or [None])
    ) + remaining


def original_gate_goals(
    parts: tuple[str, ...], card: DeskChatContext | None,
) -> dict[int, tuple[MenjinGoal, ...]]:
    known: dict[int, tuple[MenjinGoal, ...]] = {}
    for index, phrase in enumerate(parts, 1):
        capability = original_gate_read(phrase)
        previous = parts[index - 2] if index > 1 else ""
        carries_stats = (
            capability is None and _STATS.search(phrase) is not None
            and _named_gate(previous) is not None
        )
        if carries_stats:
            capability = GATE_STATS
            phrase = f"{previous} {phrase}"
        if capability is None and card is not None and card.card_id == "mj_in" and (
            "滞留预警" in phrase and _CURRENT.search(previous)
        ):
            capability = GATE_CURRENT
        if capability is None and len(parts) == 1 and card is not None:
            capability = _CARD_READ.get(card.card_id)
        if capability is None:
            continue
        associated_card = (
            card if card is not None and _CARD_READ.get(card.card_id) == capability else None
        )
        start = index - 1
        if capability == GATE_ACCESS:
            # The ordinary parser separates comma-delimited qualifiers. Attach only
            # contiguous scope fragments with no independent business question.
            while start > 0 and _access_qualifier(parts[start - 1]):
                start -= 1
            if start < index - 1:
                phrase = "，".join((*parts[start:index - 1], phrase))
        goals = gate_goals(capability, phrase, associated_card)
        known[index] = goals
        for qualifier in range(start + 1, index):
            known[qualifier] = goals
        if carries_stats:
            known[index - 1] = goals
        preceding = index - 2 if carries_stats else index - 1
        if preceding > 0 and capability == GATE_STATS:
            for period, pattern in _PERIODS.items():
                if pattern.fullmatch(parts[preceding - 1]):
                    known[preceding] = (replace(goals[0], period=period),)
    return known
