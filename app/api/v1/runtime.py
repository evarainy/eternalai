"""Runtime API router factory."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Coroutine
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, RootModel, ValidateAs, ValidationError

from app.api.v1.auth import PrincipalDependency
from app.chat_sources import (
    ChatProgressStorePort,
    ChatReadCancelled,
    ChatReadRequest,
    ChatReadRequestConflict,
    ChatRequestProgressPort,
    DeskChatContext,
    MultiSourceResult,
    SourceActionUnavailable,
    SourceClarification,
    SourceContinuationPort,
    SourceContinuationStale,
    SourceContinuationUnavailable,
    TurnExecutionPolicy,
    chat_read_request,
    continuation_source,
    history_projection,
    parse_im_broadcast_capabilities,
    source_retention,
)
from app.contracts.sdui.models import UserAction
from app.file_artifacts import FileArtifactService
from app.ports.auth import (
    Principal,
    SessionBindingError,
    SessionRevocationStorePort,
    authenticated_session,
)
from app.ports.browser_chat import BrowserChatError, BrowserChatPort
from app.ports.browser_gateway import BrowserRequestScope, browser_request_scope
from app.ports.conversation_history import (
    ConversationHistoryError,
    ConversationHistoryPort,
    TurnDelivery,
    continuable_client_session_id,
    turn_delivery,
)
from app.ports.desk_memos import DeskMemoStoreError, DeskMemoStorePort
from app.ports.file_artifacts import (
    ChatAttachmentDescriptor,
    ChatAttachmentError,
    FileArtifactOwner,
)
from app.ports.im_context import IMContextError, IMContextPort
from app.ports.response_envelope import ResponseEnvelope, UIComponent
from app.ports.runtime import (
    DFormCollectionReference,
    ExplicitUserSkill,
    RuntimePort,
    RuntimeSessionBusyError,
    UserActionOutcome,
    chat_attachment_context,
    chat_client_request_id,
    d_form_collection_reference,
    im_source_context,
    user_skill_ref_reference,
)
from app.ports.sheet_workbench import WorkbenchUnavailable
from app.ports.task_store import DFormCollectionError
from app.ports.user_skills import UserSkillError, UserSkillOwner
from app.sheet_workbench.service import SheetWorkbench
from app.user_skills.definition import NAME_MAX
from app.user_skills.service import UserSkillService

_HISTORY_LOG = logging.getLogger("uvicorn.error.chat_history")
_PRIVATE_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}
_PROGRESS_ID = re.compile(r"[A-Za-z0-9_-]{1,96}")
_TEXT_SOURCE_PAGE = re.compile(
    r"(?:请\s*)?(?:继续(?:查|查看|查询)?\s*)?(?:下一页|下页|翻页)[。！.!]?"
)
_ATTACHMENT_MESSAGES = {
    "chat_attachment_invalid": "附件已失效或不属于当前会话，请移除后重新上传。",
    "chat_attachment_unsupported": "当前模式不支持附件，请移除附件后再发送。",
}


class _PrivateHandleRoute(APIRoute):
    """Protect submitted conversation data before body validation or auth succeeds."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await original(request)
            except RequestValidationError:
                raise HTTPException(
                    422,
                    {"code": "runtime_request_input_invalid"},
                    headers=_PRIVATE_HEADERS,
                ) from None
            except HTTPException as error:
                error.headers = {**(error.headers or {}), **_PRIVATE_HEADERS}
                raise
            response.headers.update(_PRIVATE_HEADERS)
            return response

        return handle


class UserSkillRef(BaseModel):
    """The user's own saved flow, explicitly named in the chat input (``$``)."""

    model_config = ConfigDict(extra="forbid")

    skill_id: UUID
    # The name shown on the tag: a flow renamed since is refused, never run.
    name: str = Field(min_length=1, max_length=NAME_MAX)


class HandleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Literal["web", "cli", "api", "mock"]
    session_id: str
    message: str
    client_capabilities: dict[str, Any] = Field(default_factory=dict)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=96)
    d_form_collection: DFormCollectionReference | None = None
    source_refs: list[str] = Field(default_factory=list, max_length=1)
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=5)
    user_skill_ref: UserSkillRef | None = None
    desk_context: DeskChatContext | None = None
    source_action_ref: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{32}$")


