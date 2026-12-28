import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, Progress, Space, Tag } from 'antd';
import { ApiError } from '../../../api/mutator';
import type { ImBroadcastProposal } from '../../../contracts/imBroadcastProposal';
import { Icon } from '../../../shared/ui/Icon';
import { refreshOldOnEntry, searchOld, startOldOnce, useEMobile } from '../emobile/store';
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
import { oldAvatar, personAvatar } from './viewModel';
import styles from './ChatBroadcastCard.module.css';

const OLD_LOOKUP_CONCURRENCY = 3;
const AUTO_PREFLIGHT_DEBOUNCE_MS = 200;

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

export interface ChatBroadcastCardProps {
  readonly proposal: ImBroadcastProposal;
  readonly authGeneration: number;
  readonly sessionId: string | null;
  readonly conversationGeneration: number;
  readonly restrictedArtifactIds: ReadonlySet<string>;
  readonly isArtifactUploaded: (authGeneration: number, artifactId: string) => boolean;
}

interface OldLookupState {
  readonly generation: string | null;
  readonly revision: number;
  readonly status: 'idle' | 'searching' | 'done';
  readonly failedNames: ReadonlyMap<string, string>;
  readonly generationDrifted: boolean;
}

type RecipientResolution =
  | { readonly name: string; readonly state: 'loading' }
  | { readonly name: string; readonly state: 'ignored' }
  | { readonly name: string; readonly state: 'disambiguated'; readonly candidateId: string }
  | { readonly name: string; readonly state: 'resolved'; readonly candidate: BroadcastCandidate }
  | { readonly name: string; readonly state: 'ambiguous'; readonly matches: readonly BroadcastCandidate[] }
  | { readonly name: string; readonly state: 'incomplete'; readonly reason: string; readonly matches: readonly BroadcastCandidate[] }
  | { readonly name: string; readonly state: 'unmatched' };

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
}: {
  readonly batch: LiveBroadcastBatchEntry;
  readonly proposal: ImBroadcastProposal;
  readonly authGeneration: number;
  readonly restrictedArtifactIds: ReadonlySet<string>;
  readonly isArtifactUploaded: (authGeneration: number, artifactId: string) => boolean;
}) {
  const fileInputRef = useRef<HTMLInputElement>(null);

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
    initialLockedTargets: batch.lockedTargets,
    initialExecution: batch.lastProgress,
    shouldMarkSwitchingPreflight: () => true,
  });

  const [autoSelectedByName, setAutoSelectedByName] = useState<Record<string, string>>(
    () => cloneNullRecord(restoredEditor?.resolution?.autoSelectedByName),
  );
  const [manualSelectedIds, setManualSelectedIds] = useState<string[]>(
    () => [...(restoredEditor?.resolution?.manualSelectedIds ?? [])],
  );
  const [autoDismissedNames, setAutoDismissedNames] = useState<string[]>(
    () => [...(restoredEditor?.resolution?.autoDismissedNames ?? [])],
  );
  const [ignoredNames, setIgnoredNames] = useState<string[]>(
    () => [...(restoredEditor?.resolution?.ignoredNames ?? [])],
  );
  const [disambiguated, setDisambiguated] = useState<Record<string, string>>(
    () => cloneNullRecord(restoredEditor?.resolution?.disambiguated),
  );
  const [searchOpen, setSearchOpen] = useState(proposal.recipients.length === 0);
  const [localFileNotice, setLocalFileNotice] = useState<string | null>(null);
  const [lookupRevision, setLookupRevision] = useState(0);
  const [oldLookup, setOldLookup] = useState<OldLookupState>(() => ({
    generation: null,
    revision: -1,
    status: 'idle',
    failedNames: new Map<string, string>(),
    generationDrifted: false,
  }));

  // 同步编辑态至批次内存注册表，保证同会话重挂载保留消歧、移除、正文与附件状态。
  useEffect(() => {
    updateLiveBroadcastBatch(batch.batchId, {
      editorState: {
        text: ctrl.text,
        artifacts: ctrl.artifacts,
        localFiles: ctrl.localFiles,
        selectedMap: ctrl.selectedMap,
        resolution: {
          autoSelectedByName,
          manualSelectedIds,
          autoDismissedNames,
          ignoredNames,
          disambiguated,
        },
      },
    });
  }, [
    batch.batchId,
    ctrl.text,
    ctrl.artifacts,
    ctrl.localFiles,
    ctrl.selectedMap,
    autoSelectedByName,
    manualSelectedIds,
    autoDismissedNames,
    ignoredNames,
    disambiguated,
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

  // 旧端就绪时按并发 ≤ 3 查找提案收件人姓名，并严格校验连接代次未漂移。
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

  const autoDismissedSet = useMemo(() => new Set(autoDismissedNames), [autoDismissedNames]);
  const ignoredSet = useMemo(() => new Set(ignoredNames), [ignoredNames]);

  const resolutions = useMemo<readonly RecipientResolution[]>(() => {
    const oldLookupPending = oldReady && (
      oldLookup.status !== 'done'
      || oldLookup.generation !== ctrl.oldGeneration
      || oldLookup.revision !== lookupRevision
    );
    const waitingChannels = imLoading || oldLoading || oldLookupPending;

    return proposal.recipients.map((name): RecipientResolution => {
      if (ignoredSet.has(name)) return { name, state: 'ignored' };
      if (hasOwn(disambiguated, name)) {
        return { name, state: 'disambiguated', candidateId: disambiguated[name]! };
      }
      if (waitingChannels) return { name, state: 'loading' };

      const matched = matchCanonicalRecipientName(ctrl.pool, name);
      if (imOfflineUnavailable) {
        return {
          name,
          state: 'incomplete',
          reason: '新版 IM 断线重连中，暂不自动选人',
          matches: matched.matches,
        };
      }
      if (imFailed) {
        return {
          name,
          state: 'incomplete',
          reason: '新版 IM 目录未就绪，暂不能自动匹配，请重试查找或手动选择',
          matches: matched.matches,
        };
      }
      if (oldFailed) {
        return {
          name,
          state: 'incomplete',
          reason: '旧版 IM 未就绪，暂不能自动匹配，请重试查找或手动选择',
          matches: matched.matches,
        };
      }
      if (oldReady && oldLookup.generationDrifted) {
        return {
          name,
          state: 'incomplete',
          reason: '查找期间旧端连接代次已更新，请点击「重试查找」',
          matches: matched.matches,
        };
      }
      const lookupErr = oldReady ? oldLookup.failedNames.get(name) : undefined;
      if (lookupErr !== undefined) {
        return {
          name,
          state: 'incomplete',
          reason: lookupErr,
          matches: matched.matches,
        };
      }
      if (matched.hasPendingMatch) {
        return {
          name,
          state: 'incomplete',
          reason: '存在身份映射尚未确认的同名联系人，为防误发未自动勾选，请稍后重试查找或手动选择',
          matches: matched.matches,
        };
      }
      if (matched.matches.length === 1) {
        return { name, state: 'resolved', candidate: matched.matches[0]! };
      }
      if (matched.matches.length >= 2) {
        return { name, state: 'ambiguous', matches: matched.matches };
      }
      return { name, state: 'unmatched' };
    });
  }, [
    proposal.recipients,
    ignoredSet,
    disambiguated,
    imLoading,
    imOfflineUnavailable,
    imFailed,
    oldLoading,
    oldReady,
    oldFailed,
    oldLookup,
    ctrl.oldGeneration,
    lookupRevision,
    ctrl.pool,
  ]);

  // 自动勾选唯一精确命中；若目录刷新导致该姓名降级为 ambiguous/incomplete/unmatched，立即撤销其自动勾选并作废预检。
  const { setSelectedMap, lockedTargetsRef } = ctrl;
  useEffect(() => {
    if (ctrl.execution !== null || ctrl.oldLockGenerationChanged) return;

    const resByName = new Map<string, RecipientResolution>();
    for (const item of resolutions) resByName.set(item.name, item);

    const nextAuto = cloneNullRecord(autoSelectedByName);
    let autoChanged = false;
    const toAdd: BroadcastCandidate[] = [];
    const candidateIdsToCheckRevoke = new Set<string>();

    for (const name of Object.keys(autoSelectedByName)) {
      const prevId = autoSelectedByName[name]!;
      const res = resByName.get(name);
      if (!res || res.state !== 'resolved') {
        delete nextAuto[name];
        autoChanged = true;
        candidateIdsToCheckRevoke.add(prevId);
      } else if (res.candidate.id !== prevId) {
        candidateIdsToCheckRevoke.add(prevId);
        if (!isTargetLocked(res.candidate, lockedTargetsRef.current)) {
          nextAuto[name] = res.candidate.id;
          toAdd.push(res.candidate);
        } else {
          delete nextAuto[name];
        }
        autoChanged = true;
      }
    }

    for (const item of resolutions) {
      if (
        item.state === 'resolved'
        && !autoDismissedSet.has(item.name)
        && !hasOwn(nextAuto, item.name)
        && !isTargetLocked(item.candidate, lockedTargetsRef.current)
      ) {
        nextAuto[item.name] = item.candidate.id;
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

    setAutoSelectedByName(nextAuto);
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
    autoSelectedByName,
    manualSelectedIds,
    autoDismissedSet,
    ctrl.execution,
    ctrl.oldLockGenerationChanged,
    setSelectedMap,
    lockedTargetsRef,
  ]);

  const blockingResolutions = useMemo(
    () => resolutions.filter(
      (item) => item.state === 'loading'
        || item.state === 'ambiguous'
        || item.state === 'incomplete'
        || item.state === 'unmatched',
    ),
    [resolutions],
  );
  const allRequestedResolved = blockingResolutions.length === 0;

  // 仅在 0 未解歧义/不完整/未匹配、Zulip 未处于断线重连、已选 1..80 人且载荷非空时自动执行新鲜预检。
  const preflightKey = useMemo(() => {
    const selectedIds = ctrl.selectedList.map((c) => c.id).sort().join(',');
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

  const handleDisambiguate = (requestedName: string, candidate: BroadcastCandidate) => {
    if (ctrl.oldLockGenerationChanged || isTargetLocked(candidate, ctrl.lockedTargetsRef.current)) return;
    if (!hasOwn(ctrl.selectedMap, candidate.id) && ctrl.selectedCount >= MAX_BROADCAST_RECIPIENTS) return;
    setManualSelectedIds((current) => (current.includes(candidate.id) ? current : [...current, candidate.id]));
    setDisambiguated((current) => {
      const next = cloneNullRecord(current);
      next[requestedName] = candidate.id;
      return next;
    });
    ctrl.selectCandidate(candidate);
  };

  const handleIgnoreName = (requestedName: string) => {
    setIgnoredNames((current) => (current.includes(requestedName) ? current : [...current, requestedName]));
    setDisambiguated((current) => {
      if (!hasOwn(current, requestedName)) return current;
      const next = cloneNullRecord(current);
      delete next[requestedName];
      return next;
    });
    if (hasOwn(autoSelectedByName, requestedName)) {
      const prevId = autoSelectedByName[requestedName]!;
      const nextAuto = cloneNullRecord(autoSelectedByName);
      delete nextAuto[requestedName];
      setAutoSelectedByName(nextAuto);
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
    const dismissed = Object.keys(autoSelectedByName).filter(
      (reqName) => autoSelectedByName[reqName] === candidateId,
    );
    if (dismissed.length > 0) {
      setAutoSelectedByName((current) => {
        const next = cloneNullRecord(current);
        for (const reqName of dismissed) delete next[reqName];
        return next;
      });
      setAutoDismissedNames((current) => [
        ...current,
        ...dismissed.filter((name) => !current.includes(name)),
      ]);
    }
    setDisambiguated((current) => {
      let changed = false;
      const next = cloneNullRecord(current);
      for (const reqName of Object.keys(next)) {
        if (next[reqName] === candidateId) {
          delete next[reqName];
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
    const dismissed = Object.keys(autoSelectedByName).filter(
      (reqName) => blockedSet.has(autoSelectedByName[reqName]!),
    );
    if (dismissed.length > 0) {
      setAutoSelectedByName((current) => {
        const next = cloneNullRecord(current);
        for (const reqName of dismissed) delete next[reqName];
        return next;
      });
      setAutoDismissedNames((current) => [
        ...current,
        ...dismissed.filter((name) => !current.includes(name)),
      ]);
    }
    setDisambiguated((current) => {
      let changed = false;
      const next = cloneNullRecord(current);
      for (const reqName of Object.keys(next)) {
        if (blockedSet.has(next[reqName]!)) {
          delete next[reqName];
          changed = true;
        }
      }
      return changed ? next : current;
    });
  };

  const startResume = () => {
    const { chosen, nextMap } = ctrl.collectResumableSelection();
    if (chosen.length === 0) return;
    const excludedAutoNames = Object.keys(autoSelectedByName).filter(
      (reqName) => !hasOwn(nextMap, autoSelectedByName[reqName]!),
    );
    if (excludedAutoNames.length > 0) {
      setAutoSelectedByName((current) => {
        const next = cloneNullRecord(current);
        for (const reqName of excludedAutoNames) delete next[reqName];
        return next;
      });
      setAutoDismissedNames((current) => [
        ...current,
        ...excludedAutoNames.filter((name) => !current.includes(name)),
      ]);
    }
    ctrl.setSelectedMap(nextMap);
    ctrl.setExecution(null);
  };

  const imSnapshotForAvatar = useImStore.getState();
  const previewText = normalizeZulipBroadcastText(ctrl.text);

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
                <Button
                  htmlType="button"
                  onClick={() => {
                    if (imFailed) retryIm();
                    refreshOldOnEntry();
                    startOldOnce();
                    setLookupRevision((r) => r + 1);
                  }}
                  size="small"
                >
                  重试查找
                </Button>
              </div>
              <ul className={styles.resolutionList}>
                {blockingResolutions.map((item) => (
                  <li className={styles.resolutionItem} key={item.name}>
                    <div className={styles.resolutionTop}>
                      <span className={styles.resolutionName}>「{item.name}」</span>
                      {item.state === 'loading' ? <Tag color="processing">正在查找…</Tag> : null}
                      {item.state === 'ambiguous' ? (
                        <Space size={6}>
                          <Tag color="warning">找到 {item.matches.length} 位同名联系人，请手动选择</Tag>
                          <Button
                            htmlType="button"
                            onClick={() => handleIgnoreName(item.name)}
                            size="small"
                            type="link"
                          >
                            忽略
                          </Button>
                        </Space>
                      ) : null}
                      {item.state === 'incomplete' ? (
                        <Space size={6}>
                          <Tag color="warning">查找未完成</Tag>
                          <Button
                            htmlType="button"
                            onClick={() => handleIgnoreName(item.name)}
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
                            onClick={() => handleIgnoreName(item.name)}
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
                                onClick={() => handleDisambiguate(item.name, candidate)}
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
                        单聊硬过滤已自动排除群聊、通知、本人及新版机器人（旧版目录排除群聊、通知、未解析会话与本人）；请手动搜索补选或点击「忽略」。
                      </p>
                    ) : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className={styles.block} aria-label="收件人管理">
            <div className={styles.blockHead}>
              <h4 className={styles.blockTitle}>单聊收件人（{ctrl.selectedCount} / {MAX_BROADCAST_RECIPIENTS}）</h4>
              <Space size={8}>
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
              <div aria-label="已选收件人" className={styles.selectedChips}>
                {ctrl.selectedList.map((candidate) => (
                  <Tag
                    closable
                    key={candidate.id}
                    onClose={(event) => {
                      event.preventDefault();
                      handleRemoveSelected(candidate.id);
                    }}
                  >
                    {candidate.name}
                    {candidate.subtitle ? `（${candidate.subtitle}）` : ''}
                  </Tag>
                ))}
              </div>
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
      proposal={proposal}
      restrictedArtifactIds={restrictedArtifactIds}
    />
  );
}
