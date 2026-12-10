import { useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { Drawer } from 'antd';
import { Link } from 'react-router-dom';
import type { DeskZhzxStatus, ZhzxCustodyDayItem, ZhzxUnitItem } from '../../api/desk';
import { useIdentityUnconfirmed } from '../../app/identity';
import { buildDeskChatContext } from '../../contracts/deskContext';
import { Icon } from '../../shared/ui/Icon';
import {
  formatClock,
  useDeskZhzxCustodyTrend,
  useDeskZhzxSituation,
} from './deskData';
import {
  CardSkeleton,
  CardState,
  DeskCard,
  QueryBody,
} from './deskCardPrimitives';
import type { Ask, CardProps, ZhzxDrilldownTarget } from './deskCardPrimitives';
import styles from './Desk.module.css';
import zhStyles from './DeskZhzxCards.module.css';

const ZHZX_MONO = ['指', '#7d2e46'] as const;
const ISO_DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;
const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'] as const;

const SHANGHAI_DATE_FORMATTER = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

function shanghaiTodayIso(): string {
  const parts = SHANGHAI_DATE_FORMATTER.formatToParts(new Date());
  const y = parts.find((p) => p.type === 'year')?.value;
  const m = parts.find((p) => p.type === 'month')?.value;
  const d = parts.find((p) => p.type === 'day')?.value;
  if (y && m && d) return `${y}-${m}-${d}`;
  const fallback = new Date();
  return `${fallback.getFullYear()}-${String(fallback.getMonth() + 1).padStart(2, '0')}-${String(fallback.getDate()).padStart(2, '0')}`;
}

function parseIsoParts(iso: string): [number, number, number] | null {
  if (!ISO_DATE_PATTERN.test(iso)) return null;
  const [y, m, d] = iso.split('-').map(Number);
  if (y === undefined || m === undefined || d === undefined) return null;
  return [y, m, d];
}

function shiftIsoDate(iso: string, deltaDays: number): string {
  const parts = parseIsoParts(iso);
  if (parts === null) return iso;
  const dt = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2] + deltaDays));
  return `${dt.getUTCFullYear()}-${String(dt.getUTCMonth() + 1).padStart(2, '0')}-${String(dt.getUTCDate()).padStart(2, '0')}`;
}

function isoWeekday(iso: string): string {
  const parts = parseIsoParts(iso);
  if (parts === null) return '';
  const dt = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
  return WEEKDAYS[dt.getUTCDay()] ?? '';
}

function shortDate(iso: string): string {
  return iso.length >= 10 ? iso.slice(5, 10) : iso;
}

function fmtNum(value: number | null): string {
  return value !== null && Number.isFinite(value) ? value.toLocaleString('zh-CN') : '—';
}

function formatSyncClock(syncedAt: string | null): string | null {
  if (!syncedAt) return null;
  const ms = Date.parse(syncedAt);
  return Number.isFinite(ms) ? formatClock(ms) : null;
}

function safePortalUrl(raw: string | null | undefined): string | null {
  if (!raw) return null;
  try {
    const parsed = new URL(raw);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : null;
  } catch {
    return null;
  }
}

function formatDeltaText(delta: number): string {
  if (delta > 0) return `较前日 +${delta}`;
  if (delta === 0) return '较前日 持平';
  return `较前日 ${delta}`;
}

