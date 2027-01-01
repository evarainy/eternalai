import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Alert, Button, Input, Select } from 'antd';
import { getTraceCompleteness } from '../../api/adminTaskEvidence';
import type {
  AdminTracePersistedView,
  TraceCompletenessReport,
  TraceQueryMode,
} from '../../api/adminTaskEvidence';
import { ApiError } from '../../api/mutator';
import { Icon } from '../../shared/ui/Icon';
import { TraceCompletenessPanel } from './TraceCompletenessPanel';
import { TraceL2Panel } from './TraceL2Panel';
import { TracePaginatedStream } from './TracePaginatedStream';
import { TraceReviewNotesPanel } from './TraceReviewNotesPanel';
import {
  TRACE_COMPLETENESS_META,
  describeTraceReviewError,
  extractDetailIdsFromTraceEvents,
  extractUniqueTraceIds,
  parseReviewTokens,
  shortReviewId,
} from './traceReviewUtils';
import styles from './TraceReview.module.css';

interface TraceReviewWorkspaceProps {
  currentUserId?: string | null;
  initialRunId?: string;
  comparisonReports: Record<string, TraceCompletenessReport>;
  onUpsertComparisonReport: (report: TraceCompletenessReport) => void;
  onRemoveComparisonReport: (runId: string) => void;
  onClearComparisonReports: () => void;
  onForbidden?: (error: ApiError) => void;
}

