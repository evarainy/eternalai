import message from 'antd/es/message';
import { ApiError } from '../api/mutator';
import { getUserPreferences, putUserPreferences } from '../api/userPreferences';
import type { UserPreferencesDocument } from '../api/userPreferences';
import { readMeApiV1MeGet } from '../generated/me/me';
import type { AppearanceChoices } from '../stores/appearanceStore';
import { useAuthStore } from '../stores/authStore';
import {
  beginHomeLayoutSync,
  endHomeLayoutSync,
  failHomeLayoutSync,
  getConfirmedRestoreScope,
  isQuotaExceededError,
  normalizeRestoreScope,
  registerPreferencesSyncHandlers,
  requestCloseHomeCustomizing,
  subscribeAppearanceEdits,
  subscribeIdentityConfirmed,
  triggerIdentityRecheck,
  unregisterPreferencesSyncHandlers,
} from './preferencesSyncBridge';

/** 连续操作（拖动、连点皮肤）合并成一次保存。 */
const SAVE_DELAY_MS = 600;

/**
 * 两个 store 带浏览器本地缓存，加载时就会读存储；启动入口（`main.tsx`）在首屏前不读任何存储，
 * 所以等到第一次登录才加载它们。应用本身（`App.tsx`）早已静态引入，这里拿到的是同一份模块。
 */
type SyncDependencies = [
  typeof import('../stores/appearanceStore'),
  typeof import('../features/desk/homeLayout'),
  typeof import('./sessionKeepalive'),
];
type Stores = [SyncDependencies[0], SyncDependencies[1]];

let deps: Promise<SyncDependencies> | undefined;
function loadDependencies(): Promise<SyncDependencies> {
  deps ??= Promise.all([
    import('../stores/appearanceStore'),
    import('../features/desk/homeLayout'),
    import('./sessionKeepalive'),
  ]).catch((error: unknown) => {
    deps = undefined;
    throw error;
  });
  return deps;
}

function snapshot([appearance, layout]: Stores): UserPreferencesDocument {
  return {
    appearance: { ...appearance.appearanceChoices(appearance.useAppearanceStore.getState()) },
    home_layout: { columns: layout.useHomeLayoutStore.getState().columns },
  };
}

function isIdentityChangedError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409 && error.code === 'identity_changed';
}

function ignoreQuotaError(apply: () => void): void {
  try {
    apply();
  } catch (error) {
    if (!isQuotaExceededError(error)) throw error;
  }
}

/**
 * 一次登录身份（一个 `generation`）的同步：先读服务器上本人的设置并采用，之后把修改整份存回去。
 *
 * - 读成功前不保存、也不解锁首页编辑：读不到就不写，免得本浏览器的缓存覆盖服务器上的真实设置，
 *   也避免进入无法落库的假编辑态；首读失败时保留状态并支持用户触发重试。
 * - 同时最多一个保存请求；在途期间的新修改等它回来后再比较、再发，保证最后落库的是最后的选择。
 * - 身份一变（退出、换人），这次同步整体作废：定时器清掉，在途请求取消并忽略结果，
 *   上一个人没存完的修改不会写进下一个人的记录。
 * - cookie 是整个浏览器共用的：有服务端签发的 `restore_scope` 时，保存单请求携带
 *   `X-EternalAI-Restore-Scope` 由后端原子校验（零 OA 往返，不一致返回 409 `identity_changed`
 *   且绝不写库）；未启用 `restore_scope` 时回退为保存前查一次 `GET /api/v1/me` 复核。
 */
