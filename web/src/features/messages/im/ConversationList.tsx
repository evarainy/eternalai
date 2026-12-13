import { useEffect, useRef, useState } from 'react';
import { Icon } from '../../../shared/ui/Icon';
import { retryIm, useImStore } from '../zulip/imStore';
import { SYSTEM_NOTIFICATIONS_KEY, canRetryOld, loadOldConversations, oldAction, useEMobile } from '../emobile/store';
import { Avatar } from './Avatar';
import { NewChatButton } from './NewChatButton';
import { SearchResults } from './SearchResults';
import { notificationSources, selectWorkspaceRow, workspaceRows } from './interop';
import { useOwnAgentBots } from './ownAgents';
import { avatarText, conversationAvatar, imFailureText, oldAvatar, personAvatar, userPresence } from './viewModel';
import styles from './ConversationList.module.css';

type Filter = 'all' | 'unread' | 'mentions' | 'dm' | 'group' | 'notifications';
const FILTERS: { key: Filter; label: string }[] = [
  { key: 'all', label: '全部' }, { key: 'unread', label: '未读' }, { key: 'mentions', label: '@我' },
  { key: 'dm', label: '单聊' }, { key: 'group', label: '群聊' }, { key: 'notifications', label: '通知' },
];

function matches(row: ReturnType<typeof workspaceRows>[number], filter: Filter): boolean {
  if (filter === 'unread') return row.unread > 0;
  if (filter === 'mentions') return row.mentioned;
  if (filter === 'notifications') return row.isNotification;
  if (filter === 'dm') return !row.isGroup && !row.isNotification && !(row.origin === 'old' && row.target.unresolved);
  if (filter === 'group') return row.isGroup && !row.isNotification;
  return true;
}