class RuntimeRequestErrorDetail(BaseModel):
    code: str
    message: str | None = None


class RuntimeRequestErrorResponse(BaseModel):
    """/handle converts framework validation failures too, so 422 always has this shape."""

    detail: RuntimeRequestErrorDetail


class ActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Literal["web", "cli", "api", "mock"]
    session_id: str
    action: UserAction


class ProjectedActionResult(RootModel[dict[str, Any]]):
    """Runtime result after CapabilitySpec.output_schema projection."""

    model_config = ConfigDict(
        json_schema_extra={
            "additionalProperties": {},
            "description": (
                "Dynamic business result after app.runtime.response_projection."
                "project_response_data applies CapabilitySpec.output_schema; this "
                "OpenAPI shape is not an exposure allowlist."
            ),
        }
    )


class ActionResponseData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_outcome: UserActionOutcome
    result: ProjectedActionResult | None


class ActionResponseEnvelope(ResponseEnvelope):
    """ResponseEnvelope specialization for structured user actions."""

    data: Annotated[
        Any,
        ValidateAs(ActionResponseData, lambda value: value),
    ]


def _failed_action_response(envelope: ResponseEnvelope) -> ActionResponseEnvelope:
    fields = envelope.model_dump()
    fields.update(
        {
            "status": "failed",
            "message": (
                "操作响应未通过安全校验，无法确认本次操作结果。请先核对业务状态，避免重复提交。"
            ),
            "fallback_text": (
                "Action response validation failed; verify the business state and "
                "do not submit again until the result is known."
            ),
            "ui": UIComponent(component_type="none", action="none"),
            "data": {
                "action_outcome": "action_gate_unavailable",
                "result": None,
            },
            "trace_summary": None,
        }
    )
    return ActionResponseEnvelope.model_validate(fields)


def _session_not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"code": "session_not_found", "message": "Session was not found."},
        headers=_PRIVATE_HEADERS,
    )


def _history_unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={
            "code": "chat_history_unavailable",
            "message": "Conversation history is unavailable.",
        },
        headers=_PRIVATE_HEADERS,
    )


def _bind_session(
    *,
    principal: Principal,
    requested_session_id: str,
    session_binder: Callable[[Principal, str], str] | None,
) -> str:
    if session_binder is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "authentication_required",
                "message": "Valid authentication is required.",
            },
            headers={"WWW-Authenticate": "Session"},
        )
    try:
        session_id = session_binder(principal, requested_session_id)
    except SessionBindingError:
        raise _session_not_found() from None
    return session_id


def _require_runtime(runtime: RuntimePort | None) -> RuntimePort:
    if runtime is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "runtime_unavailable",
                "message": "Runtime provider is not configured.",
            },
        )
    return runtime


def _attachment_error(code: str) -> HTTPException:
    return HTTPException(
        422,
        {"code": code, "message": _ATTACHMENT_MESSAGES[code]},
        headers=_PRIVATE_HEADERS,
    )


def _session_busy() -> HTTPException:
    return HTTPException(409, {"code": "runtime_session_busy"}, headers=_PRIVATE_HEADERS)


async def _drive_request(
    work: Coroutine[Any, Any, ResponseEnvelope], progress: ChatRequestProgressPort | None,
) -> ResponseEnvelope | None:
    if progress is None:
        try:
            return await work
        except ChatReadCancelled:
            return None
    runtime = asyncio.create_task(work)
    watcher = asyncio.create_task(progress.wait_cancelled())
    try:
        done, _ = await asyncio.wait({runtime, watcher}, return_when=asyncio.FIRST_COMPLETED)
        return None if watcher in done else runtime.result()
    except ChatReadCancelled:
        return None
    finally:
        watcher.cancel()
        if not runtime.done():
            runtime.cancel()
        await asyncio.gather(runtime, watcher, return_exceptions=True)


