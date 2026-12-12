import type { AppearanceChoices } from '../stores/appearanceStore';

/**
 * Zero-side-effect coordination between `userPreferencesSync`, `homeLayout`,
 * `appearanceStore`, `identity`, `Desk`, and `AppShell`. Kept out of the persisted stores so
 * `main.tsx` can start sync without eagerly reading `localStorage` before login.
 */
type Listener = () => void;
type AppearanceEditListener = (patch: Partial<AppearanceChoices>) => void;
type IdentityConfirmedListener = (generation: number, scope: string | null) => void;

export type HomeLayoutSyncStatus = 'ready' | 'pending' | 'failed';

export interface PreferencesSyncHandlers {
  flush: () => Promise<boolean>;
  retry: () => Promise<boolean>;
}

let homeLayoutSyncGeneration: number | null = null;
let homeLayoutSyncStatus: HomeLayoutSyncStatus = 'ready';
let activeHandlersGeneration: number | null = null;
let activeHandlers: PreferencesSyncHandlers | null = null;
let confirmedScopeEntry: { generation: number; scope: string | null } | null = null;
let identityRecheckHandler: (() => void) | null = null;

const homeLayoutSyncListeners = new Set<Listener>();
const customizingCloseListeners = new Set<Listener>();
const appearanceEditListeners = new Set<AppearanceEditListener>();
const identityConfirmedListeners = new Set<IdentityConfirmedListener>();

function notify(listeners: ReadonlySet<Listener>): void {
  for (const listener of listeners) listener();
}

export function normalizeRestoreScope(value: string | null | undefined): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null;
}

export function isQuotaExceededError(error: unknown): boolean {
  return (error instanceof DOMException || error instanceof Error)
    && (error.name === 'QuotaExceededError' || error.name === 'NS_ERROR_DOM_QUOTA_REACHED');
}

export function beginHomeLayoutSync(generation: number): void {
  const changed = homeLayoutSyncGeneration !== generation || homeLayoutSyncStatus !== 'pending';
  homeLayoutSyncGeneration = generation;
  homeLayoutSyncStatus = 'pending';
  notify(customizingCloseListeners);
  if (changed) notify(homeLayoutSyncListeners);
}

export function failHomeLayoutSync(generation: number): void {
  if (homeLayoutSyncGeneration !== generation) return;
  homeLayoutSyncStatus = 'failed';
  notify(homeLayoutSyncListeners);
}

export function endHomeLayoutSync(generation: number): void {
  if (homeLayoutSyncGeneration !== generation) return;
  homeLayoutSyncGeneration = null;
  homeLayoutSyncStatus = 'ready';
  notify(homeLayoutSyncListeners);
}

export function getHomeLayoutSyncStatus(): HomeLayoutSyncStatus {
  return homeLayoutSyncStatus;
}

export function isHomeLayoutSyncBlocked(): boolean {
  return homeLayoutSyncStatus !== 'ready';
}

export function subscribeHomeLayoutSync(listener: Listener): () => void {
  homeLayoutSyncListeners.add(listener);
  return () => {
    homeLayoutSyncListeners.delete(listener);
  };
}

export function registerPreferencesSyncHandlers(
  generation: number,
  handlers: PreferencesSyncHandlers,
): void {
  activeHandlersGeneration = generation;
  activeHandlers = handlers;
}

export function unregisterPreferencesSyncHandlers(generation: number): void {
  if (activeHandlersGeneration !== generation) return;
  activeHandlersGeneration = null;
  activeHandlers = null;
}

export function flushUserPreferences(): Promise<boolean> {
  return activeHandlers === null ? Promise.resolve(true) : activeHandlers.flush();
}

export function retryPreferencesSync(): Promise<boolean> {
  return activeHandlers === null ? Promise.resolve(true) : activeHandlers.retry();
}

export function recordConfirmedRestoreScope(generation: number, scope: string | null): void {
  confirmedScopeEntry = { generation, scope };
  for (const listener of identityConfirmedListeners) listener(generation, scope);
}

export function clearConfirmedRestoreScope(): void {
  confirmedScopeEntry = null;
}

export function getConfirmedRestoreScope(
  generation: number,
): { known: true; scope: string | null } | { known: false } {
  return confirmedScopeEntry !== null && confirmedScopeEntry.generation === generation
    ? { known: true, scope: confirmedScopeEntry.scope }
    : { known: false };
}

export function subscribeIdentityConfirmed(listener: IdentityConfirmedListener): () => void {
  identityConfirmedListeners.add(listener);
  return () => {
    identityConfirmedListeners.delete(listener);
  };
}

export function registerIdentityRecheckHandler(handler: () => void): void {
  identityRecheckHandler = handler;
}

export function triggerIdentityRecheck(): void {
  identityRecheckHandler?.();
}

export function requestCloseHomeCustomizing(): void {
  notify(customizingCloseListeners);
}

export function subscribeCloseHomeCustomizing(listener: Listener): () => void {
  customizingCloseListeners.add(listener);
  return () => {
    customizingCloseListeners.delete(listener);
  };
}

export function notifyAppearanceEdit(patch: Partial<AppearanceChoices>): void {
  for (const listener of appearanceEditListeners) listener(patch);
}

export function subscribeAppearanceEdits(listener: AppearanceEditListener): () => void {
  appearanceEditListeners.add(listener);
  return () => {
    appearanceEditListeners.delete(listener);
  };
}
