import { useQuery, useQueryClient } from '@tanstack/react-query';
import type { UseQueryOptions, UseQueryResult } from '@tanstack/react-query';
import {
  getDeskErpDashboard,
  getDeskErpDepts,
  getDeskMenjinGates,
  getDeskMenjinInPrison,
  getDeskMenjinStats,
  getDeskOaPendingDocuments,
  getDeskOaSystemMessages,
  getDeskTijianCurrentEvent,
  getDeskTijianEvent,
  getDeskTijianEvents,
  getDeskTijianStats,
  getDeskU8Budget,
  getDeskWorkSummary,
  getDeskZhywSummary,
  getDeskZhywTodos,
  getDeskZhzxCustodyTrend,
  getDeskZhzxSituation,
  listDeskMemos,
} from '../../api/desk';
import type { MenjinPeriod, ZhzxSituationResult } from '../../api/desk';
import { useIdentityUnconfirmed } from '../../app/identity';
import { useAuthStore } from '../../stores/authStore';
import {
  isDeskSummaryOlderThan,
  nextDeskWorkSummaryBoundaryMs,
  nextShanghaiMidnightMs,
  parseAssignedWorkSummary,
  parseCompletedWorkSummary,
  parseSentWorkSummary,
  parseShanghaiTimestampMs,
} from './deskWorkSummary';
import type {
  DeskAssignedSummaryView,
  DeskCompletedSummaryView,
  DeskSentSummaryView,
  DeskWorkSummaryData,
  DeskWorkSummaryViewKind,
} from './deskWorkSummary';

/**
 * 案头卡片的数据。每张卡片各取各的：一个来源不通只影响用它的那几张，别的照常。
 * 先显示上次的数据再刷新（同一个 key 的缓存一分钟内直接复用）。
 * 各种小结的算法在 `shared/work/workSummaries.ts`，这里只管取数。
 */
export * from '../../shared/work/workSummaries';

const STALE_TIME_MS = 60_000;
const BOUNDARY_GRACE_MS = 1_000;

/**
 * 距离当前快照下一次服务端到期/Asia/Shanghai 跨日边界的毫秒数（以服务端 `read_at` 与
 * TanStack Query 记录的 `dataUpdatedAt` 对齐，客户端时钟不自行修改展示数字）。
 */
function workSummaryBoundaryRemainingMs(
  view: DeskWorkSummaryViewKind,
  data: DeskWorkSummaryData | undefined,
  dataUpdatedAt: number,
): number | null {
  if (data === undefined || dataUpdatedAt <= 0) return null;
  const boundaryMs = nextDeskWorkSummaryBoundaryMs(view, data);
  if (boundaryMs === null) return null;
  const readAtMs = data.readAt === null ? Number.NaN : parseShanghaiTimestampMs(data.readAt);
  if (Number.isFinite(readAtMs)) {
    const serverDelayMs = boundaryMs - readAtMs + BOUNDARY_GRACE_MS;
    if (serverDelayMs <= 0) return null;
    return serverDelayMs - (Date.now() - dataUpdatedAt);
  }
  return boundaryMs - Date.now() + BOUNDARY_GRACE_MS;
}

export interface OldNotificationItem {
  sourceKey: string;
  title: string;
  summary: string;
  timestamp: number | null;
  unread: number;
  link: string | null;
}

export interface OldNotificationsSnapshot {
  phase: string;
  listLoading: boolean;
  listFailed: boolean;
  unreadTotal: number;
  items: readonly OldNotificationItem[];
}

