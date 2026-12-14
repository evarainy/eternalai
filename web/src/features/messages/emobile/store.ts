import { create } from 'zustand';
import { ApiError, requestWithResponse } from '../../../api/mutator';
import { sha256Hex } from '../../../shared/lib/sha256';
import { IM_CLIENT_PREFIX } from '../zulip/transport';

type Cursor = number | string;
export type Channel = 'new' | 'old';
export interface OldTarget {
  targetId: string;
  isGroup: boolean;
  isNotification?: true;
  targetType?: number;
  title: string;
  summary?: string;
  notificationPreview?: string;
  notificationLink?: string;
  timestamp: number | null;
  zulipUserId?: number;
  avatarGeneration?: string;
  listed?: boolean;
  /** 实时首条直接消息先到，目标资料尚未确认个人或应用。 */
  unresolved?: true;
}

export interface OldMessage {
  key: string;
  originalId: string | null;
  aliases: string[];
  mergedKeys: string[];
  targetId: string;
  isGroup: boolean;
  isNotification?: true;
  senderId: string | null;
  senderIsPeer?: boolean;
  senderName?: string;
  senderZulipId?: number;
  senderAvatar?: { targetId: string; generation: string };
  sourceKey?: string;
  outgoing: boolean;
  timestamp: number | null;
  receivedAt: number;
  text: string | null;
  kind: string;
  peerReadState?: 'read' | 'unread';
  recipientReadState?: 'read' | 'unread';
  notificationLink?: string;
  card?: { title: string; description?: string; label?: string };
  attachment?:
    | { kind: 'image'; reference?: string; hasOriginal: boolean; hasThumbnail: boolean }
    | { kind: 'file'; reference?: string; name?: string; size: number | null };
  pending?: boolean;
  /** 转为应用时间线时，只保留实时到达的直接消息，按正确会话类型重新加载历史。 */
  receivedLive?: true;
}

type Phase = 'disabled' | 'unavailable' | 'unbound' | 'idle' | 'starting' | 'password'
  | 'captcha' | 'authenticating' | 'reconnecting' | 'identity_unverified' | 'ready' | 'failed' | 'closed';

export interface OldSourceAnchor {
  targetKey: string;
  messageKey: string;
  sourceKey: string;
}

interface Status {
  phase: Phase;
  connection: string | null;
  generation: string | null;
  sequence: number;
  bindingEpoch?: string;
  code: string | null;
}

interface History {
  messages: OldMessage[];
  cursor: Cursor | null;
  loaded: boolean;
  loading: boolean;
  failed: boolean;
  emptyConfirmed: boolean;
  coversFrom: number | null;
  omitted: number;
}

interface DraftSend {
  id: string;
  text: string;
  phase: 'sending' | 'queued' | 'unconfirmed';
  media?: MediaSend;
}

export interface MediaSend {
  target: OldTarget;
  replyKey?: string;
  connection: string;
  generation: string;
  files: { id: number; file: File }[];
  actionId?: string;
  thumbnails?: (Blob | null)[];
  textQueued?: boolean;
  textUnconfirmed?: boolean;
  nextFile?: number;
  unconfirmedFiles?: number;
  finished?: boolean;
  lost?: boolean;
  warning?: string;
}

interface UnreadSnapshot {
  unread?: Record<string, number>;
  unreadVersion?: number;
}

interface PeerReceipt {
  targetId: string;
  aliases: string[];
}

interface State {
  status: Status;
  probed: boolean;
  draftSends: Record<string, DraftSend>;
  targets: Record<string, OldTarget>;
  unread: Record<string, number>;
  unreadVersion: number;
  histories: Record<string, History>;
  cursor: Cursor | null;
  selected: string | null;
  sourceAnchor: OldSourceAnchor | null;
  activeTarget: string | null;
  clearEpoch: number;
  listFailed: boolean;
  listLoading: boolean;
}

const DISABLED: Status = { phase: 'disabled', connection: null, generation: null, sequence: 0, code: null };
const CONNECTION_LOST = new Set([
  'XMPP_CONNECTION_FAILED', 'XMPP_CONNECTION_CLOSED', 'XMPP_CONNECT_TIMEOUT', 'XMPP_HEARTBEAT_FAILED',
]);
const EMPTY = {
  status: DISABLED, probed: false, targets: {}, unread: {}, unreadVersion: 0, histories: {}, cursor: null,
  selected: null, activeTarget: null, sourceAnchor: null, listFailed: false, listLoading: false, draftSends: {},
};
const WINDOW: History = {
  messages: [], cursor: null, loaded: false, loading: false, failed: false,
  emptyConfirmed: false, coversFrom: null, omitted: 0,
};

export const useEMobile = create<State>()(() => ({ ...EMPTY, clearEpoch: 0 }));
export function settleOldDraftSend(key: string, id: string, phase?: DraftSend['phase'], media?: Partial<MediaSend>) {
  useEMobile.setState(({ draftSends }) => {
    const current = draftSends[key];
    if (current?.id !== id) return {};
    const next = { ...draftSends };
    if (phase) next[key] = {
      ...current, phase, media: current.media && { ...current.media, ...media },
    };
    else delete next[key];
    return { draftSends: next };
  });
}
export const targetKey = (target: { targetId: string; isGroup: boolean }) => JSON.stringify([target.isGroup, target.targetId]);
export const SYSTEM_NOTIFICATIONS_KEY = 'old:notifications';

export function oldMessageSummary(item: OldMessage): string {
  if (item.card?.title) return item.card.title;
  if (item.text) return item.text;
  if (item.attachment?.kind === 'image') return '[图片]';
  if (item.attachment?.kind === 'file') {
    return item.attachment.name ? `[文件] ${item.attachment.name}` : '[文件]';
  }
  return item.card?.description || '[消息]';
}

