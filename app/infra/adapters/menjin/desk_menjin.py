"""Read the workbench's access-control cards through the configured service account."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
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
_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
_IN_MENJIN_TRANSPORT = ContextVar("in_desk_menjin_transport", default=False)
_VEHICLE_CODES = {"I", "O"}
_ITEM_CODES = {"A", "T"}
_SUBTOTAL_CODES = {"PW", "IO"}
_CATEGORY_NAMES = {
    "P": "警察", "W": "职工", "C": "罪犯", "E": "外来人员",
    "I": "内部车辆", "O": "外部车辆", "G": "团体", "F": "外协",
    "J": "外聘", "H": "被管团体", "A": "外部物品", "T": "内部物品", "LD": "领导",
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


def _group(code: str) -> Literal["person", "vehicle", "item"]:
    if code in _VEHICLE_CODES:
        return "vehicle"
    if code in _ITEM_CODES:
        return "item"
    return "person"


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


def _internal_person_total(rows: dict[str, _Category]) -> int:
    return _count(rows, "PW") if "PW" in rows else _count(rows, "P") + _count(rows, "W")


def _external_person_total(rows: dict[str, _Category]) -> int:
    return sum(
        row.count for code, row in rows.items()
        if _group(code) == "person" and code not in _SUBTOTAL_CODES and code not in {"P", "W", "C"}
    )


def _staff_and_visitor_total(rows: dict[str, _Category]) -> int:
    return _internal_person_total(rows) + _external_person_total(rows)


def _person_total(rows: dict[str, _Category]) -> int:
    return _staff_and_visitor_total(rows) + _count(rows, "C")


def _vehicle_total(rows: dict[str, _Category]) -> int:
    return _count(rows, "IO") if "IO" in rows else _count(rows, "I") + _count(rows, "O")


def _item_total(rows: dict[str, _Category]) -> int:
    return sum(_count(rows, code) for code in _ITEM_CODES)


def _parse_gates(value: object, synced_at: str) -> MenjinGatesResult:
    items = []
    for row in _rows(value):
        app_types_value = row.get("gatesentryapptypes")
        app_types = app_types_value if isinstance(app_types_value, list) else []
        first_app_type = app_types[0] if app_types else None
        items.append(MenjinGateItem(
            id=_required_text(row.get("id")), name=_required_text(row.get("name")),
            status=_text(row.get("status")) or "",
            is_primary=bool(app_types),
            app_type_name=(
                _text(first_app_type.get("apptypename"))
                if isinstance(first_app_type, dict) else None
            ),
        ))
    items.sort(key=lambda item: not item.is_primary)
    return MenjinGatesResult(status="ok", synced_at=synced_at, items=items)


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
        inmate_in_prison=_count(detention, "C"),
        item_in_total=_item_total(entries),
        item_out_total=_item_total(exits),
        item_in_prison_total=_item_total(detention),
    )


def _parse_in_prison(value: object, synced_at: str, gate_id: str | None) -> MenjinInPrisonResult:
    rows = _categories(value)
    internal_person_total = _internal_person_total(rows)
    external_person_total = _external_person_total(rows)
    staff_and_visitor_total = internal_person_total + external_person_total
    inmate_total = _count(rows, "C")
    return MenjinInPrisonResult(
        status="ok", gate_id=gate_id, synced_at=synced_at,
        person_total=staff_and_visitor_total + inmate_total,
        staff_and_visitor_total=staff_and_visitor_total,
        internal_person_total=internal_person_total,
        external_person_total=external_person_total,
        inmate_total=inmate_total,
        vehicle_total=_vehicle_total(rows),
        internal_vehicle_total=_count(rows, "I"), external_vehicle_total=_count(rows, "O"),
        item_total=_item_total(rows),
        categories=[
            MenjinInPrisonCategoryItem(
                code=code,
                name="在监罪犯" if code == "C" else row.name or _CATEGORY_NAMES.get(code, code),
                group=_group(code), total=row.count, is_alarm=row.is_alarm,
            )
            for code, row in rows.items() if code not in _SUBTOTAL_CODES
        ],
    )


def _parse_timestamp(raw: str) -> datetime | None:
    text = raw.strip()
    if not _TIMESTAMP_RE.match(text):
        return None
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=_CHINA_TZ)
    return parsed.astimezone(_CHINA_TZ)


def _duration_minutes(
    in_time: str | None, out_time: str | None, *, staying: bool, now: datetime,
) -> int | None:
    if in_time is None:
        return None
    start = _parse_timestamp(in_time)
    if start is None:
        return None
    if staying:
        end: datetime | None = now
    elif out_time is not None:
        end = _parse_timestamp(out_time)
    else:
        return None
    if end is None:
        return None
    elapsed = end - start
    return elapsed // timedelta(minutes=1) if elapsed >= timedelta(0) else None


def _approvers(row: _Json, direction: str) -> list[str]:
    return list(dict.fromkeys(
        name for index in range(1, 6)
        if (name := _text(row.get(f"{direction}approvepersonname{index}"))) is not None
    ))


def _detail_code(value: object) -> str | None:
    if isinstance(value, (int, float)):
        value = str(value)
    text = _text(value)
    return text[:40] if text is not None else None


def _checked(value: object) -> bool:
    return (
        value is True
        or (type(value) is int and value == 1)
        or (isinstance(value, str) and value in {"1", "Y", "TRUE"})
    )


def _tool_name(value: object) -> str | None:
    name = _text(value)
    if name is None:
        return None
    normalized = name.casefold()
    if "://" in normalized or normalized.startswith(
        ("/", "./", "../", "www.", "data:", "blob:", "file:", "mailto:", "tel:")
    ):
        return None
    path = normalized.partition("?")[0].partition("#")[0]
    if path.endswith((
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".ico",
        ".tif", ".tiff", ".avif", ".heic", ".heif", ".apng",
    )):
        return None
    return name


def _bring_tools(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    names: dict[str, None] = {}
    for item in value:
        if isinstance(item, dict):
            name = next(
                (text for key in ("name", "toolname", "goodsname", "title")
                 if (text := _tool_name(item.get(key))) is not None),
                None,
            )
        else:
            name = _tool_name(item)
        if name is not None:
            names[name[:40]] = None
            if len(names) == 10:
                break
    return list(names)


def _person_num(value: object) -> int | None:
    if isinstance(value, str):
        try:
            value = int(value)
        except ValueError:
            return None
    return value if type(value) is int and value > 0 else None


def _parse_search(value: object, synced_at: str, *, query_name: str) -> MenjinAccessSearchResult:
    payload = _object(value)
    rows = _rows(payload.get("list"))
    records: dict[str, MenjinAccessRecordItem] = {}
    needle = query_name.casefold()
    now = datetime.now(_CHINA_TZ)
    for row in rows:
        object_id = _required_text(row.get("id"))
        person_name = _required_text(row.get("name"))
        if needle not in person_name.casefold():
            raise _ReadError("protocol_error")
        in_record_fk = _text(row.get("inverifyrecordfk"))
        out_record_fk = _text(row.get("outverifyrecordfk"))
        in_time = _text(row.get("inverifytime"))
        out_time = _text(row.get("outverifytime"))
        staying = not out_time and not out_record_fk
        key = "|".join((in_record_fk or "", out_record_fk or "", object_id, in_time or ""))
        if key in records:
            continue
        code = _category_code(_text(row.get("type")) or row.get("code"))
        voucher = row.get("voucherdetail")
        remark = (
            _text(row.get("inremark")) or _text(row.get("outremark"))
            or (_text(voucher.get("note")) if isinstance(voucher, dict) else None)
        )
        leave_ways = dict.fromkeys(
            text for key_name in ("leaveway", "leavewayother")
            if (text := _text(row.get(key_name))) is not None
        )
        records[key] = MenjinAccessRecordItem(
            record_key=key, object_id=object_id, name=person_name,
            type_code=code, type_label=_CATEGORY_NAMES.get(code, code),
            person_code=_text(row.get("personcode")),
            org_name=_text(row.get("ouname")) or _text(row.get("unit")),
            in_time=in_time, in_gate=_text(row.get("sygatesentryname")),
            out_time=out_time, out_gate=_text(row.get("outsygatesentryname")),
            staying=staying,
            in_guider=_text(row.get("inguidername")), out_guider=_text(row.get("outguidername")),
            remark=remark[:120] if remark else None,
            duration_minutes=_duration_minutes(in_time, out_time, staying=staying, now=now),
            in_verifier=_text(row.get("inverifypersonname")),
            out_verifier=_text(row.get("outverifypersonname")),
            in_approvers=_approvers(row, "in"),
            out_approvers=_approvers(row, "out"),
            leave_way=" · ".join(leave_ways)[:60] or None,
            voucher_type=_detail_code(row.get("vouchertype")),
            approve_status=_detail_code(row.get("approveStatus")),
            in_checked=_checked(row.get("ischeck")),
            out_checked=_checked(row.get("outischeck")),
            hand_checked=(
                _checked(row.get("handcheckflag")) or _checked(row.get("outhandcheckflag"))
            ),
            bring_tools=_bring_tools(row.get("bringtoollist")),
            bring_tool_person=(
                _text(row.get("bringtoolpersonname")) or _text(row.get("outbringtoolpersonname"))
            ),
            person_num=_person_num(row.get("personnum")),
            driver_name=_text(row.get("driver")),
            vehicle_type=_text(row.get("vehicletype")),
            car_use_type=_text(row.get("carusetype")),
        )
    return MenjinAccessSearchResult(
        status="ok", synced_at=synced_at, raw_count=len(rows),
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
