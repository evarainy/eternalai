import { useEffect, useRef, useState } from 'react';
import type {
  CSSProperties,
  FormEvent,
  KeyboardEvent,
  MouseEvent as ReactMouseEvent,
} from 'react';
import { useMutation } from '@tanstack/react-query';
import Button from 'antd/es/button';
import TextArea from 'antd/es/input/TextArea';
import { ApiError } from '../api/mutator';
import { ConfirmCard } from '../components/ConfirmCard';
import { ChatProgressPanel } from '../features/chat-progress/ChatProgressPanel';
import { MultiSourceResultCard } from '../features/chat-progress/MultiSourceResultCard';
import { SheetFillResultCard } from '../features/sheet-workbench/SheetFillResultCard';
import { IMSourcePreview } from '../features/messages/IMSourcePreview';
import { returnToIMSource } from '../features/messages/hostBridge';
import type { PageContextDeclaration } from '../contracts/pageContext';
import {
  projectResponse,
  projectTextResponse,
  visibleAssistantText,
  type ProjectedResponse,
} from '../contracts/runtimeProjection';
import { userActionOutcomeMessages } from '../contracts/userActionOutcome';
import { continueSourceBranch } from '../features/chat-progress/continueSourceBranch';
import { useChatProgress } from '../features/chat-progress/useChatProgress';
import { useRefreshConversations } from '../features/chat-history/useConversations';
import { projectRequestError } from '../contracts/runtimeRequestError';
import {
  handleActionApiV1RuntimeActionPost,
  handleApiV1RuntimeHandlePost,
} from '../generated/runtime/runtime';
import type { DeskChatContext, UserAction } from '../generated/runtime/runtime.schemas';
import { randomUuid } from '../shared/lib/randomUuid';
import { Icon } from '../shared/ui/Icon';
import {
  HISTORY_UNAVAILABLE_NOTICE, isViewOnlyConversation, SESSION_NOT_FOUND_NOTICE, useAIDockStore,
  VIEW_ONLY_NOTICE,
} from '../stores/aiDockStore';
import { currentIdentityPending, useIdentityPending } from './identity';
import { useAuthStore } from '../stores/authStore';
import {
  clearChatRequestInFlight,
  markChatRequestInFlight,
} from './reauthRestore';
import type { UnsentIdentity } from './reauthRestore';
import { AnswerText } from '../shared/ui/AnswerText';
import styles from './AIDock.module.css';

/** 键盘移动浮动面板的步长；提供给不能使用鼠标拖动的用户。 */
export const DOCK_KEYBOARD_STEP = 24;

interface AIDockProps {
  suppressed?: boolean;
}

interface DockPosition {
  left: number;
  top: number;
}

interface DragOrigin extends DockPosition {
  height: number;
  pointerLeft: number;
  pointerTop: number;
  width: number;
}

const KEYBOARD_MOVES: Record<string, readonly [number, number] | undefined> = {
  ArrowDown: [0, DOCK_KEYBOARD_STEP],
  ArrowLeft: [-DOCK_KEYBOARD_STEP, 0],
  ArrowRight: [DOCK_KEYBOARD_STEP, 0],
  ArrowUp: [0, -DOCK_KEYBOARD_STEP],
};

const surfaceLabels: Record<string, string> = {
  'work-object-search': '工作事项搜索结果',
  'work-objects': '工作事项',
};

function pageContextLabel(context: PageContextDeclaration | null): string {
  if (context === null) {
    return '未绑定页面上下文';
  }
  return surfaceLabels[context.surface_id] ?? context.surface_id;
}

function clampToViewport(
  left: number,
  top: number,
  width: number,
  height: number,
): DockPosition {
  const maxLeft = Math.max(0, window.innerWidth - width);
  const maxTop = Math.max(0, window.innerHeight - height);
  return {
    left: Math.min(Math.max(left, 0), maxLeft),
    top: Math.min(Math.max(top, 0), maxTop),
  };
}