export function ConversationList() {
  const state = useImStore();
  const old = useEMobile();
  const ownAgents = useOwnAgentBots();
  const [filter, setFilter] = useState<Filter>('all');
  const [query, setQuery] = useState('');
  const listRef = useRef<HTMLUListElement>(null);
  const rows = workspaceRows(state, old, ownAgents.bots);
  const visible = rows.filter((row) => matches(row, filter));
  // 输入框有字时整列换成搜索页（v3-5）；Esc 清空回到会话列表。
  const words = query.trim();
  const hasNotifications = notificationSources(old.targets).length > 0;
  const restoringSelection = old.selected !== null
    && (old.selected === SYSTEM_NOTIFICATIONS_KEY ? !hasNotifications : !old.targets[old.selected]);

  useEffect(() => {
    const list = listRef.current;
    const needsRows = (filter === 'all' && (!list || list.scrollHeight <= list.clientHeight))
      || (filter === 'notifications' && !hasNotifications);
    if (!words && (needsRows || restoringSelection) && old.cursor !== null && !old.listLoading && !old.listFailed) {
      void loadOldConversations(true);
    }
  }, [filter, hasNotifications, old.cursor, old.listFailed, old.listLoading, restoringSelection, words]);

  let body;
  if (visible.length === 0 && filter === 'notifications' && old.status.phase === 'ready') {
    body = <p className={styles.state} role="status">{old.listFailed ? '通知会话读取失败。'
      : old.listLoading || old.cursor !== null ? '正在读取通知会话…' : '还没有通知会话。'}</p>;
  } else if (visible.length === 0 && (state.phase === 'loading' || state.phase === 'idle')) {
    body = <p className={styles.state} role="status">正在读取会话…</p>;
  } else if (visible.length === 0 && state.phase === 'disabled') {
    body = <p className={styles.state}>单位消息尚未启用，请联系维护人员核对连接配置。</p>;
  } else if (visible.length === 0 && state.phase === 'failed') {
    const retryable = state.failure !== 'im_mapping_required' && state.failure !== 'im_identity_mismatch';
    body = (
      <p className={styles.state} role="alert">
        {imFailureText(state.failure)}
        {retryable ? <button className={styles.retry} onClick={retryIm} type="button">重新连接</button> : null}
      </p>
    );
  } else if (visible.length === 0) {
    body = <p className={styles.state}>{rows.length === 0 ? '还没有会话。' : '没有符合条件的会话。'}</p>;
  } else {
    body = (
      <ul className={styles.rows} ref={listRef} onScroll={(event) => {
        const list = event.currentTarget;
        if (old.cursor !== null && !old.listLoading && !old.listFailed
          && list.scrollHeight - list.clientHeight - list.scrollTop < 64) void loadOldConversations(true);
      }}>
        {visible.map((row) => {
          const legacy = row.origin === 'old' ? row : null;
          const target = legacy?.target ?? (row.origin === 'new' ? row.legacy : undefined);
          const peer = target?.isGroup || row.isNotification ? undefined : target?.zulipUserId;
          const conversation = row.origin === 'new' ? state.conversations[row.key] : undefined;
          const face = conversation ? conversationAvatar(state, conversation)
            : row.origin === 'new' && row.botUserId !== undefined ? personAvatar(state, row.botUserId)
              : peer !== undefined ? personAvatar(state, peer) : oldAvatar(row.title, row.isGroup);
          const avatar = face.kind === 'person' && !face.url && peer !== undefined
            ? { ...face, text: avatarText(row.title), url: `/avatar/${peer}` } : face;
          const presence = !row.isNotification && !target?.unresolved && avatar.kind === 'person' && !avatar.bot
            ? userPresence(state, avatar.userId) : null;
          return (
            <li key={row.key}>
              <button
                aria-current={(old.selected ?? state.selected) === row.key ? 'true' : undefined}
                className={styles.row}
                data-pinned={row.pinned ? 'true' : undefined}
                onClick={() => selectWorkspaceRow(row)}
                type="button"
              >
                <Avatar avatar={avatar} legacy={target} notification={row.isNotification} presence={presence} />
                <span className={styles.main}>
                  <span className={styles.line1}>
                    <span className={styles.name}>{row.title}</span>
                    {row.pinned ? <span className={styles.pinTag}>置顶</span> : null}
                    {row.time ? <span className={styles.time}>{row.time}</span> : null}
                  </span>
                  <span className={styles.line2}>
                    <span className={styles.summary}>
                      {row.mentioned ? <em>[有人@我] </em> : row.draft ? <em>[草稿] </em> : null}
                      {row.summary}
                    </span>
                    {row.muted ? <span className={styles.muteIcon} title="已静音"><Icon name="belloff" size={14} /></span> : null}
                    {row.unread > 0 ? (
                      <span aria-label={`${row.unread} 条未读`} className={styles.badge} data-muted={row.muted ? 'true' : 'false'}>
                        {row.unread > 99 ? '99+' : row.unread}
                      </span>
                    ) : null}
                  </span>
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    );
  }

  return (
    <>
      <div className={styles.head}>
        <label className={styles.search} data-focus-ring="host">
          <Icon name="search" size={15} />
          <input
            aria-label="搜索联系人、群、聊天记录"
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Escape') setQuery('');
            }}
            placeholder="搜索联系人、群、聊天记录"
            type="search"
            value={query}
          />
        </label>
        <NewChatButton className={styles.iconButton ?? ''} />
      </div>
      {state.offline ? <p className={styles.offline} role="status">连接中断，正在重新连接…</p> : null}
      {old.status.phase === 'reconnecting' ? <p className={styles.offline} role="status">正在重新连接旧 IM…</p> : null}
      {canRetryOld(old.status) ? (
        <p className={styles.offline} role="status">
          旧 IM 连接中断。<button className={styles.retry} onClick={() => void oldAction('restart')} type="button">重新连接旧 IM</button>
        </p>
      ) : null}
      {words && (state.phase === 'ready' || old.status.phase === 'ready') ? (
        <SearchResults key={words} query={words} />
      ) : (
      <>
      <div className={styles.tabs} role="group" aria-label="筛选会话">
        {FILTERS.map((item) => (
          <button
            aria-pressed={filter === item.key}
            className={styles.tab}
            key={item.key}
            onClick={() => setFilter(item.key)}
            type="button"
          >
            {item.label}
          </button>
        ))}
      </div>
      {body}
      {filter === 'notifications' && old.listFailed && old.status.phase === 'ready' ? (
        <button className={styles.retry} onClick={() => void loadOldConversations(old.cursor !== null)} type="button">重新读取通知会话</button>
      ) : null}
      </>
      )}
    </>
  );
}
