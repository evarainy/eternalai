import { useState } from 'react';
import type { ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { createDeskU8Session } from '../../api/desk';
import type { DeskU8Status, U8BudgetSnapshot } from '../../api/desk';
import { systemEntryErrorMessage } from '../../api/systemEntry';
import type { U8CaptchaAnswer } from '../../api/systemEntry';
import { useIdentityUnconfirmed } from '../../app/identity';
import { deskU8BudgetQueryKey } from '../../shared/systems/passwordAccounts';
import { launchSystemSso } from '../../shared/systems/systems';
import { U8EntryCaptcha } from '../../shared/systems/U8Captcha';
import { Icon } from '../../shared/ui/Icon';
import { useAuthStore } from '../../stores/authStore';
import { formatClock, useDeskU8Budget } from './deskData';
import { CardState, DeskCard, QueryBody } from './deskCardPrimitives';
import type { CardProps } from './deskCardPrimitives';
import { formatShortDate } from './deskFormatters';
import styles from './Desk.module.css';

const U8_MONO = ['财', '#b06a12'] as const;

function computePacePercent(fiscalYear: string): number | null {
  const year = Number(fiscalYear);
  if (!Number.isInteger(year) || year < 2000 || year > 2100) return null;
  const now = new Date();
  const currentYear = now.getFullYear();
  if (year < currentYear) return 100;
  if (year > currentYear) return 0;
  const start = Date.UTC(year, 0, 1);
  const end = Date.UTC(year + 1, 0, 1);
  const today = Date.UTC(year, now.getMonth(), now.getDate() + 1);
  return Math.round(((today - start) / (end - start)) * 1000) / 10;
}

function fmtAmount(value: number, fixed2 = false): string {
  if (!Number.isFinite(value)) return '–';
  return value.toLocaleString('zh-CN', fixed2
    ? { minimumFractionDigits: 2, maximumFractionDigits: 2 }
    : { maximumFractionDigits: 2 });
}

function fmtRate(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return '–';
  const rounded = Math.round(value * 10) / 10;
  return `${rounded.toFixed(1)}%`;
}

function formatStaleSynced(raw: string | null): string {
  if (!raw) return '上次同步';
  const datePart = formatShortDate(raw);
  const parsed = Date.parse(raw);
  const clockPart = Number.isFinite(parsed) ? formatClock(parsed) : '';
  return [datePart, clockPart].filter(Boolean).join(' ') || '上次同步';
}

function useU8SessionRefresh(unconfirmed: boolean) {
  const generation = useAuthStore((state) => state.generation);
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);

  const submit = async (answer: U8CaptchaAnswer) => {
    setBusy(true);
    setError(null);
    const reqGen = generation;
    try {
      await createDeskU8Session(answer);
      if (useAuthStore.getState().generation !== reqGen) return;
      setOpen(false);
      await queryClient.invalidateQueries({ queryKey: deskU8BudgetQueryKey(reqGen) });
    } catch (err) {
      if (useAuthStore.getState().generation !== reqGen) return;
      setError(systemEntryErrorMessage(err));
      setRevision((v) => v + 1);
    } finally {
      if (useAuthStore.getState().generation === reqGen) {
        setBusy(false);
      }
    }
  };

  return {
    openModal: () => { if (!unconfirmed) { setError(null); setOpen(true); } },
    modal: open && !unconfirmed ? (
      <U8EntryCaptcha
        busy={busy}
        description="填写下图验证码以刷新服务端保活会话并同步最新预算数据（不影响原 U8 浏览器登录态）。"
        error={error}
        onCancel={() => setOpen(false)}
        onSubmit={(answer) => { void submit(answer); }}
        revision={revision}
        submitLabel="验证并刷新"
        title="刷新 U8 预算数据"
      />
    ) : null,
  };
}

