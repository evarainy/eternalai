"""Trace interface contract."""

from __future__ import annotations

import re
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Literal, Protocol, TypeAlias, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.credential_markers import has_credential_assignment, has_credential_marker
from app.ports.capability_gateway import ErrorCode

TraceEventType: TypeAlias = Literal[
    "task_created",
    "intent_parsed",
    "capability_selected",
    "no_capability_found",
    "identity_check",
    "blocked_by_identity",
    "policy_checked",
    "blocked_by_policy",
    "confirm_required",
    "gateway_pre_recorded",
    "adapter_called",
    "adapter_error",
    "adapter_error_mapped",
    "adapter_result_invalid",
    "gateway_post_recorded",
    "response_envelope_created",
    "task_completed",
    "task_failed",
    "evaluation_recorded",
    "admin_action",
    "user_action",
    "task_cancelled",
    "task_confirmation_invalidated",
]

TraceEventStatus: TypeAlias = Literal["ok", "blocked", "failed", "skipped"]

SanitizerHookFn: TypeAlias = Callable[[dict[str, Any]], dict[str, Any]]
TRACE_QUERY_LIMIT = 100
REDACTED_TRACE_VALUE = "[REDACTED]"

_CREDENTIAL_KEYS = frozenset(
    {
        "authorization",
        "bearer",
        "cookie",
        "cookies",
        "set_cookie",
        "setcookie",
        "session",
        "session_id",
        "sessionid",
        "token",
        "access_token",
        "accesstoken",
        "refresh_token",
        "refreshtoken",
        "password",
        "passwd",
        "api_key",
        "apikey",
        "x_api_key",
        "x_auth_token",
        "x_access_token",
        "proxy_authorization",
        "secret",
        "client_secret",
        "clientsecret",
        "private_key",
        "privatekey",
        "loginid",
        "login_id",
        "userpassword",
        "user_password",
        "oa_password",
        "userid",
        "user_id",
        "oa_userid",
        "oa_user_id",
        "oa_cookies",
        "ecology_jsessionid",
        "loginidweaver",
        "loginuuids",
        "_clustersessioncookiename",
        "_clustersessionidcookiename",
        "cluster_session_cookie_name",
        "cluster_session_id_cookie_name",
        "credential",
        "credential_blob",
        "credential_ciphertext",
        "encrypted_loginid",
        "encrypted_userpassword",
        "rsa_code",
    }
)
# Named individually (rather than selected by tuple position) so that
# _TOP_LEVEL_CREDENTIAL_VALUE_PATTERNS below stays correct if a future pattern
# is inserted anywhere in _CREDENTIAL_VALUE_PATTERNS: a positional slice would
# silently change which patterns apply to top-level identifiers.
_LONG_DIGIT_RUN_PATTERN = re.compile(r"(?<!\d)(?:\d{17}[\dXx]|\d{15})(?!\d)")
_BEARER_TOKEN_PATTERN = re.compile(r"bearer\s+\S+", re.IGNORECASE)
_CREDENTIAL_URL_PATTERN = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/@]+@", re.IGNORECASE)
_KEY_VALUE_CREDENTIAL_PATTERN = re.compile(
    r"(?:authorization|session(?:[\s_-]?id)?|access[\s_-]?token|"
    r"refresh[\s_-]?token|set[\s_-]?cookie|cookie|password|passwd|"
    r"api[\s_-]?key|secret|client[\s_-]?secret|private[\s_-]?key|"
    r"loginid|userpassword|oa[\s_-]?userid|userid)"
    r"\s*[:=]\s*\S+",
    re.IGNORECASE,
)

_CREDENTIAL_VALUE_PATTERNS = (
    _LONG_DIGIT_RUN_PATTERN,
    _BEARER_TOKEN_PATTERN,
    _CREDENTIAL_URL_PATTERN,
    _KEY_VALUE_CREDENTIAL_PATTERN,
)
# Excludes _LONG_DIGIT_RUN_PATTERN: a bare 15/17-digit run is not credential-
# shaped enough to reject top-level identifiers (uuid hex may contain a long
# digit run; see test_trace_event_accepts_opaque_hex_identifier_with_long_digit_run).
_TOP_LEVEL_CREDENTIAL_VALUE_PATTERNS = (
    _BEARER_TOKEN_PATTERN,
    _CREDENTIAL_URL_PATTERN,
    _KEY_VALUE_CREDENTIAL_PATTERN,
)


def redact_trace_attributes(attributes: dict[str, Any]) -> dict[str, Any]:
    """Return a credential-redacted copy while preserving attribute keys."""

    return {
        key: REDACTED_TRACE_VALUE if _is_credential_key(key) else _redact_value(value)
        for key, value in attributes.items()
    }


def _redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        return redact_trace_attributes(value)
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    if isinstance(value, str) and _is_credential_value(value):
        return REDACTED_TRACE_VALUE
    return value


