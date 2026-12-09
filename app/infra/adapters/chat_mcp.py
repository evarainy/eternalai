"""Owner-scoped MCP readiness and existing governed operation status for Chat."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.chat_sources import SourceAction, SourceCoverage, SourceReadView
from app.infra.adapters.chat_reads import AdditionalRead, SourceReadUnavailable
from app.mcp.models import McpFailure
from app.ports.auth import Principal

if TYPE_CHECKING:
    from app.api.v1.mcp import McpApiService


class McpChatReads:
    def __init__(self, service: McpApiService) -> None:
        self.service = service

    def handlers(self) -> dict[str, AdditionalRead]:
        return {
            "mcp_status.connections": self.connections,
            "mcp_status.operations": self.operations,
        }

    async def connections(
        self,
        principal: Principal,
        _: dict[str, Any],
        __: dict[str, Any],
    ) -> SourceReadView:
        tenant_id, user_id = principal.org_ctx.tenant_id, principal.ai_user_id
        configs = {
            profile.service_config_id: profile
            for profile in self.service.oauth.configs.values()
            if profile.tenant_id == tenant_id
        }
        rows = await self.service.oauth.store.list_connections(tenant_id=tenant_id, user_id=user_id)
        items = [
            {
                "service_config_id": row.service_config_id,
                "service_name": profile.display_name,
                "state": row.state,
                "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            }
            for row in rows
            if (profile := configs.get(row.service_config_id)) is not None and profile.enabled
        ]
        return SourceReadView(
            summary=(
                f"当前环境装配 {len(configs)} 个业务 MCP 服务，本人有 {len(items)} 条连接状态"
                if configs
                else "当前环境暂未装配业务 MCP 服务。"
            ),
            data={
                "items": items,
                "services": [
                    {
                        "service_config_id": p.service_config_id,
                        "name": p.display_name,
                        "enabled": p.enabled,
                    }
                    for p in configs.values()
                ],
            },
            scope={"kind": "self"},
            actions=[
                SourceAction(
                    kind="open_source", label="打开业务连接入口", destination="mcp_connections"
                )
            ],
        )

    async def operations(
        self,
        principal: Principal,
        args: dict[str, Any],
        _: dict[str, Any],
    ) -> SourceReadView:
        tenant_id, user_id = principal.org_ctx.tenant_id, principal.ai_user_id
        configs = tuple(
            config.service_config_id
            for config in self.service.oauth.configs.values()
            if config.enabled and config.tenant_id == tenant_id
        )
        if not configs:
            raise SourceReadUnavailable(
                "not_configured",
                code="mcp_service_unavailable",
                summary="当前环境没有已启用的业务 MCP 服务可查询。",
            )
        store = self.service.operations.store
        operation_id = args.get("operation_id")
        if operation_id is not None:
            record = await store.load(operation_id, user_id=user_id, tenant_id=tenant_id)
            records = (
                [record]
                if record is not None and record.context.service_config_id in configs
                else []
            )
        else:
            records = await store.list_owned(
                tenant_id=tenant_id,
                user_id=user_id,
                service_config_ids=configs,
            )
        items: list[dict[str, Any]] = []
        actions: list[SourceAction] = []
        for op in records[:15]:
            try:
                view = await self.service.status_view(op)
            except McpFailure as error:
                if operation_id is not None:
                    raise SourceReadUnavailable(
                        "permission_denied",
                        code=error.code,
                        summary="本人当前授权下无法读取这条操作。",
                    ) from None
                continue
            items.append(
                view.model_dump(
                    mode="json",
                    include={
                        "operation_id",
                        "service_config_id",
                        "service_name",
                        "state",
                        "action",
                        "expires_at",
                        "recovery_action",
                    },
                )
            )
            if operation_id is not None:
                actions.append(
                    SourceAction(
                        kind="open_source",
                        label="打开原操作记录",
                        destination="mcp_operation",
                        resource_id=view.operation_id,
                    )
                )
        if operation_id is not None and not items:
            raise SourceReadUnavailable(
                "permission_denied",
                code="mcp_operation_unavailable",
                summary="本人当前授权下没有这条可读取的操作。",
            )
        return SourceReadView(
            summary=f"本次返回 {len(items)} 条本人可见业务操作",
            data={"items": items},
            scope={"kind": "self"},
            actions=actions,
            coverage=SourceCoverage(
                returned_count=len(items),
                has_more=None if len(records) > 15 else False,
                truncated=len(records) > 15,
                has_more_basis="bounded_operation_list",
            ),
        )
