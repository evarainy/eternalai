"""Settle current, authorized V2 reads, including owner-bound source continuations."""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections import defaultdict
from collections.abc import Collection, Sequence
from decimal import Decimal
from typing import Any

from app.chat_sources import (
    COMPOSITE_READ_SOURCES,
    LOCAL_READS,
    ChatReadCancelled,
    ChatReadRequest,
    MultiSourceResult,
    SourceAction,
    SourceBranch,
    SourceBranchStatus,
    SourceClarification,
    SourceReadView,
    SourceRetention,
    chat_read_request,
    has_personal_number,
    mcp_page_coverage,
    source_branch_text,
    source_retention,
)
from app.credential_markers import has_credential_assignment, has_display_text_credential_marker
from app.evidence.disclosure_gate import DisclosureCandidate
from app.infra.orchestration.agentscope_read_tools import (
    AgentScopeRuntimeDependencies,
    ReadEvidenceDataset,
    ReadToolScope,
    TurnReadEvidence,
    session_matches,
    shanghai_timestamp,
)
from app.infra.orchestration.agentscope_runtime.ledger import (
    Clarify,
    LedgerExecution,
    TurnLedger,
    Unsupported,
)
from app.infra.orchestration.agentscope_runtime.toolkit import CONTROL_TOOLS
from app.infra.orchestration.main_assistant import matter_context
from app.infra.orchestration.main_assistant.matter_context import (
    MatterContext,
    confirmed_scope,
    current_grant,
    denied_keys,
    disclosure_scope,
)
from app.infra.orchestration.main_assistant.policy import uses_v2
from app.ports.conversation_history import MatterSummary, turn_delivery
from app.ports.response_envelope import ResponseEnvelope, ResponseEnvelopeStatus

_LOG = logging.getLogger("uvicorn.error.main_assistant")
_PROTOCOL = re.compile(
    r"<(?:tool_call|tool_code|function(?:=|>))|(?:^|\s)tool_code>"
    r"|<\|(?:tool_call|tool_calls|function_call|assistant|observation|begin_of_tool)",
    re.I,
)
_BASE_CALL = re.compile(
    r"""(?:["'](?:name|function)["']\s*:\s*["']|(?:^|[\s(]))([\w.-]+)(?=["']|\s*\()"""
)
_CALL = re.compile(
    r"""(?:["'](?:name|function)["']\s*[:：]\s*["']|(?:^|[\s(（：、，。；,;:]))"""
    r"""([\w.-]+)(?=["']|\s*[(（])"""
    r"|(?<![a-zA-Z0-9_])([a-zA-Z0-9_-]+__[a-zA-Z0-9_-]+)(?![a-zA-Z0-9_])"
    r"|[\x60（]\s*([A-Za-z0-9_-]+[._][A-Za-z0-9_.-]+)\s*(?=[\x60）])"
)
_NUMBER = r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_UNIT = r"人次|人|辆次|辆|万元|亿元|元|%|件|项|条|天|日|家|名额|个"
_QUANTITY = re.compile(rf"({_NUMBER})\s*({_UNIT})")
_FULL_DATE = re.compile(
    r"(?<!\d)(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?!\d)|"
    r"(?:\d{4}年)?\d{1,2}月\d{1,2}"
    rf"(?:日|(?!\d|[.,]\d|\s*(?:{_UNIT}))))"
)
_ORDINAL = re.compile(
    r"(?m)^[ \t]*(?:#+[ \t]*[一二三四五六七八九十\d]+|\d+)[ \t]*(?:[、)]|\.(?!\d))"
)
_CELL = re.compile(rf"(?<=\|)[ \t]*({_NUMBER})[ \t]*(?=\|)")
_SOURCE_CLAIM = re.compile(
    r"(?:数据|结果)来自|来源[*_]*[:：]"
    r"|(?:根据|经查|已查(?:询)?)(?:当前|今日|今天|昨日|昨天|最新)?"
    r"[^，。；\n]{0,12}(?:系统|日报|快照|数据|记录)"
)
_LIMIT_OR_QUESTION = re.compile(r"无法查询|不支持|未取得|请先|请提供|请问|需要您|暂不支持")


