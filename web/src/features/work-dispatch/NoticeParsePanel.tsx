import { optionKey, trimDispatchText } from './dispatchApi';
import type {
  DispatchOption,
  ParseDispatchNoticeResponse,
  ParsedFieldKey,
} from './dispatchApi';
import type { DispatchKind } from './dispatchDraft';
import { Icon } from '../../shared/ui/Icon';
import styles from './WorkDispatchPage.module.css';

export interface ParsePendingConflicts {
  title?: string;
  kind?: DispatchKind;
  requirement?: string;
  receipt?: string;
  dueAt?: {
    instantUtc: string;
    beijingDisplay: string | null;
  };
  targets?: DispatchOption[];
}

export interface NoticeParsePanelProps {
  sourceText: string;
  locked: boolean;
  parsing: boolean;
  parseError: string | null;
  parseResult: ParseDispatchNoticeResponse | null;
  appliedFields: readonly string[];
  pendingConflicts: ParsePendingConflicts | null;
  parseCandidatesStale: boolean;
  targetsSkippedDueToStale: boolean;
  mergeTargetNotice: string | null;
  selectedCount: number;
  isSelected: (option: DispatchOption) => boolean;
  onSourceChange: (value: string) => void;
  onParse: () => void;
  onCancel: () => void;
  onClearSource: () => void;
  onKeepExisting: () => void;
  onOverwriteFields: () => void;
  onMergeTargets: () => void;
  onReplaceTargets: () => void;
  onApplyQuickDue: (instantUtc: string) => void;
  onPickCandidate: (option: DispatchOption) => void;
  onSearchDirectory: (targetKind: 'department' | 'user', mention: string) => void;
}

const UNRECOGNIZED_FIELD_LABELS: Record<ParsedFieldKey, string> = {
  title: '标题',
  kind: '类型',
  requirement: '办理要求',
  receipt_requirement: '回执要求',
  due_at: '截止时间',
  targets: '交办对象',
};

function formatBeijingReference(raw: string): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(Date.parse(raw));
  const get = (type: string) => parts.find((part) => part.type === type)?.value ?? '';
  return `${get('year')}-${get('month')}-${get('day')} ${get('hour')}:${get('minute')}`;
}

function quickDueOptions(
  result: ParseDispatchNoticeResponse,
): Array<{ label: string; instantUtc: string }> {
  if (result.due.status !== 'date_only' || !result.due.resolved_date) return [];
  const cutoffMs = Math.max(Date.parse(result.reference_time_beijing), Date.now());
  const choices: Array<{ label: string; instantUtc: string }> = [];
  for (const hhmm of ['17:00', '18:00'] as const) {
    const ms = Date.parse(`${result.due.resolved_date}T${hhmm}:00+08:00`);
    if (ms > cutoffMs) {
      choices.push({
        label: `填入当日 ${hhmm}（北京时间）`,
        instantUtc: new Date(ms).toISOString().replace('.000Z', 'Z'),
      });
    }
  }
  return choices;
}

function duplicateDepartmentNames(candidates: readonly DispatchOption[]): Set<string> {
  const counts = new Map<string, number>();
  for (const option of candidates) {
    if (option.kind !== 'department') continue;
    counts.set(option.department_display_name, (counts.get(option.department_display_name) ?? 0) + 1);
  }
  return new Set(Array.from(counts.entries()).filter(([, n]) => n > 1).map(([name]) => name));
}

function candidateShortLabel(option: DispatchOption, duplicateDepts: ReadonlySet<string>): string {
  if (option.kind === 'user') return `${option.display_name}（${option.department_display_name}）`;
  return duplicateDepts.has(option.department_display_name)
    ? `${option.department_display_name}（目录编号 ${option.department_id}）`
    : option.department_display_name;
}

function candidateFullLabel(option: DispatchOption, duplicateDepts: ReadonlySet<string>): string {
  if (option.kind === 'user') {
    return `${option.display_name}（${option.department_display_name}，目录编号 ${option.directory_user_id}）`;
  }
  return duplicateDepts.has(option.department_display_name)
    ? `${option.department_display_name}（目录编号 ${option.department_id}）`
    : option.department_display_name;
}

