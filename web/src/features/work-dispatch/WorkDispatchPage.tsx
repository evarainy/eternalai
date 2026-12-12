import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent, ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Modal } from 'antd';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { ApiError } from '../../api/mutator';
import { useReauthForm } from '../../app/reauthRestore';
import { NEW_DISPATCH_HREF, pendingDispatchMessage } from '../../stores/messageDispatchHandoff';
import { isCurrentDraftSession, useDraftSession } from '../../stores/sessionDraftStore';
import type { DraftSessionToken } from '../../stores/sessionDraftStore';
import { readOptions, postDispatch, importArtifactAttachment, parseDispatchNotice, validReceipt, optionKey, targetOf, trimDispatchText } from './dispatchApi';
import type { DispatchOption, DispatchOptionsResponse, DispatchRequest, OptionScope, ParseDispatchNoticeResponse } from './dispatchApi';
import { accessLost, dispatchFailure, logDispatchFailure, parseFailure } from './dispatchErrors';
import { browserZone, localTime, timeChoices } from './dispatchTime';
import { DISPATCH_KINDS, EMPTY_DRAFT, REMINDER_CHOICES,
  loadDraft, readSavedDraft, saveDraft, clearDraft, draftFromMessage, otherSavedDraft, parseDraft } from './dispatchDraft';
import type { DispatchDraft } from './dispatchDraft';
import AttachmentsPanel from './AttachmentsPanel';
import type { AttachmentView } from './AttachmentsPanel';
import NoticeParsePanel from './NoticeParsePanel';
import type { ParsePendingConflicts } from './NoticeParsePanel';
import { PageFrame } from '../../shared/ui/PageFrame';
import { randomUuid } from '../../shared/lib/randomUuid';
import { DispatchStatus } from './DispatchStatus';
import styles from './WorkDispatchPage.module.css';
import { Icon } from '../../shared/ui/Icon';

type Selected = { option: DispatchOption; confirmed: boolean };
type Submission = { body: DispatchRequest; key: string; uncertain: boolean };
type ProtectedField = 'title' | 'kind' | 'requirement' | 'receipt' | 'dueAt' | 'targets';
const ALL_PROTECTED_FIELDS: readonly ProtectedField[] = ['title', 'kind', 'requirement', 'receipt', 'dueAt', 'targets'];
type ArtifactImportState =
  | { status: 'importing'; artifactId: string; key: string }
  | { status: 'failed'; artifactId: string; key: string; error: string; retryable: boolean };

function artifactImportFailure(error: unknown): { text: string; retryable: boolean } {
  if (error instanceof ApiError) {
    switch (error.code) {
      case 'file_artifact_not_found':
        return { text: '附件导入失败：未找到该导出文件或无权引用，可手动添加附件。', retryable: false };
      case 'file_artifact_expired':
        return { text: '附件导入失败：该导出文件已过期或不可用，请重新导出或手动添加附件。', retryable: false };
      case 'work_object_attachment_too_large':
        return { text: '附件导入失败：单文件超过 20 MiB 限制。', retryable: false };
      case 'work_object_attachment_invalid':
        return { text: '附件导入失败：文件名、类型或实际格式不符合要求。', retryable: false };
      case 'idempotency_key_reused':
        return { text: '附件导入标识冲突，请手动添加附件，或返回导出卡片重新转为交办。', retryable: false };
      case 'file_artifact_unavailable':
        return { text: '文件服务暂未启用，请稍后重试或手动添加附件。', retryable: true };
      default:
        if (error.status === 403) {
          return { text: '当前身份暂不能导入该附件，请核对权限或刷新后重试。', retryable: false };
        }
        if (error.status === 404) {
          return { text: '附件导入失败：未找到该导出文件或无权引用，可手动添加附件。', retryable: false };
        }
        if (error.status === 410) {
          return { text: '附件导入失败：该导出文件已过期或不可用，请重新导出或手动添加附件。', retryable: false };
        }
        if (error.status === 409 || error.status === 413 || error.status === 422) {
          return { text: '附件导入未通过核验，可手动添加附件。', retryable: false };
        }
    }
  }
  return { text: '附件导入未确认成功，请重试导入或手动添加附件。', retryable: true };
}
const labelOf = (option: DispatchOption) => option.kind === 'user'
  ? `${option.display_name}（${option.department_display_name}，目录编号 ${option.directory_user_id}）` : option.department_display_name;
/** 已选对象在标签上只写名字；完整的目录信息在悬停提示里。 */
const shortLabelOf = (option: DispatchOption) => option.kind === 'user' ? option.display_name : option.department_display_name;

/** 单选标签组：方向键在组内切换并跟着移焦点，Tab 只停在当前选中的那一枚上。 */
function ChoiceChips<T extends string>({ disabled, label, labelledBy, onChange, options, value }: {
  disabled: boolean; label?: string; labelledBy?: string; onChange: (value: T) => void;
  options: readonly { value: T; text: string }[]; value: T;
}) {
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = event.key === 'ArrowRight' || event.key === 'ArrowDown' ? 1
      : event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 0;
    if (step === 0 || disabled) return;
    event.preventDefault();
    const index = (options.findIndex((option) => option.value === value) + step + options.length) % options.length;
    onChange(options[index]!.value);
    (event.currentTarget.children[index] as HTMLElement | undefined)?.focus();
  };
  return <div aria-label={label} aria-labelledby={labelledBy} className={styles.chips} onKeyDown={onKeyDown} role="radiogroup">
    {options.map((option) => <button aria-checked={option.value === value} className={styles.chip} disabled={disabled}
      key={option.value} onClick={() => onChange(option.value)} role="radio" tabIndex={option.value === value ? 0 : -1}
      type="button">{option.text}</button>)}
  </div>;
}

const KIND_OPTIONS = DISPATCH_KINDS.map((value) => ({ value, text: value }));
const DISPATCH_MODE_LABELS = { independent: '各自独立办理', collaborative: '主协办协作' } as const;
const COMPLETION_MODE_LABELS = { submit_completes: '提交即完成', confirm_required: '派发人确认后完成' } as const;
const DISPATCH_MODE_OPTIONS = (['independent', 'collaborative'] as const).map((value) => ({ value, text: DISPATCH_MODE_LABELS[value] }));
const COMPLETION_MODE_OPTIONS = (['submit_completes', 'confirm_required'] as const).map((value) => ({ value, text: COMPLETION_MODE_LABELS[value] }));

const STATUS_HREF = '/work-dispatch';
const SEARCH_DEBOUNCE_MS = 250;

function draftInZone(draft: DispatchDraft, zone: string): DispatchDraft {
  return draft.dueInstant ? { ...draft, dueAt: localTime(draft.dueInstant, zone) } : draft;
}

function resolveInitialDraft(
  token: DraftSessionToken,
  zone: string,
  initialRequest: DispatchRequest | undefined,
  series: boolean,
  messageDraftId: string | undefined,
): { draft: DispatchDraft; protectedFields: ReadonlySet<ProtectedField>; handoffPristine: boolean } {
  if (initialRequest) {
    return {
      draft: {
        ...EMPTY_DRAFT,
        kind: initialRequest.kind,
        title: initialRequest.title,
        requirement: initialRequest.requirement,
        receipt: initialRequest.receipt_requirement,
        dispatchMode: initialRequest.dispatch_mode,
        completionMode: initialRequest.completion_mode,
        dueAt: initialRequest.due_at ? localTime(initialRequest.due_at, zone) : '',
        dueInstant: initialRequest.due_at ?? undefined,
        reminders: initialRequest.reminder_choices ?? [],
      },
      protectedFields: new Set(ALL_PROTECTED_FIELDS),
      handoffPristine: false,
    };
  }
  const incoming = messageDraftId ? pendingDispatchMessage.read(token) : null;
  if (incoming && incoming.id === messageDraftId) {
    return {
      draft: draftFromMessage(incoming.id, incoming.text),
      protectedFields: new Set(),
      handoffPristine: true,
    };
  }
  if (series) {
    return {
      draft: { ...EMPTY_DRAFT },
      protectedFields: new Set(),
      handoffPristine: false,
    };
  }
  const saved = readSavedDraft(token);
  if (messageDraftId && saved?.messageDraftId !== messageDraftId) {
    return {
      draft: { ...EMPTY_DRAFT, messageDraftId },
      protectedFields: new Set(),
      handoffPristine: false,
    };
  }
  if (saved !== null) {
    return {
      draft: draftInZone(saved, zone),
      protectedFields: new Set(ALL_PROTECTED_FIELDS),
      handoffPristine: false,
    };
  }
  return {
    draft: draftInZone(loadDraft(token), zone),
    protectedFields: new Set(),
    handoffPristine: false,
  };
}

