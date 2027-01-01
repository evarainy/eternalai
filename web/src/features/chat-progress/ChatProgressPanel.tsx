import { useEffect, useState } from 'react';
import type { ChatProgressStage } from '../../api/chatProgress';
import { AnswerText } from '../../shared/ui/AnswerText';
import { Icon } from '../../shared/ui/Icon';
import {
  chatProgressHeadline,
  type ChatProgressState,
} from './useChatProgress';
import styles from './ChatProgressPanel.module.css';

const SOURCE_LABELS: Record<string, string> = {
  oa: 'OA',
  zhyw: '综合业务',
  menjin: '智能门禁',
  zhzx: '指挥中心',
  erp: 'ERP 生产经营',
  tijian: '职工体检',
  u8: 'U8 财务',
  desk: '案头',
  work: '工作事项',
  emobile: 'E-Mobile',
  zulip: 'Zulip 消息',
  business_platform: '业务 MCP',
  mcp_status: '业务 MCP',
  directory: '组织目录',
  identity: '本人资料',
  delivery: 'IM 送核',
  browser_runs: '浏览器任务',
  files: '文件与任务',
  history: '历史与偏好',
  knowledge: '知识与资料',
  platform: '平台入口',
};

function branchStatusLabel(stage: ChatProgressStage, status: string): string {
  if (stage === 'computing') return '计算核对中';
  if (stage === 'checking') return '安全核查中';
  if (stage === 'reading' || status === 'running') return '读取中';
  if (status === 'completed' || status === 'success') return '已完成';
  if (status === 'stale') return '历史快照';
  if (status === 'timeout') return '超时';
  if (status === 'binding_required' || status === 'blocked' || status === 'denied') return '待处理';
  if (status === 'cancelled') return '已取消';
  if (status === 'failed' || status === 'error') return '未返回';
  return '已处理';
}

export function ChatProgressPanel({
  progress,
  onCancel,
  compact = false,
}: {
  progress: ChatProgressState;
  onCancel?: () => void;
  compact?: boolean;
}) {
  const headline = chatProgressHeadline(progress);
  const showCancel =
    onCancel !== undefined &&
    progress.active &&
    progress.accepted &&
    !progress.cancelLocked;
  const terminal = progress.stage === 'finished' || progress.stage === 'cancelled';

  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    setElapsedSec(0);
  }, [progress.requestId]);

  useEffect(() => {
    if (terminal) return undefined;
    const id = window.setInterval(() => {
      setElapsedSec((prev) => prev + 1);
    }, 1000);
    return () => window.clearInterval(id);
  }, [terminal, progress.requestId]);

  return (
    <div
      className={compact ? `${styles.panel} ${styles.compact}` : styles.panel}
      role="status"
    >
      {compact ? null : (
        <span aria-hidden="true" className={styles.aiBadge} data-running={terminal ? 'false' : 'true'}>
          <Icon name="sparkle" size={15} strokeWidth={2} />
        </span>
      )}
      <div className={styles.content}>
        <div className={styles.head}>
          <span aria-hidden="true" className={styles.dot} data-spinner="true" />
          <span className={styles.stageText}>{headline}</span>
          {elapsedSec >= 1 ? (
            <span aria-label={`已用 ${elapsedSec} 秒`} className={styles.elapsed}>
              {elapsedSec}s
            </span>
          ) : null}
          {showCancel ? (
            <button
              className={`wb-btn wb-btn-sm ${styles.cancelBtn}`}
              disabled={progress.cancelling}
              onClick={onCancel}
              type="button"
            >
              {progress.cancelling ? '正在取消…' : '取消'}
            </button>
          ) : null}
        </div>
        {progress.branches.length > 0 ? (
          <ul aria-label="来源读取进度" className={styles.branches}>
            {progress.branches.map((branch) => {
              const tone =
                branch.stage === 'reading' ||
                branch.stage === 'computing' ||
                branch.stage === 'checking' ||
                branch.status === 'running'
                  ? 'running'
                  : branch.status === 'completed' || branch.status === 'success'
                    ? 'done'
                    : 'warn';
              return (
                <li className={styles.branchItem} data-tone={tone} key={branch.id}>
                  {tone === 'running' ? (
                    <span aria-hidden="true" className={styles.branchPulse} data-spinner="true" />
                  ) : tone === 'done' ? (
                    <Icon className={styles.branchIcon} name="check" size={12} strokeWidth={2.4} />
                  ) : (
                    <Icon className={styles.branchIcon} name="alert" size={12} strokeWidth={2} />
                  )}
                  <span className={styles.branchSource}>
                    {SOURCE_LABELS[branch.source] ?? branch.source}
                  </span>
                  <span className={styles.branchStatus}>
                    {branchStatusLabel(branch.stage, branch.status)}
                  </span>
                </li>
              );
            })}
          </ul>
        ) : null}
        {progress.releasedSegments.length > 0 ? (
          <div aria-label="已校验分段结果" className={styles.segmentList}>
            {progress.releasedSegments.map((segment) => (
              <section
                className={styles.segmentItem}
                data-segment-id={segment.segmentId}
                key={segment.segmentId}
              >
                {segment.label ? (
                  <div className={styles.segmentLabel}>{segment.label}</div>
                ) : null}
                <AnswerText className={styles.streamText} text={segment.text} />
              </section>
            ))}
          </div>
        ) : null}
        {progress.streamText ? (
          <div className={styles.streamBody} data-streaming="true">
            <AnswerText className={styles.streamText} text={progress.streamText} />
            {!terminal ? <span aria-hidden="true" className={styles.streamCursor} /> : null}
          </div>
        ) : null}
        {progress.cancelNotice !== null ? (
          <p className={styles.notice}>{progress.cancelNotice}</p>
        ) : null}
      </div>
    </div>
  );
}
