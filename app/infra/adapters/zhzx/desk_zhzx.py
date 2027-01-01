"""Combine the caller's command-center API and dashboard within one binding revision."""

from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from time import monotonic
from typing import TYPE_CHECKING, Any, Literal

import httpx
from cryptography.exceptions import InvalidTag
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError

from app.evidence.coverage import CoverageProof4D, classify_field_observation
from app.evidence.envelope import ParameterProvenance, SubRequestProvenance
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

if TYPE_CHECKING:
    from app.evidence.attempt import EvidenceSink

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


@dataclass(slots=True)
class ZhzxReadContext:
    sink: EvidenceSink | None
    strict_day: str | None
    errors: int = 0
    daily_pages: tuple[int, ...] = ()
    daily_terminal: bool = False
    daily_pagination_incomplete: bool = False


zhzx_read_context: ContextVar[ZhzxReadContext | None] = ContextVar(
    "zhzx_read_context", default=None,
)
_DATE_KEYS = frozenset({"date", "date_from", "date_to", "dash_date"})
_FREE_TEXT_KEYS = frozenset({"unit", "prison", "responsible_unit", "period", "status"})
_SCOPE_KEYS = _DATE_KEYS | _FREE_TEXT_KEYS | frozenset({
    "year", "month", "page", "page_size", "row_level", "approval_status", "is_closed",
})
_STRICT_BOARD_NOTE = "展板固有附带前日等历史数据，已隔离，仅使用指定当日。"


