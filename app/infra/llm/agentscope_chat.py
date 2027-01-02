"""Bounded AgentScope native tool-calling seam for the internal vLLM endpoint.

AgentScope types stay inside infra. The fixed request shape is non-thinking,
temperature 0, top_p 1, at most 4096 output tokens and explicit auto tool
choice. Model and client retries, fallback models, context compression and
forced structured output are disabled; budget overruns are rejected with a
symbolic error instead of silently switching protocol.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from typing import TYPE_CHECKING, Any, Literal, NoReturn, TypeAlias, cast

from agentscope.agent import Agent, ContextConfig, InjectionConfig, ModelConfig, ReActConfig
from agentscope.credential import OpenAICredential
from agentscope.event import ToolResultEndEvent, ToolResultStartEvent, UserInterruptEvent
from agentscope.message import Msg, TextBlock, ThinkingBlock, ToolCallBlock, ToolResultState
from agentscope.middleware import MiddlewareBase
from agentscope.model import ChatResponse, ChatUsage, FinishedReason, OpenAIChatModel
from agentscope.state import AgentState
from agentscope.tool import ToolChoice, Toolkit
from pydantic import SecretStr

from app.infra.llm.egress_guard import LLMEgressPolicy, guarded_http_client

if TYPE_CHECKING:
    from agentscope.model import ChatModelBase
    from openai.types.chat import ChatCompletion

AgentScopeErrorCode: TypeAlias = Literal[
    "timeout",
    "turn_timeout",
    "rate_limited",
    "context_length_exceeded",
    "provider_error",
    "invalid_request",
    "model_not_available",
    "model_call_budget_exceeded",
    "forbidden_request_shape",
    "tool_call_budget_exceeded",
    # Final model text carried a standalone tool-call block instead of a call.
    "tool_protocol_text",
    "query_truncated",
]

# Fixed request contract for internal vLLM replies; not environment-tunable.
MAX_OUTPUT_TOKENS = 4096
TEMPERATURE = 0.0
TOP_P = 1.0


@dataclass(frozen=True, slots=True)
class TurnLimits:
    """Per-turn bounds of one AgentScope reply; code-owned, not env-tunable."""

    model_call_timeout_seconds: float
    turn_timeout_seconds: float
    max_model_calls: int
    max_tool_calls_per_response: int
    max_tool_executions: int
    max_resets: int
    max_groups_per_reset: int
    max_tool_tokens: int


# Internal vLLM turn limits: generous multi-step read/fill/export budgets for all chat turns.
M1_TURN_LIMITS = TurnLimits(
    model_call_timeout_seconds=120.0,
    turn_timeout_seconds=300.0,
    max_model_calls=20,
    max_tool_calls_per_response=6,
    max_tool_executions=40,
    max_resets=8,
    max_groups_per_reset=6,
    max_tool_tokens=24000,
)
COMPOUND_READ_EXTRA_MODELS = 2
COMPOUND_READ_EXTRA_EXECUTIONS = 6
COMPOUND_READ_MAX_BATCH = 6

# Decides whether an ERROR tool result is a discovery error (the model may go
# on) or a business error (tool use stops for the reply). Arguments: tool call
# id, tool name, result metadata and the agent state.
ToolErrorKind: TypeAlias = Literal["discovery", "business"]
ToolErrorClassifier: TypeAlias = Callable[
    [str, str, Mapping[str, Any], AgentState], ToolErrorKind
]

# Empirical bound on the SDK's bytes/4 input estimate (template overhead not
# counted), well below the measured 200000-token vLLM window minus 4096 output.
DEFAULT_CONTEXT_TOKEN_BUDGET = 65536
# Interruption fallback text written by the framework. It is not a business
# fact: callers must re-read business records instead of trusting it.
INTERRUPTION_MESSAGE = "本轮对话已中断，请以业务记录的实际状态为准。"

# vLLM accepts any bearer value when no API key is configured; this is a
# placeholder, not a credential.
_NO_AUTH_PLACEHOLDER = "EMPTY"
# The guard's wall-clock timeout fires first; the client timeout is a backstop.
_CLIENT_TIMEOUT_SECONDS = M1_TURN_LIMITS.model_call_timeout_seconds + 5.0
_DISABLE_THINKING_BODY = {"chat_template_kwargs": {"enable_thinking": False}}
_FORBIDDEN_TOOL_NAMES = frozenset({"generate_structured_output", "CompressContext"})
_STATE_KEY = "eternalai_model_guard"
_HALT_KEY = "eternalai_tool_halt"
_EXECUTION_KEY = "eternalai_tool_executions"
_SAFE_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
# Bound of one interrupt of a parked reply; it lives inside the interrupt
# task itself, so it holds after every waiter is gone.
_INTERRUPT_TIMEOUT_SECONDS = 5.0
_PENDING_INTERRUPTS: set[asyncio.Future[bool]] = set()

# Absolute end of the current bounded turn (event-loop clock); tool-side waits
# such as task closes must fit inside it.
_TURN_DEADLINE: ContextVar[float | None] = ContextVar("eternalai_turn_deadline", default=None)
# Configured model a browser-scoped turn must be answered by; None outside one.
_EXPECTED_MODEL: ContextVar[str | None] = ContextVar("eternalai_expected_model", default=None)
# One random id per turn, shared by every model, tool, stop and turn log line
# so a single turn can be followed across loggers; carries no request data.
_TURN_ID: ContextVar[str | None] = ContextVar("eternalai_turn_id", default=None)
# Optional per-turn callback bound to one primary model instance: (delta_text, reset).
# An empty delta with reset=False signals clean end-of-response flush.
StreamTextEmitter: TypeAlias = Callable[[str, bool], Awaitable[None]]
_STREAM_TEXT_EMITTER: ContextVar[tuple[ChatModelBase, StreamTextEmitter] | None] = ContextVar(
    "eternalai_stream_text_emitter", default=None
)
_STREAM_FLUSH_CHARS = 12
_STREAM_FLUSH_SECONDS = 0.06
_STREAM_SHELL_PREFIXES = ("<tool_call", "<function=", "<tool_code", "tool_code>")
_STREAM_SHELL_LINE = re.compile(
    r"(?m)^ {0,3}(?:<tool_call>|<function=[A-Za-z0-9_.\-]+|<?tool_code>)"
)
_STREAM_VALID_FINISH_REASONS = frozenset({"stop", "tool_calls", "function_call"})

# Same convention as uvicorn.error.mcp_stages: lines reach the server log through
# uvicorn's handler. Only codes, counts, timings and ids are ever logged here.
_MODEL_LOGGER = logging.getLogger("uvicorn.error.agentscope_model")


class AgentScopeModelError(Exception):
    """Symbolic failure of a bounded model call or agent turn."""

    def __init__(self, code: AgentScopeErrorCode) -> None:
        super().__init__(code)
        self.code: AgentScopeErrorCode = code


@dataclass(slots=True)
class ReadGeneration:
    finish_reason: str | None = None
    output_tokens: int | None = None
    repeated: int = 0
    input_tokens: int | None = None
    cached_tokens: int | None = None

    def observe_usage(self, usage: Any) -> None:
        self.input_tokens = usage.prompt_tokens
        details = getattr(usage, "prompt_tokens_details", None)
        self.cached_tokens = getattr(details, "cached_tokens", None)



read_generation: ContextVar[ReadGeneration | None] = ContextVar("read_generation", default=None)


def _might_be_shell_prefix(text: str) -> bool:
    stripped = text.lstrip()
    return bool(stripped) and any(
        prefix.startswith(stripped) for prefix in _STREAM_SHELL_PREFIXES
    )


def _has_shell_opener(text: str) -> bool:
    return _STREAM_SHELL_LINE.search(text) is not None


class CheckedOpenAIChatModel(OpenAIChatModel):
    """Chat model that checks the answering model and optionally streams text deltas.

    Only the private ``_parse_completion_response`` and ``_call_api`` hooks see raw
    provider completions (uv.lock pins the version; re-check on upgrade). Even when
    streaming text deltas upstream, ``_call_api`` returns a single accumulated
    ``ChatResponse`` so guards and middleware keep one invariant shape.
    """

    async def _call_api(
        self,
        model_name: str,
        messages: list[Msg],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: ToolChoice | None = None,
        **generate_kwargs: Any,
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        bound = _STREAM_TEXT_EMITTER.get()
        if (
            bound is None
            or bound[0] is not self
            or self.stream
            or generate_kwargs.get("response_format") is not None
        ):
            return await super()._call_api(
                model_name,
                messages=messages,
                tools=tools,
                tool_choice=tool_choice,
                **generate_kwargs,
            )
        return await self._call_api_streaming(
            model_name,
            messages=messages,
            tools=tools,
            tool_choice=tool_choice,
            emitter=bound[1],
            **generate_kwargs,
        )

    async def _call_api_streaming(
        self,
        model_name: str,
        *,
        messages: list[Msg],
        tools: list[dict[str, Any]] | None,
        tool_choice: ToolChoice | None,
        emitter: StreamTextEmitter,
        **generate_kwargs: Any,
    ) -> ChatResponse:
        formatted_messages = await self.formatter.format(messages)
        kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": formatted_messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        params = cast(OpenAIChatModel.Parameters, self.parameters)
        if params.max_tokens is not None:
            kwargs["max_completion_tokens"] = params.max_tokens
        if params.temperature is not None:
            kwargs["temperature"] = params.temperature
        if params.top_p is not None:
            kwargs["top_p"] = params.top_p
        if self.extra_body is not None:
            kwargs["extra_body"] = dict(self.extra_body)
        kwargs.update(generate_kwargs)
        fmt_tools, fmt_tool_choice = self._format_tools(tools, tool_choice)
        if fmt_tools:
            kwargs["tools"] = fmt_tools
            if not params.parallel_tool_calls:
                kwargs["parallel_tool_calls"] = False
        if fmt_tool_choice is not None:
            kwargs["tool_choice"] = fmt_tool_choice

        start_datetime = datetime.now()
        expected = _EXPECTED_MODEL.get()
        response_stream = await self.client.chat.completions.create(**kwargs)

        response_id: str | None = None
        saw_model = False
        finish_reason: str | None = None
        usage: ChatUsage | None = None
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: dict[int, list[Any]] = {}

        pending_buf = ""
        last_flush = monotonic()
        emitted_any = False
        has_tool_calls = False
        suppressed = False

        async with response_stream as stream:
            async for chunk in stream:
                chunk_model = getattr(chunk, "model", None)
                if isinstance(chunk_model, str) and chunk_model:
                    saw_model = True
                    if expected is not None and chunk_model != expected:
                        if emitted_any:
                            await emitter("", True)
                        raise AgentScopeModelError("model_not_available")
                chunk_id = getattr(chunk, "id", None)
                if isinstance(chunk_id, str) and chunk_id:
                    response_id = chunk_id
                if chunk.usage:
                    u = chunk.usage
                    if (generation := read_generation.get()) is not None:
                        generation.observe_usage(u)
                    details = getattr(u, "prompt_tokens_details", None)
                    usage = ChatUsage(
                        input_tokens=u.prompt_tokens,
                        output_tokens=u.completion_tokens,
                        time=(datetime.now() - start_datetime).total_seconds(),
                        cache_input_tokens=getattr(details, "cached_tokens", None) or 0,
                    )
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                if choice.finish_reason:
                    finish_reason = choice.finish_reason
                delta = choice.delta
                if delta is None:
                    continue
                delta_thinking = getattr(delta, "reasoning_content", None)
                if not isinstance(delta_thinking, str):
                    delta_thinking = getattr(delta, "reasoning", None)
                if isinstance(delta_thinking, str) and delta_thinking:
                    thinking_parts.append(delta_thinking)

                delta_calls = getattr(delta, "tool_calls", None) or []
                if delta_calls:
                    if not has_tool_calls:
                        has_tool_calls = True
                        pending_buf = ""
                        if emitted_any:
                            emitted_any = False
                            await emitter("", True)
                    for tc in delta_calls:
                        entry = tool_calls.get(tc.index)
                        if entry is None:
                            entry = ["", "", []]
                            tool_calls[tc.index] = entry
                        if tc.id:
                            entry[0] = tc.id
                        fn = getattr(tc, "function", None)
                        if fn is not None:
                            if getattr(fn, "name", None):
                                entry[1] += fn.name
                            if getattr(fn, "arguments", None):
                                entry[2].append(fn.arguments)

                delta_text = getattr(delta, "content", None) or ""
                if delta_text:
                    text_parts.append(delta_text)
                    if not has_tool_calls and not suppressed:
                        full_text = "".join(text_parts)
                        if _has_shell_opener(full_text):
                            suppressed = True
                            pending_buf = ""
                            if emitted_any:
                                emitted_any = False
                                await emitter("", True)
                        else:
                            pending_buf += delta_text
                            now = monotonic()
                            if not _might_be_shell_prefix(full_text) and (
                                len(pending_buf) >= _STREAM_FLUSH_CHARS
                                or "\n" in pending_buf
                                or now - last_flush >= _STREAM_FLUSH_SECONDS
                            ):
                                to_emit = pending_buf
                                pending_buf = ""
                                last_flush = now
                                emitted_any = True
                                await emitter(to_emit, False)

        if expected is not None and not saw_model:
            if emitted_any:
                await emitter("", True)
            raise AgentScopeModelError("model_not_available")

        generation = read_generation.get()
        if generation is not None and finish_reason is not None:
            generation.finish_reason = finish_reason if finish_reason in {
                "stop", "tool_calls", "length", "content_filter", "function_call"
            } else "other"
            generation.output_tokens = usage.output_tokens if usage is not None else None

        if finish_reason in {"length", "content_filter"}:
            if emitted_any:
                await emitter("", True)
            raise AgentScopeModelError("query_truncated")
        if finish_reason not in _STREAM_VALID_FINISH_REASONS:
            if emitted_any:
                await emitter("", True)
            raise AgentScopeModelError("provider_error")

        content_blocks: list[TextBlock | ToolCallBlock | ThinkingBlock] = []
        if thinking_parts:
            content_blocks.append(ThinkingBlock(thinking="".join(thinking_parts)))
        if text_parts:
            content_blocks.append(TextBlock(text="".join(text_parts)))
        seen_call_ids: set[str] = set()
        for tc_id, tc_name, tc_args in tool_calls.values():
            if not tc_id or not tc_name or tc_id in seen_call_ids:
                raise AgentScopeModelError("provider_error")
            seen_call_ids.add(tc_id)
            content_blocks.append(
                ToolCallBlock(id=tc_id, name=tc_name, input="".join(tc_args))
            )

        if not has_tool_calls and not suppressed:
            if pending_buf:
                await emitter(pending_buf, False)
            if emitted_any or pending_buf:
                await emitter("", False)

        resp_kwargs: dict[str, Any] = {
            "content": content_blocks,
            "is_last": True,
            "usage": usage,
        }
        if response_id:
            resp_kwargs["id"] = response_id
        return ChatResponse(**resp_kwargs)

    def _parse_completion_response(
        self,
        start_datetime: datetime,
        response: ChatCompletion,
        audio_format: str = "wav",
    ) -> ChatResponse:
        expected = _EXPECTED_MODEL.get()
        if expected is not None and response.model != expected:
            raise AgentScopeModelError("model_not_available")
        generation = read_generation.get()
        if generation is not None and response.usage:
            generation.observe_usage(response.usage)
        if generation is not None and response.choices:
            # The non-streaming SDK parser discards the provider finish reason.
            reason = response.choices[0].finish_reason
            generation.finish_reason = reason if reason in {
                "stop", "tool_calls", "length", "content_filter", "function_call"
            } else "other"
            generation.output_tokens = response.usage.completion_tokens if response.usage else None
            if reason in {"length", "content_filter"}:
                raise AgentScopeModelError("query_truncated")
        return super()._parse_completion_response(start_datetime, response, audio_format)


def bind_stream_text_emitter(
    model: ChatModelBase,
    emitter: StreamTextEmitter,
) -> Token[tuple[ChatModelBase, StreamTextEmitter] | None]:
    """Bind a text-delta streaming callback to one specific primary model instance."""

    return _STREAM_TEXT_EMITTER.set((model, emitter))


def reset_stream_text_emitter(
    token: Token[tuple[ChatModelBase, StreamTextEmitter] | None],
) -> None:
    _STREAM_TEXT_EMITTER.reset(token)


def expect_model(model: str | None) -> Token[str | None]:
    """Require ``model`` to answer the calls of the current context; reset with the token."""

    return _EXPECTED_MODEL.set(model)


def reset_expected_model(token: Token[str | None]) -> None:
    _EXPECTED_MODEL.reset(token)


def build_chat_model(
    *,
    base_url: str,
    model: str,
    context_token_budget: int = DEFAULT_CONTEXT_TOKEN_BUDGET,
    egress_policy: LLMEgressPolicy | None = None,
) -> OpenAIChatModel:
    """Build the single-attempt OpenAI-compatible chat model for vLLM."""

    normalized_base_url = base_url.rstrip("/")
    if not normalized_base_url.startswith(("http://", "https://")):
        raise ValueError("LLM base URL must use HTTP or HTTPS")
    if not model.strip():
        raise ValueError("LLM model must be configured")
    if context_token_budget <= 0:
        raise ValueError("Context token budget must be positive")
    return CheckedOpenAIChatModel(
        credential=OpenAICredential(
            api_key=SecretStr(_NO_AUTH_PLACEHOLDER),
            base_url=normalized_base_url,
        ),
        model=model.strip(),
        parameters=OpenAIChatModel.Parameters(
            max_tokens=MAX_OUTPUT_TOKENS,
            temperature=TEMPERATURE,
            top_p=TOP_P,
        ),
        stream=False,
        max_retries=0,
        context_size=context_token_budget,
        client_kwargs={
            "http_client": guarded_http_client(egress_policy or LLMEgressPolicy.from_environment()),
            "timeout": _CLIENT_TIMEOUT_SECONDS,
            "max_retries": 0,
        },
        extra_body=_DISABLE_THINKING_BODY,
    )


def create_bounded_agent(
    *,
    name: str,
    system_prompt: str,
    model: ChatModelBase,
    toolkit: Toolkit | None = None,
    state: AgentState | None = None,
    limits: TurnLimits,
    extra_middlewares: Sequence[MiddlewareBase] = (),
    classify_tool_error: ToolErrorClassifier | None = None,
    compound_read_active: Callable[[], bool] | None = None,
    is_read_response: Callable[[list[ToolCallBlock], frozenset[str]], bool] | None = None,
    shape_policy: Literal["legacy", "per_call"] = "legacy",
) -> Agent:
    """Create an agent with the fixed retry, compression and iteration bounds.

    ``extra_middlewares`` wrap the guard; index 0 is the outermost layer.
    """

    return Agent(
        name=name,
        system_prompt=system_prompt,
        model=model,
        toolkit=toolkit,
        middlewares=[
            *extra_middlewares,
            BoundedModelGuard(
                limits, classify_tool_error=classify_tool_error,
                compound_read_active=compound_read_active, is_read_response=is_read_response,
                shape_policy=shape_policy,
            ),
        ],
        state=state,
        model_config=ModelConfig(max_retries=0, fallback_model=None),
        context_config=ContextConfig(compression_tool_enabled=False),
        react_config=ReActConfig(
            max_iters=limits.max_model_calls + (
                COMPOUND_READ_EXTRA_MODELS if compound_read_active is not None else 0
            ),
            interruption_message=INTERRUPTION_MESSAGE,
            interruption_raise_cancelled_error=True,
        ),
        injection_config=InjectionConfig(inject_runtime_state=False),
    )


def new_turn_deadline(limits: TurnLimits) -> float:
    """Absolute end (event-loop clock) of a turn that starts now."""

    return asyncio.get_running_loop().time() + limits.turn_timeout_seconds


@asynccontextmanager
async def bounded_turn_scope(deadline: float) -> AsyncIterator[None]:
    """Run the body within the turn's absolute wall-clock budget.

    ``deadline`` is an absolute event-loop time set when the caller's turn
    began. Every reply and every step awaited in the body shares it; running
    out of it raises ``AgentScopeModelError("turn_timeout")``.
    """

    started = monotonic()
    token = _TURN_DEADLINE.set(deadline)
    turn_token = _TURN_ID.set(secrets.token_hex(8)) if _TURN_ID.get() is None else None
    try:
        async with asyncio.timeout_at(deadline):
            yield
    except TimeoutError:
        _log_turn_failure("turn_timeout", started)
        raise AgentScopeModelError("turn_timeout") from None
    except AgentScopeModelError as exc:
        _log_turn_failure(exc.code, started)
        raise
    finally:
        _TURN_DEADLINE.reset(token)
        if turn_token is not None:
            _TURN_ID.reset(turn_token)


async def run_bounded_turn(
    agent: Agent, inputs: Msg | list[Msg], *, deadline: float
) -> Msg:
    """Run one user turn within the fixed wall-clock budget.

    ``deadline`` is an absolute event-loop time set when the caller's turn
    began, so tool preparation done before this call counts against the same
    budget. Never pass a structured schema: the forced structured-output path
    is out of contract for this seam.
    """

    async with bounded_turn_scope(deadline):
        return await agent.reply(inputs)


def start_interrupt(agent: Agent, reply_id: str) -> asyncio.Future[bool]:
    """Close the parked calls of ``reply_id`` in an independent bounded task.

    The future resolves to whether the reply is no longer parked; it never
    raises. Cancelling a waiter does not cancel the interrupt, and the
    module-level set keeps it referenced until it ends.
    """

    future = asyncio.ensure_future(_bounded_interrupt(agent, reply_id))
    _PENDING_INTERRUPTS.add(future)
    future.add_done_callback(_PENDING_INTERRUPTS.discard)
    return future


async def _bounded_interrupt(agent: Agent, reply_id: str) -> bool:
    started = monotonic()
    try:
        async with asyncio.timeout(_INTERRUPT_TIMEOUT_SECONDS):
            await agent.reply(UserInterruptEvent(reply_id=reply_id))
    except TimeoutError:
        _log_interrupt("failed", "timeout", "TimeoutError", started)
        return False
    except Exception as exc:
        _log_interrupt("failed", "error", type(exc).__name__, started)
        return False
    closed = not agent.state.has_awaiting_tool_calls(agent.name)
    _log_interrupt("ok" if closed else "failed", "none" if closed else "still_parked",
                   "none", started)
    return closed


def _log_interrupt(result: str, reason: str, error_class: str, started: float) -> None:
    _MODEL_LOGGER.info(
        "agentscope_interrupt result=%s reason=%s error_class=%s elapsed_ms=%s turn=%s",
        result, reason, error_class if error_class.isidentifier() else "other",
        round((monotonic() - started) * 1000), current_turn_id(),
    )


def bind_turn_id() -> tuple[str, Token[str | None]]:
    """Start a turn log id for the caller's whole turn; reset with the token."""

    turn_id = secrets.token_hex(8)
    return turn_id, _TURN_ID.set(turn_id)


