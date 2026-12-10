import { useEffect, useRef, useState } from 'react';
import { Button, Popconfirm, Switch, Tag } from 'antd';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ApiError } from '../../api/mutator';
import { useIdentityUnconfirmed } from '../../app/identity';
import { randomUuid } from '../../shared/lib/randomUuid';
import { PageFrame } from '../../shared/ui/PageFrame';
import { useAuthStore } from '../../stores/authStore';
import {
  ackScheduleRun,
  createSchedule,
  deleteSchedule,
  getScheduleOptions,
  isRunInFlight,
  listScheduleNotifications,
  listScheduleRuns,
  listSchedules,
  runScheduleNow,
  toggleSchedule,
  updateSchedule,
} from './api';
import type {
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
  sent: { label: 'IM 已接收', color: 'success' },
  failed: { label: 'IM 发送失败', color: 'error' },
  skipped_unconfigured: { label: 'IM 未配置已跳过', color: 'default' },
  unknown: { label: 'IM 结果待核实（不重发）', color: 'warning' },
};

type Notice = { tone: 'ok' | 'warn' | 'error'; text: string };
type PendingRunNow = { scheduleId: string; key: string };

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
    const who = item.im_recipient_display_name ?? item.im_recipient_ai_user_id ?? '已授权对象';
    parts.push(`IM 单聊 → ${who}`);
  }
  return parts.join(' + ') || '未配置';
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
 * 身份复核期间停止取数，切换登录身份时按 generation 隔离所有缓存与回调。
 */
export default function AISchedulesPage() {
  const generation = useAuthStore((state) => state.generation);
  const unconfirmed = useIdentityUnconfirmed();
  return (
    <AISchedulesContent generation={generation} key={generation} paused={unconfirmed} />
  );
}

