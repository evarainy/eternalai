"""Turn-local, evidence-bound answers. Only settled, declared measures may be cited."""

import re
from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from decimal import Decimal

from app.semantics.kernel import AtomicFact, DerivedFact, SemanticFacts
from app.semantics.planner import QuestionNode, QuestionPlan
from app.semantics.registry import DEFAULT_REGISTRY, is_capability_semantic_eligible

_LABELS = {
    "registered_total": "在册", "in_custody_total": "实际在押",
    "prev_registered_total": "前日在册", "prev_in_custody_total": "前日实际在押",
    "registered": "在册", "in_custody": "实际在押", "registrations": "体检报名",
    "registration_count": "报名人数", "quota": "名额", "quota_total": "总名额",
    "remaining": "剩余名额", "remaining_total": "剩余名额", "today": "今日报名",
    "rate_pct": "报名率", "male": "男性报名", "female": "女性报名",
    "count": "报名人数", "handling[].count": "待办", "week[].count": "到期待办",
    "without_due": "无期限待办", "oa_total": "同步的OA待办", "active": "办理中",
    "due_today": "今日到期", "overdue": "已逾期", "completed": "已办结",
    "with_due": "有期限事项", "on_time": "按时办结", "person_in_total": "进入",
    "person_out_total": "离开", "person_total": "在内人员", "vehicle_total": "在内车辆",
    "month_planned_workdays": "计划工作日", "month_worked_days": "已工作天数",
    "realtime_month_output": "本月实时产值", "weekly_actual": "本周产值",
    "month_progress_rate": "月任务进度", "weekly_progress_rate": "周任务进度",
    "output_amount": "产值", "compare.output_amount": "对照期产值", "diff_amount": "产值差额",
    "change_rate": "变化率", "actual_output": "实际产值", "strive_rate": "奋斗目标完成率",
    "status": "达标天数", "undetermined_days": "待定天数", "mtd_output": "月累计产值",
    "avg_headcount": "平均人数", "est_month_per_capita": "预估月人均产值",
    "line_total_amount": "产线总额", "share_ratio": "产值占比", "working": "开工",
    "hospitalized": "住院", "outside": "外出", "on_duty": "在岗", "auxiliary": "辅助",
    "new_staff": "新增员工",
}
_DUTY = re.compile("指挥长|值班|主班|备勤|警力|民警")
_LIST_FIELDS = {
    "oa.list_pending_documents": ("title", "drafter"),
    "zhyw.list_todos": ("proc_inst_name",),
    "zhzx.list_supervision": ("unit", "problem"),
    "zhzx.list_hazards": ("responsible_unit", "problem", "deadline"),
    "zhzx.list_reports": ("report_type", "status"),
    "work.list_sent": ("title", "due_at"),
    "erp.list_line_products": ("line_name", "product_short", "customer_short"),
}
_OPS = {"distribution": "", "count": "合计", "sum": "合计", "unique_parent_sum": "合计",
        "share": "占比", "peak": "峰值", "trough": "最低值", "change": "净变化",
        "change_rate": "变化率", "difference": "差额"}
_GAPS = {"partial_paginated": "仅取得部分页面，不能据此判断全量排名或合计",
         "missing_entity": "未找到指定对象，不能用其他对象代替",
         "ambiguous_entity": "匹配到多个对象，请明确名称", "missing_dates": "所问时段数据不全",
         "partial_scope": "仅核实部分范围", "stale": "仅有历史缓存，当前数据未核实",
         "unknown_value": "该指标未报", "unsupported_window": "该来源不支持所问时段"}
_META = re.compile(
    r"[a-z][a-z0-9]*_[a-z0-9_]+|(?:zhzx|zhyw|menjin|tijian|erp|work|oa|u8)\."
    r"|(?:capability|task|branch|trace|session)Id|argsDigest|questionRef|metricKey"
    r"|\bQ\d+\b|身份证|联系方式|(?:罪犯|犯人)(?:编号|姓名)", re.I,
)
_REF = re.compile(r"\{([FD][1-9]\d*)\}")
_CAUSE = re.compile(
    r"因为|主要因|由于|源于|所致|导致|造成|归因|受.{1,12}影响|原因(?:是|为|在于)|"
    r"得益于|因此|缘于|引起|使得|反映出"
)
_CHANGE = re.compile(r"增长|下降|上升|减少|增加|降幅|增幅|变化|环比|同比|涨|下滑")
_COMPARE = re.compile(r"排名|第[一二三四五六七八九十\d]+名|最[多高低少大小]|领先|落后|并列|"
                      r"高于|低于|超过|相差|差额|比.+[多少高低]|峰值|占比|持平|翻倍")
