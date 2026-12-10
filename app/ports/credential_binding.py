"""Password binding and background credential polling contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import AsyncContextManager, Literal, Protocol, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.ports.auth import (
    AuthenticatedSessionContext,
    CredentialAuthenticationResult,
    CredentialSnapshot,
    CredentialWriteStamp,
    LoginCredential,
    OASessionCredential,
    Principal,
)

CredentialTargetSystem: TypeAlias = Literal["oa", "u8", "hikvision_ivms", "zhzx"]
CredentialPollStatus: TypeAlias = Literal[
    "unbound",
    "active",
    "retrying",
    "invalid",
    "captcha_required",
]
CredentialTerminalFailure: TypeAlias = Literal["invalid", "captcha_required"]
CredentialAcquisitionFailureCode: TypeAlias = Literal[
    "credentials_rejected",
    "captcha_required",
    "identity_mismatch",
    "network_unreachable",
    "timeout",
    "upstream_5xx",
    "invalid_response",
    "local_failure",
    "unsupported_target",
]
CredentialCountedFailureCode: TypeAlias = Literal[
    "network_unreachable",
    "timeout",
    "upstream_5xx",
    "invalid_response",
]
OASessionHeartbeatResult: TypeAlias = Literal["alive", "dead"]
OASessionProbeResult: TypeAlias = Literal["alive", "dead", "unavailable"]
CredentialRecoveryTrigger: TypeAlias = Literal[
    "keepalive", "read_identity_expired", "oa_002", "local_expiry", "background_poll"
]
RecoveryOutcome: TypeAlias = Literal[
    "recovered",
    "refreshed_by_other",
    "backoff",
    "unavailable",
    "binding_unavailable",
    "rejected",
    "captcha_required",
    "browser_bound",
    "suspended",
    "recovery_disabled",
]
OAKeepaliveStatus: TypeAlias = Literal[
    "alive",
    "recovered",
    "refreshed_by_other",
    "backoff",
    "unavailable",
    "binding_unavailable",
    "rejected",
    "captcha_required",
    "browser_bound",
    "suspended",
    "recovery_disabled",
    "disabled",
]


class PasswordBindingCredential(BaseModel):
    """One encrypted-at-rest user credential; repr and dumps stay masked."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    login_id: SecretStr
    password: SecretStr


@dataclass(frozen=True, slots=True)
class CredentialBindingVerification:
    """Identity and fresh OA session from the same non-persisting verification."""

    principal: Principal = field(repr=False)
    session_credential: OASessionCredential = field(repr=False)


class CredentialBindingView(BaseModel):
    """Value-free status safe for authenticated API responses."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target_system: CredentialTargetSystem
    poll_status: CredentialPollStatus
    poll_failure_count: int
    updated_at: datetime | None
    bound: bool
    card_session_status: Literal["ready", "unavailable"] | None = None


class BrowserBindingActivationRequest(PasswordBindingCredential):
    """Explicit self-service activation of one existing OA binding revision."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    binding_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,96}$")
    binding_revision: int = Field(ge=1, le=9007199254740991, strict=True)


class BrowserBindingActivationView(BaseModel):
    """Activation metadata; this does not attest a logged-in browser resource."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target_system: Literal["oa"] = "oa"
    binding_id: str
    binding_revision: int
    binding_state: Literal["active"] = "active"
    verified_at: datetime


class BrowserBindingStatusView(BaseModel):
    """Self-service selection metadata; no subject digest or encrypted material."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target_system: Literal["oa"] = "oa"
    binding_id: str | None = None
    binding_revision: int | None = None
    binding_state: Literal["unverified", "active", "unbound", "revoked"] = "unbound"
    verified_at: datetime | None = None