def _cancelled(session_id: str, consumed_ref: str | None = None) -> ResponseEnvelope:
    text = "本轮查询已取消。"
    return ResponseEnvelope(
        response_id=str(uuid4()), task_id=str(uuid4()), session_id=session_id,
        status="cancelled", message=text, fallback_text=text, trace_id=str(uuid4()),
        ui=UIComponent(component_type="none"),
        data={"invalidated_source_action_ref": consumed_ref} if consumed_ref is not None else None,
    )


def _page_notice(session_id: str, *, ambiguous: bool) -> ResponseEnvelope:
    text = (
        "有多个来源可以续查，请从对应结果卡片选择继续查询下一页。" if ambiguous else
        "当前没有可通过文字继续的来源，请从结果卡片续查或重新发起查询。"
    )
    return ResponseEnvelope(
        response_id=str(uuid4()), task_id=str(uuid4()), session_id=session_id,
        status="completed" if ambiguous else "blocked", message=text, fallback_text=text,
        trace_id=str(uuid4()), ui=UIComponent(component_type="none"),
        data=MultiSourceResult(
            completion="none", branches=[], retention="temporary",
            clarification=SourceClarification(question=text),
        ).model_dump(mode="json") if ambiguous else None,
    )


def _source_paging(
    projected: MultiSourceResult | None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if projected is None:
        return (), ()
    references = tuple(
        action.reference for branch in projected.branches for action in branch.actions
        if action.reference is not None and action.kind in {"next_page", "u8_verify"}
    )
    settled = tuple(dict.fromkeys(
        source for branch in projected.branches
        if branch.status in {"completed", "stale"} and branch.coverage is not None
        if (source := continuation_source(branch.capability_id or "")) is not None
    ))
    return references, settled


def _temporary_turn(
    request: ChatReadRequest | None, result: ResponseEnvelope, sources: MultiSourceResult | None,
) -> bool:
    if (request is not None and request.temporary) or (result.data or {}).get("temporary_turn"):
        return True
    return sources is not None and (
        sources.retention == "temporary" or sources.clarification is not None
        or any(
            branch.retention == "temporary"
            or (branch.capability_id is not None
                and source_retention(branch.capability_id) == "temporary")
            for branch in sources.branches
        )
    )


def _readonly_denied() -> HTTPException:
    return HTTPException(403, {"code": "hard_readonly_experiment"}, headers=_PRIVATE_HEADERS)


def make_router(
    runtime: RuntimePort | None,
    require_principal: PrincipalDependency,
    session_binder: Callable[[Principal, str], str] | None,
    *,
    browser_chat: BrowserChatPort | None = None,
    im_context: IMContextPort | None = None,
    chat_attachments: FileArtifactService | None = None,
    chat_history: ConversationHistoryPort | None = None,
    session_revocations: SessionRevocationStorePort | None = None,
    chat_progress: ChatProgressStorePort | None = None,
    chat_continuations: SourceContinuationPort | None = None,
    desk_memos: DeskMemoStorePort | None = None,
    user_skills: UserSkillService | None = None,
    sheet_workbench: SheetWorkbench | None = None,
    decision_engine: Literal["legacy_sqa", "v2"] = "legacy_sqa",
    hard_readonly_experiment: bool = False,
    dedicated_probe: Callable[[Principal, str, str], Awaitable[bool]] | None = None,
) -> APIRouter:
    router = APIRouter()
    handle_router = APIRouter(route_class=_PrivateHandleRoute)

    async def require_active_history(
        owner: UserSkillOwner, session_id: str
    ) -> ConversationHistoryPort:
        if chat_history is None:
            raise _history_unavailable()
        try:
            deleted = await chat_history.is_deleted(owner, session_id)
        except ConversationHistoryError:
            raise _history_unavailable() from None
        if deleted:
            raise _session_not_found()
        return chat_history

    def progress_session(
        principal: Principal, requested_session: str, client_request_id: str,
    ) -> tuple[ChatReadRequest, ChatRequestProgressPort]:
        if chat_progress is None or session_revocations is None:
            raise HTTPException(503, {"code": "chat_progress_unavailable"})
        if _PROGRESS_ID.fullmatch(client_request_id) is None:
            raise HTTPException(422, {"code": "runtime_request_input_invalid"})
        login = authenticated_session.get()
        if login is None or login.principal != principal:
            raise HTTPException(401, {"code": "chat_session_invalid"})
        bound = _bind_session(
            principal=principal,
            requested_session_id=requested_session,
            session_binder=session_binder,
        )
        return (
            ChatReadRequest(login, bound, session_revocations),
            chat_progress.session(login, bound, client_request_id),
        )

    @handle_router.get("/progress/{client_request_id}", response_class=StreamingResponse)
    async def progress_events(
        client_request_id: str,
        session_id: Annotated[str, Query(min_length=1, max_length=96)],
        principal: Principal = Depends(require_principal),
        last_event_id: Annotated[int, Header(alias="Last-Event-ID", ge=0)] = 0,
    ) -> StreamingResponse:
        scope, stream = progress_session(principal, session_id, client_request_id)
        return StreamingResponse(
            stream.events(scope, last_event_id),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", **_PRIVATE_HEADERS},
        )

    @handle_router.post("/progress/{client_request_id}/cancel", status_code=204)
    async def cancel_progress(
        client_request_id: str,
        session_id: Annotated[str, Query(min_length=1, max_length=96)],
        principal: Principal = Depends(require_principal),
    ) -> Response:
        _, stream = progress_session(principal, session_id, client_request_id)
        state = await stream.cancel()
        if state != "cancelled":
            raise HTTPException(
                {"missing": 404, "unavailable": 503}.get(state, 409),
                {"code": "chat_progress_not_cancellable"},
            )
        return Response(status_code=204)

    @handle_router.post(
        "/handle",
        response_model=ResponseEnvelope,
        responses={
            404: {"model": RuntimeRequestErrorResponse},
            422: {"model": RuntimeRequestErrorResponse},
            503: {"model": RuntimeRequestErrorResponse},
        },
    )
    async def handle(
        body: HandleRequest,
        response: Response,
        principal: Principal = Depends(require_principal),
    ) -> ResponseEnvelope:
        try:
            parse_im_broadcast_capabilities(body.client_capabilities)
        except ValueError:
            raise HTTPException(422, {"code": "adapter_payload_invalid"}) from None
        if body.user_skill_ref is not None and (
            body.channel != "web" or body.source_refs or body.attachment_ids
            or body.d_form_collection is not None
            or body.client_capabilities.get("browser_async_v1") is True
        ):
            # Before every other route: an explicit flow never mixes with these.
            raise HTTPException(
                422,
                {"code": "user_skill_ref_not_allowed",
                 "message": "指定功能时不能同时使用附件、表单续填或浏览器技能。"},
                headers=_PRIVATE_HEADERS,
            )
        if body.source_refs and (
            body.channel != "web" or body.d_form_collection is not None
            or body.client_capabilities
        ):
            raise HTTPException(422, {"code": "im_source_combination_invalid"})
        if body.attachment_ids and (
            body.source_refs
            or body.d_form_collection is not None
            or body.client_capabilities.get("browser_async_v1") is True
        ):
            raise _attachment_error("chat_attachment_unsupported")
        browser_async = body.client_capabilities.get("browser_async_v1") is True
        ordinary_web = (
            body.channel == "web" and not body.source_refs and body.user_skill_ref is None
            and body.d_form_collection is None and not browser_async
        )
        if body.desk_context is not None and (not ordinary_web or body.attachment_ids):
            raise HTTPException(422, {"code": "desk_context_combination_invalid"})
        if body.source_action_ref is not None and (
            not ordinary_web or body.attachment_ids or body.desk_context is not None
        ):
            raise HTTPException(422, {"code": "source_reference_combination_invalid"})
        if browser_async and body.d_form_collection is not None:
            raise HTTPException(422, {"code": "collection_not_found"})
        session_id = _bind_session(
            principal=principal,
            requested_session_id=body.session_id,
            session_binder=session_binder,
        )
        owner = UserSkillOwner(
            tenant_id=principal.org_ctx.tenant_id, ai_user_id=principal.ai_user_id
        )
        history = await require_active_history(owner, session_id)
        login = authenticated_session.get()
        trusted_web = (
            ordinary_web and login is not None and login.principal == principal
            and session_revocations is not None
        )
        text_page = (
            ordinary_web and body.source_action_ref is None and not body.attachment_ids
            and body.desk_context is None
            and _TEXT_SOURCE_PAGE.fullmatch(body.message.strip()) is not None
        )
        continuation = body.source_action_ref is not None or text_page
        file_owner = FileArtifactOwner(owner.tenant_id, owner.ai_user_id)
        session_key = (owner.tenant_id, owner.ai_user_id, session_id)
        # These probes never claim a slot, refresh state or prepare the workbook.
        degraded = False
        try:
            incompatible = (
                not trusted_web or bool(body.attachment_ids)
                or (dedicated_probe is not None
                    and await dedicated_probe(principal, session_id, body.message))
                or (user_skills is not None
                    and await user_skills.sessions.has_pending_takeover(session_key))
            )
            if not incompatible and sheet_workbench is not None:
                incompatible = await sheet_workbench.has_active_workbook(file_owner, session_id)
        except WorkbenchUnavailable:
            _HISTORY_LOG.warning("chat_policy.probe workbook_unavailable read_only=true")
            degraded = True
        except UserSkillError as error:
            _HISTORY_LOG.warning("chat_policy.probe error=%s", type(error).__name__)
            raise HTTPException(503, {"code": "chat_policy_unavailable"}) from None
        policy = TurnExecutionPolicy(
            lane="dedicated_lane" if incompatible or continuation else "ordinary_web",
            decision_engine=decision_engine,
            hard_readonly_experiment=hard_readonly_experiment,
        )
        if policy.hard_readonly_experiment and incompatible:
            raise _readonly_denied()
        if browser_async:
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
            if browser_chat is None:
                raise HTTPException(
                    status_code=503,
                    detail={"code": "browser_runtime_unavailable"},
                    headers={"Cache-Control": "no-store"},
                )
            selected_skill = body.client_capabilities.get(
                "browser_skill_id",
                browser_chat.skill_id,
            )
            selector = getattr(browser_chat, "can_select_skill", None)
            if type(selected_skill) is not str or (
                selected_skill != browser_chat.skill_id
                and (not callable(selector) or selector(selected_skill) is not True)
            ):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "browser_skill_not_configured"},
                    headers={"Cache-Control": "no-store"},
                )
            if body.client_request_id is None:
                raise BrowserChatError("browser_request_id_required", http_status=422)
            return await browser_chat.start(
                channel=body.channel,
                principal=principal,
                bound_session=session_id,
                message=body.message,
                client_capabilities=body.client_capabilities,
                client_request_id=body.client_request_id,
                skill_id=selected_skill,
            )
        bound_runtime = _require_runtime(runtime)
        attachments: tuple[ChatAttachmentDescriptor, ...] = ()
        if body.attachment_ids:
            if chat_attachments is None:
                raise _attachment_error("chat_attachment_unsupported")
            try:
                # Row 1 headers (read by the isolated child) let the model map columns.
                attachments = await chat_attachments.resolve_chat_attachments(
                    principal, session_id, body.attachment_ids, with_headers=True
                )
            except ChatAttachmentError as error:
                raise _attachment_error(error.code) from None
        scope = None
        if browser_chat is not None and body.client_request_id is not None and not body.source_refs:
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
            captured = authenticated_session.get()
            if captured is None or captured.principal != principal:
                raise HTTPException(status_code=403, detail={"code": "policy_denied"})
            try:
                scope = BrowserRequestScope(captured, session_id, body.client_request_id)
            except ValueError:
                raise HTTPException(
                    status_code=422, detail={"code": "adapter_payload_invalid"}
                ) from None
        token = browser_request_scope.set(scope)
        collection_token = d_form_collection_reference.set(body.d_form_collection)
        # Read only by the AgentScope runtime's confirmation receipts.
        request_id_token = chat_client_request_id.set(body.client_request_id)
        source_token = im_source_context.set(None)
        attachment_token = chat_attachment_context.set(attachments)
        skill_ref_token = user_skill_ref_reference.set(
            None if body.user_skill_ref is None else ExplicitUserSkill(
                str(body.user_skill_ref.skill_id), body.user_skill_ref.name,
            )
        )
        progress = None
        read_scope = None
        if (
            (ordinary_web or body.user_skill_ref is not None)
            and login is not None
            and login.principal == principal
            and session_revocations is not None
        ):
            version: Literal[1, 2] = (
                2 if body.client_capabilities.get("chat_progress_v2") is True else 1
            )
            if (
                chat_progress is not None and body.client_request_id is not None
                and ordinary_web
                and (version == 2 or body.client_capabilities.get("chat_progress_v1") is True)
                and _PROGRESS_ID.fullmatch(body.client_request_id) is not None
            ):
                progress = chat_progress.session(
                    login, session_id, body.client_request_id, version=version,
                )
            restricted_card = body.desk_context is not None and (
                body.desk_context.card_id == "zhyw_search"
            )
            read_scope = ChatReadRequest(
                login, session_id, session_revocations, card_context=body.desk_context,
                policy=policy, progress=progress, progress_version=version,
                continuations=chat_continuations, temporary=restricted_card,
                record_blocked=restricted_card or policy.hard_readonly_experiment,
            )
        read_scope_token = chat_read_request.set(read_scope)
        delivery = TurnDelivery(degraded=degraded)
        delivery_token = turn_delivery.set(delivery)
        terminal_attempted = False
        try:
            if body.desk_context is not None and body.desk_context.memo_id is not None:
                if read_scope is None or desk_memos is None:
                    raise HTTPException(503, {"code": "desk_memo_unavailable"})
                if not await read_scope.active():
                    raise HTTPException(401, {"code": "chat_session_invalid"})
                try:
                    memos = await desk_memos.list_memos(principal)
                except DeskMemoStoreError:
                    raise HTTPException(503, {"code": "desk_memo_unavailable"}) from None
                if not await read_scope.active():
                    raise HTTPException(401, {"code": "chat_session_invalid"})
                memo_id = body.desk_context.memo_id
                selected = next((memo for memo in memos if memo.id == memo_id), None)
                if selected is None:
                    raise HTTPException(404, {"code": "desk_memo_not_found"})
                read_scope.selected_memo = selected
                read_scope.temporary = True
                read_scope.record_blocked = True
            action_ref = body.source_action_ref
            page_notice = None
            if text_page:
                if read_scope is None or chat_continuations is None:
                    raise HTTPException(503, {"code": "source_reference_unavailable"})
                if not await read_scope.active():
                    raise HTTPException(401, {"code": "chat_session_invalid"})
                read_scope.record_blocked = True
                choices = await chat_continuations.available_pages(read_scope.login, session_id)
                if len(choices) == 1:
                    action_ref = choices[0]
                else:
                    read_scope.temporary = True
                    page_notice = _page_notice(session_id, ambiguous=len(choices) > 1)
            if action_ref is not None:
                if read_scope is None or chat_continuations is None:
                    raise HTTPException(503, {"code": "source_reference_unavailable"})
                if not await read_scope.active():
                    raise HTTPException(401, {"code": "chat_session_invalid"})
                read_scope.record_blocked = True
                read_scope.continuation_reference = action_ref
            if body.source_refs:
                if im_context is None:
                    raise IMContextError("im_not_enabled", 503)
                source = await im_context.revalidate(principal, session_id, tuple(body.source_refs))
                im_source_context.set(source)
            result: ResponseEnvelope | None
            if progress is not None:
                await progress.start()
                if not progress.started:
                    if incompatible or continuation or read_scope is None:
                        raise HTTPException(503, {"code": "chat_progress_unavailable"})
                    # No terminal proof is possible. Keep only safe reads, and
                    # never let the runtime retry start or issue a write.
                    delivery.degraded = True
                    progress = read_scope.progress = None
                # Dedicated handlers may consume an existing confirmation immediately.
                elif incompatible and not await progress.seal():
                    page_notice = _cancelled(session_id)
            if delivery.degraded and read_scope is not None:
                read_scope.record_blocked = True
            if page_notice is not None:
                result = page_notice
            else:
                result = await _drive_request(
                    bound_runtime.handle_user_message(
                        channel=body.channel, principal=principal, session_id=session_id,
                        message=body.message, client_capabilities=body.client_capabilities,
                    ),
                    progress,
                )
            if read_scope is not None and not await read_scope.active():
                raise HTTPException(401, {"code": "chat_session_invalid"})
            consumed_ref = read_scope.consumed_continuation_reference if read_scope else None
            if result is None:
                result = _cancelled(session_id, consumed_ref)
            if body.source_refs:
                assert im_context is not None
                await im_context.revalidate(principal, session_id, tuple(body.source_refs))
                return result
            sources = (
                MultiSourceResult.model_validate(result.data)
                if result.data and result.data.get("kind") == "multi_source_result" else None
            )
            if progress is not None:
                terminal_attempted = True
                terminal = await progress.transition_and_emit_terminal(status=result.status)
                if terminal == "cancelled":
                    return _cancelled(session_id, consumed_ref)
                if terminal in {"unavailable", "missing"} and policy.lane == "ordinary_web":
                    # Deliver the checked response, but do not commit pending writes
                    # without a terminal decision on the cancellation race.
                    _HISTORY_LOG.warning("chat_progress stage=terminal status=%s", terminal)
                    delivery.degraded = True
                elif terminal != "finished":
                    raise HTTPException(503, {"code": "chat_progress_unavailable"})
            if body.channel != "web" or result.status == "cancelled":
                return result
            temporary = _temporary_turn(read_scope, result, sources)
            if delivery.degraded:
                # Only a fixed, summary-free boundary may survive loss of terminal proof.
                if result.status not in {"blocked", "failed"} and not temporary:
                    return result
            elif read_scope is not None and chat_continuations is not None:
                references, settled = _source_paging(sources)
                await chat_continuations.publish(
                    read_scope.login, session_id, references, settled_sources=settled,
                    started_at=read_scope.started_at.timestamp(),
                )
            if not delivery.degraded and result.status not in {"completed", "blocked", "failed"}:
                return result
            completed = result.status == "completed"
            retain = completed and not temporary and not delivery.degraded
            if read_scope is not None and not await read_scope.active():
                raise HTTPException(401, {"code": "chat_session_invalid"})
            if retain and read_scope is not None and not policy.hard_readonly_experiment:
                if delivery.submit_memory is not None:
                    delivery.submit_memory()
                if delivery.pending_writes is not None:
                    calls, snapshots = delivery.pending_writes.take_pending(persist=True)
                    delivery.pending_writes = None
                    read_scope.pending_skill_records.extend(calls)
                    if sheet_workbench is not None:
                        try:
                            for snapshot in snapshots:
                                await sheet_workbench.store.save(file_owner, session_id, snapshot)
                        except WorkbenchUnavailable:
                            _HISTORY_LOG.warning("sheet_snapshot result=unavailable")
                if (
                    user_skills is not None and not read_scope.record_blocked
                    and read_scope.pending_skill_records
                ):
                    try:
                        await user_skills.record_calls(
                            session_key, read_scope.pending_skill_records,
                        )
                    except UserSkillError as exc:
                        _HISTORY_LOG.info("user_skill.record_failed error=%s", type(exc).__name__)
            summary = delivery.matter_summary if retain else None
            if delivery.degraded or not completed or policy.hard_readonly_experiment:
                # The latest assistant row without a summary ends cold restoration.
                # Retain only fixed text, including for protected experimental turns.
                stored_message = "只读查询" if policy.hard_readonly_experiment else "会话请求"
                notice = "本轮未完成。" if not completed else (
                    "受限内容未保存。" if delivery.degraded else "只读查询已完成。"
                )
                stored_result = result.model_copy(update={
                    "message": notice, "fallback_text": notice,
                    "data": None, "trace_summary": None, "ui": UIComponent(component_type="none"),
                })
            else:
                stored_message, stored_result = history_projection(
                    "继续此来源查询" if consumed_ref is not None else body.message,
                    result, temporary=temporary,
                    im_broadcast_turn=read_scope is not None and read_scope.im_broadcast_turn,
                    tijian_context=(
                        (body.desk_context is not None and body.desk_context.card_id == "tj_exam")
                        or (read_scope is not None and read_scope.used_tijian)
                    ),
                )
            try:
                await history.append_turn(
                    owner, session_id, body.client_request_id, stored_message, stored_result,
                    client_session_id=continuable_client_session_id(body.session_id),
                    matter_summary=summary,
                )
            except ConversationHistoryError as error:
                _HISTORY_LOG.warning("chat_history.append result=error code=%s", error)
            return result
        except ChatReadRequestConflict:
            raise HTTPException(409, {"code": "chat_progress_id_already_used"}) from None
        except (
            SourceContinuationStale, SourceContinuationUnavailable, SourceActionUnavailable,
        ) as error:
            if isinstance(error, SourceContinuationStale):
                raise HTTPException(
                    409, {"code": "source_reference_stale"}, headers=_PRIVATE_HEADERS,
                ) from None
            code = (
                "source_action_unavailable" if isinstance(error, SourceActionUnavailable)
                else "source_reference_unavailable"
            )
            raise HTTPException(503, {"code": code}, headers=_PRIVATE_HEADERS) from None
        except IMContextError as error:
            detail = {"code": error.code}
            if error.code == "user_skill_ref_not_allowed":
                detail["message"] = "当前运行模式不支持指定功能，请不写 $ 直接描述要办的事。"
            raise HTTPException(error.http_status, detail, headers=_PRIVATE_HEADERS) from None
        except DFormCollectionError as error:
            raise HTTPException(
                404 if error.code == "collection_not_found" else 409,
                {"code": error.code},
                headers=_PRIVATE_HEADERS,
            ) from None
        except ChatAttachmentError as error:
            raise _attachment_error(error.code) from None
        except RuntimeSessionBusyError:
            raise _session_busy() from None
        finally:
            turn_delivery.reset(delivery_token)
            delivery.grants.clear()
            chat_read_request.reset(read_scope_token)
            user_skill_ref_reference.reset(skill_ref_token)
            chat_attachment_context.reset(attachment_token)
            im_source_context.reset(source_token)
            chat_client_request_id.reset(request_id_token)
            d_form_collection_reference.reset(collection_token)
            browser_request_scope.reset(token)
            if delivery.pending_writes is not None:
                delivery.pending_writes.take_pending(persist=False)
            if read_scope is not None:
                read_scope.pending_skill_records.clear()
            if progress is not None and progress.started and not terminal_attempted:
                await progress.transition_and_emit_terminal(status="failed")

    @router.post("/action", response_model=ActionResponseEnvelope)
    async def handle_action(
        body: ActionRequest,
        principal: Principal = Depends(require_principal),
    ) -> ActionResponseEnvelope:
        session_id = _bind_session(
            principal=principal,
            requested_session_id=body.session_id,
            session_binder=session_binder,
        )
        owner = UserSkillOwner(
            tenant_id=principal.org_ctx.tenant_id, ai_user_id=principal.ai_user_id
        )
        await require_active_history(owner, session_id)
        if hard_readonly_experiment:
            raise _readonly_denied()
        bound_runtime = _require_runtime(runtime)
        try:
            envelope = await bound_runtime.handle_user_action(
                channel=body.channel,
                principal=principal,
                session_id=session_id,
                action=body.action,
            )
        except RuntimeSessionBusyError:
            raise _session_busy() from None
        try:
            return ActionResponseEnvelope.model_validate(envelope.model_dump())
        except ValidationError:
            return _failed_action_response(envelope)

    router.include_router(handle_router)
    return router