_NUM = re.compile(r"([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*"
                  r"(亿元|万元|元/人|人次|名额|人|元|辆|天|项|条|个|份|%|％|名)?")
_CHINESE_NUM = re.compile(
    r"[零〇一二三四五六七八九十百千万两]+[余多]?(?:人|名|辆|次|元|项|条|份|%|成)|百分之"
)
_CAUSE_NOTE = "当前系统数据仅包含统计数值，未记录具体变动原因。"


def _period(dates: tuple[str, ...], axis: str) -> str:
    if not dates:
        return axis
    start, end = dates[0][:10], dates[-1][:10]
    return start if start == end else f"{start}至{end}"


def _number(value: Decimal) -> str:
    return format(value.normalize(), "f") if value else "0"


@dataclass(frozen=True, slots=True)
class _Claim:
    question: str
    branch: str
    measure: str
    period: str
    subject: str
    label: str
    amount: str
    operation: str = ""
    rank: int | None = None

    @property
    def phrase(self) -> str:
        return f"{self.period}，{self.subject}{self.label}{self.amount}"


def _atomic(a: AtomicFact, labels: Mapping[str, str]) -> _Claim:
    spec = DEFAULT_REGISTRY.capabilities[a.capability_id]
    field = a.measure.rsplit(".", 1)[-1]
    label = labels.get(field) if a.measure.startswith("counts.") else None
    label = label or _LABELS.get(a.measure) or _LABELS.get(field) or (
        a.unit if a.text else spec.terms[0].term
    )
    period = _period(a.time_scope.observed, a.time_axis)
    if a.time_axis == "今日或本月":
        actual = next(iter(a.time_scope.observed), "")
        period = {"today": "今日", "month": "本月"}.get(actual) or (
            a.time_scope.requested or _period(a.time_scope.compiled, "查询时段")
        )
    if a.time_axis == "当前待办":
        period = a.time_axis
    if a.time_axis == "活动累计":
        period = "活动累计" + (f"（{period}）" if a.time_scope.observed else "")
    domain = a.capability_id.partition(".")[0]
    subject = "·".join(a.dimensions) or a.entity or (
        "全监" if a.capability_id in {"zhzx.get_situation", "zhzx.list_daily_reports"}
        else DEFAULT_REGISTRY.domain_names.get(domain, domain)
    )
    if label.startswith(subject) and label != subject:
        label = label[len(subject):]
    amount = a.text or (_number(a.value) + a.unit if a.value is not None else "未报")
    if a.state:
        amount = {"in_progress": "尚未结算", "rest_day": "休息日",
                  "undetermined": "待定"}.get(a.state, "达标" if a.value else "未达标")
        label = "生产状态"
    return _Claim(a.question_id, a.branch_id, a.measure, period, subject, label, amount)


def _derived(d: DerivedFact, sources: list[_Claim]) -> _Claim:
    first = sources[0]
    label = first.label
    subject = "、".join(d.entities)
    if not subject:
        subject = first.subject if all(s.subject == first.subject for s in sources) else {
            "handling[].count": "工作台", "departments[].count": "各科室",
            "items[].id": "门禁" if label == "门岗" else "各项",
        }.get(first.measure, "各项")
    if d.measure == "items[].status":
        label = "达标天数"
    period = _period(d.dates, first.period)
    if d.operation in {"peak", "trough"}:
        period = "、".join(d.dates)
    if not d.dates and first.period != sources[-1].period:
        period = _period((first.period, sources[-1].period), first.period)
    value = d.value
    if d.rank:
        low = d.operation == "rank_bottom_k"
        if d.rank == 1:
            label += "最低" if low else "最高"
        else:
            label += f"{'倒数' if low else ''}第{d.rank}名"
        label += "（并列），各" if d.tied else "，为"
        if d.omitted_unknown_entities:
            subject = "已报单位中，" + subject
    elif d.operation == "difference":
        subject = f"{d.entities[0]}比{d.entities[1]}"
        label += "多" if value > 0 else "少" if value < 0 else "相差"
        value = abs(value)
    else:
        label += _OPS[d.operation]
    unit = "个百分点" if d.unit == "%" and d.operation in {"change", "difference"} else d.unit
    amount = _number(round(value, 2) if d.unit == "%" else value) + unit
    return _Claim(d.question_id, first.branch, d.measure, period, subject, label,
                  amount, d.operation, d.rank)


