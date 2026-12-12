"""Read Desk data using the authenticated user's bound zhyw account."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from itertools import count
from typing import Any
from urllib.parse import quote
from weakref import WeakValueDictionary

import httpx2
from cryptography.exceptions import InvalidTag
from pydantic import ValidationError
from redis.exceptions import RedisError

from app.infra.system_entry.zhyw import ZhywEntry
from app.ports.auth import Principal
from app.ports.desk import (
    DeskZhywStatus,
    ZhywInmateListResult,
    ZhywInmateSummary,
    ZhywMetricKey,
    ZhywSummaryCounts,
    ZhywSummaryResult,
    ZhywTodoItem,
    ZhywTodosResult,
)
from app.ports.system_entry import SystemEntryError, SystemEntryFailureCode

_LOG = logging.getLogger("uvicorn.error.desk_zhyw")
_TOKEN_TTL_SECONDS = 1800
expected_zhyw_binding_digest: ContextVar[str | None] = ContextVar(
    "personal_agent_zhyw_binding_digest", default=None,
)
_TZ_CHINA = timezone(timedelta(hours=8))
_STATISTICS_PATH = "/ces/cxtj/gjcx"
_ENTRY_STATUSES: dict[SystemEntryFailureCode, DeskZhywStatus] = {
    "entry_zhyw_not_bound": "unbound",
    "entry_oa_login_required": "oa_login_required",
    "entry_account_mismatch": "account_mismatch",
}
_Json = dict[str, Any]
_CacheKey = tuple[str, str, str | None, str]

_GENERAL_FILTERS: dict[ZhywMetricKey, _Json] = {
    "zc": {},
    "zc_nan": {"xb": "1"},
    "zc_nan_wcn": {"xb": "1", "params": {"nl": [None, "17"]}},
    "zc_nv": {"xb": "2"},
    "zc_nv_wcn": {"xb": "2", "params": {"nl": [None, "17"]}},
    "sh": {"zx_xq": "9996"},
    "wq": {"zx_xq": "9995"},
    "slzf": {"params": {"slzf": ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "99"]}},
    "sfsd": {"sfsd": "1"},
    "sfsq": {"sfsq": "1"},
    "shei": {"he_lx": "1"},
    "se": {"he_lx": "2"},
    "xjf": {"condition": {"xj_lx": "ISNOTNULL"}},
    "gj": {"gj": "156", "condition": {"gj": "NE"}},
    "zy": {"params": {"zf_zt2": ["111", "112", "113"]}},
    "zy_gy": {"params": {"zf_zt2": ["111"]}},
    "zy_jwjz": {"params": {"zf_zt2": ["112"]}},
    "zy_jwzy": {"params": {"zf_zt2": ["113"]}},
    "zy_ljtq": {"params": {"zf_zt2": ["114"]}},
    "zy_txljtq": {"params": {"zf_zt2": ["115"]}},
    "bzy": {"params": {"zf_zt2": ["121", "122", "123"]}},
    "bzy_zyjwzx": {"params": {"zf_zt2": ["121"]}},
    "bzy_jhzs": {"params": {"zf_zt2": ["122"]}},
    "bzy_tt": {"params": {"zf_zt2": ["123"]}},
    "jrsy": {},
    "jrsy_xsy": {"sy_lb": "1"},
    "jrsy_ysdr": {"sy_lb": "6"},
}
_RELEASE_DAYS: dict[ZhywMetricKey, int] = {
    "sf_180": 180, "sf_90": 90, "sf_60": 60, "sf_30": 30, "sf_7": 7, "sf_0": 0,
}
_OTHER_BRANCHES: dict[ZhywMetricKey, tuple[str, int]] = {
    "sf_bysf": ("listZf_bysf", 8),
    "sf_bywsf": ("listZf_bywsf", 10),
    "sf_xy": ("listZf_xy", 9),
    "jyrs": ("listJy", 6),
}

# HTTPX2 logs the complete request URL at INFO, including SSO and search inputs.
_IN_DESK_TRANSPORT = ContextVar("in_desk_zhyw_transport", default=False)


class _TransportLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _IN_DESK_TRANSPORT.get()


def _filter_transport_logs() -> None:
    names = {"httpx2", "httpcore2"}
    names.update(
        name for name in logging.Logger.manager.loggerDict
        if name.startswith(("httpx2.", "httpcore2."))
    )
    for name in names:
        logger = logging.getLogger(name)
        if not any(isinstance(item, _TransportLogFilter) for item in logger.filters):
            logger.addFilter(_TransportLogFilter())


class _ReadError(Exception):
    def __init__(self, status: DeskZhywStatus) -> None:
        super().__init__(status)
        self.status = status


class _TokenRejected(_ReadError):
    def __init__(self) -> None:
        super().__init__("upstream_error")


@dataclass
class _Token:
    value: str = field(repr=False)
    generation: int
    expires_at: float
    metadata: dict[str, _Json] = field(default_factory=dict, repr=False)
    metadata_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


@dataclass(frozen=True)
class _Read:
    principal: Principal
    key: _CacheKey
    op: str


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _id(value: object) -> str | None:
    return str(value) if type(value) is int else _text(value)


def _path_segment(value: str) -> str:
    # Dots are unreserved, but a whole path segment of dots has special URL semantics.
    if value in {".", ".."}:
        return value.replace(".", "%2E")
    try:
        return quote(value, safe="")
    except UnicodeError:
        raise _ReadError("protocol_error") from None


def _object(value: Any) -> _Json:
    return value if isinstance(value, dict) else {}


def _items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _data(payload: _Json) -> _Json:
    data = payload.get("data")
    if not isinstance(data, dict):
        raise _ReadError("protocol_error")
    return data


def _page(payload: _Json, *, search: bool = False) -> tuple[list[_Json], int | None]:
    nested = _object(payload.get("data"))
    total = payload.get("total", nested.get("total"))
    if type(total) is not int or total < 0:
        total = None
    if "rows" not in payload and "rows" not in nested:
        raise _ReadError("protocol_error")
    rows = payload.get("rows", nested.get("rows"))
    if search and rows is None:
        rows = []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise _ReadError("protocol_error")
    return rows, total


def _department_labels(nodes: list[Any]) -> Iterator[tuple[str, str]]:
    for value in nodes:
        node = _object(value)
        dept_id, label = _id(node.get("id")), _text(node.get("label"))
        if dept_id is not None and label is not None:
            yield dept_id, label
        yield from _department_labels(_items(node.get("children")))


def _user_info(payload: _Json) -> _Json:
    user = _object(payload.get("user"))
    scope: str | None
    if any(_object(role).get("data_scope") == "1" for role in _items(user.get("roles"))):
        scope = "全狱"
    else:
        scope = (
            _text(_object(user.get("dept")).get("dept_name"))
            or _text(user.get("dept_name"))
            or _text(_object(user.get("realDept")).get("dept_name"))
        )
    return {
        "scope_label": scope,
        "departments": dict(_department_labels(_items(payload.get("deptTree")))),
    }


def _dictionary(payload: _Json) -> _Json:
    return {key: label for key, label in _data(payload).items() if isinstance(label, str)}


def _synced_at() -> str:
    return datetime.now(UTC).isoformat()


def _drilldown_request(metric: ZhywMetricKey) -> tuple[str, _Json]:
    order = "dj.c_cj_rq" if metric == "jyrs" else "c_cj_rq"
    sort = {"orderByColumn": order, "isAsc": "descending"}
    if metric in _RELEASE_DAYS:
        return "listZf_sf", {**sort, "params": {"jrgztype": 2, "day": _RELEASE_DAYS[metric]}}
    if metric in _OTHER_BRANCHES:
        branch, query_type = _OTHER_BRANCHES[metric]
        return branch, {**sort, "params": {"jrgztype": query_type}}

    filters = _GENERAL_FILTERS[metric]
    params = {"jrgztype": "1", **filters.get("params", {})}
    if metric in {"jrsy", "jrsy_xsy", "jrsy_ysdr"}:
        today = datetime.now(_TZ_CHINA).date().isoformat()
        params["rj_rq"] = [today, today]
    return "page", {**sort, "zf_zt1": "1", **filters, "params": params}


class DeskZhywReader:
    def __init__(self, *, entry: ZhywEntry, timeout_seconds: float) -> None:
        self._entry = entry
        self._base_url = entry.base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._tokens: dict[_CacheKey, _Token] = {}
        self._locks: WeakValueDictionary[_CacheKey, asyncio.Lock] = WeakValueDictionary()
        self._generations = count(1)
        _filter_transport_logs()

    async def _read(self, principal: Principal, op: str) -> _Read:
        _, digest = await self._binding(principal, op)
        expected = expected_zhyw_binding_digest.get()
        if expected is not None and digest != expected:
            raise _ReadError("account_mismatch")
        org = principal.org_ctx
        key = (org.tenant_id, principal.ai_user_id, org.directory_user_id, digest)
        return _Read(principal, key, op)

    async def _binding(
        self, principal: Principal, op: str, *, sign: bool = False,
    ) -> tuple[str, str]:
        status: DeskZhywStatus
        try:
            if sign:
                expected = expected_zhyw_binding_digest.get()
                if expected is not None:
                    return await self._entry.issue_sso_jwt(
                        principal, expected_binding_digest=expected,
                    )
                return await self._entry.issue_sso_jwt(principal)
            return await self._entry.verify_and_digest_binding(principal)
        except SystemEntryError as exc:
            status = _ENTRY_STATUSES.get(exc.code, "upstream_error")
        except RedisError:
            status = "upstream_error"
        except (InvalidTag, ValueError):
            status = "protocol_error"
        _LOG.info("op=%s status=%s stage=binding", op, status)
        raise _ReadError(status)

    def _discard_token(self, key: _CacheKey, used: _Token) -> None:
        current = self._tokens.get(key)
        if current is not None and current.generation == used.generation:
            del self._tokens[key]

    async def _check_expected_binding(self, read: _Read) -> None:
        expected = expected_zhyw_binding_digest.get()
        if expected is not None:
            _, digest = await self._binding(read.principal, read.op)
            if digest != expected:
                raise _ReadError("account_mismatch")

    async def _token(self, read: _Read) -> _Token:
        await self._check_expected_binding(read)
        cached = self._tokens.get(read.key)
        if cached is not None and time.monotonic() < cached.expires_at:
            return cached
        async with self._locks.setdefault(read.key, asyncio.Lock()):
            cached = self._tokens.get(read.key)
            now = time.monotonic()
            if cached is not None and now < cached.expires_at:
                return cached
            # Drop expired entries opportunistically when the cache needs a new token.
            self._tokens = {
                key: token for key, token in self._tokens.items() if now < token.expires_at
            }
            jwt, digest = await self._binding(read.principal, read.op, sign=True)
            if digest != read.key[-1]:
                raise _ReadError(
                    "account_mismatch" if expected_zhyw_binding_digest.get() is not None
                    else "upstream_error",
                )
            payload = await self._send(
                read.op, "sso", "/ces/ssoLogin", params={"userName": jwt},
            )
            value = _text(payload.get("token"))
            if value is None:
                raise _ReadError("protocol_error")
            token = _Token(value, next(self._generations), time.monotonic() + _TOKEN_TTL_SECONDS)
            self._tokens[read.key] = token
            return token

    async def _send(
        self, op: str, stage: str, path: str, *, token: _Token | None = None,
        params: Mapping[str, str | int] | None = None, body: _Json | None = None,
    ) -> _Json:
        headers = {"Authorization": f"Bearer {token.value}"} if token is not None else {}
        method = "GET" if body is None else "POST"
        started = time.monotonic()
        http_status: int | None = None
        upstream_code: int | None = None
        status: DeskZhywStatus = "upstream_error"
        context = _IN_DESK_TRANSPORT.set(True)
        try:
            async with httpx2.AsyncClient(
                timeout=self._timeout, trust_env=False, follow_redirects=False,
            ) as client:
                response = await client.request(
                    method, self._base_url + path, params=params, headers=headers, json=body,
                )
            http_status = response.status_code
            if http_status == 401:
                raise _TokenRejected()
            if http_status == 403:
                raise _ReadError("permission_denied")
            invalid_response: DeskZhywStatus = (
                "protocol_error" if http_status == 200 else "upstream_error"
            )
            try:
                payload = response.json()
            except (ValueError, RecursionError):
                raise _ReadError(invalid_response) from None
            if not isinstance(payload, dict) or type(payload.get("code")) is not int:
                raise _ReadError(invalid_response)
            code = payload["code"]
            if 0 <= code <= 999:
                upstream_code = code
            if code == 401:
                raise _TokenRejected()
            if code == 403:
                raise _ReadError("permission_denied")
            if http_status != 200 or code != 200:
                raise _ReadError("upstream_error")
            status = "ok"
            return payload
        except _ReadError as exc:
            status = exc.status
            raise
        except httpx2.TimeoutException:
            status = "timeout"
            raise _ReadError(status) from None
        except (httpx2.RequestError, httpx2.InvalidURL):
            raise _ReadError(status) from None
        except ValueError:
            status = "protocol_error"
            raise _ReadError(status) from None
        finally:
            _IN_DESK_TRANSPORT.reset(context)
            _LOG.info(
                "op=%s status=%s stage=%s http_status=%s upstream_code=%s elapsed_ms=%d",
                op, status, stage, http_status, upstream_code,
                int((time.monotonic() - started) * 1000),
            )

    async def _request(
        self, read: _Read, stage: str, path: str, *,
        params: Mapping[str, str | int] | None = None, body: _Json | None = None,
        parse_metadata: Callable[[_Json], _Json] | None = None,
    ) -> _Json:
        for attempt in range(2):
            token = await self._token(read)
            try:
                if parse_metadata is None:
                    return await self._send(
                        read.op, stage, path, token=token, params=params, body=body,
                    )
                async with token.metadata_lock:
                    if stage not in token.metadata:
                        payload = await self._send(read.op, stage, path, token=token)
                        token.metadata[stage] = parse_metadata(payload)
                    return token.metadata[stage]
            except _TokenRejected:
                self._discard_token(read.key, token)
                if attempt == 1:
                    raise
        raise AssertionError("unreachable request retry")

    async def _metadata(
        self, read: _Read, stage: str, path: str, parse: Callable[[_Json], _Json],
    ) -> _Json:
        try:
            return await self._request(read, stage, path, parse_metadata=parse)
        except (_ReadError, RecursionError):
            return {}

    async def _info(self, read: _Read) -> _Json:
        return await self._metadata(read, "get_info", "/ces/getInfo", _user_info)

    async def _dict(self, read: _Read, name: str) -> _Json:
        return await self._metadata(
            read, name, f"/ces/sys/dict/data/map/type/{name}", _dictionary,
        )

    async def get_summary(self, principal: Principal) -> ZhywSummaryResult:
        op = "summary"
        try:
            read = await self._read(principal, op)
            # Establish one initial token before launching concurrent requests, even if SSO fails.
            await self._token(read)
            main, detention, info = await asyncio.gather(
                self._request(read, "get_jrgz", f"{_STATISTICS_PATH}/getJrgz"),
                self._request(read, "get_jy", f"{_STATISTICS_PATH}/getJy"),
                self._info(read),
                return_exceptions=True,
            )
            if isinstance(main, BaseException):
                raise main
            if isinstance(detention, BaseException):
                raise detention
            if isinstance(info, BaseException):
                raise info
            metrics = _data(main)
            main_fields = tuple(k for k in ZhywSummaryCounts.model_fields if k != "jyrs")
            if not any(type(metrics.get(k)) is int for k in main_fields):
                raise _ReadError("protocol_error")
            totals = {key: metrics.get(key) for key in ZhywSummaryCounts.model_fields}
            totals["jyrs"] = _data(detention).get("jyrs")
            counts = ZhywSummaryCounts.model_validate(totals, strict=True)
            await self._check_expected_binding(read)
        except (_ReadError, ValidationError) as exc:
            status = exc.status if isinstance(exc, _ReadError) else "protocol_error"
            _LOG.info("op=%s status=%s stage=result", op, status)
            return ZhywSummaryResult(status=status)
        return ZhywSummaryResult(
            status="ok", counts=counts, scope_label=info.get("scope_label"), synced_at=_synced_at(),
        )

    def _todo(self, row: _Json) -> ZhywTodoItem:
        task_id = _text(row.get("taskId"))
        proc_inst_id = _text(row.get("procInstId"))
        name = _text(row.get("procInstName"))
        if name is None:
            raise _ReadError("protocol_error")
        parts = (
            _text(_object(row.get("procVars")).get("businessId")),
            task_id, proc_inst_id, _text(row.get("taskDefKey")),
        )
        segments = [_path_segment(part) for part in parts if part is not None]
        path = "/flow/task/" + "/".join(segments) if len(segments) == len(parts) else None
        return ZhywTodoItem(
            task_id=task_id or "", proc_inst_id=proc_inst_id, proc_inst_name=name,
            proc_def_name=_text(row.get("procDefName")), create_time=_text(row.get("createTime")),
            start_dept_name=_text(row.get("startDeptName")), handle_path=path,
            handle_url=self._base_url + path if path is not None else None,
        )

    async def list_todos(
        self, principal: Principal, *, page: int = 1, page_size: int = 20,
    ) -> ZhywTodosResult:
        op = "todos"
        try:
            read = await self._read(principal, op)
            pagination = {"pageNum": page, "pageSize": page_size}
            payload = await self._request(
                read, "query", "/ces/flow/task/todoList", params=pagination, body=pagination,
            )
            rows, total = _page(payload)
            if total is None:
                raise _ReadError("protocol_error")
            items = [self._todo(row) for row in rows]
            await self._check_expected_binding(read)
        except _ReadError as exc:
            _LOG.info("op=%s status=%s stage=result", op, exc.status)
            return ZhywTodosResult(status=exc.status, page=page, page_size=page_size)
        return ZhywTodosResult(
            status="ok", items=items, total=total, page=page, page_size=page_size,
            page_count=(total + page_size - 1) // page_size, synced_at=_synced_at(),
        )

    async def _inmates(
        self, read: _Read, rows: list[_Json], *, release: bool,
    ) -> tuple[list[ZhywInmateSummary], str | None]:
        info = await self._info(read)
        departments = _object(info.get("departments"))
        dept_ids = {_id(row.get("jq_id")) for row in rows} - {None}
        dept_dict = await self._dict(read, "sys_dept") if dept_ids - departments.keys() else {}
        has_status_codes = any(_id(row.get("zf_zt2")) for row in rows)
        statuses = await self._dict(read, "ces_zfzt2") if has_status_codes else {}
        items: dict[str, ZhywInmateSummary] = {}
        for row in rows:
            inmate_id = _id(row.get("id"))
            name = _text(row.get("xm"))
            if inmate_id is None or name is None:
                raise _ReadError("protocol_error")
            if inmate_id in items:
                continue
            document = row.get("zj_hm")
            if document is not None:
                if not isinstance(document, str):
                    raise _ReadError("protocol_error")
                document = document.strip()
                document = "****" if len(document) <= 8 else f"{document[:4]}****{document[-4:]}"
            dept = _id(row.get("jq_id"))
            dept_label = departments.get(dept, dept_dict.get(dept, dept)) if dept else None
            status1, status2 = _id(row.get("zf_zt1")), _id(row.get("zf_zt2"))
            items[inmate_id] = ZhywInmateSummary(
                id=inmate_id, xm=name, bh=_text(row.get("bh")), zj_hm_masked=document,
                jq_name=dept_label,
                zf_zt1_label={"1": "在册", "0": "离监"}.get(status1, status1) if status1 else None,
                zf_zt2_label=statuses.get(status2, status2) if status2 is not None else None,
                release_date=_text(row.get("zx_xq_zr")) if release else None,
                profile_url=f"{self._base_url}/zhyw/DkJbxx-view/zf/{_path_segment(inmate_id)}",
            )
        return list(items.values()), info.get("scope_label")

    async def search_inmates(
        self, principal: Principal, *, query: str, page: int = 1,
    ) -> ZhywInmateListResult:
        op = "search"
        try:
            read = await self._read(principal, op)
            payload = await self._request(
                read, "query", f"/ces/ces/common/listZf/{_path_segment(query)}/{page}",
            )
            rows, total = _page(payload, search=True)
            items, scope = await self._inmates(read, rows, release=False)
            await self._check_expected_binding(read)
        except _ReadError as exc:
            _LOG.info("op=%s status=%s stage=result", op, exc.status)
            return ZhywInmateListResult(status=exc.status, page=page)
        if total is not None and total < len(items):
            total = None
        return ZhywInmateListResult(
            status="ok", items=items, total=total,
            page=page, has_more=bool(rows), raw_count=len(rows), scope_label=scope,
            synced_at=_synced_at(),
        )

    async def drilldown(
        self, principal: Principal, *, metric_key: ZhywMetricKey, page: int = 1,
        page_size: int = 20,
    ) -> ZhywInmateListResult:
        op = "drilldown"
        try:
            read = await self._read(principal, op)
            branch, body = _drilldown_request(metric_key)
            params = {
                "pageNum": page, "pageSize": page_size,
                "orderByColumn": body["orderByColumn"], "isAsc": body["isAsc"],
            }
            payload = await self._request(
                read, "query", f"{_STATISTICS_PATH}/{branch}", params=params, body=body,
            )
            rows, total = _page(payload)
            if total is None:
                raise _ReadError("protocol_error")
            items, scope = await self._inmates(read, rows, release=metric_key.startswith("sf_"))
            await self._check_expected_binding(read)
        except _ReadError as exc:
            _LOG.info("op=%s status=%s stage=result", op, exc.status)
            return ZhywInmateListResult(status=exc.status, page=page, page_size=page_size)
        return ZhywInmateListResult(
            status="ok", items=items, total=total, page=page, page_size=page_size,
            has_more=page * page_size < total, raw_count=len(rows), scope_label=scope,
            synced_at=_synced_at(),
        )
