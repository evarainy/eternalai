"""Replay and bounded standard-library Live providers for OA reads."""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
import socket
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from http.client import HTTPMessage
from pathlib import Path
from time import monotonic
from types import TracebackType
from typing import IO, Any, NoReturn, Protocol, TypeGuard
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import (
    HTTPRedirectHandler,
    OpenerDirector,
    ProxyHandler,
    Request,
    build_opener,
)
from uuid import UUID

from pydantic import SecretStr, ValidationError

from app.infra.adapters.oa.contracts import (
    OAContractPackProfile,
    OALegacyPendingWorkflowCollection,
    OAPendingWorkflowCollection,
    OAStructuralDriftReport,
    OASystemMessageCollection,
    build_contract_drift_baseline_fingerprint,
    build_live_pending_workflows_fingerprint,
    build_live_system_messages_fingerprint,
    build_structural_fingerprint,
    compare_structural_fingerprints,
    normalize_pending_workflow_records,
    normalize_system_message_records,
)
from app.ports.auth import OASessionCredential
from app.ports.credential_binding import OASessionHeartbeatResult
from app.ports.desk import OAPendingDocumentItem

_CHAT_STAGE_LOGGER = logging.getLogger("uvicorn.error.chat_stages")
_CHAT_STAGE_NODES = frozenset({
    'candidate', 'catalog', 'credential_read', 'execution', 'fixed_reply', 'identity', 'intent',
    'model', 'normalization', 'oa_result', 'oa_route', 'provider_transport'
})
_CHAT_STAGE_OUTCOMES = frozenset({
    'blocked', 'failed', 'ok', 'skipped', 'start', 'unknown'
})
_CHAT_STAGE_REASONS = frozenset({
    'adapter_error', 'adapter_http_500', 'adapter_payload_invalid', 'adapter_timeout',
    'ambiguous', 'argument_validation', 'binding_required', 'blank_input',
    'capability_not_found', 'catalog_invalid', 'completed', 'completion_returned',
    'confirm_required', 'context_length_exceeded', 'credential_not_required',
    'credential_resolved', 'd_form_consumed', 'denied', 'empty', 'empty_response', 'failed',
    'http_server', 'identity_expired', 'identity_revoked', 'identity_unbound', 'internal_error',
    'invalid_request', 'low_confidence', 'match_capability', 'match_none',
    'model_not_available', 'no_active_capability_registered', 'no_capability_found',
    'no_matching_capability', 'no_unique_active_candidate', 'no_visible_capability', 'none',
    'not_configured', 'over_budget', 'payload_invalid', 'payload_received', 'permission_denied',
    'policy_denied', 'provider_error', 'provider_returned', 'rate_limited', 'ready',
    'request_error', 'response_received', 'running', 'schema_invalid',
    'split_key_format', 'split_key_missing', 'split_key_type',
    'structured_output_error', 'timeout', 'unknown', 'unparsed', 'upstream_permission_denied',
    'visible_empty', 'visible_present', 'waiting_user'
}) | frozenset({
    'pw_business_payload', 'pw_count_exceeded', 'pw_count_invalid', 'pw_count_limit',
    'pw_count_mismatch', 'pw_count_page_limit', 'pw_count_status', 'pw_fingerprint', 'pw_json',
    'pw_normalized_contract', 'pw_page_over_size', 'pw_page_records', 'pw_page_size',
    'pw_page_status', 'pw_record_id', 'pw_record_repeated', 'pw_record_type',
    'pw_response_payload', 'pw_split_key', 'oa_business_rejected',
})
# Temporary split diagnostic; accepted only on provider_transport/failed/pending workflows.
_SPLIT_DATA_SHAPE_REASONS = frozenset({
    'split_data_absent', 'split_data_identity_expired', 'split_data_key_invalid',
    'split_data_key_missing', 'split_data_key_valid', 'split_data_nonobject',
    'split_data_permission_denied', 'split_data_unknown'
})
_CHAT_STAGE_CAPABILITIES = frozenset({
    'oa.list_pending_workflows', 'oa.list_system_messages'
})


def _record_chat_stage(
    trace_id: object, node: str, outcome: str, *, reason: object = None,
    capability_id: object = None, elapsed_ms: int | None = None,
    http_status: object = None,
    pending_counts: tuple[int, int, int] | None = None,
) -> None:
    # Project only code-owned enums and Runtime's existing server UUID trace.
    try:
        if type(trace_id) is not str or node not in _CHAT_STAGE_NODES:
            return
        trace = UUID(trace_id)
        if trace.version != 4 or str(trace) != trace_id:
            return
        _CHAT_STAGE_LOGGER.info(
            "chat_stage node=%s outcome=%s capability=%s reason=%s "
            "http_status=%s elapsed_ms=%s trace=%s%s",
            node, outcome if outcome in _CHAT_STAGE_OUTCOMES else "unknown",
            capability_id if type(capability_id) is str
            and capability_id in _CHAT_STAGE_CAPABILITIES else "none" if capability_id is None
            else "other",
            reason if type(reason) is str and (
                reason in _CHAT_STAGE_REASONS
                or (reason in _SPLIT_DATA_SHAPE_REASONS and node == "provider_transport"
                    and outcome == "failed"
                    and capability_id == "oa.list_pending_workflows"))
            else "none" if reason is None else "unknown",
            http_status if type(http_status) is int and 100 <= http_status <= 599 else "null",
            elapsed_ms if type(elapsed_ms) is int and 0 <= elapsed_ms <= 86_400_000
            else "null", trace.hex,
            (
                " native_count=%d pages_read=%d page_rows=%d source_time=unavailable"
                " read_at=%s" % (*pending_counts, datetime.now(UTC).isoformat())
            ) if pending_counts is not None else "",
        )
    except Exception:
        # Diagnostics must not replace the existing business result.
        return


_oa_stage_scope: ContextVar[tuple[object, str] | None] = ContextVar("oa_stage_scope", default=None)


def _record_oa_stage(node: str, outcome: str, *, reason: object = None,
                     http_status: object = None, elapsed_ms: int | None = None,
                     pending_counts: tuple[int, int, int] | None = None) -> None:
    scope = _oa_stage_scope.get()
    if scope is not None:
        _record_chat_stage(scope[0], node, outcome, reason=reason,
                           capability_id=scope[1], http_status=http_status, elapsed_ms=elapsed_ms,
                           pending_counts=pending_counts)


_DEFAULT_MESSAGE_CENTER_PAGE_SIZE = 20
_DEFAULT_MAX_PAGES = 50
_DEFAULT_MAX_RECORDS = 5_000
_DEFAULT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_INITIAL_MESSAGE_CENTER_CURSOR = ("0", "0")
_PENDING_DOCUMENTS_FORM = {
    "btnType": "2",
    "writtendateselect": "0,,",
    "issueddateselect": "0,,",
    "createdateselect": "0,,",
    "lastmodifydateselect": "0,,",
    "deadlineselect": "0,,",
    "opendateselect": "0,,",
    "receivedateselect": "0,,",
    "docnodetype": "-1",
    "customListId": "-5",
    "menuIds": "616,100041",
    "menuPathIds": "616,100041",
    "customTabId": "0",
    "readstatus": "",
    "odocSubject": "",
    "odoctype": "",
    "dispatchnum": "",
    "topictype": "",
    "urgencydegree": "",
    "send_unit": "",
    "receive_unit": "",
    "issueduserid": "",
    "ownerid": "",
    "departmentid": "",
    "dealinguserid": "",
    "undealeduserid": "",
    "receivenum": "",
    "docabstract": "",
    "workflowid": "",
    "requestname": "",
}
_DOCUMENT_LINK_START = r"(?:https?://|/(?!/)|\.\.?/)"
_DIRECT_DOCUMENT_LINK = re.compile(rf"""{_DOCUMENT_LINK_START}[^\s'"<>()]+""", re.I)
_QUOTED_DOCUMENT_LINK = re.compile(
    rf"""(['"])({_DOCUMENT_LINK_START}[^'"\r\n]+)\1""", re.I,
)
_DOCUMENT_LINK_ENTITIES = re.compile(r"&(?:quot|apos|amp|#39);", re.I)
_MAX_CONFIGURED_PAGES = 1_000
_MAX_CONFIGURED_PAGE_SIZE = 1_000
_MAX_CONFIGURED_RECORDS = 1_000_000
_MAX_CONFIGURED_RESPONSE_BYTES = 32 * 1024 * 1024
_PENDING_WORKFLOW_SESSION_KEY_LENGTH = 69
_LEGACY_PENDING_WORKFLOW_PROFILES = frozenset(
    {"ecology9-pending-workflows-v1", "ecology9-pending-workflows-v2"}
)
_MESSAGE_CENTER_PAYLOAD_REASON_CODES = {
    "OA message-center page exceeds the record limit": "page_limit",
    "OA message-center aggregate exceeds the record limit": "aggregate_limit",
    "OA message-center pagination cursor did not advance": "cursor_not_advanced",
    "OA message-center record repeated across pages": "record_repeated",
    "OA message-center response shape changed": "response_shape",
    "OA message-center response status is invalid": "response_status",
    "OA message-center response data is invalid": "response_data",
    "OA message-center response cursor is invalid": "response_cursor",
}
# Pending-workflow payload checks by their code-owned message; only the code is logged.
_PENDING_PAYLOAD_REASON_CODES = {
    "OA pending-workflow split response session key is invalid": "pw_split_key",
    "OA pending-workflow count response status is invalid": "pw_count_status",
    "OA pending-workflow authoritative count is invalid": "pw_count_invalid",
    "OA pending-workflow authoritative count exceeds the record limit": "pw_count_limit",
    "OA pending-workflow data response status is invalid": "pw_page_status",
    "OA pending-workflow data response page size is invalid": "pw_page_size",
    "OA pending-workflow data response records are invalid": "pw_page_records",
    "OA pending-workflow page exceeds its declared size": "pw_page_over_size",
    "OA pending-workflow record must be an object": "pw_record_type",
    "OA pending-workflow record identifier is invalid": "pw_record_id",
    "OA pending-workflow record repeated across pages": "pw_record_repeated",
    "OA pending-workflow response payload is invalid": "pw_business_payload",
    "OA pending-workflow returned count does not match the authoritative count":
        "pw_count_mismatch",
    "OA pending-workflow returned count does not match the authoritative count "
    "within the page limit": "pw_count_page_limit",
    "OA pending-workflow returned count exceeds the authoritative count": "pw_count_exceeded",
    "OA payload structure cannot be fingerprinted": "pw_fingerprint",
    "OA payload violates the normalized contract": "pw_normalized_contract",
    "OA response is not valid JSON": "pw_json",
    "OA response payload is invalid": "pw_response_payload",
}
_COOKIE_NAME_PATTERN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_SESSION_EXPIRED_CODES = frozenset(
    {
        "401",
        "invalid_session",
        "login_required",
        "not_logged_in",
        "not_login",
        "session_expired",
        "session_invalid",
    }
)
# Observed once with a stale Session (2026-10-27), not an official OA meaning: such
# a rejection is only a suspicion that the heartbeat must confirm before relogin.
_PENDING_SESSION_SUSPECT_CODES = frozenset({"002"})
_HEARTBEAT_ALIVE_STATUS = "1"
_PERMISSION_DENIED_CODES = frozenset(
    {
        "403",
        "forbidden",
        "no_permission",
        "permission_denied",
    }
)