def needs_source_summary(node: QuestionNode, capability: str) -> bool:
    """A measure cannot stand in for a requested name, title or description."""
    spec = DEFAULT_REGISTRY.get(capability)
    if not spec or not spec.measures or not is_capability_semantic_eligible(
        capability, has_chat_read_request=True,
    ):
        return True
    text = node.intent
    if capability == "zhzx.get_situation":
        return bool(_DUTY.search(text)) and (
            "指挥长" in text or not node.target_entities and not re.search("各单位|各监区", text)
        )
    if capability not in _LIST_FIELDS:
        return False
    if re.search("标题|拟稿|详情|描述|内容|具体|名称|简称|哪些|列出|清单|谁|客户|构成"
                 "|流程名|事项名|产品名|截止|整改措施", text):
        return True
    return not re.search("多少|几[份条项个件]|数量|总数|统计|合计|产值|金额|占比", text)


def descriptive_rows(capability: str, data: Mapping[str, object]) -> list[str]:
    fields = _LIST_FIELDS.get(capability)
    items = data.get("items")
    if not fields or not isinstance(items, list):
        return []
    return [" · ".join(str(row[k]) for k in fields if row.get(k))
            for row in items if isinstance(row, dict)]


def _focus(n: QuestionNode, a: AtomicFact) -> int:
    """Prefer the requested dimension over unrelated columns from the same read."""
    m, text = a.measure, n.intent
    if a.capability_id == "zhzx.get_situation" and _DUTY.search(text):
        if m.startswith("units[].") and (n.target_entities or re.search("各单位|各监区", text)):
            if m.endswith("duty_leader"):
                return 3 if re.search("领导|班长|主班", text) else 0
            if m.endswith("duty_police"):
                return 3 if re.search("值班警力|值班民警", text) else 0
            if m.endswith("reserve_police"):
                return 3 if "备勤" in text else 0
        if not re.search("在押|在册", text) or a.text:
            return 0
    elif needs_source_summary(n, a.capability_id):
        return 0
    if a.capability_id == "erp.get_task_progress" and "周" in text:
        if m == "data.weekly_actual":
            return 3 if re.search("产值|产量|实际", text) else 0
        if m == "data.weekly_progress_rate":
            return 3 if re.search("进度|完成率", text) else 0
        if "月" not in text:
            return 0
    if m.endswith("diff_amount") and "差额" in text:
        return 3
    if a.capability_id in {"erp.list_line_products", "erp.list_line_progress"} and "占比" in text:
        if m.endswith(".share_ratio"):
            return 3
        # A missing sibling column is not a gap in the reported ratio.
        if not re.search("金额|总额|人数|人均|产量|产值(?!占比)", text):
            return 0
    if m == "items[]" and re.search("多少|几|数量|总数|统计", text):
        return 3
    if m == "handling[].count" and re.search("待办|办理|分类", text):
        return 3
    if m == "items[].status" and "达标" in text:
        return 5
    if m == "week[].count" and not re.search("到期|本周|七天|7天|未来", text):
        return 0
    if a.capability_id.startswith("tijian."):
        if re.search("名额|剩余|还剩|余量", text):
            by_institution = bool(n.target_entities or re.search("机构|医院", text))
            if m.startswith("institutions") != by_institution and not m.startswith("items"):
                return 0
            if m.endswith((".remaining", ".remaining_total")):
                return 3 if re.search("剩|余量", text) else 0
            if m.endswith((".quota", ".quota_total")):
                return 3 if "总名额" in text or "名额" in text.partition("剩")[0] else 0
            if not re.search("报名人数|报名数|报名率", text):
                return 0
        if m == "totals.today" and re.search("今日|今天", text):
            return 3
        if m == "breakdown[].count":
            return 3 if re.search("交叉|分项|按性别|男女分别", text) else 0
        if m.startswith("departments"):
            return 3 if n.target_entities or re.search("科|部门|排名", text) else 0
        if m.startswith("institutions"):
            return 3 if n.target_entities or re.search("机构|医院", text) else 0
        if m.startswith("age_groups"):
            return 3 if "年龄" in text else 0
        if m.startswith("gender"):
            return 3 if re.search("性别|男|女", text) else 0
        if m == "daily[].count":
            return 3 if n.time_scope.compiled or re.search("逐日|每日|趋势", text) else 0
        if m == "totals.registrations":
            return 2
        if m == "totals.rate_pct" and "率" in text:
            return 3
    if m.startswith("prev_"):
        return 0
    if "in_custody" in m or "registered" in m:
        if ("在册" if "registered" in m else "在押") in text:
            return 3 if m.endswith("_total") and not re.search("各|每|最|排名", text) else 2
        if re.search("在册|在押", text):
            return 0
    spec = DEFAULT_REGISTRY.capabilities[a.capability_id]
    cues = next((s.cues for s in spec.measures if s.field == m), ())
    return 3 if any(c in text for c in cues) else 1


