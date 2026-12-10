import { useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { Modal } from 'antd';
import { erpAvatarUrl } from '../../api/desk';
import type {
  DeskErpStatus,
  ErpDailyProgressItem,
  ErpDailyStatus,
  ErpDashboardResult,
  ErpLeaderItem,
  ErpLineProgressItem,
  ErpStaffCountsData,
  ErpStageTargetItem,
  ErpTargetTier,
} from '../../api/desk';
import { useIdentityUnconfirmed } from '../../app/identity';
import { buildDeskChatContext } from '../../contracts/deskContext';
import { Icon } from '../../shared/ui/Icon';
import {
  formatClock,
  useDeskErpDashboard,
  useDeskErpDepts,
} from './deskData';
import {
  CardSkeleton,
  CardState,
  DeskCard,
  QueryBody,
} from './deskCardPrimitives';
import type { Ask, CardProps } from './deskCardPrimitives';
import styles from './Desk.module.css';
import erpStyles from './DeskErpCards.module.css';

const ERP_MONO = ['产', '#1d6f5f'] as const;

type LinesCardTab = 'lines' | 'daily' | 'stage';

const DAILY_STATUS_META: Record<
  ErpDailyStatus,
  { label: string; className: string | undefined; barColor: string }
> = {
  met_stretch: { label: '超争达标', className: erpStyles.badgeStretch, barColor: '#0e856c' },
  met_strive: { label: '争取达标', className: erpStyles.badgeStrive, barColor: 'var(--ok)' },
  met_ensure: { label: '确保达标', className: erpStyles.badgeEnsure, barColor: 'var(--primary)' },
  below_ensure: { label: '未达确保', className: erpStyles.badgeBelow, barColor: 'var(--seal)' },
  zero_output: { label: '零入库工作日', className: erpStyles.badgeZero, barColor: 'var(--seal)' },
  in_progress: { label: '今日进行中', className: erpStyles.badgeProgress, barColor: 'var(--warn-mark)' },
  undetermined: { label: '待判定', className: erpStyles.badgeMuted, barColor: 'var(--text-3)' },
  rest_day: { label: '休息日', className: erpStyles.badgeRest, barColor: 'var(--line-3)' },
};

function resolveDailyStatusMeta(
  item: ErpDailyProgressItem,
  currentDate: string | null | undefined,
): { label: string; className: string | undefined; barColor: string } {
  if (item.status === 'in_progress' && currentDate && item.work_date > currentDate) {
    return { label: '未来计划日', className: erpStyles.badgeMuted, barColor: 'var(--line-3)' };
  }
  return DAILY_STATUS_META[item.status] ?? DAILY_STATUS_META.undetermined;
}

const TIER_META: Record<ErpTargetTier, { label: string; className: string | undefined; barColor: string }> = {
  stretch: { label: '超争', className: erpStyles.badgeStretch, barColor: '#0e856c' },
  strive: { label: '争取', className: erpStyles.badgeStrive, barColor: 'var(--ok)' },
  ensure: { label: '确保', className: erpStyles.badgeEnsure, barColor: 'var(--primary)' },
};

function shortDate(iso: string | null | undefined): string {
  if (!iso) return '—';
  return iso.length >= 10 ? iso.slice(5, 10) : iso;
}

function formatSyncClock(syncedAt: string | null | undefined): string | null {
  if (!syncedAt) return null;
  const ms = Date.parse(syncedAt);
  return Number.isFinite(ms) ? formatClock(ms) : null;
}

/** 格式化产值金额：>= 1 万以「万」简显，保留精确元数用于 tooltip。 */
function fmtAmountCompact(value: number | null | undefined): { text: string; unit: string; full: string } {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return { text: '—', unit: '', full: '暂无数据' };
  }
  const full = `${value.toLocaleString('zh-CN', { maximumFractionDigits: 2 })} 元`;
  if (Math.abs(value) >= 10_000) {
    const wan = value / 10_000;
    return {
      text: wan.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }),
      unit: '万',
      full,
    };
  }
  return {
    text: value.toLocaleString('zh-CN', { maximumFractionDigits: 1 }),
    unit: '元',
    full,
  };
}

function fmtAmountInline(value: number | null | undefined): string {
  const { text, unit } = fmtAmountCompact(value);
  return unit ? `${text}${unit}` : text;
}

function fmtPerCapita(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return value.toLocaleString('zh-CN', { maximumFractionDigits: 1 });
}

function fmtHeadcount(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return value.toLocaleString('zh-CN', { maximumFractionDigits: 1 });
}

/** 后端所有 ERP 比率字段统一为 0–1 小数比例（如 0.5082 表示 50.8%），换算为百分数展示。 */
function ratioToPercent(rate: number | null | undefined): number | null {
  if (rate === null || rate === undefined || !Number.isFinite(rate)) return null;
  return rate * 100;
}

function fmtPercent(pct: number | null): string {
  if (pct === null || !Number.isFinite(pct)) return '—';
  return `${pct.toFixed(1)}%`;
}

function fmtSignedPercent(pct: number | null): { text: string; tone: 'up' | 'down' | 'flat' } {
  if (pct === null || !Number.isFinite(pct)) return { text: '—', tone: 'flat' };
  const rounded = Math.round(pct * 10) / 10;
  if (rounded > 0) return { text: `↑+${rounded.toFixed(1)}%`, tone: 'up' };
  if (rounded < 0) return { text: `↓${rounded.toFixed(1)}%`, tone: 'down' };
  return { text: '0.0%', tone: 'flat' };
}

function ringStrokeColor(pct: number | null, redYellowRatio: number | undefined): string {
  if (pct === null || !Number.isFinite(pct)) return 'var(--line-3)';
  const threshold = redYellowRatio !== undefined && Number.isFinite(redYellowRatio)
    ? redYellowRatio * 100
    : 85;
  if (pct >= 100) return '#168565';
  if (pct >= threshold) return '#c98a0a';
  return 'var(--seal)';
}

