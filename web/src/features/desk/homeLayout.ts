import { create } from 'zustand';
import { persist } from 'zustand/middleware';
import {
  isHomeLayoutSyncBlocked,
  isQuotaExceededError,
  subscribeCloseHomeCustomizing,
} from '../../app/preferencesSyncBridge';

/**
 * 首页的摆法：每一列有哪些卡片、各是什么大小。每个人可以自己增删、排列、改大小。
 *
 * 按登录用户保存在后端（见 `app/userPreferencesSync.ts`）；浏览器本地这份只用于刷新后的首屏，登录后以
 * 服务器为准。存储里出现认不得的卡片、重复的卡片或列数不对时，整份退回默认摆法，不让坏数据把首页弄空。
 */
export type CardSize = 'S' | 'M' | 'L';

export const CARD_SIZES: readonly CardSize[] = ['S', 'M', 'L'];

export const CARD_SIZE_LABELS: Record<CardSize, string> = { S: '小', M: '中', L: '大' };

export const CARD_IDS = [
  'todo',
  'types',
  'tasks',
  'week',
  'oa',
  'done',
  'oa_read',
  'notices',
  'apps',
  'zhyw_custody',
  'zhyw_release',
  'zhyw_key',
  'zhyw_todo',
  'zhyw_search',
  'u8_exec',
  'u8_table',
  'memo',
  'mj_stats',
  'mj_in',
  'mj_search',
  'zhzx_situation',
  'zhzx_custody',
  'erp_production',
  'erp_lines',
  'tj_exam',
] as const;

export type CardId = (typeof CARD_IDS)[number];

export interface CardSlot {
  id: CardId;
  size: CardSize;
}

export type HomeColumns = readonly (readonly CardSlot[])[];

/** 默认摆法：每列凑满 6 个高度单位（大 + 小、中 + 中、中 + 中）。 */
export const DEFAULT_COLUMNS: HomeColumns = [
  [{ id: 'todo', size: 'L' }, { id: 'types', size: 'S' }],
  [{ id: 'tasks', size: 'M' }, { id: 'week', size: 'M' }],
  [{ id: 'oa', size: 'M' }, { id: 'memo', size: 'M' }],
];

export type HomePresetId = 'leader' | 'ward' | 'general' | 'menjin' | 'zhzx' | 'erp';

export interface HomePreset {
  id: HomePresetId;
  label: string;
  columns: HomeColumns;
}

/** 一键岗位预设：仍沿用 3 列存储格式，每列合计 6 个高度单位，兼容服务端偏好同步。 */
export const HOME_PRESETS: readonly HomePreset[] = [
  {
    id: 'leader',
    label: '领导总览',
    columns: [
      [{ id: 'todo', size: 'M' }, { id: 'tasks', size: 'M' }],
      [{ id: 'zhyw_custody', size: 'M' }, { id: 'zhyw_release', size: 'M' }],
      [{ id: 'u8_exec', size: 'M' }, { id: 'oa', size: 'M' }],
    ],
  },
  {
    id: 'ward',
    label: '监区狱政',
    columns: [
      [{ id: 'zhyw_custody', size: 'M' }, { id: 'zhyw_release', size: 'M' }],
      [{ id: 'zhyw_key', size: 'M' }, { id: 'zhyw_search', size: 'M' }],
      [{ id: 'zhyw_todo', size: 'M' }, { id: 'todo', size: 'M' }],
    ],
  },
  {
    id: 'general',
    label: '综合办公',
    columns: [
      [{ id: 'todo', size: 'L' }, { id: 'apps', size: 'S' }],
      [{ id: 'oa', size: 'M' }, { id: 'oa_read', size: 'M' }],
      [{ id: 'notices', size: 'M' }, { id: 'memo', size: 'M' }],
    ],
  },
  {
    id: 'menjin',
    label: '门禁总览',
    columns: [
      [{ id: 'mj_stats', size: 'M' }, { id: 'todo', size: 'M' }],
      [{ id: 'mj_in', size: 'M' }, { id: 'memo', size: 'M' }],
      [{ id: 'mj_search', size: 'M' }, { id: 'oa', size: 'M' }],
    ],
  },
  {
    id: 'zhzx',
    label: '指挥态势',
    columns: [
      [{ id: 'zhzx_situation', size: 'M' }, { id: 'todo', size: 'M' }],
      [{ id: 'zhzx_custody', size: 'M' }, { id: 'mj_stats', size: 'M' }],
      [{ id: 'mj_in', size: 'M' }, { id: 'memo', size: 'M' }],
    ],
  },
  {
    id: 'erp',
    label: '生产经营',
    columns: [
      [{ id: 'erp_production', size: 'M' }, { id: 'todo', size: 'M' }],
      [{ id: 'erp_lines', size: 'M' }, { id: 'u8_exec', size: 'M' }],
      [{ id: 'oa', size: 'M' }, { id: 'memo', size: 'M' }],
    ],
  },
];

function cloneColumns(columns: HomeColumns): CardSlot[][] {
  return columns.map((column) => column.map((slot) => ({ ...slot })));
}

export const HOME_LAYOUT_STORAGE_KEY = 'eternalai-home-layout';

function parseColumns(value: unknown): HomeColumns | null {
  if (!Array.isArray(value) || value.length !== DEFAULT_COLUMNS.length) return null;
  const seen = new Set<string>();
  const columns: CardSlot[][] = [];
  for (const column of value) {
    if (!Array.isArray(column)) return null;
    const slots: CardSlot[] = [];
    for (const slot of column as unknown[]) {
      if (slot === null || typeof slot !== 'object') return null;
      const { id, size } = slot as { id?: unknown; size?: unknown };
      if (!CARD_IDS.includes(id as CardId) || !CARD_SIZES.includes(size as CardSize) || seen.has(id as string)) {
        return null;
      }
      seen.add(id as string);
      slots.push({ id: id as CardId, size: size as CardSize });
    }
    columns.push(slots);
  }
  return columns;
}

