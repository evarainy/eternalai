import type {
  ConfirmCardPayloadTargetSystem,
  ResponseEnvelopeStatus,
} from '../generated/runtime/runtime.schemas';
import type { HistoryEnvelope } from '../generated/conversations/conversations.schemas';
import {
  isUserActionOutcome,
  type UserActionOutcome,
} from './userActionOutcome';
import { parseSheetFillPlan, type SheetFillPlan } from './sheetFillPlan';
import { parseSheetFillResult, type SheetFillResultView } from './sheetFillResult';
import {
  parseImBroadcastProposal,
  type ImBroadcastProposal,
} from './imBroadcastProposal';
import { parseUserSkillPayload, type UserSkillPayload } from './userSkill';
import {
  getDirectlyVisibleNormalBranches,
  hasRestrictedOrClarificationBranch,
  isDeterministicMultiSourceText,
  isTemporaryMultiSource,
  isValidSourceActionRef,
  multiSourceNormalSummaryText,
  multiSourceSafeSummaryText,
  parseMultiSourceResult,
  stripDeterministicMultiSourceSuffix,
  type MultiSourceResultView,
} from './multiSourceResult';

export const SAFE_INCOMPATIBLE_TEXT = '当前响应无法安全显示，请稍后重试。';

declare const __ETERNALAI_OA_BASE_URL__: string;
declare const __ETERNALAI_OA_ALLOWED_PATH_PREFIXES__: string;

const SUPPORTED_SCHEMA_VERSION = 'phase0.sdui.v1';
const responseStatuses = new Set<ResponseEnvelopeStatus>([
  'running',
  'completed',
  'cancelled',
  'confirmation_invalidated',
  'blocked',
  'waiting_user',
  'failed',
  'no_capability_found',
]);
const responseActions = new Set([
  'confirm',
  'bind_required',
  'clarify_scope',
  'none',
  null,
]);
type GeneratedTargetSystem = Exclude<ConfirmCardPayloadTargetSystem, null>;
const generatedTargetSystemMembership = {
  oa: true,
  u8: true,
  hikvision_ivms: true,
  business_platform: true,
  zhyw: true,
  menjin: true,
  zhzx: true,
} as const satisfies Record<GeneratedTargetSystem, true>;
const confirmPayloadKeys = new Set([
  'capability_id',
  'operation_summary',
  'target_system',
  'field_names',
  'displayed_argument_values',
]);

export type PresentationKind =
  | 'unconfirmed'
  | 'completed'
  | 'cancelled'
  | 'confirmation_invalidated'
  | 'clarification'
  | 'confirmation'
  | 'binding'
  | 'denied'
  | 'unavailable'
  | 'failed'
  | 'incompatible'
  | 'csrf'
  | 'session'
  | 'validation'
  | 'service'
  | 'network'
  | 'request_error';

export interface ConfirmCardView {
  capabilityId: string;
  operationSummary: string;
  targetSystem: ConfirmCardPayloadTargetSystem;
  fieldNames: string[];
  displayedArgumentValues: Record<string, string>;
}

export interface PendingWorkflowView {
  todoId: string;
  title: string;
  status: string;
  receivedAt: string;
  createdAt: string;
  workflowTypeId: string;
}

export interface SystemMessageView {
  messageId: string;
  title: string;
  content: string;
  sourceName: string;
  occurredAt: string;
  businessState: string;
  navigation:
    | { kind: 'allowed'; href: string }
    | { kind: 'deployment_unconfigured' | 'missing' | 'untrusted' };
}

export type RecordsIncompleteReason =
  | 'authoritative_count_missing'
  | 'authoritative_count_mismatch'
  | 'producer_completeness_missing'
  | 'producer_declared_incomplete'
  | 'returned_count_missing'
  | 'returned_count_mismatch';

export type RecordsView =
  | {
      kind: 'pending_workflows';
      items: PendingWorkflowView[];
      returnedCount: number | null;
      authoritativeCount: number | null;
      incomplete: boolean;
      incompleteReasons: RecordsIncompleteReason[];
    }
  | {
      kind: 'system_messages';
      items: SystemMessageView[];
      returnedCount: number | null;
      incomplete: boolean;
      incompleteReasons: RecordsIncompleteReason[];
    };

