/**
 * Live view of the server-side OA window, with single-owner takeover in a sealed handoff.
 *
 * The server enforces every rule (owner, single controller, input allowlist); this component
 * only maps pointer positions and forwards finished text. Copy is business language only.
 */

import type { RunTimingCallback } from './useRunTiming';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Alert, Button, Input, Space } from 'antd';
import { Icon } from '../../shared/ui/Icon';
import styles from './RemoteScreen.module.css';

export interface RemoteScreenProps {
  onTimingEvent?: RunTimingCallback | undefined;
  readonly taskId: string;
  readonly runId: string;
  /** The chat session the run belongs to; sent in the first socket message, never in the URL. */
  readonly sessionId: string;
}

type Phase = 'preparing' | 'filling' | 'handoff';
type Control = 'self' | 'other' | 'none' | 'pending';

interface ScreenDialog {
  readonly id: string;
  readonly kind: string;
  readonly message: string;
  readonly defaultValue: string;
}

const NAMED_KEYS = new Set(['Enter', 'Tab', 'Backspace', 'Delete', 'Escape', 'ArrowUp', 'ArrowDown',
  'ArrowLeft', 'ArrowRight', 'Home', 'End', 'PageUp', 'PageDown']);
const TEXT_CHUNK = 2000;
const RECONNECT_MS = 2000;
const MAX_RECONNECTS = 5;
/** The server refused this connection; retrying cannot change that. */
const CLOSE_DENIED = 4403;
/** Pointer moves and wheel deltas are coalesced so the server's bounded input queue never fills. */
const MOVE_INTERVAL_MS = 50;
const ZOOM_STEPS = [0.5, 0.75, 1, 1.25, 1.5, 2] as const;

interface Viewport { readonly width: number; readonly height: number }
type ZoomMode = 'fit' | 'manual';

/** Page CSS pixels of a pointer position, using the viewport of the frame on screen. */
function toPagePoint(canvas: HTMLCanvasElement | null, viewport: Viewport | null,
  event: { clientX: number; clientY: number }, allowOutside = false): { x: number; y: number } | null {
  if (canvas === null || viewport === null) return null;
  const box = canvas.getBoundingClientRect();
  if (box.width <= 0 || box.height <= 0) return null;
  const relX = event.clientX - box.left;
  const relY = event.clientY - box.top;
  if (!allowOutside && (relX < 0 || relX > box.width || relY < 0 || relY > box.height)) return null;
  return {
    x: (relX / box.width) * viewport.width,
    y: (relY / box.height) * viewport.height,
  };
}

/** The allowlisted name for a key press, or null when it is not forwarded. */
function keyName(event: React.KeyboardEvent): string | null {
  if (event.altKey || event.metaKey) return null;
  if (event.ctrlKey) {
    if (event.shiftKey) return null;
    const letter = event.key.toLowerCase();
    return letter === 'a' || letter === 'z' ? `Control+${letter}` : null;
  }
  if (event.shiftKey && event.key.startsWith('Arrow')) return `Shift+${event.key}`;
  return NAMED_KEYS.has(event.key) ? event.key : null;
}

function socketUrl(taskId: string, runId: string): string {
  const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws';
  return `${scheme}://${window.location.host}/api/v1/browser-runs/${encodeURIComponent(taskId)}`
    + `/${encodeURIComponent(runId)}/screen`;
}

type ConnectionState = 'connecting' | 'connected' | 'reconnecting' | 'lost';

function stateLine(
  phase: Phase | null,
  control: Control,
  attached: boolean,
  hasFrame: boolean,
  connection: Exclude<ConnectionState, 'lost'>,
): string {
  if (connection === 'reconnecting') return '与 OA 窗口的连接已断开，正在重新连接…';
  if (connection === 'connecting' || phase === null) return '正在连接 OA 窗口，请稍候…';
  if (control === 'self') return '您正在操作 OA 窗口，提交前请核对内容。';
  if (control === 'other') return '另一个页面正在操作 OA 窗口，这里只能查看。';
  if (control === 'pending') return '正在让机器停下，做完当前这一步后交给您操作…';
  if (phase === 'filling') return '机器正在填写报修单。需要时可点“接管操作”，机器做完当前一步就停下。';
  if (phase === 'handoff') return '报修单已交给您。点“接管操作”后可在这里直接操作 OA 窗口。';
  if (!attached || !hasFrame) return 'OA 窗口准备中，正在等待画面载入，此时暂不可接管。';
  return 'OA 窗口准备中，此时只能查看，准备完成后可接管。';
}

const takeFailures: Record<string, string> = {
  busy: '已有其他页面在操作 OA 窗口。',
  not_ready: 'OA 窗口准备期间不能接管，请稍候再试。',
};

export function RemoteScreen({ taskId, runId, sessionId, onTimingEvent }: RemoteScreenProps) {
  return (
    <RemoteScreenSession
      key={JSON.stringify([taskId, runId, sessionId])}
      taskId={taskId}
      runId={runId}
      onTimingEvent={onTimingEvent}
      sessionId={sessionId}
    />
  );
}

const TABBABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(',');

function getTabbableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(TABBABLE_SELECTOR)).filter(
    (element) => element.tabIndex >= 0
      && !element.hasAttribute('disabled')
      && !element.hidden
      && element.closest('[hidden], [inert]') === null,
  );
}

function isFocusableRestoreTarget(
  element: HTMLElement | null,
  excludedRoot: Node | null,
): element is HTMLElement {
  return element !== null
    && element.isConnected
    && element !== document.body
    && (excludedRoot === null || !excludedRoot.contains(element))
    && !element.hasAttribute('disabled')
    && !element.hidden
    && element.closest('[hidden], [inert]') === null;
}