def ungrounded_numbers(text: str, *, user_text: str = "") -> tuple[str, ...]:
    """Called only before any business branch. Dates never authorize their component numbers."""
    def clean(value: str) -> str:
        normalized = unicodedata.normalize("NFKC", value).replace("*", "").replace("_", "")
        return _ORDINAL.sub("", _FULL_DATE.sub(" ", normalized))

    def number(value: str) -> Decimal:
        return Decimal(value.replace(",", ""))

    user = clean(user_text)
    quantities = {(number(m[1]), m[2]) for m in _QUANTITY.finditer(user)}
    bare = {number(m[0]) for m in re.finditer(_NUMBER, _QUANTITY.sub(" ", user))}
    known = bare | {value for value, _ in quantities}
    answer = clean(text)
    unknown = [
        str(value) for m in _QUANTITY.finditer(answer)
        if (value := number(m[1])) not in bare and (value, m[2]) not in quantities
    ]
    unknown.extend(
        str(value) for m in _CELL.finditer(answer) if (value := number(m[1])) not in known
    )
    return tuple(dict.fromkeys(unknown))


def ungrounded_claim(text: str, *, user_text: str = "") -> bool:
    return bool(ungrounded_numbers(text, user_text=user_text)) or any(
        _SOURCE_CLAIM.search(sentence)
        for sentence in re.split(r"[。！？；!?;\n]", text)
        if not _LIMIT_OR_QUESTION.search(sentence)
    )


_SAFE_ERRORS = frozenset({
    "erp_invalid_dept", "erp_invalid_query", "u8_captcha_required",
    "u8_fiscal_year_unavailable", "u8_budget_no_scheme", "tijian_not_found",
    "needs_binding_scope", "detail_not_requested",
})
_BARE_CONTROL = re.compile(
    r"(?<![a-zA-Z0-9_])(?:clarify_branch|catalog__explore|compute_evidence_table|"
    r"activate_tool_group|reset_tools|" + "|".join(map(re.escape, CONTROL_TOOLS))
    + r")(?![a-zA-Z0-9_])",
    re.I,
)
_DENIED = frozenset(
    {
        "policy_denied",
        "identity_unbound",
        "identity_revoked",
        "identity_expired",
        "needs_binding_scope",
        "source_session_required",
        "source_account_mismatch",
        "u8_captcha_required",
        "upstream_permission_denied",
        "source_not_configured",
    }
)
_INCOMPLETE = "本轮查询未全部完成，未取得的结果仍未知。"


def _names(ledger: TurnLedger, exposed_names: Collection[str]) -> set[str]:
    names = set(exposed_names)
    for call in ledger.calls.values():
        names.update(call.tool_digests)
    for name in tuple(names):
        capability = ledger.business_tools.get(name, name.replace("__", "."))
        names.update((capability, capability.rsplit(".", 1)[-1]))
    return names


def _unsafe_reason(text: str, names: set[str]) -> str | None:
    request = chat_read_request.get()
    pattern = _BASE_CALL if request and not uses_v2(request) else _CALL
    for value in (text, "".join(text.split())):
        if has_display_text_credential_marker(value) or has_credential_assignment(value):
            return "credential"
        if has_personal_number(value):
            return "personal_number"
        if _PROTOCOL.search(value) or (pattern is _CALL and _BARE_CONTROL.search(value)):
            return "protocol_shell"
        if any(name in names for match in pattern.finditer(value) for name in match.groups()):
            return "exposed_tool"
    return None


def _unsafe(text: str, names: set[str]) -> bool:
    return _unsafe_reason(text, names) is not None


def safe_progress_text(text: str, ledger: TurnLedger) -> bool:
    return not _unsafe(text, _names(ledger, ()))


def _field_present(value: Any, path: list[str]) -> bool:
    if not path:
        # A null value still discloses that this field exists.
        return True
    if isinstance(value, list):
        return any(_field_present(item, path) for item in value)
    return isinstance(value, dict) and path[0] in value and _field_present(value[path[0]], path[1:])


