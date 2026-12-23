import { Fragment, memo, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties, DragEvent, ReactNode } from 'react';
import { Modal } from 'antd';
import { Link } from 'react-router-dom';
import { useIdentityUnconfirmed } from '../../app/identity';
import { flushUserPreferences } from '../../app/preferencesSyncBridge';
import { buildDeskChatContext, type DeskContextInput } from '../../contracts/deskContext';
import { subscribeZhzxBindingChanged } from '../../shared/systems/passwordAccounts';
import { Icon } from '../../shared/ui/Icon';
import { useAuthStore } from '../../stores/authStore';
import {
  useDeskWorkSummary,
  useDeskZhzxSituation,
  useDeskZhywSummary,
} from './deskData';
import type { OldNotificationsSnapshot } from './deskData';
import {
  isDeskCoverageIncomplete,
  toDeskDueDisplayRows,
  toDeskSentDisplayTasks,
  toDeskWeekColumns,
} from './deskWorkSummary';
import type { DeskDueDisplayRow } from './deskWorkSummary';
import { CardState, DeskCard, QueryBody } from './deskCardPrimitives';
import type {
  Ask,
  CardProps,
  ErpModalTarget,
  TijianDrilldownTarget,
  ZhzxDrilldownTarget,
  ZhywDrilldownTarget,
} from './deskCardPrimitives';
import { AppsCard, NoticesCard, OaCard, OaReadCard } from './DeskStage1Cards';
import {
  ZhywCustodyCard,
  ZhywDrilldownDrawer,
  ZhywKeyCard,
  ZhywReleaseCard,
  ZhywSearchCard,
  ZhywTodoCard,
} from './DeskStage2Cards';
import { U8ExecCard, U8TableCard } from './DeskStage3Cards';
import { MemoCard } from './DeskMemoCard';
import { MenjinInPrisonCard, MenjinSearchCard, MenjinStatsCard } from './DeskMenjinCards';
import { ZhzxCustodyCard, ZhzxDrilldownDrawer, ZhzxSituationCard } from './DeskZhzxCards';
import { ErpDashboardModal, ErpLinesCard, ErpProductionCard } from './DeskErpCards';
import { TijianCard, TijianDrilldownDrawer } from './DeskTijianCard';
import {
  CARD_IDS,
  CARD_SIZES,
  CARD_SIZE_LABELS,
  HOME_PRESETS,
  useHomeLayoutStore,
} from './homeLayout';
import type { CardId, CardSize } from './homeLayout';
import styles from './Desk.module.css';

/**
 * 首页：助手页上的一张张卡片，像桌上摆着的纸。
 *
 * - 卡片三档固定高度（小 / 中 / 大，占 2 / 3 / 4 个高度单位），一列凑满 6 个单位正好一屏；
 *   内容多了在卡片里滚。滚动条平时不出现，鼠标移上去才出现。
 * - 每张卡片都能直接拿去问 AI：点标题行右边的记号，把一句现成的话填进输入框。
 * - 只放有真实数据来源的卡片。摆哪些、怎么排、多大，每个人可以自己定（见 `homeLayout.ts`）。
 */
const CARD_TITLES: Record<CardId, string> = {
  todo: '今日要办',
  types: '待办按类型',
  tasks: '交办情况',
  week: '未来 7 天到期',
  oa: 'OA 办公',
  done: '近 30 天办结',
  oa_read: '待阅公文',
  notices: '通知与消息',
  apps: '常用应用',
  zhyw_custody: '押犯态势',
  zhyw_release: '释放预警',
  zhyw_key: '重点罪犯',
  zhyw_todo: '综合业务待办',
  zhyw_search: '罪犯快查',
  u8_exec: '预算执行情况',
  u8_table: '预算执行情况表',
  memo: '备忘录',
  mj_stats: '进出分类统计',
  mj_in: '在监人员与车辆',
  mj_search: '人员进出门查询',
  zhzx_situation: '监管态势',
  zhzx_custody: '押犯情况',
  erp_production: '生产脉搏',
  erp_lines: '值守与产线',
  tj_exam: '职工体检',
};

