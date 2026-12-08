import type {
  DeskWorkSummaryCoverage,
  DeskWorkSummaryRawResponse,
} from '../../api/desk';
import { ApiError } from '../../api/mutator';

export type DeskWorkHandlingAction =
  | 'ai_draft'
  | 'self_serve'
  | 'go_source_system'
  | 'view_only';

export interface DeskWorkRow {
  readonly id: string;
  readonly title: string;
  readonly due_at: string | null;
  readonly source: 'work' | 'oa_snapshot';
  readonly handling_action: DeskWorkHandlingAction;
}

export interface DeskWorkHandlingCount {
  readonly action: DeskWorkHandlingAction;
  readonly label: string;
  readonly count: number;
}

export interface DeskWorkDayCount {
  readonly date: string;
  readonly count: number;
}

export interface DeskWorkOaSync {
  readonly status: string;
  readonly last_success_at: string | null;
}

export interface DeskOaRecentRow {
  readonly id: string;
  readonly title: string;
  readonly source_received_at: string;
}

export interface DeskAssignedSummaryView {
  readonly businessDate: string;
  readonly readAt: string | null;
  readonly due: {
    readonly overdue: readonly DeskWorkRow[];
    readonly today: readonly DeskWorkRow[];
    readonly tomorrow: readonly DeskWorkRow[];
  };
  readonly week: readonly DeskWorkDayCount[];
  readonly withoutDue: number;
  readonly handling: readonly DeskWorkHandlingCount[];
  readonly oaSync: DeskWorkOaSync | null;
  readonly oaTotal: number | null;
  readonly oaRecent: readonly DeskOaRecentRow[];
  readonly coverage: DeskWorkSummaryCoverage;
}

export interface DeskSentRow extends DeskWorkRow {
  readonly completed: number;
  readonly assigned: number;
  readonly status: string;
  readonly is_overdue: boolean;
}

export interface DeskSentSummaryView {
  readonly businessDate: string;
  readonly readAt: string | null;
  readonly active: number;
  readonly overdue: number;
  readonly dueToday: number;
  readonly items: readonly DeskSentRow[];
  readonly coverage: DeskWorkSummaryCoverage;
}

export interface DeskCompletedSummaryView {
  readonly businessDate: string;
  readonly readAt: string | null;
  readonly windowDays: number;
  readonly source: string;
  readonly completed: number;
  readonly withDue: number;
  readonly onTime: number;
  readonly coverage: DeskWorkSummaryCoverage;
}

export type DeskWorkSummaryViewKind = 'list_assigned' | 'list_sent' | 'list_completed';
export type DeskWorkSummaryData =
  | DeskAssignedSummaryView
  | DeskSentSummaryView
  | DeskCompletedSummaryView;

export const DESK_HANDLING_ACTION_LABELS: Record<DeskWorkHandlingAction, string> = {
  ai_draft: '让 AI 先写',
  self_serve: '我自己办',
  go_source_system: '去 OA 办',
  view_only: '先看看',
};

const BUSINESS_DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;
const WEEKDAY_SHORT = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'] as const;
const VALID_HANDLING_ACTIONS = new Set<string>([
  'ai_draft',
  'self_serve',
  'go_source_system',
  'view_only',
]);

const shanghaiClockFormatter = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});

const shanghaiMonthDayFormatter = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  month: 'numeric',
  day: 'numeric',
});

