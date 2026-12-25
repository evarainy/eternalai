"""Turn-local, evidence-bound answers. Only settled, declared measures may be cited."""

import re
from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from decimal import Decimal

from app.semantics.kernel import AtomicFact, DerivedFact, SemanticFacts
from app.semantics.planner import RANK_LIMIT, QuestionNode, QuestionPlan
from app.semantics.registry import DEFAULT_REGISTRY, is_capability_semantic_eligible

_LABELS = {
    "registered_total": "在册", "in_custody_total": "实际在押",
    "prev_registered_total": "前日在册", "prev_in_custody_total": "前日实际在押",
    "registered": "在册", "in_custody": "实际在押", "registrations": "体检报名",
    "registration_count": "报名人数", "quota": "名额", "quota_total": "总名额",
    "remaining": "剩余名额", "remaining_total": "剩余名额", "today": "今日报名",
    "rate_pct": "报名率", "male": "男性报名", "female": "女性报名",
    "count": "报名人数", "handling[].count": "待办", "week[].count": "到期待办",
    "total": "待办总数", "due.overdue": "超期", "items[].id": "门岗",
    "vehicle_in_total": "车辆进入", "vehicle_out_total": "车辆离开",
    "item_in_total": "物品进入", "item_out_total": "物品离开",
    "without_due": "无期限待办", "oa_total": "同步的OA待办", "active": "办理中",
    "due_today": "今日到期", "overdue": "已逾期", "completed": "已办结",
    "with_due": "有期限事项", "on_time": "按时办结", "person_in_total": "进入",
    "person_out_total": "离开", "person_total": "在内人员", "vehicle_total": "在内车辆",
    "month_planned_workdays": "计划工作日", "month_worked_days": "已工作天数",
    "realtime_month_output": "本月实时产值", "weekly_actual": "本周产值",
    "month_progress_rate": "月任务进度", "weekly_progress_rate": "周任务进度",
    "output_amount": "产值", "compare.output_amount": "对照期产值", "diff_amount": "产值差额",
    "change_rate": "变化率", "actual_output": "实际产值", "strive_rate": "力争档完成率",
    "status": "达标天数", "undetermined_days": "待定天数", "mtd_output": "月累计产值",
    "avg_headcount": "平均人数", "est_month_per_capita": "预估月人均产值",
    "line_total_amount": "产线总额", "share_ratio": "产值占比", "working": "开工",
    "hospitalized": "住院", "outside": "外出", "on_duty": "在岗", "auxiliary": "辅助",
    "new_staff": "新增员工",
}
_DUTY = re.compile("指挥长|值班|主班|备勤|警力|民警")
_OUTPUT_COMPARE = re.compile("对比|比较|相比|环比|同比|变化率|对照|差额|比上")
_LINE_DETAILS = re.compile(
    "分项|各条?产线|每条|分别|排名|排行|排序|最[高低多少]|人均|档|达标|力争|超争|进度"
)
_DAILY_STATUS = {
    "in_progress": "进行中（未结算）", "rest_day": "休息日", "undetermined": "待定",
    "zero_output": "零入库（未达力争档）", "below_ensure": "未达保底档，未达力争档",
    "met_ensure": "达保底档，未达力争档", "met_strive": "达力争档",
    "met_stretch": "达超争档（已达力争档）",
}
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
                  r"(亿元|万元|元/人|人次|名额|人|元|辆次|辆|次|天|项|件|条|个|份|%|％|名)?")
_CHINESE_NUM = re.compile(
    r"[零〇一二三四五六七八九十百千万两]+[余多]?(?:人|名|辆|次|元|件|项|条|份|%|成)|百分之"
)
_CAUSE_NOTE = "当前系统数据仅包含统计数值，未记录具体变动原因。"


