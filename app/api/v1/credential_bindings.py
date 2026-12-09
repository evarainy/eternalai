"""Authenticated self-service password binding endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import NoReturn, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, SecretStr

from app.api.v1.auth import PrincipalDependency
from app.api.v1.system_entry import system_entry_failure
from app.ports.auth import LoginCredential, Principal, authenticated_session
from app.ports.credential_binding import (
    BrowserBindingActivationRequest,
    BrowserBindingActivationView,
    BrowserBindingStatusView,
    CredentialBindingStorePort,
    CredentialBindingVerifierPort,
    CredentialBindingView,
    CredentialTargetSystem,
    OAKeepaliveView,
    OASessionRenewalPort,
    PasswordBindingCredential,
)
from app.ports.desk import U8CardSessionLifecyclePort
from app.ports.desk_zhzx import ZhzxSessionLifecyclePort
from app.ports.system_entry import SystemEntryError, U8CaptchaAnswer, U8LoginPort

_U8_LOG = logging.getLogger("uvicorn.error.desk_u8")


class PasswordBindingRequest(PasswordBindingCredential):
    """Captcha fields are request-only, outside the stored credential contract."""

    u8_guid: str | None = Field(default=None, min_length=1)
    u8_code: SecretStr | None = Field(default=None, min_length=1)


_MAX_BINDING_BODY_BYTES = 16_384
_BINDING_REQUEST_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": PasswordBindingRequest.model_json_schema(),
            }
        },
    }
}
_BROWSER_ACTIVATION_BODY = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {
            "schema": BrowserBindingActivationRequest.model_json_schema(),
        }},
    }
}
BindingRequest = TypeVar("BindingRequest", bound=BaseModel)


class CredentialBindingService:
    def __init__(
        self,
        *,
        store: CredentialBindingStorePort,
        verifier: CredentialBindingVerifierPort,
        oa_session_keeper: OASessionRenewalPort | None = None,
        u8_login: U8LoginPort | None = None,
        u8_session_lifecycle: U8CardSessionLifecyclePort | None = None,
        zhzx_session: ZhzxSessionLifecyclePort | None = None,
    ) -> None:
        self._store = store
        self._verifier = verifier
        self._oa_session_keeper = oa_session_keeper
        self._u8_login = u8_login
        self._u8_session_lifecycle = u8_session_lifecycle
        self._zhzx_session = zhzx_session
        self._zhzx_bind_locks: dict[tuple[str, str], asyncio.Lock] = {}

    async def get(
        self,
        principal: Principal,
        target_system: CredentialTargetSystem,
    ) -> CredentialBindingView:
        try:
            return await self._store.get_password_binding(
                principal.ai_user_id, target_system, tenant_id=principal.org_ctx.tenant_id
            )
        except Exception:
            _raise_binding_unavailable()

    async def bind(
        self,
        principal: Principal,
        target_system: CredentialTargetSystem,
        credential: PasswordBindingCredential,
        *, u8_captcha: U8CaptchaAnswer | None = None,
    ) -> CredentialBindingView:
        if target_system == "zhzx":
            return await self._bind_zhzx(principal, credential)
        lifecycle = self._u8_session_lifecycle if target_system == "u8" else None
        session = None
        if target_system == "u8":
            try:
                if lifecycle is not None:
                    session = await lifecycle.login_for_binding(credential, captcha=u8_captcha)
                elif self._u8_login is not None:
                    await self._u8_login.login(credential, captcha=u8_captcha)
                else:
                    raise SystemEntryError("entry_not_configured")
            except SystemEntryError as exc:
                raise system_entry_failure(exc) from None
        try:
            async with self._store.poll_lock(
                principal.ai_user_id, target_system, tenant_id=principal.org_ctx.tenant_id
            ) as acquired:
                if not acquired:
                    _raise_binding_failed()
                snapshot = await self._store.snapshot(
                    principal.ai_user_id, target_system, tenant_id=principal.org_ctx.tenant_id
                )
                stamp = await self._store.claim_write(snapshot)
                if target_system == "oa":
                    verification = await self._verifier.verify_for_binding(
                        LoginCredential(
                            loginid=credential.login_id,
                            userpassword=credential.password,
                        )
                    )
                    verified = verification.principal
                    if (verified.org_ctx.tenant_id, verified.ai_user_id) != (
                        principal.org_ctx.tenant_id,
                        principal.ai_user_id,
                    ):
                        _raise_binding_failed()
                binding = await self._store.bind_password(
                    principal.ai_user_id,
                    target_system,
                    credential,
                    tenant_id=principal.org_ctx.tenant_id,
                    expected_write=stamp,
                )
                if lifecycle is not None and session is not None:
                    try:
                        committed = await self._store.snapshot(
                            principal.ai_user_id, "u8", tenant_id=principal.org_ctx.tenant_id,
                        )
                        token, expire_seconds = session
                        await lifecycle.save_bound_session_locked(
                            principal, binding_id=committed.binding_id,
                            binding_revision=committed.binding_revision, token=token,
                            expire_seconds=expire_seconds,
                            previous_binding_id=None if snapshot.absent else snapshot.binding_id,
                            previous_binding_revision=(
                                None if snapshot.absent else snapshot.binding_revision
                            ),
                        )
                    except Exception:
                        _U8_LOG.warning("op=bind status=unavailable stage=session_cache")
                        return binding.model_copy(update={"card_session_status": "unavailable"})
                    return binding.model_copy(update={"card_session_status": "ready"})
                return binding
        except HTTPException:
            raise
        except Exception:
            _raise_binding_failed()

    async def _bind_zhzx(
        self, principal: Principal, credential: PasswordBindingCredential,
    ) -> CredentialBindingView:
        lifecycle = self._zhzx_session
        if lifecycle is None:
            _raise_binding_unavailable()
        tenant, user = principal.org_ctx.tenant_id, principal.ai_user_id
        async with self._zhzx_bind_locks.setdefault((tenant, user), asyncio.Lock()):
            try:
                initial = await self._store.snapshot(user, "zhzx", tenant_id=tenant)
            except Exception:
                _raise_binding_failed()
            try:
                token = await lifecycle.verify_and_login(credential)
            except SystemEntryError as error:
                if error.code == "entry_credentials_rejected":
                    _raise_binding_failed()
                raise HTTPException(
                    status_code=504 if error.code == "entry_timeout" else 502,
                    detail={"code": error.code, "message": "指挥中心暂时无法验证绑定。"},
                ) from None
            cached = False
            try:
                async with self._store.poll_lock(user, "zhzx", tenant_id=tenant) as acquired:
                    if not acquired:
                        _raise_binding_failed()
                    snapshot = await self._store.snapshot(user, "zhzx", tenant_id=tenant)
                    # An absent snapshot carries a proposed ID for the first insert.
                    if (
                        snapshot.absent, None if snapshot.absent else snapshot.binding_id,
                        snapshot.binding_revision, snapshot.credential_write_revision,
                    ) != (
                        initial.absent, None if initial.absent else initial.binding_id,
                        initial.binding_revision, initial.credential_write_revision,
                    ):
                        _raise_binding_failed()
                    stamp = await self._store.claim_write(snapshot)
                    binding = await self._store.bind_password(
                        user, "zhzx", credential, tenant_id=tenant, expected_write=stamp,
                    )
                    committed = await self._store.snapshot(user, "zhzx", tenant_id=tenant)
                    await lifecycle.save_bound_session(committed, token)
                    cached = True
                    return binding
            except HTTPException:
                raise
            except Exception:
                _raise_binding_failed()
            finally:
                if not cached:
                    await lifecycle.revoke_token(token, principal=principal)

    async def unbind(
        self,
        principal: Principal,
        target_system: CredentialTargetSystem,
    ) -> CredentialBindingView:
        try:
            lifecycle = self._u8_session_lifecycle if target_system == "u8" else None
            tenant_id = principal.org_ctx.tenant_id
            user_id = principal.ai_user_id
            if target_system == "zhzx" and self._zhzx_session is not None:
                async with self._store.poll_lock(user_id, "zhzx", tenant_id=tenant_id) as acquired:
                    if not acquired:
                        _raise_binding_unavailable()
                    binding = await self._store.unbind_password(
                        user_id, "zhzx", tenant_id=tenant_id,
                    )
                    await self._zhzx_session.clear_bound_session(principal)
                    return binding
            if lifecycle is None:
                return await self._store.unbind_password(
                    user_id, target_system, tenant_id=tenant_id,
                )
            async with self._store.poll_lock(user_id, "u8", tenant_id=tenant_id) as acquired:
                if not acquired:
                    _raise_binding_unavailable()
                before = await self._store.snapshot(user_id, "u8", tenant_id=tenant_id)
                binding = await self._store.unbind_password(user_id, "u8", tenant_id=tenant_id)
                if not before.absent:
                    try:
                        await lifecycle.clear_binding_artifacts_locked(
                            principal, binding_id=before.binding_id,
                            binding_revision=before.binding_revision,
                        )
                    except Exception:
                        _U8_LOG.warning("op=unbind status=unavailable stage=session_cache")
                return binding
        except HTTPException:
            raise
        except Exception:
            _raise_binding_unavailable()

    async def activate_browser_binding(
        self, principal: Principal, request: BrowserBindingActivationRequest,
    ) -> BrowserBindingActivationView:
        """First verification uses this explicit request, never a Vault/poll reader."""
        try:
            captured = authenticated_session.get()
            if (captured is None or captured.principal != principal
                    or captured.expires_at <= datetime.now(UTC)):
                _raise_binding_failed()
            async with self._store.poll_lock(
                principal.ai_user_id, "oa", tenant_id=principal.org_ctx.tenant_id,
            ) as acquired:
                if not acquired:
                    _raise_binding_failed()
                snapshot = await self._store.browser_activation_snapshot(
                    principal, request.binding_id, request.binding_revision,
                )
                if (snapshot.absent or snapshot.tenant_id != principal.org_ctx.tenant_id
                        or snapshot.ai_user_id != principal.ai_user_id
                        or snapshot.target_system != "oa"
                        or snapshot.binding_id != request.binding_id
                        or snapshot.binding_revision != request.binding_revision):
                    _raise_binding_failed()
                stamp = await self._store.claim_write(snapshot)
                verification = await self._verifier.verify_for_binding(LoginCredential(
                    loginid=request.login_id, userpassword=request.password,
                ))
                verified = verification.principal
                subject = verified.org_ctx.directory_user_id
                if ((verified.org_ctx.tenant_id, verified.ai_user_id) != (
                        principal.org_ctx.tenant_id, principal.ai_user_id)
                        or type(subject) is not str or not subject.strip()
                        or subject != subject.strip() or len(subject) > 256
                        or (principal.org_ctx.directory_user_id is not None
                            and subject != principal.org_ctx.directory_user_id)
                        or authenticated_session.get() != captured
                        or captured.expires_at <= datetime.now(UTC)):
                    _raise_binding_failed()
                return await self._store.activate_browser_binding(
                    PasswordBindingCredential(login_id=request.login_id, password=request.password),
                    verified=verified, session_credential=verification.session_credential,
                    captured_session=captured, expected_write=stamp,
                )
        except HTTPException:
            raise
        except Exception:
            _raise_binding_failed()

    async def keepalive_oa(self, principal: Principal) -> OAKeepaliveView:
        """Heartbeat only the caller's own OA Session while the user is active."""
        if self._oa_session_keeper is None:
            return OAKeepaliveView(oa="disabled")
        try:
            return await self._oa_session_keeper.keepalive(principal)
        except Exception:
            _raise_binding_unavailable()

    async def browser_binding_status(self, principal: Principal) -> BrowserBindingStatusView:
        try:
            return await self._store.get_browser_binding_status(principal)
        except Exception:
            _raise_binding_unavailable()


