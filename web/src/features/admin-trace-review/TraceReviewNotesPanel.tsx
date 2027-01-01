import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Input, Spin } from 'antd';
import { addTraceReviewNote, listTraceReviewNotes } from '../../api/adminTaskEvidence';
import { ApiError } from '../../api/mutator';
import { Icon } from '../../shared/ui/Icon';
import { useAuthStore } from '../../stores/authStore';
import {
  describeTraceReviewError,
  formatReviewDateTime,
  shortReviewId,
} from './traceReviewUtils';
import styles from './TraceReview.module.css';

const { TextArea } = Input;

interface TraceReviewNotesPanelProps {
  runId: string;
  onForbidden?: (error: ApiError) => void;
}

export function TraceReviewNotesPanel({ runId, onForbidden }: TraceReviewNotesPanelProps) {
  const generation = useAuthStore((state) => state.generation);
  const queryClient = useQueryClient();
  const trimmedRunId = runId.trim();

  const [draftNote, setDraftNote] = useState('');
  const [localError, setLocalError] = useState<string | null>(null);
  const [submitSuccess, setSubmitSuccess] = useState(false);

  const currentRunIdRef = useRef(trimmedRunId);
  currentRunIdRef.current = trimmedRunId;

  const notesQueryKey = ['admin', 'trace-review', generation, 'notes', trimmedRunId] as const;

  const notesQuery = useQuery({
    queryKey: notesQueryKey,
    queryFn: ({ signal }) => listTraceReviewNotes(trimmedRunId, signal),
    enabled: trimmedRunId.length > 0,
    refetchOnWindowFocus: false,
    retry: false,
  });

  useEffect(() => {
    if (notesQuery.error instanceof ApiError && notesQuery.error.status === 403) {
      onForbidden?.(notesQuery.error);
    }
  }, [notesQuery.error, onForbidden]);

  const addMutation = useMutation({
    mutationFn: ({ targetRunId, note }: { targetRunId: string; note: string }) =>
      addTraceReviewNote(targetRunId, note),
    onSuccess: async (_, variables) => {
      await queryClient.invalidateQueries({
        queryKey: ['admin', 'trace-review', generation, 'notes', variables.targetRunId],
      });
      if (currentRunIdRef.current === variables.targetRunId) {
        setDraftNote('');
        setLocalError(null);
        setSubmitSuccess(true);
      }
    },
    onError: (_, variables) => {
      if (currentRunIdRef.current === variables.targetRunId) {
        setSubmitSuccess(false);
      }
    },
  });

  // 切换 run_id 时立即隔离并重置本地批注草稿与提交反馈，防止将 A 的批注误提交给 B
  const resetAddMutation = addMutation.reset;
  useEffect(() => {
    setDraftNote('');
    setLocalError(null);
    setSubmitSuccess(false);
    resetAddMutation();
  }, [resetAddMutation, trimmedRunId]);

  if (!trimmedRunId) {
    return (
      <div className={styles.emptyInline}>
        请先选择或输入一个运行编号（run_id）以查看或追加人工复查批注。
      </div>
    );
  }

  const listErrorInfo = notesQuery.error
    ? describeTraceReviewError(notesQuery.error, 'notes')
    : null;
  const isAddErrorForCurrentRun =
    addMutation.error !== null && addMutation.variables?.targetRunId === trimmedRunId;
  const addErrorInfo = isAddErrorForCurrentRun
    ? describeTraceReviewError(addMutation.error, 'note_add')
    : null;
  const isPendingForCurrentRun =
    addMutation.isPending && addMutation.variables?.targetRunId === trimmedRunId;
  const notes = notesQuery.data ?? [];

  const handleAppend = () => {
    const cleaned = draftNote.trim();
    if (!cleaned) {
      setLocalError('批注内容不能为空。');
      return;
    }
    if (cleaned.length > 2000) {
      setLocalError('单条批注不能超过 2000 个字符。');
      return;
    }
    setLocalError(null);
    setSubmitSuccess(false);
    addMutation.mutate({ targetRunId: trimmedRunId, note: cleaned });
  };

  return (
    <section aria-label="追加式人工复查批注" className={styles.subCard}>
      <div className={styles.traceEventHead}>
        <div className={styles.sectionTitleGroup}>
          <h4 className={styles.sectionTitle}>人工复查批注（追加式）</h4>
          <span className={`${styles.countPill} wb-num`}>{notes.length} 条</span>
        </div>
        <Button
          icon={<Icon name="retry" size={13} />}
          loading={notesQuery.isFetching}
          onClick={() => void notesQuery.refetch()}
          size="small"
        >
          刷新批注
        </Button>
      </div>

      {notesQuery.isLoading ? (
        <div className={styles.loadingInline} role="status">
          <Spin size="small" />
          <span>正在加载复查批注…</span>
        </div>
      ) : listErrorInfo ? (
        <Alert
          description={
            <div className={styles.errorBox}>
              <span>{listErrorInfo.summary}</span>
              <code className={styles.errorCodeLine}>{listErrorInfo.raw}</code>
            </div>
          }
          showIcon
          title="批注列表读取失败"
          type="error"
        />
      ) : notes.length === 0 ? (
        <div className={styles.emptyInline}>
          运行 {shortReviewId(trimmedRunId, 16)} 暂无人工复查批注。
        </div>
      ) : (
        <ol className={styles.noteList}>
          {notes.map((item, idx) => (
            <li className={styles.noteItem} key={item.note_id}>
              <div className={styles.noteHead}>
                <div className={styles.inlineGroup}>
                  <span className="wb-num">#{idx + 1}</span>
                  <strong>{item.author}</strong>
                  <span className={styles.codeChip} title={item.note_id}>
                    {shortReviewId(item.note_id, 10)}
                  </span>
                </div>
                <time className="wb-num">{formatReviewDateTime(item.created_at)}</time>
              </div>
              <p className={styles.noteText}>{item.note}</p>
            </li>
          ))}
        </ol>
      )}

      <div className={styles.noteForm}>
        <label className={styles.fieldLabel} htmlFor={`trace-note-input-${trimmedRunId}`}>
          追加新批注（仅追加、不可覆盖或删除，严禁录入密码/令牌等敏感信息）
        </label>
        <TextArea
          id={`trace-note-input-${trimmedRunId}`}
          maxLength={2000}
          onChange={(event) => {
            setDraftNote(event.target.value);
            if (localError) setLocalError(null);
            if (submitSuccess) setSubmitSuccess(false);
          }}
          placeholder="记录本次运行的核对结论、差异说明或后续排查动作…"
          rows={3}
          showCount
          value={draftNote}
        />

        {localError ? <Alert showIcon title={localError} type="warning" /> : null}

        {addErrorInfo ? (
          <Alert
            description={
              <div className={styles.errorBox}>
                <span>{addErrorInfo.summary}</span>
                <code className={styles.errorCodeLine}>{addErrorInfo.raw}</code>
              </div>
            }
            showIcon
            title="追加批注失败"
            type="error"
          />
        ) : null}

        {submitSuccess ? (
          <Alert showIcon title="已成功追加复查批注。" type="success" />
        ) : null}

        <div className={styles.noteFormFoot}>
          <span className={styles.mutedText}>目标运行：{trimmedRunId}</span>
          <Button
            disabled={!draftNote.trim()}
            loading={isPendingForCurrentRun}
            onClick={handleAppend}
            type="primary"
          >
            追加批注
          </Button>
        </div>
      </div>
    </section>
  );
}