function RemoteScreenSession({ taskId, runId, sessionId, onTimingEvent }: RemoteScreenProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const socketRef = useRef<WebSocket | null>(null);
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const fullscreenRef = useRef<HTMLDivElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const expandButtonRef = useRef<HTMLElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  /** CSS viewport of the frame currently on the canvas; clicks map only with this one. */
  const viewportRef = useRef<Viewport | null>(null);
  const moveRef = useRef<{ x: number; y: number; dx: number; dy: number; wheel: boolean } | null>(null);
  const moveTimerRef = useRef<number | undefined>(undefined);
  const composingRef = useRef(false);
  const pressedRef = useRef(false);
  const autoExpandedRef = useRef(false);
  const restoreFocusRef = useRef(false);
  const fullscreenButtonRef = useRef<HTMLElement | null>(null);
  const fullscreenTriggerRef = useRef<HTMLElement | null>(null);
  const restoreFullscreenFocusRef = useRef(false);
  const keepInputFocusRef = useRef(false);
  const keepInputOnFullscreenRef = useRef(false);
  const wasFullscreenRef = useRef(false);
  const promptComposingRef = useRef(false);
  const composingEscapeRef = useRef(false);
  const unmountRestoreRef = useRef<{ shouldRestore: boolean; fallback: HTMLElement | null }>({
    shouldRestore: false,
    fallback: null,
  });
  const [phase, setPhase] = useState<Phase | null>(null);
  const [control, setControl] = useState<Control>('none');
  const [attached, setAttached] = useState(false);
  const [hasFrame, setHasFrame] = useState(false);
  const [frameViewport, setFrameViewport] = useState<Viewport | null>(null);
  const [dialog, setDialog] = useState<ScreenDialog | null>(null);
  const [prompt, setPrompt] = useState('');
  const [notice, setNotice] = useState<string | null>(null);
  const [connection, setConnection] = useState<ConnectionState>('connecting');
  const [expanded, setExpanded] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [zoomMode, setZoomMode] = useState<ZoomMode>('fit');
  const [manualScale, setManualScale] = useState(1);
  const [stageSize, setStageSize] = useState({ width: 0, height: 0, inlineMaxHeight: 0 });

  const clearTransient = useCallback(() => {
    if (moveTimerRef.current !== undefined) {
      window.clearTimeout(moveTimerRef.current);
      moveTimerRef.current = undefined;
    }
    moveRef.current = null;
    pressedRef.current = false;
    composingRef.current = false;
    if (inputRef.current !== null) inputRef.current.value = '';
    const canvas = canvasRef.current;
    if (canvas !== null) {
      if (canvas.width !== 0) canvas.width = 0;
      if (canvas.height !== 0) canvas.height = 0;
    }
    viewportRef.current = null;
    setFrameViewport(null);
  }, []);

  const send = useCallback((message: Record<string, unknown>) => {
    const socket = socketRef.current;
    if (socket !== null && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
  }, []);

  useEffect(() => {
    let disposed = false;
    let reconnects = 0;
    let timingAdmittedForSocket = false;
    let hasVisibleFrame = false;
    let timer: number | undefined;

    const onMessage = (text: string, onDetach: () => void) => {
      let data: unknown;
      try { data = JSON.parse(text); } catch { return; }
      if (typeof data !== 'object' || data === null) return;
      const item = data as Record<string, unknown>;
      if (item.type === 'state') {
        const nextAttached = item.attached === true;
        if (item.phase === 'preparing' || item.phase === 'filling' || item.phase === 'handoff') {
          if (!timingAdmittedForSocket) {
            timingAdmittedForSocket = true;
            onTimingEvent?.('ws_admitted');
          }
          // Only a state from the server proves the connection was really admitted.
          reconnects = 0;
          setPhase(item.phase);
          setConnection('connected');
        }
        if (item.control === 'self' || item.control === 'other' || item.control === 'none'
            || item.control === 'pending') {
          setControl(item.control);
          if (item.control === 'self' && !autoExpandedRef.current) {
            autoExpandedRef.current = true;
            const inOwnFullscreen = fullscreenRef.current !== null
              && document.fullscreenElement === fullscreenRef.current;
            if (!inOwnFullscreen && dialogRef.current?.dataset.expanded !== 'true') {
              if (document.activeElement instanceof HTMLElement) {
                previousFocusRef.current = document.activeElement;
              }
              setExpanded(true);
            }
          }
        }
        setAttached(nextAttached);
        if (!nextAttached) onDetach();
      } else if (item.type === 'take_result') {
        if (item.ok === true) setNotice(null);
        else setNotice(takeFailures[String(item.reason)] ?? '接管没有成功，请稍后再试。');
      } else if (item.type === 'dialog' && typeof item.id === 'string') {
        setDialog({ id: item.id, kind: String(item.kind ?? ''), message: String(item.message ?? ''),
          defaultValue: String(item.default ?? '') });
        setPrompt(String(item.default ?? ''));
      } else if (item.type === 'dialog_closed') {
        setDialog(null);
      } else if (item.type === 'notice') {
        setNotice(item.code === 'new_window'
          ? 'OA 打开了新窗口，远程画面暂只显示报修单页面。'
          : '暂时无法显示 OA 窗口，请稍后重新打开。');
      }
    };

    const connect = () => {
      timer = undefined;
      if (disposed) return;
      clearTransient();
      const connectStartedAt = performance.now();
      timingAdmittedForSocket = false;
      onTimingEvent?.(reconnects > 0 ? 'ws_reconnect' : 'ws_connect');
      const socket = new WebSocket(socketUrl(taskId, runId));
      socket.binaryType = 'arraybuffer';
      socketRef.current = socket;
      if (reconnects > 0) {
        console.debug('[RemoteScreen]', { stage: 'reconnect_start' });
      }
      let busy = false;
      let latest: ArrayBuffer | null = null;
      let latestReceivedAt: number | null = null;
      let hasFrameSent = false;
      let hasFirstDrawn = false;
      hasVisibleFrame = false;
      let clearedAt: number | null = null;
      let frameGen = 0;
      const isCurrent = (): boolean => !disposed && socketRef.current === socket;
      const takeLatest = (): ArrayBuffer | null => {
        const next = latest;
        latest = null;
        return next;
      };
      const invalidateFrames = () => {
        frameGen += 1;
        latest = null;
        latestReceivedAt = null;
        hasFrameSent = false;
        clearTransient();
        setHasFrame(false);
        if (hasVisibleFrame) {
          hasVisibleFrame = false;
          clearedAt = performance.now();
          onTimingEvent?.('screen_cleared_detach');
          console.debug('[RemoteScreen]', { stage: 'screen_cleared', reason: 'detach' });
        }
      };

      const drain = async (): Promise<void> => {
        if (busy) return;
        busy = true;
        try {
          for (let frame = takeLatest(); frame !== null && isCurrent(); frame = takeLatest()) {
            const receivedAt = latestReceivedAt;
            const gen = frameGen;
            const header = new DataView(frame, 0, 8);
            const width = header.getUint32(0);
            const height = header.getUint32(4);
            const blob = new Blob([frame.slice(8)], { type: 'image/jpeg' });
            let bitmap: ImageBitmap | null = null;
            try {
              const decodeStartedAt = performance.now();
              bitmap = await createImageBitmap(blob);
              const decodedAt = performance.now();
              if (!isCurrent()) break;
              const canvas = canvasRef.current;
              if (gen === frameGen && canvas !== null) {
                const bitmapChanged = canvas.width !== bitmap.width || canvas.height !== bitmap.height;
                if (canvas.width !== bitmap.width) canvas.width = bitmap.width;
                if (canvas.height !== bitmap.height) canvas.height = bitmap.height;
                const ctx = canvas.getContext('2d');
                let drawnAt: number | null = null;
                if (ctx !== null) {
                  ctx.drawImage(bitmap, 0, 0);
                  drawnAt = performance.now();
                }
                const previousViewport = viewportRef.current;
                const viewportChanged = previousViewport !== null
                    && (previousViewport.width !== width || previousViewport.height !== height);
                viewportRef.current = { width, height };
                if (previousViewport === null || viewportChanged) {
                  setFrameViewport({ width, height });
                }
                if (drawnAt !== null) {
                  if (!hasVisibleFrame) {
                    const isInitialDraw = !hasFirstDrawn;
                    const origin = isInitialDraw ? connectStartedAt : (clearedAt ?? connectStartedAt);
                    hasFirstDrawn = true;
                    hasVisibleFrame = true;
                    clearedAt = null;
                    if (receivedAt !== null) {
                      onTimingEvent?.(isInitialDraw ? 'first_frame_recv' : 'clear_frame_recv', receivedAt);
                    }
                    onTimingEvent?.(isInitialDraw ? 'first_frame_draw' : 'clear_frame_draw', drawnAt);
                    console.debug('[RemoteScreen]', {
                      stage: isInitialDraw ? 'first_draw' : 'post_clear_first_draw',
                      elapsedMs: Math.max(0, Math.round(drawnAt - origin)),
                      waitFrameMs: receivedAt === null ? 0 : Math.max(0, Math.round(receivedAt - origin)),
                      decodeMs: Math.max(0, Math.round(decodedAt - decodeStartedAt)),
                      drawMs: Math.max(0, Math.round(drawnAt - decodedAt)),
                      viewportWidth: width,
                      viewportHeight: height,
                      bitmapWidth: bitmap.width,
                      bitmapHeight: bitmap.height,
                    });
                  } else if (viewportChanged || bitmapChanged) {
                    console.debug('[RemoteScreen]', {
                      stage: 'size_changed',
                      changed: viewportChanged && bitmapChanged ? 'both' : viewportChanged ? 'viewport' : 'bitmap',
                      viewportWidth: width,
                      viewportHeight: height,
                      bitmapWidth: bitmap.width,
                      bitmapHeight: bitmap.height,
                    });
                  }
                }
                if (!hasFrameSent) {
                  hasFrameSent = true;
                  setHasFrame(true);
                }
              }
            } catch {
              if (!isCurrent()) break;
            } finally {
              bitmap?.close();
            }
          }
        } finally {
          busy = false;
          if (!isCurrent()) latest = null;
        }
      };

      const enqueue = (data: ArrayBuffer) => {
        if (data.byteLength <= 8) return;
        latest = data;
        void drain();
      };

      socket.onopen = () => {
        if (!isCurrent()) return;
        onTimingEvent?.('ws_open');
        socket.send(JSON.stringify({ type: 'init', session_id: sessionId }));
      };
      socket.onmessage = (event: MessageEvent<ArrayBuffer | string>) => {
        if (!isCurrent()) return;
        if (typeof event.data === 'string') onMessage(event.data, invalidateFrames);
        else {
          latestReceivedAt = performance.now();
          enqueue(event.data);
        }
      };
      socket.onclose = (event: CloseEvent) => {
        latest = null;
        latestReceivedAt = null;
        if (!isCurrent()) return;
        socketRef.current = null;
        clearTransient();
        if (hasVisibleFrame) {
          hasVisibleFrame = false;
          onTimingEvent?.('screen_cleared_close');
          console.debug('[RemoteScreen]', { stage: 'screen_cleared', reason: 'socket_close' });
        }
        // A new connection always starts view-only; nothing typed earlier is replayed.
        onTimingEvent?.(event.code === CLOSE_DENIED ? 'ws_denied' : 'ws_close');
        const retry = event.code !== CLOSE_DENIED && reconnects < MAX_RECONNECTS;
        setPhase(null);
        setControl('none');
        setAttached(false);
        setHasFrame(false);
        setDialog(null);
        setPrompt('');
        setConnection(retry ? 'reconnecting' : 'lost');
        if (retry) {
          reconnects += 1;
          timer = window.setTimeout(connect, RECONNECT_MS);
        }
      };
    };
    connect();
    return () => {
      disposed = true;
      if (timer !== undefined) {
        window.clearTimeout(timer);
        timer = undefined;
      }
      const active = socketRef.current;
      socketRef.current = null;
      active?.close();
      if (hasVisibleFrame) {
        hasVisibleFrame = false;
        onTimingEvent?.('screen_cleared_unmount');
      }
      clearTransient();
    };
  }, [taskId, runId, sessionId, clearTransient, onTimingEvent]);

  const controlling = control === 'self';
  const pagePoint = (event: { clientX: number; clientY: number }) =>
    toPagePoint(canvasRef.current, viewportRef.current, event);

  const flushMove = useCallback(() => {
    moveTimerRef.current = undefined;
    const pending = moveRef.current;
    moveRef.current = null;
    if (pending === null) return;
    if (pending.wheel) send({ type: 'mouse', action: 'wheel', x: pending.x, y: pending.y, dx: pending.dx, dy: pending.dy });
    else send({ type: 'mouse', action: 'move', x: pending.x, y: pending.y });
  }, [send]);

  /** Latest pointer position wins; wheel deltas add up until the next send. */
  const queueMove = useCallback((point: { x: number; y: number }, wheel: boolean, dx = 0, dy = 0) => {
    const previous = moveRef.current;
    if (previous !== null && previous.wheel !== wheel) flushMove();
    const base = moveRef.current;
    moveRef.current = { ...point, wheel, dx: (base?.dx ?? 0) + dx, dy: (base?.dy ?? 0) + dy };
    if (moveTimerRef.current === undefined) {
      moveTimerRef.current = window.setTimeout(flushMove, MOVE_INTERVAL_MS);
    }
  }, [flushMove]);

  useEffect(() => {
    if (!controlling) return undefined;
    // A drag that leaves the picture still releases the button (the server clamps the point).
    const onUp = (event: MouseEvent) => {
      if (!pressedRef.current || event.button !== 0) return;
      pressedRef.current = false;
      flushMove();
      const point = toPagePoint(canvasRef.current, viewportRef.current, event, true);
      if (point !== null) send({ type: 'mouse', action: 'up', ...point });
    };
    window.addEventListener('mouseup', onUp);
    return () => window.removeEventListener('mouseup', onUp);
  }, [controlling, send, flushMove]);

  useEffect(() => {
    const stage = stageRef.current;
    const canvas = canvasRef.current;
    if (stage === null || canvas === null || !controlling) return undefined;
    const onWheel = (event: WheelEvent) => {
      if (event.ctrlKey || event.metaKey) return;
      event.preventDefault();
      if (event.target !== canvas) return;
      const point = toPagePoint(canvas, viewportRef.current, event);
      if (point === null) return;
      queueMove(point, true, event.deltaX, event.deltaY);
    };
    stage.addEventListener('wheel', onWheel, { passive: false });
    return () => stage.removeEventListener('wheel', onWheel);
  }, [controlling, queueMove]);

  const isOwnFullscreen = useCallback(
    () => fullscreenRef.current !== null && document.fullscreenElement === fullscreenRef.current,
    [],
  );

  const exitOwnFullscreen = useCallback(() => {
    if (!isOwnFullscreen() || typeof document.exitFullscreen !== 'function') return;
    void document.exitFullscreen().catch(() => {
      keepInputOnFullscreenRef.current = false;
      setNotice('未能退出原生全屏，请按 Esc 重试。');
    });
  }, [isOwnFullscreen]);

  const keepRemoteInputOnMouseDown = useCallback((event: React.MouseEvent<HTMLElement>) => {
    if (controlling && document.activeElement === inputRef.current) {
      event.preventDefault();
    }
  }, [controlling]);

  const openExpanded = useCallback(() => {
    if (controlling && document.activeElement === inputRef.current) {
      keepInputFocusRef.current = true;
    } else {
      keepInputFocusRef.current = false;
      if (document.activeElement instanceof HTMLElement) {
        previousFocusRef.current = document.activeElement;
      }
    }
    setExpanded(true);
  }, [controlling]);

  const closeExpanded = useCallback((preserveRemoteInput = false) => {
    const keepInput = preserveRemoteInput
      && inputRef.current !== null
      && !inputRef.current.disabled
      && document.activeElement === inputRef.current;
    if (keepInput) {
      keepInputFocusRef.current = true;
      keepInputOnFullscreenRef.current = isOwnFullscreen();
      restoreFocusRef.current = false;
      restoreFullscreenFocusRef.current = false;
    } else {
      keepInputFocusRef.current = false;
      keepInputOnFullscreenRef.current = false;
      restoreFocusRef.current = true;
      restoreFullscreenFocusRef.current = false;
    }
    exitOwnFullscreen();
    setExpanded(false);
  }, [exitOwnFullscreen, isOwnFullscreen]);

  useEffect(() => {
    if (dialog === null || dialog.kind !== 'prompt' || !controlling) {
      promptComposingRef.current = false;
    }
  }, [controlling, dialog]);

  useEffect(() => {
    const dialogEl = dialogRef.current;
    if (dialogEl === null) return;
    if (expanded) {
      if (!dialogEl.open && !isOwnFullscreen() && dialogEl.isConnected
          && typeof dialogEl.showModal === 'function') {
        try {
          dialogEl.showModal();
        } catch {
          setNotice('浏览器未启用模态层，已改用页内大窗显示。');
        }
      }
      const keepInput = keepInputFocusRef.current;
      keepInputFocusRef.current = false;
      if (keepInput && inputRef.current !== null && !inputRef.current.disabled) {
        inputRef.current.focus({ preventScroll: true });
      } else {
        stageRef.current?.focus({ preventScroll: true });
      }
      return;
    }
    if (dialogEl.open && typeof dialogEl.close === 'function') {
      dialogEl.close();
    }
    if (keepInputFocusRef.current) {
      keepInputFocusRef.current = false;
      restoreFocusRef.current = false;
      if (inputRef.current !== null && !inputRef.current.disabled) {
        inputRef.current.focus({ preventScroll: true });
        return;
      }
    }
    if (restoreFocusRef.current) {
      restoreFocusRef.current = false;
      const previous = previousFocusRef.current;
      previousFocusRef.current = null;
      const target = isFocusableRestoreTarget(previous, dialogEl)
        ? previous
        : (expandButtonRef.current ?? stageRef.current);
      target?.focus({ preventScroll: true });
    }
  }, [expanded, isOwnFullscreen]);

  useLayoutEffect(() => {
    const fullscreenEl = fullscreenRef.current;
    const dialogEl = dialogRef.current;
    return () => {
      const inFullscreen = fullscreenEl !== null && document.fullscreenElement === fullscreenEl;
      const activeInDialog = dialogEl !== null
        && document.activeElement instanceof Node
        && dialogEl.contains(document.activeElement);
      const shouldRestore = inFullscreen
        || dialogEl?.open === true
        || dialogEl?.dataset.expanded === 'true'
        || activeInDialog;
      const fallback = shouldRestore
        ? dialogEl?.closest<HTMLElement>('[data-chat-focus-fallback="true"]') ?? null
        : null;
      unmountRestoreRef.current = { shouldRestore, fallback };
      if (inFullscreen && typeof document.exitFullscreen === 'function') {
        void document.exitFullscreen().catch(() => {});
      }
      if (dialogEl !== null && dialogEl.open && typeof dialogEl.close === 'function') {
        dialogEl.close();
      }
    };
  }, []);

  useEffect(() => {
    const dialogEl = dialogRef.current;
    return () => {
      const { shouldRestore, fallback } = unmountRestoreRef.current;
      unmountRestoreRef.current = { shouldRestore: false, fallback: null };
      const previous = previousFocusRef.current ?? fullscreenTriggerRef.current;
      previousFocusRef.current = null;
      fullscreenTriggerRef.current = null;
      if (!shouldRestore) return;
      const active = document.activeElement;
      const focusLost = active === null
        || active === document.body
        || active === document.documentElement
        || (dialogEl !== null && dialogEl.contains(active));
      if (!focusLost) return;
      const target = isFocusableRestoreTarget(previous, dialogEl)
        ? previous
        : (isFocusableRestoreTarget(fallback, dialogEl) ? fallback : null);
      target?.focus({ preventScroll: true });
    };
  }, []);

  useEffect(() => {
    const onFullscreenChange = () => {
      const nowFullscreen = isOwnFullscreen();
      const wasFullscreen = wasFullscreenRef.current;
      wasFullscreenRef.current = nowFullscreen;
      setFullscreen(nowFullscreen);
      if (nowFullscreen && !wasFullscreen) {
        const keepInput = keepInputOnFullscreenRef.current;
        keepInputOnFullscreenRef.current = false;
        if (keepInput && inputRef.current !== null && !inputRef.current.disabled) {
          inputRef.current.focus({ preventScroll: true });
          return;
        }
        const fullscreenEl = fullscreenRef.current;
        if (fullscreenEl !== null
            && !(document.activeElement instanceof Node && fullscreenEl.contains(document.activeElement))) {
          const target = fullscreenButtonRef.current ?? stageRef.current;
          target?.focus({ preventScroll: true });
        }
        return;
      }
      if (wasFullscreen && !nowFullscreen) {
        const keepInput = keepInputOnFullscreenRef.current;
        keepInputOnFullscreenRef.current = false;
        const shouldRestore = restoreFullscreenFocusRef.current;
        restoreFullscreenFocusRef.current = false;
        const trigger = fullscreenTriggerRef.current;
        fullscreenTriggerRef.current = null;
        const inputEl = inputRef.current;
        if ((keepInput || document.activeElement === inputEl)
            && inputEl !== null && !inputEl.disabled) {
          inputEl.focus({ preventScroll: true });
          return;
        }
        if (!shouldRestore) return;
        const target = isFocusableRestoreTarget(trigger, null)
          ? trigger
          : (fullscreenButtonRef.current ?? stageRef.current);
        target?.focus({ preventScroll: true });
      }
    };
    document.addEventListener('fullscreenchange', onFullscreenChange);
    return () => document.removeEventListener('fullscreenchange', onFullscreenChange);
  }, [isOwnFullscreen]);

  useEffect(() => {
    if (!fullscreen) return undefined;
    const fullscreenEl = fullscreenRef.current;
    if (fullscreenEl === null) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Tab' || event.defaultPrevented
          || event.ctrlKey || event.metaKey || event.altKey) return;
      if (!isOwnFullscreen()) return;
      const tabbables = getTabbableElements(fullscreenEl);
      const first = tabbables[0];
      const last = tabbables[tabbables.length - 1];
      if (first === undefined || last === undefined) {
        event.preventDefault();
        stageRef.current?.focus({ preventScroll: true });
        return;
      }
      const active = document.activeElement;
      if (!(active instanceof HTMLElement) || !fullscreenEl.contains(active)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus({ preventScroll: true });
        return;
      }
      const index = tabbables.indexOf(active);
      if (index === -1) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus({ preventScroll: true });
        return;
      }
      if (event.shiftKey && index === 0) {
        event.preventDefault();
        last.focus({ preventScroll: true });
        return;
      }
      if (!event.shiftKey && index === tabbables.length - 1) {
        event.preventDefault();
        first.focus({ preventScroll: true });
      }
    };
    const onFocusIn = (event: FocusEvent) => {
      if (!isOwnFullscreen()) return;
      const target = event.target;
      if (target instanceof Node && fullscreenEl.contains(target)) return;
      const tabbables = getTabbableElements(fullscreenEl);
      (tabbables[0] ?? stageRef.current)?.focus({ preventScroll: true });
    };
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('focusin', onFocusIn);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('focusin', onFocusIn);
    };
  }, [fullscreen, isOwnFullscreen]);

  useEffect(() => {
    if (!expanded && !fullscreen) return undefined;
    const dialogEl = dialogRef.current;
    const onCancel = (event: Event) => {
      event.preventDefault();
      if (composingRef.current || promptComposingRef.current || composingEscapeRef.current) {
        composingEscapeRef.current = false;
        return;
      }
      if (isOwnFullscreen()) {
        exitOwnFullscreen();
        return;
      }
      if (document.fullscreenElement instanceof Element) return;
      closeExpanded();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') {
        if (!event.isComposing) composingEscapeRef.current = false;
        return;
      }
      if (event.defaultPrevented) return;
      if (composingRef.current || promptComposingRef.current || event.isComposing) {
        composingEscapeRef.current = true;
        return;
      }
      composingEscapeRef.current = false;
      const target = event.target;
      const insideSelf = target instanceof Node && dialogEl?.contains(target) === true;
      const onBody = target === document.body || target === document.documentElement || target === document;
      if (!insideSelf && !onBody) return;
      if (event.repeat) {
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      if (isOwnFullscreen()) {
        event.preventDefault();
        event.stopPropagation();
        exitOwnFullscreen();
        return;
      }
      if (document.fullscreenElement instanceof Element) return;
      if (expanded) {
        event.preventDefault();
        event.stopPropagation();
        closeExpanded();
      }
    };
    dialogEl?.addEventListener('cancel', onCancel);
    document.addEventListener('keydown', onKeyDown, true);
    return () => {
      composingEscapeRef.current = false;
      dialogEl?.removeEventListener('cancel', onCancel);
      document.removeEventListener('keydown', onKeyDown, true);
    };
  }, [expanded, fullscreen, isOwnFullscreen, exitOwnFullscreen, closeExpanded]);

  useEffect(() => {
    const stage = stageRef.current;
    if (stage === null) return undefined;
    const fillMode = expanded || fullscreen;
    const readSize = () => {
      const computed = window.getComputedStyle(stage);
      const padX = (Number.parseFloat(computed.paddingLeft) || 0) + (Number.parseFloat(computed.paddingRight) || 0);
      const padY = (Number.parseFloat(computed.paddingTop) || 0) + (Number.parseFloat(computed.paddingBottom) || 0);
      const borderY = (Number.parseFloat(computed.borderTopWidth) || 0)
        + (Number.parseFloat(computed.borderBottomWidth) || 0);
      const stageWidth = Math.max(0, Math.floor(stage.clientWidth - padX));
      const stageHeight = fillMode ? Math.max(0, Math.floor(stage.clientHeight - padY)) : 0;
      const cssMaxHeight = computed.maxHeight.endsWith('px')
        ? Number.parseFloat(computed.maxHeight)
        : Number.NaN;
      const maxInlineBox = !fillMode && Number.isFinite(cssMaxHeight)
        ? cssMaxHeight
        : Math.min(window.innerHeight * 0.55, 520);
      const inlineMaxHeight = Math.max(0, Math.floor(maxInlineBox - padY - borderY));
      setStageSize((prev) => (
        prev.width === stageWidth && prev.height === stageHeight && prev.inlineMaxHeight === inlineMaxHeight
          ? prev
          : { width: stageWidth, height: stageHeight, inlineMaxHeight }
      ));
    };
    readSize();
    const stageObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(readSize) : null;
    stageObserver?.observe(stage);
    window.addEventListener('resize', readSize);
    return () => {
      stageObserver?.disconnect();
      window.removeEventListener('resize', readSize);
    };
  }, [expanded, fullscreen]);

  const flushText = () => {
    const box = inputRef.current;
    if (box === null || composingRef.current) return;
    const text = box.value;
    box.value = '';
    for (let start = 0; start < text.length; start += TEXT_CHUNK) {
      send({ type: 'text', text: text.slice(start, start + TEXT_CHUNK) });
    }
  };

  const toggleFullscreen = () => {
    const element = fullscreenRef.current;
    if (element === null) return;
    const keepInput = controlling
      && inputRef.current !== null
      && !inputRef.current.disabled
      && document.activeElement === inputRef.current;
    if (isOwnFullscreen()) {
      keepInputOnFullscreenRef.current = keepInput;
      exitOwnFullscreen();
      return;
    }
    if (document.fullscreenEnabled !== true || typeof element.requestFullscreen !== 'function') {
      setNotice('当前环境不支持原生全屏，可继续使用大窗查看。');
      return;
    }
    keepInputOnFullscreenRef.current = keepInput;
    restoreFullscreenFocusRef.current = true;
    fullscreenTriggerRef.current = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
    setNotice(null);
    void element.requestFullscreen().catch(() => {
      keepInputOnFullscreenRef.current = false;
      restoreFullscreenFocusRef.current = false;
      fullscreenTriggerRef.current = null;
      setNotice('浏览器未允许全屏，可继续使用大窗查看。');
    });
  };

  const canTake = attached && control === 'none' && (phase === 'filling' || phase === 'handoff');
  useEffect(() => {
    if (!onTimingEvent) return;
    if (phase === 'handoff') onTimingEvent('ws_handoff_phase');
    if (canTake) onTimingEvent('takeover_available');
    if (control === 'self') onTimingEvent('takeover_active');
  }, [canTake, control, onTimingEvent, phase]);
  const fullscreenSupported = document.fullscreenEnabled === true
    && typeof HTMLElement.prototype.requestFullscreen === 'function';
  const availHeight = expanded || fullscreen ? stageSize.height : stageSize.inlineMaxHeight;
  const fitScale = frameViewport !== null && frameViewport.width > 0 && frameViewport.height > 0
      && stageSize.width > 0 && availHeight > 0
    ? Math.min(stageSize.width / frameViewport.width, availHeight / frameViewport.height)
    : null;
  const effectiveScale = zoomMode === 'manual' ? manualScale : (fitScale ?? 1);
  const displaySize = frameViewport !== null && (zoomMode === 'manual' || fitScale !== null)
    ? {
        width: Math.max(1, Math.floor(frameViewport.width * effectiveScale)),
        height: Math.max(1, Math.floor(frameViewport.height * effectiveScale)),
      }
    : null;
  const scaleLabel = !hasFrame
    ? '--'
    : zoomMode === 'fit' && fitScale === null
      ? '适配'
      : `${Math.round(effectiveScale * 100)}%`;
  const canZoomOut = hasFrame && ZOOM_STEPS.some((step) => step < effectiveScale - 0.01);
  const canZoomIn = hasFrame && ZOOM_STEPS.some((step) => step > effectiveScale + 0.01);
  const zoomIn = () => {
    const next = ZOOM_STEPS.find((step) => step > effectiveScale + 0.01);
    if (next === undefined) return;
    setZoomMode('manual');
    setManualScale(next);
  };
  const zoomOut = () => {
    let prev: number | undefined;
    for (const step of ZOOM_STEPS) {
      if (step < effectiveScale - 0.01) prev = step;
    }
    if (prev === undefined) return;
    setZoomMode('manual');
    setManualScale(prev);
  };
  const canvasStyle: React.CSSProperties = {
    width: displaySize !== null ? `${displaySize.width}px` : '100%',
    height: displaySize !== null ? `${displaySize.height}px` : 'auto',
    cursor: controlling ? 'default' : 'not-allowed',
    touchAction: controlling ? 'none' : 'pan-x pan-y',
  };

  return (
    <div
      aria-label="OA 窗口画面"
      className={styles.root}
    >
      <dialog
        ref={dialogRef}
        aria-label={expanded ? 'OA 窗口大窗' : undefined}
        className={expanded ? `${styles.shell} ${styles.shellExpanded}` : styles.shell}
        data-expanded={expanded ? 'true' : undefined}
      >
        <div
          ref={fullscreenRef}
          className={fullscreen ? `${styles.surface} ${styles.surfaceFullscreen}` : styles.surface}
          data-fullscreen={fullscreen ? 'true' : undefined}
        >
          <div className={styles.header}>
            <div className={styles.headerMain}>
              {controlling ? (
                <Button size="small" onClick={() => send({ type: 'release' })}>交还</Button>
              ) : (
                <Button size="small" type="primary" disabled={!canTake} onClick={() => {
                  setNotice(null);
                  onTimingEvent?.('takeover_request');
                  send({ type: 'take' });
                }}>接管操作</Button>
              )}
              {connection === 'lost' ? null : (
                <p className={styles.status}>{stateLine(phase, control, attached, hasFrame, connection)}</p>
              )}
            </div>
            <div className={styles.controls}>
              <Button
                size="small"
                className={zoomMode === 'fit' ? styles.activeControl : undefined}
                aria-pressed={zoomMode === 'fit'}
                disabled={!hasFrame}
                onMouseDown={keepRemoteInputOnMouseDown}
                onClick={() => setZoomMode('fit')}
              >适配</Button>
              <Button
                size="small"
                className={zoomMode === 'manual' && manualScale === 1 ? styles.activeControl : undefined}
                aria-pressed={zoomMode === 'manual' && manualScale === 1}
                disabled={!hasFrame}
                onMouseDown={keepRemoteInputOnMouseDown}
                onClick={() => {
                  setZoomMode('manual');
                  setManualScale(1);
                }}
              >100%</Button>
              <Button
                size="small"
                aria-label="缩小画面"
                icon={<Icon name="minus" size={16} />}
                disabled={!canZoomOut}
                onMouseDown={keepRemoteInputOnMouseDown}
                onClick={zoomOut}
              />
              <span className={styles.scaleValue}>{scaleLabel}</span>
              <Button
                size="small"
                aria-label="放大画面"
                icon={<Icon name="plus" size={16} />}
                disabled={!canZoomIn}
                onMouseDown={keepRemoteInputOnMouseDown}
                onClick={zoomIn}
              />
              {expanded ? (
                <Button
                  size="small"
                  icon={<Icon name="close" size={16} />}
                  onMouseDown={keepRemoteInputOnMouseDown}
                  onClick={() => closeExpanded(controlling && document.activeElement === inputRef.current)}
                >退出大窗</Button>
              ) : !fullscreen ? (
                <Button
                  ref={(node) => { expandButtonRef.current = node; }}
                  size="small"
                  icon={<Icon name="external" size={16} />}
                  onMouseDown={keepRemoteInputOnMouseDown}
                  onClick={openExpanded}
                >大窗查看</Button>
              ) : null}
              <Button
                ref={(node) => { fullscreenButtonRef.current = node; }}
                size="small"
                icon={<Icon name="maximize" size={16} />}
                disabled={!fullscreen && !fullscreenSupported}
                title={!fullscreen && !fullscreenSupported ? '当前环境不支持原生全屏，可使用大窗查看' : undefined}
                onMouseDown={keepRemoteInputOnMouseDown}
                onClick={toggleFullscreen}
              >{fullscreen ? '退出全屏' : '全屏'}</Button>
            </div>
          </div>
          <p className={styles.hint}>
            {controlling
              ? '仅显示远端当前可见区域（未滚到的内容不在当前帧内）；滚轮操作远端，缩放仅改本地显示。'
              : '仅显示远端当前可见区域（未滚到的内容不在当前帧内）；缩放仅改本地显示，超出时可滚动查看。'}
          </p>
          {connection === 'connected' && phase !== null && phase !== 'preparing' && !hasFrame
            ? <p className={styles.waiting}>{attached ? '正在等待 OA 窗口画面…' : '正在等待 OA 窗口画面连接…'}</p>
            : null}
          {notice !== null ? <Alert type="info" showIcon title={notice} /> : null}
          {connection === 'lost' ? <Alert type="warning" showIcon title="与 OA 窗口的连接已断开，请收起后重新打开。" /> : null}
          {dialog !== null ? (
            <Alert type="warning" showIcon title={`OA 窗口弹出提示：${dialog.message}`}
              description={controlling && dialog.kind === 'prompt'
                ? (
                  <Input
                    value={prompt}
                    maxLength={500}
                    onChange={(event) => setPrompt(event.target.value)}
                    onCompositionStart={() => { promptComposingRef.current = true; }}
                    onCompositionEnd={() => { promptComposingRef.current = false; }}
                    onBlur={() => { promptComposingRef.current = false; }}
                    onKeyDown={(event) => {
                      if ((promptComposingRef.current || event.nativeEvent.isComposing)
                          && event.key === 'Escape') {
                        event.nativeEvent.stopPropagation();
                      }
                    }}
                  />
                )
                : controlling ? null : '接管操作后才能回应这个提示。'}
              action={controlling ? (
                <Space>
                  <Button onClick={() => send({ type: 'dialog', id: dialog.id, accept: false })}>取消</Button>
                  <Button type="primary" onClick={() => send({ type: 'dialog', id: dialog.id, accept: true,
                    ...(dialog.kind === 'prompt' ? { text: prompt } : {}) })}>确定</Button>
                </Space>
              ) : undefined} />
          ) : null}
          <div
            ref={stageRef}
            className={expanded || fullscreen ? `${styles.stage} ${styles.stageFill}` : styles.stage}
            tabIndex={-1}
          >
            <canvas ref={canvasRef}
              className={styles.canvas}
              style={canvasStyle}
              onMouseDown={(event) => {
                if (!controlling || event.button !== 0) return;
                const point = pagePoint(event);
                if (point === null) return;
                event.preventDefault();
                inputRef.current?.focus({ preventScroll: true });
                flushMove();
                pressedRef.current = true;
                send({ type: 'mouse', action: 'down', ...point });
              }}
              onMouseMove={(event) => {
                if (!controlling) return;
                const point = pagePoint(event);
                if (point !== null) queueMove(point, false);
              }}
              onContextMenu={(event) => event.preventDefault()} />
          </div>
          {/* Hidden text sink: IME composition and paste land here and are sent once, as text. */}
          <textarea ref={inputRef} aria-label="向 OA 窗口输入"
            className={styles.textSink}
            disabled={!controlling}
            onCompositionStart={() => { composingRef.current = true; }}
            onCompositionEnd={() => { composingRef.current = false; flushText(); }}
            onInput={() => flushText()}
            onPaste={(event) => {
              event.preventDefault();
              const text = event.clipboardData.getData('text/plain');
              if (inputRef.current !== null) inputRef.current.value = text;
              flushText();
            }}
            onKeyDown={(event) => {
              if (composingRef.current || event.nativeEvent.isComposing) {
                if (event.key === 'Escape') event.nativeEvent.stopPropagation();
                return;
              }
              const name = keyName(event);
              if (name === null) return;
              if (name === 'Escape' && isOwnFullscreen()) {
                event.preventDefault();
                event.nativeEvent.stopPropagation();
                if (!event.repeat) exitOwnFullscreen();
                return;
              }
              event.preventDefault();
              send({ type: 'key', key: name });
            }} />
        </div>
      </dialog>
    </div>
  );
}
