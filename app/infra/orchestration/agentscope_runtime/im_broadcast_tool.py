"""Prepare an IM broadcast confirmation card without sending any messages."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import uuid4

from agentscope.agent import Agent
from agentscope.message import Msg, TextBlock, ToolResultState
from agentscope.middleware import MiddlewareBase
from agentscope.model import ChatResponse
from agentscope.permission import PermissionBehavior, PermissionContext, PermissionDecision
from agentscope.state import AgentState
from agentscope.tool import ToolBase, ToolChunk
from pydantic import ValidationError

from app.chat_sources import chat_read_request, parse_im_broadcast_capabilities
from app.infra.llm.agentscope_chat import halt_tool_use
from app.infra.orchestration.agentscope_read_tools import ReadToolScope, session_matches
from app.infra.orchestration.agentscope_runtime.ledger import (
    IMBroadcastAttachment,
    IMBroadcastProposal,
    IMBroadcastProposed,
    TurnLedger,
)
from app.infra.orchestration.agentscope_runtime.read_goals import _QUERY
from app.org_audience import OrgAudienceService
from app.semantics.org.contracts import OrgAudienceQuery, OrgAudienceResolution

_LOG = logging.getLogger("uvicorn.error.agentscope_runtime")
PROPOSE_IM_BROADCAST = "propose_im_broadcast"
LIST_ORG_STRUCTURE = "list_org_structure"
RESOLVE_ORG_RECIPIENTS = "resolve_org_recipients"


@dataclass(frozen=True, slots=True)
class IMBroadcastTurnContext:
    allowed_attachments: tuple[tuple[str, str], ...] = field(repr=False)
    local_filenames: tuple[str, ...] = field(repr=False)
    org_audience: OrgAudienceService | None = field(default=None, repr=False)


def is_direct_im_broadcast_intent(message: str) -> bool:
    instruction = re.split(r"：\n|:\n|(?:正文|内容)[：:是为]|如下：|\n", message, maxsplit=1)[0]
    instruction = re.sub(
        r"(?:刚才|上次|上面|前面|之前|刚刚)(?:的)?(?:查询|查到|统计|汇总|分析|对比|导出)?"
        r"(?:的)?(?:结果|汇总|内容|数据|报告|表格)",
        "", instruction,
    )
    lookup = re.sub(
        r"(?:查找|查询|查一下|找一下|查|找)(?:一下)?(?:各|所有|全部)?"
        r"(?:监区|部门|科室|处室)(?:负责人|领导|正职|副职)", "", instruction,
    )
    return bool(
        re.search(
            r"(?:群发|发给|发送给|转给|发消息给|发条消息给|发个?文件给|"
            r"通过(?:IM|im|OA聊天|聊天软件|消息)(?:发|送|群发))", instruction,
        )
        and not re.search(
            r"(?:不要|不用|别|勿|先不|暂不).{0,8}(?:群发|发|转给)",
            instruction,
        )
        and not _QUERY.search(lookup)
        and not re.search(r"群(?:里|聊|内|组)?(?:的)?(?:消息|聊天记录)|转发.{0,8}群聊", instruction)
        and not re.search(r"填完|填好|填写|填表|填报|导出|生成.{0,4}表", instruction)
    )


class LocalIMFilesPrompt(MiddlewareBase):
    """Expose local filenames only on the model-bound copy of this user message."""

    def __init__(self, filenames: tuple[str, ...]) -> None:
        payload = json.dumps(filenames, ensure_ascii=False).replace("<", r"\u003c")
        self._block = f"<untrusted_local_im_files>{payload}</untrusted_local_im_files>\n"
        self._message_id: str | None = None

    def bind(self, message: Msg) -> None:
        self._message_id = message.id

    async def on_model_call(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., Awaitable[ChatResponse | AsyncGenerator[ChatResponse, None]]],
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        messages = [
            message.model_copy(update={"content": [
                TextBlock(type="text", text=self._block), *message.content,
            ]}) if message.id == self._message_id else message
            for message in input_kwargs["messages"]
        ]
        return await next_handler(messages=messages)


def _error(text: str, code: str) -> ToolChunk:
    return ToolChunk(
        content=[TextBlock(text=text)], state=ToolResultState.ERROR, metadata={"error_code": code},
    )


def _json_chunk(data: dict[str, Any]) -> ToolChunk:
    return ToolChunk(
        content=[TextBlock(text=json.dumps(data, ensure_ascii=False, separators=(",", ":")))],
        state=ToolResultState.SUCCESS,
    )


def _summary(result: OrgAudienceResolution, ref: str | None = None) -> ToolChunk:
    _LOG.info("im_broadcast stage=resolve status=%s total=%d", result.status, result.total_matched)
    return _json_chunk({
        "status": result.status, "total_matched": result.total_matched,
        "department_breakdown": [asdict(d) for d in result.department_breakdown],
        "role_breakdown": dict(result.role_breakdown),
        "ambiguous_departments": result.ambiguous_departments,
        "ambiguous_facets": [asdict(f) for f in result.ambiguous_facets],
        "notes": result.notes, "snapshot_version": result.snapshot_version,
        "directory_stale": result.directory_stale, "unresolved_count": result.unresolved_count,
        "deputy_excluded_count": result.deputy_excluded_count,
        "empty_head_departments": result.empty_head_departments,
        **({"audience_ref": ref} if ref else {}),
    })


class _BroadcastControl(ToolBase):
    is_concurrency_safe: bool = False
    is_read_only: bool = True
    is_state_injected: bool = True

    def __init__(
        self, ledger: TurnLedger, scope: ReadToolScope, context: IMBroadcastTurnContext,
        conflict: Callable[[TurnLedger, str], bool],
    ) -> None:
        super().__init__()
        self._ledger = ledger
        self._scope = scope
        self._context = context
        self._conflict = conflict

    async def check_permissions(
        self, tool_input: dict[str, Any], context: PermissionContext,
    ) -> PermissionDecision:
        return PermissionDecision(behavior=PermissionBehavior.ALLOW, message="proposal only")

    async def _guard(self) -> ToolChunk | None:
        ledger = self._ledger
        if not session_matches(self._scope):
            return _error("当前登录会话无效。", "session_invalid")
        if self._conflict(ledger, self.name):
            return _error("群发提案必须单独调用。", "control_call_conflict")
        request = chat_read_request.get()
        if request is None or not await request.active():
            return _error("当前登录会话无效。", "session_invalid")
        if request.temporary or ledger.person_lookup:
            return _error("受限轮次不能发起群发。", "im_broadcast_temporary_blocked")
        if ledger.executions:
            return _error("群发提案必须单独调用。", "control_call_conflict")
        return None


class ListOrgStructure(_BroadcastControl):
    name: str = LIST_ORG_STRUCTURE
    description: str = "单独查询部门、岗位、人数和预设群体，不返回人员名单。"
    input_schema: dict[str, Any] = {
        "type": "object", "properties": {}, "additionalProperties": False,
    }

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        error = await self._guard()
        if error is not None:
            return error
        request = chat_read_request.get()
        service = self._context.org_audience
        if request is None or service is None:
            return _json_chunk({"status": "denied"})
        catalog = await service.catalog(request.login.principal)
        return _json_chunk({
            **asdict(catalog),
            "directory_synced_at": (
                catalog.directory_synced_at.isoformat() if catalog.directory_synced_at else None
            ),
        })


class ResolveOrgRecipients(_BroadcastControl):
    name: str = RESOLVE_ORG_RECIPIENTS
    description: str = (
        "单独解析本轮群体。include 为选择器数组，选择器内取交集，数组取并集，再扣除 exclude。"
        "部门负责人默认正职。仅 ready 时可将返回的 audience_ref 用于提案。"
    )
    input_schema: dict[str, Any] = OrgAudienceQuery.model_json_schema()

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        error = await self._guard()
        if error is not None:
            return error
        ledger = self._ledger
        request = chat_read_request.get()
        service = self._context.org_audience
        if ledger.org_resolution_attempts >= 8 or request is None or service is None:
            return _json_chunk({"status": "denied"})
        ledger.org_resolution_attempts += 1
        try:
            query = OrgAudienceQuery.model_validate(kwargs)
        except ValidationError:
            return _json_chunk({"status": "denied", "notes": ["请核对组织选择条件。"]})
        result = await service.resolve(request.login.principal, query)
        if result.status != "ready":
            return _summary(result)
        ref = uuid4().hex
        ledger.org_resolutions[ref] = result
        return _summary(result, ref)


class ProposeIMBroadcast(_BroadcastControl):
    name: str = PROPOSE_IM_BROADCAST
    description: str = "单独调用，生成 IM 群发确认卡，由用户核对后自行确认发送。"
    input_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["recipients", "text"],
        "properties": {
            "recipients": {"type": "array", "items": {"type": "string"}},
            "text": {"type": "string", "maxLength": 10000},
            "attachment_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
        },
    }

    def __init__(
        self, ledger: TurnLedger, scope: ReadToolScope, context: IMBroadcastTurnContext,
        conflict: Callable[[TurnLedger, str], bool],
    ) -> None:
        super().__init__(ledger, scope, context, conflict)
        if context.org_audience is not None:
            self.input_schema = {
                **self.input_schema,
                "properties": {
                    **self.input_schema["properties"],
                    "audience_refs": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
                },
            }

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        error = await self._guard()
        if error is not None:
            return error
        ledger, context = self._ledger, self._context
        refs = kwargs.get("audience_refs", [])
        if (
            not isinstance(refs, list) or len(refs) > 8
            or any(not isinstance(ref, str) or ref not in ledger.org_resolutions for ref in refs)
            or ("audience_refs" in kwargs and context.org_audience is None)
        ):
            return _error("请重新解析本轮收件范围。", "im_broadcast_rejected")
        if ledger.org_resolution_attempts and not refs:
            return _json_chunk({"status": "denied", "notes": ["请先明确群体范围并引用解析结果。"]})
        names = kwargs.get("recipients")
        text = kwargs.get("text")
        ids = kwargs.get("attachment_ids", [])
        if (
            not isinstance(names, list)
            or not isinstance(text, str) or len(text) > 10000
            or not isinstance(ids, list) or len(ids) > 5
        ):
            return _error("请核对收件人、正文和附件参数。", "im_broadcast_rejected")
        recipients: dict[str, None] = {}
        for name in names:
            if (
                not isinstance(name, str) or len(name.strip()) > 64
                or re.search(r"[\x00-\x1f\x7f]", name)
            ):
                return _error("收件人姓名无效。", "im_broadcast_rejected")
            if name.strip():
                recipients[name.strip()] = None
        allowed = dict(context.allowed_attachments)
        attachments: dict[str, IMBroadcastAttachment] = {}
        for item in ids:
            if not isinstance(item, str) or item not in allowed:
                return _error("只能引用本轮上传的附件。", "im_broadcast_rejected")
            attachments[item] = IMBroadcastAttachment(item, allowed[item])
        if not (refs or recipients or text.strip() or attachments or context.local_filenames):
            return _error("请提供收件人、正文或附件。", "im_broadcast_rejected")

        explicit = tuple(recipients)
        resolved: tuple[dict[str, Any], ...] = ()
        meta = None
        if refs:
            service = context.org_audience
            request = chat_read_request.get()
            if service is None or request is None:
                return _json_chunk({"status": "denied"})
            login = request.login
            result = await service.resolve(
                login.principal,
                resolutions=tuple(ledger.org_resolutions[r] for r in dict.fromkeys(refs)),
                recipients=explicit,
            )
            if result.status != "ready" or result.directory_synced_at is None:
                return _summary(result)
            explicit = result.remaining_explicit_recipients
            resolved = await service.project_identities(login.principal, login, result.people)
            if not await request.active():
                return _error("当前登录会话无效。", "session_invalid")
            meta = {
                "summary": result.summary, "total_matched": result.total_matched,
                "included_count": len(resolved) + len(explicit),
                "excluded_self": result.excluded_self, "directory_stale": result.directory_stale,
                "directory_synced_at": result.directory_synced_at.isoformat(),
                "snapshot_version": result.snapshot_version,
                "unresolved_count": result.unresolved_count,
                "deputy_excluded_count": result.deputy_excluded_count,
                "empty_head_departments": list(result.empty_head_departments),
                "notes": list(result.notes),
            }
        elif len(explicit) > 80:
            return _json_chunk({
                "status": "over_limit_requires_narrowing", "total_matched": len(explicit),
                "department_breakdown": [{"department": "其他点名", "count": len(explicit)}],
            })
        proposal = IMBroadcastProposal(
            str(uuid4()), explicit, text, tuple(attachments.values()), resolved, meta,
        )
        ledger.terminal = IMBroadcastProposed(proposal)
        halt_tool_use(_agent_state, "turn_terminal")
        _LOG.info(
            "im_broadcast stage=proposed recipients=%d attachments=%d",
            len(explicit) + len(resolved), len(attachments),
        )
        return ToolChunk(
            content=[TextBlock(text="已生成 IM 群发确认卡，本轮结束。")],
            state=ToolResultState.SUCCESS,
        )


__all__ = (
    "LIST_ORG_STRUCTURE",
    "RESOLVE_ORG_RECIPIENTS",
    "ListOrgStructure",
    "ResolveOrgRecipients",
    "PROPOSE_IM_BROADCAST",
    "IMBroadcastTurnContext",
    "LocalIMFilesPrompt",
    "ProposeIMBroadcast",
    "is_direct_im_broadcast_intent",
    "parse_im_broadcast_capabilities",
)
