"""Prepare an IM broadcast confirmation card without sending any messages."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from agentscope.agent import Agent
from agentscope.message import Msg, TextBlock, ToolResultState
from agentscope.middleware import MiddlewareBase
from agentscope.model import ChatResponse
from agentscope.permission import PermissionBehavior, PermissionContext, PermissionDecision
from agentscope.state import AgentState
from agentscope.tool import ToolBase, ToolChunk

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

_LOG = logging.getLogger("uvicorn.error.agentscope_runtime")
PROPOSE_IM_BROADCAST = "propose_im_broadcast"


@dataclass(frozen=True, slots=True)
class IMBroadcastTurnContext:
    allowed_attachments: tuple[tuple[str, str], ...] = field(repr=False)
    local_filenames: tuple[str, ...] = field(repr=False)


def is_direct_im_broadcast_intent(message: str) -> bool:
    instruction = re.split(r"：\n|:\n|(?:正文|内容)[：:是为]|如下：|\n", message, maxsplit=1)[0]
    instruction = re.sub(
        r"(?:刚才|上次|上面|前面|之前|刚刚)(?:的)?(?:查询|查到|统计|汇总|分析|对比|导出)?"
        r"(?:的)?(?:结果|汇总|内容|数据|报告|表格)",
        "", instruction,
    )
    return bool(
        re.search(
            r"(?:群发|发给|发送给|转给|发消息给|发条消息给|发个?文件给|"
            r"通过(?:IM|im|OA聊天|聊天软件|消息)(?:发|送|群发))", instruction,
        )
        and not re.search(
            r"(?:不要|不用|别|勿|先不|暂不).{0,8}(?:群发|发给|发送给?|转给|发消息|发文件)",
            instruction,
        )
        and not _QUERY.search(instruction)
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


class ProposeIMBroadcast(ToolBase):
    name: str = PROPOSE_IM_BROADCAST
    description: str = "单独调用，生成 IM 群发确认卡，由用户核对后自行确认发送。"
    is_concurrency_safe: bool = False
    is_read_only: bool = True
    is_state_injected: bool = True
    input_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["recipients", "text"],
        "properties": {
            "recipients": {"type": "array", "items": {"type": "string"}, "maxItems": 80},
            "text": {"type": "string", "maxLength": 10000},
            "attachment_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
        },
    }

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

    async def call(self, _agent_state: AgentState, **kwargs: Any) -> ToolChunk:
        ledger, context = self._ledger, self._context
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

        names = kwargs.get("recipients")
        text = kwargs.get("text")
        ids = kwargs.get("attachment_ids", [])
        if (
            not isinstance(names, list) or len(names) > 80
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
        if not (recipients or text.strip() or attachments or context.local_filenames):
            return _error("请提供收件人、正文或附件。", "im_broadcast_rejected")

        proposal = IMBroadcastProposal(
            str(uuid4()), tuple(recipients), text, tuple(attachments.values()),
        )
        ledger.terminal = IMBroadcastProposed(proposal)
        halt_tool_use(_agent_state, "turn_terminal")
        _LOG.info(
            "im_broadcast stage=proposed recipients=%d attachments=%d",
            len(recipients), len(attachments),
        )
        return ToolChunk(
            content=[TextBlock(text="已生成 IM 群发确认卡，本轮结束。")],
            state=ToolResultState.SUCCESS,
        )


__all__ = (
    "PROPOSE_IM_BROADCAST",
    "IMBroadcastTurnContext",
    "LocalIMFilesPrompt",
    "ProposeIMBroadcast",
    "is_direct_im_broadcast_intent",
    "parse_im_broadcast_capabilities",
)