def reset_turn_id(token: Token[str | None]) -> None:
    _TURN_ID.reset(token)


def current_turn_id() -> str:
    """Log id of the current turn, or "none" outside a turn."""

    return _TURN_ID.get() or "none"


def turn_seconds_remaining() -> float | None:
    """Seconds left in the current bounded turn, or None outside a turn."""

    deadline = _TURN_DEADLINE.get()
    if deadline is None:
        return None
    return max(0.0, deadline - asyncio.get_running_loop().time())


def model_call_count(state: AgentState) -> int:
    """Model calls the guard admitted or rejected in the current reply."""

    record = state.middle_context.get(_STATE_KEY)
    count = record.get(state.reply_id, 0) if isinstance(record, dict) else 0
    return int(count)


def tool_execution_count(state: AgentState) -> int:
    """Tool executions claimed in the current reply."""

    record = state.middle_context.get(_EXECUTION_KEY)
    count = record.get(state.reply_id, 0) if isinstance(record, dict) else 0
    return int(count)


def halt_tool_use(state: AgentState, reason: str) -> None:
    """Stop further business tool execution for the rest of this reply."""

    if tool_halt_reason(state) is None:
        state.middle_context[_HALT_KEY] = {state.reply_id: reason}
        _MODEL_LOGGER.info("agentscope_tool_halt reason=%s turn=%s", reason, current_turn_id())


