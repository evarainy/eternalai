import { create } from 'zustand';
import { persist } from 'zustand/middleware';
import { notifyAppearanceEdit } from '../app/preferencesSyncBridge';
import {
  CLOCK_STYLES,
  DEFAULT_FONT_SIZE,
  DEFAULT_SKIN,
  FONT_SIZES,
  FX_MODES,
  SKINS,
  type ClockStyle,
  type FontSize,
  type FxMode,
  type Skin,
} from '../app/theme';

export const APPEARANCE_STORAGE_KEY = 'eternalai-appearance';

export interface AppearanceChoices {
  skin: Skin;
  size: FontSize;
  clock: ClockStyle;
  /** `null` 表示用户没有选过：按本机有没有显卡加速自动决定（见 `resolveFxMode`）。 */
  fx: FxMode | null;
}

interface AppearanceState extends AppearanceChoices {
  setSkin: (skin: Skin) => void;
  setSize: (size: FontSize) => void;
  setClock: (clock: ClockStyle) => void;
  toggleClock: () => void;
  setFx: (fx: FxMode) => void;
}

const DEFAULTS: AppearanceChoices = {
  skin: DEFAULT_SKIN,
  size: DEFAULT_FONT_SIZE,
  clock: 'digit',
  fx: null,
};

function pick<T extends string>(allowed: readonly T[], value: unknown, fallback: T): T {
  return allowed.includes(value as T) ? (value as T) : fallback;
}

/** 存储里出现未知取值时逐项退回默认，不让坏值把界面弄成没有样式的状态。 */
export function parseAppearance(value: unknown): AppearanceChoices {
  const stored = (value !== null && typeof value === 'object' ? value : {}) as Partial<
    Record<keyof AppearanceChoices, unknown>
  >;
  return {
    skin: pick(SKINS, stored.skin, DEFAULTS.skin),
    size: pick(FONT_SIZES, stored.size, DEFAULTS.size),
    clock: pick(CLOCK_STYLES, stored.clock, DEFAULTS.clock),
    fx: FX_MODES.includes(stored.fx as FxMode) ? (stored.fx as FxMode) : null,
  };
}

/**
 * 外观选择：皮肤、字号、时钟样式、动效。按登录用户保存在后端（见 `app/userPreferencesSync.ts`）；
 * 浏览器本地这份只是「本浏览器上次显示的样子」，用于登录前和刷新后的首屏，登录后以服务器为准。
 */
export const useAppearanceStore = create<AppearanceState>()(
  persist(
    (set, get) => {
      const update = (patch: Partial<AppearanceChoices>) => {
        try {
          set(patch);
        } finally {
          const current = get();
          if (Object.entries(patch).every(
            ([key, value]) => current[key as keyof AppearanceChoices] === value,
          )) {
            notifyAppearanceEdit(patch);
          }
        }
      };
      return {
        ...DEFAULTS,
        setSkin: (skin) => update({ skin }),
        setSize: (size) => update({ size }),
        setClock: (clock) => update({ clock }),
        toggleClock: () => update({ clock: get().clock === 'digit' ? 'dial' : 'digit' }),
        setFx: (fx) => update({ fx }),
      };
    },
    {
      name: APPEARANCE_STORAGE_KEY,
      partialize: ({ skin, size, clock, fx }) => ({ skin, size, clock, fx }),
      merge: (persisted, current) => ({ ...current, ...parseAppearance(persisted) }),
    },
  ),
);

/** 采用服务器上本人的外观；没有记录（`null`）就是默认外观。 */
export function adoptAppearance(value: unknown): void {
  useAppearanceStore.setState(parseAppearance(value));
}

export function appearanceChoices({ skin, size, clock, fx }: AppearanceChoices): AppearanceChoices {
  return { skin, size, clock, fx };
}

let softwareRendering: boolean | undefined;

function releaseWebGLContext(gl: WebGLRenderingContext | null): void {
  if (gl === null) return;
  try {
    gl.getExtension('WEBGL_lose_context')?.loseContext();
  } catch {
    // 部分受限环境不提供释放扩展，忽略即可。
  }
}

/**
 * 本机是否在用软件渲染（没有显卡加速，常见于远程桌面和老电脑）。只探测一次。
 *
 * 做法是建一个 WebGL 上下文并要求「没有重大性能缺陷」：软件光栅下浏览器会拒绝创建。探测不出来
 * （例如 WebGL 被策略关闭）时按「有加速」处理，用户仍可在设置里手动切到精简。
 */
export function isSoftwareRendering(): boolean {
  if (softwareRendering !== undefined) return softwareRendering;
  softwareRendering = false;
  if (typeof WebGLRenderingContext === 'undefined') return softwareRendering;
  let strict: WebGLRenderingContext | null = null;
  let lenient: WebGLRenderingContext | null = null;
  try {
    // 两次探测各用一张新画布：同一张画布拿到过上下文后，参数不同的第二次请求不会重新创建。
    strict = document
      .createElement('canvas')
      .getContext('webgl', { failIfMajorPerformanceCaveat: true });
    lenient = strict ?? document.createElement('canvas').getContext('webgl');
    if (lenient === null) {
      // 两种都建不了说明 WebGL 不可用，不下结论。
      return softwareRendering;
    }
    const info = lenient.getExtension('WEBGL_debug_renderer_info');
    const renderer = info === null ? '' : String(lenient.getParameter(info.UNMASKED_RENDERER_WEBGL));
    // 宽松模式能建、严格模式不能建，或渲染器名字属于软件/虚拟光栅实现，都按软件渲染处理。
    softwareRendering = strict === null
      || /swiftshader|llvmpipe|softpipe|software|basic render driver|warp|vmware|virtualbox/i.test(renderer);
  } catch {
    softwareRendering = false;
  } finally {
    releaseWebGLContext(strict);
    if (lenient !== strict) releaseWebGLContext(lenient);
  }
  return softwareRendering;
}

/** 实际生效的动效档：用户选过就用用户的，没选过按显卡加速情况决定。 */
export function resolveFxMode(fx: FxMode | null): FxMode {
  return fx ?? (isSoftwareRendering() ? 'lite' : 'full');
}

/** 把外观选择与渲染能力写到 `<html>` 上，样式表按这些属性取值。 */
export function applyAppearance(choices: AppearanceChoices): void {
  const root = document.documentElement;
  root.dataset.skin = choices.skin;
  root.dataset.size = choices.size;
  root.dataset.clock = choices.clock;
  root.dataset.fx = resolveFxMode(choices.fx);
  root.dataset.gpu = isSoftwareRendering() ? 'soft' : 'hw';
}
