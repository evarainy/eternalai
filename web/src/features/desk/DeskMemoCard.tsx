import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent, MouseEvent } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import message from 'antd/es/message';
import {
  createDeskMemo,
  deleteDeskMemo,
  updateDeskMemo,
} from '../../api/desk';
import type { DeskMemoItem, DeskMemoListResult, DeskMemoUpdateInput } from '../../api/desk';
import { ApiError } from '../../api/mutator';
import { useIdentityUnconfirmed } from '../../app/identity';
import { Icon } from '../../shared/ui/Icon';
import { useAuthStore } from '../../stores/authStore';
import { deskMemosQueryKey, useDeskMemos } from './deskData';
import { DeskCard, QueryBody } from './deskCardPrimitives';
import type { CardProps } from './deskCardPrimitives';
import styles from './Desk.module.css';

/** 与后端及数据库一致：按 Unicode 码点计数，最多 500 字。 */
const MEMO_MAX_LENGTH = 500;

function isImeComposing(event: KeyboardEvent): boolean {
  return event.nativeEvent.isComposing || event.keyCode === 229;
}

function codePointLength(text: string): number {
  return Array.from(text).length;
}

function buildMemoAsk(items: readonly DeskMemoItem[] | undefined): string {
  const pending = (items ?? []).filter((item) => !item.done).slice(0, 8);
  if (pending.length === 0) return '把备忘录里今天要做的列出来';
  const numbered = pending.map((item, idx) => `${idx + 1}. ${item.content}`).join('；');
  return `帮我梳理一下备忘录里未完成的事项，先做哪件：${numbered}`;
}

function memoErrorText(err: unknown, fallback: string): string | null {
  if (err instanceof ApiError) {
    if (err.code === 'identity_changed' || err.code === 'authentication_required') {
      return null;
    }
    if (err.code === 'desk_memo_limit_reached') {
      return '备忘录条目已达上限，请先清理部分条目后再新增';
    }
    if (err.code === 'desk_memo_not_found') {
      return '这条备忘已不存在，已为你刷新列表';
    }
    if (err.code === 'desk_memo_store_unavailable') {
      return '备忘录服务暂不可用，请稍后重试';
    }
  }
  return fallback;
}