/** 独立的 U8 浏览器免登入口：复用共享验证码弹窗，不回写卡片保活会话。 */
function U8BrowserSsoLink() {
  const generation = useAuthStore((state) => state.generation);
  const unconfirmed = useIdentityUnconfirmed();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);

  const enterBrowser = async (answer: U8CaptchaAnswer) => {
    setBusy(true);
    setError(null);
    const outcome = await launchSystemSso('u8', generation, answer);
    if (outcome.kind === 'stale') return;
    setBusy(false);
    setRevision((v) => v + 1);
    if (outcome.kind === 'opened') {
      setOpen(false);
    } else {
      setError(outcome.message);
    }
  };

  return (
    <>
      <button
        className={styles.moreBtn}
        disabled={unconfirmed}
        onClick={() => { setError(null); setOpen(true); }}
        type="button"
      >
        打开财务系统
        <Icon name="open" size={15} />
      </button>
      {open && !unconfirmed ? (
        <U8EntryCaptcha
          busy={busy}
          description="请填写下图验证码，使用已绑定的 U8 账号打开财务系统（与卡片会话相互独立）。"
          error={error}
          onCancel={() => setOpen(false)}
          onSubmit={(answer) => { void enterBrowser(answer); }}
          revision={revision}
          submitLabel="进入财务系统"
          title="打开财务系统"
        />
      ) : null}
    </>
  );
}

function u8NonDataState(
  status: Exclude<DeskU8Status, 'live' | 'stale_captcha_required'>,
  message: string | null,
  onOpenCaptcha: () => void,
  onRetry: () => void,
): ReactNode {
  if (status === 'unbound') {
    return (
      <CardState
        action={<Link className="wb-btn wb-btn-sm" to="/settings/bindings">绑定账号</Link>}
        icon="lock"
        note="绑定 U8 财务账号后这里显示本人权限内的预算执行数据"
        text={message || '还没有绑定财务系统账号'}
      />
    );
  }
  if (status === 'captcha_required') {
    return (
      <CardState
        action={(
          <button className="wb-btn wb-btn-primary wb-btn-sm" onClick={onOpenCaptcha} type="button">
            填写验证码
          </button>
        )}
        icon="lock"
        note="填写一次后由服务端定时保活，后续自动保持同步"
        text={message || '需要填写 U8 验证码以读取预算数据'}
      />
    );
  }
  if (status === 'not_configured') {
    return (
      <CardState
        icon="alert"
        text={message || '当前环境尚未启用 U8 财务预算接口'}
      />
    );
  }
  return (
    <CardState
      action={(
        <button className="wb-btn wb-btn-sm" onClick={onRetry} type="button">
          重试
        </button>
      )}
      icon={status === 'timeout' ? 'clock' : 'alert'}
      text={message || '暂时无法读取 U8 预算数据'}
    />
  );
}

function StaleBanner({
  syncedAt,
  onRefresh,
}: {
  syncedAt: string | null;
  onRefresh: () => void;
}) {
  return (
    <div className={styles.u8StaleBanner} role="status">
      <span>会话已失效 · 展示 {formatStaleSynced(syncedAt)} 快照</span>
      <button className="wb-btn wb-btn-sm" onClick={onRefresh} type="button">
        填验证码刷新
      </button>
    </div>
  );
}

