import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Drawer, Input, Progress, Space, Tag } from 'antd';
import { useIdentityPending } from '../../../app/identity';
import { Icon } from '../../../shared/ui/Icon';
import { pendingImBroadcast } from '../../../stores/imBroadcastHandoff';
import { useDraftSession } from '../../../stores/sessionDraftStore';
import { searchOld, useEMobile } from '../emobile/store';
import type { OldTarget } from '../emobile/store';
import { useImStore } from '../zulip/imStore';
import { Avatar } from './Avatar';
import {
  BroadcastStopError,
  MAX_BROADCAST_RECIPIENTS,
  buildBroadcastCandidates,
  executeBroadcastPlan,
  filterBroadcastCandidates,
  runBroadcastPreflight,
} from './broadcastEngine';
import type {
  BroadcastCandidate,
  BroadcastDraftArtifact,
  BroadcastExecutionProgress,
  ExecutionGateHooks,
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
let localFileCounter = 0;

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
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
  const imState = useImStore();
  const oldState = useEMobile();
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
  const [text, setText] = useState(initialHandoff.text);
  const [artifacts, setArtifacts] = useState<BroadcastDraftArtifact[]>(initialHandoff.artifacts);
  const [localFiles, setLocalFiles] = useState<LocalFileEntry[]>([]);
  const [query, setQuery] = useState('');
  const [remoteOldHits, setRemoteOldHits] = useState<{ generation: string; items: OldTarget[] } | null>(null);
  const [selectedMap, setSelectedMap] = useState<Record<string, BroadcastCandidate>>({});

  const [preflightLoading, setPreflightLoading] = useState(false);
  const [preflight, setPreflight] = useState<PreflightResult | null>(null);
  const [execution, setExecution] = useState<BroadcastExecutionProgress | null>(null);
  const [resumeIds, setResumeIds] = useState<Record<string, boolean>>({});

  const fileInputRef = useRef<HTMLInputElement>(null);
  const preflightAbortRef = useRef<AbortController | null>(null);
  const runAbortRef = useRef<AbortController | null>(null);
  const runTokenRef = useRef(0);

  // 通过现有公开的 useIdentityPending() 驱动门禁等待，不引入全局框架或私有导入。
  const identityPendingRef = useRef(identityPending);
  const identityWaitersRef = useRef<Set<() => void>>(new Set());
  useEffect(() => {
    identityPendingRef.current = identityPending;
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
    const onPageHide = () => abortActiveTasks();
    window.addEventListener('pagehide', onPageHide);
    return () => {
      window.removeEventListener('pagehide', onPageHide);
      abortActiveTasks();
    };
  }, [abortActiveTasks]);

  // 搜索旧端联系人（防抖）
  useEffect(() => {
    const trimmed = query.trim();
    const generation = oldState.status.generation;
    if (!trimmed || oldState.status.phase !== 'ready' || !generation) {
      setRemoteOldHits(null);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void searchOld(trimmed, controller.signal).then((items) => {
        if (!controller.signal.aborted) setRemoteOldHits({ generation, items });
      }, () => undefined);
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [query, oldState.status.phase, oldState.status.generation]);

  const extraOldTargets = useMemo(() => (
    oldState.status.phase === 'ready' && remoteOldHits?.generation === oldState.status.generation
      ? remoteOldHits.items
      : []
  ), [oldState.status.phase, oldState.status.generation, remoteOldHits]);

  const pool = useMemo(
    () => buildBroadcastCandidates(imState, oldState, extraOldTargets, ownAgents.bots),
    [imState, oldState, extraOldTargets, ownAgents.bots],
  );

  const visibleCandidates = useMemo(
    () => filterBroadcastCandidates(pool.selectable, query, imState),
    [pool.selectable, query, imState],
  );

  // 保持已选联系人的展示信息与最新 pool 同步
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

  const invalidatePreflight = () => {
    preflightAbortRef.current?.abort();
    preflightAbortRef.current = null;
    setPreflightLoading(false);
    setPreflight(null);
  };

  const toggleCandidate = (candidate: BroadcastCandidate) => {
    invalidatePreflight();
    setSelectedMap((current) => {
      if (current[candidate.id]) {
        const next = { ...current };
        delete next[candidate.id];
        return next;
      }
      if (Object.keys(current).length >= MAX_BROADCAST_RECIPIENTS) return current;
      return { ...current, [candidate.id]: candidate };
    });
  };

  const removeSelected = (id: string) => {
    invalidatePreflight();
    setSelectedMap((current) => {
      if (!current[id]) return current;
      const next = { ...current };
      delete next[id];
      return next;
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
      );
      if (preflightAbortRef.current !== controller || controller.signal.aborted) return;
      setPreflight(result);
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return;
      if (preflightAbortRef.current === controller) {
        setPreflight({
          recipients: [],
          readyRecipients: [],
          blockedRecipients: [],
          newCount: 0,
          oldCount: 0,
          payloadErrors: [],
          warnings: [],
          abortedReason: '预检核对失败，请重试。',
          plan: null,
        });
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
    waitIfIdentityPending(signal, onPauseChange) {
      const current = identityPendingRef.current;
      if (current === null) return Promise.resolve();
      if (current === 'switching') {
        return Promise.reject(new BroadcastStopError('identity_switching', '检测到另一标签页正在切换账号，已终止群发。'));
      }
      onPauseChange(true);
      return new Promise<void>((resolve, reject) => {
        const cleanup = () => {
          identityWaitersRef.current.delete(check);
          signal.removeEventListener('abort', onAbort);
          onPauseChange(false);
        };
        const onAbort = () => {
          cleanup();
          reject(new BroadcastStopError('cancelled', '已停止剩余发送。'));
        };
        const check = () => {
          const state = identityPendingRef.current;
          if (state === null) {
            cleanup();
            resolve();
          } else if (state === 'switching') {
            cleanup();
            reject(new BroadcastStopError('identity_switching', '检测到另一标签页正在切换账号，已终止群发。'));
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
          reject(new BroadcastStopError('cancelled', '已停止剩余发送。'));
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
    if (!preflight?.plan || identityPending !== null) return;
    const plan = preflight.plan;
    runAbortRef.current?.abort();
    const controller = new AbortController();
    runAbortRef.current = controller;
    const token = ++runTokenRef.current;
    setStep('execute');
    setResumeIds({});
    setExecution({
      phase: 'preparing_artifacts',
      statusText: '正在准备发送内容…',
      records: plan.recipients.map((recipient) => ({ recipient, status: 'pending' })),
      currentIndex: null,
    });
    void executeBroadcastPlan(plan, {
      signal: controller.signal,
      isRunAlive: () => runTokenRef.current === token,
      gates,
      onProgress: (progress) => {
        if (runTokenRef.current !== token) return;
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
    if (!execution || isRunning) return;
    const chosen: BroadcastCandidate[] = [];
    const nextMap: Record<string, BroadcastCandidate> = {};
    for (const rec of execution.records) {
      // sent 与 unconfirmed 永久锁定不可续发
      if (rec.status !== 'pending' && rec.status !== 'failed') continue;
      if (!resumeIds[rec.recipient.id]) continue;
      const candidate = candidateById.get(rec.recipient.id) ?? selectedMap[rec.recipient.id];
      if (!candidate) continue;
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
    let sent = 0;
    let failed = 0;
    let unconfirmed = 0;
    let pending = 0;
    let hasOldSent = false;
    for (const rec of execution.records) {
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
    const total = execution.records.length;
    const processed = sent + failed + unconfirmed;
    const percent = total > 0 ? Math.round((processed / total) * 100) : 0;
    const eligibleResumeCount = execution.records.filter(
      (rec) => (rec.status === 'pending' || rec.status === 'failed') && resumeIds[rec.recipient.id],
    ).length;
    const totalResumable = execution.records.filter(
      (rec) => rec.status === 'pending' || rec.status === 'failed',
    ).length;
    return { sent, failed, unconfirmed, pending, total, percent, hasOldSent, eligibleResumeCount, totalResumable };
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
              disabled={selectedCount === 0 || selectedCount > MAX_BROADCAST_RECIPIENTS || !hasPayload}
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
              setStep('compose');
            }}
          >
            {preflightLoading ? '取消核对' : '返回编辑'}
          </Button>
          <Space>
            {!preflightLoading ? (
              <Button onClick={() => void runPreflightFor(selectedList)}>重新核对</Button>
            ) : null}
            <Button
              disabled={preflightLoading || !preflight?.plan || identityPending !== null}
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
                disabled={executionStats.eligibleResumeCount === 0}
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

            <section className={styles.section} aria-label="发送内容">
              <div className={styles.sectionHead}>
                <h3 className={styles.sectionTitle}>发送内容</h3>
                <span className={styles.meta}>正文 {Array.from(text.trim()).length} 字</span>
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

              <ul aria-label="可选单聊联系人" className={styles.candidateList}>
                {visibleCandidates.length === 0 ? (
                  <li className={styles.candidateRow}>
                    <span className={styles.meta}>
                      {query.trim() ? '未找到匹配的单聊联系人。' : '当前没有可选的单聊联系人。'}
                    </span>
                  </li>
                ) : (
                  visibleCandidates.map((candidate) => {
                    const checked = Boolean(selectedMap[candidate.id]);
                    const disabled = !checked && selectedCount >= MAX_BROADCAST_RECIPIENTS;
                    const avatar = candidate.zulipUserId !== undefined
                      ? personAvatar(imState, candidate.zulipUserId)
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
                          </span>
                        </Checkbox>
                      </li>
                    );
                  })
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
                        title={`有 ${preflight.blockedRecipients.length} 位联系人当前无法确认发送通道，移除或解决后方可确认群发。`}
                        type="warning"
                      />
                    ) : null}

                    <section className={styles.section} aria-label="将发送的内容预览">
                      <h3 className={styles.sectionTitle}>发送内容预览</h3>
                      <div className={styles.previewBox}>
                        {text.trim() ? (
                          <p className={styles.previewText}>{text.trim()}</p>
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
