import { downloadFileArtifactAsFile } from '../../../api/chatUpload';
import { ApiError, requestWithResponse } from '../../../api/mutator';
import { currentIdentityPending } from '../../../app/identity';
import { isRecord } from '../../../contracts/runtimeProjection';
import { parseSheetFillResult } from '../../../contracts/sheetFillResult';
import type { BackgroundJobResponse } from '../../../generated/background-jobs/background-jobs.schemas';
import { randomUuid } from '../../../shared/lib/randomUuid';
import { useAuthStore } from '../../../stores/authStore';
import type { BroadcastArtifactRef } from '../../../stores/imBroadcastHandoff';
import {
  precomputeOldMedia,
  resolveOldDirectoryPeer,
  resolveOldPeerStrict,
  sameSession,
  sendOldDirect,
  sendOldMediaDirect,
  targetKey,
  useEMobile,
} from '../emobile/store';
import type { Channel, OldSessionScope, OldTarget, PrecomputedOldMedia } from '../emobile/store';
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

export interface BroadcastCandidate {
  /** 规范唯一键：`person:<zulipUserId>` 或 `old-peer:<peerKey>`。 */
  readonly id: string;
  readonly kind: 'person' | 'old_only';
  readonly name: string;
  readonly subtitle?: string;
  readonly zulipUserId?: number;
  readonly oldTarget?: OldTarget;
  /** 当前代次归并到该候选人的全部旧端去重规范姓名，仅供精确姓名匹配。 */
  readonly oldTitles?: readonly string[];
  readonly peerKey?: string;
  readonly recentRank: number;
  /** 仅内存态：来自组织语义解析的收件人元数据，绝不写入日志或持久存储。 */
  readonly orgSource?: boolean;
  readonly directoryRef?: string;
  readonly orgDepartment?: string;
  readonly orgJobTitle?: string;
}