export function AIDock({ suppressed = false }: AIDockProps) {
  const imSource = useAIDockStore((state) => state.imSource);
  const contextNotice = useAIDockStore((state) => state.contextNotice);
  const draft = useAIDockStore((state) => state.draft);
  const mode = useAIDockStore((state) => state.mode);
  const pageContextDeclaration = useAIDockStore(
    (state) => state.pageContextDeclaration,
  );
  const transcript = useAIDockStore((state) => state.transcript);
  const currentSessionId = useAIDockStore((state) => state.sessionId);
  const conversationGeneration = useAIDockStore((state) => state.conversationGeneration);
  const confirmationResults = useAIDockStore((state) => state.confirmationResults);
  const appendTranscript = useAIDockStore((state) => state.appendTranscript);
  const closeDock = useAIDockStore((state) => state.closeDock);
  const dismissContextNotice = useAIDockStore(
    (state) => state.dismissContextNotice,
  );
  const setDraft = useAIDockStore((state) => state.setDraft);
  const setMode = useAIDockStore((state) => state.setMode);
  const startNewSession = useAIDockStore((state) => state.startNewSession);
  const viewOnly = useAIDockStore(isViewOnlyConversation);
  const authGeneration = useAuthStore((state) => state.generation);
  // Another tab is logging in or out: the overlay covers the page and sending waits.
  const identitySwitching = useIdentityPending() === 'switching';
  const requestInFlight = useRef(false);
  // 是否有请求在途：用本组件自己的状态，不读 useMutation 的 isPending。开发期 StrictMode 会在懒加载的
  // Dock 首次挂载时卸载再挂载，React Query 的观察者随之脱离在途请求，之后 isPending 永远停在 true，
  // 挡住同页后续的自动分析（ACC5 实测）。
  const [busy, setBusy] = useState(false);
  const analyzedIMSource = useRef<string | null>(null);
  const dockRef = useRef<HTMLElement | null>(null);
  const dragOrigin = useRef<DragOrigin | null>(null);
  const pendingDragPosition = useRef<DockPosition | null>(null);
  const [position, setPosition] = useState<DockPosition | null>(null);
  const [dragging, setDragging] = useState(false);
  const { progress, beginProgress, stopProgress, cancelProgress } = useChatProgress(
    authGeneration,
    currentSessionId,
    conversationGeneration,
  );

  const confirmationNotice = (responseId: string | null) => {
    const outcome = responseId === null ? undefined : confirmationResults[responseId];
    return outcome === undefined ? null : userActionOutcomeMessages[outcome];
  };

  const submitConfirmation = async (action: UserAction) => {
    const store = useAIDockStore.getState();
    const sessionId = store.ensureSession();
    const generation = store.conversationGeneration;
    const authAtStart = useAuthStore.getState().generation;
    if (store.confirmationResults[action.response_id] !== undefined) return;
    const stillCurrent = () => {
      const auth = useAuthStore.getState();
      const dock = useAIDockStore.getState();
      return auth.status === 'authenticated' && auth.generation === authAtStart
        && dock.conversationGeneration === generation && dock.sessionId === sessionId;
    };
    try {
      const projected = projectResponse(
        await handleActionApiV1RuntimeActionPost({
          channel: 'web', session_id: sessionId, action,
        }),
      );
      if (!stillCurrent()) return;
      useAIDockStore.getState().applyConfirmationResult(sessionId, action.response_id, projected);
    } catch (error) {
      const projectedError = projectRequestError(error);
      if (projectedError !== null && stillCurrent()) {
        useAIDockStore.getState().applyConfirmationResult(sessionId, action.response_id, projectedError);
      }
    }
  };

  const refreshConversations = useRefreshConversations();
  const mutation = useMutation({
    mutationFn: async ({ message, identity, sourceRef, conversationGeneration, deskContext, restrictedDraft }: {
      message: string; identity: UnsentIdentity; sourceRef?: string;
      /** The transcript generation it was sent under; a reopened conversation drops it. */
      conversationGeneration: number;
      deskContext?: DeskChatContext;
      restrictedDraft?: boolean;
    }): Promise<ProjectedResponse | null> => {
      try {
        const reply = projectResponse(
          await handleApiV1RuntimeHandlePost({
            channel: 'web',
            session_id: identity.sessionId,
            client_request_id: identity.requestId,
            message,
            client_capabilities: sourceRef === undefined ? { chat_progress_v1: true } : {},
            ...(sourceRef === undefined ? {} : { source_refs: [sourceRef] }),
            ...(deskContext === undefined ? {} : { desk_context: deskContext }),
          }),
        );
        if (sourceRef !== undefined) {
          return { ...reply, temporaryTurn: true, ephemeralTurn: true };
        }
        return deskContext === undefined ? reply : { ...reply, temporaryTurn: true };
      } catch (error) {
        if (sourceRef !== undefined && error instanceof ApiError && error.status !== 401) {
          return {
            ...projectTextResponse(
              error.status === 409 || error.status === 404
                ? '消息来源已失效或权限已变化，请重新选择消息后再查询。'
                : '这次消息来源查询未能完成，请稍后重新选择消息。',
              'request_error',
            ),
            temporaryTurn: true,
            ephemeralTurn: true,
          };
        }
        // The history store refused the message before any work: the text goes back to the box
        // (of a new conversation when this one was deleted), as on the assistant page.
        const deleted = error instanceof ApiError && error.status === 404
          && error.code === 'session_not_found';
        const historyUnavailable = error instanceof ApiError && error.status === 503
          && error.code === 'chat_history_unavailable';
        if (sourceRef === undefined && (deleted || historyUnavailable)) {
          const auth = useAuthStore.getState();
          const dock = useAIDockStore.getState();
          if (auth.status !== 'authenticated' || auth.generation !== identity.generation
              || dock.sessionId !== identity.sessionId
              || dock.conversationGeneration !== conversationGeneration) return null;
          if (deleted) {
            // What was typed while the message was in flight goes along to the new conversation.
            const typedSince = dock.draft;
            refreshConversations();
            dock.startNewSession();
            const restored = typedSince.length > 0 ? [message, typedSince].join('\n') : message;
            if (deskContext !== undefined || restrictedDraft === true) {
              dock.setRestrictedDraft(restored, null);
            } else {
              dock.setDraft(restored);
            }
            dock.appendTranscript(projectTextResponse(SESSION_NOT_FOUND_NOTICE, 'session'));
            return null;
          }
          const restored = dock.draft.length > 0 ? [message, dock.draft].join('\n') : message;
          if (deskContext !== undefined || restrictedDraft === true) {
            dock.setRestrictedDraft(restored, null);
          } else {
            dock.setDraft(restored);
          }
          return projectTextResponse(HISTORY_UNAVAILABLE_NOTICE, 'service');
        }
        const projectedError = projectRequestError(error);
        if (projectedError === null) {
          throw error;
        }
        return projectedError;
      }
    },
    onSuccess: (response, { identity, sourceRef, conversationGeneration }) => {
      // A reply lands only on the login and conversation it was sent from (and its IM source).
      const auth = useAuthStore.getState();
      const dock = useAIDockStore.getState();
      if (auth.status !== 'authenticated' || auth.generation !== identity.generation
          || dock.sessionId !== identity.sessionId
          || dock.conversationGeneration !== conversationGeneration
          || (sourceRef !== undefined && dock.imSource?.source.ref_id !== sourceRef)
          || response === null) return;
      appendTranscript(response);
    },
    // Unclassified in-flight ordinary requests never write their prompt to sessionStorage on 401.
    onSettled: (_data, _error, { identity }) => {
      clearChatRequestInFlight(identity.requestId);
      stopProgress(identity.requestId);
      requestInFlight.current = false;
      setBusy(false);
    },
  });

  const { mutate } = mutation;
  useEffect(() => {
    if (imSource === null || analyzedIMSource.current === imSource.source.ref_id
        || requestInFlight.current || busy || currentIdentityPending() === 'switching') return;
    const auth = useAuthStore.getState();
    if (auth.status !== 'authenticated' || auth.generation !== imSource.authGeneration
        || useAIDockStore.getState().sessionId !== imSource.sessionId) return;
    analyzedIMSource.current = imSource.source.ref_id;
    requestInFlight.current = true;
    setBusy(true);
    const identity: UnsentIdentity = {
      generation: auth.generation, sessionId: imSource.sessionId, requestId: randomUuid(),
    };
    const message = '请分析我选中的消息及其上下文，概括主要内容和需要处理的事项。只做只读分析，不保存或提交任何业务。';
    markChatRequestInFlight(identity.requestId);
    appendTranscript({
      role: 'user',
      text: message,
      requestId: identity.requestId,
      temporaryTurn: true,
      ephemeralTurn: true,
    });
    mutate({
      message, identity, sourceRef: imSource.source.ref_id,
      conversationGeneration: useAIDockStore.getState().conversationGeneration,
    });
  }, [imSource, busy, identitySwitching, mutate, appendTranscript]);

  useEffect(() => {
    if (!dragging) {
      return;
    }
    const dockNode = dockRef.current;
    let frameId: number | null = null;
    const applyTransform = () => {
      frameId = null;
      const origin = dragOrigin.current;
      const next = pendingDragPosition.current;
      if (origin === null || next === null || dockNode === null) return;
      dockNode.style.transform = `translate3d(${next.left - origin.left}px, ${next.top - origin.top}px, 0)`;
    };
    const move = (event: MouseEvent) => {
      const origin = dragOrigin.current;
      if (origin === null) {
        return;
      }
      pendingDragPosition.current = clampToViewport(
        origin.left + event.clientX - origin.pointerLeft,
        origin.top + event.clientY - origin.pointerTop,
        origin.width,
        origin.height,
      );
      if (frameId === null) {
        frameId = window.requestAnimationFrame(applyTransform);
      }
    };
    const stop = () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
        frameId = null;
      }
      if (dockNode !== null) {
        dockNode.style.transform = '';
      }
      const committed = pendingDragPosition.current;
      pendingDragPosition.current = null;
      dragOrigin.current = null;
      if (committed !== null) {
        setPosition(committed);
      }
      setDragging(false);
    };
    const onResize = () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
        frameId = null;
      }
      if (dockNode !== null) {
        dockNode.style.transform = '';
      }
      const pending = pendingDragPosition.current;
      const origin = dragOrigin.current;
      pendingDragPosition.current = null;
      dragOrigin.current = null;
      if (pending !== null) {
        const rect = dockNode?.getBoundingClientRect();
        setPosition(
          clampToViewport(
            pending.left,
            pending.top,
            rect?.width ?? origin?.width ?? 0,
            rect?.height ?? origin?.height ?? 0,
          ),
        );
      }
      setDragging(false);
    };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', stop);
    window.addEventListener('resize', onResize);
    return () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
      }
      if (dockNode !== null) {
        dockNode.style.transform = '';
      }
      pendingDragPosition.current = null;
      window.removeEventListener('mousemove', move);
      window.removeEventListener('mouseup', stop);
      window.removeEventListener('resize', onResize);
    };
  }, [dragging]);

  const submit = () => {
    const message = draft.trim();
    if (message.length === 0 || requestInFlight.current || progress.active
        || currentIdentityPending() === 'switching'
        || isViewOnlyConversation(useAIDockStore.getState())) {
      return;
    }
    requestInFlight.current = true;
    const identity: UnsentIdentity = {
      generation: useAuthStore.getState().generation,
      sessionId: useAIDockStore.getState().ensureSession(),
      requestId: randomUuid(),
    };
    const selected = useAIDockStore.getState().imSource;
    const deskContext = useAIDockStore.getState().pendingDeskContext;
    const restrictedDraft = useAIDockStore.getState().draftRestricted;
    if (selected !== null && (selected.authGeneration !== identity.generation
        || selected.sessionId !== identity.sessionId)) {
      useAIDockStore.getState().setIMSource(null);
      requestInFlight.current = false;
      return;
    }
    const nextConvGeneration = useAIDockStore.getState().conversationGeneration;
    markChatRequestInFlight(identity.requestId);
    if (selected === null) {
      beginProgress(identity.requestId, identity.sessionId, identity.generation, nextConvGeneration);
    }
    const memoContext = selected === null && deskContext?.memo_id != null ? deskContext : undefined;
    appendTranscript({
      role: 'user',
      text: message,
      requestId: identity.requestId,
      ...(selected !== null
        ? { temporaryTurn: true as const, ephemeralTurn: true as const }
        : memoContext !== undefined || restrictedDraft
          ? { temporaryTurn: true as const }
          : {}),
    });
    setDraft('');
    useAIDockStore.getState().setPendingDeskContext(null);
    setBusy(true);
    mutation.mutate({
      message, identity, sourceRef: selected?.source.ref_id,
      conversationGeneration: nextConvGeneration,
      ...(memoContext === undefined ? {} : { deskContext: memoContext }),
      ...(restrictedDraft ? { restrictedDraft: true } : {}),
    });
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    submit();
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (
      event.key === 'Enter' &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      submit();
    }
  };

  const currentRect = () => dockRef.current?.getBoundingClientRect() ?? null;

  const startDrag = (event: ReactMouseEvent<HTMLButtonElement>) => {
    const rect = currentRect();
    if (rect === null) {
      return;
    }
    event.preventDefault();
    dragOrigin.current = {
      height: rect.height,
      left: position?.left ?? rect.left,
      pointerLeft: event.clientX,
      pointerTop: event.clientY,
      top: position?.top ?? rect.top,
      width: rect.width,
    };
    setDragging(true);
  };

  const moveBy = (horizontal: number, vertical: number) => {
    const rect = currentRect();
    setPosition((current) =>
      clampToViewport(
        (current?.left ?? rect?.left ?? 0) + horizontal,
        (current?.top ?? rect?.top ?? 0) + vertical,
        rect?.width ?? 0,
        rect?.height ?? 0,
      ),
    );
  };

  const handleHandleKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    const move = KEYBOARD_MOVES[event.key];
    if (move === undefined) {
      return;
    }
    event.preventDefault();
    moveBy(move[0], move[1]);
  };

  const hidden = suppressed || mode === 'closed';
  const contextLabel = pageContextLabel(pageContextDeclaration);
  const dockClassName = `${styles.dock} ${
    mode === 'pinned' ? styles.pinned : styles.drawer
  }`;
  const positionStyle: CSSProperties | undefined =
    position === null
      ? undefined
      : {
          bottom: 'auto',
          left: `${position.left}px`,
          right: 'auto',
          top: `${position.top}px`,
        };

  return (
    <aside
      aria-label="AI 助手"
      className={hidden ? undefined : dockClassName}
      data-dragging={dragging ? 'true' : undefined}
      data-floating="true"
      data-mode={mode}
      data-positioned={position === null ? 'false' : 'true'}
      data-testid="ai-dock"
      hidden={hidden}
      ref={dockRef}
      style={positionStyle}
    >
      <div className={styles.inner}>
        {/*
          画板 `FloatingAI.dc.html` 的 `.fhead`：58px 一行，左边图标 + 标题，右边一排 36px 纯图标按钮。
          原来那一排带文字的 antd 按钮（复位 / 放大 / 关闭 AI 助手 / 新建通用会话）与两段说明一起被
          雨爷 2026-09-04 判为「说明文字太多、界面过大」，这里按画板收成图标。功能一个不少。
        */}
        <header className={styles.header}>
          <span className={styles.headerIcon}>
            <Icon name="chat" size={18} strokeWidth={1.9} />
          </span>
          <h2 className={styles.title}>AI 助手</h2>
          <div className={styles.windowControls}>
            <button
              aria-label="新建通用会话"
              className={styles.windowButton}
              onClick={() => {
                stopProgress();
                startNewSession();
              }}
              title="新建通用会话"
              type="button"
            >
              <Icon name="plus" size={18} strokeWidth={1.9} />
            </button>
            <button
              aria-label="移动 AI 助手：可用鼠标拖动，也可先聚焦本按钮再按方向键移动"
              className={styles.windowButton}
              onKeyDown={handleHandleKeyDown}
              onMouseDown={startDrag}
              title="拖动或按方向键移动"
              type="button"
            >
              <Icon name="maximize" size={18} strokeWidth={1.9} />
            </button>
            {position === null ? null : (
              <button
                aria-label="复位"
                className={styles.windowButton}
                onClick={() => setPosition(null)}
                title="复位"
                type="button"
              >
                <Icon name="expandnav" size={18} strokeWidth={1.9} />
              </button>
            )}
            <button
              aria-label={mode === 'pinned' ? '还原大小' : '放大'}
              className={styles.windowButton}
              onClick={() => setMode(mode === 'pinned' ? 'drawer' : 'pinned')}
              title={mode === 'pinned' ? '还原大小' : '放大'}
              type="button"
            >
              <Icon name={mode === 'pinned' ? 'minus' : 'grid'} size={18} strokeWidth={1.9} />
            </button>
            <button
              aria-label="关闭 AI 助手"
              className={styles.windowButton}
              onClick={closeDock}
              title="关闭 AI 助手"
              type="button"
            >
              <Icon name="close" size={18} strokeWidth={1.9} />
            </button>
          </div>
        </header>

        <div
          aria-busy={busy}
          aria-live="polite"
          className={styles.transcript}
        >
          {/* 一行说明当前绑着哪个页面的上下文。这是真实状态，不是提示语，所以留；但只占一行 14px。 */}
          <p className={styles.context} role="status">
            正在协助：{contextLabel}
          </p>
          {imSource !== null && <IMSourcePreview source={imSource.source}
            onReturn={() => returnToIMSource(imSource.source.deep_link)}
            onClear={() => useAIDockStore.getState().setIMSource(null)} />}
          {viewOnly ? <p className={styles.notice} role="status">{VIEW_ONLY_NOTICE}</p> : null}
          {contextNotice === null ? null : (
            <div className={styles.notice} role="status">
              <span>{contextNotice}</span>
              <button
                className={styles.noticeButton}
                onClick={dismissContextNotice}
                type="button"
              >
                知道了
              </button>
            </div>
          )}
          {transcript.length === 0 ? (
            <p className={styles.emptyState}>还没有对话。</p>
          ) : (
            <ol className={styles.messageList}>
              {transcript.map((entry, index) => {
                const assistantText = entry.role === 'assistant' ? visibleAssistantText(entry) : null;
                return (
                <li
                  className={`${styles.message} ${
                    entry.role === 'user' ? styles.userMessage : styles.assistantMessage
                  }`}
                  key={`${conversationGeneration}-${entry.role}-${index}`}
                >
                  {/* 说话人靠气泡的左右对齐区分（画板做法）；读屏软件另有这一段文字。 */}
                  <span className={styles.speaker}>
                    {entry.role === 'user' ? '你' : 'AI 回复'}
                  </span>
                  {entry.role === 'assistant'
                    ? (assistantText !== null
                      ? <AnswerText className={styles.messageText} text={assistantText} />
                      : null)
                    : <p className={styles.messageText}>{entry.text}</p>}
                  {entry.role === 'assistant' && entry.multiSource !== undefined ? (
                    <MultiSourceResultCard
                      compact
                      disabled={busy || progress.active}
                      onClarifyScope={(branch) => {
                        const prompt = `请补充「${branch.target}」的明确范围：`;
                        if (branch.retention === 'normal') {
                          useAIDockStore
                            .getState()
                            .setVerifiedNormalDraft(prompt, 'normal_branch_clarify', null);
                        } else {
                          useAIDockStore.getState().setRestrictedDraft(prompt, null);
                        }
                      }}
                      onContinueBranch={(branchId, reference) => {
                        if (currentSessionId === null || viewOnly || busy || progress.active) {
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
                          useBrowserTransport: false,
                          beginProgress,
                          stopProgress,
                        });
                      }}
                      readOnly={entry.readOnly === true}
                      result={entry.multiSource}
                      sessionId={entry.readOnly === true ? null : currentSessionId}
                    />
                  ) : null}
                  {entry.role === 'assistant' && entry.sheetFillResult !== undefined ? (
                    <SheetFillResultCard
                      compact
                      readOnly={entry.readOnly === true}
                      result={entry.sheetFillResult}
                    />
                  ) : null}
                  {entry.role === 'assistant' && entry.confirm !== null && entry.readOnly !== true ? (
                    <ConfirmCard
                      confirm={entry.confirm}
                      onAction={submitConfirmation}
                      responseId={entry.responseId}
                      terminalNotice={confirmationNotice(entry.responseId)}
                    />
                  ) : null}
                </li>
                );
              })}
            </ol>
          )}
          {busy || progress.active ? (
            <ChatProgressPanel
              compact
              onCancel={progress.active ? () => { void cancelProgress(); } : undefined}
              progress={progress}
            />
          ) : null}
        </div>

        <form className={styles.composer} onSubmit={handleSubmit}>
          <div className={styles.sender}>
            <TextArea
              aria-label="要 AI 帮什么"
              autoSize={{ maxRows: 5, minRows: 1 }}
              id="ai-dock-request"
              placeholder="接着问……"
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={handleKeyDown}
            />
            <div className={styles.senderBar}>
              <span className={styles.hint}>可拖动 · 可收起</span>
              <Button
                className={styles.sendButton}
                disabled={draft.trim().length === 0 || busy || progress.active || viewOnly || identitySwitching}
                htmlType="submit"
                loading={busy || progress.active}
                type="primary"
              >
                发送
              </Button>
            </div>
          </div>
        </form>
      </div>
    </aside>
  );
}
