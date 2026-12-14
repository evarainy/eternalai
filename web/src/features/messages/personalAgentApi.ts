import { ApiError } from '../../api/mutator';
import {
  grantPersonalAgentLiveQuery, grantPersonalAgentMaterial, listPersonalAgentGrants,
  listPersonalAgentMaterials, listPersonalAgentQueryGrants, listPersonalAgentQuerySources,
  listPersonalAgentRecipients, listPersonalAgentRecords, listPersonalAgentRequests,
  listPersonalAgents, publishPersonalAgentMaterial, revokePersonalAgentGrant,
  revokePersonalAgentQueryGrant, withdrawPersonalAgentMaterial,
} from '../../generated/personal-agents/personal-agents';
import type { ImState } from './zulip/imStore';
import { userDept, userTitle } from './im/viewModel';

export {
  grantPersonalAgentLiveQuery,
  listPersonalAgentQueryGrants,
  listPersonalAgentQuerySources,
  listPersonalAgentRecords,
  revokePersonalAgentQueryGrant,
};

export type {
  GrantLiveQuery,
  ListPersonalAgentRecipientsParams,
  ListPersonalAgentRecordsParams,
  QueryCapabilityOption,
  QueryGrantView,
  QueryGrantViewSourceSystem,
  QueryGrantViewStatus,
  QuerySourceView,
  QuerySourceViewOwnerStatus,
  QuerySourceViewScopeKind,
  RecordList,
  RequestViewAnswerMode,
} from '../../generated/personal-agents/personal-agents.schemas';

export const readPersonalAgents = listPersonalAgents;
export const readAgentMaterials = listPersonalAgentMaterials;
export const readAgentGrants = listPersonalAgentGrants;
export const readAgentRecipients = listPersonalAgentRecipients;
export const readAgentRequests = listPersonalAgentRequests;
export const publishAgentMaterial = publishPersonalAgentMaterial;
export const grantAgentMaterial = grantPersonalAgentMaterial;
export const revokeAgentGrant = revokePersonalAgentGrant;
export const withdrawAgentMaterial = withdrawPersonalAgentMaterial;

export type PersonalAgent = Awaited<ReturnType<typeof readPersonalAgents>>['agents'][number];
export type AgentMaterial = Awaited<ReturnType<typeof readAgentMaterials>>['materials'][number];
export type AgentGrant = Awaited<ReturnType<typeof readAgentGrants>>['grants'][number];
export type AgentRecipient = Awaited<ReturnType<typeof readAgentRecipients>>['recipients'][number];
export type AgentRecord = Awaited<ReturnType<typeof listPersonalAgentRecords>>['records'][number];
export type AgentRequest = Awaited<ReturnType<typeof readAgentRequests>>['requests'][number];
export type AgentQuerySource = Awaited<ReturnType<typeof listPersonalAgentQuerySources>>['sources'][number];
export type AgentQueryGrant = Awaited<ReturnType<typeof listPersonalAgentQueryGrants>>['grants'][number];
export type PublishMaterial = Parameters<typeof publishAgentMaterial>[1];
export type GrantMaterial = Parameters<typeof grantAgentMaterial>[1];

const ERRORS: Record<string, string> = {
  personal_agent_unavailable: '个人助手尚未开通，请联系维护人员核对。',
  personal_agent_not_found: '未找到当前账号可管理的个人助手。',
  personal_agent_request_invalid: '提交的内容格式无效，请检查所填信息后重试。',
  personal_agent_expiry_invalid: '请核对截止时间：必须晚于现在，资料授权不得超过资料到期时间。',
  personal_agent_grantee_unavailable: '该同事的 IM 身份目前不可用，请重新选择或联系维护人员核对。',
  personal_agent_grant_not_found: '未找到该资料授权，请刷新原记录核对。',
  personal_agent_query_grant_not_found: '未找到该实时查询授权，请刷新原记录核对。',
  personal_agent_material_not_found: '未找到该资料版本，请刷新原记录核对。',
  personal_agent_mapping_changed: 'IM 身份映射已变化，请联系维护人员重新核验。',
  personal_agent_query_sources_unavailable: '暂时无法读取业务系统状态，请稍后刷新重试。',
  personal_agent_query_source_invalid: '所选业务系统不受支持，请刷新列表后重新选择。',
  personal_agent_query_source_not_configured: '当前环境尚未接入该业务系统，暂无法授权实时查询。',
  personal_agent_query_binding_unavailable: '该业务系统尚未绑定账号或绑定已失效，请先在工作台完成绑定后再授权。',
  personal_agent_query_capabilities_invalid: '请至少勾选一项该业务系统支持的只读查询项。',
  personal_agent_query_scope_invalid: '范围限定格式无效（年度需为 4 位数字，分公司名称为 1 至 32 个字符），请修改后重试。',
  personal_agent_runtime_unavailable: '个人助手代答服务暂不可用，请稍后重试。',
  personal_agent_receive_unavailable: '个人助手消息接收暂不可用，请稍后重试。',
  delegation_expired: '委托已超时，请在 IM 中重新发起提问。',
};

