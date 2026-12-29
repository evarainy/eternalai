import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, Progress, Space, Tag } from 'antd';
import { ApiError } from '../../../api/mutator';
import type {
  ImBroadcastProposal,
  ImBroadcastResolvedRecipient,
} from '../../../contracts/imBroadcastProposal';
import { Icon } from '../../../shared/ui/Icon';
import {
  refreshOldOnEntry,
  resolveOldDirectoryPeer,
  searchOld,
  startOldOnce,
  useEMobile,
} from '../emobile/store';
import { retryIm, useImStore } from '../zulip/imStore';
import { Avatar } from './Avatar';
import { DeliveryStatusTag } from './BroadcastDrawer';
import {
  MAX_BROADCAST_RECIPIENTS,
  OLD_LOCK_GENERATION_CHANGED_REASON,
  OLD_MAX_FILES,
  OLD_MAX_FILE_BYTES,
  isTargetLocked,
  matchCanonicalRecipientName,
  normalizeZulipBroadcastText,
  zulipBroadcastLength,
} from './broadcastEngine';
import type { BroadcastCandidate, BroadcastDraftArtifact } from './broadcastEngine';
import {
  CANDIDATE_PAGE_SIZE,
  formatBytes,
  getLiveBroadcastBatch,
  updateLiveBroadcastBatch,
  useBroadcastController,
  type LiveBroadcastBatchEntry,
} from './useBroadcastController';
import { oldAvatar, personAvatar, userDept, userTitle } from './viewModel';
import styles from './ChatBroadcastCard.module.css';

const OLD_LOOKUP_CONCURRENCY = 3;
const AUTO_PREFLIGHT_DEBOUNCE_MS = 200;
const EMPTY_RESOLVED_RECIPIENTS: readonly ImBroadcastResolvedRecipient[] = [];
const EXPIRED_DIRECTORY_REF_REASON = '目录核验引用已过期，已停止重试，请重新在对话发起群发提案。';
const MAPPING_UNAVAILABLE_REASON = 'IM 映射校验暂不可用，请重新在对话发起群发';
const OTHER_DEPT_LABEL = '其他 / 未标明部门';

