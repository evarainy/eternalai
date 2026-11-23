import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Icon } from '../../../shared/ui/Icon';
import { retryIm, useImStore } from '../zulip/imStore';
import { loadOldConversations, oldAction, searchOld, targetKey, useEMobile } from '../emobile/store';
import type { OldTarget } from '../emobile/store';
import { Avatar } from './Avatar';
import { NewChatButton } from './NewChatButton';
import { SearchResults } from './SearchResults';
import { pairedOld, pairedUser, selectNew, selectOld } from './interop';
import { conversationAvatar, conversationRows, imFailureText, listTime, oldAvatar, userPresence } from './viewModel';
import type { ConversationRow } from './viewModel';
import styles from './ConversationList.module.css';

type Filter = 'all' | 'unread' | 'mentions' | 'dm' | 'group';
const FILTERS: { key: Filter; label: string }[] = [
  { key: 'all', label: '全部' }, { key: 'unread', label: '未读' }, { key: 'mentions', label: '@我' },
  { key: 'dm', label: '单聊' }, { key: 'group', label: '群聊' },
];

function matches(row: Pick<ConversationRow, 'unread' | 'mentioned' | 'isGroup'>, filter: Filter): boolean {
  if (filter === 'unread') return row.unread > 0;
  if (filter === 'mentions') return row.mentioned;
  if (filter === 'dm') return !row.isGroup;
  if (filter === 'group') return row.isGroup;
  return true;
}

