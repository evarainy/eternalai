import { useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Drawer } from 'antd';
import { Link } from 'react-router-dom';
import {
  drilldownDeskZhyw,
  searchDeskZhywInmates,
} from '../../api/desk';
import type {
  DeskZhywStatus,
  ZhywInmateSummary,
  ZhywMetricKey,
  ZhywSummaryCounts,
} from '../../api/desk';
import { useIdentityUnconfirmed } from '../../app/identity';
import { buildDeskChatContext } from '../../contracts/deskContext';
import { launchSystemSso } from '../../shared/systems/systems';
import {
  deskZhywDrilldownQueryPrefix,
  subscribeZhywBindingChanged,
} from '../../shared/systems/zhywBindingState';
import { Icon } from '../../shared/ui/Icon';
import { useAuthStore } from '../../stores/authStore';
import {
  formatClock,
  useDeskZhywSummary,
  useDeskZhywTodos,
} from './deskData';
import {
  CardSkeleton,
  CardState,
  DeskCard,
  QueryBody,
} from './deskCardPrimitives';
import type { Ask, CardProps, ZhywDrilldownTarget } from './deskCardPrimitives';
import { formatShortDate } from './deskFormatters';
import styles from './Desk.module.css';

const ZHYW_MONO = ['综', '#0f7b7b'] as const;

function fmtNum(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '–';
  return value.toLocaleString('zh-CN');
}

