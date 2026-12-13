/**
 * Live view of the server-side OA window, with single-owner takeover in a sealed handoff.
 *
 * The server enforces every rule (owner, single controller, input allowlist); this component
 * only maps pointer positions and forwards finished text. Copy is business language only.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Input, Space } from 'antd';
import { Icon } from '../../shared/ui/Icon';
import styles from './RemoteScreen.module.css';

export interface RemoteScreenProps {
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

export function RemoteScreen({ taskId, runId, sessionId }: RemoteScreenProps) {
  return (
    <RemoteScreenSession
      key={JSON.stringify([taskId, runId, sessionId])}
      taskId={taskId}
      runId={runId}
      sessionId={sessionId}
    />
  );
}

function RemoteScreenSession({ taskId, runId, sessionId }: RemoteScreenProps) {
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
    let timer: number | undefined;

    const onMessage = (text: string, onDetach: () => void) => {
      let data: unknown;
      try { data = JSON.parse(text); } catch { return; }
      if (typeof data !== 'object' || data === null) return;
      const item = data as Record<string, unknown>;
      if (item.type === 'state') {
        const nextAttached = item.attached === true;
        if (item.phase === 'preparing' || item.phase === 'filling' || item.phase === 'handoff') {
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
      const socket = new WebSocket(socketUrl(taskId, runId));
      socket.binaryType = 'arraybuffer';
      socketRef.current = socket;
      let busy = false;
      let latest: ArrayBuffer | null = null;
      let hasFrameSent = false;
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
        hasFrameSent = false;
        clearTransient();
        setHasFrame(false);
      };

      const drain = async (): Promise<void> => {
        if (busy) return;
        busy = true;
        try {
          for (let frame = takeLatest(); frame !== null && isCurrent(); frame = takeLatest()) {
            const gen = frameGen;
            const header = new DataView(frame, 0, 8);
            const width = header.getUint32(0);
            const height = header.getUint32(4);
            const blob = new Blob([frame.slice(8)], { type: 'image/jpeg' });
            let bitmap: ImageBitmap | null = null;
            try {
              bitmap = await createImageBitmap(blob);
              if (!isCurrent()) break;
              const canvas = canvasRef.current;
              if (gen === frameGen && canvas !== null) {
                if (canvas.width !== bitmap.width) canvas.width = bitmap.width;
                if (canvas.height !== bitmap.height) canvas.height = bitmap.height;
                canvas.getContext('2d')?.drawImage(bitmap, 0, 0);
                const previousViewport = viewportRef.current;
                viewportRef.current = { width, height };
                if (previousViewport === null
                    || previousViewport.width !== width
                    || previousViewport.height !== height) {
                  setFrameViewport({ width, height });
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
        socket.send(JSON.stringify({ type: 'init', session_id: sessionId }));
      };
      socket.onmessage = (event: MessageEvent<ArrayBuffer | string>) => {
        if (!isCurrent()) return;
        if (typeof event.data === 'string') onMessage(event.data, invalidateFrames);
        else enqueue(event.data);
      };
      socket.onclose = (event: CloseEvent) => {
        latest = null;
        if (!isCurrent()) return;
        socketRef.current = null;
        clearTransient();
        // A new connection always starts view-only; nothing typed earlier is replayed.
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
      clearTransient();
    };
  }, [taskId, runId, sessionId, clearTransient]);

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
    const canvas = canvasRef.current;
    if (canvas === null || !controlling) return undefined;
    const onWheel = (event: WheelEvent) => {
      if (event.ctrlKey || event.metaKey) return;
      const point = toPagePoint(canvas, viewportRef.current, event);
      if (point === null) return;
      event.preventDefault();
      queueMove(point, true, event.deltaX, event.deltaY);
    };
    canvas.addEventListener('wheel', onWheel, { passive: false });
    return () => canvas.removeEventListener('wheel', onWheel);
  }, [controlling, queueMove]);

  const isOwnFullscreen = useCallback(
    () => fullscreenRef.current !== null && document.fullscreenElement === fullscreenRef.current,
    [],
  );

  const exitOwnFullscreen = useCallback(() => {
    if (!isOwnFullscreen() || typeof document.exitFullscreen !== 'function') return;
    void document.exitFullscreen().catch(() => {
      setNotice('未能退出原生全屏，请按 Esc 重试。');
    });
  }, [isOwnFullscreen]);

  const openExpanded = useCallback(() => {
    if (document.activeElement instanceof HTMLElement) {
      previousFocusRef.current = document.activeElement;
    }
    setExpanded(true);
  }, []);

  const closeExpanded = useCallback(() => {
    restoreFocusRef.current = true;
    exitOwnFullscreen();
    setExpanded(false);
  }, [exitOwnFullscreen]);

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
      stageRef.current?.focus({ preventScroll: true });
      return;
    }
    if (dialogEl.open && typeof dialogEl.close === 'function') {
      dialogEl.close();
    }
    if (restoreFocusRef.current) {
      restoreFocusRef.current = false;
      const previous = previousFocusRef.current;
      previousFocusRef.current = null;
      const canRestorePrevious = previous !== null
        && previous.isConnected
        && previous !== document.body
        && !dialogEl.contains(previous)
        && !previous.hasAttribute('disabled');
      const target = canRestorePrevious
        ? previous
        : (expandButtonRef.current ?? stageRef.current);
      target?.focus({ preventScroll: true });
    }
  }, [expanded, isOwnFullscreen]);

  useEffect(() => {
    const fullscreenEl = fullscreenRef.current;
    const dialogEl = dialogRef.current;
    return () => {
      if (fullscreenEl !== null && document.fullscreenElement === fullscreenEl
          && typeof document.exitFullscreen === 'function') {
        void document.exitFullscreen().catch(() => {
          setNotice('未能退出原生全屏，请按 Esc 重试。');
        });
      }
      if (dialogEl !== null && dialogEl.open && typeof dialogEl.close === 'function') {
        dialogEl.close();
      }
    };
  }, []);

  useEffect(() => {
    const onFullscreenChange = () => {
      setFullscreen(isOwnFullscreen());
    };
    document.addEventListener('fullscreenchange', onFullscreenChange);
    return () => document.removeEventListener('fullscreenchange', onFullscreenChange);
  }, [isOwnFullscreen]);

  useEffect(() => {
    if (!expanded && !fullscreen) return undefined;
    const dialogEl = dialogRef.current;
    const onCancel = (event: Event) => {
      event.preventDefault();
      if (isOwnFullscreen()) {
        exitOwnFullscreen();
        return;
      }
      if (document.fullscreenElement instanceof Element) return;
      closeExpanded();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (composingRef.current || event.isComposing) return;
      const target = event.target;
      const insideSelf = target instanceof Node && dialogEl?.contains(target) === true;
      const onBody = target === document.body || target === document.documentElement || target === document;
      if (!insideSelf && !onBody) return;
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
    if (isOwnFullscreen()) {
      exitOwnFullscreen();
      return;
    }
    if (document.fullscreenEnabled !== true || typeof element.requestFullscreen !== 'function') {
      setNotice('当前环境不支持原生全屏，可继续使用大窗查看。');
      return;
    }
    setNotice(null);
    void element.requestFullscreen().catch(() => {
      setNotice('浏览器未允许全屏，可继续使用大窗查看。');
    });
  };

  const canTake = attached && control === 'none' && (phase === 'filling' || phase === 'handoff');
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
                onClick={() => setZoomMode('fit')}
              >适配</Button>
              <Button
                size="small"
                className={zoomMode === 'manual' && manualScale === 1 ? styles.activeControl : undefined}
                aria-pressed={zoomMode === 'manual' && manualScale === 1}
                disabled={!hasFrame}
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
                onClick={zoomOut}
              />
              <span className={styles.scaleValue}>{scaleLabel}</span>
              <Button
                size="small"
                aria-label="放大画面"
                icon={<Icon name="plus" size={16} />}
                disabled={!canZoomIn}
                onClick={zoomIn}
              />
              {expanded ? (
                <Button
                  size="small"
                  icon={<Icon name="close" size={16} />}
                  onClick={closeExpanded}
                >退出大窗</Button>
              ) : !fullscreen ? (
                <Button
                  ref={(node) => { expandButtonRef.current = node; }}
                  size="small"
                  icon={<Icon name="external" size={16} />}
                  onClick={openExpanded}
                >大窗查看</Button>
              ) : null}
              <Button
                size="small"
                icon={<Icon name="maximize" size={16} />}
                disabled={!fullscreen && !fullscreenSupported}
                title={!fullscreen && !fullscreenSupported ? '当前环境不支持原生全屏，可使用大窗查看' : undefined}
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
                ? <Input value={prompt} maxLength={500} onChange={(event) => setPrompt(event.target.value)} />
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
                exitOwnFullscreen();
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
