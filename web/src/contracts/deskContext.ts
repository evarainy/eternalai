import type { ZhywMetricKey } from '../api/desk';
import type {
  DeskChatContext,
  DeskChatContextCardId,
} from '../generated/runtime/runtime.schemas';

const CARD_METRICS = new Map<DeskChatContextCardId, ReadonlySet<ZhywMetricKey>>([
  ['zhyw_custody', new Set([
    'zy', 'zc', 'jyrs', 'jrsy', 'bzy', 'zy_jwjz', 'zy_jwzy', 'zy_ljtq', 'zy_txljtq',
    'bzy_zyjwzx', 'bzy_jhzs', 'bzy_tt',
  ])],
  ['zhyw_release', new Set([
    'sf_0', 'sf_7', 'sf_30', 'sf_60', 'sf_90', 'sf_180', 'sf_bysf', 'sf_bywsf', 'sf_xy',
  ])],
  ['zhyw_key', new Set([
    'sfsd', 'slzf', 'se', 'shei', 'sfsq', 'xjf', 'gj', 'sh', 'wq', 'zc_nan_wcn', 'zc_nv_wcn',
  ])],
]);
const GATE_CARDS = new Set<DeskChatContextCardId>([
  'mj_stats',
  'mj_in',
  'mj_search',
]);
const ZHZX_DATE_CARDS = new Set<DeskChatContextCardId>([
  'zhzx_situation',
  'zhzx_custody',
]);
const ERP_DEPT_CARDS = new Set<DeskChatContextCardId>([
  'erp_production',
  'erp_lines',
]);
const PAGE_CARDS = new Set<DeskChatContextCardId>([
  'oa_read',
  'zhyw_custody',
  'zhyw_release',
  'zhyw_key',
  'zhyw_todo',
  'zhyw_search',
  'u8_table',
  'mj_search',
]);
const SENSITIVE_DESK_CARDS = new Set<DeskChatContextCardId>([
  'zhyw_search',
  'mj_search',
  'notices',
]);
/**
 * Cards whose backend capabilities are strictly `normal` retention and whose built-in
 * prompt templates do not embed free-form user content (excludes `memo`, `notices`,
 * search cards, and `zhyw_*` drilldowns).
 */
const PERSISTABLE_NORMAL_DESK_CARDS = new Set<DeskChatContextCardId>([
  'todo',
  'types',
  'tasks',
  'week',
  'oa',
  'done',
  'oa_read',
  'apps',
  'zhyw_custody',
  'zhyw_release',
  'zhyw_key',
  'zhyw_todo',
  'u8_exec',
  'u8_table',
  'mj_stats',
  'mj_in',
  'zhzx_situation',
  'zhzx_custody',
  'erp_production',
  'erp_lines',
  'tj_exam',
]);
const GATE_ID_PATTERN = /^[A-Za-z0-9_.:-]{1,64}$/;
const MEMO_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ISO_DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

function isValidErpDept(value: string): boolean {
  if (value.length < 1 || value.length > 32) return false;
  for (const ch of value) {
    const code = ch.charCodeAt(0);
    if (code <= 0x1f || code === 0x7f) return false;
  }
  return true;
}

function isValidIsoDate(value: string): boolean {
  if (!ISO_DATE_PATTERN.test(value)) return false;
  const [y, m, d] = value.split('-').map(Number);
  if (y === undefined || m === undefined || d === undefined) return false;
  const parsed = new Date(Date.UTC(y, m - 1, d));
  return parsed.getUTCFullYear() === y && parsed.getUTCMonth() === m - 1 && parsed.getUTCDate() === d;
}

export type DeskMemoEntry =
  | { readonly operation: 'create_memo'; readonly memoId: null }
  | { readonly operation: 'edit_memo' | 'complete_memo' | 'remove_memo'; readonly memoId: string };

export function parseDeskMemoEntry(operation: unknown, memoId: unknown): DeskMemoEntry | null {
  if (operation === 'create_memo' && memoId == null) return { operation, memoId: null };
  if (
    (operation === 'edit_memo' || operation === 'complete_memo' || operation === 'remove_memo') &&
    typeof memoId === 'string' && MEMO_ID_PATTERN.test(memoId)
  ) {
    return { operation, memoId: memoId.toLowerCase() };
  }
  return null;
}

export const DESK_CARD_LABELS: Record<DeskChatContextCardId, string> = {
  todo: '今日要办',
  types: '待办按类型',
  tasks: '交办情况',
  week: '未来 7 天到期',
  oa: 'OA 办公',
  done: '近 30 天办结',
  oa_read: '待阅公文',
  notices: '通知与消息',
  apps: '常用应用',
  zhyw_custody: '押犯态势',
  zhyw_release: '释放预警',
  zhyw_key: '重点罪犯',
  zhyw_todo: '综合业务待办',
  zhyw_search: '罪犯快查',
  u8_exec: '预算执行情况',
  u8_table: '预算执行情况表',
  memo: '备忘录',
  mj_stats: '进出分类统计',
  mj_in: '在监人员与车辆',
  mj_search: '人员进出门查询',
  zhzx_situation: '监管态势',
  zhzx_custody: '押犯情况',
  erp_production: '生产脉搏',
  erp_lines: '值守与产线',
  tj_exam: '职工体检',
};

