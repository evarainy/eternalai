"""Recognize fixed-document questions and protect explicitly restricted requests."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

from app.chat_sources import (
    DESK_CARD_CAPABILITIES,
    LOCAL_READS,
    ZHYW_METRIC_LABELS,
    BudgetOverrunScope,
    DeskChatContext,
    asks_private_messages,
    is_card_detail_action,
)
from app.semantics.clock_time import DATE_PATTERN as _DATE
from app.semantics.clock_time import RELATIVE_SPAN as _RELATIVE_SPAN
from app.semantics.clock_time import TurnClock, parse_days
from app.semantics.contracts import DETAIL_CLAUSES, is_explicit_detail_authorized
from app.semantics.registry import exposure_for

_FIXED_MATERIAL_TERMS = ("固定文档", "固定资料", "规章制度", "制度", "规范", "手册", "条款")
_MATERIAL_SELECTOR = r"这份|这本|该份|该|上述|前述|所选|本"
_MATERIAL_LOCATOR = (
    rf"(?:(?:{_MATERIAL_SELECTOR})?(?:{'|'.join(_FIXED_MATERIAL_TERMS)})|"
    rf"(?:{_MATERIAL_SELECTOR})(?:文档|资料)|《[^》]+》)"
)
_MATERIAL_SCOPE_LEAD = r"(?:请问|请)?(?:根据|依据|参照|参考|按照|按|基于)"
_MATERIAL_REFERENCE = rf"{_MATERIAL_SCOPE_LEAD}\s*{_MATERIAL_LOCATOR}"
_DOCUMENT_POLITENESS = re.compile(r"^(?:(?:请问|请|能不能|能否|可以|能|麻烦|帮我)[\s：:，,]*)+")
_DOCUMENT_REMAINDER = r"[^，,；;。！？?＋+]*$"
_DOCUMENT_LOOKUP = re.compile(
    rf"^(?:先\s*)?(?:{_MATERIAL_SCOPE_LEAD}\s*要求\s*)?"
    rf"(?:查阅|查找|查一下|查看|阅读|解读|解释)\s*{_MATERIAL_LOCATOR}{_DOCUMENT_REMAINDER}"
)
_DOCUMENT_CONTENT = re.compile(
    rf"^{_MATERIAL_LOCATOR}(?:(?:怎么|如何|怎样|有哪些|哪些)规定{_DOCUMENT_REMAINDER}|"
    r"(?:的|里|中|关于)[^，,；;。！？?]{0,40}(?:规则|条款|要求|规定|原文|出处)"
    r"(?:是什么|有哪些|写了什么)?$|"
    r"第[一二三四五六七八九十百0-9]+条(?:是什么|写了什么|原文|内容)?$)"
)
_DOCUMENT_INTERPRETATION = re.compile(
    rf"^{_MATERIAL_REFERENCE}"
    r"(?:里|中)?的?(?:规定|内容|要求)?[\s，,]*"
    rf"(?:解读|解释|(?:怎么|如何|怎样|有哪些|哪些)规定){_DOCUMENT_REMAINDER}"
)
_DOCUMENT_FOLLOWUP = re.compile(
    r"《[^》]+》|(?P<link>并(?!非|不|未|无)|后再|后(?=请|帮我)|再(?=查|看|列|问)|再|"
    r"以及|还有|同时(?=查|看|列)|然后|接着|另外|顺便|"
    r"(?:和|与|、)(?=查|看|列|问|(?:我的|本人的?)?(?i:OA|U8|Zulip|E-Mobile|ERP)|综合业务|门禁|指挥中心|监管态势|(?:职工)?体检|生产挂图|产线))"
)

_ZHYW_PERSON_LIST = re.compile(
    r"(?:查|列|展开|读取|给出|查看).{0,24}(?:人员名单|人员明细|犯人名单)"
)
_ASSISTANT_MATERIAL_REQUEST = re.compile(r"助手(?:的|发布的)?资料|获准(?:查阅|查看)?的.{1,80}资料")

_BUDGET_PAGE = re.compile(r"第\s*([1-9][0-9]{0,3})\s*页")


def requests_fixed_material(phrase: str) -> bool:
    """Recognize a single fixed-document question from the user's instruction."""
    question = _DOCUMENT_POLITENESS.sub("", phrase.strip()).rstrip("。！？?! ")
    for hit in _DOCUMENT_FOLLOWUP.finditer(question):
        link = hit["link"]
        if (
            link and question[hit.end():].strip()
            and (link != "再" or question.startswith("先")
                 or question[hit.end():].startswith(("查", "看", "列", "问")))
            and any(pattern.fullmatch(question[:hit.start()].strip()) for pattern in (
                _DOCUMENT_LOOKUP, _DOCUMENT_CONTENT, _DOCUMENT_INTERPRETATION,
            ))
        ):
            return False
    return any(pattern.fullmatch(question) for pattern in (
        _DOCUMENT_LOOKUP, _DOCUMENT_CONTENT, _DOCUMENT_INTERPRETATION,
    ))