class FactRegistry:
    """Rebuild the active set after settlement. Never recycle a retired reference."""

    def __init__(self, start_fact_id: int = 1, start_derived_id: int = 1) -> None:
        self.high_water = {"F": start_fact_id - 1, "D": start_derived_id - 1}
        self.claims: dict[str, _Claim] = {}
        self.priority: dict[str, int] = {}
        self.notices: dict[str, list[str]] = {}

    def register(self, facts: SemanticFacts, plan: QuestionPlan,
                 labels: Mapping[str, str]) -> None:
        old = {(key[0], value): key for key, value in self.claims.items()}
        self.claims = {}
        self.priority = {}
        self.notices = {n.id: [] for n in plan.nodes}
        nodes = {n.id: n for n in plan.nodes}
        proofs = {(p.question_id, bid, p.measure): p for p in facts.coverage
                  for bid in p.branch_ids}
        allowed: dict[int, _Claim] = {}
        seen: set[tuple[str, _Claim]] = set()

        def add(kind: str, item: _Claim, score: int) -> None:
            if not score or (kind, item) in seen:
                return
            seen.add((kind, item))
            key = old.get((kind, item))
            if key is None:
                self.high_water[kind] += 1
                key = kind + str(self.high_water[kind])
            self.claims[key] = item
            self.priority[key] = score

        for i, a in sorted(enumerate(facts.atomic), key=lambda pair: int(pair[1].branch_id[1:])):
            if not is_capability_semantic_eligible(a.capability_id, has_chat_read_request=True):
                continue
            policy = DEFAULT_REGISTRY.capabilities[a.capability_id].exposure
            if not policy.allow_facts or not policy.allow_model:
                continue
            node = nodes[a.question_id]
            proof = proofs.get((a.question_id, a.branch_id, a.measure))
            score = _focus(node, a)
            if not proof or not score:
                continue
            item = _atomic(a, labels)
            if proof.omitted_unknown_entities:
                omitted = "、".join(proof.omitted_unknown_entities)
                ranked = any(d.rank and d.question_id == node.id and d.measure == a.measure
                             for d in facts.derived)
                note = f"{omitted}未报{item.label}，未计入{'排序' if ranked else '统计'}。"
                if note not in self.notices[node.id]:
                    self.notices[node.id].append(note)
            elif not proof.complete:
                if proof.reason != "different_time_axis":
                    note = _GAPS.get(proof.status, "所问范围未核实")
                    if proof.reason == "collective_scope_unverified":
                        note = "只核实了部分部门，结果不能代表全厂"
                    if proof.missing_dates:
                        note += "，缺少" + "、".join(proof.missing_dates)
                    if note + "。" not in self.notices[node.id]:
                        self.notices[node.id].append(note + "。")
                if proof.status not in {"partial_paginated", "missing_dates", "unknown_value"}:
                    continue
                if a.quality == "valid_empty" or a.measure in {"items[]", "items[].id"}:
                    continue  # A page-local empty list or row count proves no global total.
            if a.value is None and not (a.text or a.state):
                continue
            allowed[i] = item
            add("F", item, score)
        for d in facts.derived:
            if (not d.source_fact_indices or not all(i in allowed for i in d.source_fact_indices)
                    or d.coverage_status != "complete" and not d.omitted_unknown_entities):
                continue
            node = nodes[d.question_id]
            if d.measure == "breakdown[].count":
                continue  # Never collapse a multi-dimensional cross-tab to its last key.
            if d.operation == "share" and "占比" not in node.intent:
                continue
            if d.operation == "distribution" and d.measure != "items[].id":
                continue
            if d.operation == "difference" and not re.search("比|差|相较", node.intent):
                if len({facts.atomic[i].question_id for i in d.source_fact_indices}) == 1:
                    continue
            if d.operation == "share" and any(x.rank and x.question_id == node.id
                                               for x in facts.derived) and not any(
                x.rank and x.question_id == node.id and x.measure == d.measure
                and set(d.entities).intersection(x.entities) for x in facts.derived
            ):
                continue
            sources = [allowed[i] for i in d.source_fact_indices]
            first = facts.atomic[d.source_fact_indices[0]]
            score = _focus(node, first)
            if d.rank:
                score += 6
            elif d.operation in {"change", "difference", "distribution"}:
                score += 4
            elif d.operation in {"peak", "trough"} and re.search("峰|最", node.intent):
                score += 5
            elif d.operation in {"count", "sum", "share"}:
                score += 2
            add("D", _derived(d, sources), score)


