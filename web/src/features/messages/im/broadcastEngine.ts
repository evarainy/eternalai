import { downloadFileArtifactAsFile } from '../../../api/chatUpload';
import { ApiError } from '../../../api/mutator';
import { readJob } from '../../../api/selfCheck';
import { currentIdentityPending } from '../../../app/identity';
import { isRecord } from '../../../contracts/runtimeProjection';
import { parseSheetFillResult } from '../../../contracts/sheetFillResult';
import { randomUuid } from '../../../shared/lib/randomUuid';
import { useAuthStore } from '../../../stores/authStore';
import type { BroadcastArtifactRef } from '../../../stores/imBroadcastHandoff';
import {
  precomputeOldMedia,
  resolveOldPeerStrict,
  sendOldDirect,
  sendOldMediaDirect,
  targetKey,
  useEMobile,
} from '../emobile/store';
import type { Channel, OldSessionScope, OldTarget, PrecomputedOldMedia } from '../emobile/store';
import { messageLength } from '../zulip/forward';
import {
  UnconfirmedResult,
  ensureDirect,
  sendMessage,
  uploadAttachment,
  useImStore,
} from '../zulip/imStore';
import type { ImState } from '../zulip/imStore';
import { workspaceRows } from './interop';
import { userDept, userTitle } from './viewModel';

export const MAX_BROADCAST_RECIPIENTS = 80;
export const OLD_MAX_FILES = 10;
export const OLD_MAX_FILE_BYTES = 20 * 1024 * 1024;
export const OLD_MAX_TEXT_LENGTH = 10_000;
const PREFLIGHT_CONCURRENCY = 3;

export type CandidateCategory = 'paired' | 'old_only' | 'pending_identity' | 'excluded';

export interface BroadcastCandidate {
  /** 规范唯一键：`person:<zulipUserId>` 或 `old-peer:<peerKey>`。 */
  readonly id: string;
  readonly kind: 'person' | 'old_only';
  readonly name: string;
  readonly subtitle?: string;
  readonly zulipUserId?: number;
  readonly oldTarget?: OldTarget;
  readonly peerKey?: string;
  readonly recentRank: number;
}

export interface PendingIdentityItem {
  readonly key: string;
  readonly title: string;
  readonly reason: string;
}

export interface CandidatePool {
  readonly selectable: readonly BroadcastCandidate[];
  readonly pendingIdentity: readonly PendingIdentityItem[];
}

export interface BroadcastDraftArtifact {
  readonly artifactId: string;
  readonly filename: string;
  readonly jobId?: string;
  readonly selected: boolean;
}

export interface BroadcastPayloadDraft {
  readonly text: string;
  readonly artifacts: readonly BroadcastDraftArtifact[];
  readonly localFiles: readonly File[];
}

export interface FrozenImSnapshot {
  readonly phase: ImState['phase'];
  readonly session: number;
  readonly selfId: number;
  readonly imUserId: string | null;
}

export interface FrozenOldSnapshot {
  readonly probed: boolean;
  readonly phase: ReturnType<typeof useEMobile.getState>['status']['phase'];
  readonly scope: OldSessionScope;
}

export interface FrozenBatchSnapshot {
  readonly authGeneration: number;
  readonly im: FrozenImSnapshot;
  readonly old: FrozenOldSnapshot;
}

export type PreflightTargetStatus = 'ready' | 'blocked';

export interface PreflightRecipient {
  readonly id: string;
  readonly name: string;
  readonly subtitle?: string;
  readonly status: PreflightTargetStatus;
  readonly channel?: Channel;
  readonly zulipUserId?: number;
  readonly oldTarget?: OldTarget;
  readonly peerKey?: string;
  readonly reason?: string;
}

export interface BroadcastExecutionPlan {
  readonly snapshot: FrozenBatchSnapshot;
  readonly text: string;
  readonly selectedArtifacts: readonly BroadcastArtifactRef[];
  readonly localFiles: readonly File[];
  readonly recipients: readonly PreflightRecipient[];
  readonly newCount: number;
  readonly oldCount: number;
  readonly warnings: readonly string[];
}

export interface PreflightResult {
  readonly recipients: readonly PreflightRecipient[];
  readonly readyRecipients: readonly PreflightRecipient[];
  readonly blockedRecipients: readonly PreflightRecipient[];
  readonly newCount: number;
  readonly oldCount: number;
  readonly payloadErrors: readonly string[];
  readonly warnings: readonly string[];
  readonly abortedReason?: string;
  readonly plan: BroadcastExecutionPlan | null;
}

export type RecipientDeliveryStatus = 'pending' | 'sending' | 'sent' | 'failed' | 'unconfirmed';

export interface RecipientDeliveryRecord {
  readonly recipient: PreflightRecipient;
  readonly status: RecipientDeliveryStatus;
  readonly detail?: string;
  readonly errorCode?: string;
  readonly committedParts?: {
    readonly textQueued: boolean;
    readonly filesQueued: number;
  };
}

export type ExecutionPhase =
  | 'preparing_artifacts'
  | 'preparing_zulip'
  | 'preparing_old'
  | 'sending'
  | 'paused_identity'
  | 'paused_hidden'
  | 'completed'
  | 'stopped';

export interface BroadcastExecutionProgress {
  readonly phase: ExecutionPhase;
  readonly statusText: string;
  readonly stopReason?: string;
  readonly records: readonly RecipientDeliveryRecord[];
  readonly currentIndex: number | null;
}

export interface ExecutionGateHooks {
  readonly waitIfIdentityPending: (
    signal: AbortSignal,
    onPauseChange: (paused: boolean) => void,
  ) => Promise<void>;
  readonly waitUntilVisible: (
    signal: AbortSignal,
    onPauseChange: (paused: boolean) => void,
  ) => Promise<void>;
}

export class BroadcastStopError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = 'BroadcastStopError';
    this.code = code;
  }
}

class BroadcastPrepareError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = 'BroadcastPrepareError';
    this.code = code;
  }
}

/* ---------- 校验与格式化纯函数 ---------- */

export function isValidOldFilename(name: string): boolean {
  if (name.length < 1 || name.length > 255) return false;
  for (let i = 0; i < name.length; i += 1) {
    const code = name.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f || code === 0x2f || code === 0x5c) {
      return false;
    }
  }
  return true;
}

/** Zulip 12.3 链接显示名清洗：移除 `[` `]`、反斜杠与换行符。 */
export function sanitizeZulipLinkName(name: string): string {
  const cleaned = name.replace(/[[\]\\\r\n]/g, '').trim();
  return cleaned || '附件';
}

function normalizeZulipText(raw: string): string {
  return raw.replace(/^\n+/, '').replace(/\s+$/, '');
}

function closeUnclosedCodeFence(text: string): string {
  let openChar: '`' | '~' | null = null;
  let openLen = 0;
  for (const line of text.split(/\r?\n/)) {
    if (openChar === null) {
      const match = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
      if (match) {
        const fence = match[1]!;
        const info = match[2] ?? '';
        const ch = fence[0] as '`' | '~';
        if (ch === '`' && info.includes('`')) continue;
        openChar = ch;
        openLen = fence.length;
      }
    } else {
      const closeRe = openChar === '`'
        ? new RegExp(`^ {0,3}\`{${openLen},}[ \\t]*$`)
        : new RegExp(`^ {0,3}~{${openLen},}[ \\t]*$`);
      if (closeRe.test(line)) {
        openChar = null;
        openLen = 0;
      }
    }
  }
  if (openChar === null) return text;
  return `${text}\n${openChar.repeat(openLen)}`;
}

