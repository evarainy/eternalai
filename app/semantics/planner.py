"""Compile only user-grounded scopes. A plan neither binds an identity nor grants a read."""

import re
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Literal

from jsonschema import Draft202012Validator

from app.semantics.clock_time import DATE_PATTERN, SPAN_COUNT, TimeScope, TurnClock, parse_days
from app.semantics.contracts import (
    DETAIL_CLAUSES,
    CapabilitySemantics,
    excludes_detail,
    is_explicit_detail_authorized,
)
from app.semantics.entities import normalize_entity
from app.semantics.registry import DEFAULT_REGISTRY, SemanticRegistry

Mode = Literal["fast", "graph"]


@dataclass(frozen=True, slots=True)
class QuestionNode:
    id: str
    intent: str
    domains: tuple[str, ...]
    target_entities: tuple[str, ...]
    time_scope: TimeScope
    depends_on: tuple[str, ...] = ()
    exclude_detail: bool = False
    gap: str | None = None
    comparison: TimeScope | None = None

    @property
    def independent(self) -> bool:
        return not self.depends_on


@dataclass(frozen=True, slots=True)
class QuestionPlan:
    mode: Mode
    nodes: tuple[QuestionNode, ...]
    clarification: str | None = None
    fallback_reason: str | None = None

    @property
    def executable(self) -> tuple[QuestionNode, ...]:
        return tuple(n for n in self.nodes if n.independent and not n.gap)


