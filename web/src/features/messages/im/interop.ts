import { openConversation, ensureDirect, useImStore } from '../zulip/imStore';
import type { ImState } from '../zulip/imStore';
import type { ConversationKey } from '../zulip/narrow';
import type { OldSourceAnchor, OldTarget } from '../emobile/store';
import { targetKey, useEMobile } from '../emobile/store';
import { conversationRows, listTime } from './viewModel';

export interface Channels {
  old: OldTarget;
  newKey: ConversationKey | null;
}

export function pairedUser(target: OldTarget, targets: Record<string, OldTarget>, state: ImState): number | null {
  const id = target.zulipUserId;
  if (target.isGroup || target.isNotification || id === undefined || id === state.selfId || !state.users[id]?.is_active || state.users[id]?.is_bot) return null;
  return Object.values(targets).filter((item) => !item.isGroup && !item.isNotification && item.zulipUserId === id).length === 1 ? id : null;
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

export function selectOld(target: OldTarget, userId: number | null, sourceAnchor: OldSourceAnchor | null = null) {
  if (userId !== null) {
    selectNew(ensureDirect([userId]));
    if (sourceAnchor) useEMobile.setState({ sourceAnchor });
  } else {
    const selected = targetKey(target);
    useEMobile.setState((state) => ({
      selected, sourceAnchor, targets: { ...state.targets, [selected]: { ...state.targets[selected] ?? target, listed: true } },
    }));
  }
}

export function workspaceRows(state: ImState, old: ReturnType<typeof useEMobile.getState>) {
  const rows = conversationRows(state);
  const newRows = rows.map((row) => {
    const legacy = pairedOld(row.key, old.targets, state);
    const legacyKey = legacy && targetKey(legacy);
    const messages = legacyKey ? old.histories[legacyKey]?.messages : undefined;
    const recent = messages?.[messages.length - 1];
    const timestamp = (state.latest[row.key]?.timestamp ?? 0) * 1000;
    const legacyTime = legacy?.timestamp ?? 0;
    const conversation = state.conversations[row.key];
    return {
      ...row, origin: 'new' as const, isNotification: false, legacy, timestamp: Math.max(timestamp, legacyTime),
      pinned: conversation?.kind === 'stream' && state.subscriptions[conversation.streamId]?.pin_to_top === true,
      time: legacyTime > timestamp ? listTime(legacyTime / 1000) : row.time,
      summary: legacyTime > timestamp && !row.draft && recent ? recent.text ?? '[消息]' : row.summary,
      unread: row.unread + (legacyKey ? old.unread[legacyKey] ?? 0 : 0),
    };
  });
  const newPairs = new Set(newRows.flatMap(({ legacy }) => legacy ? [targetKey(legacy)] : []));
  const legacyRows = Object.values(old.targets).filter((target) => target.listed && !newPairs.has(targetKey(target))).map((target) => {
    const key = targetKey(target);
    const messages = old.histories[key]?.messages;
    const latest = messages?.[messages.length - 1];
    const snapshotSummary = target.isNotification && target.summary
      && (!latest || (target.timestamp ?? 0) > (latest.timestamp ?? latest.receivedAt)) ? target.summary : '';
    return {
      key, origin: 'old' as const, target, title: target.title, timestamp: target.timestamp ?? 0, pinned: false,
      time: target.timestamp ? listTime(target.timestamp / 1000) : '',
      summary: snapshotSummary || (latest ? latest.card?.title ?? latest.text ?? '[消息]' : ''),
      unread: old.unread[key] ?? 0, mentioned: false, draft: false, muted: false, isGroup: target.isGroup,
      isNotification: target.isNotification === true,
    };
  });
  const visible = [...newRows, ...legacyRows];
  if (legacyRows.length || newPairs.size) visible.sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.timestamp - a.timestamp);
  return visible;
}

export function selectWorkspaceRow(row: ReturnType<typeof workspaceRows>[number]) {
  if (row.origin === 'new') selectNew(row.key);
  else {
    const state = useImStore.getState();
    selectOld(row.target, state.offline ? null : pairedUser(row.target, useEMobile.getState().targets, state));
  }
}
