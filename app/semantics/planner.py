"""Compile only user-grounded scopes. A plan neither binds an identity nor grants a read."""

import re
from calendar import monthrange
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
    r"(?:(?:[今去本上]|\d{4})年)?(?:第?[一二三四1-4]季度|(?:1[0-2]|0?[1-9])月(?!\d))"
    rf"|(?:{DATE_PATTERN.pattern})(?:[至到~～-](?:{DATE_PATTERN.pattern}|\d{{1,2}}[日号]))?"
    rf"|(?:最近|近|过去|未来|接下来|今后){SPAN_COUNT}个?(?:天|日|周|月|年)"
    r"|当日|[今昨前明][日天]|[本上这]个?[月周]|(?:[今去本上]|\d{4})年度?|明年"
    r"|历史|当前|目前(?:为止)?|实时|现在"
)
_CHAIN = re.compile(r"先.{1,80}(?:再|然后|接着)|根据.{1,40}结果|再查(?:它|该|其|这些)")
_REFERENCE = re.compile(
    r"(?<!应)该|其(?!中|他|余)|它|[那这](?:个|条|家)(?!数)|上述|前者|后者|所选"
)
_SELECTION = re.compile(r"最[高低多少大小]|第一名|排名第一|居首|垫底|选出|找出")
_CREATIVE = re.compile(r"【创作】|提纲|汇报口径|工作建议|发言稿|撰写|写一(?:份|段|篇)")
_COMPLEX = re.compile(
    r"对比|比较|相比|分别|排名|排行|排序|趋势|走势|变化|分析|同比|环比|差[额距]|相差|波动"
    r"|最多|最少|最高|最低|峰值|前[一二三四五六七八九十\d]+名|逐日|每个|按.{1,6}分组"
    r"|各自|逐个|多[个项]|[且＋+]|同时|以及|并[查看]|另外|顺便|再看|跨系统|[；;]|(?:如果|超过|低于|大于|小于).{1,24}(?:再|的|就)"
)
_NEGATIVE = re.compile(
    r"(?:请)?(?:不要|不用|无需|不看|不查|别|勿)(?:看|查|列出|提供|展示|给我)?"
    r"(?:个人|人员|具体)?(?:名单|明细|清单|姓名|记录|个人信息)[。！!，, ]*"
)
_NON_DEPARTMENTS = ("干部", "内部", "全部", "外部", "部门", "部分", "处理", "科学", "本科")
_OBJECT_PREFIX = (
    r"当前|默认|本|该|某|其|上述|[这那哪]个?|[这那哪]条|个|条|有?哪些|有?哪个|有?多少个?|"
    r"有?几家|有?几个?|所有|全部"
)
_GENERIC = re.compile(
    rf"(?:{_OBJECT_PREFIX})?(?:科|部|处)"
    r"|它|该|其中|本单位|全体|全院|当前|默认|目前|清单|名单|人员名单"
    r"|(?:第|每页)?[\d一二三四五六七八九十]+(?:页|条)|(?:本|下一?|上一?|末|首|当前)页"
    r"|(?:该|这个|那个|上述)对象|其|上述"
    r"|(?:体检报名|报名|员工|开工)人数"
    r"|(?:人数|人次|数|总数|数量|情况|态势|趋势|走势|统计|汇总|分布|进度|占比)"
)
RANK_LIMIT = re.compile(
    r"(前|后|倒数|最高|最低|最少|最多)\s*(?:的\s*)?([一二三四五六七八九十两\d]+)"
    r"(?![一二三四五六七八九十两\d]|\s*个?[天日周月年])"
)
_CLARIFY = "未能可靠区分各子问的时间、对象或限制条件，请分项说明后再查。"


_NOW = {"目前", "目前为止", "当前", "现在", "实时"}
_MONTH = {"本月", "这个月", "这月"}
_PREVIOUS = {"上月", "上个月"}