export function composeZulipBroadcastContent(
  rawText: string,
  uploadedLinks: readonly { readonly filename: string; readonly url: string }[],
): string {
  const links = uploadedLinks.map(({ filename, url }) => `[${sanitizeZulipLinkName(filename)}](${url})`);
  const normalized = normalizeZulipText(rawText);
  if (!normalized) return links.join('\n');
  if (links.length === 0) return normalized;
  return `${closeUnclosedCodeFence(normalized)}\n${links.join('\n')}`;
}

/* ---------- 单聊候选人资格投影与去重 ---------- */

function preferOldAlias(current: OldTarget | undefined, incoming: OldTarget): OldTarget {
  if (!current) return incoming;
  const currentDirect = !current.targetId.includes(',');
  const incomingDirect = !incoming.targetId.includes(',');
  if (currentDirect !== incomingDirect) return incomingDirect ? incoming : current;
  return (incoming.timestamp ?? 0) >= (current.timestamp ?? 0) ? incoming : current;
}

/**
 * 统一的单聊候选人资格投影：
 * - 硬性排除：所有群聊/多人 DM、通知、unresolved、本人、Bot、非活跃用户；
 * - 带 `zulipUserId` 的旧端目标绝不降级为 `old_only`；
 * - 旧端目标须命中当前 `status.generation` 且 `peerKey` 非空且 `!zulipMappingPending`；
 * - `workspaceRows` 仅用于提供近期单聊排序，不作身份权威。
 */
export function buildBroadcastCandidates(
  imState: ImState,
  oldState: ReturnType<typeof useEMobile.getState>,
  extraOldTargets: readonly OldTarget[] = [],
  ownAgentBots?: ReadonlySet<number>,
): CandidatePool {
  const recentByZulipId = new Map<number, number>();
  const recentByPeerKey = new Map<string, number>();
  const rows = workspaceRows(imState, oldState, ownAgentBots);
  rows.forEach((row, rank) => {
    if (row.isGroup || row.isNotification) return;
    if (row.origin === 'new') {
      const conv = imState.conversations[row.key];
      if (conv?.kind === 'dm' && conv.userIds.length === 1) {
        const uid = conv.userIds[0]!;
        if (!recentByZulipId.has(uid)) recentByZulipId.set(uid, rank);
      }
      return;
    }
    if (row.origin === 'old') {
      const t = row.target;
      if (t.isGroup || t.isNotification || t.unresolved || t.isSelf) return;
      if (t.zulipUserId !== undefined) {
        if (!recentByZulipId.has(t.zulipUserId)) recentByZulipId.set(t.zulipUserId, rank);
      } else if (t.peerKey && t.peerKeyGeneration === oldState.status.generation) {
        if (!recentByPeerKey.has(t.peerKey)) recentByPeerKey.set(t.peerKey, rank);
      }
    }
  });

  const selectableById = new Map<string, BroadcastCandidate>();
  const pendingByKey = new Map<string, PendingIdentityItem>();

  if (imState.phase === 'ready') {
    for (const user of Object.values(imState.users)) {
      if (!user || user.user_id === imState.selfId || user.is_bot || !user.is_active) continue;
      const id = `person:${user.user_id}`;
      const org = [userDept(imState, user.user_id), userTitle(imState, user.user_id)]
        .filter(Boolean)
        .join(' · ');
      selectableById.set(id, {
        id,
        kind: 'person',
        name: user.full_name,
        subtitle: org || undefined,
        zulipUserId: user.user_id,
        recentRank: recentByZulipId.get(user.user_id) ?? Infinity,
      });
    }
  }

  const oldMap = new Map<string, OldTarget>();
  for (const item of extraOldTargets) {
    const k = targetKey(item);
    oldMap.set(k, oldState.targets[k] ?? item);
  }
  for (const [k, item] of Object.entries(oldState.targets)) {
    oldMap.set(k, item);
  }

  const currentGeneration = oldState.status.phase === 'ready' ? oldState.status.generation : null;
  for (const [k, target] of oldMap) {
    if (target.isGroup || target.isNotification || target.unresolved || target.isSelf) continue;

    if (target.zulipUserId !== undefined) {
      if (imState.phase !== 'ready' || !imState.users[target.zulipUserId]) {
        if (target.listed || extraOldTargets.some((item) => targetKey(item) === k)) {
          pendingByKey.set(k, {
            key: k,
            title: target.title,
            reason: '新版 IM 用户信息尚未就绪，暂不可选',
          });
        }
        continue;
      }
      const user = imState.users[target.zulipUserId]!;
      if (user.user_id === imState.selfId || user.is_bot || !user.is_active) continue;
      const id = `person:${user.user_id}`;
      const existing = selectableById.get(id);
      if (existing) {
        const validCurrentOld = currentGeneration !== null
          && target.peerKeyGeneration === currentGeneration
          && Boolean(target.peerKey);
        selectableById.set(id, {
          ...existing,
          oldTarget: validCurrentOld ? preferOldAlias(existing.oldTarget, target) : existing.oldTarget,
          peerKey: validCurrentOld ? (target.peerKey ?? existing.peerKey) : existing.peerKey,
          recentRank: Math.min(existing.recentRank, recentByZulipId.get(user.user_id) ?? Infinity),
        });
      }
      continue;
    }

    if (target.zulipMappingPending === true) {
      pendingByKey.set(k, {
        key: k,
        title: target.title,
        reason: '身份映射未就绪，暂不可选',
      });
      continue;
    }

    if (
      currentGeneration === null
      || target.peerKeyGeneration !== currentGeneration
      || !target.peerKey
    ) {
      if (target.listed || extraOldTargets.some((item) => targetKey(item) === k)) {
        pendingByKey.set(k, {
          key: k,
          title: target.title,
          reason: oldState.status.phase === 'ready'
            ? '旧端连接代次已更新，正在重新确认身份'
            : '旧端未就绪，暂不可选',
        });
      }
      continue;
    }

    const id = `old-peer:${target.peerKey}`;
    const existing = selectableById.get(id);
    const chosen = preferOldAlias(existing?.oldTarget, target);
    selectableById.set(id, {
      id,
      kind: 'old_only',
      name: chosen.title,
      subtitle: '仅旧版 IM',
      oldTarget: chosen,
      peerKey: target.peerKey,
      recentRank: Math.min(existing?.recentRank ?? Infinity, recentByPeerKey.get(target.peerKey) ?? Infinity),
    });
  }

  const selectable = [...selectableById.values()].sort((a, b) => (
    a.recentRank - b.recentRank
    || a.name.localeCompare(b.name, 'zh-Hans-CN')
    || a.id.localeCompare(b.id)
  ));
  return {
    selectable,
    pendingIdentity: [...pendingByKey.values()],
  };
}

export function filterBroadcastCandidates(
  candidates: readonly BroadcastCandidate[],
  query: string,
  imState: ImState,
): readonly BroadcastCandidate[] {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return candidates;
  return candidates.filter((candidate) => {
    const parts = [candidate.name, candidate.subtitle ?? ''];
    if (candidate.zulipUserId !== undefined) {
      parts.push(userDept(imState, candidate.zulipUserId) ?? '', userTitle(imState, candidate.zulipUserId) ?? '');
    }
    const haystack = parts.join(' ').toLowerCase();
    return words.every((word) => haystack.includes(word));
  });
}

/* ---------- 快照冻结与预检 ---------- */

