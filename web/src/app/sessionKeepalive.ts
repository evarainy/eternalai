import { useEffect, useState } from 'react';
import { customInstance } from '../api/mutator';
import { renewApiV1AuthRenewPost, sessionApiV1AuthSessionGet } from '../generated/auth/auth';
import type { SessionStatusResponse } from '../generated/auth/auth.schemas';
import { useAuthStore } from '../stores/authStore';
import { randomUuid } from '../shared/lib/randomUuid';
import { discardReauthSnapshot } from './reauthRestore';

/**
 * Keep the signed-in user's OA Session and the application login alive only while they actually
 * use the page. The two schedulers share nothing but the real-input timestamp below.
 */

const TICK_MS = 60_000;
const ACTIVE_WINDOW_MS = 10 * 60_000;
const UNAVAILABLE_BANNER_AFTER = 3;
const ACTIVITY_EVENTS = ['pointerdown', 'keydown', 'wheel', 'touchstart'] as const;
const AUTH_COOKIE_LOCK = 'eternalai-auth-cookie';
const AUTH_COOKIE_LOCK_STORAGE_KEY = 'eternalai:auth-cookie-lock:v1';
const AUTH_LOCK_WAIT_MS = 10_000;
const AUTH_LOCK_LEASE_MS = 5_000;
const AUTH_LOCK_RENEW_MS = 1_500;
const AUTH_LOCK_VERIFY_MS = 20;
const AUTH_LOCK_POLL_MS = 50;
const EXPIRY_GRACE_MS = 2_000;
// Mirrors the server's default SESSION_RENEW_MIN_INTERVAL_S; only gates the immediate check.
const RENEW_MIN_INTERVAL_MS = 300_000;
const MAX_TIMER_MS = 2_147_483_647;

// Only these DOM events count as use; status reads, OA keepalive and business APIs never do.
let lastInputAt = 0;
let inputWatchers = 0;
const inputListeners = new Set<() => void>();
const onInput = () => {
  lastInputAt = Date.now();
  for (const listener of inputListeners) listener();
};

function watchInput(listener?: () => void): () => void {
  if (listener !== undefined) inputListeners.add(listener);
  if (inputWatchers++ === 0) {
    for (const event of ACTIVITY_EVENTS) window.addEventListener(event, onInput, { passive: true });
  }
  return () => {
    if (listener !== undefined) inputListeners.delete(listener);
    if (--inputWatchers === 0) {
      for (const event of ACTIVITY_EVENTS) window.removeEventListener(event, onInput);
    }
  };
}

interface StoredAuthLock {
  owner: string;
  expiresAt: number;
}

let inTabLockTail: Promise<void> = Promise.resolve();

function getAuthLockStorage(): Storage {
  try {
    const storage = window.localStorage;
    storage.getItem(AUTH_COOKIE_LOCK_STORAGE_KEY);
    return storage;
  } catch {
    throw new Error('auth_cookie_lock_unavailable');
  }
}

function readStoredAuthLock(storage: Storage): StoredAuthLock | null {
  let raw: string | null;
  try {
    raw = storage.getItem(AUTH_COOKIE_LOCK_STORAGE_KEY);
  } catch {
    throw new Error('auth_cookie_lock_unavailable');
  }
  if (raw === null) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed === 'object' && parsed !== null && !Array.isArray(parsed)) {
      const record = parsed as Record<string, unknown>;
      if (typeof record.owner === 'string' && record.owner.length > 0
          && typeof record.expiresAt === 'number' && Number.isFinite(record.expiresAt)) {
        return { owner: record.owner, expiresAt: record.expiresAt };
      }
    }
  } catch {
    // Malformed lock payload is treated as absent so it can be replaced.
  }
  return null;
}

function writeStoredAuthLock(storage: Storage, lock: StoredAuthLock): void {
  try {
    storage.setItem(AUTH_COOKIE_LOCK_STORAGE_KEY, JSON.stringify(lock));
  } catch {
    throw new Error('auth_cookie_lock_unavailable');
  }
}