def tool_halt_reason(state: AgentState) -> str | None:
    """Return the first tool error code that stopped tool use in this reply."""

    record = state.middle_context.get(_HALT_KEY)
    reason = record.get(state.reply_id) if isinstance(record, dict) else None
    return reason if isinstance(reason, str) else None


def reserve_tool_execution(
    state: AgentState, limits: TurnLimits, *, compound_read: bool = False,
) -> bool:
    """Claim one real tool execution for this reply within the turn limit."""

    reply_id = state.reply_id
    record = state.middle_context.get(_EXECUTION_KEY)
    count = record.get(reply_id, 0) if isinstance(record, dict) else 0
    if count >= limits.max_tool_executions + (
        COMPOUND_READ_EXTRA_EXECUTIONS if compound_read else 0
    ):
        return False
    state.middle_context[_EXECUTION_KEY] = {reply_id: count + 1}
    return True


class BoundedModelGuard(MiddlewareBase):
    """Enforce per-turn call budget, request shape and per-call timeout.

    A tool result in ERROR state also stops further tool execution for the
    rest of the reply, so rejected parameters are clarified with the user
    instead of being repaired and retried by the model. With a classifier,
    only results it classifies as business errors stop tool use; discovery
    errors (inactive or unexposed tools, rejected group resets) do not.
    """

    def __init__(
        self,
        limits: TurnLimits,
        *,
        classify_tool_error: ToolErrorClassifier | None = None,
        compound_read_active: Callable[[], bool] | None = None,
        is_read_response: Callable[[list[ToolCallBlock], frozenset[str]], bool] | None = None,
        shape_policy: Literal["legacy", "per_call"] = "legacy",
    ) -> None:
        self._limits = limits
        self._classify = classify_tool_error
        self._compound_read_active = compound_read_active
        self._is_read_response = is_read_response
        self._shape_policy = shape_policy

    async def on_reply(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., AsyncGenerator[Any, None]],
    ) -> AsyncGenerator[Any, None]:
        # Events arrive one at a time; a sequential batch does not start the
        # next tool call until this generator pulls again.
        names: dict[str, str] = {}
        async for event in next_handler(**input_kwargs):
            if isinstance(event, ToolResultStartEvent):
                names[event.tool_call_id] = event.tool_call_name
            elif isinstance(event, ToolResultEndEvent) and event.state == ToolResultState.ERROR:
                self._on_tool_error(agent, event, names.get(event.tool_call_id, ""))
            yield event

    def _on_tool_error(self, agent: Agent, event: ToolResultEndEvent, name: str) -> None:
        code = event.metadata.get("error_code")
        safe_code = code if isinstance(code, str) and _SAFE_CODE.fullmatch(code) else None
        if self._classify is not None:
            kind = self._classify(event.tool_call_id, name, event.metadata, agent.state)
            if kind == "discovery":
                _MODEL_LOGGER.info(
                    "agentscope_tool_discovery_error code=%s turn=%s",
                    safe_code or "framework", current_turn_id(),
                )
                return
        halt_tool_use(agent.state, safe_code or "tool_input_rejected")

    async def on_compress_context(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., Awaitable[None]],
    ) -> None:
        # Compression would summarise through generate_structured_output.
        # It is skipped; the budget check below rejects oversized input.
        return None

    async def on_model_call(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., Awaitable[ChatResponse | AsyncGenerator[ChatResponse, None]]],
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        call_index = _next_call_index(agent)
        tools: list[dict[str, Any]] = input_kwargs.get("tools") or []
        tool_choice: ToolChoice | None = input_kwargs.get("tool_choice")
        started = monotonic()
        limits = self._limits
        extended = call_index > limits.max_model_calls
        if extended and (
            self._compound_read_active is None or not self._compound_read_active()
            or call_index > limits.max_model_calls + COMPOUND_READ_EXTRA_MODELS
        ):
            _reject("model_call_budget_exceeded", call_index, started)
        if any(_tool_name(tool) in _FORBIDDEN_TOOL_NAMES for tool in tools):
            _reject("forbidden_request_shape", call_index, started)
        if tool_choice is not None and tool_choice.mode != "auto":
            _reject("forbidden_request_shape", call_index, started)
        if tools:
            input_kwargs = {**input_kwargs, "tool_choice": ToolChoice(mode="auto")}
        model: ChatModelBase = input_kwargs["current_model"]
        estimated = await model.count_tokens(input_kwargs["messages"], tools or None)
        if estimated > model.context_size:
            _reject("context_length_exceeded", call_index, started)
        try:
            async with asyncio.timeout(limits.model_call_timeout_seconds):
                response = await next_handler(**input_kwargs)
        except TimeoutError:
            _reject("timeout", call_index, started)
        except AgentScopeModelError as exc:
            # A symbolic check of the model itself (model_not_available) stays as is.
            _reject(exc.code, call_index, started)
        except Exception as exc:
            _reject(_provider_error_code(exc), call_index, started, type(exc).__name__)
        if not isinstance(response, ChatResponse):
            # stream=False is fixed; a generator means the contract drifted.
            _reject("provider_error", call_index, started)
        if response.finished_reason == FinishedReason.INTERRUPTED:
            # The SDK turns cancellation into an INTERRUPTED response; when the
            # wall clock is spent, that is this guard's timeout.
            if monotonic() - started >= limits.model_call_timeout_seconds:
                _reject("timeout", call_index, started)
        calls = [block for block in response.content if isinstance(block, ToolCallBlock)]
        if self._shape_policy == "legacy":
            exposed = frozenset(name for tool in tools if (name := _tool_name(tool)) is not None)
            read_response = self._is_read_response is not None and self._is_read_response(
                calls, exposed
            )
            if not read_response and (
                (extended and calls) or (self._is_read_response is not None and len(calls) > 1)
            ):
                _reject("tool_call_budget_exceeded", call_index, started)
            cap = COMPOUND_READ_MAX_BATCH if read_response else limits.max_tool_calls_per_response
            if len(calls) > cap:
                _reject("tool_call_budget_exceeded", call_index, started)
        # Both completion paths return full blocks here. The formatter replays
        # input verbatim, even when the SDK repaired it locally for execution.
        for call in calls:
            repaired = _repair_tool_input(call.input)
            if repaired is None:
                continue
            # External proposals must pass strict validation of the original input.
            tool = await agent.toolkit.get_tool(call.name)
            if tool is not None and tool.is_external_tool:
                continue
            call.input = repaired
            _MODEL_LOGGER.info(
                "agentscope_tool_input repaired=1 call_index=%s turn=%s",
                call_index, current_turn_id(),
            )
        _log_model_call(call_index, started, response)
        return response


