import type { TaskStatus } from '../generated/admin/admin.schemas';
import { customInstance } from './mutator';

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