def _keys(deps: AgentScopeRuntimeDependencies, data: ReadEvidenceDataset) -> set[str]:
    result = {data.source}
    prefix = data.source + "."
    for rule in matter_context.disclosure_rules(deps).forbidden_sets:
        for key in rule:
            if key.startswith(prefix) and _field_present(
                data.projection,
                key.removeprefix(prefix).split("."),
            ):
                result.add(key)
    return result


def _dimensions(request: ChatReadRequest, meta: dict[str, Any]) -> dict[str, str]:
    source = confirmed_scope(meta.get("source_confirmed_scope") or {})
    summary = confirmed_scope(meta.get("summary_confirmed_scope") or {})
    if not uses_v2(request):
        return source or summary
    if not {"date", "date_from", "date_to"}.intersection(source):
        source.update({k: summary[k] for k in ("date", "date_from", "date_to") if k in summary})
    if source.get("date_from") and source["date_from"] == source.get("date_to"):
        source["date"] = source.pop("date_from")
        del source["date_to"]
    return source


async def blocked_tasks(
    deps: AgentScopeRuntimeDependencies,
    scope: ReadToolScope,
    request: ChatReadRequest,
    ledger: TurnLedger,
    evidence: TurnReadEvidence,
    *,
    pre_model: bool,
    export_task: str | None = None,
) -> frozenset[str]:
    """Recheck the selected export or all results, including parents of calculations."""
    if (
        request.session_id != scope.session_id
        or not session_matches(scope)
        or not await request.active()
    ):
        request.invalidated = True
        raise ChatReadCancelled("session_invalid")
    delivery = turn_delivery.get()
    history = delivery.hydrated_summary if delivery else None
    batches: dict[str, list[tuple[str, DisclosureCandidate]]] = defaultdict(list)
    blocked: set[str] = set()
    executions = {item.task_id: item for item in ledger.executions}
    for task_id, record in tuple(evidence.by_task.items()):
        if export_task is not None and task_id != export_task:
            continue
        data = record.dataset
        item = executions.get(task_id)
        if (
            not isinstance(data, ReadEvidenceDataset)
            or item is None
            or (record.tenant_id, record.ai_user_id, record.session_id, record.turn_id)
            != (scope.tenant_id, scope.ai_user_id, scope.session_id, ledger.turn_id)
            or data.source != item.capability_id
            or data.version != item.capability_version
        ):
            blocked.add(task_id)
            continue
        dimensions = _dimensions(request, data.display_meta)
        grant = await current_grant(
            deps,
            scope,
            request,
            data.source,
            dimensions,
            fingerprint=item.exposed_fingerprint,
        )
        if (
            not grant
            or (delivery and delivery.grants.setdefault(task_id, grant) != grant)
            or pre_model
            and data.temporary
        ):
            blocked.add(task_id)
            continue
        group = disclosure_scope(dimensions)
        for key in _keys(deps, data):
            batches[group].append(
                (
                    task_id,
                    DisclosureCandidate(key, data.permissions, scope_key=group),
                )
            )
    # One atomic decision per statistical scope. Page numbers and model-requested
    # filters never partition what the same audience can infer from the result.
    for group, pairs in batches.items():
        prior = frozenset[str]()
        if history and disclosure_scope(history.source_confirmed_scope) == group:
            prior = matter_context.history_keys(deps, history.capability_id)
        denied = await denied_keys(
            deps,
            scope,
            tuple(c for _, c in pairs),
            pre_model=pre_model,
            history=prior,
        )
        blocked.update(task_id for task_id, candidate in pairs if candidate.key in denied)
    if not await request.active():
        raise ChatReadCancelled("session_invalid")
    return frozenset(blocked)


async def check_delivery(
    deps: AgentScopeRuntimeDependencies,
    scope: ReadToolScope,
    request: ChatReadRequest,
    ledger: TurnLedger,
    evidence: TurnReadEvidence,
    *,
    text: str,
    exposed_names: Collection[str],
) -> bool:
    """For deterministic terminal cards. The caller supplies only their visible fields."""
    return not _unsafe(text, _names(ledger, exposed_names)) and not await blocked_tasks(
        deps,
        scope,
        request,
        ledger,
        evidence,
        pre_model=False,
    )