class OAReadProvider(Protocol):
    """Narrow provider seam behind the real OA adapter."""

    requires_credential: bool

    async def list_pending_workflows(
        self,
        credential: OASessionCredential | None = None,
    ) -> OAPendingWorkflowCollection: ...

    async def list_system_messages(
        self,
        credential: OASessionCredential | None = None,
    ) -> OASystemMessageCollection: ...


class OAStructuralDriftReporter(Protocol):
    """Optional value-free sink for a Live structural comparison."""

    def __call__(self, report: OAStructuralDriftReport) -> None: ...


class _OAOpenResponse(Protocol):
    def __enter__(self) -> _OAOpenResponse: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...

    def getcode(self) -> int: ...

    def read(self, amount: int = -1) -> bytes: ...


class _OARequestOpener(Protocol):
    def open(self, request: Request, *, timeout: float) -> _OAOpenResponse: ...


class OAContractPackError(RuntimeError):
    """The selected Replay Contract Pack cannot be loaded safely."""


class OAContractPackPayloadInvalid(OAContractPackError):
    """The Contract Pack exists but violates its normalized payload contract."""


class LiveOAReadProviderNotImplemented(RuntimeError):
    """Compatibility error retained for callers from the Replay-only phase."""


class OALiveProviderError(RuntimeError):
    """Base class for safely classified Live OA failures."""


class OALiveIdentityUnbound(OALiveProviderError):
    """The Live request has no user-delegated credential."""


class OALiveIdentityExpired(OALiveProviderError):
    """The local or upstream OA Session requires reauthentication."""


class OALiveSessionSuspected(OALiveIdentityExpired):
    """OA returned a code observed with stale Sessions; liveness is unproven until probed."""

    def __init__(self, message: str, *, step: str) -> None:
        super().__init__(message)
        self.step = step


class OALiveSessionLocallyExpired(OALiveIdentityExpired):
    """Only the locally recorded Session deadline has passed; OA was not asked."""


class OALivePermissionDenied(OALiveProviderError):
    """The authenticated OA user lacks permission for this read."""


class OALiveTimeout(OALiveProviderError):
    """The bounded OA request timed out."""


class OALiveHTTPServerError(OALiveProviderError):
    """OA returned a server-side HTTP failure."""


class OALivePayloadInvalid(OALiveProviderError):
    """OA returned malformed, contradictory, or unnormalizable data."""


class OALiveRequestError(OALiveProviderError):
    """The Live request failed outside a more specific safe classification."""


class OALiveBusinessRejected(OALiveRequestError):
    """OA answered with an explicit ``status=false`` + ``errorCode`` rejection envelope."""


class ReplayOAReadProvider:
    """Load one immutable, fingerprint-bound OA Contract Pack from disk."""

    requires_credential = False

    def __init__(self, contract_pack_dir: Path) -> None:
        self._contract_pack_dir = contract_pack_dir

    async def list_pending_workflows(
        self,
        credential: OASessionCredential | None = None,
    ) -> OAPendingWorkflowCollection:
        del credential
        collection, _fingerprint = _load_contract_pack(self._contract_pack_dir)
        if not isinstance(collection, OAPendingWorkflowCollection):
            raise OAContractPackPayloadInvalid(
                "Contract Pack does not provide pending workflows"
            )
        return collection

    async def list_system_messages(
        self,
        credential: OASessionCredential | None = None,
    ) -> OASystemMessageCollection:
        del credential
        collection, _fingerprint = _load_contract_pack(self._contract_pack_dir)
        if not isinstance(collection, OASystemMessageCollection):
            raise OAContractPackPayloadInvalid(
                "Contract Pack does not provide system messages"
            )
        return collection


