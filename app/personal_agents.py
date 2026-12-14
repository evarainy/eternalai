"""Verify IM requesters and answer from their explicit personal-agent grants."""

from __future__ import annotations

import logging
import re
from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
from typing import cast
from uuid import UUID, uuid4

from app.personal_agent_live_query import (
    LIVE_QUERY_SOURCES,
    has_credential_leak,
    validate_live_query_grant_input,
)
from app.ports.auth import Principal, PrincipalOrgContext
from app.ports.communication import (
    CommunicationDeliveryPort,
    CommunicationInboundPort,
    DeliveryMessage,
    IMAccountBinding,
    InboundEvent,
)
from app.ports.im_context import IMContextError
from app.ports.im_deliveries import DeliveryBinding, DeliveryRecord
from app.ports.personal_agent_runtime import (
    LiveQueryAnswer,
    LiveQueryRequest,
    PersonalAgentRuntimeError,
    PersonalAgentRuntimePort,
    PublishedMaterialRequest,
)
from app.ports.personal_agents import (
    REFUSAL_TEXT,
    AgentRecordView,
    AnswerMode,
    AuthorizedMaterial,
    GrantLiveQuery,
    InboxContext,
    OwnerSourceBindingPort,
    PersonalAgent,
    PersonalAgentError,
    PersonalAgentStorePort,
    QueryGrantView,
    QuerySourceCatalogPort,
    QuerySourceView,
    ReceiveResult,
)
from app.ports.request_context import RequestOrgContext

_LOGGER = logging.getLogger("uvicorn.error.personal_agents")
_BJ_TZ = timezone(timedelta(hours=8))
_MD_ESCAPE_RE = re.compile(r"([\\*_`\[\]])")
_OWNER_MSG_MAX_LEN = 9800
_QUESTION_SUFFIX = "…（完整提问请在个人助手「代答记录」查看）"
_REPLY_SUFFIX = "…（完整回复请在个人助手「代答记录」查看）"


def _escape_markdown(text: str) -> str:
    return _MD_ESCAPE_RE.sub(r"\\\1", text)