const shanghaiDatePartsFormatter = new Intl.DateTimeFormat('en-US', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function invalidPayload(code = 'adapter_payload_invalid', message = '工作台统计响应格式无效。'): never {
  throw new ApiError(502, code, message);
}

function nonNegativeInt(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : null;
}

function nullableInt(value: unknown): number | null {
  if (value === null || value === undefined) return null;
  return nonNegativeInt(value);
}

function parseEnvelopeBase(raw: DeskWorkSummaryRawResponse): {
  businessDate: string;
  readAt: string | null;
  data: Record<string, unknown>;
  scope: Record<string, unknown>;
  coverage: DeskWorkSummaryCoverage;
} {
  if (!isRecord(raw)) invalidPayload();
  if (raw.error_code !== null && raw.error_code !== undefined) {
    const code = typeof raw.error_code === 'string' && raw.error_code.length > 0
      ? raw.error_code
      : 'adapter_error';
    const message = typeof raw.summary === 'string' && raw.summary.trim().length > 0
      ? raw.summary.trim()
      : '暂时无法读取工作台统计。';
    throw new ApiError(502, code, message);
  }
  if (!isRecord(raw.scope) || typeof raw.scope.business_date !== 'string'
      || !BUSINESS_DATE_PATTERN.test(raw.scope.business_date)) {
    invalidPayload();
  }
  if (!isRecord(raw.data) || !isRecord(raw.coverage)) invalidPayload();
  const cov = raw.coverage;
  if (typeof cov.truncated !== 'boolean') invalidPayload();
  return {
    businessDate: raw.scope.business_date,
    readAt: typeof raw.read_at === 'string' ? raw.read_at : null,
    data: raw.data,
    scope: raw.scope,
    coverage: {
      page: nullableInt(cov.page),
      page_size: nullableInt(cov.page_size),
      total: nullableInt(cov.total),
      raw_count: nullableInt(cov.raw_count),
      distinct_count: nullableInt(cov.distinct_count),
      returned_count: nullableInt(cov.returned_count),
      has_more: typeof cov.has_more === 'boolean' ? cov.has_more : null,
      has_more_basis: typeof cov.has_more_basis === 'string' ? cov.has_more_basis : null,
      truncated: cov.truncated,
    },
  };
}

function parseWorkRow(value: unknown): DeskWorkRow {
  if (!isRecord(value) || typeof value.id !== 'string' || typeof value.title !== 'string') {
    invalidPayload();
  }
  if (value.source !== 'work' && value.source !== 'oa_snapshot') invalidPayload();
  if (typeof value.handling_action !== 'string' || !VALID_HANDLING_ACTIONS.has(value.handling_action)) {
    invalidPayload();
  }
  const dueAt = value.due_at === null || value.due_at === undefined
    ? null
    : typeof value.due_at === 'string'
      ? value.due_at
      : invalidPayload();
  return {
    id: value.id,
    title: value.title,
    due_at: dueAt,
    source: value.source,
    handling_action: value.handling_action as DeskWorkHandlingAction,
  };
}

export function parseAssignedWorkSummary(raw: DeskWorkSummaryRawResponse): DeskAssignedSummaryView {
  const { businessDate, readAt, data, coverage } = parseEnvelopeBase(raw);
  if (!isRecord(data.due) || !Array.isArray(data.due.overdue) || !Array.isArray(data.due.today)
      || !Array.isArray(data.due.tomorrow) || !Array.isArray(data.week)
      || !Array.isArray(data.handling)) {
    invalidPayload();
  }
  const withoutDue = nonNegativeInt(data.without_due);
  if (withoutDue === null) invalidPayload();

  const week: DeskWorkDayCount[] = data.week.map((entry) => {
    if (!isRecord(entry) || typeof entry.date !== 'string' || !BUSINESS_DATE_PATTERN.test(entry.date)) {
      invalidPayload();
    }
    const count = nonNegativeInt(entry.count);
    if (count === null) invalidPayload();
    return { date: entry.date, count };
  });

  const handling: DeskWorkHandlingCount[] = data.handling.map((entry) => {
    if (!isRecord(entry) || typeof entry.action !== 'string'
        || !VALID_HANDLING_ACTIONS.has(entry.action) || typeof entry.label !== 'string') {
      invalidPayload();
    }
    const count = nonNegativeInt(entry.count);
    if (count === null) invalidPayload();
    return {
      action: entry.action as DeskWorkHandlingAction,
      label: entry.label,
      count,
    };
  });

  let oaSync: DeskWorkOaSync | null = null;
  if (isRecord(data.oa_sync) && typeof data.oa_sync.status === 'string') {
    oaSync = {
      status: data.oa_sync.status,
      last_success_at:
        typeof data.oa_sync.last_success_at === 'string' ? data.oa_sync.last_success_at : null,
    };
  }

  let oaTotal: number | null = null;
  if (data.oa_total !== null && data.oa_total !== undefined) {
    const parsedOaTotal = nonNegativeInt(data.oa_total);
    if (parsedOaTotal === null) invalidPayload();
    oaTotal = parsedOaTotal;
  }

  const oaRecent: DeskOaRecentRow[] = [];
  if (data.oa_recent !== undefined && data.oa_recent !== null) {
    if (!Array.isArray(data.oa_recent)) invalidPayload();
    for (const entry of data.oa_recent) {
      if (
        !isRecord(entry) ||
        typeof entry.id !== 'string' ||
        typeof entry.title !== 'string' ||
        typeof entry.source_received_at !== 'string'
      ) {
        invalidPayload();
      }
      oaRecent.push({
        id: entry.id,
        title: entry.title,
        source_received_at: entry.source_received_at,
      });
    }
  }

  return {
    businessDate,
    readAt,
    due: {
      overdue: data.due.overdue.map(parseWorkRow),
      today: data.due.today.map(parseWorkRow),
      tomorrow: data.due.tomorrow.map(parseWorkRow),
    },
    week,
    withoutDue,
    handling,
    oaSync,
    oaTotal,
    oaRecent,
    coverage,
  };
}

export function parseSentWorkSummary(raw: DeskWorkSummaryRawResponse): DeskSentSummaryView {
  const { businessDate, readAt, data, coverage } = parseEnvelopeBase(raw);
  const active = nonNegativeInt(data.active);
  const overdue = nonNegativeInt(data.overdue);
  const dueToday = nonNegativeInt(data.due_today);
  if (active === null || overdue === null || dueToday === null || !Array.isArray(data.items)) {
    invalidPayload();
  }
  const items: DeskSentRow[] = data.items.map((item) => {
    const base = parseWorkRow(item);
    const record = item as Record<string, unknown>;
    const completed = nonNegativeInt(record.completed);
    const assigned = nonNegativeInt(record.assigned);
    if (
      completed === null ||
      assigned === null ||
      typeof record.status !== 'string' ||
      typeof record.is_overdue !== 'boolean'
    ) {
      invalidPayload();
    }
    return { ...base, completed, assigned, status: record.status, is_overdue: record.is_overdue };
  });
  return { businessDate, readAt, active, overdue, dueToday, items, coverage };
}

export function parseCompletedWorkSummary(raw: DeskWorkSummaryRawResponse): DeskCompletedSummaryView {
  const { businessDate, readAt, data, scope, coverage } = parseEnvelopeBase(raw);
  const completed = nonNegativeInt(data.completed);
  const withDue = nonNegativeInt(data.with_due);
  const onTime = nonNegativeInt(data.on_time);
  if (completed === null || withDue === null || onTime === null) invalidPayload();
  return {
    businessDate,
    readAt,
    windowDays: nonNegativeInt(scope.window_days) ?? 30,
    source: typeof scope.source === 'string' ? scope.source : 'internal',
    completed,
    withDue,
    onTime,
    coverage,
  };
}

export function isDeskCoverageIncomplete(coverage: DeskWorkSummaryCoverage): boolean {
  return coverage.truncated || coverage.has_more === true || coverage.total === null;
}

const NAIVE_ISO_PATTERN = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;

/** Parse an ISO timestamp, treating timezone-less strings as Asia/Shanghai (+08:00) to match backend. */
export function parseShanghaiTimestampMs(raw: string): number {
  const trimmed = raw.trim();
  if (NAIVE_ISO_PATTERN.test(trimmed)) {
    return Date.parse(`${trimmed.replace(' ', 'T')}+08:00`);
  }
  return Date.parse(trimmed);
}

export function formatShanghaiClock(timestampMs: number): string {
  return shanghaiClockFormatter.format(timestampMs);
}

export function formatShanghaiMonthDay(timestampMs: number): string {
  return shanghaiMonthDayFormatter.format(timestampMs);
}

export function shanghaiDateKey(timestampMs: number): string {
  const parts = shanghaiDatePartsFormatter.formatToParts(timestampMs);
  const year = parts.find((part) => part.type === 'year')?.value ?? '1970';
  const month = parts.find((part) => part.type === 'month')?.value ?? '01';
  const day = parts.find((part) => part.type === 'day')?.value ?? '01';
  return `${year}-${month}-${day}`;
}

function parseIsoDateUtcMs(isoDate: string): number {
  const match = BUSINESS_DATE_PATTERN.exec(isoDate);
  if (match === null) return Number.NaN;
  return Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
}

export function diffCalendarDays(laterIsoDate: string, earlierIsoDate: string): number {
  const later = parseIsoDateUtcMs(laterIsoDate);
  const earlier = parseIsoDateUtcMs(earlierIsoDate);
  if (Number.isNaN(later) || Number.isNaN(earlier)) return 0;
  return Math.round((later - earlier) / 86_400_000);
}

export interface DeskDueDisplayRow {
  readonly id: string;
  readonly when: string;
  readonly overdue: boolean;
  readonly title: string;
  readonly note: string;
}

export function toDeskDueDisplayRows(
  rows: readonly DeskWorkRow[],
  businessDate: string,
  overdue: boolean,
): DeskDueDisplayRow[] {
  return rows.map((row) => {
    let when = '–';
    if (row.due_at !== null) {
      const ts = parseShanghaiTimestampMs(row.due_at);
      if (!Number.isNaN(ts)) {
        const dueDate = shanghaiDateKey(ts);
        when = overdue && dueDate < businessDate
          ? formatShanghaiMonthDay(ts)
          : formatShanghaiClock(ts);
      }
    }
    const sourceLabel = row.source === 'work' ? '任务交办' : 'OA 办公';
    return {
      id: row.id,
      when,
      overdue,
      title: row.title,
      note: `${sourceLabel} · ${DESK_HANDLING_ACTION_LABELS[row.handling_action]}`,
    };
  });
}

export interface DeskWeekColumn {
  readonly date: string;
  readonly label: string;
  readonly value: number;
  readonly today: boolean;
}

export function toDeskWeekColumns(
  week: readonly DeskWorkDayCount[],
  businessDate: string,
): DeskWeekColumn[] {
  return week.map((entry) => {
    const offset = diffCalendarDays(entry.date, businessDate);
    const utcMs = parseIsoDateUtcMs(entry.date);
    const weekday = Number.isNaN(utcMs) ? entry.date : (WEEKDAY_SHORT[new Date(utcMs).getUTCDay()] ?? entry.date);
    return {
      date: entry.date,
      label: offset === 0 ? '今天' : offset === 1 ? '明天' : weekday,
      value: entry.count,
      today: offset === 0,
    };
  });
}

export interface DeskSentDisplayTask {
  readonly id: string;
  readonly title: string;
  readonly done: number;
  readonly total: number;
  readonly state: string;
  readonly tone: 'hot' | 'warn' | 'plain';
}

export function toDeskSentDisplayTasks(summary: DeskSentSummaryView): DeskSentDisplayTask[] {
  return summary.items.map((row) => {
    let state = '没有截止时间';
    let tone: DeskSentDisplayTask['tone'] = 'plain';
    if (row.due_at !== null) {
      const ts = parseShanghaiTimestampMs(row.due_at);
      if (!Number.isNaN(ts)) {
        const dueDate = shanghaiDateKey(ts);
        if (row.is_overdue) {
          if (dueDate < summary.businessDate) {
            const days = Math.max(1, diffCalendarDays(summary.businessDate, dueDate));
            state = `超期 ${days} 天`;
          } else {
            state = '今天已过截止时间';
          }
          tone = 'hot';
        } else if (dueDate === summary.businessDate) {
          state = `今天 ${formatShanghaiClock(ts)} 到期`;
          tone = 'warn';
        } else {
          state = `${formatShanghaiMonthDay(ts)} 到期`;
        }
      }
    }
    return {
      id: row.id,
      title: row.title,
      done: row.completed,
      total: row.assigned,
      state,
      tone,
    };
  });
}

export function formatShanghaiRelativeDay(timestampMs: number, businessDate: string): string {
  const dateKey = shanghaiDateKey(timestampMs);
  const diff = diffCalendarDays(businessDate, dateKey);
  if (diff === 0) return '今天';
  if (diff === 1) return '昨天';
  return formatShanghaiMonthDay(timestampMs);
}

/** Exact epoch ms when the given Asia/Shanghai (+08:00, no DST) business date rolls over to the next day. */
export function nextShanghaiMidnightMs(businessDate: string): number {
  if (!BUSINESS_DATE_PATTERN.test(businessDate)) return Number.NaN;
  const startMs = Date.parse(`${businessDate}T00:00:00+08:00`);
  return Number.isFinite(startMs) ? startMs + 86_400_000 : Number.NaN;
}

/**
 * Earliest future server-time boundary (an upcoming known task due_at or the Asia/Shanghai business
 * date rollover) at which the current snapshot should be refreshed from the server.
 * Never mutates displayed numbers locally; only computes when to ask the server for a fresh snapshot.
 */
export function nextDeskWorkSummaryBoundaryMs(
  view: DeskWorkSummaryViewKind,
  summary: DeskWorkSummaryData,
): number | null {
  const referenceMs = summary.readAt === null ? Number.NaN : parseShanghaiTimestampMs(summary.readAt);
  const candidates: number[] = [];
  const midnightMs = nextShanghaiMidnightMs(summary.businessDate);
  if (Number.isFinite(midnightMs)) {
    candidates.push(midnightMs);
  }
  const collectDue = (dueAt: string | null) => {
    if (dueAt === null) return;
    const dueMs = parseShanghaiTimestampMs(dueAt);
    if (!Number.isFinite(dueMs)) return;
    if (Number.isFinite(referenceMs) && dueMs <= referenceMs) return;
    candidates.push(dueMs);
  };
  if (view === 'list_assigned' && 'due' in summary) {
    for (const row of summary.due.today) collectDue(row.due_at);
    for (const row of summary.due.tomorrow) collectDue(row.due_at);
  } else if (view === 'list_sent' && 'items' in summary) {
    for (const row of summary.items) {
      if (!row.is_overdue) collectDue(row.due_at);
    }
  }
  if (candidates.length === 0) return null;
  return Math.min(...candidates);
}

/** True when `incoming` is strictly older than `existing` (prevents out-of-order responses regressing fresher snapshots). */
export function isDeskSummaryOlderThan(
  incoming: DeskWorkSummaryData,
  existing: DeskWorkSummaryData,
): boolean {
  if (incoming.businessDate !== existing.businessDate) {
    return incoming.businessDate < existing.businessDate;
  }
  if (incoming.readAt !== null && existing.readAt !== null) {
    const incomingMs = parseShanghaiTimestampMs(incoming.readAt);
    const existingMs = parseShanghaiTimestampMs(existing.readAt);
    if (Number.isFinite(incomingMs) && Number.isFinite(existingMs)) {
      return incomingMs < existingMs;
    }
  }
  return false;
}