class LiveOAReadProvider:
    """Fetch and normalize one user-delegated OA read with bounded pagination."""

    requires_credential = True

    def __init__(
        self,
        *,
        base_url: str,
        message_center_endpoint_path: str,
        pending_workflows_split_page_key_path: str,
        pending_workflows_counts_path: str,
        pending_workflows_datas_path: str,
        pending_workflows_actiontype: str,
        pending_workflows_hide_no_data_tab: str,
        pending_workflows_method: str,
        pending_workflows_offical_type: str,
        pending_workflows_view_scope: str,
        pending_workflows_sort_params: str,
        system_messages_category_id: str,
        system_messages_bizstate: str,
        system_messages_select_state: str,
        timeout_seconds: float,
        pending_workflows_contract_pack_dir: Path,
        system_messages_contract_pack_dir: Path,
        drift_reporter: OAStructuralDriftReporter | None = None,
        page_size: int = _DEFAULT_MESSAGE_CENTER_PAGE_SIZE,
        max_pages: int = _DEFAULT_MAX_PAGES,
        max_records: int = _DEFAULT_MAX_RECORDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        opener_factory: Callable[[], _OARequestOpener] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._base_url, self._allowed_origin = validate_base_url(base_url)
        self._message_center_endpoint_path = validate_endpoint_path(
            message_center_endpoint_path
        )
        self._pending_workflows_split_page_key_path = validate_endpoint_path(
            pending_workflows_split_page_key_path
        )
        self._pending_workflows_counts_path = validate_endpoint_path(
            pending_workflows_counts_path
        )
        self._pending_workflows_datas_path = validate_endpoint_path(
            pending_workflows_datas_path
        )
        self._pending_workflows_split_form = _build_pending_workflows_split_form(
            actiontype=pending_workflows_actiontype,
            hide_no_data_tab=pending_workflows_hide_no_data_tab,
            method=pending_workflows_method,
            offical_type=pending_workflows_offical_type,
            view_scope=pending_workflows_view_scope,
        )
        self._pending_workflows_sort_params = _validate_pending_workflow_form_value(
            pending_workflows_sort_params,
            field_name="sortParams",
        )
        self._system_messages_form = _validate_message_center_form(
            category_id=system_messages_category_id,
            bizstate=system_messages_bizstate,
            select_state=system_messages_select_state,
            allow_empty_category=True,
        )
        if timeout_seconds <= 0:
            raise ValueError("OA HTTP timeout must be positive")
        if not 1 <= page_size <= _MAX_CONFIGURED_PAGE_SIZE:
            raise ValueError("OA message-center page size is outside the allowed range")
        if not 1 <= max_pages <= _MAX_CONFIGURED_PAGES:
            raise ValueError("OA maximum page count is outside the allowed range")
        if not 1 <= max_records <= _MAX_CONFIGURED_RECORDS:
            raise ValueError("OA aggregate record limit is outside the allowed range")
        if not 1 <= max_response_bytes <= _MAX_CONFIGURED_RESPONSE_BYTES:
            raise ValueError("OA response size limit is outside the allowed range")
        pending_collection, pending_expected_fingerprint = _load_contract_pack(
            pending_workflows_contract_pack_dir
        )
        if not isinstance(pending_collection, OAPendingWorkflowCollection):
            raise OAContractPackPayloadInvalid(
                "Live pending-workflow provider requires its matching Contract Pack"
            )
        system_message_collection, system_message_expected_fingerprint = (
            _load_contract_pack(system_messages_contract_pack_dir)
        )
        if not isinstance(system_message_collection, OASystemMessageCollection):
            raise OAContractPackPayloadInvalid(
                "Live system-message provider requires its matching Contract Pack"
            )

        self._timeout_seconds = timeout_seconds
        self._page_size = page_size
        self._max_pages = max_pages
        self._max_records = max_records
        self._max_response_bytes = max_response_bytes
        self._pending_expected_fingerprint = pending_expected_fingerprint
        self._system_message_expected_fingerprint = (
            system_message_expected_fingerprint
        )
        self._drift_reporter = drift_reporter
        self._opener_factory = opener_factory or self._build_isolated_opener
        self._clock = clock

    async def list_pending_workflows(
        self,
        credential: OASessionCredential | None = None,
    ) -> OAPendingWorkflowCollection:
        raw_records: list[Any] = []
        collection: OAPendingWorkflowCollection | None = None
        authoritative_count = 0

        try:
            try:
                raw_records, authoritative_count = (
                    await self._list_pending_workflow_records(credential)
                )
            except OALivePayloadInvalid as error:
                _record_pending_payload_failure("provider_transport", error)
                raise
            _record_oa_stage("normalization", "start")
            try:
                actual_fingerprint = (
                    build_live_pending_workflows_fingerprint(raw_records)
                )
                drift_report = compare_structural_fingerprints(
                    self._pending_expected_fingerprint,
                    actual_fingerprint,
                )
            except (TypeError, ValueError):
                failure = OALivePayloadInvalid("OA payload structure cannot be fingerprinted")
                _record_pending_payload_failure("normalization", failure)
                raise failure from None
            except Exception:
                _log_provider_failure("structural_fingerprint")
                raise OALiveRequestError(
                    "OA response processing failed"
                ) from None
            if self._drift_reporter is not None:
                self._drift_reporter(drift_report)

            try:
                collection = normalize_pending_workflow_records(
                    raw_records,
                    record_limit=self._max_records,
                    authoritative_count=authoritative_count,
                )
            except (TypeError, ValueError):
                failure = OALivePayloadInvalid("OA payload violates the normalized contract")
                _record_pending_payload_failure("normalization", failure)
                raise failure from None
            except Exception:
                _log_provider_failure("normalization")
                raise OALiveRequestError(
                    "OA response processing failed"
                ) from None
            if collection is None:
                _log_provider_failure("normalization")
                raise OALiveRequestError("OA response processing failed")
            return collection
        finally:
            credential = None
            raw_records.clear()
            collection = None
            authoritative_count = 0

    async def list_system_messages(
        self,
        credential: OASessionCredential | None = None,
    ) -> OASystemMessageCollection:
        raw_records: list[Any] = []
        collection: OASystemMessageCollection | None = None

        try:
            raw_records = await self._list_message_center_records(
                credential,
                self._system_messages_form,
            )
            _record_oa_stage("normalization", "start")
            try:
                actual_fingerprint = build_live_system_messages_fingerprint(
                    raw_records
                )
                drift_report = compare_structural_fingerprints(
                    self._system_message_expected_fingerprint,
                    actual_fingerprint,
                )
            except (TypeError, ValueError):
                raise OALivePayloadInvalid(
                    "OA payload structure cannot be fingerprinted"
                ) from None
            except Exception:
                _log_provider_failure("structural_fingerprint")
                raise OALiveRequestError(
                    "OA response processing failed"
                ) from None
            if self._drift_reporter is not None:
                self._drift_reporter(drift_report)

            try:
                collection = normalize_system_message_records(
                    raw_records,
                    record_limit=self._max_records,
                    is_complete=True,
                    link_normalizer=self._normalize_system_message_link,
                )
            except (TypeError, ValueError):
                raise OALivePayloadInvalid(
                    "OA payload violates the normalized contract"
                ) from None
            except Exception:
                _log_provider_failure("normalization")
                raise OALiveRequestError(
                    "OA response processing failed"
                ) from None
            if collection is None:
                _log_provider_failure("normalization")
                raise OALiveRequestError("OA response processing failed")
            return collection
        finally:
            credential = None
            raw_records.clear()
            collection = None

    async def list_pending_documents_page(
        self, credential: OASessionCredential | None, *, page: int = 1,
    ) -> tuple[list[OAPendingDocumentItem], int, int]:
        if page < 1:
            raise ValueError("OA pending-document page must be positive")
        cookie_header = self._desk_read_cookie_header(credential)
        opener = self._opener_factory()

        split = await self._request_form_payload(
            opener=opener,
            cookie_header=cookie_header,
            endpoint_path="/api/odoc/odocCustomPage/getCustomPageList",
            parameters=_PENDING_DOCUMENTS_FORM,
        )
        _check_pending_documents_response(split, step="split")
        sessionkey = split.get("sessionkey")
        if not isinstance(sessionkey, str) or not sessionkey.strip():
            raise OALivePayloadInvalid("OA pending-document query key is missing")

        counts = await self._request_form_payload(
            opener=opener,
            cookie_header=cookie_header,
            endpoint_path="/api/ec/dev/table/counts",
            parameters={"dataKey": sessionkey},
        )
        _check_pending_documents_response(counts, step="counts")
        total = counts.get("count")
        if counts.get("status") is not True or type(total) is not int or total < 0:
            raise OALivePayloadInvalid("OA pending-document count is invalid")

        data = await self._request_form_payload(
            opener=opener,
            cookie_header=cookie_header,
            endpoint_path="/api/ec/dev/table/datas",
            parameters={"dataKey": sessionkey, "current": str(page), "sortParams": "[]"},
        )
        _check_pending_documents_response(data, step="datas")
        rows, page_size_raw = data.get("datas"), data.get("pageSize")
        if (
            data.get("status") is not True
            or not isinstance(rows, list)
            or not isinstance(page_size_raw, str)
            or not re.fullmatch(r"[1-9][0-9]*", page_size_raw)
        ):
            raise OALivePayloadInvalid("OA pending-document page is invalid")
        try:
            page_size = int(page_size_raw)
        except ValueError:
            raise OALivePayloadInvalid("OA pending-document page size is invalid") from None
        return [self._pending_document_item(row) for row in rows], total, page_size

    async def list_system_messages_first_page(
        self, credential: OASessionCredential | None,
    ) -> tuple[OASystemMessageCollection, bool]:
        cookie_header = self._desk_read_cookie_header(credential)
        payload = await self._request_message_center_page(
            opener=self._opener_factory(),
            cookie_header=cookie_header,
            form=self._system_messages_form,
            cursor=_INITIAL_MESSAGE_CENTER_CURSOR,
        )
        _raise_for_business_error(payload)
        records, next_cursor = _read_message_center_page(payload)
        try:
            collection = normalize_system_message_records(
                records,
                record_limit=self._page_size,
                is_complete=not records,
                link_normalizer=self._normalize_system_message_link,
            )
        except (TypeError, ValueError):
            raise OALivePayloadInvalid("OA system-message page is invalid") from None
        return collection, bool(records) and next_cursor != _INITIAL_MESSAGE_CENTER_CURSOR

    def _desk_read_cookie_header(self, credential: OASessionCredential | None) -> str:
        if credential is None:
            raise OALiveIdentityUnbound("OA credential is required")
        ttl_status = _credential_ttl_status(credential.expires_at, self._clock())
        if ttl_status == "invalid":
            raise OALiveRequestError("OA credential expiry is invalid")
        if ttl_status == "expired":
            raise OALiveSessionLocallyExpired("OA Session has expired")
        return build_cookie_header(credential.cookies)

    def _pending_document_item(self, row: object) -> OAPendingDocumentItem:
        if not isinstance(row, Mapping):
            raise OALivePayloadInvalid("OA pending-document row is invalid")
        document_ref = row.get("requestid")
        title_span = row.get("requestnamespan")
        if not isinstance(document_ref, str) or not document_ref.strip():
            raise OALivePayloadInvalid("OA pending-document identifier is invalid")
        if not isinstance(title_span, str):
            raise OALivePayloadInvalid("OA pending-document title is invalid")
        title = _pending_document_text(title_span)
        if not title:
            raise OALivePayloadInvalid("OA pending-document title is invalid")
        return OAPendingDocumentItem(
            document_ref=document_ref,
            title=title,
            drafter=_pending_document_text(row.get("createrspan")) or None,
            drafted_at=_pending_document_text(row.get("createdatespan")) or None,
            link=self._pending_document_link(title_span, document_ref),
        )

    def _pending_document_link(self, title_span: str, document_ref: str) -> str | None:
        raw = _DOCUMENT_LINK_ENTITIES.sub(
            lambda match: html.unescape(match[0].lower()), title_span.strip(),
        )
        candidates = (
            [raw] if _DIRECT_DOCUMENT_LINK.fullmatch(raw)
            else [match[2] for match in _QUOTED_DOCUMENT_LINK.finditer(raw)]
        )
        paths: set[str] = set()
        for candidate in candidates:
            # Browser URL parsing treats backslashes as separators for HTTP(S).
            if "\\" in candidate or "\t" in candidate:
                continue
            try:
                candidate_url = urlsplit(candidate)
                if candidate_url.scheme and not candidate_url.netloc:
                    continue
                url = urlsplit(urljoin(self._base_url, candidate))
                if (
                    url.scheme not in {"http", "https"}
                    or url.username is not None
                    or url.password is not None
                    or url.port == 0
                    or origin_tuple(url) != self._allowed_origin
                    or url.path.startswith("//")
                ):
                    continue
            except ValueError:
                continue
            paths.add(urlunsplit(("", "", url.path or "/", url.query, url.fragment)))
        if len(paths) != 1:
            return None
        link = paths.pop()
        query = parse_qs(urlsplit(link).query, keep_blank_values=True)
        return link if query.get("requestid") == [document_ref] else None

    async def _list_pending_workflow_records(
        self,
        credential: OASessionCredential | None,
    ) -> tuple[list[Any], int]:
        """Run splitPageKey -> counts -> datas and return only a proven aggregate."""

        if credential is None:
            raise OALiveIdentityUnbound("OA credential is required")
        cookie_header = ""
        sessionkey = ""
        opener: _OARequestOpener | None = None
        split_payload: dict[str, Any] | None = None
        counts_payload: dict[str, Any] | None = None
        datas_payload: dict[str, Any] | None = None
        raw_records: list[Any] = []
        completed_records: list[Any] | None = None
        page_records: list[Any] = []
        seen_todo_ids: set[str] = set()
        authoritative_count = 0
        parsed_value: Any = None
        payload_error_kind: str | None = None
        record: Any = None
        todo_id = ""

        try:
            ttl_status = _credential_ttl_status(
                credential.expires_at,
                self._clock(),
            )
            if ttl_status == "invalid":
                raise OALiveRequestError("OA credential expiry is invalid")
            if ttl_status == "expired":
                raise OALiveSessionLocallyExpired("OA Session has expired")
            cookie_header = build_cookie_header(credential.cookies)
            opener = self._opener_factory()

            split_payload = await self._request_form_payload(
                opener=opener,
                cookie_header=cookie_header,
                endpoint_path=self._pending_workflows_split_page_key_path,
                parameters=self._pending_workflows_split_form,
            )
            parsed_value, payload_error_kind = _consume_pending_workflow_value(
                split_payload,
                _read_pending_workflow_sessionkey,
                check_business_envelope=True,
                step="split",
            )
            split_payload = None
            if payload_error_kind is not None:
                _raise_pending_workflow_payload_error(payload_error_kind, step="split")
            sessionkey = parsed_value
            parsed_value = None
            payload_error_kind = None

            # ``getUnoperators`` changes response shape on empty pages, while
            # ``checks`` and ``getWfListParams`` add no consumed bare business
            # field. Skip all three; HTML span twins are intentionally excluded.
            counts_payload = await self._request_form_payload(
                opener=opener,
                cookie_header=cookie_header,
                endpoint_path=self._pending_workflows_counts_path,
                parameters={"dataKey": sessionkey},
            )
            parsed_value, payload_error_kind = _consume_pending_workflow_value(
                counts_payload,
                _read_pending_workflow_count,
                check_business_envelope=True,
                step="counts",
            )
            counts_payload = None
            if payload_error_kind is not None:
                _raise_pending_workflow_payload_error(payload_error_kind, step="counts")
            authoritative_count = parsed_value
            parsed_value = None
            payload_error_kind = None
            if authoritative_count > self._max_records:
                raise OALivePayloadInvalid(
                    "OA pending-workflow authoritative count exceeds the record limit"
                )

            for page_number in range(1, self._max_pages + 1):
                datas_payload = await self._request_form_payload(
                    opener=opener,
                    cookie_header=cookie_header,
                    endpoint_path=self._pending_workflows_datas_path,
                    parameters={
                        "current": str(page_number),
                        "dataKey": sessionkey,
                        "sortParams": self._pending_workflows_sort_params,
                    },
                )
                parsed_value, payload_error_kind = _consume_pending_workflow_value(
                    datas_payload,
                    _read_pending_workflow_page,
                    check_business_envelope=True,
                    step="datas",
                )
                datas_payload = None
                if payload_error_kind is not None:
                    _raise_pending_workflow_payload_error(payload_error_kind, step="datas")
                page_records, response_page_size = parsed_value
                parsed_value = None
                payload_error_kind = None
                if len(page_records) > response_page_size:
                    raise OALivePayloadInvalid(
                        "OA pending-workflow page exceeds its declared size"
                    )
                if not page_records and len(raw_records) != authoritative_count:
                    raise OALivePayloadInvalid(
                        "OA pending-workflow returned count does not match the authoritative count"
                    )

                for record in page_records:
                    parsed_value, payload_error_kind = (
                        _consume_pending_workflow_value(
                            record,
                            _pending_workflow_record_identifier,
                            check_business_envelope=False,
                        )
                    )
                    record = None
                    if payload_error_kind is not None:
                        _raise_pending_workflow_payload_error(payload_error_kind)
                    todo_id = parsed_value
                    parsed_value = None
                    payload_error_kind = None
                    if todo_id in seen_todo_ids:
                        raise OALivePayloadInvalid(
                            "OA pending-workflow record repeated across pages"
                        )
                    seen_todo_ids.add(todo_id)
                raw_records.extend(page_records)
                page_records.clear()
                if len(raw_records) > authoritative_count:
                    raise OALivePayloadInvalid(
                        "OA pending-workflow returned count exceeds "
                        "the authoritative count"
                    )
                if len(raw_records) == authoritative_count:
                    break
            else:
                raise OALivePayloadInvalid(
                    "OA pending-workflow returned count does not match "
                    "the authoritative count within the page limit"
                )
            _record_oa_stage(
                "provider_transport", "ok", reason="payload_received",
                pending_counts=(authoritative_count, page_number, len(raw_records)),
            )
            completed_records = raw_records
            raw_records = []
            return completed_records, authoritative_count
        finally:
            credential = None
            cookie_header = ""
            sessionkey = ""
            opener = None
            split_payload = None
            counts_payload = None
            datas_payload = None
            raw_records.clear()
            page_records.clear()
            completed_records = None
            seen_todo_ids.clear()
            authoritative_count = 0
            parsed_value = None
            payload_error_kind = None
            record = None
            todo_id = ""

    async def _list_message_center_records(
        self,
        credential: OASessionCredential | None,
        form: Mapping[str, str],
    ) -> list[Any]:
        if credential is None:
            raise OALiveIdentityUnbound("OA credential is required")
        cookie_header = ""
        opener: _OARequestOpener | None = None
        payload: dict[str, Any] | None = None
        page_records: list[Any] = []
        raw_records: list[Any] = []
        completed_records: list[Any] | None = None
        seen_record_fingerprints: set[bytes] = set()
        cursor = _INITIAL_MESSAGE_CENTER_CURSOR
        next_cursor = _INITIAL_MESSAGE_CENTER_CURSOR
        payload_error_message = ""
        payload_error_reason = "payload_invalid"

        try:
            ttl_status = _credential_ttl_status(
                credential.expires_at,
                self._clock(),
            )
            if ttl_status == "invalid":
                raise OALiveRequestError("OA credential expiry is invalid")
            if ttl_status == "expired":
                raise OALiveSessionLocallyExpired("OA Session has expired")
            cookie_header = build_cookie_header(credential.cookies)
            opener = self._opener_factory()

            # Inferred pending P2-OA-INTRANET-SMOKE-001: feed each response's
            # msgid/mintime back into the same-named request fields verbatim;
            # require every later page to keep the first page's exact envelope;
            # and treat only an explicit empty data page as successful termination.
            # Any conflicting signal fails closed through cursor, shape, or limit checks.
            for page_number in range(1, self._max_pages + 1):
                assert opener is not None
                payload = await self._request_message_center_page(
                    opener=opener,
                    cookie_header=cookie_header,
                    form=form,
                    cursor=cursor,
                )
                page_error_kind: str | None = None
                is_complete = False
                try:
                    _raise_for_business_error(payload)
                    page_records, next_cursor = _read_message_center_page(payload)
                    if len(page_records) > self._page_size:
                        raise OALivePayloadInvalid(
                            "OA message-center page exceeds the record limit"
                        )
                    aggregate_record_count = len(raw_records) + len(page_records)
                    if aggregate_record_count > self._max_records:
                        raise OALivePayloadInvalid(
                            "OA message-center aggregate exceeds the record limit"
                        )
                    is_complete = not page_records
                    if page_records and next_cursor == cursor:
                        raise OALivePayloadInvalid(
                            "OA message-center pagination cursor did not advance"
                        )
                    for record in page_records:
                        record_fingerprint = _message_center_record_fingerprint(record)
                        if record_fingerprint in seen_record_fingerprints:
                            raise OALivePayloadInvalid(
                                "OA message-center record repeated across pages"
                            )
                        seen_record_fingerprints.add(record_fingerprint)
                except OALiveIdentityExpired:
                    page_error_kind = "identity_expired"
                except OALivePermissionDenied:
                    page_error_kind = "permission_denied"
                except OALivePayloadInvalid as exc:
                    payload_error_message, payload_error_reason = (
                        _safe_message_center_payload_error(exc)
                    )
                    page_error_kind = "payload_invalid"
                except OALiveProviderError:
                    page_error_kind = "payload_invalid"
                except Exception:
                    _log_provider_failure("payload_processing")
                    page_error_kind = "request_error"
                if page_error_kind is not None:
                    if page_error_kind == "payload_invalid":
                        _log_message_center_payload_rejection(
                            reason=payload_error_reason,
                            page_number=page_number,
                            payload=payload,
                            aggregate_record_count=len(raw_records),
                            cursor=cursor,
                            next_cursor=next_cursor,
                        )
                    payload = None
                    page_records.clear()
                    if page_error_kind == "identity_expired":
                        raise OALiveIdentityExpired(
                            "OA Session is no longer valid"
                        )
                    if page_error_kind == "permission_denied":
                        raise OALivePermissionDenied(
                            "OA permission was denied"
                        )
                    if page_error_kind == "request_error":
                        raise OALiveRequestError(
                            "OA response processing failed"
                        )
                    raise OALivePayloadInvalid(
                        payload_error_message or "OA response payload is invalid"
                    )

                raw_records.extend(page_records)
                page_records.clear()
                if is_complete:
                    completed_records = raw_records
                    raw_records = []
                    return completed_records
                if page_number == self._max_pages:
                    _log_message_center_payload_rejection(
                        reason="pagination_page_limit",
                        page_number=page_number,
                        payload=payload,
                        aggregate_record_count=len(raw_records),
                        cursor=cursor,
                        next_cursor=next_cursor,
                    )
                    raise OALivePayloadInvalid(
                        "OA message-center pagination may be truncated at the page limit"
                    )
                cursor = next_cursor
            raise OALivePayloadInvalid(
                "OA message-center pagination did not terminate"
            )  # pragma: no cover
        finally:
            cookie_header = ""
            credential = None
            opener = None
            payload = None
            page_records.clear()
            raw_records.clear()
            completed_records = None
            seen_record_fingerprints.clear()
            cursor = _INITIAL_MESSAGE_CENTER_CURSOR
            next_cursor = _INITIAL_MESSAGE_CENTER_CURSOR
            payload_error_message = ""
            payload_error_reason = ""

    def _build_isolated_opener(self) -> OpenerDirector:
        return build_opener(
            ProxyHandler({}),
            SameOriginRedirectHandler(self._allowed_origin),
        )

    def _normalize_system_message_link(self, value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme
            or parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
        ):
            if (
                parsed.scheme.lower() not in {"http", "https"}
                or parsed.hostname is None
                or parsed.username is not None
                or parsed.password is not None
                or origin_tuple(parsed) != self._allowed_origin
            ):
                raise ValueError("OA system-message link is not same-origin")
            relative = parsed.path or "/"
            if parsed.query:
                relative = f"{relative}?{parsed.query}"
            if parsed.fragment:
                relative = f"{relative}#{parsed.fragment}"
            return relative
        if not value.startswith("/") or value.startswith("//"):
            raise ValueError("OA system-message link is not host-relative")
        return value

    async def _request_message_center_page(
        self,
        *,
        opener: _OARequestOpener,
        cookie_header: str,
        form: Mapping[str, str],
        cursor: tuple[str, str],
    ) -> dict[str, Any]:
        parameters = {
            "id": form["id"],
            "pagesize": str(self._page_size),
            "msgid": cursor[0],
            "mintime": cursor[1],
            "bizstate": form["bizstate"],
            "selectState": form["selectState"],
        }
        try:
            return await self._request_form_payload(
                opener=opener,
                cookie_header=cookie_header,
                endpoint_path=self._message_center_endpoint_path,
                parameters=parameters,
            )
        finally:
            parameters.clear()
            del cursor
            del form
            del cookie_header
            del opener

    async def _request_form_payload(
        self,
        *,
        opener: _OARequestOpener,
        cookie_header: str,
        endpoint_path: str,
        parameters: Mapping[str, str],
    ) -> dict[str, Any]:
        started = monotonic()
        _record_oa_stage("provider_transport", "start")
        owned_parameters = dict(parameters)
        encoded_parameters = b""
        payload: dict[str, Any] | None = None
        error_kind: str | None = None
        request: Request | None = None
        try:
            encoded_parameters = urlencode(owned_parameters).encode("ascii")
            request = Request(
                f"{self._base_url}{endpoint_path}",
                data=encoded_parameters,
                headers={
                    "Accept": "*/*",
                    "Accept-Language": "zh-CN,zh;q=0.9",
                    "Content-Type": (
                        "application/x-www-form-urlencoded; charset=utf-8"
                    ),
                    "Cookie": cookie_header,
                    "Origin": self._base_url,
                    "Referer": f"{self._base_url}/wui/index.html",
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 6.1; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/86.0.4240.111 Safari/537.36"
                    ),
                    "X-Requested-With": "XMLHttpRequest",
                },
                method="POST",
            )
            payload = await asyncio.to_thread(self._open_json, opener, request)
        except HTTPError as exc:
            _record_oa_stage("provider_transport", "failed",
                             reason=_http_error_kind(int(exc.code)), http_status=exc.code)
            error_kind = _http_error_kind(int(exc.code))
        except OALiveIdentityUnbound:
            error_kind = "identity_unbound"
        except OALiveIdentityExpired:
            error_kind = "identity_expired"
        except OALivePermissionDenied:
            error_kind = "permission_denied"
        except OALiveTimeout:
            error_kind = "timeout"
        except OALiveHTTPServerError:
            error_kind = "http_server"
        except OALivePayloadInvalid:
            error_kind = "payload_invalid"
        except OALiveProviderError:
            error_kind = "request_error"
        except (TimeoutError, socket.timeout):
            error_kind = "timeout"
        except URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                error_kind = "timeout"
            else:
                error_kind = "request_error"
        except (UnicodeError, json.JSONDecodeError, ValueError):
            error_kind = "payload_invalid"
        except OSError:
            error_kind = "request_error"
        except Exception:
            _log_provider_failure("http_request")
            error_kind = "request_error"
        finally:
            _record_oa_stage(
                "provider_transport",
                "failed" if error_kind is not None or payload is None else "ok",
                reason=error_kind or (
                    "payload_received" if payload is not None else "request_error"),
                elapsed_ms=round((monotonic() - started) * 1000),
            )
            request = None
            encoded_parameters = b""
            owned_parameters.clear()
            del parameters
            del endpoint_path
            del cookie_header
            del opener

        if error_kind == "identity_unbound":
            raise OALiveIdentityUnbound("OA credential is required")
        if error_kind == "identity_expired":
            raise OALiveIdentityExpired("OA Session is no longer valid")
        if error_kind == "permission_denied":
            raise OALivePermissionDenied("OA permission was denied")
        if error_kind == "timeout":
            raise OALiveTimeout("OA request timed out")
        if error_kind == "http_server":
            raise OALiveHTTPServerError("OA returned a server error")
        if error_kind == "payload_invalid":
            raise OALivePayloadInvalid("OA response is not valid JSON")
        if error_kind is not None:
            raise OALiveRequestError("OA network request failed")
        if payload is None:
            raise OALiveRequestError("OA response is unavailable")
        return payload

    def _open_json(
        self,
        opener: _OARequestOpener,
        request: Request,
    ) -> dict[str, Any]:
        with opener.open(request, timeout=self._timeout_seconds) as response:
            status_code = int(response.getcode())
            _record_oa_stage("provider_transport",
                             "ok" if 200 <= status_code < 300 else "failed",
                             reason="response_received", http_status=status_code)
            raise_for_http_status(status_code)
            raw = response.read(self._max_response_bytes + 1)
        if len(raw) > self._max_response_bytes:
            raise ValueError("OA response exceeds the size limit")
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("OA response must be a JSON object")
        return {str(key): value for key, value in payload.items()}