function erpErrorState(
  status: Exclude<DeskErpStatus, 'ok'>,
  message: string | null | undefined,
  onRetry: () => void,
  onResetDept?: () => void,
): ReactNode {
  if (status === 'not_configured') {
    return (
      <CardState
        icon="alert"
        text={message || '当前环境尚未配置 ERP 生产经营数据源'}
      />
    );
  }
  if (status === 'invalid_dept') {
    return (
      <CardState
        action={onResetDept ? (
          <button className="wb-btn wb-btn-sm" onClick={onResetDept} type="button">
            切回默认分公司
          </button>
        ) : undefined}
        icon="alert"
        text={message || '所选分公司无效，请重新选择'}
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
      text={message || (status === 'timeout' ? 'ERP 生产经营数据查询超时，请稍后重试' : '暂时无法读取 ERP 生产经营数据')}
    />
  );
}

/** 受鉴权头像：加载失败或无文件时优雅降级为姓名首字徽章，绝不显示破图。 */
function ErpAvatar({
  file,
  name,
  size = 'md',
}: {
  file: string | null | undefined;
  name: string | null | undefined;
  size?: 'sm' | 'md' | 'lg';
}) {
  const url = erpAvatarUrl(file);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [url]);

  const sizeClass = size === 'lg'
    ? erpStyles.avatarLg
    : size === 'sm'
      ? erpStyles.avatarSm
      : erpStyles.avatarMd;
  const trimmedName = (name ?? '').trim();
  const initial = trimmedName ? trimmedName.slice(0, 1) : '—';

  if (url !== null && !failed) {
    return (
      <img
        alt={trimmedName || '头像'}
        className={`${erpStyles.avatarImg} ${sizeClass}`}
        onError={() => setFailed(true)}
        src={url}
      />
    );
  }

  return (
    <span
      aria-hidden="true"
      className={`${erpStyles.avatarFallback} ${sizeClass}`}
    >
      {initial}
    </span>
  );
}

function ErpDeptSelect({
  depts,
  dark = false,
  onChange,
  value,
}: {
  depts: readonly string[];
  dark?: boolean;
  onChange: (nextDept: string) => void;
  value: string;
}) {
  const options = useMemo(() => {
    const seen = new Set<string>();
    const list: string[] = [];
    for (const item of depts) {
      const trimmed = item.trim();
      if (trimmed && !seen.has(trimmed)) {
        seen.add(trimmed);
        list.push(trimmed);
      }
    }
    if (value && !seen.has(value)) {
      list.unshift(value);
    }
    return list;
  }, [depts, value]);

  if (options.length === 0) return null;

  return (
    <span className={erpStyles.deptWrap}>
      <select
        aria-label="切换分公司"
        className={dark ? `${erpStyles.deptSelect} ${erpStyles.deptSelectDark}` : erpStyles.deptSelect}
        onChange={(event) => onChange(event.target.value)}
        value={value}
      >
        {options.map((dept) => (
          <option key={dept} value={dept}>
            {dept}
          </option>
        ))}
      </select>
    </span>
  );
}

function ErpProgressRing({
  label,
  pct,
  strokeColor,
  large = false,
}: {
  label: string;
  pct: number | null;
  strokeColor: string;
  large?: boolean;
}) {
  const clamped = pct !== null && Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : 0;
  const radius = large ? 40 : 24;
  const center = large ? 48 : 30;
  const strokeWidth = large ? 8 : 5.5;
  const viewBox = large ? '0 0 96 96' : '0 0 60 60';
  const circumference = 2 * Math.PI * radius;
  const filledLen = (circumference * clamped) / 100;

  return (
    <div className={large ? `${erpStyles.ringSvgWrap} ${erpStyles.ringSvgWrapLg}` : erpStyles.ringSvgWrap}>
      <svg aria-label={`${label} ${fmtPercent(pct)}`} role="img" viewBox={viewBox}>
        <circle
          cx={center}
          cy={center}
          fill="none"
          r={radius}
          stroke="var(--paper-3)"
          strokeWidth={strokeWidth}
        />
        {clamped > 0 ? (
          <circle
            cx={center}
            cy={center}
            fill="none"
            r={radius}
            stroke={strokeColor}
            strokeDasharray={`${filledLen.toFixed(1)} ${circumference.toFixed(1)}`}
            strokeLinecap="round"
            strokeWidth={strokeWidth}
            transform={`rotate(-90 ${center} ${center})`}
          />
        ) : null}
      </svg>
      <div className={erpStyles.ringCenter}>
        <b className="wb-num">{fmtPercent(pct)}</b>
        <span>{label}</span>
      </div>
    </div>
  );
}

function useErpDeptSelection(selectedDept?: string) {
  const deptsQuery = useDeskErpDepts();
  const dashboardQuery = useDeskErpDashboard(selectedDept);
  const availableDepts = useMemo(() => {
    const merged: string[] = [];
    const seen = new Set<string>();
    for (const src of [dashboardQuery.data?.available_depts, deptsQuery.data?.items]) {
      if (!src) continue;
      for (const item of src) {
        if (item && !seen.has(item)) {
          seen.add(item);
          merged.push(item);
        }
      }
    }
    return merged;
  }, [dashboardQuery.data?.available_depts, deptsQuery.data?.items]);

  const activeDept =
    selectedDept ??
    dashboardQuery.data?.dept ??
    deptsQuery.data?.default_dept ??
    availableDepts[0] ??
    '';

  return { deptsQuery, dashboardQuery, availableDepts, activeDept };
}

function renderTierBadge(line: ErpLineProgressItem): ReactNode {
  if (line.achieved_tier !== null) {
    const meta = TIER_META[line.achieved_tier];
    return <span className={`${erpStyles.badge} ${meta.className}`}>{meta.label}</span>;
  }
  if (line.est_month_per_capita === null) {
    return <span className={`${erpStyles.badge} ${erpStyles.badgeMuted}`}>待判定</span>;
  }
  if (line.target_source === 'none') {
    return <span className={`${erpStyles.badge} ${erpStyles.badgeMuted}`}>无目标</span>;
  }
  return <span className={`${erpStyles.badge} ${erpStyles.badgeBelow}`}>未达标</span>;
}

function lineBarColor(line: ErpLineProgressItem): string {
  if (line.achieved_tier !== null) return TIER_META[line.achieved_tier].barColor;
  if (line.est_month_per_capita === null || line.target_source === 'none') return 'var(--line-3)';
  return 'var(--seal)';
}

