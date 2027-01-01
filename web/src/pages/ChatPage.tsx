/// <reference types="vite/client" />

import { useRunTiming } from '../features/browser/useRunTiming';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, KeyboardEvent } from 'react';
import { useMutation } from '@tanstack/react-query';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { Alert, Button, Checkbox, Drawer, Space, Typography } from 'antd';
import { ConfirmCard } from '../components/ConfirmCard';
import { RecordsList } from '../components/RecordsList';
import { ChatProgressPanel } from '../features/chat-progress/ChatProgressPanel';
import {
  MultiSourceResultCard,
  type MultiSourceBranchContinuationResult,
} from '../features/chat-progress/MultiSourceResultCard';
import { Desk, HomeCustomizeBar } from '../features/desk/Desk';
import { MemoCard } from '../features/desk/DeskMemoCard';
import type { OldNotificationItem, OldNotificationsSnapshot } from '../features/desk/deskData';
import { useHomeLayoutStore } from '../features/desk/homeLayout';
import { DeliveryComposerButton } from '../features/messages/DeliveryComposer';
import { BroadcastDrawer } from '../features/messages/im/BroadcastDrawer';
import { ChatBroadcastCard } from '../features/messages/im/ChatBroadcastCard';
import { OLD_MAX_FILES, OLD_MAX_FILE_BYTES } from '../features/messages/im/broadcastEngine';
import {
  createLocalFileEntry,
  formatBytes,
  registerLiveBroadcastBatch,
  type LiveBroadcastBatchScope,
  type LocalFileEntry,
} from '../features/messages/im/useBroadcastController';
import { safeNotificationLink, targetKey, useEMobile } from '../features/messages/emobile/store';
import { randomUuid } from '../shared/lib/randomUuid';
import { Icon } from '../shared/ui/Icon';
import { ApiError, isDFormCollectionError } from '../api/mutator';
import {
  hasRestrictedOrClarificationBranch,
  multiSourceNormalSummaryText,
} from '../contracts/multiSourceResult';
import {
  incompatibleResponse,
  projectHistoryReply,
  projectResponse,
  projectTextResponse,
  isRecord,
  isTemporaryChatReply,
  safeCopyableAnswerText,
  visibleAssistantText,
  type PresentationKind,
  type ProjectedResponse,
  type DFormCollectionReference,
} from '../contracts/runtimeProjection';
import { projectRequestError } from '../contracts/runtimeRequestError';
import { userActionOutcomeMessages } from '../contracts/userActionOutcome';
import { fieldLabel, targetSystemLabels } from '../contracts/businessLabels';
import {
  describeDeskContext,
  isPersistableNormalDeskContext,
  isSensitiveDeskContext,
  parseDeskMemoEntry,
} from '../contracts/deskContext';
import type { SourceBranchView } from '../contracts/multiSourceResult';
import { compareBrowserRunUpdate } from '../contracts/browserRunProjection';
import { continueSourceBranch } from '../features/chat-progress/continueSourceBranch';
import { chatProgressHeadline, useChatProgress } from '../features/chat-progress/useChatProgress';
import { BrowserRunCard } from '../features/browser/BrowserRunCard';
import { ReportJobCard } from '../features/background-jobs/ReportJobCard';
import { SheetFillPlanCard } from '../features/background-jobs/SheetFillPlanCard';
import { UserSkillCard } from '../features/my-skills/UserSkillCard';
import { MySkillsPanel } from '../features/my-skills/MySkillsPanel';
import { SkillMentionList, SkillMentionTag } from '../features/my-skills/SkillMention';
import {
  useSkillMention, type MentionResolution, type SkillSelection,
} from '../features/my-skills/useSkillMention';
import {
  forgetPendingSheetFill,
  loadPendingSheetFills,
  type PendingSheetFill,
} from '../features/background-jobs/sheetFill';
import { recoveryScopeOf } from '../features/background-jobs/recoveryStorage';
import {
  forgetReportJob,
  loadReportJobs,
  rememberReportJob,
} from '../features/background-jobs/reportJob';
import {
  BrowserFillStopHistoryNotice,
  BrowserHandoffComposerNotice,
  BrowserHandoffPanel,
  FILL_STOP_HISTORY_STATUS_LABEL,
} from '../features/browser/BrowserHandoffPanel';
import {
  cancelBrowserRun,
  decideBrowserFillStop,
  isActiveHandoff,
  isBrowserUnconfirmed,
  isRuntimeSessionBusy,
  parseBrowserAccepted,
  parseBrowserPending,
  readBrowserRun,
  SESSION_BUSY_NOTICE,
  submitBrowserMessage,
  submitOrdinaryBrowserCapableMessage,
  writePreviewFields,
  type BrowserAccepted,
  type BrowserFillFields,
  type BrowserRunRead,
} from '../features/browser/api';
import {
  clearBrowserAccepted,
  loadBrowserAccepted,
  parseBrowserOwnerScope,
  parseBrowserSkillId,
  saveBrowserAccepted,
  type BrowserOwnerScope,
} from '../features/browser/acceptedStore';
import {
  handleActionApiV1RuntimeActionPost,
  handleApiV1RuntimeHandlePost,
} from '../generated/runtime/runtime';
import type { DeskChatContext, UserAction } from '../generated/runtime/runtime.schemas';
import type {
  ConversationMessages,
  ConversationSummary,
} from '../generated/conversations/conversations.schemas';
import { ConversationHistory } from '../features/chat-history/ConversationHistory';
import { useRefreshConversations } from '../features/chat-history/useConversations';
import {
  COLLECTION_LOST_NOTICE,
  HISTORY_UNAVAILABLE_NOTICE,
  isViewOnlyConversation,
  SESSION_NOT_FOUND_NOTICE,
  useAIDockStore,
  VIEW_ONLY_NOTICE,
} from '../stores/aiDockStore';
import { useAuthStore } from '../stores/authStore';
import type { PendingImBroadcast } from '../stores/imBroadcastHandoff';
import {
  chatReplyDispatchText,
  NEW_DISPATCH_HREF,
  pendingDispatchMessage,
} from '../stores/messageDispatchHandoff';
import { useDraftSession } from '../stores/sessionDraftStore';
import {
  currentIdentityPending, requestIdentityRecheck, useIdentityPending, useIdentityQuery,
} from '../app/identity';
import {
  clearChatRequestInFlight,
  markChatRequestInFlight,
  useReauthSkillSelection,
} from '../app/reauthRestore';
import { ChatAttachmentBar } from '../features/chat-upload/ChatAttachmentBar';
import {
  attachmentDownloadUrl,
  CHAT_ATTACHMENT_LIMIT,
  chatUploadMessage,
  isChatAttachmentRejection,
} from '../features/chat-upload/chatUploadApi';
import {
  isUploadedInAuthGeneration,
  useChatAttachments,
} from '../features/chat-upload/useChatAttachments';
import { ChatWorkbookBar } from '../features/sheet-workbench/ChatWorkbookBar';
import { SheetFillResultCard } from '../features/sheet-workbench/SheetFillResultCard';
import { useSessionWorkbook } from '../features/sheet-workbench/useSessionWorkbook';
import type { ChatAttachment } from '../stores/aiDockStore';
import { AnswerText } from '../shared/ui/AnswerText';
import styles from './ChatPage.module.css';

const { Text } = Typography;
const USER_SKILL_REF_NOT_ALLOWED = 'user_skill_ref_not_allowed';
// Only error codes proven to be emitted by /api/v1/runtime/handle before runtime acceptance
// (generic proxy 503, gateway 400 or unknown/post-execution errors stay unconfirmed).
const PRE_ACCEPTANCE_422_CODES = new Set([
  'runtime_request_input_invalid',
  'im_source_combination_invalid',
  'desk_context_combination_invalid',
  'source_reference_combination_invalid',
  'collection_not_found',
  'adapter_payload_invalid',
]);
const PRE_ACCEPTANCE_503_CODES = new Set([
  'runtime_unavailable',
  'im_not_enabled',
  'source_reference_unavailable',
  'desk_memo_unavailable',
]);

const EMPTY_REPORT_JOB_IDS: readonly string[] = [];
const MAX_LOCAL_IM_FILENAME_CHARS = 120;

function validLocalImFilename(name: string): string | null {
  const trimmed = name.trim();
  if (!trimmed || Array.from(trimmed).length > MAX_LOCAL_IM_FILENAME_CHARS) return null;
  for (let i = 0; i < trimmed.length; i += 1) {
    const code = trimmed.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) return null;
  }
  return trimmed;
}

interface ChatPageProps {
  /** A trusted server configuration must supply the one published skill ID. */
  browserSkillId?: string;
}

interface BrowserTarget {
  readonly accepted: BrowserAccepted;
  readonly conversationId: string;
  readonly owner: BrowserOwnerScope;
  readonly authGeneration: number;
  readonly requestGeneration: number;
  readonly originalSubmission: ChatSubmission | null;
}

interface ChatSubmission {
  /** Frozen when the message is sent; retries never read the attachment bar again. */
  readonly attachments: readonly ChatAttachment[];
  /** Frozen local IM files staged for this ordinary turn (never uploaded to AI). */
  readonly localBroadcastFiles: readonly LocalFileEntry[];
  readonly collection: DFormCollectionReference | null;
  readonly boundSessionId: string | null;
  readonly requestId: string;
  readonly owner: BrowserOwnerScope | null;
  readonly message: string;
  readonly sessionId: string;
  readonly authGeneration: number;
  /** The dock store's conversation generation when it was sent (see aiDockStore). */
  readonly conversationGeneration: number;
  /** The saved flow the user named with `$` and its span in the message; frozen with it. */
  readonly userSkill: SkillSelection | null;
  /** Non-credential card controls attached to this ordinary turn; frozen on send. */
  readonly deskContext: DeskChatContext | null;
  /** True when the submitted draft originated from a restricted/temporary prefill. */
  readonly restrictedDraft: boolean;
  /** Whether this ordinary turn declares `chat_progress_v1` + `chat_progress_v2`. */
  readonly enableChatProgress: boolean;
  /** Whether this ordinary turn allows in-place IM broadcast proposal cards. */
  readonly enableImBroadcastCard: boolean;
  readonly browser: null | {
    readonly skillId: string;
    readonly requestId: string;
    readonly owner: BrowserOwnerScope;
  };
}

function buildBroadcastClientCapabilities(submission: ChatSubmission): Record<string, unknown> {
  if (!submission.enableImBroadcastCard) return {};
  const localNames = submission.localBroadcastFiles
    .map((entry) => validLocalImFilename(entry.file.name))
    .filter((name): name is string => name !== null)
    .slice(0, OLD_MAX_FILES);
  return {
    im_broadcast_card_v1: true,
    im_broadcast_org_v1: true,
    ...(localNames.length > 0 ? { im_broadcast_local_files: localNames } : {}),
  };
}