_SESSION_LOGGER = logging.getLogger("uvicorn.error.oa_session")
_HEARTBEAT_MAX_RESPONSE_BYTES = 4_096


class OASessionHeartbeat:
    """Official OA heartbeat: proves or disproves Session liveness, never mints one.

    ``alive``/``dead`` are verified answers; timeout, transport, 5xx, 403 and non-JSON
    raise the existing Live errors so callers treat the probe as unavailable.
    """

    def __init__(
        self,
        *,
        base_url: str,
        heartbeat_path: str,
        timeout_seconds: float,
        opener_factory: Callable[[], _OARequestOpener] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._base_url, self._allowed_origin = validate_base_url(base_url)
        self._heartbeat_path = validate_endpoint_path(heartbeat_path)
        if timeout_seconds <= 0:
            raise ValueError("OA HTTP timeout must be positive")
        self._timeout_seconds = timeout_seconds
        self._opener_factory = opener_factory or self._build_isolated_opener
        self._clock = clock

    def _build_isolated_opener(self) -> OpenerDirector:
        return build_opener(
            ProxyHandler({}),
            SameOriginRedirectHandler(self._allowed_origin),
        )

    async def __call__(self, credential: OASessionCredential) -> OASessionHeartbeatResult:
        started = monotonic()
        http_status: int | None = None
        cookie_names: tuple[str, ...] = ()
        result: str = "unavailable"
        cookie_header = build_cookie_header(credential.cookies)
        request = Request(
            f"{self._base_url}{self._heartbeat_path}?"
            f"{int(self._clock().timestamp() * 1000)}",
            headers={
                "Accept": "application/json, text/plain, */*",
                "Cookie": cookie_header,
                "Referer": f"{self._base_url}/wui/index.html",
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 6.1; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/86.0.4240.111 Safari/537.36"
                ),
                "X-Requested-With": "XMLHttpRequest",
            },
            method="GET",
        )
        cookie_header = ""
        try:
            http_status, cookie_names, payload = await asyncio.to_thread(
                self._open, self._opener_factory(), request
            )
            try:
                _raise_for_business_error(payload)
            except OALiveIdentityExpired:
                result = "dead"
            else:
                status = payload.get("status")
                alive = (
                    isinstance(status, (str, int))
                    and not isinstance(status, bool)
                    and str(status).strip() == _HEARTBEAT_ALIVE_STATUS
                )
                result = "alive" if alive else "dead"
        except OALiveIdentityExpired:
            result = "dead"
        except HTTPError as exc:
            http_status = int(exc.code)
            if http_status == 401:
                result = "dead"
            else:
                _raise_heartbeat_unavailable(_http_error_kind(http_status))
        except OALiveProviderError:
            raise
        except (TimeoutError, socket.timeout):
            _raise_heartbeat_unavailable("timeout")
        except URLError as exc:
            _raise_heartbeat_unavailable(
                "timeout" if isinstance(exc.reason, (TimeoutError, socket.timeout))
                else "request_error"
            )
        except (UnicodeError, ValueError):
            _raise_heartbeat_unavailable("payload_invalid")
        except OSError:
            _raise_heartbeat_unavailable("request_error")
        finally:
            del request
            _SESSION_LOGGER.info(
                "oa_heartbeat result=%s http_status=%s set_cookie_names=%s elapsed_ms=%s",
                result,
                http_status if http_status is not None else "null",
                ",".join(cookie_names) or "-",
                round((monotonic() - started) * 1000),
            )
        return "alive" if result == "alive" else "dead"

    def _open(
        self, opener: _OARequestOpener, request: Request
    ) -> tuple[int, tuple[str, ...], dict[str, Any]]:
        with opener.open(request, timeout=self._timeout_seconds) as response:
            status_code = int(response.getcode())
            cookie_names = _set_cookie_names(getattr(response, "headers", None))
            raise_for_http_status(status_code)
            raw = response.read(_HEARTBEAT_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _HEARTBEAT_MAX_RESPONSE_BYTES:
            raise ValueError("OA heartbeat response exceeds the size limit")
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("OA heartbeat response must be a JSON object")
        return status_code, cookie_names, {str(key): value for key, value in payload.items()}


def _set_cookie_names(headers: object) -> tuple[str, ...]:
    """Return only syntactically valid Set-Cookie names; values are never kept."""

    get_all = getattr(headers, "get_all", None)
    if not callable(get_all):
        return ()
    names: set[str] = set()
    for header in get_all("Set-Cookie") or ():
        name = str(header).split("=", 1)[0].strip()
        if _COOKIE_NAME_PATTERN.fullmatch(name) is not None:
            names.add(name)
    return tuple(sorted(names))


def _raise_heartbeat_unavailable(kind: str) -> NoReturn:
    if kind == "timeout":
        raise OALiveTimeout("OA heartbeat timed out")
    if kind == "http_server":
        raise OALiveHTTPServerError("OA heartbeat returned a server error")
    if kind == "permission_denied":
        raise OALivePermissionDenied("OA heartbeat permission was denied")
    if kind == "payload_invalid":
        raise OALivePayloadInvalid("OA heartbeat response is invalid")
    raise OALiveRequestError("OA heartbeat request failed")


class SameOriginRedirectHandler(HTTPRedirectHandler):
    """Allow same-origin redirects while stopping Cookie-bearing cross-host hops."""

    def __init__(self, allowed_origin: tuple[str, str, int]) -> None:
        super().__init__()
        self._allowed_origin = allowed_origin

    def redirect_request(
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> Request | None:
        if origin_tuple(urlsplit(newurl)) != self._allowed_origin:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _load_contract_pack(
    contract_pack_dir: Path,
) -> tuple[
    OALegacyPendingWorkflowCollection
    | OAPendingWorkflowCollection
    | OASystemMessageCollection,
    dict[str, Any],
]:
    profile_payload = _load_json(contract_pack_dir / "profile.json")
    try:
        profile = OAContractPackProfile.model_validate(
            profile_payload,
            strict=True,
        )
    except ValidationError:
        raise OAContractPackError("Contract Pack profile is invalid") from None

    if profile.profile_version != contract_pack_dir.name:
        raise OAContractPackError("Contract Pack directory and profile disagree")

    sample_payload = _load_json(contract_pack_dir / profile.sample_file)
    fingerprint_payload = _load_json(contract_pack_dir / profile.fingerprint_file)
    built_fingerprint = build_structural_fingerprint(sample_payload)
    if fingerprint_payload != built_fingerprint:
        raise OAContractPackError("Contract Pack structural fingerprint mismatch")

    collection_model: (
        type[OALegacyPendingWorkflowCollection]
        | type[OAPendingWorkflowCollection]
        | type[OASystemMessageCollection]
    )
    if profile.capability_id == "oa.list_pending_workflows":
        if profile.profile_version in _LEGACY_PENDING_WORKFLOW_PROFILES:
            collection_model = OALegacyPendingWorkflowCollection
        else:
            collection_model = OAPendingWorkflowCollection
    else:
        collection_model = OASystemMessageCollection
    try:
        collection = collection_model.model_validate(sample_payload, strict=True)
    except ValidationError:
        raise OAContractPackPayloadInvalid(
            "Contract Pack sample violates the normalized OA model"
        ) from None
    if not isinstance(fingerprint_payload, dict):
        raise OAContractPackError("Contract Pack fingerprint is invalid")
    drift_baseline = build_contract_drift_baseline_fingerprint(sample_payload)
    return collection, drift_baseline


def _load_json(path: Path) -> Any:
    try:
        raw = path.read_text(encoding="utf-8")
        return json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise OAContractPackError("Contract Pack file cannot be loaded") from None


def validate_base_url(base_url: str) -> tuple[str, tuple[str, str, int]]:
    parsed = urlsplit(base_url.strip())
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ValueError("OA base URL must be an HTTP(S) origin without credentials")
    origin = origin_tuple(parsed)
    normalized = f"{parsed.scheme.lower()}://{parsed.netloc.rstrip('/')}"
    return normalized, origin


def validate_endpoint_path(endpoint_path: str) -> str:
    parsed = urlsplit(endpoint_path)
    if (
        not endpoint_path.startswith("/")
        or endpoint_path.startswith("//")
        or parsed.scheme
        or parsed.netloc
        or parsed.query
        or parsed.fragment
        or "\\" in endpoint_path
    ):
        raise ValueError("OA endpoint path must be a relative absolute-path reference")
    return parsed.path


def origin_tuple(parsed: Any) -> tuple[str, str, int]:
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()
    default_port = 443 if scheme == "https" else 80
    return scheme, hostname, parsed.port or default_port


def _credential_ttl_status(
    expires_at: datetime,
    now: datetime,
) -> str:
    if (
        expires_at.tzinfo is None
        or expires_at.utcoffset() is None
        or now.tzinfo is None
        or now.utcoffset() is None
    ):
        return "invalid"
    if expires_at <= now:
        return "expired"
    return "active"


def build_cookie_header(cookies: Mapping[str, SecretStr]) -> str:
    if not cookies:
        raise OALiveRequestError("OA credential has no Session cookies")
    pairs: list[str] = []
    value = ""
    secret: SecretStr | None = None
    invalid = False
    unexpected = False
    try:
        for name, secret in sorted(cookies.items()):
            value = secret.get_secret_value()
            if (
                _COOKIE_NAME_PATTERN.fullmatch(name) is None
                or not value
                or ";" in value
                or any(
                    ord(character) < 0x20 or ord(character) == 0x7F
                    for character in value
                )
            ):
                invalid = True
                break
            pairs.append(f"{name}={value}")
    except Exception:
        unexpected = True
    value = ""
    secret = None
    del cookies
    if unexpected:
        pairs.clear()
        _log_provider_failure("cookie_header")
        raise OALiveRequestError("OA Session cookie cannot be prepared")
    if invalid:
        pairs.clear()
        raise OALiveRequestError("OA Session cookie is invalid")
    header = "; ".join(pairs)
    pairs.clear()
    return header


def _http_error_kind(status_code: int) -> str:
    if status_code == 401:
        return "identity_expired"
    if status_code == 403:
        return "permission_denied"
    if 500 <= status_code < 600:
        return "http_server"
    return "request_error"


def _record_pending_payload_failure(node: str, error: OALivePayloadInvalid) -> None:
    # The message is a code-owned constant; only its mapped code is recorded.
    _record_oa_stage(
        node, "failed", reason=_PENDING_PAYLOAD_REASON_CODES.get(str(error), "payload_invalid")
    )


def _log_provider_failure(stage: str) -> None:
    logging.getLogger(__name__).error(
        "oa_live_provider_failure stage=%s classification=adapter_error",
        stage,
    )


def _safe_message_center_payload_error(
    error: OALivePayloadInvalid,
) -> tuple[str, str]:
    message = str(error)
    reason = _MESSAGE_CENTER_PAYLOAD_REASON_CODES.get(message)
    if reason is None:
        return "OA response payload is invalid", "payload_invalid"
    return message, reason


def _log_message_center_payload_rejection(
    *,
    reason: str,
    page_number: int,
    payload: Mapping[str, Any] | None,
    aggregate_record_count: int,
    cursor: tuple[str, str],
    next_cursor: tuple[str, str],
) -> None:
    data = payload.get("data") if payload is not None else None
    page_record_count = len(data) if isinstance(data, list) else -1
    cursor_fields = (
        "".join(
            "1" if payload is not None and key in payload else "0"
            for key in ("maxtime", "mintime", "msgid")
        )
        if payload is not None
        else "000"
    )
    logging.getLogger(__name__).warning(
        "oa_live_message_center_payload_rejected reason=%s page=%d "
        "page_records=%d aggregate_records=%d cursor_fields=%s "
        "cursor_advanced=%s",
        reason,
        page_number,
        page_record_count,
        aggregate_record_count,
        cursor_fields,
        next_cursor != cursor,
    )
    data = None


def report_oa_structural_drift(report: OAStructuralDriftReport) -> None:
    """Emit only value-free structural metadata for production Live drift."""

    if report.matches:
        return
    logging.getLogger(__name__).warning(
        "oa_live_structural_drift algorithm=%s expected_sha256=%s "
        "actual_sha256=%s added=%s removed=%s changed=%s",
        report.algorithm,
        report.expected_sha256,
        report.actual_sha256,
        ",".join(node.path for node in report.added) or "-",
        ",".join(node.path for node in report.removed) or "-",
        ",".join(node.path for node in report.changed) or "-",
    )


def raise_for_http_status(status_code: int) -> None:
    if 200 <= status_code < 300:
        return
    if status_code == 401:
        raise OALiveIdentityExpired("OA Session is no longer valid")
    if status_code == 403:
        raise OALivePermissionDenied("OA permission was denied")
    if 500 <= status_code < 600:
        raise OALiveHTTPServerError("OA returned a server error")
    raise OALiveRequestError("OA returned an unsupported HTTP status")


def _raise_for_business_error(payload: Mapping[str, Any]) -> None:
    if payload.get("loginstatus") is False:
        raise OALiveIdentityExpired("OA Session is no longer valid")
    for key in ("errorCode", "error_code", "code"):
        value = payload.get(key)
        if not isinstance(value, (str, int)) or isinstance(value, bool):
            continue
        normalized = str(value).strip().casefold().replace("-", "_").replace(" ", "_")
        if normalized in _SESSION_EXPIRED_CODES:
            raise OALiveIdentityExpired("OA Session is no longer valid")
        if normalized in _PERMISSION_DENIED_CODES:
            raise OALivePermissionDenied("OA permission was denied")


def _check_pending_documents_response(payload: Mapping[str, Any], *, step: str) -> None:
    _raise_for_business_error(payload)
    if payload.get("status") is False and "errorCode" in payload:
        code = payload.get("errorCode")
        if isinstance(code, str) and code.strip() in _PENDING_SESSION_SUSPECT_CODES:
            raise OALiveSessionSuspected("OA rejected the request; Session is suspect", step=step)
        raise OALiveBusinessRejected("OA rejected the pending-document request")


def _pending_document_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(html.unescape(re.sub(r"<[^>]*>", "", value)).split())


def _build_pending_workflows_split_form(
    *,
    actiontype: str,
    hide_no_data_tab: str,
    method: str,
    offical_type: str,
    view_scope: str,
) -> dict[str, str]:
    """Build the exact 34-field viewcondition=5 form observed onsite."""

    configured = {
        "method": _validate_pending_workflow_form_value(
            method, field_name="method"
        ),
        "officalType": _validate_pending_workflow_form_value(
            offical_type, field_name="officalType"
        ),
        "hideNoDataTab": _validate_pending_workflow_form_value(
            hide_no_data_tab, field_name="hideNoDataTab"
        ),
        "viewScope": _validate_pending_workflow_form_value(
            view_scope, field_name="viewScope"
        ),
        "actiontype": _validate_pending_workflow_form_value(
            actiontype, field_name="actiontype"
        ),
    }
    return {
        "method": configured["method"],
        "offical": "",
        "officalType": configured["officalType"],
        "hideNoDataTab": configured["hideNoDataTab"],
        "viewScope": configured["viewScope"],
        "complete": "0",
        "viewcondition": "5",
        "defaultTabVal": "0",
        "requestname": "",
        "wfcode": "",
        "workflowid": "",
        "createdateselect": "0",
        "createdatefrom": "",
        "createdateto": "",
        "creatertype": "0",
        "workcode": "",
        "doingStatus": "0",
        "ownerdepartmentid": "",
        "creatersubcompanyid": "",
        "workflowtype": "",
        "requestlevel": "",
        "recievedateselect": "0",
        "recievedatefrom": "",
        "recievedateto": "",
        "wfstatu": "1",
        "nodetype": "",
        "unophrmid": "",
        "docids": "",
        "hrmcreaterid": "",
        "crmids": "",
        "proids": "",
        "menuIds": "1,13",
        "menuPathIds": "1,13",
        "actiontype": configured["actiontype"],
    }


def _validate_pending_workflow_form_value(
    value: str,
    *,
    field_name: str,
) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 4_096
        or any(character in value for character in ("\x00", "\r", "\n"))
    ):
        raise ValueError(f"OA pending-workflow {field_name} is invalid")
    return value


def _consume_pending_workflow_value(
    value: Any,
    reader: Callable[[Any], Any],
    *,
    check_business_envelope: bool,
    step: str = "record",
) -> tuple[Any, str | None]:
    """Return a parsed value or a safe error kind without retaining traceback data."""

    parsed_value: Any = None
    error_kind: str | None = None
    try:
        if check_business_envelope:
            _raise_for_business_error(value)
            _raise_for_pending_rejection(value, step=step)
        parsed_value = reader(value)
    except OALiveSessionSuspected:
        error_kind = "session_suspected"
    except OALiveIdentityExpired:
        error_kind = "identity_expired"
    except OALivePermissionDenied:
        error_kind = "permission_denied"
    except OALivePayloadInvalid as error:
        # Record the specific code before the message is folded into a generic kind.
        _record_pending_payload_failure("provider_transport", error)
        error_kind = "payload_invalid"
    except OALiveBusinessRejected:
        error_kind = "business_rejected"
    except OALiveProviderError:
        error_kind = "payload_invalid"
    except Exception:
        _log_provider_failure("payload_processing")
        error_kind = "request_error"
    finally:
        value = None
        del reader
    return parsed_value, error_kind


def _raise_pending_workflow_payload_error(error_kind: str, *, step: str = "record") -> NoReturn:
    if error_kind == "session_suspected":
        raise OALiveSessionSuspected("OA rejected the request; Session is suspect", step=step)
    if error_kind == "identity_expired":
        raise OALiveIdentityExpired("OA Session is no longer valid")
    if error_kind == "permission_denied":
        raise OALivePermissionDenied("OA permission was denied")
    if error_kind == "payload_invalid":
        raise OALivePayloadInvalid("OA pending-workflow response payload is invalid")
    if error_kind == "business_rejected":
        raise OALiveBusinessRejected("OA rejected the pending-workflow request")
    raise OALiveRequestError("OA response processing failed")


_BUSINESS_ERROR_CODE = re.compile(r"[A-Za-z0-9_.-]{1,32}")


def _raise_for_pending_rejection(value: Any, *, step: str) -> None:
    """Classify OA's ``{status: false, errorCode, msg}`` envelope; ``msg`` is never read."""

    if (
        not isinstance(value, Mapping)
        or value.get("status") is not False
        or "errorCode" not in value
    ):
        return
    error_code = value.get("errorCode")
    text = (
        str(error_code)
        if isinstance(error_code, (str, int)) and not isinstance(error_code, bool)
        else None
    )
    suspected = text is not None and text.strip() in _PENDING_SESSION_SUSPECT_CODES
    _record_oa_stage("provider_transport", "failed", reason="oa_business_rejected")
    # Only a short code-shaped value is logged; anything else contributes its length.
    _CHAT_STAGE_LOGGER.info(
        "oa_business_rejected step=%s error_code=%s error_code_length=%s classified=%s trace=%s",
        step,
        text if text is not None and _BUSINESS_ERROR_CODE.fullmatch(text) else "-",
        len(text) if text is not None else type(error_code).__name__,
        "session_suspected" if suspected else "business_rejected",
        _structure_trace(),
    )
    if suspected:
        raise OALiveSessionSuspected("OA rejected the request; Session is suspect", step=step)
    raise OALiveBusinessRejected("OA rejected the pending-workflow request")


def _is_valid_pending_workflow_sessionkey(sessionkey: object) -> TypeGuard[str]:
    return (
        isinstance(sessionkey, str)
        and len(sessionkey) == _PENDING_WORKFLOW_SESSION_KEY_LENGTH
        and sessionkey == sessionkey.strip()
        and not any(
            ord(character) < 0x20 or ord(character) == 0x7F
            for character in sessionkey
        )
    )


_STRUCTURE_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}")
# Envelope flags whose bool/small-int value is a fixed enum; strings are never logged.
_STRUCTURE_FLAG_KEYS = frozenset({
    "status", "loginstatus", "success", "api_status", "code", "errorCode", "error_code",
    "flag", "result", "ret", "state",
})


