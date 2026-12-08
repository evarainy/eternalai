import { useEffect } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import type { QueryClient, UseQueryResult } from '@tanstack/react-query';
import {
  getDeskMenjinGates,
  getDeskMenjinInPrison,
  getDeskMenjinStats,
  getDeskOaPendingDocuments,
  getDeskOaSystemMessages,
  getDeskU8Budget,
  getDeskWorkSummary,
  getDeskZhywSummary,
  getDeskZhywTodos,
  listDeskMemos,
} from '../../api/desk';
import type { MenjinPeriod } from '../../api/desk';
import { useIdentityUnconfirmed } from '../../app/identity';
import { useAuthStore } from '../../stores/authStore';
import {
  isDeskSummaryOlderThan,
  nextDeskWorkSummaryBoundaryMs,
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
const MAX_TIMER_CHUNK_MS = 3_600_000;
const SAME_BOUNDARY_BACKOFF_MS = 5_000;
const MAX_SAME_BOUNDARY_RETRIES = 2;

interface SummaryBoundaryWatcher {
  refs: number;
  boundaryMs: number | null;
  serverOffsetMs: number;
  lastTriggeredBoundaryMs: number | null;
  lastTriggerLocalMs: number;
  sameBoundaryRetries: number;
  timer: number | null;
  onVisibilityOrFocus: () => void;
}

const summaryWatchersByClient = new WeakMap<QueryClient, Map<string, SummaryBoundaryWatcher>>();
const summaryReceivedAtBySnapshot = new WeakMap<DeskWorkSummaryData, number>();

function getClientSummaryWatchers(queryClient: QueryClient): Map<string, SummaryBoundaryWatcher> {
  let map = summaryWatchersByClient.get(queryClient);
  if (map === undefined) {
    map = new Map<string, SummaryBoundaryWatcher>();
    summaryWatchersByClient.set(queryClient, map);
  }
  return map;
}

function clearWatcherTimer(watcher: SummaryBoundaryWatcher): void {
  if (watcher.timer !== null) {
    window.clearTimeout(watcher.timer);
    watcher.timer = null;
  }
}

function scheduleWatcherCheck(
  queryClient: QueryClient,
  generation: number,
  view: DeskWorkSummaryViewKind,
  watcher: SummaryBoundaryWatcher,
): void {
  clearWatcherTimer(watcher);
  if (watcher.refs <= 0 || watcher.boundaryMs === null) return;
  if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;

  const auth = useAuthStore.getState();
  if (auth.status !== 'authenticated' || auth.generation !== generation) return;

  const nowLocalMs = Date.now();
  const estimatedServerNowMs = nowLocalMs + watcher.serverOffsetMs;
  const remainingMs = watcher.boundaryMs - estimatedServerNowMs + BOUNDARY_GRACE_MS;

  if (remainingMs > 0) {
    watcher.timer = window.setTimeout(() => {
      watcher.timer = null;
      scheduleWatcherCheck(queryClient, generation, view, watcher);
    }, Math.min(remainingMs, MAX_TIMER_CHUNK_MS));
    return;
  }

  if (watcher.lastTriggeredBoundaryMs === watcher.boundaryMs) {
    if (watcher.sameBoundaryRetries >= MAX_SAME_BOUNDARY_RETRIES) return;
    const elapsedSinceLast = nowLocalMs - watcher.lastTriggerLocalMs;
    if (elapsedSinceLast < SAME_BOUNDARY_BACKOFF_MS) {
      watcher.timer = window.setTimeout(() => {
        watcher.timer = null;
        scheduleWatcherCheck(queryClient, generation, view, watcher);
      }, SAME_BOUNDARY_BACKOFF_MS - elapsedSinceLast);
      return;
    }
    watcher.sameBoundaryRetries += 1;
  } else {
    watcher.lastTriggeredBoundaryMs = watcher.boundaryMs;
    watcher.sameBoundaryRetries = 1;
  }
  watcher.lastTriggerLocalMs = nowLocalMs;

  const queryKey = ['desk', generation, 'work-summary', view] as const;
  if (queryClient.isFetching({ queryKey, exact: true }) > 0) return;
  void queryClient.invalidateQueries({ queryKey, exact: true, refetchType: 'active' });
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
    refetchOnWindowFocus?: boolean;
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
    ...(options?.refetchOnMount === undefined ? {} : { refetchOnMount: options.refetchOnMount }),
  });
}

