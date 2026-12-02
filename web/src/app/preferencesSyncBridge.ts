import type { AppearanceChoices } from '../stores/appearanceStore';

/**
 * Zero-side-effect coordination between `userPreferencesSync`, `homeLayout`,
 * `appearanceStore`, and `AppShell`. Kept out of the persisted stores so
 * `main.tsx` can start sync without eagerly reading `localStorage` before login.
 */
type Listener = () => void;
type AppearanceEditListener = (patch: Partial<AppearanceChoices>) => void;

let pendingHomeLayoutGeneration: number | null = null;
const homeLayoutSyncListeners = new Set<Listener>();
const customizingCloseListeners = new Set<Listener>();
const appearanceEditListeners = new Set<AppearanceEditListener>();

function notify(listeners: ReadonlySet<Listener>): void {
  for (const listener of listeners) listener();
}

export function beginHomeLayoutSync(generation: number): void {
  const changed = pendingHomeLayoutGeneration !== generation;
  pendingHomeLayoutGeneration = generation;
  notify(customizingCloseListeners);
  if (changed) notify(homeLayoutSyncListeners);
}

export function endHomeLayoutSync(generation: number): void {
  if (pendingHomeLayoutGeneration !== generation) return;
  pendingHomeLayoutGeneration = null;
  notify(homeLayoutSyncListeners);
}

export function isHomeLayoutSyncPending(): boolean {
  return pendingHomeLayoutGeneration !== null;
}

export function subscribeHomeLayoutSync(listener: Listener): () => void {
  homeLayoutSyncListeners.add(listener);
  return () => {
    homeLayoutSyncListeners.delete(listener);
  };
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