export interface PendingIdentityItem {
  readonly key: string;
  readonly title: string;
  readonly titles: readonly string[];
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

export interface LockedBroadcastTargets {
  readonly zulipUserIds: ReadonlySet<number>;
  readonly peerKeys: ReadonlySet<string>;
  readonly oldTargetIds: ReadonlySet<string>;
  /** 曾有旧端目标进入 sent 或 unconfirmed 时的旧端连接代次；代次变化时禁止本批旧端续发/重编。 */
  readonly oldGeneration: string | null;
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
  /** 仅内存态：来自组织语义解析的收件人元数据，绝不写入日志或持久存储。 */
  readonly orgSource?: boolean;
  readonly directoryRef?: string;
  readonly orgDepartment?: string;
  readonly orgJobTitle?: string;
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
}

export interface ExecutionGateHooks {
  readonly wasSwitchingTerminated: () => boolean;
  readonly waitIfRechecking: (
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

/* ---------- 锁定集合、统计与格式化纯函数 ---------- */

export const OLD_LOCK_GENERATION_CHANGED_REASON =
  '旧端连接已重建，为避免同一联系人重复发送，请先核对旧端发送记录后关闭抽屉重新发起。';

export function emptyLockedTargets(): LockedBroadcastTargets {
  return {
    zulipUserIds: new Set<number>(),
    peerKeys: new Set<string>(),
    oldTargetIds: new Set<string>(),
    oldGeneration: null,
  };
}

export function isOldLockGenerationChanged(
  locked: LockedBroadcastTargets | undefined,
  currentOldGeneration: string | null,
): boolean {
  return locked !== undefined
    && locked.oldGeneration !== null
    && currentOldGeneration !== locked.oldGeneration;
}

export function isTargetLocked(
  target: { readonly zulipUserId?: number; readonly peerKey?: string; readonly oldTarget?: OldTarget },
  locked?: LockedBroadcastTargets,
): boolean {
  if (!locked) return false;
  if (target.zulipUserId !== undefined && locked.zulipUserIds.has(target.zulipUserId)) return true;
  if (target.peerKey !== undefined && locked.peerKeys.has(target.peerKey)) return true;
  if (target.oldTarget !== undefined && locked.oldTargetIds.has(target.oldTarget.targetId)) return true;
  return false;
}

export function mergeLockedTargets(
  base: LockedBroadcastTargets,
  records: readonly RecipientDeliveryRecord[],
  fallbackOldGeneration: string | null = null,
): LockedBroadcastTargets {
  let changed = false;
  const zulipUserIds = new Set(base.zulipUserIds);
  const peerKeys = new Set(base.peerKeys);
  const oldTargetIds = new Set(base.oldTargetIds);
  let oldGeneration = base.oldGeneration;
  for (const rec of records) {
    if (rec.status !== 'sent' && rec.status !== 'unconfirmed') continue;
    const { zulipUserId, peerKey, oldTarget, channel } = rec.recipient;
    if (zulipUserId !== undefined && !zulipUserIds.has(zulipUserId)) {
      zulipUserIds.add(zulipUserId);
      changed = true;
    }
    if (peerKey !== undefined && !peerKeys.has(peerKey)) {
      peerKeys.add(peerKey);
      changed = true;
    }
    if (oldTarget !== undefined && !oldTargetIds.has(oldTarget.targetId)) {
      oldTargetIds.add(oldTarget.targetId);
      changed = true;
    }
    if (oldGeneration === null && (channel === 'old' || oldTarget !== undefined || peerKey !== undefined)) {
      const generation = oldTarget?.peerKeyGeneration ?? fallbackOldGeneration;
      if (generation !== null) {
        oldGeneration = generation;
        changed = true;
      }
    }
  }
  return changed ? { zulipUserIds, peerKeys, oldTargetIds, oldGeneration } : base;
}

export function failedPreflightResult(options: {
  readonly payloadErrors?: readonly string[];
  readonly abortedReason?: string;
}): PreflightResult {
  return {
    recipients: [],
    readyRecipients: [],
    blockedRecipients: [],
    newCount: 0,
    oldCount: 0,
    payloadErrors: options.payloadErrors ?? [],
    warnings: [],
    ...(options.abortedReason !== undefined ? { abortedReason: options.abortedReason } : {}),
    plan: null,
  };
}

export function summarizeDeliveryRecords(records: readonly RecipientDeliveryRecord[]) {
  let sent = 0;
  let failed = 0;
  let unconfirmed = 0;
  let pending = 0;
  let hasOldSent = false;
  for (const rec of records) {
    if (rec.status === 'sent') {
      sent += 1;
      if (rec.recipient.channel === 'old') hasOldSent = true;
    } else if (rec.status === 'failed') {
      failed += 1;
    } else if (rec.status === 'unconfirmed') {
      unconfirmed += 1;
    } else {
      pending += 1;
    }
  }
  return { sent, failed, unconfirmed, pending, hasOldSent };
}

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

/** 对齐 Zulip 服务端 `rstrip().lstrip("\n")` 规则，保留前导空格。 */
export function normalizeZulipBroadcastText(raw: string): string {
  return raw.replace(/^\n+/, '').replace(/\s+$/u, '');
}

export function zulipBroadcastLength(content: string): number {
  return Array.from(normalizeZulipBroadcastText(content)).length;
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
  const normalized = normalizeZulipBroadcastText(rawText);
  if (!normalized) return links.join('\n');
  if (links.length === 0) return normalized;
  return `${closeUnclosedCodeFence(normalized)}\n${links.join('\n')}`;
}

/* ---------- 单聊候选人资格投影、多别名归并与冲突检测 ---------- */

function preferOldAlias(current: OldTarget | undefined, incoming: OldTarget): OldTarget {
  if (!current) return incoming;
  const currentDirect = !current.targetId.includes(',');
  const incomingDirect = !incoming.targetId.includes(',');
  if (currentDirect !== incomingDirect) return incomingDirect ? incoming : current;
  return (incoming.timestamp ?? 0) >= (current.timestamp ?? 0) ? incoming : current;
}

interface CurrentPeerGroup {
  readonly peerKey: string;
  readonly zulipUserIds: Set<number>;
  readonly targets: OldTarget[];
  hasMappingPending: boolean;
}

function indexCurrentOldPeerGroups(
  targets: Record<string, OldTarget>,
  generation: string | null,
): {
  readonly byPeerKey: Map<string, CurrentPeerGroup>;
  readonly byZulipUserId: Map<number, Set<string>>;
  readonly ungroupedPersonal: { readonly key: string; readonly target: OldTarget }[];
} {
  const byPeerKey = new Map<string, CurrentPeerGroup>();
  const byZulipUserId = new Map<number, Set<string>>();
  const ungroupedPersonal: { readonly key: string; readonly target: OldTarget }[] = [];

  for (const [key, target] of Object.entries(targets)) {
    if (target.isGroup || target.isNotification || target.unresolved || target.isSelf) continue;
    if (generation !== null && target.peerKeyGeneration === generation && target.peerKey) {
      let group = byPeerKey.get(target.peerKey);
      if (!group) {
        group = {
          peerKey: target.peerKey,
          zulipUserIds: new Set<number>(),
          targets: [],
          hasMappingPending: false,
        };
        byPeerKey.set(target.peerKey, group);
      }
      group.targets.push(target);
      if (target.zulipUserId !== undefined) {
        group.zulipUserIds.add(target.zulipUserId);
        let keys = byZulipUserId.get(target.zulipUserId);
        if (!keys) {
          keys = new Set<string>();
          byZulipUserId.set(target.zulipUserId, keys);
        }
        keys.add(target.peerKey);
      }
      if (target.zulipMappingPending === true) group.hasMappingPending = true;
    } else {
      ungroupedPersonal.push({ key, target });
    }
  }

  return { byPeerKey, byZulipUserId, ungroupedPersonal };
}

function bestOldAlias(targets: readonly OldTarget[]): OldTarget {
  let chosen = targets[0]!;
  for (let i = 1; i < targets.length; i += 1) {
    chosen = preferOldAlias(chosen, targets[i]!);
  }
  return chosen;
}

function collectUniqueTitles(
  targets: readonly OldTarget[],
  existing?: readonly string[],
): readonly string[] {
  const seen = new Set<string>();
  const titles: string[] = [];
  if (existing) {
    for (const item of existing) {
      const trimmed = item.trim();
      if (trimmed && !seen.has(trimmed)) {
        seen.add(trimmed);
        titles.push(trimmed);
      }
    }
  }
  for (const target of targets) {
    const trimmed = target.title.trim();
    if (trimmed && !seen.has(trimmed)) {
      seen.add(trimmed);
      titles.push(trimmed);
    }
  }
  return titles;
}

function appendOldTitleSubtitle(
  name: string,
  subtitle: string | undefined,
  oldTitle: string | undefined,
): string | undefined {
  const trimmedOld = oldTitle?.trim();
  if (!trimmedOld || trimmedOld === name.trim()) return subtitle;
  const tag = `旧端：${trimmedOld}`;
  if (subtitle) {
    if (subtitle.split(' · ').includes(tag)) return subtitle;
    return `${subtitle} · ${tag}`;
  }
  return tag;
}

/**
 * 统一的单聊候选人资格投影：
 * - 硬性排除：所有群聊/多人 DM、通知、unresolved、本人、Bot、非活跃用户；
 * - 建立当前代次 `peerKey -> zulipUserId` 归并表，共享 `peerKey` 的多别名合并为 1 条且已映射身份优先；
 * - 同一 `peerKey` 存在冲突映射、或带 `zulipUserId` 但 Zulip 未就绪/用户缺失、或 `zulipMappingPending`、或旧代次目标均不得入池或降级为 `old_only`；
 * - `workspaceRows` 仅用于提供近期单聊排序，不作身份权威。
 */
export function buildBroadcastCandidates(
  imState: ImState,
  oldState: ReturnType<typeof useEMobile.getState>,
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

  const currentGeneration = oldState.status.phase === 'ready' ? oldState.status.generation : null;
  const indexed = indexCurrentOldPeerGroups(oldState.targets, currentGeneration);

  for (const { key, target } of indexed.ungroupedPersonal) {
    const titles = collectUniqueTitles([target]);
    if (target.zulipMappingPending === true) {
      pendingByKey.set(key, {
        key,
        title: target.title,
        titles,
        reason: '身份映射未就绪，暂不可选',
      });
      continue;
    }
    if (target.zulipUserId !== undefined) {
      if (selectableById.has(`person:${target.zulipUserId}`)) continue;
      if (imState.phase === 'ready' && imState.users[target.zulipUserId]) continue;
      if (target.listed) {
        pendingByKey.set(key, {
          key,
          title: target.title,
          titles,
          reason: '新版 IM 用户信息尚未就绪，暂不可选',
        });
      }
      continue;
    }
    if (target.listed) {
      pendingByKey.set(key, {
        key,
        title: target.title,
        titles,
        reason: oldState.status.phase === 'ready'
          ? '旧端连接代次已更新，正在重新确认身份'
          : '旧端未就绪，暂不可选',
      });
    }
  }

  for (const group of indexed.byPeerKey.values()) {
    const chosen = bestOldAlias(group.targets);
    const groupTitles = collectUniqueTitles(group.targets);

    if (group.zulipUserIds.size > 1) {
      pendingByKey.set(`conflict:${group.peerKey}`, {
        key: `conflict:${group.peerKey}`,
        title: chosen.title,
        titles: groupTitles,
        reason: '同一旧端联系人存在多个冲突的新版身份映射，暂不可选',
      });
      continue;
    }

    if (group.hasMappingPending) {
      pendingByKey.set(`pending:${group.peerKey}`, {
        key: `pending:${group.peerKey}`,
        title: chosen.title,
        titles: groupTitles,
        reason: '身份映射未就绪，暂不可选',
      });
      continue;
    }

    if (group.zulipUserIds.size === 1) {
      const uid = [...group.zulipUserIds][0]!;
      const personId = `person:${uid}`;
      const existing = selectableById.get(personId);
      if (existing) {
        const mergedOldTarget = preferOldAlias(existing.oldTarget, chosen);
        selectableById.set(personId, {
          ...existing,
          subtitle: appendOldTitleSubtitle(existing.name, existing.subtitle, mergedOldTarget.title),
          oldTarget: mergedOldTarget,
          oldTitles: collectUniqueTitles(group.targets, existing.oldTitles),
          peerKey: group.peerKey,
        });
      } else if (imState.phase !== 'ready' || !imState.users[uid]) {
        pendingByKey.set(`peer:${group.peerKey}`, {
          key: `peer:${group.peerKey}`,
          title: chosen.title,
          titles: groupTitles,
          reason: '新版 IM 用户信息尚未就绪，暂不可选',
        });
      }
      continue;
    }

    const id = `old-peer:${group.peerKey}`;
    selectableById.set(id, {
      id,
      kind: 'old_only',
      name: chosen.title,
      subtitle: `仅旧版 IM · #${group.peerKey.slice(-4)}`,
      oldTarget: chosen,
      oldTitles: groupTitles,
      peerKey: group.peerKey,
      recentRank: recentByPeerKey.get(group.peerKey) ?? Infinity,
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

export interface CanonicalRecipientNameMatch {
  readonly matches: readonly BroadcastCandidate[];
  readonly hasPendingMatch: boolean;
}

/** 仅按规范姓名精确比对候选人与待确认身份项，不依赖部门/职务等副标题文本。 */
export function matchCanonicalRecipientName(
  pool: CandidatePool,
  requestedName: string,
): CanonicalRecipientNameMatch {
  const q = requestedName.trim();
  if (!q) return { matches: [], hasPendingMatch: false };
  const matches = pool.selectable.filter(
    (candidate) => candidate.name.trim() === q || candidate.oldTitles?.includes(q) === true,
  );
  const hasPendingMatch = pool.pendingIdentity.some((item) => item.titles.includes(q));
  return { matches, hasPendingMatch };
}

export function filterBroadcastCandidates(
  candidates: readonly BroadcastCandidate[],
  query: string,
): readonly BroadcastCandidate[] {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return candidates;
  return candidates.filter((candidate) => {
    const haystack = `${candidate.name} ${candidate.subtitle ?? ''} ${(candidate.oldTitles ?? []).join(' ')}`.toLowerCase();
    return words.every((word) => haystack.includes(word));
  });
}

/* ---------- 快照冻结与预检 ---------- */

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
    || !sameSession(before.old.scope, after.old.scope)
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
  candidate: { readonly oldTarget?: OldTarget; readonly peerKey?: string },
  targets: Record<string, OldTarget>,
  generation: string,
): OldTarget | null {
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

function orgMetaOf(
  candidate: Pick<BroadcastCandidate, 'orgSource' | 'directoryRef' | 'orgDepartment' | 'orgJobTitle'>,
): Pick<PreflightRecipient, 'orgSource' | 'directoryRef' | 'orgDepartment' | 'orgJobTitle'> {
  return {
    ...(candidate.orgSource ? { orgSource: true } : {}),
    ...(candidate.directoryRef !== undefined ? { directoryRef: candidate.directoryRef } : {}),
    ...(candidate.orgDepartment !== undefined ? { orgDepartment: candidate.orgDepartment } : {}),
    ...(candidate.orgJobTitle !== undefined ? { orgJobTitle: candidate.orgJobTitle } : {}),
  };
}

function isOrgPreflightFatalError(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false;
  return error.status === 429
    || error.status === 401
    || error.code === 'EMOBILE_NOT_CONNECTED'
    || error.code === 'EMOBILE_BINDING_CHANGED'
    || error.code === 'EMOBILE_CONNECTION_CHANGED'
    || error.code === 'authentication_required'
    || error.code === 'identity_changed';
}

function orgDirectoryPeerBlockReason(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === 'EMOBILE_DIRECTORY_REF_EXPIRED') {
      return '组织收件人核验引用已过期，请重新在对话发起群发';
    }
    if (error.code === 'EMOBILE_TARGET_ROUTE_CHANGED') {
      return '该联系人旧端路由已变化，请重新核对或重新发起群发';
    }
    if (error.code === 'im_mapping_unavailable') {
      return 'IM 身份映射服务暂不可用，无法核验该旧端联系人，请稍后重试';
    }
  }
  return '旧端组织收件人核验失败，暂不可发送';
}

/**
 * 新鲜只读预检：无跨轮缓存，并发度 3，支持取消，预检起止冻结并核对快照；
 * 全部异步路由完成后基于最新 store 统一归并 `zulipUserId` 与 `peerKey`、拦截冲突映射与已锁定对象。
 */
export async function runBroadcastPreflight(
  candidates: readonly BroadcastCandidate[],
  payload: BroadcastPayloadDraft,
  signal: AbortSignal,
  locked?: LockedBroadcastTargets,
): Promise<PreflightResult> {
  const uniqueCandidates: BroadcastCandidate[] = [];
  const seenIds = new Set<string>();
  for (const item of candidates) {
    if (seenIds.has(item.id)) continue;
    seenIds.add(item.id);
    uniqueCandidates.push(item);
  }

  if (uniqueCandidates.length === 0) {
    return failedPreflightResult({ payloadErrors: ['请至少选择 1 位单聊联系人。'] });
  }
  if (uniqueCandidates.length > MAX_BROADCAST_RECIPIENTS) {
    return failedPreflightResult({ payloadErrors: [`单次群发最多选择 ${MAX_BROADCAST_RECIPIENTS} 位联系人。`] });
  }
  const pendingIdentity = currentIdentityPending();
  if (useAuthStore.getState().status !== 'authenticated' || pendingIdentity !== null) {
    return failedPreflightResult({
      abortedReason: pendingIdentity === 'switching'
        ? '检测到另一标签页正在切换账号，已终止预检。'
        : '当前正在核对登录身份，请等待完成后重新核对群发清单。',
    });
  }

  const startSnapshot = captureFrozenSnapshot();
  if (isOldLockGenerationChanged(locked, startSnapshot.old.scope.generation)) {
    return failedPreflightResult({ abortedReason: OLD_LOCK_GENERATION_CHANGED_REASON });
  }
  const hasPersonCandidates = uniqueCandidates.some((item) => item.kind === 'person');
  const imState = useImStore.getState();

  const resolvedMap = new Map<string, PreflightRecipient>();
  const toResolveViaOld: BroadcastCandidate[] = [];
  const toVerifyOrgOld: BroadcastCandidate[] = [];

  for (const candidate of uniqueCandidates) {
    if (isTargetLocked(candidate, locked)) {
      resolvedMap.set(candidate.id, {
        id: candidate.id,
        name: candidate.name,
        subtitle: candidate.subtitle,
        status: 'blocked',
        zulipUserId: candidate.zulipUserId,
        oldTarget: candidate.oldTarget,
        peerKey: candidate.peerKey,
        reason: '本批次已发送或结果待确认（已永久锁定，不可重复发送）',
        ...orgMetaOf(candidate),
      });
      continue;
    }

    if (candidate.kind === 'old_only') {
      if (candidate.orgSource && !candidate.directoryRef) {
        resolvedMap.set(candidate.id, {
          id: candidate.id,
          name: candidate.name,
          subtitle: candidate.subtitle,
          status: 'blocked',
          peerKey: candidate.peerKey,
          reason: '组织收件人核验引用缺失，请重新发起群发',
          ...orgMetaOf(candidate),
        });
      } else if (!startSnapshot.old.probed) {
        resolvedMap.set(candidate.id, {
          id: candidate.id,
          name: candidate.name,
          subtitle: candidate.subtitle,
          status: 'blocked',
          peerKey: candidate.peerKey,
          reason: '旧端状态探测中，请稍候重检',
          ...orgMetaOf(candidate),
        });
      } else if (startSnapshot.old.phase === 'disabled' || startSnapshot.old.phase === 'unbound') {
        resolvedMap.set(candidate.id, {
          id: candidate.id,
          name: candidate.name,
          subtitle: candidate.subtitle,
          status: 'blocked',
          peerKey: candidate.peerKey,
          reason: '旧端未启用或未绑定，无法发送给仅旧端联系人',
          ...orgMetaOf(candidate),
        });
      } else if (startSnapshot.old.phase !== 'ready' || !startSnapshot.old.scope.generation) {
        resolvedMap.set(candidate.id, {
          id: candidate.id,
          name: candidate.name,
          subtitle: candidate.subtitle,
          status: 'blocked',
          peerKey: candidate.peerKey,
          reason: '旧端未就绪，暂时无法确认去向',
          ...orgMetaOf(candidate),
        });
      } else if (candidate.orgSource) {
        toVerifyOrgOld.push(candidate);
      } else {
        const validTarget = resolveCurrentOldOnlyTarget(
          candidate,
          useEMobile.getState().targets,
          startSnapshot.old.scope.generation,
        );
        if (!validTarget) {
          resolvedMap.set(candidate.id, {
            id: candidate.id,
            name: candidate.name,
            subtitle: candidate.subtitle,
            status: 'blocked',
            peerKey: candidate.peerKey,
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
        ...orgMetaOf(candidate),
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
        ...orgMetaOf(candidate),
      });
    } else if (startSnapshot.old.phase === 'disabled' || startSnapshot.old.phase === 'unbound') {
      resolvedMap.set(candidate.id, {
        id: candidate.id,
        name: user.full_name,
        subtitle: candidate.subtitle,
        status: 'ready',
        channel: 'new',
        zulipUserId: uid,
        ...orgMetaOf(candidate),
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
        ...orgMetaOf(candidate),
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
      return failedPreflightResult({ abortedReason: preflightFatalReason(fatalError) });
    }

    const expectedGen = startSnapshot.old.scope.generation;
    const liveOldAfterPeers = indexCurrentOldPeerGroups(useEMobile.getState().targets, expectedGen);
    for (const item of toResolveViaOld) {
      const uid = item.zulipUserId!;
      const resolved = peerResults.get(item.id);
      // 保留该人的当前代次 peerKey（即便最终路由走新版，亦用于终态去重与批次锁定）
      const localPeerKeys = liveOldAfterPeers.byZulipUserId.get(uid);
      const uniqueLocalPeerKey = localPeerKeys && localPeerKeys.size === 1 ? [...localPeerKeys][0] : undefined;
      const localOldGroup = uniqueLocalPeerKey ? liveOldAfterPeers.byPeerKey.get(uniqueLocalPeerKey) : undefined;
      const knownOldTarget = resolved?.target ?? (localOldGroup ? bestOldAlias(localOldGroup.targets) : undefined);
      const knownPeerKey = resolved?.target?.peerKey ?? uniqueLocalPeerKey;
      const subtitle = appendOldTitleSubtitle(item.name, item.subtitle, knownOldTarget?.title);

      if (resolved?.channel === 'new') {
        resolvedMap.set(item.id, {
          id: item.id,
          name: item.name,
          subtitle,
          status: 'ready',
          channel: 'new',
          zulipUserId: uid,
          ...(knownPeerKey !== undefined ? { peerKey: knownPeerKey } : {}),
          ...(knownOldTarget !== undefined ? { oldTarget: knownOldTarget } : {}),
          ...orgMetaOf(item),
        });
      } else if (
        resolved?.channel === 'old'
        && resolved.target
        && resolved.target.peerKeyGeneration === expectedGen
      ) {
        resolvedMap.set(item.id, {
          id: item.id,
          name: item.name,
          subtitle,
          status: 'ready',
          channel: 'old',
          zulipUserId: uid,
          oldTarget: resolved.target,
          peerKey: resolved.target.peerKey,
          ...orgMetaOf(item),
        });
      } else {
        resolvedMap.set(item.id, {
          id: item.id,
          name: item.name,
          subtitle,
          status: 'blocked',
          zulipUserId: uid,
          ...(knownPeerKey !== undefined ? { peerKey: knownPeerKey } : {}),
          reason: '暂时无法确认消息去向',
          ...orgMetaOf(item),
        });
      }
    }
  }

  if (toVerifyOrgOld.length > 0) {
    const roundAbort = new AbortController();
    const onOuterAbort = () => roundAbort.abort();
    if (signal.aborted) roundAbort.abort();
    else signal.addEventListener('abort', onOuterAbort, { once: true });

    let cursor = 0;
    let fatalError: unknown = null;
    const orgPeerResults = new Map<
      string,
      { readonly result?: { target?: OldTarget; newOnly?: boolean }; readonly error?: unknown }
    >();

    const worker = async () => {
      while (cursor < toVerifyOrgOld.length && !roundAbort.signal.aborted) {
        const item = toVerifyOrgOld[cursor++]!;
        try {
          const result = await resolveOldDirectoryPeer(item.directoryRef!, roundAbort.signal);
          orgPeerResults.set(item.id, { result });
        } catch (error) {
          if (error instanceof DOMException && error.name === 'AbortError') return;
          if (isOrgPreflightFatalError(error)) {
            if (fatalError === null) fatalError = error;
            roundAbort.abort();
            return;
          }
          orgPeerResults.set(item.id, { error });
        }
      }
    };

    try {
      await Promise.all(
        Array.from({ length: Math.min(PREFLIGHT_CONCURRENCY, toVerifyOrgOld.length) }, () => worker()),
      );
    } finally {
      signal.removeEventListener('abort', onOuterAbort);
    }

    if (signal.aborted) {
      throw new DOMException('Cancelled', 'AbortError');
    }
    if (fatalError !== null) {
      return failedPreflightResult({ abortedReason: preflightFatalReason(fatalError) });
    }

    const expectedGen = startSnapshot.old.scope.generation;
    for (const item of toVerifyOrgOld) {
      const outcome = orgPeerResults.get(item.id);
      const meta = orgMetaOf(item);
      if (!outcome || outcome.error !== undefined) {
        resolvedMap.set(item.id, {
          id: item.id,
          name: item.name,
          subtitle: item.subtitle,
          status: 'blocked',
          peerKey: item.peerKey,
          reason: orgDirectoryPeerBlockReason(outcome?.error),
          ...meta,
        });
        continue;
      }
      const { target, newOnly } = outcome.result ?? {};
      if (newOnly === true) {
        resolvedMap.set(item.id, {
          id: item.id,
          name: item.name,
          subtitle: item.subtitle,
          status: 'blocked',
          peerKey: item.peerKey,
          reason: '该联系人已可使用新版 IM，请重新核对通道或重新发起群发',
          ...meta,
        });
      } else if (!target || !target.peerKey || target.peerKeyGeneration !== expectedGen) {
        resolvedMap.set(item.id, {
          id: item.id,
          name: item.name,
          subtitle: item.subtitle,
          status: 'blocked',
          peerKey: item.peerKey,
          reason: '无法在当前旧端连接中核实该组织收件人，暂不可发送',
          ...meta,
        });
      } else if (item.peerKey !== undefined && target.peerKey !== item.peerKey) {
        resolvedMap.set(item.id, {
          id: item.id,
          name: item.name,
          subtitle: item.subtitle,
          status: 'blocked',
          peerKey: item.peerKey,
          reason: '该组织收件人的旧端标识已变化，已阻断发送，请重新发起群发',
          ...meta,
        });
      } else if (target.zulipUserId !== undefined || target.zulipMappingPending === true) {
        resolvedMap.set(item.id, {
          id: item.id,
          name: item.name,
          subtitle: item.subtitle,
          status: 'blocked',
          peerKey: target.peerKey,
          reason: '该旧端联系人已关联新版账号或映射未就绪，请重新核对通道',
          ...meta,
        });
      } else {
        resolvedMap.set(item.id, {
          id: item.id,
          name: target.title || item.name,
          subtitle: item.subtitle,
          status: 'ready',
          channel: 'old',
          oldTarget: target,
          peerKey: target.peerKey,
          ...meta,
        });
      }
    }
  }

  if (signal.aborted) {
    throw new DOMException('Cancelled', 'AbortError');
  }

  const endSnapshot = captureFrozenSnapshot();
  if (isOldLockGenerationChanged(locked, endSnapshot.old.scope.generation)) {
    return failedPreflightResult({ abortedReason: OLD_LOCK_GENERATION_CHANGED_REASON });
  }
  const endPendingIdentity = currentIdentityPending();
  if (
    useAuthStore.getState().status !== 'authenticated'
    || endPendingIdentity !== null
    || preflightSnapshotDrifted(startSnapshot, endSnapshot, hasPersonCandidates)
  ) {
    return failedPreflightResult({
      abortedReason: endPendingIdentity === 'switching'
        ? '检测到另一标签页正在切换账号，已终止预检。'
        : '预检期间登录身份或 IM 连接状态已变化，本次结果已作废，请重新核对。',
    });
  }

  // ---------- 终态全量归并去重、冲突检查与批次锁定校验 ----------
  const latestOldTargets = useEMobile.getState().targets;
  const activeOldGen = endSnapshot.old.phase === 'ready' ? endSnapshot.old.scope.generation : null;
  const latestOldIndex = indexCurrentOldPeerGroups(latestOldTargets, activeOldGen);

  const peerKeyToZulipIds = new Map<string, Set<number>>();
  for (const [pk, group] of latestOldIndex.byPeerKey) {
    peerKeyToZulipIds.set(pk, new Set(group.zulipUserIds));
  }
  const claimedPeerKeysByPerson = new Set<string>();
  for (const entry of resolvedMap.values()) {
    if (entry.zulipUserId !== undefined && entry.peerKey !== undefined) {
      claimedPeerKeysByPerson.add(entry.peerKey);
      let set = peerKeyToZulipIds.get(entry.peerKey);
      if (!set) {
        set = new Set<number>();
        peerKeyToZulipIds.set(entry.peerKey, set);
      }
      set.add(entry.zulipUserId);
    }
  }

  const conflictedPeerKeys = new Set<string>();
  const conflictedZulipIds = new Set<number>();
  for (const [pk, uids] of peerKeyToZulipIds) {
    if (uids.size > 1) {
      conflictedPeerKeys.add(pk);
      for (const uid of uids) conflictedZulipIds.add(uid);
    }
  }

  const orgConflictedPeerKeys = new Set<string>();
  for (const candidate of uniqueCandidates) {
    if (candidate.kind !== 'old_only' || !candidate.orgSource) continue;
    const entry = resolvedMap.get(candidate.id);
    if (!entry) continue;
    const pk = entry.peerKey ?? candidate.peerKey;
    if (pk !== undefined && claimedPeerKeysByPerson.has(pk)) {
      orgConflictedPeerKeys.add(pk);
    }
  }

  const recipients: PreflightRecipient[] = [];
  const seenZulip = new Set<number>();
  const seenPeerKey = new Set<string>();

  for (const candidate of uniqueCandidates) {
    let entry = resolvedMap.get(candidate.id);
    if (!entry) continue;

    // 仅非组织来源且未阻断的旧端项在同 peerKey 被 person:* 无冲突认领时合并去重；
    // 组织旧端条目（含校验失败）绝不悄然丢弃。
    if (
      candidate.kind === 'old_only'
      && !candidate.orgSource
      && entry.status !== 'blocked'
      && entry.peerKey !== undefined
      && claimedPeerKeysByPerson.has(entry.peerKey)
      && !conflictedPeerKeys.has(entry.peerKey)
    ) {
      continue;
    }

    const isOrgConflict = entry.peerKey !== undefined && orgConflictedPeerKeys.has(entry.peerKey);
    if (
      (entry.peerKey !== undefined && conflictedPeerKeys.has(entry.peerKey))
      || (entry.zulipUserId !== undefined && conflictedZulipIds.has(entry.zulipUserId))
    ) {
      entry = {
        ...entry,
        status: 'blocked',
        channel: undefined,
        reason: '同一旧端标识存在冲突的新版账号映射，已禁止发送',
      };
    } else if (isOrgConflict) {
      if (entry.status === 'ready') {
        entry = {
          ...entry,
          status: 'blocked',
          channel: undefined,
          reason: '该联系人同时存在新版账号与旧端组织条目冲突，已阻断发送，请重新核对',
        };
      }
    } else if (candidate.kind === 'old_only' && entry.status === 'ready') {
      const mappedUids = entry.peerKey !== undefined ? peerKeyToZulipIds.get(entry.peerKey) : undefined;
      if (mappedUids && mappedUids.size > 0) {
        entry = {
          ...entry,
          status: 'blocked',
          channel: undefined,
          reason: '该旧端联系人已关联新版账号，请重新选人并核对通道',
        };
      } else if (
        activeOldGen === null
        || !resolveCurrentOldOnlyTarget(entry, latestOldTargets, activeOldGen)
      ) {
        entry = {
          ...entry,
          status: 'blocked',
          channel: undefined,
          reason: '旧端联系人状态已变化，暂不可发送',
        };
      }
    }

    if (entry.status === 'ready' && isTargetLocked(entry, locked)) {
      entry = {
        ...entry,
        status: 'blocked',
        channel: undefined,
        reason: '本批次已发送或结果待确认（已永久锁定，不可重复发送）',
      };
    }

    if (!isOrgConflict) {
      if (entry.zulipUserId !== undefined && seenZulip.has(entry.zulipUserId)) continue;
      if (entry.peerKey !== undefined && seenPeerKey.has(entry.peerKey)) continue;
    }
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
      if (trimmedText && zulipBroadcastLength(payload.text) > liveIm.maxMessageLength) {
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
    if (error.code === 'im_not_ready') {
      return {
        status: 'failed',
        detail: error.message || '新版 IM 未就绪',
        errorCode: error.code,
        stopAll: true,
        stopOld: false,
        stopReason: error.message || '新版 IM 当前未就绪，已停止剩余发送。',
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
    // 提交后返回的 401/409（含 im_mapping_required 等 revalidate 失败）可能已提交上游，保守归为 unconfirmed
    if (error.status === 401 || error.status === 409) {
      return {
        status: 'unconfirmed',
        detail: '提交后认证或映射状态变化，结果待确认（已锁定不可重发）',
        errorCode: error.code,
        stopAll: true,
        stopOld: false,
        stopReason: '认证、映射或连接状态变化，结果待确认，已停止剩余发送。',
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

/** 每人首次提交前基于最新 store 复核收件资格与已冻结身份关系，发现漂移立即停止并要求重新预检。 */
function assertRecipientStillEligible(
  recipient: PreflightRecipient,
  snapshot: FrozenBatchSnapshot,
): void {
  const im = useImStore.getState();
  const old = useEMobile.getState();

  if (recipient.channel === 'new') {
    const uid = recipient.zulipUserId;
    const user = uid !== undefined ? im.users[uid] : undefined;
    if (uid === undefined || !user || !user.is_active || user.is_bot || user.user_id === im.selfId) {
      throw new BroadcastStopError(
        'recipient_eligibility_drifted',
        `联系人「${recipient.name}」的新版账号状态已变化，已停止剩余发送，请重新核对。`,
      );
    }
    if (recipient.peerKey !== undefined && snapshot.old.phase === 'ready' && snapshot.old.scope.generation) {
      const group = indexCurrentOldPeerGroups(old.targets, snapshot.old.scope.generation).byPeerKey.get(recipient.peerKey);
      if (group && group.zulipUserIds.size > 0 && (group.zulipUserIds.size > 1 || !group.zulipUserIds.has(uid))) {
        throw new BroadcastStopError(
          'recipient_eligibility_drifted',
          `联系人「${recipient.name}」的身份映射已变化，已停止剩余发送，请重新核对。`,
        );
      }
    }
    return;
  }

  const target = recipient.oldTarget;
  const expectedGen = snapshot.old.scope.generation;
  if (!target || !expectedGen) {
    throw new BroadcastStopError(
      'recipient_eligibility_drifted',
      `联系人「${recipient.name}」的旧端目标不可用，已停止剩余发送，请重新核对。`,
    );
  }
  const live = old.targets[targetKey(target)];
  if (
    !live
    || live.isGroup
    || live.isNotification
    || live.unresolved
    || live.isSelf
    || live.zulipMappingPending === true
    || live.peerKeyGeneration !== expectedGen
    || live.peerKey !== recipient.peerKey
  ) {
    throw new BroadcastStopError(
      'recipient_eligibility_drifted',
      `联系人「${recipient.name}」的旧端会话状态已变化，已停止剩余发送，请重新核对。`,
    );
  }

  const group = recipient.peerKey
    ? indexCurrentOldPeerGroups(old.targets, expectedGen).byPeerKey.get(recipient.peerKey)
    : undefined;
  if (group?.hasMappingPending) {
    throw new BroadcastStopError(
      'recipient_eligibility_drifted',
      `联系人「${recipient.name}」的身份映射未就绪，已停止剩余发送，请重新核对。`,
    );
  }

  if (recipient.zulipUserId === undefined) {
    if (live.zulipUserId !== undefined || (group && group.zulipUserIds.size > 0)) {
      throw new BroadcastStopError(
        'recipient_eligibility_drifted',
        `联系人「${recipient.name}」已关联新版账号，已停止剩余发送，请重新核对。`,
      );
    }
  } else {
    const user = im.users[recipient.zulipUserId];
    if (
      live.zulipUserId !== recipient.zulipUserId
      || (group && (group.zulipUserIds.size > 1 || !group.zulipUserIds.has(recipient.zulipUserId)))
      || (im.phase === 'ready' && (!user || !user.is_active || user.is_bot || user.user_id === im.selfId))
    ) {
      throw new BroadcastStopError(
        'recipient_eligibility_drifted',
        `联系人「${recipient.name}」的账号状态或身份映射已变化，已停止剩余发送，请重新核对。`,
      );
    }
  }
}

async function assertOrgOldDirectoryPeerValid(
  recipient: PreflightRecipient,
  expectedGeneration: string | null,
  signal: AbortSignal,
): Promise<void> {
  if (recipient.channel !== 'old' || !recipient.orgSource) return;
  if (!recipient.directoryRef || !recipient.peerKey || !expectedGeneration) {
    throw new BroadcastStopError(
      'org_directory_ref_invalid',
      `组织收件人「${recipient.name}」的旧端核验引用缺失，已阻断提交并停止剩余发送。`,
    );
  }
  let resolved: { target?: OldTarget; newOnly?: boolean };
  try {
    resolved = await resolveOldDirectoryPeer(recipient.directoryRef, signal);
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new BroadcastStopError('cancelled', '已停止剩余发送。');
    }
    if (error instanceof ApiError) {
      if (error.code === 'EMOBILE_DIRECTORY_REF_EXPIRED') {
        throw new BroadcastStopError(
          error.code,
          `组织收件人「${recipient.name}」的核验引用已过期，已阻断提交并停止剩余发送，请重新在对话发起群发。`,
        );
      }
      if (error.code === 'EMOBILE_TARGET_ROUTE_CHANGED') {
        throw new BroadcastStopError(
          error.code,
          `组织收件人「${recipient.name}」的旧端路由已变化，已阻断提交并停止剩余发送，请重新核对。`,
        );
      }
      if (error.code === 'im_mapping_unavailable') {
        throw new BroadcastStopError(
          error.code,
          `IM 身份映射服务暂不可用，无法复核组织收件人「${recipient.name}」，已阻断提交并停止剩余发送。`,
        );
      }
      throw new BroadcastStopError(
        error.code,
        `提交前复核组织收件人「${recipient.name}」失败，已阻断提交并停止剩余发送。`,
      );
    }
    throw new BroadcastStopError(
      'org_directory_peer_check_failed',
      `提交前复核组织收件人「${recipient.name}」失败，已阻断提交并停止剩余发送。`,
    );
  }

  if (
    resolved.newOnly === true
    || !resolved.target
    || resolved.target.peerKeyGeneration !== expectedGeneration
    || resolved.target.peerKey !== recipient.peerKey
    || resolved.target.zulipUserId !== undefined
    || resolved.target.zulipMappingPending === true
  ) {
    throw new BroadcastStopError(
      'org_directory_peer_drifted',
      `组织收件人「${recipient.name}」的旧端标识或路由已变化，已阻断提交并停止剩余发送，请重新核对。`,
    );
  }
}

/**
 * 串行群发执行器：
 * - 阶段 A：可取消读取任务状态并下载已勾选的 Chat 产物；
 * - 阶段 B：独立准备新版 Zulip 附件（仅上传 1 次）与旧版 E-Mobile 媒体摘要/缩略图；
 * - 阶段 C：严格串行逐人单聊提交，每步前走统一身份/可见性/通道快照门禁，每人首次提交前复核收件资格。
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
        || !sameSession(old.status, plan.snapshot.old.scope)
      ) {
        throw new BroadcastStopError('old_route_premise_drifted', '旧端状态变化影响了路由前提，已停止剩余发送。');
      }
    }
    if (plan.oldCount > 0) {
      if (old.status.phase !== 'ready' || !sameSession(old.status, plan.snapshot.old.scope)) {
        throw new BroadcastStopError('old_snapshot_drifted', '旧版 IM 连接状态已变化，已停止剩余发送。');
      }
    }
  };

  const assertNotSwitching = () => {
    if (gates.wasSwitchingTerminated() || currentIdentityPending() === 'switching') {
      throw new BroadcastStopError('identity_switching', '检测到另一标签页正在切换账号，已终止群发。');
    }
  };

  const assertCanProceed = async () => {
    assertNotSwitching();
    if (!isRunAlive() || signal.aborted) {
      throw new BroadcastStopError('cancelled', '已停止剩余发送。');
    }
    assertBatchChannels();

    const resumePhase = currentPhase;
    const resumeText = currentStatusText;

    if (currentIdentityPending() === 'rechecking') {
      await gates.waitIfRechecking(signal, (paused) => {
        if (paused) emit('paused_identity', '正在核对当前登录身份，确认后自动继续…');
        else emit(resumePhase, resumeText);
      });
    }
    assertNotSwitching();

    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
      await gates.waitUntilVisible(signal, (paused) => {
        if (paused) emit('paused_hidden', '页面已切至后台，切回前台核对身份后继续…');
        else emit(resumePhase, resumeText);
      });
      assertNotSwitching();
      if (currentIdentityPending() === 'rechecking') {
        await gates.waitIfRechecking(signal, (paused) => {
          if (paused) emit('paused_identity', '切回前台正在复核身份，确认后自动继续…');
          else emit(resumePhase, resumeText);
        });
      }
    }

    assertNotSwitching();
    if (!isRunAlive() || signal.aborted) {
      throw new BroadcastStopError('cancelled', '已停止剩余发送。');
    }
    assertBatchChannels();
  };

  const needsAsyncGateWait = (): boolean => (
    currentIdentityPending() === 'rechecking'
    || (typeof document !== 'undefined' && document.visibilityState === 'hidden')
  );

  // 紧贴实际提交前的组织旧端复核：在 directoryPeer 在途期间监听页面隐藏/焦点切回与身份复核通知，
  // 一旦在途发生中断（即便返回瞬间已恢复可见或复核结束），强制重新等待门禁并再次复核。
  const assertOrgOldReadyToSubmit = async (recipient: PreflightRecipient) => {
    const MAX_REVERIFY_ATTEMPTS = 3;
    for (let attempt = 0; attempt < MAX_REVERIFY_ATTEMPTS; attempt += 1) {
      await assertCanProceed();
      assertRecipientStillEligible(recipient, plan.snapshot);

      let interrupted = false;
      const checkPendingOrHidden = () => {
        if (
          currentIdentityPending() !== null
          || (typeof document !== 'undefined' && document.visibilityState === 'hidden')
        ) {
          interrupted = true;
        }
      };
      const onVisibility = () => {
        if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
          interrupted = true;
        } else {
          checkPendingOrHidden();
        }
      };
      const onFocus = () => {
        interrupted = true;
      };
      if (typeof document !== 'undefined') {
        document.addEventListener('visibilitychange', onVisibility);
      }
      if (typeof window !== 'undefined') {
        window.addEventListener('focus', onFocus);
      }
      let authChannel: BroadcastChannel | null = null;
      try {
        if (typeof BroadcastChannel !== 'undefined') {
          authChannel = new BroadcastChannel('eternalai-auth');
          authChannel.onmessage = () => {
            interrupted = true;
          };
        }
      } catch {
        authChannel = null;
      }

      try {
        checkPendingOrHidden();
        await assertOrgOldDirectoryPeerValid(recipient, plan.snapshot.old.scope.generation, signal);
        checkPendingOrHidden();
      } finally {
        if (typeof document !== 'undefined') {
          document.removeEventListener('visibilitychange', onVisibility);
        }
        if (typeof window !== 'undefined') {
          window.removeEventListener('focus', onFocus);
        }
        authChannel?.close();
      }

      assertNotSwitching();
      if (!isRunAlive() || signal.aborted) {
        throw new BroadcastStopError('cancelled', '已停止剩余发送。');
      }
      assertBatchChannels();
      assertRecipientStillEligible(recipient, plan.snapshot);
      if (!interrupted && !needsAsyncGateWait()) return;
    }
    throw new BroadcastStopError(
      'org_directory_peer_interrupted',
      `提交前复核组织收件人「${recipient.name}」期间页面切至后台或触发身份复核，已停止剩余发送，请保持页面在前台后重试。`,
    );
  };

  // ---------- 阶段 A：核验并下载用户已勾选的 Chat 产物 ----------
  const downloadedFiles: File[] = [];
  try {
    if (plan.selectedArtifacts.length > 0) {
      emit('preparing_artifacts', `正在读取并核验 ${plan.selectedArtifacts.length} 个附件…`);
      for (const ref of plan.selectedArtifacts) {
        await assertCanProceed();
        if (ref.jobId !== undefined) {
          const { data: job } = await requestWithResponse<BackgroundJobResponse>({
            url: `/api/v1/background-jobs/${encodeURIComponent(ref.jobId)}`,
            method: 'GET',
            signal,
          });
          assertNotSwitching();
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
      if (zulipBroadcastLength(zulipFinalContent) > maxLen) {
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
        if (recipient.channel === 'old' && recipient.orgSource && allFiles.length === 0) {
          await assertOrgOldReadyToSubmit(recipient);
        } else {
          await assertCanProceed();
          assertRecipientStillEligible(recipient, plan.snapshot);
        }
      } catch (gateError) {
        stopReason = gateError instanceof BroadcastStopError ? gateError.message : '已停止剩余发送。';
        stopCode = gateError instanceof BroadcastStopError ? gateError.code : 'stopped';
        break;
      }

      records[i] = { recipient, status: 'sending', detail: '正在提交…' };
      emit('sending', `正在发送（${i + 1} / ${records.length}）：${recipient.name}`);

      if (recipient.channel === 'new') {
        const uid = recipient.zulipUserId!;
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

      const target = recipient.oldTarget!;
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
          beforeStep: async (step) => {
            if ((step === 'submitMediaText' || step === 'upload') && recipient.orgSource) {
              await assertOrgOldReadyToSubmit(recipient);
              return;
            }
            await assertCanProceed();
            if (step === 'submitMediaText' || step === 'upload') {
              assertRecipientStillEligible(recipient, plan.snapshot);
            }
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

    const { sent, failed, unconfirmed, pending } = summarizeDeliveryRecords(records);
    const finalStopReason = stopReason ?? (oldChannelHalted ? oldHaltReason : undefined);
    if (finalStopReason !== undefined) {
      console.warn('[im-broadcast]', {
        stage: 'stopped',
        reasonCode: stopCode ?? 'old_channel_halted',
        sent,
        failed,
        unconfirmed,
        pending,
      });
      return emit('stopped', '群发已停止。', finalStopReason);
    }

    console.info('[im-broadcast]', {
      stage: 'completed',
      sent,
      failed,
      unconfirmed,
      pending,
      newCount: plan.newCount,
      oldCount: plan.oldCount,
    });
    return emit('completed', '本批群发处理完成。');
  } catch (error) {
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