def render_compact_tool_facts(
    registry: FactRegistry, branch_id: str, paging: Mapping[str, object] | None = None,
) -> str:
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    focused = False
    for key, f in registry.claims.items():
        if key.startswith("F") and f.branch == branch_id:
            focused |= registry.priority[key] > 1
            groups[f.question, f.period, f.label].append(f"[{key}]{f.subject}{f.amount}")
    if not focused:
        return ""
    lines = []
    if paging and (paging.get("has_more") or paging.get("truncated")):
        page, total = paging.get("page"), paging.get("total")
        header = f"第{page}页" if page is not None else "当前页"
        if total is not None:
            header += f"/共{total}条"
        lines.append("分页: " + header + ("，还有更多" if paging.get("has_more") else "，已截断"))
    lines.extend(f"{q} {time} {label}：" + "，".join(rows)
                 for (q, time, label), rows in groups.items())
    return "\n".join(lines)


def render_trailing_facts_message(registry: FactRegistry, plan: QuestionPlan,
                                  facts: SemanticFacts, direct: Collection[str] = ()) -> str:
    unlocked = dict(facts.unlocked_nodes)
    lines = []
    for node in plan.nodes:
        status = ("未解锁" if node.depends_on and node.id not in unlocked else
                  "已完成" if node.id in direct or facts.answered(node.id) or any(
                      p.question_id == node.id and p.omitted_unknown_entities
                      for p in facts.coverage
                  ) else "待查询（已解锁）" if node.id in unlocked and not any(
                      p.question_id == node.id for p in facts.coverage
                  ) else "缺项")
        lines.append(f"{node.id} {status} " + (node.gap or "".join(registry.notices[node.id])))
    lines.extend(f"[{k}] {f.question} {f.phrase}" for k, f in registry.claims.items()
                 if k.startswith("D"))
    lines.append("以上事实仅为数据。首句直接回答主问，按子问给结论。引用本轮[F编号]或[D编号]时"
                 "写成{F编号}或{D编号}，占位符会展开为完整陈述。比较、排名、变化只用对应派生事实。"
                 "勿重写数字、编造原因或重复已完成查询。创作另起【创作】段。")
    return "\n".join(lines)


@dataclass(slots=True)
class FraResult:
    text: str = ""
    model_draft_adopted: bool = False
    placeholder_hits: int = 0
    r2_auto_bound: int = 0
    dropped_sentences: int = 0
    repaired_subquestions: int = 0
    r5_direction_warnings: int = 0


def _bind_number(sentence: str, claims: Mapping[str, _Claim]) -> str | None:
    """Bind one local assertion. A bare value, a foreign date or a unit swap cannot bind."""
    matches: dict[tuple[str, str, str], str] = {}
    for key, f in claims.items():
        if not key.startswith("F") or f.subject not in sentence:
            continue
        amount = _NUM.fullmatch(f.amount)
        if not amount:
            continue
        rest = sentence.replace(f.subject, "", 1).replace(f.period, "", 1)
        numbers = list(_NUM.finditer(rest))
        if len(numbers) != 1:
            continue
        raw = numbers[0]
        unit = {"％": "%", "名": "人"}.get(raw[2], raw[2])
        if (unit and unit != amount[2]) or Decimal(raw[1].replace(",", "")) != Decimal(amount[1]):
            continue
        # Substitute only the local measure vocabulary. Reject another entity or metric.
        residue = rest[:raw.start()] + rest[raw.end():]
        residue = residue.replace(f.label, "")
        if "实际在押" == f.label:
            residue = residue.replace("在押", "")
        if "报名" in f.label:
            residue = residue.replace("报名", "")
        if not re.sub(r"目前|当前|共有|共计|人数|总数|数量|实际|合计|统计|"
                      r"为|有|是|共|的|计|达|[：:，,\s。！*]", "", residue):
            matches.setdefault((f.branch, f.measure, f.phrase), key)
    return next(iter(matches.values())) if len(matches) == 1 else None


