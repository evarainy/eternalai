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

export type DeskU8Status =
  | 'live'
  | 'stale_captcha_required'
  | 'captcha_required'
  | 'unbound'
  | 'timeout'
  | 'upstream_error'
  | 'protocol_error'
  | 'not_configured';

export type U8BudgetNameSource = 'xmmc' | 'xm' | 'abstract' | 'unknown';

export interface U8BudgetSummary {
  total_amount: number;
  exec_amount: number;
  remaining_amount: number;
  exec_rate: number;
  remaining_rate: number;
}

export interface U8BudgetMonthItem {
  month: number;
  exec_amount: number;
  monthly_rate: number | null;
  cumulative_rate: number | null;
}

export interface U8BudgetRow {
  zbid: string;
  name: string;
  name_source: U8BudgetNameSource;
  department: string | null;
  function_subject: string | null;
  budget_amount: number;
  exec_amount: number;
  remaining_amount: number;
  exec_rate: number;
}

export interface U8BudgetTotalRow {
  budget_amount: number;
  exec_amount: number;
  remaining_amount: number;
  exec_rate: number | null;
}

export interface U8BudgetSnapshot {
  fiscal_year: string;
  unit: '万元';
  schemes: string[];
  summary: U8BudgetSummary;
  months: U8BudgetMonthItem[];
  rows: U8BudgetRow[];
  total_row: U8BudgetTotalRow;
  synced_at: string;
}

export interface U8BudgetResult {
  status: DeskU8Status;
  data: U8BudgetSnapshot | null;
  synced_at: string | null;
  message: string | null;
}

export interface U8SessionCreateResult {
  status: 'ready';
}

export interface DeskMemoItem {
  id: string;
  content: string;
  tag: string;
  done: boolean;
  created_at: string;
  updated_at: string;
}

export interface DeskMemoListResult {
  items: DeskMemoItem[];
}

export interface DeskMemoCreateInput {
  content: string;
  tag?: string;
}

export interface DeskMemoUpdateInput {
  content?: string;
  tag?: string;
  done?: boolean;
}

export type DeskMenjinStatus =
  | 'ok'
  | 'timeout'
  | 'upstream_error'
  | 'protocol_error'
  | 'not_configured';

export type MenjinPeriod = 'today' | 'month';

export type MenjinSearchRange = 'today' | '7d' | 'month';

export interface MenjinGateItem {
  id: string;
  name: string;
  status: string;
  is_primary: boolean;
  app_type_name: string | null;
}

export interface MenjinGatesResult {
  status: DeskMenjinStatus;
  items: MenjinGateItem[];
  synced_at: string | null;
  message: string | null;
}

export interface MenjinCategoryFlowItem {
  code: string;
  name: string;
  group: 'person' | 'vehicle' | 'item';
  in_count: number;
  out_count: number;
  in_prison: number;
  is_alarm: boolean;
}

export interface MenjinStatsResult {
  status: DeskMenjinStatus;
  period: MenjinPeriod;
  gate_id: string | null;
  person_in_total: number;
  person_out_total: number;
  person_in_prison_total: number;
  inmate_in_prison: number;
  vehicle_in_total: number;
  vehicle_out_total: number;
  vehicle_in_prison_total: number;
  item_in_total: number;
  item_out_total: number;
  item_in_prison_total: number;
  categories: MenjinCategoryFlowItem[];
  synced_at: string | null;
  message: string | null;
}

export interface MenjinInPrisonCategoryItem {
  code: string;
  name: string;
  group: 'person' | 'vehicle' | 'item';
  total: number;
  is_alarm: boolean;
}

export interface MenjinInPrisonResult {
  status: DeskMenjinStatus;
  gate_id: string | null;
  person_total: number;
  staff_and_visitor_total: number;
  internal_person_total: number;
  external_person_total: number;
  inmate_total: number;
  vehicle_total: number;
  internal_vehicle_total: number;
  external_vehicle_total: number;
  item_total: number;
  categories: MenjinInPrisonCategoryItem[];
  synced_at: string | null;
  message: string | null;
}