function releaseStoredAuthLock(storage: Storage, owner: string): void {
  try {
    if (readStoredAuthLock(storage)?.owner === owner) {
      storage.removeItem(AUTH_COOKIE_LOCK_STORAGE_KEY);
    }
  } catch { /* Best-effort cleanup; lease expires automatically. */ }
}

function waitForStorageOrDelay(delayMs: number): Promise<void> {
  if (delayMs <= 0) return Promise.resolve();
  return new Promise<void>((resolve) => {
    const done = () => {
      window.clearTimeout(timer);
      window.removeEventListener('storage', onStorage);
      resolve();
    };
    const onStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === AUTH_COOKIE_LOCK_STORAGE_KEY) done();
    };
    const timer = window.setTimeout(done, delayMs);
    window.addEventListener('storage', onStorage);
  });
}

async function acquireStoredAuthLock(storage: Storage, owner: string, deadline: number): Promise<void> {
  for (;;) {
    const now = Date.now();
    if (now >= deadline) throw new Error('auth_cookie_lock_timeout');
    const existing = readStoredAuthLock(storage);
    if (existing === null || existing.expiresAt <= now) {
      writeStoredAuthLock(storage, { owner, expiresAt: now + AUTH_LOCK_LEASE_MS });
      if (readStoredAuthLock(storage)?.owner === owner) {
        const settleMs = Math.min(AUTH_LOCK_VERIFY_MS, Math.max(0, deadline - Date.now()));
        await waitForStorageOrDelay(settleMs);
        if (readStoredAuthLock(storage)?.owner === owner) {
          if (Date.now() >= deadline) {
            releaseStoredAuthLock(storage, owner);
            throw new Error('auth_cookie_lock_timeout');
          }
          return;
        }
      }
    }
    const remaining = deadline - Date.now();
    if (remaining <= 0) throw new Error('auth_cookie_lock_timeout');
    await waitForStorageOrDelay(Math.min(AUTH_LOCK_POLL_MS, remaining));
  }
}

async function withStorageAuthLock<T>(operation: () => Promise<T>): Promise<T> {
  const storage = getAuthLockStorage();
  const owner = randomUuid();
  const deadline = Date.now() + AUTH_LOCK_WAIT_MS;
  const previous = inTabLockTail;
  let releaseInTab = () => {};
  const current = new Promise<void>((resolve) => { releaseInTab = resolve; });
  inTabLockTail = current;
  let inTabAcquired = false;
  let inTabTimedOut = false;
  let waitTimer: number | undefined;
  let renewTimer: number | undefined;
  let storageAcquired = false;
  try {
    await new Promise<void>((resolve, reject) => {
      waitTimer = window.setTimeout(() => {
        inTabTimedOut = true;
        reject(new Error('auth_cookie_lock_timeout'));
      }, AUTH_LOCK_WAIT_MS);
      void previous.then(() => {
        window.clearTimeout(waitTimer);
        if (inTabTimedOut) {
          releaseInTab();
          return;
        }
        inTabAcquired = true;
        resolve();
      });
    });
    await acquireStoredAuthLock(storage, owner, deadline);
    storageAcquired = true;
    renewTimer = window.setInterval(() => {
      try {
        if (readStoredAuthLock(storage)?.owner === owner) {
          writeStoredAuthLock(storage, { owner, expiresAt: Date.now() + AUTH_LOCK_LEASE_MS });
        }
      } catch { /* Retry lease renewal on next tick. */ }
    }, AUTH_LOCK_RENEW_MS);
    return await operation();
  } finally {
    window.clearTimeout(waitTimer);
    window.clearInterval(renewTimer);
    if (storageAcquired) releaseStoredAuthLock(storage, owner);
    if (inTabAcquired) releaseInTab();
  }
}