export function safeNotificationLink(link: string | null | undefined): string | null {
  const trimmed = link?.trim();
  if (!trimmed) return null;
  try {
    const url = new URL(trimmed);
    return (url.protocol === 'http:' || url.protocol === 'https:') && !url.username && !url.password
      ? url.href : null;
  } catch {
    return null;
  }
}

export function notificationHistoryType(target?: OldTarget): number | null {
  return target?.isNotification ? target.targetType ?? 0 : null;
}

export function oldUnreadTotal(state: State): number {
  let total = 0;
  for (const count of Object.values(state.unread)) total += count;
  return total;
}

export function oldAvatarUrl(target: OldTarget | NonNullable<OldMessage['senderAvatar']>, generation: string | null): string | null {
  if (generation === null) return null;
  if ('isGroup' in target) {
    if (target.isGroup || target.isNotification || target.zulipUserId !== undefined || target.avatarGeneration !== generation) return null;
  } else if (target.generation !== generation) return null;
  const query = new URLSearchParams({ target_id: target.targetId, generation });
  return `${IM_CLIENT_PREFIX}/emobile/avatar?${query}`;
}
let identity: AbortController | null = null;
let receiver: AbortController | null = null;
let automaticStart: string | undefined;
let mediaAfterBindingCheck: { epoch: string; drafts: State['draftSends'] } | undefined;
const markReadInFlight = new Map<string, { sequence: number }>();
const resolvingTargets = new Set<string>();
const peerReadAliases = new Set<string>();
const PEER_READ_ALIAS_LIMIT = 10_000;
const recipientReadStates = new Map<string, 'read' | 'unread'>();
const RECIPIENT_READ_TOKEN_LIMIT = 10_000;

export type OldSessionScope = Pick<Status, 'bindingEpoch' | 'connection' | 'generation'>;

function sameSession(left: OldSessionScope, right: OldSessionScope): boolean {
  return left.generation === right.generation && left.connection === right.connection && left.bindingEpoch === right.bindingEpoch;
}

async function call<T>(data?: object, signal = identity?.signal): Promise<T> {
  if (!signal || signal.aborted) throw new DOMException('Cancelled', 'AbortError');
  const { data: result } = await requestWithResponse<T>({
    url: IM_CLIENT_PREFIX + '/emobile', method: data ? 'POST' : 'GET',
    data: data ? { connection: useEMobile.getState().status.connection, ...data } : undefined,
    signal,
  });
  if (signal.aborted) throw new DOMException('Cancelled', 'AbortError');
  return result;
}

function lostMediaSends(drafts: State['draftSends']): State['draftSends'] {
  const kept: State['draftSends'] = {};
  for (const [key, draft] of Object.entries(drafts)) {
    if (draft.media?.actionId && draft.phase !== 'queued') {
      kept[key] = { ...draft, phase: 'unconfirmed', media: { ...draft.media, lost: true } };
    }
  }
  return kept;
}

function clear(draftSends = EMPTY.draftSends) {
  receiver?.abort();
  receiver = null;
  mediaAfterBindingCheck = undefined;
  markReadInFlight.clear();
  resolvingTargets.clear();
  peerReadAliases.clear();
  recipientReadStates.clear();
  useEMobile.setState((state) => ({ ...EMPTY, draftSends, clearEpoch: state.clearEpoch + 1 }));
}

function report(error: unknown, current: AbortController, refreshBinding = true) {
  if (identity !== current || current.signal.aborted) return;
  const code = error instanceof ApiError ? error.code : 'EMOBILE_UNAVAILABLE';
  const changed = code === 'EMOBILE_BINDING_CHANGED';
  const { status, draftSends } = useEMobile.getState();
  const recheck = changed && refreshBinding && status.bindingEpoch;
  if (changed || code === 'authentication_required') {
    let pending = changed ? mediaAfterBindingCheck : undefined;
    if (recheck && !pending) {
      const drafts = lostMediaSends(draftSends);
      if (Object.keys(drafts).length) pending = { epoch: recheck, drafts };
    }
    clear();
    mediaAfterBindingCheck = pending;
  }
  const phase = ['im_endpoint_not_allowed', 'EMOBILE_DISABLED'].includes(code) ? 'disabled' : 'unavailable';
  useEMobile.setState((state) => ({ probed: phase === 'disabled' || state.probed, status: { ...state.status, phase, code } }));
  if (recheck) void updateStatus(current);
}

export function startEMobileLifecycle(): () => void {
  const current = new AbortController();
  identity = current;
  void updateStatus(current);
  const timer = window.setInterval(() => {
    const { phase, connection, code } = useEMobile.getState().status;
    const connectorUnavailable = phase === 'unavailable' && code === 'EMOBILE_UNAVAILABLE';
    if (!receiver && (connection !== null || mediaAfterBindingCheck || connectorUnavailable)
      && phase !== 'disabled' && phase !== 'unbound') {
      void updateStatus(current);
    }
  }, 5_000);
  return () => {
    window.clearInterval(timer);
    current.abort();
    if (identity === current) {
      identity = null;
      clear();
    }
  };
}

function applyStatus(status: Status) {
  const { status: previous, draftSends, targets } = useEMobile.getState();
  const saved = mediaAfterBindingCheck;
  const sameBinding = Boolean(previous.bindingEpoch && previous.bindingEpoch === status.bindingEpoch);
  const connectionChanged = previous.connection && status.connection !== previous.connection;
  if (connectionChanged || (previous.bindingEpoch && !sameBinding)) {
    clear(sameBinding ? lostMediaSends(draftSends) : undefined);
  } else if (previous.generation && status.generation !== previous.generation) {
    markReadInFlight.clear();
    resolvingTargets.clear();
    peerReadAliases.clear();
    recipientReadStates.clear();
    useEMobile.setState({
      draftSends: { ...draftSends, ...lostMediaSends(draftSends) },
      targets: Object.fromEntries(Object.entries(targets).filter(([, target]) => !target.isNotification && !target.unresolved)),
      unread: {}, unreadVersion: 0, histories: {},
    });
  } else if (!sameSession(previous, status)) {
    recipientReadStates.clear();
  }
  if (status.phase === 'ready') automaticStart = undefined;
  mediaAfterBindingCheck = undefined;
  useEMobile.setState({
    status, probed: true,
    ...(saved && saved.epoch === status.bindingEpoch ? { draftSends: saved.drafts } : {}),
  });
}

