/** Background job card (OA pending report or sheet fill): polls the caller's own job, offers
 * cancel and the download link. */

import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Flex, Space, Tag, Typography } from 'antd';
import { Link, useNavigate } from 'react-router-dom';
import { ApiError } from '../../api/mutator';
import { prepareDeliveryHref } from '../../api/delivery';
import {
  parseSheetFillResult,
  sheetFillResultErrorMessage,
} from '../../contracts/sheetFillResult';
import type { BackgroundJobResponse } from '../../generated/background-jobs/background-jobs.schemas';
import { randomUuid } from '../../shared/lib/randomUuid';
import {
  imBroadcastHref,
  pendingImBroadcast,
  type PendingImBroadcast,
} from '../../stores/imBroadcastHandoff';
import { NEW_DISPATCH_HREF, pendingDispatchMessage } from '../../stores/messageDispatchHandoff';
import { useDraftSession } from '../../stores/sessionDraftStore';
import { cancelJob, isActive, readJob } from './selfCheckApi';
import {
  CHAT_DATASET_EXPORT_KIND,
  REPORT_KIND,
  USER_SKILL_REPORT_KIND,
  isReportJobId,
  reportDownloadUrl,
  reportFailureText,
  reportResult,
} from './reportJob';
import {
  SHEET_FILL_KIND,
  sheetFillFailureText,
  sheetFillResult,
  sheetFillResultText,
} from './sheetFill';

const { Text, Title } = Typography;

function userSkillExportFailureText(code: string | null): string {
  switch (code) {
    case 'user_skill_changed':
      return '功能已更新或已暂停，请重新查询后再导出。';
    case 'user_skill_unavailable':
      return '没有找到这个功能。';
    case 'user_skill_run_failed':
      return '导出时重新查询没有成功，请稍后再试。';
    case 'zhzx_credential_invalid':
      return '指挥中心凭据已失效，请重新绑定后再试。';
    case 'credential_invalid':
      return '业务系统凭据已失效，请重新绑定后再试。';
    case 'needs_binding_scope':
      return '请核对本次查询范围、条件或业务绑定范围后再试。';
    default:
      return reportFailureText(code);
  }
}
const ACTIVE_POLL_MS = 2_000;
const RETRY_POLL_MS = 5_000;

const STATUS: Record<BackgroundJobResponse['status'], { label: string; color: string }> = {
  accepted: { label: '排队中', color: 'blue' },
  running: { label: '生成中', color: 'blue' },
  cancel_requested: { label: '正在取消', color: 'default' },
  succeeded: { label: '已生成', color: 'green' },
  failed: { label: '未能生成', color: 'red' },
  cancelled: { label: '已取消', color: 'default' },
};
const SHEET_RUN_PYTHON_KIND = 'sheet.run_python';
const SHEET_FILL_TABLE_KIND = 'sheet.fill_table';

function sheetWorkbenchJobResult(
  job: BackgroundJobResponse,
): { artifactId: string; text: string; filename?: string } | null {
  const summary = job.result_summary;
  if (
    job.status !== 'succeeded'
    || job.result_code !== 'ok'
    || summary === null
    || typeof summary !== 'object'
  ) {
    return null;
  }
  const values = summary as Record<string, unknown>;
  const parsed = parseSheetFillResult(values.sheet_fill_result);
  const artifactId = parsed?.artifactId
    ?? (isReportJobId(values.artifact_id) ? values.artifact_id : null);
  if (artifactId === null || values.verified === false) return null;
  const filename = parsed?.filename
    ?? (typeof values.filename === 'string' && values.filename.trim().length > 0
      ? values.filename.trim()
      : null);
  const cellsChanged = typeof values.cells_changed === 'number'
    && Number.isSafeInteger(values.cells_changed) && values.cells_changed >= 0
    ? values.cells_changed
    : parsed?.summary?.cellsChanged ?? null;
  const parts = [filename !== null ? `已生成「${filename}」` : '表格副本已生成'];
  if (cellsChanged !== null) parts.push(`变更 ${cellsChanged} 格`);
  return {
    artifactId,
    text: `${parts.join('，')}。`,
    ...(filename !== null ? { filename } : {}),
  };
}

const KINDS = new Set([
  REPORT_KIND,
  SHEET_FILL_KIND,
  SHEET_RUN_PYTHON_KIND,
  SHEET_FILL_TABLE_KIND,
  USER_SKILL_REPORT_KIND,
  CHAT_DATASET_EXPORT_KIND,
]);

interface KindView {
  title: string;
  activeText: string;
  cancelText: string;
  resultUnavailableText: string;
  result: (job: BackgroundJobResponse) => { artifactId: string; text: string; filename?: string } | null;
  failureText: (code: string | null) => string;
}