_STRINGS = {"type": "array", "items": {"type": "string"}}
_FIELDS = {
    "id": {"type": "string"},
    "intent": {"type": "string", "description": "保留原文限定词，多对象可按原序拼接对象和共用片段"},
    "domains": _STRINGS,
    "target_entities": _STRINGS,
    "requested": {"type": "string", "description": "原文时间短语，无则空串"},
    "depends_on": _STRINGS,
    "exclude_detail": {"type": "boolean"},
}
QUESTION_PLAN_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["nodes"],
    "properties": {
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": list(_FIELDS),
                "properties": _FIELDS,
            },
        }
    },
}
_VALIDATOR = Draft202012Validator(QUESTION_PLAN_JSON_SCHEMA)
_WINDOW = re.compile(
    rf"(?:{DATE_PATTERN.pattern})(?:[至到~～-](?:{DATE_PATTERN.pattern}|\d{{1,2}}[日号]))?"
    rf"|(?:最近|近|过去|未来|接下来|今后){SPAN_COUNT}个?(?:天|日|周|月|年)"
    r"|当日|[今昨前明][日天]|[本上这]个?[月周]|(?:[今去本上]|\d{4})年度?|明年"
    r"|(?<!事项)(?<!备注)历史|当前(?!分公司|车间|单位|产线|账套)|目前(?:为止)?|实时(?!产值)|现在"
)
_CHAIN = re.compile(r"先.{1,80}(?:再|然后|接着)|根据.{1,40}结果|再查(?:它|该|其|这些)")
_REFERENCE = re.compile(
    r"(?<!应)该|其(?!中|他|余)|它|[那这](?:个|条|家)(?!数)|上述|前者|后者|所选"
)
_SELECTION = re.compile(r"最[高低多少大小]|第一名|排名第一|居首|垫底|选出|找出")
_OBJECT = re.compile(r"监区|单位|产线|车间|分公司|科室|部门|门岗|机构")
_DEPARTMENTS = re.compile(
    r"全厂|跨分公司|(?:各|所有|全部|每个|哪[个家]?)(?:车间|分公司)"
    r"|(?:车间|分公司)(?:间|排名|排行)"
)
_CREATIVE = re.compile(r"【创作】|提纲|汇报口径|工作建议|发言稿|撰写|写一(?:份|段|篇)")
_COMPLEX = re.compile(
    r"对比|比较|相比|分别|排名|排行|排序|趋势|走势|变化|分析|同比|环比|差[额距]|相差|波动"
    r"|最多|最少|最高|最低|峰值|前[一二三四五六七八九十\d]+名|逐日|各监区|各单位|每个|按.{1,6}分组"
    r"|各自|逐个|多[个项]|[且＋+]|同时|以及|并[查看]|另外|顺便|再看|跨系统|[；;]|(?:如果|超过|低于|大于|小于).{1,24}(?:再|的|就)"
)
_ENTITY = re.compile(
    r"收教中心|严管(?:监区)?|第?[一二三四五六七八九十百零〇两\d]+(?:监区|分公司|车间|产线)"
    r"|[a-zA-Z]+门(?:岗)?|[东南西北]门(?:岗)?|办公室|纪检监察室|特警队"
    r"|[\u4e00-\u9fffA-Za-z0-9]{1,20}?(?:分公司|车间|监区|产线|科室|科|处|部|医院|[一二三四五六七八九十]线)"
    r"(?=报|在|本月|上月|今天|昨天|[”’\"？：]|的|有|多少|在押|在册|体检|报名|产值|进度|最近|今天|哪条产线|[\d一二三四五六七八九十]+号?产线|[，。、与和及\s]|$)"
)
_COLLECTIVE = re.compile(
    r"全监|全厂|所有|全部|(?:各|每个|每一)(?:监区|单位|科室?|部门|车间|产线|门岗|分公司)"
)
_NEGATIVE = re.compile(
    r"(?:请)?(?:不要|不用|无需|不看|不查|别|勿)(?:看|查|列出|提供|展示|给我)?"
    r"(?:个人|人员|具体)?(?:名单|明细|清单|姓名|记录|个人信息)[。！!，, ]*"
)
_NON_DEPARTMENTS = ("干部", "内部", "全部", "外部", "部门", "部分", "处理", "科学", "本科")
_GENERIC = re.compile(
    r"(?:当前|默认|本|该|某|其|[这那哪]个?|[这那哪]条|个|条|哪条|有?哪些|有?哪个|有?多少个?|有?几家|所有|全部)?"
    r"(?:监区|单位|分公司|车间|科室|部门|产线|门岗|科|部|处)"
    r"|它|该|其中|本单位|全体|全院|当前|默认|目前|待办(?:事项)?|公文|事项|清单|名单|人员名单"
    r"|(?:待释|在押|在册|寄押|已释)?(?:人员|罪犯|犯人)|(?:实际)?(?:在押|在册|待释|寄押)(?:人数|数|总数)?"
    r"|指挥长|值班长|在内人数|总报名人数|职工体检|体检活动|门岗类型|应用类型|办理类型|超期"
    r"|(?:当前账号)?可见(?:的)?门岗|(?:ERP)?(?:当前|默认)分公司"
    r"|(?:本|当前|全|整个|默认)?账套(?:全部)?(?:预算)?(?:指标|明细|项目)?"
    r"|(?:本页|全部|所有|今年)?(?:预算|超支)?(?:指标|明细|项目|指标明细|执行率|预算额|超支)"
    r"|(?:第|每页)?[\d一二三四五六七八九十]+(?:页|条)|(?:本|下一?|上一?|末|首|当前)页"
    r"|(?:该|这个|那个|上述)对象|其|上述(?:单位|部门|监区|产线)?"
    r"|(?:在押|在册|体检|报名|体检报名|员工|开工)?"
    r"(?:人数|人次|数|总数|数量|情况|态势|趋势|走势|统计|汇总|分布|进度)?"
    r"|(?:人均|实时|月)?产值|达标天数|达标|完成率|任务进度|产线进度|产品构成|报名率|占比"
)
RANK_LIMIT = re.compile(
    r"(前|后|倒数|最高|最低|最少|最多)\s*(?:的\s*)?([一二三四五六七八九十两\d]+)"
    r"(?![一二三四五六七八九十两\d]|\s*个?[天日周月年])"
)
_DOMAINS = {
    "zhzx": "指挥中心|监管态势|监区|收教中心|严管|日报|指挥长|值班长|全监",
    "zhyw": "综合业务|待释|释放预警|罪犯快查",
    "work": "工作台|交办|到期|周期事项",
    "oa": "oa|公文|系统消息",
    "erp": "erp|分公司|车间|产线|产值",
    "menjin": "门禁|门岗|ab门|通行",
    "tijian": "体检",
    "u8": "u8|预算|账套",
}
_CLARIFY = "未能可靠区分各子问的时间、对象或限制条件，请分项说明后再查。"


def _domains(text: str, registry: SemanticRegistry) -> tuple[str, ...]:
    text = "".join(text.split())
    explicit = tuple(k for k, pattern in _DOMAINS.items() if re.search(pattern, text, re.I))
    if "待办" in text and (
        "工作台" in text or not re.search(r"(?:OA|综合业务)(?:的|系统)?待办", text, re.I)
    ):
        explicit += ("work",)
    hints = tuple(key.split(".")[0] for key in registry.lookup_terms(text))
    # Scope an explicit source to its clause. A later release query must not
    # move an independent custody question into the summary snapshot.
    if "综合业务" in text and "指挥中心" not in text:
        parts = re.split(r"[，,。？！；;!?]|另外|顺便|同时", text)
        if not any("综合业务" not in part and re.search("在押|在册|监区", part)
                   for part in parts):
            explicit = tuple(d for d in explicit if d != "zhzx")
            hints = tuple(d for d in hints if d != "zhzx")
    return tuple(dict.fromkeys((*explicit, *hints)))


_NOW = {"目前", "目前为止", "当前", "现在", "实时"}
_MONTH = {"本月", "这个月", "这月"}
_PREVIOUS = {"上月", "上个月"}