def make_router(
    service: CredentialBindingService | None,
    require_principal: PrincipalDependency,
) -> APIRouter:
    router = APIRouter()

    def configured() -> CredentialBindingService:
        if service is None:
            _raise_binding_unavailable()
        return service

    @router.get(
        "/{target_system}", response_model=CredentialBindingView, response_model_exclude_unset=True,
    )
    async def get_binding(
        target_system: CredentialTargetSystem,
        principal: Principal = Depends(require_principal),
    ) -> CredentialBindingView:
        return await configured().get(principal, target_system)

    @router.put(
        "/{target_system}",
        response_model=CredentialBindingView,
        response_model_exclude_unset=True,
        openapi_extra=_BINDING_REQUEST_BODY,
    )
    async def bind_password(
        target_system: CredentialTargetSystem,
        request: Request,
        principal: Principal = Depends(require_principal),
    ) -> CredentialBindingView:
        body = await _parse_binding_credential(request)
        if body is None:
            _raise_binding_failed()
        captcha = None
        if target_system == "u8" and body.u8_guid and body.u8_code:
            captcha = U8CaptchaAnswer(guid=body.u8_guid, code=body.u8_code)
        credential = PasswordBindingCredential(login_id=body.login_id, password=body.password)
        return await configured().bind(principal, target_system, credential, u8_captcha=captcha)

    @router.delete(
        "/{target_system}", response_model=CredentialBindingView, response_model_exclude_unset=True,
    )
    async def unbind_password(
        target_system: CredentialTargetSystem,
        principal: Principal = Depends(require_principal),
    ) -> CredentialBindingView:
        return await configured().unbind(principal, target_system)

    @router.post("/oa/keepalive", response_model=OAKeepaliveView)
    async def keepalive_oa(
        principal: Principal = Depends(require_principal),
    ) -> OAKeepaliveView:
        # Same CSRF-protected principal dependency as the other binding mutations.
        return await configured().keepalive_oa(principal)

    @router.post(
        "/oa/browser-activation", response_model=BrowserBindingActivationView,
        openapi_extra=_BROWSER_ACTIVATION_BODY,
    )
    async def activate_browser_binding(
        request: Request, principal: Principal = Depends(require_principal),
    ) -> BrowserBindingActivationView:
        # The production host supplies the same authenticated, CSRF-protected
        # dependency used by ordinary credential-binding mutations.
        activation = await _parse_binding_request(request, BrowserBindingActivationRequest)
        if activation is None:
            _raise_binding_failed()
        return await configured().activate_browser_binding(principal, activation)

    @router.get("/oa/browser-activation", response_model=BrowserBindingStatusView)
    async def browser_binding_status(
        principal: Principal = Depends(require_principal),
    ) -> BrowserBindingStatusView:
        return await configured().browser_binding_status(principal)

    return router


async def _parse_binding_credential(
    request: Request,
) -> PasswordBindingRequest | None:
    return await _parse_binding_request(request, PasswordBindingRequest)


async def _parse_binding_request(
    request: Request, model: type[BindingRequest],
) -> BindingRequest | None:
    declared_length = request.headers.get("content-length")
    if declared_length is not None:
        if (
            not declared_length.isascii()
            or not declared_length.isdigit()
            or int(declared_length) > _MAX_BINDING_BODY_BYTES
        ):
            return None
    try:
        raw_body = await request.body()
        if len(raw_body) > _MAX_BINDING_BODY_BYTES:
            return None
        return model.model_validate(json.loads(raw_body))
    except Exception:
        return None


def _raise_binding_failed() -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={
            "code": "credential_binding_failed",
            "message": "Credential binding failed.",
        },
    )


def _raise_binding_unavailable() -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={
            "code": "credential_binding_unavailable",
            "message": "Credential binding is unavailable.",
        },
    )


__all__ = ("CredentialBindingService", "make_router")
