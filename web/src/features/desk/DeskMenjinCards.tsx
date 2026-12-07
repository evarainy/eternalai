import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, KeyboardEvent, ReactNode } from 'react';
import { searchDeskMenjinAccess } from '../../api/desk';
import type {
  DeskMenjinStatus,
  MenjinAccessRecordItem,
  MenjinAccessSearchResult,
  MenjinCategoryFlowItem,
  MenjinGateItem,
  MenjinPeriod,
  MenjinSearchRange,
} from '../../api/desk';
import { useIdentityUnconfirmed } from '../../app/identity';
import { Icon } from '../../shared/ui/Icon';
import { useAuthStore } from '../../stores/authStore';
import {
  formatClock,
  useDeskMenjinGates,
  useDeskMenjinInPrison,
  useDeskMenjinStats,
} from './deskData';
import {
  CardSkeleton,
  CardState,
  DeskCard,
  QueryBody,
} from './deskCardPrimitives';
import type { CardProps } from './deskCardPrimitives';
import styles from './Desk.module.css';

const MENJIN_MONO = ['门', '#2f4b70'] as const;
const SEARCH_PAGE_SIZE = 10;

const MENJIN_CATEGORY_COLORS: Record<string, string> = {
  P: '#2450c8',
  W: '#4f7df3',
  E: '#c98a0a',
  J: '#0f7b7b',
  F: '#6b5a9e',
  C: '#5b6b84',
  G: '#2e7d62',
  I: '#2f4b70',
  O: '#b06a12',
};

const SEARCH_RANGES: readonly { value: MenjinSearchRange; label: string }[] = [
  { value: 'today', label: '今日' },
  { value: '7d', label: '近7天' },
  { value: 'month', label: '本月' },
];

function fmtNum(value: number): string {
  return Number.isFinite(value) ? value.toLocaleString('zh-CN') : '–';
}

function categoryColor(code: string): string {
  return MENJIN_CATEGORY_COLORS[code] ?? '#657086';
}

function formatSyncClock(syncedAt: string | null): string | null {
  if (!syncedAt) return null;
  const ms = Date.parse(syncedAt);
  return Number.isFinite(ms) ? formatClock(ms) : null;
}

function rangeLabel(range: MenjinSearchRange): string {
  return SEARCH_RANGES.find((item) => item.value === range)?.label ?? range;
}

function formatLocalDateTime(y: number, m: number, d: number, hm: string): string {
  const now = new Date();
  if (y === now.getFullYear() && m === now.getMonth() + 1 && d === now.getDate()) {
    return hm;
  }
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (
    y === yesterday.getFullYear()
    && m === yesterday.getMonth() + 1
    && d === yesterday.getDate()
  ) {
    return `昨天 ${hm}`;
  }
  return `${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')} ${hm}`;
}

function formatAccessTime(raw: string | null): string {
  if (!raw) return '';
  const trimmed = raw.trim();
  if (/(?:Z|[+-]\d{2}:?\d{2})$/i.test(trimmed)) {
    const ms = Date.parse(trimmed);
    if (Number.isFinite(ms)) {
      const dt = new Date(ms);
      return formatLocalDateTime(
        dt.getFullYear(),
        dt.getMonth() + 1,
        dt.getDate(),
        formatClock(ms),
      );
    }
  }
  const match = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}:\d{2})/.exec(trimmed);
  if (match) {
    return formatLocalDateTime(
      Number(match[1]),
      Number(match[2]),
      Number(match[3]),
      match[4]!,
    );
  }
  return trimmed;
}

function menjinErrorState(
  status: Exclude<DeskMenjinStatus, 'ok'>,
  message: string | null,
  onRetry: () => void,
): ReactNode {
  const defaultText: Record<Exclude<DeskMenjinStatus, 'ok'>, string> = {
    not_configured: '当前环境尚未启用智能门禁接口',
    timeout: '门禁接口响应超时，请稍后重试',
    protocol_error: '门禁接口返回格式异常',
    upstream_error: '暂时无法读取智能门禁数据',
  };
  return (
    <CardState
      action={(
        <button className="wb-btn wb-btn-sm" onClick={onRetry} type="button">
          重试
        </button>
      )}
      icon={status === 'timeout' ? 'clock' : 'alert'}
      text={message || defaultText[status]}
    />
  );
}

