import { useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties, RefObject } from 'react';
import { createPortal } from 'react-dom';
import { erpAvatarUrl } from '../../api/desk';
import type {
  DeskErpStatus,
  ErpDailyProgressItem,
  ErpDashboardResult,
  ErpLeaderItem,
  ErpLineProductItem,
  ErpLineProgressItem,
  ErpPeriodData,
  ErpStaffCountsData,
  ErpStageTargetItem,
  ErpTaskProgressData,
} from '../../api/desk';
import { buildDeskChatContext } from '../../contracts/deskContext';
import { Icon } from '../../shared/ui/Icon';
import { useDeskErpDashboard, useDeskErpDepts } from './deskData';
import { CardState, DeskCard, QueryBody } from './deskCardPrimitives';
import type { Ask, CardProps } from './deskCardPrimitives';
import styles from './DeskErpCards.module.css';

/* ── 离线影棚级 SVG 肖像降级（后端无照片或加载失败时使用，绝不出现破图） ── */

interface StudioFaceSpec {
  readonly hair: 'side' | 'bun' | 'crop' | 'bob' | 'short';
  readonly hc: string;
  readonly skin: string;
  readonly sh: string;
  readonly bg: readonly [string, string];
  readonly coat: string;
  readonly shirt: string;
  readonly tie?: string;
  readonly gl?: boolean;
}

const STUDIO_FACES: readonly StudioFaceSpec[] = [
  { hair: 'side', hc: '#4a4541', skin: '#efcfb3', sh: '#d9ab88', bg: ['#e8edf5', '#9cacc3'], coat: '#1c2a44', shirt: '#f2f5fa', tie: '#7a2323', gl: true },
  { hair: 'bun', hc: '#1f1b19', skin: '#f3d6bf', sh: '#dfb295', bg: ['#f0eae5', '#b7a798'], coat: '#22304d', shirt: '#f6f7fb' },
  { hair: 'crop', hc: '#3a3633', skin: '#e6c09f', sh: '#c99a76', bg: ['#e4eaf0', '#93a5b9'], coat: '#1a2740', shirt: '#eef2f7', tie: '#23395e' },
  { hair: 'bob', hc: '#2b211d', skin: '#f1d2b8', sh: '#dbab8b', bg: ['#e7eef0', '#9cb3b9'], coat: '#24324f', shirt: '#f7f8fb' },
  { hair: 'short', hc: '#171514', skin: '#edc9a8', sh: '#d3a37f', bg: ['#e6ebf2', '#a2b1c5'], coat: '#1e2b45', shirt: '#f1f4f9', tie: '#2a4370' },
  { hair: 'side', hc: '#201d1b', skin: '#e9c3a2', sh: '#cf9e7a', bg: ['#ece8e2', '#b2a695'], coat: '#202c40', shirt: '#f2f4f8', tie: '#5a3a1e' },
  { hair: 'bob', hc: '#3a2a22', skin: '#f4d8c2', sh: '#e0b597', bg: ['#eaeef5', '#a5b3cc'], coat: '#25314a', shirt: '#f6f7fa' },
  { hair: 'crop', hc: '#2c2926', skin: '#e3bc9a', sh: '#c69470', bg: ['#e2e9ee', '#8ea2b4'], coat: '#18243b', shirt: '#edf1f6', tie: '#1f3a5f', gl: true },
  { hair: 'bun', hc: '#2a201c', skin: '#f2d4bb', sh: '#ddae8e', bg: ['#efeae6', '#bead9e'], coat: '#2a3550', shirt: '#f6f6f9' },
  { hair: 'short', hc: '#1d1a18', skin: '#e8c3a0', sh: '#cd9c76', bg: ['#e5ebf1', '#9eafc2'], coat: '#1d2a42', shirt: '#f0f3f8', tie: '#6b2b2b' },
  { hair: 'side', hc: '#26221f', skin: '#edcaa9', sh: '#d4a580', bg: ['#e8ecef', '#a1afb8'], coat: '#1b283f', shirt: '#f1f4f8', tie: '#2c4a3e', gl: true },
  { hair: 'bob', hc: '#231b18', skin: '#f3d5bd', sh: '#deaf90', bg: ['#ece9ef', '#aca5bd'], coat: '#273350', shirt: '#f6f7fb' },
];

const PORTRAIT_CACHE = new Map<number, string>();

function faceIndexForName(name: string | null | undefined): number {
  const clean = (name ?? '').trim();
  if (!clean) return 4;
  let hash = 0;
  for (let i = 0; i < clean.length; i += 1) {
    hash = (hash * 31 + clean.charCodeAt(i)) >>> 0;
  }
  return hash % STUDIO_FACES.length;
}

function getFallbackPortraitUri(name: string | null | undefined): string {
  const idx = faceIndexForName(name);
  const cached = PORTRAIT_CACHE.get(idx);
  if (cached !== undefined) return cached;
  const f = STUDIO_FACES[idx] ?? STUDIO_FACES[0]!;
  let back = '';
  let front = '';
  if (f.hair === 'bob') {
    back = `<path d="M33 104C28 76 30 42 60 37C90 42 92 76 87 104C82 99 81 86 81 72L39 72C39 86 38 99 33 104Z" fill="${f.hc}"/>`;
    front = `<path d="M39 66C38 47 48 38 61 38C74 38 83 47 81 66C76 56 67 51 56 52C49 53 43 58 39 66Z" fill="${f.hc}"/>`;
  } else if (f.hair === 'bun') {
    back = `<circle cx="60" cy="33" r="9.5" fill="${f.hc}"/>`;
    front = `<path d="M39 65C38 47 48 37 60 37C72 37 82 47 81 65C78 55 70 48 60 48C50 48 42 55 39 65Z" fill="${f.hc}"/>`;
  } else if (f.hair === 'crop') {
    front = `<path d="M40 62C39 46 49 37 60 37C71 37 81 46 80 62C78 53 71 46 60 46C49 46 42 53 40 62Z" fill="${f.hc}"/>`;
  } else if (f.hair === 'side') {
    front = `<path d="M39 66C36 46 46 33 62 33C77 33 85 45 81 66C80 57 77 51 72 48C64 46 56 46 50 50C45 50 42 54 40 59Z" fill="${f.hc}"/>`;
  } else {
    front = `<path d="M39 64C37 44 48 34 61 34C75 34 84 44 81 64C80 56 76 50 70 48C62 51 50 51 44 49C41 53 40 58 39 64Z" fill="${f.hc}"/>`;
  }
  const tie = f.tie ? `<path d="M58 113L62 113L64.5 131L60 137L55.5 131Z" fill="${f.tie}"/>` : '';
  const gl = f.gl
    ? '<g fill="none" stroke="#2a2a2e" stroke-width="1.3" opacity=".85"><rect x="44.5" y="66.5" width="13" height="9" rx="3.2"/><rect x="62.5" y="66.5" width="13" height="9" rx="3.2"/><path d="M57.5 70.5L62.5 70.5"/></g>'
    : '';
  const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 150">'
    + '<defs>'
    + `<radialGradient id="b" cx="50%" cy="34%" r="78%"><stop offset="0" stop-color="${f.bg[0]}"/><stop offset="1" stop-color="${f.bg[1]}"/></radialGradient>`
    + `<linearGradient id="s" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="${f.skin}"/><stop offset="1" stop-color="${f.sh}"/></linearGradient>`
    + `<linearGradient id="c" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${f.coat}" stop-opacity=".86"/><stop offset="1" stop-color="${f.coat}"/></linearGradient>`
    + '<radialGradient id="l" cx="28%" cy="18%" r="70%"><stop offset="0" stop-color="#fff" stop-opacity=".38"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>'
    + '<radialGradient id="v" cx="50%" cy="42%" r="72%"><stop offset=".62" stop-color="#000" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity=".34"/></radialGradient>'
    + '</defs>'
    + '<rect width="120" height="150" fill="url(#b)"/>'
    + `<g>${back}`
    + '<path d="M6 150C8 123 28 110 46 105L74 105C92 110 112 123 114 150Z" fill="url(#c)"/>'
    + `<path d="M50 90L50 107Q60 114 70 107L70 90Z" fill="${f.sh}"/>`
    + `<path d="M46 105L60 127L74 105L69 103L60 117L51 103Z" fill="${f.shirt}"/>${tie}`
    + '<path d="M46 105L57 134L49 150L37 150L40 114Z" fill="#000" opacity=".16"/><path d="M74 105L63 134L71 150L83 150L80 114Z" fill="#000" opacity=".16"/>'
    + `<ellipse cx="38.5" cy="70" rx="4" ry="6.5" fill="${f.sh}"/><ellipse cx="81.5" cy="70" rx="4" ry="6.5" fill="${f.sh}"/>`
    + `<path d="M40 61C40 43 80 43 80 61L80 74C80 90 70 99 60 99C50 99 40 90 40 74Z" fill="url(#s)"/>${front}`
    + `<path d="M46.5 64.5Q51 62.5 55.5 64.5M64.5 64.5Q69 62.5 73.5 64.5" stroke="${f.hc}" stroke-width="1.7" fill="none" stroke-linecap="round" opacity=".85"/>`
    + '<ellipse cx="51" cy="71" rx="2.2" ry="1.5" fill="#2b221d"/><ellipse cx="69" cy="71" rx="2.2" ry="1.5" fill="#2b221d"/>'
    + `<path d="M60.5 72.5Q58.6 79.5 61.4 81" stroke="${f.sh}" stroke-width="1.4" fill="none" stroke-linecap="round"/>`
    + `<path d="M54.5 87Q60 90 65.5 87" stroke="#a8604c" stroke-width="1.7" fill="none" stroke-linecap="round"/>${gl}`
    + '</g><rect width="120" height="150" fill="url(#l)"/><rect width="120" height="150" fill="url(#v)"/></svg>';
  const uri = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
  PORTRAIT_CACHE.set(idx, uri);
  return uri;
}

/** 优先显示后端受鉴权真实头像，缺失或加载失败时优雅回落为影棚风格 SVG 肖像。 */
function ErpPortrait({
  alt,
  className,
  file,
  name,
}: {
  alt: string;
  className?: string;
  file: string | null | undefined;
  name: string | null | undefined;
}) {
  const realUrl = erpAvatarUrl(file);
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const useReal = realUrl !== null && failedUrl !== realUrl;
  const src = useReal ? realUrl : getFallbackPortraitUri(name);
  return (
    <img
      alt={alt}
      className={className}
      onError={() => {
        if (realUrl !== null && failedUrl !== realUrl) setFailedUrl(realUrl);
      }}
      src={src}
    />
  );
}

/* ── 数值、日期、档次与口径工具 ── */

const PRODUCT_COLORS = ['#3f6ee8', '#22a06b', '#d08a1e', '#8b5cc7', '#1a9aa0'] as const;
const WEEKDAY_NAMES = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'] as const;

function shortDate(iso: string | null | undefined): string {
  if (!iso) return '—';
  return iso.length >= 10 ? iso.slice(5, 10) : iso;
}