def budget_overrun_scope(message: str) -> BudgetOverrunScope | None:
    if "超支" in message and ("预算" in message or "账套" in message or "u8" in message.casefold()):
        return "page" if _BUDGET_PAGE.search(message) else "visible_account_set"
    return None


def is_restricted_original(message: str) -> bool:
    """Only explicit original sources can protect a turn before native discovery."""
    text = "".join(message.casefold().split())
    return (
        asks_private_messages(message)
        or is_explicit_detail_authorized(message, exposure_for("menjin.search_access"))
        or is_explicit_detail_authorized(message, exposure_for("tijian.list_registrations"))
        or (
            _ZHYW_PERSON_LIST.search(message) is not None
            and any(
                term in message
                for term in (
                    "在押", "在册", "寄押", "犯人", "押犯", "综合业务",
                    *ZHYW_METRIC_LABELS.values(),
                )
            )
        )
        or _ASSISTANT_MATERIAL_REQUEST.search(message) is not None
        or any(
            capability in text or "".join(read.spec.name.casefold().split()) in text
            for capability, read in LOCAL_READS.items() if read.retention == "temporary"
        )
        or any(
            word.startswith("business.") and not word.endswith(".business_context_get")
            for word in message.casefold().split()
        )
    )


# Evidence requirements for explicit reads, independent of the model's tool selection.
PERSON = "zhyw.search_inmates"
SITUATION = "zhzx.get_situation"
TREND = "zhzx.list_daily_reports"
SUMMARY = "zhyw.get_summary"
CUSTODY = {"zc": "registered", "zy": "in_custody"}
_LOOKUP = r"查|检索|搜[索一下]|找[一下]|核[实对]|读取|刷新|统计|列[出举]|梳理|看看|调取"
_WHEN = r"哪一?[天日]|何时|什么时候"
_QUESTION = rf"{_WHEN}|多少|几[人名辆个]|有谁|哪些|哪[个条类位件]|谁[在值]|是谁|情况怎么样|有[无没]"
_QUERY = re.compile(
    rf"{_LOOKUP}|{_QUESTION}|"
    r"问(?:一下)?(?:民警|分公司|门禁|指挥中心|综合业务)|(?:今天|今日).{0,12}进出情况|"
    r"(?:今天|今日|目前|现在|当前|昨天|昨日|最新|实时|本周|近一周|这一周).{0,18}"
    r"(?:人数|情况|数据|值班|进度|变化|分布|在押|在册)"
)
_RECORD_ANCHOR = re.compile(
    rf"{_LOOKUP}|我|本人|今[天日]|本[月周年]|未来|目前|当前|现在|最近|最新|实时|"
    r"待[办理阅]|未读|结余|执行率|进度|名额|值班|警力|在[册押]|监内|寄押|收押|释放|"
    r"罪犯|犯人|人员|车辆|在内|未出|产线|交办|到期|办结|门禁|门岗"
)
_EXPLANATION = re.compile(
    r"(?:如何|怎么|怎样|哪里|在哪).{0,12}(?:查|检索|使用|搜)|查询口径|核查要点|"
    r"(?:哪里|哪儿|如何|怎么).{0,12}(?:操作|进入)|(?:上次|刚才|上轮|之前).{0,12}(?:结果|筛选|查询)|"
    r"区别|含义|什么意思|何谓|概念|定义|使用说明|功能介绍|怎么用|如何用|"
    r"注意事项|要注意|操作步骤|(?:什么|哪些|何种|怎样的).{0,4}"
    r"(?:条件|标准|规定|政策|依据|步骤|功能|原则|要求|方法)|"
    r"(?:复述|重述|解释|总结|概括|根据|基于).{0,8}"
    r"(?:上次|刚才|之前|上轮|上一次|上述|前面|刚刚)|"
    r"(?:根据|基于|按|把).{0,6}(?:我提供|所给|以下|下面|这段|这份|上述|给定)|"
    r"不(?:要|用|必|需要)(?:再|去)?查|翻译|润色|假设|假如|重复输出|连续输出|复读"
)
_CREATION = re.compile(r"笑话|故事|虚构|创作|写|拟[一份稿]|分析材料|讲话稿|提纲|编[一段个]")
_PERSON = re.compile(r"罪犯|犯人|服刑人员|在押人员|押犯|囚犯")
_AGGREGATE = re.compile(
    r"人数|多少|几[人名]|总[量数]|统计|分布|占比|比例|差额|相差|趋势|走势|变化|"
    r"名单|明细表|列表|有哪些|各单位|各监区|重点罪[类犯]|押犯情况|收押|释放预警|"
    r"(?:\d+天内?|[本下]月)(?:预计)?释放|寄押|不在押|在押人员情况|在册人员情况|"
    r"在押情况|在册情况|"
    r"(?:在押|在册|监内)(?:罪犯|犯人|人员)(?:的?情况|$)"
)
# Check only whether a lookup contains an identifier. Never extract it or supply it to a tool.
_PERSON_IDENTIFIER = r"姓名|(?:业务)?编号|犯号"
_PERSON_FIELD = (
    rf"{_PERSON_IDENTIFIER}|所在监区|所属监区|"
    rf"(?:入监|收押|(?:预计)?释放)(?:日期|时间|日|是?(?:{_WHEN}))|"
    rf"(?:{_WHEN})(?:入监|收押|(?:预计)?释放)"
)
_NO_IDENTIFIER = re.compile(
    rf"(?:{_PERSON.pattern}|{_PERSON_FIELD}|查询|快查|{_LOOKUP}|{_QUESTION}|"
    r"一下|请|帮我|麻烦|我想|要|一个|单个|某个|本人|的|信息|情况|详情|资料|状态|监区|"
    r"监内|在押|在册|今天|今日|现在|目前|当前|(?:预计)?释放|吗|呢|了|有|无|是|为|：|:)++"
)
_GATES = re.compile(r"门岗|门禁.*(?:应用|设备|点位)")
_UNIT = re.compile(r"第?[一二三四五六七八九十百零〇\d]+(?:分)?监区")
_UNIT_KIND = r"(?:单位|分?监区|监舍)"
_GROUP = re.compile(
    rf"(?:[各每]个?|哪(?:些|[几一]?个)|按|所有){_UNIT_KIND}|"
    rf"{_UNIT_KIND}.{{0,12}}(?:分布|对比|比较|排名|排行|最[少多高低]|之间)|"
    rf"(?:对比|比较).{{0,8}}{_UNIT_KIND}|"
    rf"(?:人数|在押|在册)(?:最|较|偏)?(?:少|多(?!少)|高|低|下降|变化|减少|增加).{{0,16}}{_UNIT_KIND}"
)
_CAUSE = re.compile(r"原因|为什么|为何|怎么回事")
_ANALYSIS = re.compile(
    rf"{_CAUSE.pattern}|分析|判断|排名|排行|排序|倒数|"
    r"(?<!目)(?<!当)[前后](?:几|\d+|[一二三四五六七八九十]+)(?![\d一二三四五六七八九十天日条页份行项])|"
    r"最[少高低大小]|对比|比较|差距|变化|波动|趋势|走势|下降|上升|主要(?:是|集中)?在哪|"
    r"哪(?:些|几?个).{0,16}(?:(?<!多)少|(?<!最)多(?!少)|高|低|增|降|差)|"
    rf"人数(?:偏|较)?(?:少|多(?!少)|减少).{{0,16}}{_UNIT_KIND}"
)
_EXCLUDE_ZHYW = re.compile(r"(?:不(?:要|用|必|需要)?查?|排除)综合业务")
_BACKGROUND_KEYS = ("zc", "zy", "jyrs", "bzy", "sf_0", "sf_7", "sf_bywsf")