function U8DonutAndMonthly({ snapshot }: { snapshot: U8BudgetSnapshot }) {
  if (snapshot.schemes.length === 0) {
    return <CardState icon="file" text="当前账套暂无可用预算方案" />;
  }
  const { summary, months, fiscal_year: fiscalYear } = snapshot;
  const pace = computePacePercent(fiscalYear);
  const execPct = Math.max(0, Math.min(100, summary.exec_rate));
  const remPct = Math.max(0, Math.min(100 - execPct, summary.remaining_rate));

  const radius = 38;
  const circumference = 2 * Math.PI * radius;
  const execLen = (circumference * execPct) / 100;
  const remLen = (circumference * remPct) / 100;

  let paceLine: { x1: number; y1: number; x2: number; y2: number } | null = null;
  if (pace !== null) {
    const paceRad = (pace / 100) * 2 * Math.PI - Math.PI / 2;
    paceLine = {
      x1: 48 + (radius - 7) * Math.cos(paceRad),
      y1: 48 + (radius - 7) * Math.sin(paceRad),
      x2: 48 + (radius + 7) * Math.cos(paceRad),
      y2: 48 + (radius + 7) * Math.sin(paceRad),
    };
  }

  const gap = pace !== null ? pace - summary.exec_rate : null;
  const isLow = gap !== null && gap > 10;

  const maxMonthAmount = Math.max(1, ...months.map((m) => m.exec_amount));
  const cumulativeSegments: Array<Array<{ x: number; y: number }>> = [];
  let currentSeg: Array<{ x: number; y: number }> = [];
  months.forEach((m, index) => {
    if (m.cumulative_rate !== null && Number.isFinite(m.cumulative_rate)) {
      const clamped = Math.max(0, Math.min(100, m.cumulative_rate));
      const x = ((index + 0.5) / months.length) * 100;
      const y = 54 - (clamped / 100) * 48;
      currentSeg.push({ x, y });
    } else if (currentSeg.length > 0) {
      cumulativeSegments.push(currentSeg);
      currentSeg = [];
    }
  });
  if (currentSeg.length > 0) cumulativeSegments.push(currentSeg);

  const lastActiveMonthIdx = months.reduce(
    (acc, item, index) => (item.exec_amount > 0 ? index : acc),
    months.length - 1,
  );

  return (
    <>
      <div className={styles.v8DonutWrap}>
        <div className={styles.v8Ring}>
          <svg aria-label={`预算总执行率 ${fmtRate(summary.exec_rate)}`} role="img" viewBox="0 0 96 96">
            <circle cx="48" cy="48" fill="none" r={radius} stroke="var(--paper-3)" strokeWidth="10" />
            <circle
              cx="48"
              cy="48"
              fill="none"
              r={radius}
              stroke="#c5cfdf"
              strokeDasharray={`${remLen.toFixed(1)} ${circumference.toFixed(1)}`}
              strokeDashoffset={(-execLen).toFixed(1)}
              strokeWidth="10"
              transform="rotate(-90 48 48)"
            >
              <title>待执行金额：{fmtAmount(summary.remaining_amount, true)} 万（{fmtRate(summary.remaining_rate)}）</title>
            </circle>
            <circle
              cx="48"
              cy="48"
              fill="none"
              r={radius}
              stroke="var(--primary)"
              strokeDasharray={`${execLen.toFixed(1)} ${circumference.toFixed(1)}`}
              strokeWidth="10"
              transform="rotate(-90 48 48)"
            >
              <title>已执行金额：{fmtAmount(summary.exec_amount, true)} 万（{fmtRate(summary.exec_rate)}）</title>
            </circle>
            {paceLine !== null && pace !== null ? (
              <line
                stroke="var(--text)"
                strokeLinecap="round"
                strokeWidth="2"
                x1={paceLine.x1.toFixed(1)}
                x2={paceLine.x2.toFixed(1)}
                y1={paceLine.y1.toFixed(1)}
                y2={paceLine.y2.toFixed(1)}
              >
                <title>当前序时进度：{pace.toFixed(1)}%</title>
              </line>
            ) : null}
          </svg>
          <div className={styles.v8RingCenter}>
            <b className="wb-num">{fmtRate(summary.exec_rate)}</b>
            <span>总执行率</span>
          </div>
        </div>

        <div className={styles.v8Leg}>
          <div className={styles.v8LegRow}>
            <div className={styles.v8LegTop}>
              <i className={styles.v8LegDot} style={{ background: 'var(--primary)' }} />
              <span className={styles.v8LegName}>已执行</span>
              <span className={`${styles.v8LegPct} ${styles.v8LegPctExec} wb-num`}>
                {fmtRate(summary.exec_rate)}
              </span>
            </div>
            <span className={`${styles.v8LegVal} wb-num`}>{fmtAmount(summary.exec_amount, true)} 万</span>
          </div>

          <div className={styles.v8LegRow}>
            <div className={styles.v8LegTop}>
              <i className={styles.v8LegDot} style={{ background: '#b9c4d6' }} />
              <span className={styles.v8LegName}>待执行</span>
              <span className={`${styles.v8LegPct} ${styles.v8LegPctRem} wb-num`}>
                {fmtRate(summary.remaining_rate)}
              </span>
            </div>
            <span className={`${styles.v8LegVal} wb-num`}>{fmtAmount(summary.remaining_amount, true)} 万</span>
          </div>

          <div className={styles.v8LegSum}>
            <span>全年 <b className="wb-num">{fmtAmount(summary.total_amount)} 万</b></span>
            {pace !== null && gap !== null ? (
              <span className={isLow ? styles.v8PaceWarn : styles.v8PaceOk}>
                {isLow ? `低于序时 ${gap.toFixed(1)}%` : `序时 ${pace.toFixed(1)}%`}
              </span>
            ) : null}
          </div>
        </div>
      </div>

      <div className={styles.v8Mhead}>
        <span>月度执行金额与累计进度</span>
        <span>单位：{snapshot.unit}</span>
      </div>

      {months.length === 0 ? (
        <p className={styles.note}>暂无月度执行趋势数据。</p>
      ) : (
        <>
          <div className={styles.v8Mchart}>
            <div className={styles.v8Mbars}>
              {months.map((m, index) => {
                const heightPct = m.exec_amount > 0
                  ? Math.max(4, Math.round((m.exec_amount / maxMonthAmount) * 100))
                  : 2;
                const cumText = m.cumulative_rate !== null ? ` · 累计 ${fmtRate(m.cumulative_rate)}` : '';
                return (
                  <span
                    className={index === lastActiveMonthIdx ? styles.v8MbarCur : undefined}
                    key={m.month}
                    title={`${m.month} 月执行：${fmtAmount(m.exec_amount)} 万${cumText}`}
                  >
                    <i style={{ height: `${heightPct}%` }} />
                  </span>
                );
              })}
            </div>
            {cumulativeSegments.length > 0 ? (
              <svg
                aria-hidden="true"
                className={styles.v8Mline}
                preserveAspectRatio="none"
                viewBox="0 0 100 56"
              >
                {cumulativeSegments.map((seg, segIndex) => (
                  <g key={segIndex}>
                    {seg.length >= 2 ? (
                      <polyline
                        points={seg.map((pt) => `${pt.x.toFixed(1)},${pt.y.toFixed(1)}`).join(' ')}
                      />
                    ) : null}
                    {seg.map((pt, ptIndex) => (
                      <circle cx={pt.x.toFixed(1)} cy={pt.y.toFixed(1)} key={ptIndex} r="1.8" />
                    ))}
                  </g>
                ))}
              </svg>
            ) : null}
          </div>
          <div className={`${styles.v8Mlabs} wb-num`}>
            {months.map((m) => <span key={m.month}>{m.month}</span>)}
          </div>
        </>
      )}
    </>
  );
}

