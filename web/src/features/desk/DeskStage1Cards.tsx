import { useEffect, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import type { DeskOAStatus, OAPendingDocumentItem } from '../../api/desk';
import { ApiError } from '../../api/mutator';
import {
  createSystemEntry,
  getSystemEntryAvailability,
  systemEntryErrorMessage,
} from '../../api/systemEntry';
import type { U8CaptchaAnswer } from '../../api/systemEntry';
import { oaLinkNavigation, oaWorkbenchNavigation } from '../../contracts/runtimeProjection';
import { getBindingApiV1CredentialBindingsTargetSystemGet as getBinding } from '../../generated/credential-bindings/credential-bindings';
import { Icon } from '../../shared/ui/Icon';
import { SYSTEMS, openSystem, systemHref } from '../../shared/systems/systems';
import type { BusinessSystem } from '../../shared/systems/systems';
import { SystemLight } from '../../shared/systems/SystemStatus';
import { U8EntryCaptcha } from '../../shared/systems/U8Captcha';
import { useZhywBinding } from '../../shared/systems/zhywBindingState';
import { useAuthStore } from '../../stores/authStore';
import {
  countOaItems,
  formatClock,
  groupByDue,
  recentOaItems,
  useDeskOaPendingDocuments,
  useDeskOaSystemMessages,
  useMinuteNow,
  useOpenWork,
} from './deskData';
import type { OldNotificationsSnapshot } from './deskData';
import {
  CardSkeleton,
  CardState,
  DeskCard,
  QueryBody,
} from './deskCardPrimitives';
import type { CardProps } from './deskCardPrimitives';
import { formatShortDate, formatTimestampShort } from './deskFormatters';
import styles from './Desk.module.css';

function workObjectHref(id: string): string {
  return `/work-objects?work_object_id=${encodeURIComponent(id)}`;
}

function oaErrorState(
  status: Exclude<DeskOAStatus, 'ok'>,
  message: string | null,
  onRetry: () => void,
  contextLabel: string,
): ReactNode {
  if (status === 'unbound' || status === 'expired') {
    return (
      <CardState
        action={<Link className="wb-btn wb-btn-sm" to="/settings/bindings">绑定账号</Link>}
        icon="lock"
        note={`绑定后这里显示你的${contextLabel}`}
        text={message || (status === 'expired' ? 'OA 登录已失效' : '还没有绑定 OA 账号')}
      />
    );
  }
  if (status === 'not_configured') {
    return (
      <CardState
        icon="alert"
        text={message || `当前环境尚未启用${contextLabel}接口`}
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
      text={message || `暂时无法读取${contextLabel}`}
    />
  );
}

function PendingDocumentRows({ items }: { items: readonly OAPendingDocumentItem[] }) {
  if (items.length === 0) {
    return <p className={styles.note}>现在没有待阅公文。</p>;
  }
  return (
    <>
      {items.map((item) => {
        const nav = oaLinkNavigation(item.link);
        const dateText = formatShortDate(item.drafted_at);
        const content = (
          <>
            <span className={styles.listMain}>
              <span className={styles.listTitle}>{item.title}</span>
              {item.drafter ? <span className={styles.listSub}>拟稿：{item.drafter}</span> : null}
            </span>
            {dateText ? <small className="wb-num">{dateText}</small> : null}
          </>
        );
        if (nav.kind === 'allowed') {
          return (
            <a
              className={styles.listRow}
              href={nav.href}
              key={item.document_ref}
              rel="noopener noreferrer"
              target="_blank"
            >
              {content}
            </a>
          );
        }
        return (
          <div className={styles.listRow} key={item.document_ref}>
            {content}
          </div>
        );
      })}
    </>
  );
}

/** 升级后的 OA 办公卡：待办 / 待阅 / 已超期三联 + 卡内 [待办流程 | 待阅公文] 切换。 */
export function OaCard({ onAsk, size }: CardProps) {
  const generation = useAuthStore((state) => state.generation);
  const [tab, setTab] = useState<'todos' | 'reads'>('todos');
  const work = useOpenWork();
  const binding = useQuery({
    queryKey: ['credential-binding', generation, 'oa'] as const,
    queryFn: () => getBinding('oa'),
  });
  const navigation = oaWorkbenchNavigation();
  const now = useMinuteNow();
  const sync = work.data?.oa_sync;
  const synced = sync?.last_success_at ?? null;
  const needsBinding = binding.data !== undefined
    && (!binding.data.bound || binding.data.poll_status === 'invalid' || binding.data.poll_status === 'captcha_required');
  const oaReady = binding.data !== undefined && !needsBinding;
  const pendingDocs = useDeskOaPendingDocuments(1, oaReady);
  const neverSynced = sync !== undefined && synced === null;
  const syncFailed = sync !== undefined && (sync.status === 'failed' || sync.status === 'unsupported_scope');
  const readsSyncedAt = pendingDocs.data?.status === 'ok' ? pendingDocs.data.synced_at : null;
  const effectiveSynced = synced ?? readsSyncedAt;
  const sub = effectiveSynced === null
    ? undefined
    : `${formatClock(Date.parse(effectiveSynced))} 同步${syncFailed ? ' · 最近一次没同步成功' : ''}`;
  const readCountText = pendingDocs.data?.status === 'ok' ? String(pendingDocs.data.total) : '–';

  return (
    <DeskCard
      ask="OA 里有哪些急件待办和未读待阅公文？"
      foot={navigation.kind === 'allowed' ? (
        <a className={styles.more} href={navigation.href} rel="noopener noreferrer" target="_blank">
          打开 OA 办公<Icon name="open" size={15} />
        </a>
      ) : undefined}
      mono={['文', '#2450c8']}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="OA 办公"
    >
      {needsBinding ? (
        <CardState
          action={<Link className="wb-btn wb-btn-sm" to="/settings/bindings">绑定账号</Link>}
          icon="lock"
          note="绑定后这里显示你的 OA 待办与待阅公文"
          text={binding.data?.bound === true ? 'OA 登录已失效' : '还没有绑定 OA 账号'}
        />
      ) : (
        <>
          <div className={styles.kpis}>
            <span>
              <b className="wb-num">
                {work.data !== undefined && !neverSynced
                  ? `${countOaItems(work.data.items)}${work.data.limit_exceeded ? '+' : ''}`
                  : '–'}
              </b>
              待办
            </span>
            <span>
              <b className="wb-num">{readCountText}</b>
              待阅
            </span>
            <span
              data-hot={
                work.data !== undefined && !neverSynced
                && groupByDue(work.data.items.filter((item) => item.state_authority === 'external_snapshot'), now).overdue.length > 0
                  ? 'true' : 'false'
              }
            >
              <b className="wb-num">
                {work.data !== undefined && !neverSynced
                  ? groupByDue(work.data.items.filter((item) => item.state_authority === 'external_snapshot'), now).overdue.length
                  : '–'}
              </b>
              已超期
            </span>
          </div>

          <div aria-label="OA 视图切换" className={styles.segInline} role="tablist">
            <button
              aria-selected={tab === 'todos'}
              data-on={tab === 'todos' ? 'true' : 'false'}
              onClick={() => setTab('todos')}
              role="tab"
              type="button"
            >
              待办流程
            </button>
            <button
              aria-selected={tab === 'reads'}
              data-on={tab === 'reads' ? 'true' : 'false'}
              onClick={() => setTab('reads')}
              role="tab"
              type="button"
            >
              待阅公文
            </button>
          </div>

          {tab === 'todos' ? (
            <QueryBody
              query={work}
              render={(data) => {
                if (neverSynced) {
                  return (
                    <CardState
                      action={<Link className="wb-btn wb-btn-sm" to="/work-objects">去工作事项刷新</Link>}
                      icon={syncFailed ? 'alert' : 'clock'}
                      note={binding.isError ? '也读不到 OA 账号的绑定状态' : undefined}
                      text={syncFailed ? 'OA 数据没有同步成功' : '还没有取到 OA 数据'}
                    />
                  );
                }
                const recent = recentOaItems(data.items, now, 5);
                return recent.length === 0 ? <p className={styles.note}>OA 里现在没有待办。</p> : recent.map((row) => (
                  <Link className={styles.listRow} key={row.id} to={workObjectHref(row.id)}>
                    <span>{row.title}</span>
                    <small className="wb-num">{row.when}</small>
                  </Link>
                ));
              }}
            />
          ) : (
            <QueryBody
              query={pendingDocs}
              render={(data) => (
                data.status !== 'ok'
                  ? oaErrorState(data.status, data.message, () => { void pendingDocs.refetch(); }, 'OA 待阅公文')
                  : <PendingDocumentRows items={data.items.slice(0, 5)} />
              )}
            />
          )}
        </>
      )}
    </DeskCard>
  );
}

/** OA 待阅公文独立卡：展示总数、拟稿人、拟稿日期与卡内翻页。 */
export function OaReadCard({ onAsk, size }: CardProps) {
  const generation = useAuthStore((state) => state.generation);
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [generation]);

  const query = useDeskOaPendingDocuments(page);
  const navigation = oaWorkbenchNavigation();
  const sub = query.data?.status === 'ok'
    ? `共 ${query.data.total} 份待阅`
    : undefined;
  const pageCount = query.data?.status === 'ok' ? query.data.page_count : 0;

  return (
    <DeskCard
      ask="我还有哪些待阅公文没看？先看哪几份？"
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
          {navigation.kind === 'allowed' ? (
            <a className={styles.more} href={navigation.href} rel="noopener noreferrer" target="_blank">
              打开 OA 办公<Icon name="open" size={15} />
            </a>
          ) : null}
        </>
      )}
      mono={['文', '#2450c8']}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="待阅公文"
    >
      <QueryBody
        query={query}
        render={(data) => {
          if (data.status !== 'ok') {
            return oaErrorState(data.status, data.message, () => { void query.refetch(); }, 'OA 待阅公文');
          }
          if (data.items.length === 0) {
            return <CardState icon="check" text="现在没有待阅公文" />;
          }
          return <PendingDocumentRows items={data.items} />;
        }}
      />
    </DeskCard>
  );
}