const SHEET_WORKBENCH_KIND_VIEW: KindView = {
  title: '表格填写',
  activeText: '正在后台处理表格，可以离开此页面。',
  cancelText: '取消填写',
  resultUnavailableText: '填表结果暂不可用，请重新填表',
  result: sheetWorkbenchJobResult,
  failureText: (code) => sheetFillResultErrorMessage(code),
};

const KIND_VIEWS: Record<string, KindView> = {
  [REPORT_KIND]: {
    title: 'OA 待办报表',
    activeText: '正在后台读取本人 OA 待办并生成文件，可以离开此页面。',
    cancelText: '取消生成',
    resultUnavailableText: '报表结果暂不可用，请重新导出',
    result: (job) => {
      const result = reportResult(job);
      return result === null ? null
        : { artifactId: result.artifactId, text: `已生成 ${result.rowCount} 条待办。` };
    },
    failureText: reportFailureText,
  },
  [USER_SKILL_REPORT_KIND]: {
    title: '功能导出',
    activeText: '正在后台按功能重新查询并生成文件，可以离开此页面。',
    cancelText: '取消导出',
    resultUnavailableText: '导出结果暂不可用，请重新导出',
    result: (job) => {
      const result = reportResult(job);
      return result === null ? null
        : { artifactId: result.artifactId, text: `已导出 ${result.rowCount} 行。` };
    },
    failureText: userSkillExportFailureText,
  },
  [CHAT_DATASET_EXPORT_KIND]: {
    title: '查询结果导出表',
    activeText: '正在后台根据本次查询结果生成 Excel 表格，可以离开此页面。',
    cancelText: '取消导出',
    resultUnavailableText: '表格结果暂不可用，请重新导出',
    result: (job) => {
      const result = reportResult(job);
      return result === null ? null
        : { artifactId: result.artifactId, text: `已生成 ${result.rowCount} 行数据。` };
    },
    failureText: reportFailureText,
  },
  [SHEET_FILL_KIND]: {
    title: '表格填写',
    activeText: '正在后台填写表格，可以离开此页面。',
    cancelText: '取消填写',
    resultUnavailableText: '填表结果暂不可用，请重新填表',
    result: (job) => {
      const result = sheetFillResult(job);
      return result === null ? null
        : { artifactId: result.artifactId, text: sheetFillResultText(result) };
    },
    failureText: sheetFillFailureText,
  },
  [SHEET_RUN_PYTHON_KIND]: SHEET_WORKBENCH_KIND_VIEW,
  [SHEET_FILL_TABLE_KIND]: SHEET_WORKBENCH_KIND_VIEW,
};

interface ReportJobCardProps {
  jobId: string;
  /** Removes a finished card from this tab's recovery list. */
  onDismiss?: () => void;
  /** Reports whether the job is currently active or already in a terminal/missing state. */
  onStatusChange?: (jobId: string, terminal: boolean) => void;
  /** History view: shows status and Excel download only; hides cancel, dismiss and handoff actions. */
  readOnly?: boolean;
  /** Explicitly enables IM broadcast handoff when the enclosing turn is non-temporary and non-readOnly. */
  allowBroadcast?: boolean;
  /** Opens IM broadcast inline (e.g. from /chat without leaving the page). */
  onOpenBroadcast?: (payload: Omit<PendingImBroadcast, 'id'>) => void;
}

