import { useEffect, useRef, useState } from 'react';
import { Button, Popconfirm, Switch, Tag } from 'antd';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ApiError } from '../../api/mutator';
import { currentIdentityPending, useIdentityUnconfirmed } from '../../app/identity';
import { randomUuid } from '../../shared/lib/randomUuid';
import { PageFrame } from '../../shared/ui/PageFrame';
import { useAuthStore } from '../../stores/authStore';
import {
  ackScheduleRun,
  createSchedule,
  deleteSchedule,
  getScheduleOptions,
  isRunBlockingDelete,
  isRunInFlight,
  listScheduleNotifications,
  listScheduleRuns,
  listSchedules,
  runScheduleNow,
  toggleSchedule,
  updateSchedule,
} from './api';
import type {
  AIScheduleRunView,
  AIScheduleView,
  AIScheduleWriteRequest,
  IMStatus,
  InAppStatus,
  RunStatus,
  TargetType,
} from './api';
import { ScheduleFormModal } from './ScheduleFormModal';
import styles from './AISchedulesPage.module.css';

const WEEKDAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

const TARGET_LABELS: Record<TargetType, string> = {
  work_dispatch_progress: '交办进度核查',
  zhzx_duty_status: '指挥中心值班核查',
  user_skill: '我的功能核查',
};

const RUN_STATUS_META: Record<RunStatus, { label: string; color: string }> = {
  queued: { label: '排队中', color: 'processing' },
  running: { label: '巡检中', color: 'processing' },
  ok: { label: '核查正常', color: 'success' },
  issue_detected: { label: '发现待处理项', color: 'warning' },
  credential_invalid: { label: '凭据失效需重绑', color: 'error' },
  failed: { label: '执行失败', color: 'error' },
  cancelled: { label: '已取消', color: 'default' },
};

const IN_APP_LABELS: Record<InAppStatus, string> = {
  not_needed: '无需站内提醒',
  delivered: '站内已送达（待知悉）',
  acknowledged: '已知悉',
};

const IM_STATUS_META: Record<IMStatus, { label: string; color?: string }> = {
  not_needed: { label: '未启用/无需发送' },
  sending: { label: 'IM 发送中', color: 'processing' },
  sent: { label: 'IM 平台已受理', color: 'success' },
  failed: { label: 'IM 发送失败', color: 'error' },
  skipped_unconfigured: { label: 'IM 未配置已跳过', color: 'default' },
  unknown: { label: 'IM 结果待核实（不重发）', color: 'warning' },
};

const RUN_ERROR_LABELS: Record<string, string> = {
  credential_invalid: '目标账号未绑定或凭据已失效，请重新绑定。',
  zhzx_partial_permission: '当前账号缺少部分模块查看权限。',
  zhzx_not_configured: '指挥中心查询暂未配置。',
  zhzx_timeout: '指挥中心查询超时。',
  zhzx_upstream_error: '指挥中心暂不可用。',
  zhzx_protocol_error: '指挥中心返回格式异常。',
  user_skill_unavailable: '关联功能不可用或已删除。',
  user_skill_changed: '关联功能已更新，请重新编辑保存。',
  user_skill_export_unsupported: '该功能不支持后台定时核查。',
  needs_input: '关联功能缺少必要输入项。',
  check_failed: '业务核查条件命中。',
  user_skill_run_failed: '查询未能完整执行。',
  worker_interrupted: '后台执行中断，请稍后重试。',
  ai_schedule_check_failed: '核查执行异常。',
};

const IM_ERROR_LABELS: Record<string, string> = {
  im_action_changed: '提醒配置已变更，已停止发送',
  im_binding_changed: 'IM 绑定或授权已变更，已停止发送',
  im_unconfigured: '未配置 IM 投递',
  im_delivery_rejected: 'IM 平台拒绝投递',
  im_delivery_target_changed: '收件目标校验未通过',
  im_bot_identity_changed: '提醒发送端身份未通过校验',
  im_bot_identity_unavailable: '无法连接 IM 服务',
  im_send_unknown: '发送结果待核实',
  worker_interrupted: '发送中断，结果待核实',
};

