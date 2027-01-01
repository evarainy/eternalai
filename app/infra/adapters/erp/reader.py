"""MySQL ERP reader shared by the authenticated workbench and Chat."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime
from threading import Lock
from time import monotonic
from typing import Any, TypeVar
from zoneinfo import ZoneInfo

import httpx
import pymysql
from pydantic import BaseModel
from pymysql.cursors import DictCursor

from app.chat_sources import chat_read_request
from app.config import ErpSettings
from app.evidence.attempt import evidence_attempt
from app.infra.adapters.erp.people import PeopleQueries
from app.infra.adapters.erp.production import (
    VALID_STOCK,
    ProductionQueries,
    Span,
    Sql,
    change,
    page_items,
    stamp,
)
from app.infra.adapters.http_log_filter import filter_transport_logs, private_transport_logs
from app.ports.auth import Principal
from app.ports.desk_erp import (
    DeskErpStatus,
    ErpAvatarUnavailable,
    ErpDailyProgressResult,
    ErpDashboardResult,
    ErpDeptsResult,
    ErpDutyMode,
    ErpDutyResult,
    ErpInvalidQuery,
    ErpLineProductsResult,
    ErpLineProgressResult,
    ErpOutputTotalResult,
    ErpPeriodResult,
    ErpScopeMode,
    ErpStaffCountsResult,
    ErpStageSearchResult,
    ErpTargetTier,
    ErpTaskProgressResult,
)

_LOG = logging.getLogger("uvicorn.error.desk_erp")
_CST = ZoneInfo("Asia/Shanghai")
_IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif", "image/bmp"})
Result = TypeVar("Result", bound=BaseModel)


class ErpDatabaseNotFound(RuntimeError):
    pass


class DeskErpReader:
    def __init__(self, *, settings: ErpSettings) -> None:
        filter_transport_logs()
        self._settings = settings
        self._database = settings.database
        self._discovery_lock = Lock()
        self._images = httpx.AsyncClient(
            base_url=settings.image_base_url.rstrip("/") + "/",
            timeout=settings.timeout_seconds,
            follow_redirects=False,
        )

    async def close(self) -> None:
        await self._images.aclose()

    def _select_database(self, connection: Any, sql: Sql) -> None:
        with self._discovery_lock:
            if self._database is None:
                rows = sql.rows(
                    """
                    SELECT TABLE_SCHEMA FROM information_schema.TABLES
                    WHERE TABLE_NAME = 'stockin4' AND TABLE_TYPE = 'BASE TABLE'
                        AND TABLE_SCHEMA NOT IN (
                            'information_schema', 'mysql', 'performance_schema', 'sys'
                        )
                    """
                )
                if len(rows) != 1:
                    raise ErpDatabaseNotFound
                self._database = rows[0]["TABLE_SCHEMA"]
                _LOG.info("erp_database_discovery state=ok")
        connection.select_db(self._database)

    def _query(self, work: Callable[[Sql], Result]) -> Result:
        settings = self._settings
        with pymysql.connect(
            host=settings.host, port=settings.port, user=settings.username,
            password=settings.password, database=settings.database, charset="utf8mb4",
            cursorclass=DictCursor, connect_timeout=settings.timeout_seconds,
            read_timeout=settings.timeout_seconds, write_timeout=settings.timeout_seconds,
        ) as connection, connection.cursor() as cursor:
            sql = Sql(cursor)
            if settings.database is None:
                self._select_database(connection, sql)
            cursor.execute("START TRANSACTION READ ONLY")
            return work(sql)

    async def _run(
        self, result_type: type[Result], work: Callable[[Sql], Result], **failure_fields: Any,
    ) -> Result:
        started = monotonic()
        status: DeskErpStatus
        try:
            async with asyncio.timeout(self._settings.timeout_seconds):
                result = await asyncio.to_thread(self._query, work)
        except TimeoutError:
            status = "timeout"
        except pymysql.err.MySQLError as error:
            code = error.args[0] if error.args and isinstance(error.args[0], int) else None
            socket_timeout = (
                code in {2003, 2013} and len(error.args) > 1
                and "timed out" in str(error.args[1]).lower()
            )
            status = "timeout" if code == 3024 or socket_timeout else "upstream_error"
            _LOG.warning(
                "erp_mysql operation=%s state=%s code=%s", result_type.__name__, status, code,
            )
            return result_type(status=status, **failure_fields)
        except ErpDatabaseNotFound:
            status = "upstream_error"
        else:
            _LOG.info(
                "erp_mysql operation=%s state=%s elapsed_ms=%d",
                result_type.__name__, getattr(result, "status"), (monotonic() - started) * 1000,
            )
            return result
        _LOG.warning("erp_mysql operation=%s state=%s", result_type.__name__, status)
        return result_type(status=status, **failure_fields)

    @staticmethod
    def _departments(sql: Sql) -> list[str]:
        rows = sql.rows(
            f"""
            SELECT s.crdanwei AS dept
            FROM (SELECT DISTINCT crdanwei FROM stockin4 WHERE crdanwei <> '') s
            WHERE EXISTS (
                SELECT 1 FROM stockin4 WHERE crdanwei = s.crdanwei AND {VALID_STOCK}
            )
            UNION
            SELECT rwjianqu AS dept FROM cw_renwu WHERE rwdeleted = 0 AND rwjianqu <> ''
            ORDER BY dept
            """,
        )
        return [row["dept"] for row in rows]

    async def _for_dept(
        self, result_type: type[Result], dept: str | None,
        work: Callable[[Sql, str, date, str, list[str]], Result], **fields: Any,
    ) -> Result:
        available: list[str] = []

        def read(sql: Sql) -> Result:
            nonlocal available
            available = self._departments(sql)
            selected = dept if dept is not None else (available[0] if available else "")
            if selected not in available:
                return result_type(
                    status="invalid_dept", dept=selected, message="ERP 无此分公司。", **fields,
                )
            return work(
                sql, selected, datetime.now(_CST).date(), datetime.now(UTC).isoformat(), available,
            )

        result = await self._run(result_type, read, dept=dept or "", **fields)
        request = chat_read_request.get()
        if request and request.erp_departments == () and getattr(result, "status") == "ok":
            # Reuse the same read-only transaction, without changing the response schema.
            request.erp_departments = tuple(available)
        return result

    async def list_depts(self, principal: Principal) -> ErpDeptsResult:
        def read(sql: Sql) -> ErpDeptsResult:
            items = self._departments(sql)
            return ErpDeptsResult(
                status="ok", items=items, default_dept=items[0] if items else None,
            )

        return await self._run(ErpDeptsResult, read)

    async def get_avatar(self, principal: Principal, *, filename: str) -> tuple[bytes, str]:
        try:
            with private_transport_logs():
                response = await self._images.get(filename)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type in _IMAGE_TYPES:
                return response.content, content_type
        except httpx.HTTPError as error:
            _LOG.warning("erp_avatar state=upstream_error type=%s", type(error).__name__)
        raise ErpAvatarUnavailable from None

    async def get_period(
        self, principal: Principal, *, dept: str | None = None, as_of_date: date | None = None,
    ) -> ErpPeriodResult:
        def read(
            sql: Sql, selected: str, today: date, synced: str, _: list[str],
        ) -> ErpPeriodResult:
            production = ProductionQueries(sql, selected, today)
            return ErpPeriodResult(
                status="ok", dept=selected, synced_at=synced,
                data=production.get_period(production.period(as_of_date)),
            )

        return await self._for_dept(ErpPeriodResult, dept, read)

    async def get_task_progress(
        self, principal: Principal, *, dept: str | None = None, as_of_date: date | None = None,
        effective_month: date | None = None,
    ) -> ErpTaskProgressResult:
        def read(
            sql: Sql, selected: str, today: date, synced: str, _: list[str],
        ) -> ErpTaskProgressResult:
            production = ProductionQueries(sql, selected, today)
            return ErpTaskProgressResult(
                status="ok", dept=selected, synced_at=synced,
                data=production.task_progress(production.period(as_of_date, effective_month)),
            )

        return await self._for_dept(ErpTaskProgressResult, dept, read)

    async def get_output_total(
        self, principal: Principal, *, dept: str | None = None, date_from: date | None = None,
        date_to: date | None = None, effective_month: date | None = None,
        line_name: str | None = None, scope: ErpScopeMode = "all_valid",
        compare_date_from: date | None = None, compare_date_to: date | None = None,
        compare_effective_month: date | None = None,
    ) -> ErpOutputTotalResult:
        def read(
            sql: Sql, selected: str, today: date, synced: str, _: list[str],
        ) -> ErpOutputTotalResult:
            production = ProductionQueries(sql, selected, today)
            span, key = production.resolve_span(date_from, date_to, effective_month)
            primary, amount = production.output_segment("查询区间", span, key, line_name, scope)
            compare = None
            diff = rate = None
            if any((compare_date_from, compare_date_to, compare_effective_month)):
                comparison, compare_key = production.resolve_span(
                    compare_date_from, compare_date_to, compare_effective_month,
                )
                compare, base = production.output_segment(
                    "对比区间", comparison, compare_key, line_name, scope,
                )
                diff, rate = round(amount - base, 2), change(amount, base)
            return ErpOutputTotalResult(
                status="ok", dept=selected, primary=primary, compare=compare,
                diff_amount=diff, change_rate=rate, synced_at=synced,
            )

        return await self._for_dept(ErpOutputTotalResult, dept, read)

    async def list_line_products(
        self, principal: Principal, *, dept: str | None = None, line_name: str | None = None,
        date_from: date | None = None, date_to: date | None = None,
        effective_month: date | None = None, product_keyword: str | None = None,
        customer_keyword: str | None = None, scope: ErpScopeMode = "all_valid",
        page: int = 1, page_size: int = 20,
    ) -> ErpLineProductsResult:
        def read(
            sql: Sql, selected: str, today: date, synced: str, _: list[str],
        ) -> ErpLineProductsResult:
            production = ProductionQueries(sql, selected, today)
            span, month = production.resolve_span(date_from, date_to, effective_month)
            items, total, amount = production.line_products(
                span, month, line_name, scope, product_keyword, customer_keyword, page, page_size,
            )
            return ErpLineProductsResult(
                status="ok", dept=selected, date_from=stamp(span.start), date_to=stamp(span.end),
                scope=scope, items=items, line_total_amount=amount, total=total,
                page=page, page_size=page_size, has_more=page * page_size < total, synced_at=synced,
            )

        return await self._for_dept(
            ErpLineProductsResult, dept, read, date_from=stamp(date_from), date_to=stamp(date_to),
            scope=scope, page=page, page_size=page_size,
        )

    async def list_line_progress(
        self, principal: Principal, *, dept: str | None = None,
        effective_month: date | None = None, as_of_date: date | None = None,
        line_name: str | None = None, page: int = 1, page_size: int = 20,
    ) -> ErpLineProgressResult:
        def read(
            sql: Sql, selected: str, today: date, synced: str, _: list[str],
        ) -> ErpLineProgressResult:
            production = ProductionQueries(sql, selected, today)
            period = production.period(as_of_date, effective_month)
            items = production.line_progress(period, line_name)
            selected_items = page_items(items, page, page_size)
            PeopleQueries(sql, selected).line_avatars(selected_items)
            return ErpLineProgressResult(
                status="ok", dept=selected,
                effective_month=stamp(period.month.key) if period.month else None,
                items=selected_items, total=len(items), page=page,
                page_size=page_size, has_more=page * page_size < len(items), synced_at=synced,
            )

        return await self._for_dept(
            ErpLineProgressResult, dept, read, page=page, page_size=page_size,
        )

    async def list_daily_progress(
        self, principal: Principal, *, dept: str | None = None, date_from: date | None = None,
        date_to: date | None = None, planned_only: bool = False,
        target_tier: ErpTargetTier = "strive", only_unmet: bool = False,
        page: int = 1, page_size: int = 20,
    ) -> ErpDailyProgressResult:
        def read(
            sql: Sql, selected: str, today: date, synced: str, _: list[str],
        ) -> ErpDailyProgressResult:
            production = ProductionQueries(sql, selected, today)
            span, _month = production.resolve_span(date_from, date_to)
            items, undetermined = production.daily_progress(
                span, today, planned_only, target_tier, only_unmet,
            )
            return ErpDailyProgressResult(
                status="ok", dept=selected, date_from=span.start.isoformat(),
                date_to=span.end.isoformat(), business_date=today.isoformat(),
                undetermined_days=undetermined,
                items=page_items(items, page, page_size), total=len(items), page=page,
                page_size=page_size, has_more=page * page_size < len(items), synced_at=synced,
            )

        today = datetime.now(_CST).date()
        return await self._for_dept(
            ErpDailyProgressResult, dept, read,
            date_from=(date_from or date_to or today).isoformat(),
            date_to=(date_to or date_from or today).isoformat(), page=page, page_size=page_size,
        )

    async def search_stage_targets(
        self, principal: Principal, *, dept: str | None = None, keyword: str | None = None,
        date_from: date | None = None, date_to: date | None = None, target_id: int | None = None,
        measure_days: int = 7, page: int = 1, page_size: int = 10,
    ) -> ErpStageSearchResult:
        if date_from is not None and date_to is not None and date_from > date_to:
            raise ErpInvalidQuery("ERP 查询起始日期须早于或等于结束日期。")

        attempt = evidence_attempt.get()
        strict_day = attempt is not None and attempt.strict_single_day

        def read(
            sql: Sql, selected: str, today: date, synced: str, _: list[str],
        ) -> ErpStageSearchResult:
            people = PeopleQueries(sql, selected)
            items, total = people.stages(
                keyword=keyword, date_from=date_from, date_to=date_to, target_id=target_id,
                measure_days=measure_days, page=page, page_size=page_size, as_of=today,
            )
            return ErpStageSearchResult(
                status="ok", dept=selected,
                active_customer_initials="" if strict_day else people.customer_initials(today),
                items=items, total=total, page=page, page_size=page_size,
                has_more=page * page_size < total, synced_at=synced,
            )

        return await self._for_dept(
            ErpStageSearchResult, dept, read, page=page, page_size=page_size,
        )

    async def get_duty(
        self, principal: Principal, *, dept: str | None = None, target_date: date | None = None,
        mode: ErpDutyMode = "yesterday_fallback",
    ) -> ErpDutyResult:
        def read(sql: Sql, selected: str, today: date, synced: str, _: list[str]) -> ErpDutyResult:
            leader, deputy = PeopleQueries(sql, selected).duty(target_date or today, mode)
            return ErpDutyResult(
                status="ok", dept=selected, duty_leader=leader, labor_deputy=deputy,
                synced_at=synced,
            )

        return await self._for_dept(ErpDutyResult, dept, read)

    async def get_staff_counts(
        self, principal: Principal, *, dept: str | None = None,
    ) -> ErpStaffCountsResult:
        def read(
            sql: Sql, selected: str, _today: date, synced: str, _: list[str],
        ) -> ErpStaffCountsResult:
            return PeopleQueries(sql, selected).staff_counts(synced)

        return await self._for_dept(ErpStaffCountsResult, dept, read)

    async def get_dashboard(
        self, principal: Principal, *, dept: str | None = None, as_of_date: date | None = None,
    ) -> ErpDashboardResult:
        def read(
            sql: Sql, selected: str, today: date, synced: str, available: list[str],
        ) -> ErpDashboardResult:
            production = ProductionQueries(sql, selected, today)
            people = PeopleQueries(sql, selected)
            period = production.period(as_of_date)
            stock = production.stock_days(period)
            lines = production.line_progress(period, None)
            people.line_avatars(lines)
            for line in lines:
                for item in line.products:
                    item.customer_short = item.customer_short.strip()[:1]
            daily_span = Span(
                date.fromordinal(max(1, period.day.toordinal() - 6)), period.day,
            )
            daily, _ = production.daily_progress(daily_span, today, False, "strive", False)
            stages, _ = people.stages(
                keyword=None, date_from=None, date_to=None, target_id=None,
                measure_days=7, page=1, page_size=10, as_of=period.day,
            )
            leader, deputy = people.duty(period.day, "yesterday_fallback")
            return ErpDashboardResult(
                status="ok", dept=selected, available_depts=available, synced_at=synced,
                period=production.period_data(period, stock),
                task_progress=production.task_progress(period, stock),
                lines=lines, daily_progress=daily, stage_targets=stages,
                active_customer_initials=people.customer_initials(period.day),
                duty_leader=leader, labor_deputy=deputy, staff_counts=people.staff_counts(synced),
            )

        return await self._for_dept(ErpDashboardResult, dept, read)