function BrowserRunMonitor({
  target, onTerminal, onHandoff, fillStopMode = false, onRecoverOriginal, recovering, recoveryRevision,
}: {
  target: BrowserTarget;
  onTerminal: (terminal: boolean) => void;
  /** Sealed and not terminal (§8.4): the page may release ordinary chat, never D submission. */
  onHandoff: (active: boolean) => void;
  fillStopMode?: boolean;
  onRecoverOriginal: (() => void) | null;
  recovering: boolean;
  recoveryRevision: number;
}) {
  const [read, setRead] = useState<BrowserRunRead | null>(null);
  const [pollError, setPollError] = useState(false);
  const [readFailure, setReadFailure] = useState<{ status: number | null; code: string }>({
    status: null, code: 'browser_read_failed',
  });
  const [refresh, setRefresh] = useState(0);
  const [deciding, setDeciding] = useState(false);
  const currentRead = useRef<BrowserRunRead | null>(null);
  const cancelRequest = useRef<AbortController | null>(null);
  const live = useRef(true);
  const {
    armed: timingArmed,
    setArmed: setTimingArmed,
    snapshot: timingSnapshot,
    onDecision: onTimingDecision,
    record: recordTiming,
  } = useRunTiming();

  const applyRead = useCallback((incoming: BrowserRunRead): boolean | null => {
    if (!live.current) return null;
    const decision = compareBrowserRunUpdate(currentRead.current?.run ?? null, incoming.run, {
      taskId: target.accepted.task_id,
      runId: target.accepted.run_id,
      requestGeneration: target.requestGeneration,
      currentGeneration: target.requestGeneration,
    });
    if (decision === 'apply' || decision === 'noop') {
      currentRead.current = incoming;
      setRead(incoming);
      setPollError(false);
      setReadFailure({ status: null, code: 'browser_read_failed' });
      onHandoff(isActiveHandoff(incoming));
      const terminal = incoming.run.result !== null;
      const cleanupPending = fillStopMode && incoming.run.result?.cleanup === 'pending';
      if (incoming.handoff && !terminal) recordTiming('handoff_observed');
      if (cleanupPending) recordTiming('cleanup_pending');
      if (terminal) recordTiming(cleanupPending ? 'terminal_cleanup_pending' : 'terminal');
      if (terminal && !cleanupPending) onTerminal(true);
      return terminal && !cleanupPending;
    } else if (decision === 'conflict') {
      recordTiming('state_conflict');
      setRead(null);
      setPollError(true);
      return null;
    }
    return false;
  }, [target, onTerminal, onHandoff, fillStopMode, recordTiming]);

  useEffect(() => {
    live.current = true;
    setReadFailure({ status: null, code: 'browser_read_failed' });
    let attempts = 0;
    let timeouts = 0;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const controller = new AbortController();
    // D: 15-minute confirmation window + 1800-second supervisor and cleanup.
    const startedAt = performance.now();
    let deadline = startedAt + (fillStopMode ? 2_880_000 : 180_000);
    let handoffDeadline: string | null = null;
    let deadlineTimer: ReturnType<typeof setTimeout> | undefined;
    const armDeadline = () => {
      clearTimeout(deadlineTimer);
      deadlineTimer = setTimeout(() => { controller.abort(); setPollError(true); },
        Math.max(0, deadline - performance.now()));
    };
    armDeadline();
    const poll = async () => {
      if (!live.current || controller.signal.aborted) return;
      if (++attempts > Math.ceil((deadline - startedAt) / 2000) || performance.now() >= deadline) {
        clearTimeout(deadlineTimer);
        controller.abort();
        setPollError(true);
        return;
      }
      try {
        const response = await readBrowserRun(
          target.accepted.task_id, target.accepted.run_id,
          target.conversationId, controller.signal,
        );
        if (!live.current || controller.signal.aborted) return;
        timeouts = 0;
        if (applyRead(response) !== false) {
          clearTimeout(deadlineTimer);
          return;
        }
        if (currentRead.current === response && response.handoff != null
            && response.handoff.deadline !== handoffDeadline) {
          // §9.1: once sealed, observe for (deadline - sealed_at) + 180 s of monotonic time. Both
          // instants are server clock, so a fast or slow client clock cannot shorten observation.
          // Stopping observation is never a release.
          handoffDeadline = response.handoff.deadline;
          const sealedMs = Math.max(0, Date.parse(handoffDeadline) - Date.parse(response.handoff.sealed_at));
          deadline = performance.now() + sealedMs + 180_000;
          armDeadline();
        }
        timer = setTimeout(() => { void poll(); }, 2000);
      } catch (error) {
        if (live.current && !controller.signal.aborted && error instanceof Error
            && error.message === 'browser_read_timeout' && ++timeouts <= 3) {
          // A slow read keeps the last state (and an open remote screen) and reads again.
          timer = setTimeout(() => { void poll(); }, 2000);
          return;
        }
        if (live.current && !controller.signal.aborted) {
          clearTimeout(deadlineTimer);
          recordTiming('poll_failed');
          setRead(null);
          setPollError(true);
          const code = error instanceof ApiError && [
            'browser_write_preparation_invalid', 'browser_run_projection_invalid',
            'browser_chat_unavailable', 'session_not_found', 'browser_run_not_found',
            'authentication_required', 'browser_target_stale',
          ].includes(error.code) ? error.code
            : (error instanceof DOMException && error.name === 'AbortError')
              || (error instanceof Error && error.message === 'browser_read_timeout') ? 'browser_read_aborted'
              : error instanceof Error && error.message === 'browser_run_response_invalid'
                ? 'browser_run_response_invalid' : 'browser_read_failed';
          setReadFailure({ status: error instanceof ApiError ? error.status : null, code });
        }
      }
    };
    void poll();
    return () => {
      clearTimeout(deadlineTimer);
      live.current = false;
      controller.abort();
      cancelRequest.current?.abort();
      if (timer !== null) clearTimeout(timer);
    };
  }, [target, refresh, applyRead, fillStopMode, recoveryRevision, recordTiming]);

  const onCancel = async (taskId: string, runId: string) => {
    if (!live.current || taskId !== target.accepted.task_id
        || runId !== target.accepted.run_id) return;
    recordTiming('cancel_click');
    const controller = new AbortController();
    cancelRequest.current = controller;
    try {
      const response = await cancelBrowserRun(
        taskId, runId, target.conversationId, controller.signal,
      );
      recordTiming('cancel_response');
      if (live.current && !controller.signal.aborted && applyRead(response) === null) {
        throw new Error('browser_run_update_conflict');
      }
    } finally {
      if (cancelRequest.current === controller) cancelRequest.current = null;
    }
  };

  const onDecide = async (decision: 'confirmed' | 'rejected') => {
    if (!live.current || deciding || read?.writePreview == null) return;
    onTimingDecision(decision);
    setDeciding(true);
    const controller = new AbortController();
    cancelRequest.current = controller;
    try {
      const incoming = await decideBrowserFillStop(target.accepted.task_id, target.accepted.run_id,
        target.conversationId, decision, controller.signal);
      if (live.current && !controller.signal.aborted) {
        if (decision === 'confirmed') recordTiming('confirm_response');
        applyRead(incoming);
        setRefresh((value) => value + 1);
      }
    } catch {
      if (decision === 'confirmed') {
        recordTiming(!live.current || controller.signal.aborted ? 'confirm_aborted' : 'confirm_failed');
      }
      if (live.current && !controller.signal.aborted) setPollError(true);
    } finally {
      if (cancelRequest.current === controller) cancelRequest.current = null;
      if (live.current) setDeciding(false);
    }
  };

  const devTimingSummary = import.meta.env.DEV && timingSnapshot ? (
    <details
      data-run-timing-summary="1"
      data-timing-status={timingSnapshot.status}
      data-timing-stop-reason={timingSnapshot.stopReason ?? ''}
      data-timing-count={String(timingSnapshot.events.length)}
      data-timing-truncated={timingSnapshot.truncated ? '1' : '0'}
      style={{ marginTop: 8, fontSize: 12, opacity: 0.88 }}
    >
      <summary style={{ cursor: 'pointer', userSelect: 'none' }}>
        {`仅本次计时(DEV) status=${timingSnapshot.status} stop=${timingSnapshot.stopReason ?? 'none'} count=${timingSnapshot.events.length}${timingSnapshot.truncated ? ' truncated=1' : ''}`}
      </summary>
      <ol data-timing-events="1" style={{ margin: '6px 0 0', paddingLeft: 18, fontFamily: 'monospace' }}>
        {timingSnapshot.events.map((entry, idx) => (
          <li
            key={`${idx}-${entry.event}`}
            data-timing-event={entry.event}
            data-timing-ms={String(entry.ms)}
          >
            {`${entry.event}: ${entry.ms}ms`}
          </li>
        ))}
      </ol>
    </details>
  ) : null;

  if (read === null) {
    return (
      <>
        {pollError ? (
          <Alert type="warning" showIcon title="无法读取浏览器任务"
            description={`HTTP：${readFailure.status ?? '未取得'}；错误码：${readFailure.code}`}
            action={<Button onClick={() => setRefresh((value) => value + 1)}>重试读取</Button>} />
        ) : <p role="status">正在读取浏览器任务…</p>}
        {devTimingSummary}
      </>
    );
  }
  const handoff = fillStopMode ? read.handoff ?? null : null;
  // §9.4: an M2 D `completed` run means "filled and stopped", not a confirmed submission.
  const fillStopHistory = fillStopMode && read.run.status === 'completed' && handoff === null;
  // §9.1 pre-seal: "running" copy only once the window is really being filled (not while the write
  // confirmation is pending or missing); other pre-seal failures keep the existing card.
  const awaitingStart = handoff === null && read.run.status === 'running'
    && (read.writePreview != null || read.run.progress?.phase === 'queued');
  const panelShown = fillStopMode && !fillStopHistory && !awaitingStart;
  const panelCopy = panelShown && (handoff !== null || read.run.status === 'running'
    || read.run.status === 'cancelled');
  // §9.1: a sealed handoff that ended failed/cancelled — the panel says "协助已结束"; the card only
  // shows a neutral label. Unsealed failures keep the card's original notices.
  const handoffEnded = handoff !== null && read.run.result !== null
    && (read.run.status === 'failed' || read.run.status === 'cancelled');
  const fillFailedNotSent = fillStopMode && handoff === null && read.run.status === 'failed'
    && read.run.result?.effect === 'not_sent' && read.fillStop != null
    && read.fillStop.execution_status === 'failed'
    && read.fillStop.completed_fields.length === 0 && read.fillStop.submit_actions === 0
    && read.fillStop.field_checks.category !== true
    && read.fillStop.field_checks.position !== true
    && read.fillStop.field_checks.description !== true;
  return (
    <div>
      {fillStopMode && read.run.progress?.phase === 'queued' && read.run.result === null
        && !read.run.cancel.requested && read.writePreview == null ? (
          <Alert type="warning" showIcon title="尚未取得可用的填写确认"
            description={onRecoverOriginal === null
              ? '当前页面缺少原请求信息，可继续读取或取消原任务。'
              : '可检查原请求并补齐确认准备，继续使用当前任务。'}
            action={<Button disabled={recovering || onRecoverOriginal === null} loading={recovering}
              onClick={() => onRecoverOriginal?.()}>恢复原任务确认</Button>} />
        ) : null}
      {read.writePreview != null ? (
        <Alert type="warning" showIcon title="确认执行操作吗？即将执行工单报修流程"
          description={<FillConfirmationFields fields={writePreviewFields(read)} />}
          action={<Space>
            {import.meta.env.DEV ? (
              <label
                data-run-timing-toggle="1"
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 4,
                  fontSize: 12,
                  cursor: deciding ? 'not-allowed' : 'pointer',
                  userSelect: 'none',
                }}
              >
                <input
                  type="checkbox"
                  checked={timingArmed}
                  disabled={deciding}
                  onChange={(e) => setTimingArmed(e.target.checked)}
                />
                <span>仅本次计时</span>
              </label>
            ) : null}
            <Button disabled={deciding} onClick={() => { void onDecide('rejected'); }}>拒绝</Button>
            <Button type="primary" loading={deciding} onClick={() => { void onDecide('confirmed'); }}>确认填写</Button>
          </Space>} />
      ) : null}
      <BrowserRunCard
        parsedView={read.run}
        taskId={target.accepted.task_id}
        runId={target.accepted.run_id}
        requestGeneration={target.requestGeneration}
        currentGeneration={target.requestGeneration}
        resultValue={read.fillStop == null ? read.value : null}
        statusLabel={fillStopHistory ? FILL_STOP_HISTORY_STATUS_LABEL : undefined}
        handoffEnded={handoffEnded}
        // A sealed run ends through the panel's "结束协助" (same endpoint), not the card button.
        onCancel={handoff === null && !(panelShown && read.run.status === 'running') ? onCancel : undefined}
      />
      {panelShown ? (
        // Sealed or pre-seal D card (§9.1); the panel decides what a null handoff shows.
        <BrowserHandoffPanel run={read.run} handoff={handoff}
          onTimingEvent={import.meta.env.DEV ? recordTiming : undefined}
          screen={{ taskId: target.accepted.task_id, runId: target.accepted.run_id,
            sessionId: target.conversationId }}
          onEndAssist={() => onCancel(target.accepted.task_id, target.accepted.run_id)} />
      ) : null}
      {panelCopy ? null : fillStopHistory ? <BrowserFillStopHistoryNotice /> : read.fillStop != null ? (
        <Alert showIcon type={read.run.status === 'completed' && read.run.result?.verification === 'verified'
          && read.fillStop.verification === 'verified' ? 'success' : 'warning'}
          title={read.run.status === 'completed' && read.run.result?.verification === 'verified' && read.fillStop.verification === 'verified'
            ? '三项已填写并核验，已停止'
            : fillFailedNotSent ? '报修填写未完成，未发送报修字段填写操作' : '填写任务状态已回传'}
          description={(fillFailedNotSent
            ? '报修填写未完成，未发送报修字段填写操作。类别：未填写；位置：未填写；描述：未填写。'
            : `类别：${read.fillStop.field_checks.category === true ? '匹配' : '未核验通过'}；`
              + `位置：${read.fillStop.field_checks.position === true ? '匹配' : '未核验通过'}；`
              + `描述：${read.fillStop.field_checks.description === true ? '匹配' : '未核验通过'}。`)
            + `耗时 ${read.fillStop.seconds.toFixed(3)} 秒；状态码 ${read.fillStop.error_code}。`
            + (read.fillStop.cleanup_confirmed ? '' : ' 执行连接清理仍待核验。')} />
      ) : null}
      {devTimingSummary}
      {pollError ? (
        <Alert type="warning" showIcon title="浏览器任务更新暂不可用"
          description={`HTTP：${readFailure.status ?? '未取得'}；错误码：${readFailure.code}`}
          action={<Button onClick={() => setRefresh((value) => value + 1)}>重试读取</Button>} />
      ) : null}
    </div>
  );
}

const presentationLabels: Record<PresentationKind, string> = {
  unconfirmed: '提交待确认',
  completed: '办理完成',
  cancelled: '已取消',
  confirmation_invalidated: '确认已失效',
  clarification: '需要补充范围',
  confirmation: '需要确认',
  binding: '需要账号绑定',
  denied: '请求被拒绝',
  unavailable: '暂不可办理',
  failed: '办理失败',
  incompatible: '响应不可用',
  csrf: '安全校验失败',
  session: '会话不可用',
  validation: '请求需调整',
  service: '服务不可用',
  network: '网络异常',
  request_error: '请求失败',
};

function unconfirmedSubmission(): ProjectedResponse {
  return {
    role: 'assistant', text: '提交结果尚未确认，可使用原请求继续检查。',
    presentationKind: 'unconfirmed', responseId: null, confirm: null, records: null, actionOutcome: null,
  };
}

/** 没有办成的那几类；用于提醒用户「这不是没有数据，是这一条没办成」。 */
const UNSUCCESSFUL_KINDS: ReadonlySet<PresentationKind> = new Set<PresentationKind>([
  'denied',
  'unavailable',
  'failed',
  'incompatible',
  'csrf',
  'session',
  'validation',
  'service',
  'network',
  'request_error',
]);

const COLLECTION_UPDATED_NOTICE = '原追问已更新，请按最新的追问补充信息。';

/** 快捷指令：没有对话时排在输入框上方，点一下把这句话填进输入框。副说明是悬停提示。 */

const STARTER_PROMPTS = [
  {
    key: 'today',
    label: '我今天有什么要办的？',
    description: '查 OA 待办，按截止时间排',
  },
  {
    key: 'due-soon',
    label: '有没有快到期的事？',
    description: '只看 48 小时内到期的',
  },
  {
    key: 'messages',
    label: '最近有什么系统消息？',
    description: '查 OA 系统消息',
  },
  {
    key: 'capabilities',
    label: '你能帮我做什么？',
    description: '看看我现在会哪些事',
  },
] as const;

/** The three values the confirmation fills, under the D manifest's business names. */
function FillConfirmationFields({ fields }: { fields: BrowserFillFields | null }) {
  if (fields === null) return <Text type="secondary">暂时无法显示填写内容。</Text>;
  return (
    <dl className={styles.fillFields}>
      {(['category', 'position', 'description'] as const).map((key) => (
        <div key={key}>
          <dt>{fieldLabel(key)}</dt>
          <dd>{fields[key]}</dd>
        </div>
      ))}
    </dl>
  );
}

function AssistantDetails({
  entry,
  onAction,
  terminalNotice,
  busy,
  sessionId,
  onContinueBranch,
  onClarifyScope,
}: {
  entry: ProjectedResponse;
  onAction: (action: UserAction) => Promise<void>;
  terminalNotice: string | null;
  busy: boolean;
  sessionId: string | null;
  onContinueBranch: (branchId: string, reference: string) => Promise<MultiSourceBranchContinuationResult>;
  onClarifyScope: (branch: SourceBranchView) => void;
}) {
  if (entry.presentationKind === 'clarification') {
    return (
      <Text className={styles.guidance}>
        {entry.dFormCollection !== undefined
          ? '请按上方提示补充缺少的信息。'
          : '请将原请求与明确范围一起完整重述为一条新请求。'}
      </Text>
    );
  }
  if (entry.presentationKind === 'binding' && entry.targetSystem) {
    return (
      <>
        <Text className={styles.guidance}>
          目标系统：{targetSystemLabels[entry.targetSystem]}
        </Text>
        {entry.mcpAuthorizationPath && <a href={entry.mcpAuthorizationPath}>去授权</a>}
        {(entry.targetSystem === 'oa' || entry.targetSystem === 'u8') && (
          <Link to="/settings/bindings">去绑定</Link>
        )}
        {entry.targetSystem === 'zhyw' && <Link to="/apps">去软件中心绑定</Link>}
      </>
    );
  }
  return (
    <>
      {entry.mcpRecoveryPath && <a href={entry.mcpRecoveryPath}>查看原操作并恢复</a>}
      {entry.actionOutcome === null ? null : (
        <Text strong className={styles.outcomeNotice}>
          {userActionOutcomeMessages[entry.actionOutcome]}
        </Text>
      )}
      {entry.multiSource === undefined ? null : (
        <MultiSourceResultCard
          disabled={busy}
          onClarifyScope={onClarifyScope}
          onContinueBranch={onContinueBranch}
          result={entry.multiSource}
          sessionId={sessionId}
        />
      )}
      {entry.confirm === null ? null : (
        <ConfirmCard
          confirm={entry.confirm}
          responseId={entry.responseId}
          onAction={onAction}
          terminalNotice={terminalNotice}
        />
      )}
      {entry.records === null ? null : <RecordsList records={entry.records} />}
    </>
  );
}

