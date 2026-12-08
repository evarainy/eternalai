"""Keep the original read targets separate from native tool-group activation."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from hashlib import sha256
from typing import Any, Literal

from app.chat_sources import (
    LOCAL_READS,
    SOURCE_OBSERVED_TIME_LABEL,
    SOURCE_READ_TIME_LABEL,
    ZHYW_METRIC_LABELS,
    BudgetOverrunScope,
    DeskChatContext,
    asks_private_messages,
    zulip_history_scope_separators,
)
from app.infra.orchestration.agentscope_runtime.catalog import CatalogTool
from app.infra.orchestration.agentscope_runtime.menjin_goals import (
    GATE_ACCESS,
    GATE_CURRENT,
    GATE_STATS,
    SCOPED_GATE_READS,
    MenjinGoal,
    continues_gate_aggregate,
    gate_flow_separators,
    gate_goals,
    gate_scope_continuation,
    gate_totals_view,
    has_gate_scope,
    original_gate_goals,
    original_gate_read,
)
from app.knowledge.capability_selection import canonical_json

MAX_READ_TARGETS = 12

# Clause and list boundaries apply across domains; registered facts can also
# make an elliptical clause an independent target.
_BOUNDARY = re.compile(
    r"(\s*(?:[，,、；;。！？!?＋+\r\n]+|以及|还有|并且|同时(?=查|看|列)|"
    r"然后|接着|另外|顺便|再(?=查|看|列|问)|和|与)\s*)"
)
_VIEW_CONTINUATIONS = frozenset({"，", ",", "、", "和", "与", "以及", "并且"})
_MORE_PREDICATE = re.compile(
    r"^(?:多少|几(?:[个名位人辆条件项笔天次份张本家元]|$)|哪些|没有|是否|能否)|[吗么]$"
)
_INDEPENDENT_QUESTION = re.compile(
    r"多少|几[个名位人辆条件项笔天次份张本家元]|哪[个些位种条项]|"
    r"什么|是否|能否|有没有|如何|怎么样|[吗么]$|"
    r"^(?:请|帮我)?(?:查|看|列|统计).*(?:总览|汇总|明细|列表|名单|趋势|排行|详情|进度|待办|待阅)$"
)
_INHERITED_COUNT = re.compile(r"^(?:多少|几)[个名位人辆条件项笔天次份张本家元]?[了呢吗么]?$")
_SUFFIX = re.compile(r"^(?:请按|按|以|仅限|只限|截止|截至|不含|排除|从中|其中)")
_FILLER = re.compile(r"^(?:您好|你好|请问|麻烦|帮我|请帮我|谢谢|麻烦你了)$")
_FIXED_MATERIAL_TERMS = ("固定文档", "固定资料", "规章制度", "制度", "规范", "手册", "条款")
_MATERIAL_SUBJECT = "|".join((*_FIXED_MATERIAL_TERMS, "文档", "资料"))
_MATERIAL_SELECTOR = r"这份|这本|该份|该|上述|前述|所选|本"
_MATERIAL_LOCATOR = (
    rf"(?:(?:{_MATERIAL_SELECTOR})?(?:{'|'.join(_FIXED_MATERIAL_TERMS)})|"
    rf"(?:{_MATERIAL_SELECTOR})(?:文档|资料)|《[^》]+》)"
)
_MATERIAL_SCOPE_LEAD = r"(?:请问|请)?(?:根据|依据|参照|参考|按照|按|基于)"
_MATERIAL_REFERENCE = rf"{_MATERIAL_SCOPE_LEAD}\s*{_MATERIAL_LOCATOR}"
_MATERIAL_SCOPE = re.compile(
    rf"^{_MATERIAL_SCOPE_LEAD}\s*"
    r"(?:(?:上述|以上|前述|之前|此前|刚才|上面|这份|这本|该份|该|有关|相关|已提供)的?)?"
    rf"(?:{_MATERIAL_SUBJECT}|《[^》]+》)(?:里|中)?的?(?:规定|内容|说明|要求)?$"
)
_DOCUMENT_POLITENESS = re.compile(r"^(?:(?:请问|请|能不能|能否|可以|能|麻烦|帮我)[\s：:，,]*)+")
_DOCUMENT_REMAINDER = r"[^，,；;。！？?]*$"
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
_DOCUMENT_FOLLOWUP = re.compile(r"《[^》]+》|(?P<link>并(?!非|不|未|无)|后再|后(?=请|帮我)|再)")

# The U8 discovery and display terms correspond to distinct snapshot projections.
_U8_BUDGET = "u8.get_budget"
_BUDGET_VIEWS = {
    "summary": ("预算执行率", "预算总览", "预算汇总", "预算总额"),
    "months": ("月度走势", "月度执行"),
    "rows": ("指标明细", "指标排名", "指标排行"),
    "total": ("表合计",),
}
_BUDGET_ROW_REFERENTS = ("指标", "科目", "项目", "部门")
_FISCAL_YEAR = re.compile(r"(?<![0-9])([0-9]{4})\s*年")
_BUDGET_PAGE = re.compile(r"第\s*([1-9][0-9]{0,3})\s*页")
_CUSTODY_COUNT_NAMES = tuple(f"{label}人数" for label in ZHYW_METRIC_LABELS.values())
_ZHYW_SUMMARY = "zhyw.get_summary"
_ZHYW_LABEL_TO_KEY = {label: key for key, label in ZHYW_METRIC_LABELS.items()}
_ZHYW_METRIC = re.compile("|".join(sorted(_ZHYW_LABEL_TO_KEY, key=len, reverse=True)))
_ZHYW_OVERVIEW = re.compile(
    r"押犯态势|综合业务(?:系统|平台)?(?:首页)?(?:的)?(?:全部|所有|各项|全量)?(?:\d+\s*项)?(?:统计)?指标"
)
_ZHYW_NAMED_OVERVIEW = re.compile(
    r"^(?:(?:请|帮我|先|把|将|查看|查询|看|查|列出)\s*)*"
    r"综合业务(?:系统|平台)?(?:首页)?的?(?:人员|押犯)?(?:汇总|总览)"
)
_ZHYW_AGGREGATE = re.compile(
    r"^(?:(?:请|帮我|查看|查询|看|查|统计|列出|综合业务|目前|现在|当前|的)\s*)*"
    rf"(?:{_ZHYW_METRIC.pattern})(?:人数|人次|数量|多少|几人)"
)
_ZHYW_ALL_METRICS = r"(?:全部|所有|各项|全量)(?:\d+\s*项)?指标"
_ZHYW_ALL_FIELDS = re.compile(rf"^(?:把|将)?{_ZHYW_ALL_METRICS}(?:一次)?(?:列清|列全)?$")
_ZHYW_SNAPSHOT_SCOPE = re.compile(
    r"^综合业务(?:系统|平台)?[^，,；;。！？!?]{0,40}?(?:快照|面板)"
)
_ZHYW_COVERAGE = re.compile(r"(?:覆盖)?(?:面板的?)?(?:全部|所有|各项|全量)(?:指标|读数)")
_ZHYW_DRILLDOWN_INFO = re.compile(r"(?:补记|标注)?可(?:展开|下钻)性")
_ZHYW_PERSON_LIST = re.compile(
    r"(?:查|列|展开|读取|给出|查看).{0,24}(?:人员名单|人员明细|犯人名单)"
)
_ZHYW_DRILLDOWN_AVAILABILITY = re.compile(
    r"(?:能否|是否|可否|能不能|哪些(?:指标)?)(?:可|能|支持)?下钻|支持下钻"
)
_ZHYW_DRILLDOWN_FIELD = re.compile(
    rf"(?:(?:各项|每项)(?:指标)?)?(?:{_ZHYW_DRILLDOWN_AVAILABILITY.pattern})"
)
_ZHYW_SUMMARY_FACETS = frozenset({"在押", "在册", "寄押", "重点类别", "释放预警"})
_OA_PENDING = "oa.list_pending_workflows"
_ASSISTANT_MATERIAL = "knowledge.assistant_material"
_ASSISTANT_MATERIAL_REQUEST = re.compile(r"助手(?:的|发布的)?资料|获准(?:查阅|查看)?的.{1,80}资料")
_OA_PENDING_COUNT = re.compile(r"总数|多少|几[条件项笔]")
_OWN_OA_INBOX = re.compile(r"(?:我的|本人(?:的)?)oa(?:待办|待审批)")
_OA_SCOPED = re.compile(
    r"部门|科室|单位|团队|今日|今天|昨天|本[周月年]|近[一二三四五六七八九十0-9]+|[0-9]+[年月日]"
)
_SAME_INBOX_COUNT = re.compile(
    r"(?:这些|上述|这份列表的)(?:待办|待审批事项)?的?(?:总数|有多少|有几[条件项笔])"
)
_OA_PAGE_VIEW = re.compile(
    r"(?P<page>第\s*(?:\d+|[一二三四五六七八九十百]+)\s*页|首屏|首页)(?:列表|清单|明细)?"
)
_OA_HANDLING_CLASS = r"待?(?:审批|办理)(?:类|流程)?"
_OA_HANDLING_CLASSES = re.compile(
    rf"{_OA_HANDLING_CLASS}(?:[，、,/\s]+{_OA_HANDLING_CLASS})?(?:分类|分组)?"
)
_OA_HANDLING_SPLIT = re.compile(
    r"(?:按|区分|分别列出?)[，、,\s]*(?:待)?(?:审批|办理)[^。；;]{0,12}(?:审批|办理)"
)
_VIEW_INSTRUCTION = re.compile(
    r"^(?:(?:并|也|再|请)\s*)?"
    r"(?:(?:列出|列明|返回|给出|给|显示|展示|说明|标出|标注|标明|注明|按|用|区分|分别列出?)\s*)?"
)
_SNAPSHOT_SOURCE_TIME = re.compile(
    r"(?:同步|采集)(?:时间|时点|钟点)"
)
_SNAPSHOT_MISSING_VALUE = re.compile(
    r"(?:把|将)?(?:空[缺格值]|缺值)(?:保[持留]|注明为|标明为)未知"
)


def _digest(value: Any) -> str:
    return sha256(canonical_json(value).encode()).hexdigest()


def _normalized(text: str) -> str:
    return "".join(text.casefold().split())


def _catalog_label(tool: CatalogTool) -> str:
    return _normalized(tool.description.partition("：")[0].partition(":")[0])


def _zhyw_summary_metrics(phrase: str, *, named_overview: bool = False) -> tuple[str, ...]:
    if _ZHYW_PERSON_LIST.search(phrase):
        return ()
    if named_overview and not _budget_context(phrase) and (
        scope := _ZHYW_SNAPSHOT_SCOPE.match(_VIEW_INSTRUCTION.sub("", phrase))
    ):
        views = [
            _VIEW_INSTRUCTION.sub("", fragment.strip()).strip()
            for fragment in re.split(r"[，,；;]+", scope.string[scope.end():]) if fragment.strip()
        ]
        if all(_zhyw_projection(view) for view in views):
            labels = _ZHYW_METRIC.findall(phrase)
            if not labels or any(
                _ZHYW_ALL_FIELDS.fullmatch(view) or _ZHYW_COVERAGE.fullmatch(view) for view in views
            ):
                return tuple(ZHYW_METRIC_LABELS)
            return tuple(dict.fromkeys(_ZHYW_LABEL_TO_KEY[label] for label in labels))
    overview = _ZHYW_OVERVIEW.search(phrase) or (
        named_overview and _ZHYW_NAMED_OVERVIEW.search(phrase)
    )
    if not overview and not _ZHYW_AGGREGATE.search(phrase):
        return ()
    labels = _ZHYW_METRIC.findall(phrase)
    if overview and (not labels or re.search(_ZHYW_ALL_METRICS, phrase)):
        return tuple(ZHYW_METRIC_LABELS)
    return tuple(dict.fromkeys(_ZHYW_LABEL_TO_KEY[label] for label in labels))


def _continues_read_view(current: str, fragment: str) -> bool:
    # These fragments qualify the current result rather than naming another Reader.
    value = _VIEW_INSTRUCTION.sub("", fragment).strip()
    if _OWN_OA_INBOX.search(_normalized(current)):
        return bool(
            _OA_PAGE_VIEW.fullmatch(value)
            or _OA_HANDLING_CLASSES.fullmatch(value)
            or _OA_PENDING_COUNT.fullmatch(value)
        )
    if _zhyw_summary_metrics(current):
        metric = value.removesuffix("人数")
        return bool(
            _ZHYW_METRIC.fullmatch(metric) or metric in _ZHYW_SUMMARY_FACETS
            or _ZHYW_ALL_FIELDS.fullmatch(value)
            or _ZHYW_DRILLDOWN_FIELD.fullmatch(value)
        )
    return False


def _has_read_reference(fragment: str, read_labels: tuple[str, ...]) -> bool:
    return _budget_context(fragment) or requests_fixed_material(fragment) or any(
        label in _normalized(fragment) for label in read_labels
    )


def _zhyw_projection(value: str) -> bool:
    value = value.removesuffix("分组")
    return bool(
        value.removesuffix("人数") in _ZHYW_SUMMARY_FACETS
        or any(
            _stated_projection(value, _ZHYW_SUMMARY, kind) is not None
            for kind in ("metrics", "unknown_values", "sync_time", "read_time", "source_status",
                         "drilldown")
        )
    )


def _asks_source_time(phrase: str) -> bool:
    return any(
        _SNAPSHOT_SOURCE_TIME.fullmatch(_VIEW_INSTRUCTION.sub("", fragment.strip()).strip())
        for fragment in re.split(r"[，,]+", phrase)
    )


def _continues_aggregate_view(
    current: str, fragment: str, separator: str,
    reads: frozenset[str], read_labels: tuple[str, ...],
) -> bool:
    value = _VIEW_INSTRUCTION.sub("", fragment).strip()
    zhyw = _ZHYW_SUMMARY in reads and bool(_zhyw_summary_metrics(current, named_overview=True))
    if zhyw and (separator in _VIEW_CONTINUATIONS or separator in {"；", ";"}) and (
        _zhyw_projection(value)
    ):
        return True
    if separator not in _VIEW_CONTINUATIONS:
        return False
    gate = original_gate_read(current)
    if gate in (GATE_STATS, GATE_CURRENT) and gate in reads and any(
        _stated_projection(value, gate, kind) is not None
        for kind in ("sync_time", "read_time", "source_status", "totals")
    ):
        return True
    return not _has_read_reference(fragment, read_labels) and continues_gate_aggregate(
        current, fragment, reads,
    )


def _budget_context(phrase: str) -> bool:
    return "预算" in phrase or "账套" in phrase or "u8" in phrase.casefold()


def _overrun_detail(phrase: str) -> bool:
    return "超支" in phrase and (
        "哪些" in phrase or any(referent in phrase for referent in _BUDGET_ROW_REFERENTS)
    )


def _budget_mentions(phrase: str, *, in_budget: bool) -> dict[str, int]:
    if not in_budget:
        return {}
    mentions: dict[str, int] = {}
    for view, names in _BUDGET_VIEWS.items():
        positions = [phrase.index(name) for name in names if name in phrase]
        if positions:
            mentions[view] = min(positions)
    if _overrun_detail(phrase):
        # The aggregate does not contain budget indicators or their balances.
        mentions.setdefault("rows", phrase.index("超支"))
    if not mentions and (rate := phrase.find("执行率")) >= 0:
        mentions["summary"] = rate
    return mentions


def requests_fixed_material(phrase: str) -> bool:
    """Recognize a document answer request from the user's own question."""
    question = _DOCUMENT_POLITENESS.sub("", phrase.strip()).rstrip("。！？?! ")
    return any(pattern.match(question) for pattern in (
        _DOCUMENT_LOOKUP, _DOCUMENT_CONTENT, _DOCUMENT_INTERPRETATION,
    ))