def _period(dates: tuple[str, ...], axis: str) -> str:
    if not dates:
        return axis
    start, end = min(dates)[:10], max(dates)[:10]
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
    if a.measure == "items[].achieved_tier" and a.text:
        amount = {"ensure": "保底档", "strive": "力争档", "stretch": "超争档"}.get(
            a.text, "待定",
        )
    if a.state:
        amount = _DAILY_STATUS.get(a.state, "待定")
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
    if not d.dates and any(s.period != first.period for s in sources):
        period = _period(tuple(s.period for s in sources), first.period)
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
    elif d.operation == "range":
        subject, label = "各类型", f"{first.label}数量极差"
    elif d.operation == "custody_gap":
        label = "在册减实际在押差额"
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
    if a.capability_id == "erp.get_output_total" and (
        n.comparison or _OUTPUT_COMPARE.search(text)
    ):
        return 3
    if a.capability_id == "erp.list_line_progress":
        if ".products[]" in m and not re.search("产品|构成|占比", text):
            return 0
        if m == "items[].avg_headcount" and not re.search("人数|人头", text):
            return 0
        if m == "items[].est_month_per_capita" and not re.search("人均|进度", text):
            return 0
    if a.capability_id in {"erp.list_line_products", "erp.list_line_progress"} and "占比" in text:
        if m.endswith(".share_ratio"):
            return 3
        # A missing sibling column is not a gap in the reported ratio.
        if not re.search("金额|总额|人数|人均|产量|产值(?!占比)", text):
            return 0
    if m == "items[]" and re.search("多少|几|数量|总数|统计", text):
        return 3
    if a.capability_id == "menjin.get_stats":
        if m.startswith("vehicle_"):
            return 3 if "车" in text else 0
        if m.startswith("item_"):
            return 3 if "物" in text else 0
        return 3 if "人" in text else 1
    if a.capability_id == "work.list_assigned" and (
        re.search(r"未来|接下来|今后|峰值日|到期.{0,8}峰值|哪天|逐日|每天", text)
        or n.time_scope.requested.startswith(("未来", "接下来", "今后"))
    ):
        if m == "week[].count":
            return 5
        if not re.search("办理|分类|超期|逾期", text):
            return 0
    if m == "handling[].count" and re.search("待办|办理|分类", text):
        return 3
    if a.capability_id == "erp.list_daily_progress":
        if m == "items[].strive_rate":
            return 3 if not a.state and re.search("率|百分比", text) else 0
        if m == "items[].status":
            return 3 if re.search("达|档|力争|超争|入库|逐日|每天|每日|状态|判定", text) else 0
        if m == "undetermined_days":
            return 3 if re.search("待定|未定", text) else 0
        return 3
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
            if not re.search("报名", text):
                return 0
        if m == "totals.today" and re.search("今日|今天", text):
            return 3
        if m == "breakdown[].count":
            return 3 if re.search("交叉|分项|按性别|男女分别", text) else 0
        if m.startswith("departments"):
            return 3 if n.target_entities or re.search(
                r"科|部门|排名|(?:前|后|倒数)\s*[\d一二三四五六七八九十]+\s*名", text,
            ) else 0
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
        if m.startswith("units[].") and re.search(
            r"在押(?:人数|数)?(?:的)?(?:前|后|排|最|倒数)|(?:前|后|最低|最高).{0,10}实际在押", text,
        ):
            return 4 if m.endswith("in_custody") else 0
        if ("在册" if "registered" in m else "在押") in text:
            return 3 if m.endswith("_total") and not re.search("各|每|最|排名|较少", text) else 2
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
            if not proof and node.target_entities and a.measure == "totals.registrations":
                # The activity denominator has no single-department coverage claim.
                if a.value is not None:
                    allowed[i] = _atomic(a, labels)
                continue
            if not proof:
                continue
            item = _atomic(a, labels)
            if not score:
                if (proof.complete and a.entity and a.value is not None
                        and a.measure in {"units[].registered", "units[].in_custody"}
                        and node.target_entities and re.search("在押|在册|差额", node.intent)):
                    allowed[i] = item
                continue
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
                if proof.status == "partial_paginated" and a.measure.startswith("daily_totals[]"):
                    continue
                if a.quality == "valid_empty" or a.measure in {"items[]", "items[].id"}:
                    continue  # A page-local empty list or row count proves no global total.
            if a.value is None and not (a.text or a.state):
                continue
            allowed[i] = item
            if (a.measure == "departments[].count" and RANK_LIMIT.search(node.intent)
                    and any(d.question_id == node.id and d.measure == a.measure and d.rank
                            for d in facts.derived)):
                continue  # Keep the operands for shares, expose the ranked rows below.
            add("F", item, score)
        for d in facts.derived:
            if (not d.source_fact_indices or not all(i in allowed for i in d.source_fact_indices)
                    or d.coverage_status != "complete" and not d.omitted_unknown_entities):
                continue
            node = nodes[d.question_id]
            if d.measure == "breakdown[].count":
                continue  # Never collapse a multi-dimensional cross-tab to its last key.
            if d.operation == "custody_gap" and not node.target_entities:
                if not re.search("差|在册.*在押|在押.*在册", node.intent):
                    continue
            if (d.operation == "share"
                    and d.measure not in {"handling[].count", "departments[].count"}
                    and not re.search("占|比例|份额", node.intent)):
                continue
            if d.operation == "distribution" and d.measure != "items[].id":
                continue
            if d.operation == "difference" and not re.search("比|差|相较", node.intent):
                if len({facts.atomic[i].question_id for i in d.source_fact_indices}) == 1:
                    continue
            if d.operation == "share" and d.measure != "handling[].count" and any(
                x.rank and x.question_id == node.id for x in facts.derived
            ) and not any(
                x.rank and x.question_id == node.id and x.measure == d.measure
                and set(d.entities).intersection(x.entities) for x in facts.derived
            ):
                continue
            sources = [allowed[i] for i in d.source_fact_indices]
            first = facts.atomic[d.source_fact_indices[0]]
            score = _focus(node, first)
            if d.measure == "departments[].count" and d.operation == "sum" and node.target_entities:
                continue
            if d.measure == "departments[].count" and d.operation == "share":
                for source in sources:
                    if source.measure == "totals.registrations":
                        add("F", source, 2)
            if d.operation == "custody_gap":
                if node.target_entities:
                    for source in sources:
                        add("F", source, 3)
                score = 3 if node.target_entities or "差" in node.intent else 1
            elif d.rank:
                score += 6
            elif d.operation in {"change", "difference", "distribution"}:
                score += 4
            elif d.operation in {"peak", "trough"} and (
                re.search("峰|最|谷|哪天", node.intent) or d.measure == "week[].count"
            ):
                score += 8 if d.operation == "peak" or "最低" in node.intent else 5
                if d.measure.endswith("in_custody") and re.search(
                    r"在押[^在]{0,12}(?:峰|最|谷)|(?:峰|最|谷).{0,6}实际在押", node.intent,
                ):
                    score += 1
            elif d.operation in {"count", "sum", "share"}:
                score += 2
            add("D", _derived(d, sources), score)