def _log_split_payload_structure(payload: Mapping[str, Any]) -> None:
    """Temporary diagnostic: top-level key names, value types and enum flags only."""

    try:
        keys = list(payload.keys())
        named = sorted(
            key for key in keys if isinstance(key, str) and _STRUCTURE_KEY.fullmatch(key)
        )
        shown = named[:20]
        types = ",".join(f"{key}:{type(payload[key]).__name__}" for key in shown) or "-"
        flags = []
        for key in shown:
            if key not in _STRUCTURE_FLAG_KEYS:
                continue
            value = payload[key]
            if isinstance(value, bool) or (
                isinstance(value, int) and -100_000 < value < 100_000
            ):
                flags.append(f"{key}={value!r}")
        _CHAT_STAGE_LOGGER.info(
            "oa_split_structure key_count=%s other_keys=%s keys=%s flags=%s trace=%s",
            len(keys), len(keys) - len(shown), types, ",".join(flags) or "-",
            _structure_trace(),
        )
    except Exception:
        _CHAT_STAGE_LOGGER.info("oa_split_structure unavailable trace=%s", _structure_trace())


def _structure_trace() -> str:
    scope = _oa_stage_scope.get()
    trace = scope[0] if scope is not None else None
    return trace if isinstance(trace, str) and re.fullmatch(r"[0-9a-f-]{32,36}", trace) else "none"


