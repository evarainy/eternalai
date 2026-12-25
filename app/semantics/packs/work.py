"""Internal work and OA sync counts are distinct sources."""

from app.semantics.contracts import (
    CapabilitySemantics,
    DomainPack,
    MeasureSpec,
    TermAlias,
    TimeAxisRule,
)

_ITEM = ("work_object_id", "query")
_NOW = TimeAxisRule("当前可见事项")
_HISTORY = TimeAxisRule("事项历史")
WORK = DomainPack("work", (
    CapabilitySemantics(
        "work.list_assigned", (TermAlias("工作台待办", ("我的待办", "到期", "办理方式")),),
        TimeAxisRule("未来七天", observed=("scope.business_date", "week[].date")),
        measures=tuple(MeasureSpec(path, "项") for path in (
            "week[].count", "without_due", "handling[].count", "oa_total",
        )), fields=("handling[].label", "due.today[].id", "due.overdue[].id", "oa_sync"),
        notes="OA 同步数不能替代 OA 实源，两个来源不直接相加。",
    ),
    CapabilitySemantics(
        "work.list_sent", (TermAlias("我交办", ("我派发",)),), _NOW,
        fields=("items[].title", "items[].due_at", "active", "overdue", "due_today"),
    ),
    CapabilitySemantics(
        "work.list_completed", (TermAlias("办结事项", ("我办结",)),),
        TimeAxisRule("近三十天", observed=("scope.from", "scope.to")),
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
))
