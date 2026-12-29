import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Drawer, Input, Progress, Space, Tag } from 'antd';
import { randomUuid } from '../../../shared/lib/randomUuid';
import { Icon } from '../../../shared/ui/Icon';
import { pendingImBroadcast, type PendingImBroadcast } from '../../../stores/imBroadcastHandoff';
import { useDraftSession } from '../../../stores/sessionDraftStore';
import { useImStore } from '../zulip/imStore';
import { Avatar } from './Avatar';
import {
  MAX_BROADCAST_RECIPIENTS,
  OLD_LOCK_GENERATION_CHANGED_REASON,
  isTargetLocked,
  normalizeZulipBroadcastText,
  zulipBroadcastLength,
} from './broadcastEngine';
import type {
  BroadcastCandidate,
  BroadcastDraftArtifact,
  RecipientDeliveryRecord,
} from './broadcastEngine';
import {
  CANDIDATE_PAGE_SIZE,
  formatBytes,
  useBroadcastController,
  type LiveBroadcastBatchScope,
} from './useBroadcastController';
import { oldAvatar, personAvatar } from './viewModel';
import styles from './BroadcastDrawer.module.css';

type Step = 'compose' | 'preflight' | 'execute';

export interface BroadcastDrawerProps {
  readonly open: boolean;
  readonly draftId: string | null;
  readonly inlineDraft?: PendingImBroadcast | null;
  readonly sessionBinding?: LiveBroadcastBatchScope | null;
  readonly onClose: () => void;
}