async function updateStatus(current: AbortController) {
  try {
    const status = await call<Status>(undefined, current.signal);
    applyStatus(status);
    if (status.phase === 'ready' && !receiver) {
      const stream = new AbortController();
      receiver = stream;
      void listen(status, current, stream).finally(() => {
        if (receiver === stream) receiver = null;
      });
    }
  } catch (error) {
    report(error, current, false);
  }
}

export function refreshOldOnEntry() {
  if (identity && useEMobile.getState().status.phase === 'unbound') void updateStatus(identity);
}

export function startOldOnce() {
  const status = useEMobile.getState().status;
  const { phase, bindingEpoch, generation } = status;
  if (!identity || !bindingEpoch || automaticStart === bindingEpoch) return;
  if (phase !== 'idle' && (!generation || !connectionLost(status))) return;
  automaticStart = bindingEpoch;
  if (phase === 'idle') void oldAction('start', { connection: null });
  else void oldAction('reconnect');
}

function connectionLost({ phase, code }: Status): boolean {
  return (phase === 'closed' || phase === 'failed') && code !== null && CONNECTION_LOST.has(code);
}

export function canRetryOld(status: Status): boolean {
  return connectionLost(status)
    || (status.phase === 'failed' && status.generation !== null && status.code === 'BUSINESS_REQUEST_REJECTED');
}

export async function oldAction(op: 'start' | 'restart' | 'reconnect', payload?: object) {
  const current = identity;
  if (!current) return;
  const previous = useEMobile.getState().status;
  try {
    if (op === 'restart' || op === 'reconnect') {
      useEMobile.setState((state) => ({ status: { ...state.status, phase: 'reconnecting', code: null } }));
    }
    const status = await call<Status>({ op, ...payload }, current.signal);
    applyStatus(status);
    if (status.phase === 'ready') await updateStatus(current);
  } catch (error) {
    if (error instanceof ApiError && error.code === 'entry_not_bound') {
      applyStatus({ ...DISABLED, phase: 'unbound', code: error.code });
    } else if (error instanceof ApiError && error.status === 409 && error.code !== 'EMOBILE_BINDING_CHANGED') {
      useEMobile.setState((state) => ({
        status: {
          ...state.status, code: error.code,
          phase: error.code.startsWith('entry_') ? 'failed'
            : state.status.phase === 'reconnecting' ? previous.phase : state.status.phase,
        },
      }));
    } else report(error, current);
  }
}

function messageIds(message: OldMessage): string[] {
  return message.originalId ? [message.originalId, ...message.aliases] : message.aliases;
}

function tracksDirectReadBase(message: OldMessage): boolean {
  return !message.isGroup && !message.isNotification && !message.card && message.kind !== 'private';
}

function isOrdinaryReadMessage(message: OldMessage): boolean {
  return message.kind === 'text' || message.kind === 'RC:TxtMsg'
    || message.sourceKey !== undefined || message.attachment !== undefined;
}

export function tracksPeerRead(message: OldMessage): boolean {
  return message.outgoing && tracksDirectReadBase(message)
    && (isOrdinaryReadMessage(message) || message.peerReadState !== undefined);
}

export function tracksRecipientRead(message: OldMessage): boolean {
  return !message.outgoing && tracksDirectReadBase(message)
    && (isOrdinaryReadMessage(message) || message.recipientReadState !== undefined);
}

function rememberRead(key: string, ids: Iterable<string>) {
  for (const id of ids) {
    const scoped = JSON.stringify([key, id]);
    peerReadAliases.delete(scoped);
    peerReadAliases.add(scoped);
    if (peerReadAliases.size > PEER_READ_ALIAS_LIMIT) peerReadAliases.delete(peerReadAliases.values().next().value!);
  }
}

function recipientReadToken(scope: string, senderId: string | null, kind: 'k' | 'i', value: string): string {
  return JSON.stringify([scope, senderId ?? '', kind, value]);
}

function rememberRecipientState(
  scope: string,
  senderId: string | null,
  keys: Iterable<string>,
  ids: Iterable<string>,
  state: 'read' | 'unread',
) {
  const record = (kind: 'k' | 'i', value: string) => {
    if (!value) return;
    const token = recipientReadToken(scope, senderId, kind, value);
    if (state === 'unread' && recipientReadStates.get(token) === 'read') return;
    recipientReadStates.delete(token);
    recipientReadStates.set(token, state);
    if (recipientReadStates.size > RECIPIENT_READ_TOKEN_LIMIT) {
      recipientReadStates.delete(recipientReadStates.keys().next().value!);
    }
  };
  for (const key of keys) record('k', key);
  for (const id of ids) record('i', id);
}

function knownRecipientState(
  scope: string,
  senderId: string | null,
  keys: Iterable<string>,
  ids: Iterable<string>,
): 'read' | 'unread' | undefined {
  let unread = false;
  const check = (kind: 'k' | 'i', value: string) => {
    if (!value) return false;
    const state = recipientReadStates.get(recipientReadToken(scope, senderId, kind, value));
    if (state === 'read') return true;
    if (state === 'unread') unread = true;
    return false;
  };
  for (const key of keys) if (check('k', key)) return 'read';
  for (const id of ids) if (check('i', id)) return 'read';
  return unread ? 'unread' : undefined;
}