def _split_document_followup(pieces: list[str]) -> list[str]:
    """Split an additional goal only after a positive document request."""
    result: list[str] = []
    for index, piece in enumerate(pieces):
        if index % 2:
            result.append(piece)
            continue
        for hit in _DOCUMENT_FOLLOWUP.finditer(piece):
            first, following = piece[:hit.start()].strip(), piece[hit.end():].strip()
            link = hit["link"]
            if (
                link and following and requests_fixed_material(first)
                and (link != "再" or _DOCUMENT_POLITENESS.sub("", first).startswith("先"))
            ):
                result.extend((first, link, following))
                break
        else:
            result.append(piece)
    return result


def _bind_gate_context(
    pieces: list[str], reads: frozenset[str], labels: tuple[str, ...],
) -> list[str]:
    """Bind the scope and predicate together before emitting separately executable targets."""
    aggregates = reads.intersection((GATE_STATS, GATE_CURRENT))
    gate_labels = {_normalized(LOCAL_READS[read].spec.name) for read in aggregates}
    other_labels = tuple(label for label in labels if label not in gate_labels)
    bound: list[str] = []
    index = 0
    while index < len(pieces):
        start = pieces[index]
        read = original_gate_read(start)
        ready = read is not None and read in aggregates and any(
            goal.arguments is not None for goal in gate_goals(read, start, None)
        )
        if not ready and read != GATE_ACCESS and has_gate_scope(start) and not _has_read_reference(
            start, other_labels,
        ):
            for end in range(index + 2, len(pieces), 2):
                clause = pieces[end]
                if (
                    pieces[end - 1].strip() not in _VIEW_CONTINUATIONS
                    or _has_read_reference(clause, other_labels)
                    or _OWN_OA_INBOX.search(_normalized(clause))
                    or _zhyw_summary_metrics(clause, named_overview=True)
                    or original_gate_read(clause) == GATE_ACCESS
                ):
                    break
                following = pieces[end + 1].strip() if end + 1 < len(pieces) else ""
                modifier = gate_scope_continuation(clause, following)
                if has_gate_scope(clause) and not modifier:
                    break
                span = "".join(pieces[index:end + 1])
                fact = original_gate_read(span)
                if fact is not None and fact in aggregates and any(
                    goal.arguments is not None or goal.unsupported
                    for goal in gate_goals(fact, span, None)
                ):
                    start, index = span, end
                    break
                if not modifier:
                    break
        bound.append(start)
        if index + 1 < len(pieces):
            bound.append(pieces[index + 1])
        index += 2
    return bound