/** 卡片库里每张卡片下面的一句话。 */
const CARD_NOTES: Record<CardId, string> = {
  todo: '已超期、今天、明天到期的事',
  types: '待办按办理动作分类的数量',
  tasks: '我交办出去、还在办的事',
  week: '未来一周每天到期几件',
  oa: 'OA 里等我办的流程与待阅公文',
  done: '最近一个月办结的事',
  oa_read: 'OA 待阅公文总数、拟稿人与翻页列表',
  notices: 'OA 系统消息首屏与旧 IM 通知摘要',
  apps: '常用业务系统快捷入口与账号状态灯',
  zhyw_custody: '在押、在册、寄押总盘与不在押分类，支持下钻名单',
  zhyw_release: '今日/7/30 天释放聚焦、本月进度与 60/90/180 天累计窗口',
  zhyw_key: '重点罪类横条占比与重刑特殊关注胶囊，0 值自动折叠',
  zhyw_todo: '综合业务平台待办总数与本页流程列表',
  zhyw_search: '按本人账号权限实时检索罪犯，证件号脱敏不落本地历史',
  u8_exec: 'U8 财务圆环执行率、序时进度刻度与 1–12 月趋势图',
  u8_table: '按项目列出预算、已执行、结余、执行率与合计行',
  memo: '随手记。直接改、点圆圈划掉；也可以把某一条交给 AI 去办',
  mj_stats: '切换今日/本月与门岗，按人员和车辆分类对比进出门人次及当前在监规模',
  mj_in: '实时展示监内人员与车辆总数、人员分类构成占比及滞留预警状态',
  mj_search: '按姓名、时间范围与门岗检索进出门核验记录，支持重名区分且不留本地历史',
  zhzx_situation: '突出展示当天在册与实际在押人数、指挥长、值班长、警力及各单位主班领导，支持切换过往日期与门禁联动',
  zhzx_custody: '以叠层对比条展示各单位实际在押与在册人数及差额，支持排序与点击单位查看近 7 日走势',
  erp_production: '三档目标阶梯定位本月预估人均，对照序时追踪月/周任务进度与近 7 日争取率，一键打开生产挂图作战大屏',
  erp_lines: '值班领导与分管劳务呈像、在册开工比例带、产线三档归一进度与挂牌作战，点击直达挂图作战大屏',
  tj_exam: '展示职工体检活动进度、各体检机构剩余名额、部门分布与人员报名快查，支持统计总览与名单下钻',
};

const DEFAULT_SIZES: Record<CardId, CardSize> = {
  todo: 'L',
  types: 'S',
  tasks: 'M',
  week: 'M',
  oa: 'M',
  done: 'M',
  oa_read: 'M',
  notices: 'M',
  apps: 'S',
  zhyw_custody: 'M',
  zhyw_release: 'M',
  zhyw_key: 'M',
  zhyw_todo: 'M',
  zhyw_search: 'M',
  u8_exec: 'M',
  u8_table: 'L',
  memo: 'M',
  mj_stats: 'M',
  mj_in: 'M',
  mj_search: 'M',
  zhzx_situation: 'M',
  zhzx_custody: 'M',
  erp_production: 'M',
  erp_lines: 'M',
  tj_exam: 'M',
};

type CardCategory = '办公' | '业务系统' | '监管业务' | '财务' | '门禁安防' | '指挥调度' | '生产经营';

const CARD_LIBRARY_CATEGORIES: readonly ('全部' | CardCategory)[] = [
  '全部',
  '办公',
  '业务系统',
  '监管业务',
  '财务',
  '门禁安防',
  '指挥调度',
  '生产经营',
];

const CARD_META: Record<CardId, { category: CardCategory; source: string; mono?: readonly [string, string] }> = {
  todo: { category: '办公', source: 'OA 待办与工作事项' },
  types: { category: '办公', source: '工作台待办' },
  tasks: { category: '办公', source: '任务交办' },
  week: { category: '办公', source: '工作台待办' },
  done: { category: '办公', source: '工作台内部事项' },
  oa_read: { category: '办公', source: 'OA 待阅公文', mono: ['文', '#2450c8'] },
  notices: { category: '办公', source: 'OA 消息与旧 IM' },
  apps: { category: '办公', source: '软件中心' },
  oa: { category: '业务系统', source: 'OA 待办与待阅', mono: ['文', '#2450c8'] },
  zhyw_todo: { category: '业务系统', source: '综合业务平台', mono: ['综', '#0f7b7b'] },
  zhyw_custody: { category: '监管业务', source: '综合业务 · 今日关注', mono: ['综', '#0f7b7b'] },
  zhyw_release: { category: '监管业务', source: '综合业务 · 预计释放', mono: ['综', '#0f7b7b'] },
  zhyw_key: { category: '监管业务', source: '综合业务 · 今日关注', mono: ['综', '#0f7b7b'] },
  zhyw_search: { category: '监管业务', source: '综合业务 · 快捷查询', mono: ['综', '#0f7b7b'] },
  u8_exec: { category: '财务', source: 'U8 财务 · 预算执行图', mono: ['财', '#b06a12'] },
  u8_table: { category: '财务', source: 'U8 财务 · 预算执行表', mono: ['财', '#b06a12'] },
  memo: { category: '办公', source: '本人录入' },
  mj_stats: { category: '门禁安防', source: '智能门禁 · 进出分类统计', mono: ['门', '#2f4b70'] },
  mj_in: { category: '门禁安防', source: '智能门禁 · 实时在监统计', mono: ['门', '#2f4b70'] },
  mj_search: { category: '门禁安防', source: '智能门禁 · 进出门核验', mono: ['门', '#2f4b70'] },
  zhzx_situation: { category: '指挥调度', source: '指挥中心 · 监管态势与值班', mono: ['指', '#7d2e46'] },
  zhzx_custody: { category: '指挥调度', source: '指挥中心 · 押犯情况对比', mono: ['指', '#7d2e46'] },
  erp_production: { category: '生产经营', source: 'ERP 生产经营 · 产值与任务进度', mono: ['产', '#121a2b'] },
  erp_lines: { category: '生产经营', source: 'ERP 生产经营 · 值守与产线挂图', mono: ['产', '#121a2b'] },
  tj_exam: { category: '业务系统', source: '体检系统 · 职工体检报名', mono: ['体', '#13795b'] },
};

