import { useQuery } from '@tanstack/react-query';
import type { UseQueryResult } from '@tanstack/react-query';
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
import { listWorkObjectsApiV1WorkObjectsGet as listWorkObjects } from '../../generated/work-objects/work-objects';
import { useAuthStore } from '../../stores/authStore';
import {
  parseAssignedWorkSummary,
  parseCompletedWorkSummary,
  parseSentWorkSummary,
} from './deskWorkSummary';
import type {
  DeskAssignedSummaryView,
  DeskCompletedSummaryView,
  DeskSentSummaryView,
} from './deskWorkSummary';

/**
 * 案头卡片的数据。每张卡片各取各的：一个来源不通只影响用它的那几张，别的照常。
 * 先显示上次的数据再刷新（同一个 key 的缓存一分钟内直接复用）。
 * 各种小结的算法在 `shared/work/workSummaries.ts`，这里只管取数。
 */
export * from '../../shared/work/workSummaries';

const STALE_TIME_MS = 60_000;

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
  options?: { enabled?: boolean; retry?: boolean | number; refetchOnWindowFocus?: boolean },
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
  });
}

/**
 * 首页与普通 Chat 共享的确定性工作台统计（Asia/Shanghai 业务日口径，按登录代次隔离）。
 * 同 view 的卡片与顶部统计共享同一条 React Query 缓存。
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
  view: 'list_assigned' | 'list_sent' | 'list_completed',
  enabled = true,
): UseQueryResult<DeskAssignedSummaryView | DeskSentSummaryView | DeskCompletedSummaryView> {
  return useDeskQuery(
    ['work-summary', view] as const,
    async ({ signal }) => {
      const raw = await getDeskWorkSummary(view, signal);
      if (view === 'list_assigned') return parseAssignedWorkSummary(raw);
      if (view === 'list_sent') return parseSentWorkSummary(raw);
      return parseCompletedWorkSummary(raw);
    },
    { enabled, retry: false },
  );
}

/** OA 办公卡待办列表与总数暂依赖原始待办列表（共享 work-summary 尚未提供 OA 单独总数与收文时间列表）。 */
export function useOpenWork(enabled = true) {
  return useDeskQuery(
    'open-work',
    () => listWorkObjects({ oa_view: 'active', completion: 'active' }),
    { enabled },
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
export function useDeskMemos(enabled = true) {
  return useDeskQuery(
    'memos',
    ({ signal }) => listDeskMemos(signal),
    { enabled, retry: false, refetchOnWindowFocus: false },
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