def _split_data_shape(payload: Mapping[str, Any]) -> str:
    """Classify only the known ``data`` field; never values, lengths or keysets."""

    data: Any = None
    try:
        if "data" not in payload:
            return "split_data_absent"
        data = payload.get("data")
        if not isinstance(data, Mapping):
            return "split_data_nonobject"
        try:
            _raise_for_business_error(data)
        except OALiveIdentityExpired:
            return "split_data_identity_expired"
        except OALivePermissionDenied:
            return "split_data_permission_denied"
        if "sessionkey" not in data:
            return "split_data_key_missing"
        if _is_valid_pending_workflow_sessionkey(data.get("sessionkey")):
            return "split_data_key_valid"
        return "split_data_key_invalid"
    except Exception:
        return "split_data_unknown"
    finally:
        data = None


def _read_pending_workflow_sessionkey(payload: Mapping[str, Any]) -> str:
    sessionkey = payload.get("sessionkey")
    if not _is_valid_pending_workflow_sessionkey(sessionkey):
        # One closed category only; never the value, its length or the payload.
        _record_oa_stage(
            "provider_transport", "failed",
            reason=(
                "split_key_missing" if "sessionkey" not in payload
                else "split_key_type" if not isinstance(sessionkey, str)
                else "split_key_format"
            ),
        )
        if "sessionkey" not in payload:
            # Temporary diagnostic: one extra closed shape category, no new behavior.
            _record_oa_stage(
                "provider_transport", "failed", reason=_split_data_shape(payload)
            )
            _log_split_payload_structure(payload)
        sessionkey = None
        raise OALivePayloadInvalid(
            "OA pending-workflow split response session key is invalid"
        )
    return sessionkey


