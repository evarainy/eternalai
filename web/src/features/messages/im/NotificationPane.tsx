import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Icon } from '../../../shared/ui/Icon';
import { useImStore } from '../zulip/imStore';
import {
  loadOldConversations, loadOldHistory, markOldRead, safeNotificationLink, targetKey, useEMobile,
} from '../emobile/store';
import type { OldMessage, OldTarget } from '../emobile/store';
import { Avatar } from './Avatar';
import { ChatSearch } from './ChatSearch';
import { notificationSources } from './interop';
import { MessageItem } from './MessageItem';
import { oldAvatar, separatorTime } from './viewModel';
import styles from './ChatPane.module.css';

const INITIAL_SOURCE_LIMIT = 8;
const SOURCE_BATCH_STEP = 4;
const MAX_CONCURRENT_LOADS = 3;
const OLDER_PAGE_FANOUT = 2;
const BOTTOM_SLACK = 80;

let savedScrollTop: number | null = null;
useEMobile.subscribe((state, previous) => {
  if (state.clearEpoch !== previous.clearEpoch || state.status.generation !== previous.status.generation) {
    savedScrollTop = null;
  }
});

interface TimelineRow {
  sourceKey: string;
  target: OldTarget;
  item: OldMessage;
  timelineKey: string;
  time: number;
  isSourceLatest: boolean;
}

function foreground(): boolean {
  return document.visibilityState === 'visible' && document.hasFocus();
}

function needsTimeSeparator(previousMs: number | undefined, currentMs: number): boolean {
  if (previousMs === undefined) return true;
  if (currentMs - previousMs >= 3_600_000) return true;
  const previous = new Date(previousMs);
  const current = new Date(currentMs);
  return previous.getFullYear() !== current.getFullYear()
    || previous.getMonth() !== current.getMonth()
    || previous.getDate() !== current.getDate();
}

/**
 * 聚合所有已批准的旧端系统与协同通知：只读时间线，底层请求严格沿用各自授权目标 ID。
 */