function MenjinGateSelect({
  allLabel,
  failed,
  gates,
  onChange,
  onRetry,
  value,
}: {
  allLabel: string;
  failed?: boolean;
  gates: readonly MenjinGateItem[];
  onChange: (nextGateId: string) => void;
  onRetry?: () => void;
  value: string;
}) {
  const hasSelected = value !== '' && !gates.some((gate) => gate.id === value);
  return (
    <span className={styles.mjGateWrap}>
      <select
        aria-label="筛选门岗"
        className={styles.mjSelect}
        onChange={(event) => onChange(event.target.value)}
        value={value}
      >
        <option value="">{allLabel}</option>
        {hasSelected ? <option value={value}>已选门岗</option> : null}
        {gates.map((gate) => (
          <option key={gate.id} value={gate.id}>
            {gate.name}
          </option>
        ))}
      </select>
      {failed && onRetry ? (
        <button
          className={styles.mjGateRetry}
          onClick={onRetry}
          title="门岗清单读取失败，点击重试"
          type="button"
        >
          门岗重试
        </button>
      ) : null}
    </span>
  );
}

function isZeroFlow(item: MenjinCategoryFlowItem): boolean {
  return item.in_count === 0 && item.out_count === 0 && item.in_prison === 0;
}

function DualFlowGroup({
  items,
  maxVal,
}: {
  items: readonly MenjinCategoryFlowItem[];
  maxVal: number;
}) {
  if (items.length === 0) {
    return <p className={styles.mjEmptyGroup}>当前无非零分类</p>;
  }
  return (
    <div className={styles.mjDualList}>
      {items.map((row) => {
        const inPct = row.in_count > 0 ? Math.max(4, Math.round((row.in_count / maxVal) * 100)) : 0;
        const outPct = row.out_count > 0 ? Math.max(4, Math.round((row.out_count / maxVal) * 100)) : 0;
        const tip = `${row.name}：进 ${fmtNum(row.in_count)} · 出 ${fmtNum(row.out_count)} · 当前在监 ${fmtNum(row.in_prison)}${row.code === 'G' ? '（团体按人数计）' : ''}${row.is_alarm ? ' · 触发滞留预警' : ''}`;
        return (
          <div className={styles.mjDual} key={row.code} title={tip}>
            <span className={styles.mjDualLab}>
              <span className={styles.mjDualName}>{row.name}</span>
              {row.is_alarm ? <i className={styles.mjAdot} title="触发滞留预警" /> : null}
            </span>
            <span className={styles.mjDualBars}>
              <span className={`${styles.mjBtrk} ${styles.mjBtrkIn}`}>
                {inPct > 0 ? <i style={{ width: `${inPct}%` }} /> : null}
              </span>
              <span className={`${styles.mjBtrk} ${styles.mjBtrkOut}`}>
                {outPct > 0 ? <i style={{ width: `${outPct}%` }} /> : null}
              </span>
            </span>
            <span className={`${styles.mjDualNums} wb-num`}>
              <b>{fmtNum(row.in_count)}</b>
              {' / '}
              {fmtNum(row.out_count)}
            </span>
          </div>
        );
      })}
    </div>
  );
}

