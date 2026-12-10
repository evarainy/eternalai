"""Authenticated workbench endpoints."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from app.api.v1.auth import PrincipalDependency
from app.api.v1.system_entry import system_entry_failure
from app.chat_sources import _TIJIAN_MAX_SAFE_INT, SourceReadView
from app.ports.auth import Principal
from app.ports.desk import (
    DeskOAReaderPort,
    DeskU8ReaderPort,
    DeskZhywReaderPort,
    OAPendingDocumentsResult,
    OASystemMessagesResult,
    U8BudgetResult,
    U8SessionCreateResult,
    ZhywInmateListResult,
    ZhywMetricKey,
    ZhywSummaryResult,
    ZhywTodosResult,
)
from app.ports.desk_erp import (
    ERP_AVATAR_PATTERN,
    ERP_DATE_PATTERN,
    DeskErpReaderPort,
    ErpAvatarUnavailable,
    ErpDashboardResult,
    ErpDeptsResult,
)
from app.ports.desk_memos import (
    DESK_MEMO_CONTENT_MAX_LEN,
    DESK_MEMO_TAG_MAX_LEN,
    DeskMemoItem,
    DeskMemoLimitError,
    DeskMemoStoreError,
    DeskMemoStorePort,
)
from app.ports.desk_menjin import (
    DeskMenjinReaderPort,
    MenjinAccessSearchResult,
    MenjinGatesResult,
    MenjinInPrisonResult,
    MenjinPeriod,
    MenjinSearchRange,
    MenjinStatsResult,
)
from app.ports.desk_tijian import (
    DeskTijianReaderPort,
    TijianEventDetailResult,
    TijianEventsResult,
    TijianEventStatus,
    TijianGender,
    TijianRegistrationsResult,
    TijianStatsResult,
)
from app.ports.desk_zhzx import (
    ZHZX_DATE_PATTERN,
    DeskZhzxReaderPort,
    ZhzxCustodyTrendResult,
    ZhzxSituationResult,
    zhzx_today,
)
from app.ports.system_entry import SystemEntryError, U8CaptchaAnswer
from app.ports.work_object_dispatch import WorkDispatchError

DESK_RESPONSE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_MEMO_LOG = logging.getLogger("uvicorn.error.desk_memos")

_MemoContent = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=DESK_MEMO_CONTENT_MAX_LEN),
]
_MemoTag = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=DESK_MEMO_TAG_MAX_LEN),
]


class DeskMemoListResponse(BaseModel):
    items: list[DeskMemoItem]


class CreateDeskMemoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: _MemoContent
    tag: _MemoTag = ""


class UpdateDeskMemoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: _MemoContent | None = None
    tag: _MemoTag | None = None
    done: bool | None = None

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if self.content is None and self.tag is None and self.done is None:
            raise ValueError("At least one memo field is required.")
        return self


def _memo_not_found() -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={"code": "desk_memo_not_found", "message": "未找到该备忘录。"},
    )


class _DeskMemoRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                response = await original(request)
            except RequestValidationError:
                raise HTTPException(status_code=422, detail="备忘录请求无效。") from None
            except DeskMemoStoreError as exc:
                _MEMO_LOG.warning(
                    "desk_memos op=%s result=unavailable error=%s", self.name, exc,
                )
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "desk_memo_store_unavailable", "message": "备忘录服务暂不可用。",
                    },
                ) from None
            except DeskMemoLimitError:
                _MEMO_LOG.info("desk_memos op=%s result=limit_reached", self.name)
                raise HTTPException(
                    status_code=409,
                    detail={"code": "desk_memo_limit_reached", "message": "备忘录条数已达上限。"},
                ) from None
            if request.method != "GET":
                _MEMO_LOG.info("desk_memos op=%s result=ok", self.name)
            return response

        return handler


class ZhywInmateSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    q: str = Field(min_length=1, max_length=64, repr=False)
    page: int = Field(1, ge=1)


class ZhywDrilldownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric_key: ZhywMetricKey
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=100)


class MenjinAccessSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64),
    ] = Field(repr=False)
    range: MenjinSearchRange = "today"
    gate_id: str | None = Field(default=None, max_length=64)
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=50)


class TijianRegistrationsSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    event_id: int | None = Field(default=None, ge=1, le=_TIJIAN_MAX_SAFE_INT, strict=True)
    institution_id: int | None = Field(default=None, ge=1, le=_TIJIAN_MAX_SAFE_INT, strict=True)
    institution_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1),
    ] | None = None
    department_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1),
    ] | None = None
    gender: TijianGender | None = None
    keyword: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1),
    ] | None = Field(default=None, repr=False)
    page: int = Field(1, ge=1, le=_TIJIAN_MAX_SAFE_INT, strict=True)
    page_size: int = Field(50, ge=1, le=_TIJIAN_MAX_SAFE_INT, strict=True)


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


def _parse_zhzx_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "zhzx_date_invalid"}) from None


def make_router(
    desk_oa: DeskOAReaderPort | None, require_principal: PrincipalDependency,
    desk_zhyw: DeskZhywReaderPort | None = None,
    desk_u8: DeskU8ReaderPort | None = None,
    desk_memos: DeskMemoStorePort | None = None,
    desk_menjin: DeskMenjinReaderPort | None = None,
    desk_work: Callable[[Principal, str, datetime, str | None], Awaitable[SourceReadView]]
    | None = None,
    desk_zhzx: DeskZhzxReaderPort | None = None,
    desk_erp: DeskErpReaderPort | None = None,
    desk_tijian: DeskTijianReaderPort | None = None,
) -> APIRouter:
    router = APIRouter()

    @router.get("/work-summary")
    async def work_summary(
        view: Literal[
            "list_assigned", "list_sent", "list_completed", "list_series"
        ] = "list_assigned",
        cursor: str | None = Query(None, min_length=1, max_length=2048),
        principal: Principal = Depends(require_principal),
    ) -> SourceReadView:
        if desk_work is None:
            raise HTTPException(status_code=503, detail={"code": "source_not_configured"})
        if cursor is not None and view != "list_series":
            raise HTTPException(
                status_code=422, detail={"code": "work_object_series_request_invalid"},
            )
        try:
            return await desk_work(principal, view, datetime.now(UTC), cursor)
        except WorkDispatchError as error:
            status = 422 if error.code == "work_object_series_request_invalid" else 503
            raise HTTPException(status_code=status, detail={"code": error.code}) from None

    @router.get("/oa/pending-documents")
    async def pending_documents(
        principal: Principal = Depends(require_principal),
        page: int = Query(1, ge=1),
    ) -> OAPendingDocumentsResult:
        if desk_oa is None:
            return OAPendingDocumentsResult(
                status="not_configured", page=page, message="OA 读取未配置。",
            )
        return await desk_oa.list_pending_documents(principal, page=page)

    @router.get("/oa/system-messages")
    async def system_messages(
        principal: Principal = Depends(require_principal),
    ) -> OASystemMessagesResult:
        if desk_oa is None:
            return OASystemMessagesResult(status="not_configured", message="OA 读取未配置。")
        return await desk_oa.list_system_messages_first_page(principal)

    @router.get("/u8/budget")
    async def u8_budget(
        principal: Principal = Depends(require_principal),
    ) -> U8BudgetResult:
        if desk_u8 is None:
            return U8BudgetResult(status="not_configured")
        return await desk_u8.get_budget(principal)

    @router.post("/u8/session", openapi_extra={
        "requestBody": {"required": True, "content": {
            "application/json": {"schema": U8CaptchaAnswer.model_json_schema()},
        }},
    })
    async def create_u8_session(
        request: Request, principal: Principal = Depends(require_principal),
    ) -> U8SessionCreateResult:
        try:
            captcha = U8CaptchaAnswer.model_validate_json(await request.body())
        except ValidationError:
            raise system_entry_failure(SystemEntryError("entry_captcha_invalid")) from None
        try:
            if desk_u8 is None:
                raise SystemEntryError("entry_not_configured")
            return await desk_u8.create_session(principal, captcha=captcha)
        except SystemEntryError as exc:
            raise system_entry_failure(exc) from None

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
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100),
    ) -> ZhywTodosResult:
        if desk_zhyw is None:
            return ZhywTodosResult(status="not_configured", page=page, page_size=page_size)
        return await desk_zhyw.list_todos(principal, page=page, page_size=page_size)

    @router.get("/zhzx/situation")
    async def zhzx_situation(
        response: Response,
        date: str | None = Query(None, pattern=ZHZX_DATE_PATTERN),
        principal: Principal = Depends(require_principal),
    ) -> ZhzxSituationResult:
        today = zhzx_today()
        day = _parse_zhzx_date(date) if date is not None else today
        response.headers.update(DESK_RESPONSE_HEADERS)
        if desk_zhzx is None:
            return ZhzxSituationResult(
                status="not_configured", date=day.isoformat(), is_today=day == today,
            )
        return await desk_zhzx.get_situation(principal, target_date=day)

    @router.get("/zhzx/custody-trend")
    async def zhzx_custody_trend(
        response: Response,
        date_from: str = Query(pattern=ZHZX_DATE_PATTERN),
        date_to: str = Query(pattern=ZHZX_DATE_PATTERN),
        unit: str | None = Query(None, min_length=1, max_length=300),
        principal: Principal = Depends(require_principal),
    ) -> ZhzxCustodyTrendResult:
        start, end = _parse_zhzx_date(date_from), _parse_zhzx_date(date_to)
        if not 0 <= (end - start).days < 31:
            raise HTTPException(status_code=422, detail={"code": "zhzx_date_range_invalid"})
        response.headers.update(DESK_RESPONSE_HEADERS)
        if desk_zhzx is None:
            return ZhzxCustodyTrendResult(
                status="not_configured", date_from=date_from, date_to=date_to, unit=unit,
            )
        return await desk_zhzx.get_custody_trend(
            principal, date_from=start, date_to=end, unit=unit,
        )

    @router.get("/erp/depts")
    async def erp_depts(
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> ErpDeptsResult:
        response.headers.update(DESK_RESPONSE_HEADERS)
        if desk_erp is None:
            return ErpDeptsResult(status="not_configured")
        return await desk_erp.list_depts(principal)

    @router.get("/erp/dashboard")
    async def erp_dashboard(
        response: Response,
        dept: str | None = Query(None, min_length=1, max_length=32),
        target_date: str | None = Query(None, alias="date", pattern=ERP_DATE_PATTERN),
        principal: Principal = Depends(require_principal),
    ) -> ErpDashboardResult:
        try:
            day = date.fromisoformat(target_date) if target_date is not None else None
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "erp_date_invalid"}) from None
        response.headers.update(DESK_RESPONSE_HEADERS)
        if desk_erp is None:
            return ErpDashboardResult(status="not_configured", dept=dept or "")
        return await desk_erp.get_dashboard(principal, dept=dept, as_of_date=day)

    @router.get("/erp/avatar")
    async def erp_avatar(
        file: str = Query(pattern=ERP_AVATAR_PATTERN),
        principal: Principal = Depends(require_principal),
    ) -> Response:
        if file in {".", ".."}:
            raise HTTPException(status_code=422, detail={"code": "erp_avatar_filename_invalid"})
        if desk_erp is None:
            raise HTTPException(status_code=503, detail={"code": "source_not_configured"})
        try:
            content, media_type = await desk_erp.get_avatar(principal, filename=file)
        except ErpAvatarUnavailable:
            raise HTTPException(
                status_code=502, detail={"code": "erp_avatar_unavailable"},
            ) from None
        return Response(
            content=content, media_type=media_type,
            headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
        )

    @router.get("/menjin/gates")
    async def menjin_gates(
        principal: Principal = Depends(require_principal),
    ) -> MenjinGatesResult:
        if desk_menjin is None:
            return MenjinGatesResult(status="not_configured")
        return await desk_menjin.list_gates(principal)

    @router.get("/menjin/stats")
    async def menjin_stats(
        principal: Principal = Depends(require_principal),
        period: MenjinPeriod = "today",
        gate_id: str | None = Query(default=None, max_length=64),
    ) -> MenjinStatsResult:
        if desk_menjin is None:
            return MenjinStatsResult(status="not_configured", period=period, gate_id=gate_id)
        return await desk_menjin.get_stats(principal, period=period, gate_id=gate_id)

    @router.get("/menjin/in-prison")
    async def menjin_in_prison(
        principal: Principal = Depends(require_principal),
        gate_id: str | None = Query(default=None, max_length=64),
    ) -> MenjinInPrisonResult:
        if desk_menjin is None:
            return MenjinInPrisonResult(status="not_configured", gate_id=gate_id)
        return await desk_menjin.get_in_prison(principal, gate_id=gate_id)

    @router.get("/tijian/events")
    async def tijian_events(
        principal: Principal = Depends(require_principal),
        status: TijianEventStatus | None = Query(default=None),
    ) -> TijianEventsResult:
        if desk_tijian is None:
            return TijianEventsResult(status="not_configured")
        return await desk_tijian.list_events(principal, status=status)

    @router.get("/tijian/events/current")
    async def tijian_current_event(
        principal: Principal = Depends(require_principal),
    ) -> TijianEventDetailResult:
        if desk_tijian is None:
            return TijianEventDetailResult(status="not_configured")
        return await desk_tijian.get_current_event(principal)

    @router.get("/tijian/events/{event_id}")
    async def tijian_event_detail(
        event_id: int = Path(ge=1, le=_TIJIAN_MAX_SAFE_INT),
        principal: Principal = Depends(require_principal),
    ) -> TijianEventDetailResult:
        if desk_tijian is None:
            return TijianEventDetailResult(status="not_configured")
        return await desk_tijian.get_event(principal, event_id)

    @router.get("/tijian/stats")
    async def tijian_stats(
        principal: Principal = Depends(require_principal),
        event_id: int | None = Query(default=None, ge=1, le=_TIJIAN_MAX_SAFE_INT),
    ) -> TijianStatsResult:
        if desk_tijian is None:
            return TijianStatsResult(status="not_configured")
        return await desk_tijian.get_stats(principal, event_id=event_id)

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

    @search_router.post("/menjin/access-search")
    async def menjin_access_search(
        payload: MenjinAccessSearchRequest,
        principal: Principal = Depends(require_principal),
    ) -> MenjinAccessSearchResult:
        if desk_menjin is None:
            return MenjinAccessSearchResult(
                status="not_configured", page=payload.page, page_size=payload.page_size,
            )
        return await desk_menjin.search_access(
            principal, name=payload.name, search_range=payload.range, gate_id=payload.gate_id,
            page=payload.page, page_size=payload.page_size,
        )

    @search_router.post("/tijian/registrations/search")
    async def tijian_registrations_search(
        payload: TijianRegistrationsSearchRequest,
        principal: Principal = Depends(require_principal),
    ) -> TijianRegistrationsResult:
        if desk_tijian is None:
            return TijianRegistrationsResult(
                status="not_configured", page=payload.page, page_size=payload.page_size,
            )
        return await desk_tijian.list_registrations(
            principal,
            event_id=payload.event_id,
            institution_id=payload.institution_id,
            institution_name=payload.institution_name,
            department_name=payload.department_name,
            gender=payload.gender,
            keyword=payload.keyword,
            page=payload.page,
            page_size=payload.page_size,
        )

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

    memo_router = APIRouter(route_class=_DeskMemoRoute)

    def memo_store() -> DeskMemoStorePort:
        if desk_memos is None:
            raise DeskMemoStoreError("not_configured")
        return desk_memos

    @memo_router.get("/memos")
    async def list_memos(
        principal: Principal = Depends(require_principal),
    ) -> DeskMemoListResponse:
        return DeskMemoListResponse(items=await memo_store().list_memos(principal))

    @memo_router.post("/memos", status_code=201)
    async def create_memo(
        payload: CreateDeskMemoRequest, principal: Principal = Depends(require_principal),
    ) -> DeskMemoItem:
        return await memo_store().create_memo(principal, content=payload.content, tag=payload.tag)

    @memo_router.patch("/memos/{memo_id}")
    async def update_memo(
        memo_id: UUID,
        payload: UpdateDeskMemoRequest,
        principal: Principal = Depends(require_principal),
    ) -> DeskMemoItem:
        memo = await memo_store().update_memo(
            principal, memo_id, content=payload.content, tag=payload.tag, done=payload.done,
        )
        if memo is None:
            raise _memo_not_found()
        return memo

    @memo_router.delete("/memos/{memo_id}", status_code=204, response_class=Response)
    async def delete_memo(
        memo_id: UUID, principal: Principal = Depends(require_principal),
    ) -> Response:
        if not await memo_store().delete_memo(principal, memo_id):
            raise _memo_not_found()
        return Response(status_code=204)

    router.include_router(memo_router)
    return router