def _quote_block(raw: str) -> str:
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    longest = max((len(match.group(0)) for match in re.finditer(r"`+", normalized)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}quote\n{normalized}\n{fence}"


def _format_owner_time(value: datetime) -> str:
    current = value.astimezone(_BJ_TZ) if value.tzinfo is not None else value
    return current.strftime("%Y年%m月%d日 %H:%M")


def _truncate_with_suffix(value: str, limit: int, suffix: str) -> str:
    if len(value) <= limit:
        return value
    if limit <= len(suffix):
        return suffix[:max(0, limit)]
    return value[: limit - len(suffix)] + suffix


def _format_owner_record(
    *, source_label: str, actor: str, agent_name: str, reply_time: str,
    question: str, reply: str,
) -> str:
    header = f"**聊天记录**（2 条，来自「{_escape_markdown(source_label)}」）"
    ask_heading = f"**{_escape_markdown(actor)}**"
    reply_heading = f"**{_escape_markdown(agent_name)}** {reply_time}"

    def render(q: str, r: str) -> str:
        return (
            f"{header}\n\n"
            f"{ask_heading}\n{_quote_block(q)}\n\n"
            f"{reply_heading}\n{_quote_block(r)}"
        )

    q = question[:1500] + _QUESTION_SUFFIX if len(question) > 1500 else question
    r = reply[:7000] + _REPLY_SUFFIX if len(reply) > 7000 else reply
    text = render(q, r)
    while len(text) > _OWNER_MSG_MAX_LEN:
        overflow = len(text) - _OWNER_MSG_MAX_LEN
        if len(r) > len(_REPLY_SUFFIX):
            r = _truncate_with_suffix(
                r, max(len(_REPLY_SUFFIX), len(r) - overflow), _REPLY_SUFFIX,
            )
        elif len(q) > len(_QUESTION_SUFFIX):
            q = _truncate_with_suffix(
                q, max(len(_QUESTION_SUFFIX), len(q) - overflow), _QUESTION_SUFFIX,
            )
        else:
            break
        next_text = render(q, r)
        if len(next_text) >= len(text):
            break
        text = next_text
    return text


def _strip_delivery_footer(content: str, delivery_id: UUID) -> str:
    return content.removesuffix(f"\n\n投递编号：{delivery_id}")


def _safe_text(value: str | None) -> str | None:
    if value is not None and has_credential_leak(value):
        return "[内容包含凭据信息，未予展示]"
    return value


def _reader_binding(binding: DeliveryBinding) -> IMAccountBinding:
    return IMAccountBinding(**{
        item.name: getattr(binding, item.name) for item in fields(IMAccountBinding)
    })


def _live_reply(
    context: InboxContext, answer: LiveQueryAnswer, material: AuthorizedMaterial | None,
) -> str:
    scope = []
    if answer.used_source_systems:
        stale = set(answer.stale_source_systems)
        live_sources = (
            answer.live_source_systems
            if answer.live_source_systems is not None
            else tuple(item for item in answer.used_source_systems if item not in stale)
        )
        live_names = [LIVE_QUERY_SOURCES[item].name for item in live_sources]
        stale_names = [
            LIVE_QUERY_SOURCES[item].name
            for item in answer.used_source_systems
            if item in stale
        ]
        if live_names:
            scope.append(f"实时查询（{'、'.join(live_names)}）")
        if stale_names:
            scope.append(f"历史缓存（{'、'.join(stale_names)}）")
    if answer.used_material:
        scope.append("发布资料")
    basis = f"根据{'和'.join(scope)}" if scope else ""
    parts = [f"AI {basis}代{context.execution_agent.display_name}答复，未经本人核实。", answer.text]
    if answer.used_material and material is not None:
        document = material.material
        parts.append(
            f"资料：{document.title} · v{document.version}\nSHA256：{document.content_sha256}"
        )
    if answer.partial_note:
        parts.append(answer.partial_note)
    return "\n\n".join(parts)


class PersonalAgentService:
    def __init__(
        self, store: PersonalAgentStorePort, inbound: CommunicationInboundPort,
        sender: CommunicationDeliveryPort, runtime: PersonalAgentRuntimePort | None = None, *,
        query_catalog: QuerySourceCatalogPort | None = None,
        owner_bindings: OwnerSourceBindingPort | None = None,
    ) -> None:
        self.store = store
        self._inbound = inbound
        self._sender = sender
        self._runtime = runtime
        self._query_catalog = query_catalog
        self._owner_bindings = owner_bindings

    async def query_sources(self, principal: Principal, agent_id: UUID) -> list[QuerySourceView]:
        await self.store.owned_agent(principal, agent_id)
        if self._query_catalog is None:
            raise PersonalAgentError("personal_agent_query_sources_unavailable", 503)
        return await self._query_catalog.list_sources(principal)

    async def query_grants(self, principal: Principal, agent_id: UUID) -> list[QueryGrantView]:
        return await self.store.list_query_grants(principal, agent_id)

    async def grant_live_query(
        self, principal: Principal, agent_id: UUID, request: GrantLiveQuery,
    ) -> QueryGrantView:
        await self.store.owned_agent(principal, agent_id)
        if self._owner_bindings is None:
            raise PersonalAgentError("personal_agent_query_sources_unavailable", 503)
        capabilities, constraints = validate_live_query_grant_input(
            request.source_system, request.allowed_capabilities, request.scope_constraints,
        )
        binding = await self._owner_bindings.resolve_owner_binding_for_grant(
            principal, request.source_system,
        )
        return await self.store.grant_live_query(principal, agent_id, request.model_copy(update={
            "allowed_capabilities": capabilities, "scope_constraints": constraints,
        }), binding)

    async def revoke_query_grant(
        self, principal: Principal, agent_id: UUID, grant_id: UUID,
    ) -> QueryGrantView:
        return await self.store.revoke_query_grant(principal, agent_id, grant_id)

    async def records(
        self, principal: Principal, agent_id: UUID, *,
        requester_ai_user_id: str | None = None, exclude_owner_self: bool = False,
        before_received_at: datetime | None = None, before_inbox_id: UUID | None = None,
        limit: int = 50,
    ) -> tuple[list[AgentRecordView], bool]:
        bot_id, rows, has_more = await self.store.records(
            principal, agent_id, requester_ai_user_id=requester_ai_user_id,
            exclude_owner_self=exclude_owner_self, before_received_at=before_received_at,
            before_inbox_id=before_inbox_id, limit=limit,
        )
        if not rows:
            return [], has_more
        questions = await self._inbound.read_bot_messages(
            bot_id=bot_id, events=[row.inbound_event for row in rows],
        )
        views = []
        for row in rows:
            event = row.inbound_event
            question = questions.get((event.source_message_id, event.payload_fingerprint))
            reply = None
            if (row.delivery_state != "cancelled" and row.raw_card_content is not None
                    and row.delivery_id is not None):
                reply = _strip_delivery_footer(row.raw_card_content, row.delivery_id)
            views.append(AgentRecordView(
                inbox_id=row.inbox_id, requester_ai_user_id=row.requester_ai_user_id,
                requester_display_name=row.requester_display_name,
                requester_department_name=row.requester_department_name,
                requester_im_user_id=row.requester_im_user_id,
                requester_binding_changed=row.requester_binding_changed,
                is_owner_self=row.is_owner_self, conversation_kind=event.conversation_kind,
                trigger_kind=event.trigger_kind,
                delegated_from_agent_display_name=row.delegated_from_agent_display_name,
                state=row.state, answer_mode=row.answer_mode, result_code=row.result_code,
                received_at=row.received_at, updated_at=row.updated_at,
                question_text=_safe_text(question), reply_text=_safe_text(reply),
                delivery_state=row.delivery_state,
            ))
        return views, has_more

    async def receive(self, agent_id: UUID, payload: dict[str, object]) -> ReceiveResult:
        agent = await self.store.agent(agent_id)
        authenticated = self._inbound.authenticate_callback(
            target_bot_id=agent.bot_user_id, payload=payload,
        )
        event = authenticated.event
        existing = await self.store.existing(agent, event)
        if existing is not None:
            return existing
        delegate_agent_id = None
        if (event.conversation_kind == "group" and event.trigger_kind == "mention"
                and "委托" in authenticated.text):
            actor = await self.store.inbound_actor(agent, event)
            if actor is None:
                return ReceiveResult(None, "actor_unavailable")
            agents = await self._delegation(actor, event)
            if agents is not None:
                source, target = agents
                await self._inbound.reread_trigger(
                    _reader_binding(actor), event,
                    delegate_bot_id=(target if agent.agent_id == source.agent_id
                                     else source).bot_user_id,
                )
                if agent.agent_id != source.agent_id:
                    _LOGGER.info(
                        "personal_agent_delegation source_agent_id=%s target_agent_id=%s "
                        "actor=%s result_code=not_delegation_source stage=receive",
                        source.agent_id, target.agent_id, actor.ai_user_id,
                    )
                    return ReceiveResult(None, "not_delegation_source")
                delegate_agent_id = target.agent_id
        result = await self.store.accept(agent_id, event, delegate_agent_id=delegate_agent_id)
        _LOGGER.info(
            "personal_agent_received inbox_id=%s source_agent_id=%s target_agent_id=%s "
            "result_code=%s stage=receive",
            result.inbox_id, agent_id, delegate_agent_id, result.result_code,
        )
        return result

    async def _delegation(
        self, actor: DeliveryBinding, event: InboundEvent,
    ) -> tuple[PersonalAgent, PersonalAgent] | None:
        bot_ids = await self._inbound.delegation_mentions(_reader_binding(actor), event)
        if bot_ids is None:
            return None
        return await self.store.delegation_agents(actor, bot_ids)

    def _refusal(self, context: InboxContext, delivery_id: UUID) -> DeliveryMessage:
        return self._sender.prepare_agent_reply(
            delivery_id=delivery_id, sender_bot_id=context.execution_agent.bot_user_id,
            recipient_im_user_id=context.actor.im_user_id, text=REFUSAL_TEXT,
        )

    async def _question(self, context: InboxContext) -> str:
        if context.delegation is None:
            verified = await self._inbound.reread_trigger(
                _reader_binding(context.actor), context.event,
            )
            await self._inbound.check_identity(_reader_binding(context.owner))
        else:
            agents = await self._delegation(context.actor, context.event)
            if (agents is None or agents[0].agent_id != context.agent.agent_id
                    or agents[1].agent_id != context.execution_agent.agent_id):
                raise IMContextError("im_source_changed")
            verified = await self._inbound.reread_trigger(
                _reader_binding(context.actor), context.event,
                delegate_bot_id=context.execution_agent.bot_user_id,
            )
            await self._inbound.check_identity(_reader_binding(context.execution_owner))
        return verified.question

    async def answer(self, inbox_id: UUID) -> None:
        try:
            context = await self.store.claim_inbox(inbox_id)
            if context is None:
                return
            if context.delegation is not None:
                _LOGGER.info(
                    "personal_agent_delegation inbox_id=%s source_agent_id=%s "
                    "target_agent_id=%s actor=%s stage=source_reread",
                    inbox_id, context.agent.agent_id, context.execution_agent.agent_id,
                    context.actor.ai_user_id,
                )
            question = await self._question(context)
            if context.event.conversation_kind == "group":
                status_id = uuid4()
                status = self._sender.prepare_group_status(
                    delivery_id=status_id, sender_bot_id=context.agent.bot_user_id,
                    conversation_ref=context.event.conversation_ref,
                    delegate_display_name=(context.execution_agent.display_name
                                           if context.delegation is not None else None),
                )
                await self.store.enqueue_status(context, status_id, status)
            authorized = await self.store.material(context)
            query_grants = (
                await self.store.authorized_query_grants(context)
                if context.query_grant_ids and context.delegation is None else ()
            )
            delivery_id = uuid4()
            text = ""
            code = "authorization_unavailable"
            used_material = None
            used_queries: tuple[UUID, ...] = ()
            answer_mode: AnswerMode | None = None
            if query_grants:
                if self._runtime is None:
                    raise PersonalAgentError("personal_agent_runtime_unavailable", 503)
                live = await self._runtime.answer_live_query(LiveQueryRequest(
                    context, question, query_grants, authorized_material=authorized,
                ))
                text = _live_reply(context, live, authorized) if live.text else ""
                used_material = authorized.grant_id if live.used_material and authorized else None
                used_queries = live.used_query_grant_ids
                if live.result_code in {"answered", "partial_answer"}:
                    if live.used_source_systems:
                        answer_mode = "hybrid" if used_material is not None else "live_query"
                    elif used_material is not None:
                        answer_mode = "material"
                code = live.result_code
            elif authorized is not None:
                if self._runtime is None:
                    raise PersonalAgentError("personal_agent_runtime_unavailable", 503)
                material = authorized.material
                actor = context.actor
                principal = Principal(
                    ai_user_id=actor.ai_user_id, display_name=actor.ai_user_id, roles=(),
                    org_ctx=PrincipalOrgContext(
                        tenant_id=actor.tenant_id, directory_user_id=actor.directory_user_id,
                    ),
                )
                _LOGGER.info(
                    "personal_agent_model inbox_id=%s initiator=%s execution_subject=%s "
                    "target_agent_id=%s grant_id=%s version=%s",
                    inbox_id, actor.ai_user_id, actor.ai_user_id, context.execution_agent.agent_id,
                    authorized.grant_id, material.version,
                )
                result = await self._runtime.answer_published_material(PublishedMaterialRequest(
                    inbox_id=inbox_id, principal=principal,
                    target_agent_id=context.execution_agent.agent_id, grant_id=authorized.grant_id,
                    material_version=material.version,
                    content_sha256=bytes.fromhex(material.content_sha256),
                    question=question, material=material.body,
                    org_context=RequestOrgContext(
                        request_id=str(inbox_id), tenant_id=actor.tenant_id, channel="im",
                    ),
                ))
                text = (
                    f"AI 根据{context.execution_agent.display_name}的发布资料代答，"
                    "未经本人核实。\n\n"
                    f"{result.text}\n\n资料：{material.title} · v{material.version}\n"
                    f"SHA256：{material.content_sha256}"
                )
                used_material = authorized.grant_id
                answer_mode = "material"
                code = result.result_code
            if text and has_credential_leak(text):
                text = "回复包含凭据信息，已停止代答。"
                answer_mode = None
                code = "personal_agent_reply_contains_credential"
            answer = self._sender.prepare_agent_reply(
                delivery_id=delivery_id, sender_bot_id=context.execution_agent.bot_user_id,
                recipient_im_user_id=context.actor.im_user_id, text=text,
            ) if text else None
            await self.store.complete(
                context, delivery_id, answer, self._refusal(context, delivery_id), code,
                used_material_grant_id=used_material, used_query_grant_ids=used_queries,
                answer_mode=answer_mode,
            )
            _LOGGER.info("personal_agent_finished inbox_id=%s", inbox_id)
        except (PersonalAgentError, PersonalAgentRuntimeError, IMContextError) as error:
            await self.store.fail(inbox_id, error.code)
            _LOGGER.info("personal_agent_failed inbox_id=%s code=%s", inbox_id, error.code)

    async def claim_reply(
        self, delivery_id: UUID,
    ) -> tuple[DeliveryRecord, DeliveryMessage] | None:
        context = await self.store.reply_context(delivery_id)
        if context is None:
            return None
        valid = True
        try:
            await self._question(context)
        except IMContextError:
            valid = False
        return await self.store.claim_reply(
            context, delivery_id, source_valid=valid, refusal=self._refusal(context, delivery_id),
        )

    async def notify_owner(self, record: DeliveryRecord) -> None:
        inbox_id = cast(UUID, record.origin_inbox_id)
        try:
            ctx = await self.store.owner_notification(inbox_id, record.delivery_id)
            if ctx is None or ctx.delivery_state == "cancelled":
                return
            inbox = ctx.inbox
            if inbox.actor.binding_id == inbox.execution_owner.binding_id:
                return

            bot_id = inbox.execution_agent.bot_user_id
            event = inbox.event
            questions = await self._inbound.read_bot_messages(bot_id=bot_id, events=(event,))
            question = _safe_text(
                questions.get((event.source_message_id, event.payload_fingerprint))
            )
            question = re.sub(
                r"!?\[[^\[\]\r\n]*\]\(/user_uploads/[^)\r\n]*\)"
                r"|/user_uploads/[^\s<>()\[\]，。；！？、（）]*",
                "（附件链接已省略，请在原消息查看）",
                question if question is not None else "（原提问内容暂不可读取）",
            )
            reply = _safe_text(_strip_delivery_footer(ctx.card_content, record.delivery_id)) or ""
            state = ctx.delivery_state
            if state == "accepted":
                title = {
                    "completed": "助手已回复",
                    "refused": "助手已拒答",
                    "failed": "助手已回复（处理异常说明）",
                }[inbox.state]
            elif state == "unknown":
                title = "助手已尝试回复（送达结果待核实）"
            elif state == "known_rejected":
                title = "助手回复未送达对方"
            else:
                return

            actor = ctx.actor_display_name
            if ctx.actor_department_name:
                actor += f"（{ctx.actor_department_name}）"
            source_parts = [title, actor]
            if ctx.delegated_from_agent_display_name:
                source_parts.append(f"委托自{ctx.delegated_from_agent_display_name}")
            source_label = " · ".join(source_parts)
            reply_time = _format_owner_time(
                ctx.sent_at or record.attempt_started_at or record.created_at,
            )
            text = _format_owner_record(
                source_label=source_label,
                actor=actor,
                agent_name=inbox.execution_agent.display_name,
                reply_time=reply_time,
                question=question,
                reply=reply,
            )
            message = self._sender.prepare_agent_reply(
                delivery_id=record.delivery_id, sender_bot_id=bot_id,
                recipient_im_user_id=inbox.execution_owner.im_user_id, text=text,
            )
            notify_result = await self._sender.send_message_once(
                replace(message, card_content=text)
            )
            if notify_result.state != "accepted":
                _LOGGER.warning(
                    "owner_notification_failed inbox_id=%s delivery_id=%s state=%s code=%s",
                    inbox_id, record.delivery_id, notify_result.state, notify_result.result_code,
                )
        except Exception as error:
            # The private delivery has already finished. Never retry it for a notification.
            _LOGGER.warning(
                "owner_notification_failed inbox_id=%s delivery_id=%s error=%s",
                inbox_id, record.delivery_id, type(error).__name__,
            )

    async def maintain_inbox(self) -> None:
        await self.store.maintain_inbox()
