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

export interface AdminTaskAccountListResponse {
  items: AdminTaskAccountOption[];
}

function buildTaskEvidenceParams(
  query?: AdminTaskEvidenceQuery,
): Record<string, string | number> | undefined {
  if (!query) return undefined;
  const params: Record<string, string | number> = {};
  const account = query.account?.trim();
  const sessionId = query.session_id?.trim();
  if (account) params.account = account;
  if (sessionId) params.session_id = sessionId;
  if (query.status) params.status = query.status;
  if (typeof query.limit === 'number' && Number.isFinite(query.limit) && query.limit > 0) {
    params.limit = query.limit;
  }
  return Object.keys(params).length > 0 ? params : undefined;
}

/** 按账号/会话/状态查询当前租户脱敏任务证据列表（默认返回最近 50 条）。 */
export function listTaskEvidenceTasks(
  query?: AdminTaskEvidenceQuery,
  signal?: AbortSignal,
): Promise<AdminTaskEvidenceListResponse> {
  return customInstance<AdminTaskEvidenceListResponse>({
    url: '/api/v1/admin/task-evidence/tasks',
    method: 'GET',
    params: buildTaskEvidenceParams(query),
    signal,
  });
}

/** 查询当前租户近期活跃任务账号选项，供管理端按账号快速筛选。 */
export function listTaskEvidenceAccounts(
  signal?: AbortSignal,
): Promise<AdminTaskAccountListResponse> {
  return customInstance<AdminTaskAccountListResponse>({
    url: '/api/v1/admin/task-evidence/accounts',
    method: 'GET',
    signal,
  });
}
