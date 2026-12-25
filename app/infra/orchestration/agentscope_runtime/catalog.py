"""Visible catalog of one M1 turn, as native tools in AgentScope tool groups.

Visibility copies the legacy Runtime rule (an unsafe id, a policy error or an
unexpected verdict makes the whole catalog invalid). Query capabilities become
read tools and workflow capabilities become write-proposal tools in their own
write groups (except READ_WORKFLOW_IDS, which are read tools); action and mock
capabilities are never visible, and browser
capabilities are excluded silently (counted only). There is no lexical
pre-selection. Grouping is a pure function of the visible definitions so
offline evaluation can call it directly. A business capability hidden only
because the current user has not authorized the MCP service becomes an
authorization placeholder in its read group: never both a placeholder and an
executable tool, and never given an executor. The one registered browser
capability of a trusted browser request is added by the runtime as an
external tool in its own group (M2 §3.3).
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal
from uuid import uuid4

from pydantic import ValidationError

from app.infra.workflow.catalog import OVERVIEW_ID
from app.knowledge.capability_selection import (
    MAX_TOOL_SCHEMA_BYTES,
    CandidateBinding,
    ToolDefinitionRejected,
    canonical_json,
    capability_fingerprint,
    is_safe_capability_id,
    project_tool_input_schema,
    validate_tool_text,
)
from app.ports.capability_registry import (
    CAPABILITY_NAME_MAX_LENGTH,
    CAPABILITY_SHORT_DESCRIPTION_MAX_LENGTH,
    CapabilityRegistryPort,
    CapabilitySpec,
)
from app.ports.policy_guard import CapabilityCandidatePolicyPort
from app.ports.request_context import RequestChannel, RequestOrgContext

TOOL_GROUP_PROTOCOL_VERSION = "agentscope-tool-groups-v1"
G_MAX = 10
MAX_GROUP_DESCRIPTION_CHARS = 800
MAX_GROUP_INSTRUCTIONS_CHARS = 400
# A member appears in its group description as "name: summary", the summary
# being the first sentence of its short description when it is this short.
DISCOVERY_SUMMARY_MAX_CHARS = 50
RESERVED_TOOL_NAMES = frozenset({"reset_tools", "report_unsupported", "ask_user"})
_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")

GROUP_BY_TARGET: dict[str | None, str] = {
    "oa": "oa_query",
    "business_platform": "business_query",
    "u8": "u8_query",
    "zhyw": "zhyw_query",
    "menjin": "menjin_query",
    "zhzx": "zhzx_query",
    "hikvision_ivms": "ivms_query",
    None: "general_query",
}
LOCAL_GROUP_BY_SOURCE = {
    "desk": "desk_query", "work": "work_query", "emobile": "emobile_query",
    "directory": "directory_query", "identity": "identity_query",
    "delivery": "delivery_query", "browser_runs": "browser_runs_query",
    "files": "files_query", "history": "history_query",
    "knowledge": "knowledge_query", "platform": "platform_entry",
    "zulip": "zulip_query", "mcp_status": "mcp_status_query",
    "erp": "erp_query",
    "tijian": "tijian_query",
}
# Workflow capabilities only; a write tool never joins a read group.
WRITE_GROUP_BY_TARGET: dict[str | None, str] = {
    "oa": "oa_action",
    "business_platform": "business_action",
    "u8": "u8_action",
    "hikvision_ivms": "ivms_action",
    None: "general_action",
}
VISIBLE_TYPES = frozenset({"query", "workflow"})
# Workflows whose leaves are all queries: a read tool in its read group.
READ_WORKFLOW_IDS = frozenset({OVERVIEW_ID})
# Out of this path's scope: excluded before grouping and only counted.
SCOPE_EXCLUDED_PREFIX = "browser."
# Group of the registered browser tool; only that one tool, never activated
# together with a write proposal (each must be called alone).
BROWSER_GROUP = "oa_browser"
BROWSER_GROUP_PURPOSE = "在 OA 网页中由浏览器代为处理已登记的事项，不会保存或提交。"
ToolKind = Literal["read", "write", "browser", "authorization", "user_skill"]
# Second-level split inside one primary group, applied only when the primary
# group does not fit in one chunk: {group: ((subgroup, (capability suffix,
# ...)), ...)}. Subgroup names must not contain "_other_".
SUBGROUPS: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {}
# Family key: the capability id without its last dot segment, plus the part of
# that segment before its first underscore ("oa.seal_cur_list" -> "oa.seal").
# Chunking keeps a family together unless the family alone breaks a limit.
FAMILY_KEY_RULE = "namespace+stem"
_GROUP_PURPOSES: dict[str, str] = {
    "oa_query": "本人 OA 待办流程、待阅公文总数和拟稿信息、系统消息等办公数据。",
    "business_query": "查询业务平台中的业务数据和平台信息。",
    "u8_query": "按账套和年度查预算额、执行额、结余、执行率、月度走势、项目排行与全表合计。",
    "zhyw_query": "综合业务罪犯快查（按姓名或业务编号查单个罪犯、犯人、监区与状态），"
    "指标名单、寄押、不在押、今日收押、重点罪类、预计释放窗口、本人待办。在册和实际在押总数先查指挥中心。",
    "menjin_query": "门岗人车物进出人次、当前在内人员与车辆、个人通行记录，区别实际在押人数。",
    "erp_query": (
        "查询 ERP 生产管理数据：有效月与统计周、分公司月/周任务完成与人均产值、自定义区间产值对比、"
        "逐日达标进度（含零入库日）、产线挂图与产品占比、挂牌整改对策、分公司值班领导与分管劳务、员工在册与开工。区别民警值班和在册罪犯。"
    ),
    "zhzx_query": (
        "指挥中心监管态势（按日期、单位查在册罪犯人数、实际在押罪犯人数、差额与逐日变化，"
        "民警值班安排、指挥长、值班长、值班与备勤警力、各单位主班领导）、"
        "数据日报、月度值班表、值班日志、督察、隐患与协调处置报表。"
    ),
    "tijian_query": (
        "职工体检活动列表、当前或指定活动详情及机构地址备注和剩余名额、汇总统计（部门/性别/年龄/每日/交叉）与报名名单查询。"
    ),
    "desk_query": "本人备忘录的完成状态和标签、常用应用入口可用性与账号绑定状态。",
    "work_query": "本人事项逾期、到期日、办理类型、交办进度、周期计划和近30天办结。OA 流程另查。",
    "emobile_query": "本人旧 IM 通知摘要、会话、联系人群组、历史和附件。区别 OA 消息和新版 IM。",
    "zulip_query": "本人可见的新版消息会话、话题、消息搜索和附件。",
    "mcp_status_query": "本人业务 MCP 连接与受控操作状态。",
    "directory_query": "组织快照、交办候选人员部门及有权领导名册。",
    "identity_query": "本人单位、科室、资料和账户绑定状态。",
    "delivery_query": "本人送核进度、核实和可选接收人。",
    "browser_runs_query": "本人浏览器任务状态和已获准产物。",
    "files_query": "当前对话文件、表格列、报表和后台任务。",
    "history_query": "本人历史对话、记忆、界面偏好和已发布个人功能。",
    "knowledge_query": "获准文档、业务术语和已授权个人助手资料。",
    "platform_entry": "进入工作事项、IM 送核、备忘录等原业务办理页。",
    "ivms_query": "查询海康 iVMS 平台中的数据。",
    "general_query": "查询其他系统中的数据。",
    "oa_action": "在 OA 中发起需确认的流程。调用后只生成确认卡片，用户确认后才执行。",
    "business_action": "在业务平台中发起需确认的流程。调用后只生成确认卡片，用户确认后才执行。",
    "u8_action": "在 U8 系统中发起需确认的流程。调用后只生成确认卡片，用户确认后才执行。",
    "ivms_action": "在海康 iVMS 平台中发起需确认的流程。调用后只生成确认卡片，用户确认后才执行。",
    "general_action": "在其他系统中发起需确认的流程。调用后只生成确认卡片，用户确认后才执行。",
}
# Attached to every write group and shown only while that group is active.
WRITE_GROUP_INSTRUCTIONS = (
    "写入类工具一次只调用一个，并且要单独调用，不要与查询或其他工具放在同一次回复里；"
    "调用后本轮结束并展示确认卡片，不要声称已经提交。"
)
# Usage rules by capability ID or suffix, attached to the group holding that
# capability and shown only while the group is active.
GROUP_INSTRUCTIONS: dict[str, str] = {
    "erp.list_daily_progress": (
        "查未达标日期时设 only_unmet，按问题选择 target_tier；零入库日计入，无法判定的天数单列。"
    ),
    "erp.search_stage_targets": (
        "关键词覆盖历史反馈；measure_days 只控制返回的近期整改列表。"
    ),
    "menjin.search_access": (
        "同一门岗范围、时段的 2–50 人进出记录，一次调用 menjin__search_access，"
        "全部姓名传 names；未指定门岗时省略门岗参数，无需先调 menjin__list_gates。"
    ),
    "zhzx.get_situation": (
        "查今日或某日指挥长、值班长、值班或备勤警力、各单位主班领导，"
        "用 zhzx__get_situation；今天可省略 date。全监在册、实际在押分别取 registered_total、"
        "in_custody_total，单位精确匹配 units，差额只在同日同范围内相减，0 有效。"
    ),
    "zhzx.list_daily_reports": (
        "查一周逐日在册或实际在押，一次调用 zhzx__list_daily_reports，"
        "传 date_from、date_to，省略 date，1 至 31 天不带层级和时段筛选，按 daily_totals 回答。"
    ),
    "tijian.get_stats": (
        "查体检报名总数、剩余名额及机构/部门/性别/年龄/每日/交叉统计用 tijian__get_stats"
        "（可省 event_id）；仅用户明确要报名名单或明细时用 tijian__list_registrations，"
        "名单仅在临时卡片展示，不复写明细，不主动透出手机号和身份证。"
    ),
    "person_find": (
        "按姓名查人员时，用户没有指定页码或每页条数就不要填写 page、pageSize，"
        "用户指定了就按原值填写；不要为了只取一个结果缩小每页条数。"
        "查到多个匹配的人时，列出来请用户指定是哪一位，不要替用户选择。"
    ),
    "clothing_options_get": (
        "查询被服选项只需要 jyId；jqId 是可选的监区 ID，"
        "用户没有给出时不要填写，也不要向用户索要。"
    ),
    "zhyw.search_inmates": (
        "罪犯快查按用户提供的姓名或业务编号查询，同名请用户在临时卡片中辨认，勿复写明细。"
    ),
    "zhyw.get_summary": (
        "查询综合业务汇总或多个指标时，调用一次 zhyw__get_summary，省略 metric_key，"
        "从同一份本人范围的快照回答各项，缺值保留未知。单项查询可用 metric_key 限定输出。"
        "不支持历史或指定单位，在册、实际在押总量先查指挥中心。只问能否下钻时仍查汇总，由平台按当前可见能力说明入口；明确请求某项人员名单时使用下钻。"
    ),
}


def _check_group_instructions() -> None:
    groups = dict.fromkeys(WRITE_GROUP_BY_TARGET.values(), WRITE_GROUP_INSTRUCTIONS)
    for key, text in GROUP_INSTRUCTIONS.items():
        domain, _, _ = key.rpartition(".")
        group = LOCAL_GROUP_BY_SOURCE.get(domain, GROUP_BY_TARGET.get(domain, "business_query"))
        groups[group] = "\n".join(filter(None, (groups.get(group), text)))
    for group, instructions in groups.items():
        if len(instructions) > MAX_GROUP_INSTRUCTIONS_CHARS:
            raise RuntimeError(f"group_instructions_over_budget: {group}")


_check_group_instructions()


def _rules_digest() -> str:
    canonical = canonical_json(
        {
            "map": {str(key) if key else "none": value for key, value in GROUP_BY_TARGET.items()},
            "local_map": LOCAL_GROUP_BY_SOURCE,
            "write_map": {
                str(key) if key else "none": value for key, value in WRITE_GROUP_BY_TARGET.items()
            },
            "subgroups": {key: [list(item) for item in value] for key, value in SUBGROUPS.items()},
        }
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


GROUP_RULES = (
    f"groups-v4;gmax={G_MAX};desc={MAX_GROUP_DESCRIPTION_CHARS};"
    f"summary=first-sentence<={DISCOVERY_SUMMARY_MAX_CHARS};"
    f"family={FAMILY_KEY_RULE};map={_rules_digest()}"
)


@dataclass(frozen=True, slots=True)
class CatalogTool:
    name: str
    capability_id: str
    group: str
    description: str
    input_schema: dict[str, Any]
    schema_digest: str
    binding: CandidateBinding
    kind: ToolKind = "read"


@dataclass(frozen=True, slots=True)
class CatalogGroup:
    name: str
    description: str
    instructions: str | None
    tool_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ToolCatalog:
    tools: tuple[CatalogTool, ...]
    groups: tuple[CatalogGroup, ...]
    visible_count: int
    # (reason_code, count), sorted by reason; never capability ids.
    excluded: tuple[tuple[str, int], ...]
    # Members listed by name only because their summary is too long; logged,
    # not a catalog gap.
    summary_omitted: int = 0

    @property
    def incomplete(self) -> bool:
        return bool(self.excluded)

    def group_of(self, capability_id: str) -> str | None:
        """Group holding the tool of ``capability_id``; None when it is not a tool."""

        return next(
            (tool.group for tool in self.tools if tool.capability_id == capability_id), None
        )

    def trace_attributes(self) -> dict[str, Any]:
        """Value-free catalog statistics; the control tool is never counted."""

        return {
            "protocol_version": TOOL_GROUP_PROTOCOL_VERSION,
            "visible_count": self.visible_count,
            "registered_count": len(self.tools),
            "excluded_count": self.visible_count - len(self.tools),
            "group_count": len(self.groups),
            "coverage_complete": not self.incomplete,
        }


@dataclass(frozen=True, slots=True)
class VisibleCatalog:
    capabilities: tuple[CapabilitySpec, ...]
    active_count: int
    # Visible capabilities outside this path's scope (browser.*); counted only.
    scope_excluded: int = 0
    # The requested browser capability when it is active and policy-visible,
    # before the type and prefix filters; the runtime decides on exposure.
    browser: CapabilitySpec | None = None
    # Policy-excluded capabilities whose only obstacle is the current user's
    # missing MCP authorization; disjoint from ``capabilities``.
    authorization_required: tuple[CapabilitySpec, ...] = ()


async def visible_capabilities(
    registry: CapabilityRegistryPort,
    policy: CapabilityCandidatePolicyPort,
    *,
    ai_user_id: str,
    tenant_id: str,
    channel: RequestChannel,
    request_id: str | None = None,
    browser_capability_id: str | None = None,
    authorization_hint: Callable[[str, str, RequestOrgContext], bool] | None = None,
) -> VisibleCatalog | None:
    """This request's policy-previewed active query/workflow set, or None if invalid.

    ``authorization_hint`` is asked only about excluded in-scope candidates.
    """

    # Same rule as the legacy Runtime's _visible_capabilities.
    try:
        snapshot = await registry.list(status="active")
    except ValidationError:
        return None
    active = [item for item in snapshot if item.status == "active"]
    if any(not is_safe_capability_id(item.capability_id) for item in active):
        return None
    request_context = RequestOrgContext(
        request_id=request_id or str(uuid4()), channel=channel, tenant_id=tenant_id
    )
    visible: list[CapabilitySpec] = []
    authorization: list[CapabilitySpec] = []
    for item in sorted(active, key=lambda capability: capability.capability_id):
        try:
            verdict = await policy.preview_capability(
                ai_user_id=ai_user_id,
                capability_id=item.capability_id,
                request_context=request_context.model_copy(deep=True),
            )
            if (
                verdict == "exclude"
                and authorization_hint is not None
                and item.type in VISIBLE_TYPES
                and not item.capability_id.startswith(SCOPE_EXCLUDED_PREFIX)
                and authorization_hint(
                    ai_user_id, item.capability_id, request_context.model_copy(deep=True)
                )
            ):
                authorization.append(item.model_copy(deep=True))
        except Exception:
            return None
        if verdict == "exclude":
            continue
        if verdict != "defer":
            return None
        visible.append(item.model_copy(deep=True))
    typed = [item for item in visible if item.type in VISIBLE_TYPES]
    in_scope = tuple(
        item for item in typed if not item.capability_id.startswith(SCOPE_EXCLUDED_PREFIX)
    )
    browser = next(
        (item for item in visible if item.capability_id == browser_capability_id), None
    )
    return VisibleCatalog(
        capabilities=in_scope,
        active_count=len(active),
        scope_excluded=len(typed) - len(in_scope),
        browser=browser,
        authorization_required=tuple(authorization),
    )


def build_tool_catalog(
    specs: Sequence[CapabilitySpec],
    authorization: Sequence[CapabilitySpec] = (),
) -> ToolCatalog:
    """Project, name and group the visible definitions; no AgentScope types.

    ``authorization`` definitions become placeholders in their read group; a
    capability id in both lists collides and neither is registered.
    """

    excluded: dict[str, int] = {}
    candidates: list[CatalogTool] = []
    entries = sorted(
        [(spec, False) for spec in specs] + [(spec, True) for spec in authorization],
        key=lambda item: item[0].capability_id,
    )
    for spec, placeholder in entries:
        name = spec.capability_id.replace(".", "__")
        if _TOOL_NAME.fullmatch(name) is None:
            _count(excluded, "tool_name_invalid")
            continue
        kind: ToolKind = (
            "authorization"
            if placeholder
            else "write"
            if spec.type == "workflow" and spec.capability_id not in READ_WORKFLOW_IDS
            else "read"
        )
        group = (WRITE_GROUP_BY_TARGET if kind == "write" else GROUP_BY_TARGET).get(
            spec.target_system
        )
        if kind == "read" and group is None:
            group = "general_query"
        if kind == "read" and spec.target_system is None:
            group = LOCAL_GROUP_BY_SOURCE.get(spec.capability_id.split(".", 1)[0], group)
        if group is None:
            _count(excluded, "group_unmapped")
            continue
        try:
            validate_tool_text(spec.name, max_chars=CAPABILITY_NAME_MAX_LENGTH)
            validate_tool_text(
                spec.short_description, max_chars=CAPABILITY_SHORT_DESCRIPTION_MAX_LENGTH
            )
            schema = project_tool_input_schema(spec.input_schema)
        except ToolDefinitionRejected as rejected:
            _count(excluded, rejected.reason)
            continue
        candidates.append(
            CatalogTool(
                name=name,
                capability_id=spec.capability_id,
                group=group,
                # A placeholder is selected, never run: no required-argument hint.
                description=(
                    f"{spec.name}：{spec.short_description}"
                    if placeholder
                    else _description(spec, schema)
                ),
                input_schema=schema,
                schema_digest=hashlib.sha256(
                    canonical_json(schema).encode("utf-8")
                ).hexdigest(),
                binding=CandidateBinding(
                    capability_id=spec.capability_id,
                    version=spec.version,
                    fingerprint=capability_fingerprint(spec),
                    capability_type=spec.type,
                    target_system=spec.target_system,
                    intent_tags=tuple(spec.intent_tags),
                ),
                kind=kind,
            )
        )
    names = [tool.name for tool in candidates]
    tools: list[CatalogTool] = []
    for tool in candidates:
        if tool.name in RESERVED_TOOL_NAMES or names.count(tool.name) > 1:
            _count(excluded, "tool_name_collision")
        else:
            tools.append(tool)

    # Each member's entry in its group description: "name: summary" or name.
    described = [spec for spec, _ in entries]
    summaries = {spec.capability_id: discovery_summary(spec) for spec in described}
    spec_names = {
        spec.capability_id: (
            spec.name if summaries[spec.capability_id] is None
            else f"{spec.name}：{summaries[spec.capability_id]}"
        )
        for spec in described
    }
    groups: list[CatalogGroup] = []
    grouped: list[CatalogTool] = []
    primaries = (
        *GROUP_BY_TARGET.values(), *LOCAL_GROUP_BY_SOURCE.values(), *WRITE_GROUP_BY_TARGET.values(),
    )
    for primary in dict.fromkeys(primaries):
        members = [tool for tool in tools if tool.group == primary]
        for group_name, chunk in _split(primary, members, spec_names, excluded):
            renamed = [_with_group(tool, group_name) for tool in chunk]
            grouped.extend(renamed)
            groups.append(
                CatalogGroup(
                    name=group_name,
                    description=_group_description(primary, chunk, spec_names),
                    instructions=_group_instructions(primary, chunk),
                    tool_names=tuple(tool.name for tool in renamed),
                )
            )
    return ToolCatalog(
        tools=tuple(grouped),
        groups=tuple(groups),
        visible_count=len(entries),
        excluded=tuple(sorted(excluded.items())),
        summary_omitted=sum(1 for tool in grouped if summaries[tool.capability_id] is None),
    )


USER_SKILL_GROUP = "my_skills"
USER_SKILL_PURPOSE = (
    "我的功能：用户自己保存过的查询功能，按保存时的步骤固定执行。"
    "用户点名某个功能，或要做的事与某个功能的用途一致时使用；"
    "不要和其他工具同时调用；缺少的填写项由系统用表单收集，不需要先询问。"
)


@dataclass(frozen=True, slots=True)
class UserSkillTool:
    """One saved personal flow to expose: its locked version and compiled schema."""

    skill_id: str
    version: int
    digest_hex: str
    name: str
    purpose: str
    input_schema: dict[str, Any]


def with_user_skill_tools(
    catalog: ToolCatalog,
    skills: Sequence[UserSkillTool],
    *,
    invalid_count: int = 0,
) -> tuple[ToolCatalog, dict[str, UserSkillTool]]:
    """Add the caller's usable saved flows as groups of at most G_MAX tools.

    A flow whose definition or schema cannot be projected is left out and counted;
    nothing is truncated. Returns the catalog and tool name -> flow.
    """

    excluded = dict(catalog.excluded)
    if invalid_count > 0:
        excluded["user_skill_definition_invalid"] = (
            excluded.get("user_skill_definition_invalid", 0) + invalid_count
        )
    tools: list[CatalogTool] = []
    named: dict[str, UserSkillTool] = {}
    taken = {tool.name for tool in catalog.tools}
    for skill in sorted(skills, key=lambda item: item.skill_id):
        name = f"myskill__{skill.skill_id.replace('-', '')[:24]}"
        try:
            if name in taken or _TOOL_NAME.fullmatch(name) is None:
                raise ToolDefinitionRejected("tool_name_invalid")
            validate_tool_text(skill.name, max_chars=CAPABILITY_NAME_MAX_LENGTH)
            validate_tool_text(skill.purpose, max_chars=CAPABILITY_SHORT_DESCRIPTION_MAX_LENGTH)
            schema = project_tool_input_schema(skill.input_schema)
        except ToolDefinitionRejected as rejected:
            _count(excluded, rejected.reason)
            continue
        # Missing fields are collected by the form card, not by the model.
        for field_schema in schema.get("properties", {}).values():
            field_schema.pop("minLength", None)
        tools.append(
            CatalogTool(
                name=name,
                capability_id=f"user_skill.{skill.skill_id}",
                group=USER_SKILL_GROUP,
                description=f"我的功能「{skill.name}」：{skill.purpose}",
                input_schema=schema,
                schema_digest=hashlib.sha256(canonical_json(schema).encode("utf-8")).hexdigest(),
                binding=CandidateBinding(
                    capability_id=f"user_skill.{skill.skill_id}",
                    version=str(skill.version),
                    fingerprint=skill.digest_hex,
                    capability_type="user_skill",
                    target_system=None,
                    intent_tags=(),
                ),
                kind="user_skill",
            )
        )
        named[name] = skill
        taken.add(name)
    groups: list[CatalogGroup] = []
    for index in range(0, len(tools), G_MAX):
        chunk = tools[index : index + G_MAX]
        group_name = USER_SKILL_GROUP if index == 0 else f"{USER_SKILL_GROUP}_{index // G_MAX + 1}"
        chunk = [replace(tool, group=group_name) for tool in chunk]
        tools[index : index + G_MAX] = chunk
        listing = "、".join(named[tool.name].name for tool in chunk)
        description = f"{USER_SKILL_PURPOSE}包含：{listing}"
        if len(description) > MAX_GROUP_DESCRIPTION_CHARS:
            description = USER_SKILL_PURPOSE
        groups.append(CatalogGroup(group_name, description, None,
                                   tuple(tool.name for tool in chunk)))
    return replace(
        catalog,
        tools=(*catalog.tools, *tools),
        groups=(*catalog.groups, *groups),
        visible_count=catalog.visible_count + len(skills) + max(0, invalid_count),
        excluded=tuple(sorted(excluded.items())),
    ), named


def read_only_catalog(catalog: ToolCatalog) -> ToolCatalog:
    """Takeover turns: only the read groups already granted to this turn."""

    tools = tuple(tool for tool in catalog.tools if tool.kind == "read")
    names = {tool.name for tool in tools}
    groups = tuple(group for group in catalog.groups if set(group.tool_names) <= names
                   and group.tool_names)
    return replace(catalog, tools=tools, groups=groups)


def with_browser_tool(
    catalog: ToolCatalog,
    spec: CapabilitySpec,
    instructions: str,
    purpose: str = BROWSER_GROUP_PURPOSE,
    usage: str | None = None,
    *,
    collect_missing: bool = False,
) -> tuple[ToolCatalog, CatalogTool | None]:
    """Add the registered browser capability as the only tool of BROWSER_GROUP.

    ``purpose`` opens the group description the model selects groups by. A
    ``usage`` text replaces the required-argument hint of the tool
    description: the runtime, not ask_user, collects missing arguments.

    A definition that cannot be projected is not registered and marks the
    catalog incomplete, like any other rejected definition.
    """

    name = spec.capability_id.replace(".", "__")
    try:
        if _TOOL_NAME.fullmatch(name) is None or name in {tool.name for tool in catalog.tools}:
            raise ToolDefinitionRejected("tool_name_invalid")
        validate_tool_text(spec.name, max_chars=CAPABILITY_NAME_MAX_LENGTH)
        validate_tool_text(
            spec.short_description, max_chars=CAPABILITY_SHORT_DESCRIPTION_MAX_LENGTH
        )
        schema = project_tool_input_schema(spec.input_schema)
    except ToolDefinitionRejected as rejected:
        excluded = dict(catalog.excluded)
        _count(excluded, rejected.reason)
        return replace(
            catalog, visible_count=catalog.visible_count + 1,
            excluded=tuple(sorted(excluded.items())),
        ), None
    if collect_missing:
        # Empty string placeholders are missing collection fields, not completed
        # form values. required is already omitted by the common projection.
        # Keep types, upper bounds and the original published schema unchanged.
        for field in schema["properties"].values():
            field.pop("minLength", None)
    summary = discovery_summary(spec)
    tool = CatalogTool(
        name=name,
        capability_id=spec.capability_id,
        group=BROWSER_GROUP,
        description=(
            _description(spec, schema)
            if usage is None
            else f"{usage}{spec.name}：{spec.short_description}"
        ),
        input_schema=schema,
        schema_digest=hashlib.sha256(canonical_json(schema).encode("utf-8")).hexdigest(),
        binding=CandidateBinding(
            capability_id=spec.capability_id,
            version=spec.version,
            fingerprint=capability_fingerprint(spec),
            capability_type=spec.type,
            target_system=spec.target_system,
            intent_tags=tuple(spec.intent_tags),
        ),
        kind="browser",
    )
    group = CatalogGroup(
        name=BROWSER_GROUP,
        description=(
            purpose + "包含：" + (spec.name if summary is None else f"{spec.name}：{summary}")
        ),
        instructions=instructions,
        tool_names=(name,),
    )
    return replace(
        catalog,
        tools=(*catalog.tools, tool),
        groups=(*catalog.groups, group),
        visible_count=catalog.visible_count + 1,
        summary_omitted=catalog.summary_omitted + (summary is None),
    ), tool


def _split(
    primary: str,
    members: list[CatalogTool],
    spec_names: dict[str, str],
    excluded: dict[str, int],
) -> list[tuple[str, list[CatalogTool]]]:
    # Members are already sorted by capability id. A member whose own
    # description cannot fit is excluded; names are never truncated.
    fitting: list[CatalogTool] = []
    for tool in members:
        if len(_group_description(primary, [tool], spec_names)) > MAX_GROUP_DESCRIPTION_CHARS:
            _count(excluded, "group_description_too_long")
        else:
            fitting.append(tool)
    if not fitting:
        return []
    if _fits(primary, fitting, spec_names):
        return [(primary, fitting)]
    # Registered subgroups first, in table order; the rest become other chunks.
    named: list[tuple[str, list[CatalogTool]]] = []
    rest = fitting
    for subgroup, suffixes in SUBGROUPS.get(primary, ()):
        chosen = [tool for tool in rest if _suffix(tool) in suffixes]
        rest = [tool for tool in rest if _suffix(tool) not in suffixes]
        chunks = _pack(primary, chosen, spec_names)
        if len(chunks) == 1:
            named.append((subgroup, chunks[0]))
        else:
            named.extend(
                (f"{subgroup}_{index}", chunk) for index, chunk in enumerate(chunks, start=1)
            )
    named.extend(
        (f"{primary}_other_{index}", chunk)
        for index, chunk in enumerate(_pack(primary, rest, spec_names), start=1)
    )
    return named


def _pack(
    primary: str, members: list[CatalogTool], spec_names: dict[str, str]
) -> list[list[CatalogTool]]:
    # Whole families are packed in family-key order into the current chunk
    # while it stays within both limits. A family that breaks a limit on its
    # own is cut into chunks of its own; every member fits alone already.
    families: dict[str, list[CatalogTool]] = {}
    for tool in sorted(members, key=lambda item: (_family_key(item), item.capability_id)):
        families.setdefault(_family_key(tool), []).append(tool)
    chunks: list[list[CatalogTool]] = []
    current: list[CatalogTool] = []
    for family in families.values():
        if _fits(primary, current + family, spec_names):
            current = current + family
            continue
        if current:
            chunks.append(current)
            current = []
        if _fits(primary, family, spec_names):
            current = family
            continue
        piece: list[CatalogTool] = []
        for tool in family:
            if piece and not _fits(primary, piece + [tool], spec_names):
                chunks.append(piece)
                piece = []
            piece.append(tool)
        chunks.append(piece)
    if current:
        chunks.append(current)
    return chunks


def _fits(primary: str, members: Sequence[CatalogTool], spec_names: dict[str, str]) -> bool:
    return (
        len(members) <= G_MAX
        and len(_group_description(primary, members, spec_names)) <= MAX_GROUP_DESCRIPTION_CHARS
    )


def _suffix(tool: CatalogTool) -> str:
    return tool.capability_id.rsplit(".", 1)[-1]


def _family_key(tool: CatalogTool) -> str:
    namespace, _, last = tool.capability_id.rpartition(".")
    return f"{namespace}.{last.split('_', 1)[0]}"


def _with_group(tool: CatalogTool, group: str) -> CatalogTool:
    return CatalogTool(
        name=tool.name,
        capability_id=tool.capability_id,
        group=group,
        description=tool.description,
        input_schema=tool.input_schema,
        schema_digest=tool.schema_digest,
        binding=tool.binding,
        kind=tool.kind,
    )


# These hints belong to Chat only. The registered spec is fingerprinted by saved flows.
_CHAT_DESCRIPTIONS = {
    "erp.get_duty": "查分公司指定日期的值班领导和分管劳务副职，默认允许回退至前一日。",
    "erp.get_staff_counts": "查最新一期员工在册、开工、住院、外出、值班、辅岗和新员工人数。",
    "zhyw.get_summary": (
        "本人范围当前寄押、不在押、今日收押、重点罪类和释放预警。在册和实际在押总数先查指挥中心。"
    ),
    "zhyw.search_inmates": "罪犯快查，按姓名或业务编号查本人范围内单个罪犯或犯人的监区、状态。",
    "menjin.get_in_prison": "门岗当前在内的外来人员、内部人员和车辆，区别期间进出人次和在押罪犯。",
    "zhzx.get_situation": (
        "今日或指定日在册与实际在押罪犯人数、单位差额、指挥长、值班长、警力和主班领导。"
    ),
    "u8.get_budget": "本账套年度预算额、执行额、结余、执行率、月度走势、指标排名和表合计。",
    "work.list_assigned": "本人今日要办、逾期、明天和未来七天到期事项及办理类型统计。",
}


def discovery_summary(spec: CapabilitySpec) -> str | None:
    """First sentence of the short description, or None when it is too long."""

    description = _CHAT_DESCRIPTIONS.get(spec.capability_id, spec.short_description)
    summary = description.split("。", 1)[0]
    return summary if len(summary) <= DISCOVERY_SUMMARY_MAX_CHARS else None


def _group_description(
    primary: str, members: Sequence[CatalogTool], spec_names: dict[str, str]
) -> str:
    return (
        _GROUP_PURPOSES[primary]
        + "包含："
        + "；".join(spec_names[tool.capability_id] for tool in members)
    )


def _group_instructions(primary: str, members: Sequence[CatalogTool]) -> str | None:
    texts = [WRITE_GROUP_INSTRUCTIONS] if primary in WRITE_GROUP_BY_TARGET.values() else []
    texts += [
        text
        for key, text in GROUP_INSTRUCTIONS.items()
        if any(key in (tool.capability_id, _suffix(tool)) for tool in members)
    ]
    return "\n".join(texts) or None


def question_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Extend a model projection only. Never mutate the registry or Gateway schema."""
    ref = {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]}
    extended = {**schema, "properties": {**schema["properties"], "question_ref": ref}}
    if len(canonical_json(extended).encode("utf-8")) > MAX_TOOL_SCHEMA_BYTES:
        logging.getLogger("uvicorn.error.agentscope_runtime").warning(
            "semantic_tool_schema_over_budget skipped=question_ref limit=%d", MAX_TOOL_SCHEMA_BYTES,
        )
        return schema
    return extended


