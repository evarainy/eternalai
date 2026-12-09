import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { FocusEvent, KeyboardEvent, MouseEvent } from 'react';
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
import { buildDeskChatContext, type DeskMemoEntry } from '../../contracts/deskContext';
import { Icon } from '../../shared/ui/Icon';
import { useAuthStore } from '../../stores/authStore';
import { deskMemosQueryKey, useDeskMemos } from './deskData';
import { CardSkeleton, CardState, DeskCard, QueryBody } from './deskCardPrimitives';
import type { CardProps } from './deskCardPrimitives';
import styles from './Desk.module.css';

/** 与后端及数据库一致：按 Unicode 码点计数，正文最多 500 字、标签最多 20 字。 */
const MEMO_MAX_LENGTH = 500;
const MEMO_TAG_MAX_LENGTH = 20;
const QUICK_MEMO_TAGS = ['今天', '明天', '本周'] as const;

function isImeComposing(event: KeyboardEvent): boolean {
  return event.nativeEvent.isComposing || event.keyCode === 229;
}

function codePointLength(text: string): number {
  return Array.from(text).length;
}

function buildMemoAsk(items: readonly DeskMemoItem[] | undefined): string {
  return items?.some((item) => !item.done)
    ? '帮我梳理一下备忘录里未完成的事项，先做哪件'
    : '把备忘录里今天要做的列出来';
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
export function MemoCard({ onAsk, size, entry }: CardProps & { entry?: DeskMemoEntry }) {
  const unconfirmed = useIdentityUnconfirmed();
  const generation = useAuthStore((state) => state.generation);
  const queryClient = useQueryClient();
  const query = useDeskMemos(true, entry === undefined ? undefined : 'always');

  const [draft, setDraft] = useState('');
  const [draftTag, setDraftTag] = useState('');
  const [tagPickerOpen, setTagPickerOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [clearingDone, setClearingDone] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingValue, setEditingValue] = useState('');
  const [editingTag, setEditingTag] = useState('');
  const [busyIds, setBusyIds] = useState<ReadonlySet<string>>(() => new Set());

  const editRef = useRef<HTMLTextAreaElement | null>(null);
  const editTagRef = useRef<HTMLInputElement | null>(null);
  const editFocusTargetRef = useRef<'content' | 'tag'>('content');
  const editHandledRef = useRef(false);
  const addInputRef = useRef<HTMLInputElement | null>(null);
  const entryControlRef = useRef<HTMLButtonElement | null>(null);
  const inFlightWritesRef = useRef(0);

  useEffect(() => {
    setDraft('');
    setDraftTag('');
    setTagPickerOpen(false);
    setCreating(false);
    setClearingDone(false);
    setEditingId(null);
    setEditingValue('');
    setEditingTag('');
    setBusyIds(new Set());
  }, [generation]);

  useEffect(() => {
    if (!unconfirmed) return;
    editHandledRef.current = true;
    setEditingId(null);
    setEditingValue('');
    setEditingTag('');
    setTagPickerOpen(false);
  }, [unconfirmed]);

  useEffect(() => {
    if (editingId === null) return;
    if (editFocusTargetRef.current === 'tag') {
      const tagEl = editTagRef.current;
      if (tagEl !== null) {
        tagEl.focus();
        tagEl.setSelectionRange(tagEl.value.length, tagEl.value.length);
        return;
      }
    }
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

  const entryReady = query.isFetchedAfterMount && query.isSuccess;
  useEffect(() => {
    if (entry === undefined || unconfirmed || !entryReady) return;
    const control = entry.operation === 'create_memo' ? addInputRef.current : entryControlRef.current;
    control?.focus();
  }, [entry, entryReady, unconfirmed]);

  const items = unconfirmed || (entry !== undefined && !entryReady) ? undefined : query.data?.items;

  const doneCount = useMemo(
    () => (items ?? []).filter((item) => item.done).length,
    [items],
  );

  const sub = useMemo(() => {
    if (items === undefined) return undefined;
    const left = items.length - doneCount;
    if (left > 0) return `${left} 条没划掉`;
    return items.length > 0 ? '都办完了' : '随手记一笔';
  }, [items, doneCount]);

  const ask = useMemo(() => buildMemoAsk(items), [items]);
  const saving = creating || clearingDone || busyIds.size > 0;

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

  const finishWrite = (reqGen: number) => {
    inFlightWritesRef.current = Math.max(0, inFlightWritesRef.current - 1);
    if (inFlightWritesRef.current === 0 && useAuthStore.getState().generation === reqGen) {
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
    const tag = draftTag.trim();
    if (codePointLength(tag) > MEMO_TAG_MAX_LENGTH) {
      void message.warning(`备忘标签最多 ${MEMO_TAG_MAX_LENGTH} 字`);
      return;
    }
    const reqGen = generation;
    setCreating(true);
    await beginWrite(reqGen);
    try {
      const created = await createDeskMemo(tag ? { content, tag } : { content });
      if (useAuthStore.getState().generation !== reqGen) return;
      updateCache(reqGen, (list) => [created, ...list.filter((it) => it.id !== created.id)]);
      setDraft('');
      setDraftTag('');
      setTagPickerOpen(false);
    } catch (err) {
      if (useAuthStore.getState().generation !== reqGen) return;
      const text = memoErrorText(err, '新增备忘失败，请稍后重试');
      if (text !== null) void message.error(text);
    } finally {
      if (useAuthStore.getState().generation === reqGen) {
        setCreating(false);
      }
      finishWrite(reqGen);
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
    if (patch.tag !== undefined) rollback.tag = item.tag;
    if (patch.done !== undefined) rollback.done = item.done;

    markBusy(item.id, true);
    await beginWrite(reqGen);
    updateCache(reqGen, (list) =>
      list.map((it) => (it.id === item.id ? { ...it, ...patch } : it)),
    );
    try {
      const updated = await updateDeskMemo(item.id, patch);
      if (useAuthStore.getState().generation !== reqGen) return;
      updateCache(reqGen, (list) =>
        list.map((it) => (it.id === updated.id ? updated : it)),
      );
    } catch (err) {
      if (useAuthStore.getState().generation !== reqGen) return;
      if (err instanceof ApiError && err.code === 'desk_memo_not_found') {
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
      finishWrite(reqGen);
    }
  };

  const getEditLimitWarning = (rawContent: string, rawTag: string): string | null => {
    if (codePointLength(rawContent.trim()) > MEMO_MAX_LENGTH) {
      return `备忘内容最多 ${MEMO_MAX_LENGTH} 字`;
    }
    if (codePointLength(rawTag.trim()) > MEMO_TAG_MAX_LENGTH) {
      return `备忘标签最多 ${MEMO_TAG_MAX_LENGTH} 字`;
    }
    return null;
  };

  const isCurrentEditOverLimit = () =>
    editingId !== null && getEditLimitWarning(editingValue, editingTag) !== null;

  const startEdit = (item: DeskMemoItem, focusTarget: 'content' | 'tag' = 'content') => {
    if (unconfirmed || busyIds.has(item.id) || clearingDone) return;
    if (editingId === item.id) return;
    if (isCurrentEditOverLimit()) return;
    editHandledRef.current = false;
    editFocusTargetRef.current = focusTarget;
    setEditingId(item.id);
    setEditingValue(item.content);
    setEditingTag(item.tag);
  };

  const cancelEdit = () => {
    editHandledRef.current = true;
    setEditingId(null);
    setEditingValue('');
    setEditingTag('');
  };

  const commitEdit = async (item: DeskMemoItem, rawContent: string, rawTag: string) => {
    if (editHandledRef.current) return;
    const nextContent = rawContent.trim();
    const nextTag = rawTag.trim();
    if (codePointLength(nextContent) > MEMO_MAX_LENGTH) {
      void message.warning(`备忘内容最多 ${MEMO_MAX_LENGTH} 字`);
      return;
    }
    if (codePointLength(nextTag) > MEMO_TAG_MAX_LENGTH) {
      void message.warning(`备忘标签最多 ${MEMO_TAG_MAX_LENGTH} 字`);
      return;
    }
    editHandledRef.current = true;
    setEditingId(null);
    setEditingValue('');
    setEditingTag('');
    const patch: DeskMemoUpdateInput = {};
    if (nextContent && nextContent !== item.content) {
      patch.content = nextContent;
    }
    if (nextTag !== item.tag) {
      patch.tag = nextTag;
    }
    if (patch.content === undefined && patch.tag === undefined) return;
    await patchMemo(item, patch, '保存备忘修改失败，请稍后重试');
  };

  const handleEditBlur = (item: DeskMemoItem) => (event: FocusEvent<HTMLDivElement>) => {
    if (event.currentTarget.contains(event.relatedTarget as Node | null)) {
      return;
    }
    void commitEdit(item, editingValue, editingTag);
  };

  const handleEditKeyDown = (item: DeskMemoItem) => (event: KeyboardEvent) => {
    if (isImeComposing(event)) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      cancelEdit();
    } else if (event.key === 'Enter') {
      event.preventDefault();
      void commitEdit(item, editingValue, editingTag);
    }
  };

  const handleToggleDone = async (item: DeskMemoItem) => {
    if (unconfirmed || busyIds.has(item.id) || clearingDone) return;
    const patch: DeskMemoUpdateInput = { done: !item.done };
    if (editingId === item.id) {
      const nextContent = editingValue.trim();
      const nextTag = editingTag.trim();
      if (codePointLength(nextContent) > MEMO_MAX_LENGTH) {
        void message.warning(`备忘内容最多 ${MEMO_MAX_LENGTH} 字`);
        return;
      }
      if (codePointLength(nextTag) > MEMO_TAG_MAX_LENGTH) {
        void message.warning(`备忘标签最多 ${MEMO_TAG_MAX_LENGTH} 字`);
        return;
      }
      editHandledRef.current = true;
      setEditingId(null);
      setEditingValue('');
      setEditingTag('');
      if (nextContent && nextContent !== item.content) {
        patch.content = nextContent;
      }
      if (nextTag !== item.tag) {
        patch.tag = nextTag;
      }
    }
    await patchMemo(item, patch, '更新备忘状态失败，请稍后重试');
  };

  const handleDelete = async (item: DeskMemoItem, index: number) => {
    if (unconfirmed || busyIds.has(item.id) || clearingDone) return;
    if (editingId === item.id) {
      cancelEdit();
    }
    const reqGen = generation;
    markBusy(item.id, true);
    await beginWrite(reqGen);
    updateCache(reqGen, (list) => list.filter((it) => it.id !== item.id));
    try {
      await deleteDeskMemo(item.id);
    } catch (err) {
      if (useAuthStore.getState().generation !== reqGen) return;
      if (!(err instanceof ApiError && err.code === 'desk_memo_not_found')) {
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
      finishWrite(reqGen);
    }
  };

  const handleClearDone = async () => {
    if (unconfirmed || clearingDone || items === undefined) return;
    const doneItems = items.filter((item) => item.done && !busyIds.has(item.id));
    if (doneItems.length === 0) return;

    const doneIds = new Set(doneItems.map((item) => item.id));
    if (editingId !== null && doneIds.has(editingId)) {
      const limitWarning = getEditLimitWarning(editingValue, editingTag);
      if (limitWarning !== null) {
        void message.warning(limitWarning);
        return;
      }
      cancelEdit();
    }

    const reqGen = generation;
    setClearingDone(true);
    setBusyIds((prev) => {
      const next = new Set(prev);
      for (const id of doneIds) next.add(id);
      return next;
    });
    await beginWrite(reqGen);

    try {
      if (useAuthStore.getState().generation !== reqGen) return;
      updateCache(reqGen, (list) => list.filter((it) => !doneIds.has(it.id)));
      const results = await Promise.allSettled(
        doneItems.map((item) => deleteDeskMemo(item.id)),
      );
      if (useAuthStore.getState().generation !== reqGen) return;

      const failedItems: DeskMemoItem[] = [];
      let firstError: unknown = null;
      results.forEach((res, idx) => {
        if (res.status === 'rejected') {
          const err = res.reason;
          if (!(err instanceof ApiError && err.code === 'desk_memo_not_found')) {
            failedItems.push(doneItems[idx]!);
            if (firstError === null) firstError = err;
          }
        }
      });

      if (failedItems.length > 0) {
        updateCache(reqGen, (list) => {
          const existing = new Set(list.map((it) => it.id));
          return [...list, ...failedItems.filter((it) => !existing.has(it.id))];
        });
        const text = memoErrorText(
          firstError,
          failedItems.length === doneItems.length
            ? '清理已划掉备忘失败，请稍后重试'
            : `有 ${failedItems.length} 条备忘清理失败，已刷新列表`,
        );
        if (text !== null) void message.error(text);
      }
    } finally {
      if (useAuthStore.getState().generation === reqGen) {
        setClearingDone(false);
        setBusyIds((prev) => {
          const next = new Set(prev);
          for (const id of doneIds) next.delete(id);
          return next;
        });
      }
      finishWrite(reqGen);
    }
  };

  const handleFocusAdd = () => {
    if (unconfirmed || query.data === undefined) return;
    if (isCurrentEditOverLimit()) return;
    const input = addInputRef.current;
    if (input === null) return;
    input.focus();
    input.scrollIntoView?.({ block: 'nearest' });
  };

  const preventEditBlur = (itemId: string) => (event: MouseEvent<HTMLButtonElement>) => {
    if (event.button === 0 && editingId === itemId) {
      event.preventDefault();
    }
  };

  const foot = (
    <div className={styles.memoFootWrap}>
      {tagPickerOpen ? (
        <div className={styles.memoTagBar}>
          <div aria-label="快捷标签" className={styles.memoTagPresets} role="group">
            {QUICK_MEMO_TAGS.map((preset) => {
              const active = draftTag.trim() === preset;
              return (
                <button
                  aria-pressed={active}
                  className={styles.memoTagPreset}
                  data-on={active ? 'true' : 'false'}
                  disabled={creating}
                  key={preset}
                  onClick={() => {
                    setDraftTag(active ? '' : preset);
                    addInputRef.current?.focus();
                  }}
                  type="button"
                >
                  {preset}
                </button>
              );
            })}
          </div>
          <input
            aria-label="自定义备忘标签"
            className={styles.memoTagCustom}
            disabled={query.data === undefined}
            onChange={(event) => setDraftTag(event.target.value)}
            onKeyDown={(event) => {
              if (isImeComposing(event)) return;
              if (event.key === 'Enter') {
                event.preventDefault();
                void handleCreate();
              } else if (event.key === 'Escape') {
                event.preventDefault();
                setTagPickerOpen(false);
                addInputRef.current?.focus();
              }
            }}
            placeholder="自填标签…"
            readOnly={creating}
            type="text"
            value={draftTag}
          />
          {draftTag.trim() !== '' ? (
            <button
              aria-label="清空标签"
              className={styles.memoTagClear}
              disabled={creating}
              onClick={() => setDraftTag('')}
              title="清空标签"
              type="button"
            >
              <Icon name="close" size={11} />
            </button>
          ) : null}
        </div>
      ) : null}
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
          ref={addInputRef}
          type="text"
          value={draft}
        />
        <button
          aria-expanded={tagPickerOpen}
          aria-label={draftTag.trim() !== '' ? `已选标签：${draftTag.trim()}，点击修改` : '添加标签'}
          className={styles.memoTagBtn}
          data-active={draftTag.trim() !== '' || tagPickerOpen ? 'true' : 'false'}
          disabled={query.data === undefined || creating}
          onClick={() => setTagPickerOpen((prev) => !prev)}
          title="为新备忘添加标签（可选）"
          type="button"
        >
          {draftTag.trim() !== '' ? `#${draftTag.trim()}` : '标签'}
        </button>
        <span className={styles.memoFootRight}>
          {entry === undefined && doneCount > 0 ? (
            <button
              className={styles.memoClearBtn}
              disabled={saving}
              onClick={() => { void handleClearDone(); }}
              onMouseDown={(event) => {
                if (event.button === 0 && editingId !== null) {
                  event.preventDefault();
                }
              }}
              title={`批量清理 ${doneCount} 条已划掉的备忘`}
              type="button"
            >
              {clearingDone ? '清理中…' : (saving ? '保存中…' : '清理已划掉')}
            </button>
          ) : (
            <small>{clearingDone ? '清理中…' : (saving ? '保存中…' : '自动保存')}</small>
          )}
        </span>
      </div>
    </div>
  );

  if (entry !== undefined) {
    if (unconfirmed) return <CardState icon="lock" text="正在核对当前账号身份…" />;
    if (query.isError) {
      const unavailable = query.error instanceof ApiError && query.error.status === 403;
      return <CardState icon="alert" text={unavailable ? '当前账号无权读取备忘。' : '暂时无法读取备忘，请稍后重试。'} />;
    }
    if (!entryReady) return <CardSkeleton />;
    if (entry.memoId !== null && !items?.some((item) => item.id === entry.memoId)) {
      return <CardState icon="alert" text="这条备忘已删除或当前账号无法访问，请重新选择。" />;
    }
  }

  return (
    <DeskCard
      ask={entry === undefined ? ask : undefined}
      className={styles.memoCard}
      deskContext={{ card_id: 'memo' }}
      foot={entry === undefined || entry.operation === 'create_memo' ? foot : undefined}
      onAsk={onAsk}
      size={size}
      sub={entry === undefined ? sub : undefined}
      title="备忘录"
    >
      {entry?.operation !== 'create_memo' ? <QueryBody
        query={query}
        render={(data) => (
          <div className={styles.memoSheet}>
            {data.items.length > 0 ? (
              <ul className={styles.memoList}>
                {data.items.map((item, index) => {
                  if (entry !== undefined && item.id !== entry.memoId) return null;
                  const isEditing = editingId === item.id;
                  const isBusy = busyIds.has(item.id) || clearingDone;
                  return (
                    <li
                      className={styles.memoItem}
                      data-done={item.done ? 'true' : 'false'}
                      data-editing={isEditing ? 'true' : 'false'}
                      data-focus-ring="host"
                      key={item.id}
                      onClick={() => {
                        if (!isEditing) startEdit(item);
                      }}
                      onMouseDown={(event) => {
                        if (isEditing && event.button === 0 && event.target === event.currentTarget) {
                          event.preventDefault();
                        }
                      }}
                    >
                      <button
                        aria-label={item.done ? `取消划掉：${item.content}` : `划掉：${item.content}`}
                        aria-pressed={item.done}
                        className={styles.memoCheck}
                        disabled={isBusy}
                        onClick={(event) => {
                          event.stopPropagation();
                          void handleToggleDone(item);
                        }}
                        onMouseDown={preventEditBlur(item.id)}
                        ref={entry?.operation === 'complete_memo' ? entryControlRef : undefined}
                        title={item.done ? '取消划掉' : '划掉'}
                        type="button"
                      >
                        <Icon className={styles.memoCheckIcon} name="check" size={11} strokeWidth={3} />
                      </button>

                      {isEditing ? (
                        <div
                          className={styles.memoEditWrap}
                          onBlur={handleEditBlur(item)}
                          onClick={(event) => event.stopPropagation()}
                          onMouseDown={(event) => {
                            if (event.button === 0 && event.target === event.currentTarget) {
                              event.preventDefault();
                            }
                          }}
                        >
                          <textarea
                            aria-label="编辑备忘内容"
                            className={styles.memoEdit}
                            onChange={(event) => setEditingValue(event.target.value)}
                            onKeyDown={handleEditKeyDown(item)}
                            ref={editRef}
                            rows={1}
                            value={editingValue}
                          />
                          <input
                            aria-label="编辑备忘标签"
                            className={styles.memoTagEdit}
                            onChange={(event) => setEditingTag(event.target.value)}
                            onKeyDown={handleEditKeyDown(item)}
                            placeholder="标签(可选)"
                            ref={editTagRef}
                            type="text"
                            value={editingTag}
                          />
                        </div>
                      ) : (
                        <>
                          <button
                            aria-label={`编辑备忘：${item.content}`}
                            className={styles.memoText}
                            disabled={isBusy}
                            onClick={(event) => {
                              event.stopPropagation();
                              startEdit(item);
                            }}
                            ref={entry?.operation === 'edit_memo' ? entryControlRef : undefined}
                            title="点击编辑"
                            type="button"
                          >
                            {item.content}
                          </button>

                          {!item.done && item.tag.trim() !== '' ? (
                            <em
                              className={styles.memoTag}
                              onClick={(event) => {
                                event.stopPropagation();
                                startEdit(item, 'tag');
                              }}
                              title="点击编辑标签"
                            >
                              {item.tag}
                            </em>
                          ) : null}
                        </>
                      )}

                      <button
                        aria-label={`交给 AI 办：${item.content}`}
                        className={styles.memoTool}
                        onClick={(event) => {
                          event.stopPropagation();
                          const context = buildDeskChatContext({ card_id: 'memo', memo_id: item.id });
                          if (context.memo_id != null) onAsk('帮我办这件事', context);
                        }}
                        title="交给 AI 办"
                        type="button"
                      >
                        <Icon name="sparkle" size={15} />
                      </button>
                      <button
                        aria-label={`删掉备忘：${item.content}`}
                        className={styles.memoTool}
                        disabled={isBusy}
                        onClick={(event) => {
                          event.stopPropagation();
                          void handleDelete(item, index);
                        }}
                        onMouseDown={preventEditBlur(item.id)}
                        ref={entry?.operation === 'remove_memo' ? entryControlRef : undefined}
                        title="删掉"
                        type="button"
                      >
                        <Icon name="close" size={15} />
                      </button>
                    </li>
                  );
                })}
              </ul>
            ) : null}

            {entry === undefined ? <div
              className={styles.memoBlankPad}
              onClick={handleFocusAdd}
              title="点击空白横格开始写新备忘"
            >
              {data.items.length === 0 ? (
                <p className={styles.memoEmpty}>点任意一行横格开始记一笔吧</p>
              ) : (
                <span className={styles.memoBlankCue}>点空白横格记一笔…</span>
              )}
            </div> : null}
          </div>
        )}
      /> : null}
    </DeskCard>
  );
}
