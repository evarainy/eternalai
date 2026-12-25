"""Compile only user-grounded scopes. A plan neither binds an identity nor grants a read."""

import re
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Literal

from jsonschema import Draft202012Validator

from app.semantics.clock_time import DATE_PATTERN, SPAN_COUNT, TimeScope, TurnClock, parse_days
from app.semantics.contracts import CapabilitySemantics, excludes_detail
from app.semantics.entities import normalize_entity
from app.semantics.registry import SemanticRegistry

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
    rf"(?:{DATE_PATTERN.pattern})(?:[至到~～](?:{DATE_PATTERN.pattern}|\d{{1,2}}[日号]))?"
    rf"|(?:最近|近|过去|未来|接下来|今后){SPAN_COUNT}个?(?:天|日|周|月|年)"
    r"|当日|[今昨前明][日天]|[本上这]个?[月周]|(?:[今去本上]|\d{4})年度?|明年"
    r"|(?<!事项)(?<!备注)历史|当前|目前|实时|现在"
)
_CHAIN = re.compile(r"先.{1,80}(?:再|然后|接着)|根据.{1,40}结果|再查(?:它|该|其|这些)")
_COMPLEX = re.compile(
    r"对比|比较|相比|分别|排名|排行|排序|趋势|走势|变化|分析|同比|环比|差[额距]|相差|波动"
    r"|最多|最少|最高|最低|峰值|前[一二三四五六七八九十\d]+名|逐日|各监区|各单位|每个|按.{1,6}分组"
    r"|各自|逐个|多[个项]|[且＋+]|同时|以及|并[查看]|另外|顺便|跨系统|[；;]|(?:如果|超过|低于|大于|小于).{1,24}(?:再|的|就)"
)
_ENTITY = re.compile(
    r"收教中心|严管(?:监区)?|第?[一二三四五六七八九十百零〇两\d]+(?:监区|分公司|车间|产线)"
    r"|[a-zA-Z]+门(?:岗)?|[东南西北]门(?:岗)?|办公室|纪检监察室|特警队"
    r"|[\u4e00-\u9fffA-Za-z0-9]{1,20}?(?:分公司|车间|监区|产线|科室|科|处|部|医院|[一二三四五六七八九十]线)"
    r"(?=的|有|多少|在押|在册|体检|报名|产值|进度|最近|今天|哪条产线|[\d一二三四五六七八九十]+号?产线|[，。、与和及\s]|$)"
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
    r"(?:该|其|本|哪条|有?哪些|有?哪个|有?多少个?|有?几家|所有|全部)?"
    r"(?:监区|单位|分公司|车间|科室|部门|产线|门岗|科|部|处)"
    r"|它|该|其中|(?:在押|在册|体检|报名|体检报名|员工|开工)?"
    r"(?:人数|人次|数|总数|数量|情况|态势|趋势|走势|统计|汇总|分布|进度)?"
    r"|(?:人均|实时|月)?产值|达标天数|达标|完成率|任务进度|产线进度|产品构成|报名率|占比"
)
_DOMAINS = {
    "zhzx": "指挥中心|监管态势|监区|收教中心|严管|日报",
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
    if "待办" in text and not {"oa", "zhyw"}.intersection(explicit):
        explicit += ("work",)
    hints = tuple(key.split(".")[0] for key in registry.lookup_terms(text))
    if "综合业务" in text and "zhzx" not in explicit:
        hints = tuple(d for d in hints if d != "zhzx")
    return tuple(dict.fromkeys((*explicit, *hints)))


def _windows(text: str) -> tuple[str, ...]:
    # “含今日” qualifies a rolling span, it does not introduce a separate day.
    text = re.sub(r"含今[天日]", "", text) if re.search(r"(?:最近|过去|近).{1,4}天", text) else text
    return tuple(dict.fromkeys(m[0] for m in _WINDOW.finditer(text)))


def _specific(name: str) -> bool:
    return bool(name and not _COLLECTIVE.search(name) and not _GENERIC.fullmatch(name)
                and not name.endswith(_NON_DEPARTMENTS))


def _line(name: str) -> bool:
    return name.endswith("产线") or bool(re.search(r"[一二三四五六七八九十\d]线$", name))


def _dept_line(names: tuple[str, ...]) -> bool:
    return len(names) == 2 and names[0].endswith(("分公司", "车间")) and _line(names[1])


def _entities(text: str) -> tuple[str, ...]:
    names = []
    prefixes = (
        r"查询|查看|查|看|统计|对比|比较|一下|关于|和|与|以及|的|体检|指定|仅|只|"
        r"全监|所有|分别|然后|找出|最低|最高|最多|最少|ERP"
    )
    for m in _ENTITY.finditer(_WINDOW.sub(" ", text)):
        name = re.split(prefixes, m[0], flags=re.I)[-1]
        if _specific(name):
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
    if not requested:
        return TimeScope("", ())
    days: tuple[str, ...]
    if requested == "当日":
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
                return "门禁进出统计仅支持今日或本月，通行记录另支持近七天。请指定可用时段。"
    if (
        "zhyw" in node.domains
        and scope.compiled != today
        and not ("待释" in node.intent and scope.requested in {"本月", "这月", "这个月"})
    ):
        return "综合业务仅提供当前快照，无法核实该历史时段。"
    if not scope.compiled:
        return "无法按所问时段查询，请明确支持的日期范围。"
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


def _grounded_intent(intent: str, message: str, split: bool) -> bool:
    if intent in message:
        return True
    if not split:
        return False
    # Only omit peer names and their conjunctions. Do not assemble a new
    # entity, metric, negation or time expression from individual characters.
    names = _entities(message)
    kept = set(_entities(intent))
    if not kept or not kept < set(names):
        return False
    # Tokenize once, longest first, so deleting 一监区 cannot split 十一监区.
    pattern = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    reduced = re.sub(pattern, lambda m: m[0] if m[0] in kept else "\0", message)
    connector = r"(?:以及|和|与|及|、)"
    return intent in re.sub(rf"{connector}\0|\0{connector}?", "", reduced)


def compile_question_plan(
    raw_json: object,
    *,
    message: str,
    clock: TurnClock,
    registry: SemanticRegistry,
    card_context: object | None,
) -> QuestionPlan:
    mode = classify_turn_complexity(
        message,
        clock=clock,
        registry=registry,
        has_card_context=card_context is not None,
    )
    windows = _windows(message)
    entities = _entities(message)
    domains = _domains(message, registry)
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
    for i, row in enumerate(rows, 1):
        key, intent = row["id"], row["intent"].strip()
        if (key != f"Q{i}" or not intent or not _grounded_intent(intent, message, len(rows) > 1)
                or not set(row["depends_on"]).issubset(remap)):
            return failed_plan("invalid_node")
        if _NEGATIVE.fullmatch(intent):
            remap[key] = ""
            continue
        remap[key] = f"Q{len(retained) + 1}"
        retained.append(dict(row, id=remap[key], depends_on=[
            remap[d] for d in row["depends_on"] if remap[d]
        ]))
    exclude = len(retained) != len(rows) or excludes_detail(message)
    rows = retained
    if not rows or len(rows) == 1 and (len(domains) > 1 or len(windows) > 1):
        return failed_plan("incomplete_split")
    known = set(_DOMAINS) | {p.domain for p in registry.packs} | set(domains)
    nodes: list[QuestionNode] = []
    for row in rows:
        key, intent = row["id"], row["intent"].strip()
        deps = tuple(dict.fromkeys(row["depends_on"]))
        if not known.issuperset(row["domains"]):
            return failed_plan("invalid_node")
        local = _domains(intent, registry)
        if "综合业务" in message and "zhzx" not in domains and local == ("zhzx",):
            local = ("zhyw",)
        targets = local or tuple(row["domains"])
        if domains and not set(targets).issubset(domains):
            return failed_plan("unknown_domain")
        names = tuple(row["target_entities"])
        if any(not x.strip() or x not in message for x in names):
            return failed_plan("unknown_entity")
        if mode == "graph" and any(x not in intent for x in names):
            return failed_plan("ambiguous_entity")
        names = tuple(dict.fromkeys((*_entities(intent), *(x for x in names if _specific(x)))))
        if any(name not in message for name in names):
            return failed_plan("unknown_entity")
        if not names and not deps and len(entities) == 1 and len(domains) <= 1:
            names = entities
        times = _windows(intent)
        if len(times) > 1:
            return failed_plan("ambiguous_window")
        requested = times[0] if len(times) == 1 else row["requested"]
        if len(windows) == 1 and (len(domains) <= 1 or len(rows) == 1):
            requested = windows[0]
        if requested and requested not in windows:
            return failed_plan("unknown_window")
        scope = _time(requested, clock)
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
        )
        nodes.append(replace(node, gap=_gap(node, clock, registry)))
    if len(nodes) == 1 and len(entities) > 1 and not _dept_line(entities):
        # A single shared time window and domain are already proven. Split peers
        # deterministically without another model call or mixing their filters.
        if (len(domains) != 1 or len(entities) > 12
                or set(nodes[0].target_entities) != set(entities)):
            return failed_plan("incomplete_split")
        nodes = [replace(nodes[0], id=f"Q{i}", target_entities=(entity,))
                 for i, entity in enumerate(entities, 1)]
    if (
        _CHAIN.search(message)
        and not any(n.depends_on for n in nodes)
        or _CHAIN.search(message) and any(
            n.independent and re.search("再查|然后|接着", n.intent) for n in nodes
        )
        or not set(windows).issubset(n.time_scope.requested for n in nodes)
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

    if custody_reference and not candidates and capability == "zhyw.get_summary":
        candidates = [n for n in plan.executable if "zhzx" in n.domains and not n.target_entities]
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
            candidates and all(n.target_entities for n in candidates)
            and len({n.time_scope for n in candidates}) == 1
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
    spec = registry.get(capability)
    if spec and not _supports_year(spec) and any(
        n.time_scope.compiled and len(n.time_scope.compiled[0]) == 4 for n in selected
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
    if "date_from" in locks:
        arguments.pop("date", None)
        arguments.pop("effective_month", None)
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