/** 预算执行情况图卡（对应 v8 BLK.v8u8ring / LIB.u8exec）。 */
export function U8ExecCard({ onAsk, size }: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const query = useDeskU8Budget();
  const refresh = useU8SessionRefresh(unconfirmed);
  const snapshot = !unconfirmed ? (query.data?.data ?? null) : null;
  const sub = snapshot !== null
    ? `${snapshot.fiscal_year} 年度 · ${snapshot.unit}`
    : undefined;

  return (
    <DeskCard
      ask="全年预算已执行和待执行各是多少？和序时进度比怎么样？"
      deskContext={{ card_id: 'u8_exec' }}
      foot={<U8BrowserSsoLink />}
      mono={U8_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="预算执行情况"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : (
        <QueryBody
          query={query}
          render={(res) => {
            if (res.status === 'live' && res.data !== null) {
              return <U8DonutAndMonthly snapshot={res.data} />;
            }
            if (res.status === 'stale_captcha_required' && res.data !== null) {
              return (
                <>
                  <StaleBanner onRefresh={refresh.openModal} syncedAt={res.synced_at ?? res.data.synced_at} />
                  <U8DonutAndMonthly snapshot={res.data} />
                </>
              );
            }
            return u8NonDataState(
              res.status === 'live' || res.status === 'stale_captcha_required' ? 'protocol_error' : res.status,
              res.message,
              refresh.openModal,
              () => { void query.refetch(); },
            );
          }}
        />
      )}
      {refresh.modal}
    </DeskCard>
  );
}

