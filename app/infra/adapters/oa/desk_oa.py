"""Read workbench OA cards using the signed-in user's OA binding."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from time import monotonic
from typing import Literal, TypeVar
from uuid import uuid4

from app.infra.adapters.oa.provider import (
    LiveOAReadProvider,
    OALiveIdentityExpired,
    OALiveIdentityUnbound,
    OALivePayloadInvalid,
    OALivePermissionDenied,
    OALiveRequestError,
    OALiveSessionLocallyExpired,
    OALiveSessionSuspected,
    OALiveTimeout,
)
from app.ports.auth import OASessionCredential, Principal, authenticated_session
from app.ports.credential_binding import (
    CredentialRecoveryState,
    CredentialRecoveryTrigger,
    OASessionRenewalPort,
)
from app.ports.desk import (
    DeskOAStatus,
    OAPendingDocumentsResult,
    OASystemMessageItem,
    OASystemMessagesResult,
)
from app.ports.identity_mapping import IdentityMappingPort
from app.ports.request_context import RequestOrgContext
from app.ports.secret_provider import (
    CredentialExpiredError,
    CredentialNotFoundError,
    SecretProviderPort,
)

_LOGGER = logging.getLogger("uvicorn.error.desk_oa")
_MESSAGES: dict[DeskOAStatus, str] = {
    "not_configured": "OA 读取未配置。",
    "unbound": "当前账号尚未绑定可用的 OA 会话。",
    "expired": "OA 会话已过期，请重新登录。",
    "permission_denied": "当前账号没有读取权限。",
    "timeout": "OA 读取超时，请稍后重试。",
    "protocol_error": "OA 响应格式异常。",
    "upstream_error": "暂时无法读取 OA 数据，请稍后重试。",
}
_Result = TypeVar("_Result", OAPendingDocumentsResult, OASystemMessagesResult)


class DeskOAReader:
    def __init__(
        self,
        *,
        tenant_id: str,
        identity_mapping: IdentityMappingPort,
        secret_provider: SecretProviderPort,
        provider: LiveOAReadProvider,
        session_renewal: OASessionRenewalPort | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._tenant_id = tenant_id
        self._identity_mapping = identity_mapping
        self._secret_provider = secret_provider
        self._provider = provider
        self._session_renewal = session_renewal
        self._clock = clock

    async def list_pending_documents(
        self, principal: Principal, *, page: int = 1,
    ) -> OAPendingDocumentsResult:
        async def fetch(
            provider: LiveOAReadProvider, credential: OASessionCredential,
        ) -> OAPendingDocumentsResult:
            items, total, page_size = await provider.list_pending_documents_page(
                credential, page=page,
            )
            return OAPendingDocumentsResult(
                status="ok", items=items, total=total, page=page, page_size=page_size,
                page_count=(total + page_size - 1) // page_size,
                synced_at=self._clock().isoformat(),
            )

        def failure(status: DeskOAStatus) -> OAPendingDocumentsResult:
            return OAPendingDocumentsResult(status=status, page=page, message=_MESSAGES[status])

        return await self._run("pending_documents", principal, fetch, failure)

    async def list_system_messages_first_page(self, principal: Principal) -> OASystemMessagesResult:
        async def fetch(
            provider: LiveOAReadProvider, credential: OASessionCredential,
        ) -> OASystemMessagesResult:
            collection, has_more = await provider.list_system_messages_first_page(credential)
            return OASystemMessagesResult(
                status="ok", has_more=has_more, synced_at=self._clock().isoformat(),
                items=[
                    OASystemMessageItem(
                        message_id=item.message_id, title=item.title, content=item.content,
                        source_name=item.source_name, occurred_at=item.occurred_at,
                        business_state=item.business_state, link=_desk_message_link(item.link),
                    )
                    for item in collection.messages
                ],
            )

        def failure(status: DeskOAStatus) -> OASystemMessagesResult:
            return OASystemMessagesResult(status=status, message=_MESSAGES[status])

        return await self._run("system_messages", principal, fetch, failure)

    async def _run(
        self,
        op: str,
        principal: Principal,
        fetch: Callable[[LiveOAReadProvider, OASessionCredential], Awaitable[_Result]],
        failure: Callable[[DeskOAStatus], _Result],
    ) -> _Result:
        started = monotonic()
        if principal.org_ctx.tenant_id != self._tenant_id:
            result = failure("permission_denied")
        else:
            try:
                result = await self._read(self._provider, principal, fetch)
            except (CredentialNotFoundError, OALiveIdentityUnbound):
                result = failure("unbound")
            except OALiveSessionSuspected:
                # OA's suspected-expiry code alone does not prove expiry.
                result = failure("upstream_error")
            except (CredentialExpiredError, OALiveIdentityExpired):
                result = failure("expired")
            except OALivePermissionDenied:
                result = failure("permission_denied")
            except OALiveTimeout:
                result = failure("timeout")
            except OALivePayloadInvalid:
                result = failure("protocol_error")
            except Exception:
                result = failure("upstream_error")
        _LOGGER.info(
            "op=%s status=%s elapsed_ms=%d", op, result.status,
            round((monotonic() - started) * 1000),
        )
        return result

    async def _read(
        self,
        provider: LiveOAReadProvider,
        principal: Principal,
        fetch: Callable[[LiveOAReadProvider, OASessionCredential], Awaitable[_Result]],
    ) -> _Result:
        binding_id = await self._binding_ref(principal)
        renewal = self._session_renewal
        observed = None
        if renewal is not None and self._can_renew(principal, binding_id):
            try:
                observed = await renewal.observe(
                    tenant_id=self._tenant_id, ai_user_id=principal.ai_user_id,
                )
            except Exception:
                # Observation is optional for the first read, mandatory for renewal.
                observed = None

        credential = None
        try:
            if binding_id is None:
                raise CredentialExpiredError
            credential = await self._secret_provider.resolve_oa_session(binding_id)
            return await fetch(provider, credential)
        except (CredentialExpiredError, OALiveIdentityExpired) as error:
            if (
                renewal is None
                or observed is None
                or not self._can_renew(principal, binding_id)
            ):
                raise
            try:
                decision = await self._renew(renewal, principal, observed, credential, error)
            except Exception:
                decision = "upstream_error"
            if decision == "upstream_error":
                raise OALiveRequestError("OA Session renewal is unavailable") from None
            if decision != "retry":
                if binding_id is None or decision == "unchanged":
                    raise
                raise OALiveIdentityExpired("OA Session could not be renewed") from None

        # Recheck the current binding after recovery before reading it once more.
        binding_id = await self._binding_ref(principal)
        if binding_id is None:
            raise CredentialExpiredError
        credential = await self._secret_provider.resolve_oa_session(binding_id)
        return await fetch(provider, credential)

    async def _binding_ref(self, principal: Principal) -> str | None:
        context = RequestOrgContext(
            request_id=str(uuid4()), tenant_id=principal.org_ctx.tenant_id,
            org_id=principal.org_ctx.org_id, department_id=principal.org_ctx.department_id,
            roles=list(principal.roles),
        )
        binding = await self._identity_mapping.resolve_execution_identity(
            ai_user_id=principal.ai_user_id, target_system="oa",
            execution_identity="user_delegated", request_context=context,
        )
        if binding.bind_status == "expired":
            return None
        if binding.bind_status == "verification_failed":
            raise OALiveRequestError("OA binding verification failed")
        if binding.bind_status != "active" or binding.binding_id is None:
            raise OALiveIdentityUnbound("OA binding is unavailable")
        return binding.binding_id

    def _can_renew(self, principal: Principal, binding_id: str | None) -> bool:
        session = authenticated_session.get()
        return (
            session is not None
            and session.expires_at > self._clock()
            and session.principal.ai_user_id == principal.ai_user_id
            and session.principal.org_ctx.tenant_id == self._tenant_id
            and (binding_id is None or binding_id == f"oa-session-v1:{principal.ai_user_id}")
        )

    async def _renew(
        self,
        renewal: OASessionRenewalPort,
        principal: Principal,
        observed: CredentialRecoveryState,
        credential: OASessionCredential | None,
        error: CredentialExpiredError | OALiveIdentityExpired,
    ) -> Literal["retry", "unchanged", "upstream_error", "expired"]:
        trigger: CredentialRecoveryTrigger
        if isinstance(error, (CredentialExpiredError, OALiveSessionLocallyExpired,
                              OALiveSessionSuspected)):
            probe = await renewal.probe(
                tenant_id=self._tenant_id, ai_user_id=principal.ai_user_id,
                observed=observed, credential=credential,
            )
            if probe == "alive":
                return "unchanged" if isinstance(error, OALiveSessionSuspected) else "retry"
            if probe != "dead":
                return "upstream_error"
            trigger = "oa_002" if isinstance(error, OALiveSessionSuspected) else "local_expiry"
        else:
            trigger = "read_identity_expired"
        outcome = await renewal.recover(
            tenant_id=self._tenant_id, ai_user_id=principal.ai_user_id,
            observed=observed, trigger=trigger,
        )
        if outcome in {"recovered", "refreshed_by_other"}:
            return "retry"
        if outcome in {"unavailable", "backoff"}:
            return "upstream_error"
        return "expired"


def _desk_message_link(link: str | None) -> str | None:
    # Keep browser navigation on the OA origin after the provider's URL parsing.
    if (
        link is None
        or not link.startswith("/")
        or link.startswith("//")
        or any(char in link for char in "\\\r\n\t")
    ):
        return None
    return link
