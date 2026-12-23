import { attachmentDownloadUrl } from '../../api/chatUpload';
import { Icon } from '../../shared/ui/Icon';
import type { SessionWorkbookBarItem } from './useSessionWorkbook';
import styles from './ChatWorkbookBar.module.css';

export interface ChatWorkbookBarProps {
  readonly workbook: SessionWorkbookBarItem;
  readonly busy: boolean;
  readonly removing: boolean;
  readonly removeError?: string | null;
  readonly onRemove: () => void;
}

export function ChatWorkbookBar({
  workbook,
  busy,
  removing,
  removeError = null,
  onRemove,
}: ChatWorkbookBarProps) {
  return (
    <div aria-label="当前工作簿" className={styles.wrap} role="region">
      <div className={styles.bar}>
        <span aria-hidden="true" className={styles.icon}>
          <Icon name="file" size={14} strokeWidth={1.9} />
        </span>
        <span className={styles.prefix}>当前表格</span>
        <span aria-hidden="true" className={styles.dot}>·</span>
        <span className={styles.filename} title={workbook.filename}>
          {workbook.filename}
        </span>
        <span aria-hidden="true" className={styles.dot}>·</span>
        <span className={`${styles.version} wb-num`}>{`第 ${workbook.version} 版`}</span>
        <div className={styles.actions}>
          <a
            aria-label={`下载 ${workbook.filename}`}
            className={styles.downloadLink}
            download
            href={attachmentDownloadUrl(workbook.artifact_id)}
          >
            <Icon name="download" size={13} strokeWidth={2} />
            <span>下载</span>
          </a>
          <button
            aria-label="移除当前表格"
            className={styles.removeBtn}
            disabled={busy || removing}
            onClick={onRemove}
            type="button"
          >
            {removing ? '移除中…' : '移除'}
          </button>
        </div>
      </div>
      {removeError !== null ? (
        <p className={styles.error} role="alert">{removeError}</p>
      ) : null}
    </div>
  );
}