class CredentialPollCandidate(BaseModel):
    """Value-free due-candidate metadata; never carries a password."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    ai_user_id: str
    target_system: CredentialTargetSystem
    binding_state: Literal["unverified", "active"]
    poll_failure_count: int
    updated_at: datetime
    snapshot: CredentialSnapshot
    write_stamp: CredentialWriteStamp | None = None


@dataclass(frozen=True, slots=True)
class CredentialRecoveryState:
    """Value-free row state compared before and after an OA Session recovery.

    ``session_write_marker`` changes only when the encrypted Session is rewritten;
    it is compared in-process and never logged.
    """

    snapshot: CredentialSnapshot
    binding_state: str
    poll_status: str
    poll_failure_count: int
    updated_at: datetime
    revoked: bool
    has_password: bool
    session_expires_at: datetime | None
    session_write_marker: bytes | None = field(repr=False)


class OAKeepaliveView(BaseModel):
    """Keepalive outcome for the signed-in user's own OA Session; no credential data."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    oa: OAKeepaliveStatus


class CredentialAcquisitionError(RuntimeError):
    """Fixed-code failure without upstream text or credential values."""

    def __init__(self, code: CredentialAcquisitionFailureCode) -> None:
        super().__init__("credential acquisition failed")
        self.code = code


class CredentialBindingStorePort(Protocol):
    async def snapshot(
        self, ai_user_id: str, target_system: str, *, tenant_id: str
    ) -> CredentialSnapshot: ...

    async def claim_write(self, snapshot: CredentialSnapshot) -> CredentialWriteStamp: ...

    async def browser_activation_snapshot(
        self, principal: Principal, binding_id: str, binding_revision: int,
    ) -> CredentialSnapshot:
        """Read only an existing, unverified, unrevoked password binding."""
        ...

    async def get_browser_binding_status(self, principal: Principal) -> BrowserBindingStatusView:
        """Return only this authenticated user's existing OA binding references."""
        ...

    async def activate_browser_binding(
        self, credential: PasswordBindingCredential, *, verified: Principal,
        session_credential: OASessionCredential,
        captured_session: AuthenticatedSessionContext, expected_write: CredentialWriteStamp,
    ) -> BrowserBindingActivationView:
        """Store the verified password, subject and fresh OA session in one CAS."""
        ...

    def poll_lock(
        self, ai_user_id: str, target_system: CredentialTargetSystem, *, tenant_id: str
    ) -> AsyncContextManager[bool]: ...

    async def bind_password(
        self,
        ai_user_id: str,
        target_system: CredentialTargetSystem,
        credential: PasswordBindingCredential,
        *,
        tenant_id: str,
        expected_write: CredentialWriteStamp,
    ) -> CredentialBindingView: ...

    async def get_password_binding(
        self, ai_user_id: str, target_system: CredentialTargetSystem, *, tenant_id: str
    ) -> CredentialBindingView: ...

    async def unbind_password(
        self, ai_user_id: str, target_system: CredentialTargetSystem, *, tenant_id: str
    ) -> CredentialBindingView: ...


class CredentialBindingVerifierPort(Protocol):
    async def verify_for_binding(
        self, credential: LoginCredential,
    ) -> CredentialBindingVerification: ...