function OldImNoticeSection({ snapshot }: { snapshot: OldNotificationsSnapshot | undefined }) {
  if (snapshot === undefined || snapshot.phase === 'disabled' || snapshot.phase === 'unavailable') {
    return <p className={styles.noticeMuted}>旧 IM 通知未启用。</p>;
  }
  if (snapshot.phase === 'unbound') {
    return <p className={styles.noticeMuted}>旧 IM 尚未绑定账号，前往消息页完成连接后可查看。</p>;
  }
  if (snapshot.listFailed) {
    return <p className={styles.noticeError} role="alert">旧 IM 通知读取失败，请前往消息页重试。</p>;
  }
  if (snapshot.phase !== 'ready') {
    return (
      <p className={styles.noticeMuted}>
        {snapshot.phase === 'reconnecting' || snapshot.phase === 'starting' || snapshot.phase === 'authenticating'
          ? '正在连接旧 IM…'
          : '旧 IM 暂未连接。'}
      </p>
    );
  }
  if (snapshot.listLoading && snapshot.items.length === 0) {
    return <CardSkeleton />;
  }
  if (snapshot.items.length === 0) {
    return <p className={styles.noticeMuted}>暂无旧 IM 系统通知。</p>;
  }
  return (
    <>
      {snapshot.items.slice(0, 6).map((item) => {
        const timeText = formatTimestampShort(item.timestamp);
        const body = (
          <>
            <span className={styles.listMain}>
              <span className={styles.listTitle}>
                {item.unread > 0 ? <i aria-label={`未读 ${item.unread} 条`} className={styles.unreadDot} /> : null}
                {item.title}
              </span>
              {item.summary ? <span className={styles.listSub}>{item.summary}</span> : null}
            </span>
            {timeText ? <small className="wb-num">{timeText}</small> : null}
          </>
        );
        if (item.link) {
          return (
            <a className={styles.listRow} href={item.link} key={item.sourceKey} rel="noopener noreferrer" target="_blank">
              {body}
            </a>
          );
        }
        return (
          <Link className={styles.listRow} key={item.sourceKey} to="/messages">
            {body}
          </Link>
        );
      })}
    </>
  );
}