export interface MenjinAccessRecordItem {
  record_key: string;
  object_id: string;
  name: string;
  type_code: string;
  type_label: string;
  person_code: string | null;
  org_name: string | null;
  in_time: string | null;
  in_gate: string | null;
  out_time: string | null;
  out_gate: string | null;
  staying: boolean;
  duration_minutes: number | null;
  in_guider: string | null;
  out_guider: string | null;
  in_verifier: string | null;
  out_verifier: string | null;
  in_approvers: string[];
  out_approvers: string[];
  leave_way: string | null;
  voucher_type: string | null;
  approve_status: string | null;
  in_checked: boolean;
  out_checked: boolean;
  hand_checked: boolean;
  bring_tools: string[];
  bring_tool_person: string | null;
  person_num: number | null;
  driver_name: string | null;
  vehicle_type: string | null;
  car_use_type: string | null;
  remark: string | null;
}

export interface MenjinAccessSearchInput {
  name: string;
  range?: MenjinSearchRange;
  gate_id?: string | null;
  page?: number;
  page_size?: number;
}

export interface MenjinAccessSearchResult {
  status: DeskMenjinStatus;
  items: MenjinAccessRecordItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  synced_at: string | null;
  message: string | null;
}

export type DeskZhzxStatus =
  | 'ok'
  | 'unbound'
  | 'expired'
  | 'permission_denied'
  | 'timeout'
  | 'upstream_error'
  | 'protocol_error'
  | 'not_configured';

export interface ZhzxUnitItem {
  unit: string;
  duty_leader: string | null;
  leader_names: string[];
  registered: number | null;
  in_custody: number | null;
  duty_police: string | null;
  reserve_police: string | null;
  row_level: string | null;
}

export interface ZhzxSituationResult {
  status: DeskZhzxStatus;
  date: string;
  is_today: boolean;
  registered_total: number | null;
  in_custody_total: number | null;
  prev_registered_total: number | null;
  prev_in_custody_total: number | null;
  commander: string | null;
  duty_leader: string | null;
  duty_police: string | null;
  reserve_police: string | null;
  roster_leaders: string[];
  roster_officers: string[];
  units: ZhzxUnitItem[];
  data_level: 'prison' | 'district' | 'none';
  portal_url: string | null;
  synced_at: string | null;
  message: string | null;
}

export interface ZhzxCustodyDayItem {
  date: string;
  registered: number | null;
  in_custody: number | null;
  duty_leader: string | null;
  unit_count: number;
}

export interface ZhzxCustodyTrendResult {
  status: DeskZhzxStatus;
  date_from: string;
  date_to: string;
  unit: string | null;
  days: ZhzxCustodyDayItem[];
  synced_at: string | null;
  message: string | null;
}

export type DeskTijianStatus =
  | 'ok'
  | 'not_configured'
  | 'permission_denied'
  | 'not_found'
  | 'rate_limited'
  | 'timeout'
  | 'upstream_error'
  | 'protocol_error';

export type TijianEventStatus = 'draft' | 'published' | 'closed';
export type TijianEventPhase = 'not_started' | 'open' | 'ended';
export type TijianGender = '男' | '女';
export type TijianSource = 'self' | 'admin';

export interface TijianEventSummary {
  id: number;
  title: string;
  status: TijianEventStatus;
  phase: TijianEventPhase | null;
  start_at: number;
  end_at: number;
}

export interface TijianEventDetail extends TijianEventSummary {
  description: string;
  created_at: number;
  updated_at: number;
}

export interface TijianEventItem extends TijianEventDetail {
  institution_count: number;
  quota_total: number;
  registration_count: number;
  remaining_total: number;
}

export interface TijianEventsResult {
  status: DeskTijianStatus;
  items: TijianEventItem[];
  now: number | null;
  portal_url: string | null;
  synced_at: string | null;
  message: string | null;
}

export interface TijianInstitutionItem {
  id: number;
  name: string;
  address: string;
  note: string;
  quota: number;
  sort: number;
  count: number;
  remaining: number;
}