export function ReportJobCard({
  jobId,
  onDismiss,
  onStatusChange,
  readOnly = false,
  allowBroadcast = false,
  onOpenBroadcast,
}: ReportJobCardProps) {
  const navigate = useNavigate();
  const draftSession = useDraftSession();
  const activeJobIdRef = useRef<string | null>(jobId);
  activeJobIdRef.current = jobId;
  const terminalRef = useRef(false);
  const [job, setJob] = useState<BackgroundJobResponse | null>(null);
  const [readState, setReadState] = useState<'ok' | 'missing' | 'retrying'>('ok');
  const [cancelling, setCancelling] = useState(false);
  const [cancelFailed, setCancelFailed] = useState(false);

  useEffect(() => () => {
    activeJobIdRef.current = null;
  }, []);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    terminalRef.current = false;
    const poll = async () => {
      try {
        const next = await readJob(jobId);
        if (stopped) return;
        if (next.job_id !== jobId || !KINDS.has(next.kind)) {
          terminalRef.current = true;
          setReadState('missing');
          onStatusChange?.(jobId, true);
          return;
        }
        const active = isActive(next);
        if (active && terminalRef.current) return;
        if (!active) terminalRef.current = true;
        setJob(next);
        setReadState('ok');
        onStatusChange?.(jobId, !active);
        if (active) timer = window.setTimeout(() => void poll(), ACTIVE_POLL_MS);
      } catch (error) {
        if (stopped) return;
        if (error instanceof ApiError && error.status === 404) {
          terminalRef.current = true;
          setReadState('missing');
          onStatusChange?.(jobId, true);
          return;
        }
        setReadState('retrying');
        timer = window.setTimeout(() => void poll(), RETRY_POLL_MS);
      }
    };
    void poll();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [jobId, onStatusChange]);

  const cancel = async () => {
    setCancelling(true);
    setCancelFailed(false);
    try {
      const next = await cancelJob(jobId);
      if (activeJobIdRef.current !== jobId) return;
      if (next.job_id === jobId) {
        const active = isActive(next);
        if (active && terminalRef.current) return;
        if (!active) terminalRef.current = true;
        setJob(next);
        onStatusChange?.(jobId, !active);
      }
    } catch {
      if (activeJobIdRef.current === jobId) setCancelFailed(true);
    } finally {
      if (activeJobIdRef.current === jobId) setCancelling(false);
    }
  };

  const currentJob = job !== null && job.job_id === jobId ? job : null;
  const view = currentJob === null ? null : KIND_VIEWS[currentJob.kind] ?? null;

  if (readState === 'missing') {
    return (
      <Alert type="warning" showIcon title="没有找到这项后台任务"
        action={!readOnly && onDismiss ? <Button size="small" onClick={onDismiss}>移除</Button> : undefined} />
    );
  }

  const active = currentJob !== null && isActive(currentJob);
  const result = currentJob === null || view === null ? null : view.result(currentJob);
  const status = currentJob === null ? null : STATUS[currentJob.status];
  const title = view?.title ?? '后台任务';
  const toDispatch = () => {
    if (result === null || draftSession === null) return;
    const messageDraftId = randomUuid();
    if (!pendingDispatchMessage.save(draftSession, {
      id: messageDraftId,
      text: `${title}：${result.text}`,
      artifactId: result.artifactId,
    })) return;
    console.info('[work-dispatch]', { stage: 'message_draft_prepared', source: 'report_job' });
    navigate(NEW_DISPATCH_HREF, { state: { messageDraftId } });
  };
  const toBroadcast = () => {
    if (result === null) return;
    const payload: Omit<PendingImBroadcast, 'id'> = {
      text: `${title}：${result.text}`,
      artifacts: [{
        artifactId: result.artifactId,
        ...(result.filename !== undefined ? { filename: result.filename } : {}),
        jobId,
      }],
      defaultSelectedArtifacts: true,
    };
    if (onOpenBroadcast !== undefined) {
      onOpenBroadcast(payload);
      return;
    }
    if (draftSession === null) return;
    const broadcastDraftId = randomUuid();
    if (!pendingImBroadcast.save(draftSession, { id: broadcastDraftId, ...payload })) return;
    navigate(imBroadcastHref(broadcastDraftId));
  };

  return (
    <Card aria-label={title} size="small">
      <Flex align="center" justify="space-between" gap={12} wrap>
        <Space wrap>
          <Title level={5} style={{ margin: 0 }}>{title}</Title>
          {status === null ? <Tag>读取中</Tag> : <Tag color={status.color}>{status.label}</Tag>}
        </Space>
        {readOnly ? null : (
          <Space>
            {active && currentJob?.status !== 'cancel_requested' ? (
              <Button loading={cancelling} disabled={cancelling} onClick={() => void cancel()}>
                {view?.cancelText ?? '取消'}
              </Button>
            ) : null}
            {currentJob !== null && !active && onDismiss ? (
              <Button onClick={onDismiss}>移除</Button>
            ) : null}
          </Space>
        )}
      </Flex>

      {active && view !== null ? <p role="status">{view.activeText}</p> : null}
      {result !== null ? (
        <p>
          <Text>{result.text}</Text>{' '}
          <a href={reportDownloadUrl(result.artifactId)} download>下载 Excel</a>
          {readOnly ? null : (
            <>
              {' '}
              <Link to={prepareDeliveryHref(result.artifactId, jobId)}>准备送核</Link>{' '}
              <Button size="small" type="link" style={{ paddingInline: 0 }} disabled={draftSession === null} onClick={toDispatch}>
                转为交办
              </Button>
              {allowBroadcast ? (
                <>
                  {' '}
                  <Button
                    size="small"
                    type="link"
                    style={{ paddingInline: 0 }}
                    disabled={onOpenBroadcast === undefined && draftSession === null}
                    onClick={toBroadcast}
                  >
                    IM 群发
                  </Button>
                </>
              ) : null}
            </>
          )}
        </p>
      ) : null}
      {currentJob?.status === 'succeeded' && result === null && view !== null ? (
        <Alert type="warning" showIcon title={view.resultUnavailableText} />
      ) : null}
      {currentJob?.status === 'failed' && view !== null ? (
        <Alert type="error" showIcon title={view.failureText(currentJob.result_code)} />
      ) : null}
      {currentJob?.status === 'cancelled' ? <p>已取消。</p> : null}
      {readState === 'retrying' ? (
        <Alert type="warning" showIcon title="暂时读不到任务状态，正在重试" />
      ) : null}
      {cancelFailed ? <Alert type="warning" showIcon title="取消请求未送达，请稍后重试" /> : null}
    </Card>
  );
}