function sameOldScope(left: OldSessionScope, right: OldSessionScope): boolean {
  return left.bindingEpoch === right.bindingEpoch
    && left.connection === right.connection
    && left.generation === right.generation;
}

export function captureFrozenSnapshot(): FrozenBatchSnapshot {
  const auth = useAuthStore.getState();
  const im = useImStore.getState();
  const old = useEMobile.getState();
  return {
    authGeneration: auth.generation,
    im: {
      phase: im.phase,
      session: im.session,
      selfId: im.selfId,
      imUserId: im.identity?.im_user_id ?? null,
    },
    old: {
      probed: old.probed,
      phase: old.status.phase,
      scope: {
        bindingEpoch: old.status.bindingEpoch,
        connection: old.status.connection,
        generation: old.status.generation,
      },
    },
  };
}

function preflightSnapshotDrifted(
  before: FrozenBatchSnapshot,
  after: FrozenBatchSnapshot,
  hasPersonCandidates: boolean,
): boolean {
  if (before.authGeneration !== after.authGeneration) return true;
  if (
    before.old.probed !== after.old.probed
    || before.old.phase !== after.old.phase
    || !sameOldScope(before.old.scope, after.old.scope)
  ) {
    return true;
  }
  if (!hasPersonCandidates) return false;
  return (
    before.im.phase !== after.im.phase
    || before.im.session !== after.im.session
    || before.im.selfId !== after.im.selfId
    || before.im.imUserId !== after.im.imUserId
  );
}

function preflightFatalReason(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 429) {
      return '旧端路由核对触发频率限制（429），已暂停预检，请稍后重新核对。';
    }
    if (error.status === 401 || error.code === 'authentication_required' || error.code === 'identity_changed') {
      return '登录身份已失效或变化，已暂停预检，请重新登录后再试。';
    }
    if (error.code === 'EMOBILE_BINDING_CHANGED') {
      return '旧端绑定状态已变化，已暂停预检，请重新核对。';
    }
    if (error.code === 'EMOBILE_NOT_CONNECTED' || error.code === 'EMOBILE_CONNECTION_CHANGED') {
      return '旧端连接状态已变化，已暂停预检，请重新核对。';
    }
    return error.message || '旧端路由核对发生异常，已暂停预检。';
  }
  return '旧端路由核对未能完成，已暂停预检，请稍后重试。';
}

function resolveCurrentOldOnlyTarget(
  candidate: BroadcastCandidate,
  generation: string,
): OldTarget | null {
  const targets = useEMobile.getState().targets;
  const fromStore = candidate.oldTarget ? targets[targetKey(candidate.oldTarget)] : undefined;
  const target = fromStore ?? candidate.oldTarget;
  if (
    !target
    || target.isGroup
    || target.isNotification
    || target.unresolved
    || target.isSelf
    || target.zulipMappingPending === true
    || target.zulipUserId !== undefined
    || target.peerKeyGeneration !== generation
    || !target.peerKey
    || (candidate.peerKey !== undefined && target.peerKey !== candidate.peerKey)
  ) {
    return null;
  }
  return target;
}

/**
 * 新鲜只读预检：无跨轮缓存，并发度 3，支持取消，预检起止冻结并核对快照。
 */
