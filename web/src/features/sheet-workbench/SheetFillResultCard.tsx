import { Alert } from 'antd';
import { Link, useNavigate } from 'react-router-dom';
import { attachmentDownloadUrl } from '../../api/chatUpload';
import { prepareDeliveryHref } from '../../api/delivery';
import {
  sheetFillResultErrorMessage,
  sheetFillResultSummaryText,
  type SheetFillResultView,
  type SheetUnmatchedKind,
} from '../../contracts/sheetFillResult';
import { randomUuid } from '../../shared/lib/randomUuid';
import { Icon } from '../../shared/ui/Icon';
import {
  imBroadcastHref,
  pendingImBroadcast,
  type PendingImBroadcast,
} from '../../stores/imBroadcastHandoff';
import { NEW_DISPATCH_HREF, pendingDispatchMessage } from '../../stores/messageDispatchHandoff';
import { useDraftSession } from '../../stores/sessionDraftStore';
import styles from './SheetFillResultCard.module.css';

export interface SheetFillResultCardProps {
  readonly result: SheetFillResultView;
  readonly readOnly?: boolean;
  readonly compact?: boolean;
  readonly allowBroadcast?: boolean;
  readonly onOpenBroadcast?: (payload: Omit<PendingImBroadcast, 'id'>) => void;
}

const UNMATCHED_KIND_LABELS: Record<SheetUnmatchedKind, string> = {
  key: '未匹配键',
  header: '未匹配表头',
  column: '未匹配列',
};

const ENGINE_LABELS: Record<SheetFillResultView['engine'], string> = {
  run_python: '脚本引擎 (run_python)',
  fill_table: '结构化填表 (fill_table)',
};

function formatElapsed(elapsedMs: number): string {
  return elapsedMs >= 1000 ? `${(elapsedMs / 1000).toFixed(2)} 秒` : `${elapsedMs} ms`;
}

function SheetFillHandoffActions({
  artifactId,
  jobId,
  filename,
  summaryText,
  allowBroadcast,
  onOpenBroadcast,
}: {
  readonly artifactId: string;
  readonly jobId: string | null;
  readonly filename: string;
  readonly summaryText: string | null;
  readonly allowBroadcast: boolean;
  readonly onOpenBroadcast?: (payload: Omit<PendingImBroadcast, 'id'>) => void;
}) {
  const navigate = useNavigate();
  const draftSession = useDraftSession();

  const buildSummaryMessage = () => (
    summaryText !== null
      ? `表格填写「${filename}」：${summaryText}`
      : `表格填写「${filename}」已生成副本。`
  );

  const toDispatch = () => {
    if (draftSession === null) return;
    const messageDraftId = randomUuid();
    if (!pendingDispatchMessage.save(draftSession, {
      id: messageDraftId,
      text: buildSummaryMessage(),
      artifactId,
    })) {
      return;
    }
    console.info('[work-dispatch]', { stage: 'message_draft_prepared', source: 'sheet_fill_result' });
    navigate(NEW_DISPATCH_HREF, { state: { messageDraftId } });
  };

  const toBroadcast = () => {
    const payload: Omit<PendingImBroadcast, 'id'> = {
      text: buildSummaryMessage(),
      artifacts: [{
        artifactId,
        filename,
        ...(jobId !== null ? { jobId } : {}),
      }],
      defaultSelectedArtifacts: true,
    };
    if (onOpenBroadcast !== undefined) {
      onOpenBroadcast(payload);
      return;
    }
    if (draftSession === null) return;
    const broadcastDraftId = randomUuid();
    if (!pendingImBroadcast.save(draftSession, { id: broadcastDraftId, ...payload })) {
      return;
    }
    navigate(imBroadcastHref(broadcastDraftId));
  };

  return (
    <>
      <Link
        className={styles.secondaryAction}
        to={prepareDeliveryHref(artifactId, jobId ?? undefined)}
      >
        准备送核
      </Link>
      <button
        className={styles.secondaryAction}
        disabled={draftSession === null}
        onClick={toDispatch}
        type="button"
      >
        <Icon name="todo" size={13} strokeWidth={1.9} />
        <span>转为交办</span>
      </button>
      {allowBroadcast ? (
        <button
          className={styles.secondaryAction}
          disabled={onOpenBroadcast === undefined && draftSession === null}
          onClick={toBroadcast}
          type="button"
        >
          <Icon name="users" size={13} strokeWidth={1.9} />
          <span>IM 群发</span>
        </button>
      ) : null}
    </>
  );
}

