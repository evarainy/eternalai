import { useEffect } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Spin } from 'antd';
import { getTraceCompleteness } from '../../api/adminTaskEvidence';
import type {
  TraceAttemptExpectation,
  TraceCompletenessReport,
} from '../../api/adminTaskEvidence';
import { ApiError } from '../../api/mutator';
import { Icon } from '../../shared/ui/Icon';
import { useAuthStore } from '../../stores/authStore';
import {
  TRACE_COMPLETENESS_META,
  describeTraceReviewError,
  shortReviewId,
} from './traceReviewUtils';
import styles from './TraceReview.module.css';

interface TraceCompletenessPanelProps {
  runId: string;
  onAddToComparison?: (report: TraceCompletenessReport) => void;
  onForbidden?: (error: ApiError) => void;
}

function renderAttemptTable(
  title: string,
  tone: 'hot' | 'warn',
  items: readonly TraceAttemptExpectation[],
) {
  if (items.length === 0) return null;
  return (
    <div className={styles.stack} style={{ gap: '0.4rem' }}>
      <div className={styles.inlineGroup}>
        <span className={styles.statusBadge} data-tone={tone}>
          <span aria-hidden="true" className={styles.statusDot} />
          {title}（{items.length}）
        </span>
      </div>
      <div className={styles.tableWrap}>
        <table className={styles.table}>
          <thead>
            <tr>
              <th>轮次 (turn_id)</th>
              <th>逻辑分支 (logical_branch_id)</th>
              <th>批次 (batch_id)</th>
              <th>尝试 (attempt_id)</th>
            </tr>
          </thead>
          <tbody>
            {items.map((attempt, idx) => (
              <tr
                key={`${attempt.turn_id}-${attempt.logical_branch_id}-${attempt.batch_id}-${attempt.attempt_id}-${idx}`}
              >
                <td>
                  <span className={styles.codeChip}>{attempt.turn_id}</span>
                </td>
                <td>
                  <span className={styles.codeChip}>{attempt.logical_branch_id}</span>
                </td>
                <td>
                  <span className={styles.codeChip}>{attempt.batch_id}</span>
                </td>
                <td>
                  <span className={styles.codeChip}>{attempt.attempt_id}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function TraceCompletenessPanel({
  runId,
  onAddToComparison,
  onForbidden,
}: TraceCompletenessPanelProps) {
  const generation = useAuthStore((state) => state.generation);
  const trimmedRunId = runId.trim();

  const completenessQuery = useQuery({
    queryKey: ['admin', 'trace-review', generation, 'completeness', trimmedRunId],
    queryFn: ({ signal }) => getTraceCompleteness(trimmedRunId, signal),
    enabled: trimmedRunId.length > 0,
    refetchOnWindowFocus: false,
    retry: false,
  });

  useEffect(() => {
    if (completenessQuery.error instanceof ApiError && completenessQuery.error.status === 403) {
      onForbidden?.(completenessQuery.error);
    }
  }, [completenessQuery.error, onForbidden]);

  if (!trimmedRunId) {
    return (
      <div className={styles.emptyInline}>
        请先选择或输入一个运行编号（run_id / root trace_id）以核对完整性报告。
      </div>
    );
  }

  const errorInfo = completenessQuery.error
    ? describeTraceReviewError(completenessQuery.error, 'completeness')
    : null;

  const report = completenessQuery.data;
  const statusMeta = report ? TRACE_COMPLETENESS_META[report.status] : null;
  const anomalyCount = report
    ? report.missing.length +
      report.unexpected.length +
      report.invalid.length +
      report.unattributed_events
    : 0;

  return (
    <section aria-label="完整性核对报告" className={styles.subCard}>
      <div className={styles.traceEventHead}>
        <div className={styles.sectionTitleGroup}>
          <h4 className={styles.sectionTitle}>完整性核对（Completeness）</h4>
          {statusMeta ? (
            <span className={styles.statusBadge} data-tone={statusMeta.tone}>
              <span aria-hidden="true" className={styles.statusDot} />
              {statusMeta.label}
            </span>
          ) : null}
        </div>
        <div className={styles.inlineGroup}>
          {report && onAddToComparison ? (
            <Button onClick={() => onAddToComparison(report)} size="small">
              加入同批对照
            </Button>
          ) : null}
          <Button
            icon={<Icon name="retry" size={13} />}
            loading={completenessQuery.isFetching}
            onClick={() => void completenessQuery.refetch()}
            size="small"
          >
            重新核对
          </Button>
        </div>
      </div>

      {completenessQuery.isLoading ? (
        <div className={styles.loadingInline} role="status">
          <Spin size="small" />
          <span>正在核对运行 {shortReviewId(trimmedRunId, 16)} 的完整性…</span>
        </div>
      ) : errorInfo ? (
        <Alert
          description={
            <div className={styles.errorBox}>
              <span>{errorInfo.summary}</span>
              <code className={styles.errorCodeLine}>{errorInfo.raw}</code>
            </div>
          }
          showIcon
          title="完整性核对请求失败"
          type="error"
        />
      ) : report && statusMeta ? (
        <>
          <p className={styles.mutedText} style={{ margin: 0 }}>
            {statusMeta.desc}
          </p>

          <div className={styles.metricsGrid}>
            <div className={styles.metricBox}>
              <span className={styles.metricLabel}>预期派发数 (expected)</span>
              <strong className={`${styles.metricValue} wb-num`}>{report.expected_count}</strong>
            </div>
            <div className={styles.metricBox}>
              <span className={styles.metricLabel}>实测返回数 (observed)</span>
              <strong
                className={`${styles.metricValue} wb-num`}
                data-tone={
                  report.status === 'complete'
                    ? 'ok'
                    : report.observed_count !== report.expected_count
                      ? 'hot'
                      : undefined
                }
              >
                {report.observed_count}
              </strong>
            </div>
            <div className={styles.metricBox}>
              <span className={styles.metricLabel}>异常尝试（缺/意外/非法）</span>
              <strong
                className={`${styles.metricValue} wb-num`}
                data-tone={
                  report.missing.length + report.unexpected.length + report.invalid.length > 0
                    ? 'hot'
                    : 'ok'
                }
              >
                {report.missing.length} / {report.unexpected.length} / {report.invalid.length}
              </strong>
            </div>
            <div className={styles.metricBox}>
              <span className={styles.metricLabel}>未归属事件 (unattributed)</span>
              <strong
                className={`${styles.metricValue} wb-num`}
                data-tone={report.unattributed_events > 0 ? 'hot' : 'ok'}
              >
                {report.unattributed_events}
              </strong>
            </div>
          </div>

          <div className={styles.metaGrid}>
            <div className={styles.metaCell}>
              <span className={styles.metaLabel}>运行编号 (run_id)</span>
              <span className={styles.codeChip}>{report.run_id}</span>
            </div>
            <div className={styles.metaCell}>
              <span className={styles.metaLabel}>批次凭证 (start_receipt)</span>
              <span className={styles.codeChip}>{report.start_receipt ?? '未登记'}</span>
            </div>
            <div className={styles.metaCell} style={{ gridColumn: '1 / -1' }}>
              <span className={styles.metaLabel}>计划摘要 (plan_digest)</span>
              <span className={styles.codeChip}>{report.plan_digest ?? '未登记'}</span>
            </div>
          </div>

          {anomalyCount > 0 ? (
            <div className={styles.stack} style={{ gap: '0.65rem' }}>
              {renderAttemptTable('缺失尝试 (missing)', 'hot', report.missing)}
              {renderAttemptTable('意外尝试 (unexpected)', 'warn', report.unexpected)}
              {renderAttemptTable('非法状态迁移 (invalid)', 'hot', report.invalid)}
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