type Notice = { tone: 'ok' | 'warn' | 'error'; text: string };
type PendingRunNow = { scheduleId: string; key: string };
const EMPTY_SCHEDULES: AIScheduleView[] = [];

function formatBeijingTime(value: string | null): string {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

function scheduleCycleText(item: AIScheduleView): string {
  if (item.frequency === 'daily') return `每日 ${item.run_time}（北京时间）`;
  const days = item.weekdays.map((day) => WEEKDAYS[day - 1] ?? `周${day}`).join('、');
  return `每${days} ${item.run_time}（北京时间）`;
}

function targetDetailText(item: AIScheduleView): string {
  if (item.target_type === 'work_dispatch_progress') {
    const kw = typeof item.target_config.keyword === 'string' ? item.target_config.keyword : '';
    return kw ? `关键词「${kw}」` : '全部在办交办';
  }
  if (item.target_type === 'zhzx_duty_status') {
    const unit = typeof item.target_config.unit === 'string' ? item.target_config.unit : '';
    return unit ? `单位「${unit}」` : '本人可见范围';
  }
  const version = item.target_config.skill_version;
  return typeof version === 'number' ? `版本 v${version}` : '已选个人功能';
}

function channelText(item: AIScheduleView): string {
  const parts: string[] = [];
  if (item.notify_in_app) parts.push('站内提醒');
  if (item.notify_im) {
    parts.push(`IM 单聊 → ${item.im_recipient_display_name ?? '已授权接收人'}`);
  }
  return parts.join(' + ') || '未配置';
}

function runSummaryFallback(run: AIScheduleRunView): string {
  if (run.summary) return run.summary;
  if (run.status === 'cancelled') return '已取消执行。';
  if (run.status === 'queued') return '已入队，等待后台执行…';
  if (run.status === 'running') return '后台巡检执行中…';
  return '—';
}

function terminalRunNotice(run: AIScheduleRunView): Notice {
  if (run.status === 'credential_invalid') {
    return { tone: 'error', text: '试跑完成：目标系统凭据失效，已发送站内重绑提醒，未外发 IM。' };
  }
  if (run.status === 'failed') {
    const detail = run.error_code
      ? (RUN_ERROR_LABELS[run.error_code] ?? '请查看运行记录。')
      : '请查看运行记录。';
    return { tone: 'error', text: `试跑执行失败：${detail}` };
  }
  if (run.status === 'cancelled') {
    return { tone: 'warn', text: '试跑已取消执行。' };
  }
  return { tone: 'ok', text: `试跑完成：${RUN_STATUS_META[run.status].label}。` };
}

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    if (error.status === 404) return '该规则或记录不存在，列表已刷新。';
    if (error.code === 'ai_schedule_run_in_progress') {
      return '该规则存在运行中或发送中的任务，暂不可删除（在途消息无法撤回）。';
    }
    if (error.message) return error.message;
  }
  return fallback;
}

/**
 * AI 定时巡检与主动提醒：本人私有规则，按北京时间每日/每周由后台定时核查并发送提醒。
 * 路由层已由 GenerationKeyed 按登录代次重挂；身份复核期间停止读写并收起弹窗与重试入口。
 */