export function markOldIncomingRead(key: string, messageKeys: Iterable<string>, session: OldSessionScope) {
  const { status, targets, histories } = useEMobile.getState();
  if (status.phase !== 'ready' || !status.generation || !sameSession(status, session)) return;
  const target = targets[key];
  if (!target || target.isGroup || target.isNotification || target.unresolved) return;
  const page = histories[key];
  if (!page) return;
  const seenKeys = new Set(messageKeys);
  if (seenKeys.size === 0) return;
  let changed = false;
  const messages = page.messages.map((message) => {
    if (!seenKeys.has(message.key) || !tracksRecipientRead(message)) return message;
    rememberRecipientState(key, message.senderId, [message.key, ...message.mergedKeys], messageIds(message), 'read');
    if (message.recipientReadState === 'read') return message;
    changed = true;
    return { ...message, recipientReadState: 'read' as const };
  });
  if (changed) useEMobile.setState({ histories: { ...histories, [key]: { ...page, messages } } });
}

function notificationMessage(item: OldMessage): OldMessage {
  return {
    ...item, isNotification: true, senderIsPeer: false, senderName: undefined, senderZulipId: undefined,
    senderAvatar: undefined, sourceKey: undefined, peerReadState: undefined, recipientReadState: undefined,
    notificationLink: item.notificationLink?.trim() || undefined,
  };
}

function merge(target: OldTarget, messages: OldMessage[], items: OldMessage[], fromEvents = false): OldMessage[] {
  const scope = targetKey(target);
  const result = new Map(messages.map((message) => [message.key, message]));
  for (const item of items) {
    const previous = result.get(item.key);
    const merged = item.mergedKeys.map((key) => result.get(key));
    const pending = item.outgoing ? messageIds(item).map((id) => result.get('pending:' + id)).find(Boolean) : undefined;
    const message: OldMessage = {
      ...(target.isNotification ? notificationMessage(item) : item), pending: item.pending && !previous,
      receivedLive: !item.isGroup && !item.outgoing && (fromEvents || previous?.receivedLive || merged.some((row) => row?.receivedLive)) || undefined,
      timestamp: item.timestamp ?? previous?.timestamp ?? null,
      receivedAt: previous?.receivedAt ?? pending?.receivedAt ?? item.receivedAt,
    };
    if (target.isNotification) {
      if (item.notificationLink !== undefined) {
        message.notificationLink = item.notificationLink.trim() || undefined;
      } else {
        const preservedLink = [previous, ...merged].find((match) => match?.isNotification && match.notificationLink)?.notificationLink;
        message.notificationLink = preservedLink;
      }
    } else if (tracksPeerRead(item)) {
      const ids = new Set(messageIds(item));
      let state = item.peerReadState;
      for (const match of [previous, pending, ...merged]) {
        if (!match || !tracksPeerRead(match)) continue;
        for (const id of messageIds(match)) ids.add(id);
        if (match.peerReadState === 'read') state = 'read';
      }
      if (state === 'read' || [...ids].some((id) => peerReadAliases.has(JSON.stringify([scope, id])))) {
        state = 'read';
        rememberRead(scope, ids);
      }
      message.aliases = [...ids];
      message.peerReadState = state;
    } else if (!target.unresolved && tracksRecipientRead(item)) {
      const keys = new Set([item.key, ...item.mergedKeys]);
      const ids = new Set(messageIds(item));
      let state = item.recipientReadState;
      for (const match of [previous, ...merged]) {
        if (!match || !tracksRecipientRead(match) || match.senderId !== item.senderId) continue;
        keys.add(match.key);
        for (const mergedKey of match.mergedKeys) keys.add(mergedKey);
        for (const id of messageIds(match)) ids.add(id);
        if (match.recipientReadState === 'read') state = 'read';
        else if (state === undefined && match.recipientReadState === 'unread') state = 'unread';
      }
      if (state !== 'read' && ids.size > 0) {
        for (const match of result.values()) {
          if (!tracksRecipientRead(match) || match.senderId !== item.senderId) continue;
          if (!messageIds(match).some((id) => ids.has(id))) continue;
          if (match.recipientReadState === 'read') {
            state = 'read';
            break;
          }
          if (state === undefined && match.recipientReadState === 'unread') state = 'unread';
        }
      }
      const remembered = knownRecipientState(scope, item.senderId, keys, ids);
      if (state === 'read' || remembered === 'read') state = 'read';
      else if (state === undefined && remembered === 'unread') state = 'unread';
      if (state !== undefined) rememberRecipientState(scope, item.senderId, keys, ids, state);
      message.mergedKeys = [...keys].filter((mergedKey) => mergedKey !== item.key);
      message.aliases = [...ids];
      message.recipientReadState = state;
    }
    if (pending && pending.key !== item.key) result.delete(pending.key);
    for (const key of item.mergedKeys) result.delete(key);
    result.set(item.key, message);
  }
  return [...result.values()].sort((a, b) =>
    (a.timestamp ?? a.receivedAt) - (b.timestamp ?? b.receivedAt));
}

function resetNotificationHistory(page: History, targetId: string): History {
  return {
    ...WINDOW,
    messages: page.messages.filter((item) => item.receivedLive && !item.outgoing && (item.isNotification || item.senderId === targetId))
      .map(notificationMessage),
  };
}

