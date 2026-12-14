"""Combine the caller's command-center API and dashboard within one binding revision."""

from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from collections.abc import Iterable
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from time import monotonic
from typing import Any, Literal

import httpx
from cryptography.exceptions import InvalidTag
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError

from app.infra.adapters.http_log_filter import filter_transport_logs, private_transport_logs
from app.infra.adapters.zhzx import dashboard
from app.infra.adapters.zhzx.dashboard import ReadError as _ReadError
from app.ports.auth import CredentialSnapshot, CredentialStoreError, Principal
from app.ports.credential_binding import CredentialBindingStorePort, PasswordBindingCredential
from app.ports.desk_zhzx import (
    DeskZhzxStatus,
    ZhzxCustodyDayItem,
    ZhzxCustodyTrendResult,
    ZhzxPageResult,
    ZhzxRosterResult,
    ZhzxRowLevel,
    ZhzxSituationResult,
    ZhzxToken,
    ZhzxUnitItem,
    clean_person_name,
    zhzx_today,
)
from app.ports.system_entry import EntryPasswordReaderPort, SystemEntryError

_LOG = logging.getLogger("uvicorn.error.desk_zhzx")
_EARLY_REFRESH = timedelta(seconds=60)
_PAGE_LIMIT = 200
_DAILY_REPORTS = "daily-reports"
expected_zhzx_binding_version: ContextVar[str | None] = ContextVar(
    "personal_agent_zhzx_binding_version", default=None,
)
_MESSAGES: dict[DeskZhzxStatus, str] = {
    "unbound": "请先绑定本人指挥中心账号。",
    "expired": "指挥中心会话已失效，请核对本人绑定。",
    "permission_denied": "当前账号没有此模块的查询权限。",
    "timeout": "指挥中心查询超时。",
    "upstream_error": "指挥中心暂不可用。",
    "protocol_error": "指挥中心返回的数据格式不符合查询合同。",
}

type _Json = dict[str, Any]
type _Params = dict[str, str | int | None]
type _Owner = tuple[str, str]
type _BindingKey = tuple[str, str, str, int]


class _BearerTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        # The connection pool is shared. The upstream browser session must never be shared.
        request.headers.pop("cookie", None)
        response = await super().handle_async_request(request)
        response.headers.pop("set-cookie", None)
        return response


def _entry_error(error: SystemEntryError) -> _ReadError:
    if error.code == "entry_not_bound":
        return _ReadError("unbound")
    if error.code == "entry_credentials_rejected":
        return _ReadError("expired")
    if error.code == "entry_timeout":
        return _ReadError("timeout")
    if error.code == "entry_invalid_response":
        return _ReadError("protocol_error")
    return _ReadError("upstream_error")


def _binding_key(snapshot: CredentialSnapshot) -> _BindingKey:
    return (
        snapshot.tenant_id, snapshot.ai_user_id, snapshot.binding_id, snapshot.binding_revision,
    )


def _object(value: object) -> _Json:
    if not isinstance(value, dict):
        raise _ReadError("protocol_error")
    return value


def _rows(value: object) -> list[_Json]:
    if not isinstance(value, list):
        raise _ReadError("protocol_error")
    return [_object(row) for row in value]


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _count(value: object) -> int | None:
    if value is None or type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        try:
            return int(value)
        except ValueError:
            raise _ReadError("protocol_error") from None
    raise _ReadError("protocol_error")


def _sum_counts(rows: list[_Json], field: str) -> int | None:
    counts = [count for row in rows if (count := _count(row.get(field))) is not None]
    return sum(counts) if counts else None


def _names(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(name.strip() for name in value if _text(name)))


def _unit_rows(rows: list[_Json]) -> list[_Json]:
    by_unit: dict[tuple[str | None, str], _Json] = {}
    for row in rows:
        unit = _text(row.get("unit"))
        if unit and row.get("row_level") != "prison":
            by_unit.setdefault((_text(row.get("prison")), unit.strip()), row)
    return list(by_unit.values())


def _prison_rows(rows: list[_Json]) -> list[_Json]:
    by_prison: dict[str | None, _Json] = {}
    for row in rows:
        if row.get("row_level") == "prison":
            by_prison.setdefault(_text(row.get("prison")), row)
    return list(by_prison.values())


