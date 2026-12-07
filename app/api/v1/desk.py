"""Authenticated workbench endpoints."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from app.api.v1.auth import PrincipalDependency
from app.ports.auth import Principal
from app.ports.desk import (
    DeskOAReaderPort,
    DeskZhywReaderPort,
    OAPendingDocumentsResult,
    OASystemMessagesResult,
    ZhywInmateListResult,
    ZhywMetricKey,
    ZhywSummaryResult,
    ZhywTodosResult,
)

DESK_RESPONSE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class ZhywInmateSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    q: str = Field(min_length=1, max_length=64, repr=False)
    page: int = Field(1, ge=1, le=200)


class ZhywDrilldownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric_key: ZhywMetricKey
    page: int = Field(1, ge=1, le=200)
    page_size: int = Field(20, ge=1, le=100)


class _ZhywSearchRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                return await original(request)
            except RequestValidationError:
                # FastAPI's default 422 includes request input and arbitrary extra field names.
                raise HTTPException(status_code=422, detail="Invalid search request.") from None

        return handler


def make_router(
    desk_oa: DeskOAReaderPort | None, require_principal: PrincipalDependency,
    desk_zhyw: DeskZhywReaderPort | None = None,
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

    @router.get("/zhyw/summary")
    async def zhyw_summary(
        principal: Principal = Depends(require_principal),
    ) -> ZhywSummaryResult:
        if desk_zhyw is None:
            return ZhywSummaryResult(status="not_configured")
        return await desk_zhyw.get_summary(principal)

    @router.get("/zhyw/todos")
    async def zhyw_todos(
        principal: Principal = Depends(require_principal),
        page: int = Query(1, ge=1, le=200),
        page_size: int = Query(20, ge=1, le=100),
    ) -> ZhywTodosResult:
        if desk_zhyw is None:
            return ZhywTodosResult(status="not_configured", page=page, page_size=page_size)
        return await desk_zhyw.list_todos(principal, page=page, page_size=page_size)

    search_router = APIRouter(route_class=_ZhywSearchRoute)

    @search_router.post("/zhyw/inmates/search")
    async def zhyw_search(
        payload: ZhywInmateSearchRequest,
        principal: Principal = Depends(require_principal),
    ) -> ZhywInmateListResult:
        query = payload.q.strip()
        if not query:
            raise HTTPException(status_code=422, detail="Invalid search request.")
        if desk_zhyw is None:
            return ZhywInmateListResult(status="not_configured", page=payload.page)
        return await desk_zhyw.search_inmates(principal, query=query, page=payload.page)

    router.include_router(search_router)

    @router.post("/zhyw/drilldown")
    async def zhyw_drilldown(
        payload: ZhywDrilldownRequest,
        principal: Principal = Depends(require_principal),
    ) -> ZhywInmateListResult:
        if desk_zhyw is None:
            return ZhywInmateListResult(
                status="not_configured", page=payload.page, page_size=payload.page_size,
            )
        return await desk_zhyw.drilldown(
            principal, metric_key=payload.metric_key, page=payload.page,
            page_size=payload.page_size,
        )

    return router
