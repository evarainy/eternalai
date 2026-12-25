"""Local OA reads and discovery-only hints for Gateway-managed OA tools."""

from app.semantics.contracts import (
    CapabilitySemantics,
    DomainPack,
    MeasureSpec,
    TermAlias,
    TimeAxisRule,
)

OA = DomainPack("oa", (
    CapabilitySemantics(
        "oa.list_pending_documents", (TermAlias("待阅公文", ("OA待阅",)),),
        TimeAxisRule("当前待阅", observed=("items[].drafted_at",)),
        measures=(MeasureSpec("items[]", "份", "count"),),
        filters=("page",), fields=("items[].title", "items[].drafter"),
        list_fields=("title", "drafter"),
    ),
), discovery_terms=(
    ("oa.list_pending_workflows", TermAlias("OA待办", ("待办流程", "待办事宜"))),
    ("oa.list_system_messages", TermAlias("系统消息")),
), display_name="OA",
    domain_pattern="oa|公文|系统消息",
    generic_pattern="公文",
)