function U8BudgetTableBody({ snapshot }: { snapshot: U8BudgetSnapshot }) {
  if (snapshot.schemes.length === 0) {
    return <CardState icon="file" text="当前账套暂无可用预算方案" />;
  }
  const pace = computePacePercent(snapshot.fiscal_year);
  if (snapshot.rows.length === 0) {
    return <CardState icon="file" text="当前预算方案下暂无预算执行明细" />;
  }

  return (
    <>
      <table className={`${styles.v8Btbl} wb-num`}>
        <colgroup>
          <col className={styles.v8ColXm} />
          <col className={styles.v8ColNum} />
          <col className={styles.v8ColNum} />
          <col className={styles.v8ColRem} />
          <col className={styles.v8ColRate} />
        </colgroup>
        <thead>
          <tr>
            <th>项目名称</th>
            <th>预算</th>
            <th>已执行</th>
            <th>结余</th>
            <th>执行率</th>
          </tr>
        </thead>
        <tbody>
          {snapshot.rows.map((row) => {
            const isLow = pace !== null && row.exec_rate < pace - 10;
            const isOk = pace !== null && row.exec_rate >= pace - 5;
            const tone = isLow ? 'low' : isOk ? 'ok' : 'mid';
            const subLabel = [row.department, row.function_subject].filter(Boolean).join(' · ');
            const tip = `${row.name}${subLabel ? `（${subLabel}）` : ''} · 预算 ${fmtAmount(row.budget_amount, true)} 万 · 已执行 ${fmtAmount(row.exec_amount, true)} 万 · 结余 ${fmtAmount(row.remaining_amount, true)} 万`;
            return (
              <tr key={row.zbid} title={tip}>
                <td>
                  <span className={styles.v8Xm}>
                    {row.name}
                    {row.name_source === 'abstract' ? (
                      <em className={styles.v8SrcTag} title="该指标未返回项目名称，以预算摘要展示">摘要</em>
                    ) : null}
                  </span>
                  {subLabel ? <span className={styles.v8Bm}>{subLabel}</span> : null}
                </td>
                <td>{fmtAmount(row.budget_amount)}</td>
                <td>{fmtAmount(row.exec_amount)}</td>
                <td>{fmtAmount(row.remaining_amount)}</td>
                <td>
                  <span className={styles.v8Rate} data-tone={tone}>
                    {fmtRate(row.exec_rate)}
                  </span>
                  <span className={styles.v8Rbar} data-tone={tone}>
                    <i style={{ width: `${Math.max(0, Math.min(100, row.exec_rate))}%` }} />
                  </span>
                </td>
              </tr>
            );
          })}
        </tbody>
        <tfoot>
          <tr>
            <td>合计（{snapshot.unit}）</td>
            <td>{fmtAmount(snapshot.total_row.budget_amount)}</td>
            <td>{fmtAmount(snapshot.total_row.exec_amount)}</td>
            <td>{fmtAmount(snapshot.total_row.remaining_amount)}</td>
            <td>{fmtRate(snapshot.total_row.exec_rate)}</td>
          </tr>
        </tfoot>
      </table>
      <p className={styles.note}>
        按本人 U8 单位账套权限展示{pace !== null ? `；落后序时进度（${pace.toFixed(1)}%）超 10% 标琥珀预警` : ''}，悬停查看精确金额。
      </p>
    </>
  );
}

/** 预算执行情况表卡（对应 v8 BLK.v8u8tbl / LIB.u8table）。 */
export function U8TableCard({ onAsk, size }: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const query = useDeskU8Budget();
  const refresh = useU8SessionRefresh(unconfirmed);
  const snapshot = !unconfirmed ? (query.data?.data ?? null) : null;
  const sub = snapshot !== null
    ? `${snapshot.fiscal_year} 年度 · ${snapshot.unit}`
    : undefined;

  return (
    <DeskCard
      ask="预算执行情况表里，哪些项目结余最多或执行偏慢？"
      deskContext={{ card_id: 'u8_table' }}
      foot={<U8BrowserSsoLink />}
      mono={U8_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="预算执行情况表"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : (
        <QueryBody
          query={query}
          render={(res) => {
            if (res.status === 'live' && res.data !== null) {
              return <U8BudgetTableBody snapshot={res.data} />;
            }
            if (res.status === 'stale_captcha_required' && res.data !== null) {
              return (
                <>
                  <StaleBanner onRefresh={refresh.openModal} syncedAt={res.synced_at ?? res.data.synced_at} />
                  <U8BudgetTableBody snapshot={res.data} />
                </>
              );
            }
            return u8NonDataState(
              res.status === 'live' || res.status === 'stale_captcha_required' ? 'protocol_error' : res.status,
              res.message,
              refresh.openModal,
              () => { void query.refetch(); },
            );
          }}
        />
      )}
      {refresh.modal}
    </DeskCard>
  );
}
