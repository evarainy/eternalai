import { useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { Drawer } from 'antd';
import type {
  DeskTijianStatus,
  TijianEventDetail,
  TijianEventSummary,
  TijianGender,
  TijianInstitutionItem,
  TijianRegistrationsResult,
  TijianStatsResult,
} from '../../api/desk';
import { searchDeskTijianRegistrations } from '../../api/desk';
import { useIdentityUnconfirmed } from '../../app/identity';
import { buildDeskChatContext } from '../../contracts/deskContext';
import { Icon } from '../../shared/ui/Icon';
import { useAuthStore } from '../../stores/authStore';
import {
  useDeskTijianEventDetail,
  useDeskTijianEvents,
  useDeskTijianStats,
} from './deskData';
import {
  CardSkeleton,
  CardState,
  DeskCard,
  QueryBody,
} from './deskCardPrimitives';
import type { Ask, CardProps, TijianDrilldownTarget } from './deskCardPrimitives';
import styles from './Desk.module.css';
import tjStyles from './DeskTijianCard.module.css';

const TIJIAN_MONO = ['体', '#13795b'] as const;

type TjTab = 'inst' | 'dept' | 'search';
type ResolvedPhaseTone = 'open' | 'not_started' | 'muted';

const SHANGHAI_DATE_FMT = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

const SHANGHAI_DATETIME_FMT = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});

function shanghaiDayString(ms: number): string {
  const parts = SHANGHAI_DATE_FMT.formatToParts(new Date(ms));
  const y = parts.find((p) => p.type === 'year')?.value;
  const m = parts.find((p) => p.type === 'month')?.value;
  const d = parts.find((p) => p.type === 'day')?.value;
  if (y && m && d) return `${y}-${m}-${d}`;
  return new Date(ms).toISOString().slice(0, 10);
}

function calendarDaysLeft(endAtMs: number, nowMs: number): number {
  const endDay = shanghaiDayString(endAtMs);
  const nowDay = shanghaiDayString(nowMs);
  const [ey, em, ed] = endDay.split('-').map(Number);
  const [ny, nm, nd] = nowDay.split('-').map(Number);
  if (
    ey === undefined || em === undefined || ed === undefined ||
    ny === undefined || nm === undefined || nd === undefined
  ) {
    return 0;
  }
  const diff = (Date.UTC(ey, em - 1, ed) - Date.UTC(ny, nm - 1, nd)) / 86_400_000;
  return Math.max(0, Math.round(diff));
}

function fmtShortWindow(startAt: number, endAt: number): string {
  const s = shanghaiDayString(startAt).slice(5).replace('-', '/');
  const e = shanghaiDayString(endAt).slice(5).replace('-', '/');
  return `${s}–${e}`;
}

function fmtFullDatetime(ms: number): string {
  return SHANGHAI_DATETIME_FMT.format(new Date(ms)).replace(/\//g, '-');
}

function fmtNum(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value)
    ? value.toLocaleString('zh-CN')
    : '—';
}

