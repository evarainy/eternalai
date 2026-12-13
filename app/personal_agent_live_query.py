"""The fixed personal-agent grant catalog and its input contract."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.chat_sources import LOCAL_READS
from app.credential_markers import has_credential_assignment, has_credential_marker
from app.ports.personal_agents import (
    LiveQuerySourceSystem,
    PersonalAgentError,
    QueryCapabilityOption,
    QuerySourceScopeKind,
)

_FISCAL_YEAR = "^[0-9]{4}$"
_H = r"[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]"
_CREDENTIAL_KEY = (
    r"(?:password|passwd|secret|token|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|api[_-]?key|session[_-]?id|sessionid|session[_-]?key|"
    r"jsessionid|cookie|authorization|pin|密码|口令|验证码)"
)
_CREDENTIAL_KEY_RE = re.compile(rf"(?i)(?<![A-Za-z0-9_]){_CREDENTIAL_KEY}(?![A-Za-z0-9_])")
_CHINESE_CREDENTIAL_ASSIGNMENT = re.compile(
    rf"""(?i)(?<![A-Za-z0-9_])(["'“‘]?(?:密码|口令|验证码|PIN)["'”’]?{_H}*+"""
    rf"""(?:[是为]{_H}*+(?:[:：=＝]\s*+)?|[:：=＝]\s*+))"""
    r"""(?!\*{3}(?:$|[\s,，。；;！？\]\}\)'"”’]))"""
    r"""(?:"[^"\r\n]+"|'[^'\r\n]+'|“[^”\r\n]+”|‘[^’\r\n]+’|[^\s,，。；、！？\]\}\)'"”’]+)"""
)
_BEARER_TOKEN = re.compile(
    r"""(?i)(?<![A-Za-z0-9_])(bearer[ \t]++)"""
    r"""(?!\*{3}(?:$|[\s,，。；;\]\}\)'"”’]))([A-Za-z0-9._~+/=-]+)"""
)
_AUTH_HEADER = re.compile(
    r"(?i)(?<![A-Za-z0-9_])((?:authorization|cookie)[ \t]*+[:：][ \t]*+)"
    r"(?!\*{3}(?:[ \t]*+$|[\r\n]))(\S[^\r\n]*)"
)
_CREDENTIAL_KV = re.compile(
    rf"""(?i)(?<![A-Za-z0-9_])(["'“‘]?{_CREDENTIAL_KEY}["'”’]?[ \t]*+[:：=＝]\s*+)"""
    r"""(?!\*{3}(?:$|[\s,，。；;\]\}\)'"”’]))"""
    r"""(?:"[^"\r\n]+"|'[^'\r\n]+'|“[^”\r\n]+”|‘[^’\r\n]+’|[^\s,，。；;\]\}\)'"”’]+)"""
)
_JWT_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}(?![A-Za-z0-9_-])"
)


def has_actual_credential_leak(value: str) -> bool:
    return (
        _CHINESE_CREDENTIAL_ASSIGNMENT.search(value) is not None
        or _BEARER_TOKEN.search(value) is not None
        or _AUTH_HEADER.search(value) is not None
        or _CREDENTIAL_KV.search(value) is not None
        or _JWT_TOKEN.search(value) is not None
    )


def mask_actual_credentials(value: str) -> str:
    masked = _CHINESE_CREDENTIAL_ASSIGNMENT.sub(r"\g<1>***", value)
    masked = _AUTH_HEADER.sub(r"\g<1>***", masked)
    masked = _BEARER_TOKEN.sub(r"\g<1>***", masked)
    masked = _CREDENTIAL_KV.sub(r"\g<1>***", masked)
    return _JWT_TOKEN.sub("***", masked)


def strip_credential_values(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): strip_credential_values(item)
            for key, item in value.items()
            if not (has_credential_marker(str(key)) or _CREDENTIAL_KEY_RE.search(str(key)))
        }
    if isinstance(value, list):
        return [strip_credential_values(item) for item in value]
    return mask_actual_credentials(value) if isinstance(value, str) else value


@dataclass(frozen=True, slots=True)
class LiveQuerySource:
    name: str
    description: str
    scope_kind: QuerySourceScopeKind
    capabilities: tuple[QueryCapabilityOption, ...]
    scope_properties: dict[str, Any]

    @property
    def binding_required(self) -> bool:
        return self.scope_kind == "owner_binding"