/** 服务端一次最多给这么多条；超过时数字是「至少」，不能说成总数。 */
function countText(count: number, truncated: boolean, unit: string): string {
  return truncated ? `至少 ${count} ${unit}` : `共 ${count} ${unit}`;
}

function workObjectHref(id: string): string {
  return `/work-objects?work_object_id=${encodeURIComponent(id)}`;
}

function DueRows({ label, rows }: { label: string; rows: readonly DeskDueDisplayRow[] }) {
  if (rows.length === 0) return null;
  return (
    <>
      <div className={styles.rowsGroup}>{label}</div>
      {rows.map((row) => (
        <Link className={styles.row} key={row.id} to={workObjectHref(row.id)}>
          <span className={`${styles.due} wb-num`} data-hot={row.overdue ? 'true' : 'false'}>{row.when}</span>
          <span className={styles.rowText}>
            <b>{row.title}</b>
            <small>{row.note}</small>
          </span>
          <Icon className={styles.chevron} name="right" size={17} />
        </Link>
      ))}
    </>
  );
}

function TodoCard({ onAsk, size }: CardProps) {
  const query = useDeskWorkSummary('list_assigned');
  const groups = useMemo(() => {
    const data = query.data;
    if (data === undefined) return null;
    return {
      overdue: toDeskDueDisplayRows(data.due.overdue, data.businessDate, true),
      today: toDeskDueDisplayRows(data.due.today, data.businessDate, false),
      tomorrow: toDeskDueDisplayRows(data.due.tomorrow, data.businessDate, false),
      truncated: isDeskCoverageIncomplete(data.coverage),
    };
  }, [query.data]);
  const sub = groups === null
    ? undefined
    : [
      groups.overdue.length > 0 ? `已超期 ${groups.overdue.length} 件` : null,
      `今天 ${groups.today.length} 件`,
      `明天 ${groups.tomorrow.length} 件`,
      groups.truncated ? '结果已截断' : null,
    ].filter(Boolean).join(' · ');
  return (
    <DeskCard
      ask="今天要办的事，先做哪件？"
      deskContext={{ card_id: 'todo' }}
      foot={<Link className={styles.more} to="/work-objects">全部事项<Icon name="right" size={15} /></Link>}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="今日要办"
    >
      <QueryBody
        query={query}
        render={() => (
          groups === null || groups.overdue.length + groups.today.length + groups.tomorrow.length === 0
            ? (
              <CardState
                icon={groups?.truncated ? 'alert' : 'check'}
                text={groups?.truncated ? '已取待办中今天和明天无到期事项（列表已截断）' : '今天和明天没有到期的事'}
              />
            )
            : (
              <>
                <DueRows label="已超期" rows={groups.overdue} />
                <DueRows label="今天" rows={groups.today} />
                <DueRows label="明天" rows={groups.tomorrow} />
              </>
            )
        )}
      />
    </DeskCard>
  );
}

function TypesCard({ onAsk, size }: CardProps) {
  const query = useDeskWorkSummary('list_assigned');
  const bars = query.data?.handling ?? [];
  const max = Math.max(1, ...bars.map((bar) => bar.count));
  const sub = useMemo(() => {
    const data = query.data;
    if (data === undefined) return undefined;
    const incomplete = isDeskCoverageIncomplete(data.coverage);
    const total = data.coverage.total
      ?? data.coverage.returned_count
      ?? data.handling.reduce((sum, item) => sum + item.count, 0);
    return countText(total, incomplete, '件');
  }, [query.data]);
  return (
    <DeskCard
      ask="我的待办里哪类事情最多？"
      deskContext={{ card_id: 'types' }}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="待办按类型"
    >
      <QueryBody
        query={query}
        render={() => (
          bars.length === 0
            ? <CardState icon="check" text="现在没有待办" />
            : (
              <div className={styles.bars}>
                {bars.map((bar) => (
                  <div className={styles.bar} key={bar.action}>
                    <span>{bar.label}</span>
                    <span className={styles.barTrack}><i style={{ width: `${(bar.count / max) * 100}%` }} /></span>
                    <b className="wb-num">{bar.count}</b>
                  </div>
                ))}
              </div>
            )
        )}
      />
    </DeskCard>
  );
}

