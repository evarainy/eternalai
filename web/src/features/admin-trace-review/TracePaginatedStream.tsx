import { useEffect, useMemo } from 'react';
import { useInfiniteQuery } from '@tanstack/react-query';
import { Alert, Button, Spin } from 'antd';
import { listAdminTracesPage } from '../../api/adminTaskEvidence';
import type {
  AdminTracePersistedView,
  TraceQueryMode,
} from '../../api/adminTaskEvidence';
import { ApiError } from '../../api/mutator';
import { Icon } from '../../shared/ui/Icon';
import { useAuthStore } from '../../stores/authStore';
import {
  TRACE_COMPLETENESS_META,
  TRACE_EVENT_STATUS_META,
  TRACE_QUERY_MODE_LABELS,
  describeTraceReviewError,
  formatReviewDateTime,
  shortReviewId,
} from './traceReviewUtils';
import styles from './TraceReview.module.css';

interface TracePaginatedStreamProps {
  traceId?: string;
  taskId?: string;
  sessionId?: string;
  queryMode: TraceQueryMode;
  onQueryModeChange: (mode: TraceQueryMode) => void;
  selectedRunId?: string;
  onSelectRunId?: (runId: string) => void;
  onEventsLoaded?: (events: AdminTracePersistedView[]) => void;
  onForbidden?: (error: ApiError) => void;
  enabled?: boolean;
}

