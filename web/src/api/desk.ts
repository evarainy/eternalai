import { customInstance } from './mutator';

export type DeskOAStatus =
  | 'ok'
  | 'unbound'
  | 'expired'
  | 'permission_denied'
  | 'timeout'
  | 'upstream_error'
  | 'protocol_error'
  | 'not_configured';

export interface OAPendingDocumentItem {
  document_ref: string;
  title: string;
  drafter: string | null;
  drafted_at: string | null;
  link: string | null;
}

export interface OAPendingDocumentsResult {
  status: DeskOAStatus;
  items: OAPendingDocumentItem[];
  total: number;
  page: number;
  page_size: number;
  page_count: number;
  synced_at: string | null;
  message: string | null;
}

export interface OASystemMessageItem {
  message_id: string;
  title: string;
  content: string;
  source_name: string;
  occurred_at: string;
  business_state: string;
  link: string | null;
}

export interface OASystemMessagesResult {
  status: DeskOAStatus;
  items: OASystemMessageItem[];
  has_more: boolean;
  synced_at: string | null;
  message: string | null;
}

export type DeskZhywStatus =
  | 'ok'
  | 'unbound'
  | 'oa_login_required'
  | 'account_mismatch'
  | 'permission_denied'
  | 'timeout'
  | 'upstream_error'
  | 'protocol_error'
  | 'not_configured';

export type ZhywMetricKey =
  | 'zc'
  | 'zc_nan'
  | 'zc_nan_wcn'
  | 'zc_nv'
  | 'zc_nv_wcn'
  | 'sh'
  | 'wq'
  | 'slzf'
  | 'sfsd'
  | 'sfsq'
  | 'shei'
  | 'se'
  | 'xjf'
  | 'gj'
  | 'zy'
  | 'zy_gy'
  | 'zy_jwjz'
  | 'zy_jwzy'
  | 'zy_ljtq'
  | 'zy_txljtq'
  | 'bzy'
  | 'bzy_zyjwzx'
  | 'bzy_jhzs'
  | 'bzy_tt'
  | 'jrsy'
  | 'jrsy_xsy'
  | 'jrsy_ysdr'
  | 'sf_180'
  | 'sf_90'
  | 'sf_60'
  | 'sf_30'
  | 'sf_7'
  | 'sf_0'
  | 'sf_bysf'
  | 'sf_bywsf'
  | 'sf_xy'
  | 'jyrs';

export type ZhywSummaryCounts = Record<ZhywMetricKey, number | null>;

export interface ZhywSummaryResult {
  status: DeskZhywStatus;
  scope_label: string | null;
  counts: ZhywSummaryCounts | null;
  synced_at: string | null;
  message: string | null;
}

export interface ZhywTodoItem {
  task_id: string;
  proc_inst_id: string | null;
  proc_inst_name: string;
  proc_def_name: string | null;
  create_time: string | null;
  start_dept_name: string | null;
  handle_path: string | null;
  handle_url: string | null;
}

export interface ZhywTodosResult {
  status: DeskZhywStatus;
  items: ZhywTodoItem[];
  total: number;
  page: number;
  page_size: number;
  page_count: number;
  synced_at: string | null;
  message: string | null;
}

export interface ZhywInmateSummary {
  id: string;
  xm: string;
  bh: string | null;
  zj_hm_masked: string | null;
  jq_name: string | null;
  zf_zt1_label: string | null;
  zf_zt2_label: string | null;
  release_date: string | null;
  profile_url: string | null;
}

export interface ZhywInmateListResult {
  status: DeskZhywStatus;
  items: ZhywInmateSummary[];
  total: number | null;
  page: number;
  page_size: number;
  has_more: boolean;
  scope_label: string | null;
  synced_at: string | null;
  message: string | null;
}

export function getDeskOaPendingDocuments(
  page = 1,
  signal?: AbortSignal,
): Promise<OAPendingDocumentsResult> {
  return customInstance({
    url: '/api/v1/desk/oa/pending-documents',
    method: 'GET',
    params: { page },
    signal,
  });
}

export function getDeskOaSystemMessages(
  signal?: AbortSignal,
): Promise<OASystemMessagesResult> {
  return customInstance({
    url: '/api/v1/desk/oa/system-messages',
    method: 'GET',
    signal,
  });
}

export function getDeskZhywSummary(
  signal?: AbortSignal,
): Promise<ZhywSummaryResult> {
  return customInstance({
    url: '/api/v1/desk/zhyw/summary',
    method: 'GET',
    signal,
  });
}

export function getDeskZhywTodos(
  page = 1,
  pageSize = 20,
  signal?: AbortSignal,
): Promise<ZhywTodosResult> {
  return customInstance({
    url: '/api/v1/desk/zhyw/todos',
    method: 'GET',
    params: { page, page_size: pageSize },
    signal,
  });
}

/** 受 CSRF 保护的 POST 快查，关键词放正文不入 URL。 */
export function searchDeskZhywInmates(
  q: string,
  page = 1,
  signal?: AbortSignal,
): Promise<ZhywInmateListResult> {
  return customInstance({
    url: '/api/v1/desk/zhyw/inmates/search',
    method: 'POST',
    data: { q, page },
    signal,
  });
}

/** 受 CSRF 保护的 POST 下钻，仅提交服务端白名单 metric_key。 */
export function drilldownDeskZhyw(
  metricKey: ZhywMetricKey,
  page = 1,
  pageSize = 20,
  signal?: AbortSignal,
): Promise<ZhywInmateListResult> {
  return customInstance({
    url: '/api/v1/desk/zhyw/drilldown',
    method: 'POST',
    data: { metric_key: metricKey, page, page_size: pageSize },
    signal,
  });
}