/** 轻量复制按钮：点击复制助手回复纯文本，1.8s 内展示「已复制」状态。 */
function CopyAnswerButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => () => {
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
  }, []);

  const handleCopy = () => {
    const markCopied = () => {
      setCopied(true);
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => {
        setCopied(false);
        timerRef.current = null;
      }, 1800);
    };
    const fallbackCopy = () => {
      try {
        const el = document.createElement('textarea');
        el.value = text;
        el.setAttribute('readonly', '');
        el.style.position = 'fixed';
        el.style.left = '-9999px';
        document.body.appendChild(el);
        el.select();
        const ok = document.execCommand('copy');
        document.body.removeChild(el);
        if (ok) markCopied();
      } catch {
        // 忽略受限剪贴板环境错误
      }
    };
    if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      void navigator.clipboard.writeText(text).then(markCopied, fallbackCopy);
    } else {
      fallbackCopy();
    }
  };

  return (
    <button
      aria-label={copied ? '已复制' : '复制回复'}
      className={styles.actionBtn}
      data-copied={copied ? 'true' : 'false'}
      onClick={handleCopy}
      type="button"
    >
      <Icon name={copied ? 'check' : 'copy'} size={13} strokeWidth={copied ? 2.2 : 1.9} />
      <span>{copied ? '已复制' : '复制'}</span>
    </button>
  );
}

/** A reply restored from saved history: outcome, card summary and records, nothing to operate. */
function HistoryDetails({ entry }: { entry: ProjectedResponse }) {
  return (
    <>
      {entry.actionOutcome === null ? null : (
        <Text strong className={styles.outcomeNotice}>
          {userActionOutcomeMessages[entry.actionOutcome]}
        </Text>
      )}
      {entry.multiSource === undefined ? null : (
        <MultiSourceResultCard readOnly result={entry.multiSource} />
      )}
      {entry.cardSummary === undefined ? null : <Text type="secondary">{entry.cardSummary}</Text>}
      {entry.records === null ? null : <RecordsList records={entry.records} />}
    </>
  );
}