def _is_credential_key(key: str) -> bool:
    normalized = re.sub(r"[\s_-]+", "_", key.strip().lower())
    return normalized in _CREDENTIAL_KEYS or normalized.endswith("_token")


def _is_credential_value(value: str) -> bool:
    return any(pattern.search(value) for pattern in _CREDENTIAL_VALUE_PATTERNS)


def _is_top_level_credential_value(value: str) -> bool:
    return any(pattern.search(value) for pattern in _TOP_LEVEL_CREDENTIAL_VALUE_PATTERNS)


class TraceEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trace_id: str
    task_id: str
    session_id: str
    tenant_id: str = Field(min_length=1)
    ai_user_id: str = Field(min_length=1)
    event_type: TraceEventType
    status: TraceEventStatus
    capability_id: str | None = None
    error_code: ErrorCode | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("attributes")
    @classmethod
    def validate_lifecycle_phase(cls, value: dict[str, Any]) -> dict[str, Any]:
        if "lifecycle_phase" in value and value["lifecycle_phase"] not in get_args(
            TraceLifecyclePhase
        ):
            raise ValueError("invalid_trace_lifecycle_phase")
        return value

    @field_validator("tenant_id", "ai_user_id")
    @classmethod
    def reject_blank_owner(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("trace owner must not be blank")
        return value

    @field_validator(
        "trace_id",
        "task_id",
        "session_id",
        "tenant_id",
        "ai_user_id",
        "capability_id",
    )
    @classmethod
    def reject_top_level_credential_shape(cls, value: str | None) -> str | None:
        if value is not None and _is_top_level_credential_value(value):
            raise ValueError("trace top-level identifier has credential shape")
        return value


class TracePersistedEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    trace_id: str
    task_id: str
    session_id: str
    tenant_id: str = Field(min_length=1)
    ai_user_id: str = Field(min_length=1)
    event_type: TraceEventType
    status: TraceEventStatus
    capability_id: str | None = None
    error_code: ErrorCode | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime

    @field_validator("tenant_id", "ai_user_id")
    @classmethod
    def reject_blank_owner(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("trace owner must not be blank")
        return value

    @field_validator(
        "event_id",
        "trace_id",
        "task_id",
        "session_id",
        "tenant_id",
        "ai_user_id",
        "capability_id",
    )
    @classmethod
    def reject_top_level_credential_shape(cls, value: str | None) -> str | None:
        if value is not None and _is_top_level_credential_value(value):
            raise ValueError("trace top-level identifier has credential shape")
        return value


class TracePort(Protocol):
    def set_sanitizer(self, hook: SanitizerHookFn) -> None: ...

    async def record_event(self, event: TraceEvent) -> None: ...

    async def record_event_once(self, event: TraceEvent, idempotency_key: str) -> None:
        """Persist the same sanitized semantic event once; reject a key collision."""
        ...

    async def start_task_trace(
        self,
        trace_id: str,
        task_id: str,
        session_id: str,
        *,
        tenant_id: str,
        ai_user_id: str,
    ) -> None: ...

    async def record_step(
        self,
        trace_id: str,
        task_id: str,
        session_id: str,
        *,
        tenant_id: str,
        ai_user_id: str,
        event_type: TraceEventType,
        status: TraceEventStatus,
        capability_id: str | None = None,
        error_code: ErrorCode | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None: ...

    async def record_policy_decision(
        self,
        trace_id: str,
        task_id: str,
        session_id: str,
        *,
        tenant_id: str,
        ai_user_id: str,
        status: TraceEventStatus,
        capability_id: str | None = None,
        error_code: ErrorCode | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None: ...

    async def record_gateway_call(
        self,
        trace_id: str,
        task_id: str,
        session_id: str,
        *,
        tenant_id: str,
        ai_user_id: str,
        status: TraceEventStatus,
        capability_id: str | None = None,
        error_code: ErrorCode | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None: ...

    async def finalize_task_trace(
        self,
        trace_id: str,
        task_id: str,
        session_id: str,
        *,
        tenant_id: str,
        ai_user_id: str,
        status: TraceEventStatus,
        capability_id: str | None = None,
        error_code: ErrorCode | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None: ...


TraceQueryMode = Literal["in_progress", "finalized"]
TraceCompletenessStatus = Literal["in_progress", "unknown", "complete", "incomplete"]
TraceLifecyclePhase = Literal[
    "proposed", "rejected", "reused", "dispatched", "executing", "returned", "unknown"
]
TraceDetailStatus = Literal[
    "full", "redacted", "truncated", "not_recorded", "invisible", "expired", "simulated"
]


class _ReviewModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @field_validator(
        "run_id", "start_receipt", "plan_digest", "turn_id", "logical_branch_id",
        "batch_id", "attempt_id", "authorized_reviewers", "detail_id",
        check_fields=False,
    )
    @classmethod
    def reject_unsafe_metadata(cls, value: Any) -> Any:
        for item in value if isinstance(value, tuple) else (value,):
            if isinstance(item, str) and (
                not item or has_credential_marker(item) or has_credential_assignment(item)
                or _is_top_level_credential_value(item)
            ):
                raise ValueError("invalid_review_metadata")
        return value


class TracePage(_ReviewModel):
    items: list[TracePersistedEvent] = Field(max_length=TRACE_QUERY_LIMIT)
    next_cursor: str | None = None
    has_more: bool = False
    query_mode: TraceQueryMode = "in_progress"
    completeness_status: TraceCompletenessStatus = "in_progress"


class TraceAttemptExpectation(_ReviewModel):
    turn_id: str = Field(min_length=1)
    logical_branch_id: str = Field(min_length=1)
    batch_id: str = Field(min_length=1)
    attempt_id: str = Field(min_length=1)


trace_attempt: ContextVar[TraceAttemptExpectation | None] = ContextVar(
    "trace_attempt", default=None
)


class TraceRunManifest(_ReviewModel):
    """One run shares its identifier with the root trace."""

    tenant_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    start_receipt: str = Field(min_length=1)
    plan_digest: str = Field(min_length=1)
    attempts: tuple[TraceAttemptExpectation, ...] = ()
    finalized_at: datetime | None = None


class TraceCompletenessReport(_ReviewModel):
    run_id: str
    status: TraceCompletenessStatus
    expected_count: int = 0
    observed_count: int = 0
    missing: tuple[TraceAttemptExpectation, ...] = ()
    unexpected: tuple[TraceAttemptExpectation, ...] = ()
    invalid: tuple[TraceAttemptExpectation, ...] = ()
    unattributed_events: int = 0
    start_receipt: str | None = None
    plan_digest: str | None = None


class TraceReviewNote(_ReviewModel):
    tenant_id: str
    run_id: str
    note_id: str
    author: str
    note: str = Field(min_length=1, max_length=2000)
    created_at: datetime


class L2RetentionGrant(_ReviewModel):
    tenant_id: str
    grant_id: str
    run_id: str
    granted_by: str
    authorized_reviewers: tuple[str, ...] = Field(min_length=1)
    expires_at: datetime
    revoked_at: datetime | None = None


class L2DetailRecord(_ReviewModel):
    status: TraceDetailStatus
    detail_id: str
    payload: dict[str, Any] | None = Field(default=None, repr=False)


class L2DestructionAudit(_ReviewModel):
    audit_id: str
    destroyed_count: int
    verified_zero_remaining: bool
    destroyed_at: datetime


class TraceReviewStorePort(Protocol):
    async def record_run_start(self, manifest: TraceRunManifest) -> None: ...

    async def record_pre_dispatch(
        self, *, tenant_id: str, run_id: str, attempt: TraceAttemptExpectation
    ) -> None: ...

    async def finalize_run(self, *, tenant_id: str, run_id: str) -> None: ...

    async def reconcile_completeness(
        self, *, tenant_id: str, run_id: str
    ) -> TraceCompletenessReport: ...

    async def add_review_note(self, note: TraceReviewNote) -> None: ...

    async def list_review_notes(self, *, tenant_id: str, run_id: str) -> list[TraceReviewNote]: ...


class TraceL2StorePort(Protocol):
    async def grant(self, grant: L2RetentionGrant) -> None: ...

    async def revoke(self, *, tenant_id: str, grant_id: str) -> None: ...

    async def write_detail(
        self,
        *,
        tenant_id: str,
        run_id: str,
        grant_id: str,
        payload: dict[str, Any],
        truncated: bool = False,
        memory_injected: bool = False,
    ) -> str | None: ...

    async def read_detail(
        self, *, tenant_id: str, grant_id: str, detail_id: str, reviewer: str
    ) -> L2DetailRecord: ...

    async def destroy_expired_details(self) -> L2DestructionAudit: ...


class TraceQueryPort(Protocol):
    async def list_events_page(
        self,
        *,
        tenant_id: str,
        trace_id: str | None = None,
        task_id: str | None = None,
        session_id: str | None = None,
        limit: int = TRACE_QUERY_LIMIT,
        cursor: str | None = None,
        query_mode: TraceQueryMode = "in_progress",
    ) -> TracePage: ...

    async def list_events_by_trace(
        self,
        trace_id: str,
        *,
        tenant_id: str,
        task_id: str | None = None,
        session_id: str | None = None,
        limit: int = TRACE_QUERY_LIMIT,
    ) -> list[TracePersistedEvent]: ...

    async def list_events_by_task(
        self,
        task_id: str,
        *,
        tenant_id: str,
        trace_id: str | None = None,
        session_id: str | None = None,
        limit: int = TRACE_QUERY_LIMIT,
    ) -> list[TracePersistedEvent]: ...

    async def list_events_by_session(
        self,
        session_id: str,
        *,
        tenant_id: str,
        trace_id: str | None = None,
        task_id: str | None = None,
        limit: int = TRACE_QUERY_LIMIT,
    ) -> list[TracePersistedEvent]: ...