function maskPhoneDisplay(phone: string): string {
  const t = phone.trim();
  if (t.length >= 7) return `${t.slice(0, 3)}****${t.slice(-4)}`;
  return t ? '****' : '—';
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

function resolveEventPhase(event: TijianEventSummary): { tone: ResolvedPhaseTone; label: string } {
  if (event.phase === 'open') return { tone: 'open', label: '报名中' };
  if (event.phase === 'not_started') return { tone: 'not_started', label: '未开始' };
  if (event.phase === 'ended') return { tone: 'muted', label: '已截止' };
  if (event.status === 'draft') return { tone: 'muted', label: '草稿' };
  if (event.status === 'closed') return { tone: 'muted', label: '已归档' };
  return { tone: 'muted', label: '已发布' };
}

function phaseClassName(tone: ResolvedPhaseTone): string {
  if (tone === 'open') return `${tjStyles.phaseBadge} ${tjStyles.phaseOpen}`;
  if (tone === 'not_started') return `${tjStyles.phaseBadge} ${tjStyles.phaseNotStarted}`;
  return `${tjStyles.phaseBadge} ${tjStyles.phaseMuted}`;
}

function detectKeywordMode(keyword: string): string | null {
  const t = keyword.trim();
  if (!t) return null;
  if (/^\d{17}[\dXx]$/.test(t)) return '身份证格式';
  if (/^\d{11}$/.test(t)) return '手机号精确匹配';
  return '姓名模糊匹配';
}

function buildSubTitle(event: TijianEventSummary | null, nowMs: number | null): string {
  if (event === null) return '暂无活动';
  if (event.phase === 'open') {
    const days = calendarDaysLeft(event.end_at, nowMs ?? Date.now());
    return days > 0 ? `报名中 · 剩 ${days} 天` : '报名中 · 今日截止';
  }
  return resolveEventPhase(event).label;
}

type QuotaLevel = 'unassigned' | 'full' | 'warn' | 'ok';

function quotaLevel(quota: number, remaining: number): QuotaLevel {
  if (quota <= 0) return 'unassigned';
  if (remaining <= 0) return 'full';
  if (remaining / quota <= 0.15) return 'warn';
  return 'ok';
}

function renderQuotaPill(quota: number, remaining: number): ReactNode {
  const level = quotaLevel(quota, remaining);
  if (level === 'unassigned') {
    return <span className={`${tjStyles.remPill} ${tjStyles.remMuted}`}>未分配名额</span>;
  }
  if (level === 'full') {
    return <span className={`${tjStyles.remPill} ${tjStyles.remFull}`}>已满</span>;
  }
  return (
    <span
      className={
        level === 'warn'
          ? `${tjStyles.remPill} ${tjStyles.remWarn}`
          : `${tjStyles.remPill} ${tjStyles.remOk}`
      }
    >
      余 {fmtNum(remaining)}
    </span>
  );
}

function tijianErrorState(
  status: Exclude<DeskTijianStatus, 'ok'>,
  message: string | null,
  onRetry: () => void,
): ReactNode {
  if (status === 'not_configured') {
    return (
      <CardState
        icon="alert"
        text={message || '当前环境尚未配置体检系统 AI Token'}
      />
    );
  }
  if (status === 'permission_denied') {
    return (
      <CardState
        icon="lock"
        text={message || '体检系统 AI Token 鉴权失败，请检查配置'}
      />
    );
  }
  const defaults: Record<'not_found' | 'rate_limited' | 'timeout' | 'upstream_error' | 'protocol_error', string> = {
    not_found: '未找到对应的体检活动',
    rate_limited: '体检接口请求过于频繁，请稍后重试',
    timeout: '体检系统接口响应超时，请稍后重试',
    protocol_error: '体检系统返回格式异常',
    upstream_error: '暂时无法读取体检系统数据',
  };
  return (
    <CardState
      action={(
        <button className="wb-btn wb-btn-sm" onClick={onRetry} type="button">
          重试
        </button>
      )}
      icon={status === 'timeout' ? 'clock' : 'alert'}
      text={message || defaults[status]}
    />
  );
}

function TijianPortalLink({ url }: { url: string | null | undefined }) {
  const href = safePortalUrl(url);
  if (href === null) return null;
  return (
    <a
      className={styles.more}
      href={href}
      rel="noopener noreferrer"
      target="_blank"
    >
      打开体检系统
      <Icon name="open" size={14} />
    </a>
  );
}

export function TijianCard({ onAsk, onTijianDrilldown, size }: CardProps) {
  const authGen = useAuthStore((s) => s.generation);
  const [tab, setTab] = useState<TjTab>('inst');
  const [selectedEventId, setSelectedEventId] = useState<number | null>(null);

  // 查人页签状态（纯内存态，切登录代次/切活动即清空，绝不落本地存储）
  const [keyword, setKeyword] = useState('');
  const [searchBusy, setSearchBusy] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searchResult, setSearchResult] = useState<TijianRegistrationsResult | null>(null);
  const [submittedKeyword, setSubmittedKeyword] = useState('');
  const searchAbortRef = useRef<AbortController | null>(null);

  const abortSearch = () => {
    searchAbortRef.current?.abort();
    searchAbortRef.current = null;
  };

  useEffect(() => {
    abortSearch();
    setSelectedEventId(null);
    setKeyword('');
    setSubmittedKeyword('');
    setSearchResult(null);
    setSearchError(null);
    setSearchBusy(false);
  }, [authGen]);

  useEffect(() => () => {
    abortSearch();
  }, []);

  const eventsQuery = useDeskTijianEvents();
  const eventsList = useMemo(
    () => (eventsQuery.data?.status === 'ok' ? eventsQuery.data.items : []),
    [eventsQuery.data],
  );

  // 未手动选活动时，传 null 让服务端自动取当前已发布或最新活动
  const statsQuery = useDeskTijianStats(selectedEventId);
  const resolvedEvent = statsQuery.data?.status === 'ok' ? statsQuery.data.event : null;
  const activeEventId = selectedEventId ?? resolvedEvent?.id ?? null;

  // 拉取活动详情以拿到机构的 address / note 供悬浮提示使用
  const detailQuery = useDeskTijianEventDetail(activeEventId, resolvedEvent !== null);
  const instMetaById = useMemo(() => {
    const map = new Map<number, TijianInstitutionItem>();
    if (detailQuery.data?.status === 'ok') {
      for (const inst of detailQuery.data.institutions) {
        map.set(inst.id, inst);
      }
    }
    return map;
  }, [detailQuery.data]);

  const portalUrl = statsQuery.data?.portal_url ?? eventsQuery.data?.portal_url ?? null;
  const sub = statsQuery.data?.status === 'ok'
    ? buildSubTitle(resolvedEvent, statsQuery.data.now)
    : undefined;

  const handleEventChange = (nextId: number | null) => {
    abortSearch();
    setSelectedEventId(nextId);
    setSearchResult(null);
    setSubmittedKeyword('');
    setSearchError(null);
    setSearchBusy(false);
  };

  const clearSearch = () => {
    abortSearch();
    setKeyword('');
    setSubmittedKeyword('');
    setSearchResult(null);
    setSearchError(null);
    setSearchBusy(false);
  };

  const runSearch = async (rawKw: string) => {
    const trimmed = rawKw.trim();
    abortSearch();
    if (!trimmed) {
      setSearchResult(null);
      setSubmittedKeyword('');
      setSearchError(null);
      setSearchBusy(false);
      return;
    }
    const controller = new AbortController();
    searchAbortRef.current = controller;
    const reqGen = authGen;
    setSearchBusy(true);
    setSearchError(null);
    try {
      const res = await searchDeskTijianRegistrations(
        {
          event_id: activeEventId ?? undefined,
          keyword: trimmed,
          page: 1,
          page_size: 20,
        },
        controller.signal,
      );
      if (controller.signal.aborted || useAuthStore.getState().generation !== reqGen) return;
      if (res.status !== 'ok') {
        setSearchError(res.message || '查询报名名单失败，请稍后重试');
        setSearchResult(null);
      } else {
        setSearchResult(res);
        setSubmittedKeyword(trimmed);
      }
    } catch {
      if (controller.signal.aborted || useAuthStore.getState().generation !== reqGen) return;
      setSearchError('查询报名名单失败，请稍后重试');
      setSearchResult(null);
    } finally {
      if (!controller.signal.aborted && useAuthStore.getState().generation === reqGen) {
        setSearchBusy(false);
      }
    }
  };

  const handleSearchSubmit = (event: FormEvent) => {
    event.preventDefault();
    void runSearch(keyword);
  };

  const headExtra = (
    <div aria-label="视图切换" className={tjStyles.mseg} role="tablist">
      {([
        ['inst', '机构'],
        ['dept', '部门'],
        ['search', '查人'],
      ] as const).map(([key, label]) => (
        <button
          aria-selected={tab === key}
          className={tab === key ? `${tjStyles.msegBtn} ${tjStyles.msegBtnOn}` : tjStyles.msegBtn}
          key={key}
          onClick={() => setTab(key)}
          role="tab"
          type="button"
        >
          {label}
        </button>
      ))}
    </div>
  );

  const foot = resolvedEvent !== null || safePortalUrl(portalUrl) !== null ? (
    <div className={tjStyles.footRow}>
      {resolvedEvent !== null ? (
        <button
          className={styles.moreBtn}
          onClick={() => {
            onTijianDrilldown?.({
              kind: 'stats',
              eventId: activeEventId,
              portalUrl,
            });
          }}
          type="button"
        >
          统计总览与名单
          <Icon name="right" size={14} />
        </button>
      ) : <span />}
      <TijianPortalLink url={portalUrl} />
    </div>
  ) : undefined;

  return (
    <DeskCard
      ask={
        resolvedEvent !== null
          ? `查一下「${resolvedEvent.title}」的报名进度、各机构剩余名额和各部门报名情况。`
          : '查一下当前职工体检活动和报名进度。'
      }
      deskContext={{ card_id: 'tj_exam', event_id: activeEventId }}
      foot={foot}
      headExtra={headExtra}
      mono={TIJIAN_MONO}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="职工体检"
    >
      <QueryBody
        query={statsQuery}
        render={(data) => {
          if (data.status !== 'ok') {
            return tijianErrorState(data.status, data.message, () => {
              void statsQuery.refetch();
              void eventsQuery.refetch();
            });
          }
          if (data.event === null || data.totals === null) {
            return (
              <>
                {eventsList.length > 0 ? (
                  <div className={tjStyles.evBar}>
                    <select
                      aria-label="选择体检活动"
                      className={tjStyles.evSelect}
                      onChange={(e) => {
                        const id = Number(e.target.value);
                        handleEventChange(Number.isInteger(id) && id >= 1 ? id : null);
                      }}
                      value=""
                    >
                      <option value="">暂无当前已发布活动（可切换往期）</option>
                      {eventsList.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.title}（{resolveEventPhase(item).label}）
                        </option>
                      ))}
                    </select>
                  </div>
                ) : null}
                <CardState
                  icon="check"
                  note={
                    eventsList.length > 0
                      ? '当前没有进行中的体检活动，可在上方切换往期活动查看统计'
                      : '体检系统当前没有已发布或可统计的活动'
                  }
                  text="暂无职工体检活动"
                />
              </>
            );
          }

          const ev = data.event;
          const totals = data.totals;
          const phase = resolveEventPhase(ev);
          const isOpen = ev.phase === 'open';
          const daysLeft = isOpen ? calendarDaysLeft(ev.end_at, data.now ?? Date.now()) : null;
          const ratePct = totals.quota > 0
            ? Math.min(100, Math.round((totals.registrations / totals.quota) * 1000) / 10)
            : 0;
          const totalLevel = quotaLevel(totals.quota, totals.remaining);
          const fullInstCount = data.institutions.filter((i) => i.quota > 0 && i.remaining <= 0).length;
          const unassignedInstCount = data.institutions.filter((i) => i.quota <= 0).length;
          const allHaveRemaining = data.institutions.length > 0
            && data.institutions.every((i) => i.quota > 0 && i.remaining > 0);
          const instSummary = data.institutions.length === 0
            ? '暂未配置机构'
            : allHaveRemaining
              ? `${data.institutions.length} 家机构 · 均有余量`
              : [
                  `${data.institutions.length} 家机构`,
                  fullInstCount > 0 ? `${fullInstCount} 家已满` : null,
                  unassignedInstCount > 0 ? `${unassignedInstCount} 家未分配名额` : null,
                ].filter(Boolean).join(' · ');

          const sortedDepts = [...data.departments].sort((a, b) => {
            if (b.count !== a.count) return b.count - a.count;
            return a.name.localeCompare(b.name, 'zh-CN');
          });
          const maxDeptCount = sortedDepts.reduce((m, d) => Math.max(m, d.count), 1);
          const zeroDeptCount = sortedDepts.filter((d) => d.count === 0).length;

          const male = data.gender?.male ?? 0;
          const female = data.gender?.female ?? 0;
          const genderTotal = male + female;
          const malePct = genderTotal > 0 ? Math.round((male / genderTotal) * 100) : 0;
          const femalePct = genderTotal > 0 ? 100 - malePct : 0;
          const topAge = data.age_groups.reduce<{ label: string; count: number } | null>(
            (best, cur) => (best === null || cur.count > best.count ? cur : best),
            null,
          );

          const kwMode = detectKeywordMode(keyword);
          const showEventSelect = eventsList.length > 1
            || (eventsList.length === 1 && eventsList[0]?.id !== ev.id);
          const hasEvInList = eventsList.some((item) => item.id === ev.id);

          return (
            <>
              <div className={tjStyles.evBar}>
                {showEventSelect ? (
                  <select
                    aria-label="选择体检活动"
                    className={tjStyles.evSelect}
                    onChange={(e) => {
                      const id = Number(e.target.value);
                      if (Number.isInteger(id) && id >= 1) handleEventChange(id);
                    }}
                    value={ev.id}
                  >
                    {!hasEvInList ? (
                      <option value={ev.id}>
                        {ev.title}（{phase.label}）
                      </option>
                    ) : null}
                    {eventsList.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.title}（{resolveEventPhase(item).label}）
                      </option>
                    ))}
                  </select>
                ) : (
                  <span className={tjStyles.evTitleText} title={ev.title}>
                    {ev.title}
                  </span>
                )}
                <span className={phaseClassName(phase.tone)}>
                  {phase.label}
                </span>
                <span className={tjStyles.evWindow}>
                  {fmtShortWindow(ev.start_at, ev.end_at)}
                </span>
              </div>

              {tab === 'inst' ? (
                <>
                  <div className={tjStyles.hero2}>
                    <button
                      className={`${tjStyles.hbox} ${tjStyles.hboxFocus}`}
                      onClick={() => onTijianDrilldown?.({
                        kind: 'stats',
                        eventId: ev.id,
                        portalUrl,
                      })}
                      title="点击查看统计总览、每日趋势与交叉明细"
                      type="button"
                    >
                      <div className={tjStyles.hlbl}>
                        <span>已报名</span>
                        {totals.today > 0 ? (
                          <span className={`${tjStyles.hdelta} ${tjStyles.hdeltaUp}`}>
                            今日 +{fmtNum(totals.today)}
                          </span>
                        ) : (
                          <span className={tjStyles.hdelta}>
                            {ev.status === 'closed' ? '已归档' : '今日 0'}
                          </span>
                        )}
                      </div>
                      <div className={tjStyles.hval}>
                        <b className="wb-num">{fmtNum(totals.registrations)}</b>
                        <span>人</span>
                      </div>
                      <small className={tjStyles.hboxSub}>
                        总名额 {fmtNum(totals.quota)} · 进度 {ratePct.toFixed(1)}%
                      </small>
                    </button>

                    <button
                      className={
                        isOpen && (totalLevel === 'warn' || totalLevel === 'full')
                          ? `${tjStyles.hbox} ${tjStyles.hboxWarn}`
                          : tjStyles.hbox
                      }
                      onClick={() => onTijianDrilldown?.({
                        kind: 'registrations',
                        eventId: ev.id,
                        title: `${ev.title} · 全部报名名单`,
                        portalUrl,
                      })}
                      title="点击查看并筛选全部报名名单"
                      type="button"
                    >
                      <div className={tjStyles.hlbl}>
                        <span>剩余名额</span>
                        {daysLeft !== null ? (
                          <span
                            className={
                              daysLeft <= 3
                                ? `${tjStyles.hdelta} ${tjStyles.hdeltaWarn}`
                                : tjStyles.hdelta
                            }
                          >
                            {daysLeft > 0 ? `剩 ${daysLeft} 天` : '今日截止'}
                          </span>
                        ) : (
                          <span className={tjStyles.hdelta}>点查名单</span>
                        )}
                      </div>
                      <div className={tjStyles.hval}>
                        <b className="wb-num">{fmtNum(totals.remaining)}</b>
                        <span>名额</span>
                      </div>
                      <small className={tjStyles.hboxSub}>{instSummary}</small>
                    </button>
                  </div>

                  <div className={tjStyles.ratio}>
                    <span>名额进度</span>
                    <span className={tjStyles.ratioTrack}>
                      <i
                        className={
                          totalLevel === 'full'
                            ? tjStyles.ratioFillFull
                            : totalLevel === 'warn'
                              ? tjStyles.ratioFillWarn
                              : tjStyles.ratioFillOk
                        }
                        style={{ width: `${ratePct}%` }}
                      />
                    </span>
                    <span className="wb-num">{ratePct.toFixed(1)}%</span>
                  </div>

                  {data.institutions.length === 0 ? (
                    <p className={tjStyles.emptyHint}>该活动暂未配置体检机构。</p>
                  ) : (
                    <>
                      <div className={tjStyles.secHead}>
                        <span>各机构名额（{data.institutions.length} 家）</span>
                        <span>已报 / 名额</span>
                      </div>
                      <div className={tjStyles.instList}>
                        {data.institutions.map((inst) => {
                          const pct = inst.quota > 0
                            ? Math.min(100, Math.round((inst.count / inst.quota) * 100))
                            : 0;
                          const level = quotaLevel(inst.quota, inst.remaining);
                          const meta = instMetaById.get(inst.id);
                          const tipParts = [
                            inst.name,
                            meta?.address ? `地址：${meta.address}` : null,
                            meta?.note ? `备注：${meta.note}` : null,
                          ].filter(Boolean);
                          return (
                            <button
                              className={tjStyles.instRow}
                              key={inst.id}
                              onClick={() => onTijianDrilldown?.({
                                kind: 'institution',
                                eventId: ev.id,
                                institutionId: inst.id,
                                institutionName: inst.name,
                                portalUrl,
                              })}
                              title={tipParts.join('\n')}
                              type="button"
                            >
                              <div className={tjStyles.instTop}>
                                <span className={tjStyles.instName}>{inst.name}</span>
                                <span className={tjStyles.instNums}>
                                  {renderQuotaPill(inst.quota, inst.remaining)}
                                  <span className={tjStyles.instCount}>
                                    <b>{fmtNum(inst.count)}</b>/{fmtNum(inst.quota)}
                                  </span>
                                </span>
                              </div>
                              <div className={tjStyles.instTrack}>
                                <div
                                  className={
                                    level === 'full'
                                      ? tjStyles.instFillFull
                                      : level === 'warn'
                                        ? tjStyles.instFillWarn
                                        : tjStyles.instFillOk
                                  }
                                  style={{ width: `${pct}%` }}
                                />
                              </div>
                            </button>
                          );
                        })}
                      </div>
                    </>
                  )}
                </>
              ) : tab === 'dept' ? (
                <>
                  <button
                    className={tjStyles.demoBox}
                    onClick={() => onTijianDrilldown?.({
                      kind: 'stats',
                      eventId: ev.id,
                      portalUrl,
                    })}
                    title="点击查看 5 档年龄分布、每日趋势与机构 × 部门交叉表"
                    type="button"
                  >
                    <div className={tjStyles.genderBar}>
                      <div className={tjStyles.genderMale} style={{ width: `${malePct}%` }} />
                      <div className={tjStyles.genderFemale} style={{ width: `${femalePct}%` }} />
                    </div>
                    <div className={tjStyles.demoTop}>
                      <span className={tjStyles.demoGenderText}>
                        <span className={tjStyles.maleDot}>男 {fmtNum(male)}（{malePct}%）</span>
                        <span className={tjStyles.femaleDot}>女 {fmtNum(female)}（{femalePct}%）</span>
                      </span>
                      {topAge !== null && topAge.count > 0 ? (
                        <span className={tjStyles.ageTopChip}>
                          主力 {topAge.label} ›
                        </span>
                      ) : null}
                    </div>
                  </button>

                  <div className={tjStyles.secHead}>
                    <span>
                      各部门报名
                      {zeroDeptCount > 0 ? (
                        <>
                          {' · '}
                          <span className={tjStyles.deptZeroHint}>{zeroDeptCount} 个暂未报名</span>
                        </>
                      ) : null}
                    </span>
                    <span className="wb-num">共 {sortedDepts.length} 个部门</span>
                  </div>

                  {sortedDepts.length === 0 ? (
                    <p className={tjStyles.emptyHint}>暂无部门统计数据。</p>
                  ) : (
                    <div className={tjStyles.deptList}>
                      {sortedDepts.map((dept) => {
                        const pct = dept.count > 0
                          ? Math.max(4, Math.round((dept.count / maxDeptCount) * 100))
                          : 0;
                        return (
                          <button
                            className={tjStyles.deptRow}
                            key={dept.name}
                            onClick={() => onTijianDrilldown?.({
                              kind: 'registrations',
                              eventId: ev.id,
                              departmentName: dept.name,
                              title: `${dept.name} · 报名名单`,
                              portalUrl,
                            })}
                            title={
                              dept.count > 0
                                ? `查看「${dept.name}」报名名单（${fmtNum(dept.count)} 人）`
                                : `「${dept.name}」暂无人报名 · 点击查看详情`
                            }
                            type="button"
                          >
                            <span className={tjStyles.deptName}>{dept.name}</span>
                            {dept.count > 0 ? (
                              <span className={tjStyles.deptBarWrap}>
                                <span
                                  className={tjStyles.deptBarFill}
                                  style={{ width: `${pct}%` }}
                                />
                              </span>
                            ) : (
                              <span className={tjStyles.deptBarZero}>暂未报名</span>
                            )}
                            <span className={tjStyles.deptNum}>
                              {dept.count > 0 ? (
                                <><b>{fmtNum(dept.count)}</b> 人</>
                              ) : (
                                <span className={tjStyles.deptNumZero}>0 人</span>
                              )}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </>
              ) : (
                <>
                  <form className={tjStyles.searchForm} onSubmit={handleSearchSubmit}>
                    <div className={tjStyles.searchInputWrap}>
                      <input
                        aria-label="按姓名、手机号或身份证查询体检报名"
                        autoComplete="off"
                        className={tjStyles.searchInput}
                        maxLength={64}
                        onChange={(e) => {
                          const next = e.target.value;
                          setKeyword(next);
                          if (!next.trim()) {
                            abortSearch();
                            setSubmittedKeyword('');
                            setSearchResult(null);
                            setSearchError(null);
                            setSearchBusy(false);
                          }
                        }}
                        placeholder="姓名 / 11位手机 / 18位身份证"
                        type="text"
                        value={keyword}
                      />
                      {keyword ? (
                        <button
                          aria-label="清空搜索"
                          className={tjStyles.clearBtn}
                          onClick={clearSearch}
                          type="button"
                        >
                          <Icon name="close" size={13} />
                        </button>
                      ) : null}
                    </div>
                    <button
                      className="wb-btn wb-btn-primary wb-btn-sm"
                      disabled={searchBusy || !keyword.trim()}
                      type="submit"
                    >
                      {searchBusy ? '查询中' : '查询'}
                    </button>
                  </form>

                  <div className={tjStyles.searchMeta}>
                    {kwMode !== null ? (
                      <span className={tjStyles.matchBadge}>{kwMode}</span>
                    ) : (
                      <span>输入条件后按回车检索（不留本地历史）</span>
                    )}
                    {searchResult !== null ? (
                      <span className="wb-num">共 {fmtNum(searchResult.total)} 条</span>
                    ) : null}
                  </div>

                  {searchError !== null ? (
                    <p className={tjStyles.emptyHint}>{searchError}</p>
                  ) : searchResult === null ? (
                    <p className={tjStyles.emptyHint}>
                      支持按姓名、11 位手机号或 18 位身份证查询；也可点击左下角查看完整名单。
                    </p>
                  ) : searchResult.items.length === 0 ? (
                    <p className={tjStyles.emptyHint}>
                      在「{ev.title}」中未找到符合条件的报名记录。
                    </p>
                  ) : (
                    <>
                      <div className={tjStyles.personList}>
                        {searchResult.items.map((person) => (
                          <button
                            className={tjStyles.personRow}
                            key={person.id}
                            onClick={() => onTijianDrilldown?.({
                              kind: 'person',
                              eventId: ev.id,
                              person,
                              portalUrl,
                            })}
                            type="button"
                          >
                            <span className={tjStyles.personMain}>
                              <span className={tjStyles.personTop}>
                                <b>{person.name}</b>
                                <span>{person.gender} · {person.age} 岁</span>
                              </span>
                              <span className={tjStyles.personSub}>
                                {person.department_name} · {person.id_card_masked}
                              </span>
                            </span>
                            <span className={tjStyles.personTag} title={person.institution_name}>
                              {person.institution_name}
                            </span>
                          </button>
                        ))}
                      </div>
                      {searchResult.total > searchResult.items.length ? (
                        <div className={tjStyles.moreWrap}>
                          <button
                            className={styles.moreBtn}
                            onClick={() => onTijianDrilldown?.({
                              kind: 'registrations',
                              eventId: ev.id,
                              keyword: submittedKeyword,
                              title: `检索结果（共 ${searchResult.total} 条）`,
                              portalUrl,
                            })}
                            type="button"
                          >
                            在抽屉中查看全部 {fmtNum(searchResult.total)} 条结果
                            <Icon name="right" size={14} />
                          </button>
                        </div>
                      ) : null}
                    </>
                  )}
                </>
              )}
            </>
          );
        }}
      />
    </DeskCard>
  );
}

function TijianStatsDrawerBody({
  statsData,
  statsLoading,
  statsMessage,
  detailEvent,
  instDetailById,
  portalUrl,
  onChangeTarget,
  onAskAndClose,
  onClose,
}: {
  statsData: TijianStatsResult | null;
  statsLoading: boolean;
  statsMessage: string | null;
  detailEvent: TijianEventDetail | null;
  instDetailById: ReadonlyMap<number, TijianInstitutionItem>;
  portalUrl: string | null;
  onChangeTarget: (next: TijianDrilldownTarget) => void;
  onAskAndClose: (question: string) => void;
  onClose: () => void;
}) {
  const crossRows = useMemo(() => {
    if (statsData === null) return [];
    const grouped = new Map<
      string,
      {
        institutionId: number;
        institutionName: string;
        departmentName: string;
        male: number;
        female: number;
        total: number;
      }
    >();
    for (const row of statsData.breakdown) {
      const key = `${row.institution_id}::${row.department_name}`;
      const existing = grouped.get(key) ?? {
        institutionId: row.institution_id,
        institutionName: row.institution_name,
        departmentName: row.department_name,
        male: 0,
        female: 0,
        total: 0,
      };
      if (row.gender === '男') existing.male += row.count;
      else existing.female += row.count;
      existing.total += row.count;
      grouped.set(key, existing);
    }
    return [...grouped.values()].sort((a, b) => b.total - a.total);
  }, [statsData]);

  if (statsLoading) return <CardSkeleton />;
  if (statsData === null || statsData.event === null || statsData.totals === null) {
    return <CardState icon="alert" text={statsMessage || '暂无统计数据'} />;
  }

  const ev = statsData.event;
  const totals = statsData.totals;
  const phase = resolveEventPhase(ev);
  const ratePct = totals.quota > 0
    ? Math.min(100, Math.round((totals.registrations / totals.quota) * 1000) / 10)
    : 0;
  const male = statsData.gender?.male ?? 0;
  const female = statsData.gender?.female ?? 0;
  const genderTotal = male + female;
  const malePct = genderTotal > 0 ? Math.round((male / genderTotal) * 100) : 0;
  const femalePct = genderTotal > 0 ? 100 - malePct : 0;
  const maxDaily = statsData.daily.reduce((m, d) => Math.max(m, d.count), 1);
  const totalAge = statsData.age_groups.reduce((s, g) => s + g.count, 0);
  const maxAge = statsData.age_groups.reduce((m, g) => Math.max(m, g.count), 1);
  const description = detailEvent?.id === ev.id && detailEvent.description.trim()
    ? detailEvent.description.trim()
    : null;

  return (
    <>
      <div className={tjStyles.evCard}>
        <div className={tjStyles.evCardTop}>
          <b>{ev.title}</b>
          <span className={phaseClassName(phase.tone)}>{phase.label}</span>
          <span className={tjStyles.evWindow}>
            {fmtFullDatetime(ev.start_at)} ~ {fmtFullDatetime(ev.end_at)}
          </span>
        </div>
        {description !== null ? <p className={tjStyles.evCardDesc}>{description}</p> : null}
      </div>

      <div className={tjStyles.drawerKpi4}>
        <div className={`${tjStyles.hbox} ${tjStyles.hboxFocusStatic}`}>
          <div className={tjStyles.hlbl}><span>已报名</span></div>
          <div className={tjStyles.hval}>
            <b className="wb-num">{fmtNum(totals.registrations)}</b>
            <span>人</span>
          </div>
        </div>
        <div className={`${tjStyles.hbox} ${tjStyles.hboxStatic}`}>
          <div className={tjStyles.hlbl}><span>总名额</span></div>
          <div className={tjStyles.hval}>
            <b className="wb-num">{fmtNum(totals.quota)}</b>
            <span>人</span>
          </div>
        </div>
        <div className={`${tjStyles.hbox} ${tjStyles.hboxStatic}`}>
          <div className={tjStyles.hlbl}><span>剩余名额</span></div>
          <div className={tjStyles.hval}>
            <b className="wb-num">{fmtNum(totals.remaining)}</b>
            <span>人</span>
          </div>
        </div>
        <div className={`${tjStyles.hbox} ${tjStyles.hboxStatic}`}>
          <div className={tjStyles.hlbl}><span>今日新增</span></div>
          <div className={tjStyles.hval}>
            <b className="wb-num">{totals.today > 0 ? `+${fmtNum(totals.today)}` : '0'}</b>
            <span>人</span>
          </div>
        </div>
      </div>

      {statsData.daily.length > 0 ? (
        <>
          <p className={`${tjStyles.drawerSectionTitle} ${tjStyles.drawerSectionTitleFirst}`}>
            每日报名走势（共 {statsData.daily.length} 天）
          </p>
          <div className={tjStyles.dailyBars}>
            {statsData.daily.map((d, idx) => {
              const isTodayBar = idx === statsData.daily.length - 1 && totals.today > 0;
              const h = d.count > 0 ? Math.max(6, Math.round((d.count / maxDaily) * 64)) : 3;
              return (
                <div
                  className={isTodayBar ? `${tjStyles.dcol} ${tjStyles.dcolToday}` : tjStyles.dcol}
                  key={d.date}
                  title={`${d.date}：新增 ${fmtNum(d.count)} 人`}
                >
                  <span className={tjStyles.dnum}>{d.count}</span>
                  <div className={tjStyles.dbarTrack}>
                    <div
                      className={d.count > 0 ? tjStyles.dbar : `${tjStyles.dbar} ${tjStyles.dbarZero}`}
                      style={{ height: `${h}px` }}
                    />
                  </div>
                </div>
              );
            })}
          </div>
          <div className={tjStyles.dx}>
            {statsData.daily.map((d, idx) => {
              const isTodayBar = idx === statsData.daily.length - 1 && totals.today > 0;
              return (
                <span className={isTodayBar ? tjStyles.dxToday : undefined} key={d.date}>
                  {d.date.slice(5)}
                </span>
              );
            })}
          </div>
        </>
      ) : null}

      <p className={tjStyles.drawerSectionTitle}>
        各体检机构名额与地址（点击机构查看名单）
      </p>
      <div className={tjStyles.drawerTableWrap}>
        <table className={tjStyles.drawerTable}>
          <thead>
            <tr>
              <th>机构名称 / 地址与备注</th>
              <th>已报</th>
              <th>名额</th>
              <th>剩余</th>
            </tr>
          </thead>
          <tbody>
            {statsData.institutions.map((inst) => {
              const meta = instDetailById.get(inst.id);
              return (
                <tr key={inst.id}>
                  <td>
                    <button
                      className={tjStyles.linkBtn}
                      onClick={() => onChangeTarget({
                        kind: 'institution',
                        eventId: ev.id,
                        institutionId: inst.id,
                        institutionName: inst.name,
                        portalUrl,
                      })}
                      type="button"
                    >
                      {inst.name}
                    </button>
                    {meta?.address || meta?.note ? (
                      <div className={tjStyles.tableSub}>
                        {[meta.address, meta.note].filter(Boolean).join(' · ')}
                      </div>
                    ) : null}
                  </td>
                  <td><b>{fmtNum(inst.count)}</b></td>
                  <td>{fmtNum(inst.quota)}</td>
                  <td>{renderQuotaPill(inst.quota, inst.remaining)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {genderTotal > 0 || statsData.age_groups.length > 0 ? (
        <>
          <p className={tjStyles.drawerSectionTitle}>
            性别与年龄段分布（总进度 {ratePct.toFixed(1)}%）
          </p>
          <div className={`${tjStyles.demoBox} ${tjStyles.demoBoxStatic}`}>
            <div className={tjStyles.genderBar}>
              <div className={tjStyles.genderMale} style={{ width: `${malePct}%` }} />
              <div className={tjStyles.genderFemale} style={{ width: `${femalePct}%` }} />
            </div>
            <div className={tjStyles.demoTop}>
              <span className={tjStyles.maleDot}>男 {fmtNum(male)} 人（{malePct}%）</span>
              <span className={tjStyles.femaleDot}>女 {fmtNum(female)} 人（{femalePct}%）</span>
            </div>
          </div>
          {statsData.age_groups.length > 0 ? (
            <div className={tjStyles.ageList}>
              {statsData.age_groups.map((g) => {
                const pct = g.count > 0 ? Math.max(4, Math.round((g.count / maxAge) * 100)) : 0;
                const share = totalAge > 0 ? Math.round((g.count / totalAge) * 100) : 0;
                return (
                  <div className={tjStyles.ageRow} key={g.label}>
                    <span className={tjStyles.ageLabel}>{g.label}</span>
                    <div className={tjStyles.ageTrack}>
                      <div className={tjStyles.ageFill} style={{ width: `${pct}%` }} />
                    </div>
                    <span className={tjStyles.ageNum}>
                      {fmtNum(g.count)} 人（{share}%）
                    </span>
                  </div>
                );
              })}
            </div>
          ) : null}
        </>
      ) : null}

      {crossRows.length > 0 ? (
        <>
          <p className={tjStyles.drawerSectionTitle}>
            机构 × 部门交叉明细（共 {crossRows.length} 组）
          </p>
          <div className={tjStyles.drawerTableWrap}>
            <table className={tjStyles.drawerTable}>
              <thead>
                <tr>
                  <th>体检机构 · 部门</th>
                  <th>男</th>
                  <th>女</th>
                  <th>合计</th>
                </tr>
              </thead>
              <tbody>
                {crossRows.map((row) => (
                  <tr key={`${row.institutionId}-${row.departmentName}`}>
                    <td>
                      <button
                        className={tjStyles.linkBtn}
                        onClick={() => onChangeTarget({
                          kind: 'registrations',
                          eventId: ev.id,
                          institutionId: row.institutionId,
                          institutionName: row.institutionName,
                          departmentName: row.departmentName,
                          title: `${row.institutionName} · ${row.departmentName}`,
                          portalUrl,
                        })}
                        type="button"
                      >
                        {row.institutionName} · {row.departmentName}
                      </button>
                    </td>
                    <td>{fmtNum(row.male)}</td>
                    <td>{fmtNum(row.female)}</td>
                    <td><b>{fmtNum(row.total)}</b></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}

      <div className={tjStyles.drawerBottomBar}>
        <button
          className="wb-btn wb-btn-primary wb-btn-sm"
          onClick={() => onAskAndClose(
            `分析「${ev.title}」的体检报名进度，列出剩余名额最紧张的机构和暂未报名的部门。`,
          )}
          type="button"
        >
          <Icon name="sparkle" size={14} />
          问 AI 总结体检进度
        </button>
        <button
          className="wb-btn wb-btn-sm"
          onClick={() => onChangeTarget({
            kind: 'registrations',
            eventId: ev.id,
            title: `${ev.title} · 全部报名名单`,
            portalUrl,
          })}
          type="button"
        >
          查看完整报名名单
        </button>
        <span className={tjStyles.drawerSpacer} />
        <button className="wb-btn wb-btn-sm" onClick={onClose} type="button">
          关闭
        </button>
      </div>
    </>
  );
}

function TijianInstitutionDrawerBody({
  target,
  ev,
  statsData,
  instDetail,
  metaLoading,
  metaError,
  onRetryMeta,
  portalUrl,
  onChangeTarget,
  onAskAndClose,
  onClose,
}: {
  target: Extract<TijianDrilldownTarget, { kind: 'institution' }>;
  ev: TijianEventSummary | null;
  statsData: TijianStatsResult | null;
  instDetail: TijianInstitutionItem | undefined;
  metaLoading: boolean;
  metaError: string | null;
  onRetryMeta: () => void;
  portalUrl: string | null;
  onChangeTarget: (next: TijianDrilldownTarget) => void;
  onAskAndClose: (question: string) => void;
  onClose: () => void;
}) {
  const authGen = useAuthStore((s) => s.generation);
  const [page, setPage] = useState(1);
  const [retryTick, setRetryTick] = useState(0);
  const [regsLoading, setRegsLoading] = useState(true);
  const [regsError, setRegsError] = useState<string | null>(null);
  const [regsData, setRegsData] = useState<TijianRegistrationsResult | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const reqGen = authGen;
    setRegsLoading(true);
    setRegsError(null);
    void searchDeskTijianRegistrations(
      {
        event_id: target.eventId ?? undefined,
        institution_id: target.institutionId,
        page,
        page_size: 20,
      },
      controller.signal,
    )
      .then((res) => {
        if (controller.signal.aborted || useAuthStore.getState().generation !== reqGen) return;
        if (res.status !== 'ok') {
          setRegsError(res.message || '读取报名名单失败');
          setRegsData(null);
        } else {
          setRegsData(res);
        }
      })
      .catch(() => {
        if (controller.signal.aborted || useAuthStore.getState().generation !== reqGen) return;
        setRegsError('读取报名名单失败');
        setRegsData(null);
      })
      .finally(() => {
        if (!controller.signal.aborted && useAuthStore.getState().generation === reqGen) {
          setRegsLoading(false);
        }
      });
    return () => {
      controller.abort();
    };
  }, [authGen, target.eventId, target.institutionId, page, retryTick]);

  const fallback = statsData?.institutions.find((i) => i.id === target.institutionId);
  const count: number | null = instDetail?.count ?? fallback?.count ?? null;
  const quota: number | null = instDetail?.quota ?? fallback?.quota ?? null;
  const remaining: number | null = instDetail?.remaining ?? fallback?.remaining ?? null;
  const hasCounts = count !== null || quota !== null || remaining !== null;
  const level: QuotaLevel | null = quota !== null && remaining !== null
    ? quotaLevel(quota, remaining)
    : null;
  const pct = count !== null && quota !== null && quota > 0
    ? Math.min(100, Math.round((count / quota) * 1000) / 10)
    : null;

  const deptRows = useMemo(() => {
    if (statsData === null) return [];
    const grouped = new Map<string, { name: string; male: number; female: number; total: number }>();
    for (const row of statsData.breakdown) {
      if (row.institution_id !== target.institutionId) continue;
      const existing = grouped.get(row.department_name) ?? {
        name: row.department_name,
        male: 0,
        female: 0,
        total: 0,
      };
      if (row.gender === '男') existing.male += row.count;
      else existing.female += row.count;
      existing.total += row.count;
      grouped.set(row.department_name, existing);
    }
    return [...grouped.values()].sort((a, b) => b.total - a.total);
  }, [statsData, target.institutionId]);

  return (
    <>
      <div className={tjStyles.drawerHeadMeta}>
        <button
          className={tjStyles.linkBtn}
          onClick={() => onChangeTarget({ kind: 'stats', eventId: target.eventId, portalUrl })}
          type="button"
        >
          ← 返回统计总览
        </button>
        {ev ? <span>· {ev.title}</span> : null}
      </div>

      {instDetail?.address || instDetail?.note ? (
        <div className={tjStyles.infoBox}>
          {instDetail.address ? (
            <div className={tjStyles.infoBoxRow}>
              <b>机构地址：</b>{instDetail.address}
            </div>
          ) : null}
          {instDetail.note ? (
            <div className={tjStyles.infoBoxRow}>
              <b>温馨提示：</b>{instDetail.note}
            </div>
          ) : null}
        </div>
      ) : null}

      {!hasCounts && metaLoading ? (
        <CardSkeleton />
      ) : !hasCounts && metaError !== null ? (
        <CardState
          action={(
            <button className="wb-btn wb-btn-sm" onClick={onRetryMeta} type="button">
              重试
            </button>
          )}
          icon="alert"
          text={metaError}
        />
      ) : (
        <>
          <div className={tjStyles.drawerKpi3}>
            <div className={`${tjStyles.hbox} ${tjStyles.hboxFocusStatic}`}>
              <div className={tjStyles.hlbl}><span>已报名</span></div>
              <div className={tjStyles.hval}>
                <b className="wb-num">{fmtNum(count)}</b>
                {count !== null ? <span>人</span> : null}
              </div>
            </div>
            <div className={`${tjStyles.hbox} ${tjStyles.hboxStatic}`}>
              <div className={tjStyles.hlbl}><span>总名额</span></div>
              <div className={tjStyles.hval}>
                <b className="wb-num">{fmtNum(quota)}</b>
                {quota !== null ? <span>人</span> : null}
              </div>
            </div>
            <div className={`${tjStyles.hbox} ${tjStyles.hboxStatic}`}>
              <div className={tjStyles.hlbl}><span>剩余</span></div>
              <div className={tjStyles.hval}>
                <b className="wb-num">
                  {level === 'unassigned'
                    ? '未分配名额'
                    : level === 'full'
                      ? '已满'
                      : fmtNum(remaining)}
                </b>
                {level === 'ok' || level === 'warn' ? <span>名额</span> : null}
              </div>
            </div>
          </div>

          {pct !== null && level !== null ? (
            <div className={tjStyles.ratio}>
              <span>机构占用率</span>
              <span className={tjStyles.ratioTrack}>
                <i
                  className={
                    level === 'full'
                      ? tjStyles.ratioFillFull
                      : level === 'warn'
                        ? tjStyles.ratioFillWarn
                        : tjStyles.ratioFillOk
                  }
                  style={{ width: `${pct}%` }}
                />
              </span>
              <span className="wb-num">{pct.toFixed(1)}%</span>
            </div>
          ) : null}
        </>
      )}

      {deptRows.length > 0 ? (
        <>
          <p className={tjStyles.drawerSectionTitle}>各部门在该机构报名分布</p>
          <div className={tjStyles.drawerTableWrap}>
            <table className={tjStyles.drawerTable}>
              <thead>
                <tr>
                  <th>部门</th>
                  <th>男</th>
                  <th>女</th>
                  <th>合计</th>
                </tr>
              </thead>
              <tbody>
                {deptRows.map((row) => (
                  <tr key={row.name}>
                    <td>
                      <button
                        className={tjStyles.linkBtn}
                        onClick={() => onChangeTarget({
                          kind: 'registrations',
                          eventId: ev?.id ?? target.eventId,
                          institutionId: target.institutionId,
                          institutionName: target.institutionName,
                          departmentName: row.name,
                          title: `${target.institutionName} · ${row.name}`,
                          portalUrl,
                        })}
                        type="button"
                      >
                        {row.name}
                      </button>
                    </td>
                    <td>{fmtNum(row.male)}</td>
                    <td>{fmtNum(row.female)}</td>
                    <td><b>{fmtNum(row.total)}</b></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}

      <p className={tjStyles.drawerSectionTitle}>
        该机构报名名单{regsData ? `（共 ${fmtNum(regsData.total)} 人）` : ''}
      </p>

      {regsLoading ? (
        <CardSkeleton />
      ) : regsError !== null ? (
        <CardState
          action={(
            <button
              className="wb-btn wb-btn-sm"
              onClick={() => setRetryTick((t) => t + 1)}
              type="button"
            >
              重试
            </button>
          )}
          icon="alert"
          text={regsError}
        />
      ) : regsData === null || regsData.items.length === 0 ? (
        <p className={tjStyles.emptyHint}>该机构暂无报名记录。</p>
      ) : (
        <>
          <div className={tjStyles.drawerTableWrap}>
            <table className={tjStyles.drawerTable}>
              <thead>
                <tr>
                  <th>姓名</th>
                  <th>性别/年龄</th>
                  <th>部门</th>
                  <th>身份证（脱敏）</th>
                  <th>来源</th>
                </tr>
              </thead>
              <tbody>
                {regsData.items.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <button
                        className={tjStyles.linkBtn}
                        onClick={() => onChangeTarget({
                          kind: 'person',
                          eventId: target.eventId,
                          person: item,
                          portalUrl,
                        })}
                        type="button"
                      >
                        {item.name}
                      </button>
                    </td>
                    <td>{item.gender} · {item.age}</td>
                    <td>{item.department_name}</td>
                    <td>{item.id_card_masked}</td>
                    <td>{item.source === 'admin' ? '后台' : '自助'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {regsData.total > regsData.page_size ? (
            <div className={tjStyles.pager}>
              <span className="wb-num">
                第 {regsData.page} / {Math.max(1, Math.ceil(regsData.total / regsData.page_size))} 页 · 共 {fmtNum(regsData.total)} 条
              </span>
              <span className={tjStyles.pagerBtns}>
                <button
                  className="wb-btn wb-btn-sm"
                  disabled={page <= 1 || regsLoading}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  type="button"
                >
                  上一页
                </button>
                <button
                  className="wb-btn wb-btn-sm"
                  disabled={page * regsData.page_size >= regsData.total || regsLoading}
                  onClick={() => setPage((p) => p + 1)}
                  type="button"
                >
                  下一页
                </button>
              </span>
            </div>
          ) : null}
        </>
      )}

      <div className={tjStyles.drawerBottomBar}>
        <button
          className="wb-btn wb-btn-primary wb-btn-sm"
          onClick={() => onAskAndClose(`查一下「${target.institutionName}」的报名名单和各部门分布。`)}
          type="button"
        >
          <Icon name="sparkle" size={14} />
          问 AI 该机构情况
        </button>
        <span className={tjStyles.drawerSpacer} />
        <button className="wb-btn wb-btn-sm" onClick={onClose} type="button">
          关闭
        </button>
      </div>
    </>
  );
}

function TijianRegistrationsDrawerBody({
  target,
  ev,
  statsData,
  portalUrl,
  onChangeTarget,
  onAskAndClose,
  onClose,
}: {
  target: Extract<TijianDrilldownTarget, { kind: 'registrations' }>;
  ev: TijianEventSummary | null;
  statsData: TijianStatsResult | null;
  portalUrl: string | null;
  onChangeTarget: (next: TijianDrilldownTarget) => void;
  onAskAndClose: (question: string) => void;
  onClose: () => void;
}) {
  const authGen = useAuthStore((s) => s.generation);
  const [page, setPage] = useState(1);
  const [retryTick, setRetryTick] = useState(0);
  const [filterDept, setFilterDept] = useState(target.departmentName ?? '');
  const [filterInstId, setFilterInstId] = useState<number | ''>(target.institutionId ?? '');
  const [filterGender, setFilterGender] = useState<TijianGender | ''>(target.gender ?? '');
  const [filterKeyword, setFilterKeyword] = useState(target.keyword ?? '');
  const [appliedKeyword, setAppliedKeyword] = useState(target.keyword ?? '');
  const [regsLoading, setRegsLoading] = useState(true);
  const [regsError, setRegsError] = useState<string | null>(null);
  const [regsData, setRegsData] = useState<TijianRegistrationsResult | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const reqGen = authGen;
    setRegsLoading(true);
    setRegsError(null);
    void searchDeskTijianRegistrations(
      {
        event_id: target.eventId ?? undefined,
        institution_id: typeof filterInstId === 'number' ? filterInstId : undefined,
        department_name: filterDept || undefined,
        gender: filterGender || undefined,
        keyword: appliedKeyword || undefined,
        page,
        page_size: 20,
      },
      controller.signal,
    )
      .then((res) => {
        if (controller.signal.aborted || useAuthStore.getState().generation !== reqGen) return;
        if (res.status !== 'ok') {
          setRegsError(res.message || '读取报名名单失败');
          setRegsData(null);
        } else {
          setRegsData(res);
        }
      })
      .catch(() => {
        if (controller.signal.aborted || useAuthStore.getState().generation !== reqGen) return;
        setRegsError('读取报名名单失败');
        setRegsData(null);
      })
      .finally(() => {
        if (!controller.signal.aborted && useAuthStore.getState().generation === reqGen) {
          setRegsLoading(false);
        }
      });
    return () => {
      controller.abort();
    };
  }, [authGen, target.eventId, filterInstId, filterDept, filterGender, appliedKeyword, page, retryTick]);

  const selectedZeroDept = filterDept !== ''
    && statsData?.departments.find((d) => d.name === filterDept)?.count === 0;

  return (
    <>
      <div className={tjStyles.drawerHeadMeta}>
        <button
          className={tjStyles.linkBtn}
          onClick={() => onChangeTarget({ kind: 'stats', eventId: target.eventId, portalUrl })}
          type="button"
        >
          ← 返回统计总览
        </button>
        {ev ? <span>· {ev.title}</span> : null}
      </div>

      <form
        className={tjStyles.filterBar}
        onSubmit={(e) => {
          e.preventDefault();
          setPage(1);
          setAppliedKeyword(filterKeyword.trim());
        }}
      >
        <select
          aria-label="按机构筛选"
          className={tjStyles.filterSelect}
          onChange={(e) => {
            const v = e.target.value;
            setFilterInstId(v ? Number(v) : '');
            setPage(1);
          }}
          value={filterInstId}
        >
          <option value="">全部机构</option>
          {(statsData?.institutions ?? []).map((inst) => (
            <option key={inst.id} value={inst.id}>
              {inst.name}
            </option>
          ))}
        </select>

        <select
          aria-label="按部门筛选"
          className={tjStyles.filterSelect}
          onChange={(e) => {
            setFilterDept(e.target.value);
            setPage(1);
          }}
          value={filterDept}
        >
          <option value="">全部部门</option>
          {(statsData?.departments ?? []).map((d) => (
            <option key={d.name} value={d.name}>
              {d.name}（{d.count}）
            </option>
          ))}
        </select>

        <select
          aria-label="按性别筛选"
          className={tjStyles.filterSelect}
          onChange={(e) => {
            const v = e.target.value;
            setFilterGender(v === '男' || v === '女' ? v : '');
            setPage(1);
          }}
          value={filterGender}
        >
          <option value="">全部性别</option>
          <option value="男">男</option>
          <option value="女">女</option>
        </select>

        <input
          aria-label="姓名、手机号或身份证关键词"
          autoComplete="off"
          className={tjStyles.filterInput}
          maxLength={64}
          onChange={(e) => setFilterKeyword(e.target.value)}
          placeholder="姓名 / 手机 / 身份证"
          type="text"
          value={filterKeyword}
        />
        <button className="wb-btn wb-btn-primary wb-btn-sm" type="submit">
          筛选
        </button>
      </form>

      {selectedZeroDept ? (
        <div className={tjStyles.zeroDeptNote}>
          <b>「{filterDept}」当前报名 0 人：</b>该部门尚无职工提交体检报名。
        </div>
      ) : null}

      {regsLoading ? (
        <CardSkeleton />
      ) : regsError !== null ? (
        <CardState
          action={(
            <button
              className="wb-btn wb-btn-sm"
              onClick={() => setRetryTick((t) => t + 1)}
              type="button"
            >
              重试
            </button>
          )}
          icon="alert"
          text={regsError}
        />
      ) : regsData === null || regsData.items.length === 0 ? (
        <p className={tjStyles.emptyHint}>当前筛选条件下暂无报名记录。</p>
      ) : (
        <>
          <div className={tjStyles.drawerTableWrap}>
            <table className={tjStyles.drawerTable}>
              <thead>
                <tr>
                  <th>姓名</th>
                  <th>性别/年龄</th>
                  <th>部门</th>
                  <th>体检机构</th>
                  <th>身份证（脱敏）</th>
                </tr>
              </thead>
              <tbody>
                {regsData.items.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <button
                        className={tjStyles.linkBtn}
                        onClick={() => onChangeTarget({
                          kind: 'person',
                          eventId: target.eventId,
                          person: item,
                          portalUrl,
                        })}
                        type="button"
                      >
                        {item.name}
                      </button>
                    </td>
                    <td>{item.gender} · {item.age}</td>
                    <td>{item.department_name}</td>
                    <td>{item.institution_name}</td>
                    <td>{item.id_card_masked}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className={tjStyles.pager}>
            <span className="wb-num">
              第 {regsData.page} / {Math.max(1, Math.ceil(regsData.total / regsData.page_size))} 页 · 共 {fmtNum(regsData.total)} 条
            </span>
            <span className={tjStyles.pagerBtns}>
              <button
                className="wb-btn wb-btn-sm"
                disabled={page <= 1 || regsLoading}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                type="button"
              >
                上一页
              </button>
              <button
                className="wb-btn wb-btn-sm"
                disabled={page * regsData.page_size >= regsData.total || regsLoading}
                onClick={() => setPage((p) => p + 1)}
                type="button"
              >
                下一页
              </button>
            </span>
          </div>
        </>
      )}

      <div className={tjStyles.drawerBottomBar}>
        <button
          className="wb-btn wb-btn-primary wb-btn-sm"
          onClick={() => {
            const selectedInstName = typeof filterInstId === 'number'
              ? (statsData?.institutions.find((i) => i.id === filterInstId)?.name
                ?? (target.institutionId === filterInstId ? target.institutionName : undefined))
              : undefined;
            const scopeParts: string[] = [];
            if (selectedInstName) scopeParts.push(`「${selectedInstName}」`);
            if (filterDept) scopeParts.push(`「${filterDept}」`);
            if (filterGender) scopeParts.push(`${filterGender}性`);
            onAskAndClose(
              scopeParts.length > 0
                ? `统计一下${scopeParts.join('、')}在本次职工体检中的报名人员及分布情况。`
                : '查一下本次职工体检的整体报名进度和各部门情况。',
            );
          }}
          type="button"
        >
          <Icon name="sparkle" size={14} />
          问 AI 分析名单
        </button>
        <span className={tjStyles.drawerSpacer} />
        <button className="wb-btn wb-btn-sm" onClick={onClose} type="button">
          关闭
        </button>
      </div>
    </>
  );
}

function TijianPersonDrawerBody({
  target,
  ev,
  instDetail,
  portalUrl,
  onChangeTarget,
  onAskAndClose,
  onClose,
}: {
  target: Extract<TijianDrilldownTarget, { kind: 'person' }>;
  ev: TijianEventSummary | null;
  instDetail: TijianInstitutionItem | undefined;
  portalUrl: string | null;
  onChangeTarget: (next: TijianDrilldownTarget) => void;
  onAskAndClose: (question: string) => void;
  onClose: () => void;
}) {
  const [revealPhone, setRevealPhone] = useState(false);
  const { person } = target;
  const instSub = [instDetail?.address, instDetail?.note].filter(Boolean).join(' · ');

  return (
    <>
      <div className={tjStyles.drawerHeadMeta}>
        <button
          className={tjStyles.linkBtn}
          onClick={() => onChangeTarget({
            kind: 'registrations',
            eventId: ev?.id ?? target.eventId,
            departmentName: person.department_name,
            title: `${person.department_name} · 报名名单`,
            portalUrl,
          })}
          type="button"
        >
          ← 查看同部门名单
        </button>
        <span>·</span>
        <button
          className={tjStyles.linkBtn}
          onClick={() => onChangeTarget({
            kind: 'institution',
            eventId: ev?.id ?? target.eventId,
            institutionId: person.institution_id,
            institutionName: person.institution_name,
            portalUrl,
          })}
          type="button"
        >
          查看机构详情
        </button>
      </div>

      <dl className={tjStyles.kvList}>
        <div className={tjStyles.kvItem}>
          <dt>姓名</dt>
          <dd>{person.name}</dd>
        </div>
        <div className={tjStyles.kvItem}>
          <dt>性别 / 年龄</dt>
          <dd className="wb-num">{person.gender} · {person.age} 岁</dd>
        </div>
        <div className={tjStyles.kvItem}>
          <dt>所属部门</dt>
          <dd>{person.department_name}</dd>
        </div>
        <div className={tjStyles.kvItem}>
          <dt>体检机构</dt>
          <dd>
            <span className={tjStyles.kvStack}>
              <span>{person.institution_name}</span>
              {instSub ? <small className={tjStyles.kvSub}>{instSub}</small> : null}
            </span>
          </dd>
        </div>
        <div className={tjStyles.kvItem}>
          <dt>身份证号（脱敏）</dt>
          <dd className="wb-num">{person.id_card_masked}</dd>
        </div>
        <div className={tjStyles.kvItem}>
          <dt>联系电话</dt>
          <dd className="wb-num">
            <span>
              {revealPhone ? (person.phone || '—') : maskPhoneDisplay(person.phone)}
            </span>
            {person.phone ? (
              <button
                className="wb-btn wb-btn-sm"
                onClick={() => setRevealPhone((v) => !v)}
                type="button"
              >
                {revealPhone ? '隐藏' : '查看'}
              </button>
            ) : null}
          </dd>
        </div>
        <div className={tjStyles.kvItem}>
          <dt>报名来源</dt>
          <dd>{person.source === 'admin' ? '后台录入' : '自助报名'}</dd>
        </div>
        <div className={tjStyles.kvItem}>
          <dt>报名时间</dt>
          <dd className="wb-num">{fmtFullDatetime(person.created_at)}</dd>
        </div>
      </dl>

      <div className={tjStyles.drawerBottomBar}>
        <button
          className="wb-btn wb-btn-primary wb-btn-sm"
          onClick={() => onAskAndClose(`查一下「${person.department_name}」在本次体检中的整体报名情况和所选机构分布。`)}
          type="button"
        >
          <Icon name="sparkle" size={14} />
          问 AI 该部门报名分布
        </button>
        <span className={tjStyles.drawerSpacer} />
        <button className="wb-btn wb-btn-sm" onClick={onClose} type="button">
          关闭
        </button>
      </div>
    </>
  );
}

/** 职工体检滑出抽屉：统计总览 / 机构详情 / 报名名单 / 个人详情。 */
export function TijianDrilldownDrawer({
  target,
  onChangeTarget,
  onClose,
  onAsk,
}: {
  target: TijianDrilldownTarget | null;
  onChangeTarget: (next: TijianDrilldownTarget) => void;
  onClose: () => void;
  onAsk: Ask;
}) {
  const unconfirmed = useIdentityUnconfirmed();
  const visible = target !== null && !unconfirmed;
  const eventId = target?.eventId ?? null;
  const statsQuery = useDeskTijianStats(eventId, visible);
  const detailQuery = useDeskTijianEventDetail(eventId, visible);

  const statsData = statsQuery.data?.status === 'ok' ? statsQuery.data : null;
  const detailData = detailQuery.data?.status === 'ok' ? detailQuery.data : null;
  const ev = statsData?.event ?? detailData?.event ?? null;
  const portalUrl = target?.portalUrl ?? statsData?.portal_url ?? detailData?.portal_url ?? null;

  const instDetailById = useMemo(() => {
    const map = new Map<number, TijianInstitutionItem>();
    if (detailData) {
      for (const inst of detailData.institutions) map.set(inst.id, inst);
    }
    return map;
  }, [detailData]);

  const titleNode = !visible ? '' : target.kind === 'stats' ? (
    <div className={styles.drawerTitle}>
      <span>职工体检 · 统计总览</span>
      {ev ? <small>{ev.title}</small> : null}
    </div>
  ) : target.kind === 'institution' ? (
    <div className={styles.drawerTitle}>
      <span>{target.institutionName}</span>
      <small>体检机构详情</small>
    </div>
  ) : target.kind === 'person' ? (
    <div className={styles.drawerTitle}>
      <span>{target.person.name}</span>
      <small>个人报名详情</small>
    </div>
  ) : (
    <div className={styles.drawerTitle}>
      <span>{target.title || (ev ? `${ev.title} · 报名名单` : '报名名单')}</span>
      <small>职工体检名单</small>
    </div>
  );

  const askAndClose = (question: string) => {
    onAsk(question, buildDeskChatContext({ card_id: 'tj_exam', event_id: ev?.id ?? eventId }));
    onClose();
  };

  return (
    <Drawer
      destroyOnHidden
      extra={visible ? (
        <div className={styles.drawerActions}>
          <TijianPortalLink url={portalUrl} />
          <button className="wb-btn wb-btn-sm" onClick={onClose} type="button">
            关闭
          </button>
        </div>
      ) : null}
      onClose={onClose}
      open={visible}
      size={600}
      title={titleNode}
    >
      {!visible ? null : target.kind === 'person' ? (
        <TijianPersonDrawerBody
          ev={ev}
          instDetail={instDetailById.get(target.person.institution_id)}
          key={`person-${target.person.id}`}
          onAskAndClose={askAndClose}
          onChangeTarget={onChangeTarget}
          onClose={onClose}
          portalUrl={portalUrl}
          target={target}
        />
      ) : target.kind === 'stats' ? (
        <TijianStatsDrawerBody
          detailEvent={detailData?.event ?? null}
          instDetailById={instDetailById}
          onAskAndClose={askAndClose}
          onChangeTarget={onChangeTarget}
          onClose={onClose}
          portalUrl={portalUrl}
          statsData={statsData}
          statsLoading={statsQuery.isPending}
          statsMessage={statsQuery.data?.message ?? null}
        />
      ) : target.kind === 'institution' ? (
        (() => {
          const instDetail = instDetailById.get(target.institutionId);
          const hasInstMeta = instDetail !== undefined
            || statsData?.institutions.some((i) => i.id === target.institutionId) === true;
          const metaLoading = !hasInstMeta && (statsQuery.isPending || detailQuery.isPending);
          const metaError = !hasInstMeta && !metaLoading
            ? (detailQuery.isError || statsQuery.isError
                ? '暂时无法读取机构名额信息'
                : detailQuery.data !== undefined && detailQuery.data.status !== 'ok'
                  ? (detailQuery.data.message || '暂时无法读取机构名额信息')
                  : statsQuery.data !== undefined && statsQuery.data.status !== 'ok'
                    ? (statsQuery.data.message || '暂时无法读取机构名额信息')
                    : null)
            : null;
          return (
            <TijianInstitutionDrawerBody
              ev={ev}
              instDetail={instDetail}
              key={`inst-${target.eventId ?? 'cur'}-${target.institutionId}`}
              metaError={metaError}
              metaLoading={metaLoading}
              onAskAndClose={askAndClose}
              onChangeTarget={onChangeTarget}
              onClose={onClose}
              onRetryMeta={() => {
                void statsQuery.refetch();
                void detailQuery.refetch();
              }}
              portalUrl={portalUrl}
              statsData={statsData}
              target={target}
            />
          );
        })()
      ) : (
        <TijianRegistrationsDrawerBody
          ev={ev}
          key={`regs-${target.eventId ?? 'cur'}-${target.institutionId ?? ''}-${target.departmentName ?? ''}-${target.gender ?? ''}-${target.keyword ?? ''}`}
          onAskAndClose={askAndClose}
          onChangeTarget={onChangeTarget}
          onClose={onClose}
          portalUrl={portalUrl}
          statsData={statsData}
          target={target}
        />
      )}
    </Drawer>
  );
}