function applyPeerReceipts(receipts: PeerReceipt[]) {
  const { histories, targets } = useEMobile.getState();
  const byTarget = new Map<string, Set<string>>();
  for (const receipt of receipts) {
    const key = targetKey({ targetId: receipt.targetId, isGroup: false });
    if (targets[key]?.isNotification) continue;
    const ids = byTarget.get(key) ?? new Set<string>();
    for (const id of receipt.aliases) ids.add(id);
    byTarget.set(key, ids);
  }
  const updates: Record<string, History> = {};
  for (const [key, ids] of byTarget) {
    rememberRead(key, ids);
    const page = histories[key];
    if (!page) continue;
    let changed = false;
    const messages = page.messages.map((message) => {
      if (message.peerReadState === 'read' || !tracksPeerRead(message)) return message;
      const aliases = messageIds(message);
      if (!aliases.some((id) => ids.has(id))) return message;
      rememberRead(key, aliases);
      changed = true;
      return { ...message, peerReadState: 'read' as const };
    });
    if (changed) updates[key] = { ...page, messages };
  }
  if (Object.keys(updates).length) useEMobile.setState({ histories: { ...histories, ...updates } });
}

function applyUnread(unread?: Record<string, number>, version?: number) {
  if (!unread || version === undefined) return;
  useEMobile.setState((state) => (version >= state.unreadVersion ? { unread, unreadVersion: version } : {}));
}

function applyEvents(events: OldMessage[]) {
  const { targets, histories, selected, sourceAnchor } = useEMobile.getState();
  const nextTargets = { ...targets };
  const nextHistories = { ...histories };
  const unknown = new Map<string, OldMessage>();
  let nextSelected = selected;
  let nextSourceAnchor = sourceAnchor;
  for (const item of events) {
    const key = targetKey(item);
    const old = nextTargets[key];
    const notification = item.isNotification || old?.isNotification;
    if (notification && (item.outgoing || (!item.isNotification && item.senderId !== item.targetId))) continue;
    if ((!old || old.unresolved || (item.isNotification && !old.isNotification)) && !item.pending) unknown.set(key, item);
    const timestamp = item.timestamp ?? item.receivedAt;
    const unresolved = !notification && !item.isGroup && (old?.unresolved || (!old && !item.pending));
    const fallbackTitle = item.isGroup ? '旧群聊' : unresolved ? '旧端会话' : '旧联系人';
    const previousNotification = old?.isNotification ? old : undefined;
    const prevTs = previousNotification ? (previousNotification.timestamp ?? 0) : 0;
    const prevTargetTs = old?.timestamp ?? 0;
    const target: OldTarget = {
      ...old,
      targetId: item.targetId, isGroup: item.isGroup,
      title: notification ? (previousNotification ? previousNotification.title : '应用通知') : old?.title ?? fallbackTitle,
      unresolved: unresolved || undefined,
      ...(notification ? {
        isNotification: true as const, zulipUserId: undefined, avatarGeneration: undefined,
        summary: !previousNotification || timestamp >= prevTs
          ? item.card?.title || item.text || item.card?.description || previousNotification?.summary
          : previousNotification.summary,
        notificationPreview: previousNotification?.notificationPreview,
        notificationLink: previousNotification && timestamp <= prevTs ? previousNotification.notificationLink : undefined,
      } : {
        summary: !old || (old.summary === '' ? timestamp > prevTargetTs : timestamp >= prevTargetTs)
          ? oldMessageSummary(item)
          : old.summary,
        notificationLink: undefined,
      }),
      listed: true,
      timestamp: Math.max(old?.timestamp ?? 0, timestamp),
    };
    nextTargets[key] = target;
    if (notification && nextSelected === key) {
      nextSelected = SYSTEM_NOTIFICATIONS_KEY;
      nextSourceAnchor = null;
    }
    let page = nextHistories[key] ?? WINDOW;
    if (notification && !old?.isNotification) page = resetNotificationHistory(page, item.targetId);
    nextHistories[key] = { ...page, messages: merge(target, page.messages, [item], true), emptyConfirmed: false };
  }
  useEMobile.setState({
    targets: nextTargets, histories: nextHistories,
    ...(nextSelected !== selected ? { selected: nextSelected, sourceAnchor: nextSourceAnchor } : {}),
  });
  for (const item of unknown.values()) void resolveTarget(item);
}

export async function markOldRead(key: string, sequence: number): Promise<void> {
  const state = useEMobile.getState();
  const target = state.targets[key];
  const current = identity;
  const { phase, generation } = state.status;
  if (key === SYSTEM_NOTIFICATIONS_KEY || !target || !current || phase !== 'ready' || !generation) return;
  const active = markReadInFlight.get(key);
  if (active && active.sequence >= sequence) return;
  const inFlight = { sequence };
  markReadInFlight.set(key, inFlight);
  try {
    const result = await call<UnreadSnapshot & { generation: string }>({
      op: 'markRead', targetId: target.targetId, isGroup: target.isGroup, generation, sequence,
    }, current.signal);
    if (useEMobile.getState().status.generation === result.generation) {
      applyUnread(result.unread, result.unreadVersion);
    }
  } catch (error) {
    if (error instanceof ApiError && error.code === 'EMOBILE_BINDING_CHANGED') report(error, current);
  } finally {
    if (markReadInFlight.get(key) === inFlight) markReadInFlight.delete(key);
  }
}

async function resolveTarget(item: Pick<OldTarget, 'targetId' | 'isGroup'>) {
  const current = identity;
  const { status } = useEMobile.getState();
  const lookup = JSON.stringify([status.bindingEpoch, status.connection, status.generation, targetKey(item)]);
  if (!current || resolvingTargets.has(lookup)) return;
  resolvingTargets.add(lookup);
  try {
    const result = await call<{ items: OldTarget[]; generation: string }>({
      op: 'resolve', targetId: item.targetId, isGroup: item.isGroup,
    }, current.signal);
    if (status.generation === result.generation && sameSession(status, useEMobile.getState().status)) remember(result.items, true);
  } catch (error) {
    if (sameSession(status, useEMobile.getState().status) && error instanceof ApiError && error.code === 'EMOBILE_BINDING_CHANGED') {
      report(error, current);
    }
  } finally {
    resolvingTargets.delete(lookup);
  }
}