def _windows(text: str) -> tuple[str, ...]:
    text = "".join(text.split())
    if re.search(r"(?:最近|过去|近).{1,5}[天日]", text):
        text = re.sub(r"含今[天日]", "", text)
    return tuple(dict.fromkeys(m[0] for m in _WINDOW.finditer(text)))


def _specific(name: str, registry: SemanticRegistry = DEFAULT_REGISTRY) -> bool:
    system = re.sub(r"^(?:智能|当前|本|我的)|(?:系统|平台)$", "", name).casefold()
    return bool(name and system not in _DOMAINS
                and all(system != title.casefold() for title in registry.domain_names.values())
                and not _COLLECTIVE.search(name) and not _GENERIC.fullmatch("".join(name.split()))
                and not name.endswith(_NON_DEPARTMENTS))


def _line(name: str) -> bool:
    return name.endswith("产线") or bool(re.search(r"[一二三四五六七八九十\d]线$", name))


def default_department(node: QuestionNode) -> bool:
    return bool(
        "erp" in node.domains and re.search("当前分公司|默认分公司", node.intent)
        and not _DEPARTMENTS.search(re.sub("当前分公司|默认分公司", "", node.intent))
        and not any(e.endswith(("分公司", "车间")) for e in node.target_entities)
    )


def _dept_line(names: tuple[str, ...]) -> bool:
    return len(names) == 2 and names[0].endswith(("分公司", "车间")) and _line(names[1])


def _entities(text: str, registry: SemanticRegistry = DEFAULT_REGISTRY) -> tuple[str, ...]:
    names = []
    prefixes = (
        r"查询|查看|查|看|统计|对比|比较|一下|关于|和|与|以及|的|体检|指定|仅|只|"
        r"全监|所有|分别|然后|找出|最低|最高|最多|最少|ERP|换成|刚才|体检里|里|再|按"
    )
    text = re.sub(r"第\s*([\d一二三四五六七八九十百]+)\s*(?=监区|分公司|车间|产线)", r"第\1", text)
    text = re.sub(r"(?:[前后]|倒数)?\s*[\d一二三四五六七八九十两]+\s*[个条]\s*"
                  r"(?:监区|科室|部门|车间|产线|门岗|分公司)", " ", text)
    text = re.sub(r"(?:这|那|哪|该|每|各|默认|当前)[个条些]?"
                  r"(?:监区|科室|部门|车间|产线|门岗|分公司)", " ", text)
    for m in _ENTITY.finditer(_WINDOW.sub(" ", text)):
        name = re.split(prefixes, m[0], flags=re.I)[-1]
        if _specific(name, registry):
            names.append(name)
    return tuple(dict.fromkeys(names))


def classify_turn_complexity(
    message: str,
    *,
    clock: TurnClock,
    registry: SemanticRegistry,
    has_card_context: bool,
) -> Mode:
    """An explicit interval is one window. A card alone adds no second question."""
    text = "".join(message.split())
    entities = _entities(text)
    if (
        _CHAIN.search(text)
        or _COMPLEX.search(text)
        or len(_domains(text, registry)) > 1
        or len(entities) > 1 and not _dept_line(entities)
        or len(_windows(text)) > 1
        or has_card_context
        and re.search("另一个|其他系统|除此之外", text)
    ):
        return "graph"
    return "fast"


def _time(requested: str, clock: TurnClock) -> TimeScope:
    requested = "".join(requested.split())
    if not requested:
        return TimeScope("", ())
    days: tuple[str, ...]
    if requested == "当日" or requested in _NOW:
        days = (clock.today.isoformat(),)
    elif requested in {"本月", "这个月", "这月"}:
        days = clock.month_days()
    elif requested in {"上月", "上个月"}:
        days = clock.month_days(previous=True)
    elif re.fullmatch(r"(?:[今去本上]|\d{4})年度?", requested):
        year = (
            int(requested[:4])
            if requested[0].isdigit()
            else clock.today.year - (requested[0] in "去上")
        )
        days = (str(year),)
    elif re.fullmatch(r"(未来|接下来|今后)([7七]天|一周)", requested):
        days = tuple((clock.today + timedelta(days=i)).isoformat() for i in range(7))
    elif requested.startswith(("未来", "接下来", "今后")) or (
        requested.endswith(("年", "月", "周"))
        and requested not in {"本周", "近一周", "过去一周", "最近一周"}
    ):
        days = ()
    else:
        days = parse_days(requested, None, clock.today)
    return TimeScope(requested, days)


def _supports_year(spec: CapabilitySemantics) -> bool:
    params = spec.time.parameters
    return params == ("year",) or (
        "date_from" in params and "date_to" in params and spec.coverage.max_days is None
    )


