import type { TaskStatus } from '../generated/admin/admin.schemas';
import type {
  AdminTraceListResponse,
  AdminTracePersistedView,
  ListTracesApiV1AdminTracesGetParams,
} from '../generated/admin-trace/admin-trace.schemas';
import { customInstance } from './mutator';

export type {
  AdminTraceListResponse,
  AdminTracePersistedView,
  ListTracesApiV1AdminTracesGetParams,
};

export type TraceQueryMode = 'in_progress' | 'finalized';

export type TraceCompletenessStatus = 'in_progress' | 'unknown' | 'complete' | 'incomplete';

export type TraceDetailStatus =
  | 'full'
  | 'redacted'
  | 'truncated'
  | 'not_recorded'
  | 'invisible'
  | 'expired'
  | 'simulated';

export interface TraceAttemptExpectation {
  turn_id: string;
  logical_branch_id: string;
  batch_id: string;
  attempt_id: string;
}

export interface TraceCompletenessReport {
  run_id: string;
  status: TraceCompletenessStatus;
  expected_count: number;
  observed_count: number;
  missing: TraceAttemptExpectation[];
  unexpected: TraceAttemptExpectation[];
  invalid: TraceAttemptExpectation[];
  unattributed_events: number;
  start_receipt: string | null;
  plan_digest: string | null;
}

export interface TraceReviewNote {
  tenant_id: string;
  run_id: string;
  note_id: string;
  author: string;
  note: string;
  created_at: string;
}

export interface L2RetentionGrant {
  tenant_id: string;
  grant_id: string;
  run_id: string;
  granted_by: string;
  authorized_reviewers: string[];
  expires_at: string;
  revoked_at: string | null;
}

export interface AdminL2GrantRequest {
  run_id: string;
  authorized_reviewers: string[];
  expires_at: string;
}

export interface L2DetailRecord {
  status: TraceDetailStatus;
  detail_id: string;
  payload: Record<string, unknown> | null;
}

export interface AdminTaskEvidenceQuery {
  account?: string;
  session_id?: string;
  status?: TaskStatus;
  limit?: number;
}

export interface AdminTaskEvidenceItem {
  task_id: string;
  session_id: string;
  ai_user_id: string;
  account_label: string | null;
  is_current_user: boolean;
  status: TaskStatus;
  capability_id: string | null;
  capability_name: string | null;
  error_code: string | null;
  event_count: number;
  last_event_at: string | null;
}

export interface AdminTaskEvidenceListResponse {
  items: AdminTaskEvidenceItem[];
  total: number;
}

export interface AdminTaskAccountOption {
  ai_user_id: string;
  account_label: string | null;
  is_current_user: boolean;
  task_count: number;
  last_event_at: string | null;
}

export interface AdminTaskCurrentUser {
  ai_user_id: string;
  account_label: string | null;
}

export interface AdminTaskAccountListResponse {
  items: AdminTaskAccountOption[];
  current_user: AdminTaskCurrentUser;
}

/** 标准化任务证据查询条件（去空白、剔除空字段），供请求体与 React Query 缓存键共用。 */
export function normalizeTaskEvidenceQuery(
  input?: AdminTaskEvidenceQuery,
): AdminTaskEvidenceQuery {
  if (!input) return {};
  const next: AdminTaskEvidenceQuery = {};
  const account = input.account?.trim();
  const sessionId = input.session_id?.trim();
  if (account) next.account = account;
  if (sessionId) next.session_id = sessionId;
  if (input.status) next.status = input.status;
  if (typeof input.limit === 'number' && Number.isFinite(input.limit) && input.limit > 0) {
    next.limit = input.limit;
  }
  return next;
}

/**
 * 按账号/会话/状态查询当前租户脱敏任务证据列表（默认返回最近 50 条）。
 * 使用受 CSRF 保护的 POST JSON 请求体，避免登录账号明文进入 URL 或代理异常日志。
 */