/**
 * Serialize host and IM cookie writes across tabs. Failure to acquire the lock must never
 * start an unlocked request: its late cookie could replace a newer identity.
 * `shared` is for reads that must observe a finished switch: it waits for any exclusive holder.
 */
export async function withAuthCookieLock<T>(
  operation: () => Promise<T>, mode: LockMode = 'exclusive',
): Promise<T> {
  const locks = typeof navigator === 'undefined' ? undefined : navigator.locks;
  if (locks === undefined || typeof locks.request !== 'function') {
    if (typeof window !== 'undefined' && window.isSecureContext === false) {
      return withStorageAuthLock(operation);
    }
    throw new Error('auth_cookie_lock_unavailable');
  }
  const waiting = new AbortController();
  const timer = window.setTimeout(() => { waiting.abort(); }, AUTH_LOCK_WAIT_MS);
  try {
    return await locks.request(AUTH_COOKIE_LOCK, { mode, signal: waiting.signal }, () => {
      window.clearTimeout(timer);
      return operation();
    });
  } finally {
    window.clearTimeout(timer);
  }
}

const OA_KEEPALIVE_STATUSES = [
  'alive', 'recovered', 'refreshed_by_other', 'backoff', 'unavailable',
  'binding_unavailable', 'rejected', 'captcha_required', 'browser_bound',
  'suspended', 'recovery_disabled', 'disabled',
] as const;
type OAKeepaliveStatus = (typeof OA_KEEPALIVE_STATUSES)[number];

export const OA_KEEPALIVE_MESSAGES = {
  captcha_required: 'OA 当前要求验证码，系统无法自动重新登录，请退出本系统后重新登录。',
  rejected: 'OA 密码可能已修改，自动登录已停止。请到“账号绑定”重新验证 OA 密码。',
  suspended: '检测到 OA 登录可能与其他登录冲突，已暂停自动重新登录。请到“账号绑定”重新验证，或联系管理员。',
  recovery_disabled: 'OA 登录已失效，自动重新登录未成功。请到“账号绑定”重新验证 OA 密码，或退出本系统后重新登录。',
  unavailable: '暂时无法连接 OA，请稍后再试；您的登录状态没有变化。',
} as const;

function parseKeepalive(value: unknown): OAKeepaliveStatus {
  const status = typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>).oa : undefined;
  const known = OA_KEEPALIVE_STATUSES.find((candidate) => candidate === status);
  if (known === undefined) throw new Error('oa_keepalive_invalid');
  return known;
}

export async function keepaliveOA(): Promise<OAKeepaliveStatus> {
  return parseKeepalive(await customInstance<unknown>({
    url: '/api/v1/credential-bindings/oa/keepalive', method: 'POST',
  }));
}

/** Returns the OA banner text to show, or null. */
export function useSessionKeepalive(): string | null {
  const status = useAuthStore((state) => state.status);
  const generation = useAuthStore((state) => state.generation);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    setMessage(null);
    if (status !== 'authenticated') return undefined;
    let live = true;
    let inFlight = false;
    let unavailableCount = 0;
    // Only real input since this sign-in counts; a reload or an idle new tab does not keep OA alive.
    const startedAt = Date.now();
    const stopWatching = watchInput();
    const isCurrent = () => live && useAuthStore.getState().status === 'authenticated'
      && useAuthStore.getState().generation === generation;
    const tick = async () => {
      const lastActivity = lastInputAt >= startedAt ? lastInputAt : 0;
      if (inFlight || document.visibilityState !== 'visible'
          || Date.now() - lastActivity > ACTIVE_WINDOW_MS) return;
      inFlight = true;
      try {
        const result = await keepaliveOA();
        if (!isCurrent()) return;
        if (result === 'disabled') {
          window.clearInterval(timer);
          return;
        }
        if (result === 'unavailable' || result === 'backoff') {
          unavailableCount += 1;
          if (unavailableCount >= UNAVAILABLE_BANNER_AFTER) {
            setMessage(OA_KEEPALIVE_MESSAGES.unavailable);
          }
          return;
        }
        unavailableCount = 0;
        setMessage(result === 'captcha_required' || result === 'rejected' || result === 'suspended'
          || result === 'recovery_disabled' ? OA_KEEPALIVE_MESSAGES[result] : null);
      } catch {
        // The keepalive is best effort; 401 is already handled by the shared mutator.
      } finally {
        inFlight = false;
      }
    };
    const timer = window.setInterval(() => { void tick(); }, TICK_MS);
    return () => {
      live = false;
      window.clearInterval(timer);
      stopWatching();
    };
  }, [status, generation]);

  return status === 'authenticated' ? message : null;
}

