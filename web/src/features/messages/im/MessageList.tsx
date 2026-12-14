import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Icon } from '../../../shared/ui/Icon';
import { useAuthStore } from '../../../stores/authStore';
import { listPersonalAgentRecords, personalAgentError } from '../personalAgentApi';
import type { AgentRecord, PersonalAgent } from '../personalAgentApi';
import { clearAnchor, loadOlderMessages, markVisibleRead, openConversation, retryConversation, returnToLatest } from '../zulip/imStore';
import type { ImState, MessageWindow } from '../zulip/imStore';
import type { ConversationKey } from '../zulip/narrow';
import type { ZulipMessage } from '../zulip/types';
import { loadOldHistory, markOldIncomingRead, targetKey, useEMobile } from '../emobile/store';
import type { OldMessage, OldTarget } from '../emobile/store';
import { AgentRecordMessage } from './AgentRecordMessage';
import { agentRecordTimestampMs, matchOwnerSyncNotices } from './agentRecordTimeline';
import { MessageItem } from './MessageItem';
import { needsSeparator, separatorTime, streamTopicNames } from './viewModel';
import styles from './ChatPane.module.css';

const AGENT_RECORDS_PAGE_LIMIT = 50;

interface AgentRecordsCursor {
  before_received_at: string;
  before_inbox_id: string;
}

interface AgentRecordsState {
  agentId: string | null;
  records: AgentRecord[];
  nextCursor: AgentRecordsCursor | null;
  initialized: boolean;
  loading: boolean;
  loadingMore: boolean;
  initialError: string | null;
  refreshError: string | null;
  olderError: string | null;
  loadedOlderPages: boolean;
}

const EMPTY_AGENT_RECORDS: AgentRecordsState = {
  agentId: null,
  records: [],
  nextCursor: null,
  initialized: false,
  loading: false,
  loadingMore: false,
  initialError: null,
  refreshError: null,
  olderError: null,
  loadedOlderPages: false,
};

function pageTailCursor(page: { records: AgentRecord[]; has_more: boolean }): AgentRecordsCursor | null {
  if (!page.has_more || page.records.length === 0) return null;
  const tail = page.records[page.records.length - 1]!;
  return { before_received_at: tail.received_at, before_inbox_id: tail.inbox_id };
}

function mergeAgentRecords(existing: AgentRecord[], incoming: AgentRecord[]): AgentRecord[] {
  const byId = new Map<string, AgentRecord>();
  for (const item of existing) byId.set(item.inbox_id, item);
  for (const item of incoming) byId.set(item.inbox_id, item);
  return [...byId.values()].sort(
    (a, b) => (agentRecordTimestampMs(b) - agentRecordTimestampMs(a))
      || b.received_at.localeCompare(a.received_at)
      || b.inbox_id.localeCompare(a.inbox_id),
  );
}

/** 每个会话离开时的滚动位置，只放内存（FE_PLAN §5.2「本机持久化」）。 */
const positions = new Map<string, number>();
useEMobile.subscribe((state, previous) => {
  if (state.clearEpoch !== previous.clearEpoch) {
    for (const key of positions.keys()) if (key.startsWith('old:')) positions.delete(key);
  }
});

const BOTTOM_SLACK = 80;

const MENTION_FLAGS = ['mentioned', 'stream_wildcard_mentioned', 'topic_wildcard_mentioned', 'wildcard_mentioned'];

type OldUnreadEnd = { key: string } | { time: number };
type OldUnreadJump = {
  scope: string;
  count: number;
  end: OldUnreadEnd | null;
  phase: 'ready' | 'seeking' | 'missing' | 'failed' | 'shown';
  messageKey?: string;
};

function firstOldUnread(items: OldMessage[], end: OldUnreadEnd, count: number): { key: string } | 'earlier' | 'missing' {
  let index: number;
  if ('key' in end) {
    index = items.findIndex((item) => item.key === end.key || item.mergedKeys.includes(end.key));
  } else {
    const confirmed = items.filter((item) => !item.pending);
    const matches = confirmed.filter((item) => item.timestamp === end.time);
    if (matches.length !== 1) {
      const newer = confirmed.length > 0 && confirmed.every((item) => item.timestamp !== null && item.timestamp > end.time);
      return newer ? 'earlier' : 'missing';
    }
    index = items.indexOf(matches[0]!);
  }
  for (; index >= 0; index -= 1) {
    const item = items[index]!;
    if (item.outgoing) continue;
    if ('time' in end && item.timestamp === null) return 'missing';
    count -= 1;
    if (count === 0) return { key: item.key };
  }
  return 'earlier';
}

/** 页面在前台：标签页可见且窗口有焦点（FE_PLAN §5.2 自动标读的前提）。 */
function foreground(): boolean {
  return document.visibilityState === 'visible' && document.hasFocus();
}

/**
 * 消息记录：独立滚动。打开会话时按 FE_PLAN §2.1 的优先级定位——明确锚点 > 记住的位置 > 最新；
 * 只有点「回到最新」或「N 条新消息」才主动滚到底，贴底时新消息跟随。翻看历史时显示「N 条新消息 ↓」，
 * 视口外（上方或下方）有未读 @ 时显示「有人@你」。消息进入可见区域且页面在前台时批量标为已读。
 */
