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
  oldKey: string, old: ReturnType<typeof useEMobile.getState>, state: ImState, window: MessageWindow | undefined,
): Channel | null {
  const page = old.histories[oldKey];
  if (old.status.phase !== 'ready' || state.phase !== 'ready' || state.offline
    || !page?.loaded || page.failed || page.loading || !window?.foundNewest || window.status !== 'ready') return null;
  const newMessages = window.messages;
  const oldMessages = page.messages.filter((message) => !message.pending);
  const newIncoming = [...newMessages].reverse().find((message) => message.sender_id !== state.selfId);
  const oldIncoming = [...oldMessages].reverse().find((message) => !message.outgoing);
  const newTime = newIncoming ? newIncoming.timestamp * 1000 : null;
  const oldTime = oldIncoming ? oldIncoming.timestamp ?? (oldIncoming.live ? oldIncoming.receivedAt : null) : null;
  if (oldIncoming && oldTime === null) return null;
  if (newTime !== null && oldTime !== null) {
    if (newTime === oldTime) return null;
    return newTime > oldTime ? 'new' : 'old';
  }
  const newStart = window.foundOldest ? 0 : (newMessages[0]?.timestamp ?? Infinity) * 1000;
  const oldStart = page.emptyConfirmed ? 0 : page.coversFrom;
  if (newTime !== null) return oldStart !== null && oldStart <= newTime ? 'new' : null;
  if (oldTime !== null) return newStart <= oldTime ? 'old' : null;
  if (newStart !== 0 || oldStart !== 0) return null;
  const lastNew = newMessages.at(-1);
  const lastOld = oldMessages.at(-1);
  if (!lastOld) return lastNew ? 'new' : 'old';
  const lastOldTime = lastOld.timestamp ?? (lastOld.live ? lastOld.receivedAt : null);
  if (!lastNew) return 'old';
  if (lastOldTime === null || lastNew.timestamp * 1000 === lastOldTime) return null;
  return lastNew.timestamp * 1000 > lastOldTime ? 'new' : 'old';
}