export default function ChatPage({ browserSkillId }: ChatPageProps) {
  const location = useLocation();
  const navigate = useNavigate();
  const draftSession = useDraftSession();
  const memoEntryState: unknown = isRecord(location.state) ? location.state.deskMemoEntry : undefined;
  const memoEntry = useMemo(() => isRecord(memoEntryState)
    ? parseDeskMemoEntry(memoEntryState.operation, memoEntryState.memoId)
    : null, [memoEntryState]);
  const closeMemoEntry = useCallback(() => navigate(
    { pathname: location.pathname, search: location.search, hash: location.hash }, { replace: true },
  ), [navigate, location.pathname, location.search, location.hash]);
  const [inlineBroadcast, setInlineBroadcast] = useState<{
    readonly draft: PendingImBroadcast;
    readonly scope: LiveBroadcastBatchScope;
  } | null>(null);
  const openInlineBroadcast = useCallback((payload: Omit<PendingImBroadcast, 'id'>) => {
    if (memoEntryState !== undefined) closeMemoEntry();
    const auth = useAuthStore.getState();
    const dock = useAIDockStore.getState();
    setInlineBroadcast({
      draft: { id: randomUuid(), ...payload },
      scope: {
        authGeneration: auth.generation,
        sessionId: dock.sessionId,
        conversationGeneration: dock.conversationGeneration,
      },
    });
  }, [memoEntryState, closeMemoEntry]);
  useEffect(() => {
    if (memoEntryState !== undefined) setInlineBroadcast(null);
  }, [memoEntryState]);
  const draft = useAIDockStore((state) => state.draft);
  const draftRestricted = useAIDockStore((state) => state.draftRestricted);
  const imSource = useAIDockStore((state) => state.imSource);
  const pendingDeskContext = useAIDockStore((state) => state.pendingDeskContext);
  const setPendingDeskContext = useAIDockStore((state) => state.setPendingDeskContext);
  const transcript = useAIDockStore((state) => state.transcript);
  const draftAttachments = useAIDockStore((state) => state.draftAttachments);
  const deliveryAttachments = useMemo(() => [...new Map([
    ...transcript.flatMap((entry) => entry.role === 'user' ? entry.attachments ?? [] : []),
    ...draftAttachments,
  ].map((attachment) => [attachment.artifact_id, attachment])).values()], [transcript, draftAttachments]);
  const currentSessionId = useAIDockStore((state) => state.sessionId);
  const conversationGeneration = useAIDockStore((state) => state.conversationGeneration);
  // A saved conversation opened from history: account-wide recovery cards belong elsewhere.
  const activeSavedConversation = useAIDockStore((state) => state.savedConversation !== null
    && state.savedConversation.sessionId === state.sessionId ? state.savedConversation : null);
  const viewingSaved = activeSavedConversation !== null;
  const currentHistoryId = activeSavedConversation?.historyId ?? null;
  const savedReportJobIds = activeSavedConversation?.reportJobIds ?? EMPTY_REPORT_JOB_IDS;
  const viewOnly = useAIDockStore(isViewOnlyConversation);
  const appendTranscript = useAIDockStore((state) => state.appendTranscript);
  const setDraft = useAIDockStore((state) => state.setDraft);
  const startNewSession = useAIDockStore((state) => state.startNewSession);
  const confirmationResults = useAIDockStore((state) => state.confirmationResults);
  const confirmationNotice = (responseId: string | null) => {
    const outcome = responseId === null ? undefined : confirmationResults[responseId];
    return outcome === undefined ? null : userActionOutcomeMessages[outcome];
  };
  const identityQuery = useIdentityQuery();
  const { data: me } = identityQuery;
  const authStatus = useAuthStore((state) => state.status);
  const authGeneration = useAuthStore((state) => state.generation);
  // Another tab is logging in or out: the overlay covers the page and sending waits.
  const identityPending = useIdentityPending();
  const identitySwitching = identityPending === 'switching';
  const browserOwner = useMemo(() => parseBrowserOwnerScope(me), [me]);
  const meSkillId = useMemo(() => parseBrowserSkillId(me), [me]);
  const activeSkillId = meSkillId !== null
    && (browserSkillId === undefined || browserSkillId === meSkillId) ? meSkillId : null;
  const browserAvailable = authStatus === 'authenticated'
    && browserOwner !== null && activeSkillId !== null;
  const requestMetadataReady = authStatus === 'authenticated' && identityQuery.isSuccess
    && me?.authenticated === true && (me.browser_skill_id == null || browserAvailable);
  const [browserOptIn, setBrowserOptIn] = useState(false);
  const chatAttachments = useChatAttachments();
  const [attachmentsToggled, setAttachmentsToggled] = useState(false);
  const [localBroadcastFiles, setLocalBroadcastFiles] = useState<LocalFileEntry[]>([]);
  const localBroadcastFilesRef = useRef<LocalFileEntry[]>(localBroadcastFiles);
  localBroadcastFilesRef.current = localBroadcastFiles;
  const [localBroadcastFileNotice, setLocalBroadcastFileNotice] = useState<string | null>(null);
  const localBroadcastFileInputRef = useRef<HTMLInputElement>(null);
  const turnTempInfo = useMemo(() => {
    const temporaryEntryIndices = new Set<number>();
    const restrictedArtifactIds = new Set<string>();

    let turnUserIndex: number | null = null;
    let turnAssistantIndices: number[] = [];
    let turnTemporary = false;

    const flushTurn = () => {
      if (!turnTemporary) return;
      if (turnUserIndex !== null) {
        const userEntry = transcript[turnUserIndex];
        if (userEntry?.role === 'user' && userEntry.attachments) {
          for (const item of userEntry.attachments) {
            restrictedArtifactIds.add(item.artifact_id);
          }
        }
      }
      for (const assistantIdx of turnAssistantIndices) {
        temporaryEntryIndices.add(assistantIdx);
      }
    };

    transcript.forEach((entry, index) => {
      if (entry.role === 'user') {
        flushTurn();
        turnUserIndex = index;
        turnAssistantIndices = [];
        turnTemporary = entry.temporaryTurn === true || entry.ephemeralTurn === true;
      } else {
        turnAssistantIndices.push(index);
        if (isTemporaryChatReply(entry)) {
          turnTemporary = true;
        }
      }
    });
    flushTurn();

    return { temporaryEntryIndices, restrictedArtifactIds };
  }, [transcript]);
  const broadcastAttachments = useMemo(() => {
    if (viewOnly) return [];
    const candidates: ChatAttachment[] = [];
    for (const entry of transcript) {
      if (entry.role !== 'user' || entry.readOnly === true || !entry.attachments?.length) continue;
      candidates.push(...entry.attachments);
    }
    if (!draftRestricted && imSource === null) {
      candidates.push(...draftAttachments);
    }
    const seen = new Set<string>();
    const allowed: ChatAttachment[] = [];
    for (const item of candidates) {
      if (seen.has(item.artifact_id)) continue;
      if (turnTempInfo.restrictedArtifactIds.has(item.artifact_id)) continue;
      if (item.needsReverify === true) continue;
      if (!isUploadedInAuthGeneration(authGeneration, item.artifact_id)) continue;
      seen.add(item.artifact_id);
      allowed.push(item);
    }
    return allowed;
  }, [
    viewOnly,
    transcript,
    draftRestricted,
    imSource,
    draftAttachments,
    turnTempInfo.restrictedArtifactIds,
    authGeneration,
  ]);
  const sessionWorkbook = useSessionWorkbook({
    sessionId: currentSessionId,
    authGeneration,
    authStatus,
    conversationGeneration,
    viewOnly,
  });
  // 对话是摊在首页上的一张纸：可以缩小回到首页，对话还在，随时再摊开。
  const chatSheetOpen = useAIDockStore((state) => state.chatSheetOpen);
  const setChatSheetOpen = useAIDockStore((state) => state.setChatSheetOpen);
  // 对话纸打开时点击「新对话」，保持空对话纸展开并聚焦输入框，不退回首页。
  const [blankSheetOpen, setBlankSheetOpen] = useState(false);
  const pendingInputFocus = useRef(false);
  const closeSheet = useCallback(() => {
    pendingInputFocus.current = false;
    setBlankSheetOpen(false);
    setChatSheetOpen(false);
  }, [setChatSheetOpen]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const pageRef = useRef<HTMLDivElement>(null);
  const composerDockRef = useRef<HTMLDivElement>(null);
  // 自定义首页时输入框让位给操作条，对话纸先缩小。
  const customizing = useHomeLayoutStore((state) => state.customizing);
  useEffect(() => {
    if (customizing) closeSheet();
  }, [customizing, closeSheet]);
  const deskRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  // 首页上的数字、卡片和快捷指令把问题与（可选）卡片非凭据语境填进输入框，由用户自己发出去。
  const askFromDesk = useCallback((question: string, deskContext?: DeskChatContext) => {
    if (isPersistableNormalDeskContext(deskContext)) {
      useAIDockStore.getState().setVerifiedNormalDraft(question, 'normal_desk_card', deskContext);
    } else if (isSensitiveDeskContext(deskContext)) {
      useAIDockStore.getState().setRestrictedDraft(question, deskContext);
    } else {
      setDraft(question);
      setPendingDeskContext(deskContext ?? null);
    }
    inputRef.current?.focus();
  }, [setDraft, setPendingDeskContext]);
  const { progress, beginProgress, stopProgress, cancelProgress } = useChatProgress(
    authGeneration,
    currentSessionId,
    conversationGeneration,
  );
  // `$` 指定调用与「我的功能」面板；与浏览器只读技能二选一，选了一个就取消另一个并提示。
  const [mentionNotice, setMentionNotice] = useState('');
  const [skillsPanelOpen, setSkillsPanelOpen] = useState(false);
  const mention = useSkillMention({
    draft, setDraft, inputRef, enabled: authStatus === 'authenticated',
    onCheckChanged: setMentionNotice,
    onBind: () => {
      setBrowserOptIn((checked) => {
        if (checked) setMentionNotice('已改用指定的功能，「使用浏览器只读技能」已取消勾选。');
        return false;
      });
    },
  });
  useReauthSkillSelection(authGeneration, mention.draftSelection, mention.restore);
  // The send path runs after this render; it reads the current mention state through a ref.
  const mentionRef = useRef(mention);
  mentionRef.current = mention;
  // Switching the browser-skill mode voids a `$` check under way: the click was in the other mode.
  useEffect(() => { mentionRef.current.voidCheck(); }, [browserOptIn]);
  // Non-ordinary modes cannot combine with desk_context; safe uploaded attachments keep ordinary draft restore.
  useEffect(() => {
    if (browserOptIn || draftAttachments.length > 0 || localBroadcastFiles.length > 0 || mention.binding !== null) {
      if (pendingDeskContext !== null) setPendingDeskContext(null);
    }
    if (browserOptIn || mention.binding !== null) {
      useAIDockStore.getState().invalidateDraftClassification();
    }
  }, [pendingDeskContext, browserOptIn, draftAttachments.length, localBroadcastFiles.length, mention.binding, setPendingDeskContext]);
  const [browserTarget, setBrowserTarget] = useState<BrowserTarget | null>(null);
  const [browserTerminal, setBrowserTerminal] = useState(false);
  // Sealed handoff (§8.4): releases ordinary chat only; reset wherever browserTerminal resets.
  const [browserHandoff, setBrowserHandoff] = useState(false);
  const browserHandoffRef = useRef(false);
  browserHandoffRef.current = browserHandoff;
  const browserTargetRef = useRef<BrowserTarget | null>(null);
  browserTargetRef.current = browserTarget;
  const [browserRecoveryRevision, setBrowserRecoveryRevision] = useState(0);
  const [browserStorageError, setBrowserStorageError] = useState(false);
  // Browser results follow the app-wide identity recheck (one /me reader, under the cookie lock)
  // and stay hidden until the confirmed owner/skill has been compared with the previous one.
  const [browserBaseline, setBrowserBaseline] = useState<{
    generation: number; owner: string | null; skill: string | null;
  } | null>(null);
  const [pendingSubmission, setPendingSubmission] = useState<ChatSubmission | null>(null);
  const [retrySubmission, setRetrySubmission] = useState<ChatSubmission | null>(null);
  // Same-tab refresh recovery (report job ids, unconfirmed sheet fill submissions) is read only
  // under the account scope proven by /me of the current login; another scope is cleared.
  const recoveryScope = authStatus === 'authenticated' && identityQuery.isSuccess
    ? recoveryScopeOf(me) : null;
  const recoveryScopeRef = useRef(recoveryScope);
  recoveryScopeRef.current = recoveryScope;
  const [reportJobIds, setReportJobIds] = useState<string[]>([]);
  const reportJobStatusRef = useRef(new Map<string, 'active' | 'terminal'>());
  const retireIfInitiallyTerminalRef = useRef(new Set<string>());
  // Confirmed sheet fill plans whose acceptance was never seen in this tab (shown with a retry).
  const [pendingSheetFills, setPendingSheetFills] = useState<PendingSheetFill[]>([]);
  useEffect(() => {
    reportJobStatusRef.current.clear();
    retireIfInitiallyTerminalRef.current.clear();
    setReportJobIds(recoveryScope === null ? [] : loadReportJobs(recoveryScope));
    setPendingSheetFills(recoveryScope === null ? [] : loadPendingSheetFills(recoveryScope));
  }, [recoveryScope, authGeneration]);
  const handleReportJobStatus = useCallback((jobId: string, terminal: boolean) => {
    reportJobStatusRef.current.set(jobId, terminal ? 'terminal' : 'active');
    if (!terminal) {
      retireIfInitiallyTerminalRef.current.delete(jobId);
      return;
    }
    if (retireIfInitiallyTerminalRef.current.delete(jobId)) {
      const scope = recoveryScopeRef.current;
      forgetReportJob(scope, jobId);
      reportJobStatusRef.current.delete(jobId);
      setReportJobIds(scope === null ? [] : loadReportJobs(scope));
    }
  }, []);
  const transcriptSheetFills = useMemo(() => new Set(transcript.flatMap((entry) =>
    entry.role === 'assistant' && entry.sheetFillPlan !== undefined && entry.responseId !== null
      ? [entry.responseId] : [])),
  [transcript]);
  // Accepted sheet fill plans keep their job on the transcript entry (reportJobId), and
  // sheet workbench results embed their jobId to prevent duplicate ReportJobCards in history.
  const transcriptReportJobs = useMemo(() => new Set(transcript.flatMap((entry) => {
    if (entry.role !== 'assistant') return [];
    const ids: string[] = [];
    if (entry.reportJobId !== undefined) ids.push(entry.reportJobId);
    if (entry.sheetFillResult?.jobId != null) ids.push(entry.sheetFillResult.jobId);
    return ids;
  })),
  [transcript]);
  const settleSheetFill = useAIDockStore((state) => state.settleSheetFill);
  const attachReportJob = useAIDockStore((state) => state.attachReportJob);
  const acceptSheetFill = (responseId: string, jobId: string) => {
    reportJobStatusRef.current.set(jobId, 'active');
    settleSheetFill(responseId, { jobId });
    const scope = recoveryScopeRef.current;
    setReportJobIds(scope === null ? [] : loadReportJobs(scope));
    setPendingSheetFills(scope === null ? [] : loadPendingSheetFills(scope));
  };
  // Kept in the dock store so a same-tab re-login or reload restores it with the conversation.
  const collection = useAIDockStore((state) => state.collection);
  const setCollection = useAIDockStore((state) => state.setCollection);
  const transcriptRef = useRef<HTMLDivElement>(null);
  const pendingScrollToUser = useRef(false);
  const [showScrollBottom, setShowScrollBottom] = useState(false);
  const browserGeneration = useRef(0);
  const restoredScope = useRef<string | null>(null);
  const ownerKey = browserOwner === null ? null
    : `${browserOwner.tenant_id}/${browserOwner.user_id}`;
  const ownerKeyRef = useRef<string | null>(ownerKey);
  ownerKeyRef.current = ownerKey;
  const currentCollection = collection !== null && collection.sessionId === currentSessionId
    && collection.authGeneration === authGeneration && collection.ownerKey === ownerKey
    && authStatus === 'authenticated' ? collection.reference : null;
  useEffect(() => {
    if (pendingDeskContext !== null && currentCollection !== null) {
      setPendingDeskContext(null);
    }
  }, [pendingDeskContext, currentCollection, setPendingDeskContext]);
  // The submission in flight; one of a replaced conversation no longer blocks sending.
  const inFlight = useRef<ChatSubmission | null>(null);
  // Only a first send may be withdrawn on 401; a retry follows an unconfirmed outcome.
  const freshSubmissions = useRef(new WeakSet<ChatSubmission>());
  const browserSubmitContext = useRef<{
    controller: AbortController; ownerKey: string;
  } | null>(null);

  useEffect(() => () => {
    browserSubmitContext.current?.controller.abort();
    inFlight.current = null;
  }, []);
  useEffect(() => {
    if (browserSubmitContext.current !== null
        && browserSubmitContext.current.ownerKey !== ownerKey) {
      browserSubmitContext.current.controller.abort();
    }
  }, [ownerKey]);

  // Only a same-generation change of a known owner/skill waits for the cleanup below; a new
  // generation or the first metadata only sets the baseline, so it is ready at once.
  const browserIdentityReady = identityPending === null && (browserBaseline === null
    || browserBaseline.generation !== authGeneration
    || (browserBaseline.owner === null && browserBaseline.skill === null)
    || (browserBaseline.owner === ownerKey && browserBaseline.skill === meSkillId));
  // Same login, but the confirmed /me now names another browser owner or skill: drop browser state.
  // The first metadata of a generation only sets the baseline.
  useEffect(() => {
    if (browserBaseline !== null && browserBaseline.generation === authGeneration
        && browserBaseline.owner === ownerKey && browserBaseline.skill === meSkillId) return;
    if (browserBaseline !== null && browserBaseline.generation === authGeneration
        && (browserBaseline.owner !== null || browserBaseline.skill !== null)) {
      clearBrowserAccepted();
      browserSubmitContext.current?.controller.abort();
      setBrowserTarget(null);
      setBrowserTerminal(false);
      setBrowserHandoff(false);
      setPendingSubmission(null);
      setRetrySubmission(null);
      setCollection(null);
      setBrowserOptIn(false);
    }
    setBrowserBaseline({ generation: authGeneration, owner: ownerKey, skill: meSkillId });
  }, [browserBaseline, authGeneration, ownerKey, meSkillId, setCollection]);

  useEffect(() => {
    if (!browserAvailable || browserOwner === null) return;
    const scope = `${authGeneration}/${browserOwner.tenant_id}/${browserOwner.user_id}`;
    if (restoredScope.current === scope) return;
    restoredScope.current = scope;
    const stored = loadBrowserAccepted(browserOwner);
    if (stored === null) return;
    const state = useAIDockStore.getState();
    if (state.sessionId !== null && state.sessionId !== stored.conversation_id) {
      clearBrowserAccepted();
      return;
    }
    if (state.sessionId === null) {
      if (state.transcript.length > 0 || state.draft.trim()) {
        clearBrowserAccepted();
        return;
      }
      useAIDockStore.setState({ sessionId: stored.conversation_id });
    }
    setBrowserTarget({
      accepted: stored.accepted, conversationId: stored.conversation_id,
      owner: stored.owner, authGeneration,
      requestGeneration: ++browserGeneration.current,
      originalSubmission: null,
    });
    setBrowserTerminal(false);
    setBrowserHandoff(false);
  }, [browserAvailable, browserOwner, authGeneration]);

  useEffect(() => {
    if (browserTarget === null) return;
    if (!browserAvailable || browserOwner === null
        || browserTarget.authGeneration !== authGeneration
        || browserTarget.owner.tenant_id !== browserOwner.tenant_id
        || browserTarget.owner.user_id !== browserOwner.user_id
        || useAIDockStore.getState().sessionId !== browserTarget.conversationId) {
      clearBrowserAccepted();
      setBrowserTarget(null);
      setBrowserTerminal(false);
      setBrowserHandoff(false);
      setBrowserOptIn(false);
      setPendingSubmission(null);
      setRetrySubmission(null);
    }
  }, [browserTarget, browserAvailable, browserOwner, authGeneration, currentSessionId]);

  useEffect(() => {
    const stillCurrent = (submission: ChatSubmission): boolean =>
      authStatus === 'authenticated' && submission.authGeneration === authGeneration
      && submission.sessionId === currentSessionId
      && submission.conversationGeneration === conversationGeneration
      && (submission.owner === null || ownerKey ===
        `${submission.owner.tenant_id}/${submission.owner.user_id}`);
    if (pendingSubmission !== null && !stillCurrent(pendingSubmission)) {
      setPendingSubmission(null);
    }
    if (retrySubmission !== null && !stillCurrent(retrySubmission)) {
      setRetrySubmission(null);
    }
    if (!browserAvailable && browserOptIn) setBrowserOptIn(false);
  }, [currentSessionId, conversationGeneration, authStatus, authGeneration, ownerKey,
    browserAvailable, browserOptIn, pendingSubmission, retrySubmission]);

  const submissionIsCurrent = (submission: ChatSubmission): boolean => {
    const auth = useAuthStore.getState();
    return auth.status === 'authenticated' && auth.generation === submission.authGeneration
      && useAIDockStore.getState().sessionId === submission.sessionId
      && useAIDockStore.getState().conversationGeneration === submission.conversationGeneration
      && (submission.owner === null || ownerKeyRef.current ===
        `${submission.owner.tenant_id}/${submission.owner.user_id}`);
  };

  const sendBrowserSubmission = async (
    submission: ChatSubmission,
    enableChatProgress: boolean,
  ): Promise<unknown> => {
    const browser = submission.browser;
    const owner = submission.owner;
    if (owner === null) throw new Error('browser_submission_invalid');
    const controller = new AbortController();
    browserSubmitContext.current = {
      controller, ownerKey: `${owner.tenant_id}/${owner.user_id}`,
    };
    const stopOnSessionChange = useAIDockStore.subscribe((state) => {
      if (state.sessionId !== submission.sessionId
          || state.conversationGeneration !== submission.conversationGeneration) controller.abort();
    });
    const stopOnAuthChange = useAuthStore.subscribe((state) => {
      if (state.status !== 'authenticated' || state.generation !== submission.authGeneration) {
        controller.abort();
      }
    });
    const deadlineTimer = setTimeout(
      () => { controller.abort(); },
      browser === null ? 320_000 : 135_000,
    );
    try {
      return browser === null
        ? await submitOrdinaryBrowserCapableMessage(
          submission.message, submission.sessionId, submission.requestId, controller.signal,
          submission.collection, submission.attachments.map((item) => item.artifact_id),
          submission.userSkill === null ? null
            : { skill_id: submission.userSkill.skillId, name: submission.userSkill.name },
          submission.deskContext,
          null,
          enableChatProgress,
          buildBroadcastClientCapabilities(submission),
        )
        : await submitBrowserMessage(
          submission.message, submission.sessionId, browser.skillId, browser.requestId,
          controller.signal,
        );
    } finally {
      clearTimeout(deadlineTimer);
      stopOnSessionChange();
      stopOnAuthChange();
      if (browserSubmitContext.current?.controller === controller) {
        browserSubmitContext.current = null;
      }
    }
  };

  const restoreLocalBroadcastFilesIfUnused = (submission: ChatSubmission) => {
    if (submission.localBroadcastFiles.length === 0) return;
    if (!submissionIsCurrent(submission)) return;
    if (localBroadcastFilesRef.current.length > 0) return;
    const dock = useAIDockStore.getState();
    if (dock.draftRestricted || dock.imSource !== null || isSensitiveDeskContext(dock.pendingDeskContext)) {
      return;
    }
    setLocalBroadcastFiles([...submission.localBroadcastFiles]);
  };

  const refreshConversations = useRefreshConversations();

  const mutation = useMutation({
    mutationFn: async (message: string) => {
      const submission = inFlight.current;
      if (submission === null || submission.message !== message) {
        throw new Error('chat_submission_invalid');
      }
      const { sessionId } = submission;
      // Consumed here: checking the original request reuses this object after an outcome that
      // may already have been accepted, and that attempt must never withdraw the message.
      const firstAttempt = freshSubmissions.current.delete(submission);
      // Retries reuse client_request_id to inspect an unconfirmed outcome and must not re-claim chat progress.
      const enableChatProgress = firstAttempt && submission.enableChatProgress;
      const broadcastCapabilities = buildBroadcastClientCapabilities(submission);
      const reference = /^(?:确认|confirm)\s+(\S+)$/i.exec(message)?.[1] ?? null;
      try {
        const response = submission.owner === null
          ? await handleApiV1RuntimeHandlePost({
            channel: 'web', session_id: sessionId, message, client_request_id: submission.requestId,
            client_capabilities: {
              ...broadcastCapabilities,
              ...(enableChatProgress ? { chat_progress_v1: true, chat_progress_v2: true } : {}),
            },
            ...(submission.collection === null ? {} : { d_form_collection: submission.collection }),
            ...(submission.deskContext === null ? {} : { desk_context: submission.deskContext }),
            ...(submission.userSkill === null ? {} : {
              user_skill_ref: {
                skill_id: submission.userSkill.skillId, name: submission.userSkill.name,
              },
            }),
            ...(submission.attachments.length === 0 ? {} : {
              attachment_ids: submission.attachments.map((item) => item.artifact_id),
            }),
          })
          : await sendBrowserSubmission(submission, enableChatProgress);
        const boundSessionId = isRecord(response) && typeof response.session_id === 'string'
          ? response.session_id : '';
        if (submission.boundSessionId !== null && boundSessionId !== submission.boundSessionId) {
          throw new Error('collection_session_mismatch');
        }
        const pending = submission.owner === null ? null : parseBrowserPending(response);
        if (pending !== null) {
          if (submissionIsCurrent(submission)) {
            setPendingSubmission(submission);
            setRetrySubmission(null);
          }
          return null;
        }
        if (submission.owner !== null) {
          const accepted = parseBrowserAccepted(response);
          if (accepted !== null) {
            if (submissionIsCurrent(submission)) {
              const current = browserTargetRef.current;
              if (browserHandoffRef.current && current !== null
                  && current.originalSubmission !== submission
                  && (accepted.task_id !== current.accepted.task_id
                    || accepted.run_id !== current.accepted.run_id)) {
                // §8.4 guard-miss defense: keep the sealed run's card; show a generic failure.
                setPendingSubmission(null);
                setRetrySubmission(null);
                const failure = incompatibleResponse();
                useAIDockStore.getState().applyConfirmationResult(sessionId, reference, failure);
                return failure;
              }
              setCollection(null);
              if (browserTarget?.originalSubmission === submission) {
                if (accepted.task_id !== browserTarget.accepted.task_id
                    || accepted.run_id !== browserTarget.accepted.run_id) {
                  throw new Error('browser_recovery_target_mismatch');
                }
                // Keep the same target, monitor key, generation and terminal state.
                setBrowserRecoveryRevision((value) => value + 1);
              } else {
                setBrowserTarget({
                  accepted, conversationId: sessionId, owner: submission.owner,
                  authGeneration: submission.authGeneration,
                  requestGeneration: ++browserGeneration.current,
                  originalSubmission: activeSkillId === 'd_form_fill_stop' ? submission : null,
                });
                setBrowserTerminal(false);
                setBrowserHandoff(false);
                setBrowserStorageError(!saveBrowserAccepted(
                  submission.owner, sessionId, accepted,
                ));
              }
              setPendingSubmission(null);
              setRetrySubmission(null);
            }
            return null;
          }
        }
        const uncertain = isBrowserUnconfirmed(response, submission.requestId);
        const projected = uncertain ? unconfirmedSubmission() : projectResponse(response);
        const unconfirmedSuccess = uncertain
          || (submission.owner !== null && projected.presentationKind === 'incompatible');
        const responseView = unconfirmedSuccess ? unconfirmedSubmission() : projected;
        const result: ProjectedResponse =
          isSensitiveDeskContext(submission.deskContext) || submission.restrictedDraft
            ? { ...responseView, temporaryTurn: true }
            : responseView;
        if (result.dFormCollection !== undefined
            && !/^sid_v1\.[A-Za-z0-9_-]{43}\.[A-Za-z0-9_-]{43}$/.test(boundSessionId)) {
          throw new Error('collection_session_mismatch');
        }
        if (!submissionIsCurrent(submission)) return null;
        if (submission.owner !== null) {
          setPendingSubmission(null);
        }
        if (!unconfirmedSuccess && result.presentationKind !== 'unconfirmed') {
          setRetrySubmission(null);
          setCollection(result.dFormCollection === undefined ? null : {
            reference: result.dFormCollection, sessionId,
            serverSessionId: boundSessionId,
            authGeneration: submission.authGeneration, ownerKey: ownerKeyRef.current,
          });
        } else {
          setRetrySubmission(submission);
        }
        const turnIsTemporary = isTemporaryChatReply(result);
        if (
          !unconfirmedSuccess
          && result.presentationKind !== 'unconfirmed'
          && result.imBroadcastProposal !== undefined
          && !turnIsTemporary
        ) {
          registerLiveBroadcastBatch({
            batchId: result.imBroadcastProposal.proposalId,
            authGeneration: submission.authGeneration,
            sessionId,
            conversationGeneration: submission.conversationGeneration,
            requestId: submission.requestId,
            claimedLocalFiles: submission.localBroadcastFiles,
          });
        } else if (
          !unconfirmedSuccess
          && result.presentationKind !== 'unconfirmed'
          && result.imBroadcastProposal === undefined
          && !turnIsTemporary
        ) {
          restoreLocalBroadcastFilesIfUnused(submission);
        }
        useAIDockStore.getState().applyConfirmationResult(sessionId, reference, result);
        if (result.sheetFillResult?.status === 'published') {
          sessionWorkbook.applyPublished(result.sheetFillResult);
        } else if (
          !unconfirmedSuccess
          && result.presentationKind !== 'unconfirmed'
          && (
            submission.attachments.length > 0
            || (result.sheetFillResult !== undefined && result.presentationKind !== 'cancelled')
          )
        ) {
          sessionWorkbook.refresh();
        }
        const shouldRestoreAttachments = (
          !unconfirmedSuccess
          && result.presentationKind !== 'unconfirmed'
          && result.presentationKind !== 'cancelled'
          && submission.attachments.length > 0
          && result.sheetFillPlan === undefined
          && result.sheetFillResult === undefined
          && result.reportJobId === undefined
          && (
            result.status === 'failed'
            || result.status === 'blocked'
            || result.presentationKind === 'clarification'
            || result.retainAttachments === true
            || (result.multiSource?.clarification !== null && result.multiSource?.clarification !== undefined)
            || result.text.includes('自动填表未能生成方案')
          )
          && useAIDockStore.getState().draftAttachments.length === 0
        );
        if (shouldRestoreAttachments) {
          const now = Date.now();
          const live = submission.attachments.filter(
            (item) => item.expires_at === undefined
              || (Number.isFinite(Date.parse(item.expires_at)) && Date.parse(item.expires_at) > now),
          );
          if (live.length > 0) {
            useAIDockStore.getState().setDraftAttachments(live);
          }
        }
        const skillResult = result.userSkill;
        // Refused as renamed: the card carries the flow's current name, not the one on the tag.
        if (submission.userSkill !== null && skillResult?.kind === 'result'
            && skillResult.status === 'failed' && skillResult.skill_id === submission.userSkill.skillId
            && skillResult.name !== submission.userSkill.name) {
          mentionRef.current.renamed(submission.userSkill.skillId, submission.userSkill.name);
        }
        if (result.reportJobId !== undefined) {
          const scope = recoveryScopeRef.current;
          rememberReportJob(scope, result.reportJobId);
          if (scope !== null) setReportJobIds(loadReportJobs(scope));
        }
        refreshConversations();
        return result;
      } catch (error) {
        const sensitiveSubmission =
          submission.restrictedDraft || isSensitiveDeskContext(submission.deskContext);
        const returnDraftToComposer = (store: ReturnType<typeof useAIDockStore.getState>, value: string) => {
          if (sensitiveSubmission) {
            store.setRestrictedDraft(value, null);
          } else {
            store.setDraft(value);
          }
        };
        if (error instanceof ApiError && error.status === 404 && error.code === 'session_not_found') {
          // Refused before any work: the conversation was deleted (here or in another tab),
          // so the text goes back to the box of a new one.
          if (!submissionIsCurrent(submission)) return null;
          setPendingSubmission(null);
          setRetrySubmission(null);
          refreshConversations();
          const typedSince = useAIDockStore.getState().draft;
          startFreshSession();
          const notice = projectTextResponse(SESSION_NOT_FOUND_NOTICE, 'session');
          const store = useAIDockStore.getState();
          returnDraftToComposer(store, typedSince.length > 0 ? [message, typedSince].join('\n') : message);
          store.appendTranscript(notice);
          return notice;
        }
        const historyUnavailable = error instanceof ApiError && error.status === 503
          && error.code === 'chat_history_unavailable';
        if (isChatAttachmentRejection(error)) {
          // Refused before any work: the text goes back; the attachments are what was refused.
          if (!submissionIsCurrent(submission)) return null;
          setPendingSubmission(null);
          setRetrySubmission(null);
          const store = useAIDockStore.getState();
          returnDraftToComposer(store, store.draft.length > 0 ? [message, store.draft].join('\n') : message);
          if (!sensitiveSubmission) restoreLocalBroadcastFilesIfUnused(submission);
          const notice = projectTextResponse(chatUploadMessage(error), 'validation');
          store.applyConfirmationResult(sessionId, reference, notice);
          return notice;
        }
        if (isRuntimeSessionBusy(error) || historyUnavailable) {
          // Refused before any work: nothing was sent, so the input goes back to the box.
          if (!submissionIsCurrent(submission)) return null;
          setPendingSubmission(null);
          setRetrySubmission(null);
          const store = useAIDockStore.getState();
          const restored = store.draft.length > 0 ? [message, store.draft].join('\n') : message;
          returnDraftToComposer(store, restored);
          mentionRef.current.restore(restored, submission.userSkill);
          if (submission.attachments.length > 0) {
            store.setDraftAttachments(
              [...submission.attachments, ...store.draftAttachments].slice(0, CHAT_ATTACHMENT_LIMIT),
            );
          }
          if (!sensitiveSubmission) restoreLocalBroadcastFilesIfUnused(submission);
          const notice = historyUnavailable
            ? projectTextResponse(HISTORY_UNAVAILABLE_NOTICE, 'service')
            : projectTextResponse(SESSION_BUSY_NOTICE, 'request_error');
          store.applyConfirmationResult(sessionId, reference, notice);
          return notice;
        }
        if (error instanceof ApiError && error.status === 422
            && error.code === USER_SKILL_REF_NOT_ALLOWED) {
          // Refused before any work: the text and the chosen flow go back; nothing to retry.
          if (!submissionIsCurrent(submission)) return null;
          setPendingSubmission(null);
          setRetrySubmission(null);
          const store = useAIDockStore.getState();
          const restored = store.draft.length > 0 ? [message, store.draft].join('\n') : message;
          returnDraftToComposer(store, restored);
          mentionRef.current.restore(restored, submission.userSkill);
          if (!sensitiveSubmission) restoreLocalBroadcastFilesIfUnused(submission);
          const notice = projectTextResponse(error.message, 'validation');
          store.applyConfirmationResult(sessionId, reference, notice);
          return notice;
        }
        if (submission.collection !== null && error instanceof ApiError
            && isDFormCollectionError(error.status, error.code)) {
          // The backend refused the reference itself (gone/expired or a newer version):
          // stop continuing it; never resend the reply as a new request.
          if (!submissionIsCurrent(submission)) return null;
          setPendingSubmission(null);
          setRetrySubmission(null);
          setCollection(null);
          const notice = projectTextResponse(
            error.status === 404 ? COLLECTION_LOST_NOTICE : COLLECTION_UPDATED_NOTICE, 'session',
          );
          useAIDockStore.getState().applyConfirmationResult(sessionId, reference, notice);
          return notice;
        }
        const projectedError = projectRequestError(error);
        // Unclassified in-flight ordinary requests never write their prompt back to sessionStorage
        // on 401; ordinary unsent drafts stay protected by captureForReauth.
        if (projectedError === null && submission.owner === null) throw error;
        const rejectedBeforeAcceptance = submission.browser === null && firstAttempt
          && error instanceof ApiError && (
            (error.status === 403 && error.code === 'csrf_validation_failed')
            || (error.status === 404 && error.code === 'desk_memo_not_found')
            || (error.status === 409 && error.code === 'source_reference_stale')
            || (error.status === 422 && PRE_ACCEPTANCE_422_CODES.has(error.code))
            || (error.status === 503 && PRE_ACCEPTANCE_503_CODES.has(error.code))
          );
        const directClientRejected = submission.owner === null
          && error instanceof ApiError
          && error.status >= 400
          && error.status < 500;
        const result = submission.owner !== null && !rejectedBeforeAcceptance
          ? unconfirmedSubmission()
          : projectedError ?? projectResponse(null);
        if (!submissionIsCurrent(submission)) return null;
        setPendingSubmission(null);
        if (rejectedBeforeAcceptance || directClientRejected) {
          setRetrySubmission(null);
          if (!sensitiveSubmission) restoreLocalBroadcastFilesIfUnused(submission);
        } else {
          setRetrySubmission(submission);
        }
        useAIDockStore.getState().applyConfirmationResult(sessionId, reference, result);
        return result;
      } finally {
        clearChatRequestInFlight(submission.requestId);
        stopProgress(submission.requestId);
        if (inFlight.current === submission) inFlight.current = null;
      }
    },
  });
  // Pending only for the conversation on screen; a replaced one's request does not block it.
  const pendingFlight = inFlight.current;
  const requestPending = mutation.isPending && pendingFlight !== null
    && pendingFlight.sessionId === currentSessionId
    && pendingFlight.conversationGeneration === conversationGeneration
    && pendingFlight.authGeneration === authGeneration;

  /** A new message goes on only after its `$` choice was checked on a list read now, and only if
   * nothing voided the check meanwhile (see resolveForSend) and the conversation stayed. */
  const checkMention = async (message: string) => {
    const sessionId = useAIDockStore.getState().sessionId;
    const named = await mention.resolveForSend(message);
    if (named === null || useAIDockStore.getState().sessionId !== sessionId) return;
    submitRef.current(undefined, named);
  };

  /** ``checked``: the `$` choice of a new message, checked on a list read now. */
  const submit = (retry?: ChatSubmission, checked?: MentionResolution) => {
    const message = retry?.message ?? draft.trim();
    const flight = inFlight.current;
    if (!message || viewOnly || progress.active || sessionWorkbook.removing
        || (flight !== null && submissionIsCurrent(flight))
        || mention.isChecking() || currentIdentityPending() === 'switching') {
      return;
    }
    if (checked !== undefined) {
      // Going on after the check: what it found is shown first; the send itself must still be
      // allowed now (e.g. no upload under way).
      if (checked.kind === 'blocked') {
        setMentionNotice(checked.reason);
        return;
      }
      if (!canSend) return;
    }
    const currentAuth = useAuthStore.getState();
    if (!requestMetadataReady || currentAuth.status !== 'authenticated'
        || currentAuth.generation !== authGeneration || browserAvailable && !browserIdentityReady) return;
    if (retry !== undefined && !submissionIsCurrent(retry)) return;
    if (retry?.browser !== null && retry?.browser !== undefined && !browserIdentityReady) return;
    if (retry === undefined && browserOptIn && !browserAvailable) return;
    if (retry === undefined && browserOptIn && !browserIdentityReady) return;
    if (activeSkillId === 'd_form_fill_stop' && browserTarget !== null && !browserTerminal
        && !browserHandoff
        && (retry === undefined || retry !== browserTarget.originalSubmission)) return;
    if (retry === undefined && (browserOptIn || activeSkillId === 'd_form_fill_stop')
        && ((browserTarget !== null && !browserTerminal && !browserHandoff)
          || pendingSubmission !== null)) return;
    let userSkill: SkillSelection | null = null;
    if (retry === undefined) {
      if (checked === undefined && mention.needsCheck(message)) {
        void checkMention(message);
        return;
      }
      userSkill = checked?.kind === 'ref' ? checked.selection : null;
      const conflict = userSkill === null ? null
        : browserOptIn ? '指定功能和浏览器只读技能不能同时使用，请取消其中一个。'
          : currentCollection !== null ? '正在填写表单时不能指定功能。'
            : useAIDockStore.getState().draftAttachments.length > 0 ? '指定功能时不能带附件，请先移除附件。'
              : null;
      if (conflict !== null) {
        setMentionNotice(conflict);
        return;
      }
    }
    const sessionId = retry?.sessionId ?? useAIDockStore.getState().ensureSession();
    const browser = retry?.browser ?? (currentCollection === null && browserOptIn && browserOwner !== null
      && activeSkillId !== null ? {
        skillId: activeSkillId, requestId: randomUuid(), owner: browserOwner,
      } : null);
    const currentAttachments = useAIDockStore.getState().draftAttachments;
    const ordinaryWeb = browser === null && userSkill === null && currentCollection === null;
    const deskContext = retry === undefined && ordinaryWeb
      && currentAttachments.length === 0 && localBroadcastFilesRef.current.length === 0
      ? useAIDockStore.getState().pendingDeskContext : null;
    const restrictedDraft = retry === undefined && useAIDockStore.getState().draftRestricted;
    const currentImSource = useAIDockStore.getState().imSource;
    const enableImBroadcastCard = ordinaryWeb
      && !restrictedDraft
      && !isSensitiveDeskContext(deskContext)
      && currentImSource === null;
    const frozenLocalBroadcastFiles = retry === undefined && enableImBroadcastCard
      ? [...localBroadcastFilesRef.current]
      : [];
    const submission: ChatSubmission = retry ?? {
      attachments: currentAttachments,
      localBroadcastFiles: frozenLocalBroadcastFiles,
      message, sessionId, authGeneration: useAuthStore.getState().generation, browser, userSkill,
      deskContext,
      restrictedDraft,
      enableChatProgress: ordinaryWeb,
      enableImBroadcastCard,
      conversationGeneration: useAIDockStore.getState().conversationGeneration,
      requestId: browser?.requestId ?? randomUuid(),
      owner: browserAvailable ? browserOwner : null,
      collection: currentCollection === null ? null : { ...currentCollection },
      boundSessionId: currentCollection !== null && collection !== null
        ? collection.serverSessionId : null,
    };
    inFlight.current = submission;
    if (retry === undefined) {
      pendingScrollToUser.current = true;
    }
    markChatRequestInFlight(submission.requestId);
    if (retry === undefined && submission.enableChatProgress) {
      beginProgress(
        submission.requestId,
        sessionId,
        submission.authGeneration,
        submission.conversationGeneration,
      );
    }
    if (retry === undefined) {
      setRetrySubmission(null);
      freshSubmissions.current.add(submission);
      appendTranscript({
        role: 'user', text: message, requestId: submission.requestId,
        ...(submission.attachments.length === 0 ? {} : { attachments: submission.attachments }),
        ...(isSensitiveDeskContext(submission.deskContext) || submission.restrictedDraft
          ? { temporaryTurn: true as const }
          : {}),
      });
      setDraft('');
      setPendingDeskContext(null);
      useAIDockStore.getState().setDraftAttachments([]);
      setLocalBroadcastFiles([]);
      setLocalBroadcastFileNotice(null);
      setAttachmentsToggled(false);
      mention.reset();
      setMentionNotice('');
    }
    mutation.mutate(message);
  };
  const submitRef = useRef(submit);
  submitRef.current = submit;

  const submitConfirmation = async (action: UserAction) => {
    const store = useAIDockStore.getState();
    const sessionId = store.ensureSession();
    const generation = store.conversationGeneration;
    const authAtStart = useAuthStore.getState().generation;
    if (store.confirmationResults[action.response_id] !== undefined) return;
    // A reply lands only on the login, conversation and session it was confirmed under.
    const stillCurrent = () => {
      const auth = useAuthStore.getState();
      const dock = useAIDockStore.getState();
      return auth.status === 'authenticated' && auth.generation === authAtStart
        && dock.conversationGeneration === generation && dock.sessionId === sessionId;
    };
    try {
      const projectedResponse = projectResponse(
        await handleActionApiV1RuntimeActionPost({
          channel: 'web', session_id: sessionId, action,
        }),
      );
      if (!stillCurrent()) return;
      useAIDockStore.getState().applyConfirmationResult(sessionId, action.response_id, projectedResponse);
    } catch (error) {
      const projectedError = projectRequestError(error);
      if (projectedError !== null && stillCurrent()) {
        useAIDockStore.getState().applyConfirmationResult(sessionId, action.response_id, projectedError);
      }
    }
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    submit();
  };

  /** Page-local state of the conversation being left (the dock store resets its own part). */
  const leaveConversation = () => {
    stopProgress();
    sessionWorkbook.resetLocal();
    clearBrowserAccepted();
    setBrowserTarget(null);
    setBrowserTerminal(false);
    setBrowserHandoff(false);
    setPendingSubmission(null);
    setRetrySubmission(null);
    setBrowserStorageError(false);
    setBrowserOptIn(false);
    setPendingDeskContext(null);
    setLocalBroadcastFiles([]);
    setLocalBroadcastFileNotice(null);
    setInlineBroadcast(null);
    setAttachmentsToggled(false);
    mention.reset();
    setMentionNotice('');
    setShowScrollBottom(false);
    pendingInputFocus.current = false;
    if (transcriptRef.current !== null) {
      transcriptRef.current.scrollTop = 0;
    }
  };

  const startFreshSession = (options?: { keepSheetOpen?: boolean; focusInput?: boolean }) => {
    const scope = recoveryScopeRef.current;
    if (scope !== null) {
      for (const jobId of loadReportJobs(scope)) {
        const status = reportJobStatusRef.current.get(jobId);
        if (status === 'terminal') {
          forgetReportJob(scope, jobId);
          reportJobStatusRef.current.delete(jobId);
        } else if (status === undefined || (viewingSaved && !transcriptReportJobs.has(jobId))) {
          retireIfInitiallyTerminalRef.current.add(jobId);
        }
      }
      setReportJobIds(loadReportJobs(scope));
    }
    leaveConversation();
    startNewSession();
    setBlankSheetOpen(options?.keepSheetOpen === true);
    pendingInputFocus.current = options?.focusInput === true;
  };

  /**
   * A saved conversation replaces the current one at once; its entries are read-only. It
   * continues under the local id it was started with, which binds to the same saved session.
   */
  const openSavedConversation = (item: ConversationSummary, conversation: ConversationMessages) => {
    leaveConversation();
    setBlankSheetOpen(false);
    pendingScrollToUser.current = false;
    useAIDockStore.getState().openConversation(
      item.session_id,
      item.client_session_id,
      conversation.messages.map((message) =>
        message.role === 'user'
          ? { role: 'user' as const, text: message.text, readOnly: true as const }
          : projectHistoryReply(message.text, message.envelope)),
      conversation.report_job_ids,
    );
    setHistoryOpen(false);
  };

  const visibleBrowserTarget = browserAvailable && browserIdentityReady
    && browserOwner !== null
    && browserTarget !== null && currentSessionId === browserTarget.conversationId
    && browserTarget.authGeneration === authGeneration
    && browserTarget.owner.tenant_id === browserOwner.tenant_id
    && browserTarget.owner.user_id === browserOwner.user_id ? browserTarget : null;
  const browserSubmissionBlocked = (browserOptIn || activeSkillId === 'd_form_fill_stop')
    && (!browserIdentityReady || (browserTarget !== null && !browserTerminal && !browserHandoff)
      || pendingSubmission !== null);

  // Browser-skill sends and collection replies cannot carry attachments (the backend answers 422).
  const attachmentsAllowed = !browserOptIn && currentCollection === null && !viewOnly;
  const localImFilesAllowed = attachmentsAllowed
    && !draftRestricted
    && !isSensitiveDeskContext(pendingDeskContext)
    && imSource === null
    && mention.binding === null;
  const attachmentsOpen = (attachmentsToggled && attachmentsAllowed)
    || chatAttachments.attachments.length > 0
    || chatAttachments.uploads.length > 0
    || localBroadcastFiles.length > 0;

  const localFilesScopeRef = useRef({
    authGeneration,
    authStatus,
    sessionId: currentSessionId,
    conversationGeneration,
  });

  useEffect(() => {
    const prev = localFilesScopeRef.current;
    const sessionSwitched = prev.sessionId !== null && prev.sessionId !== currentSessionId;
    const resetNeeded = prev.authGeneration !== authGeneration
      || prev.authStatus !== authStatus
      || prev.conversationGeneration !== conversationGeneration
      || sessionSwitched;
    localFilesScopeRef.current = {
      authGeneration,
      authStatus,
      sessionId: currentSessionId,
      conversationGeneration,
    };
    if (resetNeeded) {
      setLocalBroadcastFiles([]);
      setLocalBroadcastFileNotice(null);
    }
  }, [authGeneration, authStatus, currentSessionId, conversationGeneration]);

  useEffect(() => {
    if (!localImFilesAllowed && localBroadcastFiles.length > 0) {
      setLocalBroadcastFiles([]);
      setLocalBroadcastFileNotice(null);
    }
  }, [localImFilesAllowed, localBroadcastFiles.length]);

  const addStagedLocalBroadcastFiles = (files: FileList | null) => {
    if (!files || files.length === 0 || !localImFilesAllowed) return;
    const accepted: LocalFileEntry[] = [];
    const rejected: string[] = [];
    let remaining = Math.max(0, OLD_MAX_FILES - localBroadcastFilesRef.current.length);
    for (const file of Array.from(files)) {
      if (remaining <= 0) {
        rejected.push(`最多暂存 ${OLD_MAX_FILES} 个本地 IM 文件`);
        break;
      }
      if (file.size <= 0) {
        rejected.push(`「${file.name}」为空文件`);
        continue;
      }
      if (file.size > OLD_MAX_FILE_BYTES) {
        rejected.push(`「${file.name}」超过 20 MB`);
        continue;
      }
      if (validLocalImFilename(file.name) === null) {
        rejected.push(`「${file.name}」文件名不合法（1~120 字且不含控制字符）`);
        continue;
      }
      accepted.push(createLocalFileEntry(file));
      remaining -= 1;
    }
    setLocalBroadcastFileNotice(rejected.length > 0 ? `部分文件未添加：${rejected.join('；')}` : null);
    if (accepted.length > 0) {
      useAIDockStore.getState().ensureSession();
      setLocalBroadcastFiles((current) => [...current, ...accepted]);
    }
  };
  const turnBusy = requestPending || progress.active;
  const canSend = Boolean(draft.trim()) && !turnBusy && !sessionWorkbook.removing
    && !viewOnly && !identitySwitching
    && !browserSubmissionBlocked && requestMetadataReady && !chatAttachments.busy
    && (attachmentsAllowed || chatAttachments.attachments.length === 0);

  /** Enter 发送，Shift/Ctrl/Alt/Meta+Enter 换行；输入法组字（`isComposing` / `keyCode 229`）时不发送。 */
  const handleRequestKeyDown = (event: KeyboardEvent) => {
    if (event.key !== 'Enter') return;
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
    event.preventDefault();
    if (canSend) submit();
  };

  const recoveredReportJobIds = viewingSaved ? [] : reportJobIds;
  const recoveredSheetFills = viewingSaved ? [] : pendingSheetFills;

  const lastEntry = transcript.at(-1);
  const lastEntryFailed =
    lastEntry !== undefined &&
    lastEntry.role === 'assistant' &&
    UNSUCCESSFUL_KINDS.has(lastEntry.presentationKind);

  // 只要有任何要给用户看的东西（消息、进行中的任务、待恢复的作业），就有一张对话纸。
  const inConversation = transcript.length > 0 || turnBusy
    || visibleBrowserTarget !== null || pendingSubmission !== null || retrySubmission !== null
    || savedReportJobIds.length > 0 || recoveredReportJobIds.length > 0 || recoveredSheetFills.length > 0
    || (!browserIdentityReady && browserTarget !== null);
  const sheetMounted = inConversation || blankSheetOpen;
  const sheetShown = sheetMounted && chatSheetOpen;
  const composerOpen = draft.trim() !== '' || pendingDeskContext !== null || attachmentsOpen || historyOpen;
  const topic = transcript.find((entry) => entry.role === 'user')?.text ?? null;
  const askedCount = transcript.filter((entry) => entry.role === 'user').length;

  useEffect(() => {
    if (blankSheetOpen && (inConversation || !chatSheetOpen)) {
      setBlankSheetOpen(false);
    }
  }, [blankSheetOpen, inConversation, chatSheetOpen]);

  useEffect(() => {
    pendingInputFocus.current = false;
    setBlankSheetOpen(false);
    setInlineBroadcast(null);
  }, [authGeneration, authStatus]);

  useEffect(() => {
    if (!pendingInputFocus.current || turnBusy || customizing) return;
    pendingInputFocus.current = false;
    inputRef.current?.focus();
  }, [conversationGeneration, blankSheetOpen, turnBusy, customizing]);

  const syncScrollBottom = useCallback(() => {
    const element = transcriptRef.current;
    if (element === null) {
      setShowScrollBottom(false);
      return;
    }
    const distanceFromBottom = element.scrollHeight - element.scrollTop - element.clientHeight;
    setShowScrollBottom(distanceFromBottom > 140);
  }, []);

  // 仅在用户主动发送新消息后滚动一次以展示刚发出的问题；流式输出、助手回复与重新摊开均不自动向下滚动。
  useEffect(() => {
    const element = transcriptRef.current;
    if (element === null || !sheetShown) {
      setShowScrollBottom(false);
      return;
    }
    if (pendingScrollToUser.current) {
      element.scrollTop = element.scrollHeight;
      pendingScrollToUser.current = false;
    }
    if (transcript.length === 0 && progress.streamText.length === 0) {
      setShowScrollBottom(false);
      return;
    }
    syncScrollBottom();
  }, [sheetShown, transcript, progress.streamText, turnBusy, syncScrollBottom]);

  const scrollToBottom = () => {
    const container = transcriptRef.current;
    if (container === null) return;
    setShowScrollBottom(false);
    const reduced = document.documentElement.dataset.fx === 'lite'
      || (typeof window.matchMedia === 'function'
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    if (typeof container.scrollTo === 'function') {
      container.scrollTo({
        top: container.scrollHeight,
        behavior: reduced ? 'auto' : 'smooth',
      });
    } else {
      container.scrollTop = container.scrollHeight;
    }
  };

  // Esc 收起对话层。焦点在别的浮层（设置、搜索、群发/备忘抽屉）里时不管，那些浮层自己处理 Esc。
  useEffect(() => {
    if (!sheetShown || inlineBroadcast !== null || memoEntryState !== undefined) return undefined;
    const closeOnEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing || event.repeat) return;
      const target = event.target;
      if (target instanceof Node && target !== document.body
          && pageRef.current?.contains(target) !== true) return;
      setHistoryOpen(false);
      closeSheet();
    };
    document.addEventListener('keydown', closeOnEscape);
    return () => document.removeEventListener('keydown', closeOnEscape);
  }, [sheetShown, inlineBroadcast, memoEntryState, closeSheet]);

  useEffect(() => {
    const pageEl = pageRef.current;
    if (!sheetShown || pageEl === null) return undefined;
    const dockEl = composerDockRef.current;
    if (dockEl === null) return undefined;
    const updateClearance = () => {
      const dockHeight = Math.ceil(dockEl.getBoundingClientRect().height);
      const clearance = Math.max(260, dockHeight + 72);
      pageEl.style.setProperty('--sheet-bottom-clearance', `${clearance}px`);
      syncScrollBottom();
    };
    updateClearance();
    const dockObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(updateClearance) : null;
    dockObserver?.observe(dockEl);
    window.addEventListener('resize', updateClearance);
    return () => {
      dockObserver?.disconnect();
      window.removeEventListener('resize', updateClearance);
      pageEl.style.removeProperty('--sheet-bottom-clearance');
    };
  }, [sheetShown, syncScrollBottom]);

  // 对话纸摊开时，后面的首页既不进读屏的树，也不能被 Tab 到；组件照常挂着。
  useEffect(() => {
    if (deskRef.current !== null) deskRef.current.inert = sheetShown;
  }, [sheetShown]);

  // 仅从 useEMobile 读取只读通知摘要供首页「通知与消息」卡展示，绝不挂载 NotificationPane 或触发 markOldRead。
  const emobilePhase = useEMobile((state) => state.status.phase);
  const emobileTargets = useEMobile((state) => state.targets);
  const emobileUnread = useEMobile((state) => state.unread);
  const emobileHistories = useEMobile((state) => state.histories);
  const emobileListLoading = useEMobile((state) => state.listLoading);
  const emobileListFailed = useEMobile((state) => state.listFailed);
  const oldNotifications = useMemo<OldNotificationsSnapshot>(() => {
    const sources = Object.values(emobileTargets)
      .filter((target) => target.isNotification === true && target.listed)
      .sort((a, b) => (b.timestamp ?? 0) - (a.timestamp ?? 0) || a.targetId.localeCompare(b.targetId));
    let unreadTotal = 0;
    const items: OldNotificationItem[] = sources.map((source) => {
      const key = targetKey(source);
      const count = emobileUnread[key] ?? 0;
      unreadTotal += count;
      const messages = emobileHistories[key]?.messages;
      const latest = messages?.[messages.length - 1];
      const latestTime = latest ? (latest.timestamp ?? latest.receivedAt) : 0;
      const targetTime = source.timestamp ?? 0;
      const latestText = latest ? latest.card?.title || latest.text || latest.card?.description || '' : '';
      const useLatest = latest !== undefined && latestTime >= targetTime && Boolean(latestText);
      const summary = useLatest ? latestText : (source.notificationPreview || source.summary || '');
      const rawLink = useLatest ? latest.notificationLink : source.notificationLink;
      const timestamp = Math.max(targetTime, latestTime) || null;
      return {
        sourceKey: key,
        title: source.title.trim() || '应用通知',
        summary: summary.trim(),
        timestamp,
        unread: count,
        link: safeNotificationLink(rawLink),
      };
    });
    return {
      phase: emobilePhase,
      listLoading: emobileListLoading,
      listFailed: emobileListFailed,
      unreadTotal,
      items,
    };
  }, [emobilePhase, emobileTargets, emobileUnread, emobileHistories, emobileListLoading, emobileListFailed]);

  return (
    <div
      className={styles.page}
      data-mode={sheetShown ? 'chat' : 'desk'}
      ref={pageRef}
    >
      {/* 所在页由左侧窄栏高亮表明，标题只留给读屏软件定位，不占版面。 */}
      <h1 className={styles.pageTitle}>AI 助手</h1>

      {memoEntryState !== undefined ? (
        <Drawer open onClose={closeMemoEntry} title="办理备忘">
          {memoEntry === null ? <Alert type="warning" title="备忘办理入口不可用，请重新查询。" /> : (
            <MemoCard
              entry={memoEntry}
              key={`${authGeneration}/${memoEntry.operation}/${memoEntry.memoId ?? ''}`}
              onAsk={(question, context) => {
                closeMemoEntry();
                askFromDesk(question, context);
              }}
              size="auto"
            />
          )}
        </Drawer>
      ) : null}

      {inlineBroadcast !== null ? (
        <BroadcastDrawer
          draftId={null}
          inlineDraft={inlineBroadcast.draft}
          key={`${authGeneration}/${draftSession?.revision ?? 0}/${inlineBroadcast.draft.id}`}
          onClose={() => setInlineBroadcast(null)}
          open
          sessionBinding={inlineBroadcast.scope}
        />
      ) : null}

      <div
        className={styles.scroll}
        data-desk-occluded={sheetShown ? 'true' : 'false'}
        ref={deskRef}
      >
        <div className={styles.deskWrap}>
          <Desk oldNotifications={oldNotifications} onAsk={askFromDesk} />
        </div>
      </div>

      {/*
        对话纸：摊在首页上的一层。消息只在纸里滚，不带动页面；点纸外、按 Esc 或右上角缩小，
        回到首页。缩小只是藏起来，进行中的任务照常跑，所以这一层不卸载。
      */}
      {sheetMounted ? (
        <div className={styles.layer} hidden={!chatSheetOpen}>
          <button
            aria-label="缩小对话，回到首页"
            className={styles.veil}
            onClick={closeSheet}
            tabIndex={-1}
            type="button"
          />
          <div className={styles.sheet}>
            <header className={styles.sheetHead}>
              <span aria-hidden="true" className={styles.sheetMark}>
                <Icon name="sparkle" size={15} strokeWidth={2} />
              </span>
              <h2 className={styles.sheetTitle}>对话</h2>
              {topic === null ? null : <span className={styles.sheetTopic}>{topic}</span>}
              <span className="wb-grow" />
              <button
                className="wb-btn wb-btn-quiet wb-btn-sm"
                onClick={() => {
                  setHistoryOpen(false);
                  startFreshSession({ keepSheetOpen: true, focusInput: true });
                }}
                onMouseDown={(event) => event.preventDefault()}
                type="button"
              >
                <Icon name="plus" size={17} />
                新对话
              </button>
              <button
                aria-label="缩小对话"
                className="wb-btn wb-btn-quiet wb-btn-icon"
                onClick={closeSheet}
                title="缩小，回到首页（Esc）"
                type="button"
              >
                <Icon name="minus" size={18} strokeWidth={2} />
              </button>
            </header>
            <div
              className={styles.sheetBody}
              data-chat-focus-fallback="true"
              tabIndex={-1}
              ref={transcriptRef}
              onScroll={(event) => {
                const { scrollTop, scrollHeight, clientHeight } = event.currentTarget;
                const distanceFromBottom = scrollHeight - scrollTop - clientHeight;
                setShowScrollBottom(distanceFromBottom > 140);
              }}
            >
            {inConversation ? (
            <section
              aria-busy={turnBusy}
              aria-label="办理会话"
              aria-live="polite"
              className={styles.thread}
            >
              {transcript.length === 0 ? null : (
                <ol className={styles.messageList}>
                  {transcript.map((entry, index) => {
                    const assistantText = entry.role === 'assistant' ? visibleAssistantText(entry) : null;
                    const allowEntryBroadcast = entry.role === 'assistant'
                      && !viewOnly
                      && entry.readOnly !== true
                      && !turnTempInfo.temporaryEntryIndices.has(index);
                    const itemKey = entry.role === 'assistant' && entry.imBroadcastProposal !== undefined
                      ? `broadcast-${entry.imBroadcastProposal.proposalId}`
                      : `${conversationGeneration}-${entry.role}-${index}`;
                    return (
                    <li
                      className={`${styles.messageRow} ${
                        entry.role === 'user' ? styles.userRow : styles.assistantRow
                      }`}
                      key={itemKey}
                    >
                      <article
                        className={`${styles.message} ${
                          entry.role === 'user'
                            ? styles.userMessage
                            : styles[entry.presentationKind]
                        }`}
                      >
                        {entry.role === 'assistant' ? (
                          <span aria-hidden="true" className={styles.aiMark}>
                            <Icon name="sparkle" size={15} strokeWidth={2} />
                          </span>
                        ) : null}
                        <div className={styles.messageMeta}>
                          <span className={styles.speaker}>{entry.role === 'user' ? '你' : 'EternalAI'}</span>
                          {entry.role === 'assistant' ? (
                            <span className={styles.statusLabel}>
                              {presentationLabels[entry.presentationKind]}
                            </span>
                          ) : null}
                        </div>
                        {entry.role === 'user' && entry.attachments?.length ? (
                          <ul aria-label="附件" className={styles.messageAttachments}>
                            {entry.attachments.map((attachment) => (
                              <li key={attachment.artifact_id}>
                                <a href={attachmentDownloadUrl(attachment.artifact_id)} download>
                                  {attachment.filename}
                                </a>
                              </li>
                            ))}
                          </ul>
                        ) : null}
                        {entry.role === 'assistant'
                          ? (assistantText !== null
                            ? <AnswerText className={styles.messageText} text={assistantText} />
                            : null)
                          : <p className={styles.messageText}>{entry.text}</p>}
                        {entry.role === 'assistant' && entry.sheetFillResult !== undefined ? (
                          <SheetFillResultCard
                            allowBroadcast={allowEntryBroadcast}
                            onOpenBroadcast={openInlineBroadcast}
                            readOnly={entry.readOnly === true}
                            result={entry.sheetFillResult}
                          />
                        ) : null}
                        {entry.role === 'assistant' && entry.reportJobId !== undefined ? (
                          <ReportJobCard
                            allowBroadcast={allowEntryBroadcast}
                            jobId={entry.reportJobId}
                            onOpenBroadcast={openInlineBroadcast}
                            onStatusChange={handleReportJobStatus}
                          />
                        ) : null}
                        {entry.role === 'assistant'
                          && entry.imBroadcastProposal !== undefined
                          && allowEntryBroadcast ? (
                          <ChatBroadcastCard
                            authGeneration={authGeneration}
                            conversationGeneration={conversationGeneration}
                            isArtifactUploaded={isUploadedInAuthGeneration}
                            onPrefillPrompt={askFromDesk}
                            proposal={entry.imBroadcastProposal}
                            restrictedArtifactIds={turnTempInfo.restrictedArtifactIds}
                            sessionId={currentSessionId}
                          />
                        ) : null}
                        {entry.role === 'assistant' && entry.sheetFillPlan !== undefined
                          && entry.reportJobId === undefined && entry.responseId !== null ? (
                          <SheetFillPlanCard
                            key={`${authGeneration}/${entry.responseId}`}
                            plan={entry.sheetFillPlan}
                            responseId={entry.responseId}
                            sessionId={currentSessionId}
                            recoveryScope={recoveryScope}
                            cancelled={entry.sheetFillCancelled === true}
                            onAccepted={(jobId) => acceptSheetFill(entry.responseId!, jobId)}
                            onCancel={() => settleSheetFill(entry.responseId!, 'cancelled')}
                          />
                        ) : null}
                        {entry.role === 'assistant' && entry.userSkill !== undefined ? (
                          <UserSkillCard
                            key={`${authGeneration}/${entry.responseId ?? index}`}
                            payload={entry.userSkill}
                            sessionId={currentSessionId}
                            onAsk={askFromDesk}
                            onExportAccepted={(jobId) => {
                              reportJobStatusRef.current.set(jobId, 'active');
                              attachReportJob(entry, jobId);
                              rememberReportJob(recoveryScope, jobId);
                              setReportJobIds(recoveryScope === null ? [] : loadReportJobs(recoveryScope));
                            }}
                          />
                        ) : null}
                        {entry.role === 'assistant' ? entry.readOnly ? (
                          <HistoryDetails entry={entry} />
                        ) : (
                          <AssistantDetails
                            busy={requestPending || progress.active}
                            entry={entry}
                            onAction={submitConfirmation}
                            sessionId={currentSessionId}
                            onClarifyScope={(branch) => {
                              setPendingDeskContext(null);
                              const prompt = `请补充「${branch.target}」的明确范围：`;
                              if (branch.retention === 'normal') {
                                useAIDockStore
                                  .getState()
                                  .setVerifiedNormalDraft(prompt, 'normal_branch_clarify', null);
                              } else {
                                useAIDockStore.getState().setRestrictedDraft(prompt, null);
                              }
                              inputRef.current?.focus();
                            }}
                            onContinueBranch={(branchId, reference) => {
                              if (currentSessionId === null || viewOnly || requestPending || progress.active) {
                                return Promise.resolve({
                                  status: 'failed',
                                  message: '当前状态暂不可继续查询，请稍后再试。',
                                });
                              }
                              return continueSourceBranch({
                                entry,
                                branchId,
                                reference,
                                sessionId: currentSessionId,
                                authGeneration,
                                conversationGeneration,
                                useBrowserTransport: browserAvailable,
                                beginProgress,
                                stopProgress,
                              });
                            }}
                            terminalNotice={confirmationNotice(entry.responseId)}
                          />
                        ) : null}
                        {(() => {
                          if (entry.role !== 'assistant' || entry.imBroadcastProposal !== undefined) return null;
                          const hasText = Boolean(entry.text.trim());
                          const hasRestrictedBranch = hasRestrictedOrClarificationBranch(entry.multiSource);
                          const deliveryText = hasRestrictedBranch
                            ? (entry.multiSource === undefined
                              ? null
                              : multiSourceNormalSummaryText(entry.multiSource))
                            : (hasText ? entry.text : null);
                          const canSaveSkill = entry.presentationKind === 'completed'
                            && entry.readOnly === undefined
                            && !isTemporaryChatReply(entry)
                            && entry.multiSource?.completion !== 'none'
                            && entry.userSkill === undefined
                            && entry.reportJobId === undefined
                            && entry.sheetFillPlan === undefined
                            && entry.sheetFillResult === undefined
                            && index === transcript.length - 1
                            && hasText;
                          const canDeliver = entry.presentationKind === 'completed'
                            && entry.readOnly === undefined
                            && !isTemporaryChatReply(entry)
                            && entry.multiSource?.completion !== 'none'
                            && entry.reportJobId === undefined
                            && entry.sheetFillPlan === undefined
                            && entry.sheetFillResult === undefined
                            && entry.userSkill === undefined
                            && deliveryText !== null;
                          const copyText = safeCopyableAnswerText(
                            turnTempInfo.temporaryEntryIndices.has(index)
                              ? { ...entry, temporaryTurn: true }
                              : entry,
                          );
                          const dispatchText = chatReplyDispatchText(entry);
                          const broadcastText = canDeliver && allowEntryBroadcast
                            ? (hasRestrictedBranch ? deliveryText : assistantText)
                            : null;
                          if (
                            copyText === null &&
                            !canSaveSkill &&
                            !canDeliver &&
                            broadcastText === null &&
                            dispatchText === null
                          ) {
                            return null;
                          }
                          return (
                            <div aria-label="回复操作" className={styles.messageActions} role="toolbar">
                              {copyText !== null ? <CopyAnswerButton text={copyText} /> : null}
                              {canSaveSkill ? (
                                <button
                                  className={styles.actionBtn}
                                  onClick={() => askFromDesk('把刚才的查询保存为功能')}
                                  type="button"
                                >
                                  <Icon name="star" size={13} strokeWidth={1.9} />
                                  <span>保存为功能</span>
                                </button>
                              ) : null}
                              {canDeliver && deliveryText !== null ? (
                                <DeliveryComposerButton
                                  attachments={deliveryAttachments}
                                  className={styles.actionBtn}
                                  compact
                                  key={`${authGeneration}/${currentSessionId}/${index}`}
                                  text={deliveryText}
                                />
                              ) : null}
                              {broadcastText !== null ? (
                                <button
                                  className={styles.actionBtn}
                                  onClick={() => openInlineBroadcast({
                                    text: broadcastText,
                                    artifacts: [],
                                    defaultSelectedArtifacts: false,
                                  })}
                                  type="button"
                                >
                                  <Icon name="users" size={13} strokeWidth={1.9} />
                                  <span>IM 群发</span>
                                </button>
                              ) : null}
                              {dispatchText !== null ? (
                                <button
                                  className={styles.actionBtn}
                                  disabled={draftSession === null}
                                  onClick={() => {
                                    const messageDraftId = randomUuid();
                                    if (!pendingDispatchMessage.save(draftSession, { id: messageDraftId, text: dispatchText })) return;
                                    console.info('[work-dispatch]', { stage: 'message_draft_prepared', source: 'chat_reply' });
                                    navigate(NEW_DISPATCH_HREF, { state: { messageDraftId } });
                                  }}
                                  type="button"
                                >
                                  <Icon name="todo" size={13} strokeWidth={1.9} />
                                  <span>转为交办</span>
                                </button>
                              ) : null}
                            </div>
                          );
                        })()}
                      </article>
                    </li>
                    );
                  })}
                </ol>
              )}

              {savedReportJobIds.filter((jobId) => !transcriptReportJobs.has(jobId)).map((jobId) => (
                <ReportJobCard key={`saved-${jobId}`} jobId={jobId} readOnly />
              ))}
              {recoveredReportJobIds.filter((jobId) => !transcriptReportJobs.has(jobId)).map((jobId) => (
                <ReportJobCard
                  key={jobId}
                  jobId={jobId}
                  onStatusChange={handleReportJobStatus}
                  onDismiss={() => {
                    reportJobStatusRef.current.delete(jobId);
                    retireIfInitiallyTerminalRef.current.delete(jobId);
                    forgetReportJob(recoveryScope, jobId);
                    setReportJobIds(recoveryScope === null ? [] : loadReportJobs(recoveryScope));
                  }}
                />
              ))}
              {recoveredSheetFills.filter((item) => !transcriptSheetFills.has(item.responseId))
                .map((item) => (
                  <SheetFillPlanCard
                    key={`${authGeneration}/${item.responseId}`}
                    plan={item.plan}
                    responseId={item.responseId}
                    sessionId={item.sessionId}
                    recoveryScope={recoveryScope}
                    onAccepted={(jobId) => acceptSheetFill(item.responseId, jobId)}
                    onDismiss={() => {
                      forgetPendingSheetFill(recoveryScope, item.responseId);
                      setPendingSheetFills(recoveryScope === null ? []
                        : loadPendingSheetFills(recoveryScope));
                    }}
                  />
                ))}
              {visibleBrowserTarget === null ? null : (
                <BrowserRunMonitor
                  key={`${visibleBrowserTarget.requestGeneration}/${visibleBrowserTarget.accepted.run_id}`}
                  target={visibleBrowserTarget}
                  onTerminal={setBrowserTerminal}
                  onHandoff={setBrowserHandoff}
                  fillStopMode={activeSkillId === 'd_form_fill_stop'}
                  onRecoverOriginal={visibleBrowserTarget.originalSubmission === null ? null : () => {
                    const original = visibleBrowserTarget.originalSubmission;
                    if (original !== null) submit(original);
                  }}
                  recovering={requestPending}
                  recoveryRevision={browserRecoveryRevision}
                />
              )}
              {!browserIdentityReady && browserTarget !== null ? (
                <Alert type="warning" showIcon title="正在核对浏览器任务身份"
                  action={<Button onClick={requestIdentityRecheck}>重试核对</Button>} />
              ) : null}
              {browserStorageError && visibleBrowserTarget !== null ? (
                <Alert type="warning" showIcon title="刷新后可能无法恢复此浏览器任务" />
              ) : null}
              {pendingSubmission !== null && submissionIsCurrent(pendingSubmission) ? (
                <Alert type="info" showIcon title="浏览器任务正在准备，尚未生成运行记录"
                  action={<Button disabled={requestPending || sessionWorkbook.removing || !browserIdentityReady}
                    onClick={() => submit(pendingSubmission)}>继续检查</Button>} />
              ) : null}
              {retrySubmission !== null && submissionIsCurrent(retrySubmission) ? (
                <Alert type="warning" showIcon title={browserTarget?.originalSubmission === retrySubmission
                  ? '原任务恢复结果尚未确认，可重试原请求' : '提交结果尚未确认，可使用原请求继续检查'}
                  action={<Button disabled={requestPending || sessionWorkbook.removing || !browserIdentityReady}
                    onClick={() => submit(retrySubmission)}>检查原请求</Button>} />
              ) : null}

              {requestPending || progress.active ? (
                <ChatProgressPanel
                  onCancel={progress.active ? () => { void cancelProgress(); } : undefined}
                  progress={progress}
                />
              ) : null}

              {lastEntryFailed && !requestPending
                && visibleBrowserTarget === null && pendingSubmission === null ? (
                <p className={styles.failureNotice}>
                  上面这一条没有办成。这里显示的是原因，不是「你没有要办的事」。
                </p>
              ) : null}
            </section>
            ) : (
              <section aria-label="新对话" className={styles.emptySheet}>
                <span aria-hidden="true" className={styles.emptySheetMark}>
                  <Icon name="sparkle" size={22} strokeWidth={1.9} />
                </span>
                <h3 className={styles.emptySheetTitle}>有什么可以帮你的？</h3>
                <p className={styles.emptySheetHint}>
                  直接输入问题，或点选下方快捷指令开始新对话
                </p>
              </section>
            )}
            </div>
          </div>
        </div>
      ) : null}

      {/*
        输入框浮在页面底部正中：平时收成一行，点进去或有内容时展开。外面那圈缓慢旋转的彩色细边
        是「对 AI 说话」的统一记号。快捷指令在没有对话时排在它上方，一直看得到。
      */}
      <div className={styles.composerDock} ref={composerDockRef}>
        <div className={styles.composerNotices}>
          {authStatus === 'authenticated' && !requestMetadataReady ? (
            <Alert type="info" showIcon title="正在核对当前会话信息，核对完成后可发送"
              action={<Button onClick={requestIdentityRecheck}>重新核对</Button>} />
          ) : null}
          {browserHandoff && visibleBrowserTarget !== null ? <BrowserHandoffComposerNotice /> : null}
          {viewOnly ? <Alert type="info" showIcon title={VIEW_ONLY_NOTICE} /> : null}
        </div>
        {customizing ? <HomeCustomizeBar /> : null}
        {sheetShown && showScrollBottom && !customizing && !historyOpen ? (
          <button
            aria-label="回到底部"
            className={styles.scrollBottomBtn}
            onClick={scrollToBottom}
            onMouseDown={(event) => event.preventDefault()}
            type="button"
          >
            <Icon name="chevron" size={15} strokeWidth={2.2} />
            <span>回到底部</span>
          </button>
        ) : null}
        {inConversation && !chatSheetOpen && !customizing ? (
          <button
            className={styles.resume}
            onClick={() => setChatSheetOpen(true)}
            onMouseDown={(event) => event.preventDefault()}
            type="button"
          >
            <span aria-hidden="true" className={styles.resumeDot} data-busy={requestPending ? 'true' : 'false'} />
            <b>回到对话</b>
            <span className={styles.resumeTopic}>
              {requestPending || progress.active
                ? chatProgressHeadline(progress)
                : topic ?? '有一件事在等你处理'}
            </span>
            {askedCount > 1 ? <small className="wb-num">{`${askedCount} 问`}</small> : null}
            <Icon name="up" size={15} strokeWidth={2} />
          </button>
        ) : null}
        {inConversation || customizing ? null : (
          <div aria-label="可以这样问我" className={styles.chips} role="group">
            {STARTER_PROMPTS.map((prompt) => (
              <button
                key={prompt.key}
                onClick={() => askFromDesk(prompt.label)}
                onMouseDown={(event) => event.preventDefault()}
                title={prompt.description}
                type="button"
              >
                {prompt.label}
              </button>
            ))}
          </div>
        )}
        {historyOpen ? (
          <ConversationHistory
            currentSessionId={currentSessionId}
            currentHistoryId={currentHistoryId}
            onOpen={openSavedConversation}
            onDeleted={(item) => {
              const state = useAIDockStore.getState();
              const openedRow = state.savedConversation !== null
                && state.savedConversation.sessionId === state.sessionId
                && state.savedConversation.historyId === item.session_id;
              if (openedRow || (item.client_session_id !== null
                  && state.sessionId === item.client_session_id)) {
                startFreshSession({ keepSheetOpen: sheetShown, focusInput: sheetShown });
              }
            }}
          />
        ) : null}
        {!customizing && !viewOnly && sessionWorkbook.workbook !== null ? (
          <ChatWorkbookBar
            busy={turnBusy}
            onRemove={() => { void sessionWorkbook.clear(); }}
            removeError={sessionWorkbook.removeError}
            removing={sessionWorkbook.removing}
            workbook={sessionWorkbook.workbook}
          />
        ) : null}
        <form
          className={`${styles.composer} wb-ring`}
          hidden={customizing}
          data-busy={turnBusy ? 'true' : 'false'}
          data-focus-ring="host"
          data-open={composerOpen ? 'true' : 'false'}
          onClick={(event) => {
            if (event.target === event.currentTarget) inputRef.current?.focus();
          }}
          onSubmit={handleSubmit}
        >
          <span aria-hidden="true" className="wb-ringfx"><i /><b /></span>
          {attachmentsOpen ? (
            <div className={styles.attachments}>
              <ChatAttachmentBar controller={chatAttachments} allowed={attachmentsAllowed} />
              <div className={styles.localImFiles}>
                <div className={styles.localImFileRow}>
                  <Button
                    disabled={!localImFilesAllowed || turnBusy || localBroadcastFiles.length >= OLD_MAX_FILES}
                    htmlType="button"
                    icon={<Icon name="paperclip" size={13} />}
                    onClick={() => localBroadcastFileInputRef.current?.click()}
                    size="small"
                  >
                    添加本地 IM 文件（支持 .docx/.pdf/图片，仅向 AI 提供文件名，不上传文件内容）
                  </Button>
                  <input
                    hidden
                    multiple
                    onChange={(event) => {
                      addStagedLocalBroadcastFiles(event.target.files);
                      event.target.value = '';
                    }}
                    ref={localBroadcastFileInputRef}
                    type="file"
                  />
                  {localBroadcastFiles.length > 0 ? (
                    <Text type="secondary">已暂存 {localBroadcastFiles.length} / {OLD_MAX_FILES} 个本地 IM 文件</Text>
                  ) : null}
                </div>
                {localBroadcastFileNotice ? (
                  <Text type="warning" role="status">{localBroadcastFileNotice}</Text>
                ) : null}
                {localBroadcastFiles.length > 0 ? (
                  <ul aria-label="本地 IM 文件" className={styles.localImFileList}>
                    {localBroadcastFiles.map((entry) => (
                      <li className={styles.localImFileChip} key={entry.uid}>
                        <span className={styles.localImFileName} title={entry.file.name}>
                          {entry.file.name}
                        </span>
                        <Text type="secondary">{formatBytes(entry.file.size)}</Text>
                        <button
                          aria-label={`移除本地 IM 文件 ${entry.file.name}`}
                          className={styles.localImFileRemove}
                          onClick={() => {
                            setLocalBroadcastFiles((current) => current.filter((item) => item.uid !== entry.uid));
                            setLocalBroadcastFileNotice(null);
                          }}
                          type="button"
                        >
                          <Icon name="close" size={12} />
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
              {deliveryAttachments.length > 0 || broadcastAttachments.length > 0 ? (
                <Space size={8} wrap>
                  {deliveryAttachments.length > 0 ? <DeliveryComposerButton
                    key={`${authGeneration}/${currentSessionId}/attachments`}
                    text="" attachments={deliveryAttachments} /> : null}
                  {broadcastAttachments.length > 0 ? (
                    <Button
                      htmlType="button"
                      onClick={() => openInlineBroadcast({
                        text: '',
                        artifacts: broadcastAttachments.map((item) => ({
                          artifactId: item.artifact_id,
                          filename: item.filename,
                        })),
                        defaultSelectedArtifacts: broadcastAttachments.length === 1,
                      })}
                    >
                      IM 群发
                    </Button>
                  ) : null}
                </Space>
              ) : null}
            </div>
          ) : null}
          {pendingDeskContext !== null ? (
            <div className={styles.deskContextChip} role="note">
              <span>来自卡片：{describeDeskContext(pendingDeskContext)}</span>
              <button
                aria-label="清除卡片语境"
                className={styles.deskContextClear}
                onClick={() => setPendingDeskContext(null)}
                title="改为空白普通提问"
                type="button"
              >
                <Icon name="close" size={13} />
              </button>
            </div>
          ) : null}
          <SkillMentionTag mention={mention} />
          <SkillMentionList mention={mention} />
          {mentionNotice ? <Text type="warning" role="status">{mentionNotice}</Text> : null}
          <textarea
            aria-label="办理请求"
            className={styles.input}
            disabled={turnBusy}
            id="chat-request"
            onChange={(event) => {
              const value = event.target.value;
              setDraft(value);
              if (value.trim() === '' && pendingDeskContext !== null) {
                setPendingDeskContext(null);
              }
              mention.sync(value, event.target.selectionStart);
              if (mentionNotice) setMentionNotice('');
              if (retrySubmission !== null && value.trim() !== retrySubmission.message) {
                setRetrySubmission(null);
              }
            }}
            onSelect={(event) => {
              mention.sync(event.currentTarget.value, event.currentTarget.selectionStart);
            }}
            onCompositionStart={mention.composition.onCompositionStart}
            onCompositionEnd={mention.composition.onCompositionEnd}
            onKeyDown={(event) => {
              if (mention.onKeyDown(event)) return;
              // While the IME composes, Enter belongs to the IME, never to sending.
              if (mention.isComposing()) return;
              handleRequestKeyDown(event);
            }}
            placeholder="交代一件事，或者问个问题"
            ref={inputRef}
            rows={1}
            value={draft}
          />
          <div className={styles.composerBar}>
            <button
              aria-label="添加表格"
              aria-pressed={attachmentsOpen}
              className={`wb-btn wb-btn-quiet wb-btn-sm ${styles.clip}`}
              disabled={!attachmentsAllowed || turnBusy}
              onClick={() => { setAttachmentsToggled((open) => !open); }}
              title="添加表格"
              type="button"
            >
              <Icon name="paperclip" size={17} />
              <span>添加表格</span>
            </button>
            <button
              aria-expanded={historyOpen}
              className={`wb-btn wb-btn-quiet wb-btn-sm ${styles.barExtra}`}
              onClick={() => setHistoryOpen((open) => !open)}
              type="button"
            >
              <Icon name="history" size={17} />
              历史对话
            </button>
            <button
              aria-expanded={skillsPanelOpen}
              className={`wb-btn wb-btn-quiet wb-btn-sm ${styles.barExtra}`}
              onClick={() => setSkillsPanelOpen(true)}
              type="button"
            >
              <Icon name="grid" size={17} />
              我的功能
            </button>
            {inConversation && !chatSheetOpen ? (
              <button
                className={`wb-btn wb-btn-quiet wb-btn-sm ${styles.barExtra}`}
                onClick={() => startFreshSession({ focusInput: true })}
                onMouseDown={(event) => event.preventDefault()}
                type="button"
              >
                <Icon name="plus" size={17} />
                新对话
              </button>
            ) : null}
            {browserAvailable && browserIdentityReady && activeSkillId !== 'd_form_fill_stop' ? (
              <span className={styles.barExtra}>
                <Checkbox checked={browserOptIn} onChange={(event) => {
                  setBrowserOptIn(event.target.checked);
                  if (event.target.checked && mention.binding !== null) {
                    mention.clear();
                    setMentionNotice('已改用浏览器只读技能，指定的功能已取消。');
                  }
                }}>
                  使用浏览器只读技能
                </Checkbox>
              </span>
            ) : null}
            <span className={styles.hint}>Enter 发送</span>
            <button
              aria-label="发送"
              className={`wb-btn wb-btn-primary ${styles.send}`}
              data-loading={turnBusy ? 'true' : 'false'}
              disabled={!canSend}
              title="发送"
              type="submit"
            >
              <span
                aria-hidden="true"
                className={styles.sendSpinner}
                data-spinner={turnBusy ? 'true' : undefined}
              >
                <Icon name={turnBusy ? 'retry' : 'up'} size={18} strokeWidth={2} />
              </span>
            </button>
          </div>
        </form>
        {customizing ? null : (
          <p className={styles.aiDisclaimer}>AI辅助生成，仅供参考</p>
        )}
        <MySkillsPanel open={skillsPanelOpen} onClose={() => setSkillsPanelOpen(false)}
          onUse={(item) => mention.insert(item)} />
      </div>
    </div>
  );
}