/** 通知与消息卡：OA 系统消息首屏 + 旧 IM 通知摘要（仅读 store，绝不挂载 NotificationPane 或触发 markOldRead）。 */
export function NoticesCard({ onAsk, size, oldNotifications }: CardProps) {
  const [sourceFilter, setSourceFilter] = useState<'all' | 'oa' | 'im'>('all');
  const oaMessages = useDeskOaSystemMessages();
  const oaCount = oaMessages.data?.status === 'ok' ? oaMessages.data.items.length : null;
  const imUnread = oldNotifications?.unreadTotal ?? 0;
  const subParts = [
    oaCount !== null ? `OA ${oaCount} 条` : null,
    imUnread > 0 ? `旧 IM ${imUnread} 未读` : null,
  ].filter(Boolean);

  return (
    <DeskCard
      ask="最近有哪些系统消息和通知我需要关注？"
      foot={<Link className={styles.more} to="/messages">全部消息<Icon name="right" size={15} /></Link>}
      onAsk={onAsk}
      size={size}
      sub={subParts.length > 0 ? subParts.join(' · ') : undefined}
      title="通知与消息"
    >
      <div aria-label="通知来源筛选" className={styles.segInline} role="tablist">
        <button
          aria-selected={sourceFilter === 'all'}
          data-on={sourceFilter === 'all' ? 'true' : 'false'}
          onClick={() => setSourceFilter('all')}
          role="tab"
          type="button"
        >
          全部
        </button>
        <button
          aria-selected={sourceFilter === 'oa'}
          data-on={sourceFilter === 'oa' ? 'true' : 'false'}
          onClick={() => setSourceFilter('oa')}
          role="tab"
          type="button"
        >
          OA 消息
        </button>
        <button
          aria-selected={sourceFilter === 'im'}
          data-on={sourceFilter === 'im' ? 'true' : 'false'}
          onClick={() => setSourceFilter('im')}
          role="tab"
          type="button"
        >
          旧 IM
        </button>
      </div>

      {sourceFilter !== 'im' ? (
        <section aria-label="OA 系统消息" className={styles.noticeSection}>
          {sourceFilter === 'all' ? <div className={styles.rowsGroup}>OA 系统消息</div> : null}
          {oaMessages.data !== undefined ? (
            oaMessages.data.status !== 'ok' ? (
              <div className={styles.noticeInlineState}>
                <span>{oaMessages.data.message || '暂时无法读取 OA 系统消息'}</span>
                {oaMessages.data.status === 'unbound' || oaMessages.data.status === 'expired' ? (
                  <Link className="wb-btn wb-btn-sm" to="/settings/bindings">去绑定</Link>
                ) : oaMessages.data.status !== 'not_configured' ? (
                  <button className="wb-btn wb-btn-sm" onClick={() => { void oaMessages.refetch(); }} type="button">
                    重试
                  </button>
                ) : null}
              </div>
            ) : oaMessages.data.items.length === 0 ? (
              <p className={styles.noticeMuted}>暂无 OA 系统消息。</p>
            ) : (
              oaMessages.data.items.slice(0, sourceFilter === 'all' ? 4 : 10).map((msg) => {
                const nav = oaLinkNavigation(msg.link);
                const dateText = formatShortDate(msg.occurred_at);
                const body = (
                  <>
                    <span className={styles.listMain}>
                      <span className={styles.listTitle}>{msg.title}</span>
                      <span className={styles.listSub}>{msg.source_name}</span>
                    </span>
                    {dateText ? <small className="wb-num">{dateText}</small> : null}
                  </>
                );
                return nav.kind === 'allowed' ? (
                  <a className={styles.listRow} href={nav.href} key={msg.message_id} rel="noopener noreferrer" target="_blank">
                    {body}
                  </a>
                ) : (
                  <div className={styles.listRow} key={msg.message_id}>
                    {body}
                  </div>
                );
              })
            )
          ) : oaMessages.isError ? (
            <div className={styles.noticeInlineState} role="alert">
              <span>OA 系统消息读取失败</span>
              <button className="wb-btn wb-btn-sm" onClick={() => { void oaMessages.refetch(); }} type="button">
                重试
              </button>
            </div>
          ) : <CardSkeleton />}
        </section>
      ) : null}

      {sourceFilter !== 'oa' ? (
        <section aria-label="旧 IM 通知" className={styles.noticeSection}>
          {sourceFilter === 'all' ? <div className={styles.rowsGroup}>旧 IM 通知</div> : null}
          <OldImNoticeSection snapshot={oldNotifications} />
        </section>
      ) : null}
    </DeskCard>
  );
}

