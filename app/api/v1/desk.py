"""Authenticated workbench endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response

from app.api.v1.auth import PrincipalDependency
from app.ports.auth import Principal
from app.ports.desk import DeskOAReaderPort, OAPendingDocumentsResult, OASystemMessagesResult

DESK_RESPONSE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def make_router(
    desk_oa: DeskOAReaderPort | None, require_principal: PrincipalDependency,
) -> APIRouter:
    router = APIRouter()

    @router.get("/oa/pending-documents")
    async def pending_documents(
        response: Response,
        principal: Principal = Depends(require_principal),
        page: int = Query(1, ge=1, le=500),
    ) -> OAPendingDocumentsResult:
        response.headers.update(DESK_RESPONSE_HEADERS)
        if desk_oa is None:
            return OAPendingDocumentsResult(
                status="not_configured", page=page, message="OA 读取未配置。",
            )
        return await desk_oa.list_pending_documents(principal, page=page)

    @router.get("/oa/system-messages")
    async def system_messages(
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> OASystemMessagesResult:
        response.headers.update(DESK_RESPONSE_HEADERS)
        if desk_oa is None:
            return OASystemMessagesResult(status="not_configured", message="OA 读取未配置。")
        return await desk_oa.list_system_messages_first_page(principal)

    return router