function fmtNum(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return v.toLocaleString('zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function fmtCompactNum(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return v.toLocaleString('zh-CN', { maximumFractionDigits: 1 });
}

function fmtWan(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return (v / 10000).toFixed(2);
}

function fmtPct(rate: number | null | undefined, digits = 1): string {
  if (rate === null || rate === undefined || !Number.isFinite(rate)) return '—';
  return `${(rate * 100).toFixed(digits)}%`;
}

function fmtDelta(rate: number | null | undefined): { cls: 'up' | 'dn' | 'flat'; txt: string; ar: string } {
  if (rate === null || rate === undefined || !Number.isFinite(rate)) {
    return { cls: 'flat', txt: '—', ar: '—' };
  }
  const pct = Math.abs(rate * 100).toFixed(1);
  if (rate > 0.0005) return { cls: 'up', txt: `+${pct}%`, ar: '▲' };
  if (rate < -0.0005) return { cls: 'dn', txt: `−${pct}%`, ar: '▼' };
  return { cls: 'flat', txt: '持平', ar: '—' };
}

function clampPos(p: number): number {
  return Math.max(1.5, Math.min(98.5, p));
}

function tierIndexOf(
  value: number | null | undefined,
  ensure: number | null | undefined,
  strive: number | null | undefined,
  stretch: number | null | undefined,
): 0 | 1 | 2 | 3 {
  if (value === null || value === undefined || !Number.isFinite(value)) return 0;
  if (stretch !== null && stretch !== undefined && value >= stretch) return 3;
  if (strive !== null && strive !== undefined && value >= strive) return 2;
  if (ensure !== null && ensure !== undefined && value >= ensure) return 1;
  return 0;
}

/** 4 区间归一化位置（确保=25% / 争取=50% / 超争=75%）。 */
function tierPosition(
  value: number | null | undefined,
  ensure: number | null | undefined,
  strive: number | null | undefined,
  stretch: number | null | undefined,
): number | null {
  if (value === null || value === undefined || !Number.isFinite(value)) return null;
  if (
    ensure === null || ensure === undefined || ensure <= 0 ||
    strive === null || strive === undefined || strive <= ensure ||
    stretch === null || stretch === undefined || stretch <= strive
  ) {
    return null;
  }
  const lo = ensure * 0.8;
  const hi = stretch * 1.12;
  if (value < ensure) return clampPos(Math.max(0, ((value - lo) / (ensure - lo)) * 25));
  if (value < strive) return clampPos(25 + ((value - ensure) / (strive - ensure)) * 25);
  if (value < stretch) return clampPos(50 + ((value - strive) / (stretch - strive)) * 25);
  return clampPos(75 + Math.min(1, (value - stretch) / (hi - stretch)) * 25);
}

interface TierMeta {
  readonly light: string;
  readonly dark: string;
  readonly label: string;
  readonly ladderStatus: string;
  readonly cardPillClass: string | undefined;
  readonly cockpitPillClass: string | undefined;
}

function getLineTierMeta(line: ErpLineProgressItem): TierMeta {
  if (line.achieved_tier === 'stretch') {
    return {
      light: '#0f6b5c',
      dark: '#2dd4bf',
      label: '已达超争',
      ladderStatus: '已达超争档',
      cardPillClass: styles.tpStretch,
      cockpitPillClass: styles.stpStretch,
    };
  }
  if (line.achieved_tier === 'strive') {
    return {
      light: '#1a7f45',
      dark: '#3ecf8e',
      label: '已达争取',
      ladderStatus: '冲刺超争',
      cardPillClass: styles.tpStrive,
      cockpitPillClass: styles.stpStrive,
    };
  }
  if (line.achieved_tier === 'ensure') {
    return {
      light: '#2450c8',
      dark: '#7fa2ff',
      label: '已达确保',
      ladderStatus: '已达保底',
      cardPillClass: styles.tpEnsure,
      cockpitPillClass: styles.stpEnsure,
    };
  }
  if (line.est_month_per_capita === null) {
    return {
      light: '#6b778c',
      dark: '#94a3b8',
      label: '待判定',
      ladderStatus: '待判定',
      cardPillClass: styles.tpMuted,
      cockpitPillClass: styles.stpMuted,
    };
  }
  if (line.target_source === 'none') {
    return {
      light: '#6b778c',
      dark: '#94a3b8',
      label: '无目标',
      ladderStatus: '无目标',
      cardPillClass: styles.tpMuted,
      cockpitPillClass: styles.stpMuted,
    };
  }
  return {
    light: '#c93a26',
    dark: '#ff7a66',
    label: '未达确保',
    ladderStatus: '未达确保线',
    cardPillClass: styles.tpBelow,
    cockpitPillClass: styles.stpBelow,
  };
}

function getDeptTierColors(tier: 0 | 1 | 2 | 3): { light: string; dark: string; status: string } {
  if (tier === 3) return { light: '#0f6b5c', dark: '#2dd4bf', status: '已达超争档' };
  if (tier === 2) return { light: '#1a7f45', dark: '#3ecf8e', status: '冲刺超争' };
  if (tier === 1) return { light: '#2450c8', dark: '#7fa2ff', status: '已达保底' };
  return { light: '#c93a26', dark: '#ff7a66', status: '未达确保线' };
}

function nextGapCallout(
  value: number | null,
  ensure: number | null,
  strive: number | null,
  stretch: number | null,
): { txt: string; gap: number } | null {
  if (value === null || ensure === null || strive === null || stretch === null) return null;
  if (value < ensure) return { txt: '距确保还差', gap: ensure - value };
  if (value < strive) return { txt: '距争取还差', gap: strive - value };
  if (value < stretch) return { txt: '距超争还差', gap: stretch - value };
  return { txt: '超出超争', gap: value - stretch };
}

function lineTargetReference(line: ErpLineProgressItem): { val: number | null; label: string } {
  if (line.achieved_tier === 'stretch' || line.achieved_tier === 'strive') {
    return { val: line.target_stretch ?? line.target_strive ?? line.target_ensure, label: '超争' };
  }
  if (line.achieved_tier === 'ensure') {
    return { val: line.target_strive ?? line.target_ensure, label: '争取' };
  }
  return { val: line.target_ensure ?? line.target_strive, label: '确保' };
}

type PaceTone = 'ok' | 'lag' | 'lag2' | 'muted';

function getPaceTone(progress: number | null, pace: number | null, redYellowRatio: number): PaceTone {
  if (progress === null || !Number.isFinite(progress)) return 'muted';
  if (pace !== null && Number.isFinite(pace)) {
    const gap = (pace - progress) * 100;
    if (gap <= 0) return 'ok';
    if (gap <= 5) return 'lag';
    return 'lag2';
  }
  if (progress >= 1) return 'ok';
  if (progress >= redYellowRatio) return 'lag';
  return 'lag2';
}

function paceColorLight(tone: PaceTone): string {
  if (tone === 'ok') return '#1a7f45';
  if (tone === 'lag') return '#c98a0a';
  if (tone === 'lag2') return '#c93a26';
  return 'rgba(16, 26, 46, 0.22)';
}

function paceColorDark(tone: PaceTone): string {
  if (tone === 'ok') return '#3ecf8e';
  if (tone === 'lag') return '#f5b14c';
  if (tone === 'lag2') return '#ff7a66';
  return 'rgba(232, 237, 247, 0.32)';
}

interface DailyVisualMeta {
  readonly label: string;
  readonly cardClass: string | undefined;
  readonly darkColor: string;
  readonly isLive: boolean;
  readonly isZero: boolean;
  readonly isRest: boolean;
  readonly isFuture: boolean;
}

function getDailyVisual(row: ErpDailyProgressItem, currentDate: string | null): DailyVisualMeta {
  if (row.status === 'in_progress' && currentDate && row.work_date > currentDate) {
    return {
      label: '未来计划日',
      cardClass: styles.wdFuture,
      darkColor: 'rgba(232, 237, 247, 0.36)',
      isLive: false,
      isZero: false,
      isRest: false,
      isFuture: true,
    };
  }
  switch (row.status) {
    case 'met_stretch':
      return { label: '已达超争', cardClass: styles.wdStretch, darkColor: '#2dd4bf', isLive: false, isZero: false, isRest: false, isFuture: false };
    case 'met_strive':
      return { label: '已达争取', cardClass: styles.wdStrive, darkColor: '#3ecf8e', isLive: false, isZero: false, isRest: false, isFuture: false };
    case 'met_ensure':
      return { label: '已达确保', cardClass: styles.wdEnsure, darkColor: '#7fa2ff', isLive: false, isZero: false, isRest: false, isFuture: false };
    case 'below_ensure':
      return { label: '未达确保', cardClass: styles.wdBelow, darkColor: '#ff7a66', isLive: false, isZero: false, isRest: false, isFuture: false };
    case 'zero_output':
      return { label: '零入库', cardClass: styles.wdZero, darkColor: '#ff7a66', isLive: false, isZero: true, isRest: false, isFuture: false };
    case 'in_progress':
      return { label: '今日进行中', cardClass: styles.wdLive, darkColor: '#7fa2ff', isLive: true, isZero: false, isRest: false, isFuture: false };
    case 'rest_day':
      return { label: '未出工', cardClass: styles.wdRest, darkColor: 'rgba(255, 255, 255, 0.3)', isLive: false, isZero: false, isRest: true, isFuture: false };
    default:
      return { label: '待判定', cardClass: styles.wdMuted, darkColor: 'rgba(232, 237, 247, 0.45)', isLive: false, isZero: false, isRest: false, isFuture: false };
  }
}

function weekdayChar(row: ErpDailyProgressItem): string {
  const match = /周([一二三四五六日天])/.exec(row.date_label);
  if (match && match[1]) return match[1];
  const parts = row.work_date.split('-').map(Number);
  if (parts.length === 3 && parts[0] && parts[1] && parts[2]) {
    const dt = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
    return (WEEKDAY_NAMES[dt.getUTCDay()] ?? '').replace('周', '') || '—';
  }
  return '—';
}

function splitCustomerInitials(raw: string | null | undefined): string[] {
  if (!raw) return [];
  return raw
    .split(/[\s/、,，;；]+/)
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
}

function sortLinesByPerCapita(lines: readonly ErpLineProgressItem[]): ErpLineProgressItem[] {
  return [...lines].sort((a, b) => {
    const av = a.est_month_per_capita ?? -1;
    const bv = b.est_month_per_capita ?? -1;
    if (bv !== av) return bv - av;
    return b.mtd_output - a.mtd_output;
  });
}

function sortDailyChronological(rows: readonly ErpDailyProgressItem[]): ErpDailyProgressItem[] {
  return [...rows].sort((a, b) => a.work_date.localeCompare(b.work_date));
}

function isStaffValid(staff: ErpStaffCountsData | null | undefined): staff is ErpStaffCountsData {
  if (!staff || staff.status !== 'ok') return false;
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

function resolveDeptOptions(
  deptsFromEndpoint: readonly string[] | undefined,
  deptsFromDashboard: readonly string[] | undefined,
  activeDept: string | undefined,
): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const list of [deptsFromEndpoint, deptsFromDashboard]) {
    if (!list) continue;
    for (const item of list) {
      if (item && !seen.has(item)) {
        seen.add(item);
        out.push(item);
      }
    }
  }
  if (activeDept && !seen.has(activeDept)) out.push(activeDept);
  return out;
}

function renderNonOkStatus(status: DeskErpStatus, message: string | null | undefined, onRetry: () => void) {
  if (status === 'not_configured') {
    return <CardState icon="alert" note={message ?? undefined} text="当前环境尚未配置 ERP 生产经营数据源" />;
  }
  if (status === 'invalid_dept') {
    return <CardState icon="alert" note={message ?? undefined} text="所选分公司不在有效清单中" />;
  }
  return (
    <CardState
      action={(
        <button className="wb-btn wb-btn-sm" onClick={onRetry} type="button">
          重试
        </button>
      )}
      icon="alert"
      note={message ?? undefined}
      text={status === 'timeout' ? 'ERP 生产经营查询超时' : '暂时无法获取 ERP 生产经营数据'}
    />
  );
}

function DeptSelect({
  dark = false,
  depts,
  onChange,
  value,
}: {
  dark?: boolean;
  depts: readonly string[];
  onChange?: (nextDept: string | undefined) => void;
  value: string;
}) {
  if (depts.length === 0) return null;
  return (
    <span className={styles.deptWrap}>
      <select
        aria-label="切换分公司"
        className={dark ? styles.deptSelectDark : styles.deptSelect}
        onChange={(event) => {
          const next = event.target.value;
          onChange?.(next || undefined);
        }}
        value={value}
      >
        {depts.map((dept) => (
          <option key={dept} value={dept}>
            {dept}
          </option>
        ))}
      </select>
    </span>
  );
}

/* ═══ 卡片 1：生产脉搏（erp_production） ═══ */