function ErpLineList({
  lines,
  defaultExpandFirst = false,
}: {
  lines: readonly ErpLineProgressItem[];
  defaultExpandFirst?: boolean;
}) {
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => (
    defaultExpandFirst && lines[0] !== undefined ? new Set([lines[0].line_name]) : new Set()
  ));

  useEffect(() => {
    if (defaultExpandFirst && lines[0] !== undefined) {
      setExpanded(new Set([lines[0].line_name]));
    } else {
      setExpanded(new Set());
    }
  }, [defaultExpandFirst, lines]);

  if (lines.length === 0) {
    return <p className={erpStyles.emptyHint}>该分公司暂无产线挂图数据。</p>;
  }

  const toggleLine = (lineName: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(lineName)) next.delete(lineName);
      else next.add(lineName);
      return next;
    });
  };

  return (
    <div className={erpStyles.lineList}>
      {lines.map((line) => {
        const isOpen = expanded.has(line.line_name);
        const primaryTarget = line.target_strive ?? line.target_ensure;
        const primaryTargetLabel = line.target_strive !== null ? '争取' : '确保';
        const barPct = line.est_month_per_capita !== null && primaryTarget !== null && primaryTarget > 0
          ? Math.max(4, Math.min(100, (line.est_month_per_capita / primaryTarget) * 100))
          : 0;
        return (
          <div className={erpStyles.lineItem} key={line.line_name}>
            <button
              aria-expanded={isOpen}
              className={erpStyles.lineHeadBtn}
              onClick={() => toggleLine(line.line_name)}
              title="点击展开/收起该产线加工产品产值占比"
              type="button"
            >
              <div className={erpStyles.lineTop}>
                <span className={erpStyles.lineTitleWrap}>
                  <span className={erpStyles.lineName}>{line.line_name}</span>
                  <span className={`${erpStyles.lineCount} wb-num`}>
                    {line.avg_headcount !== null ? `${fmtHeadcount(line.avg_headcount)}人` : '人数未知'}
                  </span>
                </span>
                <span className={erpStyles.lineRightWrap}>
                  {line.owner_name ? (
                    <span className={erpStyles.lineOwner}>
                      <ErpAvatar file={line.owner_avatar_file} name={line.owner_name} size="sm" />
                      <span>{line.owner_name}</span>
                    </span>
                  ) : null}
                  {renderTierBadge(line)}
                  <Icon
                    className={isOpen ? `${erpStyles.lineChevron} ${erpStyles.lineChevronOpen}` : erpStyles.lineChevron}
                    name="right"
                    size={13}
                  />
                </span>
              </div>
              <div aria-hidden="true" className={erpStyles.lineBarTrack}>
                <i
                  className={erpStyles.lineBarFill}
                  style={{ width: `${barPct.toFixed(1)}%`, background: lineBarColor(line) }}
                />
              </div>
              <div className={`${erpStyles.lineStats} wb-num`}>
                <span title={fmtAmountCompact(line.mtd_output).full}>
                  已过账 <b>{fmtAmountInline(line.mtd_output)}</b>
                </span>
                <span>
                  预估月人均 <b>{fmtPerCapita(line.est_month_per_capita)}</b>
                  {primaryTarget !== null ? ` / ${primaryTargetLabel} ${fmtPerCapita(primaryTarget)}` : ''}
                </span>
              </div>
            </button>

            {isOpen ? (
              <div className={erpStyles.lineProducts}>
                {line.products.length === 0 ? (
                  <span className={erpStyles.emptyHint}>该产线暂无加工产品占比明细。</span>
                ) : (
                  line.products.map((prod, idx) => {
                    const sharePct = ratioToPercent(prod.share_ratio);
                    const widthPct = sharePct !== null ? Math.max(3, Math.min(100, sharePct)) : 0;
                    const amt = fmtAmountCompact(prod.output_amount);
                    return (
                      <div className={erpStyles.prodRow} key={`${prod.customer_short}-${prod.product_short}-${idx}`}>
                        <div className={erpStyles.prodMeta}>
                          <span className={erpStyles.prodName}>
                            {[prod.customer_short, prod.product_short].filter(Boolean).join(' · ') || '未命名产品'}
                          </span>
                          <span className={`${erpStyles.prodVal} wb-num`} title={amt.full}>
                            {fmtAmountInline(prod.output_amount)}
                            {sharePct !== null ? ` (${sharePct.toFixed(1)}%)` : ''}
                          </span>
                        </div>
                        <div className={erpStyles.prodTrack}>
                          <i style={{ width: `${widthPct.toFixed(1)}%` }} />
                        </div>
                      </div>
                    );
                  })
                )}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

function ErpDailyList({
  items,
  currentDate,
}: {
  items: readonly ErpDailyProgressItem[];
  currentDate?: string | null;
}) {
  if (items.length === 0) {
    return <p className={erpStyles.emptyHint}>近 7 日暂无生产日报记录。</p>;
  }

  return (
    <div className={erpStyles.dailyList}>
      {items.map((item) => {
        const meta = resolveDailyStatusMeta(item, currentDate);
        const isHalfDay = item.planned_weight > 0 && item.planned_weight < 1;
        const ratePct = ratioToPercent(item.strive_rate);
        const barWidth = ratePct !== null ? Math.max(0, Math.min(100, ratePct)) : 0;
        const targetVal = item.daily_strive_target ?? item.daily_min_target;
        const actualFmt = fmtAmountCompact(item.actual_output);
        const targetFmt = fmtAmountCompact(targetVal);

        return (
          <div
            className={
              item.status === 'zero_output'
                ? `${erpStyles.dailyRow} ${erpStyles.dailyRowZero}`
                : erpStyles.dailyRow
            }
            key={item.work_date}
          >
            <div className={erpStyles.dailyTop}>
              <span className={erpStyles.dailyDateWrap}>
                <span className={`${erpStyles.dailyDate} wb-num`}>
                  {item.date_label || shortDate(item.work_date)}
                </span>
                {isHalfDay ? (
                  <span className={erpStyles.halfDayBadge}>
                    半天班 {item.planned_weight}
                  </span>
                ) : null}
              </span>
              <span className={`${erpStyles.badge} ${meta.className}`}>{meta.label}</span>
            </div>

            <div className={erpStyles.dailyBarRow}>
              <div className={erpStyles.dailyTrack}>
                <i style={{ width: `${barWidth.toFixed(1)}%`, background: meta.barColor }} />
              </div>
              <span className={`${erpStyles.dailyNumbers} wb-num`} title={`实际 ${actualFmt.full} / 目标 ${targetFmt.full}`}>
                <b>{fmtAmountInline(item.actual_output)}</b>
                {targetVal !== null ? ` / ${fmtAmountInline(targetVal)}` : ''}
                {ratePct !== null ? ` · ${ratePct.toFixed(0)}%` : ''}
              </span>
            </div>

            <div className={erpStyles.dailyBottom}>
              <span className={erpStyles.dailyOwner}>
                责任人：{item.owners || '—'}
              </span>
              <span className="wb-num">
                {item.avg_headcount !== null ? `${fmtHeadcount(item.avg_headcount)}人` : ''}
                {item.in_count > 0 ? ` · 入库 ${item.in_count} 笔` : ''}
              </span>
            </div>
          </div>
        );
      })}
    </div>
  );
}

function hasStaffData(staff: ErpStaffCountsData | null): staff is ErpStaffCountsData {
  if (staff === null || staff.status !== 'ok') return false;
  return (
    staff.registered !== null ||
    staff.working !== null ||
    staff.hospitalized !== null ||
    staff.outside !== null ||
    staff.on_duty !== null ||
    staff.auxiliary !== null ||
    staff.new_staff !== null
  );
}

function ErpStaffSection({
  staff,
  wide = false,
}: {
  staff: ErpStaffCountsData | null;
  wide?: boolean;
}) {
  if (!hasStaffData(staff)) {
    return <p className={erpStyles.emptyHint}>该单位暂无员工分布数据</p>;
  }
  const cells: ReadonlyArray<{ label: string; value: number | null }> = [
    { label: '在册', value: staff.registered },
    { label: '开工', value: staff.working },
    { label: '住院', value: staff.hospitalized },
    { label: '外出', value: staff.outside },
    { label: '值班', value: staff.on_duty },
    { label: '辅岗', value: staff.auxiliary },
    { label: '新员工', value: staff.new_staff },
  ];

  return (
    <div className={wide ? `${erpStyles.staffGrid} ${erpStyles.staffGridWide}` : erpStyles.staffGrid}>
      {cells.map((cell) => (
        <div className={erpStyles.staffCell} key={cell.label}>
          <b className="wb-num">{cell.value !== null ? cell.value.toLocaleString('zh-CN') : '—'}</b>
          <span>{cell.label}</span>
        </div>
      ))}
    </div>
  );
}

function ErpStageTargetsSection({
  activeCustomers,
  stageTargets,
  staff,
  wide = false,
}: {
  activeCustomers: string;
  stageTargets: readonly ErpStageTargetItem[];
  staff: ErpStaffCountsData | null;
  wide?: boolean;
}) {
  return (
    <>
      <div className={erpStyles.sectionBlock}>
        <div className={erpStyles.sectionTitle}>
          <span>近 7 天活跃客户（脱敏首字）</span>
        </div>
        {activeCustomers.trim() ? (
          <div className={erpStyles.customerBanner}>{activeCustomers}</div>
        ) : (
          <p className={erpStyles.emptyHint}>近 7 天暂无活跃客户记录。</p>
        )}
      </div>

      <div className={erpStyles.sectionBlock}>
        <div className={erpStyles.sectionTitle}>
          <span>挂牌阶段目标与改进措施</span>
          <span className="wb-num">
            {stageTargets.length >= 10 ? '最近 10 项' : `${stageTargets.length} 项`}
          </span>
        </div>
        {stageTargets.length === 0 ? (
          <p className={erpStyles.emptyHint}>当前暂无挂牌作战目标记录。</p>
        ) : (
          stageTargets.map((item) => (
            <div className={erpStyles.stageCard} key={item.id}>
              {item.stage_goal ? (
                <p className={erpStyles.stageField}><b>阶段目标：</b>{item.stage_goal}</p>
              ) : null}
              {item.problem_desc ? (
                <p className={erpStyles.stageField}><b>存在问题：</b>{item.problem_desc}</p>
              ) : null}
              {item.improvement_plan ? (
                <p className={erpStyles.stageField}><b>改进对策：</b>{item.improvement_plan}</p>
              ) : null}
              {item.recent_measures.length > 0 ? (
                <ul className={erpStyles.measureList}>
                  {item.recent_measures.slice(0, 3).map((measure) => (
                    <li key={measure.measure_id}>
                      <span className={`${erpStyles.measureTime} wb-num`}>
                        {shortDate(measure.submitted_at)}
                      </span>
                      {measure.content}
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ))
        )}
      </div>

      <div className={erpStyles.sectionBlock}>
        <div className={erpStyles.sectionTitle}>
          <span>员工分布统计</span>
          {staff?.snapshot_date ? (
            <span className="wb-num">快照 {shortDate(staff.snapshot_date)}</span>
          ) : null}
        </div>
        <ErpStaffSection staff={staff} wide={wide} />
      </div>
    </>
  );
}

function LeaderMiniChip({
  fallbackRole,
  leader,
}: {
  fallbackRole: string;
  leader: ErpLeaderItem | null;
}) {
  return (
    <div
      className={erpStyles.leaderMini}
      title={leader?.source_date ? `${leader.role || fallbackRole} · ${leader.name}（${leader.source_date}）` : undefined}
    >
      <ErpAvatar file={leader?.avatar_file} name={leader?.name} size="md" />
      <div className={erpStyles.leaderText}>
        <span className={erpStyles.leaderRole}>{leader?.role || fallbackRole}</span>
        <span className={erpStyles.leaderName}>{leader?.name || '暂无'}</span>
      </div>
    </div>
  );
}

/** 卡片 1：生产产值与任务进度（分公司切换 + 3 大核心 KPI + 月/周双环 + 值班/分管领导 + 挂图大屏入口）。 */
export function ErpProductionCard({
  erpDept,
  onAsk,
  onChangeErpDept,
  onOpenErpModal,
  size,
}: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const { dashboardQuery, availableDepts, activeDept } = useErpDeptSelection(erpDept);
  const data = dashboardQuery.data;

  const sub = !unconfirmed && data?.status === 'ok'
    ? [data.period?.effective_month_label, formatSyncClock(data.synced_at)].filter(Boolean).join(' · ')
    : undefined;

  const isLoadingView = !unconfirmed
    && dashboardQuery.isFetching
    && (data === undefined || data.status !== 'ok');

  const askText = activeDept
    ? `${activeDept}本月产值任务进度、预估人均、本周日人均和最近出工日产值怎么样？`
    : '当前分公司本月产值任务进度、预估人均、本周日人均和最近出工日产值怎么样？';

  return (
    <DeskCard
      ask={askText}
      deskContext={{ card_id: 'erp_production', dept: activeDept || undefined }}
      foot={(
        <div className={erpStyles.footRow}>
          <button
            className={styles.moreBtn}
            onClick={() => onOpenErpModal?.()}
            type="button"
          >
            打开挂图大屏
            <Icon name="maximize" size={14} />
          </button>
          {data?.status === 'ok' && data.period?.latest_work_date ? (
            <span className={erpStyles.footMeta}>
              最近出工 {shortDate(data.period.latest_work_date)}
            </span>
          ) : null}
        </div>
      )}
      headExtra={(
        <ErpDeptSelect
          depts={availableDepts}
          onChange={(next) => onChangeErpDept?.(next)}
          value={activeDept}
        />
      )}
      mono={ERP_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="生产产值与任务进度"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : isLoadingView ? (
        <CardSkeleton />
      ) : (
        <QueryBody
          query={dashboardQuery}
          render={(result) => {
            if (result.status !== 'ok') {
              return erpErrorState(
                result.status,
                result.message,
                () => { void dashboardQuery.refetch(); },
                erpDept ? () => onChangeErpDept?.(undefined) : undefined,
              );
            }
            const tp = result.task_progress;
            const period = result.period;
            if (tp === null) {
              return <CardState icon="file" text="该分公司暂无任务进度数据" />;
            }

            const momPct = ratioToPercent(tp.est_month_mom_rate);
            const mom = fmtSignedPercent(momPct);
            const wowPct = ratioToPercent(tp.week_daily_wow_rate);
            const wow = fmtSignedPercent(wowPct);

            const latestOut = fmtAmountCompact(tp.latest_day_output);
            const monthPct = ratioToPercent(tp.month_progress_rate);
            const weekPct = ratioToPercent(tp.weekly_progress_rate);

            return (
              <>
                {tp.daily_notice ? (
                  <div className={erpStyles.noticeBar}>{tp.daily_notice}</div>
                ) : null}

                <div className={erpStyles.hero2}>
                  <div
                    className={`${erpStyles.hbox} ${erpStyles.hboxFocus}`}
                    title={`本月预估人均 ${fmtPerCapita(tp.est_month_per_capita)} 元 · 上月人均 ${fmtPerCapita(tp.prev_month_per_capita)} 元`}
                  >
                    <div className={erpStyles.hlbl}>
                      <span className={erpStyles.hlblText}>本月预估人均</span>
                      <span
                        className={`${erpStyles.deltaPill} ${
                          mom.tone === 'up'
                            ? erpStyles.deltaPillUp
                            : mom.tone === 'down'
                              ? erpStyles.deltaPillDown
                              : erpStyles.deltaPillFlat
                        }`}
                      >
                        {mom.text}
                      </span>
                    </div>
                    <div className={erpStyles.hval}>
                      <b className="wb-num">{fmtPerCapita(tp.est_month_per_capita)}</b>
                      {tp.est_month_per_capita !== null ? <span>元</span> : null}
                    </div>
                    <small className="wb-num">
                      上月人均 {fmtPerCapita(tp.prev_month_per_capita)} 元
                    </small>
                  </div>

                  <div
                    className={erpStyles.hbox}
                    title={`本周日人均 ${fmtPerCapita(tp.week_daily_per_capita)} 元 · 上周日人均 ${fmtPerCapita(tp.prev_week_daily_per_capita)} 元`}
                  >
                    <div className={erpStyles.hlbl}>
                      <span className={erpStyles.hlblText}>本周日人均</span>
                      <span
                        className={`${erpStyles.deltaPill} ${
                          wow.tone === 'up'
                            ? erpStyles.deltaPillUp
                            : wow.tone === 'down'
                              ? erpStyles.deltaPillDown
                              : erpStyles.deltaPillFlat
                        }`}
                      >
                        {wow.text}
                      </span>
                    </div>
                    <div className={erpStyles.hval}>
                      <b className="wb-num">{fmtPerCapita(tp.week_daily_per_capita)}</b>
                      {tp.week_daily_per_capita !== null ? <span>元</span> : null}
                    </div>
                    <small className="wb-num">
                      上周日人均 {fmtPerCapita(tp.prev_week_daily_per_capita)} 元
                    </small>
                  </div>
                </div>

                <div className={erpStyles.ringsGrid}>
                  <div
                    className={erpStyles.ringCard}
                    title={`截至最近出工月产值（全有效） ${fmtAmountCompact(tp.month_to_latest_output).full} / 争取目标 ${fmtAmountCompact(tp.month_strive_task_total).full}`}
                  >
                    <ErpProgressRing
                      label="月进度"
                      pct={monthPct}
                      strokeColor={ringStrokeColor(monthPct, period?.red_yellow_ratio)}
                    />
                    <div className={`${erpStyles.ringInfo} wb-num`}>
                      <span className={erpStyles.ringTitle}>月任务进度</span>
                      <span className={erpStyles.ringLine}>
                        <b>{fmtAmountInline(tp.month_to_latest_output)}</b>
                        {' / '}
                        {fmtAmountInline(tp.month_strive_task_total)}
                      </span>
                      <span className={erpStyles.ringMuted}>
                        {period?.month_planned_workdays !== null && period?.month_planned_workdays !== undefined
                          ? `出工 ${period.month_worked_days} / ${period.month_planned_workdays} 天`
                          : `已出工 ${period?.month_worked_days ?? 0} 天`}
                      </span>
                    </div>
                  </div>

                  <div
                    className={erpStyles.ringCard}
                    title={`周完成 ${fmtAmountCompact(tp.weekly_actual).full} / 周任务 ${fmtAmountCompact(tp.week_task).full}`}
                  >
                    <ErpProgressRing
                      label="周进度"
                      pct={weekPct}
                      strokeColor={ringStrokeColor(weekPct, period?.red_yellow_ratio)}
                    />
                    <div className={`${erpStyles.ringInfo} wb-num`}>
                      <span className={erpStyles.ringTitle}>周任务进度</span>
                      <span className={erpStyles.ringLine}>
                        <b>{fmtAmountInline(tp.weekly_actual)}</b>
                        {' / '}
                        {fmtAmountInline(tp.week_task)}
                      </span>
                      <span className={erpStyles.ringMuted}>
                        本周出工 {period?.week_worked_days ?? 0} 天
                      </span>
                    </div>
                  </div>
                </div>

                <div className={erpStyles.summaryStrip}>
                  <div
                    className={erpStyles.latestMeta}
                    title={`最近出工日 ${tp.latest_work_date ?? period?.latest_work_date ?? '—'} 产值 ${latestOut.full} · 日人均 ${fmtPerCapita(tp.latest_day_per_capita)} 元`}
                  >
                    <span className={`${erpStyles.latestLabel} wb-num`}>
                      最近出工日 {shortDate(tp.latest_work_date ?? period?.latest_work_date)}
                    </span>
                    <div className={`${erpStyles.latestNums} wb-num`}>
                      <b>{latestOut.text}{latestOut.unit}</b>
                      <span>人均 {fmtPerCapita(tp.latest_day_per_capita)} 元</span>
                    </div>
                  </div>
                  <div className={erpStyles.leaderPair}>
                    <LeaderMiniChip fallbackRole="值班领导" leader={result.duty_leader} />
                    <LeaderMiniChip fallbackRole="分管劳务" leader={result.labor_deputy} />
                  </div>
                </div>
              </>
            );
          }}
        />
      )}
    </DeskCard>
  );
}

/** 卡片 2：产线挂图与近 7 日日报（3 紧凑 Tab：产线挂图+产品占比 / 近 7 日进度 / 挂牌与人员）。 */
export function ErpLinesCard({
  erpDept,
  onAsk,
  onChangeErpDept,
  onOpenErpModal,
  size,
}: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const [tab, setTab] = useState<LinesCardTab>('lines');
  const { dashboardQuery, availableDepts, activeDept } = useErpDeptSelection(erpDept);
  const data = dashboardQuery.data;

  const sub = !unconfirmed && data?.status === 'ok'
    ? `${data.lines.length} 条产线`
    : undefined;

  const isLoadingView = !unconfirmed
    && dashboardQuery.isFetching
    && (data === undefined || data.status !== 'ok');

  const askText = activeDept
    ? `${activeDept}各产线挂图达标情况、近 7 日生产进度以及挂牌作战目标怎么样？`
    : '当前分公司各产线挂图达标情况、近 7 日生产进度以及挂牌作战目标怎么样？';

  return (
    <DeskCard
      ask={askText}
      deskContext={{ card_id: 'erp_lines', dept: activeDept || undefined }}
      foot={(
        <div className={erpStyles.footRow}>
          <button
            className={styles.moreBtn}
            onClick={() => onOpenErpModal?.()}
            type="button"
          >
            打开挂图大屏
            <Icon name="maximize" size={14} />
          </button>
          {tab === 'lines' && data?.status === 'ok' && data.lines.length > 0 ? (
            <span className={erpStyles.footMeta}>点击产线展开产品占比</span>
          ) : null}
        </div>
      )}
      headExtra={(
        <ErpDeptSelect
          depts={availableDepts}
          onChange={(next) => onChangeErpDept?.(next)}
          value={activeDept}
        />
      )}
      mono={ERP_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="产线挂图与近7日日报"
    >
      {unconfirmed ? (
        <CardState icon="lock" text="正在核对当前账号身份…" />
      ) : isLoadingView ? (
        <CardSkeleton />
      ) : (
        <QueryBody
          query={dashboardQuery}
          render={(result) => {
            if (result.status !== 'ok') {
              return erpErrorState(
                result.status,
                result.message,
                () => { void dashboardQuery.refetch(); },
                erpDept ? () => onChangeErpDept?.(undefined) : undefined,
              );
            }

            return (
              <>
                <div aria-label="产线与日报视图切换" className={erpStyles.tabBar} role="tablist">
                  <button
                    aria-selected={tab === 'lines'}
                    className={erpStyles.tabBtn}
                    onClick={() => setTab('lines')}
                    role="tab"
                    type="button"
                  >
                    产线挂图 ({result.lines.length})
                  </button>
                  <button
                    aria-selected={tab === 'daily'}
                    className={erpStyles.tabBtn}
                    onClick={() => setTab('daily')}
                    role="tab"
                    type="button"
                  >
                    近 7 日进度
                  </button>
                  <button
                    aria-selected={tab === 'stage'}
                    className={erpStyles.tabBtn}
                    onClick={() => setTab('stage')}
                    role="tab"
                    type="button"
                  >
                    挂牌与人员
                  </button>
                </div>

                {tab === 'lines' ? (
                  <ErpLineList lines={result.lines} />
                ) : tab === 'daily' ? (
                  <ErpDailyList currentDate={result.period?.current_date} items={result.daily_progress} />
                ) : (
                  <ErpStageTargetsSection
                    activeCustomers={result.active_customer_initials}
                    staff={result.staff_counts}
                    stageTargets={result.stage_targets}
                  />
                )}
              </>
            );
          }}
        />
      )}
    </DeskCard>
  );
}

function ModalBodyContent({ result }: { result: ErpDashboardResult }) {
  const tp = result.task_progress;
  const period = result.period;

  const momPct = ratioToPercent(tp?.est_month_mom_rate);
  const mom = fmtSignedPercent(momPct);
  const wowPct = ratioToPercent(tp?.week_daily_wow_rate);
  const wow = fmtSignedPercent(wowPct);

  const latestOut = fmtAmountCompact(tp?.latest_day_output);
  const monthPct = ratioToPercent(tp?.month_progress_rate);
  const weekPct = ratioToPercent(tp?.weekly_progress_rate);

  return (
    <div className={erpStyles.modalContent}>
      {tp?.daily_notice ? (
        <div className={erpStyles.noticeBar}>{tp.daily_notice}</div>
      ) : null}

      {/* 模块 1 & 2：左上值班与分管领导双头像卡片 + 顶部 3 大 KPI 卡片 */}
      <div className={erpStyles.modalTopRow}>
        <div className={erpStyles.modalLeaders}>
          <div className={erpStyles.modalLeaderCard}>
            <ErpAvatar file={result.duty_leader?.avatar_file} name={result.duty_leader?.name} size="lg" />
            <span className={erpStyles.modalLeaderRole}>{result.duty_leader?.role || '值班领导'}</span>
            <b>{result.duty_leader?.name || '暂无'}</b>
            {result.duty_leader?.source_date ? (
              <span className={`${erpStyles.modalLeaderDate} wb-num`}>
                {shortDate(result.duty_leader.source_date)}
              </span>
            ) : null}
          </div>

          <div className={erpStyles.modalLeaderCard}>
            <ErpAvatar file={result.labor_deputy?.avatar_file} name={result.labor_deputy?.name} size="lg" />
            <span className={erpStyles.modalLeaderRole}>{result.labor_deputy?.role || '分管劳务'}</span>
            <b>{result.labor_deputy?.name || '暂无'}</b>
            {result.labor_deputy?.source_date ? (
              <span className={`${erpStyles.modalLeaderDate} wb-num`}>
                {shortDate(result.labor_deputy.source_date)}
              </span>
            ) : null}
          </div>
        </div>

        <div className={erpStyles.modalKpi3}>
          <div className={`${erpStyles.modalKpiCard} ${erpStyles.modalKpiCardAccent}`}>
            <div className={erpStyles.modalKpiHead}>
              <span>本月预估人均</span>
              <span
                className={
                  mom.tone === 'up'
                    ? erpStyles.deltaUp
                    : mom.tone === 'down'
                      ? erpStyles.deltaDown
                      : erpStyles.deltaFlat
                }
              >
                较上月 {mom.text}
              </span>
            </div>
            <div className={erpStyles.modalKpiBig}>
              <b className="wb-num">{fmtPerCapita(tp?.est_month_per_capita)}</b>
              {tp?.est_month_per_capita !== null && tp?.est_month_per_capita !== undefined ? <span>元</span> : null}
            </div>
            <div className={`${erpStyles.modalKpiFoot} wb-num`}>
              <span>上月人均 {fmtPerCapita(tp?.prev_month_per_capita)} 元</span>
              <span>月累计人均 {fmtPerCapita(tp?.month_per_capita)} 元</span>
            </div>
          </div>

          <div className={erpStyles.modalKpiCard}>
            <div className={erpStyles.modalKpiHead}>
              <span>本周日人均</span>
              <span
                className={
                  wow.tone === 'up'
                    ? erpStyles.deltaUp
                    : wow.tone === 'down'
                      ? erpStyles.deltaDown
                      : erpStyles.deltaFlat
                }
              >
                较上周 {wow.text}
              </span>
            </div>
            <div className={erpStyles.modalKpiBig}>
              <b className="wb-num">{fmtPerCapita(tp?.week_daily_per_capita)}</b>
              {tp?.week_daily_per_capita !== null && tp?.week_daily_per_capita !== undefined ? <span>元</span> : null}
            </div>
            <div className={`${erpStyles.modalKpiFoot} wb-num`}>
              <span>上周日人均 {fmtPerCapita(tp?.prev_week_daily_per_capita)} 元</span>
              <span>周均人数 {fmtHeadcount(tp?.week_avg_headcount)} 人</span>
            </div>
          </div>

          <div className={erpStyles.modalKpiCard}>
            <div className={erpStyles.modalKpiHead}>
              <span>最近出工日产值</span>
              <span className="wb-num">{tp?.latest_work_date ?? period?.latest_work_date ?? '—'}</span>
            </div>
            <div className={erpStyles.modalKpiBig} title={latestOut.full}>
              <b className="wb-num">{latestOut.text}</b>
              {latestOut.unit ? <span>{latestOut.unit}</span> : null}
            </div>
            <div className={`${erpStyles.modalKpiFoot} wb-num`}>
              <span>日人均 {fmtPerCapita(tp?.latest_day_per_capita)} 元</span>
              <span>出工 {fmtHeadcount(tp?.latest_day_headcount)} 人</span>
            </div>
          </div>
        </div>
      </div>

      {/* 模块 3、4、5：左侧（双 SVG 环 + 挂图目标/客户/员工） + 右侧（产线挂图与产品占比） */}
      <div className={erpStyles.modalMidGrid}>
        <div className={erpStyles.modalColStack}>
          <section className={erpStyles.modalPanel}>
            <div className={erpStyles.modalPanelHead}>
              <h3>月 / 周任务完成进度</h3>
              <span className="wb-num">
                {period?.effective_month_label ?? tp?.effective_month ?? '当前月'}
                {tp?.project ? ` · ${tp.project}` : ''}
              </span>
            </div>

            <div className={erpStyles.modalRings2}>
              <div className={erpStyles.modalRingBox}>
                <ErpProgressRing
                  label="月进度"
                  large
                  pct={monthPct}
                  strokeColor={ringStrokeColor(monthPct, period?.red_yellow_ratio)}
                />
                <div className={`${erpStyles.modalRingMetrics} wb-num`}>
                  <h4>月任务进度</h4>
                  <div className={erpStyles.modalRingStat}>
                    <span>截至最近出工月产值（全有效）</span>
                    <b title={fmtAmountCompact(tp?.month_to_latest_output).full}>
                      {fmtAmountInline(tp?.month_to_latest_output)}
                    </b>
                  </div>
                  <div className={erpStyles.modalRingStat}>
                    <span>实时月产值</span>
                    <b title={fmtAmountCompact(tp?.realtime_month_output).full}>
                      {fmtAmountInline(tp?.realtime_month_output)}
                    </b>
                  </div>
                  <div className={erpStyles.modalRingStat}>
                    <span>月争取 / 确保</span>
                    <b>
                      {fmtAmountInline(tp?.month_strive_task_total)} / {fmtAmountInline(tp?.month_min_task_total)}
                    </b>
                  </div>
                  <div className={erpStyles.modalRingStat}>
                    <span>上月全月（已过账）</span>
                    <b>{fmtAmountInline(tp?.prev_month_output)}</b>
                  </div>
                </div>
              </div>

              <div className={erpStyles.modalRingBox}>
                <ErpProgressRing
                  label="周进度"
                  large
                  pct={weekPct}
                  strokeColor={ringStrokeColor(weekPct, period?.red_yellow_ratio)}
                />
                <div className={`${erpStyles.modalRingMetrics} wb-num`}>
                  <h4>周任务进度</h4>
                  <div className={erpStyles.modalRingStat}>
                    <span>本周已完成</span>
                    <b title={fmtAmountCompact(tp?.weekly_actual).full}>
                      {fmtAmountInline(tp?.weekly_actual)}
                    </b>
                  </div>
                  <div className={erpStyles.modalRingStat}>
                    <span>实时周产值</span>
                    <b title={fmtAmountCompact(tp?.realtime_week_output).full}>
                      {fmtAmountInline(tp?.realtime_week_output)}
                    </b>
                  </div>
                  <div className={erpStyles.modalRingStat}>
                    <span>本周任务</span>
                    <b>{fmtAmountInline(tp?.week_task)}</b>
                  </div>
                  <div className={erpStyles.modalRingStat}>
                    <span>上周产值参考</span>
                    <b>{fmtAmountInline(tp?.prev_week_output)}</b>
                  </div>
                </div>
              </div>
            </div>
          </section>

          <section className={erpStyles.modalPanel}>
            <div className={erpStyles.modalPanelHead}>
              <h3>挂图作战目标 · 客户与员工分布</h3>
              <span>客户信息已按首字脱敏</span>
            </div>
            <ErpStageTargetsSection
              activeCustomers={result.active_customer_initials}
              staff={result.staff_counts}
              stageTargets={result.stage_targets}
              wide
            />
          </section>
        </div>

        <section className={erpStyles.modalPanel}>
          <div className={erpStyles.modalPanelHead}>
            <h3>产线挂图作战与产品占比</h3>
            <span className="wb-num">共 {result.lines.length} 条产线 · 点击展开产品</span>
          </div>
          <ErpLineList defaultExpandFirst lines={result.lines} />
        </section>
      </div>

      {/* 模块 6：底部近 7 日进度明细表 */}
      <section className={erpStyles.modalPanel}>
        <div className={erpStyles.modalPanelHead}>
          <h3>近 7 日生产进度明细</h3>
          <span className="wb-num">共 {result.daily_progress.length} 天</span>
        </div>
        {result.daily_progress.length === 0 ? (
          <p className={erpStyles.emptyHint}>近 7 日暂无生产进度明细。</p>
        ) : (
          <div className={erpStyles.tableWrap}>
            <table className={`${erpStyles.dailyTable} wb-num`}>
              <thead>
                <tr>
                  <th>日期 / 班次</th>
                  <th>出工人数</th>
                  <th>入库笔数</th>
                  <th>当日产值</th>
                  <th>确保 / 争取 / 超争目标</th>
                  <th>争取率</th>
                  <th>状态</th>
                  <th>责任人</th>
                </tr>
              </thead>
              <tbody>
                {result.daily_progress.map((row) => {
                  const meta = resolveDailyStatusMeta(row, period?.current_date);
                  const isHalfDay = row.planned_weight > 0 && row.planned_weight < 1;
                  const ratePct = ratioToPercent(row.strive_rate);
                  const barWidth = ratePct !== null ? Math.max(0, Math.min(100, ratePct)) : 0;
                  return (
                    <tr
                      className={row.status === 'zero_output' ? erpStyles.dailyTableZeroRow : undefined}
                      key={row.work_date}
                    >
                      <td>
                        <strong>{row.date_label || row.work_date}</strong>
                        {isHalfDay ? (
                          <>
                            {' '}
                            <span className={erpStyles.halfDayBadge}>半天班 {row.planned_weight}</span>
                          </>
                        ) : null}
                      </td>
                      <td>{fmtHeadcount(row.avg_headcount)}</td>
                      <td>{row.in_count}</td>
                      <td title={fmtAmountCompact(row.actual_output).full}>
                        <strong>{fmtAmountInline(row.actual_output)}</strong>
                      </td>
                      <td>
                        {fmtAmountInline(row.daily_min_target)}
                        {' / '}
                        {fmtAmountInline(row.daily_strive_target)}
                        {' / '}
                        {fmtAmountInline(row.daily_stretch_target)}
                      </td>
                      <td>
                        <div className={erpStyles.rateCell}>
                          <div className={erpStyles.dailyTrack}>
                            <i style={{ width: `${barWidth.toFixed(1)}%`, background: meta.barColor }} />
                          </div>
                          <b>{fmtPercent(ratePct)}</b>
                        </div>
                      </td>
                      <td>
                        <span className={`${erpStyles.badge} ${meta.className}`}>{meta.label}</span>
                      </td>
                      <td>{row.owners || '—'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

/** 全量「生产挂图作战大屏」Modal（宽屏 1240px，支持切换分公司与带着当前分公司去问 AI）。 */
export function ErpDashboardModal({
  erpDept,
  onAsk,
  onChangeErpDept,
  onClose,
  open,
}: {
  erpDept?: string;
  onAsk: Ask;
  onChangeErpDept: (nextDept: string | undefined) => void;
  onClose: () => void;
  open: boolean;
}) {
  const unconfirmed = useIdentityUnconfirmed();
  const deptsQuery = useDeskErpDepts(open);
  const dashboardQuery = useDeskErpDashboard(erpDept, undefined, open);
  const data = dashboardQuery.data;

  const availableDepts = useMemo(() => {
    const merged: string[] = [];
    const seen = new Set<string>();
    for (const src of [data?.available_depts, deptsQuery.data?.items]) {
      if (!src) continue;
      for (const item of src) {
        if (item && !seen.has(item)) {
          seen.add(item);
          merged.push(item);
        }
      }
    }
    return merged;
  }, [data?.available_depts, deptsQuery.data?.items]);

  const activeDept =
    erpDept ??
    data?.dept ??
    deptsQuery.data?.default_dept ??
    availableDepts[0] ??
    '';

  const title = data?.status === 'ok' && data.period?.dashboard_title
    ? data.period.dashboard_title
    : `${activeDept || '分公司'}生产挂图作战大屏`;

  const syncClock = formatSyncClock(data?.synced_at);

  return (
    <Modal
      centered
      destroyOnHidden
      footer={null}
      onCancel={onClose}
      open={open}
      styles={{ body: { padding: 0 } }}
      width={1240}
    >
      <div className={erpStyles.modalShell}>
        <header className={erpStyles.modalHero}>
          <div className={erpStyles.modalHeroTitle}>
            <h2>{title}</h2>
            <div className={`${erpStyles.modalHeroMeta} wb-num`}>
              {data?.status === 'ok' && data.period ? (
                <>
                  {data.period.effective_month_label ? <span>统计月份：{data.period.effective_month_label}</span> : null}
                  {data.period.latest_work_date ? <span>最近出工日：{data.period.latest_work_date}</span> : null}
                  <span>
                    本月出工：{data.period.month_worked_days}
                    {data.period.month_planned_workdays !== null ? ` / ${data.period.month_planned_workdays}` : ''} 天
                  </span>
                </>
              ) : null}
              {syncClock ? <span>同步于 {syncClock}</span> : null}
            </div>
          </div>

          <div className={erpStyles.modalHeroActions}>
            <ErpDeptSelect
              dark
              depts={availableDepts}
              onChange={(next) => onChangeErpDept(next)}
              value={activeDept}
            />
            <button
              className={erpStyles.modalAskBtn}
              onClick={() => {
                const question = activeDept
                  ? `结合 ${activeDept} 最新生产挂图数据，总结本月产值进度、各产线达标情况及近 7 日异常波动`
                  : '结合最新生产挂图数据，总结本月产值进度、各产线达标情况及近 7 日异常波动';
                onAsk(question, buildDeskChatContext({ card_id: 'erp_production', dept: activeDept || undefined }));
                onClose();
              }}
              type="button"
            >
              <Icon name="sparkle" size={15} />
              带着当前分公司去问 AI
            </button>
          </div>
        </header>

        {unconfirmed ? (
          <div className={erpStyles.modalContent}>
            <CardState icon="lock" text="正在核对当前账号身份…" />
          </div>
        ) : (
          <QueryBody
            query={dashboardQuery}
            render={(result) => {
              if (result.status !== 'ok') {
                return (
                  <div className={erpStyles.modalContent}>
                    {erpErrorState(
                      result.status,
                      result.message,
                      () => { void dashboardQuery.refetch(); },
                      erpDept ? () => onChangeErpDept(undefined) : undefined,
                    )}
                  </div>
                );
              }
              return <ModalBodyContent result={result} />;
            }}
          />
        )}
      </div>
    </Modal>
  );
}