export function useDeskQuery<T>(
  name: string | readonly unknown[],
  queryFn: (context: { signal: AbortSignal }) => Promise<T>,
  options?: {
    enabled?: boolean;
    retry?: boolean | number;
    refetchOnWindowFocus?: UseQueryOptions<T>['refetchOnWindowFocus'];
    refetchInterval?: UseQueryOptions<T>['refetchInterval'];
    refetchOnMount?: 'always';
  },
) {
  const generation = useAuthStore((state) => state.generation);
  const unconfirmed = useIdentityUnconfirmed();
  const key = Array.isArray(name) ? ['desk', generation, ...name] : ['desk', generation, name];
  const enabled = (options?.enabled ?? true) && !unconfirmed;
  return useQuery({
    queryKey: key,
    queryFn,
    staleTime: STALE_TIME_MS,
    enabled,
    ...(options?.retry !== undefined ? { retry: options.retry } : {}),
    ...(options?.refetchOnWindowFocus !== undefined
      ? { refetchOnWindowFocus: options.refetchOnWindowFocus }
      : {}),
    ...(options?.refetchInterval !== undefined
      ? { refetchInterval: options.refetchInterval }
      : {}),
    ...(options?.refetchOnMount === undefined ? {} : { refetchOnMount: options.refetchOnMount }),
  });
}

/**
 * 首页与普通 Chat 共享的确定性工作台统计（Asia/Shanghai 业务日口径，按登录代次隔离）。
 * 同 view 的卡片与顶部统计共享同一条 React Query 缓存；活动页越过已知截止点或
 * Asia/Shanghai 跨日时由原生 `refetchInterval` 触发单次共享重取，回到可见页由
 * `refetchOnWindowFocus` 刷新。
 */
export function useDeskWorkSummary(
  view: 'list_assigned',
  enabled?: boolean,
): UseQueryResult<DeskAssignedSummaryView>;
export function useDeskWorkSummary(
  view: 'list_sent',
  enabled?: boolean,
): UseQueryResult<DeskSentSummaryView>;
export function useDeskWorkSummary(
  view: 'list_completed',
  enabled?: boolean,
): UseQueryResult<DeskCompletedSummaryView>;
export function useDeskWorkSummary(
  view: DeskWorkSummaryViewKind,
  enabled = true,
): UseQueryResult<DeskWorkSummaryData> {
  const queryClient = useQueryClient();
  const generation = useAuthStore((state) => state.generation);
  return useDeskQuery<DeskWorkSummaryData>(
    ['work-summary', view] as const,
    async ({ signal }) => {
      const requestGeneration = generation;
      const raw = await getDeskWorkSummary(view, signal);
      const parsed: DeskWorkSummaryData =
        view === 'list_assigned'
          ? parseAssignedWorkSummary(raw)
          : view === 'list_sent'
            ? parseSentWorkSummary(raw)
            : parseCompletedWorkSummary(raw);
      if (useAuthStore.getState().generation !== requestGeneration) {
        return parsed;
      }
      const existing = queryClient.getQueryData<DeskWorkSummaryData>([
        'desk',
        requestGeneration,
        'work-summary',
        view,
      ]);
      if (existing !== undefined && isDeskSummaryOlderThan(parsed, existing)) {
        return existing;
      }
      return parsed;
    },
    {
      enabled,
      retry: false,
      refetchInterval: (query) => {
        if (query.state.status === 'error') return false;
        const remaining = workSummaryBoundaryRemainingMs(
          view,
          query.state.data,
          query.state.dataUpdatedAt,
        );
        return remaining !== null && remaining > 0 ? remaining : false;
      },
      refetchOnWindowFocus: (query) => {
        const remaining = workSummaryBoundaryRemainingMs(
          view,
          query.state.data,
          query.state.dataUpdatedAt,
        );
        return remaining !== null && remaining <= 0 ? 'always' : true;
      },
    },
  );
}

/** OA 待阅公文（按页只读）。 */
export function useDeskOaPendingDocuments(page = 1, enabled = true) {
  return useDeskQuery(
    ['oa-pending-documents', page] as const,
    ({ signal }) => getDeskOaPendingDocuments(page, signal),
    { enabled, retry: false },
  );
}