function MonthMiniRing({
  onClick,
  pace,
  progress,
  redYellowRatio,
}: {
  onClick?: () => void;
  pace: number | null;
  progress: number | null;
  redYellowRatio: number;
}) {
  const R = 30;
  const C = 2 * Math.PI * R;
  const clampedProg = progress !== null && Number.isFinite(progress) ? Math.max(0, Math.min(1, progress)) : 0;
  const tone = getPaceTone(progress, pace, redYellowRatio);
  const strokeColor = paceColorLight(tone);
  const paceAngle = pace !== null ? Math.max(0, Math.min(1, pace)) * 2 * Math.PI - Math.PI / 2 : null;
  const cos = paceAngle !== null ? Math.cos(paceAngle) : 0;
  const sin = paceAngle !== null ? Math.sin(paceAngle) : 0;
  const tip = pace !== null
    ? `月任务进度 ${fmtPct(progress)} · 序时 ${fmtPct(pace)}（点击打开大屏）`
    : `月任务进度 ${fmtPct(progress)}（点击打开大屏）`;

  return (
    <button
      aria-label={tip}
      className={styles.ring}
      onClick={onClick}
      title={tip}
      type="button"
    >
      <svg viewBox="0 0 74 74">
        <circle cx="37" cy="37" fill="none" r={R} stroke="var(--paper-3)" strokeWidth="7" />
        {clampedProg > 0 ? (
          <circle
            cx="37"
            cy="37"
            fill="none"
            r={R}
            stroke={strokeColor}
            strokeDasharray={`${(C * clampedProg).toFixed(1)} ${C.toFixed(1)}`}
            strokeLinecap="round"
            strokeWidth="7"
            transform="rotate(-90 37 37)"
          />
        ) : null}
        {paceAngle !== null ? (
          <line
            stroke="var(--text)"
            strokeLinecap="round"
            strokeWidth="2"
            x1={(37 + (R - 6) * cos).toFixed(1)}
            x2={(37 + (R + 6) * cos).toFixed(1)}
            y1={(37 + (R - 6) * sin).toFixed(1)}
            y2={(37 + (R + 6) * sin).toFixed(1)}
          />
        ) : null}
      </svg>
      <span className={styles.ringCenter}>
        <b>{fmtPct(progress)}</b>
        <span>月进度</span>
      </span>
    </button>
  );
}

function PaceBarCard({
  name,
  pace,
  progress,
  redYellowRatio,
  subText,
}: {
  name: string;
  pace: number | null;
  progress: number | null;
  redYellowRatio: number;
  subText: string;
}) {
  const tone = getPaceTone(progress, pace, redYellowRatio);
  const barWidth = progress !== null && Number.isFinite(progress) ? Math.max(0, Math.min(100, progress * 100)) : 0;
  const barClass = tone === 'ok'
    ? styles.pmBarOk
    : tone === 'lag'
      ? styles.pmBarLag
      : tone === 'lag2'
        ? styles.pmBarLag2
        : styles.pmBarMuted;
  const txtClass = tone === 'ok' ? styles.txtOk : tone === 'lag' ? styles.txtLag : styles.txtLag2;
  const gapPts = progress !== null && pace !== null ? (progress - pace) * 100 : null;

  return (
    <div className={styles.pm}>
      <div className={styles.pmHead}>
        <span>{name}</span>
        <b>{fmtPct(progress)}</b>
      </div>
      <div className={styles.pmTrack}>
        <i className={`${styles.pmBar} ${barClass ?? ''}`} style={{ width: `${barWidth.toFixed(1)}%` }} />
        {pace !== null ? (
          <u
            className={styles.pmTick}
            style={{ left: `${Math.max(0, Math.min(100, pace * 100)).toFixed(1)}%` }}
            title={`序时进度 ${fmtPct(pace)}`}
          />
        ) : null}
      </div>
      <small className={styles.pmSub}>
        {gapPts !== null ? (
          <>
            <b className={txtClass}>
              {gapPts >= 0 ? '超序时进度' : '落后序时'} {Math.abs(gapPts).toFixed(1)}
            </b>
            {' · '}
          </>
        ) : null}
        {subText}
      </small>
    </div>
  );
}

export function ErpProductionCard({
  erpDept,
  onAsk,
  onChangeErpDept,
  onOpenErpModal,
  size,
}: CardProps) {
  const deptsQuery = useDeskErpDepts();
  const effectiveDept = erpDept ?? deptsQuery.data?.default_dept ?? undefined;
  const dashboardQuery = useDeskErpDashboard(effectiveDept);

  const dashboard = dashboardQuery.data;
  const activeDept = dashboard?.dept || effectiveDept || '';
  const deptOptions = useMemo(
    () => resolveDeptOptions(deptsQuery.data?.items, dashboard?.available_depts, activeDept),
    [deptsQuery.data?.items, dashboard?.available_depts, activeDept],
  );
  const subLabel = dashboard?.status === 'ok' && dashboard.period?.effective_month_label
    ? dashboard.period.effective_month_label
    : undefined;
  const askQuestion = activeDept
    ? `${activeDept}本月预估人均离超争还差多少？月、周任务进度相对序时是领先还是落后？`
    : '当前分公司本月预估人均和月/周产值任务进度怎么样？';

  return (
    <DeskCard
      ask={askQuestion}
      deskContext={{ card_id: 'erp_production', dept: activeDept || undefined }}
      foot={dashboard?.status === 'ok' ? (
        <div className={styles.footRow}>
          <button
            className={styles.footLink}
            onClick={() => onOpenErpModal?.()}
            type="button"
          >
            打开生产挂图大屏
            <Icon name="right" size={14} />
          </button>
          <span className={styles.footMeta}>
            {dashboard.period?.latest_work_date ? `截至 ${shortDate(dashboard.period.latest_work_date)}` : ''}
          </span>
        </div>
      ) : undefined}
      headExtra={(
        <DeptSelect
          depts={deptOptions}
          onChange={onChangeErpDept}
          value={activeDept}
        />
      )}
      mono={['产', '#121a2b']}
      onAsk={onAsk}
      size={size}
      sub={subLabel}
      title="生产脉搏"
    >
      <QueryBody
        query={dashboardQuery}
        render={(data) => {
          if (data.status !== 'ok') {
            return renderNonOkStatus(data.status, data.message, () => {
              void dashboardQuery.refetch();
            });
          }
          const tp = data.task_progress;
          const period = data.period;
          if (!tp || !period) {
            return <CardState icon="alert" text="暂无本月产值进度数据" />;
          }

          const mom = fmtDelta(tp.est_month_mom_rate);
          const wow = fmtDelta(tp.week_daily_wow_rate);
          const elapsedPlanned = period.month_elapsed_planned_workdays ?? null;
          const monthPace = elapsedPlanned !== null
            && period.month_planned_workdays !== null && period.month_planned_workdays > 0
            ? Math.max(0, Math.min(1, elapsedPlanned / period.month_planned_workdays))
            : null;
          const tier = tierIndexOf(tp.est_month_per_capita, tp.target_ensure, tp.target_strive, tp.target_stretch);
          const tierColors = getDeptTierColors(tier);
          const ladderPos = tierPosition(tp.est_month_per_capita, tp.target_ensure, tp.target_strive, tp.target_stretch);
          const gap = nextGapCallout(tp.est_month_per_capita, tp.target_ensure, tp.target_strive, tp.target_stretch);
          const bubbleShift = ladderPos !== null ? (ladderPos > 84 ? 86 : ladderPos < 16 ? 14 : 50) : 50;
          const dailyAsc = sortDailyChronological(data.daily_progress);
          const BAR_MAX = 42;

          return (
            <div>
              <div className={styles.ctx}>
                <b>{data.dept}</b>
                {period.effective_month_label ? <i>{period.effective_month_label}有效月</i> : null}
                <span>
                  {period.month_start_date && period.month_end_date
                    ? `${shortDate(period.month_start_date)} ~ ${shortDate(period.month_end_date)}`
                    : ''}
                  {period.month_planned_workdays !== null
                    ? ` · 已出工 ${period.month_worked_days}/${period.month_planned_workdays} 天`
                    : ` · 已出工 ${period.month_worked_days} 天`}
                  {period.latest_work_date ? ` · 截至 ${shortDate(period.latest_work_date)}` : ''}
                </span>
              </div>

              <div className={styles.hero}>
                <div>
                  <span className={styles.heroK}>本月预估人均</span>
                  <div className={styles.heroBig}>
                    <b className={styles.numFont}>{fmtNum(tp.est_month_per_capita)}</b>
                    <i>元/人</i>
                  </div>
                  <div
                    className={`${styles.delta} ${mom.cls === 'up' ? styles.deltaUp ?? '' : mom.cls === 'dn' ? styles.deltaDn ?? '' : ''}`}
                  >
                    <span>较上月 {mom.txt}</span>
                    <small>上月全月（已过账）人均 {fmtNum(tp.prev_month_per_capita)}</small>
                  </div>
                </div>
                <MonthMiniRing
                  onClick={() => onOpenErpModal?.()}
                  pace={monthPace}
                  progress={tp.month_progress_rate}
                  redYellowRatio={period.red_yellow_ratio}
                />
              </div>

              {ladderPos !== null && tp.target_ensure !== null && tp.target_strive !== null && tp.target_stretch !== null ? (
                <div className={styles.lad}>
                  <div className={styles.ladHead}>
                    <span>三档目标阶梯 · 本月预估人均</span>
                    <b style={{ color: tierColors.light }}>{tierColors.status}</b>
                  </div>
                  <div className={styles.ladTrk} style={{ color: tierColors.light }}>
                    <i className={`${styles.ladZone} ${styles.ladZ0}`} />
                    <i className={`${styles.ladZone} ${styles.ladZ1}`} />
                    <i className={`${styles.ladZone} ${styles.ladZ2}`} />
                    <i className={`${styles.ladZone} ${styles.ladZ3}`} />
                    <span className={styles.ladFill} style={{ width: `${ladderPos.toFixed(1)}%` }} />
                    <b
                      className={styles.ladPin}
                      style={{ left: `${ladderPos.toFixed(1)}%` }}
                      title={gap ? `${fmtNum(tp.est_month_per_capita)} 元/人 · ${gap.txt} ${fmtNum(gap.gap)} 元` : undefined}
                    >
                      <em style={{ transform: `translateX(-${bubbleShift}%)` }}>{fmtNum(tp.est_month_per_capita)}</em>
                    </b>
                  </div>
                  <div className={styles.ladLab}>
                    <span style={{ left: '25%' }}><b>确保</b>{fmtNum(tp.target_ensure)}</span>
                    <span style={{ left: '50%' }}><b>争取</b>{fmtNum(tp.target_strive)}</span>
                    <span style={{ left: '75%' }}><b>超争</b>{fmtNum(tp.target_stretch)}</span>
                  </div>
                  {gap ? (
                    <p className={styles.ladTx}>
                      {gap.txt} <b style={{ color: tierColors.light }}>{fmtNum(gap.gap)}</b> 元/人
                      {period.month_planned_workdays !== null
                        ? ` · 按已出工 ${period.month_worked_days} / ${period.month_planned_workdays} 天外推`
                        : ''}
                    </p>
                  ) : null}
                </div>
              ) : null}

              <div className={styles.paceGrid}>
                <PaceBarCard
                  name="月任务"
                  pace={monthPace}
                  progress={tp.month_progress_rate}
                  redYellowRatio={period.red_yellow_ratio}
                  subText={`争取 ${fmtWan(tp.month_strive_task_total)} 万`}
                />
                <PaceBarCard
                  name="周任务"
                  pace={null}
                  progress={tp.weekly_progress_rate}
                  redYellowRatio={period.red_yellow_ratio}
                  subText={`周任务 ${fmtWan(tp.week_task)} 万 · 出工 ${period.week_worked_days} 天`}
                />
              </div>

              <div className={styles.trio}>
                <div className={styles.tr}>
                  <span>本周日人均</span>
                  <b className={styles.numFont}>{fmtNum(tp.week_daily_per_capita, 1)}<i>元</i></b>
                  <em className={wow.cls === 'up' ? styles.deltaUp : wow.cls === 'dn' ? styles.deltaDn : undefined}>
                    较上周 {wow.txt}
                  </em>
                </div>
                <div className={styles.tr}>
                  <span>{shortDate(tp.latest_work_date)} 日产值</span>
                  <b className={styles.numFont}>{fmtWan(tp.latest_day_output)}<i>万</i></b>
                  <em>已过账</em>
                </div>
                <div className={styles.tr}>
                  <span>最近出工日人均</span>
                  <b className={styles.numFont}>{fmtNum(tp.latest_day_per_capita)}<i>元</i></b>
                  <em>出工 {fmtCompactNum(tp.latest_day_headcount)} 人</em>
                </div>
              </div>

              {dailyAsc.length > 0 ? (
                <div>
                  <div className={styles.sec}>
                    近 7 日 · 争取率
                    <span>虚线＝争取线 · ½＝半天班 0.5 · 点柱进大屏</span>
                  </div>
                  <div className={styles.wk}>
                    <span className={styles.wkLine} style={{ bottom: `${(BAR_MAX / 1.3).toFixed(1)}px` }} />
                    {dailyAsc.map((row) => {
                      const vis = getDailyVisual(row, period.current_date);
                      const rate = row.strive_rate;
                      const heightPx = vis.isRest
                        ? 16
                        : vis.isZero
                          ? 3
                          : rate !== null && Number.isFinite(rate)
                            ? Math.max(4, (Math.min(1.3, Math.max(0, rate)) / 1.3) * BAR_MAX)
                            : 4;
                      const rateText = vis.isRest
                        ? '休'
                        : vis.isZero
                          ? '0'
                          : vis.isFuture
                            ? '待'
                            : rate !== null && Number.isFinite(rate)
                              ? `${Math.round(rate * 100)}%`
                              : '—';
                      const half = row.planned_weight > 0 && row.planned_weight < 1;
                      const tip = vis.isRest
                        ? `${row.date_label} · 计划休息日（未出工）`
                        : `${row.date_label}${half ? '（半天班 0.5）' : ''} · ${fmtWan(row.actual_output)} 万 · 争取率 ${fmtPct(rate)} · ${vis.label}`;

                      return (
                        <button
                          className={`${styles.wd} ${vis.cardClass ?? ''}`}
                          key={row.work_date}
                          onClick={() => onOpenErpModal?.({ day: row.work_date })}
                          title={tip}
                          type="button"
                        >
                          <span className={styles.wdRate}>{rateText}</span>
                          <i className={styles.wdBar} style={{ height: `${heightPx.toFixed(1)}px` }} />
                        </button>
                      );
                    })}
                  </div>
                  <div className={styles.wx}>
                    {dailyAsc.map((row) => {
                      const half = row.planned_weight > 0 && row.planned_weight < 1;
                      const isToday = period.current_date === row.work_date;
                      return (
                        <span className={isToday ? styles.wxNow : undefined} key={row.work_date}>
                          <b>
                            {weekdayChar(row)}
                            {half ? <sup className={styles.halfSup}>½</sup> : null}
                          </b>
                          {shortDate(row.work_date)}
                        </span>
                      );
                    })}
                  </div>
                </div>
              ) : null}

              {tp.daily_notice ? (
                <p className={styles.note}>
                  <Icon className={styles.noteIcon} name="alert" size={14} />
                  <span>{tp.daily_notice}</span>
                </p>
              ) : null}
            </div>
          );
        }}
      />
    </DeskCard>
  );
}