class CredentialPollingStorePort(Protocol):
    async def claim_write(self, snapshot: CredentialSnapshot) -> CredentialWriteStamp: ...

    async def list_poll_candidates(self, *, tenant_id: str) -> list[CredentialPollCandidate]: ...

    async def refresh_poll_candidate(
        self, ai_user_id: str, target_system: CredentialTargetSystem, *, tenant_id: str
    ) -> CredentialPollCandidate | None: ...

    def poll_lock(
        self, ai_user_id: str, target_system: CredentialTargetSystem, *, tenant_id: str
    ) -> AsyncContextManager[bool]: ...

    async def mark_poll_succeeded(
        self,
        ai_user_id: str,
        target_system: CredentialTargetSystem,
        *,
        tenant_id: str,
        expected_write: CredentialWriteStamp,
    ) -> None: ...

    async def mark_non_authentication_failure(
        self,
        ai_user_id: str,
        target_system: CredentialTargetSystem,
        *,
        tenant_id: str,
        expected_write: CredentialWriteStamp,
    ) -> None: ...

    async def mark_non_counted_failure(
        self,
        ai_user_id: str,
        target_system: CredentialTargetSystem,
        *,
        tenant_id: str,
        expected_write: CredentialWriteStamp,
    ) -> None: ...

    async def mark_terminal_authentication_failure(
        self,
        ai_user_id: str,
        target_system: CredentialTargetSystem,
        failure: CredentialTerminalFailure,
        *,
        tenant_id: str,
        expected_write: CredentialWriteStamp,
    ) -> None: ...

    async def recovery_state(
        self, ai_user_id: str, *, tenant_id: str
    ) -> CredentialRecoveryState | None: ...

    async def extend_session_expiry(
        self, snapshot: CredentialSnapshot, expires_at: datetime
    ) -> bool:
        """Push only the local Session deadline; never touches poll timing or revisions."""
        ...


class OASessionRenewalPort(Protocol):
    """Heartbeat and one-shot recovery for a user's own OA Session."""

    async def observe(
        self, *, tenant_id: str, ai_user_id: str
    ) -> CredentialRecoveryState | None: ...

    async def probe(
        self,
        *,
        tenant_id: str,
        ai_user_id: str,
        observed: CredentialRecoveryState,
        credential: OASessionCredential | None,
    ) -> OASessionProbeResult: ...

    async def recover(
        self,
        *,
        tenant_id: str,
        ai_user_id: str,
        observed: CredentialRecoveryState,
        trigger: CredentialRecoveryTrigger,
    ) -> RecoveryOutcome: ...

    async def keepalive(self, principal: Principal) -> OAKeepaliveView: ...


class PasswordBindingReaderPort(Protocol):
    async def load_password_for_poll(
        self,
        ai_user_id: str,
        target_system: CredentialTargetSystem,
        *,
        tenant_id: str,
        expected_write: CredentialWriteStamp,
    ) -> PasswordBindingCredential: ...


class BackgroundCredentialAcquirerPort(Protocol):
    async def acquire(
        self, candidate: CredentialPollCandidate
    ) -> CredentialAuthenticationResult: ...


class BackgroundWorkObjectSyncPort(Protocol):
    async def sync_for_background(self, principal: Principal) -> object: ...


class BackgroundWorkObjectSyncError(RuntimeError):
    """Classified value-free sync failure for retry accounting."""

    def __init__(
        self,
        *,
        authentication_denied: bool,
        failure_code: CredentialCountedFailureCode | None = None,
    ) -> None:
        super().__init__("background Work Object synchronization failed")
        self.authentication_denied = authentication_denied
        self.failure_code = failure_code


__all__ = (
    "BackgroundCredentialAcquirerPort",
    "BackgroundWorkObjectSyncPort",
    "BackgroundWorkObjectSyncError",
    "BrowserBindingActivationRequest",
    "BrowserBindingActivationView",
    "BrowserBindingStatusView",
    "CredentialAcquisitionError",
    "CredentialAcquisitionFailureCode",
    "CredentialBindingStorePort",
    "CredentialBindingVerifierPort",
    "CredentialBindingVerification",
    "CredentialBindingView",
    "CredentialCountedFailureCode",
    "CredentialPollingStorePort",
    "CredentialPollCandidate",
    "CredentialPollStatus",
    "CredentialRecoveryState",
    "CredentialRecoveryTrigger",
    "CredentialTargetSystem",
    "CredentialTerminalFailure",
    "OAKeepaliveStatus",
    "OAKeepaliveView",
    "OASessionHeartbeatResult",
    "OASessionProbeResult",
    "OASessionRenewalPort",
    "PasswordBindingCredential",
    "PasswordBindingReaderPort",
    "RecoveryOutcome",
)