export async function runBroadcastPreflight(
  candidates: readonly BroadcastCandidate[],
  payload: BroadcastPayloadDraft,
  signal: AbortSignal,
): Promise<PreflightResult> {
  const uniqueCandidates: BroadcastCandidate[] = [];
  const seenIds = new Set<string>();
  for (const item of candidates) {
    if (seenIds.has(item.id)) continue;
    seenIds.add(item.id);
    uniqueCandidates.push(item);
  }

  if (uniqueCandidates.length === 0) {
    return {
      recipients: [],
      readyRecipients: [],
      blockedRecipients: [],
      newCount: 0,
      oldCount: 0,
      payloadErrors: ['请至少选择 1 位单聊联系人。'],
      warnings: [],
      plan: null,
    };
  }
  if (uniqueCandidates.length > MAX_BROADCAST_RECIPIENTS) {
    return {
      recipients: [],
      readyRecipients: [],
      blockedRecipients: [],
      newCount: 0,
      oldCount: 0,
      payloadErrors: [`单次群发最多选择 ${MAX_BROADCAST_RECIPIENTS} 位联系人。`],
      warnings: [],
      plan: null,
    };
  }
  if (useAuthStore.getState().status !== 'authenticated' || currentIdentityPending() !== null) {
    return {
      recipients: [],
      readyRecipients: [],
      blockedRecipients: [],
      newCount: 0,
      oldCount: 0,
      payloadErrors: [],
      warnings: [],
      abortedReason: '当前正在核对登录身份，请等待完成后重新核对群发清单。',
      plan: null,
    };
  }

  const startSnapshot = captureFrozenSnapshot();
  const hasPersonCandidates = uniqueCandidates.some((item) => item.kind === 'person');
  const imState = useImStore.getState();

  const resolvedMap = new Map<string, PreflightRecipient>();
  const toResolveViaOld: BroadcastCandidate[] = [];

  for (const candidate of uniqueCandidates) {
    if (candidate.kind === 'old_only') {
      if (!startSnapshot.old.probed) {
        resolvedMap.set(candidate.id, {
          id: candidate.id,
          name: candidate.name,
          subtitle: candidate.subtitle,
          status: 'blocked',
          reason: '旧端状态探测中，请稍候重检',
        });
      } else if (startSnapshot.old.phase === 'disabled' || startSnapshot.old.phase === 'unbound') {
        resolvedMap.set(candidate.id, {
          id: candidate.id,
          name: candidate.name,
          subtitle: candidate.subtitle,
          status: 'blocked',
          reason: '旧端未启用或未绑定，无法发送给仅旧端联系人',
        });
      } else if (startSnapshot.old.phase !== 'ready' || !startSnapshot.old.scope.generation) {
        resolvedMap.set(candidate.id, {
          id: candidate.id,
          name: candidate.name,
          subtitle: candidate.subtitle,
          status: 'blocked',
          reason: '旧端未就绪，暂时无法确认去向',
        });
      } else {
        const validTarget = resolveCurrentOldOnlyTarget(candidate, startSnapshot.old.scope.generation);
        if (!validTarget) {
          resolvedMap.set(candidate.id, {
            id: candidate.id,
            name: candidate.name,
            subtitle: candidate.subtitle,
            status: 'blocked',
            reason: '旧端联系人身份或连接代次已变化，暂不可发送',
          });
        } else {
          resolvedMap.set(candidate.id, {
            id: candidate.id,
            name: validTarget.title || candidate.name,
            subtitle: candidate.subtitle,
            status: 'ready',
            channel: 'old',
            oldTarget: validTarget,
            peerKey: validTarget.peerKey,
          });
        }
      }
      continue;
    }

    // person:<zulipUserId>
    const uid = candidate.zulipUserId;
    const user = uid !== undefined ? imState.users[uid] : undefined;
    if (
      uid === undefined
      || imState.phase !== 'ready'
      || !user
      || !user.is_active
      || user.is_bot
      || user.user_id === imState.selfId
    ) {
      resolvedMap.set(candidate.id, {
        id: candidate.id,
        name: candidate.name,
        subtitle: candidate.subtitle,
        status: 'blocked',
        reason: '新版 IM 联系人状态不可用或未就绪',
      });
      continue;
    }

    if (!startSnapshot.old.probed) {
      resolvedMap.set(candidate.id, {
        id: candidate.id,
        name: user.full_name,
        subtitle: candidate.subtitle,
        status: 'blocked',
        zulipUserId: uid,
        reason: '旧端状态探测中，请稍候重检',
      });
    } else if (startSnapshot.old.phase === 'disabled' || startSnapshot.old.phase === 'unbound') {
      resolvedMap.set(candidate.id, {
        id: candidate.id,
        name: user.full_name,
        subtitle: candidate.subtitle,
        status: 'ready',
        channel: 'new',
        zulipUserId: uid,
      });
    } else if (startSnapshot.old.phase === 'ready') {
      toResolveViaOld.push(candidate);
    } else {
      resolvedMap.set(candidate.id, {
        id: candidate.id,
        name: user.full_name,
        subtitle: candidate.subtitle,
        status: 'blocked',
        zulipUserId: uid,
        reason: '旧端未就绪，暂时无法确认去向',
      });
    }
  }

  if (toResolveViaOld.length > 0) {
    const roundAbort = new AbortController();
    const onOuterAbort = () => roundAbort.abort();
    if (signal.aborted) roundAbort.abort();
    else signal.addEventListener('abort', onOuterAbort, { once: true });

    let cursor = 0;
    let fatalError: unknown = null;
    const peerResults = new Map<string, { target?: OldTarget; channel: Channel | null }>();

    const worker = async () => {
      while (cursor < toResolveViaOld.length && !roundAbort.signal.aborted) {
        const item = toResolveViaOld[cursor++]!;
        try {
          const result = await resolveOldPeerStrict(item.zulipUserId!, roundAbort.signal);
          peerResults.set(item.id, result);
        } catch (error) {
          if (fatalError === null) fatalError = error;
          roundAbort.abort();
          return;
        }
      }
    };

    try {
      await Promise.all(
        Array.from({ length: Math.min(PREFLIGHT_CONCURRENCY, toResolveViaOld.length) }, () => worker()),
      );
    } finally {
      signal.removeEventListener('abort', onOuterAbort);
    }

    if (signal.aborted) {
      throw new DOMException('Cancelled', 'AbortError');
    }
    if (fatalError !== null) {
      return {
        recipients: [],
        readyRecipients: [],
        blockedRecipients: [],
        newCount: 0,
        oldCount: 0,
        payloadErrors: [],
        warnings: [],
        abortedReason: preflightFatalReason(fatalError),
        plan: null,
      };
    }

    const expectedGen = startSnapshot.old.scope.generation;
    for (const item of toResolveViaOld) {
      const uid = item.zulipUserId!;
      const resolved = peerResults.get(item.id);
      if (resolved?.channel === 'new') {
        resolvedMap.set(item.id, {
          id: item.id,
          name: item.name,
          subtitle: item.subtitle,
          status: 'ready',
          channel: 'new',
          zulipUserId: uid,
        });
      } else if (
        resolved?.channel === 'old'
        && resolved.target
        && !resolved.target.isGroup
        && !resolved.target.isNotification
        && !resolved.target.unresolved
        && !resolved.target.isSelf
        && resolved.target.peerKey
        && resolved.target.peerKeyGeneration === expectedGen
      ) {
        resolvedMap.set(item.id, {
          id: item.id,
          name: item.name,
          subtitle: item.subtitle,
          status: 'ready',
          channel: 'old',
          zulipUserId: uid,
          oldTarget: resolved.target,
          peerKey: resolved.target.peerKey,
        });
      } else {
        resolvedMap.set(item.id, {
          id: item.id,
          name: item.name,
          subtitle: item.subtitle,
          status: 'blocked',
          zulipUserId: uid,
          reason: '暂时无法确认消息去向',
        });
      }
    }
  }

  if (signal.aborted) {
    throw new DOMException('Cancelled', 'AbortError');
  }

  const endSnapshot = captureFrozenSnapshot();
  if (
    useAuthStore.getState().status !== 'authenticated'
    || currentIdentityPending() !== null
    || preflightSnapshotDrifted(startSnapshot, endSnapshot, hasPersonCandidates)
  ) {
    return {
      recipients: [],
      readyRecipients: [],
      blockedRecipients: [],
      newCount: 0,
      oldCount: 0,
      payloadErrors: [],
      warnings: [],
      abortedReason: '预检期间登录身份或 IM 连接状态已变化，本次结果已作废，请重新核对。',
      plan: null,
    };
  }

  // 终态按 zulipUserId 与 old peerKey 二次去重
  const recipients: PreflightRecipient[] = [];
  const seenZulip = new Set<number>();
  const seenPeerKey = new Set<string>();
  for (const candidate of uniqueCandidates) {
    const entry = resolvedMap.get(candidate.id);
    if (!entry) continue;
    if (entry.zulipUserId !== undefined && seenZulip.has(entry.zulipUserId)) continue;
    if (entry.peerKey !== undefined && seenPeerKey.has(entry.peerKey)) continue;
    if (entry.zulipUserId !== undefined) seenZulip.add(entry.zulipUserId);
    if (entry.peerKey !== undefined) seenPeerKey.add(entry.peerKey);
    recipients.push(entry);
  }

  const readyRecipients = recipients.filter((r) => r.status === 'ready');
  const blockedRecipients = recipients.filter((r) => r.status === 'blocked');
  const newCount = readyRecipients.filter((r) => r.channel === 'new').length;
  const oldCount = readyRecipients.filter((r) => r.channel === 'old').length;

  const payloadErrors: string[] = [];
  const warnings: string[] = [];
  const trimmedText = payload.text.trim();
  const selectedArtifacts = payload.artifacts.filter((a) => a.selected);
  const totalAttachmentCount = selectedArtifacts.length + payload.localFiles.length;

  if (!trimmedText && totalAttachmentCount === 0) {
    payloadErrors.push('请至少输入文字内容或勾选/添加 1 个附件。');
  }
  for (const file of payload.localFiles) {
    if (file.size <= 0) {
      payloadErrors.push(`本地文件「${file.name}」为空（0 字节），无法发送。`);
    }
  }

  const liveIm = useImStore.getState();
  const liveOld = useEMobile.getState();

  if (newCount > 0) {
    if (liveIm.phase !== 'ready' || liveIm.offline || liveIm.queueId === null || !liveIm.identity?.im_user_id) {
      payloadErrors.push('新版 IM 当前离线或未就绪，暂时无法发送给新版联系人。');
    } else {
      const maxUploadBytes = liveIm.maxUploadMib * 1024 * 1024;
      for (const file of payload.localFiles) {
        if (file.size > maxUploadBytes) {
          payloadErrors.push(`文件「${file.name}」超过新版 IM 单文件上限（${liveIm.maxUploadMib} MB）。`);
        }
      }
      if (trimmedText && messageLength(payload.text) > liveIm.maxMessageLength) {
        payloadErrors.push(`正文超过新版 IM 单条消息上限（${liveIm.maxMessageLength} 字）。`);
      }
    }
  }

  if (oldCount > 0) {
    if (liveOld.status.phase !== 'ready' || !liveOld.status.connection || !liveOld.status.generation) {
      payloadErrors.push('旧版 IM 当前未就绪，暂时无法发送给旧版联系人。');
    }
    if (totalAttachmentCount > OLD_MAX_FILES) {
      payloadErrors.push(`旧版 IM 单次最多发送 ${OLD_MAX_FILES} 个附件（当前已选 ${totalAttachmentCount} 个）。`);
    }
    for (const file of payload.localFiles) {
      if (file.size > OLD_MAX_FILE_BYTES) {
        payloadErrors.push(`文件「${file.name}」超过旧版 IM 单文件上限（20 MB）。`);
      }
      if (!isValidOldFilename(file.name)) {
        payloadErrors.push(`文件名「${file.name}」不符合旧版 IM 要求（长度须 1~255 且不能含斜杠或控制字符）。`);
      }
    }
    for (const artifact of selectedArtifacts) {
      if (artifact.filename && !isValidOldFilename(artifact.filename)) {
        payloadErrors.push(`附件文件名「${artifact.filename}」不符合旧版 IM 要求。`);
      }
    }
    if (trimmedText && Array.from(trimmedText).length > OLD_MAX_TEXT_LENGTH) {
      payloadErrors.push(`正文超过旧版 IM 单条消息上限（${OLD_MAX_TEXT_LENGTH} 字）。`);
    }
    if (trimmedText) {
      warnings.push('旧版 IM 会将 Markdown 转为纯文本展示。');
    }
  }

  const canConfirm = readyRecipients.length >= 1
    && readyRecipients.length <= MAX_BROADCAST_RECIPIENTS
    && blockedRecipients.length === 0
    && payloadErrors.length === 0;

  const plan: BroadcastExecutionPlan | null = canConfirm
    ? {
        snapshot: endSnapshot,
        text: payload.text,
        selectedArtifacts: selectedArtifacts.map(({ artifactId, filename, jobId }) => ({
          artifactId,
          filename,
          ...(jobId !== undefined ? { jobId } : {}),
        })),
        localFiles: [...payload.localFiles],
        recipients: readyRecipients,
        newCount,
        oldCount,
        warnings,
      }
    : null;

  return {
    recipients,
    readyRecipients,
    blockedRecipients,
    newCount,
    oldCount,
    payloadErrors,
    warnings,
    plan,
  };
}