/* ═══ 卡片 2：值守与产线（erp_lines） ═══ */

function LeaderFigureCard({
  currentDate,
  leader,
  onClick,
  roleLabel,
}: {
  currentDate: string | null;
  leader: ErpLeaderItem | null;
  onClick?: () => void;
  roleLabel: string;
}) {
  const isFallback = Boolean(leader?.source_date && currentDate && leader.source_date !== currentDate);
  const badgeText = !leader
    ? '暂未录入'
    : isFallback
      ? `回落 ${shortDate(leader.source_date)}`
      : `今日 ${shortDate(leader.source_date ?? currentDate)}`;
  const badgeClass = !leader
    ? `${styles.phBadge} ${styles.phBadgeMuted ?? ''}`
    : isFallback
      ? `${styles.phBadge} ${styles.phBadgeFb ?? ''}`
      : styles.phBadge;

  return (
    <button
      className={styles.ph}
      onClick={onClick}
      title={leader ? `${roleLabel} ${leader.name}（${badgeText}，点击打开大屏）` : `${roleLabel}暂未录入`}
      type="button"
    >
      <span className={styles.phImg}>
        <ErpPortrait
          alt={`${roleLabel} ${leader?.name ?? '待录入'}`}
          file={leader?.avatar_file}
          name={leader?.name}
        />
      </span>
      <span className={styles.phCap}>
        <small>{leader?.role || roleLabel}</small>
        <b>{leader?.name || '—'}</b>
        <em className={badgeClass}>{badgeText}</em>
      </span>
    </button>
  );
}

function StaffStripCard({ staff }: { staff: ErpStaffCountsData | null }) {
  if (!isStaffValid(staff)) {
    return (
      <div className={styles.staff}>
        <div className={styles.staffHead}>该单位暂无员工分布数据</div>
      </div>
    );
  }
  const registered = staff.registered ?? 0;
  const working = staff.working ?? 0;
  const segments: Array<{ label: string; value: number; color: string }> = [
    { label: '开工', value: staff.working ?? 0, color: '#1a7f45' },
    { label: '值班', value: staff.on_duty ?? 0, color: '#2450c8' },
    { label: '辅岗', value: staff.auxiliary ?? 0, color: '#7b4fb0' },
    { label: '外出', value: staff.outside ?? 0, color: '#c98a0a' },
    { label: '住院', value: staff.hospitalized ?? 0, color: '#c93a26' },
  ];
  const barSegments = segments.filter((s) => s.value > 0);
  const workRate = registered > 0 ? working / registered : null;

  return (
    <div className={styles.staff}>
      <div className={styles.staffHead}>
        <span>在册</span>
        <b>{fmtNum(staff.registered)}</b>
        <span>开工</span>
        <b>{fmtNum(staff.working)}</b>
        {workRate !== null ? <em>开工率 {fmtPct(workRate)}</em> : null}
      </div>
      {barSegments.length > 0 ? (
        <div className={styles.staffBar}>
          {barSegments.map((seg) => (
            <i
              key={seg.label}
              style={{ flex: `${seg.value} 1 0`, background: seg.color }}
              title={`${seg.label} ${seg.value} 人${registered > 0 ? `（占在册 ${fmtPct(seg.value / registered)}）` : ''}`}
            />
          ))}
        </div>
      ) : null}
      <div className={styles.staffLegend}>
        {segments.slice(1).map((seg) => (
          <span key={seg.label}>
            <i style={{ background: seg.color }} />
            {seg.label} <b>{seg.value}</b>
          </span>
        ))}
        <span className={styles.staffNew}>
          新员工 <b>{fmtNum(staff.new_staff)}</b>
        </span>
      </div>
    </div>
  );
}

