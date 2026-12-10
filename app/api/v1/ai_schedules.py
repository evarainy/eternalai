"""Authenticated endpoints for personal scheduled checks."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel

from app.api.v1.csrf import PrincipalDependency
from app.ports.ai_schedules import (
    AIScheduleError,
    AIScheduleList,
    AIScheduleOptionsResponse,
    AIScheduleRunList,
    AIScheduleRunView,
    AIScheduleToggle,
    AIScheduleView,
    AIScheduleWriteRequest,
)
from app.ports.auth import Principal

if TYPE_CHECKING:
    from app.ai_schedules.service import AIScheduleService

_NO_STORE = {"Cache-Control": "no-store"}
_HTTP_ERRORS = {
    401: ("authentication_required", "请先登录。"),
    403: ("csrf_validation_failed", "CSRF validation failed."),
    422: ("ai_schedule_request_invalid", "请检查巡检请求参数。"),
}


class _ErrorDetail(BaseModel):
    code: str
    message: str


class _ErrorResponse(BaseModel):
    detail: _ErrorDetail


def _error_response(error: AIScheduleError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code, headers=_NO_STORE,
        content={"detail": {"code": error.code, "message": error.message}},
    )


class _AIScheduleRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await original(request)
            except RequestValidationError:
                return _error_response(AIScheduleError(
                    "ai_schedule_request_invalid", 422, "请检查巡检请求参数。",
                ))
            except AIScheduleError as error:
                return _error_response(error)
            except HTTPException as error:
                code, message = _HTTP_ERRORS.get(
                    error.status_code, ("ai_schedule_request_failed", "巡检请求未完成。"),
                )
                return _error_response(AIScheduleError(code, error.status_code, message))
            response.headers.update(_NO_STORE)
            return response

        return handle


def make_ai_schedules_router(
    service: AIScheduleService | None, require_principal: PrincipalDependency,
) -> APIRouter:
    responses: dict[int | str, dict[str, Any]] = {
        status: {"model": _ErrorResponse} for status in (401, 403, 404, 409, 422, 503)
    }
    router = APIRouter(route_class=_AIScheduleRoute, responses=responses)

    def configured() -> AIScheduleService:
        if service is None:
            raise AIScheduleError("ai_schedule_unavailable", 503, "巡检服务暂不可用。")
        return service

    @router.get("/options")
    async def options(
        principal: Principal = Depends(require_principal),
    ) -> AIScheduleOptionsResponse:
        return await configured().options(principal)

    @router.get("")
    async def list_schedules(principal: Principal = Depends(require_principal)) -> AIScheduleList:
        return AIScheduleList(items=await configured().list_schedules(principal))

    @router.post("", status_code=201)
    async def create(
        body: AIScheduleWriteRequest, principal: Principal = Depends(require_principal),
    ) -> AIScheduleView:
        return await configured().write(principal, body)

    @router.patch("/{schedule_id}")
    async def update(
        schedule_id: UUID, body: AIScheduleWriteRequest,
        principal: Principal = Depends(require_principal),
    ) -> AIScheduleView:
        return await configured().write(principal, body, schedule_id)

    @router.post("/{schedule_id}/toggle")
    async def toggle(
        schedule_id: UUID, body: AIScheduleToggle,
        principal: Principal = Depends(require_principal),
    ) -> AIScheduleView:
        return await configured().toggle(principal, schedule_id, body.enabled)

    @router.delete("/{schedule_id}", status_code=204)
    async def delete(
        schedule_id: UUID, principal: Principal = Depends(require_principal),
    ) -> Response:
        await configured().delete(principal, schedule_id)
        return Response(status_code=204)

    @router.post("/{schedule_id}/run-now")
    async def run_now(
        schedule_id: UUID, key: Annotated[UUID, Header(alias="Idempotency-Key")],
        principal: Principal = Depends(require_principal),
    ) -> AIScheduleRunView:
        return await configured().run_now(principal, schedule_id, key)

    @router.get("/{schedule_id}/runs")
    async def runs(
        schedule_id: UUID, limit: Annotated[int, Query(ge=1, le=50)] = 20,
        principal: Principal = Depends(require_principal),
    ) -> AIScheduleRunList:
        return AIScheduleRunList(items=await configured().runs(principal, schedule_id, limit))

    @router.get("/notifications")
    async def notifications(principal: Principal = Depends(require_principal)) -> AIScheduleRunList:
        return AIScheduleRunList(items=await configured().notifications(principal))

    @router.post("/runs/{run_id}/ack")
    async def acknowledge(
        run_id: UUID, principal: Principal = Depends(require_principal),
    ) -> AIScheduleRunView:
        return await configured().acknowledge(principal, run_id)

    return router