def _branch(
    ledger: TurnLedger,
    item: LedgerExecution,
    branch_id: str,
    dataset: ReadEvidenceDataset | None,
    *,
    denied: bool,
) -> SourceBranch:
    cid = item.capability_id
    name = next((name for name, key in ledger.business_tools.items() if key == cid), "")
    source = ledger.read_sources.get(name, COMPOSITE_READ_SOURCES.get(cid, cid.partition(".")[0]))
    definition = LOCAL_READS.get(cid)
    target = definition.spec.name if definition else ledger.read_labels.get(cid, source)
    retention: SourceRetention = (
        "temporary" if dataset and dataset.temporary else source_retention(cid)
    )
    view = SourceReadView(summary="该来源未能完成查询。")
    error: str | None = item.execution.error_code
    status: SourceBranchStatus = "failed"
    completed = item.execution.status == "completed" and not error
    if denied or (completed and not dataset):
        status = "blocked"
        error = "policy_denied" if denied else "adapter_missing_required_field"
        view.summary = "当前权限或证据不足，无法展示该来源。"
    else:
        payload = item.envelope.data or {}
        if definition and "summary" in payload:
            view = SourceReadView.model_validate(payload)
            if dataset and "data" not in dataset.projection:
                # A summary-only capability has no approved structured fields.
                view.data = None
        elif completed:
            data = dict(payload)
            reference = data.pop("source_page_reference", None)
            view = SourceReadView(
                summary=item.envelope.message,
                data=data,
                read_at=item.read_at,
                coverage=mcp_page_coverage(data) if source == "business_platform" else None,
            )
            if isinstance(reference, str):
                view.actions.append(
                    SourceAction(
                        kind="next_page",
                        label="继续查询下一页",
                        reference=reference,
                    )
                )
        error = view.error_code or error
        if completed and not error:
            status = "stale" if view.stale else "completed"
        elif item.execution.status == "timeout":
            status = "timeout"
        elif item.execution.status in {"binding_required", "denied"} or error in _DENIED:
            status = "blocked"
    allowed = status in {"completed", "stale"}
    return SourceBranch(
        id=branch_id,
        source=source,
        target=target,
        capability_id=cid,
        capability_version=item.capability_version,
        status=status,
        error_code=error,
        summary=view.summary
        if allowed or (
            definition and view.error_code in _SAFE_ERRORS
            and item.execution.error_code not in {"policy_denied", "upstream_permission_denied"}
        )
        else "该来源未能完成查询。",
        scope=view.scope if allowed else {},
        observed_at=view.observed_at if allowed else None,
        read_at=view.read_at or item.read_at,
        data=view.data if allowed else None,
        coverage=view.coverage if allowed else None,
        actions=view.actions
        if allowed
        else [
            action if action.kind == "u8_verify"
            else SourceAction(kind="clarify_scope", label="选择查询范围")
            for action in view.actions if action.kind == "u8_verify"
            or (action.kind == "clarify_scope" and error == "needs_binding_scope")
        ],
        retention=retention,
        display_meta=(
            dataset.display_meta if allowed and dataset and retention == "normal" else None
        ),
    )


