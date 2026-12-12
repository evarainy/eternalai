"""Local grant inspection and the dedicated, read-only IM query execution path."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidTag
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.chat_sources import LOCAL_READS, effective_output_schema
from app.credential_markers import has_credential_assignment, mask_credential_assignments
from app.credential_polling import OASessionKeeper, prepare_active_oa_read
from app.infra.adapters.chat_reads import DeskChatReadAdapter, _oa_documents_view, _u8_view
from app.infra.adapters.oa.contracts import OAPendingWorkflowCollection, OASystemMessageCollection
from app.infra.adapters.oa.provider import (
    LiveOAReadProvider,
    OALiveIdentityExpired,
    OALiveIdentityUnbound,
    OALivePayloadInvalid,
    OALivePermissionDenied,
    OALiveProviderError,
    OALiveTimeout,
)
from app.infra.adapters.zhyw.desk_zhyw import expected_zhyw_binding_digest
from app.infra.adapters.zhzx.desk_zhzx import expected_zhzx_binding_version
from app.infra.auth.postgresql import PostgreSQLCredentialStore
from app.infra.gateway.capability_gateway import _validate_arguments
from app.infra.persistence.personal_agents import PersonalAgentQueryProofCipher
from app.infra.sdui.response_envelope_builder import sanitize_response_data
from app.infra.sdui.response_projection import project_response_data
from app.infra.system_entry.u8_session import U8CardSessionStore
from app.infra.system_entry.zhyw import ZhywEntry
from app.personal_agent_live_query import LIVE_QUERY_SOURCES
from app.ports.auth import CredentialStoreError, OASessionCredential, Principal, PrincipalOrgContext
from app.ports.capability_registry import CapabilityRegistryPort, CapabilitySpec
from app.ports.credential_binding import CredentialRecoveryState
from app.ports.desk import DeskU8ReaderPort, OAPendingDocumentsResult
from app.ports.im_deliveries import DeliveryBinding
from app.ports.personal_agents import (
    AuthorizedQueryGrant,
    LiveQuerySourceSystem,
    OwnerSourceBindingSnapshot,
    PersonalAgentError,
    QuerySourceStatus,
    QuerySourceView,
)
from app.ports.system_entry import SystemEntryError

_LOG = logging.getLogger("uvicorn.error.personal_agents")
_OA_OUTPUT = {
    "oa.list_pending_workflows": OAPendingWorkflowCollection.model_json_schema(),
    "oa.list_system_messages": OASystemMessageCollection.model_json_schema(),
}
_NAVIGATION_FIELDS = frozenset({
    "link", "mobile_link", "handle_path", "handle_url", "profile_url", "portal_url",
    "notification_link", "download_url", "source_page_reference", "actions",
})
_STORAGE_ERRORS = (CredentialStoreError, RedisError, SQLAlchemyError)


def _oa_binding_version(state: CredentialRecoveryState | None) -> str | None:
    if state is None or state.revoked or state.binding_state != "active":
        return None
    return f"{state.snapshot.binding_id}:{state.snapshot.binding_revision}"


class OwnerSourceBindingInspector:
    def __init__(
        self, *, credentials: PostgreSQLCredentialStore, u8_sessions: U8CardSessionStore | None,
        zhyw: ZhywEntry | None, configured_sources: frozenset[LiveQuerySourceSystem],
    ) -> None:
        self._credentials = credentials
        self._u8_sessions = u8_sessions
        self._zhyw = zhyw
        self._configured = configured_sources

    async def list_sources(self, principal: Principal) -> list[QuerySourceView]:
        result = []
        try:
            for system, source in LIVE_QUERY_SOURCES.items():
                status, _ = await self._binding(principal, system, check_u8_session=True)
                result.append(QuerySourceView(
                    source_system=system, name=source.name, description=source.description,
                    binding_required=source.binding_required, scope_kind=source.scope_kind,
                    owner_status=status, capabilities=list(source.capabilities),
                    scope_constraint_schema={
                        "type": "object", "properties": source.scope_properties,
                        "additionalProperties": False,
                    },
                ))
        except _STORAGE_ERRORS:
            raise PersonalAgentError("personal_agent_query_sources_unavailable", 503) from None
        return result

    async def resolve_owner_binding_for_grant(
        self, principal: Principal, source_system: LiveQuerySourceSystem,
    ) -> OwnerSourceBindingSnapshot:
        try:
            status, binding = await self._binding(principal, source_system)
        except _STORAGE_ERRORS:
            raise PersonalAgentError("personal_agent_query_sources_unavailable", 503) from None
        if binding is None:
            code = (
                "personal_agent_query_source_not_configured" if status == "not_configured"
                else "personal_agent_query_binding_unavailable"
            )
            raise PersonalAgentError(code)
        return binding

    async def _binding(
        self, principal: Principal, system: LiveQuerySourceSystem, *,
        check_u8_session: bool = False,
    ) -> tuple[QuerySourceStatus, OwnerSourceBindingSnapshot | None]:
        tenant = principal.org_ctx.tenant_id
        user = principal.ai_user_id
        if system not in self._configured or tenant != "default":
            return "not_configured", None
        if system == "u8":
            if self._u8_sessions is None:
                return "not_configured", None
            scope = await self._u8_sessions.current_scope(tenant, user)
            if scope is None:
                return "unbound", None
            status: QuerySourceStatus = "bound"
            if check_u8_session:
                exists = await self._u8_sessions.has_session(scope)
                status = "ready" if exists else "session_required"
            return status, OwnerSourceBindingSnapshot(scope.binding_version)
        if system in {"oa", "zhyw"}:
            state = await self._credentials.recovery_state(user, tenant_id=tenant)
            version = _oa_binding_version(state)
            if version is None:
                return "unbound", None
            if system == "oa":
                return "bound", OwnerSourceBindingSnapshot(version)
            proof = principal.org_ctx.oa_login_id_proof
            if self._zhyw is None:
                return "not_configured", None
            if proof is None:
                return "unbound", None
            try:
                _, digest = await self._zhyw.verify_and_digest_binding(principal)
            except (SystemEntryError, InvalidTag, ValueError):
                return "unbound", None
            return "bound", OwnerSourceBindingSnapshot(digest, oa_login_id_proof=proof)
        if system == "zhzx":
            bound = await self._credentials.get_password_binding(user, "zhzx", tenant_id=tenant)
            if not bound.bound:
                return "unbound", None
            snap = await self._credentials.snapshot(user, "zhzx", tenant_id=tenant)
            if snap.absent:
                return "unbound", None
            return "bound", OwnerSourceBindingSnapshot(f"{snap.binding_id}:{snap.binding_revision}")
        return "ready", OwnerSourceBindingSnapshot("system_scope")


class _QueryUnavailable(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class LiveQueryToolResult:
    code: str
    data: dict[str, Any] | None = field(default=None, repr=False)


def _strip_navigation(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_navigation(item) for key, item in value.items()
            if key not in _NAVIGATION_FIELDS
        }
    if isinstance(value, list):
        return [_strip_navigation(item) for item in value]
    return mask_credential_assignments(value) if isinstance(value, str) else value


def _argument_error(schema: dict[str, Any], arguments: dict[str, Any]) -> bool:
    return (
        _validate_arguments(schema, arguments, binding_derived=False) is not None
        or _validate_arguments(schema, arguments, binding_derived=True) is not None
        or any(
            schema.get("properties", {}).get(key, {}).get("type") == "integer"
            and type(value) is not int for key, value in arguments.items()
        )
    )


def _arguments(
    spec: CapabilitySpec, grant: AuthorizedQueryGrant, supplied: dict[str, Any],
) -> dict[str, Any]:
    inputs = dict(supplied)
    for key, value in grant.scope_constraints.items():
        if inputs.get(key, value) != value:
            raise _QueryUnavailable("query_scope_conflict")
        inputs[key] = value
    local = LOCAL_READS.get(spec.capability_id)
    if _argument_error(spec.input_schema, inputs) or (
        local is not None and local.spec.input_schema != spec.input_schema
        and _argument_error(local.spec.input_schema, inputs)
    ):
        raise _QueryUnavailable("query_arguments_invalid")
    if any(
        isinstance(value, str) and has_credential_assignment(value) for value in inputs.values()
    ):
        raise _QueryUnavailable("query_arguments_invalid")
    return inputs


class PersonalAgentLiveQueryAdapter:
    def __init__(
        self, *, registry: CapabilityRegistryPort, credentials: PostgreSQLCredentialStore | None,
        reads: DeskChatReadAdapter, u8: DeskU8ReaderPort | None,
        oa: LiveOAReadProvider | None, oa_keeper: OASessionKeeper | None,
        proof_cipher: PersonalAgentQueryProofCipher | None,
    ) -> None:
        self._registry = registry
        self._credentials = credentials
        self._reads = reads
        self._u8 = u8
        self._oa = oa
        self._oa_keeper = oa_keeper
        self._proof_cipher = proof_cipher

    async def capability(
        self, grant: AuthorizedQueryGrant, capability_id: str,
    ) -> CapabilitySpec | None:
        catalog = LIVE_QUERY_SOURCES[grant.source_system]
        if capability_id not in grant.allowed_capabilities or not any(
            entry.capability_id == capability_id for entry in catalog.capabilities
        ):
            return None
        spec = await self._registry.get(capability_id)
        if spec is None or spec.status != "active" or spec.type != "query":
            return None
        return spec

    async def execute(
        self, inbox_id: UUID, owner_binding: DeliveryBinding, grant: AuthorizedQueryGrant,
        capability_id: str, arguments: dict[str, Any],
    ) -> LiveQueryToolResult:
        started = monotonic()
        try:
            spec = await self.capability(grant, capability_id)
            if spec is None:
                raise _QueryUnavailable("query_capability_unavailable")
            inputs = _arguments(spec, grant, arguments)
            principal = self._owner(owner_binding, grant)
            oa_authority = (
                await self._active_oa_version(owner_binding) if grant.source_system == "zhyw"
                else None
            )
            raw = await self._read(principal, grant, capability_id, inputs)
            if (
                oa_authority is not None
                and await self._active_oa_version(owner_binding) != oa_authority
            ):
                raise _QueryUnavailable("source_account_mismatch")
            schema = _OA_OUTPUT.get(capability_id) or effective_output_schema(spec)
            projected = project_response_data(raw, schema)
            if projected is None:
                raise _QueryUnavailable("query_output_invalid")
            result = LiveQueryToolResult("ok", sanitize_response_data(_strip_navigation(projected)))
        except _QueryUnavailable as error:
            result = LiveQueryToolResult(error.code)
        except (OALiveIdentityExpired, OALiveIdentityUnbound):
            result = LiveQueryToolResult("source_session_required")
        except OALivePermissionDenied:
            result = LiveQueryToolResult("upstream_permission_denied")
        except OALiveTimeout:
            result = LiveQueryToolResult("adapter_timeout")
        except OALivePayloadInvalid:
            result = LiveQueryToolResult("query_output_invalid")
        except (OALiveProviderError, CredentialStoreError, RedisError, SQLAlchemyError):
            result = LiveQueryToolResult("adapter_error")
        _LOG.info(
            "personal_agent_live_query inbox_id=%s grant_id=%s source=%s capability=%s "
            "status=%s code=%s elapsed_ms=%d",
            inbox_id, grant.grant_id, grant.source_system, capability_id,
            "success" if result.data is not None else "failed", result.code,
            (monotonic() - started) * 1000,
        )
        return result

    async def _active_oa_version(self, binding: DeliveryBinding) -> str:
        if self._credentials is None:
            raise _QueryUnavailable("source_not_configured")
        state = await self._credentials.recovery_state(
            binding.ai_user_id, tenant_id=binding.tenant_id,
        )
        version = _oa_binding_version(state)
        if version is None:
            raise _QueryUnavailable("identity_unbound")
        return version

    def _owner(self, binding: DeliveryBinding, grant: AuthorizedQueryGrant) -> Principal:
        if binding.tenant_id != "default" or binding.status != "active":
            raise _QueryUnavailable("identity_unbound")
        proof = None
        if grant.source_system == "zhyw":
            if self._proof_cipher is None:
                raise _QueryUnavailable("source_not_configured")
            try:
                proof = self._proof_cipher.decrypt(binding, grant)
            except (InvalidTag, ValueError):
                raise _QueryUnavailable("source_account_mismatch") from None
            if proof is None:
                raise _QueryUnavailable("source_account_mismatch")
        return Principal(
            ai_user_id=binding.ai_user_id, display_name=binding.ai_user_id, roles=(),
            org_ctx=PrincipalOrgContext(
                tenant_id=binding.tenant_id, directory_user_id=binding.directory_user_id,
                oa_login_id_proof=proof,
            ),
        )

    async def _read(
        self, principal: Principal, grant: AuthorizedQueryGrant, capability_id: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        source = grant.source_system
        version = grant.owner_source_binding_version
        if source == "oa":
            return await self._read_oa(principal, version, capability_id, arguments)
        if source == "u8":
            if self._u8 is None:
                raise _QueryUnavailable("source_not_configured")
            budget = await self._u8.get_budget(principal, expected_binding_version=version)
            if budget.status != "live":
                code = {
                    "captcha_required": "u8_captcha_required",
                    "stale_captcha_required": "u8_captcha_required",
                    "unbound": "identity_unbound",
                    "timeout": "adapter_timeout",
                    "not_configured": "source_not_configured",
                }.get(budget.status, "adapter_error")
                raise _QueryUnavailable(code)
            status, view = _u8_view(budget, arguments)
            if status != "live" or view is None:
                code = {
                    "fiscal_year_unavailable": "u8_fiscal_year_unavailable",
                    "budget_no_scheme": "u8_budget_no_scheme",
                }.get(status, "query_output_invalid")
                raise _QueryUnavailable(code)
            view.read_at = datetime.now(UTC).isoformat()
            return view.model_dump(mode="json")

        if source == "zhyw":
            pin = expected_zhyw_binding_digest
        elif source == "zhzx":
            pin = expected_zhzx_binding_version
        else:
            pin = None
        if pin is None and version != "system_scope":
            raise _QueryUnavailable("identity_unbound")
        token = pin.set(version) if pin is not None else None
        try:
            result = await self._reads.execute(
                capability_id, arguments, {"chat_read_principal": principal},
            )
        finally:
            if pin is not None and token is not None:
                pin.reset(token)
        data = result.data
        if result.status != "success" or not isinstance(data, dict):
            error_code = data.get("error_code") if isinstance(data, dict) else None
            raise _QueryUnavailable(error_code or result.error_code or "adapter_error")
        dept = grant.scope_constraints.get("dept")
        if source == "erp" and dept is not None and (data.get("scope") or {}).get("dept") != dept:
            raise _QueryUnavailable("query_scope_conflict")
        return data

    async def _read_oa(
        self, principal: Principal, version: str, capability_id: str, arguments: dict[str, Any],
    ) -> dict[str, Any]:
        credentials, provider, keeper = self._credentials, self._oa, self._oa_keeper
        if credentials is None or provider is None or keeper is None:
            raise _QueryUnavailable("source_not_configured")
        tenant, user = principal.org_ctx.tenant_id, principal.ai_user_id
        observed = await credentials.recovery_state(user, tenant_id=tenant)
        if observed is None or _oa_binding_version(observed) != version:
            raise _QueryUnavailable("identity_unbound")
        if observed.session_write_marker is None:
            raise _QueryUnavailable("source_session_required")
        snapshot = observed.snapshot

        async def pinned_credential() -> OASessionCredential | None:
            return await credentials.load_for_expected_binding(
                user, "oa", tenant_id=tenant, binding_id=snapshot.binding_id,
                binding_revision=snapshot.binding_revision,
            )

        session = await pinned_credential()
        if session is None:
            raise _QueryUnavailable("identity_unbound")
        prepared = await prepare_active_oa_read(
            keeper, tenant_id=tenant, ai_user_id=user, trigger="read_identity_expired",
            pinned=(observed, session),
        )
        if prepared not in {"alive", "recovered", "refreshed_by_other"}:
            raise _QueryUnavailable("source_session_required")
        # The keeper may have extended expiry or rotated the session for this exact binding.
        session = await pinned_credential()
        if session is None:
            raise _QueryUnavailable("identity_unbound")
        if capability_id == "oa.list_pending_workflows":
            data = (await provider.list_pending_workflows(session)).model_dump(mode="json")
        elif capability_id == "oa.list_system_messages":
            data = (await provider.list_system_messages(session)).model_dump(mode="json")
        else:
            page = arguments.get("page", 1)
            items, total, size = await provider.list_pending_documents_page(session, page=page)
            data = _oa_documents_view(OAPendingDocumentsResult(
                status="ok", items=items, page=page, total=total, page_size=size,
                page_count=(total + size - 1) // size, synced_at=datetime.now(UTC).isoformat(),
            )).model_dump(mode="json")
        state = await credentials.recovery_state(user, tenant_id=tenant)
        if _oa_binding_version(state) != version:
            raise _QueryUnavailable("identity_unbound")
        return data
