import { ApiError, customInstance } from './mutator';

export type ChatProgressStage =
  | 'accepted'
  | 'discovering'
  | 'reading'
  | 'computing'
  | 'checking'
  | 'segment_released'
  | 'settled'
  | 'streaming'
  | 'finished'
  | 'cancelled';

export interface ChatProgressEvent {
  readonly version: 1 | 2;
  readonly seq: number;
  readonly stage: ChatProgressStage;
  readonly at: string;
  readonly segment_id?: string;
  readonly branch_id?: string;
  readonly label?: string;
  readonly source?: string;
  readonly status?: string;
  readonly text?: string;
  readonly reset?: boolean;
}

export type CancelChatProgressOutcome =
  | 'accepted'
  | 'not_started'
  | 'not_cancellable'
  | 'unavailable';

const PROGRESS_STAGES = new Set<ChatProgressStage>([
  'accepted',
  'discovering',
  'reading',
  'computing',
  'checking',
  'segment_released',
  'settled',
  'streaming',
  'finished',
  'cancelled',
]);

export function parseChatProgressEvent(raw: string): ChatProgressEvent | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return null;
  const record = parsed as Record<string, unknown>;
  if (
    (record.version !== 1 && record.version !== 2) ||
    typeof record.seq !== 'number' ||
    !Number.isInteger(record.seq) ||
    record.seq < 1 ||
    typeof record.stage !== 'string' ||
    !PROGRESS_STAGES.has(record.stage as ChatProgressStage) ||
    typeof record.at !== 'string' ||
    record.at.length === 0
  ) {
    return null;
  }
  return {
    version: record.version,
    seq: record.seq,
    stage: record.stage as ChatProgressStage,
    at: record.at,
    ...(typeof record.segment_id === 'string' && record.segment_id.length > 0
      ? { segment_id: record.segment_id }
      : {}),
    ...(typeof record.branch_id === 'string' && record.branch_id.length > 0
      ? { branch_id: record.branch_id }
      : {}),
    ...(typeof record.label === 'string' && record.label.length > 0
      ? { label: record.label }
      : {}),
    ...(typeof record.source === 'string' && record.source.length > 0
      ? { source: record.source }
      : {}),
    ...(typeof record.status === 'string' && record.status.length > 0
      ? { status: record.status }
      : {}),
    ...(typeof record.text === 'string' && record.text.length > 0
      ? { text: record.text }
      : {}),
    ...(record.reset === true ? { reset: true } : {}),
  };
}

export function subscribeChatProgress(
  clientRequestId: string,
  sessionId: string,
  onEvent: (event: ChatProgressEvent) => void,
): { close: () => void } {
  if (typeof EventSource !== 'function') {
    return { close: () => {} };
  }
  const url = `/api/v1/runtime/progress/${encodeURIComponent(clientRequestId)}?session_id=${encodeURIComponent(sessionId)}`;
  let closed = false;
  let lastSeq = 0;
  const source = new EventSource(url);

  const close = () => {
    if (closed) return;
    closed = true;
    source.removeEventListener('chat_progress', handleMessage as EventListener);
    source.close();
  };

  const handleMessage = (rawEvent: MessageEvent<string>) => {
    if (closed) return;
    const event = parseChatProgressEvent(rawEvent.data);
    if (event === null || event.seq <= lastSeq) return;
    lastSeq = event.seq;
    onEvent(event);
    if (event.stage === 'finished' || event.stage === 'cancelled') {
      close();
    }
  };

  source.addEventListener('chat_progress', handleMessage as EventListener);
  return { close };
}

export async function cancelChatProgress(
  clientRequestId: string,
  sessionId: string,
): Promise<CancelChatProgressOutcome> {
  try {
    await customInstance<null>({
      url: `/api/v1/runtime/progress/${encodeURIComponent(clientRequestId)}/cancel`,
      method: 'POST',
      params: { session_id: sessionId },
    });
    return 'accepted';
  } catch (error) {
    if (error instanceof ApiError) {
      if (error.status === 401) throw error;
      if (error.status === 404) return 'not_started';
      if (error.status === 409) return 'not_cancellable';
      return 'unavailable';
    }
    return 'unavailable';
  }
}