def _district_rows(rows: list[_Json]) -> list[_Json]:
    districts = [row for row in rows if row.get("row_level") == "district"]
    return _unit_rows(districts) + [row for row in districts if not _text(row.get("unit"))]


def _daily_totals(
    day: str, rows: list[_Json], *, unit_filtered: bool = False,
) -> ZhzxCustodyDayItem:
    prisons = _prison_rows(rows)
    units = _unit_rows(rows)
    # For a day with visible prison summaries, count those summaries once.
    totals = units if unit_filtered else prisons or _district_rows(rows)
    leader_rows = units if unit_filtered else prisons
    return ZhzxCustodyDayItem(
        date=day,
        registered=_sum_counts(totals, "在册"),
        in_custody=_sum_counts(totals, "实际在押"),
        duty_leader=next(
            (leader for row in leader_rows if (leader := _text(row.get("duty_leader")))), None,
        ),
        unit_count=len(units),
    )


def _partial_count_message(days: Iterable[list[_Json]]) -> str | None:
    for rows in days:
        selected = _prison_rows(rows) or _district_rows(rows)
        for field in ("在册", "实际在押"):
            missing = [row.get(field) is None for row in selected]
            if any(missing) and not all(missing):
                return "部分人数未上报，合计仅包含已有数值。"
    return None


def _group_days(rows: list[_Json]) -> dict[str, list[_Json]]:
    grouped: dict[str, list[_Json]] = defaultdict(list)
    for row in rows:
        day = _text(row.get("date"))
        if day is None:
            raise _ReadError("protocol_error")
        grouped[day].append(row)
    return grouped


def _police_text(value: object) -> str | None:
    return str(value) if type(value) is int else _text(value)


_POLICE_COUNT_RE = re.compile(r"(?:(?:值班|备勤)?警力\s*[:：]?\s*)?([0-9]+)\s*[人名]?")


def _police(rows: list[_Json], field: str, *, prison: bool) -> str | None:
    values = [text for row in rows if (text := _police_text(row.get(field))) is not None]
    if not values:
        return None
    if prison or len(rows) == 1:
        return "、".join(values)
    missing = len(rows) - len(values)
    total = 0
    unmatched = 0
    for value in values:
        match = _POLICE_COUNT_RE.fullmatch(value.strip())
        if match is not None:
            total += int(match[1])
        else:
            unmatched += 1
    if unmatched < len(values):
        notes: list[str] = []
        if unmatched:
            notes.append(f"{unmatched} 单位非数字填报")
        if missing:
            notes.append(f"{missing} 单位未填报")
        return f"{total} 人（另有 {'、'.join(notes)}）" if notes else f"{total} 人"
    return "、".join(values)


def _units(rows: list[_Json]) -> list[ZhzxUnitItem]:
    items = []
    for row in _unit_rows(rows):
        leader = _text(row.get("duty_leader"))
        # Remove parenthetical titles before splitting, including titles containing spaces.
        cleaned = clean_person_name(leader or "")
        names = list(dict.fromkeys(filter(None, re.split(r"[、,，;；\s]+", cleaned))))
        items.append(ZhzxUnitItem(
            unit=row["unit"].strip(), duty_leader=leader, leader_names=names,
            registered=_count(row.get("在册")), in_custody=_count(row.get("实际在押")),
            duty_police=_police_text(row.get("duty_police")),
            reserve_police=_police_text(row.get("reserve_police")),
            row_level=_text(row.get("row_level")),
        ))
    return items