export function ErpLinesCard({
  erpDept,
  onAsk,
  onOpenErpModal,
  size,
}: CardProps) {
  const deptsQuery = useDeskErpDepts();
  const effectiveDept = erpDept ?? deptsQuery.data?.default_dept ?? undefined;
  const dashboardQuery = useDeskErpDashboard(effectiveDept);
  const [tab, setTab] = useState<'line' | 'stage'>('line');

  const dashboard = dashboardQuery.data;
  const activeDept = dashboard?.dept || effectiveDept || '';
  const lineCount = dashboard?.status === 'ok' ? dashboard.lines.length : null;
  const subLabel = lineCount !== null ? `${activeDept} · ${lineCount} 条产线` : undefined;
  const askQuestion = activeDept
    ? `${activeDept}今天谁值班？哪条产线离目标最远，负责人是谁？挂牌对策近 7 天有跟进吗？`
    : '当前分公司今天谁值班？各产线达标情况和挂牌目标进展如何？';

  return (
    <DeskCard
      ask={askQuestion}
      deskContext={{ card_id: 'erp_lines', dept: activeDept || undefined }}
      foot={dashboard?.status === 'ok' ? (
        <div className={styles.footRow}>
          <button
            className={styles.footLink}
            onClick={() => onOpenErpModal?.()}
            type="button"
          >
            打开生产挂图大屏
            <Icon name="right" size={14} />
          </button>
          <span className={styles.footMeta}>
            {tab === 'line' ? '点击产线进大屏' : '近 30 天立项'}
          </span>
        </div>
      ) : undefined}
      headExtra={(
        <span className={styles.seg} role="tablist">
          <button
            aria-selected={tab === 'line'}
            className={`${styles.segBtn} ${tab === 'line' ? styles.segBtnOn ?? '' : ''}`}
            onClick={() => setTab('line')}
            role="tab"
            type="button"
          >
            产线
          </button>
          <button
            aria-selected={tab === 'stage'}
            className={`${styles.segBtn} ${tab === 'stage' ? styles.segBtnOn ?? '' : ''}`}
            onClick={() => setTab('stage')}
            role="tab"
            type="button"
          >
            挂牌
          </button>
        </span>
      )}
      mono={['产', '#121a2b']}
      onAsk={onAsk}
      size={size}
      sub={subLabel}
      title="值守与产线"
    >
      <QueryBody
        query={dashboardQuery}
        render={(data) => {
          if (data.status !== 'ok') {
            return renderNonOkStatus(data.status, data.message, () => {
              void dashboardQuery.refetch();
            });
          }
          const currentDate = data.period?.current_date ?? null;
          const sortedLines = sortLinesByPerCapita(data.lines);
          const customerTiles = splitCustomerInitials(data.active_customer_initials);
          const stageCountLabel = data.stage_targets.length >= 10
            ? '最近 10 项'
            : `${data.stage_targets.length} 项`;

          return (
            <div>
              <div className={styles.duo}>
                <LeaderFigureCard
                  currentDate={currentDate}
                  leader={data.duty_leader}
                  onClick={() => onOpenErpModal?.()}
                  roleLabel="值班领导"
                />
                <LeaderFigureCard
                  currentDate={currentDate}
                  leader={data.labor_deputy}
                  onClick={() => onOpenErpModal?.()}
                  roleLabel="分管劳务"
                />
              </div>

              <StaffStripCard staff={data.staff_counts} />

              {tab === 'line' ? (
                <div>
                  <div className={styles.sec}>
                    产线挂图 · {sortedLines.length} 条
                    <span>条带＝三档归一进度 · 点击进大屏</span>
                  </div>
                  {sortedLines.length === 0 ? (
                    <p className={styles.emptyHint}>该分公司暂无产线挂图数据</p>
                  ) : (
                    <div className={styles.lines}>
                      {sortedLines.map((line) => {
                        const meta = getLineTierMeta(line);
                        const pos = tierPosition(
                          line.est_month_per_capita,
                          line.target_ensure,
                          line.target_strive,
                          line.target_stretch,
                        );
                        const refTarget = lineTargetReference(line);
                        const prods = line.products.filter((p) => p.output_amount > 0);
                        return (
                          <button
                            className={styles.ln}
                            key={line.line_name}
                            onClick={() => onOpenErpModal?.({ line: line.line_name })}
                            style={{ '--tc': meta.light } as CSSProperties}
                            title={`${line.line_name} · ${meta.label} · 预估月人均 ${fmtNum(line.est_month_per_capita)} 元（点击进大屏）`}
                            type="button"
                          >
                            <ErpPortrait
                              alt={line.owner_name ?? line.line_name}
                              className={styles.lnAv}
                              file={line.owner_avatar_file}
                              name={line.owner_name ?? line.line_name}
                            />
                            <span className={styles.lnMain}>
                              <span className={styles.lnTop}>
                                <b>{line.line_name}</b>
                                <small>
                                  {line.avg_headcount !== null ? `${fmtCompactNum(line.avg_headcount)} 人` : '人数待补'}
                                  {line.owner_name ? ` · ${line.owner_name}` : ''}
                                </small>
                                <span className={`${styles.tp} ${meta.cardPillClass ?? ''}`}>{meta.label}</span>
                              </span>
                              <span className={styles.lnBar}>
                                <span /><span /><span /><span />
                                {pos !== null ? <i style={{ width: `${pos.toFixed(1)}%` }} /> : null}
                              </span>
                              <span className={styles.lnSub}>
                                <span>
                                  <b>{fmtNum(line.est_month_per_capita)}</b>
                                  {refTarget.val !== null ? ` / ${fmtNum(refTarget.val)} ${refTarget.label}` : ''}
                                </span>
                                {line.target_source === 'dept' ? (
                                  <em className={styles.srcTag}>沿用分公司目标</em>
                                ) : null}
                                {prods.length > 0 ? (
                                  <span className={styles.mix} title="产品构成占比">
                                    {prods.map((pr, idx) => (
                                      <i
                                        key={`${pr.customer_short}-${pr.product_short}-${idx}`}
                                        style={{
                                          flex: `${pr.output_amount} 1 0`,
                                          background: PRODUCT_COLORS[idx % PRODUCT_COLORS.length],
                                        }}
                                      />
                                    ))}
                                  </span>
                                ) : null}
                              </span>
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              ) : (
                <div>
                  <div className={styles.sec}>
                    挂牌作战 · {stageCountLabel}
                    <span>近 30 天立项 · 措施展示近 7 天</span>
                  </div>
                  <div className={styles.cust}>
                    <small>近 7 日活跃客户</small>
                    {customerTiles.length > 0 ? (
                      customerTiles.map((c, idx) => (
                        <span className={styles.ci} key={`${c}-${idx}`}>{c}</span>
                      ))
                    ) : (
                      <span>暂无记录</span>
                    )}
                  </div>
                  {data.stage_targets.length === 0 ? (
                    <p className={styles.emptyHint}>暂无挂牌阶段目标</p>
                  ) : (
                    data.stage_targets.map((st, idx) => {
                      const hasMeasures = st.recent_measures.length > 0;
                      return (
                        <div className={styles.stg} key={st.id}>
                          <div className={styles.stgHead}>
                            <span className={styles.stgNo}>{idx < 9 ? `0${idx + 1}` : `${idx + 1}`}</span>
                            <b>{st.stage_goal || '（未填写阶段目标）'}</b>
                            <em className={`${styles.stgStatus} ${hasMeasures ? '' : styles.stgStatusStale ?? ''}`}>
                              {hasMeasures ? '近 7 天有跟进' : '近 7 天无更新'}
                            </em>
                          </div>
                          {st.problem_desc ? <p><i>问题</i>{st.problem_desc}</p> : null}
                          {st.improvement_plan ? <p><i>对策</i>{st.improvement_plan}</p> : null}
                          <div className={`${styles.stgFb} ${hasMeasures ? '' : styles.stgFbNone ?? ''}`}>
                            {hasMeasures ? (
                              st.recent_measures.map((m) => (
                                <div key={m.measure_id}>
                                  <span>{shortDate(m.submitted_at)}</span>
                                  {m.content}
                                </div>
                              ))
                            ) : (
                              '近 7 天暂无跟进措施记录'
                            )}
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>
              )}
            </div>
          );
        }}
      />
    </DeskCard>
  );
}

/* ═══ 全屏深色生产挂图作战大屏 Modal（body Portal） ═══ */

function CockpitSparkline({ values }: { values: readonly number[] }) {
  if (values.length === 0) return null;
  const w = 84;
  const h = 30;
  const max = Math.max(...values, 1);
  const n = values.length;
  const pts = values.map((v, i) => {
    const x = n > 1 ? (i / (n - 1)) * (w - 4) + 2 : w / 2;
    const y = h - 3 - (Math.max(0, v) / max) * (h - 6);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const lastPt = pts[pts.length - 1]?.split(',') ?? ['42', '15'];
  return (
    <svg aria-hidden="true" className={styles.ktSpark} viewBox={`0 0 ${w} ${h}`}>
      <polyline
        fill="none"
        points={pts.join(' ')}
        stroke="#7fa2ff"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="1.6"
      />
      <circle cx={lastPt[0]} cy={lastPt[1]} fill="#7fa2ff" r="2.4" />
    </svg>
  );
}

function CockpitRing({
  centerSub,
  pace,
  progress,
  redYellowRatio,
  rows,
  title,
}: {
  centerSub: string;
  pace: number | null;
  progress: number | null;
  redYellowRatio: number;
  rows: ReadonlyArray<{ k: string; v: string; cls?: 'ok' | 'lag' | 'lag2' }>;
  title: string;
}) {
  const R = 52;
  const C = 2 * Math.PI * R;
  const clamped = progress !== null && Number.isFinite(progress) ? Math.max(0, Math.min(1, progress)) : 0;
  const tone = getPaceTone(progress, pace, redYellowRatio);
  const color = paceColorDark(tone);
  const paceAngle = pace !== null ? Math.max(0, Math.min(1, pace)) * 2 * Math.PI - Math.PI / 2 : null;
  const cos = paceAngle !== null ? Math.cos(paceAngle) : 0;
  const sin = paceAngle !== null ? Math.sin(paceAngle) : 0;

  return (
    <div className={styles.sring}>
      <div className={styles.sringGauge} style={{ color }}>
        <svg viewBox="0 0 128 128">
          <circle cx="64" cy="64" fill="none" r={R} stroke="rgba(255, 255, 255, 0.08)" strokeWidth="11" />
          {clamped > 0 ? (
            <>
              <circle
                cx="64"
                cy="64"
                fill="none"
                r={R}
                stroke={color}
                strokeDasharray={`${(C * clamped).toFixed(1)} ${C.toFixed(1)}`}
                strokeLinecap="round"
                strokeOpacity="0.24"
                strokeWidth="18"
                transform="rotate(-90 64 64)"
              />
              <circle
                cx="64"
                cy="64"
                fill="none"
                r={R}
                stroke={color}
                strokeDasharray={`${(C * clamped).toFixed(1)} ${C.toFixed(1)}`}
                strokeLinecap="round"
                strokeWidth="11"
                transform="rotate(-90 64 64)"
              />
            </>
          ) : null}
          {paceAngle !== null ? (
            <line
              stroke="#fff"
              strokeLinecap="round"
              strokeWidth="2.5"
              x1={(64 + (R - 10) * cos).toFixed(1)}
              x2={(64 + (R + 10) * cos).toFixed(1)}
              y1={(64 + (R - 10) * sin).toFixed(1)}
              y2={(64 + (R + 10) * sin).toFixed(1)}
            />
          ) : null}
        </svg>
        <div className={styles.sringCenter}>
          <b className={styles.numFont}>{fmtPct(progress)}</b>
          <span>{centerSub}</span>
        </div>
      </div>
      <div className={styles.sringMeta}>
        <h4>{title}</h4>
        {rows.map((row) => (
          <div className={styles.kv} key={row.k}>
            <span>{row.k}</span>
            <b className={row.cls === 'ok' ? styles.kvOk : row.cls === 'lag' ? styles.kvLag : row.cls === 'lag2' ? styles.kvLag2 : undefined}>
              {row.v}
            </b>
          </div>
        ))}
      </div>
    </div>
  );
}

function CockpitStaffPanel({ staff }: { staff: ErpStaffCountsData | null }) {
  if (!isStaffValid(staff)) {
    return (
      <section className={styles.pn}>
        <div className={styles.pnHead}>
          <h3>员工分布</h3>
        </div>
        <p className={styles.sempty}>该单位暂无员工分布数据</p>
      </section>
    );
  }
  const items: Array<{ label: string; value: number; color: string }> = [
    { label: '开工', value: staff.working ?? 0, color: '#3ecf8e' },
    { label: '值班', value: staff.on_duty ?? 0, color: '#7fa2ff' },
    { label: '辅岗', value: staff.auxiliary ?? 0, color: '#b48cf0' },
    { label: '外出', value: staff.outside ?? 0, color: '#f5b14c' },
    { label: '住院', value: staff.hospitalized ?? 0, color: '#ff7a66' },
  ];
  const totalParts = items.reduce((sum, x) => sum + x.value, 0);
  const registered = staff.registered ?? 0;
  const R = 40;
  const C = 2 * Math.PI * R;
  let acc = 0;

  return (
    <section className={styles.pn}>
      <div className={styles.pnHead}>
        <h3>员工分布</h3>
        <span className={styles.pnMeta}>
          {registered > 0 ? `开工率 ${fmtPct((staff.working ?? 0) / registered)}` : (staff.snapshot_date ? `快照 ${shortDate(staff.snapshot_date)}` : '')}
        </span>
      </div>
      <div className={styles.sstaff}>
        <div className={styles.donut}>
          <svg viewBox="0 0 104 104">
            <circle cx="52" cy="52" fill="none" r={R} stroke="rgba(255, 255, 255, 0.06)" strokeWidth="12" />
            {totalParts > 0 ? items.map((seg) => {
              if (seg.value <= 0) return null;
              const len = Math.max(0.6, (C * seg.value) / totalParts - 1.6);
              const offset = -acc;
              acc += (C * seg.value) / totalParts;
              return (
                <circle
                  cx="52"
                  cy="52"
                  fill="none"
                  key={seg.label}
                  r={R}
                  stroke={seg.color}
                  strokeDasharray={`${len.toFixed(1)} ${C.toFixed(1)}`}
                  strokeDashoffset={offset.toFixed(1)}
                  strokeWidth="12"
                  transform="rotate(-90 52 52)"
                >
                  <title>{`${seg.label} ${seg.value} 人`}</title>
                </circle>
              );
            }) : null}
          </svg>
          <div className={styles.donutCenter}>
            <b>{fmtNum(staff.registered)}</b>
            <span>在册</span>
          </div>
        </div>
        <div className={styles.slist}>
          {items.map((seg) => (
            <div className={styles.slistRow} key={seg.label}>
              <i style={{ background: seg.color }} />
              <span>{seg.label}</span>
              <b>{seg.value}</b>
            </div>
          ))}
        </div>
      </div>
      <div className={styles.snew}>
        <span>其中新员工</span>
        <b>{fmtNum(staff.new_staff)} 人</b>
      </div>
    </section>
  );
}

function CockpitProductDonut({ products, total }: { products: readonly ErpLineProductItem[]; total: number }) {
  const R = 36;
  const C = 2 * Math.PI * R;
  const gap = products.length > 1 ? 2 : 0;
  let acc = 0;
  return (
    <div className={styles.pdonut}>
      <svg viewBox="0 0 96 96">
        <circle cx="48" cy="48" fill="none" r={R} stroke="rgba(255, 255, 255, 0.06)" strokeWidth="12" />
        {total > 0 ? products.map((p, idx) => {
          if (p.output_amount <= 0) return null;
          const len = Math.max(0.5, (C * p.output_amount) / total - gap);
          const offset = -acc;
          acc += (C * p.output_amount) / total;
          return (
            <circle
              cx="48"
              cy="48"
              fill="none"
              key={`${p.customer_short}-${p.product_short}-${idx}`}
              r={R}
              stroke={PRODUCT_COLORS[idx % PRODUCT_COLORS.length]}
              strokeDasharray={`${len.toFixed(1)} ${C.toFixed(1)}`}
              strokeDashoffset={offset.toFixed(1)}
              strokeWidth="12"
              transform="rotate(-90 48 48)"
            >
              <title>{`客户「${p.customer_short}」· ${p.product_short}：${fmtWan(p.output_amount)} 万`}</title>
            </circle>
          );
        }) : null}
      </svg>
      <div className={styles.donutCenter}>
        <b>{fmtWan(total)}</b>
        <span>万元</span>
      </div>
    </div>
  );
}

function CockpitBody({
  autoRotate,
  dashboard,
  daysRef,
  onSelectDay,
  onSelectLine,
  onToggleAuto,
  selectedDay,
  selectedLineName,
}: {
  autoRotate: boolean;
  dashboard: ErpDashboardResult;
  daysRef: RefObject<HTMLElement>;
  onSelectDay: (workDate: string) => void;
  onSelectLine: (lineName: string) => void;
  onToggleAuto: () => void;
  selectedDay: string | null;
  selectedLineName: string | null;
}) {
  const tp: ErpTaskProgressData | null = dashboard.task_progress;
  const period: ErpPeriodData | null = dashboard.period;
  const currentDate = period?.current_date ?? null;
  const sortedLines = useMemo(() => sortLinesByPerCapita(dashboard.lines), [dashboard.lines]);
  const dailyAsc = useMemo(() => sortDailyChronological(dashboard.daily_progress), [dashboard.daily_progress]);
  const customerTiles = useMemo(
    () => splitCustomerInitials(dashboard.active_customer_initials),
    [dashboard.active_customer_initials],
  );

  const focusedLine = useMemo(
    () => sortedLines.find((l) => l.line_name === selectedLineName) ?? sortedLines[0] ?? null,
    [sortedLines, selectedLineName],
  );
  const focusedDay = useMemo(
    () => dailyAsc.find((d) => d.work_date === selectedDay)
      ?? dailyAsc.find((d) => d.work_date === period?.latest_work_date)
      ?? dailyAsc[dailyAsc.length - 1]
      ?? null,
    [dailyAsc, selectedDay, period?.latest_work_date],
  );

  const elapsedPlanned = period?.month_elapsed_planned_workdays ?? null;
  const monthPace = elapsedPlanned !== null && period !== null
    && period.month_planned_workdays !== null && period.month_planned_workdays > 0
    ? Math.max(0, Math.min(1, elapsedPlanned / period.month_planned_workdays))
    : null;
  const redYellow = period?.red_yellow_ratio ?? 0.85;

  const mom = fmtDelta(tp?.est_month_mom_rate);
  const wow = fmtDelta(tp?.week_daily_wow_rate);
  const sparkValues = dailyAsc
    .filter((d) => d.is_planned_workday && d.status !== 'in_progress')
    .map((d) => d.actual_output);

  // 三档阶梯 + 产线防碰撞泳道
  const deptTier = tierIndexOf(tp?.est_month_per_capita, tp?.target_ensure, tp?.target_strive, tp?.target_stretch);
  const deptTierColor = getDeptTierColors(deptTier);
  const deptPos = tierPosition(tp?.est_month_per_capita, tp?.target_ensure, tp?.target_strive, tp?.target_stretch);
  const deptGap = nextGapCallout(
    tp?.est_month_per_capita ?? null,
    tp?.target_ensure ?? null,
    tp?.target_strive ?? null,
    tp?.target_stretch ?? null,
  );

  const ladderLanes = useMemo(() => {
    const counts = { stretch: 0, strive: 0, ensure: 0, below: 0, pending: 0 };
    const plotted: Array<{ line: ErpLineProgressItem; pos: number; meta: TierMeta; lane: number }> = [];
    for (const line of sortedLines) {
      if (line.achieved_tier === 'stretch') counts.stretch += 1;
      else if (line.achieved_tier === 'strive') counts.strive += 1;
      else if (line.achieved_tier === 'ensure') counts.ensure += 1;
      else if (line.est_month_per_capita === null || line.target_source === 'none') counts.pending += 1;
      else counts.below += 1;

      const pos = tierPosition(
        line.est_month_per_capita,
        line.target_ensure,
        line.target_strive,
        line.target_stretch,
      );
      if (pos !== null) {
        plotted.push({ line, pos, meta: getLineTierMeta(line), lane: 0 });
      }
    }
    plotted.sort((a, b) => a.pos - b.pos);
    const laneEnds: number[] = [];
    for (const item of plotted) {
      let laneIdx = 0;
      while (laneIdx < laneEnds.length && item.pos - (laneEnds[laneIdx] ?? -100) < 17) {
        laneIdx += 1;
      }
      laneEnds[laneIdx] = item.pos;
      item.lane = laneIdx;
    }
    return { plotted, laneCount: laneEnds.length, counts };
  }, [sortedLines]);

  // 近 7 日柱状图归一化高度
  const CHART_H = 150;
  const chartMax = useMemo(() => {
    let mx = 1;
    for (const row of dailyAsc) {
      mx = Math.max(
        mx,
        row.actual_output,
        row.daily_stretch_target ?? 0,
        row.daily_strive_target ?? 0,
        row.daily_min_target ?? 0,
      );
    }
    return mx * 1.1;
  }, [dailyAsc]);

  const mGapPts = tp && tp.month_progress_rate !== null && monthPace !== null
    ? (tp.month_progress_rate - monthPace) * 100
    : null;
  const mTone = getPaceTone(tp?.month_progress_rate ?? null, monthPace, redYellow);

  const renderLeaderPortrait = (leader: ErpLeaderItem | null, roleLabel: string) => {
    const isFb = Boolean(leader?.source_date && currentDate && leader.source_date !== currentDate);
    const caption = !leader
      ? '暂未录入'
      : isFb
        ? `今日未录入 · 回落 ${shortDate(leader.source_date)}`
        : `今日值守 · ${shortDate(leader.source_date ?? currentDate)}`;
    return (
      <figure className={styles.sph}>
        <div className={styles.sphImg}>
          <ErpPortrait
            alt={`${roleLabel} ${leader?.name ?? '暂未录入'}`}
            file={leader?.avatar_file}
            name={leader?.name}
          />
          <span className={styles.sphTag}>{leader?.role || roleLabel}</span>
          <div className={styles.sphCap}>
            <b>{leader?.name || '—'}</b>
            <small className={isFb ? styles.sphCapFb : undefined}>{caption}</small>
          </div>
        </div>
      </figure>
    );
  };

  const focusedProducts = focusedLine?.products ?? [];
  const focusedProductTotal = focusedProducts.reduce((sum, p) => sum + p.output_amount, 0);

  return (
    <div className={styles.sb}>
      {tp?.daily_notice ? (
        <div className={styles.snote}>
          <Icon name="alert" size={16} />
          <span>{tp.daily_notice}</span>
        </div>
      ) : null}

      <div className={styles.sg}>
        {/* 左栏：今日值守 + 员工分布 + 活跃客户 */}
        <div className={styles.col}>
          <section className={styles.pn}>
            <div className={styles.pnHead}>
              <h3>今日值守</h3>
              <span className={styles.pnMeta}>{shortDate(currentDate)}</span>
            </div>
            <div className={styles.sduo}>
              {renderLeaderPortrait(dashboard.duty_leader, '值班领导')}
              {renderLeaderPortrait(dashboard.labor_deputy, '分管劳务')}
            </div>
          </section>

          <CockpitStaffPanel staff={dashboard.staff_counts} />

          <section className={styles.pn}>
            <div className={styles.pnHead}>
              <h3>近 7 日活跃客户</h3>
              <span className={styles.pnMeta}>首字脱敏 · {customerTiles.length} 家</span>
            </div>
            {customerTiles.length > 0 ? (
              <div className={styles.scust}>
                {customerTiles.map((c, idx) => <span key={`${c}-${idx}`}>{c}</span>)}
              </div>
            ) : (
              <p className={styles.sempty}>近 7 日暂无活跃客户记录</p>
            )}
          </section>
        </div>

        {/* 中栏：3 KPI + 月/周发光环 + 三档阶梯 + 近 7 日柱图 */}
        <div className={styles.col}>
          <div className={styles.kpis}>
            <div className={`${styles.kt} ${styles.ktHi}`}>
              <span className={styles.ktLbl}>本月预估人均</span>
              <b className={`${styles.ktVal} ${styles.numFont}`}>
                {fmtNum(tp?.est_month_per_capita)}
                <i>元/人</i>
              </b>
              <em className={`${styles.ktBadge} ${mom.cls === 'up' ? styles.ktBadgeUp ?? '' : mom.cls === 'dn' ? styles.ktBadgeDn ?? '' : ''}`}>
                {mom.ar} {mom.txt} 较上月
              </em>
              <small className={styles.ktSub}>
                上月人均 {fmtNum(tp?.prev_month_per_capita)}
                {period?.month_planned_workdays !== null && period
                  ? ` · 按已出工 ${period.month_worked_days} / ${period.month_planned_workdays} 天外推`
                  : ''}
              </small>
            </div>

            <div className={styles.kt}>
              <span className={styles.ktLbl}>本周日人均</span>
              <b className={`${styles.ktVal} ${styles.numFont}`}>
                {fmtNum(tp?.week_daily_per_capita, 1)}
                <i>元</i>
              </b>
              <em className={`${styles.ktBadge} ${wow.cls === 'up' ? styles.ktBadgeUp ?? '' : wow.cls === 'dn' ? styles.ktBadgeDn ?? '' : ''}`}>
                {wow.ar} {wow.txt} 较上周
              </em>
              <small className={styles.ktSub}>
                上周日人均 {fmtNum(tp?.prev_week_daily_per_capita, 1)}
                {period ? ` · 本周已出工 ${period.week_worked_days} 天` : ''}
              </small>
            </div>

            <div className={styles.kt}>
              <CockpitSparkline values={sparkValues} />
              <span className={styles.ktLbl}>最近出工日产值 · {shortDate(tp?.latest_work_date)}</span>
              <b className={`${styles.ktVal} ${styles.numFont}`}>
                {fmtWan(tp?.latest_day_output)}
                <i>万元</i>
              </b>
              <em className={styles.ktBadge}>当日人均 {fmtNum(tp?.latest_day_per_capita)} 元</em>
              <small className={styles.ktSub}>
                出工 {fmtCompactNum(tp?.latest_day_headcount)} 人 · 已过账口径
              </small>
            </div>
          </div>

          <section className={styles.pn}>
            <div className={styles.pnHead}>
              <h3>任务进度 · 对照序时</h3>
              <span className={styles.pnMeta}>
                {period?.month_planned_workdays !== null && period
                  ? `白色刻度＝序时进度 · 本月 ${period.month_planned_workdays} 个计划工作日`
                  : '月/周任务完成情况'}
              </span>
            </div>
            <div className={styles.sprog}>
              <CockpitRing
                centerSub={monthPace !== null ? `序时 ${fmtPct(monthPace)}` : '月进度'}
                pace={monthPace}
                progress={tp?.month_progress_rate ?? null}
                redYellowRatio={redYellow}
                rows={[
                  { k: `截至 ${shortDate(tp?.latest_work_date)} 月产值（全有效）`, v: `${fmtWan(tp?.month_to_latest_output)} 万` },
                  { k: '实时月产值（含今日）', v: `${fmtWan(tp?.realtime_month_output)} 万` },
                  { k: '争取 / 确保总额', v: `${fmtWan(tp?.month_strive_task_total)} / ${fmtWan(tp?.month_min_task_total)} 万` },
                  { k: '上月全月（已过账）', v: `${fmtWan(tp?.prev_month_output)} 万` },
                  ...(mGapPts !== null
                    ? [{
                      k: '对照序时',
                      v: `${mGapPts >= 0 ? '超序时进度' : '落后序时'} ${Math.abs(mGapPts).toFixed(1)} 个点`,
                      cls: mTone === 'muted' ? undefined : mTone,
                    }]
                    : []),
                ]}
                title="月任务进度"
              />
              <CockpitRing
                centerSub={period ? `本周出工 ${period.week_worked_days} 天` : '周进度'}
                pace={null}
                progress={tp?.weekly_progress_rate ?? null}
                redYellowRatio={redYellow}
                rows={[
                  { k: `截至 ${shortDate(tp?.latest_work_date)} 周产值`, v: `${fmtWan(tp?.week_to_latest_output)} 万` },
                  { k: '本周已完成', v: `${fmtWan(tp?.weekly_actual)} 万` },
                  { k: '实时周产值（含今日）', v: `${fmtWan(tp?.realtime_week_output)} 万` },
                  { k: '本周任务目标', v: `${fmtWan(tp?.week_task)} 万` },
                  { k: '上周产值参考', v: `${fmtWan(tp?.prev_week_output)} 万` },
                ]}
                title="周任务进度"
              />
            </div>
          </section>

          {deptPos !== null && tp && tp.target_ensure !== null && tp.target_strive !== null && tp.target_stretch !== null ? (
            <section className={styles.pn}>
              <div className={styles.pnHead}>
                <h3>三档目标阶梯 · 产线落点</h3>
                <span className={styles.pnMeta}>各产线按自身确保 / 争取 / 超争归一到同一刻度</span>
              </div>
              <div className={styles.slad}>
                <div className={styles.sladTrk} style={{ color: deptTierColor.dark }}>
                  <i className={`${styles.sladZone} ${styles.sladZ0}`} />
                  <i className={`${styles.sladZone} ${styles.sladZ1}`} />
                  <i className={`${styles.sladZone} ${styles.sladZ2}`} />
                  <i className={`${styles.sladZone} ${styles.sladZ3}`} />
                  <span className={styles.sladFill} style={{ width: `${deptPos.toFixed(1)}%` }} />
                  {ladderLanes.plotted.map((it) => (
                    <u
                      className={styles.sladTick}
                      key={`tk-${it.line.line_name}`}
                      style={{ left: `${it.pos.toFixed(1)}%`, background: it.meta.dark }}
                    />
                  ))}
                  <b className={styles.sladPin} style={{ left: `${deptPos.toFixed(1)}%` }}>
                    <em style={{ transform: `translateX(-${deptPos > 86 ? 88 : deptPos < 14 ? 12 : 50}%)` }}>
                      {dashboard.dept}
                      <strong>{fmtNum(tp.est_month_per_capita)}</strong>
                      <small>元/人</small>
                    </em>
                  </b>
                </div>
                <div className={styles.sladLab}>
                  <span style={{ left: '25%' }}><b>确保</b>{fmtNum(tp.target_ensure)}</span>
                  <span style={{ left: '50%' }}><b>争取</b>{fmtNum(tp.target_strive)}</span>
                  <span style={{ left: '75%' }}><b>超争</b>{fmtNum(tp.target_stretch)}</span>
                </div>
                {ladderLanes.laneCount > 0 ? (
                  <div className={styles.sladLanes} style={{ height: `${ladderLanes.laneCount * 34}px` }}>
                    {ladderLanes.plotted.map((it) => {
                      const shift = it.pos > 86 ? 88 : it.pos < 14 ? 12 : 50;
                      const isSelected = focusedLine?.line_name === it.line.line_name;
                      return (
                        <button
                          className={`${styles.sladMk} ${isSelected ? styles.sladMkOn ?? '' : ''}`}
                          key={it.line.line_name}
                          onClick={() => onSelectLine(it.line.line_name)}
                          style={{
                            left: `${it.pos.toFixed(1)}%`,
                            top: `${it.lane * 34}px`,
                            transform: `translateX(-${shift}%)`,
                          }}
                          type="button"
                        >
                          <i style={{ background: it.meta.dark }} />
                          {it.line.line_name}
                          <b>{fmtNum(it.line.est_month_per_capita)}</b>
                        </button>
                      );
                    })}
                  </div>
                ) : null}
              </div>
              <p className={styles.sladTx}>
                分公司预估人均 <b>{fmtNum(tp.est_month_per_capita)}</b> 元 · {deptTierColor.status}
                {deptGap ? (
                  <> · {deptGap.txt} <b>{fmtNum(deptGap.gap)}</b> 元/人</>
                ) : null}
                <span className={styles.sladTxCount}>
                  超争 {ladderLanes.counts.stretch} · 争取 {ladderLanes.counts.strive} · 确保 {ladderLanes.counts.ensure} · 未达 {ladderLanes.counts.below}
                  {ladderLanes.counts.pending > 0 ? ` · 待定 ${ladderLanes.counts.pending}` : ''}
                </span>
              </p>
            </section>
          ) : null}

          <section className={styles.pn} ref={daysRef}>
            <div className={styles.pnHead}>
              <h3>近 7 日生产进度</h3>
              <span className={`${styles.pnMeta} ${styles.slg}`}>
                <i className={styles.slgMn} />确保
                <i className={styles.slgSv} />争取
                <i className={styles.slgSx} />超争 · 点击柱条看明细
              </span>
            </div>
            {dailyAsc.length === 0 ? (
              <p className={styles.sempty}>近 7 日暂无生产日报记录</p>
            ) : (
              <>
                <div className={styles.sch}>
                  {dailyAsc.map((row) => {
                    const vis = getDailyVisual(row, currentDate);
                    const isSelected = focusedDay?.work_date === row.work_date;
                    const half = row.planned_weight > 0 && row.planned_weight < 1;
                    if (vis.isRest) {
                      return (
                        <button
                          className={`${styles.scol} ${isSelected ? styles.scolOn ?? '' : ''}`}
                          key={row.work_date}
                          onClick={() => onSelectDay(row.work_date)}
                          title={`${row.date_label} · 计划休息日（未出工）`}
                          type="button"
                        >
                          <span className={styles.srest}>休</span>
                        </button>
                      );
                    }
                    const barHeight = row.actual_output > 0 ? Math.max(4, (row.actual_output / chartMax) * CHART_H) : 0;
                    const yPx = (v: number | null) => (v !== null && v > 0 ? `${((v / chartMax) * CHART_H).toFixed(1)}px` : null);
                    const mnY = yPx(row.daily_min_target);
                    const svY = yPx(row.daily_strive_target);
                    const sxY = yPx(row.daily_stretch_target);
                    return (
                      <button
                        className={`${styles.scol} ${isSelected ? styles.scolOn ?? '' : ''}`}
                        key={row.work_date}
                        onClick={() => onSelectDay(row.work_date)}
                        style={{ color: vis.darkColor }}
                        title={`${row.date_label} · ${fmtNum(row.actual_output)} 元 · 争取率 ${fmtPct(row.strive_rate)} · ${vis.label}`}
                        type="button"
                      >
                        {mnY ? <u className={`${styles.scolLine} ${styles.scolLineMn}`} style={{ bottom: mnY }} /> : null}
                        {svY ? <u className={`${styles.scolLine} ${styles.scolLineSv}`} style={{ bottom: svY }} /> : null}
                        {sxY ? <u className={`${styles.scolLine} ${styles.scolLineSx}`} style={{ bottom: sxY }} /> : null}
                        {half ? <span className={styles.shalf}>半天班 0.5</span> : null}
                        <span className={`${styles.sval} ${vis.isZero ? styles.svalZero ?? '' : ''}`}>
                          {vis.isZero ? '零入库' : vis.isFuture ? '未来日' : (
                            <>
                              {fmtWan(row.actual_output)}
                              <small>万</small>
                            </>
                          )}
                        </span>
                        <i
                          className={`${styles.sbar} ${vis.isLive ? styles.sbarLive ?? '' : ''} ${vis.isZero ? styles.sbarZero ?? '' : ''}`}
                          style={{ height: `${barHeight.toFixed(1)}px` }}
                        />
                      </button>
                    );
                  })}
                </div>
                <div className={styles.sx}>
                  {dailyAsc.map((row) => {
                    const vis = getDailyVisual(row, currentDate);
                    const isSelected = focusedDay?.work_date === row.work_date;
                    return (
                      <span className={isSelected ? styles.sxOn : undefined} key={row.work_date}>
                        <b>{shortDate(row.work_date)}</b>
                        周{weekdayChar(row)}
                        <em>
                          {vis.isRest
                            ? '未出工'
                            : vis.isLive
                              ? '进行中'
                              : vis.isFuture
                                ? '未来日'
                                : fmtPct(row.strive_rate, 0)}
                        </em>
                      </span>
                    );
                  })}
                </div>
                {focusedDay ? (() => {
                  const vis = getDailyVisual(focusedDay, currentDate);
                  const half = focusedDay.planned_weight > 0 && focusedDay.planned_weight < 1;
                  if (vis.isRest) {
                    return (
                      <div className={styles.sdet}>
                        <p>{focusedDay.date_label} · 计划休息日（未出工 · 权重 0），不计入序时进度与预估外推。</p>
                      </div>
                    );
                  }
                  return (
                    <div className={styles.sdet}>
                      <div className={styles.sdetGrid}>
                        <div>
                          <span>出工人数</span>
                          <b className={styles.numFont}>{fmtCompactNum(focusedDay.avg_headcount)}<i>人</i></b>
                        </div>
                        <div>
                          <span>当日产值（{focusedDay.in_count} 笔）</span>
                          <b className={styles.numFont}>{fmtNum(focusedDay.actual_output)}<i>元</i></b>
                        </div>
                        <div>
                          <span>确保 / 争取 / 超争</span>
                          <b className={`${styles.numFont} ${styles.sdetSm}`}>
                            {fmtNum(focusedDay.daily_min_target)} / {fmtNum(focusedDay.daily_strive_target)} / {fmtNum(focusedDay.daily_stretch_target)}
                          </b>
                        </div>
                        <div>
                          <span>争取率</span>
                          <b className={styles.numFont} style={{ color: vis.darkColor }}>
                            {fmtPct(focusedDay.strive_rate)}
                          </b>
                        </div>
                      </div>
                      <p>
                        <span className={styles.spill} style={{ color: vis.darkColor }}>{vis.label}</span>
                        {focusedDay.date_label} · 值班领导 / 分管劳务：<b>{focusedDay.owners || '—'}</b>
                        {half ? ` · 半天班 ${focusedDay.planned_weight}，日目标按 ${focusedDay.planned_weight} 折算` : ''}
                        {vis.isLive ? ' · 当日实时（含未过账）' : ''}
                      </p>
                    </div>
                  );
                })() : null}
              </>
            )}
          </section>
        </div>

        {/* 右栏：产线挂图作战 + 产品构成 */}
        <div className={`${styles.col} ${styles.colLines}`}>
          <section className={styles.pn}>
            <div className={styles.pnHead}>
              <h3>产线挂图作战</h3>
              {sortedLines.length > 1 ? (
                <button
                  className={`${styles.autoBtn} ${autoRotate ? styles.autoBtnOn ?? '' : ''}`}
                  onClick={onToggleAuto}
                  type="button"
                >
                  {autoRotate ? '❚❚ 轮播中' : '▶ 自动轮播'}
                </button>
              ) : null}
            </div>
            {sortedLines.length === 0 ? (
              <p className={styles.sempty}>该分公司暂无产线挂图数据</p>
            ) : (
              <div className={styles.slpnBody}>
                <div className={styles.slns}>
                  {sortedLines.map((line, idx) => {
                    const meta = getLineTierMeta(line);
                    const pos = tierPosition(
                      line.est_month_per_capita,
                      line.target_ensure,
                      line.target_strive,
                      line.target_stretch,
                    );
                    const refTarget = lineTargetReference(line);
                    const isSelected = focusedLine?.line_name === line.line_name;
                    return (
                      <button
                        className={`${styles.sln} ${isSelected ? styles.slnOn ?? '' : ''}`}
                        key={line.line_name}
                        onClick={() => onSelectLine(line.line_name)}
                        style={{ '--tc': meta.dark } as CSSProperties}
                        type="button"
                      >
                        <ErpPortrait
                          alt={line.owner_name ?? line.line_name}
                          file={line.owner_avatar_file}
                          name={line.owner_name ?? line.line_name}
                        />
                        <span className={styles.slnMain}>
                          <span className={styles.slnTop}>
                            <em className={styles.slnRk}>{idx + 1}</em>
                            <b>{line.line_name}</b>
                            <small>
                              {line.owner_name || '未配负责人'}
                              {line.avg_headcount !== null ? ` · ${fmtCompactNum(line.avg_headcount)} 人` : ''}
                            </small>
                            <span className={`${styles.stp} ${meta.cockpitPillClass ?? ''}`}>{meta.label}</span>
                          </span>
                          <span className={styles.slnNum}>
                            <b className={styles.numFont}>{fmtNum(line.est_month_per_capita)}</b>
                            <span>
                              {refTarget.val !== null ? `/ ${fmtNum(refTarget.val)} ${refTarget.label} · ` : ''}
                              预估月产值 {fmtWan(line.est_month_output)} 万
                            </span>
                          </span>
                          <span className={styles.slnBar}>
                            <span /><span /><span /><span />
                            {pos !== null ? <i style={{ width: `${pos.toFixed(1)}%` }} /> : null}
                          </span>
                        </span>
                      </button>
                    );
                  })}
                </div>

                {focusedLine ? (
                  <div className={styles.sprod}>
                    <div className={styles.sprodHead}>
                      <ErpPortrait
                        alt={focusedLine.owner_name ?? focusedLine.line_name}
                        file={focusedLine.owner_avatar_file}
                        name={focusedLine.owner_name ?? focusedLine.line_name}
                      />
                      <div>
                        <b>{focusedLine.line_name} · 产品构成</b>
                        <small>
                          负责人 {focusedLine.owner_name || '—'} · {focusedProducts.length} 个产品 · 合计 {fmtWan(focusedProductTotal)} 万（含未过账）
                        </small>
                      </div>
                    </div>
                    {focusedProducts.length > 0 ? (
                      <div className={styles.sprodBody}>
                        <CockpitProductDonut products={focusedProducts} total={focusedProductTotal} />
                        <div>
                          {focusedProducts.map((p, idx) => {
                            const ratio = p.share_ratio ?? (focusedProductTotal > 0 ? p.output_amount / focusedProductTotal : null);
                            return (
                              <div className={styles.plistRow} key={`${p.customer_short}-${p.product_short}-${idx}`}>
                                <span
                                  className={styles.plistCi}
                                  style={{ '--pc': PRODUCT_COLORS[idx % PRODUCT_COLORS.length] } as CSSProperties}
                                >
                                  {p.customer_short || '客'}
                                </span>
                                <span className={styles.plistName}>
                                  {p.product_short}
                                  <small>客户「{p.customer_short || '—'}」</small>
                                </span>
                                <b className={styles.plistAmt}>
                                  {fmtWan(p.output_amount)} 万
                                  <small>{fmtPct(ratio)}</small>
                                </b>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    ) : (
                      <p className={styles.sempty}>该产线暂无产品构成明细</p>
                    )}
                    <div className={styles.skv}>
                      <div className={styles.kv}>
                        <span>目标来源</span>
                        <b>
                          {focusedLine.target_source === 'line'
                            ? '产线独立目标'
                            : focusedLine.target_source === 'dept'
                              ? '沿用分公司目标'
                              : '未设目标'}
                        </b>
                      </div>
                      <div className={styles.kv}>
                        <span>确保 / 争取 / 超争</span>
                        <b>
                          {fmtNum(focusedLine.target_ensure)} / {fmtNum(focusedLine.target_strive)} / {fmtNum(focusedLine.target_stretch)}
                        </b>
                      </div>
                      <div className={styles.kv}>
                        <span>本月已过账产值</span>
                        <b>{fmtWan(focusedLine.mtd_output)} 万</b>
                      </div>
                      <div className={styles.kv}>
                        <span>达标状态</span>
                        <b>{getLineTierMeta(focusedLine).label}</b>
                      </div>
                    </div>
                  </div>
                ) : null}
              </div>
            )}
          </section>
        </div>
      </div>

      {/* 底部：挂牌作战阶段目标与对策 */}
      <section className={`${styles.pn} ${styles.sstg}`}>
        <div className={styles.pnHead}>
          <h3>挂牌作战 · 阶段目标与对策</h3>
          <span className={styles.pnMeta}>
            {dashboard.stage_targets.length >= 10 ? '最近 10 项' : `共 ${dashboard.stage_targets.length} 项`} · 近 30 天立项 · 跟进措施展示近 7 天
          </span>
        </div>
        {dashboard.stage_targets.length === 0 ? (
          <p className={styles.sempty}>该分公司暂无挂牌阶段目标</p>
        ) : (
          <div className={styles.sstgGrid}>
            {dashboard.stage_targets.map((st: ErpStageTargetItem, idx: number) => {
              const hasMeasures = st.recent_measures.length > 0;
              return (
                <article className={styles.sst} key={st.id}>
                  <div className={styles.sstHead}>
                    <span className={styles.sstNo}>挂牌 {idx < 9 ? `0${idx + 1}` : `${idx + 1}`}</span>
                    <em className={`${styles.sstBadge} ${hasMeasures ? '' : styles.sstBadgeStale ?? ''}`}>
                      {hasMeasures ? '近 7 天有跟进' : '近 7 天无更新'}
                    </em>
                  </div>
                  <h4>{st.stage_goal || '（未填写阶段目标）'}</h4>
                  <div className={styles.sstTwo}>
                    <div>
                      <i>问题</i>
                      {st.problem_desc || '—'}
                    </div>
                    <div>
                      <i>对策</i>
                      {st.improvement_plan || '—'}
                    </div>
                  </div>
                  <ul className={`${styles.sstTl} ${hasMeasures ? '' : styles.sstTlNone ?? ''}`}>
                    {hasMeasures ? (
                      st.recent_measures.map((m) => (
                        <li key={m.measure_id}>
                          <b>{shortDate(m.submitted_at)}</b>
                          {m.content}
                        </li>
                      ))
                    ) : (
                      <li>近 7 天暂无跟进措施记录</li>
                    )}
                  </ul>
                  <div className={styles.sstFoot}>
                    <span>开始 {shortDate(st.start_time ?? st.created_at)}</span>
                    <span>更新 {shortDate(st.last_update_time)}</span>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      <p className={styles.sfoot}>
        口径说明：有效月按上月 26 日至本月 25 日统计；月产值截至最近出工日采用全有效口径，上月对比采用上月全月（已过账）口径；半天班按 0.5 工作日折算；零入库的计划工作日计入序时、不计入预估外推分母；客户仅展示简称首字。键盘 ← / → 切换产线，Esc 关闭。
      </p>
    </div>
  );
}

/** 大屏独立时钟子组件：每秒只更新自身，不带动大屏图表重渲染；后台标签页自动暂停。 */
function CockpitClock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    let id: number | undefined;
    const stop = () => {
      if (id !== undefined) {
        window.clearInterval(id);
        id = undefined;
      }
    };
    const start = () => {
      stop();
      if (document.hidden) return;
      id = window.setInterval(() => setNow(new Date()), 1000);
    };
    const onVisibilityChange = () => {
      if (document.hidden) {
        stop();
      } else {
        setNow(new Date());
        start();
      }
    };
    start();
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      stop();
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, []);
  const pad2 = (n: number) => (n < 10 ? `0${n}` : `${n}`);
  const timeText = `${pad2(now.getHours())}:${pad2(now.getMinutes())}:${pad2(now.getSeconds())}`;
  const dateText = `${now.getMonth() + 1} 月 ${now.getDate()} 日 ${WEEKDAY_NAMES[now.getDay()] ?? ''}`;
  return (
    <div className={styles.shClk}>
      <b className={styles.numFont}>{timeText}</b>
      <small>{dateText}</small>
    </div>
  );
}

export function ErpDashboardModal({
  erpDept,
  initialDay,
  initialLine,
  onAsk,
  onChangeErpDept,
  onClose,
  open,
}: {
  erpDept?: string;
  initialDay?: string;
  initialLine?: string;
  onAsk: Ask;
  onChangeErpDept?: (nextDept: string | undefined) => void;
  onClose: () => void;
  open: boolean;
}) {
  const deptsQuery = useDeskErpDepts(open);
  const effectiveDept = erpDept ?? deptsQuery.data?.default_dept ?? undefined;
  const dashboardQuery = useDeskErpDashboard(effectiveDept, undefined, open);
  const dashboard = dashboardQuery.data;
  const activeDept = dashboard?.dept || effectiveDept || '';
  const deptOptions = useMemo(
    () => resolveDeptOptions(deptsQuery.data?.items, dashboard?.available_depts, activeDept),
    [deptsQuery.data?.items, dashboard?.available_depts, activeDept],
  );
  const sortedLines = useMemo(
    () => (dashboard?.status === 'ok' ? sortLinesByPerCapita(dashboard.lines) : []),
    [dashboard],
  );

  const [selectedLine, setSelectedLine] = useState<string | null>(initialLine ?? null);
  const [selectedDay, setSelectedDay] = useState<string | null>(initialDay ?? null);
  const [autoRotate, setAutoRotate] = useState(false);
  const daysRef = useRef<HTMLElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);

  // 打开时聚焦关闭按钮（兜底对话框容器），关闭卸载时恢复焦点至原触发元素
  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    (closeBtnRef.current ?? dialogRef.current)?.focus();
    return () => {
      if (opener !== null && opener.isConnected) {
        opener.focus();
      }
    };
  }, [open]);

  // 打开或切换目标时同步初始定位
  useEffect(() => {
    if (!open) return;
    setSelectedLine(initialLine ?? null);
    setSelectedDay(initialDay ?? null);
    setAutoRotate(false);
  }, [open, initialLine, initialDay, activeDept]);

  // 点击近 7 日柱条打开大屏时滚到日报区
  useEffect(() => {
    if (!open || !initialDay || dashboard?.status !== 'ok') return;
    const timer = window.setTimeout(() => {
      daysRef.current?.scrollIntoView({ block: 'center' });
    }, 60);
    return () => window.clearTimeout(timer);
  }, [open, initialDay, dashboard?.status]);

  // 自动轮播产线
  useEffect(() => {
    if (!open || !autoRotate || sortedLines.length <= 1) return;
    const id = window.setInterval(() => {
      setSelectedLine((current) => {
        const idx = sortedLines.findIndex((l) => l.line_name === current);
        const next = sortedLines[(idx + 1 + sortedLines.length) % sortedLines.length];
        return next?.line_name ?? null;
      });
    }, 5200);
    return () => window.clearInterval(id);
  }, [open, autoRotate, sortedLines]);

  // 键盘 Esc 关闭、Tab 焦点陷阱、← / → 切换产线
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key === 'Tab') {
        const dialog = dialogRef.current;
        if (!dialog) return;
        const focusables = Array.from(
          dialog.querySelectorAll<HTMLElement>(
            'button:not([disabled]), select:not([disabled]), input:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])',
          ),
        );
        if (focusables.length === 0) {
          event.preventDefault();
          dialog.focus();
          return;
        }
        const first = focusables[0]!;
        const last = focusables[focusables.length - 1]!;
        const active = document.activeElement;
        if (event.shiftKey) {
          if (active === first || !dialog.contains(active)) {
            event.preventDefault();
            last.focus();
          }
        } else if (active === last || !dialog.contains(active)) {
          event.preventDefault();
          first.focus();
        }
        return;
      }
      if ((event.key === 'ArrowRight' || event.key === 'ArrowLeft') && sortedLines.length > 1) {
        const target = event.target as HTMLElement | null;
        if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable)) {
          return;
        }
        event.preventDefault();
        setAutoRotate(false);
        const step = event.key === 'ArrowRight' ? 1 : -1;
        setSelectedLine((current) => {
          const idx = sortedLines.findIndex((l) => l.line_name === current);
          const base = idx < 0 ? 0 : idx;
          const next = sortedLines[(base + step + sortedLines.length) % sortedLines.length];
          return next?.line_name ?? null;
        });
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose, sortedLines]);

  if (!open) return null;

  const period = dashboard?.period ?? null;
  const tp = dashboard?.task_progress ?? null;
  const titleText = period?.dashboard_title || (activeDept ? `${activeDept} · 生产挂图作战大屏` : '生产挂图作战大屏');

  const handleAskFromCockpit = () => {
    const q = activeDept && tp
      ? `结合${activeDept}生产挂图：本月预估人均 ${fmtNum(tp.est_month_per_capita)} 元，月任务进度 ${fmtPct(tp.month_progress_rate)}，请总结差距、点名需要关注的产线，并给出本周追赶建议`
      : '结合最新生产挂图数据，总结本月产值进度、各产线达标情况及近 7 日异常波动';
    onAsk(q, buildDeskChatContext({ card_id: 'erp_production', dept: activeDept || undefined }));
    onClose();
  };

  return createPortal(
    <div
      aria-label="生产挂图作战大屏"
      aria-modal="true"
      className={styles.scr}
      ref={dialogRef}
      role="dialog"
      tabIndex={-1}
    >
      <header className={styles.sh}>
        <span aria-hidden="true" className={styles.shMark}>产</span>
        <div className={styles.shTitle}>
          <h2>{titleText}</h2>
          <p className={styles.shMeta}>
            {period?.effective_month_label ? (
              <span>
                有效月 <b>{period.effective_month_label}</b>
                {period.month_start_date && period.month_end_date
                  ? ` ${shortDate(period.month_start_date)} ~ ${shortDate(period.month_end_date)}`
                  : ''}
              </span>
            ) : null}
            {period?.week_start_date ? (
              <span>统计周 <b>{shortDate(period.week_start_date)} 起</b>（周一至周日）</span>
            ) : null}
            {period?.latest_work_date ? (
              <span>数据截至 <b>{shortDate(period.latest_work_date)}</b></span>
            ) : null}
            {period?.month_planned_workdays !== null && period ? (
              <span>计划 <b>{period.month_planned_workdays}</b> 工作日 · 已出工 <b>{period.month_worked_days}</b> 天</span>
            ) : null}
            {tp?.project ? (
              <span>项目 <b>{tp.project}</b></span>
            ) : null}
          </p>
        </div>

        <span className={styles.shGrow} />

        <DeptSelect
          dark
          depts={deptOptions}
          onChange={onChangeErpDept}
          value={activeDept}
        />

        <CockpitClock />

        <button
          aria-label="刷新数据"
          className={styles.shIconBtn}
          disabled={dashboardQuery.isFetching}
          onClick={() => { void dashboardQuery.refetch(); }}
          title="刷新挂图数据"
          type="button"
        >
          <Icon name="retry" size={15} />
          <span>{dashboardQuery.isFetching ? '刷新中' : '刷新'}</span>
        </button>

        <button
          className={styles.shBtn}
          onClick={handleAskFromCockpit}
          type="button"
        >
          <Icon name="sparkle" size={16} />
          <span>问 AI 解读</span>
        </button>

        <button
          aria-label="关闭生产挂图作战大屏"
          className={styles.shClose}
          onClick={onClose}
          ref={closeBtnRef}
          title="关闭（Esc）"
          type="button"
        >
          <Icon name="close" size={18} />
        </button>
      </header>

      {dashboardQuery.isPending && !dashboard ? (
        <div className={styles.scrState}>
          <span>正在加载生产挂图作战数据…</span>
        </div>
      ) : dashboardQuery.isError ? (
        <div className={styles.scrState}>
          <Icon name="alert" size={24} />
          <span>暂时无法加载生产挂图数据</span>
          <button
            className={styles.shIconBtn}
            onClick={() => { void dashboardQuery.refetch(); }}
            type="button"
          >
            重试
          </button>
        </div>
      ) : dashboard && dashboard.status !== 'ok' ? (
        <div className={styles.scrState}>
          <Icon name="alert" size={24} />
          <span>{dashboard.message || '当前分公司暂无可用的挂图数据'}</span>
        </div>
      ) : dashboard ? (
        <CockpitBody
          autoRotate={autoRotate}
          dashboard={dashboard}
          daysRef={daysRef}
          onSelectDay={(day) => setSelectedDay(day)}
          onSelectLine={(line) => {
            setAutoRotate(false);
            setSelectedLine(line);
          }}
          onToggleAuto={() => setAutoRotate((v) => !v)}
          selectedDay={selectedDay}
          selectedLineName={selectedLine}
        />
      ) : null}
    </div>,
    document.body,
  );
}