def _repair_tool_input(raw: str) -> str | None:
    """Only supply an empty object or close one missing outer brace."""
    if not raw.strip():
        return "{}"
    try:
        json.loads(raw)
        return None
    except json.JSONDecodeError as error:
        if error.pos != len(raw):
            return None
    try:
        parsed = json.loads(raw + "}")
        if isinstance(parsed, dict):
            return json.dumps(parsed, ensure_ascii=False, allow_nan=False)
    except ValueError:
        # Leave unrepairable arguments to the existing tool validation path.
        return None
    return None


def _next_call_index(agent: Agent) -> int:
    reply_id = agent.state.reply_id
    record = agent.state.middle_context.get(_STATE_KEY)
    count = record.get(reply_id, 0) if isinstance(record, dict) else 0
    agent.state.middle_context[_STATE_KEY] = {reply_id: count + 1}
    return int(count) + 1


def _tool_name(tool: dict[str, Any]) -> str | None:
    function = tool.get("function")
    name = function.get("name") if isinstance(function, dict) else None
    return name if isinstance(name, str) else None


def _provider_error_code(error: Exception) -> AgentScopeErrorCode:
    # Same HTTP status mapping as the raw JSON provider; transport errors
    # without a status are provider errors.
    status = getattr(error, "status_code", None)
    if status == 429:
        return "rate_limited"
    if status in {404, 410}:
        return "model_not_available"
    if status in {400, 413, 422}:
        return "invalid_request"
    return "provider_error"


