"""Read the OA directory and report query evidence for intranet verification."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
from urllib.request import BaseHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from app.infra.adapters.oa.orginfo import parse_orginfo
from app.infra.adapters.oa.profile import LiveOAProfileTransport
from app.infra.adapters.oa.provider import (
    OALiveProviderError,
    build_cookie_header,
    validate_base_url,
)
from app.infra.auth.oa import OAHttpSession, UrllibOASession
from app.infra.organization_directory.importer import (
    build_directory_departments,
    build_directory_page,
)
from app.infra.organization_directory.reader import read_directory_snapshot
from app.infra.organization_directory.source_binding import TransportFactory
from app.infra.organization_directory.validation import (
    InvalidDirectorySnapshot,
    validate_display_name,
)
from app.ports.auth import OASessionCredential
from app.ports.credential_binding import CredentialPollCandidate
from app.ports.organization_directory import (
    OrganizationDepartment,
    OrganizationDirectoryPage,
    OrganizationDirectorySnapshot,
    OrganizationUserMembership,
)
from app.ports.organization_directory_sync import DirectorySourceError

_TREE_PATH = "/api/hrm/base/getHrmSearchTree"
_SEARCH_PATH = "/api/hrm/search/getHrmSearchResult"
_PAGE_PATH = "/api/ec/dev/table/datas"
_COUNT_PATH = "/api/ec/dev/table/counts"
_MEMBER_FIELDS = ("id", "departmentid", "lastname", "jobtitle", "jobtitlespan", "subcompanyid1")


@dataclass(frozen=True, repr=False, slots=True)
class OADirectoryQuery:
    """Deployment-local controls for a single authorized OA unit."""

    unit_name: str
    unit_id: str
    virtual_company_id: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.unit_name, str)
            or not self.unit_name
            or self.unit_name != self.unit_name.strip()
            or not isinstance(self.unit_id, str)
            or not _is_decimal(self.unit_id)
            or not isinstance(self.virtual_company_id, str)
            or not _is_decimal(self.virtual_company_id)
        ):
            raise DirectorySourceError("source_unconfigured")


@dataclass(frozen=True, slots=True)
class OADirectoryQueryEvidence:
    """Aggregate evidence for one query, irrespective of unit-wide coverage."""

    organization_node_count: int
    membership_count: int
    successful_page_count: int
    count_before: int
    count_after: int | None
    terminal_verified: bool
    query_complete: bool
    page_error_code: Literal["page_fetch_failed"] | None
    count_error_code: Literal["authoritative_count_after_failed"] | None


class _DirectoryBindingReader(Protocol):
    async def refresh_poll_candidate(
        self, ai_user_id: str, target_system: Literal["oa"], *, tenant_id: str
    ) -> CredentialPollCandidate | None: ...

    async def load(
        self, ai_user_id: str, target_system: str, *, tenant_id: str
    ) -> OASessionCredential | None: ...


class OAOrganizationDirectorySource:
    """Read the declared OA unit through its verified department scopes."""

    def __init__(
        self,
        *,
        session: OAHttpSession,
        query: OADirectoryQuery,
        anchor_department_id: str,
    ) -> None:
        if not _is_decimal(anchor_department_id):
            raise DirectorySourceError("source_unconfigured")
        self._session = session
        self._query = query
        self._unit_id = query.unit_id
        self._anchor_department_id = anchor_department_id
        self._departments: tuple[OrganizationDepartment, ...] | None = None
        self._member_pages: AsyncIterator[tuple[OrganizationUserMembership, ...]] | None = None
        self._unit_count_key: str | None = None

    async def fetch_departments(self) -> tuple[OrganizationDepartment, ...]:
        self._departments = await self._read_unit_tree()
        self._member_pages = self._read_member_pages(self._departments)
        return self._departments

    async def _read_unit_tree(self) -> tuple[OrganizationDepartment, ...]:
        payload = await self._session.get_json(
            _TREE_PATH,
            {
                "id": self._unit_id,
                "type": "1",
                "isVirtual": "0",
                "isLoadSubDepartment": "1",
                "keyword": "",
                "virtualCompanyid": self._query.virtual_company_id,
                "__random__": f"0.{uuid4().int}",
            },
        )
        rows = _rows(payload)
        anchors = [row for row in rows if row.get("id") == self._anchor_department_id]
        department_type = anchors[0].get("type") if len(anchors) == 1 else None
        if not isinstance(department_type, str) or department_type in ("", "1"):
            raise InvalidDirectorySnapshot("unverified OA department type")

        departments: dict[str, dict[str, str]] = {}
        expandable: set[str] = set()
        seen: set[str] = set()
        for node in rows:
            node_id, parent, name = node.get("id"), node.get("pid"), node.get("name")
            is_parent = node.get("isParent")
            if (
                not isinstance(node_id, str)
                or not _is_decimal(node_id)
                or not isinstance(parent, str)
                or not isinstance(name, str)
                or type(is_parent) is not bool
                or node_id in seen
            ):
                raise InvalidDirectorySnapshot("invalid OA directory node")
            seen.add(node_id)
            validate_display_name(name)
            if node_id == self._unit_id and node.get("type") == "1":
                if name != self._query.unit_name:
                    raise InvalidDirectorySnapshot("OA root unit name changed")
                continue
            if node.get("type") != department_type or node.get("psubcompanyid") != self._unit_id:
                raise InvalidDirectorySnapshot("OA department is outside the selected unit")
            if not _is_decimal(parent):
                raise InvalidDirectorySnapshot("OA department has no verified parent")
            departments[node_id] = {
                "id": node_id,
                "pid": "" if parent == self._unit_id else parent,
                "name": name,
                "psubcompanyid": self._unit_id,
            }
            if is_parent:
                expandable.add(node_id)

        parents = {row["pid"] for row in departments.values() if row["pid"]}
        if not departments or parents != expandable or parents - departments.keys():
            raise InvalidDirectorySnapshot("OA directory tree is incomplete")
        return build_directory_departments(tuple(departments.values()))

    async def fetch_authoritative_user_count(self) -> int:
        if self._departments is None:
            raise InvalidDirectorySnapshot("OA directory tree is not initialized")
        # The unit-wide search key is used solely by the count endpoint.
        key = await self._search(department_id="", show_all_levels=True)
        self._unit_count_key = key
        count = await self._count(key)
        if not count:
            raise InvalidDirectorySnapshot("OA unit directory has no personnel")
        return count

    async def fetch_user_page(self, current_page: int) -> OrganizationDirectoryPage:
        if self._member_pages is None or current_page < 1:
            raise InvalidDirectorySnapshot("OA directory read is not initialized")
        memberships = await anext(self._member_pages, None)
        if memberships is not None:
            return OrganizationDirectoryPage(
                current_page=current_page,
                next_page=current_page + 1,
                is_end=False,
                memberships=memberships,
            )

        assert self._departments is not None
        final_departments = await self._read_unit_tree()
        if {item.department_id: item for item in final_departments} != {
            item.department_id: item for item in self._departments
        }:
            raise InvalidDirectorySnapshot("OA unit tree changed during the read")
        return OrganizationDirectoryPage(
            current_page=current_page, next_page=None, is_end=True, memberships=()
        )

    async def _read_member_pages(
        self, departments: tuple[OrganizationDepartment, ...]
    ) -> AsyncIterator[tuple[OrganizationUserMembership, ...]]:
        for department in sorted(departments, key=lambda node: node.department_id):
            department_id = department.department_id
            search_key = await self._search(department_id=department_id, show_all_levels=False)
            if search_key == self._unit_count_key:
                raise InvalidDirectorySnapshot("OA reused the unit count key for a department")
            count = await self._count(search_key)
            page_size: int | None = None
            for page in range(1, count + 2):
                payload = await self._session.post_form(
                    _PAGE_PATH,
                    {"dataKey": search_key, "current": str(page), "sortParams": "[]"},
                )
                if payload.get("status") is not True:
                    raise InvalidDirectorySnapshot("invalid OA directory page status")
                size = _page_size(payload)
                if page_size is not None and size != page_size:
                    raise InvalidDirectorySnapshot("OA directory page size changed")
                page_size = size
                rows = _rows(payload)
                offset = (page - 1) * page_size
                expected_rows = min(page_size, max(count - offset, 0))
                if offset >= count + page_size or len(rows) != expected_rows:
                    raise InvalidDirectorySnapshot("OA department page count does not match")
                if not rows:
                    if count != await self._count(search_key):
                        raise InvalidDirectorySnapshot("OA department count changed")
                    break
                if any(
                    row.get("departmentid") != department_id
                    or row.get("subcompanyid1") != self._unit_id
                    for row in rows
                ):
                    raise InvalidDirectorySnapshot("OA personnel are outside the department")
                normalized = build_directory_page(
                    current_page=page,
                    next_page=page + 1,
                    is_end=False,
                    user_rows=[{key: row.get(key) for key in _MEMBER_FIELDS} for row in rows],
                )
                del payload, rows
                yield normalized.memberships
            else:
                raise InvalidDirectorySnapshot("OA department end page is missing")

    async def _search(self, *, department_id: str, show_all_levels: bool) -> str:
        response = await self._session.post_form(
            _SEARCH_PATH,
            {
                "departmentid": department_id,
                "tabkey": "default_3",
                "showAllLevel": "1" if show_all_levels else "0",
                "virtualtype": "",
                "resourcename": "",
                "manager": "",
                "subcompany": self._unit_id,
                "department": "",
                "telephone": "",
                "mobile": "",
                "mobilecall": "",
                "jobtitle": "",
            },
        )
        search_key = response.get("sessionkey")
        if not isinstance(search_key, str) or not search_key or search_key != search_key.strip():
            raise InvalidDirectorySnapshot("invalid OA directory search key")
        return search_key

    async def _count(self, key: str) -> int:
        payload = await self._session.post_form(_COUNT_PATH, {"dataKey": key})
        count = payload.get("count")
        if payload.get("status") is not True or type(count) is not int or count < 0:
            raise InvalidDirectorySnapshot("invalid OA directory count response")
        return count


def make_oa_directory_transport_factory(
    *,
    base_url: str,
    timeout_seconds: float,
    profile_path: str,
    unit_id: str | None = None,
    unit_name: str | None = None,
    virtual_company_id: str = "0",
) -> TransportFactory | None:
    """Open a directory source for the bound account's current OA unit."""
    if not 0 < timeout_seconds < float("inf") or not _is_decimal(virtual_company_id):
        return None
    try:
        origin, _ = validate_base_url(base_url)
        profile = LiveOAProfileTransport(
            base_url=origin,
            profile_path=profile_path,
            timeout_seconds=timeout_seconds,
            opener_factory=lambda: build_opener(ProxyHandler({}), _NoRedirect()),
        )
    except ValueError:
        return None

    @asynccontextmanager
    async def open_source(
        credential: OASessionCredential,
    ) -> AsyncIterator[OAOrganizationDirectorySource]:
        try:
            payload = await profile.fetch_profile(credential)
            cookie = _SessionCookie(build_cookie_header(credential.cookies))
        except (OSError, OALiveProviderError, ValueError):
            raise DirectorySourceError("source_unavailable") from None
        result = payload.get("result") if payload.get("hasRight") is True else None
        placement = (
            parse_orginfo(result.get("orginfo"), require_complete=True)
            if isinstance(result, dict)
            else None
        )
        del payload, result
        if (
            placement is None
            or placement.department_id is None
            or placement.unit_id is None
            or placement.unit_name is None
            or (unit_id is not None and placement.unit_id != unit_id)
            or (unit_name is not None and placement.unit_name != unit_name)
        ):
            raise DirectorySourceError("source_binding_unavailable")
        session = UrllibOASession(
            base_url=origin,
            timeout_seconds=timeout_seconds,
            opener_factory=lambda _: build_opener(ProxyHandler({}), _NoRedirect(), cookie),
        )
        yield OAOrganizationDirectorySource(
            session=session,
            query=OADirectoryQuery(placement.unit_name, placement.unit_id, virtual_company_id),
            anchor_department_id=placement.department_id,
        )

    return open_source


