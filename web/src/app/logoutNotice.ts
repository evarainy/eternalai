import { useSyncExternalStore } from 'react';

export const IM_LOGOUT_UNCONFIRMED_NOTICE = '工作台已退出，IM 退出未确认';

let logoutNotice: string | null = null;
const logoutNoticeListeners = new Set<() => void>();

export function setLogoutNotice(next: string | null): void {
  if (logoutNotice === next) return;
  logoutNotice = next;
  for (const listener of logoutNoticeListeners) listener();
}

export function clearLogoutNotice(): void {
  setLogoutNotice(null);
}

export function useLogoutNotice(): string | null {
  return useSyncExternalStore(
    (listener) => {
      logoutNoticeListeners.add(listener);
      return () => { logoutNoticeListeners.delete(listener); };
    },
    () => logoutNotice,
    () => null,
  );
}