/** 卡片 1：进出分类统计（今日/本月 + 门岗筛选 + 人员/车辆双横条）。 */
export function MenjinStatsCard({ onAsk, size }: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const [period, setPeriod] = useState<MenjinPeriod>('today');
  const [gateId, setGateId] = useState('');
  const [showZero, setShowZero] = useState(false);

  const gatesQuery = useDeskMenjinGates();
  const query = useDeskMenjinStats(period, gateId || undefined);

  const gatesFailed = !unconfirmed
    && (gatesQuery.isError || (gatesQuery.data !== undefined && gatesQuery.data.status !== 'ok'));
  const gates = !unconfirmed && gatesQuery.data?.status === 'ok' ? gatesQuery.data.items : [];
  const selectedGateName = gateId
    ? (gates.find((g) => g.id === gateId)?.name ?? '已选门岗')
    : '全狱汇总';
  const sub = !unconfirmed && query.data?.status === 'ok'
    ? [selectedGateName, period === 'today' ? '今日' : '本月', formatSyncClock(query.data.synced_at)]
      .filter(Boolean)
      .join(' · ')
    : undefined;

  const isLoadingView = !unconfirmed
    && query.isFetching
    && (query.data === undefined || query.data.status !== 'ok');

  return (
    <DeskCard
      ask="今天和本月 AB 门各类人员、车辆进出情况有什么变化？"
      mono={MENJIN_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="进出分类统计"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : (
        <>
          <div className={styles.mjBar}>
            <div className={styles.mjControls}>
              <div aria-label="统计周期" className={styles.mjSeg} role="group">
                <button
                  aria-pressed={period === 'today'}
                  data-on={period === 'today' ? 'true' : 'false'}
                  onClick={() => setPeriod('today')}
                  type="button"
                >
                  今日
                </button>
                <button
                  aria-pressed={period === 'month'}
                  data-on={period === 'month' ? 'true' : 'false'}
                  onClick={() => setPeriod('month')}
                  type="button"
                >
                  本月
                </button>
              </div>
              <MenjinGateSelect
                allLabel="全狱汇总"
                failed={gatesFailed}
                gates={gates}
                onChange={setGateId}
                onRetry={() => { void gatesQuery.refetch(); }}
                value={gateId}
              />
            </div>
            <div className={styles.mjBarRight}>
              <div aria-hidden="true" className={styles.mjLeg}>
                <span><i className={styles.mjLegIn} />进门</span>
                <span><i className={styles.mjLegOut} />出门</span>
              </div>
              <button
                aria-label="刷新进出分类统计"
                className={styles.mjRefreshBtn}
                disabled={query.isFetching}
                onClick={() => { void query.refetch(); }}
                title="重新读取统计数据"
                type="button"
              >
                <Icon name="retry" size={13} />
              </button>
            </div>
          </div>

          {isLoadingView ? (
            <>
              <CardSkeleton />
              {period === 'month' ? (
                <p className={styles.note}>正在汇总本月进出统计（约需数秒）…</p>
              ) : null}
            </>
          ) : (
            <div className={styles.mjBodySlot}>
              <QueryBody
                query={query}
                render={(data) => {
                  if (data.status !== 'ok') {
                    return menjinErrorState(data.status, data.message, () => { void query.refetch(); });
                  }
                  const personRows = data.categories.filter((c) => c.group === 'person');
                  const vehicleRows = data.categories.filter((c) => c.group === 'vehicle');
                  const zeroCategories = data.categories.filter(isZeroFlow);
                  const visiblePerson = showZero ? personRows : personRows.filter((c) => !isZeroFlow(c));
                  const visibleVehicle = showZero ? vehicleRows : vehicleRows.filter((c) => !isZeroFlow(c));
                  const hasAlarm = data.categories.some((c) => c.is_alarm);
                  const maxVal = Math.max(
                    1,
                    ...data.categories.map((c) => Math.max(c.in_count, c.out_count)),
                  );
                  const periodText = data.period === 'month' ? '本月' : '今日';
                  const totalIn = data.person_in_total + data.vehicle_in_total;
                  const totalOut = data.person_out_total + data.vehicle_out_total;
                  const totalInPrison = data.person_in_prison_total + data.vehicle_in_prison_total;

                  return (
                    <>
                      <div className={styles.mjKpi3}>
                        <div
                          className={`${styles.mjKbox} ${styles.mjKboxIn}`}
                          title={`${periodText}进门合计 ${fmtNum(totalIn)}：人员 ${fmtNum(data.person_in_total)} · 车辆 ${fmtNum(data.vehicle_in_total)}`}
                        >
                          <small>{periodText}进门</small>
                          <b className="wb-num">{fmtNum(totalIn)}</b>
                          <em className="wb-num">
                            人 {fmtNum(data.person_in_total)} · 车 {fmtNum(data.vehicle_in_total)}
                          </em>
                        </div>
                        <div
                          className={styles.mjKbox}
                          title={`${periodText}出门合计 ${fmtNum(totalOut)}：人员 ${fmtNum(data.person_out_total)} · 车辆 ${fmtNum(data.vehicle_out_total)}`}
                        >
                          <small>{periodText}出门</small>
                          <b className="wb-num">{fmtNum(totalOut)}</b>
                          <em className="wb-num">
                            人 {fmtNum(data.person_out_total)} · 车 {fmtNum(data.vehicle_out_total)}
                          </em>
                        </div>
                        <div
                          className={hasAlarm ? `${styles.mjKbox} ${styles.mjKboxWarn}` : styles.mjKbox}
                          title={`当前在监合计 ${fmtNum(totalInPrison)}：人员 ${fmtNum(data.person_in_prison_total)} · 车辆 ${fmtNum(data.vehicle_in_prison_total)}${hasAlarm ? ' · 含预警分类' : ''}`}
                        >
                          <small>当前在监</small>
                          <b className="wb-num">{fmtNum(totalInPrison)}</b>
                          <em className="wb-num">
                            人 {fmtNum(data.person_in_prison_total)} · 车 {fmtNum(data.vehicle_in_prison_total)}
                          </em>
                        </div>
                      </div>

                      <div className={`${styles.mjSecH} ${styles.mjSecHFirst}`}>
                        人员分类
                        <span>进 / 出（人次）</span>
                      </div>
                      <DualFlowGroup items={visiblePerson} maxVal={maxVal} />

                      <div className={styles.mjSecH}>
                        车辆分类
                        <span>进 / 出（车次）</span>
                      </div>
                      <DualFlowGroup items={visibleVehicle} maxVal={maxVal} />

                      {zeroCategories.length > 0 ? (
                        <p className={styles.note}>
                          <button
                            aria-expanded={showZero}
                            className={styles.mjFoldBtn}
                            onClick={() => setShowZero((prev) => !prev)}
                            type="button"
                          >
                            {showZero ? `收起 ${zeroCategories.length} 类 0 值` : `已折叠 ${zeroCategories.length} 类 0 值`}
                          </button>
                          {' · '}
                          {zeroCategories.map((c) => c.name).join('、')}
                        </p>
                      ) : null}
                    </>
                  );
                }}
              />
            </div>
          )}
        </>
      )}
    </DeskCard>
  );
}

