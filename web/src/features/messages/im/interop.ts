import { openConversation, ensureDirect } from '../zulip/imStore';
import type { ImState, MessageWindow } from '../zulip/imStore';
import type { ConversationKey } from '../zulip/narrow';
import type { Channel, OldTarget } from '../emobile/store';
import { targetKey, useEMobile } from '../emobile/store';

export interface Channels {
  old: OldTarget;
  newKey: ConversationKey | null;
}

export function pairedUser(target: OldTarget, targets: Record<string, OldTarget>, state: ImState): number | null {
  const id = target.zulipUserId;
  if (target.isGroup || id === undefined || id === state.selfId || !state.users[id]?.is_active || state.users[id]?.is_bot) return null;
  return Object.values(targets).filter((item) => !item.isGroup && item.zulipUserId === id).length === 1 ? id : null;
}

export function pairedOld(key: ConversationKey | null, targets: Record<string, OldTarget>, state: ImState) {
  if (!key) return undefined;
  const conversation = state.conversations[key];
  if (conversation?.kind !== 'dm' || conversation.userIds.length !== 1) return undefined;
  return Object.values(targets).find((target) => pairedUser(target, targets, state) === conversation.userIds[0]);
}

export function selectNew(key: ConversationKey) {
  useEMobile.setState({ selected: null });
  openConversation(key);
}

export function selectOld(target: OldTarget, userId: number | null) {
  if (userId !== null) selectNew(ensureDirect([userId]));
  else {
    const selected = targetKey(target);
    useEMobile.setState((state) => ({
      selected, targets: { ...state.targets, [selected]: { ...state.targets[selected] ?? target, listed: true } },
    }));
  }
}

export function channelFor(
  oldKey: string, old: ReturnType<typeof useEMobile.getState>, state: ImState,
  window: MessageWindow | undefined, dual: boolean,
): Channel | null {
  if (!dual) return 'old';
  const page = old.histories[oldKey];
  if (old.status.phase !== 'ready' || state.phase !== 'ready' || state.offline
    || !page?.loaded || page.failed || page.loading || !window?.foundNewest || window.status !== 'ready') return null;

  const a = window.messages;
  const b = page.messages.filter((message) => !message.pending);
  if (a.length === 0 && window.foundOldest && b.length === 0 && page.emptyConfirmed) return 'old';
  if (b.some((message) => message.timestamp === null)) return null;
  const newIncoming = [...a].reverse().find((message) => message.sender_id !== state.selfId);
  const oldIncoming = [...b].reverse().find((message) => !message.outgoing);
  const newTime = newIncoming ? newIncoming.timestamp * 1000 : null;
  const oldTime = oldIncoming?.timestamp ?? null;
  const newStart = window.foundOldest ? 0 : (a[0]?.timestamp ?? Infinity) * 1000;
  const oldStart = page.emptyConfirmed ? 0 : page.coversFrom;
  if (newTime !== null || oldTime !== null) {
    const newest = Math.max(newTime ?? -1, oldTime ?? -1);
    if (oldStart === null || newStart > newest || oldStart > newest || newTime === oldTime) return null;
    return newest === newTime ? 'new' : 'old';
  }
  if (newStart !== 0 || oldStart !== 0) return null;
  const lastNew = a[a.length - 1]?.timestamp;
  const lastOld = b[b.length - 1]?.timestamp;
  if (lastNew === undefined && lastOld != null) return 'old';
  if (lastNew !== undefined && lastOld == null) return 'new';
  if (lastNew !== undefined && lastOld != null && lastNew * 1000 !== lastOld) {
    return lastNew * 1000 > lastOld ? 'new' : 'old';
  }
  return null;
}