function remember(items: OldTarget[], listed: boolean) {
  useEMobile.setState((state) => {
    const targets = { ...state.targets };
    const histories = { ...state.histories };
    let selected = state.selected;
    let sourceAnchor = state.sourceAnchor;
    for (const target of items) {
      const key = targetKey(target);
      const previous = targets[key];
      const previousNotification = previous?.isNotification ? previous : undefined;
      const keepApplication = Boolean(previousNotification && !target.isNotification);
      const notification = Boolean(previousNotification || target.isNotification === true);
      const prevTs = previousNotification ? (previousNotification.timestamp ?? 0) : 0;
      const prevTargetTs = previous?.timestamp ?? 0;
      const nextTs = target.timestamp ?? 0;
      const incomingPreview = target.isNotification && target.notificationPreview !== undefined
        ? target.notificationPreview.trim() : undefined;
      const incomingLink = target.isNotification && target.notificationLink !== undefined
        ? target.notificationLink.trim() : undefined;
      const keepOlderSummary = keepApplication || (prevTs > nextTs && Boolean(previousNotification?.summary));
      const keepOlderPreview = keepApplication || (prevTs > nextTs && Boolean(previousNotification?.notificationPreview));
      const samePreview = incomingPreview === undefined || incomingPreview === (previousNotification?.notificationPreview ?? '');
      const nextLink = !notification ? undefined
        : keepApplication || (previousNotification && prevTs > nextTs) ? previousNotification?.notificationLink
          : !previousNotification || nextTs > prevTs ? incomingLink || undefined
            : incomingLink !== undefined ? incomingLink || undefined
              : samePreview ? previousNotification.notificationLink : undefined;
      targets[key] = {
        ...(keepApplication && previousNotification ? previousNotification : target),
        ...(notification ? {
          isNotification: true as const, zulipUserId: undefined, avatarGeneration: undefined,
          targetType: target.isNotification ? target.targetType ?? previousNotification?.targetType : previousNotification?.targetType,
          summary: keepOlderSummary ? previousNotification?.summary
            : target.summary || previousNotification?.summary,
          notificationPreview: keepOlderPreview ? previousNotification?.notificationPreview
            : incomingPreview ?? previousNotification?.notificationPreview,
          notificationLink: nextLink,
        } : {
          summary: prevTargetTs > nextTs && previous?.summary !== undefined
            ? previous.summary
            : target.summary !== undefined
              ? target.summary
              : previous?.summary,
          notificationLink: undefined,
        }),
        unresolved: undefined,
        listed: listed || previous?.listed,
        timestamp: Math.max(previous?.timestamp ?? 0, target.timestamp ?? 0) || null,
      };
      if (selected === key && targets[key].isNotification) {
        selected = SYSTEM_NOTIFICATIONS_KEY;
        sourceAnchor = null;
      }
      const page = histories[key];
      if (page && notificationHistoryType(targets[key]) !== notificationHistoryType(previous)) {
        histories[key] = resetNotificationHistory(page, target.targetId);
      }
    }
    return {
      targets, histories,
      ...(selected !== state.selected ? { selected, sourceAnchor } : {}),
    };
  });
}

async function listen(start: Status, current: AbortController, stream: AbortController) {
  let status = start;
  try {
    while (!stream.signal.aborted && status.phase === 'ready') {
      const active = useEMobile.getState().activeTarget;
      useEMobile.setState({ histories: {}, cursor: null, listLoading: false });
      await loadOldConversations(false, stream.signal);
      if (active) await loadOldHistory(active, false, stream.signal);
      let gap = false;
      while (!gap && status.phase === 'ready') {
        const page: Status & UnreadSnapshot & { gap: boolean; events: OldMessage[]; peerReceipts?: PeerReceipt[] } = await call({
          op: 'events', connection: status.connection,
          generation: status.generation, sequence: status.sequence,
          unreadVersion: useEMobile.getState().unreadVersion,
        }, stream.signal);
        if (!sameSession(status, useEMobile.getState().status) || identity !== current) return;
        gap = page.gap || !sameSession(status, page);
        status = page;
        if (!gap && page.phase === 'ready') {
          if (page.peerReceipts?.length) applyPeerReceipts(page.peerReceipts);
          if (page.events.length) applyEvents(page.events);
        }
        applyStatus(status);
        if (!gap) applyUnread(page.unread, page.unreadVersion);
      }
    }
  } catch (error) {
    if (stream.signal.aborted || identity !== current) return;
    if (error instanceof ApiError && error.code === 'EMOBILE_NOT_CONNECTED') {
      try {
        applyStatus(await call<Status>(undefined, current.signal));
      } catch (failure) {
        report(failure, current);
      }
    } else report(error, current);
  }
}

export async function loadOldConversations(more: boolean, signal = identity?.signal) {
  const state = useEMobile.getState();
  if (state.status.phase !== 'ready' || state.listLoading || (more && state.cursor === null)) return;
  useEMobile.setState({ listLoading: true, listFailed: false });
  try {
    const result = await call<UnreadSnapshot & { items: OldTarget[]; nextCursor: Cursor | null; generation: string }>({
      op: 'conversations', cursor: more ? state.cursor : undefined,
    }, signal);
    if (state.status.generation !== result.generation || !sameSession(state.status, useEMobile.getState().status)) return;
    remember(result.items, true);
    applyUnread(result.unread, result.unreadVersion);
    useEMobile.setState({ cursor: result.nextCursor });
  } catch {
    if (signal && !signal.aborted && sameSession(state.status, useEMobile.getState().status)) useEMobile.setState({ listFailed: true });
  } finally {
    if (signal && !signal.aborted && sameSession(state.status, useEMobile.getState().status)) useEMobile.setState({ listLoading: false });
  }
}