/** 卡片 2：在监人员与车辆（实时总数 + 人员占比条 + 预警状态 + 分类网格，不提供假名单下钻）。 */
export function MenjinInPrisonCard({ onAsk, size }: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const [gateId, setGateId] = useState('');
  const [showZero, setShowZero] = useState(false);

  const gatesQuery = useDeskMenjinGates();
  const query = useDeskMenjinInPrison(gateId || undefined);

  const gatesFailed = !unconfirmed
    && (gatesQuery.isError || (gatesQuery.data !== undefined && gatesQuery.data.status !== 'ok'));
  const gates = !unconfirmed && gatesQuery.data?.status === 'ok' ? gatesQuery.data.items : [];
  const selectedGateName = gateId
    ? (gates.find((g) => g.id === gateId)?.name ?? '已选门岗')
    : '全狱汇总';
  const sub = !unconfirmed && query.data?.status === 'ok'
    ? [selectedGateName, formatSyncClock(query.data.synced_at)].filter(Boolean).join(' · ')
    : undefined;

  const isLoadingView = !unconfirmed
    && query.isFetching
    && (query.data === undefined || query.data.status !== 'ok');

  return (
    <DeskCard
      ask="现在监内还有多少外来人员和外来车辆未出？有没有滞留预警？"
      mono={MENJIN_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="在监人员与车辆"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : (
        <>
          <div className={styles.mjBar}>
            <MenjinGateSelect
              allLabel="全狱汇总"
              failed={gatesFailed}
              gates={gates}
              onChange={setGateId}
              onRetry={() => { void gatesQuery.refetch(); }}
              value={gateId}
            />
            <button
              className={styles.mjRefreshBtn}
              disabled={query.isFetching}
              onClick={() => { void query.refetch(); }}
              title="重新读取当前在监人数与车辆"
              type="button"
            >
              <Icon name="retry" size={13} />
              {query.isFetching ? '刷新中…' : '刷新'}
            </button>
          </div>

          {isLoadingView ? (
            <CardSkeleton />
          ) : (
            <div className={styles.mjBodySlot}>
              <QueryBody
                query={query}
                render={(data) => {
                  if (data.status !== 'ok') {
                    return menjinErrorState(data.status, data.message, () => { void query.refetch(); });
                  }
                  const personCategories = data.categories.filter((c) => c.group === 'person');
                  const vehicleCategories = data.categories.filter((c) => c.group === 'vehicle');
                  const nonZeroPerson = personCategories.filter((c) => c.total > 0);
                  const zeroPerson = personCategories.filter((c) => c.total === 0);
                  const shownPerson = showZero ? personCategories : nonZeroPerson;
                  const alarms = data.categories.filter((c) => c.is_alarm);
                  const stripBase = nonZeroPerson.reduce((sum, c) => sum + c.total, 0) || data.person_total;

                  return (
                    <>
                      <div className={styles.mjHero2}>
                        <div
                          className={`${styles.mjHbox} ${styles.mjHboxPeople}`}
                          title={`当前在监人员 ${fmtNum(data.person_total)} 人：内部人员（民警/职工） ${fmtNum(data.internal_person_total)} · 其他人员 ${fmtNum(data.external_person_total)}`}
                        >
                          <div className={styles.mjHboxTop}>
                            <b className="wb-num">{fmtNum(data.person_total)}</b>
                            <span className={styles.mjUnit}>人</span>
                          </div>
                          <span className={styles.mjLbl}>当前在监人员</span>
                          <small className="wb-num">
                            内部人员 {fmtNum(data.internal_person_total)} · 其他人员 {fmtNum(data.external_person_total)}
                          </small>
                        </div>
                        <div
                          className={styles.mjHbox}
                          title={`当前在监车辆 ${fmtNum(data.vehicle_total)} 辆：内部车 ${fmtNum(data.internal_vehicle_total)} · 外来车 ${fmtNum(data.external_vehicle_total)}`}
                        >
                          <div className={styles.mjHboxTop}>
                            <b className="wb-num">{fmtNum(data.vehicle_total)}</b>
                            <span className={styles.mjUnit}>辆</span>
                          </div>
                          <span className={styles.mjLbl}>当前在监车辆</span>
                          <small className="wb-num">
                            内部车 {fmtNum(data.internal_vehicle_total)} · 外来车 {fmtNum(data.external_vehicle_total)}
                          </small>
                        </div>
                      </div>

                      <div aria-label="在监人员构成占比" className={styles.v8Strip}>
                        {stripBase > 0 ? nonZeroPerson.map((c) => {
                          const pct = ((c.total / stripBase) * 100).toFixed(1);
                          return (
                            <i
                              className={styles.mjStripSeg}
                              key={c.code}
                              style={{ width: `${pct}%`, background: categoryColor(c.code) }}
                              title={`${c.name} ${fmtNum(c.total)} 人（占 ${pct}%）`}
                            />
                          );
                        }) : null}
                      </div>

                      {alarms.length > 0 ? (
                        <div className={styles.mjAlarm}>
                          <Icon name="alert" size={15} />
                          <span>
                            滞留预警：
                            {alarms.map((a) => `${a.name}（${fmtNum(a.total)}）`).join('、')}
                          </span>
                        </div>
                      ) : (
                        <div className={styles.v8Calm}>
                          ● 当前各分类均无滞留预警
                        </div>
                      )}

                      {shownPerson.length > 0 ? (
                        <div className={styles.v8Grid3}>
                          {shownPerson.map((c) => (
                            <div
                              className={styles.mjChip}
                              data-tone={c.is_alarm ? 'warn' : undefined}
                              key={c.code}
                              title={`${c.name} ${fmtNum(c.total)} 人${c.is_alarm ? ' · 触发滞留预警' : ''}`}
                            >
                              <b className="wb-num">{fmtNum(c.total)}</b>
                              <span>
                                {c.name}
                                {c.is_alarm ? <i className={styles.mjAdot} title="触发滞留预警" /> : null}
                              </span>
                            </div>
                          ))}
                        </div>
                      ) : null}

                      {vehicleCategories.length > 0 ? (
                        <div className={styles.mjVeh2}>
                          {vehicleCategories.map((c) => (
                            <div
                              className={c.is_alarm ? `${styles.mjVitem} ${styles.mjVitemWarn}` : styles.mjVitem}
                              key={c.code}
                              title={`${c.name} ${fmtNum(c.total)} 辆${c.is_alarm ? ' · 触发滞留预警' : ''}`}
                            >
                              <span>
                                {c.name}
                                {c.is_alarm ? <i className={styles.mjAdot} title="触发滞留预警" /> : null}
                              </span>
                              <b className="wb-num">
                                {fmtNum(c.total)}
                                <small>辆</small>
                              </b>
                            </div>
                          ))}
                        </div>
                      ) : null}

                      {zeroPerson.length > 0 ? (
                        <p className={styles.note}>
                          <button
                            aria-expanded={showZero}
                            className={styles.mjFoldBtn}
                            onClick={() => setShowZero((prev) => !prev)}
                            type="button"
                          >
                            {showZero ? `收起 ${zeroPerson.length} 类 0 值` : `已折叠 ${zeroPerson.length} 类 0 值`}
                          </button>
                          {' · '}
                          {zeroPerson.map((c) => c.name).join('、')}
                        </p>
                      ) : null}
                    </>
                  );
                }}
              />
            </div>
          )}
        </>
      )}
    </DeskCard>
  );
}

