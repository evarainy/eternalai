import { useEffect, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { Alert, Button, Input, Modal, Select } from 'antd';
import {
  grantTraceL2,
  readTraceL2Detail,
  revokeTraceL2,
} from '../../api/adminTaskEvidence';
import type { L2DetailRecord, L2RetentionGrant } from '../../api/adminTaskEvidence';
import { Icon } from '../../shared/ui/Icon';
import {
  L2_DETAIL_STATUS_META,
  L2_DETAIL_STATUS_ORDER,
  describeTraceReviewError,
  formatReviewDateTime,
  parseReviewTokens,
  shortReviewId,
} from './traceReviewUtils';
import styles from './TraceReview.module.css';

interface TraceL2PanelProps {
  runId: string;
  defaultReviewer?: string | null;
  suggestedDetailIds?: readonly string[];
}

const TTL_OPTIONS = [
  { value: 15, label: '15 分钟后过期' },
  { value: 30, label: '30 分钟后过期' },
  { value: 60, label: '1 小时后过期' },
  { value: 240, label: '4 小时后过期' },
];

export function TraceL2Panel({
  runId,
  defaultReviewer,
  suggestedDetailIds = [],
}: TraceL2PanelProps) {
  const [expanded, setExpanded] = useState(false);

  // 申请授权表单
  const [grantRunId, setGrantRunId] = useState(runId);
  const [reviewersText, setReviewersText] = useState(defaultReviewer ?? '');
  const [ttlMinutes, setTtlMinutes] = useState<number>(30);
  const [grantValidationError, setGrantValidationError] = useState<string | null>(null);
  const [sessionGrants, setSessionGrants] = useState<L2RetentionGrant[]>([]);

  // 撤销授权确认弹窗
  const [revokeTargetGrantId, setRevokeTargetGrantId] = useState<string | null>(null);
  const [manualRevokeGrantId, setManualRevokeGrantId] = useState('');
  const [revokedNotice, setRevokedNotice] = useState<string | null>(null);

  // 读取明细表单
  const [readGrantId, setReadGrantId] = useState('');
  const [readDetailId, setReadDetailId] = useState('');
  const [readValidationError, setReadValidationError] = useState<string | null>(null);
  const [detailResult, setDetailResult] = useState<L2DetailRecord | null>(null);

  useEffect(() => {
    if (runId.trim()) {
      setGrantRunId(runId.trim());
    }
  }, [runId]);

  useEffect(() => {
    if (defaultReviewer && !reviewersText.trim()) {
      setReviewersText(defaultReviewer);
    }
  }, [defaultReviewer, reviewersText]);

  const grantMutation = useMutation({
    mutationFn: grantTraceL2,
    onSuccess: (created) => {
      setGrantValidationError(null);
      setSessionGrants((current) => [created, ...current]);
      setReadGrantId(created.grant_id);
      setRevokedNotice(null);
    },
  });

  const revokeMutation = useMutation({
    mutationFn: revokeTraceL2,
    onSuccess: (_, grantId) => {
      setRevokeTargetGrantId(null);
      setSessionGrants((current) =>
        current.map((item) =>
          item.grant_id === grantId
            ? { ...item, revoked_at: new Date().toISOString() }
            : item,
        ),
      );
      setRevokedNotice(`授权 ${shortReviewId(grantId, 12)} 已撤销（204 No Content）。`);
      if (readGrantId.trim() === grantId) {
        setDetailResult(null);
      }
    },
    onError: () => {
      setRevokeTargetGrantId(null);
    },
  });

  const readMutation = useMutation({
    mutationFn: ({ grantId, detailId }: { grantId: string; detailId: string }) =>
      readTraceL2Detail(grantId, detailId),
    onSuccess: (record) => {
      setReadValidationError(null);
      setDetailResult(record);
    },
    onError: () => {
      setDetailResult(null);
    },
  });

  const handleGrantSubmit = () => {
    const targetRun = grantRunId.trim();
    const reviewers = parseReviewTokens(reviewersText);
    if (!targetRun) {
      setGrantValidationError('请填写目标运行编号（run_id）。');
      return;
    }
    if (reviewers.length === 0) {
      setGrantValidationError('请至少填写一位授权复查人账号标识（authorized_reviewers）。');
      return;
    }
    setGrantValidationError(null);
    const expiresAt = new Date(Date.now() + ttlMinutes * 60_000).toISOString();
    grantMutation.mutate({
      run_id: targetRun,
      authorized_reviewers: reviewers,
      expires_at: expiresAt,
    });
  };

  const handleReadSubmit = () => {
    const grantId = readGrantId.trim();
    const detailId = readDetailId.trim();
    if (!grantId || !detailId) {
      setReadValidationError('请同时填写授权编号（grant_id）与明细编号（detail_id）。');
      return;
    }
    setReadValidationError(null);
    readMutation.mutate({ grantId, detailId });
  };

  const grantErrorInfo = grantMutation.error
    ? describeTraceReviewError(grantMutation.error, 'l2')
    : null;
  const revokeErrorInfo = revokeMutation.error
    ? describeTraceReviewError(revokeMutation.error, 'l2')
    : null;
  const readErrorInfo = readMutation.error
    ? describeTraceReviewError(readMutation.error, 'l2')
    : null;

  const detailStatusMeta = detailResult ? L2_DETAIL_STATUS_META[detailResult.status] : null;
  const canRenderPayload = Boolean(
    detailResult && detailStatusMeta?.allowPayload && detailResult.payload !== null,
  );

  return (
    <section aria-label="受控 L2 明细查看" className={styles.subCard}>
      <div className={styles.traceEventHead}>
        <div className={styles.sectionTitleGroup}>
          <Icon name="lock" size={16} />
          <h4 className={styles.sectionTitle}>受控 L2 明细查看</h4>
          <span className={styles.statusBadge} data-tone="warn">
            <span aria-hidden="true" className={styles.statusDot} />
            默认关闭 · 需专项授权
          </span>
        </div>
        <Button onClick={() => setExpanded((open) => !open)} size="small">
          {expanded ? '收起 L2 面板' : '展开受控 L2 面板'}
        </Button>
      </div>

      <p className={styles.mutedText} style={{ margin: 0 }}>
        L2 明细留存默认关闭；仅当服务端启用独立加密留存且当前账号具备专项授权时，才可申请限时只读授权并按 detail_id 读取脱敏投影。无权、过期或未留存状态下绝不渲染未授权原文。
      </p>

      {expanded ? (
        <div className={styles.l2Grid}>
          {/* 7 态徽标图例 */}
          <div className={styles.l2StatusLegend} aria-label="L2 明细七态说明">
            {L2_DETAIL_STATUS_ORDER.map((status) => (
              <span
                className={styles.statusBadge}
                data-tone={L2_DETAIL_STATUS_META[status].tone}
                key={status}
                title={L2_DETAIL_STATUS_META[status].hint}
              >
                <span aria-hidden="true" className={styles.statusDot} />
                {L2_DETAIL_STATUS_META[status].label}
              </span>
            ))}
          </div>

          {/* 1. 申请限时只读授权 */}
          <div className={styles.l2SubPanel}>
            <h5 className={styles.l2SubTitle}>1. 申请限时只读授权（Grant）</h5>
            <div className={styles.filterRow}>
              <div className={styles.fieldGroup}>
                <label className={styles.fieldLabel} htmlFor="l2-grant-run-id">
                  目标运行编号 (run_id)
                </label>
                <Input
                  id="l2-grant-run-id"
                  onChange={(event) => setGrantRunId(event.target.value)}
                  placeholder="输入 run_id（root trace_id）"
                  value={grantRunId}
                />
              </div>
              <div className={styles.fieldGroup}>
                <label className={styles.fieldLabel} htmlFor="l2-grant-reviewers">
                  授权复查人 (authorized_reviewers，逗号分隔)
                </label>
                <Input
                  id="l2-grant-reviewers"
                  onChange={(event) => setReviewersText(event.target.value)}
                  placeholder="输入允许读取明细的 ai_user_id"
                  value={reviewersText}
                />
              </div>
              <div className={styles.fieldGroup} style={{ flex: '0 1 12rem' }}>
                <label className={styles.fieldLabel} htmlFor="l2-grant-ttl">
                  授权有效期
                </label>
                <Select<number>
                  aria-label="L2 授权有效期"
                  id="l2-grant-ttl"
                  onChange={setTtlMinutes}
                  options={TTL_OPTIONS}
                  value={ttlMinutes}
                />
              </div>
              <Button
                loading={grantMutation.isPending}
                onClick={handleGrantSubmit}
                type="primary"
              >
                申请限时授权
              </Button>
            </div>

            {grantValidationError ? (
              <Alert showIcon title={grantValidationError} type="warning" />
            ) : null}

            {grantErrorInfo ? (
              <Alert
                description={
                  <div className={styles.errorBox}>
                    <span>{grantErrorInfo.summary}</span>
                    <code className={styles.errorCodeLine}>{grantErrorInfo.raw}</code>
                  </div>
                }
                showIcon
                title="L2 授权申请未通过"
                type="warning"
              />
            ) : null}

            {/* 本次会话已签发授权 + 手动撤销 */}
            {sessionGrants.length > 0 ? (
              <div className={styles.stack} style={{ gap: '0.45rem' }}>
                <span className={styles.fieldLabel}>本会话签发授权：</span>
                {sessionGrants.map((grant) => (
                  <div className={styles.grantItem} key={grant.grant_id}>
                    <div className={styles.inlineGroup}>
                      <span className={styles.codeChip}>{grant.grant_id}</span>
                      <span className={styles.mutedText}>
                        过期：{formatReviewDateTime(grant.expires_at)}
                      </span>
                      {grant.revoked_at ? (
                        <span className={styles.statusBadge} data-tone="mute">
                          已撤销
                        </span>
                      ) : (
                        <span className={styles.statusBadge} data-tone="ok">
                          生效中
                        </span>
                      )}
                    </div>
                    <div className={styles.inlineGroup}>
                      <Button
                        onClick={() => setReadGrantId(grant.grant_id)}
                        size="small"
                      >
                        用于查看
                      </Button>
                      {!grant.revoked_at ? (
                        <Button
                          danger
                          loading={
                            revokeMutation.isPending &&
                            revokeMutation.variables === grant.grant_id
                          }
                          onClick={() => setRevokeTargetGrantId(grant.grant_id)}
                          size="small"
                        >
                          撤销授权
                        </Button>
                      ) : null}
                    </div>
                  </div>
                ))}
              </div>
            ) : null}

            <div className={styles.filterRow}>
              <div className={styles.fieldGroup}>
                <label className={styles.fieldLabel} htmlFor="l2-manual-revoke">
                  按授权编号撤销（可选）
                </label>
                <Input
                  id="l2-manual-revoke"
                  onChange={(event) => setManualRevokeGrantId(event.target.value)}
                  placeholder="输入已签发的 grant_id 执行撤销"
                  value={manualRevokeGrantId}
                />
              </div>
              <Button
                danger
                disabled={!manualRevokeGrantId.trim()}
                loading={revokeMutation.isPending}
                onClick={() => setRevokeTargetGrantId(manualRevokeGrantId.trim())}
              >
                撤销指定授权
              </Button>
            </div>

            {revokedNotice ? <Alert showIcon title={revokedNotice} type="success" /> : null}
            {revokeErrorInfo ? (
              <Alert
                description={
                  <div className={styles.errorBox}>
                    <span>{revokeErrorInfo.summary}</span>
                    <code className={styles.errorCodeLine}>{revokeErrorInfo.raw}</code>
                  </div>
                }
                showIcon
                title="撤销授权失败"
                type="warning"
              />
            ) : null}
          </div>

          {/* 2. 按 detail_id 查看受控投影 */}
          <div className={styles.l2SubPanel}>
            <h5 className={styles.l2SubTitle}>2. 读取受控明细投影（Read Detail）</h5>

            {suggestedDetailIds.length > 0 ? (
              <div className={styles.inlineGroup}>
                <span className={styles.mutedText}>从当前 Trace 发现的 detail_id：</span>
                {suggestedDetailIds.map((candidate) => (
                  <button
                    className={styles.codeChipBtn}
                    data-active={readDetailId === candidate ? 'true' : 'false'}
                    key={candidate}
                    onClick={() => setReadDetailId(candidate)}
                    type="button"
                  >
                    {shortReviewId(candidate, 18)}
                  </button>
                ))}
              </div>
            ) : null}

            <div className={styles.filterRow}>
              <div className={styles.fieldGroup}>
                <label className={styles.fieldLabel} htmlFor="l2-read-grant-id">
                  授权编号 (grant_id)
                </label>
                <Input
                  id="l2-read-grant-id"
                  onChange={(event) => setReadGrantId(event.target.value)}
                  placeholder="输入有效 grant_id"
                  value={readGrantId}
                />
              </div>
              <div className={styles.fieldGroup}>
                <label className={styles.fieldLabel} htmlFor="l2-read-detail-id">
                  明细编号 (detail_id)
                </label>
                <Input
                  id="l2-read-detail-id"
                  onChange={(event) => setReadDetailId(event.target.value)}
                  placeholder="输入 detail_id"
                  value={readDetailId}
                />
              </div>
              <Button
                loading={readMutation.isPending}
                onClick={handleReadSubmit}
                type="primary"
              >
                读取受控明细
              </Button>
            </div>

            {readValidationError ? (
              <Alert showIcon title={readValidationError} type="warning" />
            ) : null}

            {readErrorInfo ? (
              <Alert
                description={
                  <div className={styles.errorBox}>
                    <span>{readErrorInfo.summary}</span>
                    <code className={styles.errorCodeLine}>{readErrorInfo.raw}</code>
                  </div>
                }
                showIcon
                title="无法读取受控 L2 明细"
                type="warning"
              />
            ) : null}

            {detailResult && detailStatusMeta ? (
              <div className={styles.subCard} style={{ background: 'var(--paper)' }}>
                <div className={styles.traceEventHead}>
                  <div className={styles.inlineGroup}>
                    <span className={styles.statusBadge} data-tone={detailStatusMeta.tone}>
                      <span aria-hidden="true" className={styles.statusDot} />
                      {detailStatusMeta.label}
                    </span>
                    <span className={styles.codeChip}>{detailResult.detail_id}</span>
                  </div>
                </div>
                <p className={styles.mutedText} style={{ margin: 0 }}>
                  {detailStatusMeta.hint}
                </p>
                {canRenderPayload ? (
                  <pre className={styles.jsonPre}>
                    {JSON.stringify(detailResult.payload, null, 2)}
                  </pre>
                ) : (
                  <div className={styles.emptyInline}>
                    当前明细状态为 {detailResult.status}，未返回可展示投影内容。
                  </div>
                )}
              </div>
            ) : null}
          </div>
        </div>
      ) : null}

      <Modal
        cancelText="取消"
        confirmLoading={revokeMutation.isPending}
        destroyOnHidden
        okButtonProps={{ danger: true }}
        okText="确认撤销授权"
        onCancel={() => setRevokeTargetGrantId(null)}
        onOk={() => {
          if (revokeTargetGrantId) {
            revokeMutation.mutate(revokeTargetGrantId);
          }
        }}
        open={revokeTargetGrantId !== null}
        title="确认立即撤销该 L2 临时授权？"
      >
        <p style={{ margin: 0 }}>
          撤销后授权编号 <span className={styles.codeChip}>{revokeTargetGrantId}</span> 将立即失效，任何复查人均无法继续通过此授权读取 L2 明细。
        </p>
      </Modal>
    </section>
  );
}