export function listTaskEvidenceTasks(
  query?: AdminTaskEvidenceQuery,
  signal?: AbortSignal,
): Promise<AdminTaskEvidenceListResponse> {
  return customInstance<AdminTaskEvidenceListResponse>({
    url: '/api/v1/admin/task-evidence/tasks/query',
    method: 'POST',
    data: normalizeTaskEvidenceQuery(query),
    signal,
  });
}

/** 查询当前租户近期活跃任务账号选项（最多 100 个）及当前登录人身份标识。 */
export function listTaskEvidenceAccounts(
  signal?: AbortSignal,
): Promise<AdminTaskAccountListResponse> {
  return customInstance<AdminTaskAccountListResponse>({
    url: '/api/v1/admin/task-evidence/accounts',
    method: 'GET',
    signal,
  });
}

/** 分页查询持久化 Trace 事件流（支持 in_progress / finalized 模式与游标翻页突破 100 条上限）。 */
export function listAdminTracesPage(
  params: ListTracesApiV1AdminTracesGetParams,
  signal?: AbortSignal,
): Promise<AdminTraceListResponse> {
  const query: Record<string, string> = {};
  const traceId = params.trace_id?.trim();
  const taskId = params.task_id?.trim();
  const sessionId = params.session_id?.trim();
  const cursor = params.cursor?.trim();
  if (traceId) query.trace_id = traceId;
  if (taskId) query.task_id = taskId;
  if (sessionId) query.session_id = sessionId;
  if (cursor) query.cursor = cursor;
  if (params.query_mode) query.query_mode = params.query_mode;
  return customInstance<AdminTraceListResponse>({
    url: '/api/v1/admin/traces',
    method: 'GET',
    params: query,
    signal,
  });
}

/** 查询单次运行（优先传 V2 决策 run_id，后端亦兼容按任务 trace_id 解析唯一 V2 运行）的完整性核对报告。 */
export function getTraceCompleteness(
  runId: string,
  signal?: AbortSignal,
): Promise<TraceCompletenessReport> {
  return customInstance<TraceCompletenessReport>({
    url: `/api/v1/admin/traces/${encodeURIComponent(runId)}/completeness`,
    method: 'GET',
    signal,
  });
}

/** 查询单次运行的追加式人工复查批注列表。 */
export function listTraceReviewNotes(
  runId: string,
  signal?: AbortSignal,
): Promise<TraceReviewNote[]> {
  return customInstance<TraceReviewNote[]>({
    url: `/api/v1/admin/traces/${encodeURIComponent(runId)}/notes`,
    method: 'GET',
    signal,
  });
}

/** 为指定运行追加一条人工复查批注（追加式，不可覆盖或删除）。 */
export function addTraceReviewNote(
  runId: string,
  note: string,
): Promise<TraceReviewNote> {
  return customInstance<TraceReviewNote>({
    url: `/api/v1/admin/traces/${encodeURIComponent(runId)}/notes`,
    method: 'POST',
    data: { note },
  });
}

/** 申请限时只读 L2 明细留存授权（需要专项权限且后端已开启 L2 留存）。 */
export function grantTraceL2(
  payload: AdminL2GrantRequest,
): Promise<L2RetentionGrant> {
  return customInstance<L2RetentionGrant>({
    url: '/api/v1/admin/traces/l2/grants',
    method: 'POST',
    data: payload,
  });
}

/** 立即撤销指定的 L2 明细授权（后端返回 204 No Content）。 */
export async function revokeTraceL2(grantId: string): Promise<void> {
  await customInstance<null>({
    url: `/api/v1/admin/traces/l2/grants/${encodeURIComponent(grantId)}/revoke`,
    method: 'POST',
  });
}

/** 按授权与明细标识读取受控 L2 解密投影（后端按 7 态返回可见性与脱敏结果）。 */
export function readTraceL2Detail(
  grantId: string,
  detailId: string,
  signal?: AbortSignal,
): Promise<L2DetailRecord> {
  return customInstance<L2DetailRecord>({
    url: `/api/v1/admin/traces/l2/grants/${encodeURIComponent(grantId)}/details/${encodeURIComponent(detailId)}`,
    method: 'GET',
    signal,
  });
}
