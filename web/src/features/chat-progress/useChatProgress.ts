import { useCallback, useEffect, useRef, useState } from 'react';
import {
  cancelChatProgress,
  subscribeChatProgress,
  type ChatProgressEvent,
  type ChatProgressStage,
} from '../../api/chatProgress';
import { useAuthStore } from '../../stores/authStore';

export interface LiveProgressBranch {
  readonly id: string;
  readonly source: string;
  readonly stage: ChatProgressStage;
  readonly status: string;
  readonly at: string;
}

export interface ReleasedProgressSegment {
  readonly seq: number;
  readonly segmentId: string;
  readonly text: string;
  readonly label?: string;
  readonly branchId?: string;
}

export interface ChatProgressState {
  readonly active: boolean;
  readonly requestId: string | null;
  readonly stage: ChatProgressStage | null;
  readonly accepted: boolean;
  readonly branches: readonly LiveProgressBranch[];
  readonly releasedSegments: readonly ReleasedProgressSegment[];
  readonly streamText: string;
  readonly cancelling: boolean;
  readonly cancelLocked: boolean;
  readonly cancelNotice: string | null;
}

export const CHAT_PROGRESS_STAGE_LABELS: Record<ChatProgressStage, string> = {
  accepted: '已受理，正在准备查询…',
  discovering: '正在识别并定位数据源…',
  reading: '正在读取各来源数据…',
  computing: '正在进行数据核对与计算…',
  checking: '正在进行安全与口径核查…',
  segment_released: '已释放通过校验的结果分段…',
  settled: '正在汇总各来源结果…',
  streaming: '正在生成回复…',
  finished: '查询已完成，正在呈现结果…',
  cancelled: '正在收口取消状态…',
};

export function chatProgressHeadline(progress: ChatProgressState): string {
  if (!progress.active || progress.stage === null) return '正在办理，请稍候…';
  return CHAT_PROGRESS_STAGE_LABELS[progress.stage];
}

const IDLE_STATE: ChatProgressState = {
  active: false,
  requestId: null,
  stage: null,
  accepted: false,
  branches: [],
  releasedSegments: [],
  streamText: '',
  cancelling: false,
  cancelLocked: false,
  cancelNotice: null,
};

interface ActiveRun {
  readonly token: number;
  readonly requestId: string;
  readonly sessionId: string;
  readonly authGeneration: number;
  readonly conversationGeneration: number;
  accepted: boolean;
  cancelling: boolean;
  cancelLocked: boolean;
  readonly close: () => void;
}

const STREAM_FLUSH_MS = 33;