export const ZHYW_METRIC_LABELS: Record<ZhywMetricKey, string> = {
  zc: '在册',
  zc_nan: '在册男犯',
  zc_nan_wcn: '在册男未成年',
  zc_nv: '在册女犯',
  zc_nv_wcn: '在册女未成年',
  sh: '死缓',
  wq: '无期',
  slzf: '三类罪犯',
  sfsd: '涉毒犯',
  sfsq: '涉枪犯',
  shei: '涉黑犯',
  se: '涉恶犯',
  xjf: '邪教犯',
  gj: '外籍犯',
  zy: '在押',
  zy_gy: '关押',
  zy_jwjz: '监外就诊',
  zy_jwzy: '监外住院',
  zy_ljtq: '离监探亲',
  zy_txljtq: '特许离监探亲',
  bzy: '不在押',
  bzy_zyjwzx: '暂予监外执行',
  bzy_jhzs: '解回再审',
  bzy_tt: '脱逃',
  jrsy: '今日收押',
  jrsy_xsy: '今日新收押',
  jrsy_ysdr: '今日余刑调入',
  sf_180: '180天内预计释放',
  sf_90: '90天内预计释放',
  sf_60: '60天内预计释放',
  sf_30: '30天内预计释放',
  sf_7: '7天内预计释放',
  sf_0: '今日预计释放',
  sf_bysf: '本月已释',
  sf_bywsf: '本月待释',
  sf_xy: '下月预计释放',
  jyrs: '寄押',
};

const PERIOD_LABELS: Record<'today' | '7d' | 'month', string> = {
  today: '今日',
  '7d': '近 7 天',
  month: '本月',
};

export interface DeskContextInput {
  readonly card_id: DeskChatContextCardId;
  readonly memo_id?: string | null;
  readonly metric?: ZhywMetricKey | null;
  readonly gate_id?: string | null;
  readonly period?: 'today' | '7d' | 'month' | null;
  readonly page?: number | null;
  readonly date?: string | null;
  readonly dept?: string | null;
  readonly event_id?: number | null;
}

/**
 * Strip controls disallowed for `card_id` so the client never sends invalid or sensitive
 * values in `HandleRequest.desk_context` (the server still re-verifies every control).
 */
export function buildDeskChatContext(input: DeskContextInput): DeskChatContext {
  const result: DeskChatContext = {
    version: 1,
    card_id: input.card_id,
  };
  if (input.card_id === 'memo' && typeof input.memo_id === 'string' && MEMO_ID_PATTERN.test(input.memo_id)) {
    result.memo_id = input.memo_id.toLowerCase();
  }
  if (input.metric != null && CARD_METRICS.get(input.card_id)?.has(input.metric)) {
    result.metric = input.metric;
  }
  if (
    typeof input.gate_id === 'string' &&
    GATE_CARDS.has(input.card_id) &&
    GATE_ID_PATTERN.test(input.gate_id)
  ) {
    result.gate_id = input.gate_id;
  }
  if (input.period != null) {
    if (
      (input.card_id === 'mj_stats' && (input.period === 'today' || input.period === 'month')) ||
      (input.card_id === 'mj_search' &&
        (input.period === 'today' || input.period === '7d' || input.period === 'month'))
    ) {
      result.period = input.period;
    }
  }
  if (
    typeof input.page === 'number' &&
    Number.isInteger(input.page) &&
    input.page >= 1 &&
    input.page <= 1000 &&
    PAGE_CARDS.has(input.card_id)
  ) {
    result.page = input.page;
  }
  if (
    typeof input.date === 'string' &&
    ZHZX_DATE_CARDS.has(input.card_id) &&
    isValidIsoDate(input.date)
  ) {
    result.date = input.date;
  }
  if (
    typeof input.dept === 'string' &&
    ERP_DEPT_CARDS.has(input.card_id)
  ) {
    const trimmed = input.dept.trim();
    if (isValidErpDept(trimmed)) {
      result.dept = trimmed;
    }
  }
  if (
    typeof input.event_id === 'number' &&
    Number.isSafeInteger(input.event_id) &&
    input.event_id >= 1 &&
    input.card_id === 'tj_exam'
  ) {
    result.event_id = input.event_id;
  }
  return result;
}

export function isSensitiveDeskContext(context: DeskChatContext | null | undefined): boolean {
  if (context == null) return false;
  if (context.card_id === 'memo' && context.memo_id != null) return true;
  if (SENSITIVE_DESK_CARDS.has(context.card_id)) return true;
  if (CARD_METRICS.has(context.card_id) && (context.metric != null || context.page != null)) {
    return true;
  }
  return false;
}

export function isPersistableNormalDeskContext(
  context: DeskChatContext | null | undefined,
): context is DeskChatContext {
  if (context == null) return false;
  if (!PERSISTABLE_NORMAL_DESK_CARDS.has(context.card_id)) return false;
  if (CARD_METRICS.has(context.card_id) && (context.metric != null || context.page != null)) {
    return false;
  }
  return true;
}

/** Safe display label for the composer chip; never includes user-entered search terms. */
export function describeDeskContext(context: DeskChatContext): string {
  const parts: string[] = [DESK_CARD_LABELS[context.card_id]];
  if (context.card_id === 'memo' && context.memo_id != null) parts.push('已选条目');
  if (context.metric != null && Object.prototype.hasOwnProperty.call(ZHYW_METRIC_LABELS, context.metric)) {
    parts.push(ZHYW_METRIC_LABELS[context.metric]);
  }
  if (context.period != null) {
    parts.push(PERIOD_LABELS[context.period]);
  }
  if (context.gate_id != null) {
    parts.push('已选门岗');
  }
  if (context.page != null) {
    parts.push(`第 ${context.page} 页`);
  }
  if (context.date != null) {
    parts.push(context.date);
  }
  if (context.dept != null) {
    parts.push(context.dept);
  }
  if (context.event_id != null) {
    parts.push(`活动 #${context.event_id}`);
  }
  return parts.join(' · ');
}