export function MessageList({ conversationKey, state, messageWindow, old, ownAgent = null, ownAvatarPath }: {
  conversationKey: ConversationKey | null;
  state: ImState;
  messageWindow: MessageWindow | undefined;
  old?: OldTarget;
  ownAgent?: PersonalAgent | null;
  ownAvatarPath?: string | null;
}) {
  const authGeneration = useAuthStore((auth) => auth.generation);
  const authStatus = useAuthStore((auth) => auth.status);
  const oldKey = old ? targetKey(old) : '';
  const oldPage = useEMobile((legacy) => legacy.histories[oldKey]);
  const oldReady = useEMobile((legacy) => legacy.status.phase === 'ready');
  const generation = useEMobile((legacy) => legacy.status.generation);
  const connection = useEMobile((legacy) => legacy.status.connection);
  const bindingEpoch = useEMobile((legacy) => legacy.status.bindingEpoch);
  const oldAnchor = useEMobile((legacy) => legacy.sourceAnchor?.targetKey === oldKey ? legacy.sourceAnchor : null);
  const trackOldIncoming = Boolean(old && !old.isGroup && !old.isNotification && !old.unresolved && oldReady && generation);
  const viewKey = conversationKey ?? (old ? `old:${oldKey}` : '');
  const unreadScope = oldKey && generation ? JSON.stringify([viewKey, oldKey, generation]) : null;
  const scroller = useRef<HTMLDivElement>(null);
  const track = useRef<HTMLDivElement>(null);
  const nearBottom = useRef(true);
  const placedKey = useRef<string | null>(null);
  const unreadInitKey = useRef<string | null>(null);
  const zulipHydratedKey = useRef<string | null>(null);
  const seenLastId = useRef<number | undefined>(undefined);
  const lastOld = useRef<OldMessage | undefined>(undefined);
  const lastAgentRecordId = useRef<string | undefined>(undefined);
  const agentEpochRef = useRef(0);
  const agentRefreshSeqRef = useRef(0);
  const agentOlderInFlightRef = useRef(false);
  const latestBotMsgIdRef = useRef(0);
  const syncedBotMsgIdRef = useRef(0);
  const attemptedBotMsgIdRef = useRef(0);
  const [agentState, setAgentState] = useState<AgentRecordsState>(EMPTY_AGENT_RECORDS);
  const agentCursorRef = useRef<AgentRecordsCursor | null>(null);
  agentCursorRef.current = agentState.nextCursor;

  useEffect(() => () => {
    agentEpochRef.current += 1;
  }, []);

  const fetchAgentPage = useCallback(async (
    agentId: string,
    mode: 'initial' | 'refresh' | 'older',
    expectedEpoch: number,
    expectedAuthGeneration: number,
  ) => {
    const isStillCurrent = () =>
      agentEpochRef.current === expectedEpoch
      && useAuthStore.getState().generation === expectedAuthGeneration
      && useAuthStore.getState().status === 'authenticated';

    if (!isStillCurrent()) return;

    if (mode === 'older') {
      if (agentOlderInFlightRef.current) return;
      const cursor = agentCursorRef.current;
      if (!cursor) return;
      agentOlderInFlightRef.current = true;
      setAgentState((prev) => ({ ...prev, loadingMore: true, olderError: null }));
      try {
        const page = await listPersonalAgentRecords(agentId, {
          exclude_owner_self: true,
          limit: AGENT_RECORDS_PAGE_LIMIT,
          before_received_at: cursor.before_received_at,
          before_inbox_id: cursor.before_inbox_id,
        });
        if (!isStillCurrent()) return;
        const nextCursor = pageTailCursor(page);
        setAgentState((prev) => ({
          ...prev,
          agentId,
          records: mergeAgentRecords(prev.records, page.records),
          nextCursor,
          initialized: true,
          loadingMore: false,
          loadedOlderPages: true,
          olderError: null,
        }));
      } catch (failure) {
        if (!isStillCurrent()) return;
        setAgentState((prev) => ({
          ...prev,
          loadingMore: false,
          olderError: personalAgentError(failure),
        }));
      } finally {
        if (agentEpochRef.current === expectedEpoch) agentOlderInFlightRef.current = false;
      }
      return;
    }

    const reqSeq = ++agentRefreshSeqRef.current;
    const botIdAtStart = latestBotMsgIdRef.current;
    attemptedBotMsgIdRef.current = Math.max(attemptedBotMsgIdRef.current, botIdAtStart);
    if (mode === 'initial') {
      setAgentState((prev) => ({ ...prev, agentId, loading: true, initialError: null, refreshError: null }));
    } else {
      setAgentState((prev) => ({ ...prev, agentId, refreshError: null }));
    }
    try {
      const page = await listPersonalAgentRecords(agentId, {
        exclude_owner_self: true,
        limit: AGENT_RECORDS_PAGE_LIMIT,
      });
      if (!isStillCurrent() || agentRefreshSeqRef.current !== reqSeq) return;
      syncedBotMsgIdRef.current = Math.max(syncedBotMsgIdRef.current, botIdAtStart);
      const pageCursor = pageTailCursor(page);
      setAgentState((prev) => ({
        agentId,
        records: mode === 'refresh' ? mergeAgentRecords(prev.records, page.records) : mergeAgentRecords([], page.records),
        nextCursor: mode === 'refresh' && prev.loadedOlderPages ? prev.nextCursor : pageCursor,
        initialized: true,
        loading: false,
        loadingMore: prev.loadingMore,
        initialError: null,
        refreshError: null,
        olderError: mode === 'refresh' ? prev.olderError : null,
        loadedOlderPages: mode === 'refresh' ? prev.loadedOlderPages : false,
      }));
      if (latestBotMsgIdRef.current > syncedBotMsgIdRef.current) {
        void fetchAgentPage(agentId, 'refresh', expectedEpoch, expectedAuthGeneration);
      }
    } catch (failure) {
      if (!isStillCurrent() || agentRefreshSeqRef.current !== reqSeq) return;
      const message = personalAgentError(failure);
      setAgentState((prev) => ({
        ...prev,
        loading: false,
        initialError: mode === 'initial' ? message : prev.initialError,
        refreshError: mode === 'refresh' ? message : prev.refreshError,
      }));
    }
  }, []);

  const ownAgentId = ownAgent?.agent_id ?? null;
  const ownBotUserId = ownAgent ? Number(ownAgent.bot_user_id) : null;
  const activeAgentState = ownAgentId && agentState.agentId === ownAgentId ? agentState : EMPTY_AGENT_RECORDS;
  const hasMoreAgentRecords = activeAgentState.nextCursor !== null;

  useEffect(() => {
    const epoch = ++agentEpochRef.current;
    agentRefreshSeqRef.current += 1;
    agentOlderInFlightRef.current = false;
    syncedBotMsgIdRef.current = 0;
    attemptedBotMsgIdRef.current = 0;
    lastAgentRecordId.current = undefined;
    setAgentState(ownAgentId ? { ...EMPTY_AGENT_RECORDS, agentId: ownAgentId } : EMPTY_AGENT_RECORDS);
    if (ownAgentId && authStatus === 'authenticated') {
      void fetchAgentPage(ownAgentId, 'initial', epoch, authGeneration);
    }
  }, [ownAgentId, authGeneration, authStatus, fetchAgentPage]);
  // 程序贴底触发的 scroll 事件不能改写「是否在底部」：它可能在图片撑高之后才到达。
  const autoTop = useRef(-1);
  const [newCount, setNewCount] = useState(0);
  const [hiddenMention, setHiddenMention] = useState<number | null>(null);
  // 「以下为新消息」分隔线在打开会话时定下，标读后不立刻消失。
  const [unreadLine, setUnreadLine] = useState<number | null>(null);
  const [oldUnreadJump, setOldUnreadJump] = useState<OldUnreadJump | null>(null);
  const requestedUnreadCursor = useRef<string | null | undefined>(undefined);
  const visible = useRef(new Set<number>());
  const visibleOld = useRef(new Set<string>());
  const activeOld = useRef(new Map<string, HTMLElement>());
  const [dismissed, setDismissed] = useState<Record<number, true>>({});
  // 多话题群按话题看时，窗口里可能混进事件带来的其他话题消息，只显示这个话题的。
  const topicFilter = state.topicFilter?.key === conversationKey ? state.topicFilter.topic : null;
  const conversation = conversationKey ? state.conversations[conversationKey] : undefined;
  const showTopic = topicFilter === null && conversation !== undefined && streamTopicNames(state, conversation).length > 0;
  const loaded = messageWindow?.messages ?? [];
  const messages = topicFilter === null
    ? loaded
    : loaded.filter((message) => message.type === 'stream' && message.subject.toLowerCase() === topicFilter.toLowerCase());
  const lastId = messages[messages.length - 1]?.id;
  const latestOld = oldPage?.messages[oldPage.messages.length - 1];
  const latestBotMsgId = useMemo(() => {
    if (ownBotUserId === null) return 0;
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i]!.sender_id === ownBotUserId) return messages[i]!.id;
    }
    return 0;
  }, [messages, ownBotUserId]);
  latestBotMsgIdRef.current = latestBotMsgId;

  useEffect(() => {
    if (!ownAgentId || authStatus !== 'authenticated' || !activeAgentState.initialized) return;
    if (latestBotMsgId > syncedBotMsgIdRef.current && latestBotMsgId > attemptedBotMsgIdRef.current) {
      void fetchAgentPage(ownAgentId, 'refresh', agentEpochRef.current, authGeneration);
    }
  }, [ownAgentId, authStatus, authGeneration, latestBotMsgId, activeAgentState.initialized, fetchAgentPage]);

  const { suppressedMessageIds, matchedMessageByInbox } = useMemo(() => {
    if (!ownAgent || ownBotUserId === null || activeAgentState.records.length === 0) {
      return { suppressedMessageIds: new Set<number>(), matchedMessageByInbox: new Map<string, ZulipMessage>() };
    }
    return matchOwnerSyncNotices(messages, ownBotUserId, activeAgentState.records);
  }, [ownAgent, ownBotUserId, activeAgentState.records, messages]);

  const latestAgentRecordId = ownAgent && activeAgentState.records.length > 0
    ? activeAgentState.records[0]!.inbox_id : undefined;
  const hasMessages = lastId !== undefined || latestOld !== undefined || latestAgentRecordId !== undefined;
  const anchorId = state.anchor?.key === conversationKey ? state.anchor.messageId : null;
  const oldAnchorKey = oldAnchor && oldPage?.messages.some((item) =>
    item.key === oldAnchor.messageKey && item.sourceKey === oldAnchor.sourceKey) ? oldAnchor.messageKey : null;
  const anchorSelector = oldAnchorKey !== null ? `[data-timeline-key="${oldAnchorKey}"]`
    : anchorId !== null ? `[data-message-id="${anchorId}"]` : null;
  const zulipAnchorLastId = oldAnchorKey === null && anchorId !== null ? lastId : undefined;
  const unreadJump = oldUnreadJump?.scope === unreadScope ? oldUnreadJump : null;
  const unreadLocation = unreadJump?.phase === 'seeking' && unreadJump.end
    && oldPage?.loaded && !oldPage.loading && !oldPage.failed && oldPage.omitted === 0
    ? firstOldUnread(oldPage.messages, unreadJump.end, unreadJump.count) : null;
  const unreadDestination = unreadLocation && typeof unreadLocation === 'object' ? unreadLocation.key : null;
  const unreadEndMissing = unreadLocation === 'missing';

  // 固定进入时的未读边界，先于 ChatPane 的自动标读 effect。
  useLayoutEffect(() => {
    requestedUnreadCursor.current = undefined;
    const legacy = useEMobile.getState();
    const count = legacy.unread[oldKey] ?? 0;
    if (!unreadScope || !count || legacy.status.phase !== 'ready') {
      setOldUnreadJump(null);
      return;
    }
    const history = legacy.histories[oldKey];
    const items = history?.messages ?? [];
    let index = items.length - 1;
    while (index >= 0 && items[index]?.pending) index -= 1;
    const latest = items[index];
    const time = legacy.targets[oldKey]?.timestamp ?? null;
    // 首批历史前，已确认的消息来自实时事件，列表可能使用其接收时间。
    const end = latest && (time === null || (latest.timestamp !== null && latest.timestamp >= time)
      || (history?.loaded === false && latest.receivedAt === time))
      ? { key: latest.key } : time !== null && Number.isFinite(time) ? { time } : null;
    setOldUnreadJump({ scope: unreadScope, count, end, phase: end ? 'ready' : 'missing' });
  }, [oldKey, unreadScope]);

  const stickToBottom = (element: HTMLDivElement) => {
    element.scrollTop = element.scrollHeight;
    autoTop.current = element.scrollTop;
    nearBottom.current = true;
    setNewCount(0);
  };

  const findHiddenMention = (element: HTMLDivElement) => {
    const box = element.getBoundingClientRect();
    const hidden = messages.find((message) => {
      if (dismissed[message.id] || message.flags.includes('read')) return false;
      if (!message.flags.some((flag) => MENTION_FLAGS.includes(flag))) return false;
      const rect = element.querySelector(`[data-message-id="${message.id}"]`)?.getBoundingClientRect();
      return rect !== undefined && (rect.bottom < box.top || rect.top > box.bottom);
    });
    // 窗口停在较早位置时，未加载进来的未读 @ 也要提示（点按钮按锚点读取）。
    const loaded = new Set(messages.map((message) => message.id));
    const outside = (conversationKey ? state.unread[conversationKey] ?? [] : [])
      .find((id) => state.mentions[id] && !loaded.has(id) && !dismissed[id]);
    setHiddenMention(hidden?.id ?? outside ?? null);
  };

  const reportVisible = () => {
    if (!foreground()) return;
    if (conversationKey && visible.current.size > 0) markVisibleRead(conversationKey, [...visible.current]);
    if (trackOldIncoming && visibleOld.current.size > 0) {
      markOldIncomingRead(oldKey, [...visibleOld.current], { bindingEpoch, connection, generation });
    }
  };

  const measureIntersectingOld = (element: HTMLDivElement) => {
    if (!trackOldIncoming || activeOld.current.size === 0 || element.clientHeight <= 0) return;
    const box = element.getBoundingClientRect();
    let added = false;
    for (const [incomingKey, node] of activeOld.current) {
      if (!node.isConnected) {
        activeOld.current.delete(incomingKey);
        visibleOld.current.delete(incomingKey);
        continue;
      }
      const rect = node.getBoundingClientRect();
      const overlap = Math.min(rect.bottom, box.bottom) - Math.max(rect.top, box.top);
      const enough = overlap > 0
        && ((rect.height > 0 && overlap / rect.height >= 0.5) || overlap >= element.clientHeight / 2);
      if (enough) {
        if (!visibleOld.current.has(incomingKey)) added = true;
        visibleOld.current.add(incomingKey);
      } else {
        visibleOld.current.delete(incomingKey);
      }
    }
    if (added) reportVisible();
  };

  // 切换会话时重置未读分隔线与 Zulip 首次水合标记；未读分隔线仅在 Zulip 窗口就绪后定下一次。
  useLayoutEffect(() => {
    unreadInitKey.current = null;
    zulipHydratedKey.current = null;
    setUnreadLine(null);
  }, [viewKey]);

  useLayoutEffect(() => {
    if (!conversationKey || messageWindow?.status !== 'ready' || unreadInitKey.current === viewKey) return;
    unreadInitKey.current = viewKey;
    setUnreadLine(messages.find((message) => !message.flags.includes('read') && message.sender_id !== state.selfId)?.id ?? null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewKey, conversationKey, messageWindow?.status]);

  // 打开会话或窗口换批时定位；同一会话里追加消息时只在贴底状态下跟随。
  useLayoutEffect(() => {
    const element = scroller.current;
    if (!element || !hasMessages) return;
    const zulipReady = messageWindow?.status === 'ready';
    if (placedKey.current !== viewKey) {
      placedKey.current = viewKey;
      if (zulipReady) {
        zulipHydratedKey.current = viewKey;
        seenLastId.current = lastId;
      } else {
        seenLastId.current = undefined;
      }
      lastOld.current = latestOld;
      lastAgentRecordId.current = latestAgentRecordId;
      setNewCount(0);
      const anchored = anchorSelector ? element.querySelector(anchorSelector) : null;
      if (anchored) {
        anchored.scrollIntoView({ block: 'center' });
        autoTop.current = element.scrollTop;
        nearBottom.current = false;
      } else if (positions.has(viewKey)) {
        element.scrollTop = positions.get(viewKey)!;
        autoTop.current = element.scrollTop;
        nearBottom.current = element.scrollHeight - element.scrollTop - element.clientHeight < BOTTOM_SLACK;
      } else {
        stickToBottom(element);
      }
      findHiddenMention(element);
      return;
    }
    const zulipInitialHydration = zulipReady && zulipHydratedKey.current !== viewKey;
    if (zulipInitialHydration) {
      zulipHydratedKey.current = viewKey;
      seenLastId.current = lastId;
    }
    const previous = seenLastId.current;
    const arrivedOld = latestOld !== undefined && latestOld.key !== lastOld.current?.key;
    const previousAgentRecord = lastAgentRecordId.current;
    const arrivedAgentRecord = latestAgentRecordId !== undefined && latestAgentRecordId !== previousAgentRecord;
    lastOld.current = latestOld;
    if (!zulipInitialHydration) seenLastId.current = lastId;
    lastAgentRecordId.current = latestAgentRecordId;
    const arrived = zulipInitialHydration || lastId === undefined || lastId === previous ? 0
      : previous === undefined ? 1 : messages.filter((message) => message.id > previous).length;
    if (!zulipInitialHydration && !arrivedOld && !arrived && !arrivedAgentRecord) return;
    if (nearBottom.current) stickToBottom(element);
    else {
      const freshUnmatchedAgentRecord = arrivedAgentRecord && previousAgentRecord !== undefined
        && !matchedMessageByInbox.has(latestAgentRecordId!) ? 1 : 0;
      const delta = arrived + Number(arrivedOld) + freshUnmatchedAgentRecord;
      if (delta > 0) setNewCount((count) => count + delta);
    }
    // messages/state 每次渲染都变；这里只在会话或最后一条变化时定位。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewKey, messageWindow?.status, lastId, latestOld?.key, latestAgentRecordId, anchorSelector]);

  // 锚点在已加载窗口里时直接定位（搜索命中、消息链接）。
  useLayoutEffect(() => {
    const element = scroller.current;
    if (!element || !anchorSelector || (!oldAnchor && placedKey.current !== viewKey)) return;
    const anchored = element.querySelector(anchorSelector);
    if (!anchored) return;
    anchored.scrollIntoView({ block: 'center' });
    autoTop.current = element.scrollTop;
    nearBottom.current = false;
  }, [anchorSelector, oldAnchor, viewKey, zulipAnchorLastId, latestAgentRecordId]);

  useLayoutEffect(() => {
    if (!unreadJump || !unreadDestination || !oldReady) return;
    const element = scroller.current;
    const node = element?.querySelector(`[data-timeline-key="${unreadDestination}"]`);
    if (!element || !node) {
      setOldUnreadJump({ ...unreadJump, phase: 'missing' });
      return;
    }
    clearAnchor();
    if (oldAnchor) useEMobile.setState({ sourceAnchor: null });
    node.scrollIntoView({ block: 'center' });
    autoTop.current = element.scrollTop;
    nearBottom.current = false;
    setOldUnreadJump({ ...unreadJump, phase: 'shown', messageKey: unreadDestination });
  }, [oldAnchor, oldReady, unreadDestination, unreadJump]);

  useEffect(() => {
    if (unreadJump?.phase !== 'seeking' || unreadDestination || !oldReady) return;
    const legacy = useEMobile.getState();
    if (legacy.status.generation !== generation) return;
    const page = legacy.histories[oldKey];
    const cursor = page?.cursor == null ? null : String(page.cursor);
    if (page?.loading) {
      requestedUnreadCursor.current = cursor;
      return;
    }
    if (page?.failed && requestedUnreadCursor.current !== undefined) {
      setOldUnreadJump({ ...unreadJump, phase: 'failed' });
      return;
    }
    if (unreadEndMissing || page?.omitted || (page?.loaded && cursor === null) || requestedUnreadCursor.current === cursor) {
      setOldUnreadJump({ ...unreadJump, phase: 'missing' });
      return;
    }
    requestedUnreadCursor.current = cursor;
    void loadOldHistory(oldKey, page?.loaded === true);
    // 页面加载状态或游标变化时，继续确认已加载的范围。
  }, [generation, oldKey, oldPage, oldReady, unreadDestination, unreadEndMissing, unreadJump]);

  // 新消息、标读、编辑后重算视口外的 @，并把仍在可见区的未读再报一次。
  useEffect(() => {
    if (scroller.current) findHiddenMention(scroller.current);
    reportVisible();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messageWindow, dismissed, conversationKey && state.unread[conversationKey]]);

  // 可见区跟踪：消息露出一半以上（或占满半屏）算看到。
  useEffect(() => {
    const element = scroller.current;
    if (!element || !track.current) return;
    const seen = visible.current;
    const seenOld = visibleOld.current;
    const intersectingOld = activeOld.current;
    seen.clear();
    seenOld.clear();
    intersectingOld.clear();
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        const dataset = (entry.target as HTMLElement).dataset;
        const enough = entry.intersectionRatio >= 0.5
          || (element.clientHeight > 0 && entry.intersectionRect.height >= element.clientHeight / 2);
        if (dataset.messageId !== undefined) {
          const id = Number(dataset.messageId);
          if (entry.isIntersecting && enough) seen.add(id);
          else seen.delete(id);
        }
        const incomingKey = dataset.oldIncomingKey;
        if (incomingKey) {
          if (entry.isIntersecting) intersectingOld.set(incomingKey, entry.target as HTMLElement);
          else intersectingOld.delete(incomingKey);
          if (entry.isIntersecting && enough) seenOld.add(incomingKey);
          else seenOld.delete(incomingKey);
        }
      }
      reportVisible();
    }, { root: element, threshold: [0, 0.5, 1] });
    const selector = trackOldIncoming ? '[data-message-id], [data-old-incoming-key]' : '[data-message-id]';
    for (const node of track.current.querySelectorAll(selector)) observer.observe(node);
    let resizeObserver: ResizeObserver | null = null;
    if (trackOldIncoming) {
      resizeObserver = new ResizeObserver(() => measureIntersectingOld(element));
      resizeObserver.observe(element);
      resizeObserver.observe(track.current);
    }
    return () => {
      observer.disconnect();
      resizeObserver?.disconnect();
      seenOld.clear();
      intersectingOld.clear();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversationKey, messageWindow?.messages, oldKey, oldPage?.messages, trackOldIncoming, bindingEpoch, connection, generation, activeAgentState.records, suppressedMessageIds, matchedMessageByInbox]);

  // 页面回到前台时补报。
  useEffect(() => {
    const onFront = () => {
      if (scroller.current) measureIntersectingOld(scroller.current);
      reportVisible();
    };
    window.addEventListener('focus', onFront);
    document.addEventListener('visibilitychange', onFront);
    return () => {
      window.removeEventListener('focus', onFront);
      document.removeEventListener('visibilitychange', onFront);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversationKey, oldKey, trackOldIncoming, bindingEpoch, connection, generation]);

  // 图片等内容加载后高度会变；停在底部附近时继续贴底。
  useEffect(() => {
    const element = scroller.current;
    if (!element || !track.current) return;
    const observer = new ResizeObserver(() => {
      if (nearBottom.current) stickToBottom(element);
    });
    observer.observe(track.current);
    return () => observer.disconnect();
  }, [viewKey, hasMessages]);

  // 离开会话时记住位置。
  useEffect(() => () => {
    placedKey.current = null;
  }, [viewKey]);

  useEffect(() => {
    const element = scroller.current;
    if (oldReady && oldPage?.cursor != null && !oldPage.loading && !oldPage.failed
      && element && element.scrollHeight <= element.clientHeight) void loadOldHistory(oldKey, true);
  }, [oldKey, oldReady, oldPage?.cursor, oldPage?.loading, oldPage?.failed]);

  const runWithTopScrollCompensation = async (work: () => Promise<void>) => {
    const element = scroller.current;
    const first = element?.querySelector<HTMLElement>('[data-timeline-key]');
    const previousTop = first?.getBoundingClientRect().top;
    const firstTimelineKey = first?.dataset.timelineKey;
    const firstMessageId = first?.dataset.messageId;
    await work();
    if (element && previousTop !== undefined) {
      requestAnimationFrame(() => {
        const anchorNode = first?.isConnected
          ? first
          : (firstMessageId ? element.querySelector<HTMLElement>(`[data-message-id="${firstMessageId}"]`) : null)
            ?? (firstTimelineKey
              ? [...element.querySelectorAll<HTMLElement>('[data-timeline-key]')]
                .find((node) => node.dataset.timelineKey === firstTimelineKey) ?? null
              : null);
        if (anchorNode) {
          element.scrollTop += anchorNode.getBoundingClientRect().top - previousTop;
        }
      });
    }
  };

  const loadEarlier = () => runWithTopScrollCompensation(async () => {
    const canLoadOlderZulip = Boolean(
      conversationKey && messageWindow && !messageWindow.foundOldest
      && (messageWindow.status === 'ready' || (messageWindow.status === 'failed' && messages.length > 0)),
    );
    await Promise.all([
      old && oldReady ? loadOldHistory(oldKey, true) : undefined,
      canLoadOlderZulip && conversationKey ? loadOlderMessages(conversationKey) : undefined,
      ownAgentId && hasMoreAgentRecords
        ? fetchAgentPage(ownAgentId, 'older', agentEpochRef.current, authGeneration) : undefined,
    ]);
  });

  const onScroll = () => {
    const element = scroller.current;
    if (!element) return;
    positions.set(viewKey, element.scrollTop);
    findHiddenMention(element);
    measureIntersectingOld(element);
    if (Math.abs(element.scrollTop - autoTop.current) < 2) return;
    if (oldAnchor) useEMobile.setState({ sourceAnchor: null });
    nearBottom.current = element.scrollHeight - element.scrollTop - element.clientHeight < BOTTOM_SLACK;
    if (nearBottom.current) setNewCount(0);
    const moreOld = oldReady && oldPage?.cursor != null && !oldPage.loading && !oldPage.failed;
    const moreNew = (old || ownAgent !== null) && messageWindow?.status === 'ready' && !messageWindow.foundOldest;
    const moreAgent = ownAgent !== null && hasMoreAgentRecords && !activeAgentState.loadingMore
      && !activeAgentState.loading && !activeAgentState.olderError;
    if (element.scrollTop < 150 && (moreOld || moreNew || moreAgent)) void loadEarlier();
  };

  const jumpToLatest = () => {
    clearAnchor();
    if (oldAnchor) useEMobile.setState({ sourceAnchor: null });
    if (messageWindow && !messageWindow.foundNewest) {
      if (!conversationKey) return;
      positions.delete(viewKey);
      placedKey.current = null;
      returnToLatest(conversationKey);
      return;
    }
    if (scroller.current) stickToBottom(scroller.current);
  };

  const jumpToMention = () => {
    if (hiddenMention === null) return;
    const node = scroller.current?.querySelector(`[data-message-id="${hiddenMention}"]`);
    if (node) node.scrollIntoView({ block: 'center' });
    else if (conversationKey) openConversation(conversationKey, hiddenMention);
    setDismissed((current) => ({ ...current, [hiddenMention]: true }));
    setHiddenMention(null);
  };

  // 窗口不在最新处时，新消息不进窗口：按本会话比窗口更新的未读来提示。
  const pendingNew = conversationKey && messageWindow && !messageWindow.foundNewest && lastId !== undefined
    ? (state.unread[conversationKey] ?? []).filter((id) => id > lastId).length
    : newCount;

  const hasAgentError = ownAgent !== null
    && (activeAgentState.initialError !== null || activeAgentState.refreshError !== null || activeAgentState.olderError !== null);

  if (!old && !hasMessages && !hasAgentError
    && ((!messageWindow || messageWindow.status === 'loading') || (ownAgent !== null && !activeAgentState.initialized && activeAgentState.loading))) {
    return <div className={styles.messages}><p className={styles.state} role="status">正在读取消息…</p></div>;
  }
  if (!old && !hasMessages && !hasAgentError && conversationKey && messageWindow?.status === 'failed') {
    return (
      <div className={styles.messages}>
        <p className={styles.state} role="alert">
          消息读取失败。
          <button onClick={() => retryConversation(conversationKey)} type="button">重试</button>
        </p>
      </div>
    );
  }
  if (!old && !hasMessages && !hasAgentError) {
    return <div className={styles.messages}><p className={styles.state}>还没有消息，说点什么吧。</p></div>;
  }

  const timeline = [
    ...messages
      .filter((message) => !suppressedMessageIds.has(message.id))
      .map((message) => ({
        source: 'new' as const, time: message.timestamp * 1000, message,
      })),
    ...(oldPage?.messages ?? []).map((item) => ({
      source: 'old' as const, time: item.timestamp ?? item.receivedAt, item,
    })),
    ...(ownAgent ? activeAgentState.records.map((record) => ({
      source: 'agent' as const,
      time: agentRecordTimestampMs(record),
      record,
      matchedMessage: matchedMessageByInbox.get(record.inbox_id),
    })) : []),
  ].sort((a, b) => a.time - b.time);

  const hasUnreadJump = unreadJump !== null && unreadJump.phase !== 'shown';
  let prevTimelineSec: number | undefined;

  return (
    <>
      {(messageWindow && !messageWindow.foundNewest) || (state.anchor?.key === conversationKey && state.anchor.fromSearch) ? (
        <div className={styles.banner} role="status">
          <Icon name="search" size={14} />
          {state.anchor?.key === conversationKey && state.anchor.fromSearch ? '正在查看搜索结果所在位置' : '正在查看较早的位置'}
          <button onClick={jumpToLatest} type="button">回到最新消息</button>
        </div>
      ) : null}
      <div
        aria-label="消息记录"
        className={styles.messages}
        data-testid="im-messages"
        onScroll={onScroll}
        ref={scroller}
        role="log"
      >
        <div className={styles.track} ref={track}>
          {!old && conversationKey && messageWindow?.status === 'failed' ? (
            <p className={styles.state} role="alert">
              {messages.length > 0 ? '更早的消息读取失败。' : '消息读取失败。'}
              <button
                onClick={() => {
                  if (messages.length > 0) {
                    void runWithTopScrollCompensation(async () => { await loadOlderMessages(conversationKey); });
                  } else {
                    retryConversation(conversationKey);
                  }
                }}
                type="button"
              >
                重试
              </button>
            </p>
          ) : null}
          {ownAgent && activeAgentState.initialError ? (
            <p className={styles.state} role="alert">
              历史代答记录读取失败（{activeAgentState.initialError}）。
              <button
                onClick={() => void fetchAgentPage(ownAgent.agent_id, 'initial', agentEpochRef.current, authGeneration)}
                type="button"
              >
                重试
              </button>
            </p>
          ) : null}
          {ownAgent && activeAgentState.olderError ? (
            <p className={styles.state} role="alert">
              更早的代答记录读取失败（{activeAgentState.olderError}）。
              <button
                onClick={() => void runWithTopScrollCompensation(() =>
                  fetchAgentPage(ownAgent.agent_id, 'older', agentEpochRef.current, authGeneration))}
                type="button"
              >
                重试
              </button>
            </p>
          ) : null}
          {ownAgent && activeAgentState.refreshError ? (
            <p className={styles.state} role="alert">
              最新代答记录刷新失败（{activeAgentState.refreshError}）。
              <button
                onClick={() => void fetchAgentPage(ownAgent.agent_id, 'refresh', agentEpochRef.current, authGeneration)}
                type="button"
              >
                重试
              </button>
            </p>
          ) : null}
          {ownAgent && hasMoreAgentRecords ? (
            <p className={styles.state}>
              <button
                disabled={activeAgentState.loadingMore}
                onClick={() => void loadEarlier()}
                type="button"
              >
                {activeAgentState.loadingMore ? '正在加载更早的代答记录…' : '加载更早的代答记录'}
              </button>
            </p>
          ) : null}
          {old && oldPage?.failed ? <p className={styles.state}>
            旧端历史读取失败。<button type="button" onClick={() => void loadOldHistory(oldKey, false)}>重试</button>
          </p> : null}
          {old && oldPage && oldPage.omitted > 0 ? <p className={styles.state} role="status">
            旧端有 {oldPage.omitted} 条历史记录格式无法读取。
          </p> : null}
          {old && !hasMessages && !oldPage?.failed && !oldPage?.omitted ? <p className={styles.state}>
            {!oldReady ? '旧端未连接。' : !oldPage?.loaded ? '正在读取旧端消息…' : '当前没有加载到消息。'}
          </p> : null}
          {timeline.map((entry) => {
            if (entry.source === 'old') return old ? (
              <Fragment key={'old:' + entry.item.key}>
                {entry.item.key === unreadJump?.messageKey
                  ? <div className={styles.unreadLine}>以下为新消息</div> : null}
                <MessageItem highlighted={entry.item.key === oldAnchorKey}
                  item={entry.item} target={old} ownAvatarPath={ownAvatarPath} state={state} />
              </Fragment>
            ) : null;
            if (entry.source === 'agent') {
              if (!ownAgent) return null;
              const curSec = Math.floor(entry.time / 1000);
              const showSep = needsSeparator(
                prevTimelineSec !== undefined ? { timestamp: prevTimelineSec } : undefined,
                { timestamp: curSec },
              );
              prevTimelineSec = curSec;
              const matchedId = entry.matchedMessage?.id;
              return (
                <Fragment key={'agent:' + entry.record.inbox_id}>
                  {showSep ? <div className={styles.separator}>{separatorTime(curSec)}</div> : null}
                  {matchedId !== undefined && matchedId === unreadLine ? (
                    <div className={styles.unreadLine}>以下为新消息</div>
                  ) : null}
                  <AgentRecordMessage
                    agent={ownAgent}
                    conversationKey={conversationKey}
                    highlighted={matchedId !== undefined && matchedId === anchorId}
                    matchedMessage={entry.matchedMessage}
                    record={entry.record}
                    state={state}
                  />
                </Fragment>
              );
            }
            const { message } = entry;
            if (!conversationKey) return null;
            const showSep = needsSeparator(
              prevTimelineSec !== undefined ? { timestamp: prevTimelineSec } : undefined,
              message,
            );
            prevTimelineSec = message.timestamp;
            return (
              <Fragment key={message.id}>
                {showSep ? <div className={styles.separator}>{separatorTime(message.timestamp)}</div> : null}
                {message.id === unreadLine ? <div className={styles.unreadLine}>以下为新消息</div> : null}
                <MessageItem
                  conversationKey={conversationKey}
                  highlighted={message.id === anchorId}
                  message={message}
                  state={state}
                  topic={showTopic && message.type === 'stream' ? message.subject : null}
                />
              </Fragment>
            );
          })}
        </div>
      </div>
      {hiddenMention !== null ? (
        <button className={`${styles.pill} ${styles.pillMention}`} onClick={jumpToMention} type="button">
          <Icon name="atsign" size={15} />有人@你
        </button>
      ) : null}
      {hasUnreadJump || pendingNew > 0 ? (
        <div className={styles.bottomPills}>
          {unreadJump?.phase === 'missing' ? (
            <span className={`${styles.pill} ${styles.pillUnread}`} role="status">{unreadJump.count} 条未读 · 未找到上次未读位置</span>
          ) : unreadJump && unreadJump.phase !== 'shown' ? (
            <button
              className={`${styles.pill} ${styles.pillUnread}`}
              disabled={!oldReady || unreadJump.phase === 'seeking'}
              onClick={() => {
                requestedUnreadCursor.current = undefined;
                setOldUnreadJump({ ...unreadJump, phase: 'seeking' });
              }}
              type="button"
            >
              {unreadJump.phase === 'failed' ? `${unreadJump.count} 条未读 · 未读定位失败，重试`
                : unreadJump.phase === 'seeking' ? `${unreadJump.count} 条未读 · 正在定位未读…`
                  : <>{unreadJump.count} 条未读<Icon className={styles.pillUnreadIcon} name="chevron" size={15} /></>}
            </button>
          ) : null}
          {pendingNew > 0 ? (
            <button className={`${styles.pill} ${styles.pillNew}`} onClick={jumpToLatest} type="button">
              {pendingNew} 条新消息<Icon name="chevron" size={15} />
            </button>
          ) : null}
        </div>
      ) : null}
    </>
  );
}