function hasOwn(obj: object, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

function cloneNullRecord<T>(source?: Readonly<Record<string, T>>): Record<string, T> {
  const out = Object.create(null) as Record<string, T>;
  if (source) {
    for (const key of Object.keys(source)) {
      out[key] = source[key]!;
    }
  }
  return out;
}

function explicitNameStateKey(name: string): string {
  return `name:${name}`;
}

function formatOrgMeta(department?: string, jobTitle?: string): string {
  return [department?.trim(), jobTitle?.trim()].filter(Boolean).join(' · ');
}

function formatOrgDisplayName(
  entry: Pick<ImBroadcastResolvedRecipient, 'name' | 'department' | 'jobTitle'>,
): string {
  const meta = formatOrgMeta(entry.department, entry.jobTitle);
  return meta ? `${entry.name}（${meta}）` : entry.name;
}

function formatSyncedAt(raw: string | null): string {
  if (!raw) return '未知';
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`;
}

function buildIncludeDeputiesPrompt(originalScope: string, currentText: string): string {
  const scope = originalScope.trim();
  const header = !scope
    ? '请发给各部门负责人（含副职）'
    : /^(?:请?群?发给)/.test(scope)
      ? `${scope}（含副职）`
      : scope.startsWith('给')
        ? `请发${scope}（含副职）`
        : `请发给${scope}（含副职）`;
  return currentText.length > 0 ? `${header}，正文：\n${currentText}` : header;
}

export interface ChatBroadcastCardProps {
  readonly proposal: ImBroadcastProposal;
  readonly authGeneration: number;
  readonly sessionId: string | null;
  readonly conversationGeneration: number;
  readonly restrictedArtifactIds: ReadonlySet<string>;
  readonly isArtifactUploaded: (authGeneration: number, artifactId: string) => boolean;
  readonly onPrefillPrompt?: (prompt: string) => void;
}

interface OldLookupState {
  readonly generation: string | null;
  readonly revision: number;
  readonly status: 'idle' | 'searching' | 'done';
  readonly failedNames: ReadonlyMap<string, string>;
  readonly generationDrifted: boolean;
}

type OrgOldPeerLookupOutcome =
  | { readonly kind: 'resolved'; readonly peerKey: string }
  | { readonly kind: 'new_only' }
  | { readonly kind: 'unmatched' }
  | { readonly kind: 'incomplete'; readonly reason: string };

interface OrgOldPeerLookupState {
  readonly generation: string | null;
  readonly revision: number;
  readonly status: 'idle' | 'searching' | 'done';
  readonly outcomes: ReadonlyMap<string, OrgOldPeerLookupOutcome>;
  readonly generationDrifted: boolean;
}

interface ResolutionBase {
  readonly stateKey: string;
  readonly displayLabel: string;
  readonly isUnitLeader: boolean;
  readonly orgEntry?: ImBroadcastResolvedRecipient;
}

type RecipientResolution =
  | (ResolutionBase & { readonly state: 'loading' })
  | (ResolutionBase & { readonly state: 'ignored' })
  | (ResolutionBase & { readonly state: 'disambiguated'; readonly candidateId: string })
  | (ResolutionBase & { readonly state: 'resolved'; readonly candidate: BroadcastCandidate })
  | (ResolutionBase & { readonly state: 'ambiguous'; readonly matches: readonly BroadcastCandidate[] })
  | (ResolutionBase & {
      readonly state: 'incomplete';
      readonly reason: string;
      readonly retryable: boolean;
      readonly matches: readonly BroadcastCandidate[];
    })
  | (ResolutionBase & { readonly state: 'unmatched'; readonly reason?: string });

function candidateChannelTag(candidate: BroadcastCandidate) {
  if (candidate.kind === 'old_only') {
    return <Tag>仅旧版 IM</Tag>;
  }
  if (candidate.oldTarget !== undefined || candidate.peerKey !== undefined) {
    return <Tag color="blue">新版+旧版 IM</Tag>;
  }
  return <Tag color="cyan">新版 IM</Tag>;
}

function LiveChatBroadcastCard({
  batch,
  proposal,
  authGeneration,
  restrictedArtifactIds,
  isArtifactUploaded,
  onPrefillPrompt,
}: {
  readonly batch: LiveBroadcastBatchEntry;
  readonly proposal: ImBroadcastProposal;
  readonly authGeneration: number;
  readonly restrictedArtifactIds: ReadonlySet<string>;
  readonly isArtifactUploaded: (authGeneration: number, artifactId: string) => boolean;
  readonly onPrefillPrompt?: (prompt: string) => void;
}) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const resolvedRecipients = proposal.resolvedRecipients ?? EMPTY_RESOLVED_RECIPIENTS;
  const audienceMeta = proposal.audienceMeta;

  // R3 P0-05：提案携带的 Chat 附件强制复用本认证代次实传与非受限二次资格过滤。
  const { initialArtifacts, droppedAttachmentCount } = useMemo(() => {
    const eligible: BroadcastDraftArtifact[] = [];
    let dropped = 0;
    for (const item of proposal.attachments) {
      if (
        isArtifactUploaded(authGeneration, item.artifactId)
        && !restrictedArtifactIds.has(item.artifactId)
      ) {
        eligible.push({
          artifactId: item.artifactId,
          filename: item.filename,
          selected: true,
        });
      } else {
        dropped += 1;
      }
    }
    return { initialArtifacts: eligible, droppedAttachmentCount: dropped };
  }, [proposal.attachments, authGeneration, restrictedArtifactIds, isArtifactUploaded]);

  const restoredEditor = batch.editorState;
  const sessionBinding = useMemo(() => ({
    authGeneration: batch.authGeneration,
    sessionId: batch.sessionId,
    conversationGeneration: batch.conversationGeneration,
  }), [batch.authGeneration, batch.sessionId, batch.conversationGeneration]);

  const ctrl = useBroadcastController({
    batchId: batch.batchId,
    persistInRegistry: true,
    sessionBinding,
    initialText: restoredEditor?.text ?? proposal.text,
    initialArtifacts: restoredEditor?.artifacts ?? initialArtifacts,
    initialLocalFiles: restoredEditor?.localFiles ?? batch.claimedLocalFiles,
    initialSelectedMap: restoredEditor?.selectedMap ?? {},
    initialOrgOldPeerRefs: batch.orgOldPeerRefs,
    initialLockedTargets: batch.lockedTargets,
    initialExecution: batch.lastProgress,
    shouldMarkSwitchingPreflight: () => true,
  });

  const [autoSelectedByKey, setAutoSelectedByKey] = useState<Record<string, string>>(
    () => cloneNullRecord(restoredEditor?.resolution?.autoSelectedByName),
  );
  const [manualSelectedIds, setManualSelectedIds] = useState<string[]>(
    () => [...(restoredEditor?.resolution?.manualSelectedIds ?? [])],
  );
  const [autoDismissedKeys, setAutoDismissedKeys] = useState<string[]>(
    () => [...(restoredEditor?.resolution?.autoDismissedNames ?? [])],
  );
  const [ignoredKeys, setIgnoredKeys] = useState<string[]>(
    () => [...(restoredEditor?.resolution?.ignoredNames ?? [])],
  );
  const [disambiguatedByKey, setDisambiguatedByKey] = useState<Record<string, string>>(
    () => cloneNullRecord(restoredEditor?.resolution?.disambiguated),
  );
  const [searchOpen, setSearchOpen] = useState(
    proposal.recipients.length === 0 && resolvedRecipients.length === 0,
  );
  const [collapsedDepts, setCollapsedDepts] = useState<ReadonlySet<string>>(() => new Set());
  const [localFileNotice, setLocalFileNotice] = useState<string | null>(null);
  const [lookupRevision, setLookupRevision] = useState(0);
  const [oldLookup, setOldLookup] = useState<OldLookupState>(() => ({
    generation: null,
    revision: -1,
    status: 'idle',
    failedNames: new Map<string, string>(),
    generationDrifted: false,
  }));
  const [orgOldLookup, setOrgOldLookup] = useState<OrgOldPeerLookupState>(() => ({
    generation: null,
    revision: -1,
    status: 'idle',
    outcomes: new Map<string, OrgOldPeerLookupOutcome>(),
    generationDrifted: false,
  }));
  const expiredOrgKeysRef = useRef<Set<string>>(new Set());
  const registerOrgOldPeerRefRef = useRef(ctrl.registerOrgOldPeerRef);
  registerOrgOldPeerRefRef.current = ctrl.registerOrgOldPeerRef;

  const oldDirRefEntries = useMemo(
    () => resolvedRecipients.filter((entry) => entry.identityStatus === 'old_directory_ref'),
    [resolvedRecipients],
  );

  // 脱敏记录组织语义提案载入阶段与数量（绝不记录姓名、岗位或 directoryRef）。
  useEffect(() => {
    if (resolvedRecipients.length === 0) return;
    let zulipVerified = 0;
    let oldDirectoryRef = 0;
    let mappingUnavailable = 0;
    let unitLeaders = 0;
    for (const entry of resolvedRecipients) {
      if (entry.identityStatus === 'zulip_verified') zulipVerified += 1;
      else if (entry.identityStatus === 'old_directory_ref') oldDirectoryRef += 1;
      else mappingUnavailable += 1;
      if (entry.isUnitLeader) unitLeaders += 1;
    }
    console.info('[im-broadcast]', {
      stage: 'org_proposal_loaded',
      explicitNames: proposal.recipients.length,
      resolvedCount: resolvedRecipients.length,
      zulipVerified,
      oldDirectoryRef,
      mappingUnavailable,
      unitLeaders,
      hasAudienceMeta: audienceMeta !== undefined,
    });
  }, [proposal.proposalId, proposal.recipients.length, resolvedRecipients, audienceMeta]);

  // 同步编辑态至批次内存注册表，保证同会话重挂载保留消歧、移除、正文与附件状态。
  useEffect(() => {
    updateLiveBroadcastBatch(batch.batchId, {
      editorState: {
        text: ctrl.text,
        artifacts: ctrl.artifacts,
        localFiles: ctrl.localFiles,
        selectedMap: ctrl.selectedMap,
        resolution: {
          autoSelectedByName: autoSelectedByKey,
          manualSelectedIds,
          autoDismissedNames: autoDismissedKeys,
          ignoredNames: ignoredKeys,
          disambiguated: disambiguatedByKey,
        },
      },
    });
  }, [
    batch.batchId,
    ctrl.text,
    ctrl.artifacts,
    ctrl.localFiles,
    ctrl.selectedMap,
    autoSelectedByKey,
    manualSelectedIds,
    autoDismissedKeys,
    ignoredKeys,
    disambiguatedByKey,
  ]);

  const imLoading = ctrl.imPhase === 'idle' || ctrl.imPhase === 'loading';
  const imFailed = ctrl.imPhase === 'failed';
  const imOfflineUnavailable = ctrl.imPhase === 'ready' && ctrl.imOffline;
  const oldInitialProbeFailed = !ctrl.oldProbed && ctrl.oldPhase === 'unavailable';
  const oldLoading = (!ctrl.oldProbed && !oldInitialProbeFailed)
    || ctrl.oldPhase === 'idle'
    || ctrl.oldPhase === 'starting'
    || ctrl.oldPhase === 'authenticating'
    || ctrl.oldPhase === 'reconnecting';
  const oldReady = ctrl.oldProbed && ctrl.oldPhase === 'ready' && ctrl.oldGeneration !== null;
  const oldOff = ctrl.oldProbed && (ctrl.oldPhase === 'disabled' || ctrl.oldPhase === 'unbound');
  const oldFailed = !oldLoading && !oldReady && !oldOff;

  // 旧端就绪时按并发 ≤ 3 查找显式提案收件人姓名（zulip_verified 组织条目不走 searchOld），并严格校验连接代次未漂移。
  useEffect(() => {
    if (proposal.recipients.length === 0 || !oldReady || ctrl.oldGeneration === null) {
      return undefined;
    }
    const expectedGen = ctrl.oldGeneration;
    const controller = new AbortController();
    setOldLookup({
      generation: expectedGen,
      revision: lookupRevision,
      status: 'searching',
      failedNames: new Map<string, string>(),
      generationDrifted: false,
    });

    const names = [...proposal.recipients];
    const failedNames = new Map<string, string>();
    let cursor = 0;
    let drifted = false;
    let rateLimited = false;

    const worker = async () => {
      while (cursor < names.length && !controller.signal.aborted) {
        const name = names[cursor++]!;
        try {
          await searchOld(name, controller.signal, true);
          if (useEMobile.getState().status.generation !== expectedGen) {
            drifted = true;
            controller.abort();
            return;
          }
        } catch (error) {
          if (error instanceof ApiError && error.code === 'EMOBILE_CONNECTION_CHANGED') {
            drifted = true;
            controller.abort();
            return;
          }
          if (controller.signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) {
            return;
          }
          if (error instanceof ApiError && error.status === 429) {
            rateLimited = true;
            failedNames.set(name, '旧端查找触发频率限制（429），请稍后重试查找');
            controller.abort();
            return;
          }
          failedNames.set(name, '旧端查找失败，请重试查找或手动搜索联系人');
        }
      }
    };

    void Promise.all(
      Array.from({ length: Math.min(OLD_LOOKUP_CONCURRENCY, names.length) }, () => worker()),
    ).then(() => {
      if (rateLimited) {
        for (const name of names) {
          if (!failedNames.has(name)) {
            failedNames.set(name, '旧端查找触发频率限制（429），请稍后重试查找');
          }
        }
      }
      if (!drifted && useEMobile.getState().status.generation !== expectedGen) {
        drifted = true;
      }
      if (controller.signal.aborted && !drifted && !rateLimited) return;
      setOldLookup({
        generation: expectedGen,
        revision: lookupRevision,
        status: 'done',
        failedNames,
        generationDrifted: drifted,
      });
    });

    return () => {
      controller.abort();
    };
  }, [proposal.recipients, oldReady, ctrl.oldGeneration, lookupRevision]);

  // 旧端就绪时按并发 ≤ 3 调用 directoryPeer 核验组织 old_directory_ref 条目；过期条目永不重试。
  useEffect(() => {
    if (oldDirRefEntries.length === 0 || !oldReady || ctrl.oldGeneration === null) {
      return undefined;
    }
    const expectedGen = ctrl.oldGeneration;
    const outcomes = new Map<string, OrgOldPeerLookupOutcome>();
    const pendingEntries: ImBroadcastResolvedRecipient[] = [];
    let expiredCount = 0;
    for (const entry of oldDirRefEntries) {
      if (expiredOrgKeysRef.current.has(entry.key)) {
        expiredCount += 1;
      } else {
        pendingEntries.push(entry);
      }
    }

    if (pendingEntries.length === 0) {
      setOrgOldLookup({
        generation: expectedGen,
        revision: lookupRevision,
        status: 'done',
        outcomes,
        generationDrifted: false,
      });
      return undefined;
    }

    const controller = new AbortController();
    setOrgOldLookup({
      generation: expectedGen,
      revision: lookupRevision,
      status: 'searching',
      outcomes: new Map(outcomes),
      generationDrifted: false,
    });

    let cursor = 0;
    let drifted = false;
    let rateLimited = false;

    const worker = async () => {
      while (cursor < pendingEntries.length && !controller.signal.aborted) {
        const entry = pendingEntries[cursor++]!;
        const directoryRef = entry.directoryRef!;
        try {
          const result = await resolveOldDirectoryPeer(directoryRef, controller.signal);
          if (useEMobile.getState().status.generation !== expectedGen) {
            drifted = true;
            controller.abort();
            return;
          }
          if (result.newOnly) {
            outcomes.set(entry.key, { kind: 'new_only' });
          } else if (
            result.target
            && result.target.peerKey
            && result.target.peerKeyGeneration === expectedGen
          ) {
            registerOrgOldPeerRefRef.current(`old-peer:${result.target.peerKey}`, {
              directoryRef,
              department: entry.department,
              ...(entry.jobTitle !== undefined ? { jobTitle: entry.jobTitle } : {}),
            });
            outcomes.set(entry.key, { kind: 'resolved', peerKey: result.target.peerKey });
          } else {
            outcomes.set(entry.key, { kind: 'unmatched' });
          }
        } catch (error) {
          if (error instanceof ApiError && error.code === 'EMOBILE_CONNECTION_CHANGED') {
            drifted = true;
            controller.abort();
            return;
          }
          if (controller.signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) {
            return;
          }
          if (error instanceof ApiError) {
            if (error.code === 'EMOBILE_DIRECTORY_REF_EXPIRED') {
              expiredOrgKeysRef.current.add(entry.key);
              expiredCount += 1;
              continue;
            }
            if (error.status === 429) {
              rateLimited = true;
              outcomes.set(entry.key, {
                kind: 'incomplete',
                reason: '旧端目录核验触发频率限制（429），请稍后重试查找',
              });
              controller.abort();
              return;
            }
            if (error.code === 'EMOBILE_TARGET_ROUTE_CHANGED') {
              outcomes.set(entry.key, {
                kind: 'incomplete',
                reason: '该联系人旧端路由已变化，请重试查找或重新在对话发起群发',
              });
              continue;
            }
            if (error.code === 'im_mapping_unavailable') {
              outcomes.set(entry.key, {
                kind: 'incomplete',
                reason: 'IM 映射校验暂不可用，请稍后重试或重新在对话发起群发',
              });
              continue;
            }
            if (
              error.status === 401
              || error.code === 'authentication_required'
              || error.code === 'identity_changed'
            ) {
              outcomes.set(entry.key, {
                kind: 'incomplete',
                reason: '登录身份已失效或变化，请重新登录后再试',
              });
              controller.abort();
              return;
            }
          }
          outcomes.set(entry.key, {
            kind: 'incomplete',
            reason: '旧端目录核验失败，请重试查找或手动搜索联系人',
          });
        }
      }
    };

    void Promise.all(
      Array.from({ length: Math.min(OLD_LOOKUP_CONCURRENCY, pendingEntries.length) }, () => worker()),
    ).then(() => {
      if (rateLimited) {
        for (const entry of pendingEntries) {
          if (!expiredOrgKeysRef.current.has(entry.key) && !outcomes.has(entry.key)) {
            outcomes.set(entry.key, {
              kind: 'incomplete',
              reason: '旧端目录核验触发频率限制（429），请稍后重试查找',
            });
          }
        }
      }
      if (!drifted && useEMobile.getState().status.generation !== expectedGen) {
        drifted = true;
      }
      if (controller.signal.aborted && !drifted && !rateLimited) return;

      let resolvedCount = 0;
      let newOnlyCount = 0;
      let unmatchedCount = 0;
      let incompleteCount = 0;
      for (const item of outcomes.values()) {
        if (item.kind === 'resolved') resolvedCount += 1;
        else if (item.kind === 'new_only') newOnlyCount += 1;
        else if (item.kind === 'unmatched') unmatchedCount += 1;
        else incompleteCount += 1;
      }
      console.info('[im-broadcast]', {
        stage: 'org_old_peer_lookup_done',
        requested: oldDirRefEntries.length,
        resolved: resolvedCount,
        newOnly: newOnlyCount,
        unmatched: unmatchedCount,
        expired: expiredCount,
        incomplete: incompleteCount,
        generationDrifted: drifted,
      });

      setOrgOldLookup({
        generation: expectedGen,
        revision: lookupRevision,
        status: 'done',
        outcomes,
        generationDrifted: drifted,
      });
    });

    return () => {
      controller.abort();
    };
  }, [oldDirRefEntries, oldReady, ctrl.oldGeneration, lookupRevision]);

  const autoDismissedSet = useMemo(() => new Set(autoDismissedKeys), [autoDismissedKeys]);
  const ignoredSet = useMemo(() => new Set(ignoredKeys), [ignoredKeys]);

  const resolutions = useMemo<readonly RecipientResolution[]>(() => {
    const oldLookupPending = oldReady && proposal.recipients.length > 0 && (
      oldLookup.status !== 'done'
      || oldLookup.generation !== ctrl.oldGeneration
      || oldLookup.revision !== lookupRevision
    );
    const orgOldLookupPending = oldReady && oldDirRefEntries.length > 0 && (
      orgOldLookup.status !== 'done'
      || orgOldLookup.generation !== ctrl.oldGeneration
      || orgOldLookup.revision !== lookupRevision
    );
    const waitingExplicitChannels = imLoading || oldLoading || oldLookupPending || orgOldLookupPending;

    const orgList: RecipientResolution[] = resolvedRecipients.map((entry): RecipientResolution => {
      const base: ResolutionBase = {
        stateKey: entry.key,
        displayLabel: formatOrgDisplayName(entry),
        isUnitLeader: entry.isUnitLeader === true,
        orgEntry: entry,
      };
      if (!base.isUnitLeader && ignoredSet.has(entry.key)) {
        return { ...base, state: 'ignored' };
      }

      if (entry.identityStatus === 'mapping_unavailable') {
        return {
          ...base,
          state: 'incomplete',
          reason: MAPPING_UNAVAILABLE_REASON,
          retryable: false,
          matches: [],
        };
      }

      if (entry.identityStatus === 'zulip_verified') {
        if (imLoading) return { ...base, state: 'loading' };
        if (imOfflineUnavailable) {
          return {
            ...base,
            state: 'incomplete',
            reason: '新版 IM 断线重连中，暂不自动选人',
            retryable: false,
            matches: [],
          };
        }
        if (imFailed) {
          return {
            ...base,
            state: 'incomplete',
            reason: '新版 IM 目录未就绪，暂不能自动匹配，请重试查找或手动选择',
            retryable: true,
            matches: [],
          };
        }
        const candidate = ctrl.candidateById.get(`person:${entry.zulipUserId!}`);
        if (candidate) {
          return {
            ...base,
            state: 'resolved',
            candidate: {
              ...candidate,
              orgDepartment: entry.department,
              ...(entry.jobTitle !== undefined ? { orgJobTitle: entry.jobTitle } : {}),
            },
          };
        }
        return {
          ...base,
          state: 'unmatched',
          reason: '未在当前可见的新版 IM 单聊目录中命中该联系人（可能已停用、为本人或不可见）；请手动搜索补选或点击「忽略」。',
        };
      }

      // old_directory_ref
      if (expiredOrgKeysRef.current.has(entry.key)) {
        return {
          ...base,
          state: 'incomplete',
          reason: EXPIRED_DIRECTORY_REF_REASON,
          retryable: false,
          matches: [],
        };
      }
      if (oldOff) {
        return {
          ...base,
          state: 'unmatched',
          reason: '旧版 IM 未启用或未绑定，无法通过旧端投递该联系人；可手动搜索或点击「忽略」。',
        };
      }
      if (oldLoading || orgOldLookupPending) return { ...base, state: 'loading' };
      if (oldFailed) {
        return {
          ...base,
          state: 'incomplete',
          reason: '旧版 IM 未就绪，暂不能核验旧端联系人，请重试查找或手动选择',
          retryable: true,
          matches: [],
        };
      }
      if (orgOldLookup.generationDrifted) {
        return {
          ...base,
          state: 'incomplete',
          reason: '核验期间旧端连接代次已更新，请点击「重试查找」',
          retryable: true,
          matches: [],
        };
      }
      const outcome = orgOldLookup.outcomes.get(entry.key);
      if (!outcome) {
        return {
          ...base,
          state: 'incomplete',
          reason: '旧端目录核验未完成，请重试查找',
          retryable: true,
          matches: [],
        };
      }
      if (outcome.kind === 'incomplete') {
        return {
          ...base,
          state: 'incomplete',
          reason: outcome.reason,
          retryable: true,
          matches: [],
        };
      }
      if (outcome.kind === 'new_only') {
        return {
          ...base,
          state: 'unmatched',
          reason: '该联系人已可使用新版 IM，旧端通道不再适用；请手动搜索新版联系人或点击「忽略」。',
        };
      }
      if (outcome.kind === 'unmatched') {
        return {
          ...base,
          state: 'unmatched',
          reason: '未在旧版 IM 中核实到该单聊联系人；请手动搜索补选或点击「忽略」。',
        };
      }

      const candidate = ctrl.candidateById.get(`old-peer:${outcome.peerKey}`);
      if (candidate) {
        return {
          ...base,
          state: 'resolved',
          candidate: {
            ...candidate,
            orgSource: true,
            directoryRef: entry.directoryRef,
            orgDepartment: entry.department,
            ...(entry.jobTitle !== undefined ? { orgJobTitle: entry.jobTitle } : {}),
          },
        };
      }
      const pendingHit = ctrl.pool.pendingIdentity.some((item) => item.key.endsWith(`:${outcome.peerKey}`));
      if (pendingHit) {
        return {
          ...base,
          state: 'incomplete',
          reason: '该旧端联系人身份映射尚未确认或存在冲突，暂不自动勾选，请稍后重试或手动选择',
          retryable: true,
          matches: [],
        };
      }
      return {
        ...base,
        state: 'unmatched',
        reason: '未在当前可选旧端单聊目录中命中该联系人，请手动搜索补选或点击「忽略」。',
      };
    });

    const explicitList: RecipientResolution[] = proposal.recipients.map((name): RecipientResolution => {
      const stateKey = explicitNameStateKey(name);
      const base: ResolutionBase = {
        stateKey,
        displayLabel: name,
        isUnitLeader: false,
      };
      if (ignoredSet.has(stateKey)) return { ...base, state: 'ignored' };
      if (hasOwn(disambiguatedByKey, stateKey)) {
        return { ...base, state: 'disambiguated', candidateId: disambiguatedByKey[stateKey]! };
      }
      if (waitingExplicitChannels) return { ...base, state: 'loading' };

      const matched = matchCanonicalRecipientName(ctrl.pool, name);
      if (imOfflineUnavailable) {
        return {
          ...base,
          state: 'incomplete',
          reason: '新版 IM 断线重连中，暂不自动选人',
          retryable: false,
          matches: matched.matches,
        };
      }
      if (imFailed) {
        return {
          ...base,
          state: 'incomplete',
          reason: '新版 IM 目录未就绪，暂不能自动匹配，请重试查找或手动选择',
          retryable: true,
          matches: matched.matches,
        };
      }
      if (oldFailed) {
        return {
          ...base,
          state: 'incomplete',
          reason: '旧版 IM 未就绪，暂不能自动匹配，请重试查找或手动选择',
          retryable: true,
          matches: matched.matches,
        };
      }
      if (oldReady && oldLookup.generationDrifted) {
        return {
          ...base,
          state: 'incomplete',
          reason: '查找期间旧端连接代次已更新，请点击「重试查找」',
          retryable: true,
          matches: matched.matches,
        };
      }
      const lookupErr = oldReady ? oldLookup.failedNames.get(name) : undefined;
      if (lookupErr !== undefined) {
        return {
          ...base,
          state: 'incomplete',
          reason: lookupErr,
          retryable: true,
          matches: matched.matches,
        };
      }
      if (matched.hasPendingMatch) {
        return {
          ...base,
          state: 'incomplete',
          reason: '存在身份映射尚未确认的同名联系人，为防误发未自动勾选，请稍后重试查找或手动选择',
          retryable: true,
          matches: matched.matches,
        };
      }
      if (matched.matches.length === 1) {
        return { ...base, state: 'resolved', candidate: matched.matches[0]! };
      }
      if (matched.matches.length >= 2) {
        return { ...base, state: 'ambiguous', matches: matched.matches };
      }
      return { ...base, state: 'unmatched' };
    });

    return [...orgList, ...explicitList];
  }, [
    resolvedRecipients,
    oldDirRefEntries.length,
    proposal.recipients,
    ignoredSet,
    disambiguatedByKey,
    imLoading,
    imOfflineUnavailable,
    imFailed,
    oldLoading,
    oldReady,
    oldOff,
    oldFailed,
    oldLookup,
    orgOldLookup,
    ctrl.oldGeneration,
    lookupRevision,
    ctrl.candidateById,
    ctrl.pool,
  ]);

  const verifiedZulipLeaderIdsRef = useRef<Set<string>>(
    new Set(batch.verifiedUnitLeaders.zulipIds),
  );
  const verifiedOldLeaderCacheRef = useRef<{
    generation: string | null;
    ids: Set<string>;
    peerKeys: Set<string>;
  }>({
    generation: batch.verifiedUnitLeaders.oldGeneration,
    ids: new Set(batch.verifiedUnitLeaders.oldIds),
    peerKeys: new Set(batch.verifiedUnitLeaders.oldPeerKeys),
  });

  const { unitLeaderCandidateIds, unitLeaderPeerKeys } = useMemo(() => {
    if (verifiedOldLeaderCacheRef.current.generation !== ctrl.oldGeneration) {
      verifiedOldLeaderCacheRef.current = {
        generation: ctrl.oldGeneration,
        ids: new Set<string>(),
        peerKeys: new Set<string>(),
      };
    }
    const zulipCache = verifiedZulipLeaderIdsRef.current;
    const oldCache = verifiedOldLeaderCacheRef.current;

    for (const entry of resolvedRecipients) {
      if (!entry.isUnitLeader) continue;
      if (entry.identityStatus === 'zulip_verified' && entry.zulipUserId !== undefined) {
        zulipCache.add(`person:${entry.zulipUserId}`);
      } else if (
        entry.identityStatus === 'old_directory_ref'
        && ctrl.oldGeneration !== null
        && orgOldLookup.generation === ctrl.oldGeneration
      ) {
        const outcome = orgOldLookup.outcomes.get(entry.key);
        if (outcome?.kind === 'resolved') {
          oldCache.ids.add(`old-peer:${outcome.peerKey}`);
          oldCache.peerKeys.add(outcome.peerKey);
        }
      }
    }
    for (const item of resolutions) {
      if (!item.isUnitLeader || item.state !== 'resolved') continue;
      if (item.candidate.kind === 'person') {
        zulipCache.add(item.candidate.id);
      } else if (ctrl.oldGeneration !== null) {
        oldCache.ids.add(item.candidate.id);
      }
      if (ctrl.oldGeneration !== null && item.candidate.peerKey !== undefined) {
        oldCache.peerKeys.add(item.candidate.peerKey);
      }
    }

    const ids = new Set<string>(zulipCache);
    for (const id of oldCache.ids) ids.add(id);
    const peerKeys = new Set<string>(oldCache.peerKeys);
    return { unitLeaderCandidateIds: ids, unitLeaderPeerKeys: peerKeys };
  }, [resolvedRecipients, resolutions, ctrl.oldGeneration, orgOldLookup.generation, orgOldLookup.outcomes]);

  useEffect(() => {
    updateLiveBroadcastBatch(batch.batchId, {
      verifiedUnitLeaders: {
        zulipIds: [...verifiedZulipLeaderIdsRef.current],
        oldGeneration: verifiedOldLeaderCacheRef.current.generation,
        oldIds: [...verifiedOldLeaderCacheRef.current.ids],
        oldPeerKeys: [...verifiedOldLeaderCacheRef.current.peerKeys],
      },
    });
  }, [batch.batchId, unitLeaderCandidateIds, unitLeaderPeerKeys, ctrl.oldGeneration]);

  // 自动勾选非单位领导的唯一精确命中（并禁止任何显式别名自动勾选已落入单位领导名册的候选人）；
  // 若目录刷新或领导条目解析完成导致原自动勾选不再合规，立即撤销自动勾选并作废预检。
  const { setSelectedMap, lockedTargetsRef } = ctrl;
  useEffect(() => {
    if (ctrl.execution !== null || ctrl.oldLockGenerationChanged) return;

    const isProtectedUnitLeader = (candidate: BroadcastCandidate): boolean =>
      unitLeaderCandidateIds.has(candidate.id)
      || (candidate.peerKey !== undefined && unitLeaderPeerKeys.has(candidate.peerKey));

    const resByKey = new Map<string, RecipientResolution>();
    for (const item of resolutions) resByKey.set(item.stateKey, item);

    const nextAuto = cloneNullRecord(autoSelectedByKey);
    let autoChanged = false;
    const toAdd: BroadcastCandidate[] = [];
    const candidateIdsToCheckRevoke = new Set<string>();

    for (const stateKey of Object.keys(autoSelectedByKey)) {
      const prevId = autoSelectedByKey[stateKey]!;
      const res = resByKey.get(stateKey);
      if (
        !res
        || res.isUnitLeader
        || res.state !== 'resolved'
        || unitLeaderCandidateIds.has(prevId)
        || isProtectedUnitLeader(res.candidate)
      ) {
        delete nextAuto[stateKey];
        autoChanged = true;
        candidateIdsToCheckRevoke.add(prevId);
      } else if (res.candidate.id !== prevId) {
        candidateIdsToCheckRevoke.add(prevId);
        if (!isTargetLocked(res.candidate, lockedTargetsRef.current)) {
          nextAuto[stateKey] = res.candidate.id;
          toAdd.push(res.candidate);
        } else {
          delete nextAuto[stateKey];
        }
        autoChanged = true;
      }
    }

    for (const item of resolutions) {
      if (item.isUnitLeader) continue;
      if (
        item.state === 'resolved'
        && !isProtectedUnitLeader(item.candidate)
        && !autoDismissedSet.has(item.stateKey)
        && !hasOwn(nextAuto, item.stateKey)
        && !isTargetLocked(item.candidate, lockedTargetsRef.current)
      ) {
        nextAuto[item.stateKey] = item.candidate.id;
        toAdd.push(item.candidate);
        autoChanged = true;
      }
    }

    if (!autoChanged) return;

    const manualSet = new Set(manualSelectedIds);
    const stillReferencedIds = new Set(Object.values(nextAuto));
    const idsToRemove = new Set<string>();
    for (const cid of candidateIdsToCheckRevoke) {
      if (!manualSet.has(cid) && !stillReferencedIds.has(cid)) {
        idsToRemove.add(cid);
      }
    }

    setAutoSelectedByKey(nextAuto);
    if (idsToRemove.size > 0 || toAdd.length > 0) {
      setSelectedMap((current) => {
        const next: Record<string, BroadcastCandidate> = { ...current };
        let changed = false;
        for (const cid of idsToRemove) {
          if (hasOwn(next, cid)) {
            delete next[cid];
            changed = true;
          }
        }
        let count = Object.keys(next).length;
        for (const candidate of toAdd) {
          if (hasOwn(next, candidate.id)) continue;
          if (isTargetLocked(candidate, lockedTargetsRef.current)) continue;
          if (count >= MAX_BROADCAST_RECIPIENTS) break;
          next[candidate.id] = candidate;
          count += 1;
          changed = true;
        }
        return changed ? next : current;
      });
    }
  }, [
    resolutions,
    unitLeaderCandidateIds,
    unitLeaderPeerKeys,
    autoSelectedByKey,
    manualSelectedIds,
    autoDismissedSet,
    ctrl.execution,
    ctrl.oldLockGenerationChanged,
    setSelectedMap,
    lockedTargetsRef,
  ]);

  const unitLeaderResolutions = useMemo(
    () => resolutions.filter((item) => item.isUnitLeader),
    [resolutions],
  );
  const blockingResolutions = useMemo(
    () => resolutions.filter(
      (item) => !item.isUnitLeader && (
        item.state === 'loading'
        || item.state === 'ambiguous'
        || item.state === 'incomplete'
        || item.state === 'unmatched'
      ),
    ),
    [resolutions],
  );
  const hasRetryableBlocking = useMemo(
    () => blockingResolutions.some(
      (item) => (item.state === 'incomplete' && item.retryable)
        || (item.state === 'unmatched' && item.orgEntry === undefined)
        || item.state === 'ambiguous',
    ),
    [blockingResolutions],
  );
  const hasRetryableLeader = useMemo(
    () => unitLeaderResolutions.some((item) => item.state === 'incomplete' && item.retryable),
    [unitLeaderResolutions],
  );
  const allRequestedResolved = blockingResolutions.length === 0;

  // 仅在 0 未解歧义/不完整/未匹配、Zulip 未处于断线重连、已选 1..80 人且载荷非空时自动执行新鲜预检。
  const preflightKey = useMemo(() => {
    const selectedIds = ctrl.selectedList
      .map((c) => `${c.id}${c.orgSource ? ':org' : ''}`)
      .sort()
      .join(',');
    const artifactIds = ctrl.artifacts.filter((a) => a.selected).map((a) => a.artifactId).join(',');
    const localUids = ctrl.localFiles.map((f) => f.uid).join(',');
    const lockedKey = [
      ...ctrl.lockedTargets.zulipUserIds,
      ...ctrl.lockedTargets.peerKeys,
      ...ctrl.lockedTargets.oldTargetIds,
      ctrl.lockedTargets.oldGeneration ?? '',
    ].join('|');
    return `${selectedIds}::${ctrl.text}::${artifactIds}::${localUids}::${ctrl.imPhase}::${String(ctrl.imOffline)}::${String(ctrl.oldProbed)}::${ctrl.oldPhase}::${ctrl.oldGeneration ?? ''}::${lockedKey}`;
  }, [
    ctrl.selectedList,
    ctrl.text,
    ctrl.artifacts,
    ctrl.localFiles,
    ctrl.imPhase,
    ctrl.imOffline,
    ctrl.oldProbed,
    ctrl.oldPhase,
    ctrl.oldGeneration,
    ctrl.lockedTargets,
  ]);

  const selectedListRef = useRef(ctrl.selectedList);
  selectedListRef.current = ctrl.selectedList;
  const runPreflightForRef = useRef(ctrl.runPreflightFor);
  runPreflightForRef.current = ctrl.runPreflightFor;
  const invalidatePreflightRef = useRef(ctrl.invalidatePreflight);
  invalidatePreflightRef.current = ctrl.invalidatePreflight;

  useEffect(() => {
    if (
      ctrl.execution !== null
      || !allRequestedResolved
      || imOfflineUnavailable
      || ctrl.oldLockGenerationChanged
      || ctrl.identityPending !== null
      || ctrl.selectedCount < 1
      || ctrl.selectedCount > MAX_BROADCAST_RECIPIENTS
      || !ctrl.hasPayload
    ) {
      invalidatePreflightRef.current();
      return undefined;
    }
    const timer = window.setTimeout(() => {
      void runPreflightForRef.current(selectedListRef.current);
    }, AUTO_PREFLIGHT_DEBOUNCE_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [
    preflightKey,
    ctrl.execution,
    allRequestedResolved,
    imOfflineUnavailable,
    ctrl.oldLockGenerationChanged,
    ctrl.identityPending,
    ctrl.selectedCount,
    ctrl.hasPayload,
  ]);

  const handleDisambiguate = (stateKey: string, candidate: BroadcastCandidate) => {
    if (ctrl.oldLockGenerationChanged || isTargetLocked(candidate, ctrl.lockedTargetsRef.current)) return;
    if (!hasOwn(ctrl.selectedMap, candidate.id) && ctrl.selectedCount >= MAX_BROADCAST_RECIPIENTS) return;
    setManualSelectedIds((current) => (current.includes(candidate.id) ? current : [...current, candidate.id]));
    setDisambiguatedByKey((current) => {
      const next = cloneNullRecord(current);
      next[stateKey] = candidate.id;
      return next;
    });
    ctrl.selectCandidate(candidate);
  };

  const handleIgnoreKey = (stateKey: string) => {
    setIgnoredKeys((current) => (current.includes(stateKey) ? current : [...current, stateKey]));
    setDisambiguatedByKey((current) => {
      if (!hasOwn(current, stateKey)) return current;
      const next = cloneNullRecord(current);
      delete next[stateKey];
      return next;
    });
    if (hasOwn(autoSelectedByKey, stateKey)) {
      const prevId = autoSelectedByKey[stateKey]!;
      const nextAuto = cloneNullRecord(autoSelectedByKey);
      delete nextAuto[stateKey];
      setAutoSelectedByKey(nextAuto);
      const stillReferenced = Object.values(nextAuto).includes(prevId);
      if (!stillReferenced && !manualSelectedIds.includes(prevId)) {
        ctrl.removeSelected(prevId);
      } else {
        ctrl.invalidatePreflight();
      }
      return;
    }
    ctrl.invalidatePreflight();
  };

  const handleRemoveSelected = (candidateId: string) => {
    ctrl.removeSelected(candidateId);
    setManualSelectedIds((current) => (
      current.includes(candidateId) ? current.filter((id) => id !== candidateId) : current
    ));
    const dismissed = Object.keys(autoSelectedByKey).filter(
      (stateKey) => autoSelectedByKey[stateKey] === candidateId,
    );
    if (dismissed.length > 0) {
      setAutoSelectedByKey((current) => {
        const next = cloneNullRecord(current);
        for (const stateKey of dismissed) delete next[stateKey];
        return next;
      });
      setAutoDismissedKeys((current) => [
        ...current,
        ...dismissed.filter((key) => !current.includes(key)),
      ]);
    }
    setDisambiguatedByKey((current) => {
      let changed = false;
      const next = cloneNullRecord(current);
      for (const stateKey of Object.keys(next)) {
        if (next[stateKey] === candidateId) {
          delete next[stateKey];
          changed = true;
        }
      }
      return changed ? next : current;
    });
  };

  const handleManualToggle = (candidate: BroadcastCandidate, checked: boolean) => {
    if (checked) {
      handleRemoveSelected(candidate.id);
      return;
    }
    if (
      ctrl.oldLockGenerationChanged
      || isTargetLocked(candidate, ctrl.lockedTargetsRef.current)
      || ctrl.selectedCount >= MAX_BROADCAST_RECIPIENTS
    ) {
      return;
    }
    setManualSelectedIds((current) => (current.includes(candidate.id) ? current : [...current, candidate.id]));
    ctrl.selectCandidate(candidate);
  };

  const handleAddLocalFiles = (files: FileList | null) => {
    if (!files || files.length === 0) return;
    const valid: File[] = [];
    const rejected: string[] = [];
    for (const file of Array.from(files)) {
      if (file.size <= 0) {
        rejected.push(`「${file.name}」为空文件`);
      } else if (file.size > OLD_MAX_FILE_BYTES) {
        rejected.push(`「${file.name}」超过 20 MB 限制`);
      } else {
        valid.push(file);
      }
    }
    setLocalFileNotice(rejected.length > 0 ? `已跳过无效文件：${rejected.join('、')}` : null);
    if (valid.length > 0) ctrl.addLocalFiles(valid);
  };

  const removeBlockedRecipients = () => {
    if (!ctrl.preflight || ctrl.preflight.blockedRecipients.length === 0) return;
    const blockedSet = new Set(ctrl.preflight.blockedRecipients.map((item) => item.id));
    ctrl.setSelectedMap((current) => {
      const next: Record<string, BroadcastCandidate> = {};
      for (const id of Object.keys(current)) {
        if (!blockedSet.has(id)) next[id] = current[id]!;
      }
      return next;
    });
    setManualSelectedIds((current) => current.filter((id) => !blockedSet.has(id)));
    const dismissed = Object.keys(autoSelectedByKey).filter(
      (stateKey) => blockedSet.has(autoSelectedByKey[stateKey]!),
    );
    if (dismissed.length > 0) {
      setAutoSelectedByKey((current) => {
        const next = cloneNullRecord(current);
        for (const stateKey of dismissed) delete next[stateKey];
        return next;
      });
      setAutoDismissedKeys((current) => [
        ...current,
        ...dismissed.filter((key) => !current.includes(key)),
      ]);
    }
    setDisambiguatedByKey((current) => {
      let changed = false;
      const next = cloneNullRecord(current);
      for (const stateKey of Object.keys(next)) {
        if (blockedSet.has(next[stateKey]!)) {
          delete next[stateKey];
          changed = true;
        }
      }
      return changed ? next : current;
    });
  };

  const startResume = () => {
    const { chosen, nextMap } = ctrl.collectResumableSelection();
    if (chosen.length === 0) return;
    const excludedAutoKeys = Object.keys(autoSelectedByKey).filter(
      (stateKey) => !hasOwn(nextMap, autoSelectedByKey[stateKey]!),
    );
    if (excludedAutoKeys.length > 0) {
      setAutoSelectedByKey((current) => {
        const next = cloneNullRecord(current);
        for (const stateKey of excludedAutoKeys) delete next[stateKey];
        return next;
      });
      setAutoDismissedKeys((current) => [
        ...current,
        ...excludedAutoKeys.filter((key) => !current.includes(key)),
      ]);
    }
    ctrl.setSelectedMap(nextMap);
    ctrl.setExecution(null);
  };

  const retryLookups = () => {
    if (imFailed) retryIm();
    refreshOldOnEntry();
    startOldOnce();
    setLookupRevision((r) => r + 1);
  };

  const imSnapshotForAvatar = useImStore.getState();
  const previewText = normalizeZulipBroadcastText(ctrl.text);

  const selectedWithOrg = useMemo(
    () => ctrl.selectedList.map((candidate) => {
      const department = candidate.orgDepartment?.trim()
        || (candidate.zulipUserId !== undefined ? (userDept(imSnapshotForAvatar, candidate.zulipUserId)?.trim() ?? '') : '');
      const jobTitle = candidate.orgJobTitle?.trim()
        || (candidate.zulipUserId !== undefined ? (userTitle(imSnapshotForAvatar, candidate.zulipUserId)?.trim() ?? '') : '');
      return { candidate, department, jobTitle };
    }),
    [ctrl.selectedList, imSnapshotForAvatar],
  );
  const useGroupedSelectedView = ctrl.selectedCount > 10
    && selectedWithOrg.some((item) => Boolean(item.department));

  const selectedDeptGroups = useMemo(() => {
    if (!useGroupedSelectedView) return [];
    const byDept = new Map<string, typeof selectedWithOrg>();
    const ungrouped: typeof selectedWithOrg = [];
    for (const item of selectedWithOrg) {
      if (!item.department) {
        ungrouped.push(item);
        continue;
      }
      let list = byDept.get(item.department);
      if (!list) {
        list = [];
        byDept.set(item.department, list);
      }
      list.push(item);
    }
    const groups = [...byDept.entries()].map(([department, members]) => ({ department, members }));
    if (ungrouped.length > 0) {
      groups.push({ department: OTHER_DEPT_LABEL, members: ungrouped });
    }
    return groups;
  }, [useGroupedSelectedView, selectedWithOrg]);

  const allGroupsCollapsed = selectedDeptGroups.length > 0
    && selectedDeptGroups.every((group) => collapsedDepts.has(group.department));

  const toggleDeptCollapsed = (department: string) => {
    setCollapsedDepts((current) => {
      const next = new Set(current);
      if (next.has(department)) next.delete(department);
      else next.add(department);
      return next;
    });
  };

  const toggleAllDeptsCollapsed = () => {
    if (allGroupsCollapsed) {
      setCollapsedDepts(new Set());
    } else {
      setCollapsedDepts(new Set(selectedDeptGroups.map((group) => group.department)));
    }
  };

  const selectedUnitLeaderCount = unitLeaderResolutions.filter(
    (item) => item.state === 'resolved'
      && !isTargetLocked(item.candidate, ctrl.lockedTargets)
      && hasOwn(ctrl.selectedMap, item.candidate.id),
  ).length;

  return (
    <section aria-label="IM 群发确认卡" className={styles.card}>
      <header className={styles.header}>
        <div className={styles.headerLeft}>
          <Icon name="users" size={16} strokeWidth={2} />
          <h3 className={styles.title}>IM 群发确认（仅单聊）</h3>
        </div>
        <span className={styles.meta}>
          已选 {ctrl.selectedCount} / {MAX_BROADCAST_RECIPIENTS} 人 · 合计附件 {ctrl.totalAttachments} 个
        </span>
      </header>

      {audienceMeta ? (
        <div aria-label="群体口径说明" className={styles.audienceBanner}>
          <div className={styles.audienceTop}>
            <p className={styles.audienceSummary}>{audienceMeta.summary}</p>
            <Space size={6} wrap>
              <Tag color="blue">
                载入 {audienceMeta.includedCount} / 匹配 {audienceMeta.totalMatched} 人
              </Tag>
              {audienceMeta.unresolvedCount > 0 ? (
                <Tag color="warning">未解析 {audienceMeta.unresolvedCount} 人</Tag>
              ) : null}
              {audienceMeta.excludedSelf ? <Tag>已自动排除本人</Tag> : null}
            </Space>
          </div>
          <div className={styles.audienceMetaRow}>
            <span>
              组织目录快照 v{audienceMeta.snapshotVersion} · 同步时间：{formatSyncedAt(audienceMeta.directorySyncedAt)}
            </span>
          </div>
          {audienceMeta.directoryStale ? (
            <Alert
              showIcon
              title={`组织目录同步时间已较久（同步于 ${formatSyncedAt(audienceMeta.directorySyncedAt)}），人员或岗位变动可能尚未同步，请发送前仔细核对名单。`}
              type="warning"
            />
          ) : null}
          {audienceMeta.emptyHeadDepartments.length > 0 ? (
            <Alert
              showIcon
              title={`以下部门未识别到负责人（${audienceMeta.emptyHeadDepartments.length} 个）：${audienceMeta.emptyHeadDepartments.join('、')}`}
              type="warning"
            />
          ) : null}
          {audienceMeta.deputyExcludedCount > 0 ? (
            <div className={styles.audienceActionRow}>
              <span>默认口径仅含正职，已排除 {audienceMeta.deputyExcludedCount} 位副职。</span>
              {onPrefillPrompt ? (
                <Button
                  htmlType="button"
                  onClick={() => onPrefillPrompt(buildIncludeDeputiesPrompt(audienceMeta.originalScope, ctrl.text))}
                  size="small"
                >
                  改按正+副职重查
                </Button>
              ) : null}
            </div>
          ) : null}
          {audienceMeta.notes.length > 0 ? (
            <ul className={styles.audienceNotes}>
              {audienceMeta.notes.map((note, idx) => (
                <li key={idx}>{note}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {ctrl.oldLockGenerationChanged ? (
        <Alert showIcon title={OLD_LOCK_GENERATION_CHANGED_REASON} type="error" />
      ) : null}

      {imOfflineUnavailable ? (
        <Alert showIcon title="新版 IM 断线重连中，恢复在线后可继续核对并发送。" type="warning" />
      ) : null}

      {ctrl.execution !== null && ctrl.executionStats !== null ? (
        <>
          <div className={styles.block} aria-label="群发执行进度">
            <div className={styles.blockHead}>
              <h4 className={styles.blockTitle} role="status">{ctrl.execution.statusText}</h4>
              <span className={styles.meta}>
                {ctrl.executionStats.sent + ctrl.executionStats.failed + ctrl.executionStats.unconfirmed}
                {' / '}
                {ctrl.executionStats.total}
              </span>
            </div>
            <Progress
              percent={ctrl.executionStats.percent}
              status={
                ctrl.execution.phase === 'stopped'
                  ? 'exception'
                  : ctrl.execution.phase === 'completed'
                    ? 'success'
                    : 'active'
              }
            />
            <div className={styles.summaryStats}>
              <span>成功/已提交：{ctrl.executionStats.sent}</span>
              <span>失败：{ctrl.executionStats.failed}</span>
              <span>待确认（锁定）：{ctrl.executionStats.unconfirmed}</span>
              <span>未发送：{ctrl.executionStats.pending}</span>
            </div>
            {ctrl.execution.stopReason ? (
              <Alert showIcon title={ctrl.execution.stopReason} type="warning" />
            ) : null}
            {ctrl.executionStats.hasOldSent ? (
              <p className={styles.footnote}>
                说明：旧版 IM 标记「已提交至旧端」表示已交由旧端连接排队提交，不代表收件人已读或实收。
              </p>
            ) : null}
          </div>

          <div className={styles.block} aria-label="逐人发送结果">
            <div className={styles.blockHead}>
              <h4 className={styles.blockTitle}>逐人结果</h4>
              {!ctrl.isRunning && ctrl.executionStats.totalResumable > 0 ? (
                <span className={styles.meta}>
                  仅「未发送」与零提交「失败」可续发；已发送与待确认已永久锁定
                </span>
              ) : null}
            </div>
            <ul className={styles.resultList}>
              {ctrl.execution.records.map((rec) => {
                const resumable = !ctrl.isRunning && (rec.status === 'pending' || rec.status === 'failed');
                return (
                  <li className={styles.resultRow} key={rec.recipient.id}>
                    <div className={styles.resultLeft}>
                      {resumable ? (
                        <Checkbox
                          checked={hasOwn(ctrl.resumeIds, rec.recipient.id) && Boolean(ctrl.resumeIds[rec.recipient.id])}
                          onChange={(event) => {
                            const checked = event.target.checked;
                            ctrl.setResumeIds((current) => ({
                              ...current,
                              [rec.recipient.id]: checked,
                            }));
                          }}
                        />
                      ) : null}
                      <span className={styles.optionText}>
                        <span className={styles.candidateName}>{rec.recipient.name}</span>
                        {rec.recipient.subtitle ? (
                          <span className={styles.candidateSub}>{rec.recipient.subtitle}</span>
                        ) : null}
                      </span>
                      <Tag>{rec.recipient.channel === 'old' ? '旧版' : '新版'}</Tag>
                    </div>
                    <div className={styles.resultRight}>
                      <DeliveryStatusTag record={rec} />
                      {rec.detail ? (
                        <span className={styles.resultDetail}>{rec.detail}</span>
                      ) : null}
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>

          <div className={styles.actions}>
            {ctrl.isRunning ? (
              <Button danger htmlType="button" onClick={ctrl.stopExecution} type="primary">
                停止剩余发送
              </Button>
            ) : ctrl.executionStats.totalResumable > 0 ? (
              <Button
                disabled={ctrl.oldLockGenerationChanged || ctrl.executionStats.eligibleResumeCount === 0}
                htmlType="button"
                onClick={startResume}
                type="primary"
              >
                续发已选未完成联系人（{ctrl.executionStats.eligibleResumeCount} 人）
              </Button>
            ) : (
              <span className={styles.meta}>本批发送已结束，已发送/待确认联系人已锁定不可重发。</span>
            )}
          </div>
        </>
      ) : (
        <>
          {blockingResolutions.length > 0 ? (
            <div className={styles.block} aria-label="收件人核对与消歧">
              <div className={styles.blockHead}>
                <h4 className={styles.blockTitle}>收件人匹配待确认</h4>
                {hasRetryableBlocking ? (
                  <Button
                    htmlType="button"
                    onClick={retryLookups}
                    size="small"
                  >
                    重试查找
                  </Button>
                ) : null}
              </div>
              <ul className={styles.resolutionList}>
                {blockingResolutions.map((item) => (
                  <li className={styles.resolutionItem} key={item.stateKey}>
                    <div className={styles.resolutionTop}>
                      <span className={styles.resolutionName}>「{item.displayLabel}」</span>
                      {item.state === 'loading' ? <Tag color="processing">正在查找…</Tag> : null}
                      {item.state === 'ambiguous' ? (
                        <Space size={6}>
                          <Tag color="warning">找到 {item.matches.length} 位同名联系人，请手动选择</Tag>
                          <Button
                            htmlType="button"
                            onClick={() => handleIgnoreKey(item.stateKey)}
                            size="small"
                            type="link"
                          >
                            忽略
                          </Button>
                        </Space>
                      ) : null}
                      {item.state === 'incomplete' ? (
                        <Space size={6}>
                          <Tag color="warning">
                            {item.orgEntry?.identityStatus === 'mapping_unavailable' ? '映射校验不可用' : '查找未完成'}
                          </Tag>
                          <Button
                            htmlType="button"
                            onClick={() => handleIgnoreKey(item.stateKey)}
                            size="small"
                            type="link"
                          >
                            忽略
                          </Button>
                        </Space>
                      ) : null}
                      {item.state === 'unmatched' ? (
                        <Space size={6}>
                          <Tag color="error">未找到单聊联系人</Tag>
                          <Button
                            htmlType="button"
                            onClick={() => setSearchOpen(true)}
                            size="small"
                            type="link"
                          >
                            手动搜索
                          </Button>
                          <Button
                            htmlType="button"
                            onClick={() => handleIgnoreKey(item.stateKey)}
                            size="small"
                            type="link"
                          >
                            忽略
                          </Button>
                        </Space>
                      ) : null}
                    </div>

                    {item.state === 'ambiguous' ? (
                      <ul className={styles.optionList}>
                        {item.matches.map((candidate) => {
                          const locked = isTargetLocked(candidate, ctrl.lockedTargets);
                          const avatar = candidate.zulipUserId !== undefined
                            ? personAvatar(imSnapshotForAvatar, candidate.zulipUserId)
                            : oldAvatar(candidate.name, false);
                          return (
                            <li className={styles.optionRow} key={candidate.id}>
                              <div className={styles.optionInfo}>
                                <Avatar avatar={avatar} legacy={candidate.oldTarget} size={28} />
                                <div className={styles.optionText}>
                                  <span className={styles.candidateName}>{candidate.name}</span>
                                  {candidate.subtitle ? (
                                    <span className={styles.candidateSub}>{candidate.subtitle}</span>
                                  ) : null}
                                </div>
                                {candidateChannelTag(candidate)}
                              </div>
                              <Button
                                disabled={
                                  ctrl.oldLockGenerationChanged
                                  || locked
                                  || (!hasOwn(ctrl.selectedMap, candidate.id) && ctrl.selectedCount >= MAX_BROADCAST_RECIPIENTS)
                                }
                                htmlType="button"
                                onClick={() => handleDisambiguate(item.stateKey, candidate)}
                                size="small"
                                type="primary"
                              >
                                {locked ? '本批已锁定' : '选择此人'}
                              </Button>
                            </li>
                          );
                        })}
                      </ul>
                    ) : null}

                    {item.state === 'incomplete' ? (
                      <p className={styles.resolutionHint}>{item.reason}</p>
                    ) : null}

                    {item.state === 'unmatched' ? (
                      <p className={styles.resolutionHint}>
                        {item.reason ?? '单聊硬过滤已自动排除群聊、通知、本人及新版机器人（旧版目录排除群聊、通知、未解析会话与本人）；请手动搜索补选或点击「忽略」。'}
                      </p>
                    ) : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {unitLeaderResolutions.length > 0 ? (
            <div className={styles.leaderBlock} aria-label="单位领导名册">
              <div className={styles.blockHead}>
                <h4 className={styles.blockTitle}>
                  单位领导名册（默认未勾选，需手动确认勾选）
                </h4>
                <Space size={8}>
                  <span className={styles.meta}>
                    已手动勾选 {selectedUnitLeaderCount} / {unitLeaderResolutions.length} 人
                  </span>
                  {hasRetryableLeader ? (
                    <Button htmlType="button" onClick={retryLookups} size="small">
                      重试核验
                    </Button>
                  ) : null}
                </Space>
              </div>
              <ul className={styles.leaderList}>
                {unitLeaderResolutions.map((item) => {
                  if (item.state === 'resolved') {
                    const locked = isTargetLocked(item.candidate, ctrl.lockedTargets);
                    const checked = !locked && hasOwn(ctrl.selectedMap, item.candidate.id);
                    const disabled = ctrl.oldLockGenerationChanged
                      || locked
                      || (!checked && ctrl.selectedCount >= MAX_BROADCAST_RECIPIENTS);
                    const orgMeta = formatOrgMeta(item.orgEntry?.department, item.orgEntry?.jobTitle);
                    return (
                      <li className={styles.leaderRow} key={item.stateKey}>
                        <Checkbox
                          checked={checked}
                          disabled={disabled}
                          onChange={() => handleManualToggle(item.candidate, checked)}
                        >
                          <span className={styles.deptMemberInfo}>
                            <span className={styles.candidateName}>{item.orgEntry?.name ?? item.candidate.name}</span>
                            {orgMeta ? <span className={styles.candidateSub}>{orgMeta}</span> : null}
                            {candidateChannelTag(item.candidate)}
                            {locked ? <Tag>本批已锁定</Tag> : null}
                          </span>
                        </Checkbox>
                      </li>
                    );
                  }
                  return (
                    <li className={styles.leaderRow} key={item.stateKey}>
                      <div className={styles.optionText}>
                        <span className={styles.candidateName}>{item.displayLabel}</span>
                        {item.state === 'incomplete' || (item.state === 'unmatched' && item.reason) ? (
                          <span className={styles.candidateSub}>{item.reason}</span>
                        ) : null}
                      </div>
                      {item.state === 'loading' ? <Tag color="processing">正在核验…</Tag> : null}
                      {item.state === 'incomplete' ? (
                        <Tag color="warning">
                          {item.orgEntry?.identityStatus === 'mapping_unavailable' ? '映射校验不可用' : '暂不可选'}
                        </Tag>
                      ) : null}
                      {item.state === 'unmatched' ? <Tag color="error">未找到单聊联系人</Tag> : null}
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : null}

          <div className={styles.block} aria-label="收件人管理">
            <div className={styles.blockHead}>
              <h4 className={styles.blockTitle}>单聊收件人（{ctrl.selectedCount} / {MAX_BROADCAST_RECIPIENTS}）</h4>
              <Space size={8}>
                {useGroupedSelectedView ? (
                  <Button
                    htmlType="button"
                    onClick={toggleAllDeptsCollapsed}
                    size="small"
                    type="link"
                  >
                    {allGroupsCollapsed ? '全部展开' : '全部收起'}
                  </Button>
                ) : null}
                {blockingResolutions.length === 0 && (oldInitialProbeFailed || imFailed) ? (
                  <Button
                    htmlType="button"
                    onClick={() => {
                      if (imFailed) retryIm();
                      if (oldInitialProbeFailed) {
                        refreshOldOnEntry();
                        startOldOnce();
                      }
                    }}
                    size="small"
                  >
                    重试通道
                  </Button>
                ) : null}
                <Button
                  htmlType="button"
                  onClick={() => setSearchOpen((v) => !v)}
                  size="small"
                  type="link"
                >
                  {searchOpen ? '收起搜索' : '添加 / 搜索联系人'}
                </Button>
              </Space>
            </div>

            {ctrl.selectedCount > 0 ? (
              useGroupedSelectedView ? (
                <div aria-label="已选收件人（按部门分组）" className={styles.deptGroupList}>
                  {selectedDeptGroups.map((group) => {
                    const collapsed = collapsedDepts.has(group.department);
                    return (
                      <div className={styles.deptGroup} key={group.department}>
                        <button
                          aria-expanded={!collapsed}
                          className={styles.deptHeader}
                          onClick={() => toggleDeptCollapsed(group.department)}
                          type="button"
                        >
                          <span className={styles.deptHeaderLeft}>
                            <Icon name={collapsed ? 'right' : 'chevron'} size={13} strokeWidth={2} />
                            <span>{group.department}</span>
                          </span>
                          <span className={styles.meta}>{group.members.length} 人</span>
                        </button>
                        {!collapsed ? (
                          <ul className={styles.deptMemberList}>
                            {group.members.map(({ candidate, jobTitle }) => (
                              <li className={styles.deptMemberRow} key={candidate.id}>
                                <span className={styles.deptMemberInfo}>
                                  <span className={styles.candidateName}>{candidate.name}</span>
                                  {jobTitle ? (
                                    <span className={styles.candidateSub}>· {jobTitle}</span>
                                  ) : null}
                                  {candidateChannelTag(candidate)}
                                </span>
                                <Button
                                  aria-label={`移除 ${candidate.name}`}
                                  htmlType="button"
                                  onClick={() => handleRemoveSelected(candidate.id)}
                                  size="small"
                                  type="link"
                                >
                                  移除
                                </Button>
                              </li>
                            ))}
                          </ul>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div aria-label="已选收件人" className={styles.selectedChips}>
                  {selectedWithOrg.map(({ candidate, department, jobTitle }) => {
                    const orgMeta = formatOrgMeta(department, jobTitle);
                    const detail = orgMeta || candidate.subtitle;
                    return (
                      <Tag
                        closable
                        key={candidate.id}
                        onClose={(event) => {
                          event.preventDefault();
                          handleRemoveSelected(candidate.id);
                        }}
                      >
                        {candidate.name}
                        {detail ? `（${detail}）` : ''}
                      </Tag>
                    );
                  })}
                </div>
              )
            ) : (
              <span className={styles.meta}>尚未选择单聊收件人，可点击「添加 / 搜索联系人」选取。</span>
            )}

            {searchOpen ? (
              <>
                <Input
                  allowClear
                  aria-label="搜索单聊联系人"
                  onChange={(event) => ctrl.setQuery(event.target.value)}
                  placeholder="输入姓名、部门或职务搜索单聊联系人"
                  value={ctrl.query}
                />
                {ctrl.oldSearchError ? (
                  <Alert showIcon title={ctrl.oldSearchError} type="warning" />
                ) : null}
                <ul aria-label="可选单聊联系人" className={styles.candidateList}>
                  {ctrl.displayedCandidates.length === 0 ? (
                    <li className={styles.candidateRow}>
                      <span className={styles.meta}>
                        {ctrl.query.trim() ? '未找到匹配的单聊联系人。' : '当前没有可选的单聊联系人。'}
                      </span>
                    </li>
                  ) : (
                    <>
                      {ctrl.displayedCandidates.map((candidate) => {
                        const locked = isTargetLocked(candidate, ctrl.lockedTargets);
                        const checked = !locked && hasOwn(ctrl.selectedMap, candidate.id);
                        const disabled = ctrl.oldLockGenerationChanged
                          || locked
                          || (!checked && ctrl.selectedCount >= MAX_BROADCAST_RECIPIENTS);
                        const avatar = candidate.zulipUserId !== undefined
                          ? personAvatar(imSnapshotForAvatar, candidate.zulipUserId)
                          : oldAvatar(candidate.name, false);
                        return (
                          <li className={styles.candidateRow} key={candidate.id}>
                            <Checkbox
                              checked={checked}
                              disabled={disabled}
                              onChange={() => handleManualToggle(candidate, checked)}
                            >
                              <span className={styles.optionInfo}>
                                <Avatar avatar={avatar} legacy={candidate.oldTarget} size={28} />
                                <span className={styles.optionText}>
                                  <span className={styles.candidateName}>{candidate.name}</span>
                                  {candidate.subtitle ? (
                                    <span className={styles.candidateSub}>{candidate.subtitle}</span>
                                  ) : null}
                                </span>
                                {candidateChannelTag(candidate)}
                                {locked ? <Tag>本批已锁定</Tag> : null}
                              </span>
                            </Checkbox>
                          </li>
                        );
                      })}
                      {ctrl.visibleCandidates.length > ctrl.visibleLimit ? (
                        <li className={styles.loadMoreRow}>
                          <Button
                            htmlType="button"
                            onClick={() => ctrl.setVisibleLimit((n) => n + CANDIDATE_PAGE_SIZE)}
                            size="small"
                            type="link"
                          >
                            显示更多（还有 {ctrl.visibleCandidates.length - ctrl.visibleLimit} 人）
                          </Button>
                        </li>
                      ) : null}
                    </>
                  )}
                </ul>
                {ctrl.pool.pendingIdentity.length > 0 ? (
                  <details className={styles.pendingDetails}>
                    <summary>
                      有 {ctrl.pool.pendingIdentity.length} 位旧端联系人身份尚未就绪，暂不可选
                    </summary>
                    <ul>
                      {ctrl.pool.pendingIdentity.map((item) => (
                        <li key={item.key}>
                          {item.title}：{item.reason}
                        </li>
                      ))}
                    </ul>
                  </details>
                ) : null}
              </>
            ) : null}
          </div>

          <div className={styles.block} aria-label="发送内容与附件">
            <div className={styles.blockHead}>
              <h4 className={styles.blockTitle}>发送内容</h4>
              <span className={styles.meta}>正文 {zulipBroadcastLength(ctrl.text)} 字</span>
            </div>
            <Input.TextArea
              aria-label="群发文字内容"
              autoSize={{ minRows: 2, maxRows: 8 }}
              onChange={(event) => ctrl.setText(event.target.value)}
              placeholder="输入要群发给每位单聊联系人的文字（也可仅发附件）"
              value={ctrl.text}
            />

            {droppedAttachmentCount > 0 ? (
              <Alert showIcon title="部分附件需在当前登录后重新上传" type="warning" />
            ) : null}

            <div className={styles.blockHead}>
              <span className={styles.meta}>
                附件合计 {ctrl.totalAttachments} 个（Chat 附件 {ctrl.selectedArtifactCount} + 本地文件 {ctrl.localFiles.length}；旧版 IM 上限 {OLD_MAX_FILES} 个）
              </span>
              <Button
                htmlType="button"
                icon={<Icon name="paperclip" size={13} />}
                onClick={() => fileInputRef.current?.click()}
                size="small"
              >
                添加本地文件
              </Button>
              <input
                hidden
                multiple
                onChange={(event) => {
                  handleAddLocalFiles(event.target.files);
                  event.target.value = '';
                }}
                ref={fileInputRef}
                type="file"
              />
            </div>

            {localFileNotice ? (
              <Alert showIcon title={localFileNotice} type="warning" />
            ) : null}

            {ctrl.artifacts.length > 0 || ctrl.localFiles.length > 0 ? (
              <ul aria-label="待发送附件" className={styles.fileList}>
                {ctrl.artifacts.map((item) => (
                  <li className={styles.fileRow} key={item.artifactId}>
                    <Checkbox
                      checked={item.selected}
                      onChange={(event) => ctrl.toggleArtifact(item.artifactId, event.target.checked)}
                    >
                      <span className={styles.fileName} title={item.filename}>{item.filename}</span>
                    </Checkbox>
                    <Tag>Chat 附件</Tag>
                  </li>
                ))}
                {ctrl.localFiles.map((entry) => (
                  <li className={styles.fileRow} key={entry.uid}>
                    <span className={styles.fileInfo}>
                      <span className={styles.fileName} title={entry.file.name}>{entry.file.name}</span>
                      <span className={styles.fileSize}>{formatBytes(entry.file.size)}</span>
                      <Tag>本地文件</Tag>
                    </span>
                    <Button
                      aria-label={`移除 ${entry.file.name}`}
                      htmlType="button"
                      onClick={() => ctrl.removeLocalFile(entry.uid)}
                      size="small"
                      type="link"
                    >
                      移除
                    </Button>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>

          {allRequestedResolved && !imOfflineUnavailable && ctrl.selectedCount > 0 ? (
            <div className={styles.block} aria-label="发送通道核对清单">
              <div className={styles.blockHead}>
                <h4 className={styles.blockTitle}>发送前通道核对</h4>
                <Button
                  disabled={ctrl.preflightLoading || ctrl.oldLockGenerationChanged}
                  htmlType="button"
                  onClick={() => {
                    if (oldInitialProbeFailed) refreshOldOnEntry();
                    void ctrl.runPreflightFor(ctrl.selectedList);
                  }}
                  size="small"
                >
                  重新核对
                </Button>
              </div>

              {ctrl.preflightLoading ? (
                <p className={styles.meta} role="status">正在核对可用 IM 通道与附件限制，不会发送任何消息…</p>
              ) : ctrl.preflight ? (
                <>
                  {ctrl.preflight.abortedReason ? (
                    <Alert showIcon title={ctrl.preflight.abortedReason} type="error" />
                  ) : (
                    <>
                      <Alert
                        showIcon
                        title={`将逐一单聊发送给 ${ctrl.preflight.readyRecipients.length} 位联系人（新版 IM ${ctrl.preflight.newCount} 人、旧版 IM ${ctrl.preflight.oldCount} 人）`}
                        type={ctrl.preflight.plan ? 'info' : 'warning'}
                      />
                      {ctrl.preflight.payloadErrors.length > 0 ? (
                        <Alert
                          description={
                            <ul style={{ margin: 0, paddingLeft: 18 }}>
                              {ctrl.preflight.payloadErrors.map((err, idx) => (
                                <li key={idx}>{err}</li>
                              ))}
                            </ul>
                          }
                          showIcon
                          title="内容或附件未通过发送前核验"
                          type="error"
                        />
                      ) : null}
                      {ctrl.preflight.warnings.map((warn, idx) => (
                        <Alert key={idx} showIcon title={warn} type="info" />
                      ))}
                      {ctrl.preflight.blockedRecipients.length > 0 ? (
                        <Alert
                          action={
                            <Button htmlType="button" onClick={removeBlockedRecipients} size="small">
                              一键移除不可发项
                            </Button>
                          }
                          showIcon
                          title={`有 ${ctrl.preflight.blockedRecipients.length} 位联系人当前不可发送或已锁定。`}
                          type="warning"
                        />
                      ) : null}
                      {previewText ? (
                        <p className={styles.previewText}>{previewText}</p>
                      ) : null}
                      <ul className={styles.resultList}>
                        {ctrl.preflight.recipients.map((rec) => (
                          <li className={styles.resultRow} key={rec.id}>
                            <div className={styles.resultLeft}>
                              <span className={styles.candidateName}>{rec.name}</span>
                              {rec.subtitle ? (
                                <span className={styles.candidateSub}>{rec.subtitle}</span>
                              ) : null}
                            </div>
                            <div className={styles.resultRight}>
                              {rec.status === 'ready' ? (
                                <Tag color={rec.channel === 'new' ? 'blue' : 'geekblue'}>
                                  {rec.channel === 'new' ? '新版 IM' : '旧版 IM'}
                                </Tag>
                              ) : (
                                <>
                                  <Tag color="error">不可发送</Tag>
                                  {rec.reason ? (
                                    <span className={styles.resultDetail}>{rec.reason}</span>
                                  ) : null}
                                </>
                              )}
                            </div>
                          </li>
                        ))}
                      </ul>
                    </>
                  )}
                </>
              ) : null}
            </div>
          ) : null}

          <div className={styles.actions}>
            <span className={styles.meta}>
              {!allRequestedResolved
                ? `还有 ${blockingResolutions.length} 位收件人待确认后方可发送`
                : '确认清单无误后点击右侧按钮发起单聊群发'}
            </span>
            <Button
              disabled={
                !allRequestedResolved
                || imOfflineUnavailable
                || ctrl.preflightLoading
                || ctrl.oldLockGenerationChanged
                || !ctrl.preflight?.plan
                || ctrl.identityPending !== null
              }
              htmlType="button"
              onClick={() => ctrl.startExecute()}
              type="primary"
            >
              确认发送
            </Button>
          </div>
        </>
      )}
    </section>
  );
}

export function ChatBroadcastCard({
  proposal,
  authGeneration,
  sessionId,
  conversationGeneration,
  restrictedArtifactIds,
  isArtifactUploaded,
  onPrefillPrompt,
}: ChatBroadcastCardProps) {
  const liveBatch = getLiveBroadcastBatch(proposal.proposalId, {
    authGeneration,
    sessionId,
    conversationGeneration,
  });

  if (liveBatch === null) {
    return (
      <section aria-label="IM 群发确认卡（只读）" className={styles.card}>
        <header className={styles.header}>
          <div className={styles.headerLeft}>
            <Icon name="users" size={16} strokeWidth={2} />
            <h3 className={styles.title}>IM 群发确认卡</h3>
          </div>
          <Tag>只读摘要</Tag>
        </header>
        <p className={styles.summaryNote}>
          该群发确认卡仅在当前会话有效，页面刷新、重新登录或切换会话后不可重新发送。
        </p>
      </section>
    );
  }

  return (
    <LiveChatBroadcastCard
      authGeneration={authGeneration}
      batch={liveBatch}
      isArtifactUploaded={isArtifactUploaded}
      onPrefillPrompt={onPrefillPrompt}
      proposal={proposal}
      restrictedArtifactIds={restrictedArtifactIds}
    />
  );
}