function isSafeHttpUrl(raw: string | null | undefined): raw is string {
  if (!raw) return false;
  try {
    const parsed = new URL(raw);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

function formatSyncSub(scopeLabel: string | null, syncedAt: string | null): string | undefined {
  const clock = syncedAt ? formatClock(Date.parse(syncedAt)) : null;
  const parts = [scopeLabel ?? '综合业务', clock].filter(Boolean);
  return parts.length > 0 ? parts.join(' · ') : undefined;
}

function zhywErrorState(
  status: Exclude<DeskZhywStatus, 'ok'>,
  message: string | null,
  onRetry?: () => void,
): ReactNode {
  if (status === 'unbound' || status === 'account_mismatch') {
    return (
      <CardState
        action={<Link className="wb-btn wb-btn-sm" to="/apps">前往软件中心</Link>}
        icon="lock"
        note="绑定本人综合业务平台账号后这里显示实时数据"
        text={message || (status === 'account_mismatch' ? '综合业务账号绑定核验未通过' : '还没有绑定综合业务平台账号')}
      />
    );
  }
  if (status === 'oa_login_required') {
    return (
      <CardState
        action={<Link className="wb-btn wb-btn-sm" to="/settings/bindings">前往绑定</Link>}
        icon="lock"
        note="综合业务只读接口需核验本人 OA 登录身份"
        text={message || '请先完成 OA 账号绑定或重新登录'}
      />
    );
  }
  if (status === 'permission_denied') {
    return (
      <CardState
        icon="ban"
        text={message || '当前账号无综合业务查询权限'}
      />
    );
  }
  if (status === 'not_configured') {
    return (
      <CardState
        icon="alert"
        text={message || '当前环境尚未启用综合业务只读接口'}
      />
    );
  }
  return (
    <CardState
      action={onRetry === undefined ? undefined : (
        <button className="wb-btn wb-btn-sm" onClick={onRetry} type="button">
          重试
        </button>
      )}
      icon={status === 'timeout' ? 'clock' : 'alert'}
      text={message || '暂时无法读取综合业务数据'}
    />
  );
}

/** 复用现有综合业务平台 SSO 免登入口。 */
function ZhywSsoLink({ label = '打开综合业务平台' }: { label?: string }) {
  const generation = useAuthStore((state) => state.generation);
  const unconfirmed = useIdentityUnconfirmed();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleOpen = async () => {
    if (unconfirmed) return;
    setBusy(true);
    setError(null);
    const outcome = await launchSystemSso('zhyw', generation);
    if (outcome.kind === 'stale') return;
    setBusy(false);
    if (outcome.kind === 'error') setError(outcome.message);
  };

  return (
    <span className={styles.ssoFootWrap}>
      <button
        aria-busy={busy}
        className={styles.moreBtn}
        disabled={busy || unconfirmed}
        onClick={() => { void handleOpen(); }}
        type="button"
      >
        {busy ? '正在打开…' : label}
        <Icon name="open" size={15} />
      </button>
      {error !== null ? <span className={styles.ssoInlineErr} role="alert">{error}</span> : null}
    </span>
  );
}

function buildCustodyNote(c: ZhywSummaryCounts): string {
  const parts: string[] = [];
  if (c.zc_nan !== null) {
    const minor = c.zc_nan_wcn !== null && c.zc_nan_wcn > 0 ? `（含未成年 ${fmtNum(c.zc_nan_wcn)} 人）` : '';
    parts.push(`男犯 ${fmtNum(c.zc_nan)}${minor}`);
  }
  if (c.zc_nv !== null) {
    const minor = c.zc_nv_wcn !== null && c.zc_nv_wcn > 0 ? `（含未成年 ${fmtNum(c.zc_nv_wcn)} 人）` : '';
    parts.push(c.zc_nv === 0 ? '女犯 0' : `女犯 ${fmtNum(c.zc_nv)}${minor}`);
  }
  parts.push('寄押属独立口径不计入在册。');
  return parts.join(' · ');
}

/** 押犯态势卡（对应 v8 BLK.v8custody）。 */
export function ZhywCustodyCard({ onAsk, size, onDrilldown }: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const query = useDeskZhywSummary();
  const scopeLabel = !unconfirmed && query.data?.status === 'ok' ? query.data.scope_label : null;
  const sub = !unconfirmed && query.data?.status === 'ok'
    ? formatSyncSub(query.data.scope_label, query.data.synced_at)
    : undefined;

  const openMetric = (metricKey: ZhywMetricKey, label: string, count: number | null) => {
    if (unconfirmed) return;
    onDrilldown?.({ cardId: 'zhyw_custody', metricKey, label, count, scopeLabel });
  };

  return (
    <DeskCard
      ask="今天在押、寄押和不在押人员情况怎么样？"
      deskContext={{ card_id: 'zhyw_custody' }}
      foot={<ZhywSsoLink />}
      mono={ZHYW_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="押犯态势"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : (
        <QueryBody
          query={query}
        render={(data) => {
          if (data.status !== 'ok' || data.counts === null) {
            return zhywErrorState(
              data.status === 'ok' ? 'protocol_error' : data.status,
              data.message,
              () => { void query.refetch(); },
            );
          }
          const c = data.counts;
          const zyVal = c.zy ?? 0;
          const bzyVal = c.bzy ?? 0;
          const hasRatio = c.zy !== null && c.bzy !== null && zyVal + bzyVal > 0;
          const total = zyVal + bzyVal;
          const pctZy = hasRatio ? (zyVal / total) * 100 : 0;
          const pctBzy = hasRatio ? (bzyVal / total) * 100 : 0;

          const awayFields: readonly { key: ZhywMetricKey; label: string; value: number | null }[] = [
            { key: 'zy_jwjz', label: '监外就诊', value: c.zy_jwjz },
            { key: 'zy_jwzy', label: '监外住院', value: c.zy_jwzy },
            { key: 'zy_ljtq', label: '离监探亲', value: c.zy_ljtq },
            { key: 'zy_txljtq', label: '特许离监探亲', value: c.zy_txljtq },
          ];
          const nonZeroAway = awayFields.filter((item) => item.value !== null && item.value > 0);
          const zeroAwayLabels = awayFields.filter((item) => item.value === 0).map((item) => item.label);
          const missingAwayLabels = awayFields.filter((item) => item.value === null).map((item) => item.label);

          const bzyItems: readonly { key: ZhywMetricKey; label: string; value: number | null }[] = [
            { key: 'bzy_zyjwzx', label: '暂予监外执行', value: c.bzy_zyjwzx },
            { key: 'bzy_jhzs', label: '解回再审', value: c.bzy_jhzs },
            { key: 'bzy_tt', label: '脱逃', value: c.bzy_tt },
          ];

          return (
            <>
              <div className={styles.figure}>
                <button
                  className={styles.figureBtn}
                  onClick={() => openMetric('zy', '在押', c.zy)}
                  title="点击下钻在押名单"
                  type="button"
                >
                  <b className="wb-num">{fmtNum(c.zy)}</b>
                </button>
                <span className={styles.figureMeta}>
                  在押（
                  <button
                    className={styles.inlineMetricBtn}
                    onClick={() => openMetric('zc', '在册', c.zc)}
                    type="button"
                  >
                    在册 <em className="wb-num">{fmtNum(c.zc)}</em>
                  </button>
                  {' · '}
                  <button
                    className={styles.inlineMetricBtn}
                    onClick={() => openMetric('jyrs', '寄押', c.jyrs)}
                    type="button"
                  >
                    寄押 <em className="wb-num">{fmtNum(c.jyrs)}</em>
                  </button>
                  {' · '}
                  <button
                    className={styles.inlineMetricBtn}
                    onClick={() => openMetric('jrsy', '今日收押', c.jrsy)}
                    type="button"
                  >
                    今日收押 <em className="wb-num">{fmtNum(c.jrsy)}</em>
                  </button>
                  ）
                </span>
              </div>

              {hasRatio ? (
                <div className={styles.v8Strip}>
                  {zyVal > 0 ? (
                    <button
                      aria-label={`在押 ${fmtNum(c.zy)} 人，点击下钻`}
                      className={styles.v8StripSeg}
                      onClick={() => openMetric('zy', '在押', c.zy)}
                      style={{ width: `${pctZy}%`, background: '#0f7b7b' }}
                      title={`在押 ${fmtNum(c.zy)} 人 · 点击下钻名单`}
                      type="button"
                    />
                  ) : null}
                  {bzyVal > 0 ? (
                    <button
                      aria-label={`不在押 ${fmtNum(c.bzy)} 人，点击下钻`}
                      className={styles.v8StripSeg}
                      onClick={() => openMetric('bzy', '不在押', c.bzy)}
                      style={{ width: `${pctBzy}%`, background: 'var(--text-3)' }}
                      title={`不在押 ${fmtNum(c.bzy)} 人 · 点击下钻名单`}
                      type="button"
                    />
                  ) : null}
                </div>
              ) : null}

              {nonZeroAway.length > 0 ? (
                <div className={styles.v8AwayWarn}>
                  <span className={styles.v8AwayLabel}>离监外出：</span>
                  <span className={styles.v8AwayLinks}>
                    {nonZeroAway.map((item) => (
                      <button
                        className={styles.v8AwayPill}
                        key={item.key}
                        onClick={() => openMetric(item.key, item.label, item.value)}
                        type="button"
                      >
                        {item.label} <b className="wb-num">{fmtNum(item.value)}</b>
                      </button>
                    ))}
                    {missingAwayLabels.length > 0 ? (
                      <small>（{missingAwayLabels.join('、')}未返回）</small>
                    ) : null}
                  </span>
                </div>
              ) : missingAwayLabels.length === 0 ? (
                <div className={styles.v8Calm}>
                  ● 当前无离监外出（监外就诊 / 住院 / 探亲均为 0）
                </div>
              ) : (
                <div className={styles.v8AwayPartial}>
                  ● {zeroAwayLabels.length > 0 ? `${zeroAwayLabels.join(' / ')} 均为 0` : '未检测到在途离监项'}；
                  {missingAwayLabels.join('、')}未返回
                </div>
              )}

              <div className={styles.v8Grid3}>
                {bzyItems.map((item) => (
                  <button
                    className={styles.v8Chip}
                    key={item.key}
                    onClick={() => openMetric(item.key, item.label, item.value)}
                    title={`不在押 · ${item.label} ${fmtNum(item.value)} 人 · 点击下钻名单`}
                    type="button"
                  >
                    <b className="wb-num">{fmtNum(item.value)}</b>
                    <span>{item.label}</span>
                  </button>
                ))}
              </div>

              <p className={styles.note}>{buildCustodyNote(c)}</p>
            </>
          );
        }}
        />
      )}
    </DeskCard>
  );
}

/** 释放预警卡（对应 v8 BLK.v8release）。 */
export function ZhywReleaseCard({ onAsk, size, onDrilldown }: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const query = useDeskZhywSummary();
  const scopeLabel = !unconfirmed && query.data?.status === 'ok' ? query.data.scope_label : null;
  const sub = !unconfirmed && query.data?.status === 'ok'
    ? formatSyncSub(query.data.scope_label, query.data.synced_at)
    : undefined;

  const openMetric = (metricKey: ZhywMetricKey, label: string, count: number | null) => {
    if (unconfirmed) return;
    onDrilldown?.({ cardId: 'zhyw_release', metricKey, label, count, scopeLabel });
  };

  return (
    <DeskCard
      ask="今天和未来 7 天预计释放多少人？本月还剩多少待释？"
      deskContext={{ card_id: 'zhyw_release' }}
      foot={<ZhywSsoLink />}
      mono={ZHYW_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="释放预警"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : (
        <QueryBody
          query={query}
        render={(data) => {
          if (data.status !== 'ok' || data.counts === null) {
            return zhywErrorState(
              data.status === 'ok' ? 'protocol_error' : data.status,
              data.message,
              () => { void query.refetch(); },
            );
          }
          const c = data.counts;
          const done = c.sf_bysf;
          const left = c.sf_bywsf;
          const monthTotal = done !== null && left !== null ? done + left : null;
          const pct = monthTotal !== null && monthTotal > 0 && done !== null
            ? Math.min(100, (done / monthTotal) * 100)
            : 0;

          const hero: readonly { key: ZhywMetricKey; label: string; value: number | null; tone: 'hot' | 'warn' | 'plain' }[] = [
            { key: 'sf_0', label: '今日释放', value: c.sf_0, tone: (c.sf_0 ?? 0) > 0 ? 'hot' : 'plain' },
            { key: 'sf_7', label: '7 天内', value: c.sf_7, tone: (c.sf_7 ?? 0) > 0 ? 'warn' : 'plain' },
            { key: 'sf_30', label: '30 天内', value: c.sf_30, tone: 'plain' },
          ];
          const win: readonly { key: ZhywMetricKey; label: string; value: number | null }[] = [
            { key: 'sf_60', label: '60 天内', value: c.sf_60 },
            { key: 'sf_90', label: '90 天内', value: c.sf_90 },
            { key: 'sf_180', label: '180 天内', value: c.sf_180 },
          ];

          return (
            <>
              <div className={`${styles.v8Grid3} ${styles.v8GridGap}`}>
                {hero.map((item) => (
                  <button
                    className={styles.v8Chip}
                    data-tone={item.tone}
                    key={item.key}
                    onClick={() => openMetric(item.key, item.label, item.value)}
                    title={`${item.label} ${fmtNum(item.value)} 人 · 点击下钻名单`}
                    type="button"
                  >
                    <b className="wb-num">{fmtNum(item.value)}</b>
                    <span>{item.label}</span>
                  </button>
                ))}
              </div>

              <div className={styles.meter}>
                <p>
                  <span>本月释放进度</span>
                  <span className={styles.meterActions}>
                    <button
                      className={styles.inlineMetricBtn}
                      onClick={() => openMetric('sf_bysf', '本月已释', done)}
                      type="button"
                    >
                      已释 <em className="wb-num">{fmtNum(done)}</em>
                    </button>
                    {' / 应释 '}
                    <em className="wb-num">{fmtNum(monthTotal)}</em>
                    {'（'}
                    <button
                      className={styles.inlineMetricBtn}
                      onClick={() => openMetric('sf_bywsf', '本月待释', left)}
                      type="button"
                    >
                      待释 <em className="wb-num">{fmtNum(left)}</em>
                    </button>
                    {'）'}
                  </span>
                </p>
                <div><i style={{ width: `${pct.toFixed(1)}%` }} /></div>
              </div>

              <div className={styles.v8Win}>
                {win.map((item) => (
                  <button
                    className={styles.v8WinBtn}
                    key={item.key}
                    onClick={() => openMetric(item.key, item.label, item.value)}
                    title={`${item.label} ${fmtNum(item.value)} 人（含前期累计）· 点击下钻名单`}
                    type="button"
                  >
                    <b className="wb-num">{fmtNum(item.value)}</b>
                    <span>{item.label}</span>
                  </button>
                ))}
              </div>

              <p className={styles.note}>
                各天数档位为包含累计口径；
                <button
                  className={styles.inlineMetricBtn}
                  onClick={() => openMetric('sf_xy', '下月预计释放', c.sf_xy)}
                  type="button"
                >
                  下月预计释放 <em className="wb-num">{fmtNum(c.sf_xy)}</em> 人
                </button>
                。
              </p>
            </>
          );
        }}
        />
      )}
    </DeskCard>
  );
}

/** 重点罪犯卡（对应 v8 BLK.v8key）。 */
export function ZhywKeyCard({ onAsk, size, onDrilldown }: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const query = useDeskZhywSummary();
  const scopeLabel = !unconfirmed && query.data?.status === 'ok' ? query.data.scope_label : null;
  const sub = !unconfirmed && query.data?.status === 'ok' && query.data.counts !== null
    ? query.data.counts.zc !== null
      ? `占在册 ${fmtNum(query.data.counts.zc)} 比`
      : formatSyncSub(query.data.scope_label, query.data.synced_at)
    : undefined;

  const openMetric = (metricKey: ZhywMetricKey, label: string, count: number | null) => {
    if (unconfirmed) return;
    onDrilldown?.({ cardId: 'zhyw_key', metricKey, label, count, scopeLabel });
  };

  return (
    <DeskCard
      ask="目前三类罪犯和重点罪类的分布占比是多少？"
      deskContext={{ card_id: 'zhyw_key' }}
      foot={<ZhywSsoLink />}
      mono={ZHYW_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="重点罪犯"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : (
        <QueryBody
          query={query}
        render={(data) => {
          if (data.status !== 'ok' || data.counts === null) {
            return zhywErrorState(
              data.status === 'ok' ? 'protocol_error' : data.status,
              data.message,
              () => { void query.refetch(); },
            );
          }
          const c = data.counts;
          const zc = c.zc;
          const barDefs: readonly { key: ZhywMetricKey; label: string; value: number | null }[] = [
            { key: 'sfsd', label: '涉毒犯', value: c.sfsd },
            { key: 'slzf', label: '三类罪犯', value: c.slzf },
            { key: 'se', label: '涉恶犯', value: c.se },
            { key: 'shei', label: '涉黑犯', value: c.shei },
            { key: 'sfsq', label: '涉枪犯', value: c.sfsq },
            { key: 'xjf', label: '邪教犯', value: c.xjf },
            { key: 'gj', label: '外籍犯', value: c.gj },
          ];
          const activeBars = barDefs
            .filter((item): item is { key: ZhywMetricKey; label: string; value: number } => item.value !== null && item.value > 0)
            .sort((a, b) => b.value - a.value);
          const zeroBars = barDefs.filter((item) => item.value === 0);
          const foldText = zeroBars.length > 0
            ? `${zeroBars.map((item) => `${item.label.replace(/犯$/, '')} 0`).join(' · ')} 已折叠`
            : '';
          const maxBar = Math.max(1, ...activeBars.map((item) => item.value));

          const pills: { key: ZhywMetricKey; label: string; value: number | null; hot?: boolean }[] = [
            { key: 'sh', label: '死缓', value: c.sh, hot: (c.sh ?? 0) > 0 },
            { key: 'wq', label: '无期', value: c.wq },
            { key: 'zc_nan_wcn', label: '男未成年', value: c.zc_nan_wcn },
          ];
          if (c.zc_nv_wcn !== null && c.zc_nv_wcn > 0) {
            pills.push({ key: 'zc_nv_wcn', label: '女未成年', value: c.zc_nv_wcn });
          }

          return (
            <>
              {activeBars.length === 0 ? (
                <p className={styles.note}>当前范围暂无已统计的重点罪类记录。</p>
              ) : (
                <div className={styles.bars}>
                  {activeBars.map((bar) => {
                    const pctText = zc !== null && zc > 0 ? `（占在册 ${((bar.value / zc) * 100).toFixed(1)}%）` : '';
                    return (
                      <button
                        className={`${styles.bar} ${styles.v8BarBtn}`}
                        key={bar.key}
                        onClick={() => openMetric(bar.key, bar.label, bar.value)}
                        title={`${bar.label} ${fmtNum(bar.value)} 人${pctText} · 点击下钻名单`}
                        type="button"
                      >
                        <span>{bar.label}</span>
                        <span className={styles.barTrack}>
                          <i className={styles.v8TealFill} style={{ width: `${(bar.value / maxBar) * 100}%` }} />
                        </span>
                        <b className="wb-num">{fmtNum(bar.value)}</b>
                      </button>
                    );
                  })}
                </div>
              )}

              <div className={styles.v8PillsWrap}>
                <div className={styles.v8PillsHead}>
                  <span>重刑与特殊关注</span>
                  {foldText ? <span>{foldText}</span> : null}
                </div>
                <div className={styles.v8Pills}>
                  {pills.map((pill) => (
                    <button
                      className={styles.v8Pill}
                      data-hot={pill.hot ? 'true' : 'false'}
                      key={pill.key}
                      onClick={() => openMetric(pill.key, pill.label, pill.value)}
                      title={`${pill.label} ${fmtNum(pill.value)} 人 · 点击下钻名单`}
                      type="button"
                    >
                      {pill.label} <b className="wb-num">{fmtNum(pill.value)}</b>
                    </button>
                  ))}
                </div>
              </div>

              <p className={styles.note}>罪类标签可重叠，不作加总。</p>
            </>
          );
        }}
        />
      )}
    </DeskCard>
  );
}

/** 综合业务待办卡：展示权威 total 与当前页列表，不将本页切片伪造成全量统计。 */
export function ZhywTodoCard({ onAsk, size }: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const [page, setPage] = useState(1);

  const query = useDeskZhywTodos(page, 20);
  const sub = !unconfirmed && query.data?.status === 'ok'
    ? [
      `共 ${fmtNum(query.data.total)} 件`,
      query.data.synced_at ? formatClock(Date.parse(query.data.synced_at)) : null,
    ].filter(Boolean).join(' · ')
    : undefined;
  const pageCount = !unconfirmed && query.data?.status === 'ok' ? query.data.page_count : 0;

  return (
    <DeskCard
      ask="综合业务平台里有哪些待办流程需要我处理？"
      deskContext={{ card_id: 'zhyw_todo', page }}
      foot={(
        <>
          {pageCount > 1 ? (
            <div className={styles.cardPager}>
              <button
                className="wb-btn wb-btn-sm"
                disabled={page <= 1 || query.isFetching}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                type="button"
              >
                上一页
              </button>
              <span className="wb-num">{page} / {pageCount}</span>
              <button
                className="wb-btn wb-btn-sm"
                disabled={page >= pageCount || query.isFetching}
                onClick={() => setPage((p) => Math.min(pageCount, p + 1))}
                type="button"
              >
                下一页
              </button>
            </div>
          ) : null}
          <ZhywSsoLink />
        </>
      )}
      mono={ZHYW_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="综合业务待办"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : (
        <QueryBody
          query={query}
        render={(data) => {
          if (data.status !== 'ok') {
            return zhywErrorState(data.status, data.message, () => { void query.refetch(); });
          }
          const pageCategoryCount = new Set(
            data.items.map((item) => item.proc_def_name?.trim()).filter((v): v is string => Boolean(v)),
          ).size;

          if (data.total === 0 && data.items.length === 0) {
            return <CardState icon="check" text="综合业务平台当前没有待办流程" />;
          }

          return (
            <>
              <div className={styles.kpis}>
                <span>
                  <b className="wb-num">{fmtNum(data.total)}</b>
                  待办总数
                </span>
                <span>
                  <b className="wb-num">{fmtNum(data.items.length)}</b>
                  本页显示
                </span>
                <span>
                  <b className="wb-num">{fmtNum(pageCategoryCount)}</b>
                  本页类别
                </span>
              </div>

              {data.items.map((item) => {
                const meta = [item.proc_def_name, item.start_dept_name].filter(Boolean).join(' · ');
                const dateText = formatShortDate(item.create_time);
                const handleUrl = isSafeHttpUrl(item.handle_url) ? item.handle_url : null;
                const rowBody = (
                  <>
                    <span className={styles.listMain}>
                      <span className={styles.listTitle}>{item.proc_inst_name}</span>
                      {meta ? <span className={styles.listSub}>{meta}</span> : null}
                    </span>
                    {dateText ? <small className="wb-num">{dateText}</small> : null}
                    <span className={handleUrl !== null ? styles.tagInfo : styles.tagMute}>
                      {handleUrl !== null ? '办理' : '不可直达'}
                    </span>
                  </>
                );
                if (handleUrl !== null) {
                  return (
                    <a
                      className={styles.listRow}
                      href={handleUrl}
                      key={item.task_id}
                      rel="noopener noreferrer"
                      target="_blank"
                    >
                      {rowBody}
                    </a>
                  );
                }
                return (
                  <div className={styles.listRow} key={item.task_id}>
                    {rowBody}
                  </div>
                );
              })}

              <p className={styles.note}>
                已免登综合业务平台可直接打开办理页，否则请先点击下方「打开综合业务平台」。
              </p>
            </>
          );
        }}
        />
      )}
    </DeskCard>
  );
}

/** 罪犯快查卡（POST 正文查询；关键词与结果仅驻留当前页面内存，身份待确认时立即遮盖并中止在途请求；问 AI 不拼任何个体 PII）。 */
export function ZhywSearchCard({ onAsk, size }: CardProps) {
  const generation = useAuthStore((state) => state.generation);
  const unconfirmed = useIdentityUnconfirmed();
  const [inputValue, setInputValue] = useState('');
  const [submittedQuery, setSubmittedQuery] = useState('');
  const [page, setPage] = useState(1);
  const [items, setItems] = useState<ZhywInmateSummary[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [scopeLabel, setScopeLabel] = useState<string | null>(null);
  const [status, setStatus] = useState<DeskZhywStatus | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (unconfirmed) {
      abortRef.current?.abort();
      abortRef.current = null;
      setLoading(false);
    }
  }, [unconfirmed]);

  useEffect(() => subscribeZhywBindingChanged(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setLoading(false);
    setSubmittedQuery('');
    setPage(1);
    setItems([]);
    setHasMore(false);
    setScopeLabel(null);
    setStatus(null);
    setErrorMessage(null);
  }), []);

  useEffect(() => () => { abortRef.current?.abort(); }, []);

  const runSearch = async (queryText: string, nextPage: number, append: boolean) => {
    if (unconfirmed) return;
    const trimmed = queryText.trim();
    if (!trimmed) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setErrorMessage(null);
    if (!append) {
      setSubmittedQuery(trimmed);
      setItems([]);
      setHasMore(false);
      setStatus(null);
    }
    const requestGeneration = generation;
    try {
      const result = await searchDeskZhywInmates(trimmed, nextPage, controller.signal);
      if (controller.signal.aborted || useAuthStore.getState().generation !== requestGeneration) {
        return;
      }
      setStatus(result.status);
      setScopeLabel(result.scope_label);
      setErrorMessage(result.message);
      if (result.status === 'ok') {
        setPage(nextPage);
        setHasMore(result.has_more);
        setItems((prev) => {
          const base = append ? prev : [];
          const seen = new Set(base.map((row) => row.id));
          const merged = [...base];
          for (const row of result.items) {
            if (!seen.has(row.id)) {
              seen.add(row.id);
              merged.push(row);
            }
          }
          return merged;
        });
      } else {
        setHasMore(false);
      }
    } catch {
      if (controller.signal.aborted || useAuthStore.getState().generation !== requestGeneration) {
        return;
      }
      setStatus('upstream_error');
      setErrorMessage('暂时无法检索，请稍后重试');
      setHasMore(false);
    } finally {
      if (!controller.signal.aborted && useAuthStore.getState().generation === requestGeneration) {
        setLoading(false);
      }
    }
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void runSearch(inputValue, 1, false);
  };

  const handleClear = () => {
    abortRef.current?.abort();
    setInputValue('');
    setSubmittedQuery('');
    setPage(1);
    setItems([]);
    setHasMore(false);
    setStatus(null);
    setErrorMessage(null);
    setLoading(false);
  };

  return (
    <DeskCard
      ask="综合业务平台里如何按本人权限检索罪犯信息？"
      deskContext={{ card_id: 'zhyw_search', page }}
      foot={<ZhywSsoLink />}
      mono={ZHYW_MONO}
      onAsk={onAsk}
      size={size}
      sub={unconfirmed ? undefined : (scopeLabel ?? '按本人账号权限')}
      title="罪犯快查"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : (
        <>
          <form className={styles.v8SearchForm} onSubmit={handleSubmit}>
        <label className={styles.v8SearchField} data-focus-ring="host">
          <Icon name="search" size={16} />
          <input
            aria-label="罪犯编号、证件号、姓名或首字母"
            autoComplete="off"
            maxLength={64}
            onChange={(event) => setInputValue(event.target.value)}
            placeholder="输入编号、证件号、姓名或首字母"
            type="text"
            value={inputValue}
          />
          {inputValue || submittedQuery ? (
            <button
              aria-label="清空检索"
              className={styles.v8SearchClear}
              onClick={handleClear}
              type="button"
            >
              <Icon name="close" size={14} />
            </button>
          ) : null}
        </label>
        <button
          className="wb-btn wb-btn-sm wb-btn-primary"
          disabled={loading || inputValue.trim().length === 0}
          type="submit"
        >
          {loading ? '查询中' : '查询'}
        </button>
      </form>

      {loading && items.length === 0 ? (
        <CardSkeleton />
      ) : status !== null && status !== 'ok' ? (
        zhywErrorState(status, errorMessage, () => { void runSearch(submittedQuery || inputValue, 1, false); })
      ) : submittedQuery && items.length === 0 ? (
        <CardState icon="search" note="仅返回本人账号权限范围内的记录" text="未查到匹配记录" />
      ) : items.length > 0 ? (
        <>
          <div className={styles.v8SearchResults}>
            {items.map((row) => {
              const subText = [row.bh, row.jq_name, row.zj_hm_masked].filter(Boolean).join(' · ');
              const stateText = [row.zf_zt1_label, row.zf_zt2_label].filter(Boolean).join(' · ');
              const content = (
                <>
                  <span className={styles.listMain}>
                    <span className={styles.listTitle}>{row.xm}</span>
                    {subText ? <span className={`${styles.listSub} wb-num`}>{subText}</span> : null}
                  </span>
                  {stateText ? <span className={styles.tagOk}>{stateText}</span> : null}
                </>
              );
              if (isSafeHttpUrl(row.profile_url)) {
                return (
                  <a
                    className={styles.listRow}
                    href={row.profile_url}
                    key={row.id}
                    rel="noopener noreferrer"
                    target="_blank"
                  >
                    {content}
                  </a>
                );
              }
              return (
                <div className={styles.listRow} key={row.id}>
                  {content}
                </div>
              );
            })}
          </div>
          {hasMore ? (
            <div className={styles.v8LoadMore}>
              <button
                className="wb-btn wb-btn-sm"
                disabled={loading}
                onClick={() => { void runSearch(submittedQuery, page + 1, true); }}
                type="button"
              >
                {loading ? '正在加载…' : '加载更多'}
              </button>
            </div>
          ) : null}
        </>
      ) : null}

      <p className={styles.note}>
        按当前账号权限实时检索，证件号脱敏，不留本地历史。打开档案需先在浏览器免登综合业务平台。
      </p>
        </>
      )}
    </DeskCard>
  );
}