class DeskZhzxReader:
    def __init__(
        self, *, base_url: str, timeout_seconds: float,
        binding_store: CredentialBindingStorePort, password_reader: EntryPasswordReaderPort,
    ) -> None:
        self._base_url = base_url
        self._bindings = binding_store
        self._passwords = password_reader
        self._tokens: dict[_Owner, tuple[_BindingKey, ZhzxToken]] = {}
        self._web_sessions: dict[_Owner, tuple[_BindingKey, httpx.Cookies]] = {}
        self._locks: dict[_Owner, asyncio.Lock] = {}
        filter_transport_logs()
        self._client = httpx.AsyncClient(
            base_url=base_url, trust_env=False, follow_redirects=False, timeout=timeout_seconds,
            transport=_BearerTransport(
                trust_env=False,
                limits=httpx.Limits(max_connections=100, max_keepalive_connections=0),
            ),
        )

    async def close(self) -> None:
        self._tokens.clear()
        self._web_sessions.clear()
        await self._client.aclose()

    async def verify_and_login(self, credential: PasswordBindingCredential) -> ZhzxToken:
        started = datetime.now(UTC)
        try:
            data = await self._request(
                "login", method="POST",
                body={"username": credential.login_id.get_secret_value(),
                      "password": credential.password.get_secret_value()},
            )
            token = data.get("token")
            if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
                raise _ReadError("protocol_error")
            raw_expiry = data.get("expires_at")
            if raw_expiry is not None:
                if not isinstance(raw_expiry, str):
                    raise _ReadError("protocol_error")
                expiration = datetime.fromisoformat(raw_expiry)
                if expiration.tzinfo is None or expiration <= started:
                    raise _ReadError("protocol_error")
            else:
                hours = data.get("expires_in_hours", 8)
                if type(hours) not in {int, float} or not 0 < hours <= 8:
                    raise _ReadError("protocol_error")
                expiration = started + timedelta(hours=hours)
            return ZhzxToken(SecretStr(token), expiration)
        except (ValueError, OverflowError):
            raise SystemEntryError("entry_invalid_response") from None
        except _ReadError as error:
            if error.status in {"expired", "permission_denied"} or error.http_status == 400:
                raise SystemEntryError("entry_credentials_rejected") from None
            if error.status == "timeout":
                raise SystemEntryError("entry_timeout") from None
            if error.status == "protocol_error":
                raise SystemEntryError("entry_invalid_response") from None
            raise SystemEntryError("entry_upstream_http_error") from None

    async def save_bound_session(self, binding: CredentialSnapshot, token: ZhzxToken) -> None:
        key = _binding_key(binding)
        owner = (binding.tenant_id, binding.ai_user_id)
        async with self._locks.setdefault(owner, asyncio.Lock()):
            await self._replace_token(owner, key, token)

    async def _replace_token(self, owner: _Owner, key: _BindingKey, token: ZhzxToken) -> None:
        previous = self._tokens.get(owner)
        self._tokens[owner] = (key, token)
        if previous is not None:
            old_token = previous[1]
            if (
                old_token.expires_at > datetime.now(UTC)
                and old_token.value.get_secret_value() != token.value.get_secret_value()
            ):
                await self._logout(old_token)

    async def clear_bound_session(self, principal: Principal) -> None:
        owner = (principal.org_ctx.tenant_id, principal.ai_user_id)
        async with self._locks.setdefault(owner, asyncio.Lock()):
            self._web_sessions.pop(owner, None)
            previous = self._tokens.pop(owner, None)
            if previous is not None and previous[1].expires_at > datetime.now(UTC):
                await self._logout(previous[1])

    async def revoke_token(self, token: ZhzxToken, *, principal: Principal) -> None:
        owner = (principal.org_ctx.tenant_id, principal.ai_user_id)
        async with self._locks.setdefault(owner, asyncio.Lock()):
            current = self._tokens.get(owner)
            if (
                current is not None
                and current[1].value.get_secret_value() == token.value.get_secret_value()
            ):
                return
            await self._logout(token)

    async def _logout(self, token: ZhzxToken) -> None:
        try:
            await self._request("logout", method="POST", token=token)
        except _ReadError as error:
            # The local binding/cache changes independently of upstream availability.
            _LOG.warning("op=logout status=%s http_status=%s", error.status, error.http_status)

    async def _scope(self, principal: Principal) -> _BindingKey:
        tenant_id = principal.org_ctx.tenant_id
        expected = expected_zhzx_binding_version.get()
        try:
            if expected is not None:
                binding = await self._bindings.get_password_binding(
                    principal.ai_user_id, "zhzx", tenant_id=tenant_id,
                )
                if not binding.bound:
                    raise _ReadError("unbound")
            snapshot = await self._bindings.snapshot(
                principal.ai_user_id, "zhzx", tenant_id=tenant_id,
            )
        except (CredentialStoreError, SQLAlchemyError, ValueError):
            raise _ReadError("upstream_error") from None
        version = f"{snapshot.binding_id}:{snapshot.binding_revision}"
        if snapshot.absent or (
            expected is not None and expected != version
        ):
            raise _ReadError("unbound")
        return _binding_key(snapshot)

    async def _check_scope(self, principal: Principal, key: _BindingKey) -> None:
        if await self._scope(principal) != key:
            raise _ReadError(
                "unbound" if expected_zhzx_binding_version.get() is not None else "expired",
            )

    async def _credential(
        self, principal: Principal, key: _BindingKey,
    ) -> PasswordBindingCredential:
        try:
            credential = await self._passwords.load_password_for_entry(
                principal.ai_user_id, "zhzx", tenant_id=principal.org_ctx.tenant_id,
            )
            await self._check_scope(principal, key)
            return credential
        except SystemEntryError as error:
            raise _entry_error(error) from None
        except (CredentialStoreError, SQLAlchemyError, InvalidTag, ValueError, TypeError):
            raise _ReadError("upstream_error") from None

    async def _web_login(
        self, principal: Principal, key: _BindingKey, client: httpx.AsyncClient,
    ) -> httpx.Cookies:
        owner = (key[0], key[1])
        async with self._locks.setdefault(owner, asyncio.Lock()):
            await self._check_scope(principal, key)
            cached = self._web_sessions.get(owner)
            if cached and cached[0] == key:
                client.cookies.update(cached[1])
                return cached[1]
            credential = await self._credential(principal, key)
            await dashboard.login(client, credential)
            await self._check_scope(principal, key)
            cookies = httpx.Cookies(client.cookies)
            self._web_sessions[owner] = (key, cookies)
            return cookies

    async def _boards(
        self, principal: Principal, key: _BindingKey, dates: list[date],
    ) -> dict[date, dashboard.Dashboard]:
        started = monotonic()
        cookies = None
        status: DeskZhzxStatus = "upstream_error"
        try:
            with private_transport_logs():
                async with httpx.AsyncClient(
                    base_url=self._base_url, timeout=self._client.timeout,
                    trust_env=False, follow_redirects=False,
                ) as client:
                    cookies = await self._web_login(principal, key, client)
                    pages = {}
                    for index in range(0, len(dates), 4):
                        if index:
                            await self._check_scope(principal, key)
                        batch = dates[index:index + 4]
                        results = await asyncio.gather(
                            *(dashboard.read(client, day) for day in batch),
                            return_exceptions=True,
                        )
                        for day, value in zip(batch, results, strict=True):
                            if isinstance(value, BaseException):
                                raise value
                            if value.totals is None or value.units is None:
                                _LOG.warning(
                                    "op=dashboard status=protocol_error totals_ok=%s units_ok=%s",
                                    value.totals is not None, value.units is not None,
                                )
                            pages[day] = value
                    status = "ok"
                    return pages
        except _ReadError as error:
            status = error.status
            if status == "expired" and cookies is not None:
                owner = (key[0], key[1])
                current = self._web_sessions.get(owner)
                if current and current[1] is cookies:
                    self._web_sessions.pop(owner)
            raise
        except httpx.TimeoutException:
            status = "timeout"
            raise _ReadError(status) from None
        except (ValueError, KeyError, TypeError, OverflowError, httpx.DecodingError):
            status = "protocol_error"
            raise _ReadError(status) from None
        except (httpx.RequestError, httpx.InvalidURL):
            raise _ReadError(status) from None
        finally:
            _LOG.info(
                "op=dashboard status=%s pages=%d elapsed_ms=%d",
                status, len(dates), (monotonic() - started) * 1000,
            )

    async def _trend_days(
        self, principal: Principal, key: _BindingKey, grouped: dict[str, list[_Json]],
        start: date, end: date, unit: str | None,
    ) -> list[ZhzxCustodyDayItem]:
        dates = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        # A page covers one day of unit rows but seven days of official totals.
        pages = await self._boards(principal, key, dates if unit else dates[::-7])
        totals: dict[date, dashboard.Counts] = {}
        if unit:
            matches = [
                row for rows in grouped.values() for row in _unit_rows(rows)
                if row["unit"].strip() == unit.strip()
            ]
            if len({_text(row.get("prison")) for row in matches}) > 1:
                raise _ReadError("protocol_error")
        else:
            for page in pages.values():
                if page.totals is None:
                    raise _ReadError("protocol_error")
                totals.update(page.totals)
        items = []
        for day in dates:
            label = day.isoformat()
            rows = grouped.get(label, [])
            if unit:
                rows = [row for row in _unit_rows(rows) if row["unit"].strip() == unit.strip()]
                units = pages[day].units
                if units is None:
                    raise _ReadError("protocol_error")
                counts = units.get(unit.strip(), dashboard.Counts())
            else:
                counts = totals[day]
            item = _daily_totals(label, rows, unit_filtered=bool(unit))
            item.registered, item.in_custody = counts.registered, counts.in_custody
            items.append(item)
        return items

    async def _session(
        self, principal: Principal, key: _BindingKey, *, rejected: ZhzxToken | None = None,
    ) -> ZhzxToken:
        owner = (key[0], key[1])
        async with self._locks.setdefault(owner, asyncio.Lock()):
            if expected_zhzx_binding_version.get() is not None:
                await self._check_scope(principal, key)
            cached = self._tokens.get(owner)
            if cached is not None and cached[0] == key:
                token = cached[1]
                if token is not rejected and token.expires_at > datetime.now(UTC) + _EARLY_REFRESH:
                    return token
            credential = await self._credential(principal, key)
            try:
                token = await self.verify_and_login(credential)
            except SystemEntryError as error:
                raise _entry_error(error) from None
            try:
                await self._check_scope(principal, key)
            except _ReadError:
                current = self._tokens.get(owner)
                if (
                    current is None
                    or current[1].value.get_secret_value() != token.value.get_secret_value()
                ):
                    await self._logout(token)
                raise
            await self._replace_token(owner, key, token)
            return token

    async def _request(
        self, op: str, *, method: Literal["GET", "POST"] = "GET", token: ZhzxToken | None = None,
        params: _Params | None = None, body: _Json | None = None,
    ) -> _Json:
        path = f"/api/auth/{op}/" if method == "POST" else f"/api/{op}/"
        headers = {"Authorization": f"Bearer {token.value.get_secret_value()}"} if token else None
        http_status = None
        status: DeskZhzxStatus = "upstream_error"
        started = monotonic()
        try:
            with private_transport_logs():
                response = await self._client.request(
                    method, path, json=body, headers=headers,
                    params={key: val for key, val in (params or {}).items() if val is not None},
                )
            http_status = response.status_code
            if http_status == 401:
                raise _ReadError("expired", http_status)
            if http_status == 403:
                raise _ReadError("permission_denied", http_status)
            if op == "logout" and http_status == 204:
                status = "ok"
                return {}
            if http_status != 200:
                raise _ReadError("upstream_error", http_status)
            payload = _object(response.json())
            code = payload.get("code")
            if type(code) is not int:
                raise _ReadError("protocol_error", http_status)
            if code != 0:
                status = (
                    "expired" if op == "login" and not 500 <= code < 600 else "upstream_error"
                )
                raise _ReadError(status, http_status)
            data = {} if op == "logout" else _object(payload.get("data"))
            status = "ok"
            return data
        except httpx.TimeoutException:
            status = "timeout"
            raise _ReadError(status) from None
        except (httpx.DecodingError, httpx.RemoteProtocolError, ValueError):
            status = "protocol_error"
            raise _ReadError(status, http_status) from None
        except (httpx.RequestError, httpx.InvalidURL):
            raise _ReadError(status) from None
        except _ReadError as error:
            status = error.status
            raise
        finally:
            _LOG.info(
                "op=%s status=%s elapsed_ms=%d http_status=%s",
                op, status, (monotonic() - started) * 1000, http_status,
            )

    async def _get(
        self, principal: Principal, key: _BindingKey, op: str, params: _Params,
    ) -> _Json:
        token = await self._session(principal, key)
        try:
            return await self._request(op, token=token, params=params)
        except _ReadError as error:
            if error.http_status != 401:
                raise
        fresh = await self._session(principal, key, rejected=token)
        return await self._request(op, token=fresh, params=params)

    async def _page(
        self, principal: Principal, key: _BindingKey, op: str, params: _Params,
        *, page: int, page_size: int,
    ) -> ZhzxPageResult:
        data = await self._get(principal, key, op, {**params, "page": page, "page_size": page_size})
        total = _count(data.get("total"))
        actual_page = _count(data.get("page"))
        actual_size = _count(data.get("page_size"))
        if actual_page != page or not actual_size or actual_size > page_size:
            raise _ReadError("protocol_error")
        items = _rows(data.get("results"))
        return ZhzxPageResult(
            status="ok", items=items, total=total, page=page, page_size=actual_size,
            has_more=page * actual_size < total if total is not None else len(items) == actual_size,
            synced_at=datetime.now(UTC).isoformat(),
        )

    async def _daily_rows(
        self, principal: Principal, key: _BindingKey, params: _Params,
    ) -> list[_Json]:
        result: list[_Json] = []
        page = 1
        page_size = _PAGE_LIMIT
        while True:
            current = await self._page(
                principal, key, _DAILY_REPORTS, params, page=page, page_size=page_size,
            )
            result.extend(current.items)
            if not current.has_more:
                return result
            if not current.items:
                raise _ReadError("protocol_error")
            page_size = current.page_size
            page += 1

    async def _roster(
        self, principal: Principal, key: _BindingKey, *, year: int, month: int,
        prison: str | None = None, day: str | None = None,
    ) -> ZhzxRosterResult:
        payload = await self._get(
            principal, key, "duty-roster", {"year": year, "month": month, "prison": prison},
        )
        items = _rows(payload.get("results"))
        total = _count(payload.get("total"))
        if total is None:
            raise _ReadError("protocol_error")
        if day is not None:
            items = [
                {**item, "rows": matching}
                for item in items
                if (matching := [row for row in _rows(item.get("rows")) if row.get("date") == day])
            ]
            total = len(items)
        return ZhzxRosterResult(
            status="ok", year=year, month=month, prison=prison, items=items, total=total,
            synced_at=datetime.now(UTC).isoformat(),
        )

    async def get_situation(
        self, principal: Principal, target_date: date | None = None,
    ) -> ZhzxSituationResult:
        today = zhzx_today()
        target = target_date or today
        previous = target - timedelta(days=1) if target > date.min else target
        day = target.isoformat()
        base = ZhzxSituationResult(
            status="ok", date=day, is_today=target == today, portal_url=self._base_url,
        )
        try:
            key = await self._scope(principal)
            daily, roster = await asyncio.gather(
                self._daily_rows(
                    principal, key, {"date": day},
                ),
                self._roster(principal, key, year=target.year, month=target.month, day=day),
                return_exceptions=True,
            )
            # A scope can permit just one module. Retain the available values in that case.
            for result in (daily, roster):
                if isinstance(result, BaseException) and (
                    not isinstance(result, _ReadError) or result.status != "permission_denied"
                    or isinstance(daily, BaseException) and isinstance(roster, BaseException)
                ):
                    raise result
            await self._check_scope(principal, key)
            grouped = _group_days(daily) if isinstance(daily, list) else {}
            rows = grouped.get(day, [])
            board = None
            notices = []
            if isinstance(daily, list):
                try:
                    board = (await self._boards(principal, key, [target]))[target]
                except _ReadError as error:
                    if error.status == "unbound":
                        raise
                    notices.append(
                        "无权读取人数展板。" if error.status == "permission_denied"
                        else "人数展板读取失败。" + _MESSAGES[error.status]
                    )
                await self._check_scope(principal, key)
            totals = board.totals if board else None
            if board and totals is None:
                notices.append("展板汇总人数格式异常。")
            current = totals[target] if totals else dashboard.Counts()
            prev = totals[previous] if totals else dashboard.Counts()
            prisons = _prison_rows(rows)
            districts = _district_rows(rows)
            roster_items = roster.items if isinstance(roster, ZhzxRosterResult) else []
            prison_name = next(
                (name for row in prisons + districts if (name := _text(row.get("prison")))), None,
            )
            matched = next(
                (item for item in roster_items if item.get("prison") == prison_name), None,
            )
            roster_item = (
                matched if prison_name is not None else next(iter(roster_items), None)
            )
            roster_row = roster_item["rows"][0] if roster_item else {}
            leaders = _names(roster_row.get("leaders"))
            units = _units(rows)
            by_name = {item.unit for item in units}
            unit_counts = board.units if board and len(by_name) == len(units) else None
            if board and unit_counts is None:
                notices.append("展板单位人数无法匹配。")
            unit_counts = unit_counts or {}
            for item in units:
                counts = unit_counts.get(item.unit, dashboard.Counts())
                item.registered, item.in_custody = counts.registered, counts.in_custody
            # The duty checker distinguishes invisible daily data from a missing duty entry.
            if units or ((prisons or districts) and not isinstance(roster, _ReadError)):
                for name, counts in unit_counts.items():
                    if name not in by_name:
                        units.append(ZhzxUnitItem(
                            unit=name, registered=counts.registered, in_custody=counts.in_custody,
                        ))
            if isinstance(daily, _ReadError) or isinstance(roster, _ReadError):
                notices.append(_MESSAGES["permission_denied"])
            return ZhzxSituationResult(
                status="ok", date=day, is_today=target == today, portal_url=self._base_url,
                registered_total=current.registered, in_custody_total=current.in_custody,
                prev_registered_total=prev.registered, prev_in_custody_total=prev.in_custody,
                commander=_text(roster_row.get("commander")),
                duty_leader=_daily_totals(day, rows).duty_leader or (
                    "，".join(leaders) if leaders else None
                ),
                duty_police=_police(prisons or districts, "duty_police", prison=bool(prisons)),
                reserve_police=_police(
                    prisons or districts, "reserve_police", prison=bool(prisons),
                ),
                roster_leaders=leaders, roster_officers=_names(roster_row.get("officers")),
                units=units,
                data_level="prison" if prisons else "district" if districts or units else "none",
                synced_at=datetime.now(UTC).isoformat(),
                message=" ".join(notice for notice in notices if notice) or None,
            )
        except _ReadError as error:
            return base.model_copy(
                update={"status": error.status, "message": _MESSAGES[error.status]},
            )

    async def get_custody_trend(
        self, principal: Principal, *, date_from: date, date_to: date, unit: str | None = None,
    ) -> ZhzxCustodyTrendResult:
        start, end = date_from.isoformat(), date_to.isoformat()
        params: _Params = {
            "date_from": start, "date_to": end, "unit": unit,
            "row_level": "district" if unit else None,
        }
        try:
            key = await self._scope(principal)
            rows = await self._daily_rows(principal, key, params)
            days = await self._trend_days(
                principal, key, _group_days(rows), date_from, date_to, unit,
            )
            await self._check_scope(principal, key)
            return ZhzxCustodyTrendResult(
                status="ok", date_from=start, date_to=end, unit=unit,
                days=days, synced_at=datetime.now(UTC).isoformat(),
            )
        except _ReadError as error:
            return ZhzxCustodyTrendResult(
                status=error.status, date_from=start, date_to=end, unit=unit,
                message=_MESSAGES[error.status],
            )

    async def list_daily_reports(
        self, principal: Principal, *,
        date: str | None = None, date_from: str | None = None, date_to: str | None = None,
        unit: str | None = None, period: str | None = None, row_level: ZhzxRowLevel | None = None,
        page: int = 1, page_size: int = 20,
    ) -> ZhzxPageResult:
        params: _Params = {
            "date": date, "date_from": date_from, "date_to": date_to,
            "unit": unit, "period": period, "row_level": row_level,
        }
        return await self._list(
            principal, _DAILY_REPORTS, params, page=page, page_size=page_size,
            aggregate_days=date is None and date_from is not None and date_to is not None,
        )

    async def get_duty_roster(
        self, principal: Principal, *,
        year: int | None = None, month: int | None = None, prison: str | None = None,
        date: str | None = None,
    ) -> ZhzxRosterResult:
        selected = datetime.fromisoformat(date).date() if date is not None else zhzx_today()
        year, month = year or selected.year, month or selected.month
        try:
            key = await self._scope(principal)
            result = await self._roster(
                principal, key, year=year, month=month, prison=prison, day=date,
            )
            await self._check_scope(principal, key)
            return result
        except _ReadError as error:
            return ZhzxRosterResult(
                status=error.status, year=year, month=month, prison=prison,
                message=_MESSAGES[error.status],
            )

    async def list_duty_logs(
        self, principal: Principal, *, date_from: str | None = None, date_to: str | None = None,
        page: int = 1, page_size: int = 20,
    ) -> ZhzxPageResult:
        return await self._list(
            principal, "duty-logs", {"date_from": date_from, "date_to": date_to},
            page=page, page_size=page_size,
        )

    async def list_supervision(
        self, principal: Principal, *, status: str | None = None,
        approval_status: str | None = None, unit: str | None = None,
        date_from: str | None = None, date_to: str | None = None,
        page: int = 1, page_size: int = 20,
    ) -> ZhzxPageResult:
        return await self._list(
            principal, "supervision",
            {"status": status, "approval_status": approval_status, "unit": unit,
             "date_from": date_from, "date_to": date_to},
            page=page, page_size=page_size,
        )

    async def list_hazards(
        self, principal: Principal, *, year: int | None = None,
        is_closed: Literal["是", "否"] | None = None, responsible_unit: str | None = None,
        page: int = 1, page_size: int = 20,
    ) -> ZhzxPageResult:
        return await self._list(
            principal, "hazards", {"year": year, "is_closed": is_closed,
                                   "responsible_unit": responsible_unit},
            page=page, page_size=page_size,
        )

    async def list_reports(
        self, principal: Principal, *, status: str | None = None,
        date_from: str | None = None, date_to: str | None = None,
        page: int = 1, page_size: int = 20,
    ) -> ZhzxPageResult:
        return await self._list(
            principal, "reports", {"status": status, "date_from": date_from, "date_to": date_to},
            page=page, page_size=page_size,
        )

    async def _list(
        self, principal: Principal, op: str, params: _Params, *, page: int, page_size: int,
        aggregate_days: bool = False,
    ) -> ZhzxPageResult:
        try:
            key = await self._scope(principal)
            result = await self._page(principal, key, op, params, page=page, page_size=page_size)
            if aggregate_days:
                rows = (
                    await self._daily_rows(principal, key, params)
                    if result.has_more or page > 1 else result.items
                )
                grouped = _group_days(rows)
                start = date.fromisoformat(str(params["date_from"]))
                end = date.fromisoformat(str(params["date_to"]))
                unit = _text(params.get("unit"))
                # API unit search is fuzzy. Only an exact, unique scope maps to the board.
                exact_scope = not params.get("unit") or (
                    unit is not None and bool(rows) and all(
                        row.get("row_level") == "district"
                        and str(row.get("unit") or "").strip() == unit.strip()
                        for row in rows
                    )
                )
                if not exact_scope:
                    # Retain the raw page, but never attribute a fuzzy match to one unit.
                    result.message = "未匹配到唯一准确单位，无法核实该单位的逐日人数。"
                elif (
                    not params.get("period") and not params.get("row_level")
                    and 0 <= (end - start).days < 31
                ):
                    try:
                        result.daily_totals = await self._trend_days(
                            principal, key, grouped, start, end, unit,
                        )
                    except _ReadError as error:
                        if error.status == "unbound":
                            raise
                        result.message = "人数展板读取失败。" + _MESSAGES[error.status]
                else:
                    result.daily_totals = [
                        _daily_totals(day, items) for day, items in sorted(grouped.items())
                    ]
                    result.message = _partial_count_message(grouped.values())
            await self._check_scope(principal, key)
            return result
        except _ReadError as error:
            return ZhzxPageResult(
                status=error.status, page=page, page_size=page_size,
                message=_MESSAGES[error.status],
            )
