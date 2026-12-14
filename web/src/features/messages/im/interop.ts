import { conversationDrafts, openConversation, ensureDirect, useImStore } from '../zulip/imStore';
import type { ImState } from '../zulip/imStore';
import { dmConversation } from '../zulip/narrow';
import type { ConversationKey } from '../zulip/narrow';
import type { OldMessage, OldSourceAnchor, OldTarget } from '../emobile/store';
import { SYSTEM_NOTIFICATIONS_KEY, oldMessageSummary, targetKey, useEMobile } from '../emobile/store';
import { conversationRows, listTime, userName } from './viewModel';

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

export function notificationSources(targets: Record<string, OldTarget>): OldTarget[] {
  return Object.values(targets)
    .filter((target) => target.isNotification === true && target.listed)
    .sort((a, b) => (b.timestamp ?? 0) - (a.timestamp ?? 0) || a.targetId.localeCompare(b.targetId));
}

export function selectSystemNotifications(promoteTargets?: OldTarget[]) {
  useEMobile.setState((state) => {
    if (!promoteTargets?.length || state.status.phase !== 'ready') {
      return { selected: SYSTEM_NOTIFICATIONS_KEY, sourceAnchor: null };
    }
    let targets: Record<string, OldTarget> | undefined;
    for (const item of promoteTargets) {
      if (!item.isNotification) continue;
      const key = targetKey(item);
      const existing = state.targets[key];
      if (!existing?.isNotification || existing.listed) continue;
      targets ??= { ...state.targets };
      targets[key] = { ...existing, listed: true };
    }
    return { selected: SYSTEM_NOTIFICATIONS_KEY, sourceAnchor: null, ...(targets ? { targets } : {}) };
  });
}