def _gap(node: QuestionNode, clock: TurnClock, registry: SemanticRegistry) -> str | None:
    scope = node.time_scope
    if not scope.requested:
        return None
    today = (clock.today.isoformat(),)
    if "menjin" in node.domains:
        if re.search("在内|滞留|未出", node.intent) and scope.compiled != today:
            return "门禁在内人数仅支持当前快照，无法核实该历史时段。"
        detail = "记录" in node.intent or "明细" in node.intent
        if scope.compiled != today and scope.requested not in {"本月", "这个月", "这月"}:
            if not detail or scope.compiled != clock.recent_days(7):
                return "门禁进出统计仅支持今日或本月，不支持所问时段。通行明细另支持近7天。"
    if (
        "zhyw" in node.domains
        and scope.compiled != today
        and not ("待释" in node.intent and scope.requested in {"本月", "这月", "这个月"})
    ):
        return "综合业务仅提供当前快照，不支持历史日期查询。"
    if not scope.compiled:
        return "无法按所问时段查询，请明确支持的日期范围。"
    if node.domains == ("tijian",) and scope.requested == "今年":
        return None
    if len(scope.compiled[0]) == 4:
        hints = registry.lookup_terms(node.intent)
        for pack in registry.packs:
            if pack.domain not in node.domains:
                continue
            matched = [spec for spec in pack.capabilities if spec.capability_id in hints]
            if not any(_supports_year(spec) for spec in matched or pack.capabilities):
                return "无法按所问年度查询，请明确支持的日期范围。"
    return None


def failed_plan(reason: str) -> QuestionPlan:
    # Without a validated split there is no proof that a qualifier is local.
    return QuestionPlan("graph", (), _CLARIFY, reason)


def _distinct_windows(text: str, clock: TurnClock) -> tuple[str, ...]:
    # Equivalent dates (including a parenthesized ISO date) have one lock.
    windows: dict[object, str] = {}
    for term in _windows(text):
        days = _time(term, clock).compiled
        key = ("now",) if term in _NOW else days or term
        windows.setdefault(key, term)
    if "体检" not in text and (clock.today.isoformat(),) in windows:
        windows.pop(("now",), None)
    return tuple(windows.values())


def _grounded_names(
    intent: str, supplied: list[str], message: str, entities: tuple[str, ...],
    context: tuple[str, ...], registry: SemanticRegistry,
) -> tuple[str, ...] | None:
    names: dict[str, str] = {}
    source = {normalize_entity(x): x for x in (*context, *entities)}
    for name in (*_entities(intent, registry), *supplied):
        name = name.strip()
        if not _specific(name, registry):
            continue
        key = normalize_entity(name)
        if key not in source:
            # Do not match 一监区 inside 十一监区 or a suffix of a quoted name.
            if any(key in normalize_entity(e) for e in entities) or not re.search(
                rf"(?<!\d){re.escape(key)}(?!\d)", normalize_entity(message),
            ):
                return None
        names[key] = source.get(key, name)
    return tuple(names.values())


def _preserves_custody_scopes(
    message: str, nodes: list[QuestionNode], clock: TurnClock,
) -> bool:
    """Keep independently stated unit/date/measure tuples together after paraphrasing."""
    if not any("zhzx" in n.domains for n in nodes):
        return True
    for part in re.split(r"[，,；;。！？!?]|另外|顺便", message):
        units = _entities(part)
        terms = _distinct_windows(part, clock)
        metrics = set(re.findall("在押|在册", part))
        if not metrics or len(units) != 1 or len(terms) > 1 or "综合业务" in part:
            continue
        day = _time(terms[0], clock).compiled if terms else ()
        matched = [n for n in nodes if "zhzx" in n.domains and units[0] in n.target_entities
                   and (not day or n.time_scope.compiled == day)]
        if not matched or not all(any(m in n.intent for n in matched) for m in metrics):
            return False
    return True