/**
 * 任务交办：默认看「交办情况」，「新建交办」是第二个标签（地址带 `?tab=new`）。
 * 新建表单打开过一次后一直留着，切去看交办情况再回来，没存的内容还在。
 */
export default function WorkDispatchPage() {
  const token = useDraftSession();
  const queryClient = useQueryClient();
  const { state } = useLocation();
  const [searchParams] = useSearchParams();
  const tab = searchParams.get('tab') === 'new' ? 'new' : 'status';
  const [composerOpened, setComposerOpened] = useState(tab === 'new');
  if (tab === 'new' && !composerOpened) setComposerOpened(true);
  if (token === null) return null;
  return <PageFrame
    actions={<>
      <Link className="wb-btn wb-btn-quiet" to="/work-object-series">周期任务规则</Link>
      {tab === 'status' ? <Link className="wb-btn wb-btn-primary" to={NEW_DISPATCH_HREF}><Icon name="plus" size={16} />新建交办</Link> : null}
    </>}
    lead={<nav aria-label="任务交办" className="wb-seg">
      <Link aria-current={tab === 'status' ? 'page' : undefined} to={STATUS_HREF}>交办情况</Link>
      <Link aria-current={tab === 'new' ? 'page' : undefined} to={NEW_DISPATCH_HREF}>新建交办</Link>
    </nav>}
    title="任务交办"
  >
    {tab === 'status' ? <DispatchStatus newHref={NEW_DISPATCH_HREF} /> : null}
    {composerOpened ? <div hidden={tab !== 'new'}><DispatchComposer key={`${token.generation}:${token.revision}`} token={token}
    messageDraftId={typeof state?.messageDraftId === 'string' ? state.messageDraftId : undefined}
    onSubmit={async (request, key, messageDraftId) => {
      const result = await postDispatch(request, key);
      const count = request.dispatch_mode === 'collaborative' ? 1 : request.targets.length;
      if (!validReceipt(result, count)) throw new Error('invalid_receipt');
      if (isCurrentDraftSession(token)) {
        if (!otherSavedDraft(token, messageDraftId)) clearDraft(token);
        try { await queryClient.invalidateQueries({ queryKey: ['work-objects', token.generation] }, { throwOnError: true }); }
        catch { return `${result.replayed ? '已确认原提交' : '已发布'}，共 ${result.created_count} 条工作事项。列表刷新失败，请到工作事项重新读取。`; }
      }
      return `${result.replayed ? '已确认原提交' : '已发布'}，共 ${result.created_count} 条工作事项。`;
    }} /></div> : null}
  </PageFrame>;
}

export interface DispatchComposerProps {
  token: DraftSessionToken;
  messageDraftId?: string;
  initialRequest?: DispatchRequest;
  initialAttachments?: AttachmentView[];
  series?: boolean;
  children?: ReactNode | ((locked: boolean) => ReactNode);
  submitLabel?: string;
  onSubmit: (request: DispatchRequest, idempotencyKey: string, messageDraftId?: string) => Promise<string>;
  onAccessLost?: () => void;
}