export interface TijianEventDetailResult {
  status: DeskTijianStatus;
  event: TijianEventDetail | null;
  institutions: TijianInstitutionItem[];
  now: number | null;
  portal_url: string | null;
  synced_at: string | null;
  message: string | null;
}

export interface TijianTotals {
  registrations: number;
  quota: number;
  remaining: number;
  today: number;
}

export interface TijianStatsInstitutionItem {
  id: number;
  name: string;
  quota: number;
  count: number;
  remaining: number;
}

export interface TijianDepartmentCount {
  name: string;
  count: number;
}

export interface TijianGenderStats {
  male: number;
  female: number;
}

export interface TijianAgeGroupItem {
  label: string;
  count: number;
}

export interface TijianDailyItem {
  date: string;
  count: number;
}

export interface TijianBreakdownItem {
  institution_id: number;
  institution_name: string;
  department_name: string;
  gender: TijianGender;
  count: number;
}

export interface TijianStatsResult {
  status: DeskTijianStatus;
  event: TijianEventSummary | null;
  totals: TijianTotals | null;
  institutions: TijianStatsInstitutionItem[];
  departments: TijianDepartmentCount[];
  gender: TijianGenderStats | null;
  age_groups: TijianAgeGroupItem[];
  daily: TijianDailyItem[];
  breakdown: TijianBreakdownItem[];
  now: number | null;
  portal_url: string | null;
  synced_at: string | null;
  message: string | null;
}

export interface TijianRegistrationItem {
  id: number;
  event_id: number;
  name: string;
  gender: TijianGender;
  age: number;
  id_card_masked: string;
  phone: string;
  department_id: number | null;
  department_name: string;
  institution_id: number;
  institution_name: string;
  source: TijianSource;
  created_at: number;
  updated_at: number;
}

export interface TijianRegistrationsSearchInput {
  event_id?: number | null;
  institution_id?: number | null;
  institution_name?: string | null;
  department_name?: string | null;
  gender?: TijianGender | null;
  keyword?: string | null;
  page?: number;
  page_size?: number;
}