def original_read_parts(
    message: str,
    read_labels: tuple[str, ...] = (),
    *,
    read_capabilities: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    parts: list[str] = []
    qualifiers: list[str] = []
    original = message.strip()
    scope_separators = zulip_history_scope_separators(original)
    if GATE_STATS in read_capabilities:
        scope_separators |= gate_flow_separators(original)
    pieces: list[str] = []
    start = 0
    for split in _BOUNDARY.finditer(original):
        separator = split[0]
        if split.end() - len(separator.lstrip()) in scope_separators:
            continue
        pieces.extend((original[start:split.start()], separator))
        start = split.end()
    pieces.append(original[start:])
    pieces = _split_document_followup(pieces)
    if GATE_STATS in read_capabilities or GATE_CURRENT in read_capabilities:
        pieces = _bind_gate_context(pieces, read_capabilities, read_labels)
    for index in range(0, len(pieces), 2):
        piece = pieces[index]
        if not piece or _FILLER.fullmatch(piece):
            continue
        if _MATERIAL_SCOPE.fullmatch(piece):
            qualifiers.append(piece)
            continue
        if qualifiers:
            piece = "，".join((*qualifiers, piece))
            qualifiers.clear()
        left = parts[-1] if parts else ""
        normalized = "".join(left.casefold().split())
        separator = pieces[index - 1].strip() if index else ""
        if parts and read_capabilities and (
            _continues_aggregate_view(left, piece, separator, read_capabilities, read_labels)
        ):
            parts[-1] = f"{left}，{piece}"
        elif parts and _has_read_reference(piece, read_labels) and _zhyw_summary_metrics(
            left, named_overview=_ZHYW_SUMMARY in read_capabilities,
        ):
            # A named read takes precedence over the preceding view's loose continuations.
            parts.append(piece)
        elif (
            parts and separator == "还有"
            and pieces[index - 2] and _MORE_PREDICATE.search(piece)
            and (
                _INHERITED_COUNT.fullmatch(piece)
                or not (
                    _INDEPENDENT_QUESTION.search(left)
                    or any(label in normalized for label in read_labels)
                    or _budget_mentions(left, in_budget=_budget_context(f"{left} {piece}"))
                    or _OWN_OA_INBOX.search(normalized)
                )
            )
        ):
            # E.g. a location followed by its own quantity/state predicate.
            parts[-1] += pieces[index - 1] + piece
        elif parts and (
            _continues_read_view(left, piece) or _SUFFIX.match(piece) and not (
                requests_fixed_material(left) and re.match(_MATERIAL_REFERENCE, piece)
            )
        ):
            parts[-1] = f"{parts[-1]}，{piece}"
        else:
            parts.append(piece)
    return tuple(parts or [message.strip()])


@dataclass(frozen=True, slots=True)
class ReadTarget:
    part: int
    position: int = 0
    capability_id: str | None = None
    filters: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    budget_overrun: BudgetOverrunScope | None = None
    ambiguous_scope: bool = False
    oa_pending_fact: Literal["items", "count"] | None = None
    oa_pending_pages: tuple[str, ...] = ()
    oa_handling_classes: bool = False
    zhyw_metrics: tuple[str, ...] = ()
    zhyw_drilldown_info: bool = False
    menjin: MenjinGoal | None = None
    observed_at_required: bool = False

    def matches(self, capability_id: str, digests: Mapping[str, str]) -> bool:
        return not self.ambiguous_scope and self.capability_id == capability_id and all(
            digests.get(name) == digest for name, digest in self.filters
        )


READ_PROJECTIONS = (
    "metrics", "unknown_values", "sync_time", "business_time", "read_time", "source_status",
    "drilldown", "totals",
)
_SNAPSHOT_READS = frozenset({_ZHYW_SUMMARY, GATE_STATS, GATE_CURRENT})


@dataclass(frozen=True, slots=True)
class ReadProjection:
    anchor_part: int
    tool: CatalogTool
    kind: str
    metrics: tuple[str, ...] = ()


def _stated_projection(phrase: str, capability_id: str, kind: str) -> tuple[str, ...] | None:
    """Verify the whole fragment against an existing source field or presentation rule."""
    value = _VIEW_INSTRUCTION.sub("", phrase.strip()).strip()
    if capability_id not in _SNAPSHOT_READS:
        return None
    if kind == "sync_time" and _SNAPSHOT_SOURCE_TIME.fullmatch(value):
        return ()
    if kind == "business_time" and value in {SOURCE_OBSERVED_TIME_LABEL, "业务生效时间"}:
        return ()
    if kind == "read_time" and value.removesuffix("展示") == SOURCE_READ_TIME_LABEL:
        return ()
    if kind == "source_status" and value.removesuffix("展示") == "来源状态":
        return ()
    if kind == "totals" and capability_id == GATE_STATS and gate_totals_view(value):
        return ()
    if capability_id == _ZHYW_SUMMARY:
        if kind == "unknown_values" and _SNAPSHOT_MISSING_VALUE.fullmatch(value):
            return ()
        if kind == "drilldown" and (
            _ZHYW_DRILLDOWN_FIELD.fullmatch(value) or _ZHYW_DRILLDOWN_INFO.fullmatch(value)
        ):
            return ()
        if kind == "metrics":
            if _ZHYW_ALL_FIELDS.fullmatch(value) or _ZHYW_COVERAGE.fullmatch(value):
                return tuple(ZHYW_METRIC_LABELS)
            if key := _ZHYW_LABEL_TO_KEY.get(value.removesuffix("人数")):
                return (key,)
    return None


def _budget_targets(parts: tuple[str, ...]) -> dict[int, tuple[ReadTarget, ...]]:
    targets: dict[int, tuple[ReadTarget, ...]] = {}
    inherited_years: set[str] = set()
    for part, phrase in enumerate(parts, 1):
        in_budget = _budget_context(phrase) or part - 1 in targets
        mentions = _budget_mentions(phrase, in_budget=in_budget)
        if not mentions:
            inherited_years.clear()
            continue
        years = set(_FISCAL_YEAR.findall(phrase)) or inherited_years
        year = next(iter(years)) if len(years) == 1 else None
        page = _BUDGET_PAGE.search(phrase)
        overrun = _overrun_detail(phrase)
        goals = []
        for view, position in sorted(mentions.items(), key=lambda item: item[1]):
            arguments: dict[str, str | int] = {"view": view}
            if year is not None:
                arguments["fiscal_year"] = year
            if view == "rows" and page is not None:
                arguments["page"] = int(page[1])
            goals.append(ReadTarget(
                part, position, _U8_BUDGET, tuple(sorted(read_argument_digests(arguments).items())),
                budget_overrun=("visible_account_set" if page is None else "page")
                if view == "rows" and overrun else None,
                ambiguous_scope=len(years) > 1,
            ))
        targets[part] = tuple(goals)
        inherited_years = years
    return targets


def _pending_targets(parts: tuple[str, ...]) -> dict[int, tuple[ReadTarget, ...]]:
    targets: dict[int, tuple[ReadTarget, ...]] = {}
    for part, phrase in enumerate(parts, 1):
        text = "".join(phrase.casefold().split())
        owns_inbox = _OWN_OA_INBOX.search(text) and not _OA_SCOPED.search(text)
        if not owns_inbox and not (part - 1 in targets and _SAME_INBOX_COUNT.fullmatch(text)):
            continue
        count = _OA_PENDING_COUNT.search(text)
        pages = tuple(dict.fromkeys(match["page"] for match in _OA_PAGE_VIEW.finditer(text)))
        handling_classes = _OA_HANDLING_SPLIT.search(text) is not None
        goals = []
        if not count or handling_classes or pages or any(
            label in text for label in ("列表", "清单", "明细")
        ):
            goals.append(ReadTarget(
                part, capability_id=_OA_PENDING, oa_pending_fact="items",
                oa_pending_pages=pages, oa_handling_classes=handling_classes,
            ))
        if count:
            goals.append(ReadTarget(part, capability_id=_OA_PENDING, oa_pending_fact="count"))
        targets[part] = tuple(goals)
    return targets


@dataclass(slots=True)
class ReadTargetPlan:
    parts: tuple[str, ...] = field(repr=False)
    tools: dict[str, CatalogTool] = field(repr=False)
    budget_targets: dict[int, tuple[ReadTarget, ...]] = field(default_factory=dict, repr=False)
    document_parts: frozenset[int] = field(default_factory=frozenset)
    pending_targets: dict[int, tuple[ReadTarget, ...]] = field(default_factory=dict, repr=False)
    zhyw_targets: dict[int, tuple[str, ...]] = field(default_factory=dict, repr=False)
    gate_targets: dict[int, tuple[MenjinGoal, ...]] = field(default_factory=dict, repr=False)
    bindings: dict[int, tuple[ReadTarget, ...]] = field(default_factory=dict)
    overflow: bool = False
    projections: dict[int, ReadProjection] = field(default_factory=dict, repr=False)

    @classmethod
    def from_message(
        cls, message: str, tools: tuple[CatalogTool, ...], read_sources: Mapping[str, str],
        *, card: DeskChatContext | None = None,
    ) -> ReadTargetPlan:
        admitted = {
            tool.name: tool for tool in tools if tool.name in read_sources or tool.kind == "write"
        }
        reads = [tool for tool in admitted.values() if tool.name in read_sources]
        capabilities = frozenset(tool.capability_id for tool in reads)
        labels = tuple(
            label for tool in admitted.values() if len(label := _catalog_label(tool)) >= 4
        )
        parts = original_read_parts(
            message, (*labels, *_CUSTODY_COUNT_NAMES), read_capabilities=capabilities,
        )
        budget_discovered = _U8_BUDGET in capabilities
        pending_discovered = _OA_PENDING in capabilities
        zhyw_discovered = _ZHYW_SUMMARY in capabilities
        return cls(
            parts[:MAX_READ_TARGETS], admitted,
            budget_targets=_budget_targets(parts[:MAX_READ_TARGETS]) if budget_discovered else {},
            document_parts=frozenset(
                part for part, phrase in enumerate(parts[:MAX_READ_TARGETS], 1)
                if requests_fixed_material(phrase)
            ),
            pending_targets=(
                _pending_targets(parts[:MAX_READ_TARGETS]) if pending_discovered else {}
            ),
            zhyw_targets={
                part: metrics for part, phrase in enumerate(parts[:MAX_READ_TARGETS], 1)
                if (metrics := _zhyw_summary_metrics(phrase, named_overview=True))
            } if zhyw_discovered else {},
            gate_targets=original_gate_goals(parts[:MAX_READ_TARGETS], card),
            overflow=len(parts) > MAX_READ_TARGETS,
        )

    def prepare(self, items: list[dict[str, Any]]) -> tuple[
        dict[int, tuple[ReadTarget, ...]], dict[int, ReadProjection], dict[int, str],
    ]:
        """Check each schema-valid declaration without changing the current bindings."""
        bindings: dict[int, list[ReadTarget]] = {}
        projections: dict[int, ReadProjection] = {}
        rejected: dict[int, str] = {}
        for index, item in enumerate(items, 1):
            part = int(item["part"])
            if not 1 <= part <= len(self.parts):
                rejected[index] = "原问编号不存在"
                continue
            name = item["tool"].replace(".", "__")
            tool = self.tools.get(name)
            if tool is None:
                # First-layer group descriptions show registry display names, before leaf IDs.
                shown = _normalized(item["tool"])
                matches = [
                    candidate for candidate in self.tools.values()
                    if shown and _catalog_label(candidate) == shown
                ]
                if len(matches) == 1:
                    tool = matches[0]
            if tool is None:
                rejected[index] = "未匹配当前目录中的唯一具体工具"
                continue
            if "projection" in item or "anchor_part" in item:
                anchor = item.get("anchor_part")
                kind = item.get("projection")
                if (
                    tool.kind == "read"
                    and type(anchor) is int and 1 <= anchor <= len(self.parts) and anchor != part
                    and isinstance(kind, str) and kind in READ_PROJECTIONS
                    and not item.get("filters")
                    and (metrics := _stated_projection(
                        self.parts[part - 1], tool.capability_id, kind,
                    )) is not None
                ):
                    projections[part] = ReadProjection(anchor, tool, kind, metrics)
                else:
                    rejected[index] = "展示要求无法按原问核对"
                continue
            phrase = item.get("phrase", "")
            position = self.parts[part - 1].find(phrase)
            filters = item.get("filters", {})
            properties = tool.input_schema.get("properties", {})
            if position < 0 or any(key not in properties for key in filters):
                rejected[index] = "原文片段或筛选项不匹配"
                continue
            target = ReadTarget(
                part, position, tool.capability_id,
                tuple(sorted((key, _digest(value)) for key, value in filters.items())),
                menjin=(
                    gate_goals(tool.capability_id, self.parts[part - 1], None)[0]
                    if tool.capability_id in SCOPED_GATE_READS else None
                ),
            )
            targets = bindings.setdefault(part, [])
            if target not in targets:
                targets.append(target)
        return {
            part: tuple(sorted(targets, key=lambda item: item.position))
            for part, targets in bindings.items()
        }, projections, rejected

    def ready_reads(self) -> tuple[tuple[ReadTarget, CatalogTool], ...]:
        """Only original, scoped facts can require exposing an omitted group."""
        tools = {tool.capability_id: tool for tool in self.tools.values() if tool.kind == "read"}
        return tuple(
            (goal, tool) for goal in self.ordered()
            if (tool := tools.get(goal.capability_id or "")) is not None and (
                goal.oa_pending_fact is not None or bool(goal.zhyw_metrics)
                or goal.capability_id == _U8_BUDGET and goal.part in self.budget_targets
                and not goal.ambiguous_scope
                or goal.menjin is not None and goal.part in self.gate_targets
                and goal.capability_id in (GATE_STATS, GATE_CURRENT)
                and goal.menjin.arguments is not None
            )
        )

    def ordered(self) -> tuple[ReadTarget, ...]:
        return tuple(
            target
            for part, phrase in enumerate(self.parts, 1)
            for target in self._targets_for_part(part, phrase)
        )

    def model_parts(self) -> list[dict[str, Any]]:
        available = {
            tool.capability_id: tool for tool in self.tools.values() if tool.kind == "read"
        }
        hints: dict[int, dict[str, str]] = {}
        for target in self.ordered():
            if tool := available.get(target.capability_id or ""):
                hints.setdefault(target.part, {})[tool.capability_id] = tool.group
        if len(self.parts) == 1 and not hints:
            return []
        return [
            {
                "part": number, "text": phrase[:200],
                **({"known_tools": [
                    {"tool": name, "group": group} for name, group in hints[number].items()
                ]} if number in hints else {}),
            }
            for number, phrase in enumerate(self.parts, 1)
        ]

    def is_material_read(self, read_capabilities: set[str]) -> bool:
        """Restrict actions only when every original goal is a document or known read."""
        return bool(self.document_parts) and not self.overflow and all(
            target.part in self.document_parts or target.capability_id in read_capabilities
            for target in self.ordered()
        )

    def gate_arguments(
        self, capability_id: str, supplied: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        candidates = {
            canonical_json(arguments): arguments for target in self.ordered()
            if target.capability_id == capability_id and target.menjin is not None
            if (arguments := target.menjin.arguments) is not None
        }
        unique = list(candidates.values())
        if len(unique) > 1:
            # Hints select between independently requested scopes; they never add a scope.
            unique = [
                item for item in unique
                if all(item.get(key) == value for key, value in supplied.items() if key in item)
            ]
        if len(unique) != 1:
            return None
        page = {key: supplied[key] for key in ("page", "page_size") if key in supplied}
        return {**page, **unique[0]}

    def budget_overrun_for(self, arguments: Mapping[str, Any]) -> BudgetOverrunScope | None:
        digests = read_argument_digests({**arguments, "view": "rows"})
        return next((
            target.budget_overrun for target in self.ordered()
            if target.budget_overrun and target.matches(_U8_BUDGET, digests)
        ), None)

    def _targets_for_part(self, part: int, phrase: str) -> tuple[ReadTarget, ...]:
        declared = self.bindings.get(part, ())
        if gates := self.gate_targets.get(part):
            return tuple(
                ReadTarget(
                    part, capability_id=gate.capability_id, menjin=gate,
                    observed_at_required=(
                        gate.capability_id in (GATE_STATS, GATE_CURRENT)
                        and _asks_source_time(phrase)
                    ),
                )
                for gate in gates
            )
        if _ASSISTANT_MATERIAL_REQUEST.search(phrase):
            return (ReadTarget(part, capability_id=_ASSISTANT_MATERIAL),)
        if pending := self.pending_targets.get(part):
            matching = [target for target in declared if target.capability_id == _OA_PENDING]
            return tuple(replace(target, filters=matching[0].filters) for target in pending) if (
                len(matching) == 1
            ) else pending
        if part in self.document_parts:
            tool = next((tool for tool in self.tools.values()
                         if tool.capability_id == "knowledge.fixed_documents"), None)
            if tool is None:
                return (ReadTarget(part),)
            materials = tuple(
                target for target in declared if target.capability_id == tool.capability_id
            )
            return materials or (ReadTarget(part, capability_id=tool.capability_id),)
        if metrics := self.zhyw_targets.get(part):
            return (ReadTarget(
                part, capability_id=_ZHYW_SUMMARY, zhyw_metrics=metrics,
                zhyw_drilldown_info=any(
                    pattern.search(phrase) for pattern in (
                        _ZHYW_DRILLDOWN_AVAILABILITY, _ZHYW_DRILLDOWN_INFO,
                    )
                ),
                observed_at_required=_asks_source_time(phrase),
            ),)
        known = self.budget_targets.get(part)
        if known is None:
            return declared or (self._literal_target(part, phrase),)
        budget_declarations = [target for target in declared if target.capability_id == _U8_BUDGET]
        targets = [target for target in declared if target.capability_id != _U8_BUDGET]
        for required in known:
            filters = dict(required.filters)
            candidates = [
                target for target in budget_declarations
                if dict(target.filters).get("view") in {None, filters["view"], _digest("all")}
            ]
            if not candidates and len(known) == 1:
                candidates = budget_declarations
            for candidate in candidates or [required]:
                # The original view and explicit scope survive a model omission or mislabel.
                checked = replace(required, filters=tuple(sorted({
                    **dict(candidate.filters), **filters,
                }.items())))
                if checked not in targets:
                    targets.append(checked)
        return tuple(sorted(targets, key=lambda target: target.position))

    def _literal_target(self, part: int, phrase: str) -> ReadTarget:
        # Only a unique literal registry name or ID is inferred without a semantic declaration.
        text = "".join(phrase.casefold().split())
        matches: set[str] = set()
        for tool in self.tools.values():
            name = _catalog_label(tool)
            if tool.capability_id in text or (len(name) >= 4 and name in text):
                matches.add(tool.capability_id)
        return ReadTarget(part, capability_id=next(iter(matches)) if len(matches) == 1 else None)


def read_argument_digests(arguments: Mapping[str, Any]) -> dict[str, str]:
    return {key: _digest(value) for key, value in arguments.items()}


def is_restricted_original(message: str) -> bool:
    """Only explicit original sources can protect a turn before native discovery."""
    text = "".join(message.casefold().split())
    return (
        original_gate_read(message) == GATE_ACCESS
        or asks_private_messages(message)
        or _ASSISTANT_MATERIAL_REQUEST.search(message) is not None
        or any(
            capability in text or "".join(read.spec.name.casefold().split()) in text
            for capability, read in LOCAL_READS.items() if read.retention == "temporary"
        )
    )
