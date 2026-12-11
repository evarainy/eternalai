"""Production implementation of the existing single-turn orchestration behavior."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Any, Mapping

from pydantic import ValidationError

from app.chat_sources import LOCAL_READ_OUTPUT_SCHEMAS, SourceReadView, effective_output_schema
from app.contracts.sdui.models import ConfirmCardPayload
from app.evaluator.overview import required_postcondition_rule
from app.infra.adapters.business_mcp.fixed_query_contracts import record_fixed_query_failure
from app.infra.adapters.business_mcp.reads import READ_TOOLS
from app.infra.orchestration.overview_evaluation import build_overview_evaluation_input
from app.infra.sdui.response_envelope_builder import (
    ResponseEnvelopeBuilder,
    sanitize_response_data,
)
from app.infra.sdui.response_projection import project_approved_response_data
from app.infra.workflow.catalog import OVERVIEW_ID, OAReadOverviewInput, OAReadOverviewOutput
from app.mcp.diagnostics import record_mcp_event
from app.mcp.models import ServiceConfig
from app.ports.agent_orchestration import (
    AgentCapabilitySelection,
    AgentResponseContext,
    AgentTaskVersionBindings,
    ConfirmationPreview,
    OrchestrationContractError,
)
from app.ports.capability_gateway import CapabilityGatewayPort, ExecutionResult, RequestOrgContext
from app.ports.capability_registry import (
    CapabilityRegistryPort,
    CapabilitySpec,
    CapabilityTargetSystem,
    CapabilityType,
)
from app.ports.evaluation import BusinessVerification, EvaluationScope
from app.ports.human_gate import VersionBinding, VersionBindingMismatchError
from app.ports.response_envelope import ResponseEnvelope, TargetSystem
from app.ports.response_projection_contract import (
    ApprovedResponseProjection,
    ApprovedResponseProjectionError,
    ProjectionContractSnapshot,
)
from app.ports.workflow_engine import WorkflowEnginePort
from app.runtime.response_projection import project_response_data
from app.version_binding import capability_version_bindings, merge_version_bindings
from app.workflow.models import GovernedFinalizationError, GovernedTerminalResult, WorkflowRunResult


class AgentOrchestrationAdapter:
    def __init__(
        self,
        *,
        capability_registry: CapabilityRegistryPort,
        gateway: CapabilityGatewayPort,
        workflow_engine: WorkflowEnginePort | None,
        response_builder: ResponseEnvelopeBuilder,
        validate_workflow: Callable[[CapabilitySpec], Awaitable[None]] | None = None,
        capability_formatters: Mapping[str, Callable[[dict[str, Any]], str]] | None = None,
        mcp_result_profiles: Mapping[str, ServiceConfig] | None = None,
        approved_projections: Mapping[
            str, tuple[str, str | None, str, ApprovedResponseProjection]
        ] | None = None,
        confirmation_barrier: bool = False,
    ) -> None:
        self._confirmation_barrier = confirmation_barrier
        self._capability_registry = capability_registry
        self._gateway = gateway
        self._workflow_engine = workflow_engine
        self._response_builder = response_builder
        self._validate_workflow = validate_workflow
        self._capability_formatters = dict(capability_formatters or {})
        self._mcp_result_profiles = dict(mcp_result_profiles or {})
        # capability_id -> (version, policy_digest, output_schema_digest, rules)
        self._approved_projections = dict(approved_projections or {})

    def _project_completed_data(
        self,
        capability_id: str,
        execution: ExecutionResult,
        projection: ProjectionContractSnapshot | None,
    ) -> dict[str, Any] | None:
        approved = self._approved_projections.get(capability_id)
        if approved is not None:
            # Third projection under the same frozen rules; any mismatch or
            # rejection raises instead of producing a completed response.
            version, _, output_digest, policy = approved
            if (
                projection is None
                or projection.capability_id != capability_id
                or projection.capability_version != version
                or projection.declared_output_schema_digest != output_digest
                or projection.output_schema_json != policy.output_schema_json
            ):
                raise ApprovedResponseProjectionError("policy_mismatch")
            return project_approved_response_data(
                execution.data, projection.load_output_schema(), policy
            )
        return project_response_data(
            execution.data,
            projection.load_output_schema() if projection is not None else None,
        )

    def project_leaf_data(
        self, capability: CapabilitySpec, execution: ExecutionResult
    ) -> dict[str, Any]:
        """A completed leaf's data exactly as a chat reply would expose it.

        Same approved/plain projection as ``_build_response`` plus the envelope
        value sanitizer; raises on any projection rejection.
        """

        self._assert_approved_capability(capability)
        if capability.capability_id in LOCAL_READ_OUTPUT_SCHEMAS:
            view = SourceReadView.model_validate(execution.data)
            data = project_response_data(
                view.model_dump(mode="json"), effective_output_schema(capability),
            )
            if data is None or "data" not in data:
                raise ApprovedResponseProjectionError("unsupported_value")
        else:
            projection = ProjectionContractSnapshot.from_capability(capability)
            data = self._project_completed_data(capability.capability_id, execution, projection)
        sanitized = sanitize_response_data(data or {})
        if not isinstance(sanitized, dict):
            raise ApprovedResponseProjectionError("unsupported_value")
        return sanitized

    def _assert_approved_capability(self, capability: CapabilitySpec) -> None:
        approved = self._approved_projections.get(capability.capability_id)
        if approved is None:
            return
        version, policy_digest, output_digest, policy = approved
        try:
            schema_matches = policy.matches_schema(capability.output_schema)
        except (TypeError, ValueError, RecursionError):
            schema_matches = False
        if (
            capability.version != version
            or capability.policy_digest != policy_digest
            or capability.output_schema_digest != output_digest
            or not schema_matches
        ):
            raise VersionBindingMismatchError(
                "Approved read projection differs from the selected capability"
            )

    async def select_capability(
        self,
        *,
        capability_id: str,
        target_system: CapabilityTargetSystem | None,
        capability_type: CapabilityType | None,
    ) -> AgentCapabilitySelection | None:
        selector = capability_id
        exact_match = await self._capability_registry.get(selector)
        if exact_match is not None:
            if exact_match.status == "active" and _matches_intent_constraints(
                exact_match,
                target_system,
                capability_type,
            ):
                return AgentCapabilitySelection(exact_match, "exact_id")
            return None

        normalized_selector = _normalize_intent_tag(selector)
        if not normalized_selector:
            return None
        active_capabilities = await self._capability_registry.list(
            target_system=target_system,
            type=capability_type,
            status="active",
        )
        matches = [
            capability
            for capability in active_capabilities
            if capability.status == "active"
            and _matches_intent_constraints(capability, target_system, capability_type)
            and normalized_selector
            in {
                normalized_tag
                for tag in capability.intent_tags
                if (normalized_tag := _normalize_intent_tag(tag))
            }
        ]
        if len(matches) != 1:
            return None
        return AgentCapabilitySelection(matches[0], "unique_intent_tag")

    async def resolve_task_version_bindings(
        self,
        *,
        capability: CapabilitySpec,
        intent_version_binding: VersionBinding,
    ) -> AgentTaskVersionBindings:
        self._assert_approved_capability(capability)
        if self._validate_workflow is not None and (
            capability.type == "workflow" or capability.capability_id == OVERVIEW_ID
        ):
            await self._validate_workflow(capability)
        if capability.type == "workflow":
            if self._workflow_engine is None:
                raise VersionBindingMismatchError(
                    "Workflow version binding requires a configured engine"
                )
            workflow_bindings = await self._workflow_engine.version_bindings(
                workflow_capability=capability,
            )
            resource_bindings = workflow_bindings.bindings
            projection_binding = workflow_bindings.workflow_binding
        else:
            resource_bindings = capability_version_bindings(capability)
            matching = tuple(
                binding
                for binding in resource_bindings
                if binding.resource_type == "tool"
                and binding.resource_id == capability.capability_id
            )
            if len(matching) != 1:
                raise VersionBindingMismatchError(
                    "Selected capability has no unique projection binding"
                )
            projection_binding = matching[0]
        return AgentTaskVersionBindings(
            bindings=merge_version_bindings(
                (intent_version_binding,),
                resource_bindings,
            ),
            projection_binding=projection_binding,
        )

    async def execute_capability(
        self,
        *,
        task_id: str,
        session_id: str,
        ai_user_id: str,
        capability: CapabilitySpec,
        arguments: dict[str, Any],
        request_context: RequestOrgContext,
    ) -> ExecutionResult:
        if self._confirmation_barrier and capability.type == "action":
            # Defense in depth: the confirmation-barrier runtime exposes no
            # action capability, so one reaching here is never executed.
            return ExecutionResult(
                status="failed",
                error_code="internal_error",
                trace_id=request_context.request_id,
            )
        self._assert_approved_capability(capability)
        if self._validate_workflow is not None and (
            capability.type == "workflow" or capability.capability_id == OVERVIEW_ID
        ):
            await self._validate_workflow(capability)
        if capability.type == "workflow":
            if capability.capability_id == OVERVIEW_ID:
                try:
                    OAReadOverviewInput.model_validate(arguments)
                except ValidationError:
                    return ExecutionResult(
                        status="failed", error_code="internal_error",
                        trace_id=request_context.request_id,
                    )
            if self._workflow_engine is None:
                return ExecutionResult(
                    status="failed",
                    error_code="internal_error",
                    trace_id=request_context.request_id,
                )
            if self._confirmation_barrier:
                result = await self._workflow_engine.execute(
                    workflow_id=capability.capability_id,
                    expected_version=capability.version,
                    workflow_capability=capability,
                    task_id=task_id,
                    session_id=session_id,
                    ai_user_id=ai_user_id,
                    initial_input=arguments,
                    request_context=request_context,
                    confirmation_barrier=True,
                )
            else:
                result = await self._workflow_engine.execute(
                    workflow_id=capability.capability_id,
                    expected_version=capability.version,
                    workflow_capability=capability,
                    task_id=task_id,
                    session_id=session_id,
                    ai_user_id=ai_user_id,
                    initial_input=arguments,
                    request_context=request_context,
                )
            if capability.capability_id == OVERVIEW_ID and result.status == "completed":
                try:
                    OAReadOverviewOutput.model_validate(result.output)
                except ValidationError:
                    return ExecutionResult(
                        status="failed", error_code="adapter_payload_invalid",
                        trace_id=request_context.request_id,
                    )
            return _workflow_execution_result(
                result,
                scope=EvaluationScope(
                    task_id, request_context.request_id, session_id,
                    request_context.tenant_id, ai_user_id,
                ),
                capability=capability,
                arguments=arguments,
            )
        return await self._gateway.execute_capability(
            task_id,
            session_id,
            ai_user_id,
            capability.capability_id,
            arguments,
            request_context,
        )

    async def resume_capability(
        self,
        *,
        task_id: str,
        confirmed: bool,
        expected_action_digest: str | None = None,
    ) -> ExecutionResult:
        if self._workflow_engine is None:
            raise RuntimeError("pending Workflow has no configured engine")
        result = await self._workflow_engine.resume(
            task_id=task_id,
            confirmed=confirmed,
            expected_action_digest=expected_action_digest,
        )
        try:
            execution = _workflow_execution_result(result)
            if isinstance(result, GovernedTerminalResult):
                execution._governed_terminal = result
            return execution
        except Exception as exc:
            if isinstance(result, GovernedTerminalResult):
                raise GovernedFinalizationError(result) from exc
            raise

    def prepare_confirmation(
        self,
        *,
        capability_id: str,
        arguments: Mapping[str, Any],
        capability: CapabilitySpec | None,
    ) -> ConfirmationPreview:
        payload = _confirm_card_payload(
            capability_id,
            arguments,
            capability,
            _target_system_for_capability(capability_id),
        )
        return ConfirmationPreview(
            capability_id=payload["capability_id"],
            operation_summary=payload["operation_summary"],
            target_system=payload["target_system"],
            field_names=tuple(payload["field_names"]),
            displayed_argument_values=tuple(payload["displayed_argument_values"].items()),
        )

    def build_response(
        self,
        *,
        context: AgentResponseContext,
        execution: ExecutionResult,
        projection: ProjectionContractSnapshot | None,
        confirmation: ConfirmationPreview | None = None,
        business_verification: BusinessVerification | None = None,
    ) -> ResponseEnvelope:
        started = monotonic()
        profile = self._mcp_result_profiles.get(context.capability_id)
        tool = ""
        if profile is not None:
            prefix = f"business.{profile.service_config_id}."
            tool = context.capability_id.removeprefix(prefix)
            if context.capability_id != prefix + tool or tool not in READ_TOOLS:
                profile, tool = None, ""
        try:
            response = self._build_response(
                context=context,
                execution=execution,
                projection=projection,
                confirmation=confirmation,
                business_verification=business_verification,
            )
        except ApprovedResponseProjectionError as rejected:
            # No success envelope exists; Runtime turns this into the failed terminal.
            if profile is not None:
                projection_failure = rejected
                record_fixed_query_failure(
                    "chat_projection",
                    lambda: f"projection_rejected:{projection_failure.reason}",
                    profile=profile,
                    tool=tool,
                    task_id=context.task_id,
                    trace_id=context.trace_id,
                    started_at=started,
                )
            raise
        if profile is not None:
            record_mcp_event(
                "chat_terminal",
                "success" if response.status == "completed" else "failed",
                profile=profile,
                tool=tool,
                task_id=context.task_id,
                trace_id=context.trace_id,
                error_code=execution.error_code or "",
                started_at=started,
            )
        return response

    def _build_response(
        self,
        *,
        context: AgentResponseContext,
        execution: ExecutionResult,
        projection: ProjectionContractSnapshot | None,
        confirmation: ConfirmationPreview | None = None,
        business_verification: BusinessVerification | None = None,
    ) -> ResponseEnvelope:
        if execution.status == "running":
            raise OrchestrationContractError("Browser admission requires the Runtime handoff")
        target_system = _target_system_for_capability(context.capability_id)
        if (
            required_postcondition_rule(context.capability_id) is not None
            and execution.status == "failed"
            and execution.error_code == "internal_error"
            and business_verification is not None
            and business_verification.rule_id == "oa_read_overview_v1"
            and business_verification.result in {"failed", "error"}
        ):
            return self._response_builder.build_failed(
                context.response_id,
                context.task_id,
                context.session_id,
                "查询已返回，但概览结果未通过核验，本次未展示。",
                "The overview could not be verified.",
                context.trace_id,
            )
        if execution.status == "completed":
            data = self._project_completed_data(context.capability_id, execution, projection)
            formatter = self._capability_formatters.get(context.capability_id)
            message = (
                formatter(data or {})
                if formatter is not None
                else _format_capability_response(context.capability_id, data)
            )
            return self._response_builder.build_message(
                context.response_id,
                context.task_id,
                context.session_id,
                message,
                "Operation completed.",
                context.trace_id,
                status="completed",
                data=data,
            )
        if execution.status == "denied":
            return self._response_builder.build_policy_denied(
                context.response_id,
                context.task_id,
                context.session_id,
                "上游业务权限不足，请联系业务管理员"
                if execution.error_code == "upstream_permission_denied"
                else "无权限，操作被拒绝",
                "Access denied.",
                context.trace_id,
            )
        if execution.status == "binding_required":
            if execution.error_code == "needs_binding_scope":
                return self._response_builder.build_operator_handback(
                    context.response_id,
                    context.task_id,
                    context.session_id,
                    "请先选择明确的账套、设备域或资源范围后继续",
                    "Binding scope required.",
                    context.trace_id,
                    target_system=target_system,
                )
            identity_message, identity_fallback = _identity_block_message(execution.error_code)
            if target_system == "business_platform":
                identity_message = (
                    "业务授权已失效，请到 Apps 重新授权"
                    if execution.error_code in {"identity_expired", "identity_revoked"}
                    else "需要连接业务账号，请到 Apps 完成授权"
                )
            elif target_system == "oa" and execution.error_code == "identity_expired":
                identity_message = _OA_IDENTITY_EXPIRED_MESSAGE
            return self._response_builder.build_operator_handback_bind_required(
                context.response_id,
                context.task_id,
                context.session_id,
                identity_message,
                identity_fallback,
                context.trace_id,
                target_system,
                reason_code=execution.error_code or "identity_unbound",
            )
        oa_unreachable = (
            _OA_UNREACHABLE_MESSAGES.get(execution.error_code or "")
            if target_system == "oa"
            else None
        )
        if execution.status == "timeout":
            return self._response_builder.build_failed(
                context.response_id,
                context.task_id,
                context.session_id,
                oa_unreachable or "操作超时，请重试",
                "Gateway timeout.",
                execution.trace_id or context.trace_id,
            )
        if execution.status == "failed":
            response = self._response_builder.build_failed(
                context.response_id,
                context.task_id,
                context.session_id,
                oa_unreachable or "操作失败",
                "Operation failed.",
                execution.trace_id or context.trace_id,
            )
            recovery = _mcp_recovery_reference(context.capability_id, execution.data)
            return response.model_copy(update={"data": recovery}) if recovery else response
        if execution.status == "no_capability_found":
            return self._response_builder.build_no_capability_found(
                context.response_id,
                context.task_id,
                context.session_id,
                "暂未接入该能力",
                "No capability found.",
                context.trace_id,
            )
        if confirmation is None:
            raise OrchestrationContractError("Waiting response requires a confirmation preview")
        if confirmation.capability_id != context.capability_id:
            raise OrchestrationContractError(
                "Confirmation preview capability differs from response"
            )
        if confirmation.target_system != target_system:
            raise OrchestrationContractError("Confirmation preview target differs from response")
        response = self._response_builder.build_confirm_card(
            context.response_id,
            context.task_id,
            context.session_id,
            "请确认提交操作",
            "Please confirm.",
            context.trace_id,
            payload=confirmation.to_payload(),
            target_system=target_system,
        )
        recovery = _mcp_recovery_reference(context.capability_id, execution.data)
        return response.model_copy(update={"data": recovery}) if recovery else response


def _normalize_intent_tag(value: str) -> str:
    return value.strip().casefold()


def _matches_intent_constraints(
    capability: CapabilitySpec,
    target_system: CapabilityTargetSystem | None,
    capability_type: CapabilityType | None,
) -> bool:
    if target_system is not None and capability.target_system != target_system:
        return False
    return capability_type is None or capability.type == capability_type


# The identity codes a leaf maps to binding_required (capability_gateway._map_adapter_status).
_BINDING_ERRORS = frozenset(
    {"identity_unbound", "identity_expired", "identity_revoked", "needs_binding_scope"}
)


def _workflow_execution_result(
    result: WorkflowRunResult,
    *,
    scope: EvaluationScope | None = None,
    capability: CapabilitySpec | None = None,
    arguments: dict[str, Any] | None = None,
) -> ExecutionResult:
    if result.status == "completed":
        evidence = None
        if capability is not None and required_postcondition_rule(capability.capability_id):
            try:
                OAReadOverviewOutput.model_validate(result.output, strict=True)
            except ValidationError:
                return ExecutionResult(
                    status="failed", error_code="adapter_payload_invalid", trace_id=result.trace_id,
                )
            if scope is not None and arguments is not None:
                try:
                    evidence = build_overview_evaluation_input(result, scope, arguments)
                except (ValueError, TypeError, OverflowError, RecursionError):
                    # Valid aggregation without a usable snapshot is never verification success.
                    evidence = None
        return ExecutionResult(
            status="completed",
            data=result.output,
            error_code=result.error_code,
            trace_id=result.trace_id,
            postcondition_input=evidence,
        )
    if result.status == "denied":
        return ExecutionResult(
            status="denied",
            error_code=result.error_code,
            trace_id=result.trace_id,
        )
    if result.status == "waiting_confirm":
        return ExecutionResult(
            status="waiting_user",
            data=_mcp_recovery_reference(result.workflow_id, result.output),
            error_code=result.error_code,
            trace_id=result.trace_id,
        )
    if result.status == "timeout":
        return ExecutionResult(
            status="timeout",
            error_code=result.error_code,
            trace_id=result.trace_id,
        )
    if result.status == "failed":
        # The read workflow collapses a leaf's binding_required into failed.
        # Restore the leaf's binding handback before Runtime chooses its terminal.
        return ExecutionResult(
            status=(
                "binding_required"
                if result.workflow_id == OVERVIEW_ID and result.error_code in _BINDING_ERRORS
                else "failed"
            ),
            data=_mcp_recovery_reference(result.workflow_id, result.output),
            error_code=result.error_code,
            trace_id=result.trace_id,
        )
    raise AssertionError("unsupported Workflow terminal status")


def _mcp_recovery_reference(
    capability_id: str, data: dict[str, Any] | None
) -> dict[str, Any] | None:
    if not capability_id.startswith("business.") or not isinstance(data, dict):
        return None
    operation_id, state = data.get("operation_id"), data.get("state")
    if (
        not isinstance(operation_id, str)
        or re.fullmatch(r"[a-f0-9]{32}", operation_id) is None
        or state
        not in {
            "READY",
            "WAITING_LOCAL_CONFIRM",
            "WAITING_EXTERNAL_CONFIRM",
            "SENDING",
            "UNKNOWN",
            "VERIFIED_SUCCESS",
            "FAILED",
            "CANCELLED",
            "EXPIRED",
        }
    ):
        return None
    return {"operation_id": operation_id, "state": state}


# O1 / N1. Golden GT-015 / GT-021 freeze "过期", "重新绑定" and "超时" in this copy.
_OA_IDENTITY_EXPIRED_MESSAGE = (
    "OA 登录已过期，自动重新登录未成功。"
    "请到“账号绑定”重新认证 OA 密码或重新绑定，或退出本系统后重新登录。"
)
_OA_UNREACHABLE_MESSAGES = {
    "adapter_timeout": "连接 OA 超时，请稍后再试；您的登录状态没有变化。",
    "adapter_http_500": "暂时无法连接 OA，请稍后再试；您的登录状态没有变化。",
}


def _identity_block_message(error_code: str | None) -> tuple[str, str]:
    if error_code == "identity_expired":
        return (
            "账号绑定或上游会话已过期，请重新认证或重新绑定后继续",
            "Identity binding or upstream session expired; reauthentication required.",
        )
    if error_code == "identity_revoked":
        return "账号绑定已撤销，请重新绑定后继续", "Identity binding revoked."
    return "需要绑定账号才能继续", "Identity binding required."


def _target_system_for_capability(capability_id: str) -> TargetSystem | None:
    if capability_id.startswith("business."):
        return "business_platform"
    if capability_id.startswith("oa."):
        return "oa"
    if capability_id.startswith("u8."):
        return "u8"
    if capability_id.startswith(("ivms.", "hikvision_ivms.")):
        return "hikvision_ivms"
    return None


def _confirm_card_payload(
    capability_id: str,
    arguments: Mapping[str, Any],
    capability: CapabilitySpec | None,
    target_system: TargetSystem | None,
) -> dict[str, Any]:
    payload = ConfirmCardPayload(
        capability_id=capability_id,
        operation_summary=_operation_summary(capability),
        target_system=target_system,
        field_names=_confirm_field_names(arguments, capability),
        displayed_argument_values=_displayed_argument_values(
            arguments,
            capability,
        ),
    )
    return payload.model_dump()


def _confirm_field_names(
    arguments: Mapping[str, Any],
    capability: CapabilitySpec | None,
) -> list[str]:
    if capability is None:
        return []
    properties = capability.input_schema.get("properties")
    if not isinstance(properties, dict):
        return []
    return sorted(key for key in arguments if key in properties)


def _displayed_argument_values(
    arguments: Mapping[str, Any],
    capability: CapabilitySpec | None,
) -> dict[str, str]:
    if capability is None:
        return {}
    properties = capability.input_schema.get("properties")
    if not isinstance(properties, dict):
        return {}

    displayed: dict[str, str] = {}
    for field_name in capability.displayable_argument_fields:
        if field_name not in properties or field_name not in arguments:
            continue
        value = arguments[field_name]
        if value is None or not isinstance(value, (str, int, float, bool)):
            continue
        rendered = str(value)
        if len(rendered) <= 200:
            displayed[field_name] = rendered
    return displayed


def _operation_summary(capability: CapabilitySpec | None) -> str:
    if capability is None:
        return ""
    return f"{capability.name}：{capability.short_description}"


def _format_capability_response(
    capability_id: str,
    data: dict[str, Any] | None,
) -> str:
    if not data:
        return "操作完成"

    if capability_id == OVERVIEW_ID:
        pending = data.get("pending", {})
        messages = data.get("messages", {})
        pending_titles = _joined_scalar_values(pending.get("workflows"), ("title",))
        message_titles = _joined_scalar_values(messages.get("messages"), ("title",))
        pending_text = (
            f"OA 待办 {pending['returned_count']} 条{_completeness_note(pending, '待办')}"
        )
        message_text = (
            f"系统消息返回 {messages['returned_count']} 条{_completeness_note(messages, '消息')}"
        )
        return "；".join((
            f"{pending_text}：{pending_titles}" if pending_titles else pending_text,
            f"{message_text}：{message_titles}" if message_titles else message_text,
        ))

    if capability_id == "oa.list_pending_workflows":
        workflows = data.get("workflows")
        count = len(workflows) if isinstance(workflows, list) else 0
        # Keep the conversational projection narrow: the dedicated to-do module
        # proves completeness upstream, while only titles belong in plain text.
        titles = _joined_scalar_values(workflows, ("title",))
        prefix = f"OA待办共{count}条{_completeness_note(data, '待办')}"
        return f"{prefix}: {titles}" if titles else prefix

    if capability_id == "oa.list_system_messages":
        messages = data.get("messages")
        count = len(messages) if isinstance(messages, list) else 0
        titles = _joined_scalar_values(messages, ("title",))
        prefix = f"OA系统消息返回{count}条{_completeness_note(data, '消息')}"
        return f"{prefix}: {titles}" if titles else prefix

    if capability_id == "oa.get_workflow_status":
        return _join_message_parts(
            "OA流程状态",
            data.get("workflow_id"),
            data.get("current_step"),
            data.get("approver"),
        )

    if capability_id == "u8.get_document_status":
        return _join_message_parts(
            "U8单据状态",
            data.get("document_no"),
            data.get("document_status"),
            data.get("amount"),
            data.get("currency"),
        )

    if capability_id == "u8.get_vendor_balance_summary":
        return _join_message_parts(
            "供应商余额",
            data.get("vendor_id"),
            data.get("vendor_name"),
            data.get("balance"),
            data.get("currency"),
        )

    if capability_id == "ivms.get_device_online_status":
        online_text = "在线" if data.get("online") is True else "离线"
        return _join_message_parts(
            "设备状态",
            data.get("device_id"),
            online_text,
            data.get("last_seen_at"),
        )

    if capability_id == "oa.submit_leave_request.confirmed_mock":
        return _join_message_parts(
            "已提交",
            data.get("draft_id"),
            data.get("workflow_id"),
            data.get("submit_status"),
        )

    return "操作完成"


def _completeness_note(data: dict[str, Any], noun: str) -> str:
    """Report completeness only when the producer actually claims it.

    A producer that omits ``is_complete`` makes no claim; calling the result
    incomplete there would state a fact we do not have.
    """

    is_complete = data.get("is_complete")
    if is_complete is True:
        return "（结果完整）"
    if is_complete is False:
        return f"（结果不完整，可能还有更多{noun}）"
    return ""


def _join_message_parts(*parts: Any) -> str:
    return " ".join(str(part) for part in parts if part is not None and part != "")


def _joined_scalar_values(value: Any, keys: tuple[str, ...]) -> str:
    values: list[str] = []
    if isinstance(value, dict):
        for key in keys:
            item = value.get(key)
            if item is not None and not isinstance(item, (dict, list)):
                values.append(str(item))
    elif isinstance(value, list):
        for item in value:
            values.append(_joined_scalar_values(item, keys))
    return " ".join(item for item in values if item)


__all__ = ("AgentOrchestrationAdapter",)