export function useChatProgress(
  authGeneration: number,
  sessionId: string | null,
  conversationGeneration: number,
) {
  const [state, setState] = useState<ChatProgressState>(IDLE_STATE);
  const runRef = useRef<ActiveRun | null>(null);
  const tokenCounter = useRef(0);
  const pendingDeltaRef = useRef('');
  const flushTimerRef = useRef<number | null>(null);

  const drainBufferedDelta = useCallback(() => {
    if (flushTimerRef.current !== null) {
      window.clearTimeout(flushTimerRef.current);
      flushTimerRef.current = null;
    }
    const chunk = pendingDeltaRef.current;
    pendingDeltaRef.current = '';
    return chunk;
  }, []);

  const stop = useCallback((expectedRequestId?: string) => {
    const current = runRef.current;
    if (current === null) return;
    if (expectedRequestId !== undefined && current.requestId !== expectedRequestId) return;
    drainBufferedDelta();
    runRef.current = null;
    current.close();
    setState(IDLE_STATE);
  }, [drainBufferedDelta]);

  // Tear down only when the active stream no longer belongs to the current login/session/conversation.
  // Keeping streams whose bound sessionId matches allows `ensureSession()` (null -> uuid) on turn 1.
  useEffect(() => {
    const active = runRef.current;
    if (active === null) return;
    if (
      active.authGeneration !== authGeneration ||
      active.sessionId !== sessionId ||
      active.conversationGeneration !== conversationGeneration
    ) {
      stop();
    }
  }, [authGeneration, sessionId, conversationGeneration, stop]);

  useEffect(() => () => {
    stop();
  }, [stop]);

  const begin = useCallback(
    (
      requestId: string,
      boundSessionId: string,
      generation: number,
      convGeneration: number,
    ) => {
      drainBufferedDelta();
      const previous = runRef.current;
      if (previous !== null) {
        runRef.current = null;
        previous.close();
      }
      const token = ++tokenCounter.current;
      let hasStreamedChunk = false;
      const flushBufferedDelta = () => {
        const chunk = drainBufferedDelta();
        if (chunk.length === 0) return;
        const active = runRef.current;
        const auth = useAuthStore.getState();
        if (
          active === null ||
          active.token !== token ||
          auth.status !== 'authenticated' ||
          auth.generation !== active.authGeneration
        ) {
          return;
        }
        setState((prev) => {
          if (!prev.active || prev.requestId !== requestId) return prev;
          return {
            ...prev,
            stage: 'streaming',
            accepted: true,
            streamText: `${prev.streamText}${chunk}`,
          };
        });
      };
      setState({
        active: true,
        requestId,
        stage: null,
        accepted: false,
        branches: [],
        releasedSegments: [],
        streamText: '',
        cancelling: false,
        cancelLocked: false,
        cancelNotice: null,
      });
      const subscription = subscribeChatProgress(
        requestId,
        boundSessionId,
        (event: ChatProgressEvent) => {
          const active = runRef.current;
          const auth = useAuthStore.getState();
          if (
            active === null ||
            active.token !== token ||
            auth.status !== 'authenticated' ||
            auth.generation !== active.authGeneration
          ) {
            return;
          }
          const isAcceptedStage =
            event.stage === 'accepted' ||
            event.stage === 'discovering' ||
            event.stage === 'reading' ||
            event.stage === 'computing' ||
            event.stage === 'checking' ||
            event.stage === 'segment_released' ||
            event.stage === 'settled' ||
            event.stage === 'streaming';
          const terminal = event.stage === 'finished' || event.stage === 'cancelled';
          if (isAcceptedStage) active.accepted = true;
          if (terminal) {
            active.cancelLocked = true;
            active.cancelling = false;
          }
          const isPureTextDelta =
            event.stage === 'streaming'
            && event.reset !== true
            && event.text !== undefined
            && event.branch_id === undefined;
          if (isPureTextDelta) {
            // 首段立即上屏，后续连续分片按 ~30fps 合帧提交，减少长回答期 React 协调和 Markdown 重复解析。
            if (hasStreamedChunk) {
              pendingDeltaRef.current += event.text;
              if (flushTimerRef.current === null) {
                flushTimerRef.current = window.setTimeout(flushBufferedDelta, STREAM_FLUSH_MS);
              }
              return;
            }
            hasStreamedChunk = true;
          }
          const abortedTerminal =
            event.stage === 'cancelled'
            || (event.stage === 'finished' && event.status !== 'completed');
          const resetsStream =
            (event.stage === 'streaming' && event.reset === true)
            || event.stage === 'discovering'
            || event.stage === 'reading'
            || abortedTerminal;
          let buffered = drainBufferedDelta();
          if (resetsStream) {
            hasStreamedChunk = false;
            buffered = '';
          }
          setState((prev) => {
            if (!prev.active || prev.requestId !== requestId) return prev;
            let branches = prev.branches;
            if (
              event.branch_id !== undefined &&
              (event.stage !== 'segment_released' || event.status !== undefined)
            ) {
              const branchId = event.branch_id;
              const existingIndex = branches.findIndex((item) => item.id === branchId);
              const existing = existingIndex === -1 ? undefined : branches[existingIndex];
              const nextEntry: LiveProgressBranch = {
                id: branchId,
                source: event.source ?? existing?.source ?? 'source',
                stage: event.stage === 'segment_released' ? (existing?.stage ?? 'settled') : event.stage,
                status: event.status ?? (event.stage === 'settled' ? 'completed' : 'running'),
                at: event.at,
              };
              branches =
                existingIndex === -1
                  ? [...branches, nextEntry]
                  : branches.map((item, idx) => (idx === existingIndex ? nextEntry : item));
            }
            // Decouple releasedSegments from non-terminal stage transitions: never clear
            // already-released validated segments when stage moves to reading/computing/checking/settled.
            let releasedSegments = abortedTerminal ? [] : prev.releasedSegments;
            if (
              !abortedTerminal &&
              event.stage === 'segment_released' &&
              typeof event.text === 'string' &&
              event.text.trim().length > 0
            ) {
              const segmentId = event.segment_id ?? `seq-${event.seq}`;
              const nextSegment: ReleasedProgressSegment = {
                seq: event.seq,
                segmentId,
                text: event.text,
                ...(event.label !== undefined ? { label: event.label } : {}),
                ...(event.branch_id !== undefined ? { branchId: event.branch_id } : {}),
              };
              const existingIdx = releasedSegments.findIndex((item) => item.segmentId === segmentId);
              if (existingIdx === -1) {
                releasedSegments = [...releasedSegments, nextSegment];
              } else if (event.seq > releasedSegments[existingIdx]!.seq) {
                releasedSegments = releasedSegments.map((item, idx) =>
                  idx === existingIdx ? nextSegment : item,
                );
              }
            }
            let streamText = resetsStream
              ? ''
              : buffered.length > 0
                ? `${prev.streamText}${buffered}`
                : prev.streamText;
            if (!resetsStream && event.stage === 'streaming' && event.text !== undefined) {
              streamText = `${streamText}${event.text}`;
            }
            return {
              ...prev,
              stage: event.stage,
              accepted: prev.accepted || isAcceptedStage,
              branches,
              releasedSegments,
              streamText,
              cancelLocked: prev.cancelLocked || terminal,
              cancelling: terminal ? false : prev.cancelling,
            };
          });
        },
      );
      runRef.current = {
        token,
        requestId,
        sessionId: boundSessionId,
        authGeneration: generation,
        conversationGeneration: convGeneration,
        accepted: false,
        cancelling: false,
        cancelLocked: false,
        close: subscription.close,
      };
    },
    [drainBufferedDelta],
  );

  const cancel = useCallback(async () => {
    const active = runRef.current;
    if (active === null || !active.accepted || active.cancelling || active.cancelLocked) return;
    const auth = useAuthStore.getState();
    if (auth.status !== 'authenticated' || auth.generation !== active.authGeneration) return;
    active.cancelling = true;
    setState((prev) => ({
      ...prev,
      cancelling: true,
      cancelNotice: '正在取消本轮查询…',
    }));
    try {
      const outcome = await cancelChatProgress(active.requestId, active.sessionId);
      if (runRef.current?.token !== active.token) return;
      active.cancelling = false;
      if (outcome === 'accepted') {
        active.cancelLocked = true;
        setState((prev) => ({
          ...prev,
          cancelling: false,
          cancelLocked: true,
          cancelNotice: '已提交取消，正在等待本轮收口…',
        }));
      } else if (outcome === 'not_cancellable') {
        // 409: finished or handed off to confirmation/handling; keep waiting for original POST.
        active.cancelLocked = true;
        setState((prev) => ({
          ...prev,
          cancelling: false,
          cancelLocked: true,
          cancelNotice: '本轮已进入结果收口或移交办理，无法取消，继续等待原响应…',
        }));
      } else if (outcome === 'not_started') {
        setState((prev) => ({
          ...prev,
          cancelling: false,
          cancelNotice: '查询尚未进入可取消阶段，继续等待响应…',
        }));
      } else {
        setState((prev) => ({
          ...prev,
          cancelling: false,
          cancelNotice: '取消服务暂不可用，继续等待原响应…',
        }));
      }
    } catch {
      // 401 already triggered markUnauthenticated via mutator; cleanup effect closes SSE.
      if (runRef.current?.token === active.token) {
        active.cancelling = false;
        setState((prev) => ({ ...prev, cancelling: false }));
      }
    }
  }, []);

  return {
    progress: state,
    beginProgress: begin,
    stopProgress: stop,
    cancelProgress: cancel,
  };
}