export interface ProjectedResponse {
  dFormCollection?: DFormCollectionReference;
  dFormCategoryOptions?: readonly string[];
  mcpRecoveryPath?: string;
  /** Fixed in-site entry of the MCP authorization hint; never a server-supplied link. */
  mcpAuthorizationPath?: string;
  /** Background OA pending report accepted by this reply; the card reads only the caller's own job. */
  reportJobId?: string;
  /** Server-validated sheet fill plan awaiting the user's confirmation (no job yet). */
  sheetFillPlan?: SheetFillPlan;
  /** Published or failed sheet workbench v2 result (`sheet_fill_result`). */
  sheetFillResult?: SheetFillResultView;
  /** In-place IM broadcast proposal awaiting explicit user confirmation (`data.im_broadcast_proposal`). */
  imBroadcastProposal?: ImBroadcastProposal;
  /** True when a clarification reply asks a follow-up for the current turn's attachments. */
  retainAttachments?: true;
  /** A personal saved flow card or result (`data.user_skill`). */
  userSkill?: UserSkillPayload;
  /** Structured v1 multi-source read projection (`data.kind === 'multi_source_result'`). */
  multiSource?: MultiSourceResultView;
  /** True when `text` is a safe concise model answer to render above `MultiSourceResultCard`. */
  hasMultiSourceAnswer?: true;
  /** A consumed continuation that must be removed from the current transcript. */
  invalidatedSourceActionRef?: string;
  /** The current-login reply used a selected private memo or sensitive card context. */
  temporaryTurn?: true;
  /** The entire turn came from an ephemeral private source (e.g. selected IM messages) and must never persist. */
  ephemeralTurn?: true;
  /** The user cancelled this plan card (kept with the transcript; never submitted). An
   * accepted plan instead keeps its job in `reportJobId`. */
  sheetFillCancelled?: true;
  /** Restored from saved conversation history: text, records and a card summary only. */
  readOnly?: true;
  /** Business summary of the card the saved reply carried (restored replies only). */
  cardSummary?: string;
  role: 'assistant';
  text: string;
  status?: ResponseEnvelopeStatus;
  presentationKind: PresentationKind;
  targetSystem?: GeneratedTargetSystem;
  responseId: string | null;
  confirm: ConfirmCardView | null;
  records: RecordsView | null;
  actionOutcome: UserActionOutcome | null;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export interface DFormCollectionReference {
  readonly task_id: string;
  readonly version: number;
}

function collectionReference(value: unknown): DFormCollectionReference | null {
  if (!isRecord(value) || Object.keys(value).length !== 2
      || typeof value.task_id !== 'string' || !/^[A-Za-z0-9_-]{1,96}$/.test(value.task_id)
      || typeof value.version !== 'number' || !Number.isInteger(value.version)
      || value.version < 1 || value.version > 32) return null;
  return { task_id: value.task_id, version: value.version };
}

function isGeneratedTargetSystem(value: unknown): value is GeneratedTargetSystem {
  return (
    typeof value === 'string' &&
    Object.prototype.hasOwnProperty.call(generatedTargetSystemMembership, value)
  );
}

export interface OaNavigationConfig {
  baseUrl: string;
  pathPrefixes: readonly string[];
}

interface NormalizedOaNavigationConfig {
  baseUrl: string;
  origin: string;
  pathPrefixes: readonly string[];
}

function deployedOaNavigationConfig(): OaNavigationConfig | null {
  let pathPrefixes: unknown;
  try {
    pathPrefixes = JSON.parse(__ETERNALAI_OA_ALLOWED_PATH_PREFIXES__);
  } catch {
    return null;
  }
  if (!Array.isArray(pathPrefixes)) {
    return null;
  }
  return {
    baseUrl: __ETERNALAI_OA_BASE_URL__,
    pathPrefixes,
  };
}

function hasControlCharacter(value: string): boolean {
  return Array.from(value).some((character) => {
    const codePoint = character.codePointAt(0);
    return codePoint !== undefined && (codePoint <= 0x1f || codePoint === 0x7f);
  });
}

function decodePathForSafety(path: string): string | null {
  let decoded = path;
  let stabilized = false;
  for (let remainingPasses = path.length + 1; remainingPasses > 0; remainingPasses -= 1) {
    let next: string;
    try {
      next = decodeURIComponent(decoded);
    } catch {
      return null;
    }
    if (next === decoded) {
      stabilized = true;
      break;
    }
    decoded = next;
  }
  if (!stabilized || hasControlCharacter(decoded) || decoded.includes('\\')) {
    return null;
  }
  if (decoded.split('/').some((segment) => segment === '.' || segment === '..')) {
    return null;
  }
  return decoded;
}

function normalizeOaNavigationConfig(
  config: OaNavigationConfig | null,
): NormalizedOaNavigationConfig | null {
  if (config === null || !config.baseUrl.trim() || config.pathPrefixes.length === 0) {
    return null;
  }
  const rawBaseUrl = config.baseUrl.trim().replace(/\/+$/, '');
  if (
    !/^https?:\/\/[^/\\?#]+(?:\/.*)?$/i.test(rawBaseUrl) ||
    hasControlCharacter(rawBaseUrl) ||
    rawBaseUrl.includes('\\') ||
    rawBaseUrl.includes('?') ||
    rawBaseUrl.includes('#')
  ) {
    return null;
  }
  const authority =
    rawBaseUrl.replace(/^https?:\/\//i, '').split('/', 1)[0] ?? '';
  let baseUrl: URL;
  try {
    baseUrl = new URL(rawBaseUrl);
  } catch {
    return null;
  }
  if (
    (baseUrl.protocol !== 'http:' && baseUrl.protocol !== 'https:') ||
    !baseUrl.hostname ||
    authority.includes('@') ||
    baseUrl.username !== '' ||
    baseUrl.password !== '' ||
    baseUrl.search !== '' ||
    baseUrl.hash !== ''
  ) {
    return null;
  }

  const pathPrefixes: string[] = [];
  for (const rawPrefix of config.pathPrefixes) {
    if (
      typeof rawPrefix !== 'string' ||
      !rawPrefix.startsWith('/') ||
      rawPrefix.startsWith('//') ||
      rawPrefix.includes('\\') ||
      rawPrefix.includes('?') ||
      rawPrefix.includes('#') ||
      decodePathForSafety(rawPrefix) === null
    ) {
      return null;
    }
    let parsedPrefix: URL;
    try {
      parsedPrefix = new URL(rawPrefix, baseUrl.origin);
    } catch {
      return null;
    }
    if (parsedPrefix.origin !== baseUrl.origin) {
      return null;
    }
    pathPrefixes.push(
      parsedPrefix.pathname === '/'
        ? '/'
        : parsedPrefix.pathname.replace(/\/+$/, ''),
    );
  }
  return {
    baseUrl: baseUrl.origin,
    origin: baseUrl.origin,
    pathPrefixes,
  };
}

function projectOaNavigation(
  link: string | null,
  config: NormalizedOaNavigationConfig | null,
): SystemMessageView['navigation'] {
  if (link === null || !link.trim()) {
    return { kind: 'missing' };
  }
  if (config === null) {
    return { kind: 'deployment_unconfigured' };
  }
  if (hasControlCharacter(link)) {
    return { kind: 'untrusted' };
  }

  const candidateText = link.trim();
  const pathText = candidateText.split(/[?#]/, 1)[0] ?? '';
  const isAbsoluteHttpUrl = /^https?:\/\//i.test(candidateText);
  const isRootRelativePath =
    candidateText.startsWith('/') && !candidateText.startsWith('//');
  if (
    candidateText.includes('\\') ||
    (!isAbsoluteHttpUrl && !isRootRelativePath) ||
    decodePathForSafety(pathText) === null
  ) {
    return { kind: 'untrusted' };
  }

  let candidate: URL;
  try {
    candidate = new URL(candidateText, config.baseUrl);
  } catch {
    return { kind: 'untrusted' };
  }
  if (
    (candidate.protocol !== 'http:' && candidate.protocol !== 'https:') ||
    candidate.username !== '' ||
    candidate.password !== '' ||
    candidate.origin !== config.origin
  ) {
    return { kind: 'untrusted' };
  }
  const pathAllowed = config.pathPrefixes.some(
    (prefix) =>
      prefix === '/' ||
      candidate.pathname === prefix ||
      candidate.pathname.startsWith(`${prefix}/`),
  );
  return pathAllowed
    ? { kind: 'allowed', href: candidate.href }
    : { kind: 'untrusted' };
}

function optionalCount(value: unknown): number | null {
  return typeof value === 'number' ? value : null;
}

function recordsIncompleteReasons(
  returnedCount: number | null,
  itemCount: number,
  isComplete: unknown,
  authoritativeCount?: number | null,
): RecordsIncompleteReason[] {
  const reasons: RecordsIncompleteReason[] = [];
  if (isComplete === undefined) {
    reasons.push('producer_completeness_missing');
  } else if (isComplete !== true) {
    reasons.push('producer_declared_incomplete');
  }
  if (returnedCount === null) {
    reasons.push('returned_count_missing');
  } else if (returnedCount !== itemCount) {
    reasons.push('returned_count_mismatch');
  }
  if (authoritativeCount === null) {
    reasons.push('authoritative_count_missing');
  } else if (authoritativeCount !== undefined && authoritativeCount !== itemCount) {
    reasons.push('authoritative_count_mismatch');
  }
  return reasons;
}

/**
 * 「打开 OA 办公系统」这条链接。
 *
 * 复用系统消息深链的**同一条**校验路径（`projectOaNavigation`）：目标 origin 必须等于部署配置的
 * `OA_BASE_URL`，路径必须落在 `ETERNALAI_OA_ALLOWED_PATH_PREFIXES` 放行的前缀里，任何一项不满足就
 * 判 `untrusted`、不给可点的链接。打开的路径取放行前缀表的第一项——它就是用户实际点击的 OA 深链前缀
 * （2026-09-01 事实确认：深链前缀只能来自用户真实点击的 OA URL，不得从后端 API 路径反推），不是这里
 * 编出来的一个地址。
 *
 * 用户浏览器自带 OA 的会话 cookie，因此新窗口打开即是已登录态，本函数不接任何后端。
 */
export function oaWorkbenchNavigation(
  navigationConfig: OaNavigationConfig | null = deployedOaNavigationConfig(),
): SystemMessageView['navigation'] {
  const config = normalizeOaNavigationConfig(navigationConfig);
  if (config === null) {
    return { kind: 'deployment_unconfigured' };
  }
  const entryPath = config.pathPrefixes[0];
  if (entryPath === undefined) {
    return { kind: 'deployment_unconfigured' };
  }
  return projectOaNavigation(entryPath, config);
}

/**
 * 复用与系统消息深链同一条 OA 链接校验路径：仅放行部署配置同源且命中白名单前缀的相对/绝对地址。
 */
export function oaLinkNavigation(
  link: string | null,
  navigationConfig: OaNavigationConfig | null = deployedOaNavigationConfig(),
): SystemMessageView['navigation'] {
  return projectOaNavigation(link, normalizeOaNavigationConfig(navigationConfig));
}

export function projectTextResponse(
  text: string,
  presentationKind: PresentationKind,
): ProjectedResponse {
  return {
    role: 'assistant',
    text,
    presentationKind,
    responseId: null,
    confirm: null,
    records: null,
    actionOutcome: null,
  };
}

export function incompatibleResponse(): ProjectedResponse {
  return projectTextResponse(SAFE_INCOMPATIBLE_TEXT, 'incompatible');
}

export function projectConfirmCard(value: unknown): ConfirmCardView | null {
  if (!isRecord(value) || value.component_type !== 'confirm_card') {
    return null;
  }
  const payload = value.payload;
  const payloadKeys = isRecord(payload) ? Object.keys(payload) : [];
  if (
    !isRecord(payload) ||
    payloadKeys.length !== confirmPayloadKeys.size ||
    !payloadKeys.every((key) => confirmPayloadKeys.has(key)) ||
    typeof payload.capability_id !== 'string' ||
    !payload.capability_id.trim() ||
    typeof payload.operation_summary !== 'string' ||
    !(
      payload.target_system === null ||
      isGeneratedTargetSystem(payload.target_system)
    ) ||
    !Array.isArray(payload.field_names) ||
    !payload.field_names.every((fieldName) => typeof fieldName === 'string') ||
    !isRecord(payload.displayed_argument_values)
  ) {
    return null;
  }
  const uiTargetSystem = value.target_system;
  if (
    !(
      uiTargetSystem === undefined ||
      uiTargetSystem === null ||
      isGeneratedTargetSystem(uiTargetSystem)
    ) ||
    (uiTargetSystem !== undefined &&
      uiTargetSystem !== null &&
      uiTargetSystem !== payload.target_system)
  ) {
    return null;
  }

  const displayedArgumentValues: Record<string, string> = {};
  for (const [fieldName, fieldValue] of Object.entries(
    payload.displayed_argument_values,
  )) {
    if (typeof fieldValue !== 'string') {
      return null;
    }
    displayedArgumentValues[fieldName] = fieldValue;
  }

  return {
    capabilityId: payload.capability_id,
    operationSummary: payload.operation_summary,
    targetSystem: payload.target_system,
    fieldNames: [...payload.field_names],
    displayedArgumentValues,
  };
}

function projectPendingWorkflows(data: unknown): RecordsView | null {
  if (!isRecord(data) || !Array.isArray(data.workflows)) {
    return null;
  }

  const items: PendingWorkflowView[] = [];
  for (const workflow of data.workflows) {
    if (
      !isRecord(workflow) ||
      typeof workflow.todo_id !== 'string' ||
      typeof workflow.title !== 'string' ||
      typeof workflow.status !== 'string' ||
      typeof workflow.received_at !== 'string' ||
      typeof workflow.created_at !== 'string' ||
      typeof workflow.workflow_type_id !== 'string'
    ) {
      return null;
    }
    items.push({
      todoId: workflow.todo_id,
      title: workflow.title,
      status: workflow.status,
      receivedAt: workflow.received_at,
      createdAt: workflow.created_at,
      workflowTypeId: workflow.workflow_type_id,
    });
  }

  const returnedCount = optionalCount(data.returned_count);
  const authoritativeCount = optionalCount(data.authoritative_count);
  const incompleteReasons = recordsIncompleteReasons(
    returnedCount,
    items.length,
    data.is_complete,
    authoritativeCount,
  );
  return {
    kind: 'pending_workflows',
    items,
    returnedCount,
    authoritativeCount,
    incomplete: incompleteReasons.length > 0,
    incompleteReasons,
  };
}

function projectSystemMessages(
  data: unknown,
  navigationConfig: NormalizedOaNavigationConfig | null,
): RecordsView | null {
  if (!isRecord(data) || !Array.isArray(data.messages)) {
    return null;
  }

  const items: SystemMessageView[] = [];
  for (const message of data.messages) {
    if (
      !isRecord(message) ||
      typeof message.message_id !== 'string' ||
      typeof message.title !== 'string' ||
      typeof message.content !== 'string' ||
      typeof message.source_name !== 'string' ||
      typeof message.occurred_at !== 'string' ||
      typeof message.business_state !== 'string' ||
      !(
        typeof message.link === 'string' ||
        message.link === null
      ) ||
      !(
        typeof message.mobile_link === 'string' ||
        message.mobile_link === null
      )
    ) {
      return null;
    }
    items.push({
      messageId: message.message_id,
      title: message.title,
      content: message.content,
      sourceName: message.source_name,
      occurredAt: message.occurred_at,
      businessState: message.business_state,
      navigation: projectOaNavigation(message.link, navigationConfig),
    });
  }

  const returnedCount = optionalCount(data.returned_count);
  const incompleteReasons = recordsIncompleteReasons(
    returnedCount,
    items.length,
    data.is_complete,
  );
  return {
    kind: 'system_messages',
    items,
    returnedCount,
    incomplete: incompleteReasons.length > 0,
    incompleteReasons,
  };
}

export function projectRecords(
  data: unknown,
  navigationConfig: OaNavigationConfig | null = deployedOaNavigationConfig(),
): RecordsView | null {
  return (
    projectPendingWorkflows(data) ??
    projectSystemMessages(data, normalizeOaNavigationConfig(navigationConfig))
  );
}

function structuredData(
  value: unknown,
  navigationConfig: OaNavigationConfig | null,
): {
  actionOutcome: UserActionOutcome | null;
  records: RecordsView | null;
  incompatible: boolean;
} {
  if (
    isRecord(value) &&
    Object.prototype.hasOwnProperty.call(value, 'action_outcome')
  ) {
    if (!isUserActionOutcome(value.action_outcome)) {
      return { actionOutcome: null, records: null, incompatible: true };
    }
    return {
      actionOutcome: value.action_outcome,
      records: projectRecords(value.result, navigationConfig),
      incompatible: false,
    };
  }
  return {
    actionOutcome: null,
    records: projectRecords(value, navigationConfig),
    incompatible: false,
  };
}

const REPORT_JOB_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

// Internal UI reason code of the backend MCP authorization card (bind_required).
const MCP_AUTHORIZATION_REASON = 'mcp_authorization_required';
export const MCP_CONNECTIONS_ANCHOR = 'mcp-connections';
const MCP_AUTHORIZATION_PATH = `/settings/bindings#${MCP_CONNECTIONS_ANCHOR}`;

const ORDINARY_TEMPORARY_FLAG_KEYS = new Set(['retain_attachments', 'temporary_turn']);

function temporaryTurnFlag(data: unknown): { temporaryTurn?: true } {
  if (!isRecord(data) || data.temporary_turn !== true) return {};
  return Object.keys(data).every((key) => ORDINARY_TEMPORARY_FLAG_KEYS.has(key))
    ? { temporaryTurn: true as const }
    : {};
}

export function isTemporaryChatReply(reply: ProjectedResponse): boolean {
  return (
    reply.temporaryTurn === true ||
    reply.ephemeralTurn === true ||
    isTemporaryMultiSource(reply.multiSource)
  );
}

export function shouldShowMultiSourceAnswer(entry: ProjectedResponse): boolean {
  if (entry.multiSource === undefined) return false;
  return (
    entry.hasMultiSourceAnswer === true &&
    entry.presentationKind === 'completed' &&
    entry.confirm === null &&
    !isTemporaryChatReply(entry) &&
    entry.multiSource.completion !== 'none' &&
    !entry.multiSource.hasConfirmationData &&
    entry.text.trim().length > 0
  );
}

/**
 * 助手回复允许复制的安全文本：
 * - 普通非临时且无受阻/分支内澄清分支的轮次沿用原正文；
 * - 阅后即焚临时轮严禁复制；
 * - 混合轮、临时轮或含受阻/分支内澄清分支的轮次仅允许复制 `multiSourceNormalSummaryText()`，
 *   不存在任何独立正常完成分支时返回 `null`（隐藏复制按钮）。
 */
export function safeCopyableAnswerText(entry: ProjectedResponse): string | null {
  if (entry.ephemeralTurn === true) return null;
  if (isTemporaryChatReply(entry) || hasRestrictedOrClarificationBranch(entry.multiSource)) {
    return entry.multiSource === undefined
      ? null
      : multiSourceNormalSummaryText(entry.multiSource);
  }
  const trimmed = entry.text.trim();
  return trimmed.length > 0 ? entry.text : null;
}

/**
 * 助手正文展示文本：独立回答直接展示；确认卡与空历史由来源/确认卡片承载；
 * 混合轮含局部追问时同时放行独立正常分支的安全摘要，不掩盖已完成正常结果；
 * 确定性来源汇总仅保留业务结论或受限提示，不把原始来源名与读取时间明细铺在折叠区外。
 */
export function visibleAssistantText(entry: ProjectedResponse): string | null {
  if (entry.multiSource !== undefined && entry.sheetFillResult !== undefined) {
    if (entry.confirm !== null) {
      return null;
    }
    if (entry.multiSource.clarification !== undefined) {
      return multiSourceNormalSummaryText(entry.multiSource);
    }
    const stripped = stripDeterministicMultiSourceSuffix(entry.text, entry.multiSource);
    return stripped.length > 0 ? stripped : null;
  }
  if (entry.multiSource === undefined || shouldShowMultiSourceAnswer(entry)) {
    return entry.text.trim() ? entry.text : null;
  }
  if (entry.confirm !== null || entry.multiSource.branches.length === 0) {
    return null;
  }
  if (entry.multiSource.clarification !== undefined) {
    return multiSourceNormalSummaryText(entry.multiSource);
  }
  if (!isDeterministicMultiSourceText(entry.text, entry.multiSource)) {
    return entry.text.trim() ? entry.text : null;
  }
  if (!isTemporaryChatReply(entry)) {
    const lines = entry.multiSource.branches
      .map((branch) => branch.summary.trim())
      .filter(Boolean);
    return lines.length > 0 ? lines.join('\n') : null;
  }
  const normalBranches = getDirectlyVisibleNormalBranches(entry.multiSource);
  const normalIds = new Set(normalBranches.map((branch) => branch.id));
  const lines = normalBranches
    .map((branch) => branch.summary.trim())
    .filter(Boolean);
  let tempCount = 0;
  let tempReturned = 0;
  let hasTempReturned = false;
  for (const branch of entry.multiSource.branches) {
    if (normalIds.has(branch.id)) continue;
    if (branch.retention === 'temporary') {
      tempCount += 1;
      if (branch.coverage?.returnedCount != null) {
        tempReturned += branch.coverage.returnedCount;
        hasTempReturned = true;
      }
    }
  }
  if (tempCount > 0) {
    lines.push(
      hasTempReturned
        ? `已查到 ${tempReturned} 条仅当前展示的受限结果，可点击下方「数据来源」展开查看明细。`
        : '已返回仅当前展示的受限结果，可点击下方「数据来源」展开查看明细。',
    );
  }
  return lines.length > 0 ? lines.join('\n') : null;
}

export function projectResponse(
  value: unknown,
  navigationConfig: OaNavigationConfig | null = deployedOaNavigationConfig(),
): ProjectedResponse {
  if (!isRecord(value) || value.schema_version !== SUPPORTED_SCHEMA_VERSION) {
    return incompatibleResponse();
  }
  if (
    typeof value.status !== 'string' ||
    !responseStatuses.has(value.status as ResponseEnvelopeStatus) ||
    typeof value.message !== 'string' ||
    typeof value.fallback_text !== 'string' ||
    !isRecord(value.ui)
  ) {
    return incompatibleResponse();
  }

  const status = value.status as ResponseEnvelopeStatus;
  const action = value.ui.action;
  const targetSystem = value.ui.target_system;
  if (
    !responseActions.has(action as string | null) ||
    !(
      targetSystem === undefined ||
      targetSystem === null ||
      isGeneratedTargetSystem(targetSystem)
    )
  ) {
    return incompatibleResponse();
  }

  const text = value.message.trim() || value.fallback_text.trim();
  if (!text) {
    return incompatibleResponse();
  }

  const data = structuredData(value.data, navigationConfig);
  if (data.incompatible) {
    return incompatibleResponse();
  }
  if (
    (data.actionOutcome === 'cancelled' || data.actionOutcome === 'confirmation_invalidated') &&
    status !== data.actionOutcome
  ) {
    return incompatibleResponse();
  }
  const responseId =
    typeof value.response_id === 'string' && value.response_id.trim()
      ? value.response_id
      : null;
  const base = {
    role: 'assistant' as const,
    text,
    status,
    responseId,
    confirm: null,
    records: data.records,
    actionOutcome: data.actionOutcome,
    ...mcpRecoveryReference(value.data),
  };

  if (isRecord(value.data) && value.data.kind === 'd_form_collection') {
    if (action !== 'none' || value.ui.component_type !== 'none') return incompatibleResponse();
    if (status === 'waiting_user' && value.data.outcome === 'waiting_user') {
      const reference = collectionReference(value.data.d_form_collection);
      if (reference === null || value.task_id !== reference.task_id) return incompatibleResponse();
      const options = value.data.category_options;
      if (!Array.isArray(options) || options.length > 64
          || options.some((item: unknown) => typeof item !== 'string' || !item.trim()
            || item.length > 100 || hasControlCharacter(item))
          || new Set(options).size !== options.length
          || typeof value.data.category_source_available !== 'boolean'
          || (!value.data.category_source_available && options.length !== 0)) {
        return incompatibleResponse();
      }
      return { ...base, presentationKind: 'clarification', dFormCollection: reference,
        dFormCategoryOptions: options };
    }
    if (status === 'running' && value.data.outcome === 'handoff_pending'
        && value.data.d_form_collection === null) {
      return { ...base, presentationKind: 'unconfirmed' };
    }
  }

  if (isRecord(value.data) && Object.prototype.hasOwnProperty.call(value.data, 'report_job')) {
    const reportJob = value.data.report_job;
    if (!isRecord(reportJob) || Object.keys(value.data).length !== 1
        || Object.keys(reportJob).length !== 1 || action !== 'none'
        || value.ui.component_type !== 'none') {
      return incompatibleResponse();
    }
    if (status === 'completed' && typeof reportJob.job_id === 'string'
        && REPORT_JOB_ID.test(reportJob.job_id)) {
      return { ...base, records: null, presentationKind: 'completed', reportJobId: reportJob.job_id };
    }
    if (status === 'failed' && reportJob.state === 'unconfirmed') {
      return { ...base, records: null, presentationKind: 'unconfirmed' };
    }
    return incompatibleResponse();
  }

  if (isRecord(value.data) && Object.prototype.hasOwnProperty.call(value.data, 'user_skill')) {
    const payload = parseUserSkillPayload(value.data.user_skill);
    if (payload === null || Object.keys(value.data).length !== 1
        || (status !== 'completed' && status !== 'failed')
        || action !== 'none' || value.ui.component_type !== 'none') {
      return incompatibleResponse();
    }
    return { ...base, records: null, presentationKind: status, userSkill: payload };
  }

  if (isRecord(value.data) && Object.prototype.hasOwnProperty.call(value.data, 'sheet_fill_plan')) {
    const plan = parseSheetFillPlan(value.data.sheet_fill_plan);
    if (plan === null || Object.keys(value.data).length !== 1 || status !== 'completed'
        || action !== 'none' || value.ui.component_type !== 'none') {
      return incompatibleResponse();
    }
    return { ...base, records: null, presentationKind: 'completed', sheetFillPlan: plan };
  }

  if (
    isRecord(value.data)
    && value.data.kind !== 'multi_source_result'
    && Object.prototype.hasOwnProperty.call(value.data, 'sheet_fill_result')
  ) {
    const sheetFillResult = parseSheetFillResult(value.data.sheet_fill_result);
    if (
      sheetFillResult === null
      || Object.keys(value.data).length !== 1
      || (action !== 'none' && action !== null)
      || value.ui.component_type !== 'none'
    ) {
      return incompatibleResponse();
    }
    const expectedStatus = sheetFillResult.status === 'published' ? 'completed' : 'failed';
    if (status !== expectedStatus) {
      return incompatibleResponse();
    }
    return {
      ...base,
      records: null,
      presentationKind: expectedStatus,
      sheetFillResult,
    };
  }

  if (isRecord(value.data) && Object.prototype.hasOwnProperty.call(value.data, 'im_broadcast_proposal')) {
    const proposal = parseImBroadcastProposal(value.data.im_broadcast_proposal);
    if (
      proposal === null
      || Object.keys(value.data).length !== 1
      || status !== 'completed'
      || (action !== 'none' && action !== null)
      || value.ui.component_type !== 'none'
    ) {
      return incompatibleResponse();
    }
    return {
      ...base,
      records: null,
      presentationKind: 'completed',
      imBroadcastProposal: proposal,
    };
  }

  if (isRecord(value.data) && value.data.kind === 'multi_source_result') {
    const multiSource = parseMultiSourceResult(value.data);
    if (multiSource === null) return incompatibleResponse();
    const sourceBase = {
      ...base,
      text: multiSource.clarification === undefined ? text : multiSourceSafeSummaryText(multiSource),
      records: null,
      multiSource,
      ...(multiSource.sheetFillResult === undefined
        ? {}
        : { sheetFillResult: multiSource.sheetFillResult }),
    };
    if (status === 'waiting_user' && action === 'confirm') {
      const confirm = projectConfirmCard(value.ui);
      if (confirm === null) return incompatibleResponse();
      return {
        ...sourceBase,
        ...mcpRecoveryReference(value.data.confirmation_data),
        presentationKind: 'confirmation',
        confirm,
      };
    }
    if (
      (status === 'completed' || status === 'blocked'
        || (status === 'failed' && multiSource.sheetFillResult !== undefined)) &&
      (action === 'none' || action === null) &&
      value.ui.component_type === 'none'
    ) {
      const trimmedMessage = value.message.trim();
      const hasMultiSourceAnswer =
        status === 'completed' &&
        !isTemporaryMultiSource(multiSource) &&
        multiSource.completion !== 'none' &&
        !multiSource.hasConfirmationData &&
        trimmedMessage.length > 0 &&
        trimmedMessage !== value.fallback_text.trim() &&
        !isDeterministicMultiSourceText(trimmedMessage, multiSource);
      return {
        ...sourceBase,
        ...(hasMultiSourceAnswer ? { hasMultiSourceAnswer: true as const } : {}),
        presentationKind: status === 'completed' ? 'completed' : status === 'failed' ? 'failed' : 'denied',
      };
    }
    return incompatibleResponse();
  }

  if (status === 'cancelled' || status === 'confirmation_invalidated') {
    const invalidatedSourceActionRef = isRecord(value.data) && Object.keys(value.data).length === 1
      && isValidSourceActionRef(value.data.invalidated_source_action_ref)
      ? value.data.invalidated_source_action_ref : undefined;
    if (
      status === 'cancelled' &&
      (action === 'none' || action === null) &&
      value.ui.component_type === 'none' &&
      (value.data == null || invalidatedSourceActionRef !== undefined)
    ) {
      return {
        ...base,
        records: null,
        actionOutcome: null,
        presentationKind: 'cancelled',
        ...(invalidatedSourceActionRef === undefined ? {} : { invalidatedSourceActionRef }),
      };
    }
    if (
      (action !== 'none' && action !== null) ||
      value.ui.component_type !== 'none' ||
      data.actionOutcome !== status ||
      !isRecord(value.data) || value.data.result !== null
    ) {
      return incompatibleResponse();
    }
    return { ...base, records: null, presentationKind: status };
  }
  if (status === 'completed' && (action === 'none' || action === null)) {
    const retainAttachments = isRecord(value.data) && value.data.retain_attachments === true;
    return {
      ...base,
      presentationKind: 'completed',
      ...(retainAttachments ? { retainAttachments: true as const } : {}),
      ...temporaryTurnFlag(value.data),
    };
  }
  if (status === 'blocked' && action === 'clarify_scope') {
    const retainAttachments = isRecord(value.data) && value.data.retain_attachments === true;
    return {
      ...base,
      presentationKind: 'clarification',
      ...(retainAttachments ? { retainAttachments: true as const } : {}),
      ...temporaryTurnFlag(value.data),
    };
  }
  if (status === 'waiting_user' && action === 'confirm') {
    return {
      ...base,
      presentationKind: 'confirmation',
      confirm: projectConfirmCard(value.ui),
    };
  }
  if (status === 'blocked' && action === 'bind_required') {
    return {
      ...base,
      presentationKind: 'binding',
      ...(typeof targetSystem === 'string'
        ? { targetSystem: targetSystem as GeneratedTargetSystem }
        : {}),
      ...(targetSystem === 'business_platform' &&
      value.ui.reason_code === MCP_AUTHORIZATION_REASON
        ? { mcpAuthorizationPath: MCP_AUTHORIZATION_PATH }
        : {}),
    };
  }
  if (status === 'blocked' && (action === 'none' || action === null)) {
    return { ...base, presentationKind: 'denied', ...temporaryTurnFlag(value.data) };
  }
  if (
    status === 'no_capability_found' &&
    (action === 'none' || action === null)
  ) {
    return { ...base, presentationKind: 'unavailable', ...temporaryTurnFlag(value.data) };
  }
  if (status === 'failed' && (action === 'none' || action === null)) {
    return { ...base, presentationKind: 'failed', ...temporaryTurnFlag(value.data) };
  }
  return incompatibleResponse();
}

const HISTORY_KINDS: Record<HistoryEnvelope['status'], PresentationKind> = {
  running: 'unconfirmed',
  completed: 'completed',
  cancelled: 'cancelled',
  confirmation_invalidated: 'confirmation_invalidated',
  blocked: 'denied',
  waiting_user: 'clarification',
  failed: 'failed',
  no_capability_found: 'unavailable',
};
// Cards only describe a reply that was still waiting on the user; a final status wins.
const HISTORY_CARD_SUMMARIES: Record<string, string> = {
  confirm_card: '当时这一步需要你确认，这里只能查看。',
  binding_required_card: '当时需要先绑定账号。',
  operator_handback_card: '当时这一步交给你处理，这里只能查看。',
};

function historyDataSummary(data: Record<string, unknown>): string | undefined {
  if ('report_job' in data) {
    return isRecord(data.report_job) && typeof data.report_job.job_id === 'string'
      ? '当时已受理导出任务。' : '当时导出任务是否受理尚未确认。';
  }
  if ('user_skill' in data) return '当时展示了「我的功能」卡片，这里只能查看。';
  if ('sheet_fill_plan' in data) return '当时给出了表格填写方案，这里只能查看。';
  if ('im_broadcast_summary' in data || 'im_broadcast_proposal' in data) {
    return '当时生成了 IM 群发确认卡，历史记录中不可重新发送。';
  }
  if (data.kind === 'd_form_collection') return '当时在追问报修信息，这里不能继续填写。';
  return undefined;
}

/**
 * A reply restored from conversation history. Only text, records and a card summary are
 * shown; nothing on it can be confirmed, submitted or sent again.
 */
export function projectHistoryReply(
  text: string,
  reply: HistoryEnvelope | null,
  navigationConfig: OaNavigationConfig | null = deployedOaNavigationConfig(),
): ProjectedResponse {
  if (reply === null) return { ...projectTextResponse(text, 'completed'), readOnly: true };
  const multiSource =
    isRecord(reply.data) && reply.data.kind === 'multi_source_result'
      ? parseMultiSourceResult(reply.data, { readOnly: true }) ?? undefined
      : undefined;
  const sheetFillResult =
    multiSource !== undefined
      ? multiSource.sheetFillResult
      : isRecord(reply.data) && Object.prototype.hasOwnProperty.call(reply.data, 'sheet_fill_result')
        ? parseSheetFillResult(reply.data.sheet_fill_result) ?? undefined
        : undefined;
  const data = structuredData(reply.data, navigationConfig);
  const card = reply.ui.component_type;
  const waiting = reply.status === 'waiting_user' || reply.status === 'blocked';
  const cardSummary = reply.ui.title?.trim()
    || (reply.data === null ? undefined : historyDataSummary(reply.data))
    || (waiting ? HISTORY_CARD_SUMMARIES[card] : undefined);
  const presentationKind: PresentationKind =
    reply.status === 'waiting_user' && card === 'confirm_card' ? 'confirmation'
      : reply.status === 'blocked' && card === 'binding_required_card' ? 'binding'
        // As live: a refused-or-unknown export is "not confirmed", not "failed".
        : reply.status === 'failed' && reply.data !== null && 'report_job' in reply.data
          ? 'unconfirmed' : HISTORY_KINDS[reply.status];
  const hasMultiSourceAnswer =
    multiSource !== undefined &&
    presentationKind === 'completed' &&
    !isTemporaryMultiSource(multiSource) &&
    multiSource.completion !== 'none' &&
    !multiSource.hasConfirmationData &&
    !isDeterministicMultiSourceText(text, multiSource);
  return {
    role: 'assistant',
    text,
    status: reply.status,
    presentationKind,
    responseId: null,
    confirm: null,
    records: multiSource !== undefined || sheetFillResult !== undefined ? null : data.records,
    actionOutcome: data.actionOutcome,
    readOnly: true,
    ...(multiSource === undefined ? {} : { multiSource }),
    ...(sheetFillResult === undefined ? {} : { sheetFillResult }),
    ...(hasMultiSourceAnswer ? { hasMultiSourceAnswer: true as const } : {}),
    ...(cardSummary === undefined ? {} : { cardSummary }),
  };
}

function mcpRecoveryReference(data: unknown): { mcpRecoveryPath?: string } {
  const reference = isRecord(data) && 'action_outcome' in data ? data.result : data;
  if (!isRecord(reference) ||
      Object.keys(reference).some((key) => !['operation_id', 'state', 'result'].includes(key)) ||
      typeof reference.operation_id !== 'string' || !/^[a-f0-9]{32}$/.test(reference.operation_id) ||
      typeof reference.state !== 'string' || ![
        'READY', 'WAITING_LOCAL_CONFIRM', 'WAITING_EXTERNAL_CONFIRM', 'SENDING', 'UNKNOWN',
        'VERIFIED_SUCCESS', 'FAILED', 'CANCELLED', 'EXPIRED',
      ].includes(reference.state)) return {};
  if (reference.result !== undefined && reference.result !== null &&
      (reference.state !== 'VERIFIED_SUCCESS' || !isRecord(reference.result))) return {};
  return { mcpRecoveryPath: `/settings/bindings?operation=${reference.operation_id}` };
}