def _read_pending_workflow_count(payload: Mapping[str, Any]) -> int:
    if payload.get("status") is not True:
        raise OALivePayloadInvalid(
            "OA pending-workflow count response status is invalid"
        )
    count = payload.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise OALivePayloadInvalid(
            "OA pending-workflow authoritative count is invalid"
        )
    return count


def _read_pending_workflow_page(
    payload: Mapping[str, Any],
) -> tuple[list[Any], int]:
    if payload.get("status") is not True:
        raise OALivePayloadInvalid(
            "OA pending-workflow data response status is invalid"
        )
    records = payload.get("datas")
    page_size_raw = payload.get("pageSize")
    if not isinstance(records, list):
        raise OALivePayloadInvalid(
            "OA pending-workflow data response records are invalid"
        )
    if (
        not isinstance(page_size_raw, str)
        or not page_size_raw.isascii()
        or not page_size_raw.isdecimal()
        or len(page_size_raw) > len(str(_MAX_CONFIGURED_RECORDS))
    ):
        raise OALivePayloadInvalid(
            "OA pending-workflow data response page size is invalid"
        )
    page_size = int(page_size_raw)
    if not 1 <= page_size <= _MAX_CONFIGURED_RECORDS:
        raise OALivePayloadInvalid(
            "OA pending-workflow data response page size is invalid"
        )
    return list(records), page_size


