import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Drawer, Input, Progress, Space, Tag } from 'antd';
import { ApiError } from '../../../api/mutator';
import { currentIdentityPending, useIdentityPending } from '../../../app/identity';
import { Icon } from '../../../shared/ui/Icon';
import { pendingImBroadcast } from '../../../stores/imBroadcastHandoff';
import { useDraftSession } from '../../../stores/sessionDraftStore';
import { searchOld, useEMobile } from '../emobile/store';
import { useImStore } from '../zulip/imStore';
import { Avatar } from './Avatar';
import {
  BroadcastStopError,
  MAX_BROADCAST_RECIPIENTS,
  OLD_LOCK_GENERATION_CHANGED_REASON,
  buildBroadcastCandidates,
  emptyLockedTargets,
  executeBroadcastPlan,
  failedPreflightResult,
  filterBroadcastCandidates,
  isOldLockGenerationChanged,
  isTargetLocked,
  mergeLockedTargets,
  normalizeZulipBroadcastText,
  runBroadcastPreflight,
  summarizeDeliveryRecords,
  zulipBroadcastLength,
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
import { oldAvatar, personAvatar } from './viewModel';
import styles from './BroadcastDrawer.module.css';

type Step = 'compose' | 'preflight' | 'execute';

interface LocalFileEntry {
  readonly uid: string;
  readonly file: File;
}

export interface BroadcastDrawerProps {
  readonly open: boolean;
  readonly draftId: string | null;
  readonly onClose: () => void;
}

const SEARCH_DEBOUNCE_MS = 300;
const CANDIDATE_PAGE_SIZE = 60;
let localFileCounter = 0;

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function withoutKey<T>(record: Record<string, T>, key: string): Record<string, T> {
  if (!(key in record)) return record;
  const next = { ...record };
  delete next[key];
  return next;
}

function deliveryStatusTag(record: RecipientDeliveryRecord) {
  switch (record.status) {
    case 'pending':
      return <Tag>未发送</Tag>;
    case 'sending':
      return <Tag color="processing">发送中</Tag>;
    case 'sent':
      return (
        <Tag color="success">
          {record.recipient.channel === 'old' ? '已提交至旧端' : '已发送'}
        </Tag>
      );
    case 'failed':
      return <Tag color="error">发送失败</Tag>;
    case 'unconfirmed':
      return <Tag color="warning">结果待确认（已锁定）</Tag>;
  }
}

export function BroadcastDrawer({ open, draftId, onClose }: BroadcastDrawerProps) {
  const draftSession = useDraftSession();
  const draftSessionRef = useRef(draftSession);
  draftSessionRef.current = draftSession;

  // 窄粒度订阅：仅订阅候选投影和搜索所需的字段，避免无关消息窗口/在线心跳触发整表重渲。
  const imPhase = useImStore((s) => s.phase);
  const imSelfId = useImStore((s) => s.selfId);
  const imUsers = useImStore((s) => s.users);
  const imDeptFieldId = useImStore((s) => s.deptFieldId);
  const imTitleFieldId = useImStore((s) => s.titleFieldId);
  const imConversations = useImStore((s) => s.conversations);
  const imOrder = useImStore((s) => s.order);

  const oldPhase = useEMobile((s) => s.status.phase);
  const oldGeneration = useEMobile((s) => s.status.generation);
  const oldTargets = useEMobile((s) => s.targets);

  const ownAgents = useOwnAgentBots();
  const identityPending = useIdentityPending();

  const isBlankEntry = draftId === null || draftId === '' || draftId === '1';

  // Side-effect-free initial read for React 18 StrictMode safety; cleared in useEffect below.
  const [initialHandoff] = useState(() => {
    if (isBlankEntry) {
      return { matched: false, expired: false, text: '', artifacts: [] as BroadcastDraftArtifact[], defaultSelected: true };
    }
    const incoming = pendingImBroadcast.read(draftSession);
    if (incoming !== null && incoming.id === draftId) {
      return {
        matched: true,
        expired: false,
        text: incoming.text,
        artifacts: incoming.artifacts.map((item) => ({
          artifactId: item.artifactId,
          filename: item.filename ?? `附件 (${item.artifactId.slice(0, 8)})`,
          ...(item.jobId !== undefined ? { jobId: item.jobId } : {}),
          selected: incoming.defaultSelectedArtifacts,
        })),
        defaultSelected: incoming.defaultSelectedArtifacts,
      };
    }
    return { matched: false, expired: true, text: '', artifacts: [] as BroadcastDraftArtifact[], defaultSelected: false };
  });

  useEffect(() => {
    if (initialHandoff.matched) {
      pendingImBroadcast.clear(draftSession);
    }
  }, [draftSession, initialHandoff.matched]);

  const [step, setStep] = useState<Step>('compose');
  const stepRef = useRef<Step>(step);
  stepRef.current = step;
  const [text, setText] = useState(initialHandoff.text);
  const [artifacts, setArtifacts] = useState<BroadcastDraftArtifact[]>(initialHandoff.artifacts);
  const [localFiles, setLocalFiles] = useState<LocalFileEntry[]>([]);
  const [query, setQuery] = useState('');
  const [visibleLimit, setVisibleLimit] = useState(CANDIDATE_PAGE_SIZE);
  const [oldSearchError, setOldSearchError] = useState<string | null>(null);
  const [selectedMap, setSelectedMap] = useState<Record<string, BroadcastCandidate>>({});
  const [lockedTargets, setLockedTargets] = useState<LockedBroadcastTargets>(() => emptyLockedTargets());
  const lockedTargetsRef = useRef(lockedTargets);
  lockedTargetsRef.current = lockedTargets;

  const [preflightLoading, setPreflightLoading] = useState(false);
  const [preflight, setPreflight] = useState<PreflightResult | null>(null);
  const [execution, setExecution] = useState<BroadcastExecutionProgress | null>(null);
  const [resumeIds, setResumeIds] = useState<Record<string, boolean>>({});

  const fileInputRef = useRef<HTMLInputElement>(null);
  const preflightAbortRef = useRef<AbortController | null>(null);
  const runAbortRef = useRef<AbortController | null>(null);
  const runTokenRef = useRef(0);
  const switchingTerminatedRef = useRef(false);
  const identityWaitersRef = useRef<Set<() => void>>(new Set());

  const absorbLockedRecords = useCallback((
    records: readonly RecipientDeliveryRecord[],
    fallbackOldGeneration: string | null = useEMobile.getState().status.generation,
  ) => {
    const merged = mergeLockedTargets(lockedTargetsRef.current, records, fallbackOldGeneration);
    if (merged !== lockedTargetsRef.current) {
      lockedTargetsRef.current = merged;
      setLockedTargets(merged);
    }
  }, []);

  // switching 立即中止在途预检与执行、锁存本轮终止标记，并同步作废已生成的待确认预检计划。
  useEffect(() => {
    if (identityPending === 'switching') {
      switchingTerminatedRef.current = true;
      if (preflightAbortRef.current !== null) {
        preflightAbortRef.current.abort();
        preflightAbortRef.current = null;
      }
      setPreflightLoading(false);
      setPreflight((prev) => (prev !== null || stepRef.current === 'preflight'
        ? failedPreflightResult({ abortedReason: '检测到另一标签页正在切换账号，预检清单已作废，请等待确认后重新核对。' })
        : null));
      runAbortRef.current?.abort();
    }
    for (const notify of identityWaitersRef.current) notify();
  }, [identityPending]);

  const abortActiveTasks = useCallback(() => {
    runTokenRef.current += 1;
    preflightAbortRef.current?.abort();
    preflightAbortRef.current = null;
    runAbortRef.current?.abort();
    runAbortRef.current = null;
  }, []);

  useEffect(() => {
    const onPageHide = () => {
      pendingImBroadcast.clear(draftSessionRef.current);
      abortActiveTasks();
      setPreflightLoading(false);
      setExecution((prev) => {
        if (!prev || prev.phase === 'completed' || prev.phase === 'stopped') return prev;
        const finalized = prev.records.map((rec) => (
          rec.status === 'sending'
            ? {
                ...rec,
                status: 'unconfirmed' as const,
                detail: '页面离开，在途发送结果待确认（已锁定不可重发）',
                errorCode: 'pagehide',
              }
            : rec
        ));
        absorbLockedRecords(finalized);
        return {
          ...prev,
          phase: 'stopped',
          statusText: '群发已停止。',
          stopReason: '页面已离开或挂起，群发已停止，返回后不会自动续发。',
          records: finalized,
        };
      });
    };
    window.addEventListener('pagehide', onPageHide);
    return () => {
      window.removeEventListener('pagehide', onPageHide);
      abortActiveTasks();
    };
  }, [abortActiveTasks, absorbLockedRecords]);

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
    () => Object.entries(selectedMap).map(([id, saved]) => candidateById.get(id) ?? saved),
    [selectedMap, candidateById],
  );
  const selectedCount = selectedList.length;
  const selectedArtifactCount = artifacts.filter((a) => a.selected).length;
  const totalAttachments = selectedArtifactCount + localFiles.length;
  const hasPayload = Boolean(text.trim()) || totalAttachments > 0;
  const hasLockedTargets = lockedTargets.zulipUserIds.size > 0
    || lockedTargets.peerKeys.size > 0
    || lockedTargets.oldTargetIds.size > 0;
  const oldLockGenerationChanged = isOldLockGenerationChanged(lockedTargets, oldGeneration);

  const invalidatePreflight = () => {
    preflightAbortRef.current?.abort();
    preflightAbortRef.current = null;
    setPreflightLoading(false);
    setPreflight(null);
  };

  const removeSelected = (id: string) => {
    invalidatePreflight();
    setSelectedMap((current) => withoutKey(current, id));
  };

  const toggleCandidate = (candidate: BroadcastCandidate) => {
    if (oldLockGenerationChanged || isTargetLocked(candidate, lockedTargetsRef.current)) return;
    invalidatePreflight();
    setSelectedMap((current) => {
      if (candidate.id in current) return withoutKey(current, candidate.id);
      if (Object.keys(current).length >= MAX_BROADCAST_RECIPIENTS) return current;
      return { ...current, [candidate.id]: candidate };
    });
  };

  const addLocalFiles = (files: FileList | null) => {
    if (!files || files.length === 0) return;
    invalidatePreflight();
    const added: LocalFileEntry[] = Array.from(files).map((file) => ({
      uid: `local-${++localFileCounter}`,
      file,
    }));
    setLocalFiles((current) => [...current, ...added]);
  };

  const runPreflightFor = useCallback(async (targets: readonly BroadcastCandidate[]) => {
    preflightAbortRef.current?.abort();
    if (currentIdentityPending() === 'switching') {
      setStep('preflight');
      setPreflightLoading(false);
      setPreflight(failedPreflightResult({ abortedReason: '检测到另一标签页正在切换账号，已终止预检。' }));
      return;
    }
    switchingTerminatedRef.current = false;
    const controller = new AbortController();
    preflightAbortRef.current = controller;
    setStep('preflight');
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
      if (preflightAbortRef.current !== controller || controller.signal.aborted) return;
      setPreflight(result);
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return;
      if (preflightAbortRef.current === controller) {
        setPreflight(failedPreflightResult({ abortedReason: '预检核对失败，请重试。' }));
      }
    } finally {
      if (preflightAbortRef.current === controller) {
        setPreflightLoading(false);
        preflightAbortRef.current = null;
      }
    }
  }, [text, artifacts, localFiles]);

  const removeBlockedRecipients = () => {
    if (!preflight || preflight.blockedRecipients.length === 0) return;
    const blockedSet = new Set(preflight.blockedRecipients.map((item) => item.id));
    const remaining: BroadcastCandidate[] = [];
    const nextMap: Record<string, BroadcastCandidate> = {};
    for (const candidate of selectedList) {
      if (blockedSet.has(candidate.id)) continue;
      nextMap[candidate.id] = candidate;
      remaining.push(candidate);
    }
    setSelectedMap(nextMap);
    if (remaining.length === 0) {
      invalidatePreflight();
      setStep('compose');
      return;
    }
    void runPreflightFor(remaining);
  };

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

  const startExecute = () => {
    if (!preflight?.plan || currentIdentityPending() !== null || oldLockGenerationChanged) return;
    const plan = preflight.plan;
    runAbortRef.current?.abort();
    switchingTerminatedRef.current = false;
    const controller = new AbortController();
    runAbortRef.current = controller;
    const token = ++runTokenRef.current;
    setStep('execute');
    setResumeIds({});
    setExecution({
      phase: 'preparing_artifacts',
      statusText: '正在准备发送内容…',
      records: plan.recipients.map((recipient) => ({ recipient, status: 'pending' })),
    });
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
      if (runAbortRef.current === controller) runAbortRef.current = null;
      const eligible: Record<string, boolean> = {};
      for (const rec of finalProgress.records) {
        if (rec.status === 'pending' || rec.status === 'failed') {
          eligible[rec.recipient.id] = true;
        }
      }
      setResumeIds(eligible);
    });
  };

  const stopExecution = () => {
    runAbortRef.current?.abort();
  };

  const isRunning = step === 'execute'
    && execution !== null
    && execution.phase !== 'completed'
    && execution.phase !== 'stopped';

  const startResumePreflight = () => {
    if (!execution || isRunning || oldLockGenerationChanged) return;
    const chosen: BroadcastCandidate[] = [];
    const nextMap: Record<string, BroadcastCandidate> = {};
    for (const rec of execution.records) {
      if (rec.status !== 'pending' && rec.status !== 'failed') continue;
      if (!resumeIds[rec.recipient.id]) continue;
      const candidate = candidateById.get(rec.recipient.id) ?? selectedMap[rec.recipient.id];
      if (!candidate || isTargetLocked(candidate, lockedTargetsRef.current)) continue;
      nextMap[candidate.id] = candidate;
      chosen.push(candidate);
    }
    if (chosen.length === 0) return;
    setSelectedMap(nextMap);
    setExecution(null);
    void runPreflightFor(chosen);
  };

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

  const handleClose = () => {
    if (isRunning) return;
    abortActiveTasks();
    onClose();
  };

  const footer = (
    <div className={styles.footer}>
      {step === 'compose' ? (
        <>
          <span className={styles.meta}>已选 {selectedCount} / {MAX_BROADCAST_RECIPIENTS} 人</span>
          <Space>
            <Button onClick={handleClose}>取消</Button>
            <Button
              disabled={
                oldLockGenerationChanged
                || selectedCount === 0
                || selectedCount > MAX_BROADCAST_RECIPIENTS
                || !hasPayload
              }
              onClick={() => void runPreflightFor(selectedList)}
              type="primary"
            >
              下一步：核对群发清单
            </Button>
          </Space>
        </>
      ) : null}

      {step === 'preflight' ? (
        <>
          <Button
            onClick={() => {
              invalidatePreflight();
              setSelectedMap((current) => {
                const next: Record<string, BroadcastCandidate> = {};
                for (const [id, candidate] of Object.entries(current)) {
                  if (!isTargetLocked(candidate, lockedTargetsRef.current)) next[id] = candidate;
                }
                return next;
              });
              setStep('compose');
            }}
          >
            {preflightLoading ? '取消核对' : '返回编辑'}
          </Button>
          <Space>
            {!preflightLoading ? (
              <Button disabled={oldLockGenerationChanged} onClick={() => void runPreflightFor(selectedList)}>
                重新核对
              </Button>
            ) : null}
            <Button
              disabled={preflightLoading || oldLockGenerationChanged || !preflight?.plan || identityPending !== null}
              onClick={startExecute}
              type="primary"
            >
              确认群发
            </Button>
          </Space>
        </>
      ) : null}

      {step === 'execute' ? (
        <>
          {isRunning ? (
            <Button danger onClick={stopExecution} type="primary">
              停止剩余发送
            </Button>
          ) : (
            <Button onClick={handleClose}>完成关闭</Button>
          )}
          <Space>
            {!isRunning && executionStats && executionStats.totalResumable > 0 ? (
              <Button
                disabled={oldLockGenerationChanged || executionStats.eligibleResumeCount === 0}
                onClick={startResumePreflight}
                type="primary"
              >
                续发已选未完成联系人（{executionStats.eligibleResumeCount} 人）
              </Button>
            ) : null}
          </Space>
        </>
      ) : null}
    </div>
  );

  const imSnapshotForAvatar = useImStore.getState();
  const previewText = normalizeZulipBroadcastText(text);

  return (
    <Drawer
      closable={!isRunning}
      destroyOnHidden
      footer={footer}
      keyboard={!isRunning}
      maskClosable={!isRunning}
      onClose={handleClose}
      open={open}
      size="large"
      title="IM 群发（仅单聊）"
    >
      <div className={styles.root}>
        <div aria-label="群发步骤" className={styles.steps}>
          <div className={styles.stepItem} data-active={step === 'compose'} data-done={step !== 'compose'}>
            <span className={styles.stepNum}>1</span>
            <span>编辑内容与选人</span>
          </div>
          <div className={styles.stepItem} data-active={step === 'preflight'} data-done={step === 'execute'}>
            <span className={styles.stepNum}>2</span>
            <span>核对群发清单</span>
          </div>
          <div className={styles.stepItem} data-active={step === 'execute'}>
            <span className={styles.stepNum}>3</span>
            <span>逐人发送与结果</span>
          </div>
        </div>

        {oldLockGenerationChanged ? (
          <Alert showIcon title={OLD_LOCK_GENERATION_CHANGED_REASON} type="error" />
        ) : null}

        {step === 'compose' ? (
          <>
            <Alert
              showIcon
              title="仅限单聊联系人（最多 80 人），自动按联系人匹配新版 / 旧版 IM，不会发送到任何群聊或通知会话。"
              type="info"
            />
            {initialHandoff.expired ? (
              <Alert
                showIcon
                title="原群发交接草稿已失效或不属于当前会话，请从 Chat 重新点击「IM 群发」，或直接在此编辑内容。"
                type="warning"
              />
            ) : null}
            {hasLockedTargets ? (
              <Alert
                showIcon
                title="本批次中已发送或结果待确认的联系人已永久锁定，不可再次勾选；如需发起全新群发，请关闭后重新打开。"
                type="info"
              />
            ) : null}

            <section className={styles.section} aria-label="发送内容">
              <div className={styles.sectionHead}>
                <h3 className={styles.sectionTitle}>发送内容</h3>
                <span className={styles.meta}>正文 {zulipBroadcastLength(text)} 字</span>
              </div>
              <Input.TextArea
                aria-label="群发文字内容"
                autoSize={{ minRows: 4, maxRows: 10 }}
                onChange={(event) => {
                  invalidatePreflight();
                  setText(event.target.value);
                }}
                placeholder="输入要群发给每位单聊联系人的文字（也可仅发附件）"
                value={text}
              />

              {artifacts.length > 0 ? (
                <>
                  <div className={styles.sectionHead}>
                    <span className={styles.meta}>
                      已带入的 Chat 附件（已勾选 {selectedArtifactCount} / {artifacts.length}）
                    </span>
                    {!initialHandoff.defaultSelected && artifacts.length > 1 ? (
                      <span className={styles.meta}>多附件默认未勾选，未勾选文件不会被读取</span>
                    ) : null}
                  </div>
                  <ul aria-label="已带入的附件" className={styles.fileList}>
                    {artifacts.map((item) => (
                      <li className={styles.fileRow} key={item.artifactId}>
                        <Checkbox
                          checked={item.selected}
                          onChange={(event) => {
                            invalidatePreflight();
                            const checked = event.target.checked;
                            setArtifacts((current) => current.map((entry) => (
                              entry.artifactId === item.artifactId ? { ...entry, selected: checked } : entry
                            )));
                          }}
                        >
                          <span className={styles.fileName}>{item.filename}</span>
                        </Checkbox>
                        <Tag>Chat 附件</Tag>
                      </li>
                    ))}
                  </ul>
                </>
              ) : null}

              <div className={styles.sectionHead}>
                <span className={styles.meta}>本地文件（{localFiles.length} 个）</span>
                <Button
                  icon={<Icon name="paperclip" size={14} />}
                  onClick={() => fileInputRef.current?.click()}
                  size="small"
                >
                  添加本地文件
                </Button>
                <input
                  hidden
                  multiple
                  onChange={(event) => {
                    addLocalFiles(event.target.files);
                    event.target.value = '';
                  }}
                  ref={fileInputRef}
                  type="file"
                />
              </div>
              {localFiles.length > 0 ? (
                <ul aria-label="本地文件列表" className={styles.fileList}>
                  {localFiles.map((entry) => (
                    <li className={styles.fileRow} key={entry.uid}>
                      <span className={styles.fileInfo}>
                        <span className={styles.fileName} title={entry.file.name}>{entry.file.name}</span>
                        <span className={styles.fileSize}>{formatBytes(entry.file.size)}</span>
                      </span>
                      <Button
                        aria-label={`移除 ${entry.file.name}`}
                        onClick={() => {
                          invalidatePreflight();
                          setLocalFiles((current) => current.filter((item) => item.uid !== entry.uid));
                        }}
                        size="small"
                        type="link"
                      >
                        移除
                      </Button>
                    </li>
                  ))}
                </ul>
              ) : null}
            </section>

            <section className={styles.section} aria-label="选择单聊联系人">
              <div className={styles.sectionHead}>
                <h3 className={styles.sectionTitle}>选择单聊联系人</h3>
                <Space size={8}>
                  <span className={styles.meta}>
                    已选 {selectedCount} / {MAX_BROADCAST_RECIPIENTS} 人
                  </span>
                  {selectedCount > 0 ? (
                    <Button
                      onClick={() => {
                        invalidatePreflight();
                        setSelectedMap({});
                      }}
                      size="small"
                      type="link"
                    >
                      清空已选
                    </Button>
                  ) : null}
                </Space>
              </div>

              {selectedCount >= MAX_BROADCAST_RECIPIENTS ? (
                <Alert
                  showIcon
                  title={`已达到单次群发上限（${MAX_BROADCAST_RECIPIENTS} 人），如需替换请先取消部分已选联系人。`}
                  type="warning"
                />
              ) : null}

              {selectedCount > 0 ? (
                <div aria-label="已选联系人" className={styles.selectedChips}>
                  {selectedList.map((candidate) => (
                    <Tag
                      closable
                      key={candidate.id}
                      onClose={(event) => {
                        event.preventDefault();
                        removeSelected(candidate.id);
                      }}
                    >
                      {candidate.name}
                    </Tag>
                  ))}
                </div>
              ) : null}

              <Input
                allowClear
                aria-label="搜索单聊联系人"
                onChange={(event) => setQuery(event.target.value)}
                placeholder="输入姓名、部门或职务查找联系人"
                value={query}
              />

              {oldSearchError ? (
                <Alert showIcon title={oldSearchError} type="warning" />
              ) : null}

              <ul aria-label="可选单聊联系人" className={styles.candidateList}>
                {displayedCandidates.length === 0 ? (
                  <li className={styles.candidateRow}>
                    <span className={styles.meta}>
                      {query.trim() ? '未找到匹配的单聊联系人。' : '当前没有可选的单聊联系人。'}
                    </span>
                  </li>
                ) : (
                  <>
                    {displayedCandidates.map((candidate) => {
                      const locked = isTargetLocked(candidate, lockedTargets);
                      const checked = !locked && Boolean(selectedMap[candidate.id]);
                      const disabled = oldLockGenerationChanged || locked || (!checked && selectedCount >= MAX_BROADCAST_RECIPIENTS);
                      const avatar = candidate.zulipUserId !== undefined
                        ? personAvatar(imSnapshotForAvatar, candidate.zulipUserId)
                        : oldAvatar(candidate.name, false);
                      return (
                        <li className={styles.candidateRow} key={candidate.id}>
                          <Checkbox
                            checked={checked}
                            disabled={disabled}
                            onChange={() => toggleCandidate(candidate)}
                          >
                            <span className={styles.candidateLabel}>
                              <Avatar avatar={avatar} legacy={candidate.oldTarget} size={28} />
                              <span className={styles.candidateText}>
                                <span className={styles.candidateName}>{candidate.name}</span>
                                {candidate.subtitle ? (
                                  <span className={styles.candidateSub}>{candidate.subtitle}</span>
                                ) : null}
                              </span>
                              {locked ? <Tag>本批已锁定</Tag> : null}
                            </span>
                          </Checkbox>
                        </li>
                      );
                    })}
                    {visibleCandidates.length > visibleLimit ? (
                      <li className={styles.loadMoreRow}>
                        <Button
                          onClick={() => setVisibleLimit((n) => n + CANDIDATE_PAGE_SIZE)}
                          size="small"
                          type="link"
                        >
                          显示更多（还有 {visibleCandidates.length - visibleLimit} 人）
                        </Button>
                      </li>
                    ) : null}
                  </>
                )}
              </ul>

              {pool.pendingIdentity.length > 0 ? (
                <details className={styles.pendingDetails}>
                  <summary>
                    有 {pool.pendingIdentity.length} 位旧端联系人身份尚未就绪，暂不可选
                  </summary>
                  <ul>
                    {pool.pendingIdentity.map((item) => (
                      <li key={item.key}>
                        {item.title}：{item.reason}
                      </li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </section>
          </>
        ) : null}

        {step === 'preflight' ? (
          <>
            {preflightLoading ? (
              <section className={styles.section} role="status">
                <p className={styles.sectionTitle}>正在逐人核对可用 IM 通道与附件限制…</p>
                <p className={styles.meta}>不会发送任何消息，可随时点击下方「取消核对」返回编辑。</p>
              </section>
            ) : preflight ? (
              <>
                {preflight.abortedReason ? (
                  <Alert showIcon title={preflight.abortedReason} type="error" />
                ) : (
                  <>
                    <Alert
                      showIcon
                      title={`将逐一单聊发送给 ${preflight.readyRecipients.length} 位联系人（新版 IM ${preflight.newCount} 人、旧版 IM ${preflight.oldCount} 人）`}
                      type={preflight.plan ? 'info' : 'warning'}
                    />

                    {preflight.payloadErrors.length > 0 ? (
                      <Alert
                        description={
                          <ul style={{ margin: 0, paddingLeft: 18 }}>
                            {preflight.payloadErrors.map((err, idx) => (
                              <li key={idx}>{err}</li>
                            ))}
                          </ul>
                        }
                        showIcon
                        title="内容或附件未通过发送前核验"
                        type="error"
                      />
                    ) : null}

                    {preflight.warnings.map((warn, idx) => (
                      <Alert key={idx} showIcon title={warn} type="info" />
                    ))}

                    {preflight.blockedRecipients.length > 0 ? (
                      <Alert
                        action={
                          <Button onClick={removeBlockedRecipients} size="small">
                            一键移除不可发项
                          </Button>
                        }
                        showIcon
                        title={`有 ${preflight.blockedRecipients.length} 位联系人当前无法确认发送通道或已锁定，移除或解决后方可确认群发。`}
                        type="warning"
                      />
                    ) : null}

                    <section className={styles.section} aria-label="将发送的内容预览">
                      <h3 className={styles.sectionTitle}>发送内容预览</h3>
                      <div className={styles.previewBox}>
                        {previewText ? (
                          <p className={styles.previewText}>{previewText}</p>
                        ) : (
                          <p className={styles.meta}>（无正文，仅发送附件）</p>
                        )}
                        {totalAttachments > 0 ? (
                          <p className={styles.previewFiles}>
                            附件（{totalAttachments} 个）：
                            {[
                              ...artifacts.filter((a) => a.selected).map((a) => a.filename),
                              ...localFiles.map((entry) => entry.file.name),
                            ].join('、')}
                          </p>
                        ) : null}
                      </div>
                    </section>

                    <section className={styles.section} aria-label="收件人通道核对清单">
                      <div className={styles.sectionHead}>
                        <h3 className={styles.sectionTitle}>收件人通道核对清单</h3>
                        <span className={styles.meta}>共 {preflight.recipients.length} 人</span>
                      </div>
                      <ul className={styles.resultList}>
                        {preflight.recipients.map((rec) => (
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
                    </section>
                  </>
                )}
              </>
            ) : null}
          </>
        ) : null}

        {step === 'execute' && execution && executionStats ? (
          <>
            <section className={styles.section} aria-label="群发执行进度">
              <div className={styles.sectionHead}>
                <h3 className={styles.sectionTitle} role="status">{execution.statusText}</h3>
                <span className={styles.meta}>
                  {executionStats.sent + executionStats.failed + executionStats.unconfirmed} / {executionStats.total}
                </span>
              </div>
              <Progress
                percent={executionStats.percent}
                status={
                  execution.phase === 'stopped'
                    ? 'exception'
                    : execution.phase === 'completed'
                      ? 'success'
                      : 'active'
                }
              />
              <div className={styles.summaryStats}>
                <span>成功/已提交：{executionStats.sent}</span>
                <span>失败：{executionStats.failed}</span>
                <span>待确认（锁定）：{executionStats.unconfirmed}</span>
                <span>未发送：{executionStats.pending}</span>
              </div>
              {execution.stopReason ? (
                <Alert showIcon title={execution.stopReason} type="warning" />
              ) : null}
              {executionStats.hasOldSent ? (
                <p className={styles.footnote}>
                  说明：旧版 IM 标记「已提交至旧端」表示已交由旧端连接排队提交，不代表收件人已读或实收。
                </p>
              ) : null}
            </section>

            <section className={styles.section} aria-label="逐人发送结果">
              <div className={styles.sectionHead}>
                <h3 className={styles.sectionTitle}>逐人结果</h3>
                {!isRunning && executionStats.totalResumable > 0 ? (
                  <span className={styles.meta}>
                    仅「未发送」与零提交「失败」可勾选续发；已发送与待确认已永久锁定
                  </span>
                ) : null}
              </div>
              <ul className={styles.resultList}>
                {execution.records.map((rec) => {
                  const resumable = !isRunning && (rec.status === 'pending' || rec.status === 'failed');
                  return (
                    <li className={styles.resultRow} key={rec.recipient.id}>
                      <div className={styles.resultLeft}>
                        {resumable ? (
                          <Checkbox
                            checked={Boolean(resumeIds[rec.recipient.id])}
                            onChange={(event) => {
                              const checked = event.target.checked;
                              setResumeIds((current) => ({
                                ...current,
                                [rec.recipient.id]: checked,
                              }));
                            }}
                          />
                        ) : null}
                        <span className={styles.candidateName}>{rec.recipient.name}</span>
                        <Tag>{rec.recipient.channel === 'old' ? '旧版' : '新版'}</Tag>
                      </div>
                      <div className={styles.resultRight}>
                        {deliveryStatusTag(rec)}
                        {rec.detail ? (
                          <span className={styles.resultDetail}>{rec.detail}</span>
                        ) : null}
                      </div>
                    </li>
                  );
                })}
              </ul>
            </section>
          </>
        ) : null}
      </div>
    </Drawer>
  );
}