export function personalAgentError(error: unknown): string {
  if (error instanceof ApiError) {
    return error.status === 401 ? '登录已失效，请重新登录。' : ERRORS[error.code] ?? error.message;
  }
  return '连接中断，操作结果尚未确认，请刷新原记录核对。';
}

export const REQUEST_STATE_LABELS: Record<AgentRequest['state'], string> = {
  queued: '已接收，等待处理', running: '正在代答', completed: '已处理，等待投递结果',
  refused: '未获有效授权，无法代答', failed: '处理失败，请重新提问',
};

export const ANSWER_MODE_LABELS: Record<NonNullable<AgentRequest['answer_mode']>, string> = {
  live_query: '实时系统查询代答',
  material: '已发布资料代答',
  hybrid: '实时查询与资料联合代答',
};

export const SOURCE_SYSTEM_LABELS: Record<AgentQuerySource['source_system'], string> = {
  u8: 'U8 财务',
  oa: 'OA 办公',
  zhyw: '综合业务平台',
  zhzx: '指挥中心',
  menjin: '门禁',
  erp: 'ERP 生产管理',
  tijian: '体检',
};

export const QUERY_SOURCE_STATUS_LABELS: Record<AgentQuerySource['owner_status'], string> = {
  ready: '已就绪',
  bound: '已绑定',
  session_required: '待验证码验证',
  unbound: '未绑定',
  not_configured: '未接入',
};

export const QUERY_GRANT_STATUS_LABELS: Record<AgentQueryGrant['status'], string> = {
  active: '有效',
  expired: '已到期',
  revoked: '已撤回',
  binding_changed: '账号绑定已变更',
};

const REQUEST_RESULT_NOTES: Record<string, string> = {
  worker_interrupted: '处理已中断，请在 IM 中发一条新消息重新提问。原请求不会自动重跑。',
  delegation_expired: '委托已到期，请在 IM 中发一条新消息重新提问。原请求不会自动重跑。',
  partial_answer: '本次已返回部分已授权来源的实时查询结果，未能查到的项目及原因已在私聊回复中注明。',
  u8_captcha_required: '经办人的 U8 会话已失效，请经办人在工作台 U8 卡片完成验证码验证后，再在 IM 中重新提问。',
  source_session_required: '经办人的目标业务系统会话需要重新验证，完成后请在 IM 中重新提问。',
  identity_expired: '经办人的目标业务系统会话已过期，重新验证后请在 IM 中重新提问。',
  u8_fiscal_year_unavailable: '当前 U8 账套未返回所问年度的预算数据。',
  u8_budget_no_scheme: '当前 U8 账套及所问年度未返回预算方案。',
  query_scope_conflict: '提问范围与已授权的限定范围或源系统返回范围不符。',
  query_not_used: '本次提问未命中已授权的实时查询范围，未能生成实时查询答复。',
  query_grant_unavailable: '本次实时查询授权已失效或已被撤回。',
  authorization_unavailable: '未具备有效授权或授权已在处理期间失效，无法代答。',
  identity_unbound: '经办人的业务系统账号绑定已失效或发生变更。',
  source_account_mismatch: '经办人的业务系统账号已换绑，与授权时不一致。',
  mapping_changed: 'IM 身份映射已变化，请在核对后重新提问。',
  personal_agent_model_response_invalid: '未能生成有效答复，请在 IM 中重新提问。',
  personal_agent_reply_contains_credential: '系统检测到回复包含凭据片段，已自动停止发送。',
};

const RECORD_RESULT_NOTE_OVERRIDES: Record<string, string> = {
  worker_interrupted: '处理已中断，原提问人可重新发起咨询。',
  delegation_expired: '委托已超时，原提问人可重新发起咨询。',
  u8_captcha_required: 'U8 会话已失效，请在工作台 U8 卡片完成验证码验证后，由原提问人重新发起咨询。',
  source_session_required: '目标业务系统会话需要重新验证，完成后原提问人可重新发起咨询。',
  identity_expired: '目标业务系统会话已过期，重新验证后原提问人可重新发起咨询。',
  mapping_changed: 'IM 身份映射已变化，核对后原提问人可重新发起咨询。',
  personal_agent_model_response_invalid: '未能生成有效答复，原提问人可重新发起咨询。',
};

export function requestResultNote(code: string | null): string | null {
  if (code === null || code === 'answered') return null;
  return REQUEST_RESULT_NOTES[code] ?? '本次代答未能取得有效结果，请在 IM 中核对条件或稍后重试。';
}

export function recordResultNote(code: string | null): string | null {
  if (code === null || code === 'answered') return null;
  return RECORD_RESULT_NOTE_OVERRIDES[code]
    ?? REQUEST_RESULT_NOTES[code]
    ?? '本次代答未能取得有效结果，可核对授权与系统状态或由原提问人稍后重新咨询。';
}

export interface ResolvedPerson {
  aiUserId: string;
  name: string;
  departments: string[];
  jobTitle: string | null;
  label: string;
  searchText: string;
}