export function SheetFillResultCard({
  result,
  readOnly = false,
  compact = false,
  allowBroadcast = false,
  onOpenBroadcast,
}: SheetFillResultCardProps) {
  const isPublished = result.status === 'published' && result.artifactId !== null;
  const summaryText = result.summary !== null ? sheetFillResultSummaryText(result.summary) : null;
  const { details } = result;
  const detailsHeadline =
    `查看填表核验明细（映射 ${details.headerMapping.length} 项 · 常量 ${details.constants.length} 项 · 未匹配 ${details.unmatched.length} 项 · 抽样 ${details.sampleCells.length} 格）`;

  return (
    <section
      aria-label={`表格处理结果：${result.filename}`}
      className={`${styles.card} ${compact ? styles.compact : ''}`}
      data-status={result.status}
    >
      <header className={styles.header}>
        <span aria-hidden="true" className={styles.fileIcon}>
          <Icon name="file" size={15} strokeWidth={1.9} />
        </span>
        <h3 className={styles.filename} title={result.filename}>
          {result.filename}
        </h3>
        {result.workbookVersion !== null ? (
          <span className={`${styles.versionBadge} wb-num`}>{`第 ${result.workbookVersion} 版`}</span>
        ) : null}
        <span
          className={`wb-tag ${isPublished ? 'wb-tag-ok' : 'wb-tag-hot'} ${styles.statusTag}`}
        >
          {isPublished ? '已生成副本' : '未能生成'}
        </span>
      </header>

      {isPublished && result.artifactId !== null ? (
        <div className={styles.actions}>
          <a
            className={`wb-btn wb-btn-primary wb-btn-sm ${styles.downloadBtn}`}
            download
            href={attachmentDownloadUrl(result.artifactId)}
          >
            <Icon name="download" size={14} strokeWidth={2} />
            <span>下载 Excel</span>
          </a>
          {!readOnly && !compact ? (
            <SheetFillHandoffActions
              allowBroadcast={allowBroadcast}
              artifactId={result.artifactId}
              filename={result.filename}
              jobId={result.jobId}
              onOpenBroadcast={onOpenBroadcast}
              summaryText={summaryText}
            />
          ) : null}
        </div>
      ) : null}

      {summaryText !== null ? (
        <p className={`${styles.summary} wb-num`}>{summaryText}</p>
      ) : null}

      {result.sourcesUsed.length > 0 ? (
        <div className={styles.block}>
          <span className={styles.blockLabel}>数据来源</span>
          <ul className={styles.sourceList}>
            {result.sourcesUsed.map((source) => (
              <li className={styles.sourceItem} key={`${source.datasetId}-${source.label}`}>
                <span className={styles.sourceName}>{source.label}</span>
                <span className={`${styles.sourceMeta} wb-num`}>{source.datasetId}</span>
                {source.rowCount !== null ? (
                  <span className={`${styles.sourceMeta} wb-num`}>{`${source.rowCount} 条`}</span>
                ) : null}
                {source.truncated ? (
                  <span className={styles.truncatedTag}>结果已截断</span>
                ) : null}
                {source.observedAt !== null ? (
                  <span className={`${styles.sourceMeta} wb-num`}>{`时点 ${source.observedAt}`}</span>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {result.notes.length > 0 ? (
        <div className={styles.block}>
          <span className={styles.blockLabel}>口径说明</span>
          <ul className={styles.noteList}>
            {result.notes.map((note, idx) => (
              <li className={styles.noteItem} key={`${idx}-${note.title}`}>
                <strong className={styles.noteTitle}>{note.title}：</strong>
                <span>{note.text}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {result.sampleCalibration !== null ? (
        <div
          className={styles.calibration}
          data-matched={result.sampleCalibration.matched ? 'true' : 'false'}
        >
          <div className={styles.calibrationHead}>
            <span className={styles.calibrationTitle}>
              {`示例行校准 · ${result.sampleCalibration.sheet}（${result.sampleCalibration.keyLabel}）`}
            </span>
            <span
              className={`wb-tag ${result.sampleCalibration.matched ? 'wb-tag-ok' : 'wb-tag-warn'}`}
            >
              {result.sampleCalibration.matched ? '校准一致' : '存在差异'}
            </span>
          </div>
          <p className={styles.calibrationSummary}>{result.sampleCalibration.summary}</p>
        </div>
      ) : null}

      {result.warnings.length > 0 ? (
        <ul aria-label="填表提醒" className={styles.warningList}>
          {result.warnings.map((warning, idx) => (
            <li className={styles.warningItem} key={`${idx}-${warning.code}`}>
              <span aria-hidden="true" className={styles.warningIcon}>
                <Icon name="alert" size={14} strokeWidth={2} />
              </span>
              <span>{warning.message}</span>
            </li>
          ))}
        </ul>
      ) : null}

      {result.status === 'failed' ? (
        <Alert
          description={result.error?.retryable ? '可补充表头、填写规则或调整范围后重试。' : undefined}
          showIcon
          title={sheetFillResultErrorMessage(result.error?.code ?? null, result.error?.message)}
          type="error"
        />
      ) : null}

      <details className={styles.details}>
        <summary className={styles.detailsSummary}>{detailsHeadline}</summary>
        <div className={styles.detailsBody}>
          <div className={`${styles.metaRow} wb-num`}>
            <span>{`执行引擎：${ENGINE_LABELS[result.engine]}`}</span>
            <span>{`尝试次数：${details.attempts} 次`}</span>
            {details.elapsedMs !== null ? (
              <span>{`耗时：${formatElapsed(details.elapsedMs)}`}</span>
            ) : null}
          </div>

          {details.headerMapping.length > 0 ? (
            <div className={styles.detailGroup}>
              <h4 className={styles.detailTitle}>列映射</h4>
              <ul className={styles.detailList}>
                {details.headerMapping.map((item, idx) => (
                  <li key={`${idx}-${item.sheet}-${item.column}`}>
                    <span className={styles.mono}>{`${item.sheet}!${item.column}`}</span>
                    <span>{`「${item.header || '无表头'}」 ← ${item.sourceName}`}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {details.constants.length > 0 ? (
            <div className={styles.detailGroup}>
              <h4 className={styles.detailTitle}>声明常量</h4>
              <ul className={styles.detailList}>
                {details.constants.map((item, idx) => (
                  <li key={`${idx}-${item.sheet}-${item.cell}`}>
                    <span className={styles.mono}>{`${item.sheet}!${item.cell}`}</span>
                    <span>{`写入「${item.valuePreview}」（${item.reason}）`}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {details.unmatched.length > 0 ? (
            <div className={styles.detailGroup}>
              <h4 className={styles.detailTitle}>未匹配项</h4>
              <ul className={styles.detailList}>
                {details.unmatched.map((item, idx) => (
                  <li key={`${idx}-${item.sheet}-${item.kind}-${item.label}`}>
                    <span className={styles.mono}>{item.sheet}</span>
                    <span>{`${UNMATCHED_KIND_LABELS[item.kind]}「${item.label}」：${item.reason}`}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {details.sampleCells.length > 0 ? (
            <div className={styles.detailGroup}>
              <h4 className={styles.detailTitle}>单元格抽样比对</h4>
              <ul className={styles.detailList}>
                {details.sampleCells.map((item, idx) => (
                  <li key={`${idx}-${item.sheet}-${item.cell}`}>
                    <span className={styles.mono}>{`${item.sheet}!${item.cell}`}</span>
                    <span>{`${item.before || '（空）'} → ${item.after || '（空）'}`}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      </details>
    </section>
  );
}