function TasksCard({ onAsk, size }: CardProps) {
  const query = useDeskWorkSummary('list_sent');
  const tasks = useMemo(
    () => (query.data === undefined ? [] : toDeskSentDisplayTasks(query.data)),
    [query.data],
  );
  const more = query.data !== undefined && isDeskCoverageIncomplete(query.data.coverage);
  return (
    <DeskCard
      ask="我交办的事里哪些还没办完？"
      deskContext={{ card_id: 'tasks' }}
      foot={<Link className={styles.more} to="/work-dispatch">全部交办<Icon name="right" size={15} /></Link>}
      onAsk={onAsk}
      size={size}
      sub={query.data === undefined ? undefined : `进行中${more ? '至少' : ''} ${query.data.active} 项`}
      title="交办情况"
    >
      <QueryBody
        query={query}
        render={(summary) => (
          tasks.length === 0
            ? <CardState icon="check" text="现在没有交办出去、还在办的事" />
            : (
              <>
                <div className={styles.counts}>
                  <span><b className="wb-num">{summary.active}</b>进行中</span>
                  <span><b className="wb-num">{summary.dueToday}</b>今天到期</span>
                  <span data-hot={summary.overdue > 0 ? 'true' : 'false'}>
                    <b className="wb-num">{summary.overdue}</b>已超期
                  </span>
                </div>
                {tasks.map((task) => (
                  <Link className={styles.task} key={task.id} to={workObjectHref(task.id)}>
                    <b>{task.title}</b>
                    <span className={styles.taskState} data-tone={task.tone}>{task.state}</span>
                    {task.total === 0 ? null : (
                      <>
                        <span aria-hidden="true" className={styles.progress}>
                          {Array.from({ length: task.total }, (_, index) => (
                            <i data-on={index < task.done ? 'true' : 'false'} key={index} />
                          ))}
                        </span>
                        <span className={`${styles.taskCount} wb-num`}>{`${task.done} / ${task.total}`}</span>
                      </>
                    )}
                  </Link>
                ))}
              </>
            )
        )}
      />
    </DeskCard>
  );
}

function WeekCard({ onAsk, size }: CardProps) {
  const query = useDeskWorkSummary('list_assigned');
  const columns = useMemo(
    () => (query.data === undefined ? [] : toDeskWeekColumns(query.data.week, query.data.businessDate)),
    [query.data],
  );
  const total = columns.reduce((sum, column) => sum + column.value, 0);
  const max = Math.max(1, ...columns.map((column) => column.value));
  const incomplete = query.data !== undefined && isDeskCoverageIncomplete(query.data.coverage);
  return (
    <DeskCard
      ask="未来一周哪天到期的事最多？"
      deskContext={{ card_id: 'week' }}
      onAsk={onAsk}
      size={size}
      sub={query.data === undefined ? undefined : countText(total, incomplete, '件')}
      title="未来 7 天到期"
    >
      <QueryBody
        query={query}
        render={() => (
          total === 0
            ? (
              <CardState
                icon={incomplete ? 'alert' : 'check'}
                text={incomplete ? '已取待办中未来 7 天无到期事项（列表已截断）' : '未来 7 天没有到期的事'}
              />
            )
            : (
              <div className={styles.columns}>
                {columns.map((column) => (
                  <div data-today={column.today ? 'true' : 'false'} key={column.date} title={`${column.date}（${column.label}）${column.value} 件`}>
                    <span className={styles.columnBar}>
                      <em className="wb-num">{column.value === 0 ? '' : column.value}</em>
                      <i style={{ height: `${(column.value / max) * 100}%` }} />
                    </span>
                    <span className={styles.columnLabel}>{column.label}</span>
                  </div>
                ))}
              </div>
            )
        )}
      />
    </DeskCard>
  );
}

function DoneCard({ onAsk, size }: CardProps) {
  const query = useDeskWorkSummary('list_completed');
  const doneTruncated = query.data !== undefined && isDeskCoverageIncomplete(query.data.coverage);
  return (
    <DeskCard
      ask="最近 30 天我办结了哪些事？"
      deskContext={{ card_id: 'done' }}
      onAsk={onAsk}
      size={size}
      sub="工作台内的事项"
      title="近 30 天办结"
    >
      <QueryBody
        query={query}
        render={(summary) => (
          <>
            <div className={styles.figure}>
              <b className="wb-num">{summary.completed}</b>
              <span>{doneTruncated ? '件以上' : '件'}</span>
            </div>
            {summary.withDue === 0 ? null : (
              <div className={styles.meter}>
                <p>按期办结<span className="wb-num">{`${summary.onTime} / ${summary.withDue}`}</span></p>
                <div><i style={{ width: `${(summary.onTime / summary.withDue) * 100}%` }} /></div>
              </div>
            )}
            <p className={styles.note}>OA 里已办结的事还没有接进来，这里只算工作台内近 {summary.windowDays} 天交办的内部事项。</p>
          </>
        )}
      />
    </DeskCard>
  );
}

