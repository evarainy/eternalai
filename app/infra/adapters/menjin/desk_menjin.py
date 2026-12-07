"""Read the workbench's access-control cards through the configured service account."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import ssl
import time
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Literal, cast

import httpcore
import httpx

from app.config import MenjinSettings
from app.ports.auth import Principal
from app.ports.desk_menjin import (
    DeskMenjinStatus,
    MenjinAccessRecordItem,
    MenjinAccessSearchResult,
    MenjinCategoryFlowItem,
    MenjinGateItem,
    MenjinGatesResult,
    MenjinInPrisonCategoryItem,
    MenjinInPrisonResult,
    MenjinPeriod,
    MenjinSearchRange,
    MenjinStatsResult,
)

if TYPE_CHECKING:
    from httpcore._backends.base import SOCKET_OPTION

_LOG = logging.getLogger("uvicorn.error.desk_menjin")
_CHINA_TZ = timezone(timedelta(hours=8))
_IN_MENJIN_TRANSPORT = ContextVar("in_desk_menjin_transport", default=False)
_VEHICLE_CODES = {"I", "O"}
_SUBTOTAL_CODES = {"PW", "IO"}
_CATEGORY_NAMES = {
    "P": "民警", "W": "职工", "C": "罪犯", "E": "外来人员", "G": "团体",
    "I": "内部车辆", "O": "外部车辆",
}

type _Json = dict[str, Any]
type _ReadResult = (
    MenjinGatesResult | MenjinStatsResult | MenjinInPrisonResult | MenjinAccessSearchResult
)
type _CacheKey = tuple[str | None, ...]


class _TransportLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _IN_MENJIN_TRANSPORT.get()


def _filter_transport_logs() -> None:
    # The HTTP libraries may log URLs and raw headers, including at DEBUG.
    names = {"httpx", "httpcore.connection", "httpcore.http11"}
    for name in names:
        logger = logging.getLogger(name)
        if not any(isinstance(item, _TransportLogFilter) for item in logger.filters):
            logger.addFilter(_TransportLogFilter())


class _PinnedTlsStream(httpcore.AsyncNetworkStream):
    def __init__(self, stream: httpcore.AsyncNetworkStream, expected_sha256: str) -> None:
        self._stream = stream
        self._expected_sha256 = expected_sha256

    async def start_tls(
        self, ssl_context: ssl.SSLContext, server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        stream = await self._stream.start_tls(ssl_context, server_hostname, timeout)
        ssl_object = stream.get_extra_info("ssl_object")
        certificate = ssl_object.getpeercert(binary_form=True) if ssl_object else None
        if not certificate or not hmac.compare_digest(
            hashlib.sha256(certificate).hexdigest(), self._expected_sha256,
        ):
            await stream.aclose()
            raise ssl.SSLCertVerificationError("menjin_tls_cert_pin_mismatch")
        return stream

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self._stream.read(max_bytes, timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self._stream.write(buffer, timeout)

    async def aclose(self) -> None:
        await self._stream.aclose()

    def get_extra_info(self, info: str) -> Any:
        return self._stream.get_extra_info(info)


class _PinnedTlsBackend(httpcore.AnyIOBackend):
    def __init__(self, expected_sha256: str) -> None:
        self._expected_sha256 = expected_sha256

    async def connect_tcp(
        self, host: str, port: int, timeout: float | None = None,
        local_address: str | None = None, socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        stream = await super().connect_tcp(host, port, timeout, local_address, socket_options)
        return _PinnedTlsStream(stream, self._expected_sha256)


class _PinnedTlsTransport(httpx.AsyncHTTPTransport):
    def __init__(self, ssl_context: ssl.SSLContext, expected_sha256: str) -> None:
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context, network_backend=_PinnedTlsBackend(expected_sha256),
            max_connections=10, max_keepalive_connections=5,
        )


def _make_client(settings: MenjinSettings) -> httpx.AsyncClient:
    ssl_context = None
    transport = None
    if settings.tls_ca_file is not None:
        ssl_context = ssl.create_default_context(cafile=str(settings.tls_ca_file))
    if settings.tls_cert_sha256 is not None:
        if ssl_context is None:
            # The pinned stream authenticates the leaf before handing back the connection.
            ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ssl_context.check_hostname = False
            ssl_context.verify_mode = ssl.CERT_NONE
            ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
        transport = _PinnedTlsTransport(ssl_context, settings.tls_cert_sha256)
    return httpx.AsyncClient(
        base_url=settings.base_url, verify=ssl_context or True, transport=transport,
        trust_env=False, follow_redirects=False, timeout=settings.timeout_seconds,
    )


class _ReadError(Exception):
    def __init__(self, status: DeskMenjinStatus, *, http_status: int | None = None) -> None:
        super().__init__(status)
        self.status = status
        self.http_status = http_status


class _TokenRejected(_ReadError):
    def __init__(self, http_status: int) -> None:
        super().__init__("upstream_error", http_status=http_status)


def _object(value: object) -> _Json:
    if not isinstance(value, dict):
        raise _ReadError("protocol_error")
    return value


def _rows(value: object) -> list[_Json]:
    if not isinstance(value, list):
        raise _ReadError("protocol_error")
    return [_object(row) for row in value]


def _text(value: object) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None


def _required_text(value: object) -> str:
    text = _text(value)
    if text is None:
        raise _ReadError("protocol_error")
    return text


def _nonnegative_int(value: object) -> int:
    if type(value) is not int or value < 0:
        raise _ReadError("protocol_error")
    return value


def _gate_filter(gate_id: str | None) -> dict[str, str]:
    return {"sygatesentryfk": gate_id} if gate_id else {}


def _window(today: date, period: MenjinSearchRange) -> dict[str, str]:
    start = today
    if period == "7d":
        start -= timedelta(days=6)
    elif period == "month":
        start = today.replace(day=1)
    return {
        "verifytime_start": f"{start.isoformat()} 00:00:00",
        "verifytime_end": f"{today.isoformat()} 23:59:59",
    }


def _category_code(value: object) -> str:
    return _required_text(value).upper()


def _group(code: str) -> Literal["person", "vehicle"]:
    return "vehicle" if code in _VEHICLE_CODES else "person"


@dataclass(frozen=True, slots=True)
class _Category:
    name: str | None
    count: int
    is_alarm: bool


def _categories(value: object) -> dict[str, _Category]:
    return {
        _category_code(_text(row.get("type")) or row.get("code")): _Category(
            name=_text(row.get("name")),
            count=_nonnegative_int(row.get("total")),
            is_alarm=row.get("isalarm") == 1,
        )
        for row in _rows(value)
    }


def _count(rows: dict[str, _Category], code: str) -> int:
    row = rows.get(code)
    return row.count if row else 0


def _person_total(rows: dict[str, _Category]) -> int:
    return sum(row.count for code, row in rows.items()
               if code not in _VEHICLE_CODES and code not in _SUBTOTAL_CODES)


def _vehicle_total(rows: dict[str, _Category]) -> int:
    return _count(rows, "IO") if "IO" in rows else _count(rows, "I") + _count(rows, "O")


def _parse_gates(value: object, synced_at: str) -> MenjinGatesResult:
    return MenjinGatesResult(
        status="ok", synced_at=synced_at,
        items=[MenjinGateItem(
            id=_required_text(row.get("id")), name=_required_text(row.get("name")),
            status=_text(row.get("status")) or "",
        ) for row in _rows(value)],
    )


def _parse_stats(
    value: object, synced_at: str, period: MenjinPeriod, gate_id: str | None,
) -> MenjinStatsResult:
    payload = _object(value)
    entries, exits, detention = (
        _categories(payload.get(key))
        for key in ("instatslist", "outstatslist", "detentionstatslist")
    )
    items = []
    for code in dict.fromkeys((*entries, *exits, *detention)):
        if code in _SUBTOTAL_CODES:
            continue
        matches = [rows[code] for rows in (entries, exits, detention) if code in rows]
        name = next((row.name for row in matches if row.name), None)
        items.append(MenjinCategoryFlowItem(
            code=code, name="罪犯" if code == "C" else name or _CATEGORY_NAMES.get(code, code),
            group=_group(code), in_count=_count(entries, code), out_count=_count(exits, code),
            in_prison=_count(detention, code), is_alarm=any(row.is_alarm for row in matches),
        ))
    return MenjinStatsResult(
        status="ok", period=period, gate_id=gate_id, synced_at=synced_at, categories=items,
        person_in_total=_person_total(entries),
        person_out_total=_person_total(exits),
        person_in_prison_total=_person_total(detention),
        vehicle_in_total=_vehicle_total(entries),
        vehicle_out_total=_vehicle_total(exits),
        vehicle_in_prison_total=_vehicle_total(detention),
    )


def _parse_in_prison(value: object, synced_at: str, gate_id: str | None) -> MenjinInPrisonResult:
    rows = _categories(value)
    person_total = _person_total(rows)
    internal_person_total = (
        _count(rows, "PW") if "PW" in rows else _count(rows, "P") + _count(rows, "W")
    )
    return MenjinInPrisonResult(
        status="ok", gate_id=gate_id, synced_at=synced_at,
        person_total=person_total, internal_person_total=internal_person_total,
        external_person_total=max(0, person_total - internal_person_total),
        vehicle_total=_vehicle_total(rows),
        internal_vehicle_total=_count(rows, "I"), external_vehicle_total=_count(rows, "O"),
        categories=[
            MenjinInPrisonCategoryItem(
                code=code,
                name="在监罪犯" if code == "C" else row.name or _CATEGORY_NAMES.get(code, code),
                group=_group(code), total=row.count, is_alarm=row.is_alarm,
            )
            for code, row in rows.items() if code not in _SUBTOTAL_CODES
        ],
    )


def _parse_search(value: object, synced_at: str, *, query_name: str) -> MenjinAccessSearchResult:
    payload = _object(value)
    records: dict[str, MenjinAccessRecordItem] = {}
    needle = query_name.casefold()
    for row in _rows(payload.get("list")):
        object_id = _required_text(row.get("id"))
        person_name = _required_text(row.get("name"))
        if needle not in person_name.casefold():
            raise _ReadError("protocol_error")
        in_record_fk = _text(row.get("inverifyrecordfk"))
        out_record_fk = _text(row.get("outverifyrecordfk"))
        in_time = _text(row.get("inverifytime"))
        out_time = _text(row.get("outverifytime"))
        key = "|".join((in_record_fk or "", out_record_fk or "", object_id, in_time or ""))
        if key in records:
            continue
        code = _category_code(_text(row.get("type")) or row.get("code"))
        voucher = row.get("voucherdetail")
        remark = (
            _text(row.get("inremark")) or _text(row.get("outremark"))
            or (_text(voucher.get("note")) if isinstance(voucher, dict) else None)
        )
        records[key] = MenjinAccessRecordItem(
            record_key=key, object_id=object_id, name=person_name,
            type_code=code, type_label=_CATEGORY_NAMES.get(code, code),
            person_code=_text(row.get("personcode")),
            org_name=_text(row.get("ouname")) or _text(row.get("unit")),
            in_time=in_time, in_gate=_text(row.get("sygatesentryname")),
            out_time=out_time, out_gate=_text(row.get("outsygatesentryname")),
            staying=not out_time and not out_record_fk,
            in_guider=_text(row.get("inguidername")), out_guider=_text(row.get("outguidername")),
            remark=remark[:120] if remark else None,
        )
    return MenjinAccessSearchResult(
        status="ok", synced_at=synced_at,
        items=sorted(
            records.values(), key=lambda item: max(item.out_time or "", item.in_time or ""),
            reverse=True,
        ),
        total=_nonnegative_int(payload.get("totalCount")),
        page=_nonnegative_int(payload.get("currPage")),
        page_size=_nonnegative_int(payload.get("pageSize")),
        total_pages=_nonnegative_int(payload.get("totalPage")),
    )


class DeskMenjinReader:
    def __init__(self, *, settings: MenjinSettings) -> None:
        self._settings = settings
        self._client = _make_client(settings)
        self._token_lock = asyncio.Lock()
        self._token: tuple[str, float] | None = None
        self._cache: dict[_CacheKey, tuple[float, _ReadResult]] = {}
        _filter_transport_logs()

    async def close(self) -> None:
        await self._client.aclose()

    async def list_gates(self, principal: Principal) -> MenjinGatesResult:
        return await self._read(
            "gates", "/sys/gatesentry/getlistbyuser", {}, MenjinGatesResult(status="ok"),
            _parse_gates, cache_key=("gates",), ttl=300,
        )

    async def get_stats(
        self, principal: Principal, *, period: MenjinPeriod, gate_id: str | None = None,
    ) -> MenjinStatsResult:
        today = datetime.now(_CHINA_TZ).date()
        return await self._read(
            "stats", "/inout/stats/summary/countbytype",
            {**_window(today, period), **_gate_filter(gate_id)},
            MenjinStatsResult(status="ok", period=period, gate_id=gate_id),
            lambda value, synced_at: _parse_stats(value, synced_at, period, gate_id),
            cache_key=("stats", period, gate_id, today.isoformat()),
            ttl=30 if period == "today" else 120,
        )

    async def get_in_prison(
        self, principal: Principal, *, gate_id: str | None = None,
    ) -> MenjinInPrisonResult:
        return await self._read(
            "in_prison", "/inout/stats/summary/countinbytype", _gate_filter(gate_id),
            MenjinInPrisonResult(status="ok", gate_id=gate_id),
            lambda value, synced_at: _parse_in_prison(value, synced_at, gate_id),
            cache_key=("in_prison", gate_id), ttl=30,
        )

    async def search_access(
        self, principal: Principal, *, name: str, search_range: MenjinSearchRange = "today",
        gate_id: str | None = None, page: int = 1, page_size: int = 20,
    ) -> MenjinAccessSearchResult:
        return await self._read(
            "access_search", "/inout/verify/listforverifyobject",
            {"page": page, "limit": page_size, "name": name,
             **_window(datetime.now(_CHINA_TZ).date(), search_range), **_gate_filter(gate_id)},
            MenjinAccessSearchResult(status="ok", page=page, page_size=page_size),
            lambda value, synced_at: _parse_search(value, synced_at, query_name=name),
        )

    async def _read[R: _ReadResult](
        self, op: str, path: str, body: _Json, result: R, parse: Callable[[object, str], R],
        *, cache_key: _CacheKey | None = None, ttl: int = 0,
    ) -> R:
        started = time.monotonic()
        if cache_key is not None:
            cached = self._cache.get(cache_key)
            if cached is not None and cached[0] > started:
                # Each operation uses its own cache-key prefix and result type.
                return cast(R, cached[1])
        http_status = None
        error_type = None
        try:
            payload = await self._request(path, body)
            result = parse(payload.get("result"), datetime.now(UTC).isoformat())
            if cache_key is not None:
                now = time.monotonic()
                self._cache = {key: entry for key, entry in self._cache.items() if entry[0] > now}
                self._cache[cache_key] = (now + ttl, result)
        except _ReadError as exc:
            result.status = exc.status
            error_type = type(exc).__name__
            http_status = exc.http_status
        except httpx.TimeoutException as exc:
            result.status = "timeout"
            error_type = type(exc).__name__
        except (httpx.RequestError, ssl.SSLError) as exc:
            result.status = "upstream_error"
            error_type = type(exc).__name__
        elapsed_ms = (time.monotonic() - started) * 1000
        if error_type is None:
            _LOG.info("op=%s status=%s elapsed_ms=%d", op, result.status, elapsed_ms)
        else:
            _LOG.warning(
                "op=%s status=%s elapsed_ms=%d error_type=%s http_status=%s",
                op, result.status, elapsed_ms, error_type, http_status,
            )
        return result

    async def _request(self, path: str, body: _Json) -> _Json:
        token = await self._get_token()
        for attempt in range(2):
            try:
                return await self._post(path, body, token=token[0])
            except _TokenRejected:
                # A late rejection must not invalidate a concurrent refresh.
                if self._token is token:
                    self._token = None
                if attempt == 1:
                    raise
                token = await self._get_token()
        raise AssertionError("unreachable")

    async def _get_token(self) -> tuple[str, float]:
        token = self._token
        if token is not None and token[1] > time.monotonic():
            return token
        async with self._token_lock:
            token = self._token
            if token is not None and token[1] > time.monotonic():
                return token
            login_started = time.monotonic()
            payload = await self._post(
                "/login", {"username": self._settings.username,
                           "password": self._settings.password_md5},
            )
            expire = _nonnegative_int(payload.get("expire"))
            if expire == 0:
                raise _ReadError("protocol_error")
            ttl = max(1, expire - 300) if expire > 300 else expire
            token = (_required_text(payload.get("token")), login_started + ttl)
            self._token = token
            return token

    async def _post(self, path: str, body: _Json, *, token: str | None = None) -> _Json:
        headers = {"token": token, "Content-Type": "application/json"} if token else None
        context_token = _IN_MENJIN_TRANSPORT.set(True)
        try:
            response = await self._client.post(path, json=body, headers=headers)
        except UnicodeError:
            raise _ReadError("protocol_error") from None
        finally:
            _IN_MENJIN_TRANSPORT.reset(context_token)
        http_status = response.status_code
        if token and http_status == 401:
            raise _TokenRejected(http_status)
        try:
            payload = response.json()
        except ValueError:
            if http_status != 200:
                raise _ReadError("upstream_error", http_status=http_status) from None
            raise _ReadError("protocol_error", http_status=http_status) from None
        if token and isinstance(payload, dict) and payload.get("code") == 401:
            raise _TokenRejected(http_status)
        if http_status != 200:
            raise _ReadError("upstream_error", http_status=http_status)
        payload = _object(payload)
        code = payload.get("code")
        if type(code) is not int:
            raise _ReadError("protocol_error", http_status=http_status)
        if code != 0:
            raise _ReadError("upstream_error", http_status=http_status)
        return payload
