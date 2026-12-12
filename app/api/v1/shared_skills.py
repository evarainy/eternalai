"""Publish and use read-only skill versions in the authenticated tenant."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field, JsonValue

from app.admin.registry import AdminRegistryService, AdminRequestContext, AdminRoleNotAllowedError
from app.api.v1.admin import _request_context
from app.api.v1.csrf import PrincipalDependency
from app.api.v1.me import _read_snapshot
from app.api.v1.my_skills import (
    _NO_STORE,
    RunResponse,
    SessionId,
    SkillForm,
    _configured,
    _context,
    _fail,
    _guarded,
    _owner,
    _read_request,
    _Strict,
)
from app.api.v1.runtime import _bind_session
from app.ports.auth import Principal, SessionRevocationStorePort
from app.ports.user_profile import UserProfilePort
from app.user_skills.service import UserSkillService

_LOG = logging.getLogger(__name__)


class PublishRequest(_Strict):
    expected_current_version: int = Field(ge=1, strict=True)
    expected_display_name: str = Field(min_length=1, max_length=40)


class SharedRunRequest(_Strict):
    session_id: str = SessionId
    version: int = Field(ge=1, strict=True)
    input: dict[str, JsonValue]


class AdminRemoveRequest(_Strict):
    expected_published_version: int = Field(ge=1, strict=True)
    reason: str = Field(min_length=1, max_length=200)


class AdminRemoveResponse(BaseModel):
    skill_id: str
    published_version: int
    status: Literal["removed_by_admin"] = "removed_by_admin"


class SharedSkillItem(BaseModel):
    skill_id: str
    name: str
    purpose: str
    business_rules: str
    published_version: int
    author_display_name: str
    author_department_name: str | None
    updated_at: str
    exportable: bool
    temporary: bool
    form: SkillForm
    is_owner: bool
    can_admin_remove: bool


class SharedSkillListResponse(BaseModel):
    items: list[SharedSkillItem]


def make_router(
    service: UserSkillService | None,
    require_principal: PrincipalDependency,
    *,
    admin: AdminRegistryService | None,
    user_profile: UserProfilePort | None,
    session_binder: Callable[[Principal, str], str] | None,
    session_revocations: SessionRevocationStorePort | None,
) -> APIRouter:
    router = APIRouter()

    async def admin_allowed(principal: Principal) -> bool:
        return admin is not None and await admin.can_remove_shared_skill(
            _request_context(principal)
        )

    async def require_admin(
        principal: Principal = Depends(require_principal),
    ) -> tuple[AdminRegistryService, AdminRequestContext]:
        if admin is None:
            _fail(403, "role_not_allowed", "需要管理员权限")
        context = _request_context(principal)
        try:
            await admin.authorize_shared_skill_removal(context)
        except AdminRoleNotAllowedError:
            _fail(403, "role_not_allowed", "需要管理员权限")
        return admin, context

    @router.post("/my-skills/{skill_id}/share", response_model=SharedSkillItem)
    async def publish(
        skill_id: UUID,
        body: PublishRequest,
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> SharedSkillItem:
        skills = _configured(service)
        department = None
        if user_profile is not None:
            profile = await _read_snapshot(user_profile, principal.ai_user_id)
            if profile.org is not None:
                department = profile.org.department_name
        item = await _guarded(skills.publish_shared(
            principal, skill_id,
            expected_current_version=body.expected_current_version,
            expected_display_name=body.expected_display_name,
            author_department_name=department,
            can_admin_remove=await admin_allowed(principal),
        ))
        response.headers.update(_NO_STORE)
        return SharedSkillItem(**item)

    @router.delete(
        "/my-skills/{skill_id}/share", status_code=status.HTTP_204_NO_CONTENT,
        response_class=Response,
    )
    async def unpublish(
        skill_id: UUID, principal: Principal = Depends(require_principal),
    ) -> Response:
        await _guarded(_configured(service).unpublish_shared(_owner(principal), skill_id))
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_NO_STORE)

    @router.get("/shared-skills", response_model=SharedSkillListResponse)
    async def list_shared(
        response: Response, principal: Principal = Depends(require_principal),
    ) -> SharedSkillListResponse:
        skills = _configured(service)
        entries = await _guarded(skills.list_shared(principal.org_ctx.tenant_id))
        can_admin_remove = await admin_allowed(principal)
        items = [
            SharedSkillItem(**await _guarded(
                skills.shared_item(entry, principal.ai_user_id, can_admin_remove),
            ))
            for entry in entries
        ]
        response.headers.update(_NO_STORE)
        return SharedSkillListResponse(items=items)

    @router.post("/shared-skills/{skill_id}/runs", response_model=RunResponse)
    async def run(
        skill_id: UUID,
        body: SharedRunRequest,
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> RunResponse:
        bound = _bind_session(
            principal=principal, requested_session_id=body.session_id,
            session_binder=session_binder,
        )
        async with _read_request(principal, bound, session_revocations):
            payload, _failed, _code = await _guarded(_configured(service).run_shared(
                _context(principal, bound, "run"), str(skill_id), body.version, body.input,
            ))
        response.headers.update(_NO_STORE)
        return RunResponse(user_skill=payload)

    @router.post("/shared-skills/{skill_id}/admin-remove", response_model=AdminRemoveResponse)
    async def admin_remove(
        skill_id: UUID,
        body: AdminRemoveRequest,
        response: Response,
        actor: tuple[AdminRegistryService, AdminRequestContext] = Depends(require_admin),
    ) -> AdminRemoveResponse:
        admin_service, context = actor
        version, reason_length = await _guarded(_configured(service).admin_remove_shared(
            context.org_ctx.tenant_id, skill_id, body.expected_published_version,
            context.ai_user_id, body.reason,
        ))
        try:
            await admin_service.record_shared_skill_removal(
                context, skill_id, version, reason_length,
            )
        except Exception:
            _LOG.error("user_skill.shared op=admin_remove skill=%s version=%d result=audit_failed",
                       skill_id, version)
            _fail(503, "shared_skill_audit_failed", "功能已下架，但审计记录写入失败")
        response.headers.update(_NO_STORE)
        return AdminRemoveResponse(skill_id=str(skill_id), published_version=version)

    return router