export function TraceReviewWorkspace({
  currentUserId,
  initialRunId = '',
  comparisonReports,
  onUpsertComparisonReport,
  onRemoveComparisonReport,
  onClearComparisonReports,
  onForbidden,
}: TraceReviewWorkspaceProps) {
  // 分页 Trace 查询条件
  const [traceIdInput, setTraceIdInput] = useState(initialRunId);
  const [taskIdInput, setTaskIdInput] = useState('');
  const [sessionIdInput, setSessionIdInput] = useState('');
  const [appliedStreamFilter, setAppliedStreamFilter] = useState<{
    traceId?: string;
    taskId?: string;
    sessionId?: string;
  }>(() => (initialRunId ? { traceId: initialRunId } : {}));
  const [queryMode, setQueryMode] = useState<TraceQueryMode>('in_progress');
  const [loadedEvents, setLoadedEvents] = useState<AdminTracePersistedView[]>([]);

  // 当前深度复查的 run_id
  const [activeRunId, setActiveRunId] = useState(initialRunId);

  // 同批对照（Campaign / Receipt）状态
  const [batchRunIdsInput, setBatchRunIdsInput] = useState('');
  const [receiptFilter, setReceiptFilter] = useState<string>('__all__');
  const [batchLoading, setBatchLoading] = useState(false);
  const [batchError, setBatchError] = useState<string | null>(null);

  const batchRequestSeqRef = useRef(0);
  const batchAbortRef = useRef<AbortController | null>(null);

  const cancelInFlightBatch = useCallback(() => {
    batchRequestSeqRef.current += 1;
    batchAbortRef.current?.abort();
    batchAbortRef.current = null;
    setBatchLoading(false);
  }, []);

  useEffect(() => {
    return () => {
      batchRequestSeqRef.current += 1;
      batchAbortRef.current?.abort();
      batchAbortRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!initialRunId) return;
    setTraceIdInput(initialRunId);
    setAppliedStreamFilter({ traceId: initialRunId });
    setActiveRunId(initialRunId);
  }, [initialRunId]);

  const discoveredTraceIds = useMemo(
    () => extractUniqueTraceIds(loadedEvents),
    [loadedEvents],
  );
  const suggestedDetailIds = useMemo(
    () => extractDetailIdsFromTraceEvents(loadedEvents),
    [loadedEvents],
  );

  const handleSubmitStreamQuery = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const nextTraceId = traceIdInput.trim() || undefined;
    const nextTaskId = taskIdInput.trim() || undefined;
    const nextSessionId = sessionIdInput.trim() || undefined;
    setAppliedStreamFilter({
      traceId: nextTraceId,
      taskId: nextTaskId,
      sessionId: nextSessionId,
    });
    if (nextTraceId) {
      setActiveRunId(nextTraceId);
    }
  };

  const handleSelectRunForReview = useCallback((runId: string) => {
    const trimmed = runId.trim();
    if (!trimmed) return;
    setActiveRunId(trimmed);
    setTraceIdInput(trimmed);
    setAppliedStreamFilter({ traceId: trimmed });
  }, []);

  const handleClearComparison = () => {
    cancelInFlightBatch();
    setBatchError(null);
    onClearComparisonReports();
  };

  const loadRunsIntoComparison = async (runIds: string[]) => {
    const unique = Array.from(new Set(runIds.map((id) => id.trim()).filter(Boolean)));
    if (unique.length === 0) {
      setBatchError('请先输入至少一个 run_id，或在上方加载 Trace 后一键导入。');
      return;
    }

    cancelInFlightBatch();
    const controller = new AbortController();
    batchAbortRef.current = controller;
    const seq = ++batchRequestSeqRef.current;
    setBatchLoading(true);
    setBatchError(null);

    try {
      let forbiddenTriggered = false;
      const results = await Promise.allSettled(
        unique.map(async (runId) => {
          try {
            const report = await getTraceCompleteness(runId, controller.signal);
            return { runId, report };
          } catch (error) {
            // 首个 403 立即中止同批其余在途请求并触发拒绝态，不等 Promise.allSettled 全完
            if (
              !forbiddenTriggered &&
              seq === batchRequestSeqRef.current &&
              !controller.signal.aborted &&
              error instanceof ApiError &&
              error.status === 403
            ) {
              forbiddenTriggered = true;
              cancelInFlightBatch();
              onForbidden?.(error);
            }
            throw error;
          }
        }),
      );
      if (forbiddenTriggered || seq !== batchRequestSeqRef.current || controller.signal.aborted) {
        return;
      }

      const failed: string[] = [];
      for (const item of results) {
        if (item.status === 'fulfilled') {
          onUpsertComparisonReport(item.value.report);
        } else {
          const info = describeTraceReviewError(item.reason, 'completeness');
          failed.push(info.summary);
        }
      }
      if (failed.length > 0) {
        setBatchError(`部分运行完整性加载失败（${failed.length}/${unique.length}）：${failed[0]}`);
      }
    } finally {
      if (seq === batchRequestSeqRef.current) {
        batchAbortRef.current = null;
        setBatchLoading(false);
      }
    }
  };

  const comparisonList = useMemo(
    () => Object.values(comparisonReports),
    [comparisonReports],
  );

  const receiptOptions = useMemo(() => {
    const counts = new Map<string, number>();
    let unlabeled = 0;
    for (const report of comparisonList) {
      if (report.start_receipt) {
        counts.set(report.start_receipt, (counts.get(report.start_receipt) ?? 0) + 1);
      } else {
        unlabeled += 1;
      }
    }
    const opts: Array<{ value: string; label: string }> = [
      { value: '__all__', label: `全部批次（共 ${comparisonList.length} 次运行）` },
    ];
    for (const [receipt, count] of counts.entries()) {
      opts.push({ value: receipt, label: `批次 ${receipt}（${count} 次运行）` });
    }
    if (unlabeled > 0) {
      opts.push({ value: '__none__', label: `未登记 start_receipt（${unlabeled} 次运行）` });
    }
    return opts;
  }, [comparisonList]);

  const filteredComparisons = useMemo(() => {
    if (receiptFilter === '__all__') return comparisonList;
    if (receiptFilter === '__none__') {
      return comparisonList.filter((report) => !report.start_receipt);
    }
    return comparisonList.filter((report) => report.start_receipt === receiptFilter);
  }, [comparisonList, receiptFilter]);

  return (
    <div className={styles.stack}>
      {/* 一、同批对照（Campaign / Receipt 视图） */}
      <section aria-label="同批运行对照视图" className={styles.sectionCard}>
        <header className={styles.sectionHead}>
          <div className={styles.sectionTitleGroup}>
            <h2 className={styles.sectionTitle}>同批对照（Campaign / start_receipt 视图）</h2>
            <span className={`${styles.countPill} wb-num`}>
              已纳入 {comparisonList.length} 次运行
            </span>
          </div>
          <div className={styles.inlineGroup}>
            {discoveredTraceIds.length > 0 ? (
              <Button
                loading={batchLoading}
                onClick={() => void loadRunsIntoComparison(discoveredTraceIds)}
                size="small"
              >
                导入当前 Trace 发现的 {discoveredTraceIds.length} 个运行
              </Button>
            ) : null}
            {comparisonList.length > 0 ? (
              <Button onClick={handleClearComparison} size="small">
                清空对照池
              </Button>
            ) : null}
          </div>
        </header>

        <div className={styles.sectionBody}>
          <div className={styles.filterRow}>
            <div className={styles.fieldGroup} style={{ flex: '2 1 20rem' }}>
              <label className={styles.fieldLabel} htmlFor="campaign-run-ids-input">
                批量添加运行编号（run_id，逗号或换行分隔，用于 Stage A 新旧同批并排核对）
              </label>
              <Input
                id="campaign-run-ids-input"
                onChange={(event) => setBatchRunIdsInput(event.target.value)}
                onPressEnter={() => void loadRunsIntoComparison(parseReviewTokens(batchRunIdsInput))}
                placeholder="例如：run_old_001, run_new_001"
                value={batchRunIdsInput}
              />
            </div>

            <div className={styles.fieldGroup} style={{ flex: '1 1 15rem' }}>
              <label className={styles.fieldLabel} htmlFor="campaign-receipt-filter">
                按批次号（start_receipt）筛选
              </label>
              <Select<string>
                aria-label="按批次号筛选"
                id="campaign-receipt-filter"
                onChange={setReceiptFilter}
                options={receiptOptions}
                value={receiptFilter}
              />
            </div>

            <Button
              loading={batchLoading}
              onClick={() => void loadRunsIntoComparison(parseReviewTokens(batchRunIdsInput))}
              type="primary"
            >
              拉取并对照
            </Button>
          </div>

          {batchError ? <Alert showIcon title={batchError} type="warning" /> : null}

          {filteredComparisons.length === 0 ? (
            <div className={styles.emptyInline}>
              尚无纳入对照的运行摘要。可在上方批量输入多个 run_id、先检索 Trace 后一键导入，或在完整性面板点击「加入同批对照」。
            </div>
          ) : (
            <div className={styles.tableWrap}>
              <table className={styles.table}>
                <thead>
                  <tr>
                    <th>运行编号 (run_id)</th>
                    <th>批次号 (start_receipt)</th>
                    <th>完整度状态</th>
                    <th>预期 / 实测</th>
                    <th>异常（缺/意外/非法/未归属）</th>
                    <th>计划摘要 (plan_digest)</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredComparisons.map((report) => {
                    const meta = TRACE_COMPLETENESS_META[report.status];
                    const hasAnomaly =
                      report.missing.length +
                        report.unexpected.length +
                        report.invalid.length +
                        report.unattributed_events >
                      0;
                    const isSelected = activeRunId === report.run_id;
                    return (
                      <tr
                        className={styles.clickableRow}
                        data-selected={isSelected ? 'true' : 'false'}
                        key={report.run_id}
                        onClick={() => handleSelectRunForReview(report.run_id)}
                      >
                        <td>
                          <span className={styles.codeChip} title={report.run_id}>
                            {shortReviewId(report.run_id, 20)}
                          </span>
                        </td>
                        <td>
                          <span className={styles.codeChip}>
                            {report.start_receipt ?? '未登记'}
                          </span>
                        </td>
                        <td>
                          <span className={styles.statusBadge} data-tone={meta.tone}>
                            <span aria-hidden="true" className={styles.statusDot} />
                            {meta.label}
                          </span>
                        </td>
                        <td className="wb-num">
                          {report.expected_count} / {report.observed_count}
                        </td>
                        <td
                          className="wb-num"
                          style={{ color: hasAnomaly ? 'var(--seal)' : 'var(--ok)', fontWeight: 600 }}
                        >
                          {report.missing.length} / {report.unexpected.length} /{' '}
                          {report.invalid.length} / {report.unattributed_events}
                        </td>
                        <td>
                          <span className={styles.codeChip} title={report.plan_digest ?? undefined}>
                            {shortReviewId(report.plan_digest, 16)}
                          </span>
                        </td>
                        <td>
                          <div className={styles.inlineGroup}>
                            <Button
                              onClick={(event) => {
                                event.stopPropagation();
                                handleSelectRunForReview(report.run_id);
                              }}
                              size="small"
                            >
                              复查
                            </Button>
                            <Button
                              onClick={(event) => {
                                event.stopPropagation();
                                onRemoveComparisonReport(report.run_id);
                              }}
                              size="small"
                            >
                              移除
                            </Button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>

      {/* 二、Trace 分页流查询（>100 条游标分页与终态/进行中切换） */}
      <section aria-label="调用记录分页查询" className={styles.sectionCard}>
        <header className={styles.sectionHead}>
          <div className={styles.sectionTitleGroup}>
            <h2 className={styles.sectionTitle}>Trace 调用记录分页查询（支持游标翻页突破 100 条）</h2>
          </div>
          <span className={styles.mutedText}>
            可按 Trace / Run ID、任务编号或会话编号组合查询；点击任意事件的 trace_id 即可同步下方完整性核对与批注
          </span>
        </header>

        <div className={styles.sectionBody}>
          <form className={styles.filterRow} onSubmit={handleSubmitStreamQuery}>
            <div className={styles.fieldGroup}>
              <label className={styles.fieldLabel} htmlFor="trace-review-trace-id">
                Trace / Run ID
              </label>
              <Input
                allowClear
                id="trace-review-trace-id"
                onChange={(event) => setTraceIdInput(event.target.value)}
                placeholder="精确匹配 trace_id / run_id（终态模式必填）"
                value={traceIdInput}
              />
            </div>

            <div className={styles.fieldGroup}>
              <label className={styles.fieldLabel} htmlFor="trace-review-task-id">
                任务编号 (task_id)
              </label>
              <Input
                allowClear
                id="trace-review-task-id"
                onChange={(event) => setTaskIdInput(event.target.value)}
                placeholder="可选，按 task_id 查询"
                value={taskIdInput}
              />
            </div>

            <div className={styles.fieldGroup}>
              <label className={styles.fieldLabel} htmlFor="trace-review-session-id">
                会话编号 (session_id)
              </label>
              <Input
                allowClear
                id="trace-review-session-id"
                onChange={(event) => setSessionIdInput(event.target.value)}
                placeholder="可选，按 session_id 查询"
                value={sessionIdInput}
              />
            </div>

            <Button htmlType="submit" icon={<Icon name="search" size={14} />} type="primary">
              检索 Trace
            </Button>
          </form>

          <TracePaginatedStream
            onEventsLoaded={setLoadedEvents}
            onForbidden={onForbidden}
            onQueryModeChange={setQueryMode}
            onSelectRunId={(runId) => setActiveRunId(runId)}
            queryMode={queryMode}
            selectedRunId={activeRunId}
            sessionId={appliedStreamFilter.sessionId}
            taskId={appliedStreamFilter.taskId}
            traceId={appliedStreamFilter.traceId}
          />
        </div>
      </section>

      {/* 三、当前运行深度复查（完整性 + 人工批注 + 受控 L2） */}
      <section aria-label="单次运行深度复查" className={styles.sectionCard}>
        <header className={styles.sectionHead}>
          <div className={styles.sectionTitleGroup}>
            <h2 className={styles.sectionTitle}>运行完整性核对、人工批注与受控 L2 明细</h2>
            {activeRunId ? <span className={styles.codeChip}>{activeRunId}</span> : null}
          </div>
          {discoveredTraceIds.length > 0 ? (
            <div className={styles.inlineGroup}>
              <span className={styles.mutedText}>切换已发现运行：</span>
              {discoveredTraceIds.slice(0, 5).map((tid) => (
                <button
                  className={styles.codeChipBtn}
                  data-active={activeRunId === tid ? 'true' : 'false'}
                  key={tid}
                  onClick={() => setActiveRunId(tid)}
                  type="button"
                >
                  {shortReviewId(tid, 16)}
                </button>
              ))}
            </div>
          ) : null}
        </header>

        <div className={styles.sectionBody}>
          <TraceCompletenessPanel
            onAddToComparison={onUpsertComparisonReport}
            onForbidden={onForbidden}
            runId={activeRunId}
          />
          <TraceReviewNotesPanel
            key={activeRunId || '__empty__'}
            onForbidden={onForbidden}
            runId={activeRunId}
          />
          <TraceL2Panel
            defaultReviewer={currentUserId}
            onForbidden={onForbidden}
            runId={activeRunId}
            suggestedDetailIds={suggestedDetailIds}
          />
        </div>
      </section>
    </div>
  );
}
