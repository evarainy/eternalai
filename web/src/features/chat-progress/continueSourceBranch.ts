import { ApiError } from '../../api/mutator';
import {
  clearChatRequestInFlight,
  markChatRequestInFlight,
} from '../../app/reauthRestore';
import type { MultiSourceBranchContinuationResult } from './MultiSourceResultCard';
import {
  isTemporaryMultiSource,
  isValidSourceActionRef,
  mergeContinuationBranch,
  multiSourceSafeSummaryText,
  type SourceBranchView,
} from '../../contracts/multiSourceResult';
import {
  projectResponse,
  shouldShowMultiSourceAnswer,
} from '../../contracts/runtimeProjection';
import { handleApiV1RuntimeHandlePost } from '../../generated/runtime/runtime';
import { randomUuid } from '../../shared/lib/randomUuid';
import { useAIDockStore, type TranscriptEntry } from '../../stores/aiDockStore';
import { useAuthStore } from '../../stores/authStore';
import { submitOrdinaryBrowserCapableMessage } from '../../api/browser';

export interface ContinueSourceBranchOptions {
  readonly entry: TranscriptEntry;
  readonly branchId: string;
  readonly reference: string;
  readonly sessionId: string;
  readonly authGeneration: number;
  readonly conversationGeneration: number;
  readonly useBrowserTransport: boolean;
  readonly beginProgress: (
    requestId: string,
    sessionId: string,
    generation: number,
    conversationGeneration: number,
  ) => void;
  readonly stopProgress: (requestId?: string) => void;
}

const PAGINATION_ANSWER_NOTICE_PREFIX = '注：以下总结基于首次查询结果，';

function stripPaginationAnswerNotice(text: string): string {
  if (!text.startsWith(PAGINATION_ANSWER_NOTICE_PREFIX)) return text;
  const newlineIndex = text.indexOf('\n');
  return newlineIndex === -1 ? '' : text.slice(newlineIndex + 1).replace(/^\n+/, '');
}

function annotateAnswerForPageContinuation(
  originalText: string,
  branchCount: number,
  updatedBranch: SourceBranchView,
): string {
  const baseText = stripPaginationAnswerNotice(originalText.trim());
  const detail =
    branchCount > 1
      ? '下方部分来源已切页。'
      : updatedBranch.coverage?.page != null
        ? `下方「${updatedBranch.target}」当前已切至第 ${updatedBranch.coverage.page} 页。`
        : `下方「${updatedBranch.target}」当前已切至续查页。`;
  const notice = `${PAGINATION_ANSWER_NOTICE_PREFIX}${detail}`;
  return baseText.length > 0 ? `${notice}\n\n${baseText}` : notice;
}

