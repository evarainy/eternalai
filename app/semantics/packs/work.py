"""Internal work and OA sync counts are distinct sources."""

from app.semantics.contracts import (
    CapabilitySemantics,
    DomainPack,
    EntityDimension,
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
        entities=(EntityDimension("办理分类", "handling[].label"),),
        measures=(
            MeasureSpec("week[].count", "项", date_field="week[].date", cues=("到期",)),
            MeasureSpec("without_due", "项", axis="当前待办"),
            MeasureSpec("total", "项", axis="当前待办", cues=("待办", "未办结")),
            MeasureSpec("due.overdue", "项", axis="当前待办", cues=("超期", "逾期")),
            MeasureSpec("handling[].count", "项", "sum", axis="当前待办", cues=("分类",),
                        share_total="total"),
            MeasureSpec("oa_total", "项", axis="OA 同步快照"),
        ), fields=("handling[].label", "due.today[].id", "due.overdue[].id", "oa_sync"),
        notes="OA 同步数不能替代 OA 实源，两个来源不直接相加。",
    ),
    CapabilitySemantics(
        "work.list_sent", (TermAlias("我交办", ("我派发",)),), _NOW,
        measures=tuple(MeasureSpec(key, "项") for key in ("active", "overdue", "due_today")),
        fields=("items[].title", "items[].due_at", "active", "overdue", "due_today"),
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
), display_name="工作台")