def compile_question_plan(
    raw_json: object,
    *,
    message: str,
    clock: TurnClock,
    registry: SemanticRegistry,
    card_context: object | None,
    previous_question: str = "",
) -> QuestionPlan:
    mode = classify_turn_complexity(
        message,
        clock=clock,
        registry=registry,
        has_card_context=card_context is not None,
    )
    windows = _distinct_windows(message, clock)
    entities = _entities(message, registry)
    domains = _domains(message, registry)
    context: tuple[str, ...] = ()
    if dept := getattr(card_context, "dept", None):
        context = (dept,)
    if previous_question and re.search(r"^(那|再|换成)|刚才|[这那该]个?监区", message):
        prior = _entities(previous_question, registry)
        if len(prior) == 1 and _domains(previous_question, registry) == ("zhzx",):
            context = prior
            if (not entities and (domains == ("zhzx",) or not domains and windows)
                    and not _COLLECTIVE.search(message)
                    and not re.search("各|每|排名|最少|最多|最高|最低|指挥长|值班|警力", message)):
                entities, domains = prior, ("zhzx",)
    if (not entities and re.search(r"[这那该某]个?监区", message)
            and not _CHAIN.search(message) and not re.search("最多|最少|最高|最低", message)):
        return QuestionPlan(mode, (), "请提供要查询的监区名称。", "ambiguous_entity")
    rows: list[dict[str, Any]]
    if mode == "fast":
        rows = [
            {
                "id": "Q1",
                "intent": message,
                "domains": domains,
                "target_entities": entities,
                "requested": "",
                "depends_on": (),
                "exclude_detail": False,
            }
        ]
    elif isinstance(raw_json, dict) and _VALIDATOR.is_valid(raw_json):
        rows = raw_json["nodes"]
    else:
        return failed_plan("invalid_schema")
    if not 1 <= len(rows) <= 12:
        return failed_plan("node_count")
    # Validate references against the original graph before dropping constraint-only rows.
    retained: list[dict[str, Any]] = []
    remap: dict[str, str] = {}
    exclude = excludes_detail(message)
    for i, row in enumerate(rows, 1):
        key, intent = row["id"], row["intent"].strip()
        if (key != f"Q{i}" or not intent
                or not set(row["depends_on"]).issubset(remap)):
            return failed_plan("invalid_node")
        if _NEGATIVE.fullmatch(intent):
            exclude = True
            remap[key] = ""
            continue
        if (len(rows) > 1 and _CREATIVE.search(message) and _CREATIVE.search(intent)
                and not re.search(
                    "查询|统计|多少|人数|数量|在册|在押|产值|报名|占比|排名|名单|明细", intent,
                )):
            remap[key] = ""
            continue
        remap[key] = f"Q{len(retained) + 1}"
        retained.append(dict(row, id=remap[key], depends_on=[
            remap[d] for d in row["depends_on"] if remap[d]
        ]))
    rows = retained
    if not rows or len(rows) == 1 and len(domains) > 1:
        return failed_plan("incomplete_split")
    known = set(registry.domain_names) | {"u8"}
    nodes: list[QuestionNode] = []
    detail = registry.get("zhyw.drilldown")
    authorized_details: list[str] = []
    if detail and not exclude and is_explicit_detail_authorized(message, detail.exposure):
        authorized_details = [part for part in DETAIL_CLAUSES.split(message)
                              if is_explicit_detail_authorized(part, detail.exposure)]
    release_detail = len(authorized_details) == 1 and "待释" in authorized_details[0]
    for row in rows:
        key, intent = row["id"], row["intent"].strip()
        deps = tuple(dict.fromkeys(row["depends_on"]))
        if not known.issuperset(row["domains"]):
            return failed_plan("invalid_node")
        if (release_detail and not row["exclude_detail"] and not deps
                and re.search("名单|人员清单", intent)
                and not _domains(intent, registry) and row["domains"] == ["zhyw"]):
            intent = "待释" + intent
        local = _domains(intent, registry)
        if "zhzx" in domains and "zhyw" in domains and re.search("在押|在册", intent):
            if "综合业务" not in intent and "待释" not in intent:
                local = ("zhzx",)
        if len(domains) == 1 and (not local or set(local + domains) <= {"zhyw", "zhzx"}):
            local = domains
        targets = local or tuple(row["domains"])
        if (targets == ("zhzx",) and re.search("监区|单位", intent)
                and re.search("人数|排名|较少|较低", intent)
                and not re.search("在册|在押|警力|民警|值班", intent)):
            metrics = set(re.findall("在册|在押", message))
            if len(metrics) == 1:
                intent += " " + metrics.pop()
        # A split count/share request can leave the limit only in the shared clause.
        if (targets == ("tijian",) and re.search("科室|部门", intent)
                and not RANK_LIMIT.search(intent) and not re.search("各科室|各部门|全部", intent)):
            limits = [rank for part in re.split("同时|另外|以及|[，,；;。]", message)
                      if re.search("科室|部门", part) and not re.search("医院|机构|年龄", part)
                      for rank in RANK_LIMIT.finditer(part)]
            if len(limits) == 1:
                intent += " " + limits[0][0] + "名"
        if domains and not set(targets).issubset(domains):
            return failed_plan("unknown_domain")
        names = _grounded_names(
            intent, row["target_entities"], message, entities, context, registry,
        )
        if names is None:
            return failed_plan("unknown_entity")
        times = _distinct_windows(intent, clock) or _distinct_windows(row["requested"], clock)
        if deps:
            # A second calculation over the same rows does not select an entity.
            parents = [n for n in nodes if n.id in deps]
            selection = any(n.target_entities or (
                _SELECTION.search(n.intent) and _OBJECT.search(n.intent)
            ) for n in parents)
            new_query = any(
                targets != n.domains or any(
                    _time(term, clock).compiled != n.time_scope.compiled for term in times
                ) for n in parents
            )
            reference = _REFERENCE.search(intent)
            explicit = re.search(
                r"(?:该|这[个条]|那[个条]|上述|所选)(?:监区|单位|对象|产线|车间|分公司)", intent,
            )
            if not explicit and not (selection and not names and (
                reference or new_query or _CHAIN.search(message) and _REFERENCE.search(message)
                or re.search(r"(?:再查|然后查|接着查).{0,8}(?:监区|产线|车间|分公司)", intent)
                or re.search(r"最[高低多少].{0,8}的(?:监区|产线|车间|分公司)", intent)
            )):
                deps = ()
        if not names and not deps and len(entities) == 1 and len(domains) <= 1:
            names = entities
        if (targets == ("erp",) and not names and domains == ("erp",)
                and (default := re.search(r"(当前|默认)分公司", message))
                and not _DEPARTMENTS.search(message)
                and not re.search(r"(当前|默认)分公司", intent)):
            intent = default[0] + intent
        if (mode == "graph" and detail and "zhyw" in targets and authorized_details
                and is_explicit_detail_authorized(intent, detail.exposure)):
            # The user's detail clause owns the lock. A summary elsewhere in this turn
            # cannot expand it, even if the split still covers both periods globally.
            candidates = [part for part in authorized_details
                          if ("待释" in part) == ("待释" in intent)]
            if len(candidates) != 1:
                return failed_plan("ambiguous_detail")
            original = _distinct_windows(candidates[0], clock)
            if times and tuple(_time(t, clock).compiled for t in times) != tuple(
                _time(t, clock).compiled for t in original
            ):
                return failed_plan("detail_window_mismatch")
            times = original
            if not times and windows:
                return failed_plan("ambiguous_detail")
        elif (not times and len(windows) == 1 and len(domains) <= 1
              and not (targets == ("zhzx",) and _SELECTION.search(intent) and any(
                  key in child["depends_on"] and _distinct_windows(child["intent"], clock)
                  and _REFERENCE.search(child["intent"]) for child in rows
              ))):
            times = windows
        if (targets == ("tijian",) and "今年" in _windows(intent)
                and not re.search("新增|逐日|每日", message)):
            # The year qualifies the event, not a range of daily registrations.
            times = tuple(t for t in times if t not in _NOW) or ("今年",)
        bound: list[str] = []
        for term in times:
            days = _time(term, clock).compiled
            matched = term if term in windows else next((
                w for w in windows if days and days == _time(w, clock).compiled
            ), None)
            if not matched:
                return failed_plan("unknown_window")
            if matched not in bound:
                bound.append(matched)
        comparison = None
        if len(bound) > 1:
            if (targets == ("erp",) and len(bound) == 2 and set(bound) & _MONTH
                    and set(bound) & _PREVIOUS and re.search("比|差|环比|变化", intent)):
                comparison = _time(bound[1], clock)
            elif targets != ("zhzx",) or len(bound) != 2 or not re.search("比|差|变化", intent):
                return failed_plan("ambiguous_window")
        requested = bound[0] if bound else ""
        scope = _time(requested, clock)
        if targets == ("tijian",) and requested in _NOW:
            scope = TimeScope("", ())
        if not requested and "menjin" in targets:
            period = getattr(card_context, "period", None)
            card_days = {"today": (clock.today.isoformat(),), "7d": clock.recent_days(7),
                         "month": clock.month_days()}
            scope = TimeScope("", card_days.get(period or "", ()))
        if not requested and "zhzx" in targets:
            day = getattr(card_context, "date", None) or clock.today.isoformat()
            scope = TimeScope("", (day,))
        node = QuestionNode(
            key,
            intent,
            targets,
            names,
            scope,
            deps,
            exclude or row["exclude_detail"],
            comparison=comparison,
        )
        nodes.append(replace(node, gap=_gap(node, clock, registry)))
        if len(bound) == 2 and comparison is None:
            second = _time(bound[1], clock)
            if not any(n.domains == targets and n.target_entities == names
                       and n.time_scope == second and n.depends_on == deps for n in nodes):
                other = replace(node, id=f"Q{len(rows)+len(nodes)}", time_scope=second)
                nodes.append(replace(other, gap=_gap(other, clock, registry)))
    covered = {s.requested for n in nodes for s in (n.time_scope, n.comparison) if s}
    if any("tijian" in n.domains and not n.time_scope.compiled for n in nodes):
        covered.update(_NOW)
    if "今年" in covered and "体检" in message:
        covered.update(_NOW)
    if len(nodes) > 12:
        return failed_plan("node_count")
    if len(nodes) == 1 and len(entities) > 1 and not _dept_line(entities):
        # A single shared time window and domain are already proven. Split peers
        # deterministically without another model call or mixing their filters.
        if (len(domains) != 1 or len(entities) > 12
                or set(nodes[0].target_entities) != set(entities)):
            return failed_plan("incomplete_split")
        nodes = [replace(nodes[0], id=f"Q{i}", target_entities=(entity,))
                 for i, entity in enumerate(entities, 1)]
    if (
        _CHAIN.search(message) and _SELECTION.search(message) and _OBJECT.search(message)
        and (_REFERENCE.search(message) or len(windows) > 1 and not entities)
        and not any(n.depends_on for n in nodes)
        or (len(entities) > 1 or len(windows) > 1)
        and not _preserves_custody_scopes(message, nodes, clock)
        or not set(windows).issubset(covered)
        or not set(entities).issubset(e for n in nodes for e in n.target_entities)
        or not set(domains).issubset(d for n in nodes for d in n.domains)
    ):
        return failed_plan("lost_constraint")
    gaps = tuple(dict.fromkeys(n.gap for n in nodes if n.gap))
    return QuestionPlan(mode, tuple(nodes), " ".join(gaps) if gaps else None)


