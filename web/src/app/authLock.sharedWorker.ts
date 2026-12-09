type LockMode = 'exclusive' | 'shared';

interface LockEntry {
  readonly id: string;
  readonly mode: LockMode;
  readonly port: MessagePort;
}

interface SharedWorkerConnectEvent {
  readonly ports: readonly MessagePort[];
}

interface SharedWorkerScope {
  onconnect: ((event: SharedWorkerConnectEvent) => void) | null;
}

let activeExclusive: LockEntry | null = null;
const activeShared = new Map<string, LockEntry>();
const queue: LockEntry[] = [];

function removeFromQueue(predicate: (entry: LockEntry) => boolean): void {
  for (let i = queue.length - 1; i >= 0; i -= 1) {
    const entry = queue[i];
    if (entry !== undefined && predicate(entry)) {
      queue.splice(i, 1);
    }
  }
}

function drain(): void {
  while (queue.length > 0) {
    const head = queue[0];
    if (head === undefined) break;
    if (head.mode === 'exclusive') {
      if (activeExclusive !== null || activeShared.size > 0) break;
      queue.shift();
      activeExclusive = head;
      try {
        head.port.postMessage({ type: 'granted', id: head.id });
      } catch {
        activeExclusive = null;
        continue;
      }
      break;
    }
    if (activeExclusive !== null) break;
    queue.shift();
    activeShared.set(head.id, head);
    try {
      head.port.postMessage({ type: 'granted', id: head.id });
    } catch {
      activeShared.delete(head.id);
    }
  }
}

function releaseLock(port: MessagePort, id: string): void {
  if (activeExclusive !== null && activeExclusive.id === id && activeExclusive.port === port) {
    activeExclusive = null;
  } else if (activeShared.get(id)?.port === port) {
    activeShared.delete(id);
  } else {
    removeFromQueue((entry) => entry.id === id && entry.port === port);
  }
  drain();
}

function disconnectPort(port: MessagePort): void {
  removeFromQueue((entry) => entry.port === port);
  if (activeExclusive?.port === port) {
    activeExclusive = null;
  }
  for (const [id, entry] of activeShared) {
    if (entry.port === port) activeShared.delete(id);
  }
  try { port.close(); } catch { /* already closed */ }
  drain();
}

const workerScope = globalThis as unknown as SharedWorkerScope;

workerScope.onconnect = (event: SharedWorkerConnectEvent) => {
  const port = event.ports[0];
  if (port === undefined) return;
  port.onmessage = (messageEvent: MessageEvent<unknown>) => {
    const data = messageEvent.data;
    if (typeof data !== 'object' || data === null) return;
    const msg = data as Record<string, unknown>;
    if (msg.type === 'acquire') {
      if (typeof msg.id !== 'string' || msg.id.length === 0) return;
      if (msg.mode !== 'exclusive' && msg.mode !== 'shared') return;
      if (activeExclusive?.id === msg.id || activeShared.has(msg.id)
          || queue.some((entry) => entry.id === msg.id)) return;
      queue.push({ id: msg.id, mode: msg.mode, port });
      drain();
    } else if (msg.type === 'release') {
      if (typeof msg.id === 'string' && msg.id.length > 0) releaseLock(port, msg.id);
    } else if (msg.type === 'cancel') {
      if (typeof msg.id === 'string' && msg.id.length > 0) {
        removeFromQueue((entry) => entry.id === msg.id && entry.port === port);
        drain();
      }
    } else if (msg.type === 'disconnect') {
      disconnectPort(port);
    }
  };
};
