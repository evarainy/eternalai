import { useCallback, useEffect, useRef, useState } from 'react';

export type RunTimingStopReason =
  | 'terminal'
  | 'confirm_failed'
  | 'confirm_aborted'
  | 'rejected'
  | 'ws_denied'
  | 'poll_failed'
  | 'state_conflict'
  | 'timeout';

export type RunTimingEvent =
  | RunTimingStopReason
  | 'confirm_click'
  | 'confirm_response'
  | 'handoff_observed'
  | 'cleanup_pending'
  | 'terminal_cleanup_pending'
  | 'cancel_click'
  | 'cancel_response'
  | 'view_click'
  | 'ws_connect'
  | 'ws_reconnect'
  | 'ws_open'
  | 'ws_admitted'
  | 'ws_handoff_phase'
  | 'first_frame_recv'
  | 'first_frame_draw'
  | 'clear_frame_recv'
  | 'clear_frame_draw'
  | 'screen_cleared_detach'
  | 'screen_cleared_close'
  | 'screen_cleared_unmount'
  | 'ws_close'
  | 'takeover_available'
  | 'takeover_request'
  | 'takeover_active';

export type RunTimingCallback = (event: RunTimingEvent, at?: number | undefined) => void;

export interface RunTimingEntry {
  readonly event: RunTimingEvent;
  readonly ms: number;
}

export interface RunTimingSnapshot {
  readonly status: 'active' | 'stopped';
  readonly stopReason: RunTimingStopReason | null;
  readonly truncated: boolean;
  readonly events: readonly RunTimingEntry[];
}

interface TimingSession {
  id: number;
  startedAt: number;
  active: boolean;
  stopReason: RunTimingStopReason | null;
  truncated: boolean;
  events: RunTimingEntry[];
  seenOnce: Set<RunTimingEvent>;
}

const MAX_TIMING_EVENTS = 64;
const MAX_TIMING_DURATION_MS = 600_000;

const STOP_EVENTS: ReadonlySet<RunTimingEvent> = new Set<RunTimingEvent>([
  'terminal', 'confirm_failed', 'confirm_aborted', 'rejected',
  'ws_denied', 'poll_failed', 'state_conflict', 'timeout',
]);

const ONCE_EVENTS: ReadonlySet<RunTimingEvent> = new Set<RunTimingEvent>([
  'confirm_response', 'handoff_observed', 'cleanup_pending', 'terminal_cleanup_pending',
  'view_click', 'ws_handoff_phase', 'takeover_available', 'takeover_active',
]);

function isStopEvent(event: RunTimingEvent): event is RunTimingStopReason {
  return STOP_EVENTS.has(event);
}

function toRelativeMs(at: number, startedAt: number): number {
  return Math.round(Math.max(0, at - startedAt) * 10) / 10;
}

function toSnapshot(session: TimingSession): RunTimingSnapshot {
  return {
    status: session.active ? 'active' : 'stopped',
    stopReason: session.stopReason,
    truncated: session.truncated,
    events: session.events.slice(),
  };
}

export function useRunTiming() {
  const [armed, setArmedState] = useState(false);
  const [snapshot, setSnapshot] = useState<RunTimingSnapshot | null>(null);
  const armedRef = useRef(false);
  const disposedRef = useRef(false);
  const seqRef = useRef(0);
  const sessionRef = useRef<TimingSession | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const record = useCallback<RunTimingCallback>(
    (event, at) => {
      if (!import.meta.env.DEV || disposedRef.current) return;
      const session = sessionRef.current;
      if (!session || !session.active) return;

      const realNow = performance.now();
      if (event !== 'timeout' && realNow - session.startedAt >= MAX_TIMING_DURATION_MS) {
        clearTimer();
        session.active = false;
        session.stopReason = 'timeout';
        if (session.events.length < MAX_TIMING_EVENTS) {
          session.events.push({ event: 'timeout', ms: toRelativeMs(realNow, session.startedAt) });
        } else {
          session.truncated = true;
        }
        setSnapshot(toSnapshot(session));
        return;
      }

      if (ONCE_EVENTS.has(event)) {
        if (session.seenOnce.has(event)) return;
        session.seenOnce.add(event);
      }

      const eventAt = at !== undefined && Number.isFinite(at) ? at : realNow;
      let changed = false;
      if (session.events.length < MAX_TIMING_EVENTS) {
        session.events.push({ event, ms: toRelativeMs(eventAt, session.startedAt) });
        changed = true;
      } else if (!session.truncated) {
        session.truncated = true;
        changed = true;
      }

      if (isStopEvent(event)) {
        clearTimer();
        session.active = false;
        session.stopReason = event;
        changed = true;
      }

      if (changed) setSnapshot(toSnapshot(session));
    },
    [clearTimer],
  );

  const scheduleTimeout = useCallback(
    (sessionId: number, delayMs: number) => {
      clearTimer();
      timerRef.current = setTimeout(() => {
        timerRef.current = null;
        if (!disposedRef.current && sessionRef.current?.id === sessionId && sessionRef.current.active) {
          record('timeout');
        }
      }, delayMs);
    },
    [clearTimer, record],
  );

  const setArmed = useCallback((next: boolean) => {
    if (!import.meta.env.DEV || disposedRef.current) return;
    armedRef.current = next;
    setArmedState(next);
  }, []);

  const onDecision = useCallback(
    (decision: 'confirmed' | 'rejected') => {
      if (!import.meta.env.DEV || disposedRef.current) return;
      const wasArmed = armedRef.current;
      if (wasArmed) {
        armedRef.current = false;
        setArmedState(false);
      }
      if (decision === 'rejected') {
        if (sessionRef.current?.active) record('rejected');
        return;
      }
      if (!wasArmed) {
        clearTimer();
        if (sessionRef.current) sessionRef.current.active = false;
        sessionRef.current = null;
        setSnapshot(null);
        return;
      }
      const nextId = seqRef.current + 1;
      seqRef.current = nextId;
      const session: TimingSession = {
        id: nextId,
        startedAt: performance.now(),
        active: true,
        stopReason: null,
        truncated: false,
        events: [{ event: 'confirm_click', ms: 0 }],
        seenOnce: new Set<RunTimingEvent>(),
      };
      sessionRef.current = session;
      scheduleTimeout(nextId, MAX_TIMING_DURATION_MS);
      setSnapshot(toSnapshot(session));
    },
    [clearTimer, record, scheduleTimeout],
  );

  useEffect(() => {
    if (!import.meta.env.DEV) return;
    disposedRef.current = false;
    const session = sessionRef.current;
    if (session?.active && timerRef.current === null) {
      const remaining = Math.max(0, MAX_TIMING_DURATION_MS - (performance.now() - session.startedAt));
      scheduleTimeout(session.id, remaining);
    }
    return () => {
      disposedRef.current = true;
      clearTimer();
    };
  }, [clearTimer, scheduleTimeout]);

  return { armed, setArmed, snapshot, onDecision, record };
}