def render_compact_tool_facts(
    registry: FactRegistry, branch_id: str, paging: Mapping[str, object] | None = None,
) -> str:
    entries = [(k, f) for k, f in registry.claims.items() if f.branch == branch_id]
    if not entries:
        return ""
    totals = {(f.question, f.period, f.label) for ref, f in entries
              if f.subject == "全监" and f.measure.endswith("_total")
              and registry.priority[ref] == 3}
    global_gaps = {f.question for _, f in entries if f.operation == "custody_gap"
                   and f.subject == "全监"}
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    series: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    intervals: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for key, f in entries:
        if f.measure.startswith("units[].") and (
            f.question, f.period, f.label
        ) in totals:
            continue
        if (f.operation == "custody_gap" and f.subject != "全监"
                and f.question in global_gaps):
            continue
        if f.measure == "items[].id" and not f.operation:
            groups[f.question, f.period, f.label].append(f"[{key}]{f.subject.split('·')[0]}")
        elif f.measure.startswith(("items[].", "daily_totals[].")) and re.fullmatch(
            r"\d{4}-\d\d-\d\d", f.period,
        ):
            series[f.question, f.subject, f.label + " " + f.period[:7]].append(
                f"[{key}]{f.period[8:]}日{f.amount}"
            )
        elif f.operation and "至" in f.period:
            intervals[f.question, f.period, f.subject].append(f"[{key}]{f.label}{f.amount}")
        else:
            groups[f.question, f.period, f.label].append(f"[{key}]{f.subject}{f.amount}")
    lines = []
    if paging and (paging.get("has_more") or paging.get("truncated")
                   or (paging.get("page") or 1) != 1):
        page, total = paging.get("page"), paging.get("total")
        header = f"第{page}页" if page is not None else "当前页"
        if total is not None:
            header += f"/共{total}条"
        suffix = "还有更多" if paging.get("has_more") else (
            "已截断" if paging.get("truncated") else "仅本页"
        )
        lines.append(f"分页: {header}，{suffix}")
    lines.extend(f"{q} {time} {label}：" + "，".join(rows)
                 for (q, time, label), rows in groups.items())
    lines.extend(f"{q} {subject} {label}：" + " ".join(rows)
                 for (q, subject, label), rows in series.items())
    lines.extend(f"{q} {period} {subject}：" + " ".join(rows)
                 for (q, period, subject), rows in intervals.items())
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
        if node.id in unlocked and status.startswith("待查询"):
            lines.append(f"子问 {node.id} 已解锁，目标对象为「{unlocked[node.id]}」，"
                         f"请立即调用对应工具查询 {node.id}，完成后再作答。")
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