function parseImUserId(imUserId?: string | null): number | null {
  if (!imUserId || !/^\d+$/.test(imUserId.trim())) return null;
  return Number(imUserId.trim());
}

function formatPersonLabel(name: string, departments: string[], jobTitle: string | null): string {
  const deptText = departments.join(' / ');
  const base = deptText ? `${name} · ${deptText}` : name;
  return jobTitle ? `${base}（${jobTitle}）` : base;
}

function dedupeStrings(values: Array<string | null | undefined>): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const raw of values) {
    const trimmed = raw?.trim();
    if (trimmed && !seen.has(trimmed)) {
      seen.add(trimmed);
      result.push(trimmed);
    }
  }
  return result;
}

export function resolveRecipient(recipient: AgentRecipient, imState: ImState): ResolvedPerson {
  const uid = parseImUserId(recipient.im_user_id);
  const imName = uid !== null ? imState.users[uid]?.full_name?.trim() || null : null;
  const imDept = uid !== null ? userDept(imState, uid) : null;
  const imTitle = uid !== null ? userTitle(imState, uid) : null;

  const backendName = recipient.display_name.trim();
  const hasBackendRealName = backendName.length > 0 && backendName !== recipient.ai_user_id;
  const name = hasBackendRealName ? backendName : (imName ?? (backendName || recipient.ai_user_id));

  const backendDepts = dedupeStrings([
    ...(recipient.department_names ?? []),
    recipient.department_name,
  ]);
  const departments = backendDepts.length > 0 ? backendDepts : dedupeStrings([imDept]);
  const jobTitle = recipient.job_title?.trim() || imTitle || null;
  const label = formatPersonLabel(name, departments, jobTitle);
  const searchText = [name, ...departments, jobTitle ?? ''].join(' ').toLowerCase();

  return {
    aiUserId: recipient.ai_user_id,
    name,
    departments,
    jobTitle,
    label,
    searchText,
  };
}

export function resolveRecipients(recipients: AgentRecipient[], imState: ImState): ResolvedPerson[] {
  const byId = new Map<string, ResolvedPerson>();
  for (const recipient of recipients) {
    if (!byId.has(recipient.ai_user_id)) {
      byId.set(recipient.ai_user_id, resolveRecipient(recipient, imState));
    }
  }
  const unique = [...byId.values()];
  const labelCounts = new Map<string, number>();
  for (const person of unique) {
    labelCounts.set(person.label, (labelCounts.get(person.label) ?? 0) + 1);
  }
  return unique.map((person) => {
    if ((labelCounts.get(person.label) ?? 0) <= 1) return person;
    const disambiguated = `${person.label} · 账号 ${person.aiUserId}`;
    return {
      ...person,
      label: disambiguated,
      searchText: `${person.searchText} ${person.aiUserId.toLowerCase()}`,
    };
  });
}

export interface GranteeLabelInput {
  aiUserId: string;
  displayName: string;
  departmentName?: string | null;
  imUserId?: string | null;
}

function baseGranteeLabel(grantee: GranteeLabelInput, imState: ImState): string {
  const uid = parseImUserId(grantee.imUserId);
  const imName = uid !== null ? imState.users[uid]?.full_name?.trim() || null : null;
  const imDept = uid !== null ? userDept(imState, uid) : null;
  const imTitle = uid !== null ? userTitle(imState, uid) : null;

  const backendName = grantee.displayName.trim();
  const hasBackendRealName = backendName.length > 0 && backendName !== grantee.aiUserId;
  const name = hasBackendRealName ? backendName : (imName ?? (backendName || grantee.aiUserId));
  const departments = dedupeStrings([grantee.departmentName, imDept]);
  return formatPersonLabel(name, departments, imTitle);
}

export function formatGranteeLabel(
  grantee: GranteeLabelInput,
  recipients: AgentRecipient[],
  imState: ImState,
  peerGrantees: GranteeLabelInput[] = [],
): string {
  const resolvedList = resolveRecipients(recipients, imState);
  const matched = resolvedList.find((item) => item.aiUserId === grantee.aiUserId);
  const resolvedBase = matched
    ? resolveRecipient(
      recipients.find((item) => item.ai_user_id === grantee.aiUserId)!,
      imState,
    ).label
    : baseGranteeLabel(grantee, imState);

  if (matched && matched.label !== resolvedBase) return matched.label;

  const hasRecipientCollision = recipients.some(
    (item) => item.ai_user_id !== grantee.aiUserId
      && resolveRecipient(item, imState).label === resolvedBase,
  );
  const hasPeerCollision = peerGrantees.some(
    (peer) => peer.aiUserId !== grantee.aiUserId
      && (
        recipients.some((r) => r.ai_user_id === peer.aiUserId)
          ? resolveRecipient(
            recipients.find((r) => r.ai_user_id === peer.aiUserId)!,
            imState,
          ).label
          : baseGranteeLabel(peer, imState)
      ) === resolvedBase,
  );
  if (hasRecipientCollision || hasPeerCollision) {
    return `${resolvedBase} · 账号 ${grantee.aiUserId}`;
  }
  return matched ? matched.label : resolvedBase;
}