function startSession(generation: number): () => void {
  let live = true;
  let loaded: Stores | undefined;
  let loading: Promise<boolean> | null = null;
  let unsubscribeStores: (() => void) | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let saved: string | null = null;
  let owner: string | null = null;
  let inFlight: Promise<boolean> | null = null;
  let activePut: { controller: AbortController; body: string; unloaded: boolean } | null = null;
  let again = false;
  let identityPaused = false;

  const current = () => {
    const auth = useAuthStore.getState();
    return live && auth.status === 'authenticated' && auth.generation === generation;
  };

  // Lock home-layout edits synchronously while this generation's own server layout is loading
  // so shared browser localStorage cache from an earlier account can never be written back.
  const initialAppearanceEdits: Partial<AppearanceChoices> = {};
  const clearInitialAppearanceEdits = () => {
    for (const key of Object.keys(initialAppearanceEdits)) {
      delete initialAppearanceEdits[key as keyof AppearanceChoices];
    }
  };
  let offInitialAppearance: (() => void) | undefined = subscribeAppearanceEdits((patch) => {
    if (!current() || identityPaused || !getConfirmedRestoreScope(generation).known) return;
    Object.assign(initialAppearanceEdits, patch);
  });

  const handleIdentityMismatch = () => {
    identityPaused = true;
    saved = null;
    clearTimeout(timer);
    timer = undefined;
    clearInitialAppearanceEdits();
    void message.warning('当前登录账号可能已变更，正在重新核对身份…');
    triggerIdentityRecheck();
  };

  const runSaveLoop = async (): Promise<boolean> => {
    while (current() && loaded !== undefined && !identityPaused) {
      again = false;
      clearTimeout(timer);
      timer = undefined;
      const document = snapshot(loaded);
      const body = JSON.stringify(document);
      if (body === saved) {
        return true;
      }
      const put = { controller: new AbortController(), body, unloaded: false };
      activePut = put;
      let putSent = false;
      try {
        if (owner !== null) {
          putSent = true;
          await putUserPreferences(document, { restoreScope: owner, signal: put.controller.signal });
        } else {
          const identity = await readMeApiV1MeGet();
          if (!current()) return false;
          if (normalizeRestoreScope(identity.restore_scope) !== owner) {
            handleIdentityMismatch();
            return false;
          }
          putSent = true;
          await putUserPreferences(document, { signal: put.controller.signal });
        }
        if (!current()) return false;
        saved = body;
      } catch (error) {
        if (!current() || put.unloaded) return false;
        if (isIdentityChangedError(error)) {
          handleIdentityMismatch();
          return false;
        }
        if (putSent) saved = null;
        void message.error('外观或首页摆法没能保存，请稍后重试。');
        return false;
      } finally {
        if (activePut === put) activePut = null;
      }
      if (!again) {
        return true;
      }
    }
    return false;
  };

  const ensureFlush = (): Promise<boolean> => {
    if (!current() || loaded === undefined || identityPaused) return Promise.resolve(false);
    if (inFlight !== null) {
      again = true;
      return inFlight;
    }
    clearTimeout(timer);
    timer = undefined;
    if (JSON.stringify(snapshot(loaded)) === saved) return Promise.resolve(true);
    const task = runSaveLoop().finally(() => {
      if (inFlight === task) inFlight = null;
    });
    inFlight = task;
    return task;
  };

  const schedule = () => {
    if (!current() || identityPaused) return;
    clearTimeout(timer);
    timer = setTimeout(() => {
      timer = undefined;
      void ensureFlush();
    }, SAVE_DELAY_MS);
  };

  const offIdentityConfirmed = subscribeIdentityConfirmed((confirmedGeneration, confirmedScope) => {
    if (!current() || confirmedGeneration !== generation) return;
    if (loaded === undefined) {
      identityPaused = false;
      if (loading === null) void loadInitial();
      return;
    }
    if (identityPaused && owner !== null && confirmedScope === owner) {
      identityPaused = false;
      if (JSON.stringify(snapshot(loaded)) !== saved) {
        schedule();
      }
    }
  });

  const loadInitial = (userInitiated = false): Promise<boolean> => {
    if (!current()) return Promise.resolve(false);
    if (loaded !== undefined) return Promise.resolve(true);
    if (loading !== null) return loading;
    beginHomeLayoutSync(generation);
    loading = (async () => {
      try {
        const [appearance, layout, session] = await loadDependencies();
        if (!current()) return false;
        if (!getConfirmedRestoreScope(generation).known) {
          clearInitialAppearanceEdits();
          failHomeLayoutSync(generation);
          if (userInitiated) {
            void message.warning('正在重新核对登录身份，请稍后再试。');
            triggerIdentityRecheck();
          }
          return false;
        }
        const [identity, document] = await session.withAuthCookieLock(
          () => Promise.all([readMeApiV1MeGet(), getUserPreferences()]),
          'shared',
        );
        if (!current()) return false;
        const fetchedScope = normalizeRestoreScope(identity.restore_scope);
        const confirmed = getConfirmedRestoreScope(generation);
        if (!confirmed.known || fetchedScope !== confirmed.scope) {
          failHomeLayoutSync(generation);
          handleIdentityMismatch();
          return false;
        }
        const serverAppearance = appearance.parseAppearance(document.appearance);
        const mergedAppearance = { ...serverAppearance, ...initialAppearanceEdits };
        ignoreQuotaError(() => appearance.useAppearanceStore.setState(mergedAppearance));
        ignoreQuotaError(() => layout.adoptHomeLayout(document.home_layout));
        const modules: Stores = [appearance, layout];
        owner = fetchedScope;
        loaded = modules;
        identityPaused = false;
        offInitialAppearance?.();
        offInitialAppearance = undefined;
        endHomeLayoutSync(generation);
        saved = JSON.stringify({
          appearance: { ...appearance.appearanceChoices(serverAppearance) },
          home_layout: { columns: layout.useHomeLayoutStore.getState().columns },
        });
        const { appearanceChoices } = appearance;
        const offAppearance = appearance.useAppearanceStore.subscribe((state, previous) => {
          if (JSON.stringify(appearanceChoices(state)) !== JSON.stringify(appearanceChoices(previous))) {
            schedule();
          }
        });
        const offLayout = layout.useHomeLayoutStore.subscribe((state, previous) => {
          if (state.columns !== previous.columns) schedule();
        });
        unsubscribeStores = () => {
          offAppearance();
          offLayout();
        };
        if (JSON.stringify(snapshot(modules)) !== saved) schedule();
        return true;
      } catch {
        if (!current()) return false;
        failHomeLayoutSync(generation);
        void message.warning('外观和首页摆法暂时没能从服务器读取，请稍后重试。');
        return false;
      }
    })().finally(() => {
      loading = null;
    });
    return loading;
  };

  const flushNow = async (): Promise<boolean> => {
    if (!current() || identityPaused) return false;
    if (loaded === undefined) {
      const ready = await loadInitial(true);
      if (!ready) return false;
    }
    while (current() && loaded !== undefined && !identityPaused) {
      clearTimeout(timer);
      timer = undefined;
      if (inFlight === null && JSON.stringify(snapshot(loaded)) === saved) return true;
      const ok = await ensureFlush();
      if (!ok) return false;
    }
    return false;
  };

  const guardUnload = (event: BeforeUnloadEvent) => {
    if (!current() || loaded === undefined || identityPaused || activePut === null) return;
    if (activePut.body === JSON.stringify(snapshot(loaded))) return;
    again = true;
    clearTimeout(timer);
    timer = undefined;
    event.preventDefault();
    event.returnValue = '';
  };

  const flushOnUnload = () => {
    if (!current() || loaded === undefined || owner === null || identityPaused) return;
    clearTimeout(timer);
    timer = undefined;
    const document = snapshot(loaded);
    const body = JSON.stringify(document);
    if (activePut !== null) {
      if (activePut.body !== body) return;
      activePut.unloaded = true;
      activePut.controller.abort();
    } else if (body === saved) {
      return;
    }
    saved = null;
    void putUserPreferences(document, { restoreScope: owner, keepalive: true })
      .then(() => {
        if (current() && loaded !== undefined && JSON.stringify(snapshot(loaded)) === body) {
          saved = body;
        }
      })
      .catch(() => undefined);
  };

  registerPreferencesSyncHandlers(generation, {
    flush: flushNow,
    retry: () => loadInitial(true),
  });
  if (typeof window !== 'undefined') {
    window.addEventListener('beforeunload', guardUnload);
    window.addEventListener('pagehide', flushOnUnload);
  }
  void loadInitial();

  return () => {
    live = false;
    clearTimeout(timer);
    timer = undefined;
    activePut?.controller.abort();
    if (typeof window !== 'undefined') {
      window.removeEventListener('beforeunload', guardUnload);
      window.removeEventListener('pagehide', flushOnUnload);
    }
    offIdentityConfirmed();
    offInitialAppearance?.();
    offInitialAppearance = undefined;
    unsubscribeStores?.();
    unsubscribeStores = undefined;
    unregisterPreferencesSyncHandlers(generation);
    endHomeLayoutSync(generation);
    requestCloseHomeCustomizing();
  };
}

/** 应用启动时调用一次：跟着登录身份走，每换一次身份重新读一次本人的设置。 */
export function startUserPreferencesSync(): void {
  let stop: (() => void) | undefined;
  let active: number | undefined;
  const follow = () => {
    const { status, generation } = useAuthStore.getState();
    const next = status === 'authenticated' ? generation : undefined;
    if (next === active) return;
    const stopPrevious = stop;
    stop = undefined;
    active = next;
    stopPrevious?.();
    if (next !== undefined) stop = startSession(next);
  };
  follow();
  useAuthStore.subscribe(follow);
}