_ORDINAL = re.compile(
    r"(?:前|后|倒数|第)\s*[一二三四五六七八九十两\d]+\s*(?:名|位)?(?![人件项个元%])"
    r"|[一二三四五六七八九十两\d]+\s*个(?:科室|部门|监区|车间|单位)"
)
_CONTEXT_NUMBER = re.compile(
    r"(?:最近|过去|近|未来|连续|接下来)?\s*\d+\s*天|(?:\d{4}年)?\d{1,2}月\d{1,2}日"
    r"|\d{4}年|\d{4}-\d{2}-\d{2}"
)


def _bind_number(
    sentence: str, claims: Mapping[str, _Claim], subject: str, period: str,
) -> list[str] | None:
    """Bind every clause or reject the sentence. Only canonical claims are rendered."""
    text = re.sub(r"^\d+[.、](?!\d)\s*", "", sentence)
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)
    parts = re.split(r"[，,、：:。！；]|以及|和|与", "".join(text.split()))
    bound: list[str] = []
    for part in parts:
        part = re.sub(r"^(?:其中|此外|另外|同时)", "", part)
        if not part:
            continue
        if ref_match := _REF.fullmatch(part):
            ref = ref_match[1]
            bound.append(ref)
            subject, period = claims[ref].subject, claims[ref].period
            continue
        if any(f.period == part for f in claims.values()):
            period = part
            continue
        if _ORDINAL.fullmatch(part):
            continue
        matches: dict[tuple[str, str, str], str] = {}
        for key, f in claims.items():
            if f.operation not in {"", "custody_gap", "share"} or not (
                amount := _NUM.fullmatch(f.amount)
            ):
                continue
            rest = part
            if rest.startswith(f.period):
                rest = rest[len(f.period):]
            elif period and period != f.period:
                continue
            if rest.startswith(f.subject):
                rest = rest[len(f.subject):]
            elif subject != f.subject:
                continue
            labels = [f.label]
            if f.label == "待办总数":
                labels.append("待办")
            if f.label == "实际在押":
                labels.append("在押")
            if f.operation == "custody_gap":
                labels.append("差额")
            if f.operation == "share":
                labels.append("占比")
            label = next((s for s in labels if rest.startswith(s)), None)
            if not label:
                continue
            rest = re.sub(r"^(?:人数|总数|数量)?(?:为|共计|共有|有|是|共|计|达)?",
                          "", rest[len(label):])
            if rest == "{" + key + "}":
                matches[(f.branch, f.measure, f.phrase)] = key
                continue
            raw = _NUM.fullmatch(rest)
            if not raw or Decimal(raw[1]) != Decimal(amount[1]):
                continue
            unit = {"％": "%", "名": "人", "件": "项"}.get(raw[2], raw[2])
            if unit and unit != amount[2]:
                continue
            matches.setdefault((f.branch, f.measure, f.phrase), key)
        if len(matches) != 1:
            return None
        ref = next(iter(matches.values()))
        bound.append(ref)
        subject, period = claims[ref].subject, claims[ref].period
    return bound or None


