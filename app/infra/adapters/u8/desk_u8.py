"""Read and normalize the two U8 home budget components."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from decimal import Decimal, DecimalException
from math import isfinite
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.infra.auth.u8 import U8CardApiError, U8Context, U8Login
from app.infra.system_entry.u8_session import U8BindingScope, U8CardSessionStore
from app.ports.auth import CredentialStoreError, Principal
from app.ports.desk import (
    U8BudgetMonthItem,
    U8BudgetNameSource,
    U8BudgetResult,
    U8BudgetRow,
    U8BudgetSnapshot,
    U8BudgetSummary,
    U8BudgetTotalRow,
    U8SessionCreateResult,
)
from app.ports.system_entry import EntryPasswordReaderPort, SystemEntryError, U8CaptchaAnswer

_LOG = logging.getLogger("uvicorn.error.desk_u8")
_STORAGE_ERRORS = (RedisError, SQLAlchemyError, CredentialStoreError)
_NAME_FIELDS: tuple[tuple[str, U8BudgetNameSource], ...] = (
    ("XMMC", "xmmc"), ("XM", "xm"), ("ABSTRACT", "abstract"),
)


class DeskU8Reader:
    def __init__(
        self, *, sessions: U8CardSessionStore, password_reader: EntryPasswordReaderPort,
        u8_login: U8Login,
    ) -> None:
        self._sessions = sessions
        self._password_reader = password_reader
        self._u8_login = u8_login

    async def get_budget(
        self, principal: Principal, *, expected_binding_version: str | None = None,
    ) -> U8BudgetResult:
        started = time.monotonic()
        try:
            result = await self._get_budget(principal, expected_binding_version)
        except _STORAGE_ERRORS:
            _LOG.warning("op=budget status=unavailable stage=cache_or_binding")
            result = U8BudgetResult(status="upstream_error")
        _LOG.info("op=budget status=%s stage=result elapsed_ms=%d",
                  result.status, (time.monotonic() - started) * 1000)
        return result

    async def _get_budget(
        self, principal: Principal, expected_binding_version: str | None,
    ) -> U8BudgetResult:
        tenant_id = principal.org_ctx.tenant_id
        user_id = principal.ai_user_id
        scope = await self._sessions.current_scope(tenant_id, user_id)
        if scope is None or (
            expected_binding_version is not None
            and scope.binding_version != expected_binding_version
        ):
            return U8BudgetResult(status="unbound")
        session = await self._sessions.get_session(scope)
        if session is None:
            return await self._captcha_result(scope, expected_binding_version)

        retried = False
        while True:
            if session.pending_token is not None:
                return U8BudgetResult(status="upstream_error")
            stage = "context"
            try:
                ctx = await self._u8_login.get_context(session.token)
                stage = "schemes"
                schemes = await self._u8_login.list_budget_schemes(session.token, ctx)
                if schemes:
                    ysfa = ",".join(schemes)
                    stage = "components"
                    chart, table = await asyncio.gather(
                        self._u8_login.get_budget_component(
                            session.token, ctx, bcname="YSZXJD", ysfa=ysfa,
                        ),
                        self._u8_login.get_budget_component(
                            session.token, ctx, bcname="YSZXQKB", ysfa=ysfa,
                        ),
                    )
                    stage = "normalization"
                    snapshot = _normalize(ctx, schemes, chart, table)
                else:
                    snapshot = _empty_budget(ctx)
                break
            except U8CardApiError as exc:
                _LOG.info("op=budget status=%s stage=%s", exc.kind, stage)
                if exc.kind != "captcha_required":
                    return U8BudgetResult(status=exc.kind)
                expiry = await self._sessions.delete_session_if_matching(
                    scope, session.token_generation,
                )
                if expiry[0] == "busy":
                    return U8BudgetResult(status="upstream_error")
                if expiry[0] == "rotated":
                    if retried:
                        return U8BudgetResult(status="upstream_error")
                    session = expiry[1]
                    retried = True
                    continue
                return await self._captcha_result(scope, expected_binding_version)

        try:
            await self._sessions.publish_snapshot(scope, session.token_generation, snapshot)
        except _STORAGE_ERRORS:
            _LOG.warning("op=budget status=unavailable stage=cache_publish")
        return await self._for_current_scope(scope, U8BudgetResult(
            status="live", data=snapshot, synced_at=snapshot.synced_at,
        ), expected_binding_version)

    async def _captcha_result(
        self, scope: U8BindingScope, expected_binding_version: str | None,
    ) -> U8BudgetResult:
        if expected_binding_version is not None:
            return await self._for_current_scope(
                scope, U8BudgetResult(status="captcha_required"), expected_binding_version,
            )
        try:
            snapshot = await self._sessions.get_snapshot(scope)
        except RedisError:
            _LOG.warning("op=budget status=unavailable stage=cache_read")
            snapshot = None
        result = (
            U8BudgetResult(status="captcha_required") if snapshot is None else U8BudgetResult(
                status="stale_captcha_required", data=snapshot, synced_at=snapshot.synced_at,
            )
        )
        return await self._for_current_scope(scope, result, expected_binding_version)

    async def _for_current_scope(
        self, scope: U8BindingScope, result: U8BudgetResult, expected_binding_version: str | None,
    ) -> U8BudgetResult:
        current = await self._sessions.current_scope(scope.tenant_id, scope.ai_user_id)
        if current is None:
            return U8BudgetResult(status="unbound")
        if current != scope:
            return U8BudgetResult(
                status="unbound" if expected_binding_version is not None else "captcha_required",
            )
        return result

    async def create_session(
        self, principal: Principal, *, captcha: U8CaptchaAnswer,
    ) -> U8SessionCreateResult:
        tenant_id = principal.org_ctx.tenant_id
        user_id = principal.ai_user_id
        started = time.monotonic()
        try:
            async with self._sessions.poll_lock(tenant_id, user_id) as acquired:
                if not acquired:
                    raise SystemEntryError("entry_unavailable")
                scope = await self._sessions.current_scope(tenant_id, user_id)
                if scope is None:
                    raise SystemEntryError("entry_not_bound")
                credential = await self._password_reader.load_password_for_entry(
                    user_id, "u8", tenant_id=tenant_id,
                )
                token, expire_seconds = await self._u8_login.login_with_session(
                    credential, captcha=captcha,
                )
                await self._sessions.save_session_locked(scope, token, expire_seconds)
        except _STORAGE_ERRORS:
            _LOG.warning("op=session status=unavailable stage=cache_or_binding")
            raise SystemEntryError("entry_unavailable") from None
        _LOG.info("op=session status=ready stage=cache_write elapsed_ms=%d",
                  (time.monotonic() - started) * 1000)
        return U8SessionCreateResult()


def _empty_budget(ctx: U8Context) -> U8BudgetSnapshot:
    return U8BudgetSnapshot(
        fiscal_year=ctx.kjnd, schemes=[], months=[], rows=[],
        company_code=ctx.gsdm, company_name=ctx.gsmc,
        account_set_code=ctx.ztbh, account_set_name=ctx.ztmc,
        summary=U8BudgetSummary(
            total_amount=0.0, exec_amount=0.0, remaining_amount=0.0,
            exec_rate=0.0, remaining_rate=0.0,
        ),
        total_row=U8BudgetTotalRow(
            budget_amount=0.0, exec_amount=0.0, remaining_amount=0.0, exec_rate=None,
        ),
        synced_at=datetime.now(UTC).isoformat(),
    )


def _number(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise U8CardApiError("protocol_error")
    number = Decimal(str(value))
    if not number.is_finite():
        raise U8CardApiError("protocol_error")
    return number


def _as_float(number: Decimal) -> float:
    value = float(number)
    if not isfinite(value):
        raise U8CardApiError("protocol_error")
    return value


def _rate(amount: Decimal, total: Decimal) -> float | None:
    return _as_float(round(amount / total * 100, 2)) if total > 0 else None


def _month(item: dict[str, Any]) -> int:
    value = item["MONTH"]
    if type(value) is not int and not (isinstance(value, str) and value.isdecimal()):
        raise U8CardApiError("protocol_error")
    month = int(value)
    if not 1 <= month <= 12:
        raise U8CardApiError("protocol_error")
    return month


def _text(value: object) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None


def _project_name(item: dict[str, Any]) -> tuple[str, U8BudgetNameSource]:
    for field, source in _NAME_FIELDS:
        if name := _text(item.get(field)):
            return name, source
    return "未命名指标", "unknown"


def _normalize(
    ctx: U8Context, schemes: list[str], chart: dict[str, Any], table: dict[str, Any],
) -> U8BudgetSnapshot:
    try:
        total = chart["TOTAL"]
        chart_budget = _number(total["JE_ZJE"])
        summary = U8BudgetSummary(
            total_amount=_as_float(chart_budget),
            exec_amount=_as_float(_number(total["JE_ZX"])),
            remaining_amount=_as_float(_number(total["JE_YE"])),
            exec_rate=_as_float(_number(total["JE_ZXZB"])),
            remaining_rate=_as_float(_number(total["JE_YEZB"])),
        )
        months = []
        cumulative = Decimal(0)
        for item in sorted(chart["MONTHLIST"], key=_month):
            amount = _number(item["JE_ZX"])
            cumulative += amount
            monthly_rate = item.get("JE_ZXL")
            months.append(U8BudgetMonthItem(
                month=_month(item), exec_amount=_as_float(amount),
                monthly_rate=None if monthly_rate is None else _as_float(_number(monthly_rate)),
                cumulative_rate=_rate(cumulative, chart_budget),
            ))

        rows = []
        budget_total = exec_total = remaining_total = executed_for_rate = Decimal(0)
        for item in table["YSZXQKLIST"]:
            budget = _number(item["JE_ZJE"])
            executed = _number(item["JE_ZX"])
            remaining = _number(item["JE_YE"])
            budget_total += budget
            exec_total += executed
            remaining_total += remaining
            executed_for_rate += (
                executed + _number(item["JE_NCYSY"]) + _number(item["JE_ZT"])
                + _number(item["JE_SQ"])
            )
            name, source = _project_name(item)
            zbid = item["ZBID"]
            if type(zbid) not in (int, float, str) or not str(zbid).strip():
                raise U8CardApiError("protocol_error")
            rows.append(U8BudgetRow(
                zbid=str(zbid), name=name, name_source=source,
                department=_text(item.get("BMMC")) or _text(item.get("BM")),
                function_subject=_text(item.get("GNKMMC")) or _text(item.get("GNKM")),
                budget_amount=_as_float(budget), exec_amount=_as_float(executed),
                remaining_amount=_as_float(remaining),
                exec_rate=_as_float(_number(item["EXEC_RATE"])),
            ))
        total_row = U8BudgetTotalRow(
            budget_amount=_as_float(budget_total), exec_amount=_as_float(exec_total),
            remaining_amount=_as_float(remaining_total),
            exec_rate=_rate(executed_for_rate, budget_total),
        )
    except (DecimalException, KeyError, TypeError, ValueError, OverflowError):
        raise U8CardApiError("protocol_error") from None
    return U8BudgetSnapshot(
        fiscal_year=ctx.kjnd, schemes=schemes, summary=summary, months=months, rows=rows,
        company_code=ctx.gsdm, company_name=ctx.gsmc,
        account_set_code=ctx.ztbh, account_set_name=ctx.ztmc,
        total_row=total_row, synced_at=datetime.now(UTC).isoformat(),
    )