/** 案头备忘录信笺卡片（后端持久化，不落本地存储）。 */
export function MemoCard({ onAsk, size }: CardProps) {
  const unconfirmed = useIdentityUnconfirmed();
  const generation = useAuthStore((state) => state.generation);
  const queryClient = useQueryClient();
  const query = useDeskMemos();

  const [draft, setDraft] = useState('');
  const [creating, setCreating] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingValue, setEditingValue] = useState('');
  const [busyIds, setBusyIds] = useState<ReadonlySet<string>>(() => new Set());

  const editRef = useRef<HTMLTextAreaElement | null>(null);
  const editHandledRef = useRef(false);
  const inFlightWritesRef = useRef(0);

  useEffect(() => {
    if (editingId === null) return;
    const el = editRef.current;
    if (el === null) return;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
  }, [editingId]);

  useLayoutEffect(() => {
    if (editingId === null) return;
    const el = editRef.current;
    if (el === null) return;
    el.style.height = 'auto';
    if (el.scrollHeight > 0) {
      el.style.height = `${el.scrollHeight}px`;
    }
  }, [editingId, editingValue]);

  const items = unconfirmed ? undefined : query.data?.items;

  const sub = useMemo(() => {
    if (items === undefined) return undefined;
    const left = items.filter((item) => !item.done).length;
    if (left > 0) return `${left} 条没划掉`;
    return items.length > 0 ? '都办完了' : '随手记一笔';
  }, [items]);

  const ask = useMemo(() => buildMemoAsk(items), [items]);
  const saving = creating || busyIds.size > 0;

  const markBusy = (id: string, busy: boolean) => {
    setBusyIds((prev) => {
      const next = new Set(prev);
      if (busy) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const updateCache = (
    reqGen: number,
    updater: (currentItems: DeskMemoItem[]) => DeskMemoItem[],
  ) => {
    queryClient.setQueryData<DeskMemoListResult>(
      deskMemosQueryKey(reqGen),
      (current) => (current === undefined ? current : { items: updater(current.items) }),
    );
  };

  const beginWrite = async (reqGen: number) => {
    inFlightWritesRef.current += 1;
    await queryClient.cancelQueries({ queryKey: deskMemosQueryKey(reqGen) });
  };

  const finishWrite = (reqGen: number, shouldSync: boolean) => {
    inFlightWritesRef.current = Math.max(0, inFlightWritesRef.current - 1);
    if (shouldSync && inFlightWritesRef.current === 0 && useAuthStore.getState().generation === reqGen) {
      void queryClient.invalidateQueries({ queryKey: deskMemosQueryKey(reqGen) });
    }
  };

  const handleCreate = async () => {
    if (unconfirmed || creating || query.data === undefined) return;
    const content = draft.trim();
    if (!content) return;
    if (codePointLength(content) > MEMO_MAX_LENGTH) {
      void message.warning(`备忘内容最多 ${MEMO_MAX_LENGTH} 字`);
      return;
    }
    const reqGen = generation;
    setCreating(true);
    let succeeded = false;
    await beginWrite(reqGen);
    try {
      const created = await createDeskMemo({ content });
      if (useAuthStore.getState().generation !== reqGen) return;
      succeeded = true;
      updateCache(reqGen, (list) => [created, ...list.filter((it) => it.id !== created.id)]);
      setDraft('');
    } catch (err) {
      if (useAuthStore.getState().generation !== reqGen) return;
      const text = memoErrorText(err, '新增备忘失败，请稍后重试');
      if (text !== null) void message.error(text);
    } finally {
      if (useAuthStore.getState().generation === reqGen) {
        setCreating(false);
      }
      finishWrite(reqGen, succeeded);
    }
  };

  const patchMemo = async (
    item: DeskMemoItem,
    patch: DeskMemoUpdateInput,
    errorFallback: string,
  ) => {
    if (unconfirmed || busyIds.has(item.id)) return;
    const reqGen = generation;
    const rollback: Partial<DeskMemoItem> = {};
    if (patch.content !== undefined) rollback.content = item.content;
    if (patch.done !== undefined) rollback.done = item.done;

    markBusy(item.id, true);
    let shouldSync = false;
    await beginWrite(reqGen);
    updateCache(reqGen, (list) =>
      list.map((it) => (it.id === item.id ? { ...it, ...patch } : it)),
    );
    try {
      const updated = await updateDeskMemo(item.id, patch);
      if (useAuthStore.getState().generation !== reqGen) return;
      shouldSync = true;
      updateCache(reqGen, (list) =>
        list.map((it) => (it.id === updated.id ? updated : it)),
      );
    } catch (err) {
      if (useAuthStore.getState().generation !== reqGen) return;
      if (err instanceof ApiError && err.code === 'desk_memo_not_found') {
        shouldSync = true;
        updateCache(reqGen, (list) => list.filter((it) => it.id !== item.id));
      } else {
        updateCache(reqGen, (list) =>
          list.map((it) => (it.id === item.id ? { ...it, ...rollback } : it)),
        );
      }
      const text = memoErrorText(err, errorFallback);
      if (text !== null) void message.error(text);
    } finally {
      if (useAuthStore.getState().generation === reqGen) {
        markBusy(item.id, false);
      }
      finishWrite(reqGen, shouldSync);
    }
  };

  const startEdit = (item: DeskMemoItem) => {
    if (unconfirmed || busyIds.has(item.id)) return;
    editHandledRef.current = false;
    setEditingId(item.id);
    setEditingValue(item.content);
  };

  const cancelEdit = () => {
    editHandledRef.current = true;
    setEditingId(null);
    setEditingValue('');
  };

  const commitEdit = async (item: DeskMemoItem, rawValue: string) => {
    if (editHandledRef.current) return;
    const nextContent = rawValue.trim();
    if (codePointLength(nextContent) > MEMO_MAX_LENGTH) {
      void message.warning(`备忘内容最多 ${MEMO_MAX_LENGTH} 字`);
      return;
    }
    editHandledRef.current = true;
    setEditingId(null);
    setEditingValue('');
    if (!nextContent || nextContent === item.content) return;
    await patchMemo(item, { content: nextContent }, '保存备忘修改失败，请稍后重试');
  };

  const handleToggleDone = async (item: DeskMemoItem) => {
    if (unconfirmed || busyIds.has(item.id)) return;
    const patch: DeskMemoUpdateInput = { done: !item.done };
    if (editingId === item.id) {
      const nextContent = editingValue.trim();
      if (codePointLength(nextContent) > MEMO_MAX_LENGTH) {
        void message.warning(`备忘内容最多 ${MEMO_MAX_LENGTH} 字`);
        return;
      }
      editHandledRef.current = true;
      setEditingId(null);
      setEditingValue('');
      if (nextContent && nextContent !== item.content) {
        patch.content = nextContent;
      }
    }
    await patchMemo(item, patch, '更新备忘状态失败，请稍后重试');
  };

  const handleDelete = async (item: DeskMemoItem, index: number) => {
    if (unconfirmed || busyIds.has(item.id)) return;
    if (editingId === item.id) {
      cancelEdit();
    }
    const reqGen = generation;
    markBusy(item.id, true);
    let shouldSync = false;
    await beginWrite(reqGen);
    updateCache(reqGen, (list) => list.filter((it) => it.id !== item.id));
    try {
      await deleteDeskMemo(item.id);
      if (useAuthStore.getState().generation !== reqGen) return;
      shouldSync = true;
    } catch (err) {
      if (useAuthStore.getState().generation !== reqGen) return;
      if (err instanceof ApiError && err.code === 'desk_memo_not_found') {
        shouldSync = true;
      } else {
        updateCache(reqGen, (list) => {
          if (list.some((it) => it.id === item.id)) return list;
          const next = [...list];
          next.splice(Math.min(index, next.length), 0, item);
          return next;
        });
        const text = memoErrorText(err, '删除备忘失败，请稍后重试');
        if (text !== null) void message.error(text);
      }
    } finally {
      if (useAuthStore.getState().generation === reqGen) {
        markBusy(item.id, false);
      }
      finishWrite(reqGen, shouldSync);
    }
  };

  const preventEditBlur = (itemId: string) => (event: MouseEvent<HTMLButtonElement>) => {
    if (event.button === 0 && editingId === itemId) {
      event.preventDefault();
    }
  };

  const foot = (
    <div className={styles.memoAdd} data-focus-ring="host">
      <Icon name="plus" size={16} />
      <input
        aria-busy={creating}
        aria-label="新增备忘"
        disabled={query.data === undefined}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (isImeComposing(event) || event.key !== 'Enter') return;
          event.preventDefault();
          void handleCreate();
        }}
        placeholder="记一笔，回车保存"
        readOnly={creating}
        type="text"
        value={draft}
      />
      <small>{saving ? '保存中…' : '自动保存'}</small>
    </div>
  );

  return (
    <DeskCard
      ask={ask}
      className={styles.memoCard}
      foot={foot}
      onAsk={onAsk}
      size={size}
      sub={sub}
      title="备忘录"
    >
      <QueryBody
        query={query}
        render={(data) => (
          data.items.length === 0 ? (
            <p className={styles.memoEmpty}>还没有备忘，在下方记一笔吧</p>
          ) : (
            <ul className={styles.memoList}>
              {data.items.map((item, index) => {
                const isEditing = editingId === item.id;
                const isBusy = busyIds.has(item.id);
                return (
                  <li
                    className={styles.memoItem}
                    data-done={item.done ? 'true' : 'false'}
                    data-focus-ring="host"
                    key={item.id}
                  >
                    <button
                      aria-label={item.done ? `取消划掉：${item.content}` : `划掉：${item.content}`}
                      aria-pressed={item.done}
                      className={styles.memoCheck}
                      disabled={isBusy}
                      onClick={() => { void handleToggleDone(item); }}
                      onMouseDown={preventEditBlur(item.id)}
                      title={item.done ? '取消划掉' : '划掉'}
                      type="button"
                    >
                      <Icon className={styles.memoCheckIcon} name="check" size={11} strokeWidth={3} />
                    </button>

                    {isEditing ? (
                      <textarea
                        aria-label="编辑备忘内容"
                        className={styles.memoEdit}
                        onBlur={() => { void commitEdit(item, editingValue); }}
                        onChange={(event) => setEditingValue(event.target.value)}
                        onKeyDown={(event) => {
                          if (isImeComposing(event)) return;
                          if (event.key === 'Escape') {
                            event.preventDefault();
                            cancelEdit();
                          } else if (event.key === 'Enter') {
                            event.preventDefault();
                            void commitEdit(item, editingValue);
                          }
                        }}
                        ref={editRef}
                        rows={1}
                        value={editingValue}
                      />
                    ) : (
                      <button
                        aria-label={`编辑备忘：${item.content}`}
                        className={styles.memoText}
                        disabled={isBusy}
                        onClick={() => startEdit(item)}
                        title="点击编辑"
                        type="button"
                      >
                        {item.content}
                      </button>
                    )}

                    {!item.done && item.tag.trim() !== '' ? (
                      <em className={styles.memoTag}>{item.tag}</em>
                    ) : null}

                    <button
                      aria-label={`交给 AI 办：${item.content}`}
                      className={styles.memoTool}
                      onClick={() => onAsk(`帮我办这件事：${item.content}`)}
                      title="交给 AI 办"
                      type="button"
                    >
                      <Icon name="sparkle" size={15} />
                    </button>
                    <button
                      aria-label={`删掉备忘：${item.content}`}
                      className={styles.memoTool}
                      disabled={isBusy}
                      onClick={() => { void handleDelete(item, index); }}
                      onMouseDown={preventEditBlur(item.id)}
                      title="删掉"
                      type="button"
                    >
                      <Icon name="close" size={15} />
                    </button>
                  </li>
                );
              })}
            </ul>
          )
        )}
      />
    </DeskCard>
  );
}