def recover_independent(
    failure: QuestionPlan, *, message: str, clock: TurnClock, registry: SemanticRegistry,
) -> QuestionPlan:
    """Only separately stated, self-contained aggregate reads survive a failed split."""
    parts = re.split(r"[；;。]|另外|同时", message.strip("；;。"))
    if not 2 <= len(parts) <= 12 or _CHAIN.search(message) or re.search(
        r"不|勿|别|仅|只|除|指定|名单|明细|这些|其中|该|上述|相同|如果|根据|按|对比|比较", message,
    ):
        return failure
    nodes: list[QuestionNode] = []
    for part in parts:
        if not re.search(r"人数|人次|总数|数量|汇总|统计", part) or not registry.lookup_terms(part):
            return failure
        single = compile_question_plan(
            None, message=part, clock=clock, registry=registry, card_context=None,
        )
        if single.mode != "fast" or not single.executable:
            return failure
        node = single.nodes[0]
        if not node.time_scope.requested or len(node.domains) != 1 or node.target_entities:
            return failure
        nodes.append(replace(node, id=f"Q{len(nodes)+1}", exclude_detail=True))
    return replace(failure, nodes=tuple(nodes), clarification=None)


def compile_read_arguments(
    plan: QuestionPlan,
    capability: str,
    arguments: dict[str, Any],
    refs: object,
    *,
    registry: SemanticRegistry,
    custody_reference: bool = False,
) -> tuple[str, ...]:
    """Apply explicit locks before SDK validation. Reject ambiguous or locked bindings."""
    domain = capability.split(".")[0]
    scoped = any(n.domains for n in plan.nodes)
    candidates = [n for n in plan.executable if not scoped or domain in n.domains]

    spec = registry.get(capability)
    if spec and spec.exposure.explicit_only and plan.mode == "graph":
        explicit = [n for n in candidates if is_explicit_detail_authorized(n.intent, spec.exposure)]
        if explicit:
            candidates = explicit
        elif capability == "zhyw.drilldown":
            return ()
    if custody_reference and not candidates and capability == "zhyw.get_summary":
        candidates = [n for n in plan.executable if "zhzx" in n.domains and not n.target_entities]
    shared = capability in {
        "work.list_assigned", "tijian.get_stats", "zhzx.list_daily_reports", "menjin.list_gates",
    }
    if refs is None:
        if any(n.depends_on and domain in n.domains for n in plan.nodes):
            return ()
        if len(candidates) > 1:
            named = {normalize_entity(v) for k in (
                "dept", "line_name", "unit", "gate_name", "department_name", "responsible_unit",
            ) if isinstance(v := arguments.get(k), str)}
            if named:
                candidates = [n for n in candidates if named.intersection(
                    normalize_entity(e) for e in n.target_entities
                )]
            day = arguments.get("date") or arguments.get("date_from")
            if day:
                candidates = [n for n in candidates if day in n.time_scope.compiled]
        if len(candidates) != 1 and not (
            candidates and len({n.time_scope for n in candidates}) == 1
            and (all(n.target_entities for n in candidates)
                 or (shared or capability == "zhzx.get_situation")
                 and not any(n.target_entities for n in candidates))
        ):
            return ()
        selected = candidates
    else:
        ids = [refs] if isinstance(refs, str) else refs
        if not isinstance(ids, list) or not ids or not all(isinstance(v, str) for v in ids):
            return ()
        selected = [n for n in candidates if n.id in ids]
        if len(selected) != len(set(ids)):
            return ()
        if shared and selected:
            selected = [n for n in candidates if n in selected or any(
                n.domains == s.domains and n.time_scope.compiled == s.time_scope.compiled
                and n.target_entities == s.target_entities and n.exclude_detail == s.exclude_detail
                for s in selected
            )]
    if spec and not _supports_year(spec) and any(
        n.time_scope.compiled and len(n.time_scope.compiled[0]) == 4
        and not (capability in {"tijian.get_stats", "tijian.list_events", "tijian.get_event"}
                 and n.time_scope.requested == "今年") for n in selected
    ):
        return ()
    if spec and spec.exposure.explicit_only and any(n.exclude_detail for n in selected):
        return ()
    if capability == "menjin.get_stats" and any(
        len(n.time_scope.compiled) == 7 and "月" not in n.time_scope.requested
        for n in selected if n.time_scope.requested
    ):
        return ()
    updates = [_locked_arguments(n, capability, arguments, registry) for n in selected]
    if any(u != updates[0] for u in updates):
        return ()
    locks = updates[0]
    if domain == "erp" and any(default_department(n) for n in selected):
        if not all(default_department(n) for n in selected):
            return ()
        arguments.pop("dept", None)
    if "compare_date_from" in locks:
        arguments.pop("compare_effective_month", None)
    if "date_from" in locks:
        arguments.pop("date", None)
        arguments.pop("effective_month", None)
        if capability == "zhzx.list_daily_reports" and not any(
            re.search("时段|早班|晚班|层级|班次", n.intent) for n in selected
        ):
            # A board series requires the unfiltered daily interval.
            arguments.pop("period", None)
            arguments.pop("row_level", None)
    if "month" in locks:
        arguments.pop("date", None)
    if "date" in locks:
        arguments.pop("year", None)
        arguments.pop("month", None)
        arguments.pop("date_from", None)
        arguments.pop("date_to", None)
    if "gate_name" in locks:
        arguments.pop("gate_id", None)
        arguments.pop("all_gates", None)
    arguments.update(locks)
    return tuple(n.id for n in selected)