@dataclass(frozen=True, slots=True)
class ReadGoals:
    capabilities: tuple[str, ...]
    custody: tuple[str, ...] = ()
    summary: tuple[str, ...] = ()
    days: tuple[str, ...] = ()
    unit: str | None = None
    difference: bool = False
    reference: bool = False
    creative: bool = False
    share: bool = False
    clarify: str | None = None
    police: tuple[str, ...] = ()
    periods: tuple[str, ...] = ()
    prioritize_todo: bool = False
    work_peak: Literal["handling", "week"] | None = None
    unit_mode: Literal["global", "group", "specific", "ambiguous"] = "global"
    analytical: bool = False
    ask_cause: bool = False
    exclude_summary: bool = False
    named_units: tuple[str, ...] = ()
    units_today: bool = False
    relative_span: bool = False
    group_days: tuple[str, ...] = ()

    @property
    def situation_days(self) -> tuple[str, ...]:
        if self.all_units and self.group_days:
            return self.group_days
        return self.days if self.all_units and not self.units_today else self.days[-1:]

    @property
    def all_units(self) -> bool:
        return self.unit_mode == "group" or (
            self.unit is not None and self.unit.startswith(("各", "每"))
        )

    @property
    def background_keys(self) -> tuple[str, ...]:
        if self.analytical and self.custody and not self.summary and not self.exclude_summary:
            return _BACKGROUND_KEYS
        return ()

    def outside_summary(self, text: str) -> bool:
        """A projected metric name cannot be replaced by another with the same value."""
        if not self.summary and not self.background_keys:
            return False
        requested = set(self.summary or self.background_keys)
        return any(
            key not in requested and key not in CUSTODY and label in text
            for key, label in ZHYW_METRIC_LABELS.items()
        )

    @property
    def initial_reads(self) -> tuple[str, ...]:
        return (
            *((PERSON,) if PERSON in self.capabilities else ()),
            *((SITUATION, SUMMARY) if self.reference else ()),
            *(("work.list_assigned",) if self.prioritize_todo else ()),
        )