/** Ordinary dispatch and recurring templates share the same target and mode fields. */
export function DispatchComposer({ token, messageDraftId, initialRequest, initialAttachments = [], series = false,
  children, submitLabel = '发布', onSubmit, onAccessLost }: DispatchComposerProps) {
  const navigate = useNavigate();
  const [zone] = useState(browserZone);
  const [initialState] = useState(() => resolveInitialDraft(token, zone, initialRequest, series, messageDraftId));
  const [draft, setDraft] = useState<DispatchDraft>(() => initialState.draft);
  const [artifactImport, setArtifactImport] = useState<ArtifactImportState | null>(() => {
    if (initialRequest || series || !messageDraftId) return null;
    const incoming = pendingDispatchMessage.read(token);
    return incoming && incoming.id === messageDraftId && incoming.artifactId
      ? { status: 'importing', artifactId: incoming.artifactId, key: incoming.id }
      : null;
  });
  const [draftRevision, setDraftRevision] = useState(0);
  const draftMessageIdRef = useRef(draft.messageDraftId);
  draftMessageIdRef.current = draft.messageDraftId;
  const artifactImportOp = useRef(0);
  const submissionRevision = useRef(0);
  const importingArtifact = artifactImport?.status === 'importing';
  const importArtifactId = artifactImport?.status === 'importing' ? artifactImport.artifactId : null;
  const importKey = artifactImport?.status === 'importing' ? artifactImport.key : null;
  const [selected, setSelected] = useState<Selected[]>(() => initialRequest?.targets.map((target) => ({
    option: target.kind === 'user' ? { ...target, display_name: target.directory_user_id,
      department_display_name: target.department_id } : { ...target, department_display_name: target.department_id },
    confirmed: true,
  })) ?? []);
  const [leadKey, setLeadKey] = useState(initialRequest?.lead_target ? optionKey(initialRequest.lead_target) : '');
  const [attachments, setAttachments] = useState<AttachmentView[]>(initialAttachments);
  const attachmentsRef = useRef(attachments);
  attachmentsRef.current = attachments;
  const [scope, setScope] = useState<OptionScope>({ kind: 'user' });
  const [query, setQuery] = useState('');
  const [loadedQuery, setLoadedQuery] = useState('');
  const [page, setPage] = useState<DispatchOptionsResponse | null>(null);
  const [directoryState, setDirectoryState] = useState<'loading' | 'ready' | 'failed'>('loading');
  const [directoryError, setDirectoryError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [noticeError, setNoticeError] = useState(false);
  const [confirmReplace, setConfirmReplace] = useState(false);
  const [phase, setPhase] = useState<'editing' | 'pending' | 'uncertain' | 'success' | 'stopped'>('editing');
  const [chosenInstant, setChosenInstant] = useState(draft.dueInstant ?? '');
  const [legacyConfirmed, setLegacyConfirmed] = useState(false);
  const [timeConfirmed, setTimeConfirmed] = useState(!draft.dueAt || !!draft.dueInstant);
  const [initialDraft, setInitialDraft] = useState(draft);
  const [parsing, setParsing] = useState(false);
  const [parseError, setParseError] = useState<string | null>(null);
  const [parseResult, setParseResult] = useState<ParseDispatchNoticeResponse | null>(null);
  const [appliedFields, setAppliedFields] = useState<string[]>([]);
  const [pendingConflicts, setPendingConflicts] = useState<ParsePendingConflicts | null>(null);
  const [parseCandidatesStale, setParseCandidatesStale] = useState(false);
  const [targetsSkippedDueToStale, setTargetsSkippedDueToStale] = useState(false);
  const [mergeTargetNotice, setMergeTargetNotice] = useState<string | null>(null);
  // 目录选择面板：新建时默认摊开；「更多」里是办理方式和完成条件。
  const [pickerOpen, setPickerOpen] = useState(initialRequest === undefined);
  const [moreOpen, setMoreOpen] = useState(false);
  const parseAbortRef = useRef<AbortController | null>(null);
  const parseRequestIdRef = useRef(0);
  const draftInstanceIdRef = useRef(0);
  const protectedFieldsRef = useRef<ReadonlySet<ProtectedField>>(initialState.protectedFields);
  const handoffPristineRef = useRef(initialState.handoffPristine);
  const phaseRef = useRef(phase);
  phaseRef.current = phase;
  const latestDraftRef = useRef(draft);
  latestDraftRef.current = draft;
  const latestSelectedRef = useRef(selected);
  latestSelectedRef.current = selected;
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  const queryRef = useRef(query);
  queryRef.current = query;
  const directoryStateRef = useRef(directoryState);
  directoryStateRef.current = directoryState;
  const latestChosenInstantRef = useRef(chosenInstant);
  latestChosenInstantRef.current = chosenInstant;
  const latestTimeConfirmedRef = useRef(timeConfirmed);
  latestTimeConfirmedRef.current = timeConfirmed;
  const abortPendingParse = useCallback(() => {
    parseAbortRef.current?.abort();
    parseAbortRef.current = null;
    parseRequestIdRef.current += 1;
  }, []);
  const cancelPendingParse = useCallback(() => {
    abortPendingParse();
    setParsing(false);
  }, [abortPendingParse]);
  const clearParseUiState = useCallback(() => {
    setParseResult(null);
    setParseError(null);
    setPendingConflicts(null);
    setAppliedFields([]);
    setParseCandidatesStale(false);
    setTargetsSkippedDueToStale(false);
    setMergeTargetNotice(null);
  }, []);
  const dropPendingTargetConflicts = () => {
    setPendingConflicts((prev) => {
      if (!prev || !prev.targets) return prev;
      const rest: ParsePendingConflicts = { ...prev };
      delete rest.targets;
      return Object.keys(rest).length > 0 ? rest : null;
    });
  };
  const markFieldProtected = (field: ProtectedField) => {
    const next = new Set(protectedFieldsRef.current);
    next.add(field);
    protectedFieldsRef.current = next;
    handoffPristineRef.current = false;
  };
  // 消息带入的内容只留在本次会话内存；普通交办沿用同账号重登恢复。
  useReauthForm('work-dispatch', {
    enabled: !series && initialRequest === undefined && !draft.messageDraftId,
    read: () => draft,
    parse: parseDraft,
    isPristine: () => JSON.stringify(draft) === JSON.stringify(initialDraft),
    apply: (restored) => {
      const next = draftInZone(restored, zone);
      draftInstanceIdRef.current += 1;
      cancelPendingParse();
      clearParseUiState();
      protectedFieldsRef.current = new Set(ALL_PROTECTED_FIELDS);
      handoffPristineRef.current = false;
      latestDraftRef.current = next;
      latestChosenInstantRef.current = next.dueInstant ?? '';
      latestTimeConfirmedRef.current = !next.dueAt || !!next.dueInstant;
      setDraft(next);
      setChosenInstant(next.dueInstant ?? '');
      setTimeConfirmed(!next.dueAt || !!next.dueInstant);
    },
  });
  const frozen = useRef<Submission | null>(null);
  const sending = useRef(false);
  const alive = useRef(true);
  const requestSequence = useRef(0);
  const snapshotVersion = useRef<number | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const searchTimerRef = useRef<number | null>(null);
  const composingRef = useRef(false);
  useEffect(() => {
    // 仅在表单已挂载后消费；若已挂载的表单收到新的交接编号，一次性切换草稿并清空旧对象、发布与附件状态。
    if (!messageDraftId) return;
    const incoming = pendingDispatchMessage.read(token);
    if (!incoming || incoming.id !== messageDraftId) return;
    if (!initialRequest && !series && draftMessageIdRef.current !== incoming.id) {
      const next = draftFromMessage(incoming.id, incoming.text);
      draftInstanceIdRef.current += 1;
      cancelPendingParse();
      clearParseUiState();
      protectedFieldsRef.current = new Set();
      handoffPristineRef.current = true;
      latestDraftRef.current = next;
      latestSelectedRef.current = [];
      latestChosenInstantRef.current = '';
      latestTimeConfirmedRef.current = true;
      phaseRef.current = 'editing';
      submissionRevision.current += 1;
      sending.current = false;
      frozen.current = null;
      artifactImportOp.current += 1;
      setDraft(next);
      setInitialDraft(next);
      setChosenInstant('');
      setTimeConfirmed(true);
      setLegacyConfirmed(false);
      setSelected([]);
      setAttachments([]);
      setDraftRevision((value) => value + 1);
      setLeadKey('');
      setPhase('editing');
      setNotice(null);
      setNoticeError(false);
      setArtifactImport(incoming.artifactId
        ? { status: 'importing', artifactId: incoming.artifactId, key: incoming.id }
        : null);
    }
    pendingDispatchMessage.clear(token);
  }, [cancelPendingParse, clearParseUiState, initialRequest, messageDraftId, series, token]);
  useEffect(() => {
    if (importArtifactId === null || importKey === null) return;
    const op = ++artifactImportOp.current;
    const controller = new AbortController();
    void importArtifactAttachment(importArtifactId, importKey, controller.signal).then(
      (imported) => {
        if (!isCurrentDraftSession(token) || op !== artifactImportOp.current) return;
        const existing = attachmentsRef.current;
        if (existing.some((item) => item.attachment_id === imported.attachment_id)) {
          setArtifactImport(null);
          return;
        }
        if (existing.length >= 10) {
          setArtifactImport({
            status: 'failed',
            artifactId: importArtifactId,
            key: importKey,
            error: '附件已达 10 个上限，请先移除部分附件后再重试导入。',
            retryable: true,
          });
          return;
        }
        setAttachments((items) =>
          items.some((item) => item.attachment_id === imported.attachment_id) || items.length >= 10
            ? items
            : [...items, imported],
        );
        setArtifactImport(null);
      },
      (error: unknown) => {
        if (!isCurrentDraftSession(token) || op !== artifactImportOp.current) return;
        logDispatchFailure('attachment_import', error);
        const failure = artifactImportFailure(error);
        setArtifactImport({
          status: 'failed',
          artifactId: importArtifactId,
          key: importKey,
          error: failure.text,
          retryable: failure.retryable,
        });
      },
    );
    return () => {
      artifactImportOp.current += 1;
      controller.abort();
    };
  }, [importArtifactId, importKey, token]);
  const choices = useMemo(() => timeChoices(draft.dueAt, zone), [draft.dueAt, zone]);
  const instant = draft.dueAt ? chosenInstant || (choices.length === 1 ? choices[0]!.instant : null) : null;
  const timeValid = series || !draft.dueAt || (timeConfirmed && choices.some((choice) => choice.instant === instant));
  const legacy = !!(draft.assignee || draft.visibility || draft.targets.length);
  const locked = phase !== 'editing';
  const current = () => alive.current && isCurrentDraftSession(token);
  const invalidateSelection = () => {
    const apply = (items: Selected[]): Selected[] => items.map((item) => ({ ...item, confirmed: false }));
    latestSelectedRef.current = apply(latestSelectedRef.current);
    setSelected(apply);
  };
  const clearPrivate = () => {
    cancelPendingLoad();
    cancelPendingParse();
    clearParseUiState();
    artifactImportOp.current += 1; setArtifactImport(null);
    latestSelectedRef.current = [];
    setSelected([]); setAttachments([]); setPage(null); setLeadKey(''); frozen.current = null;
    onAccessLost?.();
  };
  const clearSearchTimer = () => {
    if (searchTimerRef.current !== null) {
      window.clearTimeout(searchTimerRef.current);
      searchTimerRef.current = null;
    }
  };
  const cancelPendingLoad = () => {
    clearSearchTimer();
    abortRef.current?.abort();
    abortRef.current = null;
    requestSequence.current += 1;
  };
  const load = async (nextScope: OptionScope, cursor?: string, search = query) => {
    cancelPendingLoad();
    const controller = new AbortController();
    abortRef.current = controller;
    const sequence = requestSequence.current;
    scopeRef.current = nextScope;
    setScope(nextScope);
    directoryStateRef.current = 'loading';
    setDirectoryState('loading');
    setDirectoryError(null);
    if (!cursor) setPage(null);
    try {
      const result = await readOptions(nextScope, cursor, search, controller.signal);
      if (!current() || sequence !== requestSequence.current || controller.signal.aborted) return;
      const changed = snapshotVersion.current !== null && snapshotVersion.current !== result.snapshot_version;
      if (changed) {
        invalidateSelection();
        setParseCandidatesStale(true);
        dropPendingTargetConflicts();
        setDirectoryError('目录已更新，请重新选择或确认所有对象。');
        if (cursor) { void load(nextScope, undefined, search); return; }
      }
      snapshotVersion.current = result.snapshot_version;
      setPage((previous) => cursor && previous && !changed
        ? { ...result, items: [...previous.items, ...result.items] as DispatchOptionsResponse['items'] } : result);
      setLoadedQuery(search);
      directoryStateRef.current = 'ready';
      setDirectoryState('ready');
    } catch (error) {
      if (!current() || sequence !== requestSequence.current || controller.signal.aborted) return;
      logDispatchFailure('directory_read', error);
      if (accessLost(error)) clearPrivate(); else { invalidateSelection(); setParseCandidatesStale(true); dropPendingTargetConflicts(); }
      setPage(null);
      directoryStateRef.current = 'failed';
      setDirectoryState('failed');
      setDirectoryError(dispatchFailure('GET', error).text);
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
    }
  };
  const switchScope = (nextScope: OptionScope) => {
    queryRef.current = '';
    setQuery('');
    void load(nextScope, undefined, '');
  };
  const scheduleSearch = (nextScope: OptionScope, nextValue: string) => {
    cancelPendingLoad();
    searchTimerRef.current = window.setTimeout(() => {
      void load(nextScope, undefined, nextValue);
    }, SEARCH_DEBOUNCE_MS);
  };
  useEffect(() => {
    alive.current = true;
    void load({ kind: 'user' }, undefined, '');
    return () => {
      alive.current = false;
      cancelPendingLoad();
      abortPendingParse();
      frozen.current = null;
    };
    // A fresh authenticated composer starts one directory chain.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (locked) {
      cancelPendingLoad();
      cancelPendingParse();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [locked]);
  const update = <K extends keyof DispatchDraft>(key: K, value: DispatchDraft[K]) => {
    if (key === 'title' || key === 'kind' || key === 'requirement' || key === 'receipt') {
      markFieldProtected(key);
    }
    setNotice(null);
    latestDraftRef.current = { ...latestDraftRef.current, [key]: value };
    setDraft((previous) => ({ ...previous, [key]: value }));
  };
  const addTarget = (option: DispatchOption) => {
    markFieldProtected('targets');
    const apply = (items: Selected[]): Selected[] => {
      const index = items.findIndex((item) => optionKey(item.option) === optionKey(option));
      if (index >= 0) return items.map((item, i) => i === index ? { option, confirmed: true } : item);
      if (items.length >= 100) return items;
      return [...items, { option, confirmed: true }];
    };
    latestSelectedRef.current = apply(latestSelectedRef.current);
    setSelected(apply);
  };
  const applyParsedInstant = (instantUtc: string) => {
    const localStr = localTime(instantUtc, zone);
    const matched = timeChoices(localStr, zone).find((choice) => choice.instant === instantUtc);
    const resolvedInstant = matched?.instant ?? instantUtc;
    const duePatch: Partial<DispatchDraft> = {
      dueAt: localStr,
      dueInstant: resolvedInstant,
      dueZone: matched ? zone : undefined,
      dueOffset: matched ? matched.offset : undefined,
    };
    latestChosenInstantRef.current = resolvedInstant;
    latestTimeConfirmedRef.current = true;
    latestDraftRef.current = { ...latestDraftRef.current, ...duePatch };
    setChosenInstant(resolvedInstant);
    setTimeConfirmed(true);
    setDraft((old) => ({ ...old, ...duePatch }));
  };
  const applyParseResult = (result: ParseDispatchNoticeResponse) => {
    const currentSnap = snapshotVersion.current;
    let skippedTargets = false;
    const dedupedMatched: DispatchOption[] = [];
    const matchedKeys = new Set<string>();
    for (const option of result.targets.matched) {
      const key = optionKey(option);
      if (!matchedKeys.has(key) && dedupedMatched.length < 100) {
        matchedKeys.add(key);
        dedupedMatched.push(option);
      }
    }

    let effectiveSelected = latestSelectedRef.current;

    if (currentSnap !== null && result.snapshot_version < currentSnap) {
      skippedTargets = true;
      setTargetsSkippedDueToStale(true);
      setParseCandidatesStale(true);
    } else {
      setTargetsSkippedDueToStale(false);
      setParseCandidatesStale(false);
      if (currentSnap !== null && result.snapshot_version > currentSnap) {
        cancelPendingLoad();
        setPage(null);
        const matchedByKey = new Map(dedupedMatched.map((option) => [optionKey(option), option]));
        effectiveSelected = effectiveSelected.map((item) => {
          const fresh = matchedByKey.get(optionKey(item.option));
          return fresh ? { option: fresh, confirmed: item.confirmed } : { ...item, confirmed: false };
        });
        latestSelectedRef.current = effectiveSelected;
        setSelected(effectiveSelected);
        snapshotVersion.current = result.snapshot_version;
        if (directoryStateRef.current !== 'failed') {
          void load(scopeRef.current, undefined, queryRef.current);
        }
      } else if (currentSnap === null && directoryStateRef.current !== 'failed') {
        snapshotVersion.current = result.snapshot_version;
      }
    }

    const currentDraft = latestDraftRef.current;
    const protectedSet = protectedFieldsRef.current;
    const handoffPristine = handoffPristineRef.current;
    const nextProtected = new Set(protectedSet);

    const applied: string[] = [];
    const conflicts: ParsePendingConflicts = {};
    let nextDraft = currentDraft;
    let draftChanged = false;

    const parsedTitle = result.draft.title !== null && trimDispatchText(result.draft.title).length > 0
      ? result.draft.title : null;
    if (parsedTitle !== null) {
      const canAutoFill = !protectedSet.has('title')
        && (trimDispatchText(currentDraft.title).length === 0 || handoffPristine);
      if (canAutoFill) {
        nextDraft = { ...nextDraft, title: parsedTitle };
        draftChanged = true;
        nextProtected.add('title');
        applied.push('标题');
      } else if (trimDispatchText(currentDraft.title) !== trimDispatchText(parsedTitle)) {
        conflicts.title = parsedTitle;
      }
    }

    const parsedKind = result.draft.kind;
    if (parsedKind !== null) {
      const canAutoFill = !protectedSet.has('kind');
      if (canAutoFill) {
        nextDraft = { ...nextDraft, kind: parsedKind };
        draftChanged = true;
        nextProtected.add('kind');
        applied.push('类型');
      } else if (currentDraft.kind !== parsedKind) {
        conflicts.kind = parsedKind;
      }
    }

    const parsedRequirement = result.draft.requirement !== null && trimDispatchText(result.draft.requirement).length > 0
      ? result.draft.requirement : null;
    if (parsedRequirement !== null) {
      const canAutoFill = !protectedSet.has('requirement')
        && (trimDispatchText(currentDraft.requirement).length === 0 || handoffPristine);
      if (canAutoFill) {
        nextDraft = { ...nextDraft, requirement: parsedRequirement };
        draftChanged = true;
        nextProtected.add('requirement');
        applied.push('办理要求');
      } else if (trimDispatchText(currentDraft.requirement) !== trimDispatchText(parsedRequirement)) {
        conflicts.requirement = parsedRequirement;
      }
    }

    const parsedReceipt = result.draft.receipt_requirement !== null && trimDispatchText(result.draft.receipt_requirement).length > 0
      ? result.draft.receipt_requirement : null;
    if (parsedReceipt !== null) {
      const canAutoFill = !protectedSet.has('receipt') && trimDispatchText(currentDraft.receipt).length === 0;
      if (canAutoFill) {
        nextDraft = { ...nextDraft, receipt: parsedReceipt };
        draftChanged = true;
        nextProtected.add('receipt');
        applied.push('回执要求');
      } else if (trimDispatchText(currentDraft.receipt) !== trimDispatchText(parsedReceipt)) {
        conflicts.receipt = parsedReceipt;
      }
    }

    let appliedDueInstant: string | null = null;
    if (result.due.status === 'resolved' && result.due.due_at !== null) {
      const parsedDueUtc = result.due.due_at;
      const canAutoFill = !protectedSet.has('dueAt') && currentDraft.dueAt === '';
      if (canAutoFill) {
        appliedDueInstant = parsedDueUtc;
        nextProtected.add('dueAt');
        applied.push('截止时间');
      } else {
        const currentChoices = currentDraft.dueAt ? timeChoices(currentDraft.dueAt, zone) : [];
        const currentInstant = currentDraft.dueAt
          ? (latestChosenInstantRef.current || (currentChoices.length === 1 ? currentChoices[0]!.instant : null))
          : null;
        if (currentInstant !== parsedDueUtc || !latestTimeConfirmedRef.current) {
          conflicts.dueAt = { instantUtc: parsedDueUtc, beijingDisplay: result.due.beijing_display };
        }
      }
    }

    if (!skippedTargets && dedupedMatched.length > 0) {
      const canAutoFill = effectiveSelected.length === 0 && !protectedSet.has('targets');
      if (canAutoFill) {
        const nextSelected: Selected[] = dedupedMatched.map((option) => ({ option, confirmed: true }));
        latestSelectedRef.current = nextSelected;
        setSelected(nextSelected);
        nextProtected.add('targets');
        applied.push(`交办对象（${dedupedMatched.length} 个）`);
      } else {
        const currentKeys = new Set(effectiveSelected.map((item) => optionKey(item.option)));
        const identical = currentKeys.size === matchedKeys.size
          && dedupedMatched.every((option) => currentKeys.has(optionKey(option)))
          && effectiveSelected.every((item) => item.confirmed);
        if (!identical) {
          conflicts.targets = dedupedMatched;
        }
      }
    }

    if (draftChanged) {
      latestDraftRef.current = nextDraft;
      setDraft(nextDraft);
    }
    if (appliedDueInstant !== null) {
      applyParsedInstant(appliedDueInstant);
    }

    handoffPristineRef.current = false;
    protectedFieldsRef.current = nextProtected;
    setAppliedFields(applied);
    setPendingConflicts(Object.keys(conflicts).length > 0 ? conflicts : null);
    setParseResult(result);
  };
  const runParse = async () => {
    if (!current() || locked) return;
    const submittedText = trimDispatchText(latestDraftRef.current.brief);
    if (submittedText.length === 0) return;

    abortPendingParse();
    const controller = new AbortController();
    parseAbortRef.current = controller;
    const reqId = ++parseRequestIdRef.current;
    const draftId = draftInstanceIdRef.current;

    setParsing(true);
    clearParseUiState();

    try {
      const result = await parseDispatchNotice(submittedText, controller.signal);
      if (
        !current()
        || reqId !== parseRequestIdRef.current
        || draftId !== draftInstanceIdRef.current
        || phaseRef.current !== 'editing'
        || controller.signal.aborted
        || trimDispatchText(latestDraftRef.current.brief) !== submittedText
      ) {
        return;
      }
      console.info('[work-dispatch]', {
        stage: 'parse_notice_completed',
        due_status: result.due.status,
        matched_count: result.targets.matched.length,
        issue_count: result.targets.issues.length,
        unrecognized_count: result.unrecognized_fields.length,
        snapshot_version: result.snapshot_version,
      });
      applyParseResult(result);
    } catch (error) {
      if (
        !current()
        || reqId !== parseRequestIdRef.current
        || draftId !== draftInstanceIdRef.current
        || phaseRef.current !== 'editing'
        || controller.signal.aborted
        || trimDispatchText(latestDraftRef.current.brief) !== submittedText
      ) {
        return;
      }
      logDispatchFailure('parse_notice', error);
      if (accessLost(error)) clearPrivate();
      setParseError(parseFailure(error));
    } finally {
      if (parseAbortRef.current === controller) parseAbortRef.current = null;
      if (alive.current && reqId === parseRequestIdRef.current) setParsing(false);
    }
  };
  const handleOverwriteFields = () => {
    const conflicts = pendingConflicts;
    if (!conflicts || locked) return;
    const nextProtected = new Set(protectedFieldsRef.current);
    let nextDraft = latestDraftRef.current;
    let draftChanged = false;
    if (conflicts.title !== undefined) {
      nextDraft = { ...nextDraft, title: conflicts.title };
      nextProtected.add('title');
      draftChanged = true;
    }
    if (conflicts.kind !== undefined) {
      nextDraft = { ...nextDraft, kind: conflicts.kind };
      nextProtected.add('kind');
      draftChanged = true;
    }
    if (conflicts.requirement !== undefined) {
      nextDraft = { ...nextDraft, requirement: conflicts.requirement };
      nextProtected.add('requirement');
      draftChanged = true;
    }
    if (conflicts.receipt !== undefined) {
      nextDraft = { ...nextDraft, receipt: conflicts.receipt };
      nextProtected.add('receipt');
      draftChanged = true;
    }
    if (draftChanged) {
      latestDraftRef.current = nextDraft;
      setDraft(nextDraft);
    }
    if (conflicts.dueAt !== undefined) {
      applyParsedInstant(conflicts.dueAt.instantUtc);
      nextProtected.add('dueAt');
    }
    let remainingTargets = conflicts.targets;
    if (remainingTargets && remainingTargets.length > 0 && latestSelectedRef.current.length === 0 && !parseCandidatesStale) {
      const appliedTargets: Selected[] = remainingTargets.slice(0, 100).map((option) => ({ option, confirmed: true }));
      latestSelectedRef.current = appliedTargets;
      setSelected(appliedTargets);
      nextProtected.add('targets');
      remainingTargets = undefined;
    }
    protectedFieldsRef.current = nextProtected;
    handoffPristineRef.current = false;
    setPendingConflicts(remainingTargets && remainingTargets.length > 0 ? { targets: remainingTargets } : null);
  };
  const handleMergeTargets = () => {
    const conflictTargets = pendingConflicts?.targets;
    if (!conflictTargets || conflictTargets.length === 0 || locked || parseCandidatesStale) return;
    const freshByKey = new Map(conflictTargets.map((option) => [optionKey(option), option]));
    const updatedExisting = latestSelectedRef.current.map((item) => {
      const fresh = freshByKey.get(optionKey(item.option));
      return fresh ? { option: fresh, confirmed: true } : item;
    });
    const existingKeys = new Set(updatedExisting.map((item) => optionKey(item.option)));
    const additions: Selected[] = [];
    let droppedCount = 0;
    for (const option of conflictTargets) {
      const key = optionKey(option);
      if (existingKeys.has(key)) continue;
      if (updatedExisting.length + additions.length >= 100) {
        droppedCount += 1;
        continue;
      }
      existingKeys.add(key);
      additions.push({ option, confirmed: true });
    }
    const merged = [...updatedExisting, ...additions];
    latestSelectedRef.current = merged;
    setSelected(merged);
    markFieldProtected('targets');
    setMergeTargetNotice(
      droppedCount > 0
        ? `交办对象已达 100 个上限，已保留前 100 个，跳过其余 ${droppedCount} 个解析对象。`
        : null,
    );
    dropPendingTargetConflicts();
  };
  const handleReplaceTargets = () => {
    const conflictTargets = pendingConflicts?.targets;
    if (!conflictTargets || conflictTargets.length === 0 || locked || parseCandidatesStale) return;
    const replaced: Selected[] = conflictTargets.slice(0, 100).map((option) => ({ option, confirmed: true }));
    latestSelectedRef.current = replaced;
    setSelected(replaced);
    markFieldProtected('targets');
    if (leadKey && !replaced.some((item) => optionKey(item.option) === leadKey)) {
      setLeadKey('');
    }
    setMergeTargetNotice(null);
    dropPendingTargetConflicts();
  };
  const handleApplyQuickDue = (instantUtc: string) => {
    if (locked) return;
    applyParsedInstant(instantUtc);
    markFieldProtected('dueAt');
    setPendingConflicts((prev) => {
      if (!prev || prev.dueAt === undefined) return prev;
      const rest: ParsePendingConflicts = { ...prev };
      delete rest.dueAt;
      return Object.keys(rest).length > 0 ? rest : null;
    });
  };
  const handleClearSource = () => {
    if (locked || parsing) return;
    clearParseUiState();
    latestDraftRef.current = { ...latestDraftRef.current, brief: '' };
    setDraft((old) => ({ ...old, brief: '' }));
  };
  const searchDirectoryForIssue = (targetKind: 'department' | 'user', mention: string) => {
    if (locked) return;
    const nextScope: OptionScope = { kind: targetKind };
    setPickerOpen(true);
    queryRef.current = mention;
    setQuery(mention);
    void load(nextScope, undefined, mention);
  };
  const send = async (submission: Submission) => {
    if (!current() || sending.current) return;
    cancelPendingLoad();
    const rev = submissionRevision.current;
    const sameDraft = () => current() && rev === submissionRevision.current;
    sending.current = true; phaseRef.current = 'pending'; setPhase('pending'); setNotice(null);
    try {
      const result = await onSubmit(submission.body, submission.key, draft.messageDraftId);
      if (!sameDraft()) return;
      frozen.current = null; phaseRef.current = 'success'; setPhase('success'); setNoticeError(false); setNotice(result);
      console.info('[work-dispatch]', { stage: 'request_confirmed', operation: series ? 'series_save' : 'dispatch' });
    } catch (error) {
      if (!sameDraft()) return;
      logDispatchFailure(series ? 'series_save' : 'dispatch', error);
      const failure = dispatchFailure('POST', error);
      setNoticeError(true);
      if (accessLost(error)) clearPrivate();
      const definite = error instanceof ApiError && error.status >= 400 && error.status < 500;
      if (failure.category === 'stop' || definite && submission.uncertain) {
        frozen.current = null; phaseRef.current = 'stopped'; setPhase('stopped');
        setNotice(`${failure.text}${submission.uncertain ? ' 先前提交结果仍待确认，请先到工作事项核对。' : ''}`);
      } else if (definite) {
        frozen.current = null; phaseRef.current = 'editing'; setPhase('editing');
        setNotice(error instanceof ApiError && error.status === 412 ? '规则已更新，请重新读取后再编辑。' : failure.text);
      } else {
        submission.uncertain = true; frozen.current = submission; phaseRef.current = 'uncertain'; setPhase('uncertain');
        setNotice(`${failure.text} 请重试原请求或先核对结果。`);
      }
    } finally { if (rev === submissionRevision.current) sending.current = false; }
  };
  const publish = () => {
    if (importingArtifact) return;
    const title = trimDispatchText(draft.title);
    const requirement = trimDispatchText(draft.requirement);
    const receipt = trimDispatchText(draft.receipt);
    const lead = selected.find((item) => optionKey(item.option) === leadKey);
    if (!title || [...title].length > 200 || [...requirement].length > 10000 || [...receipt].length > 2000
      || selected.length < 1 || selected.length > 100 || selected.some((item) => !item.confirmed)
      || (draft.dispatchMode === 'collaborative' && !lead) || (legacy && !legacyConfirmed) || !timeValid) {
      setNoticeError(true); setNotice('请核对标题、已确认目录对象、唯一主办和截止时间。'); return;
    }
    cancelPendingParse();
    setPendingConflicts(null);
    const body: DispatchRequest = { kind: draft.kind, title, requirement, receipt_requirement: receipt,
      due_at: series ? null : instant, reminder_choices: series || instant ? [...draft.reminders] : [],
      targets: selected.map((item) => targetOf(item.option)), dispatch_mode: draft.dispatchMode,
      completion_mode: draft.completionMode, lead_target: draft.dispatchMode === 'collaborative' && lead ? targetOf(lead.option) : null,
      attachment_ids: attachments.map((item) => item.attachment_id) };
    const submission = { body, key: randomUuid(), uncertain: false }; frozen.current = submission; void send(submission);
  };
  const store = () => {
    const choice = choices.find((value) => value.instant === instant);
    const ok = saveDraft({ ...draft, ...(choice ? { dueInstant: choice.instant, dueZone: zone, dueOffset: choice.offset } : {}) }, token);
    setNoticeError(!ok); setNotice(ok ? '草稿已暂存；刷新、关闭页面或退出登录会丢失。下次需重新选择对象和附件。' : '草稿未保存，请核对登录状态。');
  };
  const isSelected = (option: DispatchOption) => selected.some((item) => optionKey(item.option) === optionKey(option));
  const remindersOff = locked || !series && !draft.dueAt;
  const moreShown = moreOpen || draft.dispatchMode === 'collaborative';
  const canPublish = directoryState === 'ready' && !importingArtifact && selected.length > 0 && selected.every((item) => item.confirmed)
    && !(legacy && !legacyConfirmed) && timeValid;
  const reset = () => {
    const saved = otherSavedDraft(token, draft.messageDraftId);
    const next = draftInZone(saved ?? { ...EMPTY_DRAFT }, zone);
    draftInstanceIdRef.current += 1;
    cancelPendingParse();
    clearParseUiState();
    protectedFieldsRef.current = saved ? new Set(ALL_PROTECTED_FIELDS) : new Set();
    handoffPristineRef.current = false;
    latestDraftRef.current = next;
    latestSelectedRef.current = [];
    latestChosenInstantRef.current = next.dueInstant ?? '';
    latestTimeConfirmedRef.current = !next.dueAt || !!next.dueInstant;
    phaseRef.current = 'editing';
    submissionRevision.current += 1; sending.current = false; frozen.current = null;
    artifactImportOp.current += 1; setArtifactImport(null);
    setDraft(next); setInitialDraft(next); setChosenInstant(next.dueInstant ?? '');
    setTimeConfirmed(!next.dueAt || !!next.dueInstant); setLegacyConfirmed(false);
    setSelected([]); setAttachments([]); setDraftRevision((value) => value + 1);
    setLeadKey(''); setPhase('editing');
    setNotice(saved ? '已打开先前暂存的交办草稿，请重新选择对象和附件。' : null);
    if (messageDraftId) navigate(NEW_DISPATCH_HREF, { replace: true });
  };

  // 版式照 v7 样板：左边是一张可以直接改的表（大标题 + 一行一项），右边是「发布后」会发生什么和发布按钮。
  return <div className={styles.composer}>
    <div className={styles.form}>
      {typeof children === 'function' ? children(locked) : children}
      {!series && initialRequest === undefined ? <NoticeParsePanel
        appliedFields={appliedFields}
        isSelected={isSelected}
        locked={locked}
        mergeTargetNotice={mergeTargetNotice}
        onApplyQuickDue={handleApplyQuickDue}
        onCancel={cancelPendingParse}
        onClearSource={handleClearSource}
        onKeepExisting={() => setPendingConflicts(null)}
        onMergeTargets={handleMergeTargets}
        onOverwriteFields={handleOverwriteFields}
        onParse={() => void runParse()}
        onPickCandidate={addTarget}
        onReplaceTargets={handleReplaceTargets}
        onSearchDirectory={searchDirectoryForIssue}
        onSourceChange={(value) => {
          setNotice(null);
          latestDraftRef.current = { ...latestDraftRef.current, brief: value };
          setDraft((old) => ({ ...old, brief: value }));
        }}
        parseCandidatesStale={parseCandidatesStale}
        parseError={parseError}
        parseResult={parseResult}
        parsing={parsing}
        pendingConflicts={pendingConflicts}
        selectedCount={selected.length}
        sourceText={draft.brief}
        targetsSkippedDueToStale={targetsSkippedDueToStale}
      /> : null}
      <input aria-label="标题" className={styles.titleInput} disabled={locked} id="dispatch-title" maxLength={200}
        onChange={(event) => update('title', event.target.value)} placeholder="要交办什么事" value={draft.title} />

      <div className={styles.f}>
        <span className={styles.fl} id="dispatch-kind-label">类型</span>
        <ChoiceChips disabled={locked} labelledBy="dispatch-kind-label" onChange={(value) => update('kind', value)}
          options={KIND_OPTIONS} value={draft.kind} />
      </div>

      <div className={styles.f}>
        <span className={styles.fl}>交办对象</span>
        <div>
          <div aria-label="交办对象（目录选择）" className={styles.chips} role="group">
            {selected.map((item) => <span className={styles.chip} data-on="true" data-stale={item.confirmed ? 'false' : 'true'}
              key={optionKey(item.option)} title={labelOf(item.option)}>
              {shortLabelOf(item.option)}{item.confirmed ? '' : '（待重新确认）'}
              <button aria-label={`移除 ${labelOf(item.option)}`} disabled={locked} type="button"
                onClick={() => {
                  markFieldProtected('targets');
                  const removeKey = optionKey(item.option);
                  if (removeKey === leadKey) setLeadKey('');
                  const apply = (items: Selected[]): Selected[] => items.filter((entry) => optionKey(entry.option) !== removeKey);
                  latestSelectedRef.current = apply(latestSelectedRef.current);
                  setSelected(apply);
                }}>
                <Icon name="close" size={13} strokeWidth={2.2} />
              </button>
            </span>)}
            <button aria-expanded={pickerOpen} className={`${styles.chip} ${styles.chipAdd}`} disabled={locked}
              onClick={() => setPickerOpen((open) => !open)} type="button">
              <Icon name="plus" size={15} />{selected.length === 0 ? '选择对象' : '添加'}
            </button>
          </div>
          {page?.directory_stale ? <p className={styles.hint} role="status">
            组织目录超过刷新周期，当前沿用本地目录继续办理；如近期有人员变动请核对。
            {page.directory_last_synced_at ? `上次同步：${new Date(page.directory_last_synced_at).toLocaleString()}。` : ''}
          </p> : null}
          {pickerOpen ? <div className={styles.picker}>
            <div className={styles.pickerBar}>
              <div aria-label="目录范围" className="wb-seg" role="group">
                <button aria-pressed={scope.kind === 'user'} disabled={locked} onClick={() => switchScope({ kind: 'user' })} type="button">人员</button>
                <button aria-pressed={scope.kind === 'department'} disabled={locked} onClick={() => switchScope({ kind: 'department' })} type="button">部门</button>
              </div>
              <label className={`wb-field ${styles.pickerSearch}`} data-focus-ring="host">
                <Icon name="search" size={16} />
                <input
                  aria-label="搜索目录对象"
                  disabled={locked}
                  onChange={(event) => {
                    const nextValue = event.target.value;
                    setQuery(nextValue);
                    if (!composingRef.current) scheduleSearch(scope, nextValue);
                  }}
                  onCompositionStart={() => { composingRef.current = true; clearSearchTimer(); }}
                  onCompositionEnd={(event) => {
                    composingRef.current = false;
                    const nextValue = event.currentTarget.value;
                    setQuery(nextValue);
                    scheduleSearch(scope, nextValue);
                  }}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' && !composingRef.current && !event.nativeEvent.isComposing) {
                      event.preventDefault();
                      void load(scope);
                    }
                  }}
                  placeholder={scope.kind === 'user' ? '搜索姓名或部门' : '搜索部门名称'}
                  value={query}
                />
              </label>
              <button className="wb-btn wb-btn-quiet wb-btn-sm" disabled={locked} onClick={() => void load(scope)} type="button">
                <Icon name="retry" size={15} />重新读取
              </button>
            </div>
            {directoryState === 'loading' ? <p className={styles.hint} role="status">正在读取目录…</p> : null}
            {directoryError ? <p className={styles.alert} role="alert">{directoryError}</p> : null}
            {page && directoryState === 'ready' ? <>
              {page.items.length === 0 ? <p className={styles.hint}>当前范围没有可选对象。</p> : null}
              {page.unselectable_count > 0 ? <p className={styles.hint}>有 {page.unselectable_count} 个对象当前不能唯一解析，请核对目录。</p> : null}
              <ul className={styles.options}>{page.items.map((option) => <li key={optionKey(option)}>
                <span>{labelOf(option)}</span>
                {option.kind === 'department' ? <button aria-label={`查看 ${option.department_display_name} 人员`} className="wb-btn wb-btn-quiet wb-btn-sm" disabled={locked}
                  onClick={() => switchScope({ kind: 'user', department_id: option.department_id })} type="button">查看人员</button> : null}
                <button aria-label={`选择 ${labelOf(option)}`} className="wb-btn wb-btn-sm" data-on={isSelected(option) ? 'true' : 'false'}
                  disabled={locked || selected.length >= 100 && !isSelected(option)} onClick={() => addTarget(option)} type="button">
                  {isSelected(option) ? '重新确认' : '选择'}
                </button>
              </li>)}</ul>
              {page.has_more && query === loadedQuery ? <button className="wb-btn wb-btn-quiet wb-btn-sm" disabled={locked} onClick={() => void load(scope, page.next_cursor!)} type="button">加载下一页</button> : null}
            </> : null}
          </div> : null}
        </div>
      </div>

      {legacy ? <div className={styles.f}>
        <span className={styles.fl}>旧草稿</span>
        <label className={styles.check}>
          <input checked={legacyConfirmed} disabled={locked} onChange={(event) => setLegacyConfirmed(event.target.checked)} type="checkbox" />
          已核对旧草稿意图并重新选择目标：{draft.assignee} {draft.visibility} {draft.targets.join('、')}
        </label>
      </div> : null}

      {!series ? <div className={styles.f} data-focus-ring="host">
        <label className={styles.fl} htmlFor="dispatch-due">截止时间</label>
        <div>
          <input className={`${styles.box} ${styles.boxShort}`} disabled={locked} id="dispatch-due" type="datetime-local" value={draft.dueAt}
            onChange={(event) => {
              markFieldProtected('dueAt');
              const nextValue = event.target.value;
              latestChosenInstantRef.current = '';
              latestTimeConfirmedRef.current = true;
              latestDraftRef.current = { ...latestDraftRef.current, dueAt: nextValue, dueInstant: undefined, reminders: nextValue ? latestDraftRef.current.reminders : [] };
              setChosenInstant('');
              setTimeConfirmed(true);
              setDraft((old) => ({ ...old, dueAt: nextValue, dueInstant: undefined, reminders: nextValue ? old.reminders : [] }));
            }} />
          {draft.dueAt ? <p className={styles.hint}>时区：{zone} {choices.map((choice) => choice.offset).join(' / ')}</p> : null}
          {draft.dueAt && choices.length === 0 ? <p className={styles.alert} role="alert">该本地日期时间不存在，请重新选择。</p> : null}
          {choices.length > 1 ? <select aria-label="选择截止时间偏移" className={`${styles.box} ${styles.boxShort}`} disabled={locked}
            onChange={(event) => {
              markFieldProtected('dueAt');
              latestChosenInstantRef.current = event.target.value;
              setChosenInstant(event.target.value);
            }} value={chosenInstant}>
            <option disabled value="">这个时刻出现两次，请选一个</option>
            {choices.map((choice) => <option key={choice.instant} value={choice.instant}>{choice.offset}</option>)}
          </select> : null}
          {!timeConfirmed ? <button className="wb-btn wb-btn-sm" disabled={locked} onClick={() => {
            markFieldProtected('dueAt');
            latestTimeConfirmedRef.current = true;
            setTimeConfirmed(true);
          }} type="button">确认旧截止时间与时区</button> : null}
        </div>
      </div> : null}

      <div className={styles.f} data-focus-ring="host">
        <label className={styles.fl} htmlFor="dispatch-requirement">办理要求</label>
        <div>
          <textarea className={styles.box} disabled={locked} id="dispatch-requirement" maxLength={10000}
            onChange={(event) => update('requirement', event.target.value)} placeholder="要对方做什么、交什么" rows={3} value={draft.requirement} />
          {draft.messageDraftId && draft.requirement.length > 10000 && Array.from(trimDispatchText(draft.requirement)).length > 10000
            ? <p className={styles.alert} role="alert">消息全文已带入，请将办理要求缩短至 10000 字以内再发布。</p> : null}
        </div>
      </div>

      <div className={styles.f} data-focus-ring="host">
        <label className={styles.fl} htmlFor="dispatch-receipt">回执要求</label>
        <textarea className={styles.box} disabled={locked} id="dispatch-receipt" maxLength={2000}
          onChange={(event) => update('receipt', event.target.value)} placeholder="办完后要对方回什么，可以不填" rows={2} value={draft.receipt} />
      </div>

      <div className={styles.f}>
        <span className={styles.fl}>附件</span>
        <div aria-label="附件" role="group">
          {importingArtifact ? <p className={styles.hint} role="status">正在导入导出文件作为附件…</p> : null}
          {artifactImport?.status === 'failed' ? (
            <p className={styles.alert} role="alert">
              {artifactImport.error}
              {artifactImport.retryable ? (
                <>
                  {' '}
                  <button
                    className="wb-btn wb-btn-quiet wb-btn-sm"
                    disabled={locked || attachments.length >= 10}
                    onClick={() => setArtifactImport((prev) => prev?.status === 'failed'
                      ? { status: 'importing', artifactId: prev.artifactId, key: prev.key }
                      : prev)}
                    type="button"
                  >
                    重试导入附件
                  </button>
                </>
              ) : null}
            </p>
          ) : null}
          <AttachmentsPanel
            key={draftRevision}
            onAccessLost={clearPrivate}
            onChange={(next) => setAttachments((currentItems) => {
              if (next.length === 0 || next.length < currentItems.length) return next;
              const added = next.filter((item) => !currentItems.some((c) => c.attachment_id === item.attachment_id));
              return [...currentItems, ...added].slice(0, 10);
            })}
            purpose="task_material"
            readOnly={locked || importingArtifact}
            value={attachments}
            visibility="shared"
          />
        </div>
      </div>

      <div className={styles.f}>
        <span className={styles.fl}>提醒</span>
        <div>
          <div aria-label="站内到期提示" className={styles.chips} role="group">
            {REMINDER_CHOICES.map((choice) => <button aria-pressed={draft.reminders.includes(choice)} className={styles.chip} disabled={remindersOff}
              key={choice} type="button"
              onClick={() => update('reminders', REMINDER_CHOICES.filter((value) => (value === choice) !== draft.reminders.includes(value)))}>{choice}</button>)}
          </div>
          <p className={styles.hint}>{!series && !draft.dueAt ? '设了截止时间才能提醒。' : '提醒只显示在工作台里，不发短信、邮件或 IM 消息。'}</p>
        </div>
      </div>

      <div className={styles.f}>
        <span className={styles.fl}>更多</span>
        {moreShown ? <div className={styles.more}>
          <div>
            <ChoiceChips disabled={locked} label="办理方式" onChange={(value) => update('dispatchMode', value)}
              options={DISPATCH_MODE_OPTIONS} value={draft.dispatchMode} />
            <p className={styles.hint}>{draft.dispatchMode === 'independent' ? '每个对象各生成一条工作事项，分别办结。' : '共同生成一条工作事项，协办提交后由唯一主办汇总。'}</p>
          </div>
          {draft.dispatchMode === 'collaborative' ? <div>
            <select aria-label="唯一主办" className={`${styles.box} ${styles.boxShort}`} disabled={locked} id="dispatch-lead"
              onChange={(event) => setLeadKey(event.target.value)} value={leadKey}>
              <option disabled value="">从已选对象里选一名主办</option>
              {selected.map((item) => <option key={optionKey(item.option)} value={optionKey(item.option)}>{labelOf(item.option)}</option>)}
            </select>
          </div> : null}
          <div>
            <ChoiceChips disabled={locked} label="完成模式" onChange={(value) => update('completionMode', value)}
              options={COMPLETION_MODE_OPTIONS} value={draft.completionMode} />
            <p className={styles.hint}>交给部门的事先由负责人审核。</p>
          </div>
        </div> : <p className={styles.moreShut}>
          {DISPATCH_MODE_LABELS[draft.dispatchMode]} · {COMPLETION_MODE_LABELS[draft.completionMode]}
          <button onClick={() => setMoreOpen(true)} type="button">展开</button>
        </p>}
      </div>
    </div>

    <aside className={styles.aside}>
      {phase === 'success' ? <span className="wb-stamp">{series ? '已保存' : '已发布'}</span> : null}
      <h2>{series ? '保存后' : '发布后'}</h2>
      <ul>
        <li><Icon name="users" size={16} />{selected.length === 0 ? '还没有选交办对象'
          : draft.dispatchMode === 'collaborative' ? `${selected.length} 个对象共同办理 1 条工作事项` : `${selected.length} 个对象各收到 1 条工作事项`}</li>
        {series ? null : <li><Icon name="clock" size={16} />{draft.dueAt ? `截止 ${draft.dueAt.replace('T', ' ')}` : '没有设截止时间'}</li>}
        <li><Icon name="bell" size={16} />{draft.reminders.length > 0 && (series || draft.dueAt) ? `${draft.reminders.join('、')}提醒` : '不提醒'}</li>
        {series ? null : <li><Icon name="todo" size={16} />进度在「交办情况」里看</li>}
      </ul>
      {phase === 'editing' ? <button className="wb-btn wb-btn-primary" disabled={!canPublish} onClick={publish} type="button">{submitLabel}</button> : null}
      {phase === 'pending' ? <button className="wb-btn wb-btn-primary" disabled type="button">正在提交</button> : null}
      {phase === 'uncertain' && frozen.current ? <button className="wb-btn" onClick={() => void send(frozen.current!)} type="button">重试原请求</button> : null}
      {phase === 'success' && !series ? <>
        <Link className="wb-btn" to="/work-objects">查看工作事项</Link>
        <button className="wb-btn wb-btn-quiet" onClick={reset} type="button">继续创建</button>
      </> : null}
      {!series && phase === 'editing' ? <button className="wb-btn wb-btn-quiet" onClick={() => {
        if (otherSavedDraft(token, draft.messageDraftId)) setConfirmReplace(true); else store();
      }} type="button">暂存草稿</button> : null}
      {confirmReplace ? <Modal open title="替换已暂存的交办草稿？" okText="替换并暂存" cancelText="保留原草稿"
        onCancel={() => setConfirmReplace(false)} onOk={() => { setConfirmReplace(false); store(); }}>
        当前会话只能暂存一份交办草稿。替换后，原草稿的内容将被覆盖。
      </Modal> : null}
      {notice ? <p aria-label="交办状态" className={styles.notice} data-tone={noticeError ? 'error' : 'ok'} role={noticeError ? 'alert' : 'status'}>{notice}</p> : null}
      {/* 刷新后本页不记得上一次提交有没有成功，所以核对的去处一直写在这里。 */}
      <p className={styles.asideNote}>发布前请核对要求与目标。草稿仅在本次会话内暂存，刷新后需到工作事项核对先前发布结果。 <Link to="/work-objects">核对工作事项</Link></p>
    </aside>
  </div>;
}