def _windows(text: str, registry: SemanticRegistry) -> tuple[str, ...]:
    text = "".join(text.split())
    for phrase in registry.non_time_phrases:
        text = text.replace(phrase, " ")
    if re.search(r"(?:最近|过去|近).{1,5}[天日]", text):
        text = re.sub(r"含今[天日]", "", text)
    return tuple(dict.fromkeys(m[0] for m in _WINDOW.finditer(text)))


def _specific(name: str, registry: SemanticRegistry = DEFAULT_REGISTRY) -> bool:
    system = re.sub(r"^(?:智能|当前|本|我的)|(?:系统|平台)$", "", name).casefold()
    return bool(name and system not in registry.domain_names
                and all(system != title.casefold() for title in registry.domain_names.values())
                and not registry.collective.search(name)
                and not _GENERIC.fullmatch("".join(name.split()))
                and not re.fullmatch(
                    rf"(?:{_OBJECT_PREFIX})?(?:{registry.objects})", "".join(name.split()),
                )
                and not any(p.generic_pattern and re.fullmatch(p.generic_pattern, name, re.I)
                            for p in registry.packs)
                and not name.endswith(_NON_DEPARTMENTS))


def default_department(node: QuestionNode, registry: SemanticRegistry = DEFAULT_REGISTRY) -> bool:
    for domain in node.domains:
        pack = registry.by_domain.get(domain)
        if pack and pack.default_filter:
            field, cue, collective = pack.default_filter
            suffix = dict(pack.entity_filters)[field]
            return bool(re.search(cue, node.intent)
                        and not re.search(collective, re.sub(cue, "", node.intent))
                        and not any(re.search(f"(?:{suffix})$", e) for e in node.target_entities))
    return False


def _nested(names: tuple[str, ...], registry: SemanticRegistry) -> bool:
    return len(names) == 2 and any(
        p.nested_entity and re.search(p.nested_entity[0], names[0])
        and re.search(p.nested_entity[1], names[1]) for p in registry.packs
    )


