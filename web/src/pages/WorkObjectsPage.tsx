import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import {
  Alert,
  App as AntApp,
  Button,
  Descriptions,
  Drawer,
  Flex,
  Select,
  Table,
  Radio,
  Space,
  Spin,
  Tag,
  Typography,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { ApiError } from '../api/mutator';
import { usePageContextRegistration } from '../app/usePageContextRegistration';
import type { PageContextDeclaration } from '../contracts/pageContext';
import {
  getWorkObjectApiV1WorkObjectsWorkObjectIdGet as getWorkObject,
  listWorkObjectsApiV1WorkObjectsGet as listWorkObjects,
  setWorkObjectHandlingMarkApiV1WorkObjectsWorkObjectIdHandlingMarkPatch as setHandlingMark,
  syncWorkObjectsApiV1WorkObjectsSyncPost as syncWorkObjects,
} from '../generated/work-objects/work-objects';
import type {
  OAWorkObjectView,
  OASyncStatusView,
  SetHandlingMarkRequestMark,
  WorkObjectListResponse,
  WorkObjectListResponseItemsItem,
} from '../generated/work-objects/work-objects.schemas';
import { Icon } from '../shared/ui/Icon';
import { PageFrame } from '../shared/ui/PageFrame';
import { WorkOverview } from '../features/desk/WorkOverview';
import type { IconName } from '../shared/ui/Icon';
import { QueryTable } from '../shared/ui/QueryTable';
import { useAIDockStore } from '../stores/aiDockStore';
import { useAuthStore } from '../stores/authStore';
import InternalWorkLifecyclePanel from '../features/work-dispatch/InternalWorkLifecyclePanel';
import { lifecycleStatusLabels } from '../features/work-dispatch/InternalWorkLifecyclePanel';
import { SeriesHistoryPanel } from '../features/work-dispatch/WorkObjectSeriesPage';
import { accessLost, logDispatchFailure } from '../features/work-dispatch/dispatchErrors';
import { readWorkQueue, lifecycleErrorText } from '../features/work-dispatch/workObjectLifecycleApi';
import type { LifecycleStatus, WorkQueue } from '../features/work-dispatch/workObjectLifecycleApi';
import styles from './WorkObjectsPage.module.css';

const { Text } = Typography;

type WorkObjectView = 'urgent' | 'todo' | 'done';
const UNAVAILABLE_COUNT = '—';
const internalStatusLabels = lifecycleStatusLabels;

function workObjectsQueryKey(authGeneration: number, view: 'active' | 'unconfirmed' | 'completed' = 'active') {
  return ['work-objects', authGeneration, 'list', view === 'completed' ? 'active' : view,
    view === 'unconfirmed' ? '' : view] as const;
}

function workObjectDetailsQueryKey(authGeneration: number) {
  return ['work-objects', authGeneration, 'detail'] as const;
}

function workObjectDetailQueryKey(authGeneration: number, workObjectId: string) {
  return [...workObjectDetailsQueryKey(authGeneration), workObjectId] as const;
}

function timestampValue(value: string | null): number {
  if (value === null) {
    return Number.NEGATIVE_INFINITY;
  }
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? Number.NEGATIVE_INFINITY : parsed;
}

function mergeWorkObjectView(
  current: WorkObjectListResponseItemsItem | undefined,
  incoming: WorkObjectListResponseItemsItem,
): WorkObjectListResponseItemsItem {
  if (
    current === undefined ||
    current.state_authority !== incoming.state_authority
  ) {
    return incoming;
  }
  if (incoming.state_authority === 'internal') {
    return current.state_authority === 'internal' && (current.version ?? 0) > (incoming.version ?? 0) ? current : incoming;
  }
  if (current.state_authority === 'internal') {
    return incoming;
  }
  const sourceOwner =
    timestampValue(incoming.source_fetched_at) >=
    timestampValue(current.source_fetched_at)
      ? incoming
      : current;
  const handlingOwner =
    timestampValue(incoming.handling_marked_at) >=
    timestampValue(current.handling_marked_at)
      ? incoming
      : current;
  const observationOwner = incoming.oa_observation.revision >= current.oa_observation.revision
    ? incoming : current;
  const splitProjection = observationOwner !== handlingOwner && (
    observationOwner.oa_observation.revision !== handlingOwner.oa_observation.revision ||
    observationOwner.handling_marked_at !== handlingOwner.handling_marked_at
  );
  const viewOnly = observationOwner.oa_observation.pending_state === 'unconfirmed' || splitProjection;
  return {
    ...sourceOwner,
    oa_observation: observationOwner.oa_observation,
    handling_mark: handlingOwner.handling_mark,
    handling_marked_at: handlingOwner.handling_marked_at,
    handling_action: viewOnly ? 'view_only' : observationOwner.handling_action,
    handling_capability_id: viewOnly ? null : observationOwner.handling_capability_id,
    task_record_id: incoming.task_record_id ?? current.task_record_id,
  };
}

function mergeSyncStatus(current: OASyncStatusView, incoming: OASyncStatusView): OASyncStatusView {
  if (incoming.attempt_revision !== current.attempt_revision) {
    return incoming.attempt_revision > current.attempt_revision ? incoming : current;
  }
  const terminal = (value: OASyncStatusView) => value.status === 'failed' || value.status === 'succeeded';
  return terminal(current) && !terminal(incoming) ? current : incoming;
}

function mergeListResponse(
  current: WorkObjectListResponse | undefined, incoming: WorkObjectListResponse,
): WorkObjectListResponse {
  if (!current) return incoming;
  const source = incoming.oa_sync.revision >= current.oa_sync.revision ? incoming : current;
  return {
    ...source,
    oa_sync: mergeSyncStatus(current.oa_sync, incoming.oa_sync),
    items: (source === incoming ? incoming.items : [...source.items.filter((item) => item.state_authority === 'external_snapshot'),
      ...incoming.items.filter((item) => item.state_authority === 'internal')].sort((left, right) =>
        dueTimestamp(left.due_at) - dueTimestamp(right.due_at) ||
        timestampValue(right.state_authority === 'internal' ? right.created_at : right.source_fetched_at) - timestampValue(left.state_authority === 'internal' ? left.created_at : left.source_fetched_at) ||
        left.work_object_id.localeCompare(right.work_object_id))).map((item) => mergeWorkObjectView(
      current.items.find((old) => old.work_object_id === item.work_object_id),
      incoming.items.find((next) => next.work_object_id === item.work_object_id) ?? item,
    )),
  };
}

function observationLabel(item: OAWorkObjectView): string {
  return item.oa_observation.pending_state === 'unconfirmed'
    ? '当前待办未再确认'
    : item.oa_observation.pending_state === 'legacy_unverified'
      ? '历史快照，尚未重新核对' : '当前待办';
}

const handlingMarkLabels: Record<SetHandlingMarkRequestMark, string> = {
  pending_sync_confirmation: '待同步完成情况',
  handled_elsewhere: '已在别处处理',
};

const handlingActionLabels: Record<OAWorkObjectView['handling_action'], string> = {
  ai_draft: '让 AI 先写',
  self_serve: '我自己办',
  go_source_system: '去 OA 办',
  view_only: '先看看',
};

const handlingActionDescriptions: Record<OAWorkObjectView['handling_action'], string> = {
  ai_draft: '先核对事项信息；AI 起草功能将在后续接入。',
  self_serve: '请先核对事项信息；实际办理操作将在后续接入。',
  go_source_system: '这条事项的状态权威在 OA，请在 OA 中办理。',
  view_only: '当前只提供事项详情查看。',
};

function formatTimestamp(value: string): string {
  const timestamp = new Date(value);
  if (Number.isNaN(timestamp.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat('zh-CN', {
    dateStyle: 'medium',
    timeStyle: 'medium',
  }).format(timestamp);
}

function endOfDay(now: Date, dayOffset: number): Date {
  const boundary = new Date(now);
  boundary.setDate(boundary.getDate() + dayOffset);
  boundary.setHours(23, 59, 59, 999);
  return boundary;
}

/**
 * 紧急 = 已逾期（`due_at < now`）或今明两天到期或等你确认（`handling_mark`）。
 *
 * 画板上还有一条「派发时标了紧急」，**本页不实现**：后端 `OAWorkObjectView` 没有该字段，它由后续的
 * 任务派发模块提供。不拿别的字段凑，界面上也不出现这四个字，免得让人以为它已经生效。
 */
function isUrgentWorkObject(item: WorkObjectListResponseItemsItem, now: Date): boolean {
  if (item.handling_mark === 'pending_sync_confirmation') {
    return true;
  }
  if (item.due_at === null) {
    return false;
  }
  const dueAt = new Date(item.due_at);
  if (Number.isNaN(dueAt.getTime())) {
    return false;
  }
  return dueAt <= endOfDay(now, 1);
}

function dueTimestamp(value: string | null): number {
  if (value === null) {
    return Number.POSITIVE_INFINITY;
  }
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? Number.POSITIVE_INFINITY : parsed;
}

interface DueBadge {
  className: string | undefined;
  icon: IconName;
  label: string;
}

/**
 * 行内截止状态徽标：颜色 + 图标 + 文字三者齐备，不允许只靠颜色区分（2026-08-27 §五）。
 * 没到期、没给截止时间、时间格式异常都不出徽标——那一行本来就不紧急，多一个灰徽标只是噪声。
 */
function dueBadge(value: string | null, now: Date): DueBadge | null {
  if (value === null) {
    return null;
  }
  const dueAt = new Date(value);
  if (Number.isNaN(dueAt.getTime())) {
    return null;
  }
  if (dueAt < now) {
    return { className: styles.errorStatus, icon: 'alert', label: '已逾期' };
  }
  if (dueAt <= endOfDay(now, 1)) {
    return { className: styles.warningStatus, icon: 'clock', label: '今明到期' };
  }
  return null;
}

/** 截止时间按日历距离压成一格能放下的短句，避免整行被完整时间戳撑开。 */
function formatDueAt(value: string | null, now: Date): string {
  if (value === null) {
    return 'OA 未提供';
  }
  const dueAt = new Date(value);
  if (Number.isNaN(dueAt.getTime())) {
    return value;
  }
  const clock = new Intl.DateTimeFormat('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(dueAt);
  for (const [offset, prefix] of [
    [-1, '昨天'],
    [0, '今天'],
    [1, '明天'],
  ] as const) {
    if (dueAt <= endOfDay(now, offset) && dueAt > endOfDay(now, offset - 1)) {
      return `${prefix} ${clock}`;
    }
  }
  return `${new Intl.DateTimeFormat('zh-CN', {
    month: 'numeric',
    day: 'numeric',
  }).format(dueAt)} ${clock}`;
}

/** 顶部的数据截至写全日期但不写秒：秒对判断新鲜度没用，只是把这一行撑长。 */
function formatFreshness(value: string): string {
  const timestamp = new Date(value);
  if (Number.isNaN(timestamp.getTime())) {
    return value;
  }
  // `dateStyle` 不能和 `hour` / `minute` 同时给，Intl 会直接抛错，所以这里逐项写。
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(timestamp);
}

/** 行内的数据截至只保留时分：同一批快照的日期都一样，写全反而把副行挤到换行。 */
function formatFreshnessClock(value: string): string {
  const timestamp = new Date(value);
  if (Number.isNaN(timestamp.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(timestamp);
}

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    return `${error.code}: ${error.message}`;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return 'unknown_error: 请求失败';
}

function handlingMarkTag(mark: OAWorkObjectView['handling_mark']) {
  if (mark === 'pending_sync_confirmation') {
    return <Tag color="gold"><Icon name="clock" size={16} /> {handlingMarkLabels[mark]}</Tag>;
  }
  if (mark === 'handled_elsewhere') {
    return <Tag color="green"><Icon name="check" size={16} /> {handlingMarkLabels[mark]}</Tag>;
  }
  return <Tag><Icon name="minus" size={16} /> 未标记</Tag>;
}

function dueBadgeOf(item: WorkObjectListResponseItemsItem) {
  const badge = dueBadge(item.due_at, new Date());
  if (badge === null) {
    return null;
  }
  return (
    <span className={badge.className}>
      <Icon name={badge.icon} size={16} /> {badge.label}
    </span>
  );
}

/** 行内处理痕迹徽标：只在有痕迹时出现，措辞按画板写成用户视角的一句话。 */
function markBadge(mark: OAWorkObjectView['handling_mark']) {
  if (mark === 'pending_sync_confirmation') {
    return (
      <span className={styles.pendingStatus}>
        <Icon name="clock" size={16} /> 等你确认
      </span>
    );
  }
  if (mark === 'handled_elsewhere') {
    return (
      <span className={styles.neutralStatus}>
        <Icon name="check" size={16} /> 已在别处处理
      </span>
    );
  }
  return null;
}

export default function WorkObjectsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [selectedWorkObjectId, setSelectedWorkObjectId] = useState(() => searchParams.get('work_object_id') ?? '');
  const [privateCleared, setPrivateCleared] = useState(false);
  const [lifecycleRefreshSignal, setLifecycleRefreshSignal] = useState(0);
  const [view, setView] = useState<WorkObjectView>('urgent');
  const autoSyncGeneration = useRef<number>();
  const queryClient = useQueryClient();
  const authGeneration = useAuthStore((state) => state.generation);
  const markUnauthenticated = useAuthStore((state) => state.markUnauthenticated);
  const dockMode = useAIDockStore((state) => state.mode);
  const { message } = AntApp.useApp();
  const openTask = useCallback((id?: string) => {
    setSelectedWorkObjectId(id ?? '');
    setSearchParams((old) => { const next = new URLSearchParams(old); if (id) next.set('work_object_id', id); else next.delete('work_object_id'); return next; }, { replace: true });
  }, [setSearchParams]);
  useEffect(() => { setSelectedWorkObjectId(searchParams.get('work_object_id') ?? ''); }, [searchParams]);
  const clearPrivate = useCallback(() => {
    setPrivateCleared(true); openTask();
    useAIDockStore.getState().clearPageContext('work-objects');
    useAIDockStore.getState().clearPageContext('work-object-series-history');
    void queryClient.cancelQueries({ queryKey: ['work-objects', authGeneration] });
    queryClient.removeQueries({ queryKey: ['work-objects', authGeneration] });
  }, [authGeneration, openTask, queryClient]);
  const listQueryKey = workObjectsQueryKey(authGeneration);

  const listQuery = useQuery({
    queryKey: listQueryKey,
    queryFn: () => listWorkObjects({ oa_view: 'active', completion: 'active' }),
    structuralSharing: (old, incoming) => mergeListResponse(
      old as WorkObjectListResponse | undefined, incoming as WorkObjectListResponse,
    ),
  });
  const historyQuery = useQuery({
    queryKey: workObjectsQueryKey(authGeneration, 'unconfirmed'),
    queryFn: () => listWorkObjects({ oa_view: 'unconfirmed' }),
    structuralSharing: (old, incoming) => mergeListResponse(
      old as WorkObjectListResponse | undefined, incoming as WorkObjectListResponse,
    ),
  });

  const completedQuery = useQuery({
    queryKey: workObjectsQueryKey(authGeneration, 'completed'),
    queryFn: () => listWorkObjects({ oa_view: 'active', completion: 'completed' }),
    structuralSharing: (old, incoming) => mergeListResponse(
      old as WorkObjectListResponse | undefined, incoming as WorkObjectListResponse,
    ),
  });
  const [syncReadError, setSyncReadError] = useState<{ generation: number; message: string }>();

  const syncMutation = useMutation({
    mutationFn: (requestedGeneration: number) => {
      if (useAuthStore.getState().generation !== requestedGeneration) {
        throw new Error('authentication_generation_changed');
      }
      coordinatedRevision.current = undefined;
      return syncWorkObjects();
    },
    onSuccess: async (_response, requestedGeneration) => {
      if (useAuthStore.getState().generation !== requestedGeneration) return;
      const keys = ['active', 'unconfirmed', 'completed'].map((view) =>
        workObjectsQueryKey(requestedGeneration, view as 'active' | 'unconfirmed' | 'completed'));
      await Promise.all(keys.map((queryKey) => queryClient.cancelQueries({ queryKey, exact: true })));
      if (useAuthStore.getState().generation !== requestedGeneration) return;
      setSyncReadError(undefined);
      try {
        await Promise.all([
          ...keys.map((queryKey) => queryClient.invalidateQueries({ queryKey, exact: true, refetchType: 'all' }, { throwOnError: true })),
          queryClient.invalidateQueries({ queryKey: workObjectDetailsQueryKey(requestedGeneration) }, { throwOnError: true }),
        ]);
      } catch {
        if (useAuthStore.getState().generation === requestedGeneration) {
          setSyncReadError({ generation: requestedGeneration, message: 'OA 同步已完成，事项列表刷新失败' });
        }
      }
    },
    onError: async (_error, requestedGeneration) => {
      if (useAuthStore.getState().generation !== requestedGeneration) return;
      await queryClient.invalidateQueries({ queryKey: ['work-objects', requestedGeneration] });
    },
  });
  const triggerSync = syncMutation.mutate;

  useEffect(() => {
    if (
      listQuery.isSuccess &&
      autoSyncGeneration.current !== authGeneration
    ) {
      autoSyncGeneration.current = authGeneration;
      triggerSync(authGeneration);
    }
  }, [authGeneration, listQuery.isSuccess, triggerSync]);

  const detailQuery = useQuery({
    queryKey: workObjectDetailQueryKey(
      authGeneration,
      selectedWorkObjectId,
    ),
    queryFn: () => {
      if (!selectedWorkObjectId) {
        throw new Error('work_object_id_required');
      }
      return getWorkObject(selectedWorkObjectId);
    },
    enabled: !!selectedWorkObjectId && !privateCleared,
    structuralSharing: (old, incoming) => mergeWorkObjectView(
      old as WorkObjectListResponseItemsItem | undefined, incoming as WorkObjectListResponseItemsItem,
    ),
  });

  useEffect(() => {
    const denied = [listQuery.error, historyQuery.error, completedQuery.error, detailQuery.error].find(accessLost);
    if (denied) { logDispatchFailure('work_objects_read', denied); clearPrivate(); }
  }, [listQuery.error, historyQuery.error, completedQuery.error, detailQuery.error, clearPrivate]);

  useEffect(() => {
    if (!selectedWorkObjectId || privateCleared) return;
    // Every actual list/queue fetch shares this path, including focus/reconnect
    // and mutation invalidation. Detail reads never feed back into list reads.
    return queryClient.getQueryCache().subscribe((event) => {
      if (event.type !== 'updated' || event.action.type !== 'fetch') return;
      const [scope, generation, resource] = event.query.queryKey;
      if (scope !== 'work-objects' || generation !== authGeneration ||
        (resource !== 'list' && resource !== 'queue') ||
        useAuthStore.getState().generation !== authGeneration) return;
      setLifecycleRefreshSignal((signal) => signal + 1);
      void queryClient.refetchQueries({
        queryKey: workObjectDetailQueryKey(authGeneration, selectedWorkObjectId),
        exact: true,
      });
    });
  }, [authGeneration, privateCleared, queryClient, selectedWorkObjectId]);

  useEffect(() => {
    if (useAuthStore.getState().generation !== authGeneration) return;
    for (const item of [...(listQuery.data?.items ?? []), ...(historyQuery.data?.items ?? [])]) {
      if (item.state_authority === 'internal') continue;
      const key = workObjectDetailQueryKey(authGeneration, item.work_object_id);
      if (queryClient.getQueryState(key)) {
        queryClient.setQueryData<WorkObjectListResponseItemsItem>(key,
          (current) => mergeWorkObjectView(current, item));
      }
    }
  }, [authGeneration, historyQuery.data, listQuery.data, queryClient]);

  const markMutation = useMutation({
    mutationFn: ({
      workObjectId,
      mark,
      authGeneration: requestedGeneration,
    }: {
      workObjectId: string;
      mark: SetHandlingMarkRequestMark;
      authGeneration: number;
    }) => {
      if (useAuthStore.getState().generation !== requestedGeneration) {
        throw new Error('authentication_generation_changed');
      }
      return setHandlingMark(workObjectId, { mark });
    },
    onSuccess: async (updated, variables) => {
      if (useAuthStore.getState().generation !== variables.authGeneration) {
        return;
      }
      await Promise.all([
        queryClient.cancelQueries({
          queryKey: workObjectsQueryKey(variables.authGeneration),
          exact: true,
        }),
        queryClient.cancelQueries({
          queryKey: workObjectDetailQueryKey(
            variables.authGeneration,
            updated.work_object_id,
          ),
          exact: true,
        }),
      ]);
      if (useAuthStore.getState().generation !== variables.authGeneration) {
        return;
      }
      queryClient.setQueryData<WorkObjectListResponse>(
        workObjectsQueryKey(variables.authGeneration),
        (current) =>
          current
            ? {
                ...current,
                items: current.items.map((item) =>
                  item.work_object_id === updated.work_object_id
                    ? mergeWorkObjectView(item, updated)
                    : item,
                ),
              }
            : current,
      );
      queryClient.setQueryData(
        workObjectDetailQueryKey(
          variables.authGeneration,
          updated.work_object_id,
        ),
        (current: WorkObjectListResponseItemsItem | undefined) =>
          mergeWorkObjectView(current, updated),
      );
      await queryClient.invalidateQueries({ queryKey: ['work-objects', variables.authGeneration] });
      if (useAuthStore.getState().generation !== variables.authGeneration) return;
      void message.success('处理痕迹已记录；OA 状态未被修改');
    },
    onError: (error, variables) => {
      if (useAuthStore.getState().generation !== variables.authGeneration) {
        return;
      }
      if (accessLost(error)) clearPrivate();
      void message.error(errorText(error));
    },
  });

  const items = listQuery.isSuccess && !privateCleared ? listQuery.data.items : undefined;
  const visibleSourceItems = useMemo(() => (items ?? []).filter((item) =>
    item.state_authority !== 'external_snapshot' || item.oa_observation.pending_state !== 'unconfirmed'), [items]);
  const syncStatus = listQuery.data?.oa_sync;
  const newestFetchedAt = syncStatus?.last_success_at ?? undefined;
  const historyItems = (privateCleared ? [] : historyQuery.data?.items ?? []).filter((item) =>
    item.state_authority === 'external_snapshot' && item.oa_observation.pending_state === 'unconfirmed');
  const listsAligned = !privateCleared && listQuery.isSuccess && historyQuery.isSuccess &&
    listQuery.data.oa_sync.revision === historyQuery.data.oa_sync.revision;
  const coordinatedRevision = useRef<string>();
  useEffect(() => {
    if (!listQuery.isSuccess || !historyQuery.isSuccess || listsAligned) return;
    const pair = `${authGeneration}:${listQuery.data.oa_sync.revision}:${historyQuery.data.oa_sync.revision}`;
    if (coordinatedRevision.current?.startsWith(`${authGeneration}:`)) return;
    coordinatedRevision.current = pair;
    void queryClient.invalidateQueries({ queryKey: ['work-objects', authGeneration, 'list'] });
  }, [authGeneration, historyQuery.data, historyQuery.isSuccess, listQuery.data,
    listQuery.isSuccess, listsAligned, queryClient]);

  const { todoItems, urgentItems } = useMemo(() => {
    const now = new Date();
    const urgent: WorkObjectListResponseItemsItem[] = [];
    const todo: WorkObjectListResponseItemsItem[] = [];
    for (const item of visibleSourceItems) {
      (isUrgentWorkObject(item, now) ? urgent : todo).push(item);
    }
    return { todoItems: todo, urgentItems: urgent };
  }, [visibleSourceItems]);

  const visibleItems = privateCleared ? [] : view === 'urgent' ? urgentItems : view === 'todo' ? todoItems : completedQuery.data?.items ?? [];
  const contextWorkObject =
    !privateCleared && !!selectedWorkObjectId && detailQuery.isSuccess
      ? detailQuery.data
      : undefined;
  const pageContextDeclaration = useMemo<PageContextDeclaration>(() => {
    return {
      surface_id: 'work-objects',
      organization_scope: null,
      work_object_refs:
        contextWorkObject === undefined
          ? []
          : [{ work_object_id: contextWorkObject.work_object_id }],
      source_refs:
        contextWorkObject === undefined || contextWorkObject.source_ref === null
          ? []
          : [
              {
                source_system: contextWorkObject.source_system,
                source_ref: contextWorkObject.source_ref,
              },
            ],
      filters: [
        {
          field: 'view',
          operator: 'equals',
          value: view,
          source: 'visible_control',
        },
      ],
      selected_metric: null,
      allowed_capabilities:
        contextWorkObject?.handling_capability_id === null ||
        contextWorkObject?.handling_capability_id === undefined
          ? []
          : [contextWorkObject.handling_capability_id],
      freshness: newestFetchedAt
        ? { state: 'reported', observed_at: newestFetchedAt }
        : { state: 'unknown', observed_at: null },
      visibility: 'principal',
    };
  }, [contextWorkObject, newestFetchedAt, view]);

  usePageContextRegistration(pageContextDeclaration);

  const assigneeFilters = useMemo(
    () =>
      [...new Set(visibleSourceItems.flatMap((item) => item.assignee_display_name === null ? [] : [item.assignee_display_name]))]
        .sort((left, right) => left.localeCompare(right, 'zh-CN'))
        .map((assignee) => ({ text: assignee, value: assignee })),
    [visibleSourceItems],
  );

  const columns = useMemo<ColumnsType<WorkObjectListResponseItemsItem>>(
    () => [
      {
        title: '事项',
        dataIndex: 'source_title',
        key: 'source_title',
        width: '48%',
        render: (_value: unknown, item) => (
          <div className={styles.workItemTitle}>
            <div className={styles.titleLine}>
              <Text className={styles.titleText} strong>
                {item.state_authority === 'internal' ? item.title === null ? <span>未提供标题</span> : item.title : item.source_title}
              </Text>
              {dueBadgeOf(item)}
              {markBadge(item.handling_mark)}
            </div>
            {/*
              来源系统 · 来源编号 · 上次OA步骤 · 数据截至：四段常驻可见，不折叠、不靠 hover
              （2026-08-27 §五）。
            */}
            {item.state_authority === 'internal' ? <div className={styles.sourceLine}>
              <span>内部交办</span><span>{item.status === null ? '未提供状态' : internalStatusLabels[item.status]}</span>
              <span>创建 {item.created_at === null ? '未提供' : formatTimestamp(item.created_at)}</span>
              <span>更新 {item.updated_at === null ? '未提供' : formatTimestamp(item.updated_at)}</span>
              {item.completed_at ? <span>办结 {formatTimestamp(item.completed_at)}</span> : null}
            </div> : <div className={styles.sourceLine}>
              <span>OA 办公系统</span>
              <span>{item.source_ref}</span>
              <span>上次OA步骤 {item.source_status}</span>
              <Tag>{observationLabel(item)}</Tag>
              <span>最后见到 {formatTimestamp(item.oa_observation.last_seen_at)}</span>
              <span>核对时间 {item.oa_observation.last_checked_at ? formatTimestamp(item.oa_observation.last_checked_at) : '尚未核对'}</span>
              <span>数据截至 {formatFreshnessClock(item.source_fetched_at)}</span>
            </div>}
          </div>
        ),
      },
      {
        title: '责任人 / 部门',
        dataIndex: 'assignee_display_name',
        key: 'assignee_display_name',
        width: '18%',
        filters: assigneeFilters,
        filterIcon: () => <span className={styles.filterLabel}>筛选</span>,
        onFilter: (value, item) => item.assignee_display_name === value,
        render: (value: string | null) => value === null ? <span>未提供显示名</span> : <span data-assignee-value>{value}</span>,
        sorter: (left, right) => left.assignee_display_name === null
          ? right.assignee_display_name === null ? 0 : 1
          : right.assignee_display_name === null ? -1 : left.assignee_display_name.localeCompare(right.assignee_display_name, 'zh-CN'),
      },
      {
        title: '截止时间',
        dataIndex: 'due_at',
        key: 'due_at',
        width: '16%',
        sorter: (left, right) => dueTimestamp(left.due_at) - dueTimestamp(right.due_at),
        render: (value: string | null, item) => {
          const now = new Date();
          const dueAt = value === null ? null : new Date(value);
          const pressing =
            dueAt !== null &&
            !Number.isNaN(dueAt.getTime()) &&
            dueAt <= endOfDay(now, 0);
          return (
            <span className={pressing ? styles.duePressing : undefined}>
              {value === null && item.state_authority === 'internal' ? '未提供截止时间' : formatDueAt(value, now)}
            </span>
          );
        },
      },
      {
        title: '下一动作',
        key: 'handling_action',
        width: '18%',
        render: (_, item) => (
          <Button
            className={styles.actionButton}
            onClick={() => openTask(item.work_object_id)}
          >
            {handlingActionLabels[item.handling_action]}
          </Button>
        ),
      },
    ],
    [assigneeFilters],
  );

  /*
   * 空态按 `Empty.dc.html` 的语言：先说清「为什么是空的」，再给一条能立刻做的下一步。
   * 「已完成」仅接入近 30 天内部办结，OA 已办结尚未接入，空态须明确说明该缺口。
   */
  const [emptyReason, emptyNextStep] =
    view === 'done'
      ? [
          '近 30 天暂无内部办结事项。',
          'OA 已办结数据尚未接入，请到 OA 核对。',
        ]
      : visibleSourceItems.length === 0
        ? syncStatus?.status === 'succeeded'
          ? [
              '当前无待办。',
              '下一步：需要时刷新 OA 事项，历史记录可在「待办」下方查看。',
            ]
          : [
              '还没有取得可显示的工作事项。',
              '下一步：先在顶栏确认 OA 绑定，再点「刷新 OA 事项」。',
            ]
        : view === 'urgent'
          ? [
              '现在没有要紧的事。',
              `下一步：到「待办」里还有 ${todoItems.length} 件。`,
            ]
          : [
              '「待办」里现在没有事项。',
              `下一步：到「紧急」里还有 ${urgentItems.length} 件。`,
            ];

  const syncError = syncMutation.error;
  const requiresReauthentication =
    syncError instanceof ApiError && syncError.code === 'oa_reauthentication_required';
  const requiresBindingScope =
    syncError instanceof ApiError && syncError.code === 'oa_binding_scope_required';

  return (
    <PageFrame
      actions={(
        <>
          <Link className="wb-btn wb-btn-quiet" to="/work-dispatch?tab=new">创建任务</Link>
          <Link className="wb-btn wb-btn-quiet" to="/work-object-series">周期任务</Link>
          <Button onClick={() => { setPrivateCleared(false); void Promise.all([listQuery.refetch(), historyQuery.refetch(), completedQuery.refetch()]); }}>重新读取事项</Button>
        </>
      )}
      title="工作事项"
    >
    <Space
      className={styles.page}
      data-density={dockMode === 'pinned' ? 'compact' : 'comfortable'}
      orientation="vertical"
      size="large"
    >
      {privateCleared ? <Alert type="warning" title="当前访问已失效，已清除事项、计数与上下文引用。请重新读取核对。" /> : (
        <WorkOverview
          completed={completedQuery.isSuccess ? { items: completedQuery.data.items, truncated: completedQuery.data.limit_exceeded } : undefined}
          onOpen={openTask}
          open={listQuery.isSuccess ? { items: listQuery.data.items, truncated: listQuery.data.limit_exceeded } : undefined}
        />
      )}

      {syncReadError?.generation === authGeneration ? <Alert type="error" title={syncReadError.message} /> : null}
      {completedQuery.error ? <Alert type="error" title="已完成事项读取失败" /> : null}
      {view === 'done' && completedQuery.data?.limit_exceeded ? <Alert type="warning" title="内部办结事项超过展示上限 200 条" /> : null}
      {listQuery.error ? (
        <Alert
          showIcon
          type="error"
          title="无法读取已保存的工作事项"
          description={errorText(listQuery.error)}
        />
      ) : null}

      {syncError ? (
        <Alert
          showIcon
          type="error"
          title={
            requiresReauthentication
              ? 'OA 凭证已失效，需要重新认证'
              : requiresBindingScope
                ? '需要先明确 OA 账号范围'
                : 'OA 同步失败'
          }
          description={
            <Space orientation="vertical">
              <span>{errorText(syncError)}</span>
              <span>{syncError instanceof ApiError && syncError.code === 'oa_sync_outcome_unknown'
                ? '同步结果尚未确认，正在重新读取持久结果；读取失败时不能确认本次是否已更新。'
                : '仍在显示上次成功拉取的数据；请以批次数据截至时间为准。'}</span>
              {requiresReauthentication ? (
                <Button
                  danger
                  onClick={() => markUnauthenticated(authGeneration)}
                >
                  重新认证
                </Button>
              ) : null}
              {requiresBindingScope ? (
                <span>请先在账号绑定中明确 OA 账号范围后再刷新。</span>
              ) : null}
            </Space>
          }
        />
      ) : null}

      {syncStatus && syncStatus.status !== 'succeeded' ? (
        <Alert showIcon type={syncStatus.status === 'failed' ? 'warning' : 'info'}
          title={syncStatus.status === 'failed' ? '最近一次 OA 同步失败，保留已保存数据'
            : syncStatus.status === 'running' ? 'OA 同步进行中，当前显示已保存数据'
              : syncStatus.status === 'never' ? '尚未成功核对 OA 待办'
                : '当前账号范围暂不支持完整批次对账'} />
      ) : null}
      {!listsAligned ? <Alert type="info" title="当前与历史数据正在对齐，请稍候或刷新" /> : null}
      {listQuery.data?.limit_exceeded ? (
        <Alert
          showIcon
          type="warning"
          title={`事项超过首版展示上限 ${listQuery.data.limit} 条`}
          description="服务端最多返回前 200 条：有截止时间的优先，截止越早越靠前；截止时间相同或均未设置时，按首次入库时间从新到旧选取。本页筛选、排序和分页仅整理已取得的事项，不代表全部事项。"
        />
      ) : null}

      <section className={styles.listSection} aria-labelledby="work-view-label">
        <div className={styles.viewBar}>
          <span className={styles.viewLabel} id="work-view-label">
            事项分类
          </span>
          <Radio.Group
            aria-labelledby="work-view-label"
            className={styles.segmented}
            buttonStyle="solid"
            optionType="button"
            value={view}
            onChange={(event) => setView(event.target.value as WorkObjectView)}
          >
            <Radio.Button value="urgent">
              紧急<span className={styles.segmentCount} data-testid="work-count-urgent">
                {listsAligned ? urgentItems.length : UNAVAILABLE_COUNT}
              </span>
            </Radio.Button>
            <Radio.Button value="todo">
              待办<span className={styles.segmentCount} data-testid="work-count-todo">
                {listsAligned ? todoItems.length : UNAVAILABLE_COUNT}
              </span>
            </Radio.Button>
            <Radio.Button value="done">
              已完成<span className={styles.segmentCount} data-testid="work-count-done">
                {!privateCleared && completedQuery.isSuccess ? `${completedQuery.data.items.length}${completedQuery.data.limit_exceeded ? '+' : ''}` : UNAVAILABLE_COUNT}
              </span>
            </Radio.Button>
          </Radio.Group>
          <p className={styles.stamp}>
            数据截至{' '}
            {newestFetchedAt ? formatFreshness(newestFetchedAt) : '尚未取得 OA 数据'}
          </p>
          <Button
            className={styles.refreshButton}
            loading={syncMutation.isPending}
            onClick={() => syncMutation.mutate(authGeneration)}
          >
            刷新 OA 事项
          </Button>
        </div>
        <p className={styles.rule}>
          紧急 = 已逾期、今明两天到期，或等你确认。一件事只会出现在一个分类里。
        </p>
        <QueryTable<WorkObjectListResponseItemsItem>
          rowKey="work_object_id"
          columns={columns}
          dataSource={visibleItems}
          emptyReason={emptyReason}
          emptyNextStep={emptyNextStep}
          loading={view === 'done' ? completedQuery.isLoading : listQuery.isLoading}
          queryResetKey={view}
          tableLayout="fixed"
        />
        {/*
          汇总句照画板，但去掉「加起来就是你的全部事项」——OA 已办结数据尚未接入，
          不能把当前已加载结果承诺为全部事项。
        */}
        <p className={styles.after}>
          当前已加载工作集：紧急 {listsAligned ? urgentItems.length : UNAVAILABLE_COUNT} 件、待办 {listsAligned ? todoItems.length : UNAVAILABLE_COUNT} 件，互不重叠。「已完成」仅展示近 30 天内部办结事项，OA 已办结数据尚未接入。
        </p>
      </section>

      {view === 'todo' ? (
        <details className={styles.listSection}>
          <summary>当前待办未再确认（{historyQuery.isSuccess ? historyItems.length : UNAVAILABLE_COUNT}）</summary>
          <p>可能已转交、撤回或办结，请到OA核对。此处记录不计入当前待办，也不代表已完成。</p>
          {historyQuery.error ? <Alert type="error" title="历史区读取失败" description={errorText(historyQuery.error)} /> : null}
          {historyQuery.data?.limit_exceeded ? <Alert type="warning" title="历史区仅展示前 200 项，列表未完整展示" /> : null}
          <QueryTable<WorkObjectListResponseItemsItem> rowKey="work_object_id" columns={columns}
            dataSource={historyItems} loading={historyQuery.isLoading} queryResetKey="unconfirmed"
            emptyReason="暂无未再确认记录" emptyNextStep="完成一次 OA 同步后在这里查看历史记录。"
            tableLayout="fixed" />
        </details>
      ) : null}

      {/* 我发出的、部门待分配等内部队列排在自己的事项后面：先看要我办的，再看我管的。 */}
      {privateCleared ? null
        : <InternalWorkQueues key={authGeneration} generation={authGeneration} onOpen={openTask} onAccessLost={clearPrivate} />}

      <Drawer
        title="工作事项详情"
        open={!!selectedWorkObjectId && !privateCleared}
        onClose={() => openTask()}
        closable={false}
        extra={(
          <Button onClick={() => openTask()}>
            关闭详情
          </Button>
        )}
        size={720}
        destroyOnHidden
      >
        {detailQuery.error ? (
          <Alert
            showIcon
            type="error"
            title="详情读取失败"
            description={errorText(detailQuery.error)}
          />
        ) : null}
        {detailQuery.error && (accessLost(detailQuery.error) || !detailQuery.data) ? null : detailQuery.isLoading ? (
          <Spin />
        ) : detailQuery.data?.state_authority === 'internal' ? (
          <Space orientation="vertical" size="large" style={{ width: '100%' }}>
            <Alert type="info" title="内部事项" description="个人任务由明确承办人办理；有负责人的部门任务由负责人分配和审核，无负责人部门任务由本部门成员接单认领并直接对外提交；协作由主办汇总，按完成模式办结。" />
            <Descriptions bordered column={1} size="small">
              <Descriptions.Item label="事项编号">{detailQuery.data.work_object_id}</Descriptions.Item>
              <Descriptions.Item label="事项">{detailQuery.data.title === null ? <span>未提供标题</span> : detailQuery.data.title}</Descriptions.Item>
              <Descriptions.Item label="责任人">{detailQuery.data.assignee_display_name === null ? <span>未提供显示名</span> : <span data-assignee-value>{detailQuery.data.assignee_display_name}</span>}</Descriptions.Item>
              <Descriptions.Item label="状态">{detailQuery.data.status === null ? '未提供状态' : internalStatusLabels[detailQuery.data.status]}</Descriptions.Item>
              <Descriptions.Item label="类型">{detailQuery.data.kind ?? '未提供'}</Descriptions.Item>
              <Descriptions.Item label="责任部门编号">{detailQuery.data.owner_department_id ?? '未提供'}</Descriptions.Item>
              <Descriptions.Item label="办理要求">{detailQuery.data.requirement ?? '未提供'}</Descriptions.Item>
              <Descriptions.Item label="回执要求">{detailQuery.data.receipt_requirement ?? '未提供'}</Descriptions.Item>
              <Descriptions.Item label="截止时间">{detailQuery.data.due_at === null ? '未提供截止时间' : formatTimestamp(detailQuery.data.due_at)}</Descriptions.Item>
              <Descriptions.Item label="提醒设置">{detailQuery.data.reminder_choices === null ? '未提供' : detailQuery.data.reminder_choices.join('、') || '未设置'}；{detailQuery.data.reminder_delivery === 'not_enabled' ? '自动提醒尚未启用' : '未提供提醒投递状态'}</Descriptions.Item>
              <Descriptions.Item label="创建时间">{detailQuery.data.created_at === null ? '未提供' : formatTimestamp(detailQuery.data.created_at)}</Descriptions.Item>
              <Descriptions.Item label="更新时间">{detailQuery.data.updated_at === null ? '未提供' : formatTimestamp(detailQuery.data.updated_at)}</Descriptions.Item>
            </Descriptions>
            {detailQuery.data.source_kind === 'manual_dispatch' ? <InternalWorkLifecyclePanel workObjectId={detailQuery.data.work_object_id} refreshSignal={lifecycleRefreshSignal} onAccessLost={clearPrivate} /> : null}
            {'series_id' in detailQuery.data && typeof detailQuery.data.series_id === 'string' ? <SeriesHistoryPanel seriesId={detailQuery.data.series_id} onOpenWorkObject={openTask} onAccessLost={clearPrivate} /> : null}
          </Space>
        ) : detailQuery.data ? (
          <Space orientation="vertical" size="large" style={{ width: '100%' }}>
            <Alert
              showIcon
              type="info"
              title={`OA 状态数据截至 ${formatTimestamp(detailQuery.data.source_fetched_at)}`}
              description={`${observationLabel(detailQuery.data)}。处理痕迹只记录你在 EternalAI 中的声明，不会改写 OA 状态。最后见到 ${formatTimestamp(detailQuery.data.oa_observation.last_seen_at)}；核对时间 ${detailQuery.data.oa_observation.last_checked_at ? formatTimestamp(detailQuery.data.oa_observation.last_checked_at) : '尚未核对'}`}
            />
            <Alert
              showIcon
              type="info"
              title={handlingActionLabels[detailQuery.data.handling_action]}
              description={handlingActionDescriptions[detailQuery.data.handling_action]}
            />
            <Descriptions bordered column={1} size="small">
              <Descriptions.Item label="事项编号">
                {detailQuery.data.work_object_id}
              </Descriptions.Item>
              <Descriptions.Item label="来源">
                OA 待办 · {detailQuery.data.source_ref}
              </Descriptions.Item>
              <Descriptions.Item label="事项">
                {detailQuery.data.source_title}
              </Descriptions.Item>
              <Descriptions.Item label="责任人">
                {detailQuery.data.assignee_display_name === null ? <span>未提供显示名</span> : <span data-assignee-value>{detailQuery.data.assignee_display_name}</span>}
              </Descriptions.Item>
              <Descriptions.Item label="时限">
                {detailQuery.data.due_at
                  ? formatTimestamp(detailQuery.data.due_at)
                  : 'OA 未提供'}
              </Descriptions.Item>
              <Descriptions.Item label="OA 状态">
                {detailQuery.data.source_status}
              </Descriptions.Item>
              <Descriptions.Item label="数据截至时间">
                {formatTimestamp(detailQuery.data.source_fetched_at)}
              </Descriptions.Item>
              <Descriptions.Item label="OA 接收时间">
                {detailQuery.data.source_received_at}
              </Descriptions.Item>
              <Descriptions.Item label="OA 创建时间">
                {detailQuery.data.source_created_at}
              </Descriptions.Item>
              <Descriptions.Item label="OA 流程类型">
                {detailQuery.data.source_workflow_type_id}
              </Descriptions.Item>
              <Descriptions.Item label="办理记录编号">
                {detailQuery.data.task_record_id ?? '无'}
              </Descriptions.Item>
              <Descriptions.Item label="我的处理痕迹">
                {handlingMarkTag(detailQuery.data.handling_mark)}
              </Descriptions.Item>
              <Descriptions.Item label="处理痕迹记录时间">
                {detailQuery.data.handling_marked_at
                  ? formatTimestamp(detailQuery.data.handling_marked_at)
                  : '未记录'}
              </Descriptions.Item>
            </Descriptions>
            <Flex gap={12} wrap>
              {(
                [
                  'pending_sync_confirmation',
                  'handled_elsewhere',
                ] as SetHandlingMarkRequestMark[]
              ).map((mark) => (
                <Button
                  key={mark}
                  type={detailQuery.data.handling_mark === mark ? 'primary' : 'default'}
                  loading={
                    markMutation.isPending && markMutation.variables?.mark === mark
                  }
                  disabled={markMutation.isPending}
                  onClick={() =>
                    markMutation.mutate({
                      workObjectId: detailQuery.data.work_object_id,
                      mark,
                      authGeneration,
                    })
                  }
                >
                  标记为{handlingMarkLabels[mark]}
                </Button>
              ))}
            </Flex>
          </Space>
        ) : null}
      </Drawer>
    </Space>
    </PageFrame>
  );
}

function InternalWorkQueues({ generation, onOpen, onAccessLost }: { generation: number; onOpen: (id: string) => void; onAccessLost: () => void }) {
  const [queue, setQueue] = useState<WorkQueue | 'history_completed' | 'history_withdrawn'>('mine_sent');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [range, setRange] = useState<{ from: string; to: string } | null>(null);
  const [rangeError, setRangeError] = useState('');
  const history = queue.startsWith('history_');
  const query = useInfiniteQuery({
    queryKey: ['work-objects', generation, 'queue', queue, range?.from, range?.to],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) => readWorkQueue({ ...(history ? { completion: queue === 'history_completed' ? 'completed' as const : 'withdrawn' as const,
      ...(range ? { history_from: range.from, history_to: range.to } : {}) } : { queue: queue as WorkQueue }), ...(pageParam ? { cursor: pageParam } : {}) }),
    enabled: !history || range !== null,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  useEffect(() => { if (accessLost(query.error)) { logDispatchFailure('work_queue', query.error); onAccessLost(); } }, [query.error, onAccessLost]);
  const items = query.isSuccess ? query.data.pages.flatMap((page) => page.items) : [];
  const applyRange = () => {
    if (!from || !to || from > to) { setRangeError('请选择有效的起止日期。'); return; }
    const start = new Date(`${from}T00:00:00`);
    const end = new Date(`${to}T00:00:00`); end.setDate(end.getDate() + 1);
    setRange({ from: start.toISOString(), to: end.toISOString() }); setRangeError('');
  };
  return <section className={styles.listSection} aria-label="内部工作队列">
    <div className={styles.internalToolbar}><h2>内部工作队列</h2>
      <Select aria-label="选择内部工作队列" value={queue} onChange={(value) => { setQueue(value); setRangeError(''); }} options={[
        { value: 'mine_sent', label: '我发出的' }, { value: 'department_unassigned', label: '部门待分配' },
        { value: 'department_review', label: '待部门审核' }, { value: 'awaiting_acceptance', label: '待我验收' },
        { value: 'history_completed', label: '办结历史' }, { value: 'history_withdrawn', label: '撤回历史' },
      ]} />
      <Button loading={query.isFetching} disabled={history && !range} onClick={() => void query.refetch()}>重新读取队列</Button></div>
    {history ? <div className={styles.internalToolbar}><label>开始日期<input type="date" value={from} onChange={(event) => setFrom(event.target.value)} /></label>
      <label>结束日期<input type="date" value={to} onChange={(event) => setTo(event.target.value)} /></label><Button onClick={applyRange}>查询历史区间</Button>
      <span>按浏览器本地自然日查询，包含起止日期；可翻阅全部授权历史。</span></div> : null}
    {rangeError ? <p role="alert">{rangeError}</p> : null}
    {query.error ? <Alert type="error" title={lifecycleErrorText(query.error)} /> : null}
    <Table<WorkObjectListResponseItemsItem> rowKey="work_object_id" dataSource={items} pagination={false} loading={query.isFetching} scroll={{ x: 650 }} columns={[
      { title: '事项', key: 'title', render: (_, item) => <Button type="link" onClick={() => onOpen(item.work_object_id)}>{item.state_authority === 'internal' ? item.title : item.source_title}</Button> },
      { title: '办理状态', key: 'status', render: (_, item) => item.state_authority === 'internal' ? internalStatusLabels[item.status as LifecycleStatus] ?? item.status : item.source_status },
      { title: '截止时间', key: 'due', render: (_, item) => item.due_at ? formatTimestamp(item.due_at) : '未设置' },
      { title: '责任人', dataIndex: 'assignee_display_name' },
    ]} locale={{ emptyText: history && !range ? '请先选择历史日期范围' : '当前队列没有可见事项' }} />
    {query.hasNextPage ? <Button loading={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>加载下一页</Button> : null}
    {query.data?.pages.some((page) => page.limit_exceeded) ? <p>当前页达到服务端展示上限，请继续翻页或缩小历史区间。</p> : null}
    <p>当前加载 {items.length} 条。列表、计数和可执行动作均由服务端按当前参与权限提供；有负责人的部门任务分配后仍保留负责人跟进职责，无负责人部门任务由本部门成员认领办理。</p>
  </section>;
}