export interface TijianRegistrationsResult {
  status: DeskTijianStatus;
  event: TijianEventSummary | null;
  total: number;
  page: number;
  page_size: number;
  items: TijianRegistrationItem[];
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

/** U8 财务预算执行情况（圆环 + 月度趋势 + 明细表，单位：万元）。 */
export function getDeskU8Budget(
  signal?: AbortSignal,
): Promise<U8BudgetResult> {
  return customInstance({
    url: '/api/v1/desk/u8/budget',
    method: 'GET',
    signal,
  });
}

/** 受 CSRF 保护的 POST 验证码建会话（与浏览器免登会话相互独立，响应不含 token）。 */
export function createDeskU8Session(
  answer: { guid: string; code: string },
  signal?: AbortSignal,
): Promise<U8SessionCreateResult> {
  return customInstance({
    url: '/api/v1/desk/u8/session',
    method: 'POST',
    data: answer,
    signal,
  });
}

/** 案头备忘录列表（按当前登录用户隔离）。 */
export function listDeskMemos(
  signal?: AbortSignal,
): Promise<DeskMemoListResult> {
  return customInstance({
    url: '/api/v1/desk/memos',
    method: 'GET',
    signal,
  });
}

export function createDeskMemo(
  payload: DeskMemoCreateInput,
  signal?: AbortSignal,
): Promise<DeskMemoItem> {
  return customInstance({
    url: '/api/v1/desk/memos',
    method: 'POST',
    data: payload,
    signal,
  });
}

export function updateDeskMemo(
  memoId: string,
  payload: DeskMemoUpdateInput,
  signal?: AbortSignal,
): Promise<DeskMemoItem> {
  return customInstance({
    url: `/api/v1/desk/memos/${encodeURIComponent(memoId)}`,
    method: 'PATCH',
    data: payload,
    signal,
  });
}

export function deleteDeskMemo(
  memoId: string,
  signal?: AbortSignal,
): Promise<null> {
  return customInstance({
    url: `/api/v1/desk/memos/${encodeURIComponent(memoId)}`,
    method: 'DELETE',
    signal,
  });
}

/** 智能门禁门岗列表（只读）。 */
export function getDeskMenjinGates(
  signal?: AbortSignal,
): Promise<MenjinGatesResult> {
  return customInstance({
    url: '/api/v1/desk/menjin/gates',
    method: 'GET',
    signal,
  });
}

/** 智能门禁进出分类统计（今日 / 本月，可选门岗）。 */
export function getDeskMenjinStats(
  period: MenjinPeriod,
  gateId?: string,
  signal?: AbortSignal,
): Promise<MenjinStatsResult> {
  return customInstance({
    url: '/api/v1/desk/menjin/stats',
    method: 'GET',
    params: {
      period,
      ...(gateId ? { gate_id: gateId } : {}),
    },
    signal,
  });
}

/** 智能门禁实时在监人员与车辆统计（可选门岗）。 */
export function getDeskMenjinInPrison(
  gateId?: string,
  signal?: AbortSignal,
): Promise<MenjinInPrisonResult> {
  return customInstance({
    url: '/api/v1/desk/menjin/in-prison',
    method: 'GET',
    params: gateId ? { gate_id: gateId } : undefined,
    signal,
  });
}

/** 受 CSRF 保护的 POST 门禁人员进出门查询，姓名仅放正文不入 URL。 */
export function searchDeskMenjinAccess(
  payload: MenjinAccessSearchInput,
  signal?: AbortSignal,
): Promise<MenjinAccessSearchResult> {
  return customInstance({
    url: '/api/v1/desk/menjin/access-search',
    method: 'POST',
    data: payload,
    signal,
  });
}

/** 指挥中心监管态势与值班明细（可选 YYYY-MM-DD 日期，默认上海时区今日）。 */
export function getDeskZhzxSituation(
  date?: string,
  signal?: AbortSignal,
): Promise<ZhzxSituationResult> {
  return customInstance({
    url: '/api/v1/desk/zhzx/situation',
    method: 'GET',
    params: date ? { date } : undefined,
    signal,
  });
}

/** 指挥中心押犯情况区间趋势（最多 31 天，可选按单位筛选）。 */
export function getDeskZhzxCustodyTrend(
  dateFrom: string,
  dateTo: string,
  unit?: string,
  signal?: AbortSignal,
): Promise<ZhzxCustodyTrendResult> {
  return customInstance({
    url: '/api/v1/desk/zhzx/custody-trend',
    method: 'GET',
    params: {
      date_from: dateFrom,
      date_to: dateTo,
      ...(unit ? { unit } : {}),
    },
    signal,
  });
}

export function getDeskTijianEvents(
  status?: TijianEventStatus,
  signal?: AbortSignal,
): Promise<TijianEventsResult> {
  return customInstance({
    url: '/api/v1/desk/tijian/events',
    method: 'GET',
    params: status ? { status } : undefined,
    signal,
  });
}

export function getDeskTijianCurrentEvent(
  signal?: AbortSignal,
): Promise<TijianEventDetailResult> {
  return customInstance({
    url: '/api/v1/desk/tijian/events/current',
    method: 'GET',
    signal,
  });
}

export function getDeskTijianEvent(
  eventId: number,
  signal?: AbortSignal,
): Promise<TijianEventDetailResult> {
  return customInstance({
    url: `/api/v1/desk/tijian/events/${eventId}`,
    method: 'GET',
    signal,
  });
}

export function getDeskTijianStats(
  eventId?: number | null,
  signal?: AbortSignal,
): Promise<TijianStatsResult> {
  return customInstance({
    url: '/api/v1/desk/tijian/stats',
    method: 'GET',
    params: typeof eventId === 'number' ? { event_id: eventId } : undefined,
    signal,
  });
}

export function searchDeskTijianRegistrations(
  input: TijianRegistrationsSearchInput,
  signal?: AbortSignal,
): Promise<TijianRegistrationsResult> {
  const data: Record<string, unknown> = {
    page: input.page ?? 1,
    page_size: input.page_size ?? 50,
  };
  if (typeof input.event_id === 'number') data.event_id = input.event_id;
  if (typeof input.institution_id === 'number') data.institution_id = input.institution_id;
  if (input.institution_name && input.institution_name.trim()) {
    data.institution_name = input.institution_name.trim();
  }
  if (input.department_name && input.department_name.trim()) {
    data.department_name = input.department_name.trim();
  }
  if (input.gender === '男' || input.gender === '女') data.gender = input.gender;
  if (input.keyword && input.keyword.trim()) data.keyword = input.keyword.trim();
  return customInstance({
    url: '/api/v1/desk/tijian/registrations/search',
    method: 'POST',
    data,
    signal,
  });
}

export type DeskWorkSummaryView =
  | 'list_assigned'
  | 'list_sent'
  | 'list_completed'
  | 'list_series';

export interface DeskWorkSummaryCoverage {
  page: number | null;
  page_size: number | null;
  total: number | null;
  raw_count: number | null;
  distinct_count: number | null;
  returned_count: number | null;
  has_more: boolean | null;
  has_more_basis: string | null;
  truncated: boolean;
}

export interface DeskWorkSummaryRawResponse {
  summary: string;
  data: Record<string, unknown>;
  scope: Record<string, unknown>;
  coverage: DeskWorkSummaryCoverage;
  observed_at: string | null;
  read_at: string | null;
  error_code: string | null;
  actions: Array<{ kind: string; label: string; reference: string | null }>;
  retention: 'normal' | 'temporary';
}

/** 首页与普通 Chat 共享的确定性工作台统计端点（Asia/Shanghai 业务日口径）。 */
export function getDeskWorkSummary(
  view: DeskWorkSummaryView,
  signal?: AbortSignal,
): Promise<DeskWorkSummaryRawResponse> {
  return customInstance({
    url: '/api/v1/desk/work-summary',
    method: 'GET',
    params: { view },
    signal,
  });
}

export type DeskErpStatus =
  | 'ok'
  | 'not_configured'
  | 'invalid_dept'
  | 'timeout'
  | 'upstream_error';

export type ErpDailyStatus =
  | 'met_stretch'
  | 'met_strive'
  | 'met_ensure'
  | 'below_ensure'
  | 'zero_output'
  | 'in_progress'
  | 'undetermined'
  | 'rest_day';

export type ErpTargetTier = 'ensure' | 'strive' | 'stretch';

export interface ErpDeptsResult {
  status: DeskErpStatus;
  items: string[];
  default_dept: string | null;
  message?: string | null;
}

export interface ErpPeriodData {
  current_date: string;
  dashboard_title: string;
  latest_work_date: string | null;
  effective_month: string | null;
  effective_month_label: string | null;
  month_start_date: string | null;
  month_end_date: string | null;
  month_planned_workdays: number | null;
  month_elapsed_planned_workdays?: number | null;
  month_worked_days: number;
  prev_month_start_date: string | null;
  prev_month_end_date: string | null;
  prev_month_planned_workdays: number | null;
  week_start_date: string | null;
  week_worked_days: number;
  current_week_start_date: string | null;
  prev_week_start_date: string | null;
  prev_week_end_date: string | null;
  prev_week_worked_days: number;
  red_yellow_ratio: number;
}

export interface ErpTaskProgressData {
  dept: string;
  project: string | null;
  effective_month: string | null;
  latest_work_date: string | null;
  target_ensure: number | null;
  target_strive: number | null;
  target_stretch: number | null;
  month_min_task_total: number | null;
  month_strive_task_total: number | null;
  week_task: number | null;
  weekly_actual: number;
  weekly_progress_rate: number | null;
  latest_day_output: number;
  week_to_latest_output: number;
  realtime_week_output: number;
  prev_week_output: number;
  month_to_latest_output: number;
  realtime_month_output: number;
  prev_month_output: number;
  latest_day_headcount: number | null;
  week_avg_headcount: number | null;
  prev_week_avg_headcount: number | null;
  month_avg_headcount: number | null;
  prev_month_avg_headcount: number | null;
  est_month_per_capita: number | null;
  prev_month_per_capita: number | null;
  est_month_mom_rate: number | null;
  week_daily_per_capita: number | null;
  prev_week_daily_per_capita: number | null;
  week_daily_wow_rate: number | null;
  latest_day_per_capita: number | null;
  month_per_capita: number | null;
  month_progress_rate: number | null;
  daily_notice: string | null;
}

export interface ErpLineProductItem {
  line_name: string;
  customer_short: string;
  product_short: string;
  output_amount: number;
  line_total_amount: number | null;
  share_ratio: number | null;
}

export interface ErpLineProgressItem {
  line_name: string;
  avg_headcount: number | null;
  mtd_output: number;
  target_ensure: number | null;
  target_strive: number | null;
  target_stretch: number | null;
  target_source: 'line' | 'dept' | 'none';
  est_month_output: number | null;
  est_month_per_capita: number | null;
  achieved_tier: ErpTargetTier | null;
  owner_name: string | null;
  owner_avatar_file: string | null;
  products: ErpLineProductItem[];
}

export interface ErpDailyProgressItem {
  work_date: string;
  date_label: string;
  effective_month: string | null;
  planned_weight: number;
  is_planned_workday: boolean;
  in_count: number;
  avg_headcount: number | null;
  actual_output: number;
  daily_min_target: number | null;
  daily_strive_target: number | null;
  daily_stretch_target: number | null;
  strive_rate: number | null;
  status: ErpDailyStatus;
  owners: string | null;
}

export interface ErpMeasureItem {
  measure_id: number;
  target_id: number;
  submitted_at: string;
  content: string;
}

export interface ErpStageTargetItem {
  id: number;
  stage_goal: string | null;
  problem_desc: string | null;
  improvement_plan: string | null;
  start_time: string | null;
  created_at: string | null;
  last_update_time: string | null;
  matched_fields: string[];
  recent_measures: ErpMeasureItem[];
}

export interface ErpLeaderItem {
  name: string;
  role: string;
  avatar_file: string | null;
  source_date: string | null;
}

export interface ErpStaffCountsData {
  status: DeskErpStatus;
  dept: string;
  snapshot_date: string | null;
  registered: number | null;
  working: number | null;
  hospitalized: number | null;
  outside: number | null;
  on_duty: number | null;
  auxiliary: number | null;
  new_staff: number | null;
}

export interface ErpDashboardResult {
  status: DeskErpStatus;
  dept: string;
  available_depts: string[];
  period: ErpPeriodData | null;
  task_progress: ErpTaskProgressData | null;
  lines: ErpLineProgressItem[];
  daily_progress: ErpDailyProgressItem[];
  stage_targets: ErpStageTargetItem[];
  active_customer_initials: string;
  duty_leader: ErpLeaderItem | null;
  labor_deputy: ErpLeaderItem | null;
  staff_counts: ErpStaffCountsData | null;
  synced_at?: string | null;
  message?: string | null;
}

/** ERP 生产经营分公司列表（只读）。 */
export function getDeskErpDepts(
  signal?: AbortSignal,
): Promise<ErpDeptsResult> {
  return customInstance({
    url: '/api/v1/desk/erp/depts',
    method: 'GET',
    signal,
  });
}

/** ERP 生产经营全量挂图数据（可选分公司与 YYYY-MM-DD 日期）。 */
export function getDeskErpDashboard(
  dept?: string,
  date?: string,
  signal?: AbortSignal,
): Promise<ErpDashboardResult> {
  const params: Record<string, string> = {};
  if (dept) params.dept = dept;
  if (date) params.date = date;
  return customInstance({
    url: '/api/v1/desk/erp/dashboard',
    method: 'GET',
    params: Object.keys(params).length > 0 ? params : undefined,
    signal,
  });
}

/** 受鉴权 ERP 领导/责任人头像代理 URL；文件名无效时返回 null 以便降级为首字徽章。 */
export function erpAvatarUrl(file: string | null | undefined): string | null {
  if (!file) return null;
  const trimmed = file.trim();
  if (!trimmed) return null;
  return `/api/v1/desk/erp/avatar?file=${encodeURIComponent(trimmed)}`;
}
