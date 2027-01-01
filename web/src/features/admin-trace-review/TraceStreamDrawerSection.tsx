import { useCallback, useEffect, useMemo, useState } from 'react';
import { Button, Input } from 'antd';
import type {
  AdminTracePersistedView,
  TraceCompletenessReport,
  TraceQueryMode,
} from '../../api/adminTaskEvidence';
import { TraceCompletenessPanel } from './TraceCompletenessPanel';
import { TraceL2Panel } from './TraceL2Panel';
import { TracePaginatedStream } from './TracePaginatedStream';
import { TraceReviewNotesPanel } from './TraceReviewNotesPanel';
import {
  extractDetailIdsFromTraceEvents,
  extractUniqueTraceIds,
  shortReviewId,
} from './traceReviewUtils';
import styles from './TraceReview.module.css';

interface TraceStreamDrawerSectionProps {
  taskId: string;
  sessionId: string;
  currentUserId?: string | null;
  onReportLoaded?: (report: TraceCompletenessReport) => void;
  onOpenInWorkspace?: (runId: string, report?: TraceCompletenessReport) => void;
}

export function TraceStreamDrawerSection({
  taskId,
  sessionId,
  currentUserId,
  onReportLoaded,
  onOpenInWorkspace,
}: TraceStreamDrawerSectionProps) {
  const [queryMode, setQueryMode] = useState<TraceQueryMode>('in_progress');
  const [loadedEvents, setLoadedEvents] = useState<AdminTracePersistedView[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string>('');
  const [manualRunInput, setManualRunInput] = useState<string>('');
  const [latestReport, setLatestReport] = useState<TraceCompletenessReport | undefined>(undefined);

  useEffect(() => {
    setQueryMode('in_progress');
    setLoadedEvents([]);
    setSelectedRunId('');
    setManualRunInput('');
    setLatestReport(undefined);
  }, [taskId]);

  const discoveredTraceIds = useMemo(
    () => extractUniqueTraceIds(loadedEvents),
    [loadedEvents],
  );

  const suggestedDetailIds = useMemo(
    () => extractDetailIdsFromTraceEvents(loadedEvents),
    [loadedEvents],
  );

  const effectiveRunId = selectedRunId || discoveredTraceIds[0] || '';

  useEffect(() => {
    if (!selectedRunId && discoveredTraceIds[0]) {
      setSelectedRunId(discoveredTraceIds[0]);
      setManualRunInput(discoveredTraceIds[0]);
    }
  }, [discoveredTraceIds, selectedRunId]);

  const handleReportLoaded = useCallback(
    (report: TraceCompletenessReport) => {
      setLatestReport(report);
      onReportLoaded?.(report);
    },
    [onReportLoaded],
  );

  const handleApplyManualRun = () => {
    const trimmed = manualRunInput.trim();
    if (!trimmed) return;
    setSelectedRunId(trimmed);
  };

  return (
    <div className={styles.stack}>
      {/* 运行标识选择栏（支持从任务 Trace 自动发现或手工指定 run_id） */}
      <section aria-label="运行标识定位" className={styles.subCard}>
        <div className={styles.traceEventHead}>
          <span className={styles.sectionTitle}>当前复查运行（run_id / root trace_id）</span>
          {effectiveRunId && onOpenInWorkspace ? (
            <Button
              onClick={() => onOpenInWorkspace(effectiveRunId, latestReport)}
              size="small"
            >
              在同批对照工作台打开
            </Button>
          ) : null}
        </div>

        {discoveredTraceIds.length > 0 ? (
          <div className={styles.inlineGroup}>
            <span className={styles.mutedText}>从本任务 Trace 自动发现：</span>
            {discoveredTraceIds.map((tid) => (
              <button
                className={styles.codeChipBtn}
                data-active={effectiveRunId === tid ? 'true' : 'false'}
                key={tid}
                onClick={() => {
                  setSelectedRunId(tid);
                  setManualRunInput(tid);
                }}
                type="button"
              >
                {shortReviewId(tid, 22)}
              </button>
            ))}
          </div>
        ) : (
          <span className={styles.mutedText}>
            已按任务 {taskId}（会话 {sessionId}）检索持久化 Trace；若需直接核对特定运行，也可手动输入 run_id。
          </span>
        )}

        <div className={styles.filterRow}>
          <div className={styles.fieldGroup}>
            <label className={styles.fieldLabel} htmlFor="drawer-manual-run-id">
              指定或切换 run_id / trace_id
            </label>
            <Input
              id="drawer-manual-run-id"
              onChange={(event) => setManualRunInput(event.target.value)}
              onPressEnter={handleApplyManualRun}
              placeholder="输入 run_id 核对完整性、批注与终态分页"
              value={manualRunInput}
            />
          </div>
          <Button disabled={!manualRunInput.trim()} onClick={handleApplyManualRun}>
            切换运行
          </Button>
        </div>
      </section>

      {/* 1. Trace 分页事件流 */}
      <TracePaginatedStream
        onEventsLoaded={setLoadedEvents}
        onQueryModeChange={setQueryMode}
        onSelectRunId={(tid) => {
          setSelectedRunId(tid);
          setManualRunInput(tid);
        }}
        queryMode={queryMode}
        selectedRunId={effectiveRunId}
        taskId={queryMode === 'finalized' ? undefined : taskId}
        traceId={queryMode === 'finalized' ? effectiveRunId || undefined : undefined}
      />

      {/* 2. 完整性核对 */}
      <TraceCompletenessPanel
        onAddToComparison={
          onOpenInWorkspace
            ? (report) => onOpenInWorkspace(report.run_id, report)
            : undefined
        }
        onReportLoaded={handleReportLoaded}
        runId={effectiveRunId}
      />

      {/* 3. 追加式人工批注 */}
      <TraceReviewNotesPanel runId={effectiveRunId} />

      {/* 4. 受控 L2 明细查看面板 */}
      <TraceL2Panel
        defaultReviewer={currentUserId}
        runId={effectiveRunId}
        suggestedDetailIds={suggestedDetailIds}
      />
    </div>
  );
}