/**
 * Application login renewal, independent of the OA keepalive: its `disabled`, in-flight state and
 * activity window never stop this one. Renews when real input happened after the previous renew
 * request; the server alone decides whether a new ticket is issued.
 */
export function useAppSessionRenewal(): void {
  const status = useAuthStore((state) => state.status);
  const generation = useAuthStore((state) => state.generation);

  useEffect(() => {
    if (status !== 'authenticated') return undefined;
    let live = true;
    let renewInFlight = false;
    let lastRenewRequestAt = Date.now();
    let expiryTimer: number | undefined;
    let localDeadline = Number.POSITIVE_INFINITY;
    const isCurrent = () => live && useAuthStore.getState().status === 'authenticated'
      && useAuthStore.getState().generation === generation;

    // The server clock is authoritative; translate its idle deadline into this browser's clock.
    const schedule = (session: SessionStatusResponse | null | undefined, receivedAt: number) => {
      const idle = Date.parse(session?.idle_expires_at ?? '');
      const server = Date.parse(session?.server_time ?? '');
      if (!Number.isFinite(idle) || !Number.isFinite(server)) return;
      localDeadline = receivedAt + (idle - server);
      window.clearTimeout(expiryTimer);
      expiryTimer = window.setTimeout(() => { void check(); },
        Math.min(Math.max(localDeadline - Date.now() + EXPIRY_GRACE_MS, 0), MAX_TIMER_MS));
    };
    // 200 reschedules (another tab may have renewed); 401 is handled by the shared mutator.
    const check = async () => {
      try {
        const session = await sessionApiV1AuthSessionGet();
        if (isCurrent()) schedule(session, Date.now());
      } catch { /* 503 / network: stay quiet; the next request decides. */ }
    };
    const tick = async () => {
      if (renewInFlight || lastInputAt <= lastRenewRequestAt) return;
      lastRenewRequestAt = Date.now();
      renewInFlight = true;
      try {
        const result = await withAuthCookieLock(() => renewApiV1AuthRenewPost());
        if (!isCurrent()) return;
        if (result.status === 'ended') {
          // Forget the copy first so the transition below cannot capture it (A3).
          discardReauthSnapshot('principal_changed');
          useAuthStore.getState().markUnauthenticated(generation);
          return;
        }
        schedule(result.session, Date.now());
      } catch {
        // 503 / network: silent until the next tick with new input; 401 went through the mutator.
      } finally {
        renewInFlight = false;
      }
    };
    // The first input after a long idle renews at once instead of waiting for the next tick, so a
    // card created right after it is not capped by the old idle deadline. tick() dedupes in-flight.
    const stopWatching = watchInput(() => {
      if (Date.now() - lastRenewRequestAt >= RENEW_MIN_INTERVAL_MS) void tick();
    });
    const onVisible = () => {
      if (document.visibilityState === 'visible' && Date.now() >= localDeadline) void check();
    };

    void check();
    const timer = window.setInterval(() => { void tick(); }, TICK_MS);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      live = false;
      window.clearInterval(timer);
      window.clearTimeout(expiryTimer);
      document.removeEventListener('visibilitychange', onVisible);
      stopWatching();
    };
  }, [status, generation]);
}
