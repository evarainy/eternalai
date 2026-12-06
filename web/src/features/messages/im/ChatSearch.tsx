import { useEffect, useRef, useState } from 'react';
import type { FormEvent, KeyboardEvent } from 'react';
import { Icon } from '../../../shared/ui/Icon';
import { useEMobile } from '../emobile/store';
import { openConversation, searchConversation, useImStore } from '../zulip/imStore';
import type { ConversationKey } from '../zulip/narrow';
import { messageSummary, separatorTime, userName } from './viewModel';
import styles from './ChatSearch.module.css';

type Hit = { key: string | number; sender: string; timestamp: number; summary: string; open: () => void };

type SearchState =
  | { phase: 'idle' }
  | { phase: 'loading'; query: string }
  | { phase: 'done'; query: string; results: Hit[] }
  | { phase: 'failed'; query: string };

function highlight(text: string, query: string) {
  const index = text.toLowerCase().indexOf(query.toLowerCase());
  if (!query || index < 0) return text;
  return <>{text.slice(0, index)}<mark>{text.slice(index, index + query.length)}</mark>{text.slice(index + query.length)}</>;
}

/**
 * 会话内搜索（Ctrl+F 或输入框工具栏的「聊天记录」）：在本会话 narrow 上加 search 词，点命中后按锚点
 * 定位（FE_PLAN §2.1 第 1 条）。Esc 关闭。
 */
export function ChatSearch({ conversationKey, oldKey, oldKeys, onClose }: {
  conversationKey: ConversationKey | null;
  oldKey: string | null;
  oldKeys?: string[];
  onClose: () => void;
}) {
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState<SearchState>({ phase: 'idle' });
  const input = useRef<HTMLInputElement>(null);
  const sequence = useRef(0);

  useEffect(() => {
    input.current?.focus();
  }, []);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const words = query.trim();
    if (!words) return;
    const current = ++sequence.current;
    setSearch({ phase: 'loading', query: words });
    const old = useEMobile.getState();
    const lowerWords = words.toLowerCase();
    const sources = oldKeys ?? (oldKey ? [oldKey] : []);
    const oldHits = sources.flatMap((sourceKey): Hit[] => {
      const target = old.targets[sourceKey];
      const scoped = oldKeys !== undefined;
      return (old.histories[sourceKey]?.messages ?? []).flatMap((message): Hit[] => {
        const media = message.attachment;
        const cardParts = [message.card?.title, message.card?.description, message.card?.label].filter(Boolean);
        const summary = cardParts.length > 0
          ? cardParts.join(' · ')
          : message.text ?? (media?.kind === 'file' ? media.name ?? '文件' : media ? '图片' : null);
        const sender = message.outgoing ? '我' : message.senderName ?? (target?.isGroup ? '群成员' : target?.title ?? '');
        const searchable = scoped ? `${sender} ${summary ?? ''}` : (summary ?? '');
        if (!summary || !searchable.toLowerCase().includes(lowerWords)) return [];
        const timelineKey = scoped ? `${sourceKey}:${message.key}` : message.key;
        return [{
          key: timelineKey,
          sender,
          timestamp: (message.timestamp ?? message.receivedAt) / 1000,
          summary,
          open: () => document.querySelector(`[data-timeline-key="${CSS.escape(timelineKey)}"]`)?.scrollIntoView({ block: 'center' }),
        }];
      });
    });
    const native = conversationKey ? searchConversation(conversationKey, words) : Promise.resolve([]);
    void native.then(
      (messages) => {
        if (sequence.current !== current) return;
        const state = useImStore.getState();
        const results = [...messages.map((message): Hit => ({
          key: message.id, sender: userName(state, message.sender_id), timestamp: message.timestamp,
          summary: messageSummary(state, message),
          open: () => { if (conversationKey) openConversation(conversationKey, message.id); },
        })), ...oldHits];
        if (oldHits.length) results.sort((a, b) => b.timestamp - a.timestamp);
        setSearch({ phase: 'done', query: words, results });
      },
      () => {
        if (sequence.current !== current) return;
        setSearch(oldHits.length ? { phase: 'done', query: words, results: oldHits } : { phase: 'failed', query: words });
      },
    );
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      onClose();
    }
  };

  return (
    <div className={styles.panel} onKeyDown={onKeyDown}>
      <form className={styles.bar} onSubmit={submit} role="search">
        <Icon name="search" size={15} />
        <input
          aria-label="在本会话中搜索"
          onChange={(event) => setQuery(event.target.value)}
          placeholder="搜索本会话的聊天记录，按 Enter 查找"
          ref={input}
          type="search"
          value={query}
        />
        <button aria-label="关闭搜索" className={styles.close} onClick={onClose} type="button">
          <Icon name="close" size={15} />
        </button>
      </form>
      {search.phase === 'loading' ? <p className={styles.note} role="status">正在搜索…</p> : null}
      {search.phase === 'failed' ? <p className={styles.note} role="alert">搜索失败，请稍后重试。</p> : null}
      {search.phase === 'done' && search.results.length === 0 ? <p className={styles.note}>没有找到「{search.query}」。</p> : null}
      {search.phase === 'done' && search.results.length > 0 ? (
        <ul aria-label={`${search.results.length} 条结果`} className={styles.results}>
          {search.results.map((message) => (
            <li key={message.key}>
              <button onClick={message.open} type="button">
                <span className={styles.meta}>
                  <b>{message.sender}</b>
                  <span>{separatorTime(message.timestamp)}</span>
                </span>
                <span className={styles.snippet}>{highlight(message.summary, search.query)}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