async def read_bound_oa_directory_snapshot(
    *,
    credential_store: _DirectoryBindingReader,
    ai_user_id: str,
    tenant_id: str,
    base_url: str,
    timeout_seconds: float,
    profile_path: str,
    query: OADirectoryQuery,
    fetched_at: datetime | None = None,
) -> tuple[OrganizationDirectorySnapshot, Callable[[], Awaitable[None]]]:
    """Read a scoped snapshot and return a check for the same live source binding.

    The caller owns authorization and supplies the configured OA origin. This
    path loads the stored session without login or refresh. A publishing caller
    holds the source binding stable and checks it again in its write transaction.
    """
    if not ai_user_id or not tenant_id:
        raise DirectorySourceError("source_unconfigured")
    transport_factory = make_oa_directory_transport_factory(
        base_url=base_url,
        timeout_seconds=timeout_seconds,
        profile_path=profile_path,
        unit_id=query.unit_id,
        unit_name=query.unit_name,
        virtual_company_id=query.virtual_company_id,
    )
    if transport_factory is None:
        raise DirectorySourceError("source_unconfigured")
    try:
        before = await credential_store.refresh_poll_candidate(
            ai_user_id, "oa", tenant_id=tenant_id
        )
        if (
            before is None
            or (before.tenant_id, before.ai_user_id, before.target_system)
            != (tenant_id, ai_user_id, "oa")
            or before.snapshot.absent
        ):
            raise DirectorySourceError("source_binding_unavailable")
        credential = await credential_store.load(ai_user_id, "oa", tenant_id=tenant_id)
        after = await credential_store.refresh_poll_candidate(
            ai_user_id, "oa", tenant_id=tenant_id
        )
    except DirectorySourceError:
        raise
    except Exception:
        raise DirectorySourceError("storage_unavailable") from None
    start = datetime.now(UTC)
    if (
        after is None
        or after.snapshot != before.snapshot
        or credential is None
        or credential.expires_at.utcoffset() is None
        or credential.expires_at <= start
    ):
        raise DirectorySourceError("source_binding_unavailable")

    try:
        async with transport_factory(credential) as source:
            snapshot = await read_directory_snapshot(
                source=source,
                fetched_at=start if fetched_at is None else fetched_at,
            )
    except DirectorySourceError:
        raise
    except Exception:
        raise DirectorySourceError("source_unavailable") from None
    expected_binding = before.snapshot
    expires_at = credential.expires_at

    async def confirm_source_binding() -> None:
        try:
            completed = await credential_store.refresh_poll_candidate(
                ai_user_id, "oa", tenant_id=tenant_id
            )
        except Exception:
            raise DirectorySourceError("storage_unavailable") from None
        if (
            completed is None
            or completed.snapshot != expected_binding
            or expires_at <= datetime.now(UTC)
        ):
            raise DirectorySourceError("source_binding_unavailable")

    await confirm_source_binding()
    return snapshot, confirm_source_binding


