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
  if (!page?.loaded || !window?.foundNewest || window.status !== 'ready') return null;
  const newMessages = window.messages;
  const oldMessages = page.messages.filter((message) => !message.pending);
  const newIncoming = [...newMessages].reverse().find((message) => message.sender_id !== state.selfId);
  const oldIncoming = [...oldMessages].reverse().find((message) => !message.outgoing);
  const latestNew = newIncoming ?? (oldIncoming ? undefined : newMessages.at(-1));
  const latestOld = oldIncoming ?? (newIncoming ? undefined : oldMessages.at(-1));
  if (latestNew && latestOld) {
    const oldTime = latestOld.timestamp ?? (latestOld.live ? latestOld.receivedAt : null);
    if (oldTime === null || latestNew.timestamp * 1000 === oldTime) return null;
    return latestNew.timestamp * 1000 > oldTime ? 'new' : 'old';
  }
  if (latestNew) return 'new';
  if (latestOld) return 'old';
  return page.emptyConfirmed && window.foundOldest ? 'old' : null;
}
