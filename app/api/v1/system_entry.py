"""Authenticated, CSRF-protected browser entry; no credential-bearing cache."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from app.api.v1.auth import PrincipalDependency
from app.ports.auth import Principal
from app.ports.system_entry import (
    SystemEntryError,
    SystemEntryTarget,
    SystemEntryView,
    U8CaptchaAnswer,
    U8CaptchaView,
    ZhywBindingView,
)
from app.system_entry.service import SystemEntryService

_log = logging.getLogger(__name__)
_MESSAGES = {
    "entry_not_configured": "免登入口未配置。",
    "entry_not_bound": "请先在账号设置中绑定账号和密码。",
    "entry_credentials_rejected": "账号或密码错误，请重新输入。",
    "entry_unavailable": "暂时无法完成登录，具体原因尚未确认。",
    "entry_captcha_required": "请输入财务验证码。",
    "entry_captcha_invalid": "验证码错误，请换一张后重新填写。",
    "entry_captcha_expired": "验证码已过期，请换一张后重新填写。",
    "entry_timeout": "连接财务系统超时，请稍后重试。",
    "entry_connection_failed": "与财务系统的连接无法建立或已中断，请检查网络后重试。",
    "entry_upstream_http_error": "财务系统返回了 HTTP 错误，请联系系统管理员。",
    "entry_upstream_rejected": "财务系统拒绝本次登录，具体原因尚未确认。",
    "entry_invalid_response": "财务系统响应无法按当前协议解析，暂不能完成登录。",
    "entry_configuration_error": "财务免登配置无法读取或格式不正确，请联系管理员。",
    "entry_account_required": "请输入 OA 登录账号。",
    "entry_account_mismatch": "账号与当前工作台登录身份不一致。",
    "entry_identity_changed": "工作台登录身份已变化，请刷新页面后重新绑定。",
    "entry_oa_login_required": "请重新登录工作台，再绑定或进入综合业务平台。",
    "entry_zhyw_not_bound": "请先绑定综合业务平台账号。",
}
_STATUS = {
    "entry_not_configured": 503, "entry_not_bound": 409,
    "entry_credentials_rejected": 400, "entry_unavailable": 502,
    "entry_captcha_required": 400, "entry_captcha_invalid": 400, "entry_captcha_expired": 400,
    "entry_timeout": 504, "entry_connection_failed": 502, "entry_upstream_http_error": 502,
    "entry_upstream_rejected": 502, "entry_invalid_response": 502, "entry_configuration_error": 503,
    "entry_account_required": 400, "entry_account_mismatch": 403,
    "entry_identity_changed": 409, "entry_oa_login_required": 409, "entry_zhyw_not_bound": 409,
}
_NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class ZhywAccountInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    login_id: str = Field(max_length=256, repr=False)
    oa_password: SecretStr | None = Field(default=None, min_length=1, repr=False)
    expected_restore_scope: str | None = Field(default=None, repr=False)
    expected_binding_scope: str | None = Field(default=None, repr=False)


def system_entry_failure(exc: SystemEntryError) -> HTTPException:
    """Render fixed, redacted failures for binding and browser entry."""
    message = _MESSAGES[exc.code]
    if exc.upstream_status is not None:
        if exc.code == "entry_upstream_rejected":
            message = f"财务系统拒绝本次登录（业务码 {exc.upstream_status}），具体原因尚未确认。"
        elif exc.code == "entry_upstream_http_error":
            message = f"财务系统返回 HTTP {exc.upstream_status} 错误，请联系系统管理员。"
    return HTTPException(_STATUS[exc.code], detail={"code": exc.code, "message": message},
                         headers=_NO_STORE)


def make_router(
    service: SystemEntryService | None, require_principal: PrincipalDependency,
    *, restore_scope: Callable[[Principal], str] | None = None,
) -> APIRouter:
    router = APIRouter()

    def require_restore_scope(principal: Principal, expected_scope: str | None) -> None:
        if not expected_scope or restore_scope is None:
            raise SystemEntryError("entry_identity_changed")
        try:
            current_scope = restore_scope(principal)
        except Exception:
            _log.warning("system_entry target=zhyw stage=binding_scope result=unavailable")
            raise SystemEntryError("entry_identity_changed") from None
        if current_scope != expected_scope:
            raise SystemEntryError("entry_identity_changed")

    @router.get("")
    async def availability(
        response: Response, principal: Principal = Depends(require_principal),
    ) -> dict[str, bool]:
        response.headers.update(_NO_STORE)
        return service.availability() if service is not None else {"oa": False, "u8": False}

    @router.get("/zhyw/binding", response_model=ZhywBindingView)
    async def zhyw_binding(
        response: Response, principal: Principal = Depends(require_principal),
    ) -> ZhywBindingView:
        response.headers.update(_NO_STORE)
        try:
            if service is None:
                return ZhywBindingView(configured=False, bound=False)
            return await service.zhyw_binding(principal)
        except SystemEntryError as exc:
            raise system_entry_failure(exc) from None

    @router.put(
        "/zhyw/binding", response_model=ZhywBindingView,
        openapi_extra={"requestBody": {"required": True, "content": {
            "application/json": {"schema": ZhywAccountInput.model_json_schema()},
        }}},
    )
    async def bind_zhyw(
        request: Request, response: Response, principal: Principal = Depends(require_principal),
    ) -> ZhywBindingView:
        response.headers.update(_NO_STORE)
        try:
            if service is None:
                raise SystemEntryError("entry_not_configured")
            try:
                account = ZhywAccountInput.model_validate_json(await request.body())
            except ValidationError:
                raise SystemEntryError("entry_account_required") from None
            if account.oa_password is not None:
                require_restore_scope(principal, account.expected_restore_scope)
            return await service.bind_zhyw(
                principal, account.login_id, oa_password=account.oa_password,
                expected_binding_scope=account.expected_binding_scope,
            )
        except SystemEntryError as exc:
            raise system_entry_failure(exc) from None
        except Exception:
            _log.warning("system_entry target=zhyw stage=binding result=unavailable")
            raise system_entry_failure(SystemEntryError("entry_unavailable")) from None

    @router.post("/u8/captcha", response_model=U8CaptchaView)
    async def u8_captcha(
        response: Response, principal: Principal = Depends(require_principal),
    ) -> U8CaptchaView:
        response.headers.update(_NO_STORE)
        try:
            if service is None:
                raise SystemEntryError("entry_not_configured")
            return await service.u8_captcha()
        except SystemEntryError as exc:
            raise system_entry_failure(exc) from None

    @router.post(
        "/{target}", response_model=SystemEntryView,
        openapi_extra={"requestBody": {"required": False, "content": {
            "application/json": {"schema": U8CaptchaAnswer.model_json_schema()},
        }}},
    )
    async def enter(
        target: SystemEntryTarget, request: Request, response: Response,
        principal: Principal = Depends(require_principal),
    ) -> SystemEntryView:
        response.headers.update(_NO_STORE)
        try:
            if service is None:
                raise SystemEntryError("entry_not_configured")
            captcha = None
            raw = await request.body() if target == "u8" else b""
            if raw:
                try:
                    captcha = U8CaptchaAnswer.model_validate(json.loads(raw))
                except ValueError:
                    raise SystemEntryError("entry_captcha_invalid") from None
            return await service.enter(principal, target, captcha=captcha)
        except SystemEntryError as exc:
            raise system_entry_failure(exc) from None
        except Exception:
            # External login/storage boundary: never serialize upstream URLs or payloads.
            _log.warning("system_entry target=%s stage=entry result=unavailable", target)
            raise HTTPException(
                502,
                detail={"code": "entry_unavailable", "message": _MESSAGES["entry_unavailable"]},
                headers=_NO_STORE,
            ) from None

    return router
