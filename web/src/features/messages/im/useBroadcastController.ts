import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError } from '../../../api/mutator';
import { currentIdentityPending, useIdentityPending } from '../../../app/identity';
import { useAIDockStore } from '../../../stores/aiDockStore';
import { useAuthStore } from '../../../stores/authStore';
import {
  refreshOldOnEntry,
  searchOld,
  startOldOnce,
  useEMobile,
} from '../emobile/store';
import { useImStore } from '../zulip/imStore';
import {
  BroadcastStopError,
  MAX_BROADCAST_RECIPIENTS,
  buildBroadcastCandidates,
  emptyLockedTargets,
  executeBroadcastPlan,
  failedPreflightResult,
  filterBroadcastCandidates,
  isOldLockGenerationChanged,
  isTargetLocked,
  mergeLockedTargets,
  runBroadcastPreflight,
  summarizeDeliveryRecords,
} from './broadcastEngine';
import type {
  BroadcastCandidate,
  BroadcastDraftArtifact,
  BroadcastExecutionProgress,
  ExecutionGateHooks,
  LockedBroadcastTargets,
  PreflightResult,
  RecipientDeliveryRecord,
} from './broadcastEngine';
import { useOwnAgentBots } from './ownAgents';

export interface LocalFileEntry {
  readonly uid: string;
  readonly file: File;
}

export interface BroadcastCardResolutionState {
  readonly autoSelectedByName: Readonly<Record<string, string>>;
  readonly manualSelectedIds: readonly string[];
  readonly autoDismissedNames: readonly string[];
  readonly ignoredNames: readonly string[];
  readonly disambiguated: Readonly<Record<string, string>>;
}

export interface BroadcastEditorState {
  readonly text: string;
  readonly artifacts: readonly BroadcastDraftArtifact[];
  readonly localFiles: readonly LocalFileEntry[];
  readonly selectedMap: Readonly<Record<string, BroadcastCandidate>>;
  readonly resolution?: BroadcastCardResolutionState;
}

export interface LiveBroadcastBatchScope {
  readonly authGeneration: number;
  readonly sessionId: string | null;
  readonly conversationGeneration: number;
}

export interface OrgOldPeerRefMeta {
  readonly directoryRef: string;
  readonly department?: string;
  readonly jobTitle?: string;
}

export interface VerifiedUnitLeadersState {
  readonly zulipIds: readonly string[];
  readonly oldGeneration: string | null;
  readonly oldIds: readonly string[];
  readonly oldPeerKeys: readonly string[];
}

export interface LiveBroadcastBatchEntry extends LiveBroadcastBatchScope {
  readonly batchId: string;
  readonly requestId: string | null;
  lockedTargets: LockedBroadcastTargets;
  lastProgress: BroadcastExecutionProgress | null;
  claimedLocalFiles: readonly LocalFileEntry[];
  editorState: BroadcastEditorState | null;
  orgOldPeerRefs: Record<string, OrgOldPeerRefMeta>;
  verifiedUnitLeaders: VerifiedUnitLeadersState;
}

const SEARCH_DEBOUNCE_MS = 300;
export const CANDIDATE_PAGE_SIZE = 60;
let localFileCounter = 0;