const CARD_COMPONENTS: Record<CardId, (props: CardProps) => ReactNode> = {
  todo: TodoCard,
  types: TypesCard,
  tasks: TasksCard,
  week: WeekCard,
  oa: OaCard,
  done: DoneCard,
  oa_read: OaReadCard,
  notices: NoticesCard,
  apps: AppsCard,
  zhyw_custody: ZhywCustodyCard,
  zhyw_release: ZhywReleaseCard,
  zhyw_key: ZhywKeyCard,
  zhyw_todo: ZhywTodoCard,
  zhyw_search: ZhywSearchCard,
  u8_exec: U8ExecCard,
  u8_table: U8TableCard,
  memo: MemoCard,
  mj_stats: MenjinStatsCard,
  mj_in: MenjinInPrisonCard,
  mj_search: MenjinSearchCard,
  zhzx_situation: ZhzxSituationCard,
  zhzx_custody: ZhzxCustodyCard,
  erp_production: ErpProductionCard,
  erp_lines: ErpLinesCard,
  tj_exam: TijianCard,
};

interface Stat {
  label: string;
  value: number | null;
  truncated?: boolean;
  hot: boolean;
  ask: string;
  deskContext: DeskContextInput;
  group: 'personal' | 'custody';
}

function useStats(): Stat[] {
  const unconfirmed = useIdentityUnconfirmed();
  const assigned = useDeskWorkSummary('list_assigned');
  const completed = useDeskWorkSummary('list_completed');
  const zhyw = useDeskZhywSummary();
  const zhzx = useDeskZhzxSituation();
  return useMemo(() => {
    const due = unconfirmed || assigned.data === undefined ? null : assigned.data.due;
    const assignedTruncated = assigned.data !== undefined && isDeskCoverageIncomplete(assigned.data.coverage);
    const completedTruncated = completed.data !== undefined && isDeskCoverageIncomplete(completed.data.coverage);
    const zhzxSituation = !unconfirmed && zhzx.data?.status === 'ok' ? zhzx.data : null;
    const zhywCounts = !unconfirmed && zhyw.data?.status === 'ok' ? zhyw.data.counts : null;
    const custodyStats: Stat[] = [];
    if (zhzxSituation !== null && zhzxSituation.in_custody_total !== null) {
      custodyStats.push({
        label: '在押',
        value: zhzxSituation.in_custody_total,
        hot: false,
        ask: '今天在册和实际在押人数各是多少？各单位押犯情况怎么样？',
        deskContext: { card_id: 'zhzx_custody', date: zhzxSituation.date },
        group: 'custody',
      });
    }
    if (zhywCounts !== null && zhywCounts.sf_0 !== null) {
      custodyStats.push({
        label: '今日释放',
        value: zhywCounts.sf_0,
        hot: zhywCounts.sf_0 > 0,
        ask: '今天和未来 7 天预计释放多少人？',
        deskContext: { card_id: 'zhyw_release' },
        group: 'custody',
      });
    }

    const personalStats: Stat[] = [];
    if (due !== null && due.overdue.length > 0) {
      personalStats.push({
        label: '已超期',
        value: due.overdue.length,
        truncated: assignedTruncated,
        hot: true,
        ask: '已经超期的事有哪些？先处理哪件？',
        deskContext: { card_id: 'todo' },
        group: 'personal',
      });
    }
    personalStats.push(
      {
        label: '今日到期',
        value: due?.today.length ?? null,
        truncated: assignedTruncated,
        hot: false,
        ask: '今天到期的事分别是什么？',
        deskContext: { card_id: 'todo' },
        group: 'personal',
      },
      {
        label: '明天到期',
        value: due?.tomorrow.length ?? null,
        truncated: assignedTruncated,
        hot: false,
        ask: '明天到期的有哪些？',
        deskContext: { card_id: 'todo' },
        group: 'personal',
      },
    );
    if (personalStats.length + custodyStats.length < 5) {
      personalStats.push({
        label: '近 30 天办结',
        value: unconfirmed ? null : (completed.data?.completed ?? null),
        truncated: completedTruncated,
        hot: false,
        ask: '最近 30 天我办结了哪些事？',
        deskContext: { card_id: 'done' },
        group: 'personal',
      });
    }
    return [...personalStats, ...custodyStats].slice(0, 5);
  }, [unconfirmed, assigned.data, completed.data, zhyw.data, zhzx.data]);
}

