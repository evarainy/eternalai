"""Adapter over the same authenticated readers used by the workbench."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from time import monotonic
from typing import Any, cast
from zoneinfo import ZoneInfo

from app.chat_sources import (
    _TIJIAN_MAX_SAFE_INT,
    _ZHZX_DAILY_ROW,
    U8_BUDGET_VIEW_FIELDS,
    ZHYW_METRIC_LABELS,
    SourceAction,
    SourceCoverage,
    SourceReadView,
    chat_read_request,
    gate_name_key,
)
from app.evidence.attempt import EvidenceSink
from app.evidence.coverage import FieldObservation
from app.infra.adapters.menjin.desk_menjin import parse_access_timestamp
from app.infra.adapters.zhzx.desk_zhzx import ZhzxReadContext, zhzx_read_context
from app.infra.llm.agentscope_chat import turn_seconds_remaining
from app.ports.adapter import AdapterResult
from app.ports.auth import Principal
from app.ports.desk import (
    DeskOAReaderPort,
    DeskU8ReaderPort,
    DeskZhywReaderPort,
    OAPendingDocumentsResult,
    U8BudgetResult,
    U8BudgetSnapshot,
    ZhywMetricKey,
)
from app.ports.desk_erp import (
    DeskErpReaderPort,
    ErpDailyProgressResult,
    ErpDutyResult,
    ErpInvalidQuery,
    ErpLineProductsResult,
    ErpLineProgressResult,
    ErpOutputTotalResult,
    ErpPeriodResult,
    ErpStaffCountsResult,
    ErpStageSearchResult,
    ErpTaskProgressResult,
)
from app.ports.desk_memos import DeskMemoItem, DeskMemoStoreError, DeskMemoStorePort
from app.ports.desk_menjin import (
    DeskMenjinReaderPort,
    MenjinAccessSearchResult,
    MenjinPeriod,
    MenjinSearchRange,
)
from app.ports.desk_tijian import (
    DeskTijianReaderPort,
    TijianEventSummary,
    mask_phone,
)
from app.ports.desk_zhzx import DeskZhzxReaderPort, ZhzxPageResult, clean_person_name
from app.ports.error_codes import ErrorCode
from app.ports.work_object_dispatch import WorkDispatchError
from app.semantics.entities import gate_candidate

_LOG = logging.getLogger("uvicorn.error.chat_sources")
_SELF = {"kind": "self"}
_BIND_ACTIONS = {
    "oa": SourceAction(kind="bind_oa", label="核对 OA 绑定"),
    "zhyw": SourceAction(kind="bind_zhyw", label="核对综合业务绑定"),
    "u8": SourceAction(kind="bind_u8", label="核对财务绑定"),
    "zhzx": SourceAction(kind="bind_zhzx", label="核对指挥中心绑定"),
    "emobile": SourceAction(kind="connect_emobile", label="打开旧版消息连接"),
}
_VERIFY_U8 = SourceAction(kind="u8_verify", label="验证财务会话")
_SOURCE_ERRORS: dict[str, tuple[str, ErrorCode, str]] = {
    "not_configured": ("source_not_configured", "capability_not_found", "当前环境未配置此来源"),
    "invalid_dept": ("erp_invalid_dept", "adapter_payload_invalid", "请选择 ERP 中有效的分公司"),
    "invalid_erp_query": ("erp_invalid_query", "adapter_payload_invalid", "ERP 查询参数无效"),
    "unbound": ("identity_unbound", "identity_unbound", "当前人未绑定此来源"),
    "expired": ("identity_expired", "identity_expired", "此来源会话已过期"),
    "oa_login_required": ("source_session_required", "identity_expired", "需先验证本人 OA 会话"),
    "account_mismatch": (
        "source_account_mismatch",
        "upstream_permission_denied",
        "来源账号与本人绑定不一致",
    ),
    "fiscal_year_unavailable": (
        "u8_fiscal_year_unavailable", "adapter_error", "当前 U8 账套未返回所问年度",
    ),
    "budget_no_scheme": (
        "u8_budget_no_scheme", "adapter_error", "本账套当前年度没有预算方案",
    ),
    "invalid_cursor": (
        "work_object_series_request_invalid", "adapter_payload_invalid", "续页位置无效，请重新查询",
    ),
    "permission_denied": (
        "upstream_permission_denied",
        "upstream_permission_denied",
        "源系统拒绝此范围的查询",
    ),
    "protocol_error": (
        "adapter_payload_invalid",
        "adapter_payload_invalid",
        "源返回的字段不符合现有查询合同",
    ),
    "timeout": ("adapter_timeout", "adapter_timeout", "源查询超时"),
    "upstream_error": ("adapter_error", "adapter_error", "此来源暂未能返回数据"),
    "not_found": ("tijian_not_found", "adapter_error", "未找到指定的体检活动"),
    "rate_limited": ("tijian_rate_limited", "adapter_error", "源系统触发限流，请稍后重试"),
    "needs_binding_scope": (
        "needs_binding_scope",
        "needs_binding_scope",
        "请先选择本人绑定的查询范围",
    ),
    "captcha_required": ("u8_captcha_required", "identity_expired", "财务会话需要验证码"),
    "stale_captcha_required": (
        "u8_captcha_required",
        "identity_expired",
        "财务会话需要验证码，显示上次同步结果",
    ),
}

ReadWork = Callable[[Principal, str, datetime, str | None], Awaitable[SourceReadView]]
ReadPersonal = Callable[[Principal], Awaitable[SourceReadView]]
AdditionalRead = Callable[[Principal, dict[str, Any], dict[str, Any]], Awaitable[SourceReadView]]


class SourceReadUnavailable(Exception):
    """Controlled failure from a platform-side reader, without provider values."""

    def __init__(self, status: str, *, code: str | None = None, summary: str | None = None) -> None:
        self.status = status
        self.code = code
        self.summary = summary
        super().__init__(status)


def _read_outcome(
    status: str,
    *,
    view: SourceReadView | None = None,
    source: str,
) -> AdapterResult:
    if status in {"ok", "live"} and view is not None:
        return AdapterResult(status="success", data=view.model_dump(mode="json"))
    source_error, error, summary = _SOURCE_ERRORS.get(status, _SOURCE_ERRORS["upstream_error"])
    action = (
        _VERIFY_U8
        if source_error == "u8_captcha_required"
        else _BIND_ACTIONS.get("oa" if status == "oa_login_required" else source)
        if status in {"unbound", "expired", "oa_login_required", "account_mismatch"}
        else SourceAction(kind="clarify_scope", label="选择查询范围")
        if status == "needs_binding_scope"
        else None
    )
    if view is None:
        view = SourceReadView(summary=summary)
    view.error_code = view.error_code or source_error
    if action is not None:
        view.actions = [action]
    view.read_at = view.read_at or datetime.now(UTC).isoformat()
    return AdapterResult(
        status="timeout"
        if error == "adapter_timeout"
        else "permission_denied"
        if error == "upstream_permission_denied"
        else "error",
        error_code=error,
        data=view.model_dump(mode="json"),
    )


def _coverage(
    page: int,
    page_size: int,
    total: int | None,
    returned: int,
    *,
    has_more: bool | None = None,
    basis: str = "source_total",
    raw_count: int | None = None,
    distinct_count: int | None = None,
    truncated: bool = False,
) -> SourceCoverage:
    return SourceCoverage(
        page=page,
        page_size=page_size,
        total=total,
        raw_count=raw_count,
        distinct_count=distinct_count,
        returned_count=returned,
        has_more=page * page_size < total if has_more is None and total is not None else has_more,
        has_more_basis=basis,
        truncated=truncated,
    )


def _total_label(total: int | None) -> str:
    return "来源总数未知" if total is None else f"来源共 {total} 条"


def _page_summary(title: str, coverage: SourceCoverage) -> str:
    return (
        f"{title}第 {coverage.page} 页，返回 {coverage.returned_count} 条"
        f"（{_total_label(coverage.total)}）"
    )


def _page_view(
    title: str,
    items: list[dict[str, Any]],
    coverage: SourceCoverage,
    *,
    observed_at: str | None,
    scope: dict[str, Any],
) -> SourceReadView:
    return SourceReadView(
        summary=_page_summary(title, coverage),
        scope=scope,
        data={"items": items},
        observed_at=observed_at,
        coverage=coverage,
    )


def _daily_proof(
    sink: EvidenceSink, page: ZhzxPageResult, arguments: dict[str, Any], coverage: SourceCoverage,
) -> None:
    rows = page.items
    unit = arguments.get("unit", "").strip()
    source_ambiguous = sink.match_mode == "fuzzy"
    fuzzy = source_ambiguous or bool(unit) and (
        any(
            not isinstance(row.get("unit"), str)
            or row["unit"].strip() != unit
            or row.get("prison") != rows[0].get("prison")
            for row in rows
        )
    )
    start = arguments.get("date_from", "")
    end = arguments.get("date_to", "9999-12-31")
    mismatched = any(
        not isinstance(row.get("date"), str)
        or not start <= row["date"] <= end
        or any(
            key in arguments and row.get(key) != arguments[key]
            for key in ("date", "period", "row_level")
        )
        for row in rows
    )
    if unit:
        sink.match_mode = "fuzzy" if fuzzy else "exact" if rows else "unknown"
        if not rows and sink.row_absence is None:
            sink.row_absence = FieldObservation("unknown")
    if mismatched:
        sink.gaps.append("日报明细与所查日期、班次或层级不一致。")
    if fuzzy:
        sink.gaps.append("日报明细含模糊匹配或同名单位，不能作为单一单位的完整明细。")
    if coverage.truncated:
        sink.gaps.append("日报分页终点或总数未核实，无法确认已取得全部明细。")
    elif page.has_more or page.page > 1:
        sink.gaps.append("日报明细只返回当前页，逐日汇总不代表已取得全部明细。")
    sink.coverage = replace(
        sink.coverage,
        raw_row_coverage=(
            "partial_paginated" if coverage.truncated or page.has_more or page.page > 1
            else "partial_fuzzy" if fuzzy
            else "unknown" if mismatched
            else "complete"
        ),
    )
    sink.confirmed_scope.update(page=page.page, page_size=page.page_size)
    request = chat_read_request.get()
    v2 = bool(request and request.policy and request.policy.decision_engine == "v2")
    if v2:
        if rows and not mismatched and "date_from" in arguments and "date_to" in arguments:
            if start == end:
                sink.confirmed_scope["date"] = start
            else:
                sink.confirmed_scope.update(date_from=start, date_to=end)
    if (
        unit and not source_ambiguous and page.page == 1 and not page.has_more
        and not coverage.truncated
        and (not fuzzy or v2)
    ):
        prisons = {
            row.get("prison") for row in rows
            if isinstance(row.get("unit"), str) and row["unit"].strip() == unit
        }
        if len(prisons) == 1 and all(prisons):
            sink.confirmed_scope["unit"] = unit
    for key in ("date", "period", "row_level"):
        if rows and key in arguments and all(row.get(key) == arguments[key] for row in rows):
            sink.confirmed_scope[key] = arguments[key]


ErpReadResult = (
    ErpPeriodResult | ErpTaskProgressResult | ErpOutputTotalResult | ErpDailyProgressResult
    | ErpLineProgressResult | ErpLineProductsResult | ErpStageSearchResult | ErpDutyResult
    | ErpStaffCountsResult
)
_ERP_DATE_ARGUMENTS = frozenset({
    "as_of_date", "date", "date_from", "date_to", "effective_month",
    "compare_date_from", "compare_date_to", "compare_effective_month",
})


def erp_chat_handlers(reader: DeskErpReaderPort | None) -> dict[str, AdditionalRead]:
    if reader is None:
        return {}
    methods: dict[str, Callable[..., Awaitable[ErpReadResult]]] = {
        "erp.get_period": reader.get_period,
        "erp.get_task_progress": reader.get_task_progress,
        "erp.get_output_total": reader.get_output_total,
        "erp.list_daily_progress": reader.list_daily_progress,
        "erp.list_line_progress": reader.list_line_progress,
        "erp.list_line_products": reader.list_line_products,
        "erp.search_stage_targets": reader.search_stage_targets,
        "erp.get_duty": reader.get_duty,
        "erp.get_staff_counts": reader.get_staff_counts,
    }

    def bind(method: Callable[..., Awaitable[ErpReadResult]]) -> AdditionalRead:
        async def read(
            principal: Principal, arguments: dict[str, Any], context: dict[str, Any],
        ) -> SourceReadView:
            request = chat_read_request.get()
            card = request.card_context if request is not None else None
            inputs = dict(arguments)
            if card is not None and card.dept is not None:
                inputs.setdefault("dept", card.dept)
            try:
                for key in inputs.keys() & _ERP_DATE_ARGUMENTS:
                    inputs[key] = date.fromisoformat(inputs[key])
            except ValueError:
                raise SourceReadUnavailable(
                    "invalid_erp_query", summary="ERP 日期须为有效的公历日期。",
                ) from None
            if "date" in inputs:
                inputs["target_date"] = inputs.pop("date")
            try:
                result = await method(principal, **inputs)
            except ErpInvalidQuery as error:
                raise SourceReadUnavailable("invalid_erp_query", summary=str(error)) from None
            if result.status != "ok":
                raise SourceReadUnavailable(result.status)
            values = result.model_dump(
                mode="json", exclude={"status", "dept", "synced_at", "message", "business_date"},
            )
            scope = {"kind": "system_scope", "dept": result.dept}
            sink = context.get("evidence_sink")
            if sink is not None:
                sink.confirmed_scope["dept"] = result.dept
            if isinstance(result, ErpDailyProgressResult) and result.business_date:
                scope["business_date"] = result.business_date
            coverage = None
            summary = f"{result.dept} ERP 查询完成"
            if isinstance(result, (
                ErpDailyProgressResult, ErpLineProgressResult, ErpLineProductsResult,
                ErpStageSearchResult,
            )):
                coverage = _coverage(
                    result.page, result.page_size, result.total, len(result.items),
                    has_more=result.has_more,
                )
                summary = _page_summary(f"{result.dept} ERP 查询", coverage)
            return SourceReadView(
                summary=summary, data=values, scope=scope,
                observed_at=result.synced_at, coverage=coverage,
            )

        return read

    async def departments(
        principal: Principal, arguments: dict[str, Any], context: dict[str, Any],
    ) -> SourceReadView:
        result = await reader.list_depts(principal)
        if result.status != "ok":
            raise SourceReadUnavailable(result.status)
        return SourceReadView(
            summary=f"当前 ERP 可见 {len(result.items)} 个分公司或车间",
            data={"items": result.items}, scope={"kind": "system_scope"},
        )

    handlers = {capability: bind(method) for capability, method in methods.items()}
    handlers["erp.list_depts"] = departments
    return handlers


def _u8_scope(snapshot: U8BudgetSnapshot) -> dict[str, Any]:
    return {
        "kind": "current_account_set",
        "unit": snapshot.unit,
        "departments": list(dict.fromkeys(
            row.department for row in snapshot.rows if row.department
        )),
        **snapshot.model_dump(
            include={"company_code", "company_name", "account_set_code", "account_set_name"},
            exclude_none=True,
        ),
    }


def _budget_view(result: U8BudgetResult, arguments: dict[str, Any]) -> SourceReadView | None:
    snapshot = result.data
    if snapshot is None:
        return None
    view = arguments.get("view", "summary")
    data: dict[str, Any] = {"fiscal_year": snapshot.fiscal_year, "schemes": snapshot.schemes}
    if view in {"summary", "all"}:
        data[U8_BUDGET_VIEW_FIELDS["summary"]] = snapshot.summary.model_dump()
    if view in {"months", "all"}:
        data[U8_BUDGET_VIEW_FIELDS["months"]] = [row.model_dump() for row in snapshot.months]
    if view in {"total", "rows", "all"}:
        data[U8_BUDGET_VIEW_FIELDS["total"]] = snapshot.total_row.model_dump()
    coverage = None
    summary = f"本账套 {snapshot.fiscal_year} 年预算执行率 {snapshot.summary.exec_rate:g}%"
    if view in {"rows", "all"}:
        rows = list(snapshot.rows)
        order_by = arguments.get("order_by")
        descending = arguments.get("descending", True)
        if order_by is not None:
            rows.sort(key=lambda row: row.zbid)
            rows.sort(key=lambda row: getattr(row, order_by), reverse=descending)
        page, size = arguments.get("page", 1), arguments.get("page_size", 20)
        page_rows = rows[(page - 1) * size : page * size]
        data[U8_BUDGET_VIEW_FIELDS["rows"]] = [row.model_dump() for row in page_rows]
        data["order_by"] = order_by
        data["descending"] = descending if order_by is not None else None
        coverage = _coverage(
            page,
            size,
            len(rows),
            len(page_rows),
            basis="snapshot_rows",
            raw_count=len(page_rows),
            distinct_count=len(page_rows),
        )
        page_summary = _page_summary(f"{snapshot.fiscal_year} 年预算指标", coverage)
        summary = f"{summary}\n{page_summary}" if view == "all" else page_summary
    elif view == "months":
        summary = f"{snapshot.fiscal_year} 年预算月度执行记录 {len(snapshot.months)} 个月"
    elif view == "total":
        summary = (
            f"{snapshot.fiscal_year} 年指标表合计执行金额 {snapshot.total_row.exec_amount:g} 万元"
        )
    stale = result.status == "stale_captcha_required"
    if stale:
        summary = f"{summary}（上次同步 {snapshot.synced_at}，当前需验证）"
    return SourceReadView(
        summary=summary,
        data=data,
        scope=_u8_scope(snapshot),
        observed_at=snapshot.synced_at,
        coverage=coverage,
        stale=stale,
    )


def _u8_view(
    result: U8BudgetResult, arguments: dict[str, Any],
) -> tuple[str, SourceReadView | None]:
    snapshot = result.data
    if snapshot is None:
        return result.status, None
    year = arguments.get("fiscal_year")
    returned_year = snapshot.fiscal_year
    stale = result.status == "stale_captcha_required"
    if year is not None and year != returned_year:
        restriction = "fiscal_year_unavailable"
        available = "上次同步" if stale else "只返回"
        message = f"当前账套{available} {returned_year} 年，未取得 {year} 年预算。"
        hint = "请验证后核对当前账套年度。" if stale else (
            f"可改查 {returned_year} 年，或在原 U8 入口选择需要的年度后核对。"
        )
    elif not snapshot.schemes:
        restriction = "budget_no_scheme"
        message = f"{returned_year} 年{'的上次快照' if stale else '的当前账套'}没有返回预算方案。"
        hint = "请验证后重新查询。" if stale else "请在原 U8 入口核对账套的预算方案。"
    else:
        return result.status, _budget_view(result, arguments)

    return (result.status if stale else restriction), SourceReadView(
        summary=f"{message}{hint}",
        data={
            "requested_fiscal_year": year,
            "available_fiscal_year": returned_year,
            "budget_scope_status": restriction,
            "snapshot_stale": stale,
        },
        scope=_u8_scope(snapshot),
        observed_at=snapshot.synced_at,
    )


def _oa_documents_view(result: OAPendingDocumentsResult) -> SourceReadView:
    items = [item.model_dump(include={"title", "drafter", "drafted_at"}) for item in result.items]
    coverage = _coverage(
        result.page, result.page_size, result.total, len(items),
        distinct_count=len(items), has_more=result.page < result.page_count,
    )
    return _page_view("OA 待阅公文", items, coverage, observed_at=result.synced_at, scope=_SELF)


class DeskChatReadAdapter:
    def __init__(
        self,
        *,
        oa: DeskOAReaderPort | None,
        zhyw: DeskZhywReaderPort | None,
        menjin: DeskMenjinReaderPort | None,
        u8: DeskU8ReaderPort | None,
        memos: DeskMemoStorePort,
        work: ReadWork | None = None,
        applications: ReadPersonal | None = None,
        additional: dict[str, AdditionalRead] | None = None,
        zhzx: DeskZhzxReaderPort | None = None,
        tijian: DeskTijianReaderPort | None = None,
    ) -> None:
        self._oa = oa
        self._zhyw = zhyw
        self._menjin = menjin
        self._zhzx = zhzx
        self._tijian = tijian
        self._u8 = u8
        self._memos = memos
        self._work = work
        self._applications = applications
        self._additional = dict(additional or {})

    async def execute(
        self,
        capability_id: str,
        arguments: dict[str, Any],
        execution_context: dict[str, Any],
    ) -> AdapterResult:
        principal = execution_context.get("chat_read_principal")
        if not isinstance(principal, Principal):
            return AdapterResult(status="permission_denied", error_code="policy_denied")
        started = monotonic()
        source, operation = capability_id.split(".", 1)
        try:
            status, view = await self._read(
                principal,
                source,
                operation,
                arguments,
                execution_context,
            )
        except SourceReadUnavailable as error:
            status = error.status
            view = (
                SourceReadView(summary=error.summary, error_code=error.code)
                if error.summary is not None else None
            )
        except DeskMemoStoreError:
            status, view = "upstream_error", None
        if view is not None and view.read_at is None:
            view.read_at = datetime.now(UTC).isoformat()
        result = _read_outcome(status, view=view, source=source)
        _LOG.info(
            "chat_source source=%s capability=%s state=%s code=%s elapsed_ms=%d",
            source,
            capability_id,
            status,
            result.error_code or "none",
            (monotonic() - started) * 1000,
        )
        return result

    async def _read(
        self,
        principal: Principal,
        source: str,
        operation: str,
        arguments: dict[str, Any],
        context: dict[str, Any],
    ) -> tuple[str, SourceReadView | None]:
        additional = self._additional.get(f"{source}.{operation}")
        if additional is not None:
            return "ok", await additional(principal, arguments, context)
        if source == "oa":
            return await self._oa_documents(principal, arguments)
        if source == "zhyw":
            return await self._zhyw_read(principal, operation, arguments)
        if source == "zhzx":
            return await self._zhzx_read(principal, operation, arguments, context)
        if source == "menjin":
            return await self._menjin_read(principal, operation, arguments)
        if source == "tijian":
            return await self._tijian_read(principal, operation, arguments)
        if source == "u8":
            if self._u8 is None:
                return "not_configured", None
            # The cache is owned by this authenticated request and released with it.
            cache = context.get("chat_read_cache")
            if cache is None:
                budget = await self._u8.get_budget(principal)
            else:
                if "u8.budget" not in cache:
                    cache["u8.budget"] = asyncio.create_task(self._u8.get_budget(principal))
                budget = await cache["u8.budget"]
            return _u8_view(budget, arguments)
        if source == "work":
            if self._work is None:
                return "not_configured", None
            try:
                view = await self._work(
                    principal, operation, context["chat_read_started_at"], arguments.get("cursor"),
                )
            except WorkDispatchError as error:
                if error.code == "work_object_series_request_invalid":
                    return "invalid_cursor", None
                raise SourceReadUnavailable("upstream_error", code=error.code) from None
            return "ok", view
        if source == "desk":
            if operation == "list_applications":
                if self._applications is None:
                    return "not_configured", None
                return "ok", await self._applications(principal)
            return "ok", await self._memo_view(principal, arguments, context.get("chat_read_memo"))
        return "not_configured", None

    async def _oa_documents(
        self,
        principal: Principal,
        arguments: dict[str, Any],
    ) -> tuple[str, SourceReadView | None]:
        if self._oa is None:
            return "not_configured", None
        result = await self._oa.list_pending_documents(principal, page=arguments.get("page", 1))
        if result.status != "ok":
            return result.status, None
        return "ok", _oa_documents_view(result)

    async def _zhyw_read(
        self,
        principal: Principal,
        operation: str,
        arguments: dict[str, Any],
    ) -> tuple[str, SourceReadView | None]:
        if self._zhyw is None:
            return "not_configured", None
        metric = cast(ZhywMetricKey | None, arguments.get("metric_key"))
        scope: dict[str, Any] = {"kind": "delegated_scope", "unit": "人"}
        if operation == "get_summary":
            result = await self._zhyw.get_summary(principal)
            if result.status != "ok" or result.counts is None:
                return "protocol_error" if result.status == "ok" else result.status, None
            counts = result.counts.model_dump()
            scope["label"] = result.scope_label
            if metric is not None:
                counts = {metric: counts[metric]}
            labels = {str(key): label for key, label in ZHYW_METRIC_LABELS.items() if key in counts}
            values = "；".join(
                f"{labels[key]} {value} 人" if value is not None else f"{labels[key]}未知"
                for key, value in counts.items()
            )
            summary = values if metric is not None else "综合业务汇总：" + values
            return "ok", SourceReadView(
                summary=summary,
                data={"counts": counts, "metric_labels": labels},
                scope=scope,
                observed_at=result.synced_at,
            )
        page, size = arguments.get("page", 1), arguments.get("page_size", 20)
        if operation == "list_todos":
            todos = await self._zhyw.list_todos(principal, page=page, page_size=size)
            if todos.status != "ok":
                return todos.status, None
            items = [
                item.model_dump(
                    include={"proc_inst_name", "proc_def_name", "create_time", "start_dept_name"}
                )
                for item in todos.items
            ]
            coverage = _coverage(todos.page, todos.page_size, todos.total, len(items))
            return "ok", _page_view(
                "综合业务待办",
                items,
                coverage,
                observed_at=todos.synced_at,
                scope=_SELF,
            )
        if operation == "search_inmates":
            people = await self._zhyw.search_inmates(
                principal,
                query=arguments["query"].strip(),
                page=page,
            )
            title = "综合业务人员"
            basis = "nonempty_source_page"
        else:
            assert metric is not None
            people = await self._zhyw.drilldown(
                principal, metric_key=metric, page=page, page_size=size
            )
            scope["metric_key"] = metric
            title = ZHYW_METRIC_LABELS[metric] + "名单"
            basis = "source_total"
        if people.status != "ok":
            return people.status, None
        scope["label"] = people.scope_label
        items = [
            item.model_dump(
                include={"xm", "bh", "jq_name", "zf_zt1_label", "zf_zt2_label", "release_date"}
            )
            for item in people.items
        ]
        coverage = _coverage(
            people.page,
            people.page_size,
            people.total,
            len(items),
            has_more=people.has_more,
            basis=basis,
            raw_count=people.raw_count,
            distinct_count=len(items),
        )
        return "ok", _page_view(title, items, coverage, observed_at=people.synced_at, scope=scope)

    async def _zhzx_read(
        self, principal: Principal, operation: str, arguments: dict[str, Any],
        context: dict[str, Any],
    ) -> tuple[str, SourceReadView | None]:
        reader = self._zhzx
        if reader is None:
            return "not_configured", None
        try:
            dates = {
                key: date.fromisoformat(arguments[key]) for key in ("date", "date_from", "date_to")
                if key in arguments
            }
            start, end = dates.get("date_from"), dates.get("date_to")
            if start and end and start > end:
                raise ValueError
            target = dates.get("date")
            if operation == "get_duty_roster" and target is not None and (
                arguments.get("year", target.year) != target.year
                or arguments.get("month", target.month) != target.month
            ):
                raise ValueError
        except ValueError:
            return "needs_binding_scope", SourceReadView(summary="请核对指挥中心查询日期。")
        strict_day = None
        if context.get("strict_single_day"):
            if operation == "get_duty_roster" or not (
                (target and not start and not end) or (not target and start and start == end)
            ):
                return "needs_binding_scope", SourceReadView(summary="此查询无法限定为单日。")
            strict_day = (target or dates["date_from"]).isoformat()
        read_context = ZhzxReadContext(context.get("evidence_sink"), strict_day)
        token = zhzx_read_context.set(read_context)
        try:
            return await self._zhzx_view(
                reader, principal, operation, arguments, target, read_context,
            )
        finally:
            zhzx_read_context.reset(token)

    async def _zhzx_view(
        self, reader: DeskZhzxReaderPort, principal: Principal, operation: str,
        arguments: dict[str, Any], target: date | None, context: ZhzxReadContext,
    ) -> tuple[str, SourceReadView | None]:
        sink = context.sink
        scope = {**_SELF, **arguments}
        if operation == "get_situation":
            situation = await reader.get_situation(principal, target_date=target)
            if situation.status != "ok":
                return situation.status, None
            if context.strict_day and situation.date != context.strict_day:
                return "protocol_error", None
            data = situation.model_dump(exclude={"status", "synced_at", "portal_url"})
            data["unit_leader_names"] = list(dict.fromkeys(
                name for unit in situation.units for name in unit.leader_names
            ))
            return "ok", SourceReadView(
                summary=f"{situation.date} 指挥中心监管态势",
                scope={**scope, "date": situation.date}, data=data, observed_at=situation.synced_at,
            )
        if operation == "get_duty_roster":
            roster = await reader.get_duty_roster(principal, **arguments)
            if roster.status != "ok":
                return roster.status, None
            return "ok", SourceReadView(
                summary=f"指挥中心 {roster.year} 年 {roster.month} 月值班表，共 {roster.total} 份",
                scope={**scope, "year": roster.year, "month": roster.month},
                data={"items": roster.items}, observed_at=roster.synced_at,
                coverage=SourceCoverage(total=roster.total, returned_count=len(roster.items)),
            )
        readers: dict[str, tuple[Callable[..., Awaitable[ZhzxPageResult]], str]] = {
            "list_daily_reports": (reader.list_daily_reports, "指挥中心数据日报"),
            "list_duty_logs": (reader.list_duty_logs, "指挥中心值班日志"),
            "list_supervision": (reader.list_supervision, "指挥中心督察督导"),
            "list_hazards": (reader.list_hazards, "指挥中心问题隐患"),
            "list_reports": (reader.list_reports, "指挥中心协调处置报表"),
        }
        entry = readers.get(operation)
        if entry is None:
            return "not_configured", None
        read_page, title = entry
        page = await read_page(principal, **arguments)
        if page.status != "ok":
            return page.status, None
        if context.strict_day and (
            any(row.get("date") != context.strict_day for row in page.items)
            or any(day.date != context.strict_day for day in page.daily_totals)
        ):
            return "protocol_error", None
        coverage = _coverage(
            page.page, page.page_size, page.total, len(page.items), has_more=page.has_more,
        )
        if operation == "list_daily_reports":
            coverage.truncated = context.daily_pagination_incomplete
            if not page.has_more and not context.daily_terminal:
                coverage.has_more = None
                coverage.has_more_basis = None
                coverage.truncated = True
            elif page.total is None:
                coverage.has_more_basis = "source_has_more" if context.daily_terminal else None
        view = _page_view(title, page.items, coverage, observed_at=page.synced_at, scope=scope)
        if operation == "list_daily_reports":
            if sink:
                page.items = [
                    {k: value for k, value in row.items() if k in _ZHZX_DAILY_ROW["properties"]}
                    for row in page.items
                ]
                _daily_proof(sink, page, arguments, coverage)
            view.data = {
                "items": page.items,
                "daily_totals": [day.model_dump() for day in page.daily_totals],
                "message": page.message,
            }
        return "ok", view

    async def _menjin_read(
        self,
        principal: Principal,
        operation: str,
        arguments: dict[str, Any],
    ) -> tuple[str, SourceReadView | None]:
        if self._menjin is None:
            return "not_configured", None
        names: list[str] = []
        single_query_name: str | None = None
        if operation == "search_access":
            if "names" in arguments:
                requested = [*arguments["names"]]
                if "name" in arguments:
                    requested.append(arguments["name"])
                unique: dict[str, str] = {}
                for name in requested:
                    if cleaned := clean_person_name(name):
                        unique.setdefault(cleaned.casefold(), cleaned)
                names = list(unique.values())
                if len(names) > 50:
                    return "needs_binding_scope", SourceReadView(summary="一次最多查 50 人。")
                if not names:
                    return "needs_binding_scope", SourceReadView(summary="请指定要查询的人员姓名。")
            elif isinstance(arguments.get("name"), str) and arguments["name"].strip():
                single_query_name = arguments["name"].strip()
        gate_id, gate_name = arguments.get("gate_id"), arguments.get("gate_name")
        all_gates = arguments.get("all_gates") is True
        gates = await self._menjin.list_gates(principal)
        if gates.status != "ok":
            if operation == "search_access" and (single_query_name is not None or names):
                early_scope: dict[str, Any] = {"kind": "approved_pilot"}
                if single_query_name is not None:
                    early_scope["query_name"] = single_query_name
                else:
                    early_scope["query_names"] = names
                    early_scope["batch"] = True
                if isinstance(arguments.get("range"), str):
                    early_scope["range"] = arguments["range"]
                return gates.status, SourceReadView(
                    summary=_SOURCE_ERRORS.get(gates.status, _SOURCE_ERRORS["upstream_error"])[2],
                    scope=early_scope,
                )
            return gates.status, None
        if operation == "list_gates":
            return "ok", SourceReadView(
                summary=f"当前范围可见 {len(gates.items)} 个门岗",
                data={"items": [item.model_dump() for item in gates.items]},
                scope={"kind": "approved_pilot"},
                observed_at=gates.synced_at,
            )
        named_gate = gate_id is not None or gate_name is not None
        if all_gates and named_gate:
            return "needs_binding_scope", SourceReadView(
                summary="不能同时指定单个门岗和全部门岗合计，请明确其一。",
            )
        if not named_gate:
            all_gates = True
        if named_gate:
            needle = gate_name_key(gate_name) if gate_name is not None else ""
            if gate_id is not None:
                matches = [
                    item for item in gates.items if item.id == gate_id
                    and (gate_name is None or gate_name_key(item.name) == needle)
                ]
            elif needle:
                matches = [item for item in gates.items if gate_name_key(item.name) == needle]
                if not matches:
                    matches = [item for item in gates.items
                               if gate_candidate(needle, item.name, item.app_type_name)]
            else:
                matches = []
            if len(matches) != 1 or (
                gate_id is None and needle not in gate_name_key(matches[0].name)
            ):
                return "needs_binding_scope", SourceReadView(
                    summary=(
                        "匹配到门岗：" + "、".join(item.name for item in matches) + "，请确认门岗。"
                        if matches else "请核对门岗编号和名称，或从当前可见门岗中选择。"
                    ),
                    data={"candidates": [
                        {"id": item.id, "name": item.name} for item in matches or gates.items
                    ]},
                )
            gate_id, gate_name = matches[0].id, matches[0].name
        gate_scope = gate_name or "当前账号可见的全部门岗"
        scope = {
            "kind": "approved_pilot", "gate_id": gate_id, "gate_name": gate_name,
            "all_gates": all_gates,
        }
        if operation == "get_stats":
            period = cast(MenjinPeriod | None, arguments.get("period"))
            if period is None:
                return "needs_binding_scope", SourceReadView(summary="请指定今日或本月。")
            stats = await self._menjin.get_stats(principal, period=period, gate_id=gate_id)
            if stats.status != "ok":
                return stats.status, None
            if stats.gate_id != gate_id or stats.period != period:
                return "protocol_error", SourceReadView(summary="来源返回的门岗或期间不一致。")
            aggregate_scope = f"{gate_scope}所属管控区" if gate_id is not None else gate_scope
            return "ok", SourceReadView(
                summary=(
                    f"{aggregate_scope}{'今日' if period == 'today' else '本月'}"
                    f"人员进 {stats.person_in_total} 人次、出 {stats.person_out_total} 人次，"
                    f"车辆进 {stats.vehicle_in_total} 辆次、出 {stats.vehicle_out_total} 辆次，"
                    f"物品进 {stats.item_in_total} 次、出 {stats.item_out_total} 次"
                ),
                data=stats.model_dump(exclude={"status", "message", "synced_at", "gate_id"}),
                scope={
                    **scope, "period": period, "person_flow_unit": "人次",
                    "aggregation": "gate_control_area" if gate_id is not None else "visible_gates",
                },
                observed_at=stats.synced_at,
            )
        if operation == "get_in_prison":
            current = await self._menjin.get_in_prison(principal, gate_id=gate_id)
            if current.status != "ok":
                return current.status, None
            if current.gate_id != gate_id:
                return "protocol_error", SourceReadView(summary="来源返回的门岗范围不一致。")
            aggregate_scope = f"{gate_scope}所属管控区" if gate_id is not None else gate_scope
            alarms = sum(category.is_alarm for category in current.categories)
            return "ok", SourceReadView(
                summary=(
                    f"{aggregate_scope}当前在内外来人员 {current.external_person_total} 人，"
                    f"外部车辆 {current.external_vehicle_total} 辆，"
                    f"内部人员 {current.internal_person_total} 人、"
                    f"内部车辆 {current.internal_vehicle_total} 辆，滞留预警 {alarms} 类"
                ),
                data=current.model_dump(exclude={"status", "message", "synced_at", "gate_id"}),
                scope={
                    **scope,
                    "aggregation": "gate_control_area" if gate_id is not None else "visible_gates",
                },
                observed_at=current.synced_at,
            )
        search_range = cast(MenjinSearchRange | None, arguments.get("range"))
        if search_range is None:
            return "needs_binding_scope", SourceReadView(summary="请指定今日、近七天或本月。")
        page, page_size = arguments.get("page", 1), arguments.get("page_size", 20)
        scope["range"] = search_range
        reader = self._menjin
        if names:
            concurrency = asyncio.Semaphore(8)

            async def read_person(name: str) -> MenjinAccessSearchResult:
                async with concurrency:
                    return await reader.search_access(
                        principal, name=name, gate_id=gate_id, search_range=search_range,
                        page=page, page_size=page_size,
                    )

            remaining = turn_seconds_remaining()
            # Leave time to project and settle results before the source deadline.
            budget = max(0.0, remaining - 5.0) if remaining is not None else None
            tasks = [asyncio.create_task(read_person(name)) for name in names]
            try:
                _, pending = await asyncio.wait(tasks, timeout=budget)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                settled = await asyncio.gather(*tasks, return_exceptions=True)
            results = [
                TimeoutError() if task in pending and task.cancelled() else result
                for task, result in zip(tasks, settled, strict=True)
            ]
            return self._menjin_batch(names, results, gate_name, scope, page, page_size)
        if single_query_name is None:
            return "needs_binding_scope", SourceReadView(summary="请指定要查询的人员姓名。")
        access = await reader.search_access(
            principal, name=single_query_name, gate_id=gate_id, search_range=search_range,
            page=page, page_size=page_size,
        )
        period_name = {"today": "今日", "7d": "近七天", "month": "本月"}[search_range]
        return self._menjin_access_view(
            access, single_query_name, gate_name, page, f"{gate_scope}{period_name}人员进出记录",
            {**scope, "query_name": single_query_name},
        )

    def _menjin_batch(
        self, names: list[str], results: list[MenjinAccessSearchResult | BaseException],
        gate_name: str | None, scope: dict[str, Any], page: int, page_size: int,
    ) -> tuple[str, SourceReadView]:
        items: list[dict[str, Any]] = []
        summaries: list[dict[str, Any]] = []
        observed: list[str] = []
        total = 0
        successes = 0
        has_more = False
        statuses: list[str] = []
        for name, access in zip(names, results, strict=True):
            if isinstance(access, MenjinAccessSearchResult):
                status, view = self._menjin_access_view(
                    access, name, gate_name, page, "人员进出记录", scope,
                )
                coverage = view.coverage
            elif isinstance(access, Exception):
                status = "timeout" if isinstance(access, TimeoutError) else "upstream_error"
                view, coverage = None, None
            else:
                raise access
            statuses.append(status)
            count = 0
            if coverage is not None and view is not None and view.data is not None:
                successes += 1
                items.extend(view.data["items"])
                count = len(view.data["items"])
                total += coverage.total or 0
                has_more = has_more or bool(coverage.has_more)
                if view.observed_at is not None:
                    observed.append(view.observed_at)
            summaries.append({
                "name": name,
                "status": status,
                "returned_count": count,
                "total": coverage.total if coverage else None,
                "page": coverage.page if coverage else page,
                "page_size": coverage.page_size if coverage else page_size,
                "total_pages": access.total_pages
                if coverage and isinstance(access, MenjinAccessSearchResult) else None,
                "has_more": bool(coverage and coverage.has_more),
                "error_code": None if status == "ok" else _SOURCE_ERRORS[status][0],
            })
        first_possible_time = datetime.min.replace(tzinfo=UTC)
        items.sort(
            key=lambda item: max(
                parse_access_timestamp(item[field] or "") or first_possible_time
                for field in ("in_time", "out_time")
            ),
            reverse=True,
        )
        batch_scope = {**scope, "query_names": names, "batch": True}
        return ("ok" if successes else statuses[0]), SourceReadView(
            summary=f"门禁批量查询成功 {successes}/{len(names)} 人，返回 {len(items)} 条记录",
            data={"batch": True, "partial": 0 < successes < len(names),
                  "query_names": names, "items": items,
                  "person_summaries": summaries},
            scope=batch_scope, observed_at=max(observed, default=None),
            coverage=_coverage(
                page, page_size, total, len(items), has_more=has_more,
                basis="source_total_pages",
            ),
        )

    @staticmethod
    def _menjin_access_view(
        access: MenjinAccessSearchResult, requested_name: str, gate_name: str | None,
        page: int, title: str, scope: dict[str, Any],
    ) -> tuple[str, SourceReadView]:
        if access.status != "ok":
            _, _, summary = _SOURCE_ERRORS.get(access.status, _SOURCE_ERRORS["upstream_error"])
            return access.status, SourceReadView(summary=summary, scope=scope)
        if access.page != page:
            return "protocol_error", SourceReadView(
                summary="来源返回的进出记录页码不一致。", scope=scope,
            )
        if any(
            item.name.strip().casefold() != requested_name.casefold()
            or gate_name is not None and not any(
                value is not None and gate_name_key(value) == gate_name_key(gate_name)
                for value in (item.in_gate, item.out_gate)
            )
            for item in access.items
        ):
            return "protocol_error", SourceReadView(
                summary="来源记录的人员名称或进出门岗与所问范围不符。", scope=scope,
            )
        items = [
            item.model_dump(
                include={
                    "name",
                    "type_label",
                    "org_name",
                    "in_time",
                    "in_gate",
                    "out_time",
                    "out_gate",
                    "staying",
                    "duration_minutes",
                    "person_num",
                }
            )
            for item in access.items
        ]
        coverage = _coverage(
            access.page,
            access.page_size,
            access.total,
            len(items),
            has_more=access.page < access.total_pages,
            basis="source_total_pages",
            raw_count=access.raw_count,
            distinct_count=len(items),
        )
        return "ok", _page_view(
            title,
            items,
            coverage,
            observed_at=access.synced_at,
            scope=scope,
        )

    async def _tijian_read(
        self,
        principal: Principal,
        operation: str,
        arguments: dict[str, Any],
    ) -> tuple[str, SourceReadView | None]:
        if self._tijian is None:
            return "not_configured", None
        integers: dict[str, int] = {}
        for name in ("event_id", "institution_id", "page", "page_size"):
            if name not in arguments:
                continue
            value = arguments[name]
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not 1 <= value <= _TIJIAN_MAX_SAFE_INT
                or (isinstance(value, float) and not value.is_integer())
            ):
                return "protocol_error", None
            integers[name] = int(value)

        event_id = integers.get("event_id")
        shanghai = ZoneInfo("Asia/Shanghai")
        status_labels = {"draft": "草稿", "published": "已发布", "closed": "已关闭"}
        phase_labels = {
            "not_started": "未开始",
            "open": "报名中",
            "ended": "已截止",
        }

        def fmt_ms(ms: int) -> str:
            return datetime.fromtimestamp(ms / 1000, tz=shanghai).strftime("%Y-%m-%d %H:%M")

        def fmt_event(ev: TijianEventSummary) -> dict[str, Any]:
            return {
                "id": ev.id,
                "title": ev.title,
                "status": ev.status,
                "status_label": status_labels[ev.status],
                "phase": ev.phase,
                "phase_label": phase_labels[ev.phase] if ev.phase else status_labels[ev.status],
                "start_at": fmt_ms(ev.start_at),
                "end_at": fmt_ms(ev.end_at),
            }

        if operation == "list_events":
            res = await self._tijian.list_events(principal, status=arguments.get("status"))
            if res.status != "ok":
                return res.status, None
            items = [
                {
                    **fmt_event(item),
                    "description": item.description,
                    "institution_count": item.institution_count,
                    "quota_total": item.quota_total,
                    "registration_count": item.registration_count,
                    "remaining_total": item.remaining_total,
                }
                for item in res.items
            ]
            pub_count = sum(1 for item in res.items if item.status == "published")
            summary = (
                f"共查询到 {len(items)} 场体检活动（其中 {pub_count} 场已发布）"
                if items
                else "当前暂无体检活动"
            )
            return "ok", SourceReadView(
                summary=summary,
                scope={"kind": "approved_pilot", "label": "全部体检活动"},
                data={"tijian_kind": "events", "items": items},
                observed_at=res.synced_at,
                coverage=SourceCoverage(
                    total=len(items), returned_count=len(items), has_more=False,
                ),
            )

        if operation == "get_event":
            detail = (
                await self._tijian.get_event(principal, event_id)
                if event_id is not None
                else await self._tijian.get_current_event(principal)
            )
            if detail.status != "ok":
                return detail.status, None
            if detail.event is None:
                return "ok", SourceReadView(
                    summary="当前暂无已发布的体检活动",
                    scope={"kind": "approved_pilot"},
                    data={"tijian_kind": "event_detail", "event": None, "institutions": []},
                    observed_at=detail.synced_at,
                )
            ev_dict = fmt_event(detail.event)
            insts = [item.model_dump() for item in detail.institutions]
            quota_total = sum(item.quota for item in detail.institutions)
            reg_total = sum(item.count for item in detail.institutions)
            rem_total = max(quota_total - reg_total, 0)
            return "ok", SourceReadView(
                summary=(
                    f"{detail.event.title}（{ev_dict['phase_label']}）："
                    f"{len(insts)} 家体检机构，已报名 {reg_total}/{quota_total} 人，"
                    f"剩余 {rem_total} 名额"
                ),
                scope={"kind": "approved_pilot", "label": detail.event.title},
                data={
                    "tijian_kind": "event_detail",
                    "event": {**ev_dict, "description": detail.event.description},
                    "totals": {
                        "registrations": reg_total,
                        "quota": quota_total,
                        "remaining": rem_total,
                    },
                    "institutions": insts,
                },
                observed_at=detail.synced_at,
            )

        if operation == "get_stats":
            stats = await self._tijian.get_stats(principal, event_id=event_id)
            if stats.status != "ok":
                return stats.status, None
            if stats.event is None or stats.totals is None:
                return "ok", SourceReadView(
                    summary="当前暂无可统计的体检活动",
                    scope={"kind": "approved_pilot"},
                    data={"tijian_kind": "stats", "event": None},
                    observed_at=stats.synced_at,
                )
            ev_dict = fmt_event(stats.event)
            totals = stats.totals
            rate_pct = (
                round(totals.registrations / totals.quota * 100, 1) if totals.quota > 0 else None
            )
            registration_summary = (
                f"已报名 {totals.registrations}/{totals.quota} 人（报名率 {rate_pct:.1f}%）"
                if rate_pct is not None
                else f"已报名 {totals.registrations} 人（无总名额，报名率不适用）"
            )
            return "ok", SourceReadView(
                summary=(
                    f"{stats.event.title}（{ev_dict['phase_label']}）：{registration_summary}，"
                    f"剩余 {totals.remaining} 名额，今日新增 {totals.today} 人"
                ),
                scope={"kind": "approved_pilot", "label": stats.event.title},
                data={
                    "tijian_kind": "stats",
                    "event": ev_dict,
                    "totals": {**totals.model_dump(), "rate_pct": rate_pct},
                    "institutions": [item.model_dump() for item in stats.institutions],
                    "departments": [item.model_dump() for item in stats.departments],
                    "gender": stats.gender.model_dump() if stats.gender is not None else None,
                    "age_groups": [item.model_dump() for item in stats.age_groups],
                    "daily": [item.model_dump() for item in stats.daily],
                    "breakdown": [item.model_dump() for item in stats.breakdown],
                },
                observed_at=stats.synced_at,
            )

        if operation == "list_registrations":
            regs = await self._tijian.list_registrations(
                principal,
                event_id=event_id,
                institution_id=integers.get("institution_id"),
                institution_name=arguments.get("institution_name"),
                department_name=arguments.get("department_name"),
                gender=arguments.get("gender"),
                keyword=arguments.get("keyword"),
                page=integers.get("page", 1),
                page_size=integers.get("page_size", 50),
            )
            if regs.status != "ok":
                return regs.status, None
            if regs.event is None:
                return "ok", SourceReadView(
                    summary="当前暂无体检活动及报名记录",
                    scope={"kind": "approved_pilot"},
                    data={"tijian_kind": "registrations", "event": None, "items": []},
                    observed_at=regs.synced_at,
                )
            ev_dict = fmt_event(regs.event)
            source_labels = {"self": "自助报名", "admin": "后台录入"}
            items = [
                {
                    "id": item.id,
                    "name": item.name,
                    "gender": item.gender,
                    "age": item.age,
                    "department_name": item.department_name,
                    "institution_name": item.institution_name,
                    "id_card_masked": item.id_card_masked,
                    "phone": mask_phone(item.phone),
                    "source": source_labels[item.source],
                    "created_at": fmt_ms(item.created_at),
                }
                for item in regs.items
            ]
            coverage = _coverage(
                regs.page,
                regs.page_size,
                regs.total,
                len(items),
                distinct_count=len(items),
            )
            return "ok", SourceReadView(
                summary=_page_summary(f"{regs.event.title} 报名名单", coverage),
                scope={"kind": "approved_pilot", "label": regs.event.title},
                data={
                    "tijian_kind": "registrations",
                    "event": ev_dict,
                    "items": items,
                },
                observed_at=regs.synced_at,
                coverage=coverage,
            )

        return "not_configured", None

    async def _memo_view(
        self, principal: Principal, arguments: dict[str, Any], selected: DeskMemoItem | None = None,
    ) -> SourceReadView:
        records = [selected] if selected is not None else await self._memos.list_memos(principal)
        items = [
            record.model_dump(
                mode="json", include={"content", "tag", "done", "created_at", "updated_at"}
            )
            for record in records
            if ("done" not in arguments or arguments["done"] is record.done)
            and ("tag" not in arguments or arguments["tag"] == record.tag)
        ]
        page = items[:30]
        return SourceReadView(
            summary=f"本人备忘录符合条件共 {len(items)} 条，展示 {len(page)} 条",
            data={"items": page},
            scope=_SELF,
            coverage=SourceCoverage(
                total=len(items),
                raw_count=len(records),
                distinct_count=len(items),
                returned_count=len(page),
                truncated=len(page) < len(items),
            ),
        )