def _reject(
    code: AgentScopeErrorCode,
    call_index: int,
    started: float,
    error_class: str = "none",
) -> NoReturn:
    # error_class is a code-owned class name, never the provider message.
    _MODEL_LOGGER.warning(
        "agentscope_model_call result=rejected error=%s error_class=%s call_index=%s "
        "elapsed_ms=%s turn=%s",
        code, error_class, call_index, round((monotonic() - started) * 1000),
        current_turn_id(),
    )
    raise AgentScopeModelError(code)


def _log_model_call(call_index: int, started: float, response: ChatResponse) -> None:
    # Only counts, enum values and timings; never message or argument text.
    content = response.content or []
    tool_calls = sum(1 for block in content if isinstance(block, ToolCallBlock))
    usage = response.usage
    generation = read_generation.get()
    _MODEL_LOGGER.info(
        "agentscope_model_call result=ok call_index=%s elapsed_ms=%s finished=%s "
        "tool_calls=%s blocks=%s input_tokens=%s output_tokens=%s cached_tokens=%s turn=%s",
        call_index, round((monotonic() - started) * 1000), str(response.finished_reason),
        tool_calls, len(content),
        usage.input_tokens if usage is not None else "unknown",
        usage.output_tokens if usage is not None else "unknown",
        generation.cached_tokens
        if generation and generation.cached_tokens is not None else "unknown",
        current_turn_id(),
    )


