"""Server policy shared by the two web decision paths."""

import json
from collections.abc import AsyncGenerator, Callable
from contextvars import ContextVar
from dataclasses import replace
from typing import Any

from agentscope.agent import Agent
from agentscope.middleware import MiddlewareBase

from app.chat_sources import ChatReadCancelled, ChatReadRequest
from app.infra.llm.agentscope_chat import AgentScopeModelError, TurnLimits, reserve_tool_execution
from app.infra.orchestration.agentscope_read_tools import (
    AgentScopeRuntimeDependencies,
    ReadToolScope,
)
from app.infra.orchestration.agentscope_runtime.catalog import READ_WORKFLOW_IDS, VisibleCatalog
from app.infra.orchestration.main_assistant.matter_context import PRIOR_UNIT, resolve_unit
from app.ports.conversation_history import turn_delivery
from app.ports.knowledge_base import KnowledgeSnapshot

# A bound None is significant: publication during the turn must not change the fallback.
bound_knowledge: ContextVar[tuple[ChatReadRequest, KnowledgeSnapshot | None] | None] = ContextVar(
    "bound_knowledge", default=None
)


def uses_v2(request: ChatReadRequest | None) -> bool:
    if request is None:
        return False
    if request.continuation is not None:
        return request.continuation.decision_engine == "v2"
    policy = request.policy
    return bool(policy and policy.lane == "ordinary_web" and policy.decision_engine == "v2")


def experiment(request: ChatReadRequest | None) -> bool:
    return bool(request and request.policy and request.policy.hard_readonly_experiment)


def read_only(request: ChatReadRequest | None) -> bool:
    delivery = turn_delivery.get()
    return experiment(request) or bool(delivery and delivery.degraded)


def readonly_dependencies(deps: AgentScopeRuntimeDependencies) -> AgentScopeRuntimeDependencies:
    return replace(
        deps,
        browser_orchestration=None,
        d_form_collection_store=None,
        report_jobs=None,
        sheet_workbench=None,
        dataset_export=None,
        user_skills=None,
        personal_memory=None,
        org_audience=None,
        document_qa=None,
    )


def allow_experiment_read(capability_id: str) -> bool:
    return capability_id not in {
        "history.memories",
        "history.conversations",
        "history.my_skills",
        "knowledge.assistant_material",
    }


def readonly_catalog(visible: VisibleCatalog) -> VisibleCatalog:
    return replace(
        visible,
        browser=None,
        authorization_required=(),
        capabilities=tuple(
            spec
            for spec in visible.capabilities
            if (spec.type == "query" or spec.capability_id in READ_WORKFLOW_IDS)
            and allow_experiment_read(spec.capability_id)
        ),
    )


class ExperimentGuard(MiddlewareBase):
    """At the last SDK execution seam, count parallel calls before yielding control."""

    def __init__(
        self,
        request: ChatReadRequest,
        reads: dict[str, str],
        limits: TurnLimits,
        deps: AgentScopeRuntimeDependencies,
        scope: ReadToolScope,
    ) -> None:
        self._request = request
        self._deps, self._scope, self._reads, self._limits = deps, scope, reads, limits
        self._allowed = reads.keys() | {
            "reset_tools",
            "ask_user",
            "report_unsupported",
            "catalog__explore",
            "compute_evidence_table",
            "clarify_branch",
        }
        self._remaining = limits.max_tool_executions

    async def on_acting(
        self,
        agent: Agent,
        input_kwargs: dict[str, Any],
        next_handler: Callable[..., AsyncGenerator[Any, None]],
    ) -> AsyncGenerator[Any, None]:
        call = input_kwargs["tool_call"]
        if call.name not in self._allowed:
            raise AgentScopeModelError("forbidden_request_shape")
        if self._remaining <= 0:
            raise AgentScopeModelError("tool_call_budget_exceeded")
        self._remaining -= 1
        if call.name not in self._reads:
            # ToolExecutor charges reads, including code-initiated supplements.
            if not reserve_tool_execution(agent.state, self._limits):
                raise AgentScopeModelError("tool_call_budget_exceeded")
        elif PRIOR_UNIT in call.input:
            arguments = json.loads(call.input)
            if not await resolve_unit(
                self._deps,
                self._scope,
                self._request,
                self._reads[call.name],
                arguments,
            ):
                raise AgentScopeModelError("forbidden_request_shape")
            input_kwargs["tool_call"] = call.model_copy(
                update={
                    "input": json.dumps(arguments, ensure_ascii=False),
                }
            )
        if not await self._request.active():
            raise ChatReadCancelled("chat_session_invalid")
        async for item in next_handler(**input_kwargs):
            yield item
