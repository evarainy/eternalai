"""Internal work and OA sync counts are distinct sources."""

import re
from typing import TYPE_CHECKING

from app.semantics.contracts import (
    CapabilitySemantics,
    DomainPack,
    EntityDimension,
    MeasureSpec,
    TermAlias,
    TimeAxisRule,
)

if TYPE_CHECKING:
    from app.semantics.kernel import AtomicFact
    from app.semantics.planner import QuestionNode

_ITEM = ("work_object_id", "query")
_NOW = TimeAxisRule("当前可见事项")
_HISTORY = TimeAxisRule("事项历史")


def _focus(n: "QuestionNode", a: "AtomicFact") -> int | None:
    m, text = a.measure, n.intent
    if (
        re.search(r"未来|接下来|今后|峰值日|到期.{0,8}峰值|哪天|逐日|每天", text)
        or n.time_scope.requested.startswith(("未来", "接下来", "今后"))
    ):
        if m == "week[].count":
            return 5
        if not re.search("办理|分类|超期|逾期", text):
            return 0
    if m == "handling[].count" and re.search("待办|办理|分类", text):
        return 3
    if m == "week[].count" and not re.search("到期|本周|七天|7天|未来", text):
        return 0
    return None


WORK = DomainPack("work", (
    CapabilitySemantics(
        "work.list_assigned", (TermAlias("工作台待办", ("我的待办", "到期", "办理方式")),),
        TimeAxisRule("未来七天", observed=("scope.business_date", "week[].date")),
        entities=(EntityDimension("办理分类", "handling[].label"),),
        measures=(
            MeasureSpec("week[].count", "项", date_field="week[].date", cues=("到期",)),
            MeasureSpec("without_due", "项", axis="当前待办"),
            MeasureSpec("total", "项", source="coverage.total", axis="当前待办",
                        cues=("待办", "未办结")),
            MeasureSpec("due.overdue", "项", axis="当前待办", cues=("超期", "逾期")),
            MeasureSpec("handling[].count", "项", "sum", axis="当前待办", cues=("分类",),
                        share_total="total"),
            MeasureSpec("oa_total", "项", axis="OA 同步快照"),
        ), fields=("handling[].label", "due.today[].id", "due.overdue[].id", "oa_sync"),
        notes="OA 同步数不能替代 OA 实源，两个来源不直接相加。",
        shared=True, focus=_focus,
    ),
    CapabilitySemantics(
        "work.list_sent", (TermAlias("我交办", ("我派发",)),), _NOW,
        measures=tuple(MeasureSpec(key, "项") for key in ("active", "overdue", "due_today")),
        fields=("items[].title", "items[].due_at", "active", "overdue", "due_today"),
        list_fields=("title", "due_at"),
    ),
    CapabilitySemantics(
        "work.list_completed", (TermAlias("办结事项", ("我办结",)),),
        TimeAxisRule("近三十天", observed=("scope.from", "scope.to")),
        measures=tuple(MeasureSpec(key, "项") for key in ("completed", "with_due", "on_time")),
        fields=("completed", "with_due", "on_time"),
    ),
    CapabilitySemantics(
        "work.list_series", (TermAlias("周期事项"),), _NOW, filters=("cursor",),
        fields=("items[].series_id", "items[].enabled", "items[].next_due_at"),
    ),
    # Platform reads only publish a generic output contract. No typed row projections.
    CapabilitySemantics("work.item_detail", (TermAlias("事项详情"),), _NOW, filters=_ITEM),
    CapabilitySemantics("work.item_attachments", (TermAlias("事项附件"),), _NOW, filters=_ITEM),
    CapabilitySemantics(
        "work.item_history", (TermAlias("事项流转", ("备注历史",)),), _HISTORY,
        filters=(*_ITEM, "limit", "cursor", "after_version", "view"),
    ),
    CapabilitySemantics(
        "work.series_history", (TermAlias("周期事项历史"),), _HISTORY,
        filters=("series_id", "limit", "cursor", "view"),
    ),
), display_name="工作台",
    domain_pattern=(
        "工作台|交办|到期|周期事项|(?<!OA)(?<!OA的)(?<!OA系统)(?<!OA系统的)"
        "(?<!综合业务)(?<!综合业务的)(?<!综合业务系统)(?<!综合业务系统的)待办"
    ),
    non_time_phrases=("事项历史", "备注历史"),
    generic_pattern="待办(?:事项)?|事项|办理类型|超期",
    labels=(
        ("handling[].count", "待办"),
        ("week[].count", "到期待办"),
        ("total", "待办总数"),
        ("due.overdue", "超期"),
        ("without_due", "无期限待办"),
        ("oa_total", "同步的OA待办"),
        ("active", "办理中"),
        ("due_today", "今日到期"),
        ("overdue", "已逾期"),
        ("completed", "已办结"),
        ("with_due", "有期限事项"),
        ("on_time", "按时办结"),
    ),
)