function without(columns: HomeColumns, id: CardId): CardSlot[][] {
  return columns.map((column) => column.filter((slot) => slot.id !== id));
}

interface HomeLayoutState {
  columns: HomeColumns;
  /** 正在自定义首页：卡片可以拖动、改大小、移出。这个状态不保存，刷新就回到平时的样子。 */
  customizing: boolean;
  startCustomizing: () => void;
  finishCustomizing: () => void;
  /** 把一张卡片放到某一列的某个位置；卡片原来在别处就挪过来，原来不在首页就加进来。 */
  place: (id: CardId, column: number, index: number, size?: CardSize) => void;
  resize: (id: CardId, size: CardSize) => void;
  remove: (id: CardId) => void;
  applyPreset: (presetId: HomePresetId) => void;
  reset: () => void;
}

function ignoreQuotaError(apply: () => void, committed: () => boolean): void {
  try {
    apply();
  } catch (error) {
    if (!isQuotaExceededError(error) || !committed()) throw error;
  }
}

export const useHomeLayoutStore = create<HomeLayoutState>()(
  persist(
    (set, get) => ({
      columns: DEFAULT_COLUMNS,
      customizing: false,
      startCustomizing: () => {
        if (isHomeLayoutSyncBlocked()) return;
        ignoreQuotaError(() => set({ customizing: true }), () => get().customizing);
      },
      finishCustomizing: () => {
        ignoreQuotaError(() => set({ customizing: false }), () => !get().customizing);
      },
      place: (id, column, index, size) => {
        if (isHomeLayoutSyncBlocked()) return;
        const state = get();
        const current = state.columns.flat().find((slot) => slot.id === id);
        const from = state.columns.findIndex((slots) => slots.some((slot) => slot.id === id));
        const fromIndex = from < 0 ? -1 : state.columns[from]!.findIndex((slot) => slot.id === id);
        const next = without(state.columns, id);
        const target = next[column];
        if (target === undefined) return;
        // 在同一列里往后挪时，抽走自己以后目标位置要前移一格。
        const at = from === column && fromIndex >= 0 && fromIndex < index ? index - 1 : index;
        target.splice(Math.max(0, Math.min(at, target.length)), 0, {
          id,
          size: size ?? current?.size ?? 'M',
        });
        ignoreQuotaError(() => set({ columns: next }), () => get().columns === next);
      },
      resize: (id, size) => {
        if (isHomeLayoutSyncBlocked()) return;
        const state = get();
        const current = state.columns.flat().find((slot) => slot.id === id);
        if (current === undefined || current.size === size) return;
        const next = state.columns.map((column) =>
          column.map((slot) => (slot.id === id ? { ...slot, size } : slot)));
        ignoreQuotaError(() => set({ columns: next }), () => get().columns === next);
      },
      remove: (id) => {
        if (isHomeLayoutSyncBlocked()) return;
        const state = get();
        if (!state.columns.some((column) => column.some((slot) => slot.id === id))) return;
        const next = without(state.columns, id);
        ignoreQuotaError(() => set({ columns: next }), () => get().columns === next);
      },
      applyPreset: (presetId) => {
        if (isHomeLayoutSyncBlocked()) return;
        const preset = HOME_PRESETS.find((item) => item.id === presetId);
        if (preset === undefined) return;
        const next = cloneColumns(preset.columns);
        ignoreQuotaError(() => set({ columns: next }), () => get().columns === next);
      },
      reset: () => {
        if (isHomeLayoutSyncBlocked()) return;
        ignoreQuotaError(
          () => set({ columns: DEFAULT_COLUMNS }),
          () => get().columns === DEFAULT_COLUMNS,
        );
      },
    }),
    {
      name: HOME_LAYOUT_STORAGE_KEY,
      partialize: ({ columns }) => ({ columns }),
      merge: (persisted, current) => ({
        ...current,
        columns: parseColumns((persisted as { columns?: unknown } | null)?.columns) ?? DEFAULT_COLUMNS,
      }),
    },
  ),
);

subscribeCloseHomeCustomizing(() => {
  if (!useHomeLayoutStore.getState().customizing) return;
  try {
    useHomeLayoutStore.setState({ customizing: false });
  } catch (error) {
    // Zustand `persist` writes `columns` to localStorage after updating in-memory state.
    // Once `customizing` is cleared in memory, ignore storage write failures (e.g.
    // QuotaExceededError) so identity switches and sync teardown are never interrupted.
    if (useHomeLayoutStore.getState().customizing) throw error;
  }
});

/** 采用服务器上本人的摆法（`{ columns }`）；没有记录或认不得就是默认摆法。 */
export function adoptHomeLayout(value: unknown): void {
  const columns = value !== null && typeof value === 'object'
    ? parseColumns((value as { columns?: unknown }).columns)
    : null;
  useHomeLayoutStore.setState({ columns: columns ?? DEFAULT_COLUMNS });
}

/** 给外壳的设置菜单用：进入自定义首页；首读尚未成功时返回 false。 */
export function startCustomizingHome(): boolean {
  if (isHomeLayoutSyncBlocked()) return false;
  useHomeLayoutStore.getState().startCustomizing();
  return true;
}