export function NotificationPane() {
  const state = useImStore();
  const oldState = useEMobile();
  const { phase, generation, connection, bindingEpoch, sequence } = oldState.status;
  const oldReady = phase === 'ready' && generation !== null;
  const sessionKey = `${bindingEpoch ?? ''}:${connection ?? ''}:${generation ?? ''}`;
  const searchScope = `${sessionKey}:${oldState.clearEpoch}`;
  const [searchSession, setSearchSession] = useState<string | null>(null);
  const searching = searchSession === searchScope;
  const [sourceBudget, setSourceBudget] = useState<{ session: string; limit: number }>({
    session: sessionKey,
    limit: INITIAL_SOURCE_LIMIT,
  });
  const sourceLimit = sourceBudget.session === sessionKey ? sourceBudget.limit : INITIAL_SOURCE_LIMIT;
  const [retryNonce, setRetryNonce] = useState(0);

  const scroller = useRef<HTMLDivElement>(null);
  const track = useRef<HTMLDivElement>(null);
  const nearBottom = useRef(true);
  const placedSession = useRef<string | null>(null);
  const lastSeenKey = useRef<string | undefined>(undefined);
  const autoTop = useRef(-1);
  const loadingEarlier = useRef(false);
  const retryQueueRef = useRef<{ session: string; keys: Set<string> }>({ session: '', keys: new Set() });
  const visibleLatest = useRef(new Map<string, string>());

  const allSources = useMemo(() => notificationSources(oldState.targets), [oldState.targets]);
  const prioritizedSources = useMemo(() => [...allSources].sort((a, b) => {
    const unreadA = oldState.unread[targetKey(a)] ?? 0;
    const unreadB = oldState.unread[targetKey(b)] ?? 0;
    return Number(unreadB > 0) - Number(unreadA > 0)
      || (b.timestamp ?? 0) - (a.timestamp ?? 0)
      || a.targetId.localeCompare(b.targetId);
  }), [allSources, oldState.unread]);
  const activeSources = useMemo(
    () => prioritizedSources.slice(0, sourceLimit),
    [prioritizedSources, sourceLimit],
  );
  const allSourceKeys = useMemo(() => allSources.map(targetKey), [allSources]);

  const timeline = useMemo(() => {
    const rows: TimelineRow[] = [];
    for (const target of allSources) {
      const sourceKey = targetKey(target);
      const messages = oldState.histories[sourceKey]?.messages ?? [];
      const lastKey = messages[messages.length - 1]?.key;
      for (const item of messages) {
        rows.push({
          sourceKey,
          target,
          item,
          timelineKey: `${sourceKey}:${item.key}`,
          time: item.timestamp ?? item.receivedAt,
          isSourceLatest: item.key === lastKey,
        });
      }
    }
    rows.sort((a, b) =>
      a.time - b.time
      || a.item.receivedAt - b.item.receivedAt
      || a.sourceKey.localeCompare(b.sourceKey)
      || a.item.key.localeCompare(b.item.key));
    return rows;
  }, [allSources, oldState.histories]);

  const sourcePreviews = useMemo(() => {
    const items: { sourceKey: string; title: string; preview: string; href: string | null }[] = [];
    for (const source of allSources) {
      const sourceKey = targetKey(source);
      if ((oldState.histories[sourceKey]?.messages.length ?? 0) > 0) continue;
      const preview = source.notificationPreview?.trim() ?? '';
      const href = safeNotificationLink(source.notificationLink);
      if (!preview && !href) continue;
      const title = source.title.trim() || '应用通知';
      const summary = source.summary?.trim() ?? '';
      items.push({
        sourceKey,
        title,
        preview: preview || (summary && summary !== title ? summary : ''),
        href,
      });
    }
    return items;
  }, [allSources, oldState.histories]);
  const hasPreviews = sourcePreviews.length > 0;

  // 有界并发拉取可见底层通知来源的首屏或待重试页，避免渲染循环与无界扇出。
  useEffect(() => {
    if (retryQueueRef.current.session !== sessionKey) {
      retryQueueRef.current = { session: sessionKey, keys: new Set() };
    }
    if (!oldReady) return;
    let inFlight = 0;
    for (const source of allSources) {
      if (oldState.histories[targetKey(source)]?.loading) inFlight += 1;
    }
    for (const source of activeSources) {
      if (inFlight >= MAX_CONCURRENT_LOADS) break;
      const key = targetKey(source);
      const page = oldState.histories[key];
      const queuedRetry = retryQueueRef.current.keys.has(key);
      if (page?.loading) continue;
      if (page?.loaded && !(page.failed && queuedRetry)) {
        retryQueueRef.current.keys.delete(key);
        continue;
      }
      if (page?.failed && !queuedRetry) continue;
      const more = Boolean(page?.loaded && page.cursor !== null);
      retryQueueRef.current.keys.delete(key);
      inFlight += 1;
      void loadOldHistory(key, more);
    }
  }, [activeSources, allSources, oldReady, oldState.histories, retryNonce, sessionKey]);

  // Ctrl+F 打开通知内搜索。
  useEffect(() => {
    const open = () => setSearchSession(searchScope);
    window.addEventListener('eternalai:im-search', open);
    return () => window.removeEventListener('eternalai:im-search', open);
  }, [searchScope]);

  const stickToBottom = useCallback((element: HTMLDivElement) => {
    element.scrollTop = element.scrollHeight;
    autoTop.current = element.scrollTop;
    nearBottom.current = true;
  }, []);

  const lastTimelineKey = timeline[timeline.length - 1]?.timelineKey;

  useLayoutEffect(() => {
    const element = scroller.current;
    if (!element || !lastTimelineKey) return;
    if (placedSession.current !== sessionKey) {
      placedSession.current = sessionKey;
      lastSeenKey.current = lastTimelineKey;
      if (savedScrollTop !== null) {
        element.scrollTop = savedScrollTop;
        autoTop.current = element.scrollTop;
        nearBottom.current = element.scrollHeight - element.scrollTop - element.clientHeight < BOTTOM_SLACK;
      } else {
        stickToBottom(element);
      }
      return;
    }
    if (lastSeenKey.current === lastTimelineKey) return;
    lastSeenKey.current = lastTimelineKey;
    if (nearBottom.current) stickToBottom(element);
  }, [lastTimelineKey, sessionKey, stickToBottom]);

  useEffect(() => {
    const element = scroller.current;
    const rootTrack = track.current;
    if (!element || !rootTrack || !lastTimelineKey) return;
    const observer = new ResizeObserver(() => {
      if (nearBottom.current) stickToBottom(element);
    });
    observer.observe(rootTrack);
    return () => observer.disconnect();
  }, [lastTimelineKey, sessionKey, stickToBottom]);

  const acknowledgeVisible = useCallback(() => {
    if (!foreground()) return;
    const live = useEMobile.getState();
    if (live.status.phase !== 'ready' || !live.status.generation) return;
    for (const [sourceKey, observedKey] of visibleLatest.current) {
      if (!live.targets[sourceKey]?.isNotification) continue;
      if ((live.unread[sourceKey] ?? 0) <= 0) continue;
      const page = live.histories[sourceKey];
      if (!page?.loaded || page.loading || page.failed || page.messages.length === 0) continue;
      if (page.messages[page.messages.length - 1]?.key !== observedKey) continue;
      void markOldRead(sourceKey, live.status.sequence);
    }
  }, []);

  // 仅对前台实际展示到最新记录、且历史已无错误加载的来源标为已读。
  useEffect(() => {
    const element = scroller.current;
    const rootTrack = track.current;
    const seen = visibleLatest.current;
    seen.clear();
    if (!element || !rootTrack || !oldReady) return;
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        const node = entry.target as HTMLElement;
        const sourceKey = node.dataset.sourceLatest;
        const messageKey = node.dataset.sourceLatestKey;
        if (!sourceKey || !messageKey) continue;
        const enough = entry.intersectionRatio >= 0.5
          || (element.clientHeight > 0 && entry.intersectionRect.height >= element.clientHeight / 2);
        if (entry.isIntersecting && enough) seen.set(sourceKey, messageKey);
        else if (seen.get(sourceKey) === messageKey) seen.delete(sourceKey);
      }
      acknowledgeVisible();
    }, { root: element, threshold: [0, 0.5, 1] });
    for (const node of rootTrack.querySelectorAll('[data-source-latest]')) observer.observe(node);
    return () => observer.disconnect();
  }, [acknowledgeVisible, oldReady, sessionKey, timeline]);

  useEffect(() => {
    acknowledgeVisible();
  }, [acknowledgeVisible, oldReady, oldState.histories, oldState.unread, sequence]);

  useEffect(() => {
    const onFront = () => acknowledgeVisible();
    window.addEventListener('focus', onFront);
    document.addEventListener('visibilitychange', onFront);
    return () => {
      window.removeEventListener('focus', onFront);
      document.removeEventListener('visibilitychange', onFront);
    };
  }, [acknowledgeVisible]);

  const loadEarlier = useCallback(async () => {
    if (!oldReady || loadingEarlier.current) return;
    const element = scroller.current;
    const first = element?.querySelector('[data-timeline-key]');
    const previousTop = first?.getBoundingClientRect().top;
    const live = useEMobile.getState();
    if (live.status.phase !== 'ready' || live.status.generation !== generation) return;

    let inFlight = 0;
    for (const source of notificationSources(live.targets)) {
      if (live.histories[targetKey(source)]?.loading) inFlight += 1;
    }
    const candidates: { key: string; oldestTime: number }[] = [];
    for (const source of activeSources) {
      const key = targetKey(source);
      const page = live.histories[key];
      if (page?.loading) continue;
      if (page?.loaded && !page.failed && page.cursor !== null) {
        const firstMessage = page.messages[0];
        const oldestTime = firstMessage
          ? (firstMessage.timestamp ?? firstMessage.receivedAt)
          : (source.timestamp ?? Number.MAX_SAFE_INTEGER);
        candidates.push({ key, oldestTime });
      }
    }
    candidates.sort((a, b) => b.oldestTime - a.oldestTime || a.key.localeCompare(b.key));
    const nextUnloaded = prioritizedSources[sourceLimit];
    const shouldExpandSources = nextUnloaded !== undefined
      && (candidates.length === 0 || (nextUnloaded.timestamp ?? 0) >= candidates[0]!.oldestTime);

    if (shouldExpandSources) {
      setSourceBudget({ session: sessionKey, limit: Math.min(prioritizedSources.length, sourceLimit + SOURCE_BATCH_STEP) });
      return;
    }

    const slots = Math.min(OLDER_PAGE_FANOUT, Math.max(0, MAX_CONCURRENT_LOADS - inFlight));
    if (candidates.length > 0 && slots > 0) {
      loadingEarlier.current = true;
      try {
        await Promise.all(candidates.slice(0, slots).map(({ key }) => loadOldHistory(key, true)));
      } finally {
        loadingEarlier.current = false;
      }
    } else if (candidates.length === 0 && nextUnloaded === undefined && live.cursor !== null && !live.listLoading && !live.listFailed) {
      loadingEarlier.current = true;
      try {
        await loadOldConversations(true);
      } finally {
        loadingEarlier.current = false;
      }
    } else {
      return;
    }

    if (element && previousTop !== undefined && first?.isConnected) {
      requestAnimationFrame(() => {
        element.scrollTop += first.getBoundingClientRect().top - previousTop;
      });
    }
  }, [activeSources, generation, oldReady, prioritizedSources, sessionKey, sourceLimit]);

  const retryFailed = () => {
    if (!oldReady) return;
    if (retryQueueRef.current.session !== sessionKey) {
      retryQueueRef.current = { session: sessionKey, keys: new Set() };
    }
    let queued = false;
    for (const source of activeSources) {
      const key = targetKey(source);
      if (oldState.histories[key]?.failed) {
        retryQueueRef.current.keys.add(key);
        queued = true;
      }
    }
    if (queued) setRetryNonce((value) => value + 1);
  };

  const failedSources = activeSources.filter((source) => oldState.histories[targetKey(source)]?.failed);
  const loadingSources = activeSources.filter((source) => oldState.histories[targetKey(source)]?.loading);
  const pendingSources = activeSources.filter((source) => {
    const page = oldState.histories[targetKey(source)];
    return !page?.loaded && !page?.failed;
  });
  const hasSourceCursors = activeSources.some((source) => {
    const page = oldState.histories[targetKey(source)];
    return Boolean(page?.loaded && !page.failed && page.cursor !== null);
  });
  const unloadedSources = prioritizedSources.length > activeSources.length;
  const hasMoreListPages = oldState.cursor !== null && !oldState.listFailed;
  const hasMoreOlder = oldReady && (hasSourceCursors || unloadedSources || hasMoreListPages);
  const loadingOlder = loadingSources.length > 0 || oldState.listLoading;
  const omittedTotal = allSources.reduce((sum, source) => sum + (oldState.histories[targetKey(source)]?.omitted ?? 0), 0);

  const onScroll = () => {
    const element = scroller.current;
    if (!element) return;
    savedScrollTop = element.scrollTop;
    if (Math.abs(element.scrollTop - autoTop.current) < 2) return;
    nearBottom.current = element.scrollHeight - element.scrollTop - element.clientHeight < BOTTOM_SLACK;
    if (element.scrollTop < 150 && hasMoreOlder && !loadingOlder) void loadEarlier();
  };

  let emptyStatus = null;
  if (timeline.length === 0) {
    if (!oldReady) {
      emptyStatus = (
        <p className={styles.state} role="status">
          {phase === 'reconnecting' ? '正在重新连接旧 IM…' : '旧端未连接。'}
        </p>
      );
    } else if (loadingSources.length > 0 || pendingSources.length > 0 || oldState.listLoading) {
      emptyStatus = (
        <p className={styles.state} role="status">
          {hasPreviews ? '正在读取系统消息历史记录…' : '正在读取系统消息…'}
        </p>
      );
    } else if (failedSources.length > 0) {
      emptyStatus = (
        <p className={styles.state} role="alert">
          {failedSources.length === activeSources.length
            ? (hasPreviews ? '系统消息历史记录读取失败。' : '系统消息读取失败。')
            : hasPreviews
              ? `有 ${failedSources.length} 个通知来源的历史记录读取失败，其余来源暂无历史记录。`
              : `有 ${failedSources.length} 个通知来源读取失败，其余来源暂无消息。`}
          <button onClick={retryFailed} type="button">重试</button>
        </p>
      );
    } else if (oldState.listFailed) {
      emptyStatus = (
        <p className={styles.state} role="alert">
          通知来源读取失败。
          <button onClick={() => void loadOldConversations(oldState.cursor !== null)} type="button">重试</button>
        </p>
      );
    } else if (omittedTotal > 0) {
      emptyStatus = <p className={styles.state} role="status">旧端有 {omittedTotal} 条通知记录格式无法读取。</p>;
    } else if (hasMoreOlder) {
      emptyStatus = (
        <p className={styles.state} role="status">
          {hasPreviews ? '当前范围暂无系统消息历史记录。' : '当前范围暂无系统消息。'}
          <button onClick={() => void loadEarlier()} type="button">加载更早的通知</button>
        </p>
      );
    } else {
      emptyStatus = <p className={styles.state}>{hasPreviews ? '暂无系统消息历史记录。' : '暂无系统消息。'}</p>;
    }
  }

  return (
    <>
      <header className={styles.head}>
        <Avatar avatar={oldAvatar('系统消息')} notification />
        <div className={styles.titleBlock}>
          <h2 className={styles.title}>系统消息</h2>
          <div className={styles.sub}>
            {allSources.length > 0 ? `${allSources.length} 个通知来源 · 只读` : '只读'}
          </div>
        </div>
        <div className={styles.icons}>
          <button
            aria-label="在系统消息中搜索"
            className={styles.iconButton}
            onClick={() => setSearchSession(searchScope)}
            title="在系统消息中搜索（Ctrl+F）"
            type="button"
          >
            <Icon name="search" size={19} />
          </button>
        </div>
      </header>
      <div className={styles.messageArea}>
        {searching ? (
          <ChatSearch
            conversationKey={null}
            oldKey={null}
            oldKeys={allSourceKeys}
            onClose={() => setSearchSession(null)}
          />
        ) : null}
        <div
          aria-label="系统消息记录"
          className={styles.messages}
          data-testid="im-notifications"
          onScroll={onScroll}
          ref={scroller}
          role="log"
        >
          <div
            className={styles.track}
            data-top={timeline.length === 0 && hasPreviews ? 'true' : undefined}
            ref={track}
          >
            {emptyStatus}
            {timeline.length > 0 && !oldReady ? (
              <p className={styles.state} role="status">
                {phase === 'reconnecting' ? '正在重新连接旧 IM…' : '旧端未连接。'}
              </p>
            ) : null}
            {timeline.length > 0 && oldReady && loadingOlder ? (
              <p className={styles.state} role="status">正在读取更早的通知…</p>
            ) : timeline.length > 0 && hasMoreOlder ? (
              <p className={styles.state}>
                <button onClick={() => void loadEarlier()} type="button">加载更早的通知</button>
              </p>
            ) : null}
            {timeline.length > 0 && oldReady && failedSources.length > 0 ? (
              <p className={styles.state} role="alert">
                有 {failedSources.length} 个通知来源读取失败。
                <button onClick={retryFailed} type="button">重试</button>
              </p>
            ) : timeline.length > 0 && oldReady && oldState.listFailed ? (
              <p className={styles.state} role="alert">
                更多通知来源读取失败。
                <button onClick={() => void loadOldConversations(oldState.cursor !== null)} type="button">重试</button>
              </p>
            ) : null}
            {timeline.length > 0 && omittedTotal > 0 ? (
              <p className={styles.state} role="status">旧端有 {omittedTotal} 条通知记录格式无法读取。</p>
            ) : null}
            {timeline.map((entry, index) => (
              <Fragment key={entry.timelineKey}>
                {needsTimeSeparator(timeline[index - 1]?.time, entry.time) ? (
                  <div className={styles.separator}>{separatorTime(entry.time / 1000)}</div>
                ) : null}
                <MessageItem
                  highlighted={false}
                  item={entry.item}
                  latestSourceKey={entry.isSourceLatest ? entry.sourceKey : undefined}
                  state={state}
                  target={entry.target}
                  timelineKey={entry.timelineKey}
                />
              </Fragment>
            ))}
            {hasPreviews ? (
              <section
                aria-label="最近通知摘要"
                className={styles.previewSection}
                data-testid="im-notification-previews"
              >
                <div className={styles.previewHead}>
                  <span className={styles.previewHeading}>最近通知摘要</span>
                </div>
                <ul className={styles.previewList}>
                  {sourcePreviews.map((entry) => (
                    <li className={styles.previewItem} key={entry.sourceKey}>
                      <div className={styles.previewSource}>
                        <strong className={styles.previewTitle}>{entry.title}</strong>
                      </div>
                      {entry.preview ? <p className={styles.previewBody}>{entry.preview}</p> : null}
                      {entry.href ? (
                        <a
                          className={styles.previewLink}
                          href={entry.href}
                          rel="noopener noreferrer"
                          target="_blank"
                        >
                          查看详情
                        </a>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}
          </div>
        </div>
      </div>
    </>
  );
}