/* ---------- 串行执行器、门禁与保守错误分类 ---------- */

interface ClassifiedError {
  readonly status: 'failed' | 'unconfirmed' | 'pending';
  readonly detail?: string;
  readonly errorCode: string;
  readonly stopAll: boolean;
  readonly stopOld: boolean;
  readonly stopReason?: string;
}

function classifyZulipSendError(error: unknown): ClassifiedError {
  if (error instanceof BroadcastStopError) {
    return {
      status: 'unconfirmed',
      detail: '提交过程被中断，结果待确认（已锁定不可重发）',
      errorCode: error.code,
      stopAll: true,
      stopOld: false,
      stopReason: error.message,
    };
  }
  if (error instanceof UnconfirmedResult) {
    return {
      status: 'unconfirmed',
      detail: '提交结果待确认（已锁定不可重发）',
      errorCode: 'im_send_unconfirmed',
      stopAll: true,
      stopOld: false,
      stopReason: '遇到结果待确认的消息，已停止剩余发送。',
    };
  }
  if (error instanceof DOMException && error.name === 'AbortError') {
    return {
      status: 'unconfirmed',
      detail: '请求已中止，结果待确认（已锁定不可重发）',
      errorCode: 'aborted',
      stopAll: true,
      stopOld: false,
      stopReason: '已停止剩余发送。',
    };
  }
  if (error instanceof ApiError) {
    if (error.code === 'im_identity_mismatch') {
      return {
        status: 'failed',
        detail: '新版 IM 身份不匹配（发前拦截）',
        errorCode: error.code,
        stopAll: true,
        stopOld: false,
        stopReason: '新版 IM 发件身份与当前登录账号不匹配，已停止剩余发送。',
      };
    }
    if (error.code === 'im_not_ready' || error.code === 'im_mapping_required') {
      return {
        status: 'failed',
        detail: error.message || '新版 IM 不可用',
        errorCode: error.code,
        stopAll: true,
        stopOld: false,
        stopReason: error.message || '新版 IM 当前不可用，已停止剩余发送。',
      };
    }
    if (error.status === 429 || error.code === 'im_upstream:RATE_LIMIT_HIT') {
      return {
        status: 'failed',
        detail: '触发频率限制（429）',
        errorCode: error.code,
        stopAll: true,
        stopOld: false,
        stopReason: '触发新版 IM 频率限制（429），已停止剩余发送，请稍后手动续发。',
      };
    }
    // 提交后返回的 401/409 可能已在 revalidate 前提交上游，按保守策略归为 unconfirmed
    if (error.status === 401 || error.status === 409) {
      return {
        status: 'unconfirmed',
        detail: '提交后认证或身份状态变化，结果待确认（已锁定不可重发）',
        errorCode: error.code,
        stopAll: true,
        stopOld: false,
        stopReason: '认证或连接状态变化，结果待确认，已停止剩余发送。',
      };
    }
    if (error.status >= 400 && error.status < 500) {
      return {
        status: 'failed',
        detail: error.message || '发送被新版 IM 拒绝',
        errorCode: error.code,
        stopAll: false,
        stopOld: false,
      };
    }
    return {
      status: 'unconfirmed',
      detail: '服务端异常，结果待确认（已锁定不可重发）',
      errorCode: error.code,
      stopAll: true,
      stopOld: false,
      stopReason: '遇到新版 IM 服务异常，结果待确认，已停止剩余发送。',
    };
  }
  return {
    status: 'unconfirmed',
    detail: '网络或未知异常，结果待确认（已锁定不可重发）',
    errorCode: 'unknown_error',
    stopAll: true,
    stopOld: false,
    stopReason: '发送过程出现异常，结果待确认，已停止剩余发送。',
  };
}

function classifyOldTextSendError(error: unknown): ClassifiedError {
  if (error instanceof DOMException && error.name === 'AbortError') {
    return {
      status: 'unconfirmed',
      detail: '请求已中止，结果待确认（已锁定不可重发）',
      errorCode: 'aborted',
      stopAll: true,
      stopOld: false,
      stopReason: '已停止剩余发送。',
    };
  }
  if (error instanceof ApiError) {
    if (error.code === 'EMOBILE_DIRECT_ONLY') {
      return {
        status: 'failed',
        detail: '仅支持单聊联系人',
        errorCode: error.code,
        stopAll: false,
        stopOld: false,
      };
    }
    if (error.code === 'EMOBILE_TEXT_EMPTY') {
      return {
        status: 'failed',
        detail: '旧版 IM 拒收空白文本',
        errorCode: error.code,
        stopAll: false,
        stopOld: true,
        stopReason: '旧版 IM 拒收当前正文内容，已停止剩余旧端联系人发送。',
      };
    }
    if (error.status === 429) {
      return {
        status: 'failed',
        detail: '触发旧端频率限制（429）',
        errorCode: error.code,
        stopAll: true,
        stopOld: false,
        stopReason: '触发旧端频率限制（429），已停止剩余发送。',
      };
    }
    if (error.status === 401 || error.status === 409) {
      return {
        status: 'unconfirmed',
        detail: '提交后连接或认证状态变化，结果待确认（已锁定不可重发）',
        errorCode: error.code,
        stopAll: true,
        stopOld: false,
        stopReason: '旧端连接或认证状态变化，结果待确认，已停止剩余发送。',
      };
    }
    if (error.status >= 400 && error.status < 500) {
      return {
        status: 'failed',
        detail: error.message || '旧版 IM 拒绝发送',
        errorCode: error.code,
        stopAll: false,
        stopOld: false,
      };
    }
    return {
      status: 'unconfirmed',
      detail: '旧端提交结果待确认（已锁定不可重发）',
      errorCode: error.code,
      stopAll: true,
      stopOld: false,
      stopReason: '旧端消息结果待确认，已停止剩余发送。',
    };
  }
  return {
    status: 'unconfirmed',
    detail: '旧端提交结果待确认（已锁定不可重发）',
    errorCode: 'EMOBILE_SEND_UNCONFIRMED',
    stopAll: true,
    stopOld: false,
    stopReason: '旧端消息结果待确认，已停止剩余发送。',
  };
}

