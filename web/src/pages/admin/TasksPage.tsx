import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Drawer, Input, Select, Spin, Switch } from 'antd';
import {
  listTaskEvidenceAccounts,
  listTaskEvidenceTasks,
  normalizeTaskEvidenceQuery,
} from '../../api/adminTaskEvidence';
import type {
  AdminTaskAccountOption,
  AdminTaskEvidenceItem,
  AdminTaskEvidenceQuery,
  TraceCompletenessReport,
} from '../../api/adminTaskEvidence';
import { ApiError } from '../../api/mutator';
import { useIdentityUnconfirmed } from '../../app/identity';
import { TraceReviewWorkspace } from '../../features/admin-trace-review/TraceReviewWorkspace';
import { TraceStreamDrawerSection } from '../../features/admin-trace-review/TraceStreamDrawerSection';
import { listTaskEvents } from '../../generated/admin/admin';
import type {
  AdminTaskEventEvidence,
  AdminTaskEventView,
  TaskStatus,
} from '../../generated/admin/admin.schemas';
import { Icon } from '../../shared/ui/Icon';
import { PageFrame } from '../../shared/ui/PageFrame';
import { useAuthStore } from '../../stores/authStore';
import styles from './TasksPage.module.css';

type StatusTone = 'ok' | 'hot' | 'warn' | 'info' | 'mute';

interface StatusMeta {
  label: string;
  tone: StatusTone;
}

const TASK_STATUS_META: Record<TaskStatus, StatusMeta> = {
  completed: { label: '已完成', tone: 'ok' },
  failed: { label: '执行失败', tone: 'hot' },
  waiting_user: { label: '等待确认', tone: 'warn' },
  running: { label: '执行中', tone: 'info' },
  created: { label: '已创建', tone: 'mute' },
  no_capability_found: { label: '未匹配能力', tone: 'warn' },
  cancelled: { label: '已取消', tone: 'mute' },
  confirmation_invalidated: { label: '确认失效', tone: 'warn' },
};

const STATUS_FILTER_ORDER: readonly TaskStatus[] = [
  'completed',
  'failed',
  'waiting_user',
  'running',
  'no_capability_found',
  'cancelled',
  'confirmation_invalidated',
  'created',
];

const STATUS_FILTER_OPTIONS = STATUS_FILTER_ORDER.map((status) => ({
  value: status,
  label: TASK_STATUS_META[status].label,
}));

/**
 * 后端 AdminTaskEventEvidence 的 18 个白名单字段。
 * 渲染时只遍历此闭集，严禁遍历 event.evidence 全部键名，防止非白名单字段进入界面。
 */
const EVIDENCE_FIELDS: readonly (keyof AdminTaskEventEvidence)[] = [
  'capability_id',
  'selection_rule',
  'workflow_id',
  'workflow_version',
  'workflow_status',
  'error_code',
  'step_id',
  'step_index',
  'step_status',
  'attempt',
  'retry_number',
  'max_attempts',
  'waiting_step_id',
  'waiting_step_index',
  'confirmed_capability_id',
  'completed_step_ids',
  'step_output_keys',
  'recovery_input_keys',
];

const EVIDENCE_FIELD_LABELS: Record<keyof AdminTaskEventEvidence, string> = {
  capability_id: '能力标识',
  selection_rule: '匹配规则',
  workflow_id: '流程编号',
  workflow_version: '流程版本',
  workflow_status: '流程状态',
  error_code: '错误原因',
  step_id: '步骤标识',
  step_index: '步骤序号',
  step_status: '步骤状态',
  attempt: '当前尝试次数',
  retry_number: '重试次数',
  max_attempts: '最大尝试次数',
  waiting_step_id: '等待确认步骤',
  waiting_step_index: '等待步骤序号',
  confirmed_capability_id: '已确认能力',
  completed_step_ids: '已完成步骤',
  step_output_keys: '步骤输出字段键',
  recovery_input_keys: '恢复输入字段键',
};

const EVENT_TYPE_META: Record<string, StatusMeta> = {
  task_created: { label: '任务创建', tone: 'info' },
  intent_parsed: { label: '意图解析完成', tone: 'info' },
  capability_selected: { label: '能力路由选定', tone: 'ok' },
  no_capability_found: { label: '未匹配到能力', tone: 'warn' },
  capability_not_found: { label: '未匹配到能力', tone: 'warn' },
  identity_check: { label: '身份校验', tone: 'info' },
  blocked_by_identity: { label: '身份校验拦截', tone: 'hot' },
  policy_checked: { label: '策略权限校验', tone: 'info' },
  blocked_by_policy: { label: '策略权限拦截', tone: 'hot' },
  confirm_required: { label: '需要用户确认', tone: 'warn' },
  gateway_pre_recorded: { label: '执行前审计留痕', tone: 'mute' },
  adapter_called: { label: '调用业务系统', tone: 'info' },
  adapter_error: { label: '业务系统调用异常', tone: 'hot' },
  adapter_error_mapped: { label: '业务异常已归类', tone: 'warn' },
  adapter_result_invalid: { label: '业务返回格式异常', tone: 'hot' },
  gateway_post_recorded: { label: '执行后审计留痕', tone: 'mute' },
  response_envelope_created: { label: '生成响应结果', tone: 'mute' },
  workflow_started: { label: '流程启动', tone: 'info' },
  workflow_step_started: { label: '步骤开始执行', tone: 'info' },
  workflow_step_completed: { label: '步骤执行完成', tone: 'ok' },
  workflow_step_failed: { label: '步骤执行失败', tone: 'hot' },
  workflow_waiting_user: { label: '等待用户确认', tone: 'warn' },
  workflow_waiting_confirm: { label: '等待用户确认', tone: 'warn' },
  waiting_user: { label: '等待用户确认', tone: 'warn' },
  workflow_resumed: { label: '流程恢复执行', tone: 'info' },
  workflow_failed: { label: '流程执行失败', tone: 'hot' },
  user_confirmed: { label: '用户已确认', tone: 'ok' },
  user_action: { label: '用户交互操作', tone: 'info' },
  admin_action: { label: '管理员操作', tone: 'info' },
  evaluation_recorded: { label: '结果评估记录', tone: 'mute' },
  task_completed: { label: '任务完成', tone: 'ok' },
  task_failed: { label: '任务失败', tone: 'hot' },
  task_cancelled: { label: '任务取消', tone: 'mute' },
  task_confirmation_invalidated: { label: '确认已失效', tone: 'warn' },
  confirmation_invalidated: { label: '确认已失效', tone: 'warn' },
  recovery_started: { label: '恢复执行', tone: 'info' },
};

const WORKFLOW_COMPLETED_BY_STATUS: Record<string, StatusMeta> = {
  completed: { label: '流程执行完成', tone: 'ok' },
  succeeded: { label: '流程执行完成', tone: 'ok' },
  denied: { label: '流程被策略拒绝', tone: 'hot' },
  failed: { label: '流程执行失败', tone: 'hot' },
  timeout: { label: '流程执行超时', tone: 'hot' },
  timed_out: { label: '流程执行超时', tone: 'hot' },
  cancelled: { label: '流程已取消', tone: 'mute' },
  waiting_confirm: { label: '流程等待确认', tone: 'warn' },
  waiting_user: { label: '流程等待确认', tone: 'warn' },
};

const WORKFLOW_STEP_FINISHED_BY_STATUS: Record<string, StatusMeta> = {
  completed: { label: '步骤执行完成', tone: 'ok' },
  succeeded: { label: '步骤执行完成', tone: 'ok' },
  denied: { label: '步骤被策略拒绝', tone: 'hot' },
  failed: { label: '步骤执行失败', tone: 'hot' },
  timeout: { label: '步骤执行超时', tone: 'hot' },
  timed_out: { label: '步骤执行超时', tone: 'hot' },
  waiting_confirm: { label: '步骤等待用户确认', tone: 'warn' },
  waiting_user: { label: '步骤等待用户确认', tone: 'warn' },
  skipped: { label: '步骤已跳过', tone: 'mute' },
  cancelled: { label: '步骤已取消', tone: 'mute' },
};