export default function AISchedulesPage() {
  const generation = useAuthStore((state) => state.generation);
  const paused = useIdentityUnconfirmed();
  const queryClient = useQueryClient();

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [modalState, setModalState] = useState<{
    open: boolean;
    editing: AIScheduleView | null;
    session: number;
  }>({ open: false, editing: null, session: 0 });
  const [notice, setNotice] = useState<Notice | null>(null);
  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [runningId, setRunningId] = useState<string | null>(null);
  const [retryRunNow, setRetryRunNow] = useState<PendingRunNow | null>(null);
  const [watchedRun, setWatchedRun] = useState<{ scheduleId: string; runId: string } | null>(null);
  const [ackingRunId, setAckingRunId] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const prevInFlightRef = useRef(false);
  const modalSessionRef = useRef(0);
  const selectionSeqRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const canActNow = () =>
    mountedRef.current &&
    currentIdentityPending() === null &&
    useAuthStore.getState().generation === generation;

  const isCurrentGen = () => mountedRef.current && useAuthStore.getState().generation === generation;

  const schedulesKey = ['ai-schedules', 'list', generation] as const;
  const optionsKey = ['ai-schedules', 'options', generation] as const;
  const notificationsKey = ['ai-schedules', 'notifications', generation] as const;

  const schedulesQuery = useQuery({
    queryKey: schedulesKey,
    queryFn: ({ signal }) => listSchedules(signal),
    enabled: !paused,
    refetchOnWindowFocus: false,
    refetchInterval: (query) => {
      if (paused) return false;
      if (watchedRun !== null) return 1500;
      const items = query.state.data?.items ?? [];
      return items.some((item) => isRunInFlight(item.latest_run)) ? 1500 : false;
    },
  });

  const optionsQuery = useQuery({
    queryKey: optionsKey,
    queryFn: ({ signal }) => getScheduleOptions(signal),
    enabled: !paused,
    refetchOnWindowFocus: false,
  });

  const notificationsQuery = useQuery({
    queryKey: notificationsKey,
    queryFn: ({ signal }) => listScheduleNotifications(signal),
    enabled: !paused,
    refetchOnWindowFocus: false,
  });

  const schedules = schedulesQuery.data?.items ?? EMPTY_SCHEDULES;
  const activeSelectedId =
    selectedId !== null && schedules.some((item) => item.schedule_id === selectedId)
      ? selectedId
      : (schedules[0]?.schedule_id ?? null);
  const selectedSchedule =
    schedules.find((item) => item.schedule_id === activeSelectedId) ?? null;

  const runsKey = ['ai-schedules', 'runs', generation, activeSelectedId] as const;
  const runsQuery = useQuery({
    queryKey: runsKey,
    queryFn: ({ signal }) => listScheduleRuns(activeSelectedId!, 20, signal),
    enabled: !paused && activeSelectedId !== null,
    refetchOnWindowFocus: false,
    refetchInterval: (query) => {
      if (paused) return false;
      if (watchedRun !== null && watchedRun.scheduleId === activeSelectedId) return 1500;
      const items = query.state.data?.items ?? [];
      return items.some((run) => isRunInFlight(run)) ? 1500 : false;
    },
  });

  const hasInFlight =
    schedules.some((item) => isRunInFlight(item.latest_run)) ||
    (runsQuery.data?.items ?? []).some((run) => isRunInFlight(run));

  useEffect(() => {
    if (paused || watchedRun === null) return;
    const matchedFromRuns =
      activeSelectedId === watchedRun.scheduleId
        ? (runsQuery.data?.items ?? []).find((run) => run.run_id === watchedRun.runId)
        : undefined;
    const ownerRule = schedules.find((item) => item.schedule_id === watchedRun.scheduleId);
    const matchedFromLatest =
      ownerRule?.latest_run?.run_id === watchedRun.runId ? ownerRule.latest_run : undefined;
    const tracked = matchedFromRuns ?? matchedFromLatest;

    if (tracked !== undefined && !isRunInFlight(tracked)) {
      setWatchedRun(null);
      setNotice(terminalRunNotice(tracked));
      void queryClient.invalidateQueries({ queryKey: ['ai-schedules', 'notifications', generation] });
      void queryClient.invalidateQueries({ queryKey: ['ai-schedules', 'list', generation] });
      void queryClient.invalidateQueries({
        queryKey: ['ai-schedules', 'runs', generation, watchedRun.scheduleId],
      });
      return;
    }

    if (schedulesQuery.isSuccess) {
      if (ownerRule === undefined) {
        setWatchedRun(null);
      } else if (
        ownerRule.latest_run !== null &&
        ownerRule.latest_run.run_id !== watchedRun.runId &&
        !isRunInFlight(ownerRule.latest_run)
      ) {
        setWatchedRun(null);
        setNotice({ tone: 'ok', text: '试跑已完成，请查看最新运行记录与提醒状态。' });
        void queryClient.invalidateQueries({
          queryKey: ['ai-schedules', 'notifications', generation],
        });
        void queryClient.invalidateQueries({
          queryKey: ['ai-schedules', 'runs', generation, watchedRun.scheduleId],
        });
      }
    }
  }, [
    activeSelectedId,
    generation,
    paused,
    queryClient,
    runsQuery.data?.items,
    schedules,
    schedulesQuery.isSuccess,
    watchedRun,
  ]);

  useEffect(() => {
    if (paused) return;
    if (prevInFlightRef.current && !hasInFlight) {
      void queryClient.invalidateQueries({
        queryKey: ['ai-schedules', 'notifications', generation],
      });
      if (activeSelectedId !== null) {
        void queryClient.invalidateQueries({
          queryKey: ['ai-schedules', 'runs', generation, activeSelectedId],
        });
      }
    }
    prevInFlightRef.current = hasInFlight;
  }, [activeSelectedId, generation, hasInFlight, paused, queryClient]);

  const refreshAll = (targetScheduleId?: string | null) => {
    if (!canActNow()) return;
    void queryClient.invalidateQueries({ queryKey: schedulesKey });
    void queryClient.invalidateQueries({ queryKey: optionsKey });
    void queryClient.invalidateQueries({ queryKey: notificationsKey });
    const runsTargetId = targetScheduleId === undefined ? activeSelectedId : targetScheduleId;
    if (runsTargetId !== null) {
      void queryClient.invalidateQueries({
        queryKey: ['ai-schedules', 'runs', generation, runsTargetId],
      });
    }
  };

  const selectSchedule = (scheduleId: string | null) => {
    selectionSeqRef.current += 1;
    setSelectedId(scheduleId);
    setRetryRunNow((current) =>
      current !== null && current.scheduleId !== scheduleId ? null : current,
    );
  };

  const saveMutation = useMutation({
    mutationFn: ({
      id,
      body,
    }: {
      id: string | null;
      body: AIScheduleWriteRequest;
      modalSession: number;
    }) => {
      if (!canActNow()) {
        return Promise.reject(new ApiError(409, 'identity_unconfirmed', '请等待登录身份确认后再提交。'));
      }
      return id === null ? createSchedule(body) : updateSchedule(id, body);
    },
    onSuccess: (saved, variables) => {
      if (!isCurrentGen()) return;
      setModalState((current) =>
        current.session === variables.modalSession
          ? { open: false, editing: null, session: current.session }
          : current,
      );
      selectSchedule(saved.schedule_id);
      setNotice({
        tone: 'ok',
        text: variables.id === null ? '定时巡检规则已创建。' : '定时巡检规则已更新。',
      });
      refreshAll(saved.schedule_id);
    },
  });

  const toggleMutation = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => {
      if (!canActNow()) {
        return Promise.reject(new ApiError(409, 'identity_unconfirmed', '请等待登录身份确认后再操作。'));
      }
      return toggleSchedule(id, enabled);
    },
    onMutate: ({ id }) => {
      setTogglingId(id);
      setNotice(null);
    },
    onSuccess: (updated) => {
      if (!isCurrentGen()) return;
      setNotice({
        tone: 'ok',
        text: updated.enabled ? '规则已启用，将按下一计划时刻执行。' : '规则已停用，不再定时触发。',
      });
      refreshAll();
    },
    onError: (error) => {
      if (!isCurrentGen()) return;
      setNotice({ tone: 'error', text: errorMessage(error, '启停操作失败，请稍后重试。') });
      if (error instanceof ApiError && error.status === 404) refreshAll();
    },
    onSettled: () => {
      if (isCurrentGen()) setTogglingId(null);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (id: string) => {
      if (!canActNow()) {
        return Promise.reject(new ApiError(409, 'identity_unconfirmed', '请等待登录身份确认后再删除。'));
      }
      return deleteSchedule(id);
    },
    onSuccess: (_, id) => {
      if (!isCurrentGen()) return;
      if (selectedId === id) selectSchedule(null);
      if (retryRunNow?.scheduleId === id) setRetryRunNow(null);
      if (watchedRun?.scheduleId === id) setWatchedRun(null);
      setNotice({ tone: 'ok', text: '定时巡检规则已删除。' });
      refreshAll(null);
    },
    onError: (error, id) => {
      if (!isCurrentGen()) return;
      setNotice({ tone: 'error', text: errorMessage(error, '删除失败，请稍后重试。') });
      if (error instanceof ApiError && (error.status === 404 || error.status === 409)) {
        refreshAll(id);
      }
    },
  });

  const triggerRunNow = async (scheduleId: string) => {
    if (!canActNow()) {
      setNotice({ tone: 'error', text: '请等待登录身份确认后再发起试跑。' });
      return;
    }
    const key = retryRunNow?.scheduleId === scheduleId ? retryRunNow.key : randomUuid();
    selectSchedule(scheduleId);
    const seq = selectionSeqRef.current;
    setRunningId(scheduleId);
    setNotice(null);
    try {
      const run = await runScheduleNow(scheduleId, key);
      if (!isCurrentGen()) return;
      setRetryRunNow((current) => (current?.scheduleId === scheduleId ? null : current));
      if (isRunInFlight(run)) {
        setWatchedRun({ scheduleId, runId: run.run_id });
        setNotice({ tone: 'warn', text: '已提交后台试跑，正在等待执行完成，结果将自动刷新。' });
      } else {
        setWatchedRun(null);
        setNotice(terminalRunNotice(run));
      }
      refreshAll(scheduleId);
    } catch (error) {
      if (!isCurrentGen()) return;
      if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
        setRetryRunNow((current) => (current?.scheduleId === scheduleId ? null : current));
      } else if (selectionSeqRef.current === seq) {
        setRetryRunNow({ scheduleId, key });
      }
      setNotice({ tone: 'error', text: errorMessage(error, '触发试跑失败，请重试。') });
      if (error instanceof ApiError && error.status === 404) refreshAll(scheduleId);
    } finally {
      if (isCurrentGen()) setRunningId(null);
    }
  };

  const ackMutation = useMutation({
    mutationFn: (runId: string) => {
      if (!canActNow()) {
        return Promise.reject(new ApiError(409, 'identity_unconfirmed', '请等待登录身份确认后再操作。'));
      }
      return ackScheduleRun(runId);
    },
    onMutate: (runId) => {
      setAckingRunId(runId);
      setNotice(null);
    },
    onSuccess: () => {
      if (!isCurrentGen()) return;
      setNotice({ tone: 'ok', text: '已确认知悉该条站内提醒。' });
      refreshAll();
    },
    onError: (error) => {
      if (!isCurrentGen()) return;
      setNotice({ tone: 'error', text: errorMessage(error, '确认失败，请稍后重试。') });
      refreshAll();
    },
    onSettled: () => {
      if (isCurrentGen()) setAckingRunId(null);
    },
  });

  const openCreateModal = () => {
    if (!canActNow()) return;
    setNotice(null);
    modalSessionRef.current += 1;
    setModalState({ open: true, editing: null, session: modalSessionRef.current });
  };

  const openEditModal = (item: AIScheduleView) => {
    if (!canActNow()) return;
    setNotice(null);
    modalSessionRef.current += 1;
    setModalState({ open: true, editing: item, session: modalSessionRef.current });
  };

  const unreadItems = notificationsQuery.data?.items ?? [];

  return (
    <PageFrame
      actions={
        <div className={styles.actionsWrap}>
          <Link className="wb-btn wb-btn-quiet" to="/apps">
            返回软件中心
          </Link>
          <Button
            disabled={paused}
            loading={schedulesQuery.isFetching || notificationsQuery.isFetching}
            onClick={() => refreshAll()}
          >
            重新读取
          </Button>
          <Button disabled={paused} onClick={openCreateModal} type="primary">
            新建巡检规则
          </Button>
        </div>
      }
      title="AI 定时巡检"
    >
      <div className={styles.page}>
        <p className={styles.intro}>
          本人私有的定时核查规则：按北京时间每日或每周自动核查交办进度、指挥中心值班填报或「我的功能」，仅在本人授权渠道发送固定脱敏提醒，不代替本人提交任何业务审批。
        </p>

        {paused ? (
          <div className={styles.stateCard} role="status">
            确认登录身份后再显示定时巡检规则。
          </div>
        ) : null}

        {!paused && notice !== null ? (
          <div className={styles.notice} data-tone={notice.tone} role="status">
            <span>{notice.text}</span>
          </div>
        ) : null}

        {/* 未读站内提醒通知区 */}
        {!paused && notificationsQuery.isError ? (
          <div className={`${styles.stateCard} ${styles.stateError}`} role="alert">
            <span>站内提醒暂时无法读取，请点击重试。</span>
            <Button onClick={() => void notificationsQuery.refetch()} size="small">
              重试
            </Button>
          </div>
        ) : null}

        {!paused && unreadItems.length > 0 ? (
          <section aria-label="未读站内提醒" className={styles.inbox}>
            <div className={styles.inboxHead}>
              <h2 className={styles.inboxTitle}>待知悉的站内提醒</h2>
              <span className={styles.sealBadge}>{unreadItems.length}</span>
            </div>
            <ul className={styles.inboxList}>
              {unreadItems.map((run) => {
                const statusMeta = RUN_STATUS_META[run.status];
                const imMeta = IM_STATUS_META[run.im_status];
                return (
                  <li className={styles.inboxItem} key={run.run_id}>
                    <div className={styles.inboxBody}>
                      <div className={styles.inboxMeta}>
                        <strong>{run.schedule_name ?? '定时巡检规则'}</strong>
                        <Tag color={statusMeta.color}>{statusMeta.label}</Tag>
                        {run.data_date ? <span>数据日期 {run.data_date}</span> : null}
                        <span>{formatBeijingTime(run.finished_at ?? run.created_at)}</span>
                        {run.im_status !== 'not_needed' ? (
                          <Tag color={imMeta.color}>{imMeta.label}</Tag>
                        ) : null}
                      </div>
                      <p className={styles.inboxSummary}>{run.summary || '巡检已完成，请核对详情。'}</p>
                    </div>
                    <div className={styles.inboxActions}>
                      {run.status === 'credential_invalid' ? (
                        <Link className="wb-btn wb-btn-quiet wb-btn-sm" to="/apps">
                          前往绑定账号
                        </Link>
                      ) : null}
                      <Button
                        loading={ackingRunId === run.run_id}
                        onClick={() => ackMutation.mutate(run.run_id)}
                        size="small"
                        type="primary"
                      >
                        已知悉
                      </Button>
                    </div>
                  </li>
                );
              })}
            </ul>
          </section>
        ) : null}

        {/* 规则列表：加载 / 出错 / 空态 / 数据 */}
        {!paused && schedulesQuery.isLoading ? (
          <div className={styles.stateCard} role="status">
            正在读取定时巡检规则…
          </div>
        ) : null}

        {!paused && schedulesQuery.isError ? (
          <div className={`${styles.stateCard} ${styles.stateError}`} role="alert">
            <span>{errorMessage(schedulesQuery.error, '定时巡检规则读取失败，请稍后重试。')}</span>
            <Button onClick={() => void schedulesQuery.refetch()} size="small">
              重试
            </Button>
          </div>
        ) : null}

        {!paused && schedulesQuery.isSuccess && schedules.length === 0 ? (
          <div className={styles.stateCard}>
            <span>还没有配置定时巡检规则。点击「新建巡检规则」设置第一条自动核查任务。</span>
            <Button onClick={openCreateModal} type="primary">
              新建巡检规则
            </Button>
          </div>
        ) : null}

        {!paused && schedulesQuery.isSuccess && schedules.length > 0 ? (
          <ul aria-label="定时巡检规则列表" className={styles.list}>
            {schedules.map((item) => {
              const latest = item.latest_run;
              const latestMeta = latest ? RUN_STATUS_META[latest.status] : null;
              const isSelected = item.schedule_id === activeSelectedId;
              const blocksDelete = isRunBlockingDelete(latest);
              const hasRetryForThis = retryRunNow?.scheduleId === item.schedule_id;
              return (
                <li
                  className={`${styles.card} ${isSelected ? styles.cardSelected : ''}`}
                  key={item.schedule_id}
                >
                  <div className={styles.cardHead}>
                    <div className={styles.cardTitleGroup}>
                      <div className={styles.cardTitleRow}>
                        <h2 className={styles.cardName}>{item.name}</h2>
                        <Tag color="blue">{TARGET_LABELS[item.target_type]}</Tag>
                        <Tag color={item.enabled ? 'green' : 'default'}>
                          {item.enabled ? '已启用' : '已停用'}
                        </Tag>
                        {latestMeta ? <Tag color={latestMeta.color}>最近：{latestMeta.label}</Tag> : null}
                      </div>
                    </div>
                    <Switch
                      aria-label={`启停规则 ${item.name}`}
                      checked={item.enabled}
                      checkedChildren="启用"
                      loading={togglingId === item.schedule_id}
                      onChange={(checked) =>
                        toggleMutation.mutate({ id: item.schedule_id, enabled: checked })
                      }
                      unCheckedChildren="停用"
                    />
                  </div>

                  <div className={styles.cardMetaGrid}>
                    <div className={styles.metaCell}>
                      <span className={styles.metaLabel}>执行周期</span>
                      <span className={styles.metaValue}>{scheduleCycleText(item)}</span>
                    </div>
                    <div className={styles.metaCell}>
                      <span className={styles.metaLabel}>下次计划执行</span>
                      <span className={`${styles.metaValue} wb-num`}>
                        {item.enabled ? formatBeijingTime(item.next_run_at) : '已停用'}
                      </span>
                    </div>
                    <div className={styles.metaCell}>
                      <span className={styles.metaLabel}>核查范围</span>
                      <span className={styles.metaValue}>{targetDetailText(item)}</span>
                    </div>
                    <div className={styles.metaCell}>
                      <span className={styles.metaLabel}>提醒渠道</span>
                      <span className={styles.metaValue}>{channelText(item)}</span>
                    </div>
                  </div>

                  {latest ? (
                    <div className={styles.latestBar}>
                      <span>
                        最近运行：{formatBeijingTime(latest.finished_at ?? latest.started_at ?? latest.created_at)}
                      </span>
                      {latest.data_date ? <span>数据日期：{latest.data_date}</span> : null}
                      <span>{runSummaryFallback(latest)}</span>
                    </div>
                  ) : null}

                  <div className={styles.cardFooter}>
                    <div className={styles.runNowGroup}>
                      <Button
                        disabled={runningId !== null}
                        loading={runningId === item.schedule_id}
                        onClick={() => void triggerRunNow(item.schedule_id)}
                        size="small"
                        type="primary"
                      >
                        {hasRetryForThis ? '重试原试跑' : '立即试跑一次'}
                      </Button>
                      <span className={styles.runNowHint}>
                        {hasRetryForThis
                          ? '上次试跑结果未确认，将复用原请求键重试避免重复发送'
                          : '按当前规则执行核查并发送已勾选提醒'}
                      </span>
                    </div>

                    <div className={styles.cardButtons}>
                      <Button
                        onClick={() => selectSchedule(item.schedule_id)}
                        size="small"
                        type={isSelected ? 'default' : 'text'}
                      >
                        {isSelected ? '正在查看运行记录' : '运行记录'}
                      </Button>
                      <Button onClick={() => openEditModal(item)} size="small">
                        编辑
                      </Button>
                      <Popconfirm
                        cancelText="取消"
                        description={
                          blocksDelete
                            ? '当前存在运行中或发送中的任务，请等待结束后再删除。'
                            : '删除后该规则及历史运行记录将被移除（未开始的排队任务将自动取消），确认删除？'
                        }
                        okButtonProps={{ danger: true, disabled: blocksDelete }}
                        okText="删除"
                        onConfirm={() => deleteMutation.mutate(item.schedule_id)}
                        title={`删除「${item.name}」？`}
                      >
                        <Button danger disabled={deleteMutation.isPending} size="small">
                          删除
                        </Button>
                      </Popconfirm>
                    </div>
                  </div>
                </li>
              );
            })}
          </ul>
        ) : null}

        {/* 最近运行记录与送达留痕面板 */}
        {!paused && selectedSchedule !== null ? (
          <section aria-label="最近运行记录" className={styles.runsPanel}>
            <div className={styles.runsHead}>
              <h2 className={styles.runsTitle}>
                最近运行与提醒送达记录 · {selectedSchedule.name}
              </h2>
              <Button
                loading={runsQuery.isFetching}
                onClick={() => void runsQuery.refetch()}
                size="small"
              >
                刷新记录
              </Button>
            </div>

            {runsQuery.isLoading ? (
              <p className={styles.intro} role="status">
                正在读取运行记录…
              </p>
            ) : runsQuery.isError ? (
              <div className={`${styles.stateCard} ${styles.stateError}`} role="alert">
                <span>运行记录读取失败，请重试。</span>
                <Button onClick={() => void runsQuery.refetch()} size="small">
                  重试
                </Button>
              </div>
            ) : (runsQuery.data?.items.length ?? 0) === 0 ? (
              <p className={styles.intro}>该规则尚无运行记录，可等待到点自动触发或点击「立即试跑一次」。</p>
            ) : (
              <div className={styles.runTableWrap}>
                <table className={styles.runTable}>
                  <thead>
                    <tr>
                      <th>触发时间</th>
                      <th>方式</th>
                      <th>核查状态</th>
                      <th>核查结论</th>
                      <th>站内提醒</th>
                      <th>IM 送达状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {runsQuery.data!.items.map((run) => {
                      const statusMeta = RUN_STATUS_META[run.status];
                      const imMeta = IM_STATUS_META[run.im_status];
                      const runReason =
                        run.error_code && run.status !== 'ok' && run.status !== 'issue_detected'
                          ? (RUN_ERROR_LABELS[run.error_code] ?? '请稍后重试或核对账号配置')
                          : null;
                      const imReason = run.im_error_code
                        ? (IM_ERROR_LABELS[run.im_error_code] ?? '请检查 IM 绑定与配置')
                        : null;
                      return (
                        <tr key={run.run_id}>
                          <td className="wb-num">
                            {formatBeijingTime(run.scheduled_for ?? run.created_at)}
                            {run.data_date ? (
                              <span className={styles.subLine}>数据日期 {run.data_date}</span>
                            ) : null}
                          </td>
                          <td>{run.trigger_source === 'scheduled' ? '定时触发' : '手动试跑'}</td>
                          <td>
                            <Tag color={statusMeta.color}>{statusMeta.label}</Tag>
                            {runReason ? <span className={styles.subLine}>{runReason}</span> : null}
                          </td>
                          <td className={styles.runSummaryCell}>{runSummaryFallback(run)}</td>
                          <td>
                            {IN_APP_LABELS[run.in_app_status]}
                            {run.in_app_status === 'delivered' ? (
                              <span className={styles.subLine}>
                                <Button
                                  loading={ackingRunId === run.run_id}
                                  onClick={() => ackMutation.mutate(run.run_id)}
                                  size="small"
                                  type="link"
                                >
                                  标为已知悉
                                </Button>
                              </span>
                            ) : run.acknowledged_at ? (
                              <span className={styles.subLine}>
                                {formatBeijingTime(run.acknowledged_at)}
                              </span>
                            ) : null}
                          </td>
                          <td>
                            <Tag color={imMeta.color}>{imMeta.label}</Tag>
                            {imReason ? <span className={styles.subLine}>{imReason}</span> : null}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        ) : null}
      </div>

      {modalState.open ? (
        <ScheduleFormModal
          editing={modalState.editing}
          key={modalState.session}
          onCancel={() =>
            setModalState((current) => ({ ...current, open: false, editing: null }))
          }
          onRetryOptions={() => void optionsQuery.refetch()}
          onSubmit={async (body) => {
            await saveMutation.mutateAsync({
              id: modalState.editing?.schedule_id ?? null,
              body,
              modalSession: modalState.session,
            });
          }}
          options={optionsQuery.data}
          optionsError={optionsQuery.isError}
          optionsLoading={optionsQuery.isLoading}
          paused={paused}
          saving={saveMutation.isPending}
        />
      ) : null}
    </PageFrame>
  );
}