def _pending_workflow_record_identifier(record: Any) -> str:
    if not isinstance(record, Mapping):
        raise OALivePayloadInvalid(
            "OA pending-workflow record must be an object"
        )
    identifier = record.get("requestid")
    if not isinstance(identifier, str) or not identifier.strip():
        raise OALivePayloadInvalid(
            "OA pending-workflow record identifier is invalid"
        )
    return identifier.strip()


def _validate_message_center_form(
    *,
    category_id: str,
    bizstate: str,
    select_state: str,
    allow_empty_category: bool,
) -> Mapping[str, str]:
    return {
        "id": _validate_message_center_form_value(
            category_id,
            name="category id",
            allow_empty=allow_empty_category,
        ),
        "bizstate": _validate_message_center_form_value(
            bizstate,
            name="business state",
            allow_empty=True,
        ),
        "selectState": _validate_message_center_form_value(
            select_state,
            name="selection state",
            allow_empty=True,
        ),
    }


def _validate_message_center_form_value(
    value: str,
    *,
    name: str,
    allow_empty: bool,
) -> str:
    if (
        not isinstance(value, str)
        or value != value.strip()
        or (not value and not allow_empty)
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
    ):
        raise ValueError(f"OA message-center {name} is invalid")
    return value


def _read_message_center_page(
    payload: Mapping[str, Any],
) -> tuple[list[Any], tuple[str, str]]:
    expected_keys = {"data", "maxtime", "mintime", "msgid", "status"}
    if set(payload) != expected_keys:
        raise OALivePayloadInvalid("OA message-center response shape changed")
    if payload.get("status") != "1":
        raise OALivePayloadInvalid("OA message-center response status is invalid")
    records = payload.get("data")
    if not isinstance(records, list):
        raise OALivePayloadInvalid("OA message-center response data is invalid")
    cursor_values: list[str] = []
    for key in ("maxtime", "mintime", "msgid"):
        value = payload.get(key)
        if not isinstance(value, str) or value != value.strip():
            cursor_values.clear()
            raise OALivePayloadInvalid(
                "OA message-center response cursor is invalid"
            )
        cursor_values.append(value)
    cursor = (cursor_values[2], cursor_values[1])
    cursor_values.clear()
    return records, cursor


def _message_center_record_fingerprint(record: Any) -> bytes:
    identity = ""
    serialized = ""
    try:
        if isinstance(record, Mapping):
            # Both message-center capabilities key on the same wire id.
            for key in ("messageid",):
                value = record.get(key)
                if isinstance(value, str) and value:
                    identity = f"{key}\u0000{value}"
                    break
        if not identity:
            serialized = json.dumps(
                record,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            identity = f"record\u0000{serialized}"
        return hashlib.sha256(identity.encode("utf-8")).digest()
    finally:
        identity = ""
        serialized = ""


__all__ = (
    "LiveOAReadProvider",
    "LiveOAReadProviderNotImplemented",
    "OAContractPackError",
    "OAContractPackPayloadInvalid",
    "OALiveHTTPServerError",
    "OALiveIdentityExpired",
    "OALiveIdentityUnbound",
    "OALivePayloadInvalid",
    "OALivePermissionDenied",
    "OALiveProviderError",
    "OALiveRequestError",
    "OALiveSessionLocallyExpired",
    "OALiveSessionSuspected",
    "OALiveTimeout",
    "OAReadProvider",
    "OASessionHeartbeat",
    "OAStructuralDriftReporter",
    "ReplayOAReadProvider",
    "SameOriginRedirectHandler",
    "build_cookie_header",
    "origin_tuple",
    "raise_for_http_status",
    "report_oa_structural_drift",
    "validate_base_url",
    "validate_endpoint_path",
)