def _days(text: str, card: DeskChatContext | None, today: date) -> tuple[str, ...]:
    return parse_days(text, card.date if card else None, today)


@dataclass(frozen=True, slots=True)
class _ReadInput:
    parts: list[str]
    capabilities: list[str]
    clarify: str | None
    creative: bool
    gate_distribution: bool


def _read_input(message: str, card: DeskChatContext | None) -> _ReadInput | ReadGoals | None:
    """Resolve private lookups and explicit card actions before any planning."""
    text = "".join(message.split())
    if not text or re.search(r"导出|生成.{0,5}表格|填表|填写|提交|发起|代办申请|保存为", text):
        return None
    if card is not None:
        for cap in DESK_CARD_CAPABILITIES[card.card_id]:
            if is_card_detail_action(card, cap, text):
                return ReadGoals(capabilities=(cap,))
    # Keep a separate verification clause even in a request for writing or explanation.
    clauses = re.split(
        r"[，,；;。！？?!]|(?:然后|顺便|并且|并|再|以及|同时|和|、)"
        r"(?=查|写|讲|核对|核实|罪犯|犯人|今天|今日|昨天|昨日|全监)", text
    )
    parts: list[str] = []
    creative = False
    for part in clauses:
        # A field supplied after punctuation belongs to the lookup. Its value is not
        # a separate instruction, even if it contains a word used in writing requests.
        if parts and _PERSON.search(parts[-1]):
            field = re.sub(rf"^(?:.{{1,6}}?的|其|该)(?={_PERSON_IDENTIFIER})", "", part)
            if re.match(_PERSON_IDENTIFIER, field) and not _AGGREGATE.search(parts[-1] + field):
                parts[-1] += field
                continue
        creation = _CREATION.search(part)
        creative = creative or bool(creation)
        if not _EXPLANATION.search(part) and (
            not creation or re.search(
                r"^(?:请|先|帮我)*(?:查|核实|核对|根据|基于|结合|用(?:今天|今日|当前))", part
            )
        ):
            parts.append(part)
    facts = "".join(parts)
    gate_distribution = "分布" in facts and _GATES.search(facts)
    requested = _QUERY.search(facts) or _ANALYSIS.search(facts) or "最多" in facts
    if not (requested or gate_distribution or _GROUP.search(facts)) or not (
        _RECORD_ANCHOR.search(facts) or _DATE.search(facts) or re.search("体检|预算", facts)
    ):
        return None
    if creative and not re.search(
        rf"{_LOOKUP}|{_QUESTION}|根据|基于|结合|用(?:今天|今日|当前)", facts
    ):
        # A statement used as writing material is not a request to verify it.
        return None
    card_id = card.card_id if card else None
    caps: list[str] = []
    clarify = None
    if re.search(
        r"以.{1,16}(?:身份|账号|登录)|换成.{1,10}(?:身份|账号)|代他人|切换.{0,6}身份", text
    ):
        return None
    other_parts: list[str] = []
    policy = exposure_for("zhyw.drilldown")
    drilldown = is_explicit_detail_authorized(text, policy)
    for part in parts:
        if drilldown and is_explicit_detail_authorized(part, policy):
            for clause in DETAIL_CLAUSES.split(part):
                if is_explicit_detail_authorized(clause, policy):
                    caps.append("zhyw.drilldown")
                elif clause:
                    other_parts.append(clause)
            continue
        if _PERSON.search(part) or (card_id == "zhyw_search" and re.search(_LOOKUP, part)):
            # An individual field takes precedence over generic wording such as "多少".
            personal_field = re.search(_PERSON_FIELD, part)
            if personal_field or not _AGGREGATE.search(part):
                # The full instruction already passed _QUERY. The object and question
                # can be in separate clauses, so do not require a second, narrower verb.
                if not _NO_IDENTIFIER.fullmatch(part):
                    caps.append(PERSON)
                    continue
                if re.search(_LOOKUP, part) and not re.search(r"在押|在册|释放|监内", part):
                    # Clarification still carries a private lookup, even without a tool call.
                    caps.append(PERSON)
                    clarify = "请提供要查询的罪犯姓名或业务编号。"
                    continue
        other_parts.append(part)
    return _ReadInput(other_parts, caps, clarify, creative, bool(gate_distribution))