/** 常用应用卡：复用 shared/systems 清单、状态灯与现有免登逻辑。 */
export function AppsCard({ onAsk, size }: CardProps) {
  const generation = useAuthStore((state) => state.generation);
  const entries = useQuery({
    queryKey: ['system-entry-availability', generation],
    queryFn: ({ signal }) => getSystemEntryAvailability(signal),
    retry: false,
  });
  const zhywBinding = useZhywBinding(true);
  const [busyKey, setBusyKey] = useState<BusinessSystem['key'] | null>(null);
  const [captchaOpen, setCaptchaOpen] = useState(false);
  const [captchaRevision, setCaptchaRevision] = useState(0);
  const [entryError, setEntryError] = useState<string | null>(null);

  const openTarget = async (system: BusinessSystem, captcha?: U8CaptchaAnswer) => {
    const href = systemHref(system.key);
    const target = system.key === 'integrated'
      ? 'zhyw'
      : system.account.kind === 'password'
        ? system.account.target
        : null;
    const sso = target === 'zhyw'
      ? !zhywBinding.isError && zhywBinding.data?.configured === true
      : target !== null && entries.data?.[target] === true;

    if (!sso || target === null) {
      if (href !== null) {
        openSystem(href);
        setEntryError(null);
      }
      return;
    }
    if (target === 'zhyw' && !zhywBinding.data?.bound) {
      setEntryError('综合业务平台尚未绑定，请先前往软件中心绑定登录账号。');
      return;
    }
    if (target === 'u8' && captcha === undefined) {
      setEntryError(null);
      setCaptchaOpen(true);
      return;
    }
    const popup = window.open('about:blank', '_blank');
    if (popup === null) {
      setEntryError('浏览器拦截了新窗口，请允许本站弹窗后重试。');
      return;
    }
    popup.opener = null;
    setBusyKey(system.key);
    setEntryError(null);
    const current = () => useAuthStore.getState().generation === generation;
    try {
      const entry = await createSystemEntry(target, captcha);
      if (!current()) { popup.close(); return; }
      if (!popup.closed) popup.location.replace(entry.url);
      setCaptchaOpen(false);
    } catch (error) {
      popup.close();
      if (!current()) return;
      setEntryError(target !== 'oa' ? systemEntryErrorMessage(error) : error instanceof ApiError
        ? error.message : '暂时无法进入系统，请稍后再试。');
    } finally {
      if (current()) {
        setBusyKey(null);
        if (target === 'u8') setCaptchaRevision((v) => v + 1);
      }
    }
  };

  return (
    <DeskCard
      ask="我能用 AI 办哪些软件里的事？"
      foot={<Link className={styles.more} to="/apps">全部软件<Icon name="right" size={15} /></Link>}
      onAsk={onAsk}
      size={size}
      title="常用应用"
    >
      <div className={styles.appTiles}>
        {SYSTEMS.map((system) => {
          const href = systemHref(system.key);
          const target = system.key === 'integrated'
            ? 'zhyw'
            : system.account.kind === 'password'
              ? system.account.target
              : null;
          const sso = target === 'zhyw'
            ? !zhywBinding.isError && zhywBinding.data?.configured === true
            : target !== null && entries.data?.[target] === true;
          const canEnter = sso || (target === 'oa' && entries.data !== undefined && href !== null);
          const isBusy = busyKey === system.key;

          return (
            <button
              aria-busy={isBusy}
              className={styles.appTile}
              data-pending={system.account.kind === 'none' ? 'true' : 'false'}
              disabled={!canEnter || busyKey !== null}
              key={system.key}
              onClick={() => { void openTarget(system); }}
              title={canEnter ? `打开${system.name}` : system.account.kind === 'none' ? '待接入' : '免登入口未配置'}
              type="button"
            >
              <span
                aria-hidden="true"
                className={styles.appTileMono}
                style={{ '--c': system.color } as CSSProperties}
              >
                {system.mark}
              </span>
              <span className={styles.appTileName}>{system.name}</span>
              <span className={styles.appTileLight}>
                <SystemLight compact system={system} />
              </span>
            </button>
          );
        })}
      </div>
      {entryError !== null ? <p className={styles.noticeError} role="alert">{entryError}</p> : null}
      {captchaOpen ? (
        <U8EntryCaptcha
          busy={busyKey === 'finance'}
          error={entryError}
          onCancel={() => setCaptchaOpen(false)}
          onSubmit={(answer) => {
            const finance = SYSTEMS.find((s) => s.key === 'finance');
            if (finance) void openTarget(finance, answer);
          }}
          revision={captchaRevision}
        />
      ) : null}
    </DeskCard>
  );
}