/**
 * 首页与普通 Chat 共享的确定性工作台统计（Asia/Shanghai 业务日口径，按登录代次隔离）。
 * 同 view 的卡片与顶部统计共享同一条 React Query 缓存；页面持续停留越过已知截止点或
 * Asia/Shanghai 跨日时，由共享调度器触发单次服务端重取，令所有卡片与顶部从同一新快照更新。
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
  const unconfirmed = useIdentityUnconfirmed();
  const active = enabled && !unconfirmed;
  const query = useDeskQuery<DeskWorkSummaryData>(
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
      const preservedReceivedAt =
        existing !== undefined && existing.readAt !== null && parsed.readAt === existing.readAt
          ? summaryReceivedAtBySnapshot.get(existing)
          : undefined;
      summaryReceivedAtBySnapshot.set(parsed, preservedReceivedAt ?? Date.now());
      return parsed;
    },
    { enabled, retry: false },
  );

  const summary = query.data;
  const isError = query.isError;
  const dataUpdatedAt = query.dataUpdatedAt;
  const boundaryMs = summary === undefined ? null : nextDeskWorkSummaryBoundaryMs(view, summary);
  const readAtMs = summary !== undefined && summary.readAt !== null
    ? parseShanghaiTimestampMs(summary.readAt)
    : Number.NaN;
  const receivedAtMs = summary !== undefined ? summaryReceivedAtBySnapshot.get(summary) : undefined;
  const serverOffsetMs = Number.isFinite(readAtMs) && receivedAtMs !== undefined
    ? readAtMs - receivedAtMs
    : 0;

  useEffect(() => {
    if (!active) return undefined;
    const watchers = getClientSummaryWatchers(queryClient);
    const key = `${generation}:${view}`;
    let watcher = watchers.get(key);
    if (watcher === undefined) {
      const created: SummaryBoundaryWatcher = {
        refs: 0,
        boundaryMs: null,
        serverOffsetMs: 0,
        lastTriggeredBoundaryMs: null,
        lastTriggerLocalMs: 0,
        sameBoundaryRetries: 0,
        timer: null,
        onVisibilityOrFocus: () => {
          if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
          scheduleWatcherCheck(queryClient, generation, view, created);
        },
      };
      watchers.set(key, created);
      watcher = created;
      if (typeof document !== 'undefined') {
        document.addEventListener('visibilitychange', created.onVisibilityOrFocus);
      }
      window.addEventListener('focus', created.onVisibilityOrFocus);
    }
    watcher.refs += 1;

    return () => {
      const current = watchers.get(key);
      if (current === undefined) return;
      current.refs -= 1;
      if (current.refs <= 0) {
        clearWatcherTimer(current);
        if (typeof document !== 'undefined') {
          document.removeEventListener('visibilitychange', current.onVisibilityOrFocus);
        }
        window.removeEventListener('focus', current.onVisibilityOrFocus);
        watchers.delete(key);
      }
    };
  }, [active, generation, queryClient, view]);

  useEffect(() => {
    if (!active) return;
    const watcher = getClientSummaryWatchers(queryClient).get(`${generation}:${view}`);
    if (watcher === undefined) return;
    if (isError || summary === undefined || boundaryMs === null) {
      watcher.boundaryMs = null;
      clearWatcherTimer(watcher);
      return;
    }
    if (watcher.boundaryMs !== boundaryMs) {
      watcher.boundaryMs = boundaryMs;
      if (watcher.lastTriggeredBoundaryMs !== boundaryMs) {
        watcher.sameBoundaryRetries = 0;
      }
    }
    watcher.serverOffsetMs = serverOffsetMs;
    scheduleWatcherCheck(queryClient, generation, view, watcher);
  }, [active, boundaryMs, dataUpdatedAt, generation, isError, queryClient, serverOffsetMs, summary, view]);

  return query;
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