def _description(spec: CapabilitySpec, schema: dict[str, Any]) -> str:
    # Same wording as the M0 bridge; required keys are hinted only when they
    # passed the property-key checks of the projected schema.
    text = f"{spec.name}：{_CHAT_DESCRIPTIONS.get(spec.capability_id, spec.short_description)}"
    properties = schema.get("properties", {})
    required = spec.input_schema.get("required")
    hinted = (
        [key for key in required if isinstance(key, str) and key in properties]
        if isinstance(required, list)
        else []
    )
    if hinted:
        text = text.removesuffix("。") + "。必填参数：" + "、".join(hinted)
        text += "；缺少时调用 ask_user 询问，不要猜测。"
    return text


def _count(excluded: dict[str, int], reason: str) -> None:
    excluded[reason] = excluded.get(reason, 0) + 1


__all__ = (
    "DISCOVERY_SUMMARY_MAX_CHARS",
    "FAMILY_KEY_RULE",
    "G_MAX",
    "GROUP_BY_TARGET",
    "GROUP_INSTRUCTIONS",
    "GROUP_RULES",
    "MAX_GROUP_DESCRIPTION_CHARS",
    "RESERVED_TOOL_NAMES",
    "SCOPE_EXCLUDED_PREFIX",
    "SUBGROUPS",
    "TOOL_GROUP_PROTOCOL_VERSION",
    "VISIBLE_TYPES",
    "BROWSER_GROUP",
    "BROWSER_GROUP_PURPOSE",
    "WRITE_GROUP_BY_TARGET",
    "WRITE_GROUP_INSTRUCTIONS",
    "CatalogGroup",
    "CatalogTool",
    "ToolCatalog",
    "ToolKind",
    "VisibleCatalog",
    "build_tool_catalog",
    "discovery_summary",
    "visible_capabilities",
    "with_browser_tool",
)
