"""Read-only HTTP adapter for the staff medical-exam (/api/ai/*) API."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from app.config import TijianSettings
from app.infra.adapters.http_log_filter import filter_transport_logs, private_transport_logs
from app.ports.auth import Principal
from app.ports.desk_tijian import (
    DeskTijianStatus,
    TijianAgeGroupItem,
    TijianBreakdownItem,
    TijianDailyItem,
    TijianDepartmentCount,
    TijianEventDetail,
    TijianEventDetailResult,
    TijianEventItem,
    TijianEventsResult,
    TijianEventStatus,
    TijianEventSummary,
    TijianGender,
    TijianGenderStats,
    TijianInstitutionItem,
    TijianRegistrationItem,
    TijianRegistrationsResult,
    TijianStatsInstitutionItem,
    TijianStatsResult,
    TijianTotals,
)

_LOG = logging.getLogger("uvicorn.error.desk_tijian")
_HTTP_ERRORS: dict[int, tuple[DeskTijianStatus, str]] = {
    400: ("protocol_error", "体检接口请求参数无效"),
    401: ("permission_denied", "体检系统拒绝访问，请核对接口认证配置"),
    404: ("not_found", "未找到指定的体检活动"),
    429: ("rate_limited", "体检系统接口触发限流，请稍后重试"),
    503: ("not_configured", "体检系统尚未启用外部 AI 接口"),
}


def _synced_now() -> str:
    return datetime.now(UTC).isoformat()


def _event_summary_fields(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": raw["id"],
        "title": raw["title"],
        "status": raw["status"],
        "phase": raw["phase"],
        "start_at": raw["startAt"],
        "end_at": raw["endAt"],
    }


def _event_detail_fields(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        **_event_summary_fields(raw),
        "description": raw["description"],
        "created_at": raw["createdAt"],
        "updated_at": raw["updatedAt"],
    }


def _parse_event_item(raw: dict[str, Any]) -> TijianEventItem:
    return TijianEventItem(
        **_event_detail_fields(raw),
        institution_count=raw["institutionCount"],
        quota_total=raw["quotaTotal"],
        registration_count=raw["registrationCount"],
        remaining_total=raw["remainingTotal"],
    )


def _parse_institution(raw: dict[str, Any]) -> TijianInstitutionItem:
    return TijianInstitutionItem(
        id=raw["id"],
        name=raw["name"],
        address=raw["address"],
        note=raw["note"],
        quota=raw["quota"],
        sort=raw["sort"],
        count=raw["count"],
        remaining=raw["remaining"],
    )


def _parse_registration(raw: dict[str, Any]) -> TijianRegistrationItem:
    return TijianRegistrationItem(
        id=raw["id"],
        event_id=raw["eventId"],
        name=raw["name"],
        gender=raw["gender"],
        age=raw["age"],
        id_card_masked=raw["idCardMasked"],
        phone=raw["phone"],
        department_id=raw["departmentId"],
        department_name=raw["departmentName"],
        institution_id=raw["institutionId"],
        institution_name=raw["institutionName"],
        source=raw["source"],
        created_at=raw["createdAt"],
        updated_at=raw["updatedAt"],
    )


def _rows(payload: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = payload[key]
    if not isinstance(value, list):
        raise ValueError("expected array")
    return value


class DeskTijianReader:
    """Async read-only client over the configured medical-exam /api/ai/* service."""

    def __init__(
        self,
        *,
        settings: TijianSettings,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        filter_transport_logs()
        self._base_url = settings.base_url.rstrip("/")
        self._token = settings.ai_token
        self._timeout = settings.timeout_seconds
        self._owns_client = client is None
        self._client = client

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def _get_json(
        self,
        op: str,
        path: str,
        params: dict[str, str | int | None] | None = None,
    ) -> tuple[DeskTijianStatus, dict[str, Any] | None, str | None]:
        started = time.monotonic()
        headers = {
            "Authorization": f"Bearer {self._token.get_secret_value()}",
            "Accept": "application/json",
        }
        query = {
            key: value.strip() if isinstance(value, str) else value
            for key, value in (params or {}).items()
        }
        try:
            with private_transport_logs():
                response = await self._http().get(
                    path,
                    params={key: value for key, value in query.items() if value not in (None, "")},
                    headers=headers,
                )
        except httpx.TimeoutException:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            _LOG.warning("op=%s status=timeout elapsed_ms=%d", op, elapsed_ms)
            return "timeout", None, "体检系统接口响应超时，请稍后重试"
        except httpx.HTTPError:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            _LOG.warning("op=%s status=upstream_error elapsed_ms=%d", op, elapsed_ms)
            return "upstream_error", None, "暂时无法连接体检系统，请稍后重试"

        elapsed_ms = int((time.monotonic() - started) * 1000)
        code = response.status_code
        if code == 200:
            try:
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError("expected object")
            except ValueError:
                _LOG.warning(
                    "op=%s status=protocol_error http_status=200 elapsed_ms=%d",
                    op, elapsed_ms,
                )
                return "protocol_error", None, "体检系统返回格式异常"
            _LOG.info("op=%s http_status=200 elapsed_ms=%d", op, elapsed_ms)
            return "ok", payload, None

        status, message = _HTTP_ERRORS.get(code, ("upstream_error", "体检系统暂不可用，请稍后重试"))
        _LOG.warning("op=%s status=%s http_status=%d elapsed_ms=%d", op, status, code, elapsed_ms)
        return status, None, message

    async def list_events(
        self,
        principal: Principal,
        *,
        status: TijianEventStatus | None = None,
    ) -> TijianEventsResult:
        del principal
        res_status, payload, message = await self._get_json(
            "list_events", "/api/ai/events", {"status": status},
        )
        if payload is None:
            return TijianEventsResult(
                status=res_status, portal_url=self._base_url, message=message,
            )
        try:
            return TijianEventsResult(
                status="ok",
                items=[_parse_event_item(item) for item in _rows(payload, "items")],
                now=payload["now"],
                portal_url=self._base_url,
                synced_at=_synced_now(),
            )
        except (KeyError, TypeError, ValueError):
            _LOG.warning("op=list_events status=protocol_error reason=schema")
            return TijianEventsResult(
                status="protocol_error",
                portal_url=self._base_url,
                message="体检活动列表返回格式异常",
            )

    async def _fetch_event_detail(self, op: str, path: str) -> TijianEventDetailResult:
        res_status, payload, message = await self._get_json(op, path)
        if payload is None:
            return TijianEventDetailResult(
                status=res_status, portal_url=self._base_url, message=message,
            )
        try:
            raw_event = payload["event"]
            event = (
                None if raw_event is None else TijianEventDetail(**_event_detail_fields(raw_event))
            )
            return TijianEventDetailResult(
                status="ok",
                event=event,
                institutions=[_parse_institution(item) for item in _rows(payload, "institutions")],
                now=payload["now"],
                portal_url=self._base_url,
                synced_at=_synced_now(),
            )
        except (KeyError, TypeError, ValueError):
            _LOG.warning("op=%s status=protocol_error reason=schema", op)
            return TijianEventDetailResult(
                status="protocol_error",
                portal_url=self._base_url,
                message="体检活动详情返回格式异常",
            )

    async def get_current_event(self, principal: Principal) -> TijianEventDetailResult:
        del principal
        return await self._fetch_event_detail("get_current_event", "/api/ai/events/current")

    async def get_event(
        self,
        principal: Principal,
        event_id: int,
    ) -> TijianEventDetailResult:
        del principal
        return await self._fetch_event_detail("get_event", f"/api/ai/events/{event_id}")

    async def get_stats(
        self,
        principal: Principal,
        *,
        event_id: int | None = None,
    ) -> TijianStatsResult:
        del principal
        res_status, payload, message = await self._get_json(
            "get_stats", "/api/ai/stats", {"eventId": event_id},
        )
        if payload is None:
            return TijianStatsResult(
                status=res_status, portal_url=self._base_url, message=message,
            )
        try:
            now = payload["now"]
            raw_event = payload["event"]
            if raw_event is None:
                return TijianStatsResult(
                    status="ok",
                    event=None,
                    now=now,
                    portal_url=self._base_url,
                    synced_at=_synced_now(),
                )
            event = TijianEventSummary(**_event_summary_fields(raw_event))
            raw_totals = payload["totals"]
            totals = TijianTotals(
                registrations=raw_totals["registrations"],
                quota=raw_totals["quota"],
                remaining=raw_totals["remaining"],
                today=raw_totals["today"],
            )
            institutions = [
                TijianStatsInstitutionItem(
                    id=item["id"],
                    name=item["name"],
                    quota=item["quota"],
                    count=item["count"],
                    remaining=item["remaining"],
                )
                for item in _rows(payload, "institutions")
            ]
            departments = [
                TijianDepartmentCount(name=item["name"], count=item["count"])
                for item in _rows(payload, "departments")
            ]
            raw_gender = payload["gender"]
            gender = TijianGenderStats(male=raw_gender["male"], female=raw_gender["female"])
            age_groups = [
                TijianAgeGroupItem(label=item["label"], count=item["count"])
                for item in _rows(payload, "ageGroups")
            ]
            daily = [
                TijianDailyItem(date=item["date"], count=item["count"])
                for item in _rows(payload, "daily")
            ]
            breakdown = [
                TijianBreakdownItem(
                    institution_id=item["institutionId"],
                    institution_name=item["institutionName"],
                    department_name=item["departmentName"],
                    gender=item["gender"],
                    count=item["count"],
                )
                for item in _rows(payload, "breakdown")
            ]
            return TijianStatsResult(
                status="ok",
                event=event,
                totals=totals,
                institutions=institutions,
                departments=departments,
                gender=gender,
                age_groups=age_groups,
                daily=daily,
                breakdown=breakdown,
                now=now,
                portal_url=self._base_url,
                synced_at=_synced_now(),
            )
        except (KeyError, TypeError, ValueError):
            _LOG.warning("op=get_stats status=protocol_error reason=schema")
            return TijianStatsResult(
                status="protocol_error",
                portal_url=self._base_url,
                message="体检统计汇总返回格式异常",
            )

    async def list_registrations(
        self,
        principal: Principal,
        *,
        event_id: int | None = None,
        institution_id: int | None = None,
        institution_name: str | None = None,
        department_name: str | None = None,
        gender: TijianGender | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> TijianRegistrationsResult:
        del principal
        res_status, payload, message = await self._get_json(
            "list_registrations", "/api/ai/registrations",
            {
                "eventId": event_id,
                "institutionId": institution_id,
                "institutionName": institution_name,
                "departmentName": department_name,
                "gender": gender,
                "keyword": keyword,
                "page": page,
                "pageSize": page_size,
            },
        )
        if payload is None:
            return TijianRegistrationsResult(
                status=res_status, page=page, page_size=page_size, message=message,
            )
        try:
            raw_event = payload["event"]
            event = None if raw_event is None else TijianEventSummary(
                **_event_summary_fields(raw_event),
            )
            return TijianRegistrationsResult(
                status="ok",
                event=event,
                total=payload["total"],
                page=payload["page"],
                page_size=payload["pageSize"],
                items=[_parse_registration(item) for item in _rows(payload, "items")],
                synced_at=_synced_now(),
            )
        except (KeyError, TypeError, ValueError):
            _LOG.warning("op=list_registrations status=protocol_error reason=schema")
            return TijianRegistrationsResult(
                status="protocol_error",
                page=page,
                page_size=page_size,
                message="体检报名名单返回格式异常",
            )