function formatIssueMessage(mention: string, message: string): string {
  const trimmed = mention.trim();
  return trimmed && !message.includes(trimmed) ? `「${trimmed}」：${message}` : message;
}

function conflictFieldLabels(conflicts: ParsePendingConflicts): string[] {
  const labels: string[] = [];
  if (conflicts.title !== undefined) labels.push('标题');
  if (conflicts.kind !== undefined) labels.push('类型');
  if (conflicts.requirement !== undefined) labels.push('办理要求');
  if (conflicts.receipt !== undefined) labels.push('回执要求');
  if (conflicts.dueAt !== undefined) labels.push('截止时间');
  if (conflicts.targets !== undefined && conflicts.targets.length > 0) labels.push('交办对象');
  return labels;
}

function dueFallbackMessage(status: ParseDispatchNoticeResponse['due']['status']): string {
  switch (status) {
    case 'past':
      return '识别到的截止时间已早于当前时间，未自动回填，请手工确认。';
    case 'ambiguous':
      return '原文中的截止时间存在歧义，未自动回填，请手工确认。';
    case 'contradictory':
      return '原文中存在多个冲突的截止时间，未自动回填，请手工确认。';
    case 'date_only':
      return '仅识别到截止日期，请补充具体时刻。';
    default:
      return '';
  }
}