export function TracePaginatedStream({
  traceId,
  taskId,
  sessionId,
  queryMode,
  onQueryModeChange,
  selectedRunId,
  onSelectRunId,
  onEventsLoaded,
  onForbidden,
  enabled = true,
}: TracePaginatedStreamProps) {
  const generation = useAuthStore((state) => state.generation);

  const normTraceId = traceId?.trim() || undefined;
  const normTaskId = taskId?.trim() || undefined;
  const normSessionId = sessionId?.trim() || undefined;

  const hasAnyFilter = Boolean(normTraceId || normTaskId || normSessionId);
  const finalizedMissingTraceId = queryMode === 'finalized' && !normTraceId;
  const canQuery = enabled && hasAnyFilter && !finalizedMissingTraceId;

  const streamQuery = useInfiniteQuery({
    queryKey: [
      'admin',
      'trace-review',
      generation,
      'stream',
      normTraceId ?? null,
      normTaskId ?? null,
      normSessionId ?? null,
      queryMode,
    ] as const,
    queryFn: ({ pageParam, signal }) =>
      listAdminTracesPage(
        {
          trace_id: normTraceId,
          task_id: normTaskId,
          session_id: normSessionId,
          query_mode: queryMode,
          cursor: pageParam ?? undefined,
        },
        signal,
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) =>
      lastPage.has_more && lastPage.next_cursor ? lastPage.next_cursor : undefined,
    enabled: canQuery,
    refetchOnWindowFocus: false,
    retry: false,
  });

  const allEvents = useMemo(() => {
    const pages = streamQuery.data?.pages ?? [];
    const seen = new Set<string>();
    const items: AdminTracePersistedView[] = [];
    for (const page of pages) {
      for (const item of page.items) {
        if (!seen.has(item.event_id)) {
          seen.add(item.event_id);
          items.push(item);
        }
      }
    }
    return items;
  }, [streamQuery.data]);

  useEffect(() => {
    if (onEventsLoaded) {
      onEventsLoaded(allEvents);
    }
  }, [allEvents, onEventsLoaded]);

  useEffect(() => {
    if (streamQuery.error instanceof ApiError && streamQuery.error.status === 403) {
      onForbidden?.(streamQuery.error);
    }
  }, [onForbidden, streamQuery.error]);

  const pages = streamQuery.data?.pages ?? [];
  const latestPage = pages.length > 0 ? pages[pages.length - 1] : undefined;
  const serverMode = latestPage?.query_mode ?? null;
  const serverCompleteness = latestPage?.completeness_status ?? null;
  const completenessMeta = serverCompleteness
    ? TRACE_COMPLETENESS_META[serverCompleteness]
    : null;
  const errorInfo = streamQuery.error
    ? describeTraceReviewError(streamQuery.error, 'trace')
    : null;

  return (
    <section aria-label="Trace 分页事件流" className={styles.subCard}>
      <div className={styles.modeBar}>
        <div className={styles.inlineGroup}>
          <span className={styles.fieldLabel}>查询模式：</span>
          <div aria-label="Trace 查询模式" className="wb-seg" role="group">
            <button
              aria-pressed={queryMode === 'in_progress'}
              onClick={() => onQueryModeChange('in_progress')}
              type="button"
            >
              进行中 (in_progress)
            </button>
            <button
              aria-pressed={queryMode === 'finalized'}
              onClick={() => onQueryModeChange('finalized')}
              type="button"
            >
              终态复查 (finalized)
            </button>
          </div>
        </div>

        <div className={styles.inlineGroup}>
          {completenessMeta ? (
            <span className={styles.statusBadge} data-tone={completenessMeta.tone}>
              <span aria-hidden="true" className={styles.statusDot} />
              完整度：{completenessMeta.label}
            </span>
          ) : null}
          {serverMode ? (
            <span className={styles.countPill}>
              返回模式：{TRACE_QUERY_MODE_LABELS[serverMode]}
            </span>
          ) : null}
          <span className={`${styles.countPill} wb-num`}>
            已加载 {allEvents.length} 条（{pages.length} 页）
          </span>
          <Button
            disabled={!canQuery}
            icon={<Icon name="retry" size={13} />}
            loading={streamQuery.isFetching && !streamQuery.isFetchingNextPage}
            onClick={() => void streamQuery.refetch()}
            size="small"
          >
            刷新
          </Button>
        </div>
      </div>

      {!hasAnyFilter ? (
        <div className={styles.emptyInline}>
          请输入 Trace / Run ID、任务编号或会话编号后开始分页查询调用记录。
        </div>
      ) : finalizedMissingTraceId ? (
        <Alert
          description="后端 finalized（终态）分页模式依赖指定运行的封口水位线，必须提供 Trace / Run ID。请先选择或输入 trace_id，或切换回进行中（in_progress）模式按任务/会话检索。"
          showIcon
          title="终态模式需要指定 Trace / Run ID"
          type="info"
        />
      ) : streamQuery.isLoading ? (
        <div className={styles.loadingInline} role="status">
          <Spin size="small" />
          <span>正在加载 Trace 分页事件流…</span>
        </div>
      ) : errorInfo ? (
        <Alert
          action={
            <Button onClick={() => void streamQuery.refetch()} size="small">
              重试
            </Button>
          }
          description={
            <div className={styles.errorBox}>
              <span>{errorInfo.summary}</span>
              <code className={styles.errorCodeLine}>{errorInfo.raw}</code>
            </div>
          }
          showIcon
          title="Trace 分页流加载失败"
          type="error"
        />
      ) : allEvents.length === 0 ? (
        <div className={styles.emptyInline}>
          {queryMode === 'finalized'
            ? '未查询到该运行的终态封口记录（可能尚未封口或无持久化 Trace 事件）。可尝试切回进行中（in_progress）模式查看过程事件。'
            : '当前条件下暂无持久化 Trace 事件记录。'}
        </div>
      ) : (
        <>
          <ol className={styles.traceList}>
            {allEvents.map((event, idx) => {
              const statusMeta = TRACE_EVENT_STATUS_META[event.status] ?? {
                label: event.status,
                tone: 'mute' as const,
              };
              const hasAttrs = Object.keys(event.attributes ?? {}).length > 0;
              const isSelectedRun = selectedRunId === event.trace_id;
              return (
                <li className={styles.traceEventCard} key={event.event_id}>
                  <div className={styles.traceEventHead}>
                    <div className={styles.inlineGroup}>
                      <span className={`${styles.mutedText} wb-num`}>#{idx + 1}</span>
                      <strong style={{ fontSize: '0.86rem' }}>{event.event_type}</strong>
                      <span className={styles.statusBadge} data-tone={statusMeta.tone}>
                        <span aria-hidden="true" className={styles.statusDot} />
                        {statusMeta.label}
                      </span>
                      {event.error_code ? (
                        <span className={styles.statusBadge} data-tone="hot">
                          {event.error_code}
                        </span>
                      ) : null}
                    </div>
                    <time className={`${styles.mutedText} wb-num`}>
                      {formatReviewDateTime(event.created_at)}
                    </time>
                  </div>

                  <div className={styles.traceEventMeta}>
                    <span>
                      Run / Trace：
                      {onSelectRunId ? (
                        <button
                          className={styles.codeChipBtn}
                          data-active={isSelectedRun ? 'true' : 'false'}
                          onClick={() => onSelectRunId(event.trace_id)}
                          title={`选中运行 ${event.trace_id} 进行完整性核对与批注`}
                          type="button"
                        >
                          {shortReviewId(event.trace_id, 20)}
                        </button>
                      ) : (
                        <span className={styles.codeChip}>{event.trace_id}</span>
                      )}
                    </span>
                    {event.capability_id ? (
                      <span>
                        能力：<span className={styles.codeChip}>{event.capability_id}</span>
                      </span>
                    ) : null}
                    <span>
                      事件：<span className={styles.codeChip}>{shortReviewId(event.event_id, 14)}</span>
                    </span>
                  </div>

                  {hasAttrs ? (
                    <details className={styles.attrDetails}>
                      <summary>查看脱敏属性（{Object.keys(event.attributes).length} 项）</summary>
                      <pre className={styles.jsonPre}>
                        {JSON.stringify(event.attributes, null, 2)}
                      </pre>
                    </details>
                  ) : null}
                </li>
              );
            })}
          </ol>

          <div className={styles.loadMoreBar}>
            <span className={styles.mutedText}>
              {streamQuery.hasNextPage
                ? `当前已加载 ${allEvents.length} 条，仍有后续游标分页可继续拉取（无 100 条上限限制）。`
                : `已加载完当前查询的全部 ${allEvents.length} 条 Trace 事件。`}
            </span>
            {streamQuery.hasNextPage ? (
              <Button
                loading={streamQuery.isFetchingNextPage}
                onClick={() => void streamQuery.fetchNextPage()}
                type="primary"
              >
                加载下一页
              </Button>
            ) : null}
          </div>
        </>
      )}
    </section>
  );
}
