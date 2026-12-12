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
  registerPreferencesSyncHandlers,
  requestCloseHomeCustomizing,
  subscribeAppearanceEdits,
  unregisterPreferencesSyncHandlers,
} from './preferencesSyncBridge';

/** 连续操作（拖动、连点皮肤）合并成一次保存。 */
const SAVE_DELAY_MS = 600;

/**
 * 两个 store 带浏览器本地缓存，加载时就会读存储；启动入口（`main.tsx`）在首屏前不读任何存储，
 * 所以等到第一次登录才加载它们。应用本身（`App.tsx`）早已静态引入，这里拿到的是同一份模块。
 */
type Stores = [typeof import('../stores/appearanceStore'), typeof import('../features/desk/homeLayout')];
let stores: Promise<Stores> | undefined;
function loadStores(): Promise<Stores> {
  stores ??= Promise.all([import('../stores/appearanceStore'), import('../features/desk/homeLayout')])
    .catch((error: unknown) => {
      stores = undefined;
      throw error;
    });
  return stores;
}

function snapshot([appearance, layout]: Stores): UserPreferencesDocument {
  return {
    appearance: { ...appearance.appearanceChoices(appearance.useAppearanceStore.getState()) },
    home_layout: { columns: layout.useHomeLayoutStore.getState().columns },
  };
}

function normalizeScope(value: string | null | undefined): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null;
}

function isIdentityChangedError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409 && error.code === 'identity_changed';
}

function isQuotaExceededError(error: unknown): boolean {
  return (error instanceof DOMException || error instanceof Error)
    && (error.name === 'QuotaExceededError' || error.name === 'NS_ERROR_DOM_QUOTA_REACHED');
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
 * - 身份一变（退出、换人），这次同步整体作废：定时器清掉，在途请求回来后什么都不做，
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
  let saved = '';
  let owner: string | null = null;
  let inFlight: Promise<boolean> | null = null;
  let again = false;
  let identityAborted = false;

  const current = () => {
    const auth = useAuthStore.getState();
    return live && auth.status === 'authenticated' && auth.generation === generation;
  };

  const runSaveLoop = async (): Promise<boolean> => {
    try {
      while (current() && loaded !== undefined && !identityAborted) {
        again = false;
        clearTimeout(timer);
        timer = undefined;
        const document = snapshot(loaded);
        const body = JSON.stringify(document);
        if (body === saved) {
          return true;
        }
        try {
          if (owner !== null) {
            await putUserPreferences(document, { restoreScope: owner });
          } else {
            const identity = await readMeApiV1MeGet();
            if (!current() || normalizeScope(identity.restore_scope) !== owner) {
              identityAborted = true;
              return false;
            }
            await putUserPreferences(document);
          }
          if (!current()) return false;
          saved = body;
        } catch (error) {
          if (!current()) return false;
          if (isIdentityChangedError(error)) {
            identityAborted = true;
            return false;
          }
          void message.error('外观或首页摆法没能保存，请稍后重试。');
          return false;
        }
        if (!again) {
          return true;
        }
      }
      return false;
    } finally {
      inFlight = null;
    }
  };

  const startFlush = (): Promise<boolean> => {
    if (!current() || loaded === undefined || identityAborted) return Promise.resolve(false);
    if (inFlight !== null) {
      again = true;
      return inFlight;
    }
    inFlight = runSaveLoop();
    return inFlight;
  };

  const schedule = () => {
    if (!current() || identityAborted) return;
    clearTimeout(timer);
    timer = setTimeout(() => {
      timer = undefined;
      void startFlush();
    }, SAVE_DELAY_MS);
  };

  // Lock home-layout edits synchronously while this generation's own server layout is loading
  // so shared browser localStorage cache from an earlier account can never be written back.
  const initialAppearanceEdits: Partial<AppearanceChoices> = {};
  let offInitialAppearance: (() => void) | undefined = subscribeAppearanceEdits((patch) => {
    if (!current()) return;
    Object.assign(initialAppearanceEdits, patch);
  });

  const loadInitial = (): Promise<boolean> => {
    if (!current()) return Promise.resolve(false);
    if (loaded !== undefined) return Promise.resolve(true);
    if (loading !== null) return loading;
    beginHomeLayoutSync(generation);
    const request = Promise.all([loadStores(), readMeApiV1MeGet(), getUserPreferences()])
      .then(([modules, identity, document]) => {
        if (!current()) return false;
        const [appearance, layout] = modules;
        const serverAppearance = appearance.parseAppearance(document.appearance);
        const mergedAppearance = Object.keys(initialAppearanceEdits).length > 0
          ? { ...serverAppearance, ...initialAppearanceEdits }
          : serverAppearance;
        ignoreQuotaError(() => appearance.useAppearanceStore.setState(mergedAppearance));
        ignoreQuotaError(() => layout.adoptHomeLayout(document.home_layout));
        owner = normalizeScope(identity.restore_scope);
        loaded = modules;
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
      })
      .catch(() => {
        if (!current()) return false;
        failHomeLayoutSync(generation);
        void message.warning('外观和首页摆法暂时没能从服务器读取，请稍后重试。');
        return false;
      })
      .finally(() => {
        if (loading === request) loading = null;
      });
    loading = request;
    return request;
  };

  const flushNow = async (): Promise<boolean> => {
    if (!current() || identityAborted) return false;
    if (loaded === undefined) {
      const ready = await loadInitial();
      if (!ready) return false;
    }
    while (current() && loaded !== undefined && !identityAborted) {
      clearTimeout(timer);
      timer = undefined;
      if (inFlight !== null) {
        again = true;
        const ok = await inFlight;
        if (!ok) return false;
        continue;
      }
      if (JSON.stringify(snapshot(loaded)) === saved) return true;
      const ok = await startFlush();
      if (!ok) return false;
    }
    return false;
  };

  const flushOnUnload = () => {
    if (!current() || loaded === undefined || owner === null || identityAborted) return;
    clearTimeout(timer);
    timer = undefined;
    const document = snapshot(loaded);
    const body = JSON.stringify(document);
    if (body === saved) return;
    void putUserPreferences(document, { restoreScope: owner, keepalive: true })
      .then(() => {
        if (current()) saved = body;
      })
      .catch(() => undefined);
  };

  registerPreferencesSyncHandlers(generation, {
    flush: flushNow,
    retry: loadInitial,
  });
  if (typeof window !== 'undefined') {
    window.addEventListener('pagehide', flushOnUnload);
  }
  void loadInitial();

  return () => {
    live = false;
    clearTimeout(timer);
    timer = undefined;
    if (typeof window !== 'undefined') {
      window.removeEventListener('pagehide', flushOnUnload);
    }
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