export function createLocalFileEntry(file: File): LocalFileEntry {
  return { uid: `local-${++localFileCounter}`, file };
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function hasOwn(record: object, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(record, key);
}

function cloneOrgRefs(
  source?: Readonly<Record<string, OrgOldPeerRefMeta>>,
): Record<string, OrgOldPeerRefMeta> {
  const out = Object.create(null) as Record<string, OrgOldPeerRefMeta>;
  if (source) {
    for (const key of Object.keys(source)) {
      out[key] = source[key]!;
    }
  }
  return out;
}

function hydrateCandidateOrgMeta(
  base: BroadcastCandidate,
  fallback: Pick<BroadcastCandidate, 'orgSource' | 'directoryRef' | 'orgDepartment' | 'orgJobTitle'> | undefined,
  refs: Readonly<Record<string, OrgOldPeerRefMeta>>,
): BroadcastCandidate {
  const registered = hasOwn(refs, base.id) ? refs[base.id] : undefined;
  if (registered) {
    return {
      ...base,
      orgSource: true,
      directoryRef: registered.directoryRef,
      ...(registered.department !== undefined ? { orgDepartment: registered.department } : {}),
      ...(registered.jobTitle !== undefined ? { orgJobTitle: registered.jobTitle } : {}),
    };
  }
  if (
    !fallback
    || (!fallback.orgSource && fallback.orgDepartment === undefined && fallback.orgJobTitle === undefined)
  ) {
    return base;
  }
  return {
    ...base,
    ...(fallback.orgSource ? { orgSource: true } : {}),
    ...(fallback.directoryRef !== undefined ? { directoryRef: fallback.directoryRef } : {}),
    ...(fallback.orgDepartment !== undefined ? { orgDepartment: fallback.orgDepartment } : {}),
    ...(fallback.orgJobTitle !== undefined ? { orgJobTitle: fallback.orgJobTitle } : {}),
  };
}

export function withoutRecordKey<T>(
  record: Readonly<Record<string, T>>,
  key: string,
): Record<string, T> {
  if (!hasOwn(record, key)) return record as Record<string, T>;
  const next = { ...record };
  delete next[key];
  return next;
}

/* ---------- 批次级内存注册表（仅活会话内存，换代次/切会话自动失效并同步收口） ---------- */

interface ActiveSessionBindingListener {
  readonly scope: LiveBroadcastBatchScope;
  readonly finalize: (reason: 'pagehide' | 'unmount' | 'batch_invalidated') => void;
  readonly onInvalidated?: () => void;
}

const liveBroadcastBatchRegistry = new Map<string, LiveBroadcastBatchEntry>();
const activeSessionListeners = new Map<string, ActiveSessionBindingListener>();

function isScopeExpired(scope: LiveBroadcastBatchScope): boolean {
  const auth = useAuthStore.getState();
  const dock = useAIDockStore.getState();
  return auth.status !== 'authenticated'
    || scope.authGeneration !== auth.generation
    || scope.sessionId !== dock.sessionId
    || scope.conversationGeneration !== dock.conversationGeneration;
}

export function clearExpiredBroadcastBatches(): void {
  for (const [batchId, listener] of activeSessionListeners.entries()) {
    if (!isScopeExpired(listener.scope)) continue;
    activeSessionListeners.delete(batchId);
    listener.finalize('batch_invalidated');
    listener.onInvalidated?.();
  }
  for (const [batchId, entry] of liveBroadcastBatchRegistry.entries()) {
    if (!isScopeExpired(entry)) continue;
    liveBroadcastBatchRegistry.delete(batchId);
  }
}

useAuthStore.subscribe((state, previous) => {
  if (state.generation !== previous.generation || state.status !== 'authenticated') {
    clearExpiredBroadcastBatches();
  }
});

useAIDockStore.subscribe((state, previous) => {
  if (
    state.sessionId !== previous.sessionId
    || state.conversationGeneration !== previous.conversationGeneration
  ) {
    clearExpiredBroadcastBatches();
  }
});

export function registerLiveBroadcastBatch(params: {
  readonly batchId: string;
  readonly authGeneration: number;
  readonly sessionId: string | null;
  readonly conversationGeneration: number;
  readonly requestId: string | null;
  readonly claimedLocalFiles: readonly LocalFileEntry[];
}): LiveBroadcastBatchEntry {
  clearExpiredBroadcastBatches();
  const existing = liveBroadcastBatchRegistry.get(params.batchId);
  if (existing) return existing;
  const entry: LiveBroadcastBatchEntry = {
    batchId: params.batchId,
    authGeneration: params.authGeneration,
    sessionId: params.sessionId,
    conversationGeneration: params.conversationGeneration,
    requestId: params.requestId,
    lockedTargets: emptyLockedTargets(),
    lastProgress: null,
    claimedLocalFiles: [...params.claimedLocalFiles],
    editorState: null,
    orgOldPeerRefs: cloneOrgRefs(),
    verifiedUnitLeaders: {
      zulipIds: [],
      oldGeneration: null,
      oldIds: [],
      oldPeerKeys: [],
    },
  };
  liveBroadcastBatchRegistry.set(params.batchId, entry);
  return entry;
}

export function getLiveBroadcastBatch(
  batchId: string,
  scope: LiveBroadcastBatchScope,
): LiveBroadcastBatchEntry | null {
  if (useAuthStore.getState().status !== 'authenticated') return null;
  const entry = liveBroadcastBatchRegistry.get(batchId);
  if (!entry) return null;
  if (
    entry.authGeneration !== scope.authGeneration
    || entry.sessionId !== scope.sessionId
    || entry.conversationGeneration !== scope.conversationGeneration
  ) {
    return null;
  }
  return entry;
}

export function updateLiveBroadcastBatch(
  batchId: string,
  patch: Partial<
    Pick<
      LiveBroadcastBatchEntry,
      'lockedTargets' | 'lastProgress' | 'editorState' | 'orgOldPeerRefs' | 'verifiedUnitLeaders'
    >
  >,
): void {
  const entry = liveBroadcastBatchRegistry.get(batchId);
  if (!entry) return;
  if (patch.lockedTargets !== undefined) entry.lockedTargets = patch.lockedTargets;
  if (patch.lastProgress !== undefined) entry.lastProgress = patch.lastProgress;
  if (patch.editorState !== undefined) entry.editorState = patch.editorState;
  if (patch.orgOldPeerRefs !== undefined) entry.orgOldPeerRefs = cloneOrgRefs(patch.orgOldPeerRefs);
  if (patch.verifiedUnitLeaders !== undefined) {
    entry.verifiedUnitLeaders = {
      zulipIds: [...patch.verifiedUnitLeaders.zulipIds],
      oldGeneration: patch.verifiedUnitLeaders.oldGeneration,
      oldIds: [...patch.verifiedUnitLeaders.oldIds],
      oldPeerKeys: [...patch.verifiedUnitLeaders.oldPeerKeys],
    };
  }
}

function initialResumeIdsFrom(progress: BroadcastExecutionProgress | null): Record<string, boolean> {
  if (!progress || (progress.phase !== 'completed' && progress.phase !== 'stopped')) return {};
  const eligible: Record<string, boolean> = {};
  for (const rec of progress.records) {
    if (rec.status === 'pending' || rec.status === 'failed') {
      eligible[rec.recipient.id] = true;
    }
  }
  return eligible;
}

export interface UseBroadcastControllerOptions {
  readonly batchId: string;
  readonly persistInRegistry: boolean;
  /** 绑定到指定认证/会话代次；变化时同步收口在途发送与锁，并触发 `onBatchInvalidated`。 */
  readonly sessionBinding?: LiveBroadcastBatchScope | null;
  readonly onBatchInvalidated?: () => void;
  readonly initialText: string;
  readonly initialArtifacts: readonly BroadcastDraftArtifact[];
  readonly initialLocalFiles?: readonly LocalFileEntry[];
  readonly initialSelectedMap?: Readonly<Record<string, BroadcastCandidate>>;
  readonly initialOrgOldPeerRefs?: Readonly<Record<string, OrgOldPeerRefMeta>>;
  readonly initialLockedTargets?: LockedBroadcastTargets;
  readonly initialExecution?: BroadcastExecutionProgress | null;
  readonly onBeforePageHide?: () => void;
  readonly shouldMarkSwitchingPreflight?: () => boolean;
}

export function useBroadcastController(options: UseBroadcastControllerOptions) {
  const { batchId, persistInRegistry, sessionBinding = null } = options;

  const onBeforePageHideRef = useRef(options.onBeforePageHide);
  onBeforePageHideRef.current = options.onBeforePageHide;
  const onBatchInvalidatedRef = useRef(options.onBatchInvalidated);
  onBatchInvalidatedRef.current = options.onBatchInvalidated;
  const shouldMarkSwitchingPreflightRef = useRef(options.shouldMarkSwitchingPreflight);
  shouldMarkSwitchingPreflightRef.current = options.shouldMarkSwitchingPreflight;

  // 窄粒度订阅：仅订阅候选投影和搜索所需的字段，避免无关消息窗口/在线心跳触发整表重渲。
  const imPhase = useImStore((s) => s.phase);
  const imOffline = useImStore((s) => s.offline);
  const imSelfId = useImStore((s) => s.selfId);
  const imUsers = useImStore((s) => s.users);
  const imDeptFieldId = useImStore((s) => s.deptFieldId);
  const imTitleFieldId = useImStore((s) => s.titleFieldId);
  const imConversations = useImStore((s) => s.conversations);
  const imOrder = useImStore((s) => s.order);

  const oldProbed = useEMobile((s) => s.probed);
  const oldPhase = useEMobile((s) => s.status.phase);
  const oldBindingEpoch = useEMobile((s) => s.status.bindingEpoch);
  const oldGeneration = useEMobile((s) => s.status.generation);
  const oldTargets = useEMobile((s) => s.targets);

  const ownAgents = useOwnAgentBots();
  const identityPending = useIdentityPending();

  // 不挂载 ImWorkspace，只按与消息页相同的幂等入口唤醒旧端连接。
  useEffect(() => {
    refreshOldOnEntry();
  }, []);
  useEffect(() => {
    startOldOnce();
  }, [oldPhase, oldBindingEpoch]);

  const [text, setTextState] = useState(options.initialText);
  const [artifacts, setArtifactsState] = useState<BroadcastDraftArtifact[]>(() => [...options.initialArtifacts]);
  const [localFiles, setLocalFilesState] = useState<LocalFileEntry[]>(() => [...(options.initialLocalFiles ?? [])]);
  const [query, setQuery] = useState('');
  const [visibleLimit, setVisibleLimit] = useState(CANDIDATE_PAGE_SIZE);
  const [oldSearchError, setOldSearchError] = useState<string | null>(null);
  const [selectedMap, setSelectedMapState] = useState<Record<string, BroadcastCandidate>>(
    () => ({ ...(options.initialSelectedMap ?? {}) }),
  );
  const [orgOldPeerRefs, setOrgOldPeerRefs] = useState<Record<string, OrgOldPeerRefMeta>>(
    () => cloneOrgRefs(options.initialOrgOldPeerRefs),
  );
  const orgOldPeerRefsRef = useRef(orgOldPeerRefs);
  orgOldPeerRefsRef.current = orgOldPeerRefs;

  const registerOrgOldPeerRef = useCallback((candidateId: string, meta: OrgOldPeerRefMeta) => {
    const prev = hasOwn(orgOldPeerRefsRef.current, candidateId)
      ? orgOldPeerRefsRef.current[candidateId]
      : undefined;
    if (
      prev
      && prev.directoryRef === meta.directoryRef
      && prev.department === meta.department
      && prev.jobTitle === meta.jobTitle
    ) {
      return;
    }
    const next = cloneOrgRefs(orgOldPeerRefsRef.current);
    next[candidateId] = meta;
    orgOldPeerRefsRef.current = next;
    setOrgOldPeerRefs(next);
    if (persistInRegistry) {
      updateLiveBroadcastBatch(batchId, { orgOldPeerRefs: next });
    }
  }, [batchId, persistInRegistry]);
  const [lockedTargets, setLockedTargets] = useState<LockedBroadcastTargets>(
    () => options.initialLockedTargets ?? emptyLockedTargets(),
  );
  const lockedTargetsRef = useRef(lockedTargets);
  lockedTargetsRef.current = lockedTargets;

  const [preflightLoading, setPreflightLoading] = useState(false);
  const [preflight, setPreflight] = useState<PreflightResult | null>(null);
  const [execution, setExecutionState] = useState<BroadcastExecutionProgress | null>(
    () => options.initialExecution ?? null,
  );
  const executionRef = useRef<BroadcastExecutionProgress | null>(execution);
  executionRef.current = execution;

  const [resumeIds, setResumeIds] = useState<Record<string, boolean>>(
    () => initialResumeIdsFrom(options.initialExecution ?? null),
  );

  const preflightAbortRef = useRef<AbortController | null>(null);
  const runAbortRef = useRef<AbortController | null>(null);
  const runTokenRef = useRef(0);
  const executingGuardRef = useRef(false);
  const switchingTerminatedRef = useRef(false);
  const identityWaitersRef = useRef<Set<() => void>>(new Set());

  const setExecution = useCallback((next: BroadcastExecutionProgress | null) => {
    executionRef.current = next;
    setExecutionState(next);
    if (persistInRegistry) {
      updateLiveBroadcastBatch(batchId, { lastProgress: next });
    }
  }, [batchId, persistInRegistry]);

  const absorbLockedRecords = useCallback((
    records: readonly RecipientDeliveryRecord[],
    fallbackOldGeneration: string | null = useEMobile.getState().status.generation,
  ) => {
    const merged = mergeLockedTargets(lockedTargetsRef.current, records, fallbackOldGeneration);
    if (merged !== lockedTargetsRef.current) {
      lockedTargetsRef.current = merged;
      setLockedTargets(merged);
      if (persistInRegistry) {
        updateLiveBroadcastBatch(batchId, { lockedTargets: merged });
      }
    }
  }, [batchId, persistInRegistry]);

  const invalidatePreflight = useCallback(() => {
    preflightAbortRef.current?.abort();
    preflightAbortRef.current = null;
    setPreflightLoading(false);
    setPreflight(null);
  }, []);

  /**
   * 统一同步收口：在 pagehide、卸载（含 SPA 切路由）及批次失效三处共用。
   * 先将在途 sending 标为 unconfirmed 并合并写回锁和终态，再递增 runToken 并中止控制器。
   */
  const finalizeInFlightAndLock = useCallback((reason: 'pagehide' | 'unmount' | 'batch_invalidated') => {
    const currentExec = executionRef.current;
    if (currentExec && currentExec.phase !== 'completed' && currentExec.phase !== 'stopped') {
      const finalizedRecords = currentExec.records.map((rec) => (
        rec.status === 'sending'
          ? {
              ...rec,
              status: 'unconfirmed' as const,
              detail: reason === 'pagehide'
                ? '页面离开，在途发送结果待确认（已锁定不可重发）'
                : reason === 'batch_invalidated'
                  ? '会话或登录身份已变化，在途发送结果待确认（已锁定不可重发）'
                  : '页面已切换，在途发送结果待确认（已锁定不可重发）',
              errorCode: reason,
            }
          : rec
      ));
      const mergedLocked = mergeLockedTargets(
        lockedTargetsRef.current,
        finalizedRecords,
        useEMobile.getState().status.generation,
      );
      lockedTargetsRef.current = mergedLocked;
      const stoppedProgress: BroadcastExecutionProgress = {
        ...currentExec,
        phase: 'stopped',
        statusText: '群发已停止。',
        stopReason: reason === 'pagehide'
          ? '页面已离开或挂起，群发已停止，返回后不会自动续发。'
          : reason === 'batch_invalidated'
            ? '会话或登录身份已变化，群发已停止。'
            : '页面已切换，群发已停止，返回后不会自动续发。',
        records: finalizedRecords,
      };
      executionRef.current = stoppedProgress;
      if (persistInRegistry) {
        updateLiveBroadcastBatch(batchId, {
          lockedTargets: mergedLocked,
          lastProgress: stoppedProgress,
        });
      }
      if (reason === 'pagehide') {
        setLockedTargets(mergedLocked);
        setExecutionState(stoppedProgress);
        setResumeIds(initialResumeIdsFrom(stoppedProgress));
      }
    }
    runTokenRef.current += 1;
    executingGuardRef.current = false;
    preflightAbortRef.current?.abort();
    preflightAbortRef.current = null;
    runAbortRef.current?.abort();
    runAbortRef.current = null;
    if (reason === 'pagehide') {
      setPreflightLoading(false);
    }
  }, [batchId, persistInRegistry]);

  // switching 立即中止在途预检与执行、锁存本轮终止标记，并同步作废已生成的待确认预检计划。
  useEffect(() => {
    if (identityPending === 'switching') {
      switchingTerminatedRef.current = true;
      if (preflightAbortRef.current !== null) {
        preflightAbortRef.current.abort();
        preflightAbortRef.current = null;
      }
      setPreflightLoading(false);
      setPreflight((prev) => (prev !== null || shouldMarkSwitchingPreflightRef.current?.()
        ? failedPreflightResult({ abortedReason: '检测到另一标签页正在切换账号，预检清单已作废，请等待确认后重新核对。' })
        : null));
      runAbortRef.current?.abort();
    }
    for (const notify of identityWaitersRef.current) notify();
  }, [identityPending]);

  const bindingAuthGen = sessionBinding?.authGeneration;
  const bindingSessionId = sessionBinding?.sessionId;
  const bindingConvGen = sessionBinding?.conversationGeneration;

  useEffect(() => {
    let registeredListener: ActiveSessionBindingListener | null = null;
    const effectiveScope: LiveBroadcastBatchScope | null = bindingAuthGen !== undefined
      && bindingConvGen !== undefined
      ? {
          authGeneration: bindingAuthGen,
          sessionId: bindingSessionId ?? null,
          conversationGeneration: bindingConvGen,
        }
      : persistInRegistry
        ? (liveBroadcastBatchRegistry.get(batchId) ?? null)
        : null;

    if (effectiveScope !== null) {
      if (isScopeExpired(effectiveScope)) {
        finalizeInFlightAndLock('batch_invalidated');
        onBatchInvalidatedRef.current?.();
      } else {
        registeredListener = {
          scope: effectiveScope,
          finalize: finalizeInFlightAndLock,
          onInvalidated: () => onBatchInvalidatedRef.current?.(),
        };
        activeSessionListeners.set(batchId, registeredListener);
      }
    }

    const onPageHide = () => {
      onBeforePageHideRef.current?.();
      finalizeInFlightAndLock('pagehide');
    };
    window.addEventListener('pagehide', onPageHide);
    return () => {
      window.removeEventListener('pagehide', onPageHide);
      if (registeredListener !== null && activeSessionListeners.get(batchId) === registeredListener) {
        activeSessionListeners.delete(batchId);
      }
      finalizeInFlightAndLock('unmount');
    };
  }, [batchId, persistInRegistry, bindingAuthGen, bindingSessionId, bindingConvGen, finalizeInFlightAndLock]);

  useEffect(() => {
    setVisibleLimit(CANDIDATE_PAGE_SIZE);
  }, [query]);

  // 搜索旧端联系人（防抖）；searchOld 内部会写入 store，直接由 oldTargets 响应式消费。
  useEffect(() => {
    const trimmed = query.trim();
    if (!trimmed || oldPhase !== 'ready' || !oldGeneration) {
      setOldSearchError(null);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setOldSearchError(null);
      void searchOld(trimmed, controller.signal).then(
        () => {
          if (!controller.signal.aborted) setOldSearchError(null);
        },
        (error: unknown) => {
          if (controller.signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) return;
          setOldSearchError(
            error instanceof ApiError && error.status === 429
              ? '旧端联系人搜索触发频率限制（429），请稍后再试。'
              : '旧端联系人搜索失败，当前仅显示已加载联系人。',
          );
        },
      );
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [query, oldPhase, oldGeneration]);

  const pool = useMemo(() => {
    void imPhase;
    void imSelfId;
    void imUsers;
    void imDeptFieldId;
    void imTitleFieldId;
    void imConversations;
    void imOrder;
    void oldPhase;
    void oldGeneration;
    void oldTargets;
    return buildBroadcastCandidates(useImStore.getState(), useEMobile.getState(), ownAgents.bots);
  }, [
    imPhase,
    imSelfId,
    imUsers,
    imDeptFieldId,
    imTitleFieldId,
    imConversations,
    imOrder,
    oldPhase,
    oldGeneration,
    oldTargets,
    ownAgents.bots,
  ]);

  const visibleCandidates = useMemo(
    () => filterBroadcastCandidates(pool.selectable, query),
    [pool.selectable, query],
  );
  const displayedCandidates = useMemo(
    () => visibleCandidates.slice(0, visibleLimit),
    [visibleCandidates, visibleLimit],
  );

  const candidateById = useMemo(() => {
    const map = new Map<string, BroadcastCandidate>();
    for (const item of pool.selectable) map.set(item.id, item);
    return map;
  }, [pool.selectable]);

  const selectedList = useMemo(
    () => Object.entries(selectedMap).map(([id, saved]) => hydrateCandidateOrgMeta(
      candidateById.get(id) ?? saved,
      saved,
      orgOldPeerRefs,
    )),
    [selectedMap, candidateById, orgOldPeerRefs],
  );
  const selectedCount = selectedList.length;
  const selectedArtifactCount = artifacts.filter((a) => a.selected).length;
  const totalAttachments = selectedArtifactCount + localFiles.length;
  const hasPayload = Boolean(text.trim()) || totalAttachments > 0;
  const hasLockedTargets = lockedTargets.zulipUserIds.size > 0
    || lockedTargets.peerKeys.size > 0
    || lockedTargets.oldTargetIds.size > 0;
  const oldLockGenerationChanged = isOldLockGenerationChanged(lockedTargets, oldGeneration);

  const setText = useCallback((next: string) => {
    invalidatePreflight();
    setTextState(next);
  }, [invalidatePreflight]);

  const toggleArtifact = useCallback((artifactId: string, selected: boolean) => {
    invalidatePreflight();
    setArtifactsState((current) => current.map((entry) => (
      entry.artifactId === artifactId ? { ...entry, selected } : entry
    )));
  }, [invalidatePreflight]);

  const addLocalFiles = useCallback((files: FileList | readonly File[] | null) => {
    if (!files || files.length === 0) return;
    invalidatePreflight();
    const added = Array.from(files).map((file) => createLocalFileEntry(file));
    setLocalFilesState((current) => [...current, ...added]);
  }, [invalidatePreflight]);

  const removeLocalFile = useCallback((uid: string) => {
    invalidatePreflight();
    setLocalFilesState((current) => current.filter((item) => item.uid !== uid));
  }, [invalidatePreflight]);

  const removeSelected = useCallback((id: string) => {
    invalidatePreflight();
    setSelectedMapState((current) => withoutRecordKey(current, id));
  }, [invalidatePreflight]);

  const toggleCandidate = useCallback((candidate: BroadcastCandidate) => {
    if (oldLockGenerationChanged || isTargetLocked(candidate, lockedTargetsRef.current)) return;
    invalidatePreflight();
    setSelectedMapState((current) => {
      if (hasOwn(current, candidate.id)) return withoutRecordKey(current, candidate.id);
      if (Object.keys(current).length >= MAX_BROADCAST_RECIPIENTS) return current;
      return { ...current, [candidate.id]: candidate };
    });
  }, [invalidatePreflight, oldLockGenerationChanged]);

  const selectCandidate = useCallback((candidate: BroadcastCandidate) => {
    if (oldLockGenerationChanged || isTargetLocked(candidate, lockedTargetsRef.current)) return;
    invalidatePreflight();
    setSelectedMapState((current) => {
      if (hasOwn(current, candidate.id)) return current;
      if (Object.keys(current).length >= MAX_BROADCAST_RECIPIENTS) return current;
      return { ...current, [candidate.id]: candidate };
    });
  }, [invalidatePreflight, oldLockGenerationChanged]);

  const clearSelected = useCallback(() => {
    invalidatePreflight();
    setSelectedMapState({});
  }, [invalidatePreflight]);

  const setSelectedMap = useCallback((
    updater: Record<string, BroadcastCandidate>
      | ((current: Record<string, BroadcastCandidate>) => Record<string, BroadcastCandidate>),
  ) => {
    invalidatePreflight();
    setSelectedMapState(updater);
  }, [invalidatePreflight]);

  const runPreflightFor = useCallback(async (targets: readonly BroadcastCandidate[]) => {
    preflightAbortRef.current?.abort();
    if (currentIdentityPending() === 'switching') {
      setPreflightLoading(false);
      setPreflight(failedPreflightResult({ abortedReason: '检测到另一标签页正在切换账号，已终止预检。' }));
      return null;
    }
    switchingTerminatedRef.current = false;
    const controller = new AbortController();
    preflightAbortRef.current = controller;
    setPreflightLoading(true);
    setPreflight(null);
    try {
      const result = await runBroadcastPreflight(
        targets,
        {
          text,
          artifacts,
          localFiles: localFiles.map((entry) => entry.file),
        },
        controller.signal,
        lockedTargetsRef.current,
      );
      if (preflightAbortRef.current !== controller || controller.signal.aborted) return null;
      setPreflight(result);
      return result;
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return null;
      if (preflightAbortRef.current === controller) {
        const failed = failedPreflightResult({ abortedReason: '预检核对失败，请重试。' });
        setPreflight(failed);
        return failed;
      }
      return null;
    } finally {
      if (preflightAbortRef.current === controller) {
        setPreflightLoading(false);
        preflightAbortRef.current = null;
      }
    }
  }, [text, artifacts, localFiles]);

  const gates = useMemo<ExecutionGateHooks>(() => ({
    wasSwitchingTerminated: () => switchingTerminatedRef.current,
    waitIfRechecking(signal, onPauseChange) {
      const current = currentIdentityPending();
      if (switchingTerminatedRef.current || current === 'switching') {
        return Promise.reject(new BroadcastStopError('identity_switching', '检测到另一标签页正在切换账号，已终止群发。'));
      }
      if (current === null) return Promise.resolve();
      onPauseChange(true);
      return new Promise<void>((resolve, reject) => {
        const cleanup = () => {
          identityWaitersRef.current.delete(check);
          signal.removeEventListener('abort', onAbort);
          onPauseChange(false);
        };
        const onAbort = () => {
          cleanup();
          reject(new BroadcastStopError(
            switchingTerminatedRef.current ? 'identity_switching' : 'cancelled',
            switchingTerminatedRef.current ? '检测到另一标签页正在切换账号，已终止群发。' : '已停止剩余发送。',
          ));
        };
        const check = () => {
          const state = currentIdentityPending();
          if (switchingTerminatedRef.current || state === 'switching') {
            cleanup();
            reject(new BroadcastStopError('identity_switching', '检测到另一标签页正在切换账号，已终止群发。'));
          } else if (state === null) {
            cleanup();
            resolve();
          }
        };
        if (signal.aborted) {
          onAbort();
          return;
        }
        identityWaitersRef.current.add(check);
        signal.addEventListener('abort', onAbort, { once: true });
        check();
      });
    },
    waitUntilVisible(signal, onPauseChange) {
      if (typeof document === 'undefined' || document.visibilityState !== 'hidden') {
        return Promise.resolve();
      }
      onPauseChange(true);
      return new Promise<void>((resolve, reject) => {
        const cleanup = () => {
          document.removeEventListener('visibilitychange', onVisible);
          signal.removeEventListener('abort', onAbort);
          onPauseChange(false);
        };
        const onAbort = () => {
          cleanup();
          reject(new BroadcastStopError(
            switchingTerminatedRef.current ? 'identity_switching' : 'cancelled',
            switchingTerminatedRef.current ? '检测到另一标签页正在切换账号，已终止群发。' : '已停止剩余发送。',
          ));
        };
        const onVisible = () => {
          if (document.visibilityState !== 'hidden') {
            cleanup();
            resolve();
          }
        };
        if (signal.aborted) {
          onAbort();
          return;
        }
        document.addEventListener('visibilitychange', onVisible);
        signal.addEventListener('abort', onAbort, { once: true });
      });
    },
  }), []);

  const startExecute = useCallback((): boolean => {
    if (executingGuardRef.current) return false;
    const plan = preflight?.plan ?? null;
    if (!plan || currentIdentityPending() !== null || oldLockGenerationChanged) return false;

    // 同步占锁防双击重入
    executingGuardRef.current = true;
    preflightAbortRef.current?.abort();
    preflightAbortRef.current = null;
    runAbortRef.current?.abort();
    switchingTerminatedRef.current = false;

    const controller = new AbortController();
    runAbortRef.current = controller;
    const token = ++runTokenRef.current;

    const initialProgress: BroadcastExecutionProgress = {
      phase: 'preparing_artifacts',
      statusText: '正在准备发送内容…',
      records: plan.recipients.map((recipient) => ({ recipient, status: 'pending' })),
    };
    setResumeIds({});
    setExecution(initialProgress);

    void executeBroadcastPlan(plan, {
      signal: controller.signal,
      isRunAlive: () => runTokenRef.current === token,
      gates,
      onProgress: (progress) => {
        if (runTokenRef.current !== token) return;
        absorbLockedRecords(progress.records, plan.snapshot.old.scope.generation);
        setExecution(progress);
      },
    }).then((finalProgress) => {
      if (runTokenRef.current !== token) return;
      setResumeIds(initialResumeIdsFrom(finalProgress));
    }).finally(() => {
      if (runTokenRef.current === token) {
        executingGuardRef.current = false;
        if (runAbortRef.current === controller) runAbortRef.current = null;
      }
    });

    return true;
  }, [preflight, oldLockGenerationChanged, gates, absorbLockedRecords, setExecution]);

  const stopExecution = useCallback(() => {
    runAbortRef.current?.abort();
  }, []);

  const isRunning = execution !== null
    && execution.phase !== 'completed'
    && execution.phase !== 'stopped';

  const executionStats = useMemo(() => {
    if (!execution) return null;
    const counts = summarizeDeliveryRecords(execution.records);
    const total = execution.records.length;
    const processed = counts.sent + counts.failed + counts.unconfirmed;
    const percent = total > 0 ? Math.round((processed / total) * 100) : 0;
    const eligibleResumeCount = execution.records.filter(
      (rec) => (rec.status === 'pending' || rec.status === 'failed') && resumeIds[rec.recipient.id],
    ).length;
    const totalResumable = execution.records.filter(
      (rec) => rec.status === 'pending' || rec.status === 'failed',
    ).length;
    return { ...counts, total, percent, eligibleResumeCount, totalResumable };
  }, [execution, resumeIds]);

  const collectResumableSelection = useCallback((): {
    readonly chosen: BroadcastCandidate[];
    readonly nextMap: Record<string, BroadcastCandidate>;
  } => {
    const chosen: BroadcastCandidate[] = [];
    const nextMap: Record<string, BroadcastCandidate> = {};
    if (!execution || isRunning || oldLockGenerationChanged) return { chosen, nextMap };
    for (const rec of execution.records) {
      if (rec.status !== 'pending' && rec.status !== 'failed') continue;
      if (!resumeIds[rec.recipient.id]) continue;
      const rawCandidate = candidateById.get(rec.recipient.id) ?? selectedMap[rec.recipient.id];
      if (!rawCandidate) continue;
      const candidate = hydrateCandidateOrgMeta(
        rawCandidate,
        rec.recipient.orgSource || rec.recipient.orgDepartment !== undefined || rec.recipient.orgJobTitle !== undefined
          ? rec.recipient
          : selectedMap[rec.recipient.id],
        orgOldPeerRefsRef.current,
      );
      if (isTargetLocked(candidate, lockedTargetsRef.current)) continue;
      nextMap[candidate.id] = candidate;
      chosen.push(candidate);
    }
    return { chosen, nextMap };
  }, [execution, isRunning, oldLockGenerationChanged, resumeIds, candidateById, selectedMap]);

  return {
    imPhase,
    imOffline,
    oldProbed,
    oldPhase,
    oldGeneration,
    identityPending,
    pool,
    candidateById,
    visibleCandidates,
    displayedCandidates,
    visibleLimit,
    setVisibleLimit,
    query,
    setQuery,
    oldSearchError,
    text,
    setText,
    artifacts,
    toggleArtifact,
    localFiles,
    addLocalFiles,
    removeLocalFile,
    selectedMap,
    setSelectedMap,
    registerOrgOldPeerRef,
    selectedList,
    selectedCount,
    selectedArtifactCount,
    totalAttachments,
    hasPayload,
    removeSelected,
    toggleCandidate,
    selectCandidate,
    clearSelected,
    lockedTargets,
    lockedTargetsRef,
    hasLockedTargets,
    oldLockGenerationChanged,
    preflightLoading,
    preflight,
    invalidatePreflight,
    runPreflightFor,
    execution,
    setExecution,
    isRunning,
    executionStats,
    resumeIds,
    setResumeIds,
    startExecute,
    stopExecution,
    collectResumableSelection,
    finalizeInFlightAndLock,
  };
}