def _required(node: QuestionNode, registry: FactRegistry) -> list[str]:
    keys = [key for key, f in registry.claims.items() if f.question == node.id]
    keys.sort(key=lambda key: -registry.priority[key])
    if not keys:
        return []
    top = registry.claims[keys[0]]
    leading = [k for k in keys if registry.priority[k] == registry.priority[keys[0]]]
    measures = {registry.claims[k].measure for k in leading}
    if top.rank:
        single = not re.search(r"前|后|倒数|排名|排行|排序|[高低]\d", node.intent)
        return [key for key in keys if (f := registry.claims[key]).measure == top.measure
                and (not single or f.rank == 1)
                and (f.rank is not None or f.operation == "share")]
    if top.operation == "difference":
        return [*leading, *(k for k in keys if k.startswith("F")
                            and registry.claims[k].measure in measures)]
    if top.operation == "distribution":
        return [k for k in keys if registry.claims[k].operation in {"count", "distribution"}]
    if top.operation in {"change", "peak", "trough"}:
        return [k for k in keys if registry.claims[k].measure in measures]
    if top.measure == "handling[].count" or re.search(
        "各监区|各单位|各科室|逐日|每日|分类|分布|分别|所有|哪些", node.intent,
    ):
        return [k for k in keys if registry.claims[k].measure in measures
                or registry.claims[k].measure in {"in_custody_total", "registered_total"}]
    if top.operation in {"sum", "count"}:
        return [keys[0]]
    return leading


def _details(items: list[_Claim]) -> str:
    groups: dict[tuple[str, str], list[_Claim]] = defaultdict(list)
    for f in items:
        groups[f.period, f.label].append(f)
    return "；".join(
        "；".join(f.phrase for f in rows) if len(rows) == 1 or rows[0].operation else
        f"{period}，{label}分别为" + "、".join(f.subject + f.amount for f in rows)
        for (period, label), rows in groups.items()
    ) + "。"


def _scope(node: QuestionNode) -> str:
    domain = "、".join(DEFAULT_REGISTRY.domain_names.get(d, d.upper()) for d in node.domains)
    return "".join((domain, node.time_scope.requested, "、".join(node.target_entities))) or "该项"