function AISchedulesContent({ generation, paused }: { generation: number; paused: boolean }) {
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [modalState, setModalState] = useState<{ open: boolean; editing: AIScheduleView | null }>({
    open: false,
    editing: null,
  });
  const [notice, setNotice] = useState<Notice | null>(null);
  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [runningId, setRunningId] = useState<string | null>(null);
  const [retryRunNow, setRetryRunNow] = useState<PendingRunNow | null>(null);
  const [ackingRunId, setAckingRunId] = useState<string | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const isCurrentGen = () => mountedRef.current && useAuthStore.getState().generation === generation;

  const schedulesKey = ['ai-schedules', generation] as const;
  const optionsKey = ['ai-schedules-options', generation] as const;
  const notificationsKey = ['ai-schedules-notifications', generation] as const;

  const schedulesQuery = useQuery({
    queryKey: schedulesKey,
    queryFn: ({ signal }) => listSchedules(signal),
    enabled: !paused,
    refetchOnWindowFocus: false,
    refetchInterval: (query) => {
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
    refetchInterval: () => {
      const items = schedulesQuery.data?.items ?? [];
      return items.some((item) => isRunInFlight(item.latest_run)) ? 2000 : false;
    },
  });

  const schedules = schedulesQuery.data?.items ?? [];
  const activeSelectedId =
    selectedId !== null && schedules.some((item) => item.schedule_id === selectedId)
      ? selectedId
      : (schedules[0]?.schedule_id ?? null);
  const selectedSchedule =
    schedules.find((item) => item.schedule_id === activeSelectedId) ?? null;

  const runsKey = ['ai-schedule-runs', generation, activeSelectedId] as const;
  const runsQuery = useQuery({
    queryKey: runsKey,
    queryFn: ({ signal }) => listScheduleRuns(activeSelectedId!, 20, signal),
    enabled: !paused && activeSelectedId !== null,
    refetchOnWindowFocus: false,
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      return items.some((run) => isRunInFlight(run)) ? 1500 : false;
    },
  });

  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: schedulesKey });
    void queryClient.invalidateQueries({ queryKey: notificationsKey });
    if (activeSelectedId !== null) {
      void queryClient.invalidateQueries({ queryKey: ['ai-schedule-runs', generation, activeSelectedId] });
    }
  };

  const saveMutation = useMutation({
    mutationFn: ({ id, body }: { id: string | null; body: AIScheduleWriteRequest }) =>
      id === null ? createSchedule(body) : updateSchedule(id, body),
    onSuccess: (saved, variables) => {
      if (!isCurrentGen()) return;
      setModalState({ open: false, editing: null });
      setSelectedId(saved.schedule_id);
      setNotice({
        tone: 'ok',
        text: variables.id === null ? '定时巡检规则已创建。' : '定时巡检规则已更新。',
      });
      refreshAll();
    },
  });

  const toggleMutation = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => toggleSchedule(id, enabled),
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
    mutationFn: (id: string) => deleteSchedule(id),
    onSuccess: (_, id) => {
      if (!isCurrentGen()) return;
      if (selectedId === id) setSelectedId(null);
      if (retryRunNow?.scheduleId === id) setRetryRunNow(null);
      setNotice({ tone: 'ok', text: '定时巡检规则已删除。' });
      refreshAll();
    },
    onError: (error) => {
      if (!isCurrentGen()) return;
      setNotice({ tone: 'error', text: errorMessage(error, '删除失败，请稍后重试。') });
      if (error instanceof ApiError && error.status === 404) refreshAll();
    },
  });

  const triggerRunNow = async (scheduleId: string, existingKey?: string) => {
    const key = existingKey ?? randomUuid();
    setRunningId(scheduleId);
    setSelectedId(scheduleId);
    setNotice(null);
    try {
      const run = await runScheduleNow(scheduleId, key);
      if (!isCurrentGen()) return;
      setRetryRunNow(null);
      if (isRunInFlight(run)) {
        setNotice({ tone: 'warn', text: '已提交后台试跑，正在等待执行完成，结果将自动刷新。' });
      } else if (run.status === 'credential_invalid') {
        setNotice({ tone: 'error', text: '试跑完成：目标系统凭据失效，已发送站内重绑提醒，未外发 IM。' });
      } else if (run.status === 'failed') {
        setNotice({ tone: 'error', text: `试跑执行失败（${run.error_code ?? 'unknown'}），请查看运行记录。` });
      } else {
        setNotice({ tone: 'ok', text: `试跑完成：${RUN_STATUS_META[run.status].label}。` });
      }
      refreshAll();
      void queryClient.invalidateQueries({ queryKey: ['ai-schedule-runs', generation, scheduleId] });
    } catch (error) {
      if (!isCurrentGen()) return;
      if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
        setRetryRunNow(null);
      } else {
        setRetryRunNow({ scheduleId, key });
      }
      setNotice({ tone: 'error', text: errorMessage(error, '触发试跑失败，请重试。') });
      if (error instanceof ApiError && error.status === 404) refreshAll();
    } finally {
      if (isCurrentGen()) setRunningId(null);
    }
  };

  const ackMutation = useMutation({
    mutationFn: (runId: string) => ackScheduleRun(runId),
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
    setNotice(null);
    setModalState({ open: true, editing: null });
  };

  const openEditModal = (item: AIScheduleView) => {
    setNotice(null);
    setModalState({ open: true, editing: item });
  };

  const unreadItems = notificationsQuery.data?.items ?? [];
  const defaultOptions = optionsQuery.data ?? {
    user_skills: [],
    zhzx_available: false,
    im_available: false,
    im_recipients: [],
  };

  return (
    <PageFrame
      actions={
        <>
          <Link className="wb-btn wb-btn-quiet" to="/apps">
            返回软件中心
          </Link>
          <Button
            disabled={paused}
            loading={schedulesQuery.isFetching || notificationsQuery.isFetching}
            onClick={refreshAll}
          >
            重新读取
          </Button>
          <Button disabled={paused || optionsQuery.isError} onClick={openCreateModal} type="primary">
            新建巡检规则
          </Button>
        </>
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

        {notice !== null ? (
          <div className={styles.notice} data-tone={notice.tone} role="status">
            <span>{notice.text}</span>
            {retryRunNow !== null && runningId === null ? (
              <Button
                onClick={() => void triggerRunNow(retryRunNow.scheduleId, retryRunNow.key)}
                size="small"
              >
                重试原试跑
              </Button>
            ) : null}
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
              const inFlight = isRunInFlight(latest);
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
                      <span>{latest.summary || '正在处理中…'}</span>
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
                        立即试跑一次
                      </Button>
                      <span className={styles.runNowHint}>按当前规则执行核查并发送已勾选提醒</span>
                    </div>

                    <div className={styles.cardButtons}>
                      <Button
                        onClick={() => setSelectedId(item.schedule_id)}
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
                          inFlight
                            ? '当前存在运行中或发送中的任务，请等待结束后再删除。'
                            : '删除后该规则及其历史运行记录将被移除，确认删除？'
                        }
                        okButtonProps={{ danger: true, disabled: inFlight }}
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
                            {run.error_code ? (
                              <span className={styles.subLine}>{run.error_code}</span>
                            ) : null}
                          </td>
                          <td className={styles.runSummaryCell}>{run.summary || '—'}</td>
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
                            {run.im_remote_message_id ? (
                              <span className={styles.subLine}>
                                消息 #{run.im_remote_message_id}
                              </span>
                            ) : null}
                            {run.im_error_code ? (
                              <span className={styles.subLine}>{run.im_error_code}</span>
                            ) : null}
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
          key={modalState.editing ? modalState.editing.schedule_id : 'new'}
          onCancel={() => setModalState({ open: false, editing: null })}
          onSubmit={async (body) => {
            await saveMutation.mutateAsync({
              id: modalState.editing?.schedule_id ?? null,
              body,
            });
          }}
          open={modalState.open}
          options={defaultOptions}
          saving={saveMutation.isPending}
        />
      ) : null}
    </PageFrame>
  );
}