def log_turn_end(
    outcome: str,
    started: float,
    *,
    model_calls: int,
    tool_calls: int,
    tool_executions: int,
    halt_reason: str | None,
) -> None:
    """One closing line per turn: outcome, counts and duration only."""

    _MODEL_LOGGER.info(
        "agentscope_turn_end outcome=%s model_calls=%s tool_calls=%s tool_executions=%s "
        "halt=%s elapsed_ms=%s turn=%s",
        outcome if _SAFE_CODE.fullmatch(outcome) else "other",
        model_calls, tool_calls, tool_executions,
        halt_reason if halt_reason and _SAFE_CODE.fullmatch(halt_reason) else "none",
        round((monotonic() - started) * 1000), current_turn_id(),
    )


def _log_turn_failure(code: AgentScopeErrorCode, started: float) -> None:
    _MODEL_LOGGER.info(
        "agentscope_turn result=failed error=%s elapsed_ms=%s turn=%s",
        code, round((monotonic() - started) * 1000), current_turn_id(),
    )


__all__ = (
    "M1_TURN_LIMITS",
    "AgentScopeErrorCode",
    "AgentScopeModelError",
    "BoundedModelGuard",
    "CheckedOpenAIChatModel",
    "StreamTextEmitter",
    "ToolErrorClassifier",
    "ToolErrorKind",
    "TurnLimits",
    "bind_stream_text_emitter",
    "bind_turn_id",
    "bounded_turn_scope",
    "build_chat_model",
    "current_turn_id",
    "expect_model",
    "halt_tool_use",
    "log_turn_end",
    "create_bounded_agent",
    "model_call_count",
    "new_turn_deadline",
    "reserve_tool_execution",
    "reset_expected_model",
    "reset_stream_text_emitter",
    "reset_turn_id",
    "run_bounded_turn",
    "start_interrupt",
    "tool_execution_count",
    "tool_halt_reason",
    "turn_seconds_remaining",
)