/** 综合业务右侧只读下钻抽屉：仅接受服务端白名单 metricKey，不保留跨号缓存，身份待确认时立即隐藏，问 AI 仅带聚合指标。 */
export function ZhywDrilldownDrawer({
  target,
  onClose,
  onAsk,
}: {
  target: ZhywDrilldownTarget | null;
  onClose: () => void;
  onAsk: Ask;
}) {
  const generation = useAuthStore((state) => state.generation);
  const unconfirmed = useIdentityUnconfirmed();
  const [page, setPage] = useState(1);
  const metricKey = target?.metricKey ?? null;

  useEffect(() => { setPage(1); }, [metricKey]);

  const query = useQuery({
    queryKey: [...deskZhywDrilldownQueryPrefix(generation), metricKey, page] as const,
    queryFn: ({ signal }) => drilldownDeskZhyw(metricKey!, page, 20, signal),
    enabled: metricKey !== null && !unconfirmed,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });

  const data = query.data;
  const effectiveTotal = data?.status === 'ok' && data.total !== null ? data.total : target?.count ?? null;
  const effectiveScope = data?.status === 'ok' && data.scope_label ? data.scope_label : target?.scopeLabel ?? null;
  const pageCount = data?.status === 'ok' && data.total !== null && data.page_size > 0
    ? Math.max(1, Math.ceil(data.total / data.page_size))
    : null;
  const hasNext = data?.status === 'ok'
    ? (pageCount !== null ? page < pageCount : data.has_more)
    : false;
  // 仅预计释放分支（排除已释分支 sf_bysf）确认显示“预计释放”日期，避免语义错标。
  const showPredictedReleaseDate = useMemo(
    () => metricKey !== null && metricKey !== 'sf_bysf' && data?.status === 'ok'
      && data.items.some((item) => item.release_date !== null),
    [data, metricKey],
  );

  const askAggregate = () => {
    if (target === null) return;
    const countPhrase = effectiveTotal !== null ? `当前共 ${fmtNum(effectiveTotal)} 人` : '当前统计口径';
    onAsk(
      `结合综合业务平台「${target.label}」（${countPhrase}），帮我梳理当前需要关注的重点工作。`,
      buildDeskChatContext({ card_id: target.cardId, metric: target.metricKey, page }),
    );
    onClose();
  };

  const visible = target !== null && !unconfirmed;

  return (
    <Drawer
      destroyOnHidden
      extra={visible ? (
        <div className={styles.drawerActions}>
          <button className="wb-btn wb-btn-sm" onClick={askAggregate} type="button">
            <Icon name="sparkle" size={15} />
            问 AI
          </button>
          <button className="wb-btn wb-btn-sm" onClick={onClose} type="button">
            关闭
          </button>
        </div>
      ) : null}
      onClose={onClose}
      open={visible}
      size={560}
      title={!visible ? '' : (
        <div className={styles.drawerTitle}>
          <span>{target.label}</span>
          {effectiveTotal !== null ? <small className="wb-num">共 {fmtNum(effectiveTotal)} 人</small> : null}
          {effectiveScope ? <small>{effectiveScope}</small> : null}
        </div>
      )}
    >
      {!visible ? null : query.isPending ? (
        <CardSkeleton />
      ) : query.isError ? (
        <CardState
          action={(
            <button className="wb-btn wb-btn-sm" onClick={() => { void query.refetch(); }} type="button">
              重试
            </button>
          )}
          icon="alert"
          text="暂时无法加载下钻名单"
        />
      ) : data === undefined ? null : data.status !== 'ok' ? (
        zhywErrorState(data.status, data.message, () => { void query.refetch(); })
      ) : data.items.length === 0 ? (
        <CardState icon="check" text="当前口径下暂无人员记录" />
      ) : (
        <>
          <div className={styles.drawerList}>
            {data.items.map((item) => {
              const meta = [item.bh, item.jq_name, item.zj_hm_masked].filter(Boolean).join(' · ');
              const stateText = [item.zf_zt1_label, item.zf_zt2_label].filter(Boolean).join(' · ');
              return (
                <div className={styles.drawerRow} key={item.id}>
                  <div className={styles.listMain}>
                    <span className={styles.listTitle}>
                      {item.xm}
                      {stateText ? <span className={styles.tagMute}>{stateText}</span> : null}
                    </span>
                    {meta ? <span className={`${styles.listSub} wb-num`}>{meta}</span> : null}
                    {showPredictedReleaseDate && item.release_date ? (
                      <span className={`${styles.listSub} wb-num`}>预计释放：{item.release_date}</span>
                    ) : null}
                  </div>
                  {isSafeHttpUrl(item.profile_url) ? (
                    <a
                      className={styles.more}
                      href={item.profile_url}
                      rel="noopener noreferrer"
                      target="_blank"
                    >
                      档案
                      <Icon name="open" size={14} />
                    </a>
                  ) : null}
                </div>
              );
            })}
          </div>

          <div className={styles.drawerFoot}>
            <div className={styles.cardPager}>
              <button
                className="wb-btn wb-btn-sm"
                disabled={page <= 1 || query.isFetching}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                type="button"
              >
                上一页
              </button>
              <span className="wb-num">
                {pageCount !== null ? `${page} / ${pageCount}` : `第 ${page} 页`}
              </span>
              <button
                className="wb-btn wb-btn-sm"
                disabled={!hasNext || query.isFetching}
                onClick={() => setPage((p) => p + 1)}
                type="button"
              >
                下一页
              </button>
            </div>
            <ZhywSsoLink />
          </div>

          <p className={styles.note}>
            证件号已脱敏展示；点击「档案」前需先在浏览器免登综合业务平台。
          </p>
        </>
      )}
    </Drawer>
  );
}