def _option(capability_id: str) -> QueryCapabilityOption:
    spec = LOCAL_READS[capability_id].spec
    return QueryCapabilityOption(
        capability_id=capability_id, name=spec.name, description=spec.short_description,
    )


def _source(
    name: str, description: str, scope_kind: QuerySourceScopeKind,
    *capabilities: str | QueryCapabilityOption, scope: dict[str, Any] | None = None,
) -> LiveQuerySource:
    return LiveQuerySource(
        name, description, scope_kind,
        tuple(_option(item) if isinstance(item, str) else item for item in capabilities),
        scope or {},
    )


LIVE_QUERY_SOURCES: dict[LiveQuerySourceSystem, LiveQuerySource] = {
    "u8": _source(
        "U8 财务", "查询经办人当前 U8 账套的预算执行情况。", "owner_binding", "u8.get_budget",
        scope={"fiscal_year": {"type": "string", "pattern": _FISCAL_YEAR}},
    ),
    "oa": _source(
        "OA 办公", "查询经办人 OA 账号可见的待办、公文和系统消息。", "owner_binding",
        QueryCapabilityOption(
            capability_id="oa.list_pending_workflows", name="OA 待办流程",
            description="查询 OA 待办流程及数量。",
        ),
        QueryCapabilityOption(
            capability_id="oa.list_system_messages", name="OA 系统消息",
            description="查询 OA 系统消息及结果覆盖情况。",
        ),
        "oa.list_pending_documents",
    ),
    "zhyw": _source(
        "综合业务平台", "查询经办人综合业务账号可见的业务数据。", "owner_binding",
        "zhyw.get_summary", "zhyw.list_todos", "zhyw.search_inmates", "zhyw.drilldown",
    ),
    "zhzx": _source(
        "指挥中心", "查询经办人指挥中心账号可见的业务数据。", "owner_binding",
        "zhzx.get_situation", "zhzx.list_daily_reports", "zhzx.get_duty_roster",
        "zhzx.list_duty_logs", "zhzx.list_supervision", "zhzx.list_hazards", "zhzx.list_reports",
    ),
    "menjin": _source(
        "门禁", "查询本单位接入的门禁只读服务范围。", "system_scope",
        "menjin.list_gates", "menjin.get_stats", "menjin.get_in_prison", "menjin.search_access",
    ),
    "erp": _source(
        "ERP 生产管理", "查询本单位接入的 ERP 只读服务范围。", "system_scope",
        "erp.get_period", "erp.get_task_progress", "erp.get_output_total",
        "erp.list_daily_progress", "erp.list_line_progress", "erp.list_line_products",
        "erp.search_stage_targets", "erp.get_duty", "erp.get_staff_counts",
        scope={"dept": {"type": "string", "minLength": 1, "maxLength": 32}},
    ),
    "tijian": _source(
        "体检", "查询本单位接入的体检只读服务范围。", "system_scope",
        "tijian.list_events", "tijian.get_event", "tijian.get_stats", "tijian.list_registrations",
    ),
}


def validate_live_query_grant_input(
    source_system: LiveQuerySourceSystem,
    allowed_capabilities: Sequence[str],
    scope_constraints: Mapping[str, str],
) -> tuple[list[str], dict[str, str]]:
    source = LIVE_QUERY_SOURCES.get(source_system)
    if source is None:
        raise PersonalAgentError("personal_agent_query_source_invalid", 422)
    allowed = {option.capability_id for option in source.capabilities}
    if not allowed_capabilities or any(cap not in allowed for cap in allowed_capabilities):
        raise PersonalAgentError("personal_agent_query_capabilities_invalid", 422)
    if scope_constraints.keys() - source.scope_properties.keys():
        raise PersonalAgentError("personal_agent_query_scope_invalid", 422)
    normalized: dict[str, str] = {}
    for key, value in scope_constraints.items():
        if not isinstance(value, str) or has_credential_marker(value) or (
            has_credential_assignment(value)
        ) or (
            key == "fiscal_year" and re.fullmatch(_FISCAL_YEAR, value) is None
        ) or (key == "dept" and (not value.strip() or len(value.strip()) > 32)):
            raise PersonalAgentError("personal_agent_query_scope_invalid", 422)
        normalized[key] = value.strip()
    return list(dict.fromkeys(allowed_capabilities)), normalized