def _required(node: QuestionNode, registry: FactRegistry) -> list[str]:
    keys = [key for key, f in registry.claims.items() if f.question == node.id]
    keys.sort(key=lambda key: -registry.priority[key])
    if not keys:
        return []
    top = registry.claims[keys[0]]
    leading = [k for k in keys if registry.priority[k] == registry.priority[keys[0]]]
    measures = {registry.claims[k].measure for k in leading}
    claims = registry.claims
    if any(claims[k].measure == "compare.output_amount" for k in keys):
        return [k for k in keys if claims[k].measure in {
            "primary.output_amount", "compare.output_amount", "diff_amount", "change_rate",
        } and not claims[k].operation]
    if any(claims[k].measure == "items[].mtd_output" for k in keys):
        if (_LINE_DETAILS.search(node.intent) or RANK_LIMIT.search(node.intent)
                or "产线" in node.intent and not re.search("合计|总计|总额|总产值", node.intent)):
            fields = {"items[].mtd_output", "items[].est_month_per_capita", "items[].achieved_tier"}
            return [k for k in keys if claims[k].measure in fields and (
                not claims[k].operation or claims[k].operation == "sum" or claims[k].rank
            )]
    if any(claims[k].measure == "items[].actual_output" for k in keys) and re.search(
        "逐日|每日|每天|哪天|哪些|达|档|力争|超争|入库|状态|判定|完成率", node.intent,
    ):
        daily = [k for k in keys if claims[k].measure in {
            "items[].actual_output", "items[].status", "items[].strive_rate", "undetermined_days",
        } and (not claims[k].operation or claims[k].operation == "sum"
               or claims[k].operation == "count" and "天数" in node.intent
               or claims[k].operation in {"peak", "trough"} and re.search("峰|最|谷", node.intent))]
        return sorted(daily, key=lambda k: (not claims[k].operation, claims[k].period))
    ranked = [k for k in keys if claims[k].rank]
    if ranked and (RANK_LIMIT.search(node.intent) or re.search("较少|较低", node.intent)):
        top = claims[ranked[0]]
    if top.measure == "week[].count":
        return [k for k in keys if registry.claims[k].measure == top.measure
                and registry.claims[k].operation in {"peak", ""}]
    if top.measure == "departments[].count" and not top.rank:
        return [k for k in keys if registry.claims[k].measure in {
            "departments[].count", "totals.registrations",
        } and registry.claims[k].operation in {"", "share"}]
    if node.target_entities and any(registry.claims[k].operation == "custody_gap" for k in keys):
        return [k for k in keys if registry.claims[k].measure in {
            "units[].registered", "units[].in_custody", "custody_gap",
            "daily_totals[].registered", "daily_totals[].in_custody",
        }]
    if any(registry.claims[k].measure == "handling[].count" for k in keys) and re.search(
        "待办|办理|超期|逾期|分类|分布", node.intent,
    ) and not re.search("未来|逐日|每天", node.intent):
        return [k for k in keys if registry.claims[k].measure in {"total", "due.overdue"}
                or registry.claims[k].measure == "handling[].count"
                and registry.claims[k].operation not in {"sum", "difference"}
                and not (top.rank and not registry.claims[k].operation)]
    if top.rank:
        single = not (RANK_LIMIT.search(node.intent) or re.search(
            "排名|排行|排序|较少|较低", node.intent,
        ))
        ranks = [registry.claims[k] for k in keys if registry.claims[k].measure == top.measure
                 and registry.claims[k].rank and (not single or registry.claims[k].rank == 1)]
        selected = []
        for k in keys:
            rank = claims[k]
            if rank not in ranks:
                continue
            selected.append(k)
            selected.extend(s for s in keys if (f := claims[s]).measure == rank.measure
                            and f.operation == "share" and f.period == rank.period
                            and f.subject in rank.subject.split("、"))
        return selected + [k for k in keys
                if (f := claims[k]).measure == "totals.registrations"
                and top.measure == "departments[].count"
                or f.measure in {"registered_total", "in_custody_total"} and "全监" in node.intent
                or f.measure.startswith("daily_totals[].") and f.operation in {"change", ""}
                or f.measure.endswith("_total") and f.operation == "change"]
    if top.operation == "difference":
        return [*leading, *(k for k in keys if k.startswith("F")
                            and registry.claims[k].measure in measures)]
    if top.operation == "distribution":
        return [k for k in keys if registry.claims[k].operation in {
            "count", "distribution", "share", "range",
        }]
    if top.operation in {"change", "peak", "trough"}:
        return [k for k in keys if registry.claims[k].measure in measures
                or registry.claims[k].measure.startswith("daily_totals[].")]
    if top.measure in {"totals.remaining", "totals.registrations"} and "报名" in node.intent:
        return [k for k in keys if registry.claims[k].measure == "totals.registrations"
                or registry.priority[k] >= 3]
    if top.measure == "handling[].count" or re.search(
        "各监区|各单位|各科室|逐日|每日|分类|分布|分别|所有|哪些", node.intent,
    ):
        return [k for k in keys if registry.claims[k].measure in measures
                or registry.claims[k].measure in {"in_custody_total", "registered_total"}]
    if top.operation in {"sum", "count"}:
        return [keys[0]]
    return leading