function partialOldProgressLabel(progress: {
  readonly textQueued: boolean;
  readonly filesQueued: number;
  readonly totalFiles: number;
}): string {
  const done: string[] = [];
  if (progress.textQueued) done.push('正文已排队');
  if (progress.filesQueued > 0) done.push(`附件已排队 ${progress.filesQueued}/${progress.totalFiles}`);
  return done.length > 0 ? `${done.join('，')}，其余未完成（已锁定不可重发）` : '结果待确认（已锁定不可重发）';
}

function classifyOldMediaSendError(
  error: unknown,
  progress: {
    readonly textQueued: boolean;
    readonly filesQueued: number;
    readonly deliveryStepStarted: boolean;
    readonly totalFiles: number;
  },
): ClassifiedError {
  const anyCommitted = progress.textQueued || progress.filesQueued > 0;
  const code = error instanceof ApiError ? error.code
    : error instanceof BroadcastStopError ? error.code
      : error instanceof DOMException && error.name === 'AbortError' ? 'aborted'
        : 'EMOBILE_MEDIA_UNCONFIRMED';

  // 一旦已有部分排队，后续任何错误一律锁定为 unconfirmed 并停止整批
  if (anyCommitted) {
    return {
      status: 'unconfirmed',
      detail: partialOldProgressLabel(progress),
      errorCode: code,
      stopAll: true,
      stopOld: false,
      stopReason: error instanceof BroadcastStopError
        ? error.message
        : `旧端附件部分已提交（${partialOldProgressLabel(progress)}），已停止剩余发送。`,
    };
  }

  // 在尚未发起任何消息/上传提交前被门禁中止：零提交，保持 pending
  if (!progress.deliveryStepStarted && error instanceof BroadcastStopError) {
    return {
      status: 'pending',
      errorCode: error.code,
      stopAll: true,
      stopOld: false,
      stopReason: error.message,
    };
  }

  if (error instanceof ApiError) {
    if (error.code === 'EMOBILE_MEDIA_ACTION_LIMIT') {
      return {
        status: 'failed',
        detail: '旧端媒体操作已达滑动窗口上限',
        errorCode: error.code,
        stopAll: true,
        stopOld: false,
        stopReason: '旧端媒体操作已达 15 分钟窗口上限，已停止剩余发送，请稍后再试。',
      };
    }
    if (error.code === 'EMOBILE_FILE_SHARE_UNVERIFIED') {
      return {
        status: 'failed',
        detail: '该联系人的旧端文件分享权限未核实（零提交）',
        errorCode: error.code,
        stopAll: false,
        stopOld: false,
      };
    }
    if (error.code === 'EMOBILE_TEXT_EMPTY' || error.code === 'EMOBILE_IMAGE_CONTRACT_UNAVAILABLE') {
      return {
        status: 'failed',
        detail: error.code === 'EMOBILE_TEXT_EMPTY' ? '旧版 IM 拒收当前正文' : '旧端图片发送合同暂不可用',
        errorCode: error.code,
        stopAll: false,
        stopOld: true,
        stopReason: error.code === 'EMOBILE_TEXT_EMPTY'
          ? '旧版 IM 拒收当前正文，已停止剩余旧端联系人发送。'
          : '旧端图片发送暂不可用，已停止剩余旧端联系人发送。',
      };
    }
    if (error.status === 429) {
      return {
        status: 'failed',
        detail: '触发旧端频率限制（429）',
        errorCode: error.code,
        stopAll: true,
        stopOld: false,
        stopReason: '触发旧端频率限制（429），已停止剩余发送。',
      };
    }
    if (!progress.deliveryStepStarted) {
      // prepareMedia 尚未产生任何对端消息，属于零提交失败
      const globalStop = error.status === 401
        || error.status === 409
        || error.status >= 500
        || error.code === 'EMOBILE_NOT_CONNECTED'
        || error.code === 'EMOBILE_BINDING_CHANGED'
        || error.code === 'EMOBILE_MEDIA_PROGRESS_LOST';
      return {
        status: 'failed',
        detail: error.message || '旧端媒体准备失败',
        errorCode: error.code,
        stopAll: globalStop,
        stopOld: false,
        stopReason: globalStop ? (error.message || '旧端连接状态异常，已停止剩余发送。') : undefined,
      };
    }
    // 已发起首条提交后收到 401/409/5xx/PART_UNCONFIRMED/UPLOADED_UNCONFIRMED 一律归 unconfirmed
    return {
      status: 'unconfirmed',
      detail: '提交结果待确认（已锁定不可重发）',
      errorCode: error.code,
      stopAll: true,
      stopOld: false,
      stopReason: '旧端附件发送结果待确认，已停止剩余发送。',
    };
  }

  return {
    status: progress.deliveryStepStarted ? 'unconfirmed' : 'failed',
    detail: progress.deliveryStepStarted ? '提交已中断，结果待确认（已锁定不可重发）' : '准备过程已中断',
    errorCode: code,
    stopAll: true,
    stopOld: false,
    stopReason: error instanceof BroadcastStopError ? error.message : '旧端发送中断，已停止剩余发送。',
  };
}

function summarizeCounts(records: readonly RecipientDeliveryRecord[]) {
  let sent = 0;
  let failed = 0;
  let unconfirmed = 0;
  let pending = 0;
  for (const r of records) {
    if (r.status === 'sent') sent += 1;
    else if (r.status === 'failed') failed += 1;
    else if (r.status === 'unconfirmed') unconfirmed += 1;
    else pending += 1;
  }
  return { sent, failed, unconfirmed, pending };
}

/**
 * 串行群发执行器：
 * - 阶段 A：核验并下载已勾选的 Chat 产物；
 * - 阶段 B：独立准备新版 Zulip 附件（仅上传 1 次）与旧版 E-Mobile 媒体摘要/缩略图；
 * - 阶段 C：严格串行逐人单聊提交，每步前走统一身份/可见性/通道快照门禁。
 */