def _entities(text: str, registry: SemanticRegistry = DEFAULT_REGISTRY) -> tuple[str, ...]:
    names = []
    prefixes = (
        r"查询|查看|查|看|统计|对比|比较|一下|关于|和|与|以及|的|指定|仅|只|"
        r"所有|分别|然后|找出|最低|最高|最多|最少|换成|刚才|里|再|按"
        + "".join("|" + p.entity_prefix for p in registry.packs if p.entity_prefix)
    )
    text = re.sub(rf"第\s*([\d一二三四五六七八九十百]+)\s*(?={registry.objects})",
                  r"第\1", text)
    text = re.sub(r"(?:[前后]|倒数)?\s*[\d一二三四五六七八九十两]+\s*[个条]\s*"
                  rf"(?:{registry.objects})", " ", text)
    text = re.sub(r"(?:(?:这|那|哪|该|每|各|默认|当前)[个条些]?|有?多少个?|有?几家|有?几个?)"
                  rf"(?:{registry.objects})", " ", text)
    for m in registry.entity.finditer(_WINDOW.sub(" ", text)):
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
    entities = _entities(text, registry)
    if (
        _CHAIN.search(text)
        or _COMPLEX.search(text)
        or re.search(rf"各(?:{registry.objects})", text)
        or len(registry.domains(text)) > 1
        or len(entities) > 1 and not _nested(entities, registry)
        or len(_windows(text, registry)) > 1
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
    period = re.fullmatch(
        r"(?:(?P<year>[今去本上]|\d{4})年)?(?:第?([一二三四1-4])季度|(\d{1,2})月)", requested,
    )
    if period:
        year_text = period[1] or "今"
        year = int(year_text) if year_text.isdecimal() else clock.today.year - (year_text in "去上")
        if period[2]:
            start = 3 * (int(normalize_entity(period[2])) - 1) + 1
            days = tuple(f"{year:04}-{i:02}" for i in range(start, start + 3))
        else:
            month = int(period[3])
            if not 1 <= month <= 12 or not year:
                return TimeScope(requested, ())
            key = f"{year:04}-{month:02}"
            end = (clock.today.day if (year, month) == (clock.today.year, clock.today.month)
                   else monthrange(year, month)[1])
            return TimeScope(requested, (key,), month_days=tuple(
                f"{key}-{day:02}" for day in range(1, end + 1)
            ))
    elif requested == "当日" or requested in _NOW:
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
    return TimeScope(requested, days, is_today=days == (clock.today.isoformat(),))


def _supports_year(spec: CapabilitySemantics) -> bool:
    params = spec.time.parameters
    return spec.time.fiscal_year is not None or params == ("year",) or (
        "date_from" in params and "date_to" in params and spec.coverage.max_days is None
    )


def _supports_month(spec: CapabilitySemantics, scope: TimeScope) -> bool:
    params = spec.time.parameters
    return spec.time.fiscal_year is not None or len(scope.compiled) == 1 and (
        "month" in params or "effective_month" in params
        or "date_from" in params and "date_to" in params
        and (spec.coverage.max_days is None or spec.coverage.max_days >= 31)
    )


def _gap(node: QuestionNode, clock: TurnClock, registry: SemanticRegistry) -> str | None:
    scope = node.time_scope
    for domain in node.domains:
        pack = registry.by_domain.get(domain)
        if pack and pack.scope_gap and (gap := pack.scope_gap(node, clock)):
            return gap
        if scope.requested and scope.compiled and len(scope.compiled[0]) == 7:
            hints = registry.lookup_terms(node.intent)
            choices = pack.capabilities if pack else ()
            matched = [c for c in choices if c.capability_id in hints]
            if not any(_supports_month(c, scope) for c in matched or choices):
                return "该来源不支持按指定月份或季度查询。"
    if not scope.requested:
        return None
    if not scope.compiled:
        return "无法按所问时段查询，请明确支持的日期范围。"
    if scope.requested == "今年" and any(
        p.event_terms and node.domains == (p.domain,) for p in registry.packs
    ):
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


def _distinct_windows(text: str, clock: TurnClock, registry: SemanticRegistry) -> tuple[str, ...]:
    # Equivalent dates (including a parenthesized ISO date) have one lock.
    windows: dict[object, str] = {}
    for term in _windows(text, registry):
        days = _time(term, clock).compiled
        key = ("now",) if term in _NOW else days or term
        windows.setdefault(key, term)
    if (clock.today.isoformat(),) in windows and not any(
        p.event_terms and p.domain in registry.domains(text) for p in registry.packs
    ):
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
            # Do not match a numeric suffix or a fragment of a quoted name.
            if any(key in normalize_entity(e) for e in entities) or not re.search(
                rf"(?<!\d){re.escape(key)}(?!\d)", normalize_entity(message),
            ):
                return None
        names[key] = source.get(key, name)
    return tuple(names.values())


def _preserves_scopes(
    message: str, nodes: list[QuestionNode], clock: TurnClock, registry: SemanticRegistry,
) -> bool:
    """Keep independently stated entity/date/measure tuples together after splitting."""
    for pack in registry.packs:
        if not pack.snapshot_terms or not any(pack.domain in n.domains for n in nodes):
            continue
        override = registry.by_domain.get(pack.snapshot_override)
        for part in re.split(r"[，,；;。！？!?]|另外|顺便", message):
            units = _entities(part, registry)
            terms = _distinct_windows(part, clock, registry)
            metrics = [m for m in pack.snapshot_terms if m in part and m not in "".join(units)]
            if not metrics or len(units) != 1 or len(terms) > 1 or (
                override and override.display_name in part
            ):
                continue
            day = _time(terms[0], clock).compiled if terms else ()
            matched = [n for n in nodes if pack.domain in n.domains
                       and units[0] in n.target_entities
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
    windows = _distinct_windows(message, clock, registry)
    entities = _entities(message, registry)
    domains = registry.domains(message)
    context: tuple[str, ...] = ()
    if dept := getattr(card_context, "dept", None):
        context = (dept,)
    for pack in registry.packs:
        if not pack.followup:
            continue
        followup, excluded, clarify = pack.followup
        if previous_question and re.search(r"^(那|再|换成)|刚才|" + followup, message):
            prior = _entities(previous_question, registry)
            if len(prior) == 1 and registry.domains(previous_question) == (pack.domain,):
                context = prior
                if (not entities and (domains == (pack.domain,) or not domains and windows)
                        and not registry.collective.search(message)
                        and not re.search("各|每|排名|最少|最多|最高|最低|" + excluded, message)):
                    entities, domains = prior, (pack.domain,)
        if (not entities and re.search(followup, message) and not _CHAIN.search(message)
                and not re.search("最多|最少|最高|最低", message)):
            return QuestionPlan(mode, (), clarify, "ambiguous_entity")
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
                    "查询|统计|多少|人数|数量|占比|排名|名单|明细", intent,
                ) and not any(
                    cue in intent for spec in registry.capabilities.values()
                    for measure in spec.measures for cue in measure.cues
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
    known = set(registry.domain_names)
    nodes: list[QuestionNode] = []
    detail = next((c for c in registry.capabilities.values()
                   if c.detail_topic and c.capability_id.partition(".")[0] in domains), None)
    detail_domain = detail.capability_id.partition(".")[0] if detail else ""
    topic = detail.detail_topic if detail else ""
    authorized_details: list[str] = []
    if detail and not exclude and is_explicit_detail_authorized(message, detail.exposure):
        authorized_details = [part for part in DETAIL_CLAUSES.split(message)
                              if is_explicit_detail_authorized(part, detail.exposure)]
    release_detail = len(authorized_details) == 1 and topic in authorized_details[0]
    for row in rows:
        key, intent = row["id"], row["intent"].strip()
        deps = tuple(dict.fromkeys(row["depends_on"]))
        if not known.issuperset(row["domains"]):
            return failed_plan("invalid_node")
        if (release_detail and not row["exclude_detail"] and not deps
                and re.search("名单|人员清单", intent)
                and not registry.domains(intent) and row["domains"] == [detail_domain]):
            intent = topic + intent
        local = registry.domains(intent)
        for pack in registry.packs:
            if not pack.snapshot_override:
                continue
            pair = {pack.domain, pack.snapshot_override}
            if (pair.issubset(domains) and pack.domain in local
                    and pack.snapshot_override not in local):
                local = (pack.domain,)
            if len(domains) == 1 and set(local + domains) <= pair:
                local = domains
        if len(domains) == 1 and not local:
            local = domains
        targets = local or tuple(row["domains"])
        owner = registry.by_domain.get(targets[0]) if len(targets) == 1 else None
        if owner and owner.qualify:
            intent = owner.qualify(intent, message)
        if domains and not set(targets).issubset(domains):
            return failed_plan("unknown_domain")
        names = _grounded_names(
            intent, row["target_entities"], message, entities, context, registry,
        )
        if names is None:
            return failed_plan("unknown_entity")
        times = _distinct_windows(intent, clock, registry) or _distinct_windows(
            row["requested"], clock, registry,
        )
        if deps:
            # A second calculation over the same rows does not select an entity.
            parents = [n for n in nodes if n.id in deps]
            selection = any(n.target_entities or (
                _SELECTION.search(n.intent) and re.search(registry.objects, n.intent)
            ) for n in parents)
            new_query = any(
                targets != n.domains or any(
                    _time(term, clock).compiled != n.time_scope.compiled for term in times
                ) for n in parents
            )
            reference = _REFERENCE.search(intent)
            explicit = re.search(
                rf"(?:该|这[个条]|那[个条]|上述|所选)(?:对象|{registry.objects})", intent,
            )
            if not explicit and not (selection and not names and (
                reference or new_query or _CHAIN.search(message) and _REFERENCE.search(message)
                or re.search(rf"(?:再查|然后查|接着查).{{0,8}}(?:{registry.objects})", intent)
                or re.search(rf"最[高低多少].{{0,8}}的(?:{registry.objects})", intent)
            )):
                deps = ()
        if not names and not deps and len(entities) == 1 and len(domains) <= 1:
            names = entities
        if owner and owner.default_filter and not names and domains == targets:
            _, cue, collective = owner.default_filter
            if (default := re.search(cue, message)) and not (
                re.search(collective, message) or re.search(cue, intent)
            ):
                intent = default[0] + intent
        if (mode == "graph" and detail and detail_domain in targets and authorized_details
                and is_explicit_detail_authorized(intent, detail.exposure)):
            # The user's detail clause owns the lock. A summary elsewhere in this turn
            # cannot expand it, even if the split still covers both periods globally.
            candidates = [part for part in authorized_details
                          if (topic in part) == (topic in intent)]
            if len(candidates) != 1:
                return failed_plan("ambiguous_detail")
            original = _distinct_windows(candidates[0], clock, registry)
            if times and tuple(_time(t, clock).compiled for t in times) != tuple(
                _time(t, clock).compiled for t in original
            ):
                return failed_plan("detail_window_mismatch")
            times = original
            if not times and windows:
                return failed_plan("ambiguous_detail")
        elif (not times and len(windows) == 1 and len(domains) <= 1
              and not (owner and owner.snapshot_terms and _SELECTION.search(intent) and any(
                  key in child["depends_on"] and _distinct_windows(child["intent"], clock, registry)
                  and _REFERENCE.search(child["intent"]) for child in rows
              ))):
            times = windows
        if (owner and owner.event_terms and "今年" in _windows(intent, registry)
                and not re.search(owner.event_terms, message)):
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
            if (owner and owner.compare_months and len(bound) == 2 and set(bound) & _MONTH
                    and set(bound) & _PREVIOUS and re.search("比|差|环比|变化", intent)):
                comparison = _time(bound[1], clock)
            elif (not owner or not owner.snapshot_terms or len(bound) != 2
                  or not re.search("比|差|变化", intent)):
                return failed_plan("ambiguous_window")
        requested = bound[0] if bound else ""
        scope = _time(requested, clock)
        if owner and owner.event_terms and requested in _NOW:
            scope = TimeScope("", ())
        if not requested and owner and owner.default_scope:
            scope = owner.default_scope(card_context, clock)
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
    if any(p.event_terms and p.domain in n.domains and (
        not n.time_scope.compiled or n.time_scope.requested == "今年"
    ) for n in nodes for p in registry.packs):
        covered.update(_NOW)
    if len(nodes) > 12:
        return failed_plan("node_count")
    if len(nodes) == 1 and len(entities) > 1 and not _nested(entities, registry):
        # A single shared time window and domain are already proven. Split peers
        # deterministically without another model call or mixing their filters.
        if (len(domains) != 1 or len(entities) > 12
                or set(nodes[0].target_entities) != set(entities)):
            return failed_plan("incomplete_split")
        nodes = [replace(nodes[0], id=f"Q{i}", target_entities=(entity,))
                 for i, entity in enumerate(entities, 1)]
    if (
        _CHAIN.search(message) and _SELECTION.search(message)
        and re.search(registry.objects, message)
        and (_REFERENCE.search(message) or len(windows) > 1 and not entities)
        and not any(n.depends_on for n in nodes)
        or (len(entities) > 1 or len(windows) > 1)
        and not _preserves_scopes(message, nodes, clock, registry)
        or not set(windows).issubset(covered)
        or not set(entities).issubset(e for n in nodes for e in n.target_entities)
        or not set(domains).issubset(d for n in nodes for d in n.domains)
    ):
        return failed_plan("lost_constraint")
    # Derived clauses over a single grouping share the original row set and scope.
    if (len(domains) == 1 and not entities and len(windows) <= 1
            and re.search("分类|分组|类型", message) and re.search("占|比例|极差|相差", message)
            and all(n.domains == domains and not (n.gap or n.target_entities or n.depends_on)
                    and n.exclude_detail == nodes[0].exclude_detail
                    and n.time_scope == nodes[0].time_scope for n in nodes)
            and any((spec := registry.get(key)) and any(m.group_by for m in spec.measures)
                    and all(re.search("占|比例|极差|相差|最[多少]", n.intent)
                            and set(registry.lookup_terms(n.intent)) <= {key} for n in nodes[1:])
                    for key in registry.lookup_terms(message))):
        nodes = [replace(nodes[0], intent=message)]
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
        elif spec.detail_topic:
            return ()
    if custody_reference and not candidates and spec and spec.reference_domain:
        candidates = [n for n in plan.executable
                      if spec.reference_domain in n.domains and not n.target_entities]
    shared = bool(spec and spec.shared)
    owner = registry.by_domain.get(domain)
    if refs is None:
        if any(n.depends_on and domain in n.domains for n in plan.nodes):
            return ()
        if len(candidates) > 1:
            named = {normalize_entity(v) for k, _ in (owner.entity_filters if owner else ())
                     if isinstance(v := arguments.get(k), str)}
            if named:
                candidates = [n for n in candidates if named.intersection(
                    normalize_entity(e) for e in n.target_entities
                )]
            day = arguments.get("date") or arguments.get("date_from")
            if day:
                candidates = [n for n in candidates if day in (
                    n.time_scope.month_days or n.time_scope.compiled
                )]
        if len(candidates) != 1 and not (
            candidates and len({n.time_scope for n in candidates}) == 1
            and (all(n.target_entities for n in candidates)
                 or (shared or spec and spec.implicit_shared)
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
        and not (spec.time.event_year
                 and n.time_scope.requested == "今年") for n in selected
    ):
        return ()
    if spec and spec.exposure.explicit_only and any(n.exclude_detail for n in selected):
        return ()
    if spec and any(
        n.time_scope.compiled and len(n.time_scope.compiled[0]) == 7
        and not _supports_month(spec, n.time_scope) for n in selected
    ):
        return ()
    if spec and spec.time.parameters == ("period",) and any(
        len(n.time_scope.compiled) == 7 and "月" not in n.time_scope.requested
        for n in selected if n.time_scope.requested
    ):
        return ()
    updates = [_locked_arguments(n, capability, arguments, registry) for n in selected]
    if not updates or any(u != updates[0] for u in updates):
        return ()
    locks = updates[0]
    if owner and owner.default_filter and any(default_department(n, registry) for n in selected):
        if not all(default_department(n, registry) for n in selected):
            return ()
        arguments.pop(owner.default_filter[0], None)
    if "compare_date_from" in locks:
        arguments.pop("compare_effective_month", None)
    if "date_from" in locks:
        arguments.pop("date", None)
        arguments.pop("effective_month", None)
        if spec and spec.unfiltered_interval and not any(
            re.search(spec.unfiltered_interval, n.intent) for n in selected
        ):
            for field in spec.coverage.excluded_filters:
                arguments.pop(field, None)
    if "month" in locks:
        arguments.pop("date", None)
    if "effective_month" in locks and "as_of_date" not in locks:
        arguments.pop("as_of_date", None)
    if "date" in locks:
        arguments.pop("year", None)
        arguments.pop("month", None)
        arguments.pop("date_from", None)
        arguments.pop("date_to", None)
    if spec:
        for key, conflicts in spec.conflicts:
            if key in locks:
                for field in conflicts:
                    arguments.pop(field, None)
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
    if spec.argument_locks:
        locks.update(spec.argument_locks(node))
    fill_default = not any(k in args for k in params) and not set(params) & {"range", "period"}
    if days and (scope.requested or fill_default):
        if len(days) == 1 and len(days[0]) == 7:
            if "month" in params:
                locks.update(year=int(days[0][:4]), month=int(days[0][5:]))
            elif "date_from" in params and "date_to" in params:
                locks.update(date_from=scope.month_days[0], date_to=scope.month_days[-1])
            elif "effective_month" in params:
                locks["effective_month"] = days[0] + "-01"
        elif len(days[0]) == 4 and "date_from" in params:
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
    owner = registry.by_domain[capability.partition(".")[0]]
    for field, suffix in owner.entity_filters:
        if field in spec.filters:
            matches = {e for e in node.target_entities if re.search(f"(?:{suffix})$", e)}
            if len(matches) == 1:
                locks[field] = matches.pop()
    return locks