def _details(items: list[_Claim]) -> str:
    if (any(f.measure == "departments[].count" and f.rank for f in items)
            and all(f.period == items[0].period for f in items)):
        return items[0].period + "，" + "；".join(
            f.subject + f.label + f.amount for f in items
        ) + "。"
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
    emitted: set[str] = set()
    required_by_node = {n.id: _required(n, registry) for n in plan.nodes}
    # A partial or reverse-ordered draft cannot determine the order of a series.
    ordered = {
        k for keys in required_by_node.values() for k in keys
        if claims[k].measure in {"items[].actual_output", "items[].status", "items[].strive_rate"}
        or claims[k].rank
        or claims[k].operation == "share" and claims[k].measure == "departments[].count"
    }
    deferred: set[str] = set()

    def unique(keys: list[str]) -> list[str]:
        fresh = []
        for key in keys:
            if claims[key].phrase not in emitted:
                fresh.append(key)
                emitted.add(claims[key].phrase)
        return fresh

    lines: list[str] = []
    creative: list[str] = []
    first: str | None = None
    for content, writing in ((body, False), (passage, True)):
        subject = period = ""
        for raw in re.findall(r"[^\n。！？；]+[。！？；]?|\n+", content):
            if raw.startswith("\n"):
                subject = period = ""
                continue
            sentence = raw.strip()
            if not sentence:
                continue
            previous = subject, period
            subject = period = ""
            refs = _REF.findall(sentence)
            plain = _REF.sub("", sentence)
            if not refs and not writing:
                heading = "".join(sentence.rstrip("。:：").split())
                contexts = {(f.subject, f.period) for f in claims.values()
                            if heading in {f.period + f.subject, f.period + "，" + f.subject,
                                           f.subject + f.period, f.subject}}
                if len(contexts) == 1:
                    subject, period = contexts.pop()
                    continue
            checked = plain.replace("因此", "") if writing else plain
            causal = bool(_CAUSE.search(checked))
            cause |= causal
            checked_numbers = plain if writing else _ORDINAL.sub("", plain)
            invalid = (causal or _META.search(plain) or _CHINESE_NUM.search(checked_numbers)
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
            numeric = re.sub(r"^\d+[.、](?!\d)\s*", "", comparison)
            if refs and not writing:
                # Qualifiers never survive as prose: the cited claims carry the true scope.
                numeric = _CONTEXT_NUMBER.sub("", _ORDINAL.sub("", numeric))
            if _NUM.search(numeric):
                bound = None if writing else _bind_number(sentence, claims, *previous)
                if not bound:
                    result.dropped_sentences += 1
                    continue
                result.placeholder_hits += len(refs)
                result.r2_auto_bound += len(bound) - len(refs)
                refs = bound
            elif (_COMPARE.search(comparison if writing else _ORDINAL.sub("", comparison))
                  and not any(k.startswith("D") for k in refs)):
                result.dropped_sentences += 1
                continue
            else:
                result.placeholder_hits += len(refs)
            if writing:
                if refs and (_COMPARE.search(comparison) or _CHANGE.search(plain)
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
            subject, period = claims[refs[-1]].subject, claims[refs[-1]].period
            deferred.update(k for k in refs if k in ordered)
            fresh = unique([k for k in refs if k not in ordered])
            if not fresh:
                continue
            first = first or fresh[0]
            used.update(fresh)
            if _REF.search(sentence) and re.fullmatch(
                r"(?:其中|此外|另外|同时|分别|以及|和|与|[，,。；、：:\s])+", plain,
            ) and len(fresh) == len(refs):
                lines.append(_REF.sub(lambda m: claims[m[1]].phrase, sentence))
            else:
                lines.append("；".join(claims[k].phrase for k in fresh) + "。")

    result.model_draft_adopted = bool(used or deferred or creative)
    notes: list[str] = []
    for index, node in enumerate(plan.nodes):
        required = required_by_node[node.id]
        direct = (summaries or {}).get(node.id, [])
        missing = unique(required)
        if any(k not in deferred for k in missing) or not (required or direct):
            result.repaired_subquestions += 1
        if index == 0 and required:
            lead = [required[0]]
            if claims[lead[0]].operation == "peak" and re.search("最低|谷", node.intent):
                lead.extend(k for k in required if claims[k].operation == "trough"
                            and claims[k].measure == claims[lead[0]].measure)
            if first != lead[0] or len(lead) > 1:
                phrases = {claims[k].phrase for k in lead}
                if any(claims[k].phrase in phrases for k in used):
                    lines = [claims[k].phrase + "。" for k in sorted(
                        used, key=lambda k: (-registry.priority[k], k),
                    ) if claims[k].phrase not in phrases]
                lines.insert(0, _details([claims[k] for k in lead]))
                missing = [k for k in missing if claims[k].phrase not in phrases]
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
        if re.search("报名率|参检率", node.intent) and any(
            claims[k].measure == "departments[].count" for k in required
        ):
            notes.append("未提供实际参检人数，无法计算参检率。" if "参检率" in node.intent else
                         "未提供各科室应报名人数，无法计算科室报名率，以上为报名人数。")
    if cause:
        notes.append(_CAUSE_NOTE)
    if marker and creative:
        lines.append("【创作】\n" + "\n".join(creative))
    result.text = "\n".join([*lines, *dict.fromkeys(notes)])
    return result