export async function executeBroadcastPlan(
  plan: BroadcastExecutionPlan,
  options: {
    readonly signal: AbortSignal;
    readonly isRunAlive: () => boolean;
    readonly gates: ExecutionGateHooks;
    readonly onProgress: (progress: BroadcastExecutionProgress) => void;
  },
): Promise<BroadcastExecutionProgress> {
  const { signal, isRunAlive, gates, onProgress } = options;
  const records: RecipientDeliveryRecord[] = plan.recipients.map((recipient) => ({
    recipient,
    status: 'pending',
  }));

  let currentPhase: ExecutionPhase = 'preparing_artifacts';
  let currentStatusText = '正在准备发送内容…';
  let currentIndex: number | null = null;

  const emit = (
    phase: ExecutionPhase,
    statusText: string,
    stopReason?: string,
  ): BroadcastExecutionProgress => {
    currentPhase = phase;
    currentStatusText = statusText;
    const snapshot: BroadcastExecutionProgress = {
      phase,
      statusText,
      ...(stopReason !== undefined ? { stopReason } : {}),
      records: [...records],
      currentIndex,
    };
    if (isRunAlive()) onProgress(snapshot);
    return snapshot;
  };

  if (plan.recipients.length < 1 || plan.recipients.length > MAX_BROADCAST_RECIPIENTS) {
    return emit('stopped', '收件人数量不合法，未发出任何消息。', '收件人数量超出允许范围（1~80 人）。');
  }

  console.info('[im-broadcast]', {
    stage: 'start',
    total: plan.recipients.length,
    newCount: plan.newCount,
    oldCount: plan.oldCount,
    artifactCount: plan.selectedArtifacts.length,
    localFileCount: plan.localFiles.length,
    hasText: Boolean(plan.text.trim()),
  });

  const assertBatchChannels = () => {
    const auth = useAuthStore.getState();
    if (auth.status !== 'authenticated' || auth.generation !== plan.snapshot.authGeneration) {
      throw new BroadcastStopError('auth_changed', '登录身份已失效或变化，已停止剩余发送。');
    }
    const im = useImStore.getState();
    const old = useEMobile.getState();
    if (plan.newCount > 0) {
      if (
        im.phase !== 'ready'
        || im.offline
        || im.queueId === null
        || im.session !== plan.snapshot.im.session
        || im.selfId !== plan.snapshot.im.selfId
        || (im.identity?.im_user_id ?? null) !== plan.snapshot.im.imUserId
      ) {
        throw new BroadcastStopError('im_snapshot_drifted', '新版 IM 连接或身份状态已变化，已停止剩余发送。');
      }
      if (
        old.probed !== plan.snapshot.old.probed
        || old.status.phase !== plan.snapshot.old.phase
        || !sameOldScope(old.status, plan.snapshot.old.scope)
      ) {
        throw new BroadcastStopError('old_route_premise_drifted', '旧端状态变化影响了路由前提，已停止剩余发送。');
      }
    }
    if (plan.oldCount > 0) {
      if (old.status.phase !== 'ready' || !sameOldScope(old.status, plan.snapshot.old.scope)) {
        throw new BroadcastStopError('old_snapshot_drifted', '旧版 IM 连接状态已变化，已停止剩余发送。');
      }
    }
  };

  const assertCanProceed = async () => {
    if (!isRunAlive() || signal.aborted) {
      throw new BroadcastStopError('cancelled', '已停止剩余发送。');
    }
    assertBatchChannels();

    const resumePhase = currentPhase;
    const resumeText = currentStatusText;

    await gates.waitIfIdentityPending(signal, (paused) => {
      if (paused) emit('paused_identity', '正在核对当前登录身份，确认后自动继续…');
      else emit(resumePhase, resumeText);
    });

    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
      await gates.waitUntilVisible(signal, (paused) => {
        if (paused) emit('paused_hidden', '页面已切至后台，切回前台核对身份后继续…');
        else emit(resumePhase, resumeText);
      });
      await gates.waitIfIdentityPending(signal, (paused) => {
        if (paused) emit('paused_identity', '切回前台正在复核身份，确认后自动继续…');
        else emit(resumePhase, resumeText);
      });
    }

    if (!isRunAlive() || signal.aborted) {
      throw new BroadcastStopError('cancelled', '已停止剩余发送。');
    }
    assertBatchChannels();
  };

  // ---------- 阶段 A：核验并下载用户已勾选的 Chat 产物 ----------
  const downloadedFiles: File[] = [];
  try {
    if (plan.selectedArtifacts.length > 0) {
      emit('preparing_artifacts', `正在读取并核验 ${plan.selectedArtifacts.length} 个附件…`);
      for (const ref of plan.selectedArtifacts) {
        await assertCanProceed();
        if (ref.jobId !== undefined) {
          const job = await readJob(ref.jobId);
          if (!isRunAlive() || signal.aborted) {
            throw new BroadcastStopError('cancelled', '已取消发送（未发出任何消息）。');
          }
          if (useAuthStore.getState().generation !== plan.snapshot.authGeneration) {
            throw new BroadcastStopError('auth_changed', '登录身份已变化，已中止群发（未发出任何消息）。');
          }
          const summary = isRecord(job.result_summary) ? job.result_summary : null;
          const parsedSheet = parseSheetFillResult(summary?.sheet_fill_result);
          const topArtifactId = typeof summary?.artifact_id === 'string' ? summary.artifact_id.toLowerCase() : null;
          const nestedArtifactId = parsedSheet?.artifactId ? parsedSheet.artifactId.toLowerCase() : null;
          const expected = ref.artifactId.toLowerCase();
          const matched = topArtifactId === expected || nestedArtifactId === expected;
          if (
            job.job_id.toLowerCase() !== ref.jobId.toLowerCase()
            || job.status !== 'succeeded'
            || summary?.verified === false
            || !matched
          ) {
            throw new BroadcastPrepareError('artifact_job_invalid', '关联任务未成功或与所选附件不一致，未发出任何消息。');
          }
        }
        await assertCanProceed();
        const file = await downloadFileArtifactAsFile(ref.artifactId, ref.filename ?? `${ref.artifactId}.xlsx`, signal);
        if (plan.newCount > 0) {
          const maxBytes = useImStore.getState().maxUploadMib * 1024 * 1024;
          if (file.size > maxBytes) {
            throw new BroadcastPrepareError('zulip_file_too_large', `附件「${file.name}」超过新版 IM 单文件上限，未发出任何消息。`);
          }
        }
        if (plan.oldCount > 0) {
          if (file.size > OLD_MAX_FILE_BYTES) {
            throw new BroadcastPrepareError('old_file_too_large', `附件「${file.name}」超过旧版 IM 单文件上限（20 MB），未发出任何消息。`);
          }
          if (!isValidOldFilename(file.name)) {
            throw new BroadcastPrepareError('old_filename_invalid', `附件文件名「${file.name}」不符合旧版 IM 要求，未发出任何消息。`);
          }
        }
        downloadedFiles.push(file);
      }
    }

    const allFiles = [...downloadedFiles, ...plan.localFiles];
    if (plan.oldCount > 0 && allFiles.length > OLD_MAX_FILES) {
      throw new BroadcastPrepareError('old_too_many_files', `旧版 IM 单次最多发送 ${OLD_MAX_FILES} 个附件，未发出任何消息。`);
    }

    // ---------- 阶段 B：按需准备双通道附件（两个条件独立，混合批次均执行） ----------
    let zulipFinalContent: string | null = null;
    let oldPrecomputed: PrecomputedOldMedia | undefined;

    if (plan.newCount > 0) {
      const uploadedLinks: { filename: string; url: string }[] = [];
      if (allFiles.length > 0) {
        emit('preparing_zulip', `正在上传 ${allFiles.length} 个附件至新版 IM（仅上传 1 次）…`);
        const expectedImUserId = plan.snapshot.im.imUserId;
        if (!expectedImUserId) {
          throw new BroadcastPrepareError('im_identity_missing', '缺少新版 IM 身份信息，未发出任何消息。');
        }
        for (const file of allFiles) {
          await assertCanProceed();
          const uploaded = await uploadAttachment(file, () => {}, signal, expectedImUserId);
          uploadedLinks.push({ filename: uploaded.filename || file.name, url: uploaded.url });
        }
      }
      zulipFinalContent = composeZulipBroadcastContent(plan.text, uploadedLinks);
      if (!zulipFinalContent.trim()) {
        throw new BroadcastPrepareError('empty_content', '发送内容为空，未发出任何消息。');
      }
      const maxLen = useImStore.getState().maxMessageLength;
      if (messageLength(zulipFinalContent) > maxLen) {
        throw new BroadcastPrepareError(
          'zulip_message_too_long',
          `拼入附件链接后正文超过新版 IM 上限（${maxLen} 字），未发出任何消息，请缩短正文或减少附件后重试。`,
        );
      }
    }

    if (plan.oldCount > 0 && allFiles.length > 0) {
      emit('preparing_old', `正在为旧版 IM 准备 ${allFiles.length} 个附件的校验摘要与缩略图…`);
      await assertCanProceed();
      oldPrecomputed = await precomputeOldMedia(allFiles, signal);
    }

    // ---------- 阶段 C：严格串行逐人提交 ----------
    let stopReason: string | undefined;
    let stopCode: string | undefined;
    let oldChannelHalted = false;
    let oldHaltReason: string | undefined;

    for (let i = 0; i < records.length; i += 1) {
      const recipient = records[i]!.recipient;

      if (oldChannelHalted && recipient.channel === 'old') {
        records[i] = {
          recipient,
          status: 'pending',
          detail: oldHaltReason ?? '旧版 IM 通道已停止',
        };
        continue;
      }

      try {
        await assertCanProceed();
      } catch (gateError) {
        stopReason = gateError instanceof BroadcastStopError ? gateError.message : '已停止剩余发送。';
        stopCode = gateError instanceof BroadcastStopError ? gateError.code : 'stopped';
        break;
      }

      currentIndex = i;
      records[i] = { recipient, status: 'sending', detail: '正在提交…' };
      emit('sending', `正在发送（${i + 1} / ${records.length}）：${recipient.name}`);

      if (recipient.channel === 'new') {
        const uid = recipient.zulipUserId;
        if (uid === undefined) {
          records[i] = { recipient, status: 'failed', detail: '缺少新版 IM 用户标识', errorCode: 'invalid_target' };
          continue;
        }
        try {
          const convKey = ensureDirect([uid]);
          await sendMessage(convKey, zulipFinalContent!, '', {
            expectedImUserId: plan.snapshot.im.imUserId ?? undefined,
            signal,
          });
          records[i] = { recipient, status: 'sent', detail: '已发送' };
          emit('sending', `已完成（${i + 1} / ${records.length}）：${recipient.name}`);
        } catch (error) {
          const classified = classifyZulipSendError(error);
          records[i] = {
            recipient,
            status: classified.status,
            ...(classified.detail ? { detail: classified.detail } : {}),
            errorCode: classified.errorCode,
          };
          if (classified.stopAll) {
            stopReason = classified.stopReason ?? classified.detail;
            stopCode = classified.errorCode;
            break;
          }
          emit('sending', `已完成（${i + 1} / ${records.length}）：${recipient.name}`);
        }
        continue;
      }

      // Old channel
      const target = recipient.oldTarget;
      if (!target || target.isGroup || target.isNotification || target.unresolved || target.isSelf) {
        records[i] = { recipient, status: 'failed', detail: '仅支持单聊联系人', errorCode: 'EMOBILE_DIRECT_ONLY' };
        emit('sending', `已完成（${i + 1} / ${records.length}）：${recipient.name}`);
        continue;
      }

      if (allFiles.length === 0) {
        try {
          await sendOldDirect(target, plan.text.trim(), randomUuid().replace(/-/g, ''), signal);
          records[i] = { recipient, status: 'sent', detail: '已提交至旧端' };
          emit('sending', `已完成（${i + 1} / ${records.length}）：${recipient.name}`);
        } catch (error) {
          const classified = classifyOldTextSendError(error);
          records[i] = {
            recipient,
            status: classified.status,
            ...(classified.detail ? { detail: classified.detail } : {}),
            errorCode: classified.errorCode,
          };
          if (classified.stopAll) {
            stopReason = classified.stopReason ?? classified.detail;
            stopCode = classified.errorCode;
            break;
          }
          if (classified.stopOld) {
            oldChannelHalted = true;
            oldHaltReason = classified.stopReason ?? classified.detail;
          }
          emit('sending', `已完成（${i + 1} / ${records.length}）：${recipient.name}`);
        }
        continue;
      }

      let textQueued = false;
      let filesQueued = 0;
      let deliveryStepStarted = false;
      try {
        await sendOldMediaDirect(target, plan.text.trim(), allFiles, {
          precomputed: oldPrecomputed,
          signal,
          beforeStep: async () => {
            await assertCanProceed();
          },
          onStepStarted: (step) => {
            if (step === 'submitMediaText' || step === 'upload') deliveryStepStarted = true;
          },
          onPartCommitted: (part) => {
            if (part.kind === 'text') textQueued = true;
            else filesQueued += 1;
          },
        });
        records[i] = {
          recipient,
          status: 'sent',
          detail: '已提交至旧端',
          committedParts: { textQueued, filesQueued },
        };
        emit('sending', `已完成（${i + 1} / ${records.length}）：${recipient.name}`);
      } catch (error) {
        const classified = classifyOldMediaSendError(error, {
          textQueued,
          filesQueued,
          deliveryStepStarted,
          totalFiles: allFiles.length,
        });
        records[i] = {
          recipient,
          status: classified.status,
          ...(classified.detail ? { detail: classified.detail } : {}),
          errorCode: classified.errorCode,
          ...(textQueued || filesQueued > 0 ? { committedParts: { textQueued, filesQueued } } : {}),
        };
        if (classified.stopAll) {
          stopReason = classified.stopReason ?? classified.detail;
          stopCode = classified.errorCode;
          break;
        }
        if (classified.stopOld) {
          oldChannelHalted = true;
          oldHaltReason = classified.stopReason ?? classified.detail;
        }
        emit('sending', `已完成（${i + 1} / ${records.length}）：${recipient.name}`);
      }
    }

    currentIndex = null;
    const counts = summarizeCounts(records);
    const finalStopReason = stopReason ?? (oldChannelHalted ? oldHaltReason : undefined);
    if (finalStopReason !== undefined) {
      console.warn('[im-broadcast]', {
        stage: 'stopped',
        reasonCode: stopCode ?? 'old_channel_halted',
        ...counts,
      });
      return emit('stopped', '群发已停止。', finalStopReason);
    }

    console.info('[im-broadcast]', {
      stage: 'completed',
      ...counts,
      newCount: plan.newCount,
      oldCount: plan.oldCount,
    });
    return emit('completed', '本批群发处理完成。');
  } catch (error) {
    currentIndex = null;
    const code = error instanceof BroadcastStopError ? error.code
      : error instanceof BroadcastPrepareError ? error.code
        : error instanceof ApiError ? error.code
          : error instanceof DOMException && error.name === 'AbortError' ? 'cancelled'
            : 'prepare_failed';
    const message = error instanceof BroadcastStopError || error instanceof BroadcastPrepareError
      ? error.message
      : error instanceof ApiError
        ? `${error.message || '准备附件失败'}（未发出任何消息）。`
        : error instanceof DOMException && error.name === 'AbortError'
          ? '已取消准备（未发出任何消息）。'
          : '准备群发内容时失败（未发出任何消息），请稍后重试。';
    console.warn('[im-broadcast]', {
      stage: 'prepare_failed',
      code,
      newCount: plan.newCount,
      oldCount: plan.oldCount,
    });
    return emit('stopped', '准备阶段已中止，未发出任何消息。', message);
  }
}