const ERROR_CODE_LABELS: Record<string, string> = {
  identity_unbound: '目标系统账号未绑定',
  identity_expired: '目标系统登录凭据已过期',
  identity_revoked: '目标系统绑定已被撤销',
  needs_binding_scope: '需要选择绑定范围',
  policy_denied: '策略拒绝执行（无操作权限）',
  confirm_required: '需要用户确认后执行',
  adapter_timeout: '业务系统响应超时',
  capability_not_found: '未找到匹配的业务能力',
  invalid_arguments: '输入参数校验未通过',
  adapter_error: '业务系统调用失败',
  adapter_payload_invalid: '业务系统返回格式异常',
  adapter_missing_required_field: '业务系统返回缺少必需字段',
  adapter_empty_response: '业务系统返回空结果',
  adapter_http_500: '业务系统内部服务异常（500）',
  upstream_permission_denied: '目标业务系统无访问权限',
  internal_error: '系统内部执行异常',
  capability_candidates_low_confidence: '意图匹配置信度不足',
  capability_candidates_ambiguous: '匹配到多个相近能力，需进一步澄清',
  capability_candidates_over_budget: '候选能力数量超出上限',
  capability_catalog_invalid: '能力目录配置异常',
  capability_candidate_out_of_scope: '候选能力不在允许范围内',
  capability_candidate_stale: '候选能力版本已变更',
  mcp_contract_unconfirmed: '外部工具契约未确认',
  mcp_outcome_unknown: '外部工具执行结果待核实',
  mcp_authorization_failed: '外部工具授权失败',
  mcp_authorization_invalid: '外部工具授权已失效',
  browser_effect_unknown: '浏览器操作结果待核实',
  browser_cancelled: '浏览器操作已取消',
  browser_verification_failed: '浏览器操作结果校验未通过',
  browser_not_sent: '浏览器操作未提交',
  timeout: '请求处理超时',
  model_not_available: '模型服务暂不可用',
  cancelled: '任务已取消',
  confirmation_invalidated: '确认已失效',
};

const SUB_STATUS_META: Record<string, StatusMeta> = {
  completed: { label: '已完成', tone: 'ok' },
  succeeded: { label: '已完成', tone: 'ok' },
  ok: { label: '正常', tone: 'ok' },
  denied: { label: '已拒绝', tone: 'hot' },
  failed: { label: '失败', tone: 'hot' },
  error: { label: '异常', tone: 'hot' },
  timeout: { label: '超时', tone: 'hot' },
  timed_out: { label: '超时', tone: 'hot' },
  running: { label: '执行中', tone: 'info' },
  in_progress: { label: '执行中', tone: 'info' },
  retrying: { label: '重试中', tone: 'warn' },
  waiting_user: { label: '等待用户确认', tone: 'warn' },
  waiting_confirm: { label: '等待用户确认', tone: 'warn' },
  blocked: { label: '已拦截', tone: 'hot' },
  cancelled: { label: '已取消', tone: 'mute' },
  skipped: { label: '已跳过', tone: 'mute' },
  pending: { label: '待执行', tone: 'mute' },
};

const SELECTION_RULE_LABELS: Record<string, string> = {
  exact_id: '精确能力标识匹配',
  unique_intent_tag: '唯一意图标签匹配',
};

const ADMIN_API_ERROR_LABELS: Record<string, string> = {
  role_not_allowed: '当前账号缺少审计查看权限（audit_reader），请联系管理员授权。',
  admin_registry_unavailable: '任务证据服务暂不可用，请稍后重试或联系系统管理员。',
  task_browse_unavailable: '任务证据查询暂不可用，请稍后重试或联系系统管理员。',
  identity_changed: '当前登录身份已变化，请刷新页面后重试。',
  authentication_required: '登录状态已失效，请重新登录。',
};

const EMPTY_TASKS: AdminTaskEvidenceItem[] = [];
const EMPTY_ACCOUNTS: AdminTaskAccountOption[] = [];
const EMPTY_EVENTS: AdminTaskEventView[] = [];

function pad2(value: number): string {
  return String(value).padStart(2, '0');
}

function formatFullDateTime(iso: string | null): string {
  if (!iso) return '暂无时间';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
}

function formatCompactDateTime(iso: string | null): string {
  if (!iso) return '暂无时间';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const nowYear = new Date().getFullYear();
  const timePart = `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
  const mdPart = `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
  return date.getFullYear() === nowYear
    ? `${mdPart} ${timePart}`
    : `${date.getFullYear()}-${mdPart} ${timePart}`;
}

function formatRelativeTime(iso: string | null): string | null {
  if (!iso) return null;
  const timestamp = Date.parse(iso);
  if (Number.isNaN(timestamp)) return null;
  const diffSeconds = Math.floor((Date.now() - timestamp) / 1000);
  if (diffSeconds < 0) return diffSeconds > -60 ? '刚刚' : null;
  if (diffSeconds < 60) return '刚刚';
  const diffMinutes = Math.floor(diffSeconds / 60);
  if (diffMinutes < 60) return `${diffMinutes} 分钟前`;
  const diffHours = Math.floor(diffMinutes / 60);
  if (diffHours < 24) return `${diffHours} 小时前`;
  const diffDays = Math.floor(diffHours / 24);
  if (diffDays < 30) return `${diffDays} 天前`;
  if (diffDays < 365) return `${Math.min(11, Math.floor(diffDays / 30))} 个月前`;
  return `${Math.floor(diffDays / 365)} 年前`;
}

function compactUserId(userId: string): string {
  if (userId.length <= 20) return userId;
  return `${userId.slice(0, 12)}…${userId.slice(-4)}`;
}

function formatAccountOptionLabel(option: AdminTaskAccountOption): string {
  const shortId = compactUserId(option.ai_user_id);
  if (option.is_current_user) {
    return `本人 · ${option.account_label || shortId}（${option.task_count} 条）`;
  }
  if (option.account_label) {
    return `${option.account_label} · ${shortId}（${option.task_count} 条）`;
  }
  return `${shortId}（${option.task_count} 条）`;
}

function errorCodeLabel(code: string): string {
  return ERROR_CODE_LABELS[code] ?? '执行异常';
}

function isForbiddenError(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 403;
}

function describeApiError(error: unknown): { summary: string; raw: string } {
  if (error instanceof ApiError) {
    return {
      summary: ADMIN_API_ERROR_LABELS[error.code] ?? '请求失败，请结合下方错误码排查或稍后重试。',
      raw: `${error.code}: ${error.message}`,
    };
  }
  if (error instanceof Error) {
    return {
      summary: '请求发生异常，请稍后重试。',
      raw: error.message,
    };
  }
  return {
    summary: '请求发生未知错误，请稍后重试。',
    raw: 'unknown_error: 请求失败',
  };
}

async function copyText(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // 非 HTTPS 内网环境下退回 execCommand 兜底
    }
  }
  if (typeof document === 'undefined') return false;
  const textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.style.position = 'fixed';
  textarea.style.opacity = '0';
  document.body.appendChild(textarea);
  textarea.select();
  try {
    return document.execCommand('copy');
  } catch {
    return false;
  } finally {
    document.body.removeChild(textarea);
  }
}

function renderStatusBadge(status: TaskStatus, large = false): ReactNode {
  const meta = TASK_STATUS_META[status] ?? { label: status, tone: 'mute' as StatusTone };
  return (
    <span
      className={`${styles.statusBadge} ${large ? styles.statusBadgeLg : ''}`}
      data-tone={meta.tone}
    >
      <span aria-hidden="true" className={styles.statusDot} />
      <span>{meta.label}</span>
    </span>
  );
}