def _canonical_day(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return day if day.isoformat() == value else None


def _valid_scope_value(key: str, value: object) -> bool:
    if key in _DATE_KEYS:
        return _canonical_day(value) is not None
    if key in _FREE_TEXT_KEYS:
        return isinstance(value, str) and bool(value.strip()) and len(value) <= 300
    if key == "approval_status":
        return value in ("auto", "approved", "pending", "rejected")
    if key == "is_closed":
        return value in ("是", "否")
    if key == "row_level":
        return value in ("prison", "district")
    return type(value) is int and value > 0


def _stamp(data: _Json, rows: list[_Json] | None = None) -> str | None:
    day = rows[0].get("date") if rows else None
    if rows and any(row.get("date") != day for row in rows):
        day = None
    # Echoed date filters alone do not establish an observation.
    for value in (data.get("observed_at"), data.get("synced_at"), day):
        if isinstance(value, str):
            try:
                datetime.fromisoformat(value)
            except ValueError:
                continue
            return value
    return None


def _filter_matches(key: str, actual: object, expected: object) -> bool:
    if key == "unit" and isinstance(actual, str) and isinstance(expected, str):
        return actual.strip() == expected.strip()
    return actual == expected


def _provenance(op: str, params: _Params, data: _Json | None) -> None:
    context = zhzx_read_context.get()
    if context is None or context.sink is None:
        return
    sink = context.sink
    sent = {k: v for k, v in params.items() if k in _SCOPE_KEYS and _valid_scope_value(k, v)}
    requested = {
        k: v for k, v in sink.requested.items() if k in _SCOPE_KEYS and _valid_scope_value(k, v)
    }
    effective: _Json = {}
    observed_at = None
    if data is None:
        context.errors += 1
    else:
        # Only echoed filters and verified response dimensions are evidence of effective scope.
        for key in sorted(sent.keys() & data.keys()):
            actual = _count(data[key]) if key in {"page", "page_size"} else data[key]
            if not _filter_matches(key, actual, sent[key]):
                note = f"指挥中心 {op} 回显的 {key} 与实发值不一致。"
                if note not in sink.gaps:
                    sink.gaps.append(note)
                if key != "page_size":
                    context.errors += 1
                if key in _FREE_TEXT_KEYS:
                    continue
            if _valid_scope_value(key, actual):
                effective[key] = actual
        rows = data.get("results")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            rows = None
        stamp = _stamp(data, rows)
        if stamp:
            observed_at = datetime.fromisoformat(stamp)
            if _canonical_day(stamp):
                # Midnight encodes date precision only, not an observed time of day.
                effective["observed_at_precision"] = "day"
        if rows:
            for key in (
                "date", "unit", "row_level", "period", "prison", "status", "approval_status",
                "is_closed", "responsible_unit", "date_from", "date_to",
            ):
                if key not in sent or (key in data and key not in effective):
                    continue
                expected = effective.get(key, sent[key])
                if key in ("date_from", "date_to"):
                    # A page can contradict an echoed range, but cannot prove its endpoints.
                    consistent = all(
                        _canonical_day(row.get("date")) is not None
                        and (
                            row["date"] >= expected if key == "date_from"
                            else row["date"] <= expected
                        )
                        for row in rows
                    )
                else:
                    consistent = all(
                        _filter_matches(key, row.get(key), expected)
                        and (key != "unit" or row.get("prison") == rows[0].get("prison"))
                        for row in rows
                    )
                    if consistent:
                        effective[key] = expected
                if not consistent:
                    effective.pop(key, None)
                    context.errors += 1
                    note = f"指挥中心 {op} 明细无法准确核实 {key} 筛选范围。"
                    if note not in sink.gaps:
                        sink.gaps.append(note)
    sink.provenance.append(SubRequestProvenance(
        source=f"zhzx.{op}", parameters=ParameterProvenance(requested, sent, effective or None),
        observed_at=observed_at, read_at=datetime.now(UTC),
    ))


def _has_count(value: dashboard.Counts | ZhzxCustodyDayItem) -> bool:
    return value.registered is not None or value.in_custody is not None


async def _read_board(client: httpx.AsyncClient, day: date) -> dashboard.Dashboard:
    params: _Params = {"dash_date": day.isoformat()}
    observed: _Json | None = None
    try:
        board = await dashboard.read(client, day)
        context = zhzx_read_context.get()
        if context and context.strict_day and board.totals is not None:
            board.totals = {day: board.totals[day]}
            if context.sink and _STRICT_BOARD_NOTE not in context.sink.gaps:
                context.sink.gaps.append(_STRICT_BOARD_NOTE)
        # The verified date control can be present even on an empty dashboard.
        observed = {}
        if (
            board.totals is not None and _has_count(board.totals[day])
            or board.units is not None and any(map(_has_count, board.units.values()))
        ):
            observed = {**params, "observed_at": day.isoformat()}
        return board
    finally:
        _provenance("dashboard", params, observed)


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
        context = zhzx_read_context.get()
        if context and context.strict_day and (
            len(dates) != 1 or dates[0].isoformat() != context.strict_day
        ):
            raise _ReadError("protocol_error")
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
                            *(_read_board(client, day) for day in batch),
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
        context = zhzx_read_context.get()
        if context and context.strict_day and (
            start != end or start.isoformat() != context.strict_day
        ):
            raise _ReadError("protocol_error")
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
                if (
                    context and context.sink and not rows and unit.strip() in units
                    and context.daily_pages
                ):
                    proof = classify_field_observation(
                        row_present=False, expected_object=True, pages=context.daily_pages,
                        has_more=False, exact_match=True, errors=context.errors,
                    )
                    context.sink.row_absence = proof
                    if proof.kind == "proven_row_absent":
                        context.sink.gaps.append(f"截至读取时点未发现所查单位在 {label} 的日报行。")
            else:
                counts = totals[day]
            item = _daily_totals(label, rows, unit_filtered=bool(unit))
            item.registered, item.in_custody = counts.registered, counts.in_custody
            items.append(item)
        if context and context.sink:
            sink = context.sink
            sink.coverage = replace(
                sink.coverage,
                summary_coverage=(
                    "complete" if items and all(
                        d.in_custody is not None and d.registered is not None for d in items
                    )
                    else "partial"
                ),
            )
            if any(map(_has_count, items)):
                sink.summary_confirmed_scope.update(
                    date_from=start.isoformat(), date_to=end.isoformat(),
                )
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
        data = None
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
            if method == "GET":
                _provenance(op, params or {}, data)
            _LOG.info(
                "op=%s status=%s elapsed_ms=%d http_status=%s",
                op, status, (monotonic() - started) * 1000, http_status,
            )

    async def _get(
        self, principal: Principal, key: _BindingKey, op: str, params: _Params,
    ) -> _Json:
        context = zhzx_read_context.get()
        if context and context.strict_day:
            day = context.strict_day
            start, end = params.get("date_from"), params.get("date_to")
            if not (
                params.get("date") == day and not start and not end
                or not params.get("date") and start == end == day
            ):
                raise _ReadError("protocol_error")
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
        context = zhzx_read_context.get()
        if (
            context and context.sink and op == _DAILY_REPORTS and params.get("date")
            and _canonical_day(data.get("date")) is not None
            and any(row.get("date") != data["date"] for row in items)
        ):
            # A contradictory response cannot confirm a business day from its rows.
            raise _ReadError("protocol_error")
        if context and context.strict_day and (
            any(
                data.get(k, context.strict_day) != context.strict_day
                for k in ("date", "date_from", "date_to")
            )
            or any(row.get("date") != context.strict_day for row in items)
        ):
            raise _ReadError("protocol_error")
        has_more = data.get("has_more")
        if has_more is None:
            has_more = (
                page * actual_size < total if total is not None else len(items) == actual_size
            )
        elif not isinstance(has_more, bool):
            raise _ReadError("protocol_error")
        end = (page - 1) * actual_size + len(items)
        if op != _DAILY_REPORTS and total is not None and total > end:
            has_more = True
        if context and op == _DAILY_REPORTS:
            context.daily_terminal = not has_more and (
                data.get("has_more") is False or total is not None
            ) and total in (None, end) and len(items) <= actual_size
        return ZhzxPageResult(
            status="ok", items=items, total=total, page=page, page_size=actual_size,
            has_more=has_more,
            synced_at=_stamp(data, items) if context else datetime.now(UTC).isoformat(),
        )

    async def _daily_rows(
        self, principal: Principal, key: _BindingKey, params: _Params,
    ) -> list[_Json]:
        result: list[_Json] = []
        context = zhzx_read_context.get()
        pages = []
        totals: set[int] = set()
        contiguous = True
        page = 1
        page_size = _PAGE_LIMIT
        while True:
            current = await self._page(
                principal, key, _DAILY_REPORTS, params, page=page, page_size=page_size,
            )
            result.extend(current.items)
            pages.append(current.page)
            if current.total is not None:
                totals.add(current.total)
            if (
                (page > 1 and current.page_size != page_size)
                or (current.has_more and len(current.items) != current.page_size)
                or (current.has_more and current.total is not None
                    and current.total <= len(result))
            ):
                contiguous = False
            if not current.has_more:
                if (
                    context and context.daily_terminal and contiguous
                    and totals <= {len(result)}
                ):
                    context.daily_pages = tuple(pages)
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
            synced_at=(
                _stamp(payload, items) if zhzx_read_context.get() else datetime.now(UTC).isoformat()
            ),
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
            context = zhzx_read_context.get()
            strict = bool(context and context.strict_day)
            notices = []
            daily: list[_Json] | BaseException
            if strict:
                # The roster API can only read a whole month, even when filtered locally.
                daily = await self._daily_rows(principal, key, {"date": day})
                roster = None
                notices.append("仅查指定当日，未读取月度值班表。")
            else:
                daily, roster = await asyncio.gather(
                    self._daily_rows(principal, key, {"date": day}),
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
            prev = totals[previous] if totals and not strict else dashboard.Counts()
            if strict and totals:
                notices.append(_STRICT_BOARD_NOTE)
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
            if context and context.sink:
                sink = context.sink
                if _has_count(current):
                    sink.summary_confirmed_scope["date"] = day
                if (rows or roster_row) and set(grouped) <= {day}:
                    sink.confirmed_scope["date"] = day
                sink.coverage = CoverageProof4D(
                    summary_coverage=(
                        "complete" if current.in_custody is not None
                        and current.registered is not None else "partial"
                    ),
                    raw_row_coverage=(
                        "complete" if context.daily_pages and set(grouped) <= {day} else "unknown"
                    ),
                )
                sink.gaps.extend(note for note in notices if note not in sink.gaps)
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
                synced_at=(
                    (day if _has_count(current) or rows or roster_row else None) if context
                    else datetime.now(UTC).isoformat()
                ),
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
                context = zhzx_read_context.get()
                display_terminal = context.daily_terminal if context else False
                rows = (
                    await self._daily_rows(principal, key, params)
                    if result.has_more or page > 1 else result.items
                )
                start = date.fromisoformat(str(params["date_from"]))
                end = date.fromisoformat(str(params["date_to"]))
                unit = _text(params.get("unit"))
                if context:
                    # The full read is a separate pagination sequence. Its last page
                    # cannot certify the display page or contradict its row count.
                    context.daily_terminal = display_terminal
                    display_end = (page - 1) * result.page_size + len(result.items)
                    if (
                        result.total not in (None, len(rows))
                        or not result.has_more and (
                            not display_terminal or display_end != len(rows)
                        )
                        or result.has_more and (
                            len(result.items) != result.page_size or display_end >= len(rows)
                        )
                    ):
                        context.daily_pages = ()
                    elif result.page == 1 and display_terminal:
                        context.daily_pages = (1,)
                    context.daily_pagination_incomplete = not context.daily_pages
                if context and context.sink:
                    if any(
                        (unit and (
                            (_text(row.get("unit")) or "").strip() != unit.strip()
                            or row.get("row_level") != "district"
                        ))
                        or (day := _canonical_day(row.get("date"))) is None
                        or not start <= day <= end
                        for batch in (result.items, rows) for row in batch
                    ):
                        context.daily_pages = ()
                # Filter the complete fuzzy search before grouping. Keep the raw page intact.
                if unit:
                    rows = [row for row in rows if row.get("row_level") == "district"
                            and str(row.get("unit") or "").strip() == unit.strip()]
                grouped = _group_days(rows)
                ambiguous = bool(unit) and len({_text(row.get("prison")) for row in rows}) != 1
                if unit and context and context.sink and (result.has_more or page > 1):
                    # The first page returned to the caller and the subsequent full read
                    # are both evidence. A later omission cannot disprove a visible row.
                    sink = context.sink
                    original = [
                        row for row in result.items
                        if (_text(row.get("unit")) or "").strip() == unit.strip()
                    ]
                    if any(_text(row.get("date")) not in grouped for row in original):
                        context.daily_pages = ()
                        sink.gaps.append("原页所见日报日期在全量重读时缺失，无法据此证明缺行。")
                    if len({_text(row.get("prison")) for row in original + rows}) > 1:
                        ambiguous = True
                        context.daily_pages = ()
                        sink.match_mode = "fuzzy"
                        sink.gaps.append("日报各页存在跨监狱同名单位，无法确认唯一单位。")
                        for index, request in enumerate(sink.provenance):
                            effective = request.parameters.effective
                            if request.source == f"zhzx.{op}" and effective and "unit" in effective:
                                scope = {k: v for k, v in effective.items() if k != "unit"}
                                sink.provenance[index] = replace(
                                    request, parameters=replace(
                                        request.parameters, effective=scope or None,
                                    ),
                                )
                if params.get("unit") and (not unit or ambiguous):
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
                    if context and context.sink:
                        # These are row-derived subtotals, not independent dashboard totals.
                        context.sink.coverage = replace(
                            context.sink.coverage, summary_coverage="partial",
                        )
            await self._check_scope(principal, key)
            return result
        except _ReadError as error:
            return ZhzxPageResult(
                status=error.status, page=page, page_size=page_size,
                message=_MESSAGES[error.status],
            )