export async function loadOldHistory(key: string, more: boolean, signal = identity?.signal) {
  const state = useEMobile.getState();
  const target = state.targets[key];
  const page = state.histories[key] ?? WINDOW;
  if (key === SYSTEM_NOTIFICATIONS_KEY || !target || state.status.phase !== 'ready' || page.loading || (more && page.cursor === null)) return;
  const requestedType = notificationHistoryType(target);
  const currentTarget = () => {
    const live = useEMobile.getState();
    const latest = live.targets[key];
    return sameSession(state.status, live.status) && notificationHistoryType(latest) === requestedType ? latest : undefined;
  };
  const setPage = (history: History) => useEMobile.setState((current) => ({
    histories: { ...current.histories, [key]: history },
  }));
  setPage({ ...page, loading: true, failed: false });
  const current = () => useEMobile.getState().histories[key] ?? WINDOW;
  try {
    const result = await call<{
      items: OldMessage[]; nextCursor: Cursor | null; emptyConfirmed: boolean;
      coversFrom: number | null; generation: string; omitted?: number; targetType?: number;
    }>({
      op: 'history', targetId: target.targetId, isGroup: target.isGroup, cursor: more ? page.cursor : undefined,
    }, signal);
    const latest = currentTarget();
    if (state.status.generation !== result.generation || !latest) return;
    const applicationRow = !latest.isNotification && result.items.some((item) => item.isNotification && targetKey(item) === key);
    const returnedType = result.targetType ?? (applicationRow ? 0 : requestedType);
    if (returnedType !== null && returnedType !== requestedType) {
      remember([{
        ...latest, isNotification: true, targetType: returnedType, title: latest.isNotification ? latest.title : '应用通知',
      }], latest.listed === true);
      if (!latest.isNotification) void resolveTarget(latest);
      return;
    }
    const existing = current();
    const refreshing = !more && existing.loaded;
    const messages = merge(latest, existing.messages, result.items);
    setPage({
      messages,
      cursor: refreshing && existing.messages.length > 0 ? existing.cursor : result.nextCursor,
      loaded: true, loading: false, failed: false,
      emptyConfirmed: !more && messages.length === 0 && result.emptyConfirmed,
      coversFrom: more || refreshing ? existing.coversFrom ?? result.coversFrom : result.coversFrom,
      omitted: refreshing ? Math.max(existing.omitted, result.omitted ?? 0) : (more ? existing.omitted : 0) + (result.omitted ?? 0),
    });
  } catch (error) {
    if (signal && !signal.aborted && currentTarget()) {
      setPage({ ...current(), loading: false, failed: true });
      if (error instanceof ApiError && error.code === 'EMOBILE_TARGET_ROUTE_CHANGED') void resolveTarget(target);
    }
  }
}

export async function resolveOldPeer(zulipUserId: number): Promise<{ target?: OldTarget; channel: Channel | null }> {
  const status = useEMobile.getState().status;
  if (status.phase !== 'ready') return { channel: null };
  try {
    const result = await call<{ items: OldTarget[]; generation: string; channel: Channel | null }>({ op: 'peer', zulipUserId });
    if (useEMobile.getState().status.generation !== result.generation) return { channel: null };
    const targets = useEMobile.getState().targets;
    const target = result.items.find((item) => !item.isGroup && !item.isNotification
      && !targets[targetKey(item)]?.isNotification && item.zulipUserId === zulipUserId);
    if (target) remember([target], false);
    return { target, channel: result.channel };
  } catch (error) {
    if (error instanceof ApiError || (error instanceof DOMException && error.name === 'AbortError')) return { channel: null };
    throw error;
  }
}

export async function searchOld(query: string, signal: AbortSignal) {
  const result = await call<{ items: OldTarget[]; generation: string }>({ op: 'search', query }, signal);
  if (useEMobile.getState().status.generation !== result.generation) return [];
  remember(result.items, false);
  return result.items;
}

export async function sendOld(target: OldTarget, text: string, messageId: string, replyKey?: string) {
  const current = identity;
  const status = useEMobile.getState().status;
  if (!current || status.phase !== 'ready') {
    throw new ApiError(409, 'EMOBILE_NOT_CONNECTED', '旧端未连接。');
  }
  const result = await call<{ messageId: string; generation: string; text: string }>({
    op: 'send', connection: status.connection, generation: status.generation,
    targetId: target.targetId, isGroup: target.isGroup, text, messageId, replyKey,
  }, current.signal).catch((error: unknown) => {
    if (error instanceof ApiError) {
      if (error.code === 'EMOBILE_BINDING_CHANGED') report(error, current);
      if (error.status < 500 || error.code === 'EMOBILE_UNAVAILABLE' || error.code === 'EMOBILE_SEND_UNCONFIRMED') throw error;
    }
    if (current.signal.aborted) throw error;
    throw new ApiError(503, 'EMOBILE_SEND_UNCONFIRMED', '发送结果待确认。');
  });
  if (useEMobile.getState().status.generation !== result.generation) {
    throw new ApiError(503, 'EMOBILE_SEND_UNCONFIRMED', '发送结果待确认。');
  }
  pendingMessage(target, result.messageId, result.text);
}

function pendingMessage(target: OldTarget, messageId: string, content: string | NonNullable<OldMessage['attachment']>) {
  const key = targetKey(target);
  const messages = useEMobile.getState().histories[key]?.messages ?? [];
  if (messages.some((message) => message.outgoing && (message.originalId === messageId || message.aliases.includes(messageId)))) return;
  applyEvents([{
    key: 'pending:' + messageId, originalId: messageId, aliases: [], mergedKeys: [],
    targetId: target.targetId, isGroup: target.isGroup, senderId: null, outgoing: true, timestamp: null,
    receivedAt: Date.now(), pending: true,
    ...(typeof content === 'string'
      ? { kind: 'text', text: content }
      : { kind: content.kind, text: null, attachment: content }),
  }]);
}