/** OA 系统消息（仅首屏，不沿游标全量聚合）。 */
export function useDeskOaSystemMessages(enabled = true) {
  return useDeskQuery(
    'oa-system-messages',
    ({ signal }) => getDeskOaSystemMessages(signal),
    { enabled, retry: false },
  );
}

/** 综合业务平台汇总统计（getJrgz + getJy + 按需 getInfo 范围标签）。 */
export function useDeskZhywSummary(enabled = true) {
  return useDeskQuery(
    'zhyw-summary',
    ({ signal }) => getDeskZhywSummary(signal),
    { enabled, retry: false },
  );
}

/** 综合业务平台待办流程（按页读取）。 */
export function useDeskZhywTodos(page = 1, pageSize = 20, enabled = true) {
  return useDeskQuery(
    ['zhyw-todos', page, pageSize] as const,
    ({ signal }) => getDeskZhywTodos(page, pageSize, signal),
    { enabled, retry: false },
  );
}

/** U8 财务预算执行情况（圆环图与明细表共享同一份查询缓存，按登录代次隔离）。 */
export function useDeskU8Budget(enabled = true) {
  return useDeskQuery(
    'u8-budget',
    ({ signal }) => getDeskU8Budget(signal),
    { enabled, retry: false },
  );
}

export function deskMemosQueryKey(generation: number) {
  return ['desk', generation, 'memos'] as const;
}

/** 案头备忘录（服务端持久化，按登录代次隔离，切回标签页不抢跑重取）。 */
export function useDeskMemos(enabled = true, refetchOnMount?: 'always') {
  return useDeskQuery(
    'memos',
    ({ signal }) => listDeskMemos(signal),
    { enabled, retry: false, refetchOnWindowFocus: false, refetchOnMount },
  );
}

/** 智能门禁门岗列表（三张门禁卡片共享缓存，按登录代次隔离）。 */
export function useDeskMenjinGates(enabled = true) {
  return useDeskQuery(
    'menjin-gates',
    ({ signal }) => getDeskMenjinGates(signal),
    { enabled, retry: false, refetchOnWindowFocus: false },
  );
}

/** 智能门禁进出分类统计（按周期与门岗区分缓存）。 */
export function useDeskMenjinStats(period: MenjinPeriod, gateId?: string, enabled = true) {
  return useDeskQuery(
    ['menjin-stats', period, gateId ?? ''] as const,
    ({ signal }) => getDeskMenjinStats(period, gateId || undefined, signal),
    { enabled, retry: false, refetchOnWindowFocus: false },
  );
}

/** 智能门禁实时在监人员与车辆统计（按门岗区分缓存）。 */
export function useDeskMenjinInPrison(gateId?: string, enabled = true) {
  return useDeskQuery(
    ['menjin-in-prison', gateId ?? ''] as const,
    ({ signal }) => getDeskMenjinInPrison(gateId || undefined, signal),
    { enabled, retry: false, refetchOnWindowFocus: false },
  );
}

function zhzxTodayRolloverRemainingMs(
  data: ZhzxSituationResult | undefined,
  dataUpdatedAt: number,
): number | null {
  if (data === undefined || dataUpdatedAt <= 0 || data.status !== 'ok' || !data.is_today) {
    return null;
  }
  const boundaryMs = nextShanghaiMidnightMs(data.date);
  if (!Number.isFinite(boundaryMs)) return null;
  const syncedAtMs = data.synced_at === null ? Number.NaN : parseShanghaiTimestampMs(data.synced_at);
  if (Number.isFinite(syncedAtMs)) {
    const serverDelayMs = boundaryMs - syncedAtMs + BOUNDARY_GRACE_MS;
    return serverDelayMs - (Date.now() - dataUpdatedAt);
  }
  return boundaryMs - Date.now() + BOUNDARY_GRACE_MS;
}

