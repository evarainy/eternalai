import { useEffect } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  getDeskOaPendingDocuments,
  getDeskOaSystemMessages,
  getDeskU8Budget,
  getDeskZhywSummary,
  getDeskZhywTodos,
} from '../../api/desk';
import { useIdentityUnconfirmed } from '../../app/identity';
import { listWorkObjectsApiV1WorkObjectsGet as listWorkObjects } from '../../generated/work-objects/work-objects';
import {
  deskU8BudgetQueryKey,
  subscribeU8BindingChanged,
} from '../../shared/systems/passwordAccounts';
import {
  deskZhywSummaryQueryKey,
  deskZhywTodosQueryPrefix,
  subscribeZhywBindingChanged,
  zhywBindingKey,
} from '../../shared/systems/zhywBindingState';
import { useAuthStore } from '../../stores/authStore';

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
  options?: { enabled?: boolean; retry?: boolean | number },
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
  });
}

/** 监听同源标签页的 U8/综合业务绑定变更，立即清理并重读本页缓存。 */
export function useDeskBindingBroadcastSync(): void {
  const queryClient = useQueryClient();
  const generation = useAuthStore((state) => state.generation);

  useEffect(() => {
    const offU8 = subscribeU8BindingChanged(() => {
      const key = deskU8BudgetQueryKey(generation);
      void queryClient.cancelQueries({ queryKey: key }).then(() => {
        queryClient.removeQueries({ queryKey: key });
        void queryClient.invalidateQueries({ queryKey: key });
      });
    });
    const offZhyw = subscribeZhywBindingChanged(() => {
      const summaryKey = deskZhywSummaryQueryKey(generation);
      const todosKey = deskZhywTodosQueryPrefix(generation);
      const bindKey = zhywBindingKey(generation);
      void Promise.all([
        queryClient.cancelQueries({ queryKey: summaryKey }),
        queryClient.cancelQueries({ queryKey: todosKey }),
      ]).then(() => {
        void queryClient.invalidateQueries({ queryKey: bindKey });
        void queryClient.invalidateQueries({ queryKey: summaryKey });
        void queryClient.invalidateQueries({ queryKey: todosKey });
      });
    });
    return () => {
      offU8();
      offZhyw();
    };
  }, [generation, queryClient]);
}

/** 没办完的事：OA 待办和内部工作事项。 */
export function useOpenWork() {
  return useDeskQuery('open-work', () => listWorkObjects({ oa_view: 'active', completion: 'active' }));
}

/** 近 30 天办结的内部事项（OA 已办结数据还没有接入）。 */
export function useCompletedWork() {
  return useDeskQuery('completed-work', () => listWorkObjects({ oa_view: 'active', completion: 'completed' }));
}

/** 我交办出去、还在办的事。 */
export function useSentWork() {
  return useDeskQuery('sent-work', () => listWorkObjects({ queue: 'mine_sent', completion: 'active' }));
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