export function DeliveryStatusTag({ record }: { readonly record: RecipientDeliveryRecord }) {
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

function mapDraftArtifacts(draft: PendingImBroadcast): BroadcastDraftArtifact[] {
  return draft.artifacts.map((item) => ({
    artifactId: item.artifactId,
    filename: item.filename ?? `附件 (${item.artifactId.slice(0, 8)})`,
    ...(item.jobId !== undefined ? { jobId: item.jobId } : {}),
    selected: draft.defaultSelectedArtifacts,
  }));
}

export function BroadcastDrawer({
  open,
  draftId,
  inlineDraft = null,
  sessionBinding = null,
  onClose,
}: BroadcastDrawerProps) {
  const draftSession = useDraftSession();
  const draftSessionRef = useRef(draftSession);
  draftSessionRef.current = draftSession;

  const isInline = inlineDraft !== null;
  const isBlankEntry = !isInline && (draftId === null || draftId === '' || draftId === '1');

  const [batchId] = useState(() => (
    isInline ? inlineDraft.id : isBlankEntry ? randomUuid() : draftId!
  ));

  // Side-effect-free initial read for React 18 StrictMode safety; cleared in useEffect below.
  const [initialHandoff] = useState(() => {
    if (isInline) {
      return {
        matchedSessionSlot: false,
        expired: false,
        text: inlineDraft.text,
        artifacts: mapDraftArtifacts(inlineDraft),
        defaultSelected: inlineDraft.defaultSelectedArtifacts,
      };
    }
    if (isBlankEntry) {
      return {
        matchedSessionSlot: false,
        expired: false,
        text: '',
        artifacts: [] as BroadcastDraftArtifact[],
        defaultSelected: true,
      };
    }
    const incoming = pendingImBroadcast.read(draftSession);
    if (incoming !== null && incoming.id === draftId) {
      return {
        matchedSessionSlot: true,
        expired: false,
        text: incoming.text,
        artifacts: mapDraftArtifacts(incoming),
        defaultSelected: incoming.defaultSelectedArtifacts,
      };
    }
    return {
      matchedSessionSlot: false,
      expired: true,
      text: '',
      artifacts: [] as BroadcastDraftArtifact[],
      defaultSelected: false,
    };
  });

  useEffect(() => {
    if (initialHandoff.matchedSessionSlot) {
      pendingImBroadcast.clear(draftSession);
    }
  }, [draftSession, initialHandoff.matchedSessionSlot]);

  const [step, setStep] = useState<Step>('compose');
  const stepRef = useRef<Step>(step);
  stepRef.current = step;
  const fileInputRef = useRef<HTMLInputElement>(null);

  const ctrl = useBroadcastController({
    batchId,
    persistInRegistry: false,
    sessionBinding,
    onBatchInvalidated: onClose,
    initialText: initialHandoff.text,
    initialArtifacts: initialHandoff.artifacts,
    onBeforePageHide: isInline ? undefined : () => pendingImBroadcast.clear(draftSessionRef.current),
    shouldMarkSwitchingPreflight: () => stepRef.current === 'preflight',
  });

  const runPreflightStep = (targets: readonly BroadcastCandidate[]) => {
    setStep('preflight');
    void ctrl.runPreflightFor(targets);
  };

  const removeBlockedRecipients = () => {
    if (!ctrl.preflight || ctrl.preflight.blockedRecipients.length === 0) return;
    const blockedSet = new Set(ctrl.preflight.blockedRecipients.map((item) => item.id));
    const remaining: BroadcastCandidate[] = [];
    const nextMap: Record<string, BroadcastCandidate> = {};
    for (const candidate of ctrl.selectedList) {
      if (blockedSet.has(candidate.id)) continue;
      nextMap[candidate.id] = candidate;
      remaining.push(candidate);
    }
    ctrl.setSelectedMap(nextMap);
    if (remaining.length === 0) {
      setStep('compose');
      return;
    }
    runPreflightStep(remaining);
  };

  const startExecute = () => {
    if (ctrl.startExecute()) {
      setStep('execute');
    }
  };

  const startResumePreflight = () => {
    const { chosen, nextMap } = ctrl.collectResumableSelection();
    if (chosen.length === 0) return;
    ctrl.setSelectedMap(nextMap);
    ctrl.setExecution(null);
    runPreflightStep(chosen);
  };

  const handleClose = () => {
    if (ctrl.isRunning) return;
    ctrl.finalizeInFlightAndLock('unmount');
    onClose();
  };

  const footer = (
    <div className={styles.footer}>
      {step === 'compose' ? (
        <>
          <span className={styles.meta}>已选 {ctrl.selectedCount} / {MAX_BROADCAST_RECIPIENTS} 人</span>
          <Space>
            <Button onClick={handleClose}>取消</Button>
            <Button
              disabled={
                ctrl.oldLockGenerationChanged
                || ctrl.selectedCount === 0
                || ctrl.selectedCount > MAX_BROADCAST_RECIPIENTS
                || !ctrl.hasPayload
              }
              onClick={() => runPreflightStep(ctrl.selectedList)}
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
              ctrl.setSelectedMap((current) => {
                const next: Record<string, BroadcastCandidate> = {};
                for (const [id, candidate] of Object.entries(current)) {
                  if (!isTargetLocked(candidate, ctrl.lockedTargetsRef.current)) next[id] = candidate;
                }
                return next;
              });
              setStep('compose');
            }}
          >
            {ctrl.preflightLoading ? '取消核对' : '返回编辑'}
          </Button>
          <Space>
            {!ctrl.preflightLoading ? (
              <Button disabled={ctrl.oldLockGenerationChanged} onClick={() => runPreflightStep(ctrl.selectedList)}>
                重新核对
              </Button>
            ) : null}
            <Button
              disabled={
                ctrl.preflightLoading
                || ctrl.oldLockGenerationChanged
                || !ctrl.preflight?.plan
                || ctrl.identityPending !== null
              }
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
          {ctrl.isRunning ? (
            <Button danger onClick={ctrl.stopExecution} type="primary">
              停止剩余发送
            </Button>
          ) : (
            <Button onClick={handleClose}>完成关闭</Button>
          )}
          <Space>
            {!ctrl.isRunning && ctrl.executionStats && ctrl.executionStats.totalResumable > 0 ? (
              <Button
                disabled={ctrl.oldLockGenerationChanged || ctrl.executionStats.eligibleResumeCount === 0}
                onClick={startResumePreflight}
                type="primary"
              >
                续发已选未完成联系人（{ctrl.executionStats.eligibleResumeCount} 人）
              </Button>
            ) : null}
          </Space>
        </>
      ) : null}
    </div>
  );

  const imSnapshotForAvatar = useImStore.getState();
  const previewText = normalizeZulipBroadcastText(ctrl.text);

  return (
    <Drawer
      closable={!ctrl.isRunning}
      destroyOnHidden
      footer={footer}
      keyboard={!ctrl.isRunning}
      maskClosable={!ctrl.isRunning}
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

        {ctrl.oldLockGenerationChanged ? (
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
            {ctrl.hasLockedTargets ? (
              <Alert
                showIcon
                title="本批次中已发送或结果待确认的联系人已永久锁定，不可再次勾选；如需发起全新群发，请关闭后重新打开。"
                type="info"
              />
            ) : null}

            <section className={styles.section} aria-label="发送内容">
              <div className={styles.sectionHead}>
                <h3 className={styles.sectionTitle}>发送内容</h3>
                <span className={styles.meta}>正文 {zulipBroadcastLength(ctrl.text)} 字</span>
              </div>
              <Input.TextArea
                aria-label="群发文字内容"
                autoSize={{ minRows: 4, maxRows: 10 }}
                onChange={(event) => ctrl.setText(event.target.value)}
                placeholder="输入要群发给每位单聊联系人的文字（也可仅发附件）"
                value={ctrl.text}
              />

              {ctrl.artifacts.length > 0 ? (
                <>
                  <div className={styles.sectionHead}>
                    <span className={styles.meta}>
                      已带入的 Chat 附件（已勾选 {ctrl.selectedArtifactCount} / {ctrl.artifacts.length}）
                    </span>
                    {!initialHandoff.defaultSelected && ctrl.artifacts.length > 1 ? (
                      <span className={styles.meta}>多附件默认未勾选，未勾选文件不会被读取</span>
                    ) : null}
                  </div>
                  <ul aria-label="已带入的附件" className={styles.fileList}>
                    {ctrl.artifacts.map((item) => (
                      <li className={styles.fileRow} key={item.artifactId}>
                        <Checkbox
                          checked={item.selected}
                          onChange={(event) => ctrl.toggleArtifact(item.artifactId, event.target.checked)}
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
                <span className={styles.meta}>本地文件（{ctrl.localFiles.length} 个）</span>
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
                    ctrl.addLocalFiles(event.target.files);
                    event.target.value = '';
                  }}
                  ref={fileInputRef}
                  type="file"
                />
              </div>
              {ctrl.localFiles.length > 0 ? (
                <ul aria-label="本地文件列表" className={styles.fileList}>
                  {ctrl.localFiles.map((entry) => (
                    <li className={styles.fileRow} key={entry.uid}>
                      <span className={styles.fileInfo}>
                        <span className={styles.fileName} title={entry.file.name}>{entry.file.name}</span>
                        <span className={styles.fileSize}>{formatBytes(entry.file.size)}</span>
                      </span>
                      <Button
                        aria-label={`移除 ${entry.file.name}`}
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
            </section>

            <section className={styles.section} aria-label="选择单聊联系人">
              <div className={styles.sectionHead}>
                <h3 className={styles.sectionTitle}>选择单聊联系人</h3>
                <Space size={8}>
                  <span className={styles.meta}>
                    已选 {ctrl.selectedCount} / {MAX_BROADCAST_RECIPIENTS} 人
                  </span>
                  {ctrl.selectedCount > 0 ? (
                    <Button onClick={ctrl.clearSelected} size="small" type="link">
                      清空已选
                    </Button>
                  ) : null}
                </Space>
              </div>

              {ctrl.selectedCount >= MAX_BROADCAST_RECIPIENTS ? (
                <Alert
                  showIcon
                  title={`已达到单次群发上限（${MAX_BROADCAST_RECIPIENTS} 人），如需替换请先取消部分已选联系人。`}
                  type="warning"
                />
              ) : null}

              {ctrl.selectedCount > 0 ? (
                <div aria-label="已选联系人" className={styles.selectedChips}>
                  {ctrl.selectedList.map((candidate) => (
                    <Tag
                      closable
                      key={candidate.id}
                      onClose={(event) => {
                        event.preventDefault();
                        ctrl.removeSelected(candidate.id);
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
                onChange={(event) => ctrl.setQuery(event.target.value)}
                placeholder="输入姓名、部门或职务查找联系人"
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
                      const checked = !locked && Boolean(ctrl.selectedMap[candidate.id]);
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
                            onChange={() => ctrl.toggleCandidate(candidate)}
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
                    {ctrl.visibleCandidates.length > ctrl.visibleLimit ? (
                      <li className={styles.loadMoreRow}>
                        <Button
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
            </section>
          </>
        ) : null}

        {step === 'preflight' ? (
          <>
            {ctrl.preflightLoading ? (
              <section className={styles.section} role="status">
                <p className={styles.sectionTitle}>正在逐人核对可用 IM 通道与附件限制…</p>
                <p className={styles.meta}>不会发送任何消息，可随时点击下方「取消核对」返回编辑。</p>
              </section>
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
                          <Button onClick={removeBlockedRecipients} size="small">
                            一键移除不可发项
                          </Button>
                        }
                        showIcon
                        title={`有 ${ctrl.preflight.blockedRecipients.length} 位联系人当前无法确认发送通道或已锁定，移除或解决后方可确认群发。`}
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
                        {ctrl.totalAttachments > 0 ? (
                          <p className={styles.previewFiles}>
                            附件（{ctrl.totalAttachments} 个）：
                            {[
                              ...ctrl.artifacts.filter((a) => a.selected).map((a) => a.filename),
                              ...ctrl.localFiles.map((entry) => entry.file.name),
                            ].join('、')}
                          </p>
                        ) : null}
                      </div>
                    </section>

                    <section className={styles.section} aria-label="收件人通道核对清单">
                      <div className={styles.sectionHead}>
                        <h3 className={styles.sectionTitle}>收件人通道核对清单</h3>
                        <span className={styles.meta}>共 {ctrl.preflight.recipients.length} 人</span>
                      </div>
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
                    </section>
                  </>
                )}
              </>
            ) : null}
          </>
        ) : null}

        {step === 'execute' && ctrl.execution && ctrl.executionStats ? (
          <>
            <section className={styles.section} aria-label="群发执行进度">
              <div className={styles.sectionHead}>
                <h3 className={styles.sectionTitle} role="status">{ctrl.execution.statusText}</h3>
                <span className={styles.meta}>
                  {ctrl.executionStats.sent + ctrl.executionStats.failed + ctrl.executionStats.unconfirmed} / {ctrl.executionStats.total}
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
            </section>

            <section className={styles.section} aria-label="逐人发送结果">
              <div className={styles.sectionHead}>
                <h3 className={styles.sectionTitle}>逐人结果</h3>
                {!ctrl.isRunning && ctrl.executionStats.totalResumable > 0 ? (
                  <span className={styles.meta}>
                    仅「未发送」与零提交「失败」可勾选续发；已发送与待确认已永久锁定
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
                            checked={Boolean(ctrl.resumeIds[rec.recipient.id])}
                            onChange={(event) => {
                              const checked = event.target.checked;
                              ctrl.setResumeIds((current) => ({
                                ...current,
                                [rec.recipient.id]: checked,
                              }));
                            }}
                          />
                        ) : null}
                        <span className={styles.candidateText}>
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
            </section>
          </>
        ) : null}
      </div>
    </Drawer>
  );
}