def _locked_arguments(
    node: QuestionNode,
    capability: str,
    args: dict[str, Any],
    registry: SemanticRegistry,
) -> dict[str, Any]:
    locks: dict[str, Any] = {}
    spec = registry.get(capability)
    scope = node.time_scope
    days = scope.compiled
    if not spec:
        return locks
    params = spec.time.parameters
    if node.comparison and "compare_date_from" in params:
        pair = node.comparison.compiled
        locks.update(compare_date_from=pair[0], compare_date_to=pair[-1])
    if capability in {"zhyw.get_summary", "zhyw.drilldown"} and "待释" in node.intent:
        if scope.requested in {"本月", "这月", "这个月"}:
            locks["metric_key"] = "sf_bywsf"
        elif scope.requested in {"今日", "今天", "当日"}:
            locks["metric_key"] = "sf_0"
    fill_default = "menjin" not in node.domains and not any(k in args for k in params)
    if days and (scope.requested or fill_default):
        if len(days[0]) == 4 and "date_from" in params:
            locks.update(date_from=f"{days[0]}-01-01", date_to=f"{days[0]}-12-31")
        elif "date_from" in params and ("date" not in params or len(days) > 1):
            locks.update(date_from=days[0], date_to=days[-1])
        elif "month" in params and len(days) > 1:
            locks.update(year=int(days[0][:4]), month=int(days[0][5:7]))
        elif "date" in params:
            locks["date"] = args.get("date") if args.get("date") in days else days[-1]
        elif "year" in params:
            locks["year"] = int(days[0][:4])
        elif "as_of_date" in params:
            locks["as_of_date"] = days[-1]
            if "effective_month" in params:
                locks["effective_month"] = days[-1][:8] + "01"
        elif "period" in params or "range" in params:
            period = (
                "month"
                if "月" in scope.requested and not DATE_PATTERN.search(scope.requested)
                else "7d"
                if len(days) == 7
                else "today"
            )
            locks[params[0]] = period
    for field, suffix in (
        ("dept", ("分公司", "车间")),
        ("unit", ("监区", "中心", "严管", "科", "处")),
        ("department_name", ("科", "处", "部", "室", "监区", "队", "院")),
        ("responsible_unit", ("科", "处", "部", "室", "监区", "队", "院", "中心")),
        ("gate_name", ("门", "门岗")),
    ):
        if field in spec.filters:
            matches = {entity for entity in node.target_entities if entity.endswith(suffix)}
            if len(matches) == 1:
                locks[field] = matches.pop()
    if "line_name" in spec.filters:
        lines = [entity for entity in node.target_entities if _line(entity)]
        if len(lines) == 1:
            locks["line_name"] = lines[0]
    return locks