function zhzxErrorState(
  status: Exclude<DeskZhzxStatus, 'ok'>,
  message: string | null,
  onRetry: () => void,
): ReactNode {
  if (status === 'unbound' || status === 'expired') {
    return (
      <CardState
        action={<Link className="wb-btn wb-btn-sm" to="/apps">前往软件中心绑定</Link>}
        icon="lock"
        note={status === 'expired'
          ? '请前往软件中心核对并更新指挥中心账号密码'
          : '绑定指挥中心账号后这里显示本人权限内的监管态势与押犯情况'}
        text={message || (status === 'expired' ? '指挥中心会话已失效，请重新绑定' : '尚未绑定指挥中心账号')}
      />
    );
  }
  if (status === 'not_configured') {
    return (
      <CardState
        icon="alert"
        text={message || '当前环境尚未启用指挥中心接口'}
      />
    );
  }
  if (status === 'permission_denied') {
    return (
      <CardState
        action={(
          <button className="wb-btn wb-btn-sm" onClick={onRetry} type="button">
            重试
          </button>
        )}
        icon="lock"
        text={message || '当前账号无权查看指挥中心该模块数据'}
      />
    );
  }
  const defaultText: Record<'timeout' | 'upstream_error' | 'protocol_error', string> = {
    timeout: '指挥中心接口响应超时，请稍后重试',
    protocol_error: '指挥中心返回格式异常',
    upstream_error: '暂时无法读取指挥中心数据',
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

function ZhzxDateControl({
  date,
  isToday,
  maxDate,
  onSelectDate,
}: {
  date: string;
  isToday: boolean;
  maxDate: string;
  onSelectDate: (next: string | undefined) => void;
}) {
  const nextDisabled = isToday || date >= maxDate;
  const label = `${isToday ? '今日 ' : ''}${shortDate(date)}`;

  const handlePrev = () => {
    onSelectDate(shiftIsoDate(date, -1));
  };

  const handleNext = () => {
    if (nextDisabled) return;
    const next = shiftIsoDate(date, 1);
    onSelectDate(next >= maxDate ? undefined : next);
  };

  return (
    <span className={zhStyles.dateCtl}>
      <button
        aria-label="前一天"
        className={zhStyles.dateBtn}
        onClick={handlePrev}
        title="前一天"
        type="button"
      >
        ‹
      </button>
      <label
        className={isToday ? zhStyles.datePick : `${zhStyles.datePick} ${zhStyles.datePickPast}`}
        title="选择过往日期"
      >
        {label}
        <input
          aria-label="选择日期"
          className={zhStyles.dateInput}
          max={maxDate}
          onChange={(event) => {
            const val = event.target.value;
            if (!ISO_DATE_PATTERN.test(val) || val > maxDate) return;
            onSelectDate(val === maxDate ? undefined : val);
          }}
          type="date"
          value={date}
        />
      </label>
      <button
        aria-label="后一天"
        className={zhStyles.dateBtn}
        disabled={nextDisabled}
        onClick={handleNext}
        title="后一天"
        type="button"
      >
        ›
      </button>
      {!isToday ? (
        <button
          aria-label="回到今日"
          className={`${zhStyles.dateBtn} ${zhStyles.todayBtn}`}
          onClick={() => onSelectDate(undefined)}
          title="回到今日"
          type="button"
        >
          今
        </button>
      ) : null}
    </span>
  );
}

function ZhzxPortalLink({ url }: { url: string | null | undefined }) {
  const href = safePortalUrl(url);
  if (href === null) return null;
  return (
    <a
      className={styles.more}
      href={href}
      rel="noopener noreferrer"
      target="_blank"
    >
      打开指挥中心
      <Icon name="open" size={14} />
    </a>
  );
}

function resolveZhzxDateState(
  selectedDate: string | undefined,
  data: { date: string; is_today: boolean } | undefined,
) {
  const localToday = shanghaiTodayIso();
  const todayIso = data?.is_today && data.date >= localToday ? data.date : localToday;
  const activeDate = selectedDate ?? data?.date ?? todayIso;
  const isToday = selectedDate === undefined || (data !== undefined ? data.is_today : activeDate === todayIso);
  return { todayIso, activeDate, isToday };
}

/** 卡片 1：监管态势（在册/实际在押双主数 + 较前日增减 + 在押占比 + 指挥长/值班长/警力 + 主班领导 + 门禁联动）。 */
export function ZhzxSituationCard({ onAsk, onZhzxDrilldown, size }: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const [selectedDate, setSelectedDate] = useState<string | undefined>(undefined);
  const query = useDeskZhzxSituation(selectedDate);
  const data = query.data;

  const { todayIso, activeDate, isToday } = resolveZhzxDateState(selectedDate, data);

  const sub = !unconfirmed && data?.status === 'ok'
    ? (data.is_today
      ? ['今日', formatSyncClock(data.synced_at)].filter(Boolean).join(' · ')
      : `历史 · ${shortDate(data.date)}`)
    : undefined;

  const isLoadingView = !unconfirmed
    && query.isFetching
    && (data === undefined || data.status !== 'ok');

  const askText = isToday
    ? '今天值班长是谁？值班警力多少？在册和实际在押各是多少？'
    : `${activeDate} 的值班长是谁？值班警力多少？在册和实际在押各是多少？`;

  return (
    <DeskCard
      ask={askText}
      deskContext={{ card_id: 'zhzx_situation', date: activeDate }}
      foot={(
        <div className={zhStyles.footRow}>
          <button
            className={styles.moreBtn}
            onClick={() => onZhzxDrilldown?.({
              kind: 'situation',
              date: activeDate,
              portalUrl: data?.portal_url,
            })}
            type="button"
          >
            完整态势与 7 日走势
            <Icon name="right" size={15} />
          </button>
          <ZhzxPortalLink url={data?.portal_url} />
        </div>
      )}
      headExtra={(
        <ZhzxDateControl
          date={activeDate}
          isToday={isToday}
          maxDate={todayIso}
          onSelectDate={setSelectedDate}
        />
      )}
      mono={ZHZX_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="监管态势"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : isLoadingView ? (
        <CardSkeleton />
      ) : (
        <QueryBody
          query={query}
          render={(result) => {
            if (result.status !== 'ok') {
              return zhzxErrorState(result.status, result.message, () => { void query.refetch(); });
            }
            const hasReg = result.registered_total !== null;
            const hasIn = result.in_custody_total !== null;
            const hasBoth = hasReg && hasIn;
            const regDelta = hasReg && result.prev_registered_total !== null
              ? result.registered_total! - result.prev_registered_total
              : null;
            const inDelta = hasIn && result.prev_in_custody_total !== null
              ? result.in_custody_total! - result.prev_in_custody_total
              : null;
            const gap = hasBoth ? result.registered_total! - result.in_custody_total! : null;
            const pct = hasBoth && result.registered_total! > 0
              ? (result.in_custody_total! / result.registered_total!) * 100
              : null;
            const weekday = isoWeekday(result.date);

            return (
              <>
                {!result.is_today ? (
                  <div className={zhStyles.histBar}>
                    <span>
                      正在查看历史数据 · {result.date}
                      {weekday ? `（${weekday}）` : ''}
                    </span>
                    <button onClick={() => setSelectedDate(undefined)} type="button">
                      回到今日
                    </button>
                  </div>
                ) : null}

                <div className={zhStyles.hero2}>
                  <button
                    className={hasReg ? zhStyles.hbox : `${zhStyles.hbox} ${zhStyles.hboxEmpty}`}
                    onClick={() => onZhzxDrilldown?.({
                      kind: 'custody',
                      date: result.date,
                      portalUrl: result.portal_url,
                    })}
                    title={hasReg
                      ? `在册 ${fmtNum(result.registered_total)} 人 · 点击查看各单位押犯明细`
                      : '当日日报在册字段为空（暂无数据）'}
                    type="button"
                  >
                    <div className={zhStyles.hlbl}>
                      <span>在册人数</span>
                      {regDelta !== null ? (
                        <span
                          className={`${zhStyles.hdelta} ${regDelta > 0 ? zhStyles.hdeltaUp : regDelta < 0 ? zhStyles.hdeltaDn : ''}`}
                        >
                          {formatDeltaText(regDelta)}
                        </span>
                      ) : null}
                    </div>
                    <div className={zhStyles.hval}>
                      <b className="wb-num">{fmtNum(result.registered_total)}</b>
                      {hasReg ? <span>人</span> : null}
                    </div>
                    <small>
                      {hasReg
                        ? (result.units.length > 0 ? `含 ${result.units.length} 个单位汇总` : '当日日报汇总')
                        : '暂无数据'}
                    </small>
                  </button>

                  <button
                    className={hasIn
                      ? `${zhStyles.hbox} ${zhStyles.hboxFocus}`
                      : `${zhStyles.hbox} ${zhStyles.hboxFocus} ${zhStyles.hboxEmpty}`}
                    onClick={() => onZhzxDrilldown?.({
                      kind: 'custody',
                      date: result.date,
                      portalUrl: result.portal_url,
                    })}
                    title={hasIn
                      ? `实际在押 ${fmtNum(result.in_custody_total)} 人${gap !== null ? ` · 差额 ${fmtNum(gap)} 人` : ''}`
                      : '当日日报实际在押字段为空（暂无数据）'}
                    type="button"
                  >
                    <div className={zhStyles.hlbl}>
                      <span>实际在押人数</span>
                      {inDelta !== null ? (
                        <span
                          className={`${zhStyles.hdelta} ${inDelta > 0 ? zhStyles.hdeltaUp : inDelta < 0 ? zhStyles.hdeltaDn : ''}`}
                        >
                          {formatDeltaText(inDelta)}
                        </span>
                      ) : null}
                    </div>
                    <div className={zhStyles.hval}>
                      <b className="wb-num">{fmtNum(result.in_custody_total)}</b>
                      {hasIn ? <span>人</span> : null}
                    </div>
                    <small>
                      {pct !== null && gap !== null
                        ? `在押率 ${pct.toFixed(1)}% · 差额 ${fmtNum(gap)} 人`
                        : hasIn ? '当日实际在押汇总' : '暂无数据'}
                    </small>
                  </button>
                </div>

                {pct !== null ? (
                  <div className={zhStyles.ratio}>
                    <span>在押占比</span>
                    <span className={zhStyles.ratioTrack}>
                      <i style={{ width: `${Math.min(100, Math.max(0, pct)).toFixed(1)}%` }} />
                    </span>
                    <span className="wb-num">{pct.toFixed(1)}%</span>
                  </div>
                ) : !hasReg && !hasIn ? (
                  <div className={zhStyles.nullBox}>
                    <b>动态人数暂无数据：</b>
                    {result.date} 日报的「在册 / 实际在押」返回空值，按原口径留空不补零。
                  </div>
                ) : null}

                {result.message ? (
                  <p className={zhStyles.noticeLine}>{result.message}</p>
                ) : null}

                <div className={zhStyles.duty4}>
                  <button
                    className={`${zhStyles.dcell} ${zhStyles.dcellCmd}`}
                    onClick={() => onZhzxDrilldown?.({
                      kind: 'situation',
                      date: result.date,
                      portalUrl: result.portal_url,
                    })}
                    title={`${result.date} 指挥长`}
                    type="button"
                  >
                    <span className={zhStyles.dcellKey}>指挥长</span>
                    <span className={zhStyles.dcellVal}>{result.commander || '—'}</span>
                  </button>
                  <button
                    className={`${zhStyles.dcell} ${zhStyles.dcellCmd}`}
                    onClick={() => onZhzxDrilldown?.({
                      kind: 'situation',
                      date: result.date,
                      portalUrl: result.portal_url,
                    })}
                    title={`${result.date} 值班长`}
                    type="button"
                  >
                    <span className={zhStyles.dcellKey}>值班长</span>
                    <span className={zhStyles.dcellVal}>{result.duty_leader || '—'}</span>
                  </button>
                  <button
                    className={zhStyles.dcell}
                    onClick={() => onZhzxDrilldown?.({
                      kind: 'situation',
                      date: result.date,
                      portalUrl: result.portal_url,
                    })}
                    title={`${result.date} 值班警力`}
                    type="button"
                  >
                    <span className={zhStyles.dcellKey}>值班警力</span>
                    <span className={zhStyles.dcellVal}>{result.duty_police || '—'}</span>
                  </button>
                  <button
                    className={zhStyles.dcell}
                    onClick={() => onZhzxDrilldown?.({
                      kind: 'situation',
                      date: result.date,
                      portalUrl: result.portal_url,
                    })}
                    title={`${result.date} 备勤警力`}
                    type="button"
                  >
                    <span className={zhStyles.dcellKey}>备勤警力</span>
                    <span className={zhStyles.dcellVal}>{result.reserve_police || '—'}</span>
                  </button>
                </div>

                <div className={zhStyles.secHead}>
                  <span>各单位主班领导（{result.units.length}）</span>
                  <button
                    className={zhStyles.linkAct}
                    onClick={() => onAsk(
                      `查 ${result.date} 各单位主班领导近 7 天的门禁进出记录，汇总成一张表`,
                      buildDeskChatContext({ card_id: 'zhzx_situation', date: result.date }),
                    )}
                    type="button"
                  >
                    门禁联动查进出 ›
                  </button>
                </div>

                {result.units.length === 0 ? (
                  <p className={zhStyles.emptyHint}>当日暂无下属单位主班领导明细。</p>
                ) : (
                  <div className={zhStyles.lgrid}>
                    {result.units.map((u) => (
                      <button
                        className={zhStyles.litem}
                        key={u.unit}
                        onClick={() => onZhzxDrilldown?.({
                          kind: 'unit',
                          unit: u.unit,
                          date: result.date,
                          portalUrl: result.portal_url,
                        })}
                        title={`${result.date} ${u.unit} · 主班领导 ${u.duty_leader || '—'} · 值班警力 ${u.duty_police || '—'} · 备勤 ${u.reserve_police || '—'}`}
                        type="button"
                      >
                        <span className={zhStyles.lunit}>{u.unit}</span>
                        <b>{u.duty_leader || '—'}</b>
                      </button>
                    ))}
                  </div>
                )}
              </>
            );
          }}
        />
      )}
    </DeskCard>
  );
}

type CustodySortMode = 'custody' | 'unit';

function sortUnits(units: readonly ZhzxUnitItem[], mode: CustodySortMode): ZhzxUnitItem[] {
  const copy = [...units];
  if (mode !== 'custody') return copy;
  copy.sort((a, b) => {
    const aVal = a.in_custody;
    const bVal = b.in_custody;
    if (aVal === null && bVal === null) return 0;
    if (aVal === null) return 1;
    if (bVal === null) return -1;
    if (bVal !== aVal) return bVal - aVal;
    return (b.registered ?? -1) - (a.registered ?? -1);
  });
  return copy;
}

/** 卡片 2：押犯情况（各单位叠层对比横向条 + 排序切换 + 点击单位查看 7 日走势）。 */
export function ZhzxCustodyCard({ onAsk, onZhzxDrilldown, size }: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const [selectedDate, setSelectedDate] = useState<string | undefined>(undefined);
  const [sortMode, setSortMode] = useState<CustodySortMode>('custody');

  const query = useDeskZhzxSituation(selectedDate);
  const data = query.data;

  const { todayIso, activeDate, isToday } = resolveZhzxDateState(selectedDate, data);

  const sub = !unconfirmed && data?.status === 'ok'
    ? `${data.is_today ? '今日' : `历史 · ${shortDate(data.date)}`} · ${data.units.length} 单位`
    : undefined;

  const isLoadingView = !unconfirmed
    && query.isFetching
    && (data === undefined || data.status !== 'ok');

  return (
    <DeskCard
      ask="这一周的实际在押人数分别是多少？各单位在册和实际在押对比怎么样？"
      deskContext={{ card_id: 'zhzx_custody', date: activeDate }}
      foot={(
        <div className={zhStyles.footRow}>
          <button
            className={styles.moreBtn}
            onClick={() => onZhzxDrilldown?.({
              kind: 'custody',
              date: activeDate,
              portalUrl: data?.portal_url,
            })}
            type="button"
          >
            近 7 日走势对比
            <Icon name="right" size={15} />
          </button>
          <ZhzxPortalLink url={data?.portal_url} />
        </div>
      )}
      headExtra={(
        <ZhzxDateControl
          date={activeDate}
          isToday={isToday}
          maxDate={todayIso}
          onSelectDate={setSelectedDate}
        />
      )}
      mono={ZHZX_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="押犯情况"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : isLoadingView ? (
        <CardSkeleton />
      ) : (
        <QueryBody
          query={query}
          render={(result) => {
            if (result.status !== 'ok') {
              return zhzxErrorState(result.status, result.message, () => { void query.refetch(); });
            }
            const hasReg = result.registered_total !== null;
            const hasIn = result.in_custody_total !== null;
            const hasBoth = hasReg && hasIn;
            const gap = hasBoth ? result.registered_total! - result.in_custody_total! : null;
            const rows = sortUnits(result.units, sortMode);
            const maxVal = Math.max(
              1,
              ...rows.map((u) => Math.max(u.registered ?? 0, u.in_custody ?? 0)),
            );
            const weekday = isoWeekday(result.date);

            return (
              <>
                {!result.is_today ? (
                  <div className={zhStyles.histBar}>
                    <span>
                      历史快照 · {result.date}
                      {weekday ? `（${weekday}）` : ''}
                    </span>
                    <button onClick={() => setSelectedDate(undefined)} type="button">
                      回到今日
                    </button>
                  </div>
                ) : null}

                {hasReg || hasIn ? (
                  <div className={zhStyles.cusTop}>
                    <span>
                      实际在押 <b className="wb-num">{fmtNum(result.in_custody_total)}</b>
                      {' / '}
                      在册 <b className="wb-num">{fmtNum(result.registered_total)}</b> 人
                    </span>
                    {gap !== null ? (
                      <span className={`${zhStyles.cusGap} wb-num`}>差额 {fmtNum(gap)}</span>
                    ) : null}
                  </div>
                ) : (
                  <div className={zhStyles.nullBox}>
                    <b>{result.date} 各单位押犯人数暂无数据：</b>
                    接口返回「在册 / 实际在押」为空值，请切换其他日期核对。
                  </div>
                )}

                {result.message ? (
                  <p className={zhStyles.noticeLine}>{result.message}</p>
                ) : null}

                <div className={zhStyles.cusBar}>
                  <div aria-hidden="true" className={zhStyles.cusLeg}>
                    <span><i className={zhStyles.legIn} />实际在押</span>
                    <span><i className={zhStyles.legReg} />在册</span>
                  </div>
                  <div aria-label="排序方式" className={zhStyles.sortGroup} role="group">
                    <button
                      aria-pressed={sortMode === 'custody'}
                      data-on={sortMode === 'custody' ? 'true' : 'false'}
                      onClick={() => setSortMode('custody')}
                      type="button"
                    >
                      按在押
                    </button>
                    <button
                      aria-pressed={sortMode === 'unit'}
                      data-on={sortMode === 'unit' ? 'true' : 'false'}
                      onClick={() => setSortMode('unit')}
                      type="button"
                    >
                      按单位
                    </button>
                  </div>
                </div>

                {rows.length === 0 ? (
                  <p className={zhStyles.emptyHint}>当前权限范围暂无各单位押犯明细。</p>
                ) : (
                  <div className={zhStyles.ulist}>
                    {rows.map((u) => {
                      const regWidth = u.registered !== null && u.registered > 0
                        ? Math.max(4, Math.round((u.registered / maxVal) * 100))
                        : 0;
                      const inWidth = u.in_custody !== null && u.in_custody > 0
                        ? Math.max(3, Math.round((u.in_custody / maxVal) * 100))
                        : 0;
                      const uHasBoth = u.registered !== null && u.in_custody !== null;
                      const uGap = uHasBoth ? u.registered! - u.in_custody! : null;
                      const tip = uHasBoth
                        ? `${result.date} ${u.unit}：实际在押 ${fmtNum(u.in_custody)} 人 / 在册 ${fmtNum(u.registered)} 人（差额 ${fmtNum(uGap)}）· 点击查看 7 日走势`
                        : `${result.date} ${u.unit}：暂无完整在册/在押人数 · 点击查看 7 日走势`;

                      return (
                        <button
                          className={zhStyles.urow}
                          key={u.unit}
                          onClick={() => onZhzxDrilldown?.({
                            kind: 'unit',
                            unit: u.unit,
                            date: result.date,
                            portalUrl: result.portal_url,
                          })}
                          title={tip}
                          type="button"
                        >
                          <span className={zhStyles.ulab}>{u.unit}</span>
                          <span aria-hidden="true" className={zhStyles.utrk}>
                            {regWidth > 0 ? (
                              <i className={zhStyles.ubReg} style={{ width: `${regWidth}%` }} />
                            ) : null}
                            {inWidth > 0 ? (
                              <i className={zhStyles.ubIn} style={{ width: `${inWidth}%` }} />
                            ) : null}
                          </span>
                          <span className={`${zhStyles.unum} wb-num`}>
                            {u.in_custody !== null ? <b>{fmtNum(u.in_custody)}</b> : '—'}
                            {' / '}
                            {fmtNum(u.registered)}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}

                <p className={styles.note}>格式为「实际在押 / 在册」；点击任意单位查看近 7 日变化。</p>
              </>
            );
          }}
        />
      )}
    </DeskCard>
  );
}

function ZhzxTrendChart({
  days,
  activeDate,
  unitLabel,
  onSelectDate,
}: {
  days: readonly ZhzxCustodyDayItem[];
  activeDate: string;
  unitLabel?: string;
  onSelectDate: (iso: string) => void;
}) {
  const { minV, span } = useMemo(() => {
    const vals: number[] = [];
    for (const day of days) {
      if (day.registered !== null) vals.push(day.registered);
      if (day.in_custody !== null) vals.push(day.in_custody);
    }
    const max = vals.length > 0 ? Math.max(...vals) : 1;
    const min = vals.length > 0 ? Math.max(0, Math.min(...vals) - Math.round(max * 0.04)) : 0;
    return { minV: min, span: Math.max(1, max - min) };
  }, [days]);

  if (days.length === 0) {
    return <p className={zhStyles.emptyHint}>近 7 日暂无趋势数据。</p>;
  }

  return (
    <>
      <div className={zhStyles.trendBars}>
        {days.map((day) => {
          const isCur = day.date === activeDate;
          const hReg = day.registered !== null
            ? Math.max(12, Math.round(((day.registered - minV) / span) * 66))
            : 4;
          const hIn = day.in_custody !== null
            ? Math.max(10, Math.round(((day.in_custody - minV) / span) * 66))
            : 4;
          const tip = day.registered !== null || day.in_custody !== null
            ? `${day.date}${unitLabel ? ` · ${unitLabel}` : ''}：实际在押 ${fmtNum(day.in_custody)} / 在册 ${fmtNum(day.registered)} 人`
            : `${day.date}${unitLabel ? ` · ${unitLabel}` : ''}：当日未上报动态人数`;
          return (
            <button
              aria-pressed={isCur}
              className={isCur ? `${zhStyles.tcol} ${zhStyles.tcolCur}` : zhStyles.tcol}
              key={day.date}
              onClick={() => onSelectDate(day.date)}
              title={tip}
              type="button"
            >
              <span className={zhStyles.tnum}>{fmtNum(day.in_custody)}</span>
              <span aria-hidden="true" className={zhStyles.tpair}>
                <i
                  className={day.in_custody === null
                    ? `${zhStyles.tbarIn} ${zhStyles.tbarNull}`
                    : zhStyles.tbarIn}
                  style={{ height: `${hIn}px` }}
                />
                <i
                  className={day.registered === null
                    ? `${zhStyles.tbarReg} ${zhStyles.tbarNull}`
                    : zhStyles.tbarReg}
                  style={{ height: `${hReg}px` }}
                />
              </span>
            </button>
          );
        })}
      </div>
      <div className={zhStyles.tx}>
        {days.map((day) => (
          <span
            className={day.date === activeDate ? zhStyles.txCur : undefined}
            key={day.date}
          >
            {shortDate(day.date)}
          </span>
        ))}
      </div>
    </>
  );
}

/** 指挥中心右侧只读下钻抽屉：支持监管态势全量表、押犯 7 日对比、单单位 7 日历史三种模式。 */
export function ZhzxDrilldownDrawer({
  target,
  onChangeTarget,
  onClose,
  onAsk,
}: {
  target: ZhzxDrilldownTarget | null;
  onChangeTarget: (next: ZhzxDrilldownTarget) => void;
  onClose: () => void;
  onAsk: Ask;
}) {
  const unconfirmed = useIdentityUnconfirmed();
  const visible = target !== null && !unconfirmed;
  const targetKind = target?.kind ?? null;
  const targetUnit = target?.kind === 'unit' ? target.unit : undefined;
  const targetDate = target?.date ?? '';

  // 固定 7 日趋势窗口右端点，点日柱切日时不跳窗；外部打开或切出窗口时重锚。
  const [windowEnd, setWindowEnd] = useState(targetDate);
  useEffect(() => {
    if (!targetDate) return;
    setWindowEnd((prev) => {
      if (!prev) return targetDate;
      const start = shiftIsoDate(prev, -6);
      if (targetDate < start || targetDate > prev) return targetDate;
      return prev;
    });
  }, [targetDate, targetKind, targetUnit]);

  const effectiveEnd = windowEnd || targetDate;
  const dateFrom = effectiveEnd ? shiftIsoDate(effectiveEnd, -6) : '';
  const dateTo = effectiveEnd;

  const trendQuery = useDeskZhzxCustodyTrend(dateFrom, dateTo, targetUnit, visible);
  const situationQuery = useDeskZhzxSituation(targetDate || undefined, visible && targetKind !== 'unit');

  const sitData = situationQuery.data;
  const trendData = trendQuery.data;
  const portalUrl = sitData?.portal_url ?? target?.portalUrl ?? null;

  const selectDrawerDay = (iso: string) => {
    if (target === null) return;
    if (target.kind === 'unit') {
      onChangeTarget({ kind: 'unit', unit: target.unit, date: iso, portalUrl });
    } else {
      onChangeTarget({ kind: target.kind, date: iso, portalUrl });
    }
  };

  const openUnit = (unitName: string) => {
    if (target === null) return;
    onChangeTarget({ kind: 'unit', unit: unitName, date: target.date, portalUrl });
  };

  const titleNode = !visible ? '' : target.kind === 'situation' ? (
    <div className={styles.drawerTitle}>
      <span>
        指挥中心 · {target.date}
        {isoWeekday(target.date) ? `（${isoWeekday(target.date)}）` : ''}
      </span>
      <small>监管态势与值班明细</small>
    </div>
  ) : target.kind === 'custody' ? (
    <div className={styles.drawerTitle}>
      <span>指挥中心 · 押犯情况对比</span>
      <small>各单位在册 / 实际在押（{target.date}）</small>
    </div>
  ) : (
    <div className={styles.drawerTitle}>
      <span>指挥中心 · 单位历史趋势</span>
      <small>{target.unit}（{target.date}）</small>
    </div>
  );

  const renderTrendBlock = () => {
    if (trendQuery.isPending) return <CardSkeleton />;
    if (trendQuery.isError) {
      return (
        <CardState
          action={(
            <button className="wb-btn wb-btn-sm" onClick={() => { void trendQuery.refetch(); }} type="button">
              重试
            </button>
          )}
          icon="alert"
          text="暂时无法加载近 7 日走势"
        />
      );
    }
    if (trendData === undefined) return null;
    if (trendData.status !== 'ok') {
      return zhzxErrorState(trendData.status, trendData.message, () => { void trendQuery.refetch(); });
    }
    return (
      <>
        <ZhzxTrendChart
          activeDate={targetDate}
          days={trendData.days}
          onSelectDate={selectDrawerDay}
          unitLabel={targetUnit}
        />
        {trendData.message ? <p className={zhStyles.noticeLine}>{trendData.message}</p> : null}
      </>
    );
  };

  const askAndClose = (question: string, cardId: 'zhzx_situation' | 'zhzx_custody') => {
    onAsk(question, buildDeskChatContext({ card_id: cardId, date: targetDate }));
    onClose();
  };

  return (
    <Drawer
      destroyOnHidden
      extra={visible ? (
        <div className={styles.drawerActions}>
          <ZhzxPortalLink url={portalUrl} />
          <button className="wb-btn wb-btn-sm" onClick={onClose} type="button">
            关闭
          </button>
        </div>
      ) : null}
      onClose={onClose}
      open={visible}
      size={580}
      title={titleNode}
    >
      {!visible ? null : target.kind === 'unit' ? (
        <>
          <p className={`${zhStyles.drawerSectionTitle} ${zhStyles.drawerSectionTitleFirst}`}>
            {target.unit} · 近 7 日在押 / 在册走势（点击柱条切日）
          </p>
          {renderTrendBlock()}
          {trendData?.status === 'ok' && trendData.days.length > 0 ? (() => {
            const hasLeader = trendData.days.some((d) => Boolean(d.duty_leader));
            const reversed = [...trendData.days].reverse();
            return (
              <div className={zhStyles.drawerTableWrap}>
                <table className={zhStyles.drawerTable}>
                  <thead>
                    <tr>
                      <th>日期</th>
                      {hasLeader ? <th>主班领导</th> : null}
                      <th>在册</th>
                      <th>实际在押</th>
                      <th>差额</th>
                    </tr>
                  </thead>
                  <tbody>
                    {reversed.map((day) => {
                      const gap = day.registered !== null && day.in_custody !== null
                        ? day.registered - day.in_custody
                        : null;
                      return (
                        <tr key={day.date}>
                          <td>
                            {day.date}
                            {day.date === target.date ? (
                              <>
                                {' '}
                                <span className={styles.tagInfo}>当前</span>
                              </>
                            ) : null}
                          </td>
                          {hasLeader ? <td>{day.duty_leader || '—'}</td> : null}
                          <td>{fmtNum(day.registered)}</td>
                          <td><b>{fmtNum(day.in_custody)}</b></td>
                          <td>{fmtNum(gap)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            );
          })() : null}

          <div className={zhStyles.drawerBottomBar}>
            <button
              className="wb-btn wb-btn-primary wb-btn-sm"
              onClick={() => askAndClose(
                `查 ${target.unit} 近一周的押犯情况和主班领导值班记录`,
                'zhzx_custody',
              )}
              type="button"
            >
              <Icon name="sparkle" size={14} />
              就该单位问 AI
            </button>
            <span className={zhStyles.drawerSpacer} />
            <button className="wb-btn wb-btn-sm" onClick={onClose} type="button">
              关闭
            </button>
          </div>
        </>
      ) : situationQuery.isPending ? (
        <CardSkeleton />
      ) : situationQuery.isError ? (
        <CardState
          action={(
            <button className="wb-btn wb-btn-sm" onClick={() => { void situationQuery.refetch(); }} type="button">
              重试
            </button>
          )}
          icon="alert"
          text="暂时无法加载指挥中心明细"
        />
      ) : sitData === undefined ? null : sitData.status !== 'ok' ? (
        zhzxErrorState(sitData.status, sitData.message, () => { void situationQuery.refetch(); })
      ) : target.kind === 'situation' ? (
        <>
          <div className={zhStyles.hero2}>
            <div className={sitData.registered_total !== null
              ? `${zhStyles.hbox} ${zhStyles.hboxStatic}`
              : `${zhStyles.hbox} ${zhStyles.hboxStatic} ${zhStyles.hboxEmpty}`}
            >
              <div className={zhStyles.hlbl}><span>在册人数</span></div>
              <div className={zhStyles.hval}>
                <b className="wb-num">{fmtNum(sitData.registered_total)}</b>
                {sitData.registered_total !== null ? <span>人</span> : null}
              </div>
            </div>
            <div className={sitData.in_custody_total !== null
              ? `${zhStyles.hbox} ${zhStyles.hboxFocus} ${zhStyles.hboxStatic}`
              : `${zhStyles.hbox} ${zhStyles.hboxFocus} ${zhStyles.hboxStatic} ${zhStyles.hboxEmpty}`}
            >
              <div className={zhStyles.hlbl}><span>实际在押人数</span></div>
              <div className={zhStyles.hval}>
                <b className="wb-num">{fmtNum(sitData.in_custody_total)}</b>
                {sitData.in_custody_total !== null ? <span>人</span> : null}
              </div>
            </div>
          </div>

          <div className={zhStyles.duty4}>
            <div className={`${zhStyles.dcell} ${zhStyles.dcellCmd} ${zhStyles.dcellStatic}`}>
              <span className={zhStyles.dcellKey}>指挥长</span>
              <span className={zhStyles.dcellVal}>{sitData.commander || '—'}</span>
            </div>
            <div className={`${zhStyles.dcell} ${zhStyles.dcellCmd} ${zhStyles.dcellStatic}`}>
              <span className={zhStyles.dcellKey}>值班长</span>
              <span className={zhStyles.dcellVal}>{sitData.duty_leader || '—'}</span>
            </div>
            <div className={`${zhStyles.dcell} ${zhStyles.dcellStatic}`}>
              <span className={zhStyles.dcellKey}>值班警力</span>
              <span className={zhStyles.dcellVal}>{sitData.duty_police || '—'}</span>
            </div>
            <div className={`${zhStyles.dcell} ${zhStyles.dcellStatic}`}>
              <span className={zhStyles.dcellKey}>备勤警力</span>
              <span className={zhStyles.dcellVal}>{sitData.reserve_police || '—'}</span>
            </div>
          </div>

          <p className={zhStyles.drawerSectionTitle}>
            近 7 日实际在押 / 在册走势（点击日期切换）
          </p>
          {renderTrendBlock()}

          <p className={zhStyles.drawerSectionTitle}>
            各单位主班领导与警力明细（共 {sitData.units.length} 个单位）
          </p>
          {sitData.units.length === 0 ? (
            <p className={zhStyles.emptyHint}>当日暂无单位明细。</p>
          ) : (
            <div className={zhStyles.drawerTableWrap}>
              <table className={zhStyles.drawerTable}>
                <thead>
                  <tr>
                    <th>单位</th>
                    <th>主班领导</th>
                    <th>值班警力</th>
                    <th>备勤警力</th>
                    <th>在押 / 在册</th>
                  </tr>
                </thead>
                <tbody>
                  {sitData.units.map((u) => (
                    <tr key={u.unit}>
                      <td>
                        <button
                          className={zhStyles.unitLinkBtn}
                          onClick={() => openUnit(u.unit)}
                          type="button"
                        >
                          {u.unit}
                        </button>
                      </td>
                      <td><b>{u.duty_leader || '—'}</b></td>
                      <td>{u.duty_police || '—'}</td>
                      <td>{u.reserve_police || '—'}</td>
                      <td>
                        {fmtNum(u.in_custody)} / {fmtNum(u.registered)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <div className={zhStyles.drawerBottomBar}>
            <button
              className="wb-btn wb-btn-primary wb-btn-sm"
              onClick={() => askAndClose(
                `查 ${sitData.date} 各单位主班领导近 7 天的门禁进出记录，汇总成一张表`,
                'zhzx_situation',
              )}
              type="button"
            >
              <Icon name="sparkle" size={14} />
              联动查主班领导门禁
            </button>
            <span className={zhStyles.drawerSpacer} />
            <button className="wb-btn wb-btn-sm" onClick={onClose} type="button">
              关闭
            </button>
          </div>
        </>
      ) : (
        <>
          <p className={`${zhStyles.drawerSectionTitle} ${zhStyles.drawerSectionTitleFirst}`}>
            近 7 日实际在押 / 在册对比（点击柱条切日）
          </p>
          {renderTrendBlock()}

          <p className={zhStyles.drawerSectionTitle}>
            {sitData.date} 各单位在册 / 实际在押明细
          </p>
          {sitData.units.length === 0 ? (
            <p className={zhStyles.emptyHint}>当日暂无单位明细。</p>
          ) : (
            <div className={zhStyles.drawerTableWrap}>
              <table className={zhStyles.drawerTable}>
                <thead>
                  <tr>
                    <th>单位</th>
                    <th>在册</th>
                    <th>实际在押</th>
                    <th>差额</th>
                  </tr>
                </thead>
                <tbody>
                  {sitData.units.map((u) => {
                    const uGap = u.registered !== null && u.in_custody !== null
                      ? u.registered - u.in_custody
                      : null;
                    return (
                      <tr key={u.unit}>
                        <td>
                          <button
                            className={zhStyles.unitLinkBtn}
                            onClick={() => openUnit(u.unit)}
                            type="button"
                          >
                            {u.unit}
                          </button>
                        </td>
                        <td>{fmtNum(u.registered)}</td>
                        <td><b>{fmtNum(u.in_custody)}</b></td>
                        <td>{fmtNum(uGap)}</td>
                      </tr>
                    );
                  })}
                </tbody>
                {sitData.registered_total !== null || sitData.in_custody_total !== null ? (
                  <tfoot>
                    <tr>
                      <td>全狱合计</td>
                      <td>{fmtNum(sitData.registered_total)}</td>
                      <td>{fmtNum(sitData.in_custody_total)}</td>
                      <td>
                        {sitData.registered_total !== null && sitData.in_custody_total !== null
                          ? fmtNum(sitData.registered_total - sitData.in_custody_total)
                          : '—'}
                      </td>
                    </tr>
                  </tfoot>
                ) : null}
              </table>
            </div>
          )}

          <div className={zhStyles.drawerBottomBar}>
            <button
              className="wb-btn wb-btn-primary wb-btn-sm"
              onClick={() => askAndClose(
                '这一周的实际在押人数分别是多少？各单位变化怎么样？',
                'zhzx_custody',
              )}
              type="button"
            >
              <Icon name="sparkle" size={14} />
              问 AI 分析一周变化
            </button>
            <span className={zhStyles.drawerSpacer} />
            <button className="wb-btn wb-btn-sm" onClick={onClose} type="button">
              关闭
            </button>
          </div>
        </>
      )}
    </Drawer>
  );
}