export async function continueSourceBranch({
  entry,
  branchId,
  reference,
  sessionId,
  authGeneration,
  conversationGeneration,
  useBrowserTransport,
  beginProgress,
  stopProgress,
}: ContinueSourceBranchOptions): Promise<MultiSourceBranchContinuationResult> {
  if (entry.role !== 'assistant' || entry.multiSource === undefined || !isValidSourceActionRef(reference)) {
    return { status: 'stale', message: '续查引用无效，请重新发起查询。' };
  }
  const initialTargetBranch = entry.multiSource.branches.find((branch) => branch.id === branchId);
  const initialAction = initialTargetBranch?.actions.find((action) => action.reference === reference);
  if (initialTargetBranch === undefined || initialAction === undefined) {
    return { status: 'stale', message: '续查引用无效或已失效，请重新发起查询。' };
  }
  const stillCurrent = () => {
    const auth = useAuthStore.getState();
    const dock = useAIDockStore.getState();
    return (
      auth.status === 'authenticated' &&
      auth.generation === authGeneration &&
      dock.sessionId === sessionId &&
      dock.conversationGeneration === conversationGeneration
    );
  };
  if (!stillCurrent()) {
    return { status: 'stale', message: '会话或登录状态已变化，请重新发起查询。' };
  }

  const requestId = randomUuid();
  markChatRequestInFlight(requestId);
  beginProgress(requestId, sessionId, authGeneration, conversationGeneration);
  try {
    const raw = useBrowserTransport
      ? await submitOrdinaryBrowserCapableMessage(
          '',
          sessionId,
          requestId,
          undefined,
          null,
          [],
          null,
          null,
          reference,
          true,
        )
      : await handleApiV1RuntimeHandlePost({
          channel: 'web',
          session_id: sessionId,
          client_request_id: requestId,
          message: '',
          source_action_ref: reference,
          client_capabilities: { chat_progress_v1: true, chat_progress_v2: true },
        });
    if (!stillCurrent()) {
      return { status: 'stale', message: '会话或登录状态已变化，请重新发起查询。' };
    }
    const projected = projectResponse(raw);
    if (projected.presentationKind === 'cancelled') {
      if (projected.invalidatedSourceActionRef === reference) {
        useAIDockStore.getState().invalidateSourceAction(reference);
      }
      return { status: 'failed', message: '本轮续查已取消。' };
    }
    if (projected.multiSource === undefined) {
      return { status: 'failed', message: projected.text };
    }
    const latestEntry = useAIDockStore
      .getState()
      .transcript.find((item) => item === entry);
    if (
      latestEntry === undefined ||
      latestEntry.role !== 'assistant' ||
      latestEntry.multiSource === undefined
    ) {
      return { status: 'stale', message: '原查询结果已变化，请重新发起查询。' };
    }
    const baseMulti = latestEntry.multiSource;
    const previousBranch = baseMulti.branches.find((branch) => branch.id === branchId);
    if (previousBranch === undefined) {
      return { status: 'stale', message: '原来源分支已变化，请重新发起查询。' };
    }
    const merged = mergeContinuationBranch(baseMulti, projected.multiSource, branchId);
    if (merged === null) {
      return { status: 'failed', message: '续查结果未能匹配原来源分支，请重新发起查询。' };
    }
    const updatedBranch = merged.branches.find((branch) => branch.id === branchId);
    const isPageContinuation =
      previousBranch.actions.find((action) => action.reference === reference)?.kind === 'next_page';
    const keepOriginalAnswer =
      shouldShowMultiSourceAnswer(latestEntry) &&
      !isTemporaryMultiSource(merged) &&
      merged.completion !== 'none' &&
      !merged.hasConfirmationData;
    const nextText = keepOriginalAnswer
      ? isPageContinuation && updatedBranch !== undefined
        ? annotateAnswerForPageContinuation(latestEntry.text, merged.branches.length, updatedBranch)
        : latestEntry.text
      : multiSourceSafeSummaryText(merged);
    useAIDockStore
      .getState()
      .updateMultiSourceEntry(latestEntry, merged, nextText, keepOriginalAnswer);
    return { status: 'updated' };
  } catch (error) {
    if (!stillCurrent()) {
      return { status: 'stale', message: '会话或登录状态已变化，请重新发起查询。' };
    }
    if (error instanceof ApiError) {
      if (error.status === 409 && error.code === 'source_reference_stale') {
        useAIDockStore.getState().invalidateSourceAction(reference);
        return {
          status: 'stale',
          message: '续查引用已过期或绑定已变更，请重新发起查询。',
        };
      }
      if (error.status === 409 && error.code === 'runtime_session_busy') {
        return { status: 'failed', message: '上一条查询仍在处理，请稍后再试。' };
      }
      if (error.status === 503 && error.code === 'source_reference_unavailable') {
        return { status: 'failed', message: '续查服务暂不可用，请重新发起查询。' };
      }
    }
    return { status: 'failed', message: '继续查询该来源未完成，请稍后重试或重新提问。' };
  } finally {
    clearChatRequestInFlight(requestId);
    stopProgress(requestId);
  }
}