function buildGuiderText(item: MenjinAccessRecordItem): string | null {
  const inG = item.in_guider?.trim() || '';
  const outG = item.out_guider?.trim() || '';
  if (inG && outG && inG !== outG) return `带领：进 ${inG} / 出 ${outG}`;
  if (inG || outG) return `带领：${inG || outG}`;
  return null;
}

/** 卡片 3：人员进出门查询（仅显式提交/切筛选/翻页触发 POST，不落本地存储，切号/身份未确认清空）。 */
export function MenjinSearchCard({ onAsk, size }: CardProps) {
  const generation = useAuthStore((state) => state.generation);
  const unconfirmed = useIdentityUnconfirmed();
  const gatesQuery = useDeskMenjinGates();

  const [inputValue, setInputValue] = useState('');
  const [submittedQuery, setSubmittedQuery] = useState('');
  const [range, setRange] = useState<MenjinSearchRange>('today');
  const [gateId, setGateId] = useState('');
  const [page, setPage] = useState(1);
  const [result, setResult] = useState<MenjinAccessSearchResult | null>(null);
  const [errorStatus, setErrorStatus] = useState<Exclude<DeskMenjinStatus, 'ok'> | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [selectedObjectId, setSelectedObjectId] = useState('');

  const abortRef = useRef<AbortController | null>(null);
  const composingRef = useRef(false);

  const resetSearchState = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    composingRef.current = false;
    setInputValue('');
    setSubmittedQuery('');
    setPage(1);
    setResult(null);
    setErrorStatus(null);
    setErrorMessage(null);
    setLoading(false);
    setSelectedObjectId('');
  }, []);

  useEffect(() => {
    if (unconfirmed) {
      resetSearchState();
    }
  }, [unconfirmed, resetSearchState]);

  useEffect(() => {
    resetSearchState();
  }, [generation, resetSearchState]);

  useEffect(() => () => { abortRef.current?.abort(); }, []);

  const gatesFailed = !unconfirmed
    && (gatesQuery.isError || (gatesQuery.data !== undefined && gatesQuery.data.status !== 'ok'));
  const gates = !unconfirmed && gatesQuery.data?.status === 'ok' ? gatesQuery.data.items : [];
  const selectedGateName = gateId
    ? (gates.find((g) => g.id === gateId)?.name ?? '已选门岗')
    : null;

  const runSearch = async (
    nameText: string,
    nextRange: MenjinSearchRange,
    nextGateId: string,
    nextPage: number,
  ) => {
    if (unconfirmed) return;
    const trimmed = nameText.trim();
    if (!trimmed) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const requestGeneration = generation;

    setLoading(true);
    setSubmittedQuery(trimmed);
    setPage(nextPage);
    setErrorStatus(null);
    setErrorMessage(null);
    setSelectedObjectId('');

    try {
      const data = await searchDeskMenjinAccess(
        {
          name: trimmed,
          range: nextRange,
          gate_id: nextGateId || null,
          page: nextPage,
          page_size: SEARCH_PAGE_SIZE,
        },
        controller.signal,
      );
      if (
        controller.signal.aborted
        || abortRef.current !== controller
        || useAuthStore.getState().generation !== requestGeneration
      ) {
        return;
      }
      setResult(data);
      if (data.status !== 'ok') {
        setErrorStatus(data.status);
        setErrorMessage(data.message);
      }
    } catch {
      if (
        controller.signal.aborted
        || abortRef.current !== controller
        || useAuthStore.getState().generation !== requestGeneration
      ) {
        return;
      }
      setResult(null);
      setErrorStatus('upstream_error');
      setErrorMessage('暂时无法检索门禁记录，请稍后重试');
    } finally {
      if (
        abortRef.current === controller
        && !controller.signal.aborted
        && useAuthStore.getState().generation === requestGeneration
      ) {
        setLoading(false);
      }
    }
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (composingRef.current) return;
    void runSearch(inputValue, range, gateId, 1);
  };

  const handleInputKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (
      event.key === 'Enter'
      && (event.nativeEvent.isComposing || event.keyCode === 229 || composingRef.current)
    ) {
      event.preventDefault();
    }
  };

  const handleRangeChange = (nextRange: MenjinSearchRange) => {
    if (nextRange === range) return;
    setRange(nextRange);
    if (submittedQuery) {
      void runSearch(submittedQuery, nextRange, gateId, 1);
    }
  };

  const handleGateChange = (nextGateId: string) => {
    if (nextGateId === gateId) return;
    setGateId(nextGateId);
    if (submittedQuery) {
      void runSearch(submittedQuery, range, nextGateId, 1);
    }
  };

  const distinctObjects = useMemo(() => {
    if (!result || result.status !== 'ok') return [];
    const map = new Map<string, string>();
    for (const item of result.items) {
      if (!map.has(item.object_id)) {
        const label = [item.name, item.type_label || item.type_code, item.person_code || item.org_name]
          .filter(Boolean)
          .join(' · ');
        map.set(item.object_id, label);
      }
    }
    return Array.from(map, ([id, label]) => ({ id, label }));
  }, [result]);

  const visibleItems = useMemo(() => {
    if (!result || result.status !== 'ok') return [];
    if (!selectedObjectId) return result.items;
    return result.items.filter((item) => item.object_id === selectedObjectId);
  }, [result, selectedObjectId]);

  const sub = unconfirmed
    ? undefined
    : loading
      ? '检索中…'
      : submittedQuery && result?.status === 'ok'
        ? [
          `共 ${fmtNum(result.total)} 条`,
          formatSyncClock(result.synced_at),
        ].filter(Boolean).join(' · ')
        : 'AB 门核验';

  const foot = !unconfirmed && !loading && result?.status === 'ok' && result.total_pages > 1 ? (
    <div className={styles.cardPager}>
      <button
        className="wb-btn wb-btn-sm"
        disabled={result.page <= 1}
        onClick={() => { void runSearch(submittedQuery, range, gateId, Math.max(1, result.page - 1)); }}
        type="button"
      >
        上一页
      </button>
      <span className="wb-num">
        第 {result.page} / {result.total_pages} 页 · 共 {fmtNum(result.total)} 条
      </span>
      <button
        className="wb-btn wb-btn-sm"
        disabled={result.page >= result.total_pages}
        onClick={() => { void runSearch(submittedQuery, range, gateId, Math.min(result.total_pages, result.page + 1)); }}
        type="button"
      >
        下一页
      </button>
    </div>
  ) : undefined;

  return (
    <DeskCard
      ask="门禁进出门核验记录的查询口径和异常滞留核查要点是什么？"
      foot={foot}
      mono={MENJIN_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="人员进出门查询"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : (
        <>
          <form className={styles.mjSrow} onSubmit={handleSubmit}>
            <label className={styles.mjSearchField} data-focus-ring="host">
              <Icon name="search" size={16} />
              <input
                aria-label="人员姓名"
                autoComplete="off"
                maxLength={64}
                onChange={(event) => setInputValue(event.target.value)}
                onCompositionEnd={() => { composingRef.current = false; }}
                onCompositionStart={() => { composingRef.current = true; }}
                onKeyDown={handleInputKeyDown}
                placeholder="输入完整姓名，回车查询"
                type="text"
                value={inputValue}
              />
              {inputValue || submittedQuery ? (
                <button
                  aria-label="清空查询"
                  className={styles.mjClr}
                  onClick={resetSearchState}
                  title="清空"
                  type="button"
                >
                  <Icon name="close" size={13} />
                </button>
              ) : null}
            </label>
            <button
              className={styles.mjSbtn}
              disabled={loading || inputValue.trim().length === 0}
              type="submit"
            >
              {loading ? '查询中' : '查询'}
            </button>
          </form>

          <div className={styles.mjFilterRow}>
            <div aria-label="查询时间范围" className={styles.mjSeg} role="group">
              {SEARCH_RANGES.map((item) => (
                <button
                  aria-pressed={range === item.value}
                  data-on={range === item.value ? 'true' : 'false'}
                  key={item.value}
                  onClick={() => handleRangeChange(item.value)}
                  type="button"
                >
                  {item.label}
                </button>
              ))}
            </div>
            <MenjinGateSelect
              allLabel="全部门岗"
              failed={gatesFailed}
              gates={gates}
              onChange={handleGateChange}
              onRetry={() => { void gatesQuery.refetch(); }}
              value={gateId}
            />
          </div>

          <div className={styles.mjBodySlot}>
            {loading ? (
              <>
                <CardSkeleton />
                <p className={styles.note}>正在检索门禁核验记录（约需数秒）…</p>
              </>
            ) : errorStatus !== null ? (
              menjinErrorState(
                errorStatus,
                errorMessage,
                () => { void runSearch(submittedQuery || inputValue, range, gateId, page); },
              )
            ) : !submittedQuery ? (
              <CardState
                icon="search"
                note="支持按时间范围与门岗筛选，不留本地历史"
                text="输入人员姓名回车查询进出门核验记录"
              />
            ) : result?.status === 'ok' && result.items.length === 0 ? (
              <CardState
                action={(
                  <button className="wb-btn wb-btn-sm" onClick={resetSearchState} type="button">
                    清空重置
                  </button>
                )}
                icon="search"
                note={`当前范围：${rangeLabel(range)}${selectedGateName ? ` · ${selectedGateName}` : ''} · 可切换近7天或本月核对`}
                text={`未找到「${submittedQuery}」的进出门记录`}
              />
            ) : result?.status === 'ok' ? (
              <>
                {distinctObjects.length > 1 ? (
                  <div aria-label="重名对象筛选" className={styles.mjDisambig} role="group">
                    <span>同页匹配 {distinctObjects.length} 位对象：</span>
                    <button
                      aria-pressed={selectedObjectId === ''}
                      data-on={selectedObjectId === '' ? 'true' : 'false'}
                      onClick={() => setSelectedObjectId('')}
                      type="button"
                    >
                      全部
                    </button>
                    {distinctObjects.map((obj) => (
                      <button
                        aria-pressed={selectedObjectId === obj.id}
                        data-on={selectedObjectId === obj.id ? 'true' : 'false'}
                        key={obj.id}
                        onClick={() => setSelectedObjectId(obj.id)}
                        type="button"
                      >
                        {obj.label}
                      </button>
                    ))}
                  </div>
                ) : null}

                <div className={styles.mjRecs}>
                  {visibleItems.map((item) => {
                    const idMeta = [item.person_code, item.org_name].filter(Boolean).join(' · ');
                    const inLine = item.in_time || item.in_gate
                      ? `进 ${[formatAccessTime(item.in_time), item.in_gate].filter(Boolean).join(' · ')}`
                      : null;
                    const outLine = !item.staying && (item.out_time || item.out_gate)
                      ? `出 ${[formatAccessTime(item.out_time), item.out_gate].filter(Boolean).join(' · ')}`
                      : null;
                    const extraLine = [
                      buildGuiderText(item),
                      item.remark?.trim() ? `备注：${item.remark.trim()}` : null,
                    ].filter(Boolean).join(' · ');

                    return (
                      <div className={styles.mjRec} key={item.record_key}>
                        <span
                          className={item.staying ? `${styles.mjDir} ${styles.mjDirStaying}` : `${styles.mjDir} ${styles.mjDirOut}`}
                        >
                          {item.staying ? '在监' : '已出'}
                        </span>
                        <div className={styles.mjRmain}>
                          <div className={styles.mjRtop}>
                            <b>{item.name}</b>
                            {item.type_label ? <span className={styles.mjType}>{item.type_label}</span> : null}
                            {item.staying ? <span className={styles.mjStayTag}>在监未出</span> : null}
                            {idMeta ? <span className={`${styles.mjIdMeta} wb-num`} title={idMeta}>{idMeta}</span> : null}
                          </div>
                          {inLine || outLine ? (
                            <div className={`${styles.mjRtimes} wb-num`}>
                              {inLine ? <span className={styles.mjRtimeIn}>{inLine}</span> : null}
                              {outLine ? <span className={styles.mjRtimeOut}>{outLine}</span> : null}
                            </div>
                          ) : null}
                          {extraLine ? (
                            <div className={styles.mjRsub} title={extraLine}>{extraLine}</div>
                          ) : null}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </>
            ) : null}
          </div>
        </>
      )}
    </DeskCard>
  );
}