/** 指挥中心监管态势与押犯汇总（今日查询支持上海零点自动跨日刷新与切回聚焦刷新；历史日期不重复刷）。 */
export function useDeskZhzxSituation(date?: string, enabled = true) {
  const isTodayQuery = !date;
  return useDeskQuery(
    ['zhzx', 'situation', date ?? ''] as const,
    ({ signal }) => getDeskZhzxSituation(date || undefined, signal),
    {
      enabled,
      retry: false,
      refetchInterval: isTodayQuery
        ? (query) => {
            if (query.state.status === 'error') return false;
            const remaining = zhzxTodayRolloverRemainingMs(
              query.state.data,
              query.state.dataUpdatedAt,
            );
            if (remaining === null) return false;
            if (remaining > 0) return remaining;
            // 请求跨零点完成时触发一次重取；若服务端时钟持续落后则降频至 60s 防热循环。
            return remaining <= -60_000 ? 60_000 : BOUNDARY_GRACE_MS;
          }
        : undefined,
      refetchOnWindowFocus: isTodayQuery
        ? (query) => {
            const remaining = zhzxTodayRolloverRemainingMs(
              query.state.data,
              query.state.dataUpdatedAt,
            );
            return remaining !== null && remaining <= 0 ? 'always' : true;
          }
        : false,
    },
  );
}

/** 指挥中心押犯情况区间趋势（按起止日期与单位区分缓存，按登录代次隔离）。 */
export function useDeskZhzxCustodyTrend(
  dateFrom: string,
  dateTo: string,
  unit?: string,
  enabled = true,
) {
  return useDeskQuery(
    ['zhzx', 'custody-trend', dateFrom, dateTo, unit ?? ''] as const,
    ({ signal }) => getDeskZhzxCustodyTrend(dateFrom, dateTo, unit || undefined, signal),
    {
      enabled: enabled && Boolean(dateFrom) && Boolean(dateTo),
      retry: false,
      refetchOnWindowFocus: false,
    },
  );
}

/** ERP 生产经营分公司列表（两张 ERP 卡片与挂图大屏共享缓存，按登录代次隔离）。 */
export function useDeskErpDepts(enabled = true) {
  return useDeskQuery(
    'erp-depts',
    ({ signal }) => getDeskErpDepts(signal),
    { enabled, retry: false, refetchOnWindowFocus: false },
  );
}

/** ERP 生产经营挂图看板数据（两张 ERP 卡片与大屏共享按分公司与日期隔离的缓存）。 */
export function useDeskErpDashboard(dept?: string, date?: string, enabled = true) {
  return useDeskQuery(
    ['erp-dashboard', dept ?? '', date ?? ''] as const,
    ({ signal }) => getDeskErpDashboard(dept || undefined, date || undefined, signal),
    { enabled, retry: false, refetchOnWindowFocus: false },
  );
}

/** 职工体检活动列表（按登录代次隔离）。 */
export function useDeskTijianEvents(enabled = true) {
  return useDeskQuery(
    ['tijian', 'events'] as const,
    ({ signal }) => getDeskTijianEvents(undefined, signal),
    { enabled, retry: false, refetchOnWindowFocus: false },
  );
}

/** 职工体检活动详情与机构列表（含地址/备注/名额）。 */
export function useDeskTijianEventDetail(eventId: number | null, enabled = true) {
  return useDeskQuery(
    ['tijian', 'event', eventId ?? 'current'] as const,
    ({ signal }) =>
      eventId === null
        ? getDeskTijianCurrentEvent(signal)
        : getDeskTijianEvent(eventId, signal),
    { enabled, retry: false, refetchOnWindowFocus: false },
  );
}

/** 职工体检活动汇总统计（名额/机构/部门/性别/年龄/每日/交叉）。 */
export function useDeskTijianStats(eventId: number | null, enabled = true) {
  return useDeskQuery(
    ['tijian', 'stats', eventId ?? 'default'] as const,
    ({ signal }) => getDeskTijianStats(eventId, signal),
    { enabled, retry: false, refetchOnWindowFocus: false },
  );
}