async def probe_bound_oa_directory(
    *,
    credential_store: _DirectoryBindingReader,
    ai_user_id: str,
    tenant_id: str,
    base_url: str,
    timeout_seconds: float,
    profile_path: str,
    query: OADirectoryQuery,
) -> OADirectoryQueryEvidence:
    """Check an existing authorized OA binding and return query evidence."""
    snapshot, _ = await read_bound_oa_directory_snapshot(
        credential_store=credential_store,
        ai_user_id=ai_user_id,
        tenant_id=tenant_id,
        base_url=base_url,
        timeout_seconds=timeout_seconds,
        profile_path=profile_path,
        query=query,
    )
    successful_pages = tuple(page for page in snapshot.user_pages if page.error_code is None)
    return OADirectoryQueryEvidence(
        organization_node_count=len(snapshot.departments),
        membership_count=snapshot.returned_user_count,
        successful_page_count=len(successful_pages),
        count_before=snapshot.authoritative_user_count_before,
        count_after=snapshot.authoritative_user_count_after,
        terminal_verified=bool(successful_pages and successful_pages[-1].is_end),
        query_complete=snapshot.is_complete,
        page_error_code=next(
            (page.error_code for page in snapshot.user_pages if page.error_code is not None), None
        ),
        count_error_code=snapshot.count_error_code,
    )


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class _SessionCookie(BaseHandler):
    def __init__(self, value: str) -> None:
        self._value = value

    def http_request(self, request: Request) -> Request:
        request.add_unredirected_header("Cookie", self._value)
        return request

    https_request = http_request


def _rows(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    records = payload.get("datas")
    if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
        raise InvalidDirectorySnapshot("invalid OA directory data rows")
    return records


def _is_decimal(value: str) -> bool:
    return value.isascii() and value.isdecimal()


def _page_size(payload: Mapping[str, Any]) -> int:
    # The top-level pageSize corresponds to the returned slice when both fields exist.
    value = payload.get("pageSize")
    if value is None:
        root = payload.get("rootMap")
        value = root.get("pagesize") if isinstance(root, dict) else None
    if isinstance(value, str) and _is_decimal(value):
        value = int(value)
    if type(value) is not int or value < 1:
        raise InvalidDirectorySnapshot("invalid OA directory page size")
    return value