export function selectOld(target: OldTarget, userId: number | null, sourceAnchor: OldSourceAnchor | null = null) {
  if (target.isNotification) {
    selectSystemNotifications([target]);
    return;
  }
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

function resolvedOldSummary(target: OldTarget | undefined, latest: OldMessage | undefined): string {
  const hasExplicitSummary = target?.summary !== undefined;
  const targetSummary = target?.summary?.trim() ?? '';
  if (!latest) return targetSummary;
  const latestText = oldMessageSummary(latest);
  const latestTime = latest.timestamp ?? latest.receivedAt;
  const targetTime = target?.timestamp ?? 0;
  if (hasExplicitSummary && targetSummary === '') {
    return latestTime > targetTime ? latestText : '';
  }
  if (latestTime >= targetTime) return latestText;
  return hasExplicitSummary ? targetSummary : latestText;
}

export function workspaceRows(
  state: ImState,
  old: ReturnType<typeof useEMobile.getState>,
  ownAgentBots?: ReadonlySet<number>,
) {
  const rows = conversationRows(state);
  const newRows = rows.map((row) => {
    const legacy = pairedOld(row.key, old.targets, state);
    const legacyKey = legacy && targetKey(legacy);
    const messages = legacyKey ? old.histories[legacyKey]?.messages : undefined;
    const recent = messages?.[messages.length - 1];
    const timestamp = (state.latest[row.key]?.timestamp ?? 0) * 1000;
    const legacyTime = legacy?.timestamp ?? 0;
    const conversation = state.conversations[row.key];
    const directPeer = conversation?.kind === 'dm' && conversation.userIds.length === 1
      ? conversation.userIds[0] : undefined;
    const botUserId = directPeer !== undefined && state.users[directPeer]?.is_bot === true
      ? directPeer : undefined;
    const isOwnBot = botUserId !== undefined && ownAgentBots?.has(botUserId) === true;
    const isPinnedStream = conversation?.kind === 'stream'
      && state.subscriptions[conversation.streamId]?.pin_to_top === true;
    const pinRank = isOwnBot ? 3 : isPinnedStream ? 1 : 0;
    const legacyCleared = legacyTime > timestamp && legacy?.summary === ''
      && (!recent || (recent.timestamp ?? recent.receivedAt) <= legacyTime);
    const legacySummary = resolvedOldSummary(legacy, recent);
    return {
      ...row, origin: 'new' as const, isNotification: false, legacy, botUserId,
      timestamp: Math.max(timestamp, legacyTime),
      order: state.order[row.key] ?? 0,
      pinned: pinRank > 0,
      pinRank,
      time: legacyTime > timestamp ? listTime(legacyTime / 1000) : row.time,
      summary: legacyTime > timestamp && !row.draft && (legacySummary || legacyCleared)
        ? legacySummary
        : row.summary || legacySummary || (isOwnBot ? '个人 AI 助手' : ''),
      unread: row.unread + (legacyKey ? old.unread[legacyKey] ?? 0 : 0),
    };
  });
  if (state.phase === 'ready' && ownAgentBots && ownAgentBots.size > 0) {
    const existingNewKeys = new Set(newRows.map((row) => row.key));
    for (const botId of ownAgentBots) {
      const user = state.users[botId];
      if (!user || !user.is_active || !user.is_bot || botId === state.selfId) continue;
      const conv = dmConversation([botId], state.selfId);
      if (existingNewKeys.has(conv.key)) continue;
      const draft = state.selected === conv.key ? undefined : conversationDrafts(state, conv.key)[0];
      newRows.push({
        key: conv.key,
        title: userName(state, botId),
        time: '',
        summary: draft ? draft.content.replace(/\s+/g, ' ') : '个人 AI 助手',
        unread: 0,
        mentioned: false,
        draft: draft !== undefined,
        muted: false,
        isGroup: false,
        origin: 'new' as const,
        isNotification: false,
        legacy: undefined,
        botUserId: botId,
        timestamp: 0,
        order: 0,
        pinned: true,
        pinRank: 3,
      });
    }
  }
  const newPairs = new Set(newRows.flatMap(({ legacy }) => legacy ? [targetKey(legacy)] : []));
  const legacyRows = Object.values(old.targets)
    .filter((target) => target.listed && !target.isNotification && !newPairs.has(targetKey(target)))
    .map((target) => {
      const key = targetKey(target);
      const messages = old.histories[key]?.messages;
      const latest = messages?.[messages.length - 1];
      return {
        key, origin: 'old' as const, target, title: target.title, timestamp: target.timestamp ?? 0,
        order: 0, pinned: false, pinRank: 0,
        time: target.timestamp ? listTime(target.timestamp / 1000) : '',
        summary: resolvedOldSummary(target, latest),
        unread: old.unread[key] ?? 0, mentioned: false, draft: false, muted: false, isGroup: target.isGroup,
        isNotification: false,
      };
    });
  const sources = notificationSources(old.targets);
  let notificationsRow: {
    key: typeof SYSTEM_NOTIFICATIONS_KEY;
    origin: 'notifications';
    title: string;
    timestamp: number;
    order: number;
    pinned: true;
    pinRank: number;
    time: string;
    summary: string;
    unread: number;
    mentioned: false;
    draft: false;
    muted: false;
    isGroup: false;
    isNotification: true;
  } | null = null;
  if (sources.length > 0) {
    let unread = 0;
    let latestSource: { target: OldTarget; time: number; summary: string } | null = null;
    for (const target of sources) {
      const key = targetKey(target);
      unread += old.unread[key] ?? 0;
      const messages = old.histories[key]?.messages;
      const latest = messages?.[messages.length - 1];
      const latestTime = latest ? (latest.timestamp ?? latest.receivedAt) : 0;
      const targetTime = target.timestamp ?? 0;
      const time = Math.max(targetTime, latestTime);
      const latestText = latest ? latest.card?.title || latest.text || latest.card?.description || '' : '';
      const summary = latest && latestTime >= targetTime
        ? latestText || target.summary || ''
        : target.summary || latestText;
      if (!latestSource
        || time > latestSource.time
        || (time === latestSource.time && (
          (Boolean(summary) && !latestSource.summary)
          || (Boolean(summary) === Boolean(latestSource.summary) && target.targetId.localeCompare(latestSource.target.targetId) < 0)
        ))) {
        latestSource = { target, time, summary };
      }
    }
    const content = latestSource?.summary.trim() ?? '';
    const appTitle = latestSource?.target.title.trim() ?? '';
    const summary = content && appTitle && content !== appTitle && appTitle !== '系统消息' && appTitle !== '应用通知'
      ? `${appTitle}：${content}`
      : content || appTitle;
    const timestamp = latestSource?.time ?? 0;
    notificationsRow = {
      key: SYSTEM_NOTIFICATIONS_KEY,
      origin: 'notifications',
      title: '系统消息',
      timestamp,
      order: 0,
      pinned: true,
      pinRank: 2,
      time: timestamp ? listTime(timestamp / 1000) : '',
      summary,
      unread,
      mentioned: false,
      draft: false,
      muted: false,
      isGroup: false,
      isNotification: true,
    };
  }
  const visible = [...newRows, ...legacyRows, ...(notificationsRow ? [notificationsRow] : [])];
  const mixed = legacyRows.length > 0 || newPairs.size > 0 || notificationsRow !== null;
  visible.sort((a, b) => (
    b.pinRank - a.pinRank
    || (mixed ? b.timestamp - a.timestamp || b.order - a.order : b.order - a.order)
    || a.key.localeCompare(b.key)
  ));
  return visible;
}

export function selectWorkspaceRow(row: ReturnType<typeof workspaceRows>[number]) {
  if (row.origin === 'notifications') selectSystemNotifications();
  else if (row.origin === 'new') {
    if (row.botUserId !== undefined && !useImStore.getState().conversations[row.key]) {
      selectNew(ensureDirect([row.botUserId]));
    } else {
      selectNew(row.key);
    }
  } else {
    const state = useImStore.getState();
    selectOld(row.target, state.offline ? null : pairedUser(row.target, useEMobile.getState().targets, state));
  }
}