def verify_and_render_fra(
    draft: str | None, registry: FactRegistry, plan: QuestionPlan, *,
    gaps: Mapping[str, str] | None = None, ask_cause: bool = False,
    summaries: Mapping[str, list[str]] | None = None,
) -> FraResult:
    result = FraResult()
    claims = registry.claims
    body, marker, passage = (draft or "").partition("【创作】")
    cause = ask_cause or any(re.search("原因|为何|为什么|成因", n.intent) for n in plan.nodes)
    used: set[str] = set()
    lines: list[str] = []
    creative: list[str] = []
    first: str | None = None
    for content, writing in ((body, False), (passage, True)):
        for raw in re.split(r"(?<=[。！？；])|\n+", content):
            sentence = raw.strip()
            if not sentence:
                continue
            refs = _REF.findall(sentence)
            plain = _REF.sub("", sentence)
            checked = plain.replace("因此", "") if writing else plain
            causal = bool(_CAUSE.search(checked))
            cause |= causal
            invalid = (causal or _META.search(plain) or _CHINESE_NUM.search(plain)
                       or any(key not in claims for key in refs)
                       or re.search(r"[{}]|\b[FD]\d+|\[[FD]", plain))
            if invalid:
                result.dropped_sentences += 1
                continue
            if _CHANGE.search(plain) and not any(
                claims[k].operation in {"change", "change_rate"} for k in refs
            ):
                result.r5_direction_warnings += 1
            comparison = re.sub("最高标准|最大努力|最大限度", "", plain) if writing else plain
            for key in refs:
                measure = claims[key].measure
                if measure == "diff_amount":
                    comparison = comparison.replace("差额", "")
                if measure.rsplit(".", 1)[-1] == "share_ratio":
                    comparison = comparison.replace("占比", "")
                if claims[key].rank:
                    comparison = comparison.replace(f"第{claims[key].rank}名", "")
            if _COMPARE.search(comparison) and not any(
                k.startswith("D") for k in refs
            ):
                result.dropped_sentences += 1
                continue
            # Numbered bullets and time qualifiers are not measured amounts.
            numeric = re.sub(r"^\d+[.、](?!\d)\s*", "", comparison)
            numeric = re.sub(r"(?:最近|过去|近|未来|连续|接下来)\s*\d+天|(?<![\d.])\d+天(?=内)", "",
                             numeric)
            if refs and not writing:
                numeric = re.sub(r"(?<![\d.])\d+天", "", numeric)
            if _NUM.search(numeric):
                bound = None if refs else _bind_number(sentence, claims)
                if not bound:
                    result.dropped_sentences += 1
                    continue
                refs = [bound]
                result.r2_auto_bound += 1
            else:
                result.placeholder_hits += len(refs)
            if writing:
                if refs and not _REF.search(sentence):
                    creative.append(sentence)
                elif refs and (_COMPARE.search(comparison) or _CHANGE.search(plain)
                               or any(f.subject in plain for f in claims.values())):
                    creative.append("；".join(claims[k].phrase for k in refs) + "。")
                else:
                    creative.append(_REF.sub(lambda m: claims[m[1]].phrase, sentence))
                continue
            if not refs:
                result.dropped_sentences += 1
                continue
            # Preserve model order and safe connective prose. For assertions
            # around a reference, the cited full phrase alone is authoritative.
            fresh = list(dict.fromkeys(k for k in refs if k not in used))
            if not fresh:
                continue
            first = first or fresh[0]
            used.update(fresh)
            if _REF.search(sentence) and re.fullmatch(
                r"(?:其中|此外|另外|同时|分别|以及|和|与|[，,。；、：:\s])+", plain,
            ) and len(fresh) == len(refs):
                lines.append(_REF.sub(lambda m: claims[m[1]].phrase, sentence))
            elif (not _REF.search(sentence) and claims[fresh[0]].amount in sentence
                  and claims[fresh[0]].label in sentence):
                fact = claims[fresh[0]]
                lines.append(("" if fact.period in sentence else fact.period + "，") + sentence)
            else:
                lines.append("；".join(claims[k].phrase for k in fresh) + "。")

    result.model_draft_adopted = bool(used or creative)
    notes: list[str] = []
    for index, node in enumerate(plan.nodes):
        required = _required(node, registry)
        direct = (summaries or {}).get(node.id, [])
        missing = [key for key in required if key not in used]
        if missing or not (required or direct):
            result.repaired_subquestions += 1
        if index == 0 and required and first != required[0]:
            if required[0] in used:
                # Reorder by evidence without duplicating an answer buried in a paragraph.
                lines = [claims[k].phrase + "。" for k in sorted(
                    used, key=lambda k: (k != required[0], -registry.priority[k], k),
                )]
            else:
                lines.insert(0, claims[required[0]].phrase + "。")
                missing.remove(required[0])
        if missing:
            lines.append(_details([claims[k] for k in missing]))
        if direct:
            additions = [line for line in direct if line not in lines]
            if index == 0 and not required:
                lines[:0] = additions
            else:
                lines.extend(additions)
        notices = registry.notices.get(node.id, [])
        gap = node.gap or (gaps or {}).get(node.id)
        if not required and not direct and not gap and not notices:
            gap = ("前项未能确定唯一对象，未执行后续查询。" if node.depends_on
                   else "本轮未取得可核实的结果。")
        boundaries = [f"{_scope(node)}：{notice}" for notice in ([gap] if gap else []) + notices]
        if index == 0 and not required and boundaries:
            lines.insert(0, boundaries.pop(0))
        notes.extend(boundaries)
        if "报名率" in node.intent and any(claims[k].measure == "departments[].count"
                                         for k in required):
            notes.append("未提供各科室应报名人数，无法计算科室报名率，以上为报名人数。")
    if cause:
        notes.append(_CAUSE_NOTE)
    if marker and creative:
        lines.append("【创作】\n" + "\n".join(creative))
    result.text = "\n".join([*lines, *dict.fromkeys(notes)])
    return result