function renderTaskResult(task: AdminTaskEvidenceItem): ReactNode {
  if (task.error_code) {
    return (
      <div className={styles.resultCell}>
        <span className={styles.errorReason}>{errorCodeLabel(task.error_code)}</span>
        <span className={`${styles.codeChip} ${styles.codeChipError}`}>{task.error_code}</span>
      </div>
    );
  }
  if (task.status === 'completed') {
    return <span className={styles.okReason}>正常</span>;
  }
  if (task.status === 'waiting_user') {
    return <span className={styles.mutedText}>等待用户确认</span>;
  }
  if (task.status === 'running' || task.status === 'created') {
    return <span className={styles.mutedText}>任务执行中</span>;
  }
  if (task.status === 'cancelled') {
    return <span className={styles.mutedText}>已取消</span>;
  }
  if (task.status === 'no_capability_found') {
    return <span className={styles.mutedText}>未匹配到可执行能力</span>;
  }
  if (task.status === 'confirmation_invalidated') {
    return <span className={styles.mutedText}>待确认操作已失效</span>;
  }
  return <span className={styles.mutedText}>—</span>;
}

function renderEvidenceValue(
  field: keyof AdminTaskEventEvidence,
  value: NonNullable<AdminTaskEventEvidence[keyof AdminTaskEventEvidence]>,
  showRawFieldNames: boolean,
): ReactNode {
  if (field === 'error_code' && typeof value === 'string') {
    return (
      <>
        <span className={styles.errorReason}>{errorCodeLabel(value)}</span>
        <span className={`${styles.codeChip} ${styles.codeChipError}`}>{value}</span>
      </>
    );
  }

  if ((field === 'workflow_status' || field === 'step_status') && typeof value === 'string') {
    const meta = SUB_STATUS_META[value];
    if (meta) {
      return (
        <>
          <span className={styles.statusBadge} data-tone={meta.tone}>
            <span aria-hidden="true" className={styles.statusDot} />
            <span>{meta.label}</span>
          </span>
          {showRawFieldNames ? <span className={styles.codeChip}>{value}</span> : null}
        </>
      );
    }
    return <span className={styles.codeChip}>{value}</span>;
  }

  if (field === 'selection_rule' && typeof value === 'string') {
    const label = SELECTION_RULE_LABELS[value];
    if (label) {
      return (
        <>
          <span>{label}</span>
          {showRawFieldNames ? <span className={styles.codeChip}>{value}</span> : null}
        </>
      );
    }
    return <span className={styles.codeChip}>{value}</span>;
  }

  if ((field === 'step_index' || field === 'waiting_step_index') && typeof value === 'number') {
    return (
      <span className="wb-num">
        第 {value + 1} 步（索引 {value}）
      </span>
    );
  }

  if (
    (field === 'attempt' || field === 'retry_number' || field === 'max_attempts') &&
    typeof value === 'number'
  ) {
    return <span className="wb-num">{value} 次</span>;
  }

  if (Array.isArray(value)) {
    if (value.length === 0) {
      return <span className={styles.mutedText}>无</span>;
    }
    return (
      <div className={styles.tagList}>
        {value.map((item, idx) => (
          <span className={styles.valueTag} key={`${String(item)}-${idx}`}>
            {String(item)}
          </span>
        ))}
      </div>
    );
  }

  if (typeof value === 'object') {
    const entries = Object.entries(value);
    if (entries.length === 0) {
      return <span className={styles.mutedText}>无</span>;
    }
    return (
      <div className={styles.kvList}>
        {entries.map(([stepKey, outputKeys]) => (
          <div className={styles.kvItem} key={stepKey}>
            <span className={styles.kvKey}>{stepKey}</span>
            <span aria-hidden="true" className={styles.kvArrow}>
              →
            </span>
            {Array.isArray(outputKeys) && outputKeys.length > 0 ? (
              <div className={styles.tagList}>
                {outputKeys.map((keyName, idx) => (
                  <span className={styles.valueTag} key={`${stepKey}-${keyName}-${idx}`}>
                    {String(keyName)}
                  </span>
                ))}
              </div>
            ) : (
              <span className={styles.mutedText}>无输出键</span>
            )}
          </div>
        ))}
      </div>
    );
  }

  return <span className={styles.codeChip}>{String(value)}</span>;
}

function resolveEventMeta(eventType: string, evidence?: AdminTaskEventEvidence): StatusMeta {
  if (eventType === 'workflow_completed') {
    const workflowStatus =
      typeof evidence?.workflow_status === 'string' ? evidence.workflow_status : undefined;
    if (workflowStatus) {
      return WORKFLOW_COMPLETED_BY_STATUS[workflowStatus] ?? { label: '流程执行结束', tone: 'mute' };
    }
    return { label: '流程执行完成', tone: 'ok' };
  }

  if (eventType === 'workflow_step_finished') {
    const stepStatus = typeof evidence?.step_status === 'string' ? evidence.step_status : undefined;
    if (stepStatus) {
      return WORKFLOW_STEP_FINISHED_BY_STATUS[stepStatus] ?? { label: '步骤执行结束', tone: 'mute' };
    }
    return { label: '步骤执行结束', tone: 'mute' };
  }

  return EVENT_TYPE_META[eventType] ?? { label: eventType, tone: 'mute' };
}

function AccountIdentity({
  aiUserId,
  accountLabel,
  isCurrentUser,
  copied,
  inline = false,
  onCopy,
}: {
  aiUserId: string;
  accountLabel: string | null;
  isCurrentUser: boolean;
  copied: boolean;
  inline?: boolean;
  onCopy: () => void;
}) {
  const shortId = compactUserId(aiUserId);
  const hasTopLine = isCurrentUser || Boolean(accountLabel);

  if (inline) {
    return (
      <div className={styles.summaryCellValue}>
        {isCurrentUser ? <span className={styles.selfBadge}>本人</span> : null}
        {accountLabel ? <span>{accountLabel}</span> : null}
        <span className={styles.codeChip} title={aiUserId}>
          {shortId}
        </span>
        <button
          aria-label="复制触发账号标识"
          className={styles.copyBtn}
          data-copied={copied ? 'true' : 'false'}
          onClick={onCopy}
          type="button"
        >
          <Icon name={copied ? 'check' : 'copy'} size={13} />
          <span>{copied ? '已复制' : '复制'}</span>
        </button>
      </div>
    );
  }

  return (
    <div className={styles.accountCell}>
      {hasTopLine ? (
        <div className={styles.accountTop}>
          {isCurrentUser ? <span className={styles.selfBadge}>本人</span> : null}
          <span className={styles.accountName}>{accountLabel || shortId}</span>
        </div>
      ) : null}
      <div className={styles.accountIdRow}>
        <span className={hasTopLine ? styles.monoSub : styles.accountPill} title={aiUserId}>
          {shortId}
        </span>
        <button
          aria-label={`复制账号标识 ${aiUserId}`}
          className={styles.copyBtn}
          data-copied={copied ? 'true' : 'false'}
          onClick={(event) => {
            event.stopPropagation();
            onCopy();
          }}
          title="复制完整账号标识"
          type="button"
        >
          <Icon name={copied ? 'check' : 'copy'} size={13} />
          {copied ? <span>已复制</span> : null}
        </button>
      </div>
    </div>
  );
}

