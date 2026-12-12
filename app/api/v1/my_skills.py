"""The caller's own saved read flows (功能): trial, save, list, enable, rename, delete,
regenerate, run, takeover.

Identity comes only from the signed session; every flow is looked up by its
owner, so another user's flow is indistinguishable from a missing one (404).
Trial and run execute read-only queries with the caller's own identity.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, Literal, NoReturn, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from app.api.v1.csrf import PrincipalDependency
from app.api.v1.runtime import _bind_session
from app.chat_sources import ChatReadRequest, chat_read_request
from app.ports.auth import Principal, SessionRevocationStorePort, authenticated_session
from app.ports.user_skills import SharedUserSkillStatus, UserSkillError, UserSkillOwner
from app.user_skills.runner import RunContext
from app.user_skills.service import UserSkillFailure, UserSkillService

_log = logging.getLogger(__name__)
_NO_STORE = {"Cache-Control": "no-store"}
API_RUN_SECONDS = 120.0
SessionId = Field(min_length=1, max_length=512)
_T = TypeVar("_T")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UpdateTarget(_Strict):
    mode: Literal["new", "update"]
    skill_id: str | None = Field(default=None, max_length=64)
    expected_current_version: int | None = Field(default=None, ge=1)


class TrialRequest(_Strict):
    session_id: str = SessionId
    binding_choices: dict[str, str] = Field(default_factory=dict)
    for_each_choices: dict[str, bool] = Field(default_factory=dict)
    column_ids: list[str] = Field(min_length=1, max_length=60)
    inputs: dict[str, JsonValue] = Field(default_factory=dict)
    name: str
    purpose: str = Field(min_length=1, max_length=120)
    rules: str = Field(min_length=1, max_length=300)
    target: UpdateTarget
    # Strictly checked by the use case (closed ``check_invalid``), not here.
    checks: list[dict[str, JsonValue]] = Field(default_factory=list, max_length=12)


class TrialResponse(BaseModel):
    trial_id: str
    result: dict[str, JsonValue]
    savable: bool
    not_savable_reason: str | None = None


class SaveRequest(_Strict):
    session_id: str = SessionId
    trial_id: str = Field(min_length=1, max_length=64)


class SaveResponse(BaseModel):
    skill_id: str
    version: int
    state: Literal["usable", "paused", "disabled"]


class SkillForm(BaseModel):
    schema_: dict[str, JsonValue] = Field(alias="schema")
    labels: dict[str, str]


class SkillShareSummary(BaseModel):
    status: SharedUserSkillStatus
    published_version: int
    published_name: str
    has_newer_version: bool
    has_name_change: bool
    removed_reason: str | None = None
    updated_at: str


class SkillListItem(BaseModel):
    skill_id: str
    name: str
    purpose: str
    business_rules: str
    state: Literal["usable", "paused", "disabled"]
    pause_reason_label: str | None = None
    can_regenerate: bool
    current_version: int
    updated_at: str | None = None
    exportable: bool
    form: SkillForm
    share: SkillShareSummary | None = None


class SkillListResponse(BaseModel):
    items: list[SkillListItem]


class StateRequest(_Strict):
    state: Literal["usable", "disabled"]
    expected_current_version: int = Field(ge=1)


class StateResponse(BaseModel):
    skill_id: str
    state: Literal["usable", "paused", "disabled"]
    current_version: int


class RunRequest(_Strict):
    session_id: str = SessionId
    version: int = Field(ge=1)
    input: dict[str, JsonValue] = Field(default_factory=dict)


class RunResponse(BaseModel):
    user_skill: dict[str, JsonValue]


class TakeoverRequest(_Strict):
    session_id: str = SessionId


class RenameRequest(_Strict):
    # Length and characters are checked by the use case (closed ``name_invalid``).
    name: str


class RenameResponse(BaseModel):
    skill_id: str
    name: str


class RegenerateRequest(_Strict):
    session_id: str = SessionId
    expected_current_version: int = Field(ge=1)
    input: dict[str, JsonValue] = Field(default_factory=dict)


def _fail(status_code: int, code: str, message: str) -> NoReturn:
    raise HTTPException(status_code, detail={"code": code, "message": message}, headers=_NO_STORE)


def _owner(principal: Principal) -> UserSkillOwner:
    return UserSkillOwner(tenant_id=principal.org_ctx.tenant_id, ai_user_id=principal.ai_user_id)


def _context(principal: Principal, session_id: str, entry: Literal["trial", "run"]) -> RunContext:
    return RunContext(
        tenant_id=principal.org_ctx.tenant_id,
        ai_user_id=principal.ai_user_id,
        session_id=session_id,
        channel="web",
        entry=entry,
        deadline=asyncio.get_running_loop().time() + API_RUN_SECONDS,
        roles=principal.roles,
    )


def _configured(service: UserSkillService | None) -> UserSkillService:
    if service is None:
        _fail(503, "user_skills_unavailable", "功能暂不可用")
    return service


@asynccontextmanager
async def _read_request(
    principal: Principal, session_id: str, session_revocations: SessionRevocationStorePort | None,
) -> AsyncIterator[None]:
    if session_revocations is None:
        yield
        return
    login = authenticated_session.get()
    if login is None or login.principal != principal:
        raise HTTPException(401, detail={"code": "chat_session_invalid"}, headers=_NO_STORE)
    scope = ChatReadRequest(login, session_id, session_revocations)
    token = chat_read_request.set(scope)
    try:
        if not await scope.active():
            raise HTTPException(401, detail={"code": "chat_session_invalid"}, headers=_NO_STORE)
        try:
            yield
        finally:
            if not await scope.active():
                raise HTTPException(
                    401, detail={"code": "chat_session_invalid"}, headers=_NO_STORE,
                ) from None
    finally:
        chat_read_request.reset(token)


async def _guarded(call: Awaitable[_T]) -> _T:
    try:
        return await call
    except UserSkillFailure as failure:
        _fail(failure.status, failure.code, failure.label)
    except UserSkillError as error:
        _log.warning("user_skills op=store result=unavailable error=%s", error.code)
        _fail(503, "user_skills_unavailable", "功能存储暂不可用")


def make_router(
    service: UserSkillService | None,
    require_principal: PrincipalDependency,
    *,
    session_binder: Callable[[Principal, str], str] | None = None,
    session_revocations: SessionRevocationStorePort | None = None,
) -> APIRouter:
    router = APIRouter()
    errors: dict[int | str, dict[str, Any]] = {
        404: {"description": "Not found"},
        409: {"description": "Conflict"},
        410: {"description": "Expired"},
        422: {"description": "Invalid"},
        503: {"description": "Unavailable"},
    }

    def bind(principal: Principal, session_id: str) -> tuple[str, str, str]:
        bound = _bind_session(
            principal=principal, requested_session_id=session_id, session_binder=session_binder
        )
        return (principal.org_ctx.tenant_id, principal.ai_user_id, bound)

    @router.post("/proposals/{proposal_id}/trials", response_model=TrialResponse, responses=errors)
    async def trial(
        proposal_id: str,
        body: TrialRequest,
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> TrialResponse:
        key = bind(principal, body.session_id)
        raw = body.model_dump(mode="json", exclude={"session_id"})
        async with _read_request(principal, key[2], session_revocations):
            outcome = await _guarded(
                _configured(service).trial(
                    key, _owner(principal), _context(principal, key[2], "trial"), proposal_id, raw
                )
            )
        response.headers.update(_NO_STORE)
        return TrialResponse(**outcome)

    @router.post(
        "", response_model=SaveResponse, status_code=status.HTTP_201_CREATED, responses=errors
    )
    async def save(
        body: SaveRequest,
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> SaveResponse:
        key = bind(principal, body.session_id)
        saved = await _guarded(_configured(service).save(key, _owner(principal), body.trial_id))
        response.headers.update(_NO_STORE)
        return SaveResponse(**saved)

    @router.get("", response_model=SkillListResponse, responses=errors)
    async def list_skills(
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> SkillListResponse:
        skills = _configured(service)
        owner = _owner(principal)
        items = [SkillListItem(**item) for item in await _guarded(skills.list(owner))]
        if skills.shared_store is not None:
            records = await _guarded(
                skills.shared_store.list_by_owner(owner.tenant_id, owner.ai_user_id)
            )
            shares = {str(skill_id): record for skill_id, record in records.items()}
            for item in items:
                if (share := shares.get(item.skill_id)) is not None:
                    item.share = SkillShareSummary(
                        status=share.status,
                        published_version=share.published_version,
                        published_name=share.display_name,
                        has_newer_version=item.current_version > share.published_version,
                        has_name_change=item.name != share.display_name,
                        removed_reason=share.removed_reason,
                        updated_at=share.updated_at.isoformat(),
                    )
        response.headers.update(_NO_STORE)
        return SkillListResponse(items=items)

    @router.patch("/{skill_id}", response_model=StateResponse, responses=errors)
    async def set_state(
        skill_id: str,
        body: StateRequest,
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> StateResponse:
        changed = await _guarded(
            _configured(service).set_enabled(
                _owner(principal), skill_id, body.state, body.expected_current_version
            )
        )
        response.headers.update(_NO_STORE)
        return StateResponse(**changed)

    @router.put("/{skill_id}/name", response_model=RenameResponse, responses=errors)
    async def rename(
        skill_id: str,
        body: RenameRequest,
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> RenameResponse:
        renamed = await _guarded(
            _configured(service).rename(_owner(principal), skill_id, body.name)
        )
        response.headers.update(_NO_STORE)
        return RenameResponse(**renamed)

    @router.delete(
        "/{skill_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        response_class=Response,
        responses=errors,
    )
    async def delete(
        skill_id: str,
        principal: Principal = Depends(require_principal),
    ) -> Response:
        await _guarded(_configured(service).delete(_owner(principal), skill_id))
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_NO_STORE)

    @router.post("/{skill_id}/regenerations", response_model=TrialResponse, responses=errors)
    async def regenerate(
        skill_id: str,
        body: RegenerateRequest,
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> TrialResponse:
        key = bind(principal, body.session_id)
        async with _read_request(principal, key[2], session_revocations):
            outcome = await _guarded(
                _configured(service).regenerate(
                    key, _owner(principal), _context(principal, key[2], "trial"), skill_id,
                    body.expected_current_version, body.input,
                )
            )
        response.headers.update(_NO_STORE)
        return TrialResponse(**outcome)

    @router.post("/{skill_id}/runs", response_model=RunResponse, responses=errors)
    async def run(
        skill_id: str,
        body: RunRequest,
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> RunResponse:
        key = bind(principal, body.session_id)
        async with _read_request(principal, key[2], session_revocations):
            payload, _failed, _code = await _guarded(
                _configured(service).run_saved(
                    key,
                    _owner(principal),
                    _context(principal, key[2], "run"),
                    skill_id,
                    body.version,
                    body.input,
                )
            )
        response.headers.update(_NO_STORE)
        return RunResponse(user_skill=payload)

    @router.post(
        "/runs/{run_id}/takeover",
        status_code=status.HTTP_204_NO_CONTENT,
        response_class=Response,
        responses=errors,
    )
    async def takeover(
        run_id: str,
        body: TakeoverRequest,
        principal: Principal = Depends(require_principal),
    ) -> Response:
        key = bind(principal, body.session_id)
        if not await _guarded(_configured(service).request_takeover(key, run_id)):
            _fail(404, "run_not_found", "这次查询已过期，请重新查询")
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_NO_STORE)

    return router


__all__ = ("make_router",)