export default function NoticeParsePanel({
  sourceText,
  locked,
  parsing,
  parseError,
  parseResult,
  appliedFields,
  pendingConflicts,
  parseCandidatesStale,
  targetsSkippedDueToStale,
  mergeTargetNotice,
  selectedCount,
  isSelected,
  onSourceChange,
  onParse,
  onCancel,
  onClearSource,
  onKeepExisting,
  onOverwriteFields,
  onMergeTargets,
  onReplaceTargets,
  onApplyQuickDue,
  onPickCandidate,
  onSearchDirectory,
}: NoticeParsePanelProps) {
  const trimmedSource = trimDispatchText(sourceText);
  const emptySource = trimmedSource.length === 0;
  const overLength = Array.from(trimmedSource).length > 10000;
  const hasFeedback = parseError !== null || parseResult !== null || mergeTargetNotice !== null;

  const conflictLabels = pendingConflicts ? conflictFieldLabels(pendingConflicts) : [];
  const hasFieldConflicts = pendingConflicts !== null && (
    pendingConflicts.title !== undefined
    || pendingConflicts.kind !== undefined
    || pendingConflicts.requirement !== undefined
    || pendingConflicts.receipt !== undefined
    || pendingConflicts.dueAt !== undefined
  );
  const hasTargetConflict = Boolean(pendingConflicts?.targets && pendingConflicts.targets.length > 0);
  const quickDues = parseResult ? quickDueOptions(parseResult) : [];

  return (
    <section aria-label="智能解析通知" className={styles.parsePanel}>
      <div className={styles.parseHead}>
        <span className={styles.parseTitle}>
          <Icon name="spark" size={16} />
          智能解析通知
        </span>
        <span className={styles.parseBadge}>仅生成草稿，不会自动发布</span>
      </div>

      <div data-focus-ring="host">
        <textarea
          aria-label="通知原文"
          className={styles.box}
          disabled={locked}
          id="dispatch-notice-source"
          onChange={(event) => onSourceChange(event.target.value)}
          placeholder="粘贴通知原文、会议纪要或安排说明，自动提取标题、类型、交办对象、截止时间与要求"
          rows={3}
          value={sourceText}
        />
      </div>

      {overLength ? (
        <p className={styles.parseWarn} role="status">通知原文超过 10000 字上限，请精简后再解析。</p>
      ) : null}

      <div className={styles.parseActions}>
        <button
          className={`wb-btn wb-btn-sm ${styles.parseTrigger}`}
          disabled={locked || parsing || emptySource || overLength}
          onClick={onParse}
          type="button"
        >
          <Icon name="spark" size={15} />
          {parsing ? '正在解析…' : 'AI 智能解析'}
        </button>
        {parsing ? (
          <button
            className="wb-btn wb-btn-quiet wb-btn-sm"
            disabled={locked}
            onClick={onCancel}
            type="button"
          >
            取消
          </button>
        ) : null}
        {!parsing && sourceText.length > 0 ? (
          <button
            className="wb-btn wb-btn-quiet wb-btn-sm"
            disabled={locked}
            onClick={onClearSource}
            type="button"
          >
            清空原文
          </button>
        ) : null}
      </div>

      {hasFeedback ? (
        <div className={styles.parseFeedback}>
          {parseError !== null ? (
            <p className={styles.parseError} role="alert">{parseError}</p>
          ) : null}

          {mergeTargetNotice !== null ? (
            <p className={styles.parseWarn} role="status">{mergeTargetNotice}</p>
          ) : null}

          {parseResult !== null ? (
            <>
              <div className={styles.parseMeta}>
                <span>参考北京时间：{formatBeijingReference(parseResult.reference_time_beijing)}</span>
                <span>
                  {appliedFields.length > 0
                    ? `已回填：${appliedFields.join('、')}`
                    : pendingConflicts !== null
                      ? '解析结果与当前表单存在差异，请下方确认'
                      : '本次未改动下方已有内容'}
                </span>
              </div>

              {pendingConflicts !== null && conflictLabels.length > 0 ? (
                <div className={styles.parseConflict} role="region" aria-label="解析冲突确认">
                  <p className={styles.parseConflictText}>
                    以下字段已有内容或已手动修改，未自动覆盖：{conflictLabels.join('、')}。
                  </p>
                  <div className={styles.parseConflictActions}>
                    {hasFieldConflicts || (hasTargetConflict && selectedCount === 0) ? (
                      <button
                        className="wb-btn wb-btn-sm"
                        disabled={locked || (!hasFieldConflicts && parseCandidatesStale)}
                        onClick={onOverwriteFields}
                        type="button"
                      >
                        采用解析结果覆盖
                      </button>
                    ) : null}
                    {hasTargetConflict && selectedCount > 0 ? (
                      <>
                        <button
                          className="wb-btn wb-btn-sm"
                          disabled={locked || parseCandidatesStale}
                          onClick={onMergeTargets}
                          type="button"
                        >
                          合并加入对象
                        </button>
                        <button
                          className="wb-btn wb-btn-sm"
                          disabled={locked || parseCandidatesStale}
                          onClick={onReplaceTargets}
                          type="button"
                        >
                          替换为解析对象
                        </button>
                      </>
                    ) : null}
                    <button
                      className="wb-btn wb-btn-quiet wb-btn-sm"
                      disabled={locked}
                      onClick={onKeepExisting}
                      type="button"
                    >
                      保留已有内容
                    </button>
                  </div>
                </div>
              ) : null}

              {parseResult.due.status === 'resolved' ? (
                <p className={styles.parseInfo}>
                  截止时间已识别：{parseResult.due.beijing_display ?? parseResult.due.due_at}（北京时间）
                  {parseResult.due.message ? `。${parseResult.due.message}` : ''}
                </p>
              ) : null}

              {parseResult.due.status === 'date_only' ? (
                <div className={styles.parseDueBox}>
                  <p className={styles.parseWarn}>
                    {parseResult.due.message || dueFallbackMessage('date_only')}
                  </p>
                  {quickDues.length > 0 ? (
                    <div className={styles.parseQuickRow}>
                      {quickDues.map((choice) => (
                        <button
                          className="wb-btn wb-btn-sm"
                          disabled={locked}
                          key={choice.instantUtc}
                          onClick={() => onApplyQuickDue(choice.instantUtc)}
                          type="button"
                        >
                          {choice.label}
                        </button>
                      ))}
                    </div>
                  ) : null}
                </div>
              ) : null}

              {parseResult.due.status === 'past'
                || parseResult.due.status === 'ambiguous'
                || parseResult.due.status === 'contradictory' ? (
                <p className={styles.parseWarn}>
                  {parseResult.due.message || dueFallbackMessage(parseResult.due.status)}
                </p>
              ) : null}

              {targetsSkippedDueToStale ? (
                <p className={styles.parseWarn}>
                  目录已更新，本次解析对象已跳过，请从下方最新目录选择
                </p>
              ) : null}

              {parseResult.targets.reporting_destinations.length > 0 ? (
                <p className={styles.parseHint}>
                  原文提及报送去向：{parseResult.targets.reporting_destinations.join('、')}
                </p>
              ) : null}

              {parseResult.targets.excluded_destinations.length > 0 ? (
                <p className={styles.parseHint}>
                  已自动排除以下报送/抄送去向，未加入交办对象：{parseResult.targets.excluded_destinations.join('、')}
                </p>
              ) : null}

              {parseResult.targets.unselectable_department_count > 0 ? (
                <p className={styles.parseHint}>
                  另有 {parseResult.targets.unselectable_department_count} 个部门暂不满足交办条件（如无负责人且成员不足 2 人，或负责人归属不唯一），未自动选入。
                </p>
              ) : null}

              {parseResult.targets.scope === 'all_departments' && parseResult.targets.truncated ? (
                <p className={styles.parseWarn}>
                  可选部门超过 100 个上限（共 {parseResult.targets.total_selectable_department_count} 个），已按顺序保留前 100 个。
                </p>
              ) : null}

              {parseResult.targets.issues.length > 0 ? (
                <ul className={styles.parseIssues}>
                  {parseResult.targets.issues.map((issue, index) => {
                    const issueText = formatIssueMessage(issue.mention, issue.message);
                    const duplicateDepts = issue.status === 'ambiguous'
                      ? duplicateDepartmentNames(issue.candidates)
                      : new Set<string>();
                    return (
                    <li
                      className={styles.parseIssue}
                      key={`${issue.status}:${issue.target_kind}:${issue.mention}:${index}`}
                    >
                      {issue.status === 'ambiguous' ? (
                        <div className={styles.parseIssueBlock}>
                          <p className={styles.parseIssueText}>{issueText}</p>
                          {parseCandidatesStale ? (
                            <p className={styles.parseHint}>
                              目录已更新，以下候选已失效，请重新解析或在下方目录选择。
                            </p>
                          ) : null}
                          {issue.candidates.length > 0 ? (
                            <div className={styles.parseCandidates}>
                              {issue.candidates.map((candidate) => {
                                const picked = isSelected(candidate);
                                const disabled = locked
                                  || parseCandidatesStale
                                  || picked
                                  || selectedCount >= 100;
                                return (
                                  <button
                                    className={styles.chip}
                                    data-on={picked ? 'true' : 'false'}
                                    disabled={disabled}
                                    key={optionKey(candidate)}
                                    onClick={() => onPickCandidate(candidate)}
                                    title={candidateFullLabel(candidate, duplicateDepts)}
                                    type="button"
                                  >
                                    {candidateShortLabel(candidate, duplicateDepts)}
                                    {picked ? '（已选）' : ''}
                                  </button>
                                );
                              })}
                            </div>
                          ) : null}
                        </div>
                      ) : issue.status === 'unmatched' ? (
                        <div className={styles.parseIssueRow}>
                          <span className={styles.parseIssueText}>{issueText}</span>
                          <button
                            className="wb-btn wb-btn-quiet wb-btn-sm"
                            disabled={locked}
                            onClick={() => onSearchDirectory(issue.target_kind, issue.mention)}
                            type="button"
                          >
                            在目录中搜索
                          </button>
                        </div>
                      ) : (
                        <p className={styles.parseIssueText}>{issueText}</p>
                      )}
                    </li>
                    );
                  })}
                </ul>
              ) : null}

              {parseResult.unrecognized_fields.length > 0 ? (
                <p className={styles.parseHint}>
                  未从原文识别，请按需补充：
                  {parseResult.unrecognized_fields
                    .map((field) => UNRECOGNIZED_FIELD_LABELS[field])
                    .join('、')}
                </p>
              ) : null}

              {parseResult.warnings.length > 0 ? (
                <ul className={styles.parseWarnings}>
                  {parseResult.warnings.map((warning, index) => (
                    <li key={`${index}:${warning}`}>{warning}</li>
                  ))}
                </ul>
              ) : null}
            </>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