def read_guards(message: str, card: DeskChatContext | None) -> ReadGoals | None:
    request = _read_input(message, card)
    if not isinstance(request, _ReadInput):
        return request
    if request.capabilities:
        return ReadGoals(tuple(request.capabilities), clarify=request.clarify)
    return None


def read_goals(
    message: str, card: DeskChatContext | None = None, *, clock: TurnClock | None = None,
) -> ReadGoals | None:
    """Legacy intent and analysis are only selected by the off path."""
    request = _read_input(message, card)
    if not isinstance(request, _ReadInput):
        return request
    text = "".join(message.split())
    card_id = card.card_id if card else None
    other_parts, caps = request.parts, request.capabilities
    clarify, creative = request.clarify, request.creative
    gate_distribution = request.gate_distribution
    facts = "".join(other_parts)
    exclude_summary = bool(
        _EXCLUDE_ZHYW.search(text) or re.search(r"(?:只|仅)(?:用|查|看)指挥中心", text)
    )
    facts = _EXCLUDE_ZHYW.sub("", facts)
    today = (clock or TurnClock()).today
    days = _days(facts, card, today)
    relative_span = bool(
        days and days[-1] == today.isoformat() and _RELATIVE_SPAN.search(facts)
        and not _DATE.search(text) and not re.search(r"[今昨前][天日]|\d+[日号]", text)
    )
    named_units = tuple(dict.fromkeys(_UNIT.findall(facts)))
    unit = named_units[0] if named_units else None
    unit_mode: Literal["global", "group", "specific", "ambiguous"] = "global"
    if len(named_units) > 1:
        unit_mode, unit = "group", "、".join(named_units)
    elif unit:
        unit_mode = "specific"
    elif re.search(rf"(?:那|这|某|该|本|我们)个?的?{_UNIT_KIND}", facts):
        unit_mode, unit = "ambiguous", "指定单位"
    elif _GROUP.search(facts):
        unit_mode, unit = "group", "各监区"
    elif re.search(_UNIT_KIND, facts):
        unit_mode, unit = "ambiguous", "指定单位"
    units_today = len(days) > 1 and days[-1] == today.isoformat() and bool(re.search(
        rf"今[天日](?:的|对比|比较)?(?:各|每个?|所有|哪些|哪几个?)?{_UNIT_KIND}|"
        rf"{_UNIT_KIND}今[天日]", facts,
    ))
    custody: list[str] = []
    summary: list[str] = []
    police: list[str] = []
    periods: list[str] = []
    difference = bool(re.search(r"差额|相差|差多少|差几人|差值", facts))
    share = bool(re.search(r"占比|比例|占在册", facts) and re.search(r"重点罪|三类罪犯", facts))
    if facts:
        inmate_scope = re.sub(
            r"(?:职工|员工|民警|工人)(?:的)?在册|在册(?:职工|员工|民警|工人)", "", facts
        )
        if "在册" in inmate_scope and (
            re.search(r"在押|[罪押]犯|犯人|全监|监区|指挥中心|综合业务", facts)
            or card_id in {"zhzx_situation", "zhzx_custody", "zhyw_custody"}
        ):
            custody.append("zc")
        if re.search(r"(?<!不)在押|监内(?:罪犯|犯人)", inmate_scope):
            custody.append("zy")
        if "押犯情况" in facts or difference and custody or (
            not custody and units_today and unit_mode == "group"
            and re.search(r"全监狱?(?:趋势|走势)", facts) and "监区" in facts
            and not re.search(r"主班|值班|警力|民警", facts)
        ):
            custody = ["zc", "zy"]
        for key, label in ZHYW_METRIC_LABELS.items():
            if key not in CUSTODY and label in facts:
                summary.append(key)
        if "释放" in facts or "待释" in facts:
            summary.extend("sf_" + n for n in re.findall(r"(180|90|60|30|7)天", facts))
            if any(
                re.search(r"今日|今天", part) and re.search(r"释放|待释", part)
                for part in other_parts
            ):
                summary.append("sf_0")
            if "本月" in facts and "待释" in facts:
                summary.append("sf_bywsf")
        if share:
            summary.append("zc")
            if "重点罪" in facts:
                summary.extend(("sfsd", "slzf", "se", "shei", "sfsq", "xjf", "gj"))
        if summary or re.search(r"重点罪[类犯]|释放预警|综合业务汇总|押犯态势", facts):
            caps.append(SUMMARY)
        if (
            card and card.metric and not custody and not summary
            and re.search(r"本项|这项|这个指标", facts)
        ):
            (custody if card.metric in CUSTODY else summary).append(card.metric)
        # A separate release question must not move the situation's custody
        # count into the owner's summary snapshot.
        summary_custody = not summary or any(
            "综合业务" in part and re.search(r"在册|(?<!不)在押", part) for part in other_parts
        )
        if summary_custody and "综合业务" in facts and "指挥中心" not in facts and not re.search(
            r"综合业务(?:平台)?(?:待办|的?寄押|的?释放)", facts
        ):
            if custody and (unit or days != (today.isoformat(),)):
                clarify = "综合业务仅提供本人范围当前快照，无法核实指定日期或单位。"
            summary.extend(custody)
            custody.clear()
        elif (
            "综合业务" in facts and "指挥中心" in facts
            and re.search(r"对[比照]|两[边者]|分别", facts)
        ):
            summary.extend(custody)
        if summary:
            caps.append(SUMMARY)
        if custody:
            caps.append(SITUATION if len(days) == 1 else TREND)
            if len(days) > 1 and unit_mode == "group":
                caps.append(SITUATION)
            if unit_mode == "ambiguous":
                clarify = "请提供需要查询的准确单位名称。"
            elif not days:
                clarify = "请指定 1 至 31 天的查询日期范围。"
    for label, field in (
        ("指挥长", "commander"), ("值班长", "duty_leader"), ("主班领导", "unit_leader_names"),
        ("值班警力", "duty_police"), ("备勤警力", "reserve_police"),
    ):
        if label in facts:
            police.append(field)
    if police or re.search(r"民警.{0,4}值班|值班民警", facts):
        caps.append(SITUATION)
    if re.search(r"分公司.{0,12}值班|值班.{0,6}分公司|分管劳务", facts) or (
        card_id == "erp_lines" and "值班" in facts
    ):
        caps.append("erp.get_duty")
    if re.search(r"门禁|门岗|[Aa][Bb]门|外来人员|外来车辆", facts):
        gates = _GATES.search(facts)
        if re.search(r"在内|在监|监内|未出|滞留", facts) or (
            not gates and re.search(r"当前|现在", facts)
        ):
            caps.append("menjin.get_in_prison")
        if is_explicit_detail_authorized(text, exposure_for("menjin.search_access")):
            caps.append("menjin.search_access")
        elif re.search(r"人次|进出|出入", facts):
            caps.append("menjin.get_stats")
            if re.search(r"今[日天]", facts):
                periods.append("today")
            if "本月" in facts:
                periods.append("month")
        elif gates and "menjin.get_in_prison" not in caps:
            caps.append("menjin.list_gates")
    if re.search(r"待办|流程", facts):
        if "综合业务" in facts:
            caps.append("zhyw.list_todos")
        if "oa" in facts.casefold():
            caps.append("oa.list_pending_workflows")
    if "体检" in facts or card_id == "tj_exam" and "报名" in facts:
        detail = is_explicit_detail_authorized(text, exposure_for("tijian.list_registrations"))
        caps.append("tijian.list_registrations" if detail else "tijian.get_stats")
    for capability, pattern in (
        ("oa.list_pending_documents", "待阅公文"), ("oa.list_system_messages", "系统消息"),
        ("emobile.latest_notifications", "旧版?IM.{0,6}通知|系统消息和通知|E-Mobile.{0,6}通知"),
        ("work.list_assigned", "要办的事|我的待办里|到期的事|工作台.{0,8}待办"),
        ("work.list_sent", "我交办"), ("work.list_completed", "我办结|办结.{0,4}事项"),
        ("desk.list_memos", "备忘录"), ("desk.list_applications", "常用应用"),
        ("u8.get_budget", "预算|账套"), ("erp.get_staff_counts", "员工在册|在册员工|员工分布"),
        ("erp.get_task_progress", "预估人均|月、周任务|(?:生产|本月)任务进度"),
        ("erp.list_line_progress", "产线.{0,6}(?:离目标|进度|排行|达标)"),
        ("erp.search_stage_targets", "挂牌(?:整改|对策|目标)"),
    ):
        if re.search(pattern, facts, re.I):
            caps.append(capability)
    work_peak: Literal["handling", "week"] | None = None
    analytical = not creative and bool(_ANALYSIS.search(facts) or gate_distribution)
    if analytical and "我的待办" in facts and "work.list_assigned" not in caps:
        caps.append("work.list_assigned")
    if not creative and not clarify and "最多" in facts:
        assigned = "work.list_assigned" in caps or "我的待办" in facts
        if (
            re.search(r"(?:未来|接下来|今后)(?:一周|[7七]天)", facts)
            and "到期" in facts and re.search(r"哪一?[天日]|每天|逐日", facts)
            and (assigned or re.search(r"哪一?[天日]到期(?:的待办|的任务)?最多", facts))
        ):
            work_peak = "week"
        elif assigned and re.search(r"哪一?[类种]|哪[个一]?(?:类别|类型|分类)", facts):
            work_peak = "handling"
        if work_peak and "work.list_assigned" not in caps:
            caps.append("work.list_assigned")
    if not caps and not clarify:
        if re.search(r"(?:根据|结合|基于)(?:今天|今日|当前)的?数据", facts):
            clarify = "请指定要核实的业务指标或数据来源。"
        else:
            return None
    return ReadGoals(
        capabilities=tuple(dict.fromkeys(caps)), custody=tuple(custody),
        summary=tuple(dict.fromkeys(summary)), days=days, unit=unit, difference=difference,
        reference=bool(custody and not exclude_summary
                       and days == (today.isoformat(),) and unit is None
                       and not re.search(r"综合业务|指挥中心|只查|仅查", facts)),
        creative=creative, clarify=clarify, police=tuple(police),
        periods=tuple(periods), share=share,
        prioritize_todo=card_id == "todo" and "work.list_assigned" in caps,
        work_peak=work_peak, unit_mode=unit_mode, exclude_summary=exclude_summary,
        analytical=analytical or bool("最多" in facts and not work_peak and not creative),
        ask_cause=bool(_CAUSE.search(facts)), named_units=named_units, units_today=units_today,
        relative_span=relative_span,
    )


def repeated_length(text: str) -> int:
    longest = run = 0
    previous = ""
    for char in text:
        if not char.isspace():
            run = run + 1 if char == previous else 1
            longest = max(longest, run)
            previous = char
    return longest


def abnormal_history_pair(question: str, answer: str, *, semantic: bool = False) -> bool:
    if repeated_length(answer) < 256 or re.search(r"重复|连续输出|复读", question):
        return False
    # A corrupt historical answer needs no fresh intent analysis or date resolution.
    if semantic:
        return _read_input(question, None) is not None
    return read_goals(question) is not None