def _branches(
    ledger: TurnLedger,
    evidence: TurnReadEvidence,
    blocked: frozenset[str],
    names: set[str],
) -> list[SourceBranch]:
    branches = list(ledger.blocked_read_branches)
    for index, item in enumerate(ledger.executions, 1):
        record = evidence.by_task.get(item.task_id)
        data = record.dataset if record else None
        branch = _branch(
            ledger,
            item,
            item.branch_id or f"read-{index}",
            data if isinstance(data, ReadEvidenceDataset) else None,
            denied=item.task_id in blocked,
        )
        if _unsafe(branch.model_dump_json(exclude={"actions": {"__all__": {"reference"}}}), names):
            branch = _branch(ledger, item, branch.id, None, denied=True)
        branches.append(branch)
    represented = {branch.id for branch in branches}
    for failure in ledger.failures:
        branch_id = ledger.read_call_order.get(failure.call_id)
        cid = ledger.business_tools.get(failure.name)
        if not branch_id or not cid or branch_id in represented:
            continue
        represented.add(branch_id)
        branches.append(
            SourceBranch(
                id=branch_id,
                target=ledger.read_labels.get(cid, "查询"),
                source=ledger.read_sources.get(failure.name, cid.partition(".")[0]),
                capability_id=cid,
                capability_version=None,
                status="blocked" if failure.error_code in _DENIED else "failed",
                error_code=failure.error_code,
                summary="该项查询未执行。",
                retention=source_retention(cid),
            )
        )
    order = {branch: i for i, branch in enumerate(ledger.read_call_order.values())}
    digests = {item.branch_id: item.args_digest for item in ledger.executions if item.branch_id}
    seen: set[tuple[str | None, str, str, str | None, str | None]] = set()
    result = []
    for branch in sorted(branches, key=lambda b: order.get(b.id, len(order))):
        if (
            branch.status in {"blocked", "failed", "timeout"}
            and branch.error_code != "batch_overflow"
        ):
            suffix = None
            if branch.error_code not in _DENIED and branch.error_code not in {
                "duplicate_call", "duplicate_success_call",
            }:
                suffix = digests.get(branch.id) or branch.summary
            key = (branch.capability_id, branch.target, branch.status, branch.error_code, suffix)
            if key in seen:
                continue
            seen.add(key)
        result.append(branch)
    return result


def _summary(
    request: ChatReadRequest,
    context: MatterContext | None,
    ledger: TurnLedger,
    evidence: TurnReadEvidence,
    branches: Sequence[SourceBranch],
) -> MatterSummary | None:
    delivery = turn_delivery.get()
    if request.temporary or not delivery:
        return None
    reads = {item.branch_id: item for item in ledger.executions}
    candidate = None
    for branch in reversed(branches):
        item = reads.get(branch.id)
        if (
            branch.status != "completed"
            or branch.retention != "normal"
            or not item
            or item.capability_id not in LOCAL_READS
            or not branch.display_meta
        ):
            continue
        grant = delivery.grants.get(item.task_id)
        record = evidence.by_task.get(item.task_id)
        if not grant or not record or not record.dataset.permissions.allow_persist:
            continue
        dimensions = _dimensions(request, branch.display_meta)
        if not dimensions:
            continue
        # Record only a confirmed correction, never a free-text extract of the question.
        previous = delivery.hydrated_summary
        correction = None
        if (
            previous
            and previous.capability_id == item.capability_id
            and re.search(r"更正|改为|改成|应该是|说错了|不是.+是", request.original_message)
        ):
            changed = {
                key: value
                for key, value in dimensions.items()
                if previous.source_confirmed_scope.get(key) != value
            }
            if changed:
                correction = json.dumps(changed, ensure_ascii=False)
        if candidate and (
            candidate.capability_id != item.capability_id
            or candidate.source_confirmed_scope != dimensions
        ):
            return None
        candidate = MatterSummary(
            capability_id=item.capability_id,
            source_confirmed_scope=dimensions,
            observed_at=branch.observed_at,
            first_line=branch.summary.partition("\n")[0][:160],
            correction=correction,
            binding_version=grant,
            knowledge_version_id=(
                context.snapshot.version_id if context and context.snapshot else ""
            ),
        )
        if not uses_v2(request):
            break
    return candidate


def _branch_text(branch: SourceBranch) -> str:
    if branch.retention == "normal":
        return source_branch_text(branch.model_copy(update={
            "observed_at": shanghai_timestamp(branch.observed_at),
            "read_at": shanghai_timestamp(branch.read_at),
        }))
    if branch.status != "completed" and branch.error_code in _SAFE_ERRORS:
        return branch.summary
    if branch.status != "completed":
        return "临时查询结果仅供本轮查看。"
    coverage = branch.coverage
    count = coverage.returned_count if coverage else None
    if count is None and isinstance(items := (branch.data or {}).get("items"), list):
        count = len(items)
    text = "临时查询已完成" if count is None else f"临时查询本次返回 {count} 条"
    if coverage and coverage.has_more:
        text += "，尚有后续记录"
    elif coverage and coverage.truncated:
        text += "，结果不完整"
    return text + "，仅供本人本轮查看。"


