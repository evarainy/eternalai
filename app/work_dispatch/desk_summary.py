"""Shared workbench aggregates over the regular authorized work-object lists."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from app.chat_sources import SourceCoverage, SourceReadView

if TYPE_CHECKING:
    from app.api.v1.work_objects import WorkObjectListResponse, WorkObjectService, WorkObjectView
    from app.ports.auth import Principal

_BUSINESS_ZONE = ZoneInfo("Asia/Shanghai")
_ACTIONS = {
    "ai_draft": "让 AI 先写",
    "self_serve": "我自己办",
    "go_source_system": "去 OA 办",
    "view_only": "先看看",
}


def _work_row(item: WorkObjectView) -> dict[str, Any]:
    title = item.title if item.state_authority == "internal" else item.source_title
    return {
        "id": item.work_object_id,
        "title": title or "未命名事项",
        "due_at": item.due_at.isoformat() if item.due_at else None,
        "source": "work" if item.state_authority == "internal" else "oa_snapshot",
        "handling_action": item.handling_action,
    }


def _coverage(response: WorkObjectListResponse) -> SourceCoverage:
    count = len(response.items)
    return SourceCoverage(
        total=None if response.limit_exceeded else count,
        returned_count=count,
        has_more=response.limit_exceeded,
        has_more_basis="work_store_limit",
        truncated=response.limit_exceeded,
    )


async def query_desk_work(
    service: WorkObjectService,
    principal: Principal,
    operation: str,
    now: datetime,
    cursor: str | None = None,
) -> SourceReadView:
    local = now.astimezone(_BUSINESS_ZONE)
    today = local.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow, day_after = today + timedelta(days=1), today + timedelta(days=2)
    scope: dict[str, Any] = {"kind": "self", "business_date": today.date().isoformat()}
    if operation == "list_series":
        assert service.series is not None
        series = await service.series.list(principal, cursor=cursor)
        rows = [
            {
                **item.model_dump(
                    mode="json", include={"series_id", "enabled", "next_due_at", "timezone"}
                ),
                "title": item.template.title,
            }
            for item in series.items
        ]
        return SourceReadView(
            summary=f"当前页有 {len(rows)} 个周期事项",
            data={
                "items": rows,
                **({"next_cursor": series.next_cursor} if series.next_cursor is not None else {}),
            },
            scope=scope,
            coverage=SourceCoverage(
                total=None,
                returned_count=len(rows),
                has_more=series.next_cursor is not None,
                has_more_basis="work_store_cursor",
            ),
        )
    if operation == "list_completed":
        response = await service.list_for_principal(
            principal,
            completion="completed",
            history_from=today - timedelta(days=29),
            history_to=now,
        )
        items = [item for item in response.items if item.state_authority == "internal"]
        items.sort(key=lambda item: item.completed_at or today, reverse=True)
        with_due = sum(item.due_at is not None and item.completed_at is not None for item in items)
        on_time = sum(
            item.due_at is not None
            and item.completed_at is not None
            and item.completed_at <= item.due_at
            for item in items
        )
        rows = [
            {
                **_work_row(item),
                "completed_at": item.completed_at.isoformat() if item.completed_at else None,
            }
            for item in items[:30]
        ]
        summary = (
            f"本人近三十天已取内部办结 {len(items)} 件，"
            f"有截止时间的 {with_due} 件中按期 {on_time} 件"
        )
        if rows:
            summary += "\n" + "\n".join(f"· {row['title']}" for row in rows[:8])
        if len(rows) > 8:
            summary += f"\n其余已展示的 {len(rows) - 8} 件见本来源列表。"
        truncated = response.limit_exceeded or len(rows) < len(items)
        if truncated:
            summary += (
                "\n已达到来源读取上限，计数与范围尚未核全。"
                if response.limit_exceeded else f"\n本次列表展示最新 {len(rows)} 件。"
            ) + "可在原工作事项的已办结列表查看其余事项。"
        return SourceReadView(
            summary=summary,
            data={"items": rows, "completed": len(items), "with_due": with_due, "on_time": on_time},
            scope={
                **scope, "window_days": 30, "source": "internal",
                "from": (today - timedelta(days=29)).isoformat(), "to": local.isoformat(),
            },
            read_at=now.isoformat(),
            coverage=SourceCoverage(
                total=None if response.limit_exceeded else len(items),
                returned_count=len(rows), has_more=truncated, truncated=truncated,
                has_more_basis="work_store_limit" if response.limit_exceeded else "display_limit",
            ),
        )
    if operation == "list_sent":
        response = await service.list_for_principal(
            principal, completion="active", queue="mine_sent"
        )
        sent = [item for item in response.items if item.state_authority == "internal"]
        sent.sort(key=lambda item: (item.due_at is None, item.due_at or now))
        rows = [
            {
                **_work_row(item),
                "completed": sum(relation.status == "submitted" for relation in item.relations),
                "assigned": len(item.relations),
                "status": item.status,
                "is_overdue": item.due_at is not None and item.due_at < now,
            }
            for item in sent
        ]
        overdue = sum(item.due_at is not None and item.due_at < now for item in sent)
        due_today = sum(item.due_at is not None and now <= item.due_at < tomorrow for item in sent)
        return SourceReadView(
            summary=(
                f"已取本人交办未办结 {len(rows)} 件，"
                f"已超期 {overdue} 件，今日尚未到期 {due_today} 件"
            ),
            data={"items": rows, "active": len(rows), "overdue": overdue, "due_today": due_today},
            scope=scope,
            read_at=now.isoformat(),
            coverage=_coverage(response),
        )
    response = await service.list_for_principal(
        principal, completion="active", include_desk_oa=True,
    )
    oa = response.desk_oa
    dated = sorted(
        ((item.due_at, item) for item in response.items if item.due_at is not None),
        key=lambda pair: pair[0],
    )
    groups: dict[str, list[dict[str, Any]]] = {"overdue": [], "today": [], "tomorrow": []}
    daily_counts = [0] * 7
    for due, item in dated:
        if due < day_after:
            key = "overdue" if due < now else "today" if due < tomorrow else "tomorrow"
            groups[key].append(_work_row(item))
        offset = (due.astimezone(_BUSINESS_ZONE).date() - today.date()).days
        if 0 <= offset < 7:
            daily_counts[offset] += 1
    week = [
        {"date": (today + timedelta(days=offset)).date().isoformat(), "count": count}
        for offset, count in enumerate(daily_counts)
    ]
    counts = Counter(item.handling_action for item in response.items)
    return SourceReadView(
        summary=(
            f"已取待办 {len(response.items)} 件，超期 {len(groups['overdue'])} 件，"
            f"今日尚未到期 {len(groups['today'])} 件，明日 {len(groups['tomorrow'])} 件"
        ),
        data={
            "due": groups,
            "week": week,
            "without_due": len(response.items) - len(dated),
            "handling": [
                {"action": action, "label": _ACTIONS[action], "count": count}
                for action, count in counts.most_common()
            ],
            "oa_sync": response.oa_sync.model_dump(mode="json", exclude={"last_error"}),
            "oa_total": oa.total if oa is not None else None,
            "oa_recent": [item.model_dump() for item in oa.recent] if oa is not None else [],
        },
        scope=scope,
        read_at=now.isoformat(),
        coverage=_coverage(response),
    )