/** 数字从旧值滚到新值。精简动效或系统要求减少动效时直接显示。 */
function AnimatedNumber({ value }: { value: number }) {
  const [shown, setShown] = useState(0);
  const from = useRef(0);
  useEffect(() => {
    const still = document.documentElement.dataset.fx === 'lite'
      || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true
      || typeof requestAnimationFrame !== 'function';
    if (still || from.current === value) {
      from.current = value;
      setShown(value);
      return undefined;
    }
    const start = from.current;
    let lastRendered = start;
    const startedAt = performance.now();
    let frame = requestAnimationFrame(function tick(now: number) {
      const progress = Math.min(1, (now - startedAt) / 700);
      const eased = 1 - (1 - progress) ** 3;
      const next = Math.round(start + (value - start) * eased);
      if (next !== lastRendered) {
        lastRendered = next;
        setShown(next);
      }
      if (progress < 1) frame = requestAnimationFrame(tick);
      else from.current = value;
    });
    return () => { cancelAnimationFrame(frame); from.current = value; };
  }, [value]);
  return <>{shown}</>;
}

/** 重点数字：点任何一个数字，就把对应的问题填进输入框。 */
function Stats({ onAsk }: { onAsk: Ask }) {
  const stats = useStats();
  return (
    <div className={styles.stats}>
      {stats.map((stat, index) => {
        const groupStart = index > 0 && stat.group !== stats[index - 1]?.group;
        return (
          <button
            className={styles.stat}
            data-group-start={groupStart ? 'true' : 'false'}
            data-hot={stat.hot ? 'true' : 'false'}
            key={stat.label}
            onClick={() => onAsk(stat.ask, buildDeskChatContext(stat.deskContext))}
            type="button"
          >
            <b className="wb-num">
              {stat.value === null ? '–' : (
                <>
                  <AnimatedNumber value={stat.value} />
                  {stat.truncated ? '+' : null}
                </>
              )}
            </b>
            <span>{stat.label}</span>
          </button>
        );
      })}
    </div>
  );
}