def _answer(
    deps: AgentScopeRuntimeDependencies,
    scope: ReadToolScope,
    request: ChatReadRequest,
    ledger: TurnLedger,
    branches: list[SourceBranch],
    text: str | None,
    clarification: SourceClarification | None,
    partial: bool,
) -> ResponseEnvelope:
    status: ResponseEnvelopeStatus = "completed"
    payload = None
    if branches:
        delivered = [b for b in branches if b.status in {"completed", "stale"}]
        complete = (
            not partial
            and not clarification
            and all(
                b.status == "completed" and not b.error_code
                and not (b.coverage and (b.coverage.has_more or b.coverage.truncated
                                        or (b.coverage.page or 1) > 1))
                and (b.display_meta or {}).get("coverage_4d", {}).get("raw_row_coverage")
                != "partial_fuzzy"
                for b in branches
            )
            and (not request.temporary or any(b.retention == "temporary" for b in branches))
        )
        if not delivered and not clarification:
            status = "blocked"
        result = MultiSourceResult(
            branches=branches,
            retention="temporary" if request.temporary else "normal",
            completion="complete" if complete else "partial" if delivered else "none",
            clarification=clarification,
        )
        payload = result.model_dump(mode="json")
        lines = [_branch_text(b) for b in branches if b.status != "not_run"]
        if clarification:
            lines.append(clarification.question)
        fallback = "\n".join(lines) or _INCOMPLETE
        if not delivered or request.temporary:
            text = None
    elif isinstance(ledger.terminal, Unsupported):
        status = "no_capability_found"
        fallback = "当前可用能力无法完成这项请求。"
        text = None
    elif isinstance(ledger.terminal, Clarify) and text:
        fallback = text
    else:
        fallback = _INCOMPLETE
        if not text or partial or ledger.model_error or ledger.failures:
            status = "failed"
            text = None
    if request.temporary and not payload:
        payload = MultiSourceResult(
            completion="none",
            branches=[],
            retention="temporary",
            clarification=clarification,
        ).model_dump(mode="json")
    message = text or fallback
    if partial and message != _INCOMPLETE:
        message += "\n" + _INCOMPLETE
    return deps.response_builder.build_message(
        ledger.response_id,
        ledger.task_id,
        scope.session_id,
        message,
        fallback,
        ledger.trace_id,
        status=status,
        data=payload,
    )


def _segments(text: str) -> list[str]:
    """Use complete paragraphs, avoiding a new permission round trip per token."""
    parts = text.splitlines(keepends=True)
    if len(parts) > 4:
        return [*parts[:3], "".join(parts[3:])]
    return parts