export default function TasksPage() {
  const generation = useAuthStore((state) => state.generation);
  const paused = useIdentityUnconfirmed();
  const queryClient = useQueryClient();

  const [accountInput, setAccountInput] = useState('');
  const [sessionInput, setSessionInput] = useState('');
  const [appliedFilter, setAppliedFilter] = useState<AdminTaskEvidenceQuery>({});
  const [queryRevision, setQueryRevision] = useState(0);

  const [selectedTask, setSelectedTask] = useState<AdminTaskEvidenceItem | null>(null);
  const [activeView, setActiveView] = useState<'tasks' | 'trace-review'>('tasks');
  const [drawerTab, setDrawerTab] = useState<'evidence' | 'trace-review'>('evidence');
  const [workspaceInitialRunId, setWorkspaceInitialRunId] = useState('');
  const [comparisonReports, setComparisonReports] = useState<
    Record<string, TraceCompletenessReport>
  >({});
  const [showRawFieldNames, setShowRawFieldNames] = useState(false);
  const [authDeniedError, setAuthDeniedError] = useState<ApiError | null>(null);
  const [isRetryingAuth, setIsRetryingAuth] = useState(false);

  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);
  const reviewBlockedRef = useRef(false);
  reviewBlockedRef.current = paused || authDeniedError !== null;

  const upsertComparisonReport = useCallback((report: TraceCompletenessReport) => {
    if (reviewBlockedRef.current) return;
    setComparisonReports((current) => ({ ...current, [report.run_id]: report }));
  }, []);

  const removeComparisonReport = useCallback((runId: string) => {
    setComparisonReports((current) => {
      if (!(runId in current)) return current;
      const next = { ...current };
      delete next[runId];
      return next;
    });
  }, []);

  const clearComparisonReports = useCallback(() => {
    setComparisonReports({});
  }, []);

  const selectTaskForDrawer = useCallback((task: AdminTaskEvidenceItem) => {
    setSelectedTask(task);
    setDrawerTab('evidence');
  }, []);

  const openRunInWorkspace = useCallback((runId: string) => {
    setWorkspaceInitialRunId(runId);
    setSelectedTask(null);
    setActiveView('trace-review');
  }, []);

  const handleTraceReviewForbidden = useCallback((error: ApiError) => {
    reviewBlockedRef.current = true;
    setAuthDeniedError(error);
    setIsRetryingAuth(false);
    setSelectedTask(null);
    setActiveView('tasks');
    setComparisonReports({});
  }, []);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!paused) return;
    setSelectedTask(null);
    setIsRetryingAuth(false);
    setComparisonReports({});
    void queryClient.cancelQueries({ queryKey: ['admin', 'task-evidence', generation] });
    void queryClient.cancelQueries({ queryKey: ['admin', 'task-events', generation] });
    void queryClient.cancelQueries({ queryKey: ['admin', 'trace-review', generation] });
  }, [generation, paused, queryClient]);

  const handleCopy = (key: string, value: string) => {
    void copyText(value).then((ok) => {
      if (!ok) return;
      setCopiedKey(key);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => {
        setCopiedKey((current) => (current === key ? null : current));
      }, 1800);
    });
  };

  const shouldQueryBrowse = !paused && (authDeniedError === null || isRetryingAuth);

  const accountsQuery = useQuery({
    queryKey: ['admin', 'task-evidence', generation, 'accounts'],
    queryFn: ({ signal }) => listTaskEvidenceAccounts(signal),
    enabled: shouldQueryBrowse,
    refetchOnWindowFocus: false,
  });

  const taskQuery = useQuery({
    queryKey: ['admin', 'task-evidence', generation, 'tasks', appliedFilter, queryRevision],
    queryFn: ({ signal }) => listTaskEvidenceTasks(appliedFilter, signal),
    enabled: shouldQueryBrowse,
    refetchOnWindowFocus: false,
  });

  const browseForbiddenError = isForbiddenError(taskQuery.error)
    ? taskQuery.error
    : isForbiddenError(accountsQuery.error)
      ? accountsQuery.error
      : null;
  const browseBlocked = paused || authDeniedError !== null || browseForbiddenError !== null;

  const eventQueryTaskId =
    !browseBlocked && !taskQuery.isError ? (selectedTask?.task_id ?? null) : null;

  const eventQuery = useQuery({
    queryKey: ['admin', 'task-events', generation, eventQueryTaskId],
    queryFn: () => listTaskEvents(eventQueryTaskId as string),
    enabled: eventQueryTaskId !== null,
    refetchOnWindowFocus: false,
  });

  const latestForbiddenError =
    browseForbiddenError ?? (isForbiddenError(eventQuery.error) ? eventQuery.error : null);
  const activeAuthDeniedError = authDeniedError ?? latestForbiddenError;
  const hasAuthDenied = activeAuthDeniedError !== null;

  // 任一接口（任务/账号/事件）返回 403 时立即锁定页面级拒绝态并关闭抽屉。
  useEffect(() => {
    if (latestForbiddenError === null) return;
    setAuthDeniedError(latestForbiddenError);
    setIsRetryingAuth(false);
    setSelectedTask(null);
  }, [isRetryingAuth, latestForbiddenError]);

  // 锁定拒绝态且全部查询已停用后，移除当前代次缓存的受保护数据，防止任何旧证据残留。
  useEffect(() => {
    if (authDeniedError === null || isRetryingAuth) return;
    setComparisonReports({});
    void queryClient.cancelQueries({ queryKey: ['admin', 'task-evidence', generation] });
    void queryClient.cancelQueries({ queryKey: ['admin', 'task-events', generation] });
    void queryClient.cancelQueries({ queryKey: ['admin', 'trace-review', generation] });
    queryClient.removeQueries({ queryKey: ['admin', 'task-evidence', generation] });
    queryClient.removeQueries({ queryKey: ['admin', 'task-events', generation] });
    queryClient.removeQueries({ queryKey: ['admin', 'trace-review', generation] });
  }, [authDeniedError, generation, isRetryingAuth, queryClient]);

  // 仅当显式重试且任务与账号查询均已落定且无 403 时，才解除 403 拒绝态。
  useEffect(() => {
    if (!isRetryingAuth) return;
    if (
      taskQuery.isPending ||
      accountsQuery.isPending ||
      taskQuery.isFetching ||
      accountsQuery.isFetching
    ) {
      return;
    }
    if (latestForbiddenError !== null) return;
    setAuthDeniedError(null);
    setIsRetryingAuth(false);
  }, [
    accountsQuery.isFetching,
    accountsQuery.isPending,
    isRetryingAuth,
    latestForbiddenError,
    taskQuery.isFetching,
    taskQuery.isPending,
  ]);

  // 任务列表本身出错时收起抽屉；账号选项非 403 报错（如 503）不阻断查看任务详情。
  useEffect(() => {
    if (taskQuery.isError) {
      setSelectedTask(null);
    }
  }, [taskQuery.isError]);

  const tasks =
    !paused && !taskQuery.isError && !hasAuthDenied
      ? (taskQuery.data?.items ?? EMPTY_TASKS)
      : EMPTY_TASKS;
  const totalTasks =
    !paused && !taskQuery.isError && !hasAuthDenied ? (taskQuery.data?.total ?? 0) : 0;
  const accounts =
    !paused && !accountsQuery.isError && !hasAuthDenied
      ? (accountsQuery.data?.items ?? EMPTY_ACCOUNTS)
      : EMPTY_ACCOUNTS;
  const currentUser =
    !paused && !accountsQuery.isError && !hasAuthDenied
      ? (accountsQuery.data?.current_user ?? null)
      : null;

  const activeSelectedTask = useMemo(() => {
    if (paused || hasAuthDenied || taskQuery.isError || selectedTask === null) return null;
    return tasks.find((item) => item.task_id === selectedTask.task_id) ?? selectedTask;
  }, [hasAuthDenied, paused, selectedTask, taskQuery.isError, tasks]);

  const selectedTaskId = activeSelectedTask?.task_id ?? null;

  const events =
    !paused && !eventQuery.isError && !hasAuthDenied
      ? (eventQuery.data?.items ?? EMPTY_EVENTS)
      : EMPTY_EVENTS;

  const isOnlySelf = Boolean(currentUser && appliedFilter.account === currentUser.ai_user_id);

  const selectedAccountOptionValue = useMemo(() => {
    if (!appliedFilter.account) return undefined;
    return accounts.some((item) => item.ai_user_id === appliedFilter.account)
      ? appliedFilter.account
      : undefined;
  }, [accounts, appliedFilter.account]);

  const accountSelectOptions = useMemo(
    () =>
      accounts.map((item) => ({
        value: item.ai_user_id,
        label: formatAccountOptionLabel(item),
      })),
    [accounts],
  );

  const stats = useMemo(() => {
    let completed = 0;
    let failed = 0;
    let waiting = 0;
    const uniqueUsers = new Set<string>();
    for (const item of tasks) {
      uniqueUsers.add(item.ai_user_id);
      if (item.status === 'completed') completed += 1;
      else if (item.status === 'failed') failed += 1;
      else if (item.status === 'waiting_user') waiting += 1;
    }
    return {
      completed,
      failed,
      waiting,
      distinctAccounts: uniqueUsers.size,
    };
  }, [tasks]);

  const hasActiveFilters = Boolean(
    appliedFilter.account || appliedFilter.session_id || appliedFilter.status,
  );
  const hasAnyInputOrFilter = Boolean(
    hasActiveFilters || accountInput.trim() || sessionInput.trim(),
  );

  const applyFilter = (next: AdminTaskEvidenceQuery) => {
    setAppliedFilter(normalizeTaskEvidenceQuery(next));
    setQueryRevision((rev) => rev + 1);
  };

  const handleSubmitFilters = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    applyFilter({
      account: accountInput,
      session_id: sessionInput,
      status: appliedFilter.status,
    });
  };

  const handleSelectActiveAccount = (aiUserId?: string) => {
    const nextAccount = aiUserId ?? '';
    setAccountInput(nextAccount);
    applyFilter({
      account: nextAccount,
      session_id: sessionInput,
      status: appliedFilter.status,
    });
  };

  const handleToggleOnlySelf = () => {
    if (!currentUser) return;
    const nextAccount = isOnlySelf ? '' : currentUser.ai_user_id;
    setAccountInput(nextAccount);
    applyFilter({
      account: nextAccount,
      session_id: sessionInput,
      status: appliedFilter.status,
    });
  };

  const handleStatusChange = (nextStatus?: TaskStatus) => {
    applyFilter({
      account: accountInput,
      session_id: sessionInput,
      status: nextStatus,
    });
  };

  const handleClearAccountInput = () => {
    setAccountInput('');
    if (appliedFilter.account) {
      applyFilter({
        session_id: sessionInput,
        status: appliedFilter.status,
      });
    }
  };

  const handleClearSessionInput = () => {
    setSessionInput('');
    if (appliedFilter.session_id) {
      applyFilter({
        account: accountInput,
        status: appliedFilter.status,
      });
    }
  };

  const handleResetFilters = () => {
    setAccountInput('');
    setSessionInput('');
    applyFilter({});
  };

  const handleRetryFailedQueries = () => {
    if (paused) return;
    if (hasAuthDenied) {
      setIsRetryingAuth(true);
      setQueryRevision((rev) => rev + 1);
      return;
    }
    if (taskQuery.isError) {
      void taskQuery.refetch();
    }
    if (accountsQuery.isError) {
      void accountsQuery.refetch();
    }
  };

  const handleRefreshAll = () => {
    if (paused) return;
    if (hasAuthDenied) {
      setIsRetryingAuth(true);
      setQueryRevision((rev) => rev + 1);
      return;
    }
    void accountsQuery.refetch();
    void taskQuery.refetch();
    if (selectedTaskId !== null) {
      void eventQuery.refetch();
    }
  };

  const handleExpandLimit = () => {
    applyFilter({
      ...appliedFilter,
      limit: 100,
    });
  };

  const handleStatStatusClick = (target: 'all' | 'completed' | 'failed' | 'waiting_user') => {
    if (target === 'all') {
      handleStatusChange(undefined);
      return;
    }
    handleStatusChange(appliedFilter.status === target ? undefined : target);
  };

  const authDeniedErrorInfo = activeAuthDeniedError
    ? describeApiError(activeAuthDeniedError)
    : null;
  const taskErrorInfo = !hasAuthDenied && taskQuery.error ? describeApiError(taskQuery.error) : null;
  const eventErrorInfo =
    !hasAuthDenied && eventQuery.error ? describeApiError(eventQuery.error) : null;
  const showTaskData = !paused && taskQuery.isSuccess && !hasAuthDenied;
  const canExpandLimit =
    showTaskData && totalTasks > tasks.length && (appliedFilter.limit ?? 50) < 100;
  const eventsTruncated =
    activeSelectedTask !== null &&
    eventQuery.isSuccess &&
    events.length > 0 &&
    activeSelectedTask.event_count > events.length;

  const comparisonCount = Object.keys(comparisonReports).length;

  return (
    <PageFrame
      actions={
        <div className={styles.headerActions}>
          <Button
            disabled={paused}
            icon={<Icon name="retry" size={15} />}
            loading={taskQuery.isFetching || accountsQuery.isFetching || isRetryingAuth}
            onClick={handleRefreshAll}
          >
            刷新
          </Button>
        </div>
      }
      lead={
        !paused && !authDeniedErrorInfo ? (
          <div aria-label="任务证据视图切换" className="wb-seg" role="tablist">
            <button
              aria-selected={activeView === 'tasks'}
              onClick={() => setActiveView('tasks')}
              role="tab"
              type="button"
            >
              任务列表
            </button>
            <button
              aria-selected={activeView === 'trace-review'}
              onClick={() => setActiveView('trace-review')}
              role="tab"
              type="button"
            >
              调用记录复查
              {comparisonCount > 0 ? <i>{comparisonCount}</i> : null}
            </button>
          </div>
        ) : undefined
      }
      title="任务执行证据"
    >
      <div className={styles.page}>
        <p className={styles.subtitle}>
          默认按最近任务事件时间倒序展示（无事件任务排在后方），支持按登录账号、账号标识或本人姓名筛选排查；详情仅展示后端脱敏后的白名单审计证据，不含任何明文凭据。
        </p>

        {paused ? (
          <div className={styles.identityNotice} role="status">
            正在核对登录身份，确认后再显示任务执行证据。
          </div>
        ) : authDeniedErrorInfo ? (
          <Alert
            action={
              <Button loading={isRetryingAuth} onClick={handleRetryFailedQueries} size="small">
                重试
              </Button>
            }
            description={
              <div className={styles.errorBox}>
                <span>{authDeniedErrorInfo.summary}</span>
                <code className={styles.errorCodeLine}>{authDeniedErrorInfo.raw}</code>
              </div>
            }
            showIcon
            title="无权限查看任务执行证据"
            type="error"
          />
        ) : activeView === 'trace-review' ? (
          <TraceReviewWorkspace
            comparisonReports={comparisonReports}
            currentUserId={currentUser?.ai_user_id}
            initialRunId={workspaceInitialRunId}
            onClearComparisonReports={clearComparisonReports}
            onForbidden={handleTraceReviewForbidden}
            onRemoveComparisonReport={removeComparisonReport}
            onUpsertComparisonReport={upsertComparisonReport}
          />
        ) : (
          <>
            {/* 轻量概览统计条：基于当前查询结果实时汇总，单状态卡精确联动筛选 */}
            <section aria-label="任务执行概览" className={styles.statsStrip}>
              <button
                aria-pressed={!appliedFilter.status}
                className={`${styles.statItem} ${styles.statButton}`}
                data-active={!appliedFilter.status ? 'true' : 'false'}
                onClick={() => handleStatStatusClick('all')}
                type="button"
              >
                <span className={styles.statHead}>
                  <span className={styles.statLabel}>匹配任务总数</span>
                  {appliedFilter.status ? (
                    <span className={styles.statActionHint}>查全部</span>
                  ) : null}
                </span>
                <strong className={`${styles.statValue} wb-num`}>
                  {showTaskData ? totalTasks : '—'}
                </strong>
                <span className={styles.statSub}>
                  {showTaskData
                    ? totalTasks > tasks.length
                      ? `当前显示 ${tasks.length} 条`
                      : `已显示全部 ${tasks.length} 条`
                    : taskErrorInfo
                      ? '加载失败'
                      : '按最近事件倒序'}
                </span>
              </button>

              <button
                aria-pressed={appliedFilter.status === 'completed'}
                className={`${styles.statItem} ${styles.statButton}`}
                data-active={appliedFilter.status === 'completed' ? 'true' : 'false'}
                data-tone="ok"
                onClick={() => handleStatStatusClick('completed')}
                type="button"
              >
                <span className={styles.statHead}>
                  <span className={styles.statLabel}>
                    <span aria-hidden="true" className="wb-dot" />
                    已完成
                  </span>
                  <span className={styles.statActionHint}>
                    {appliedFilter.status === 'completed' ? '取消筛选' : '仅看'}
                  </span>
                </span>
                <strong className={`${styles.statValue} wb-num`}>
                  {showTaskData ? stats.completed : '—'}
                </strong>
                <span className={styles.statSub}>当前列表正常办结</span>
              </button>

              <button
                aria-pressed={appliedFilter.status === 'failed'}
                className={`${styles.statItem} ${styles.statButton}`}
                data-active={appliedFilter.status === 'failed' ? 'true' : 'false'}
                data-tone="hot"
                onClick={() => handleStatStatusClick('failed')}
                type="button"
              >
                <span className={styles.statHead}>
                  <span className={styles.statLabel}>
                    <span aria-hidden="true" className="wb-dot" data-tone="hot" />
                    执行失败
                  </span>
                  <span className={styles.statActionHint}>
                    {appliedFilter.status === 'failed' ? '取消筛选' : '排查'}
                  </span>
                </span>
                <strong className={`${styles.statValue} wb-num`}>
                  {showTaskData ? stats.failed : '—'}
                </strong>
                <span className={styles.statSub}>需核查错误原因</span>
              </button>

              <button
                aria-pressed={appliedFilter.status === 'waiting_user'}
                className={`${styles.statItem} ${styles.statButton}`}
                data-active={appliedFilter.status === 'waiting_user' ? 'true' : 'false'}
                data-tone="warn"
                onClick={() => handleStatStatusClick('waiting_user')}
                type="button"
              >
                <span className={styles.statHead}>
                  <span className={styles.statLabel}>
                    <span aria-hidden="true" className="wb-dot" data-tone="warn" />
                    等待确认
                  </span>
                  <span className={styles.statActionHint}>
                    {appliedFilter.status === 'waiting_user' ? '取消筛选' : '筛选'}
                  </span>
                </span>
                <strong className={`${styles.statValue} wb-num`}>
                  {showTaskData ? stats.waiting : '—'}
                </strong>
                <span className={styles.statSub}>待用户确认后继续</span>
              </button>

              <div className={styles.statItem}>
                <span className={styles.statHead}>
                  <span className={styles.statLabel}>近期活跃账号</span>
                </span>
                <strong className={`${styles.statValue} wb-num`}>
                  {accountsQuery.isSuccess && !hasAuthDenied ? accounts.length : '—'}
                </strong>
                <span className={styles.statSub}>
                  最多统计 100 个{showTaskData ? ` · 本页涉及 ${stats.distinctAccounts} 个` : ''}
                </span>
              </div>
            </section>

            {/* 账号核心筛选区 */}
            <form
              aria-label="任务筛选条件"
              className={styles.filterCard}
              onSubmit={handleSubmitFilters}
            >
              <div className={styles.filterPrimary}>
                <div className={`${styles.fieldGroup} ${styles.accountField}`}>
                  <label className={styles.fieldLabel} htmlFor="task-evidence-account">
                    账号查询
                  </label>
                  <Input
                    allowClear
                    id="task-evidence-account"
                    onChange={(event) => setAccountInput(event.target.value)}
                    onClear={handleClearAccountInput}
                    placeholder="输入登录账号、账号标识（ai_user_id）或本人姓名"
                    prefix={<Icon name="search" size={16} />}
                    value={accountInput}
                  />
                </div>

                <div className={`${styles.fieldGroup} ${styles.accountSelectField}`}>
                  <label className={styles.fieldLabel} htmlFor="task-evidence-active-account">
                    近期活跃账号（最多 100 个）
                  </label>
                  <Select<string>
                    allowClear
                    aria-label="近期活跃账号（最多 100 个）"
                    id="task-evidence-active-account"
                    loading={accountsQuery.isFetching}
                    notFoundContent={
                      accountsQuery.isError ? '活跃账号列表读取失败' : '暂无近期活跃账号'
                    }
                    onChange={handleSelectActiveAccount}
                    optionFilterProp="label"
                    options={accountSelectOptions}
                    placeholder="选择近期活跃账号快捷筛选"
                    showSearch
                    value={selectedAccountOptionValue}
                  />
                </div>

                {currentUser ? (
                  <button
                    aria-pressed={isOnlySelf}
                    className={styles.selfToggle}
                    onClick={handleToggleOnlySelf}
                    type="button"
                  >
                    <Icon name="user" size={15} />
                    <span>{isOnlySelf ? '已只看本人' : '只看本人'}</span>
                  </button>
                ) : null}

                <div className={styles.filterActions}>
                  <Button htmlType="submit" loading={taskQuery.isFetching} type="primary">
                    查询
                  </Button>
                </div>
              </div>

              <div className={styles.filterSecondary}>
                <div className={styles.inlineField}>
                  <label className={styles.inlineLabel} htmlFor="task-evidence-status">
                    执行状态
                  </label>
                  <Select<TaskStatus>
                    allowClear
                    aria-label="执行状态"
                    className={styles.statusSelect}
                    id="task-evidence-status"
                    onChange={handleStatusChange}
                    options={STATUS_FILTER_OPTIONS}
                    placeholder="全部状态"
                    value={appliedFilter.status}
                  />
                </div>

                <div className={styles.inlineField}>
                  <label className={styles.inlineLabel} htmlFor="task-evidence-session">
                    会话编号
                  </label>
                  <Input
                    allowClear
                    className={styles.sessionInput}
                    id="task-evidence-session"
                    onChange={(event) => setSessionInput(event.target.value)}
                    onClear={handleClearSessionInput}
                    placeholder="可选，精确匹配会话编号"
                    value={sessionInput}
                  />
                </div>

                <Button disabled={!hasAnyInputOrFilter} onClick={handleResetFilters} size="small">
                  重置
                </Button>

                {accountsQuery.isError && !taskErrorInfo ? (
                  <span className={styles.accountsHint}>
                    <span>近期活跃账号列表暂不可用</span>
                    <button
                      className={styles.textLinkBtn}
                      onClick={() => void accountsQuery.refetch()}
                      type="button"
                    >
                      重试
                    </button>
                  </span>
                ) : null}
              </div>
            </form>

            {/* 任务列表非 403 报错：中文解释 + 保留原始 error.code: error.message，同时重试失败查询 */}
            {taskErrorInfo ? (
              <Alert
                action={
                  <Button onClick={handleRetryFailedQueries} size="small">
                    重试
                  </Button>
                }
                description={
                  <div className={styles.errorBox}>
                    <span>{taskErrorInfo.summary}</span>
                    <code className={styles.errorCodeLine}>{taskErrorInfo.raw}</code>
                  </div>
                }
                showIcon
                title="任务列表加载失败"
                type="error"
              />
            ) : null}

            {/* 任务列表主视图：报错时不展示旧缓存也不退化为空态 */}
            {!taskErrorInfo && !hasAuthDenied ? (
              <section aria-label="任务执行列表" className={styles.tableCard}>
                <div className={styles.tableHeader}>
                  <div className={styles.tableTitleGroup}>
                    <h2 className={styles.tableTitle}>任务执行记录</h2>
                    {showTaskData ? (
                      <span className={`${styles.tableCount} wb-num`}>
                        {totalTasks > tasks.length
                          ? `显示 ${tasks.length} / 共 ${totalTasks} 条`
                          : `共 ${totalTasks} 条`}
                      </span>
                    ) : null}
                  </div>
                  <span className={styles.tableHint}>
                    按最近任务事件时间倒序 · 点击任意行或「查看证据」打开时间线
                  </span>
                </div>

                {taskQuery.isLoading ? (
                  <div className={styles.loadingBox} role="status">
                    <Spin />
                    <span>正在加载任务执行记录…</span>
                  </div>
                ) : tasks.length === 0 ? (
                  <div className={styles.emptyBox}>
                    <div aria-hidden="true" className={styles.emptyIconWrap}>
                      <Icon name="file" size={22} />
                    </div>
                    <h3 className={styles.emptyTitle}>
                      {hasActiveFilters ? '当前筛选条件下没有匹配的任务' : '租户下暂无任务执行记录'}
                    </h3>
                    <p className={styles.emptyDesc}>
                      {hasActiveFilters
                        ? '请检查账号关键词、执行状态或会话编号，也可以一键清空筛选恢复查看最近任务。'
                        : '当成员通过 AI 助手发起业务查询或操作后，脱敏的任务审计证据会自动汇总在此处。'}
                    </p>
                    <div className={styles.emptyActions}>
                      {hasActiveFilters ? (
                        <Button onClick={handleResetFilters} type="primary">
                          清空筛选
                        </Button>
                      ) : (
                        <Button onClick={handleRefreshAll}>重新加载</Button>
                      )}
                    </div>
                  </div>
                ) : (
                  <>
                    <div className={styles.tableWrap}>
                      <table className={styles.table}>
                        <thead>
                          <tr>
                            <th>执行时间</th>
                            <th>触发账号</th>
                            <th>调用能力</th>
                            <th>执行状态</th>
                            <th>结果 / 错误说明</th>
                            <th>事件数</th>
                            <th className={styles.actionCell}>操作</th>
                          </tr>
                        </thead>
                        <tbody>
                          {tasks.map((task) => {
                            const relative = formatRelativeTime(task.last_event_at);
                            const isRowSelected = task.task_id === selectedTaskId;
                            const accountCopyKey = `row-user-${task.task_id}`;

                            return (
                              <tr
                                className={`${styles.taskRow} ${isRowSelected ? styles.taskRowSelected : ''}`}
                                key={task.task_id}
                                onClick={() => selectTaskForDrawer(task)}
                              >
                                <td>
                                  <div
                                    className={styles.timeCell}
                                    title={formatFullDateTime(task.last_event_at)}
                                  >
                                    <span className={`${styles.timePrimary} wb-num`}>
                                      {formatCompactDateTime(task.last_event_at)}
                                    </span>
                                    {relative ? (
                                      <span className={styles.timeRelative}>{relative}</span>
                                    ) : null}
                                  </div>
                                </td>

                                <td>
                                  <AccountIdentity
                                    accountLabel={task.account_label}
                                    aiUserId={task.ai_user_id}
                                    copied={copiedKey === accountCopyKey}
                                    isCurrentUser={task.is_current_user}
                                    onCopy={() => handleCopy(accountCopyKey, task.ai_user_id)}
                                  />
                                </td>

                                <td>
                                  <div className={styles.capabilityCell}>
                                    {task.capability_name ? (
                                      <>
                                        <span className={styles.capabilityName}>
                                          {task.capability_name}
                                        </span>
                                        {task.capability_id ? (
                                          <span className={styles.monoSub}>
                                            {task.capability_id}
                                          </span>
                                        ) : null}
                                      </>
                                    ) : task.capability_id ? (
                                      <span className={styles.codeChip}>{task.capability_id}</span>
                                    ) : (
                                      <span className={styles.mutedText}>未指定能力</span>
                                    )}
                                  </div>
                                </td>

                                <td>{renderStatusBadge(task.status)}</td>

                                <td>{renderTaskResult(task)}</td>

                                <td>
                                  <span className={`${styles.eventCountBadge} wb-num`}>
                                    {task.event_count} 条
                                  </span>
                                </td>

                                <td className={styles.actionCell}>
                                  <Button
                                    onClick={(event) => {
                                      event.stopPropagation();
                                      selectTaskForDrawer(task);
                                    }}
                                    size="small"
                                  >
                                    查看证据
                                  </Button>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>

                    {totalTasks > tasks.length ? (
                      <div className={styles.tableFooter}>
                        <span>
                          当前展示最近 {tasks.length} 条（共匹配 {totalTasks} 条）；可通过账号、状态或会话编号缩小范围。
                        </span>
                        {canExpandLimit ? (
                          <Button onClick={handleExpandLimit} size="small">
                            展开至最近 100 条
                          </Button>
                        ) : null}
                      </div>
                    ) : null}
                  </>
                )}
              </section>
            ) : null}
          </>
        )}

        {/* 任务证据详情抽屉：身份待确认或列表权限报错时自动收起，不残留旧证据 */}
        <Drawer
          destroyOnHidden
          extra={
            drawerTab === 'evidence' ? (
              <div className={styles.drawerExtra}>
                <Switch
                  checked={showRawFieldNames}
                  id="task-evidence-raw-keys"
                  onChange={setShowRawFieldNames}
                  size="small"
                />
                <label htmlFor="task-evidence-raw-keys">显示原始字段名</label>
              </div>
            ) : null
          }
          onClose={() => {
            setSelectedTask(null);
            setDrawerTab('evidence');
          }}
          open={activeSelectedTask !== null}
          size={760}
          title="任务执行证据详情"
        >
          <div className={styles.drawerBody}>
            {activeSelectedTask ? (
              <section aria-label="任务摘要" className={styles.summaryCard}>
                <div className={styles.summaryTop}>
                  <div className={styles.summaryHeadline}>
                    <h3 className={styles.summaryCapName}>
                      {activeSelectedTask.capability_name ??
                        activeSelectedTask.capability_id ??
                        '未指定业务能力'}
                    </h3>
                    {activeSelectedTask.capability_name && activeSelectedTask.capability_id ? (
                      <span className={styles.monoSub}>{activeSelectedTask.capability_id}</span>
                    ) : null}
                  </div>
                  {renderStatusBadge(activeSelectedTask.status, true)}
                </div>

                <div className={styles.summaryGrid}>
                  <div className={styles.summaryCell}>
                    <span className={styles.summaryCellLabel}>触发账号</span>
                    <AccountIdentity
                      accountLabel={activeSelectedTask.account_label}
                      aiUserId={activeSelectedTask.ai_user_id}
                      copied={copiedKey === 'drawer-user'}
                      inline
                      isCurrentUser={activeSelectedTask.is_current_user}
                      onCopy={() => handleCopy('drawer-user', activeSelectedTask.ai_user_id)}
                    />
                  </div>

                  <div className={styles.summaryCell}>
                    <span className={styles.summaryCellLabel}>最近事件时间</span>
                    <div className={`${styles.summaryCellValue} wb-num`}>
                      <span>{formatFullDateTime(activeSelectedTask.last_event_at)}</span>
                      <span className={styles.mutedText}>
                        （共 {activeSelectedTask.event_count} 条）
                      </span>
                    </div>
                  </div>

                  <div className={styles.summaryCell}>
                    <span className={styles.summaryCellLabel}>任务编号</span>
                    <div className={styles.summaryCellValue}>
                      <span className={styles.codeChip}>{activeSelectedTask.task_id}</span>
                      <button
                        aria-label="复制任务编号"
                        className={styles.copyBtn}
                        data-copied={copiedKey === 'drawer-task' ? 'true' : 'false'}
                        onClick={() => handleCopy('drawer-task', activeSelectedTask.task_id)}
                        type="button"
                      >
                        <Icon name={copiedKey === 'drawer-task' ? 'check' : 'copy'} size={13} />
                        <span>{copiedKey === 'drawer-task' ? '已复制' : '复制'}</span>
                      </button>
                    </div>
                  </div>

                  <div className={styles.summaryCell}>
                    <span className={styles.summaryCellLabel}>会话编号</span>
                    <div className={styles.summaryCellValue}>
                      <span className={styles.codeChip}>{activeSelectedTask.session_id}</span>
                      <button
                        aria-label="复制会话编号"
                        className={styles.copyBtn}
                        data-copied={copiedKey === 'drawer-session' ? 'true' : 'false'}
                        onClick={() => handleCopy('drawer-session', activeSelectedTask.session_id)}
                        type="button"
                      >
                        <Icon name={copiedKey === 'drawer-session' ? 'check' : 'copy'} size={13} />
                        <span>{copiedKey === 'drawer-session' ? '已复制' : '复制'}</span>
                      </button>
                    </div>
                  </div>

                  {activeSelectedTask.error_code ? (
                    <div className={`${styles.summaryCell} ${styles.summaryCellFull}`}>
                      <span className={styles.summaryCellLabel}>错误说明</span>
                      <div className={styles.summaryCellValue}>
                        <span className={styles.errorReason}>
                          {errorCodeLabel(activeSelectedTask.error_code)}
                        </span>
                        <span className={`${styles.codeChip} ${styles.codeChipError}`}>
                          {activeSelectedTask.error_code}
                        </span>
                      </div>
                    </div>
                  ) : null}
                </div>
              </section>
            ) : null}

            {activeSelectedTask ? (
              <div aria-label="详情视图切换" className="wb-seg" role="tablist">
                <button
                  aria-selected={drawerTab === 'evidence'}
                  onClick={() => setDrawerTab('evidence')}
                  role="tab"
                  type="button"
                >
                  白名单证据
                </button>
                <button
                  aria-selected={drawerTab === 'trace-review'}
                  onClick={() => setDrawerTab('trace-review')}
                  role="tab"
                  type="button"
                >
                  Trace 分页与复查
                </button>
              </div>
            ) : null}

            {drawerTab === 'trace-review' && activeSelectedTask ? (
              <TraceStreamDrawerSection
                currentUserId={currentUser?.ai_user_id}
                onAddToComparison={upsertComparisonReport}
                onForbidden={handleTraceReviewForbidden}
                onOpenInWorkspace={openRunInWorkspace}
                sessionId={activeSelectedTask.session_id}
                taskId={activeSelectedTask.task_id}
              />
            ) : (
              <>
                {eventErrorInfo ? (
              <Alert
                action={
                  <Button onClick={() => void eventQuery.refetch()} size="small">
                    重试
                  </Button>
                }
                description={
                  <div className={styles.errorBox}>
                    <span>{eventErrorInfo.summary}</span>
                    <code className={styles.errorCodeLine}>{eventErrorInfo.raw}</code>
                  </div>
                }
                showIcon
                title="任务证据事件加载失败"
                type="error"
              />
            ) : null}

            {eventQuery.isLoading ? (
              <div className={styles.loadingBox} role="status">
                <Spin />
                <span>正在加载脱敏证据事件…</span>
              </div>
            ) : events.length > 0 ? (
              <section aria-label="执行证据时间线" className={styles.timelineSection}>
                <div className={styles.timelineSectionHead}>
                  <h3 className={styles.timelineSectionTitle}>
                    <span>执行证据时间线</span>
                    <span className={`${styles.tableCount} wb-num`}>{events.length} 条事件</span>
                  </h3>
                  <span className={styles.whitelistNote}>严格仅展示 18 项后端白名单字段</span>
                </div>

                {eventsTruncated && activeSelectedTask ? (
                  <div className={styles.truncationBanner} role="status">
                    当前展示最早 {events.length} 条事件（该任务共 {activeSelectedTask.event_count}{' '}
                    条）
                  </div>
                ) : null}

                <ol className={styles.timelineList}>
                  {events.map((event, index) => {
                    const visibleEvidence = EVIDENCE_FIELDS.filter(
                      (field) =>
                        event.evidence != null &&
                        Object.prototype.hasOwnProperty.call(event.evidence, field) &&
                        event.evidence[field] !== undefined &&
                        event.evidence[field] !== null,
                    );
                    const eventMeta = resolveEventMeta(event.event_type, event.evidence);

                    return (
                      <li className={styles.timelineItem} key={event.event_id}>
                        <div aria-hidden="true" className={styles.timelineRail}>
                          <span className={styles.timelineNode} data-tone={eventMeta.tone} />
                        </div>

                        <article className={styles.eventCard}>
                          <header className={styles.eventCardHead}>
                            <div className={styles.eventCardTitleWrap}>
                              <span className={styles.eventSeq}>#{index + 1}</span>
                              <span className={styles.eventTitle}>{eventMeta.label}</span>
                              {showRawFieldNames ? (
                                <span className={styles.codeChip}>{event.event_type}</span>
                              ) : null}
                            </div>
                            <time className={`${styles.eventTime} wb-num`}>
                              {formatFullDateTime(event.timestamp)}
                            </time>
                          </header>

                          <div className={styles.eventCardBody}>
                            {visibleEvidence.length > 0 ? (
                              visibleEvidence.map((field) => {
                                const fieldValue = event.evidence[field]!;
                                return (
                                  <div
                                    className={styles.evidenceRow}
                                    data-evidence-field={field}
                                    key={field}
                                  >
                                    <div className={styles.evidenceLabelWrap}>
                                      <span className={styles.evidenceLabel}>
                                        {EVIDENCE_FIELD_LABELS[field]}
                                      </span>
                                      {showRawFieldNames ? (
                                        <span className={styles.evidenceRawKey}>{field}</span>
                                      ) : null}
                                    </div>
                                    <div className={styles.evidenceValueWrap}>
                                      {renderEvidenceValue(field, fieldValue, showRawFieldNames)}
                                    </div>
                                  </div>
                                );
                              })
                            ) : (
                              <span className={styles.eventEmptyMeta}>无附加白名单证据字段</span>
                            )}
                          </div>

                          {showRawFieldNames ? (
                            <footer className={styles.eventFoot}>
                              <span>事件标识</span>
                              <span className={styles.codeChip}>{event.event_id}</span>
                            </footer>
                          ) : null}
                        </article>
                      </li>
                    );
                  })}
                </ol>
              </section>
            ) : (
              !eventErrorInfo && (
                <div className={styles.emptyBox}>
                  <div aria-hidden="true" className={styles.emptyIconWrap}>
                    <Icon name="clock" size={20} />
                  </div>
                  <h3 className={styles.emptyTitle}>任务不存在或暂无事件</h3>
                  <p className={styles.emptyDesc}>
                    该任务可能尚未产生可审计的事件记录，或已被清理归档。
                  </p>
                </div>
              )
            )}
              </>
            )}
          </div>
        </Drawer>
      </div>
    </PageFrame>
  );
}