/** 分类卡片库弹窗（常驻挂载由 open 驱动显隐，确保 antd Modal 正常执行关闭后的焦点恢复，无背景模糊）。 */
function CardLibraryModal({
  open,
  targetColumn,
  placed,
  onAdd,
  onRemove,
  onClose,
}: {
  open: boolean;
  targetColumn: number;
  placed: ReadonlySet<CardId>;
  onAdd: (id: CardId) => void;
  onRemove: (id: CardId) => void;
  onClose: () => void;
}) {
  const [category, setCategory] = useState<'全部' | CardCategory>('全部');

  const shown = CARD_IDS.filter(
    (id) => category === '全部' || CARD_META[id].category === category,
  );

  return (
    <Modal
      centered
      destroyOnHidden
      footer={null}
      onCancel={onClose}
      open={open}
      styles={{ body: { padding: 0 } }}
      title={(
        <div className={styles.libModalTitle}>
          <span>卡片库</span>
          <small>
            共 {CARD_IDS.length} 张真实数据卡片 · 当前添加至第 {targetColumn + 1} 列
          </small>
        </div>
      )}
      width={1020}
    >
      <div className={styles.libBody}>
        <nav aria-label="卡片分类" className={styles.libNav}>
          {CARD_LIBRARY_CATEGORIES.map((cat) => {
            const count = cat === '全部'
              ? CARD_IDS.length
              : CARD_IDS.filter((id) => CARD_META[id].category === cat).length;
            return (
              <button
                aria-current={category === cat ? 'true' : undefined}
                data-on={category === cat ? 'true' : 'false'}
                key={cat}
                onClick={() => setCategory(cat)}
                type="button"
              >
                <span>{cat}</span>
                <i className="wb-num">{count}</i>
              </button>
            );
          })}
        </nav>
        <div className={styles.libGrid}>
          {shown.map((id) => {
            const meta = CARD_META[id];
            const isPlaced = placed.has(id);
            return (
              <article className={styles.libItem} key={id}>
                <div className={styles.libItemHead}>
                  {meta.mono !== undefined ? (
                    <span
                      aria-hidden="true"
                      className={styles.cardMono}
                      style={{ '--c': meta.mono[1] } as CSSProperties}
                    >
                      {meta.mono[0]}
                    </span>
                  ) : null}
                  <b>{CARD_TITLES[id]}</b>
                  <span className={styles.libSizeTag}>{CARD_SIZE_LABELS[DEFAULT_SIZES[id]]}卡</span>
                </div>
                <p className={styles.libItemDesc}>{CARD_NOTES[id]}</p>
                <div className={styles.libItemFoot}>
                  <span className={styles.libSource}>{meta.source}</span>
                  {isPlaced ? (
                    <button
                      className={`wb-btn wb-btn-sm ${styles.libBtnPlaced}`}
                      onClick={() => onRemove(id)}
                      title="点击移出首页"
                      type="button"
                    >
                      <Icon name="check" size={14} strokeWidth={2.3} />
                      已在首页
                    </button>
                  ) : (
                    <button
                      className={`wb-btn wb-btn-sm ${styles.libBtnAdd}`}
                      onClick={() => onAdd(id)}
                      type="button"
                    >
                      <Icon name="plus" size={14} strokeWidth={2.3} />
                      添加
                    </button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      </div>
    </Modal>
  );
}

/**
 * 首页。平时是一张张摆好的卡片；自定义时卡片可以拖到别的位置（包括别的列）、改大小、移出，
 * 每列末尾可以把没摆出来的卡片加回来。
 */
export const Desk = memo(function Desk({
  onAsk,
  oldNotifications,
}: {
  onAsk: Ask;
  oldNotifications?: OldNotificationsSnapshot;
}) {
  const columns = useHomeLayoutStore((state) => state.columns);
  const customizing = useHomeLayoutStore((state) => state.customizing);
  const place = useHomeLayoutStore((state) => state.place);
  const resize = useHomeLayoutStore((state) => state.resize);
  const remove = useHomeLayoutStore((state) => state.remove);
  const [dragging, setDragging] = useState<CardId | null>(null);
  const [drop, setDrop] = useState<{ column: number; index: number } | null>(null);
  const [libraryState, setLibraryState] = useState<{ open: boolean; column: number }>({ open: false, column: 0 });
  const [drilldown, setDrilldown] = useState<ZhywDrilldownTarget | null>(null);
  const [zhzxDrilldown, setZhzxDrilldown] = useState<ZhzxDrilldownTarget | null>(null);
  const [erpDept, setErpDept] = useState<string | undefined>(undefined);
  const [erpModalState, setErpModalState] = useState<{ open: boolean; target?: ErpModalTarget }>({ open: false });
  const [tijianDrilldown, setTijianDrilldown] = useState<TijianDrilldownTarget | null>(null);
  const authGeneration = useAuthStore((state) => state.generation);
  const placed = useMemo(() => new Set(columns.flat().map((slot) => slot.id)), [columns]);

  useEffect(() => {
    setTijianDrilldown(null);
    setErpModalState({ open: false });
    setErpDept(undefined);
  }, [authGeneration]);

  useEffect(() => subscribeZhzxBindingChanged(() => {
    setZhzxDrilldown(null);
  }), []);

  // 退出自定义时把拖放和卡片库的临时状态清掉。
  useEffect(() => {
    if (!customizing) {
      setDragging(null);
      setDrop(null);
      setLibraryState((current) => (current.open ? { ...current, open: false } : current));
    }
  }, [customizing]);

  /** 鼠标在这一列的哪两张卡片之间：按各卡片的中线判断。 */
  const dropIndex = (event: DragEvent<HTMLDivElement>): number => {
    const slots = [...event.currentTarget.querySelectorAll<HTMLElement>('[data-slot]')];
    const index = slots.findIndex((slot) => {
      const box = slot.getBoundingClientRect();
      return event.clientY < box.top + box.height / 2;
    });
    return index < 0 ? slots.length : index;
  };

  let order = 0;
  return (
    <div className={styles.desk} data-customizing={customizing ? 'true' : 'false'}>
      <header className={styles.deskHead}>
        <Stats onAsk={onAsk} />
      </header>
      <div className={styles.cards} style={{ gridTemplateColumns: `repeat(${columns.length}, minmax(0, 1fr))` }}>
        {columns.map((column, columnIndex) => (
          <div
            className={styles.column}
            key={columnIndex}
            onDragOver={customizing && dragging !== null ? (event) => {
              event.preventDefault();
              const index = dropIndex(event);
              setDrop((current) => (current?.column === columnIndex && current.index === index
                ? current : { column: columnIndex, index }));
            } : undefined}
            onDrop={customizing && dragging !== null ? (event) => {
              event.preventDefault();
              place(dragging, columnIndex, dropIndex(event));
              setDragging(null);
              setDrop(null);
            } : undefined}
          >
            {column.map((slot, index) => {
              const Card = CARD_COMPONENTS[slot.id];
              const style = { '--i': order } as CSSProperties;
              order += 1;
              return (
                <Fragment key={slot.id}>
                  {drop?.column === columnIndex && drop.index === index ? <i aria-hidden="true" className={styles.dropLine} /> : null}
                  <div
                    className={styles.slot}
                    data-dragging={dragging === slot.id ? 'true' : 'false'}
                    data-slot=""
                    draggable={customizing}
                    onDragEnd={() => { setDragging(null); setDrop(null); }}
                    onDragStart={customizing ? (event) => {
                      event.dataTransfer.effectAllowed = 'move';
                      event.dataTransfer.setData('text/plain', slot.id);
                      setDragging(slot.id);
                      setLibraryState((current) => (current.open ? { ...current, open: false } : current));
                    } : undefined}
                    style={style}
                  >
                    <Card
                      erpDept={erpDept}
                      oldNotifications={oldNotifications}
                      onAsk={onAsk}
                      onChangeErpDept={setErpDept}
                      onDrilldown={setDrilldown}
                      onOpenErpModal={(target) => setErpModalState({ open: true, target })}
                      onTijianDrilldown={setTijianDrilldown}
                      onZhzxDrilldown={setZhzxDrilldown}
                      size={slot.size}
                    />
                    {customizing ? (
                      <div className={styles.slotTools}>
                        <div aria-label={`${CARD_TITLES[slot.id]}的大小`} className={styles.sizes} role="group">
                          {CARD_SIZES.map((size) => (
                            <button aria-pressed={slot.size === size} key={size} onClick={() => resize(slot.id, size)} type="button">
                              {CARD_SIZE_LABELS[size]}
                            </button>
                          ))}
                        </div>
                        <button
                          aria-label={`把「${CARD_TITLES[slot.id]}」移出首页`}
                          className={styles.slotRemove}
                          onClick={() => remove(slot.id)}
                          title="移出首页"
                          type="button"
                        >
                          <Icon name="close" size={15} strokeWidth={2.2} />
                        </button>
                      </div>
                    ) : null}
                  </div>
                </Fragment>
              );
            })}
            {drop?.column === columnIndex && drop.index === column.length ? <i aria-hidden="true" className={styles.dropLine} /> : null}
            {customizing ? (
              <div className={styles.addWrap}>
                <button
                  aria-expanded={libraryState.open && libraryState.column === columnIndex}
                  className={styles.add}
                  onClick={() => setLibraryState({ open: true, column: columnIndex })}
                  type="button"
                >
                  <Icon name="plus" size={17} />
                  添加卡片
                </button>
              </div>
            ) : null}
          </div>
        ))}
      </div>
      <CardLibraryModal
        onAdd={(id) => {
          const targetSlots = columns[libraryState.column] ?? [];
          place(id, libraryState.column, targetSlots.length, DEFAULT_SIZES[id]);
        }}
        onClose={() => setLibraryState((current) => ({ ...current, open: false }))}
        onRemove={(id) => remove(id)}
        open={customizing && libraryState.open}
        placed={placed}
        targetColumn={libraryState.column}
      />
      <ZhywDrilldownDrawer
        onAsk={onAsk}
        onClose={() => setDrilldown(null)}
        target={drilldown}
      />
      <ZhzxDrilldownDrawer
        onAsk={onAsk}
        onChangeTarget={setZhzxDrilldown}
        onClose={() => setZhzxDrilldown(null)}
        target={zhzxDrilldown}
      />
      <ErpDashboardModal
        erpDept={erpDept}
        initialDay={erpModalState.target?.day}
        initialLine={erpModalState.target?.line}
        onAsk={onAsk}
        onChangeErpDept={setErpDept}
        onClose={() => setErpModalState({ open: false })}
        open={erpModalState.open}
      />
      <TijianDrilldownDrawer
        onAsk={onAsk}
        onChangeTarget={setTijianDrilldown}
        onClose={() => setTijianDrilldown(null)}
        target={tijianDrilldown}
      />
    </div>
  );
});

/** 自定义首页时放在输入框位置上的操作条。 */
export function HomeCustomizeBar() {
  const applyPreset = useHomeLayoutStore((state) => state.applyPreset);
  const reset = useHomeLayoutStore((state) => state.reset);
  const finish = useHomeLayoutStore((state) => state.finishCustomizing);
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const handleFinish = async () => {
    if (savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    try {
      const ok = await flushUserPreferences();
      if (!mountedRef.current) return;
      if (ok) {
        finish();
      }
    } finally {
      savingRef.current = false;
      if (mountedRef.current) {
        setSaving(false);
      }
    }
  };

  return (
    <div aria-label="自定义首页" className={styles.customizeBar} role="toolbar">
      <Icon name="grid" size={18} />
      <span>拖动换位置，或套用预设：</span>
      <div aria-label="岗位预设" className={styles.presetGroup} role="group">
        {HOME_PRESETS.map((preset) => (
          <button
            className="wb-btn wb-btn-sm"
            disabled={saving}
            key={preset.id}
            onClick={() => applyPreset(preset.id)}
            type="button"
          >
            {preset.label}
          </button>
        ))}
      </div>
      <button className="wb-btn wb-btn-sm" disabled={saving} onClick={reset} type="button">恢复默认</button>
      <button
        className="wb-btn wb-btn-primary wb-btn-sm"
        disabled={saving}
        onClick={() => { void handleFinish(); }}
        type="button"
      >
        <Icon name="check" size={16} strokeWidth={2.2} />
        {saving ? '保存中…' : '完成'}
      </button>
    </div>
  );
}