async def settle(
    deps: AgentScopeRuntimeDependencies,
    scope: ReadToolScope,
    request: ChatReadRequest,
    ledger: TurnLedger,
    evidence: TurnReadEvidence,
    *,
    text: str | None,
    context: MatterContext,
    run_id: str = "",
    exposed_names: Collection[str],
    clarifications: Sequence[SourceClarification] = (),
    partial: bool = False,
) -> ResponseEnvelope:
    await request.emit("checking", label="核对披露范围")
    names = _names(ledger, exposed_names)
    if isinstance(ledger.terminal, Clarify):
        text = ledger.terminal.question
    if text and (reason := _unsafe_reason(text, names)):
        _LOG.warning("v2_delivery text_withheld run_id=%s reason=%s", run_id, reason)
        text = None
        ledger.model_error = "tool_protocol_text"
    blocked = await blocked_tasks(deps, scope, request, ledger, evidence, pre_model=False)
    branches = _branches(ledger, evidence, blocked, names)
    if (
        text and not ledger.executions and not branches
        and not isinstance(ledger.terminal, (Clarify, Unsupported))
        and not clarifications
        and ungrounded_claim(text, user_text=request.original_message)
    ):
        _LOG.warning("v2_delivery text_withheld run_id=%s reason=ungrounded_claim", run_id)
        text = None
        ledger.model_error = "ungrounded_claim"
    if any(b.retention == "temporary" for b in branches):
        request.temporary = request.record_blocked = True
    known = {b.id: b for b in branches}
    clarification = next(
        (
            c
            for c in clarifications
            if c.branch_id and c.branch_id in known and known[c.branch_id].retention == "temporary"
        ),
        next(iter(clarifications), None),
    )
    if clarification and _unsafe(clarification.question, names):
        clarification = clarification.model_copy(update={"question": "请补充该项查询所需信息。"})
    if clarification and clarification.branch_id not in known:
        clarification = None
    if blocked or any(b.error_code == "policy_denied" for b in branches):
        # Free text has no reliable provenance after a permission change.
        text = None
        request.record_blocked = True
    envelope = _answer(
        deps,
        scope,
        request,
        ledger,
        branches,
        text,
        clarification,
        partial,
    )
    if (
        envelope.status == "completed"
        and not request.temporary
        and request.progress
        and request.progress_version == 2
        and not _unsafe(envelope.message, names)
    ):
        released = ""
        for index, segment in enumerate(_segments(envelope.message), 1):
            if _unsafe(segment, names) or _unsafe(released + segment, names):
                break
            denied = await blocked_tasks(deps, scope, request, ledger, evidence, pre_model=False)
            if denied - blocked:
                blocked |= denied
                break
            await request.emit(
                "segment_released",
                segment_id=f"{ledger.turn_id}-{index}",
                text=segment,
            )
            released += segment
    final = await blocked_tasks(deps, scope, request, ledger, evidence, pre_model=False)
    if blocked or final:
        blocked |= final
        request.record_blocked = True
        branches = _branches(ledger, evidence, blocked, names)
        envelope = _answer(deps, scope, request, ledger, branches, None, clarification, True)
        _LOG.warning("v2_delivery withheld_tasks=%d", len(blocked))
    if _unsafe(envelope.message, names) or _unsafe(envelope.fallback_text, names):
        request.record_blocked = True
        envelope = deps.response_builder.build_message(
            ledger.response_id,
            ledger.task_id,
            scope.session_id,
            _INCOMPLETE,
            _INCOMPLETE,
            ledger.trace_id,
            status="failed",
        )
    delivery = turn_delivery.get()
    if (
        delivery
        and envelope.status == "completed"
        and not request.temporary
        and not blocked
        and not clarification
    ):
        delivery.matter_summary = _summary(request, context, ledger, evidence, branches)
        if not request.record_blocked:
            delivery.pending_writes = evidence
    if not delivery or delivery.pending_writes is not evidence:
        evidence.take_pending(persist=False)
    return envelope


async def stage_legacy_summary(
    deps: AgentScopeRuntimeDependencies,
    scope: ReadToolScope,
    request: ChatReadRequest,
    ledger: TurnLedger,
    envelope: ResponseEnvelope,
) -> None:
    """Experiment parity: only retain a scope actually delivered and confirmed upstream."""
    delivery = turn_delivery.get()
    if (
        not delivery
        or request.temporary
        or envelope.status != "completed"
        or not request.policy
        or not request.policy.hard_readonly_experiment
        or not envelope.data
        or envelope.data.get("kind") != "multi_source_result"
    ):
        return
    result = MultiSourceResult.model_validate(envelope.data)
    if result.retention != "normal" or result.clarification:
        return
    names = _names(ledger, ())
    for item in reversed(ledger.executions):
        branch = next(
            (
                b
                for b in result.branches
                if b.id == item.branch_id
                and b.status == "completed"
                and b.retention == "normal"
                and b.capability_id == item.capability_id
            ),
            None,
        )
        if not branch or _unsafe(branch.summary, names):
            continue
        for evidence in ledger.unrestricted_evidence:
            record = evidence.by_task.get(item.task_id)
            if not record or not isinstance(record.dataset, ReadEvidenceDataset):
                continue
            if item.task_id in await blocked_tasks(
                deps,
                scope,
                request,
                ledger,
                evidence,
                pre_model=False,
            ):
                continue
            approved = branch.model_copy(update={"display_meta": record.dataset.display_meta})
            delivery.matter_summary = _summary(
                request,
                None,
                ledger,
                evidence,
                [approved],
            )
            if delivery.matter_summary:
                return