export async function sendOldMedia(key: string, id: string, composerSignal: AbortSignal) {
  const draft = useEMobile.getState().draftSends[key];
  const current = identity;
  if (!draft?.media || draft.id !== id || !current) {
    throw new ApiError(409, 'EMOBILE_NOT_CONNECTED', '旧端未连接。');
  }
  const controller = new AbortController();
  const cancel = () => controller.abort();
  const signals = [current.signal, composerSignal];
  for (const signal of signals) {
    if (signal.aborted) cancel();
    else signal.addEventListener('abort', cancel, { once: true });
  }
  try {
    await sendMediaParts(key, draft, draft.media, controller.signal);
  } finally {
    for (const signal of signals) signal.removeEventListener('abort', cancel);
  }
}

async function digestMedia(blob: Blob): Promise<string> {
  return sha256Hex(await blob.arrayBuffer());
}

async function makeImageThumbnail(file: File): Promise<Blob> {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, 192 / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(bitmap.width * scale));
  canvas.height = Math.max(1, Math.round(bitmap.height * scale));
  canvas.getContext('2d')!.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  const blob = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.82));
  if (!blob) throw new ApiError(422, 'EMOBILE_IMAGE_PREVIEW_FAILED', '无法生成图片缩略图。');
  return blob;
}

async function sendMediaParts(key: string, draft: DraftSend, media: MediaSend, active: AbortSignal) {
  const { id } = draft;
  const { files, connection, generation, target, replyKey } = media;
  const text = draft.text.trim();
  const ensureCurrent = () => {
    if (active.aborted) throw new DOMException('Cancelled', 'AbortError');
    const { status, draftSends } = useEMobile.getState();
    if (status.connection !== connection || status.generation !== generation || draftSends[key]?.id !== id) {
      throw new ApiError(409, 'EMOBILE_MEDIA_PROGRESS_LOST', '连接已变化，发送结果待确认。');
    }
  };
  const update = (changes: Partial<MediaSend>) => {
    ensureCurrent();
    useEMobile.setState(({ draftSends }) => {
      const entry = draftSends[key];
      if (!entry?.media) return {};
      return { draftSends: { ...draftSends, [key]: { ...entry, media: { ...entry.media, ...changes } } } };
    });
  };
  const partIsUnconfirmed = (error: unknown) =>
    error instanceof ApiError && error.code === 'EMOBILE_MEDIA_PART_UNCONFIRMED';
  ensureCurrent();
  let actionId = media.actionId;
  let thumbnails = media.thumbnails;
  if (!actionId) {
    const manifest = [];
    thumbnails = [];
    for (const { file } of files) {
      ensureCurrent();
      const thumbnail = file.type.startsWith('image/') ? await makeImageThumbnail(file) : null;
      thumbnails.push(thumbnail);
      manifest.push({
        name: file.name, size: file.size, contentType: file.type || 'application/octet-stream',
        digest: await digestMedia(file),
        inlineThumbnail: thumbnail ? { size: thumbnail.size, digest: await digestMedia(thumbnail) } : undefined,
      });
    }
    ensureCurrent();
    ({ actionId } = await call<{ actionId: string }>({
      op: 'prepareMedia', connection, generation, targetId: target.targetId, isGroup: target.isGroup,
      replyKey, text: text || undefined, files: manifest,
    }, active));
    update({ actionId, thumbnails });
  }
  let textUnconfirmed = media.textUnconfirmed ?? false;
  if (text && !media.textQueued && !textUnconfirmed) {
    ensureCurrent();
    try {
      const result = await call<{ messageId: string; text: string }>({
        op: 'submitMediaText', connection, generation, actionId, text,
      }, active);
      update({ textQueued: true });
      pendingMessage(target, result.messageId, result.text);
    } catch (error) {
      if (!partIsUnconfirmed(error)) throw error;
      textUnconfirmed = true;
      update({ textUnconfirmed });
    }
  }
  const next = media.nextFile ?? 0;
  let unconfirmedFiles = media.unconfirmedFiles ?? 0;
  for (const [index, { file }] of files.entries()) {
    if (index < next) continue;
    ensureCurrent();
    const thumbnail = thumbnails?.[index];
    try {
      const { data } = await requestWithResponse<{ messageId: string; generation: string }>({
        url: IM_CLIENT_PREFIX + '/emobile/upload', method: 'POST',
        rawBody: thumbnail ? new Blob([file, thumbnail]) : file, signal: active,
        headers: {
          'Content-Type': 'application/octet-stream', 'X-EMobile-Connection': connection,
          'X-EMobile-Generation': generation, 'X-EMobile-Action': actionId, 'X-EMobile-Index': String(index),
        },
      });
      ensureCurrent();
      if (data?.generation !== generation || typeof data.messageId !== 'string' || !data.messageId) {
        throw new ApiError(409, 'EMOBILE_MEDIA_UNCONFIRMED', '附件发送结果待确认。');
      }
      pendingMessage(target, data.messageId, file.type.startsWith('image/')
        ? { kind: 'image', hasOriginal: false, hasThumbnail: false }
        : { kind: 'file', name: file.name, size: file.size });
    } catch (error) {
      if (!partIsUnconfirmed(error)) throw error;
      unconfirmedFiles += 1;
    }
    update({ nextFile: index + 1, unconfirmedFiles });
  }
  if (textUnconfirmed || unconfirmedFiles) {
    update({ finished: true });
    throw new ApiError(409, 'EMOBILE_MEDIA_UNCONFIRMED', '部分发送结果待确认。');
  }
}