export function ConversationList() {
  const state = useImStore();
  const old = useEMobile();
  const [filter, setFilter] = useState<Filter>('all');
  const [query, setQuery] = useState('');
  const rows = useMemo(() => conversationRows(state), [state]);
  const newRows = rows.map((row) => {
    const legacy = pairedOld(row.key, old.targets, state);
    const legacyKey = legacy && targetKey(legacy);
    const messages = legacyKey ? old.histories[legacyKey]?.messages : undefined;
    const recent = messages?.[messages.length - 1];
    const timestamp = (state.latest[row.key]?.timestamp ?? 0) * 1000;
    const legacyTime = legacy?.timestamp ?? 0;
    const conversation = state.conversations[row.key];
    return {
      ...row, origin: 'new' as const, legacy, timestamp: Math.max(timestamp, legacyTime),
      pinned: conversation?.kind === 'stream' && state.subscriptions[conversation.streamId]?.pin_to_top === true,
      time: legacyTime > timestamp ? listTime(legacyTime / 1000) : row.time,
      summary: legacyTime > timestamp && !row.draft && recent ? recent.text ?? '[旧端消息]' : row.summary,
    };
  });
  const newPairs = new Set(newRows.flatMap(({ legacy }) => legacy ? [targetKey(legacy)] : []));
  const legacyRows = Object.values(old.targets).filter((target) => target.listed && !newPairs.has(targetKey(target))).map((target) => {
    const key = targetKey(target);
    const messages = old.histories[key]?.messages;
    const latest = messages?.[messages.length - 1];
    return {
      key, origin: 'old' as const, target, title: target.title, timestamp: target.timestamp ?? 0, pinned: false,
      time: target.timestamp ? listTime(target.timestamp / 1000) : '',
      summary: latest ? latest.text ?? '[旧端消息]' : '',
      unread: 0, mentioned: false, draft: false, muted: false, isGroup: target.isGroup,
    };
  });
  const visible = [...newRows, ...legacyRows].filter((row) => matches(row, filter));
  if (legacyRows.length || newPairs.size) visible.sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.timestamp - a.timestamp);
  // 输入框有字时整列换成搜索页（v3-5）；Esc 清空回到会话列表。
  const words = query.trim();

  let body;
  if (visible.length === 0 && (state.phase === 'loading' || state.phase === 'idle')) {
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
      <ul className={styles.rows}>
        {visible.map((row) => {
          if (row.origin === 'old') {
            const peer = pairedUser(row.target, old.targets, state);
            return <li key={row.key}>
              <button aria-current={old.selected === row.key ? 'true' : undefined} className={styles.row}
                onClick={() => selectOld(row.target, peer)} type="button">
                <Avatar avatar={oldAvatar(row.title)} />
                <span className={styles.main}>
                  <span className={styles.line1}>
                    <span className={styles.name}>{row.title}</span>
                    <small>{peer === null ? '旧端' : '新 / 旧'}</small>
                    {row.time ? <span className={styles.time}>{row.time}</span> : null}
                  </span>
                  <span className={styles.summary}>{row.summary}</span>
                </span>
              </button>
            </li>;
          }
          const conversation = state.conversations[row.key]!;
          const avatar = conversationAvatar(state, conversation);
          const presence = avatar.kind === 'person' && !avatar.bot ? userPresence(state, avatar.userId) : null;
          return (
            <li key={row.key}>
              <button
                aria-current={!old.selected && state.selected === row.key ? 'true' : undefined}
                className={styles.row}
                onClick={() => selectNew(row.key)}
                type="button"
              >
                <Avatar avatar={avatar} presence={presence} />
                <span className={styles.main}>
                  <span className={styles.line1}>
                    <span className={styles.name}>{row.title}</span>
                    <small>{row.legacy ? '新 / 旧' : '新端'}</small>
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
      <OldConnection />
      {state.offline ? <p className={styles.offline} role="status">连接中断，正在重新连接…</p> : null}
      {words && (state.phase === 'ready' || old.status.phase === 'ready') ? (
        <>
          {old.status.phase === 'ready' ? <OldSearch key={words} query={words} /> : null}
          {state.phase === 'ready' ? <SearchResults key={words} query={words} /> : null}
        </>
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
      {old.status.phase === 'ready' && (old.cursor !== null || old.listFailed) ? <p className={styles.state}>
        <button type="button" className={styles.retry} disabled={old.listLoading}
          onClick={() => void loadOldConversations(old.cursor !== null)}>
          {old.listFailed ? '重试读取旧端会话' : '更多旧端会话'}
        </button>
      </p> : null}
      </>
      )}
    </>
  );
}

function OldConnection() {
  const { status, image } = useEMobile();
  const [answer, setAnswer] = useState('');
  if (status.phase === 'disabled') return null;
  if (status.phase === 'unbound') return <p className={styles.state}>
    连接 E-Mobile 需要先<Link to="/settings/bindings">绑定本人 OA 账号</Link>。
  </p>;
  if (status.phase === 'idle' || status.phase === 'password') return <p className={styles.state}>
    <button className={styles.retry} onClick={() => void oldAction('start')} type="button">连接 E-Mobile</button>
  </p>;
  if (status.phase === 'ready') return null;
  const reauth = ['failed', 'closed', 'identity_unverified'].includes(status.phase);
  return <div className={styles.state}>
    <span role="status">
      {status.phase === 'identity_unverified' ? '待核实收发账号'
        : reauth ? '旧端连接中断'
          : status.phase === 'captcha' ? 'E-Mobile 需要验证码'
            : status.phase === 'unavailable' ? 'E-Mobile 暂不可用' : '正在连接 E-Mobile…'}
      {status.code ? `（${status.code}）` : null}
    </span>
    {status.phase === 'captcha' || reauth ? <button className={styles.retry} type="button" onClick={() => {
      setAnswer('');
      void oldAction('captcha');
    }}>{image ? '刷新验证码' : '获取验证码'}</button> : null}
    {image ? <form onSubmit={(event) => {
      event.preventDefault();
      const value = answer;
      setAnswer('');
      void oldAction('login', { challenge: image.challenge, answer: value });
    }}>
      <img src={image.image} alt="E-Mobile 验证码" />
      <input aria-label="E-Mobile 验证码" autoComplete="off" value={answer} onChange={(event) => setAnswer(event.target.value)} />
      <button type="submit" disabled={!answer.trim()}>连接</button>
    </form> : null}
    {['failed', 'closed'].includes(status.phase) ? <button className={styles.retry} type="button"
      onClick={() => void oldAction('reconnect')}>重连旧端</button> : null}
    {reauth ? <button className={styles.retry} type="button"
      onClick={() => void oldAction('restart')}>重新登录旧端</button> : null}
    {status.phase === 'unavailable' ? <button className={styles.retry} type="button"
      onClick={() => void oldAction('status')}>重新检查</button> : null}
  </div>;
}

function OldSearch({ query }: { query: string }) {
  const [items, setItems] = useState<OldTarget[]>([]);
  const [status, setStatus] = useState<'loading' | 'ready' | 'failed'>('loading');
  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void searchOld(query, controller.signal).then((result) => {
        setItems(result);
        setStatus('ready');
      }, () => {
        if (!controller.signal.aborted) setStatus('failed');
      });
    }, 250);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [query]);
  if (status !== 'ready') return <p className={styles.state} role="status">
    {status === 'loading' ? '正在搜索 E-Mobile…' : 'E-Mobile 搜索失败。'}
  </p>;
  return <ul className={styles.rows}>{items.map((target) => <li key={targetKey(target)}>
    <button className={styles.row} onClick={() => {
      const { targets } = useEMobile.getState();
      selectOld(target, pairedUser(target, targets, useImStore.getState()));
    }} type="button">
      <Avatar avatar={oldAvatar(target.title)} /><span className={styles.name}>{target.title}</span><small>旧端</small>
    </button>
  </li>)}</ul>;
}
