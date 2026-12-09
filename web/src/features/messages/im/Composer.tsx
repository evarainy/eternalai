import { useEffect, useMemo, useRef, useState } from 'react';
import type { ClipboardEvent, DragEvent, KeyboardEvent, PointerEvent, ReactNode } from 'react';
import { AutoComplete, Dropdown, Popover } from 'antd';
import { ApiError } from '../../../api/mutator';
import { randomUuid } from '../../../shared/lib/randomUuid';
import { Icon } from '../../../shared/ui/Icon';
import { sendOld, sendOldMedia, settleOldDraftSend, targetKey, useEMobile } from '../emobile/store';
import type { Channel, OldTarget } from '../emobile/store';
import { COMPOSER_HEIGHT, clampComposerHeight, readImPrefs, writeImPrefs } from '../zulip/imPrefs';
import { currentDraftSlot, draftBusy, requestDraftSave, switchDraftSlot } from '../zulip/draftSync';
import type { DraftSlot } from '../zulip/draftSync';
import {
  UnconfirmedResult, conversationDrafts, editMessage, onImReset, readRawContent, sendMessage, uploadAttachment, useImStore,
} from '../zulip/imStore';
import type { ConversationKey } from '../zulip/narrow';
import { useComposerBridge } from './composerStore';
import { COMMON_EMOJI, emojiChar } from './emoji';
import { userName } from './viewModel';
import styles from './Composer.module.css';

/** 未发出的文字在本页内存里按会话保留；跨刷新只恢复服务端已确认保存的草稿（FE_PLAN §5.2）。 */
const unsent = new Map<ConversationKey, string>();
onImReset(() => unsent.clear());
const interopDrafts = new Map<string, string>();
const interopChannels = new Map<string, Channel | null>();
const interopReplies = new Map<string, string>();
const interopRoutes = new Map<string, Promise<InteropRoute>>();
const draftKey = (key: string, channel: Channel | null | undefined) => JSON.stringify([key, channel ?? null]);
useEMobile.subscribe((state, previous) => {
  if (state.clearEpoch !== previous.clearEpoch) {
    interopDrafts.clear();
    interopChannels.clear();
    interopReplies.clear();
    interopRoutes.clear();
  }
});

const DRAFT_IDLE_MS = 1500;

const FORMATS = [
  { key: 'bold', label: '粗体', before: '**', after: '**', placeholder: '文字' },
  { key: 'quote', label: '引用', before: '> ', after: '', placeholder: '引用内容' },
  { key: 'code', label: '行内代码', before: '`', after: '`', placeholder: '代码' },
  { key: 'list', label: '列表', before: '- ', after: '', placeholder: '列表项' },
] as const;

interface Attachment {
  id: number;
  file: File;
  preview: string | null;
  progress: number;
}

type DraftStatus = 'saving' | 'saved' | 'unsaved' | null;
const DRAFT_LABEL: Record<Exclude<DraftStatus, null>, string> = { saving: '保存中', saved: '已保存', unsaved: '未保存' };

let nextAttachment = 1;

function failureText(error: unknown, action: string): string {
  if (error instanceof ApiError && error.code === 'im_mapping_required') return '你的消息账号还没有绑定，暂时不能发送。';
  if (error instanceof UnconfirmedResult) return `${action}结果待确认，请查看消息记录后再决定是否重试。`;
  if (error instanceof ApiError && error.code === 'EMOBILE_SEND_UNCONFIRMED') {
    return '发送结果待确认，请查看旧端消息记录。';
  }
  if (error instanceof ApiError && error.code === 'EMOBILE_MEDIA_UNCONFIRMED') {
    return '附件发送结果待确认。再次点击发送可续接同一次操作。';
  }
  if (error instanceof ApiError && error.code === 'EMOBILE_FILE_SHARE_UNVERIFIED') {
    return '当前收件人的旧端文件分享权限尚未核实，草稿已保留。';
  }
  if (error instanceof ApiError && error.code === 'EMOBILE_GROUP_MEDIA_TEXT_UNAVAILABLE') {
    return '此群暂不支持附件和文字一起发送，可只发附件。草稿已保留。';
  }
  if (error instanceof ApiError && error.code === 'EMOBILE_IMAGE_CONTRACT_UNAVAILABLE') {
    return '旧端图片发送暂不可用，草稿已保留。';
  }
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
    return `${action}没有成功：${error.message || '请检查内容后重试'}`;
  }
  return `${action}没有成功，请稍后重试。`;
}

/** 输入框中光标前正在输入的 @ 词。 */
function mentionQuery(text: string, caret: number): { start: number; query: string } | null {
  const match = /(^|\s)@([^\s@*]{0,20})$/.exec(text.slice(0, caret));
  return match ? { start: caret - match[2]!.length - 1, query: match[2]! } : null;
}

/**
 * 输入框（FE_PLAN §3）：Enter 发送、Shift+Enter 换行（按用户设置 `enter_sends`），输入法组字时按 Enter
 * 不发送；@ 候选、表情、格式片段、附件托盘（粘贴截图、拖入文件、预览、移除，点发送时才上传）；
 * 草稿按停顿 1.5 秒、切换会话、失焦保存并显示状态；↑ 编辑上一条。顶边可拖动调高并记住高度。
 */
/** 旧群发送话题的设置（ChatPane 给出）：已知话题、当前筛选的话题、最近一条的话题、读取状态说明。 */
export interface TopicSetting {
  names: string[];
  filter: string | null;
  latest: string;
  note: ReactNode;
}

interface InteropRoute {
  target?: OldTarget;
  channel: Channel | null;
}

export interface InteropComposerSettings {
  target?: OldTarget;
  checking: boolean;
  resolveRoute?: () => Promise<InteropRoute>;
}

export function Composer({ conversationKey, enterSends, placeholder, topic: topicSetting, interop }: {
  conversationKey: ConversationKey | null;
  enterSends: boolean;
  placeholder: string;
  /** 需要选话题的旧群才传；发送话题必须填写，并随草稿保存。 */
  topic?: TopicSetting;
  interop?: InteropComposerSettings;
}) {
  const state = useImStore();
  const oldPhase = useEMobile((state) => state.status.phase);
  const oldEpoch = useEMobile((state) => state.clearEpoch);
  const draftEpoch = useRef(oldEpoch);
  const oldKey = interop?.target ? targetKey(interop.target) : null;
  const memoryKey = interop ? conversationKey ?? oldKey : null;
  const oldSubmission = useEMobile((current) => memoryKey ? current.draftSends[memoryKey] : undefined);
  const localDraft = memoryKey !== null;
  const slot = useRef<DraftSlot | null>(conversationKey ? currentDraftSlot(conversationKey) : null);
  const replyKey = useRef(memoryKey ? interopReplies.get(memoryKey) : undefined);
  const rememberReply = (key: string | undefined) => {
    replyKey.current = key;
    if (!memoryKey) return;
    if (key) interopReplies.set(memoryKey, key);
    else interopReplies.delete(memoryKey);
  };
  const [pinned, setPinned] = useState<Channel | null | undefined>(() => {
    if (!memoryKey) return undefined;
    if (oldSubmission?.media) return 'old';
    const source = interopChannels.get(memoryKey);
    if (source !== undefined) return source;
    return conversationKey && (unsent.has(conversationKey) || slot.current?.saved) ? 'new' : undefined;
  });
  const syncDraft = !localDraft || pinned === 'new';
  const draftSyncAllowed = useRef(syncDraft);
  draftSyncAllowed.current = syncDraft;
  const checkingSlotDraft = useRef(false);
  const channel = !interop && checkingSlotDraft.current ? undefined : pinned;
  const drafts = useMemo(() => conversationKey ? conversationDrafts(state, conversationKey) : [], [state, conversationKey]);
  const [text, setText] = useState(() => {
    const native = conversationKey ? unsent.get(conversationKey) ?? slot.current?.saved ?? '' : '';
    const mediaText = oldSubmission?.media ? oldSubmission.text : undefined;
    return memoryKey
      ? interopDrafts.get(draftKey(memoryKey, pinned)) ?? mediaText ?? (pinned === 'new' ? native : '')
      : native;
  });
  const [height, setHeight] = useState(() => readImPrefs().composerHeight);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // 发送话题：草稿里有就用草稿的，否则跟随筛选的话题或最近一条的话题，直到本人改过。
  const [topic, setTopicState] = useState(() => slot.current?.topic || topicSetting?.filter || topicSetting?.latest || '');
  const topicTouched = useRef(Boolean(slot.current?.topic));
  const [draftStatus, setDraftStatus] = useState<DraftStatus>(null);
  const [attachments, setAttachments] = useState<Attachment[]>(() =>
    oldSubmission?.media?.files.map((item) => ({ ...item, preview: null, progress: 0 })) ?? []);
  const [mention, setMention] = useState<{ start: number; query: string; index: number } | null>(null);
  const [dropping, setDropping] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const filePicker = useRef<HTMLInputElement>(null);
  const imagePicker = useRef<HTMLInputElement>(null);
  const start = useRef<{ y: number; height: number } | null>(null);
  const latestText = useRef(text);
  const idleTimer = useRef<number | undefined>(undefined);
  const abort = useRef<AbortController | null>(null);
  const bridgeEditing = useComposerBridge((bridge) => bridge.editing);
  const editing = bridgeEditing?.key === conversationKey ? bridgeEditing : null;
  const insert = useComposerBridge((bridge) => bridge.insert);
  const beforeEdit = useRef<string | null>(null);
  const unavailable = Boolean(interop && !editing && channel === 'new' && (state.offline || state.phase !== 'ready'));
  const uncertainMedia = !editing && oldSubmission?.phase === 'unconfirmed' ? oldSubmission.media : undefined;
  const mediaWarning = uncertainMedia && (
    (uncertainMedia.warning ?? '附件发送结果待确认。')
    + (uncertainMedia.lost ? '原进度已无法续接，请核对旧端记录后清空草稿。'
      : uncertainMedia.finished ? '请核对旧端记录后清空草稿。' : '再次点击发送可续接同一次操作。')
  );

  const saveInMemory = (value: string, source: Channel | null | undefined) => {
    if (!memoryKey) return;
    const key = draftKey(memoryKey, source);
    if (value) interopDrafts.set(key, value);
    else interopDrafts.delete(key);
  };

  useEffect(() => {
    if (!memoryKey || oldSubmission?.phase !== 'queued' || editing) return;
    const sentFiles = oldSubmission.media?.files;
    if (sentFiles) {
      const sent = new Set(sentFiles.map((item) => item.id));
      for (const item of attachmentsRef.current) {
        if (sent.has(item.id) && item.preview) URL.revokeObjectURL(item.preview);
      }
      setAttachments((current) => current.filter((item) => !sent.has(item.id)));
    }
    if (latestText.current === oldSubmission.text) {
      latestText.current = '';
      replyKey.current = undefined;
      setText('');
      if (!sentFiles || attachmentsRef.current.every((item) => sentFiles.some(({ id }) => id === item.id))) {
        setPinned(undefined);
      }
    }
    settleOldDraftSend(memoryKey, oldSubmission.id);
  }, [memoryKey, oldSubmission, editing]);

  const startRoute = (): Channel | null => {
    if (!interop || !memoryKey) return null;
    checkingSlotDraft.current = interop.checking;
    if (!interop.resolveRoute) return 'old';
    if (oldPhase === 'ready') interopRoutes.set(memoryKey, interop.resolveRoute());
    return null;
  };

  const resolveRoute = interop?.resolveRoute;
  useEffect(() => {
    if (pinned !== null || !memoryKey) return;
    let route = interopRoutes.get(memoryKey);
    if (!route && resolveRoute && oldPhase === 'ready') {
      route = resolveRoute();
      interopRoutes.set(memoryKey, route);
    }
    if (!route) return;
    let live = true;
    void route.then(({ channel: source }) => {
      if (!source || interopRoutes.get(memoryKey) !== route) return;
      const textKey = draftKey(memoryKey, null);
      const value = interopDrafts.get(textKey);
      if (value !== undefined) {
        interopDrafts.delete(textKey);
        interopDrafts.set(draftKey(memoryKey, source), value);
      }
      interopChannels.set(memoryKey, source);
      if (!live) return;
      setPinned(source);
      draftSyncAllowed.current = source === 'new';
      if (source === 'new') idleTimer.current = window.setTimeout(() => persistRef.current(), DRAFT_IDLE_MS);
    }, () => {
      if (live) setError('暂时无法确认消息去向，草稿已保留。');
    });
    return () => { live = false; };
  }, [pinned, memoryKey, oldPhase, resolveRoute]);

  const insertReply = (source: Channel, snippet: string, messageKey: string) => {
    if (busy || editing) return;
    const current = latestText.current;
    const from = input.current?.selectionStart ?? current.length;
    const next = current.slice(0, from) + snippet + current.slice(from);
    if (memoryKey) {
      interopRoutes.delete(memoryKey);
      interopChannels.set(memoryKey, source);
    }
    saveInMemory('', pinned);
    checkingSlotDraft.current = false;
    rememberReply(source === 'old' ? messageKey : undefined);
    draftSyncAllowed.current = source === 'new';
    setDraftStatus(null);
    setError(null);
    setPinned(source);
    setText(next);
    latestText.current = next;
    saveInMemory(next, source);
    window.clearTimeout(idleTimer.current);
    if (source === 'new') idleTimer.current = window.setTimeout(() => persistRef.current(), DRAFT_IDLE_MS);
    requestAnimationFrame(() => {
      input.current?.focus();
      input.current?.setSelectionRange(from + snippet.length, from + snippet.length);
    });
  };

  const conversation = conversationKey ? state.conversations[conversationKey] : undefined;
  const members = useMemo(() => {
    if (!conversation) return [];
    const ids = conversation.kind === 'stream'
      ? state.subscriptions[conversation.streamId]?.subscribers ?? Object.keys(state.users).map(Number)
      : conversation.userIds;
    return ids.filter((id) => id !== state.selfId && state.users[id]?.is_active !== false);
  }, [conversation, state.subscriptions, state.users, state.selfId]);
  const candidates = mention
    ? members.filter((id) => userName(state, id).toLowerCase().includes(mention.query.toLowerCase())).slice(0, 8)
    : [];

  /* ---------- 草稿 ---------- */
  /** 草稿该存的文字：编辑模式下输入框里是编辑缓冲，草稿仍是进入编辑前的文字。 */
  const draftText = () => (beforeEdit.current ?? latestText.current);

  const refreshStatus = () => {
    const current = slot.current;
    if (!draftSyncAllowed.current || !current) return;
    if (draftBusy(current)) setDraftStatus('saving');
    else if (current.failed) setDraftStatus('unsaved');
    else if (draftText() === current.saved) setDraftStatus(current.id === null ? null : 'saved');
    else setDraftStatus('unsaved');
  };
  const refreshRef = useRef(refreshStatus);
  refreshRef.current = refreshStatus;

  /** 让草稿位的状态变化与删除失败提示回到当前这个输入框。 */
  const attach = (target: DraftSlot) => {
    target.onChange = () => {
      if (slot.current === target) refreshRef.current();
    };
    target.onError = (message) => {
      if (slot.current === target) setError(message);
    };
  };

  const persistDraft = () => {
    window.clearTimeout(idleTimer.current);
    const current = slot.current;
    if (!draftSyncAllowed.current || !current) return;
    const content = draftText();
    if (content === current.saved && current.topic === current.savedTopic && current.pending === null) return;
    requestDraftSave(current, content);
  };
  const persistRef = useRef(persistDraft);
  persistRef.current = persistDraft;

  useEffect(() => {
    if (localDraft || !conversationKey || !checkingSlotDraft.current) return;
    checkingSlotDraft.current = false;
    const value = beforeEdit.current ?? latestText.current;
    if (value) unsent.set(conversationKey, value);
    interopDrafts.delete(draftKey(conversationKey, null));
    interopChannels.delete(conversationKey);
    interopRoutes.delete(conversationKey);
    setPinned(undefined);
    if (value) idleTimer.current = window.setTimeout(() => persistRef.current(), DRAFT_IDLE_MS);
  }, [conversationKey, localDraft]);

  /** 改发送话题：记到当前草稿位，有正文时停顿后随草稿保存。`byUser` 为本人修改，之后不再自动跟随。 */
  const changeTopic = (value: string, byUser: boolean) => {
    if (byUser) topicTouched.current = true;
    setTopicState(value);
    const current = slot.current;
    if (!current) return;
    current.topic = value;
    if (draftText() || current.id !== null) {
      window.clearTimeout(idleTimer.current);
      idleTimer.current = window.setTimeout(() => persistRef.current(), DRAFT_IDLE_MS);
    }
  };
  const filterTopic = topicSetting?.filter ?? null;
  const latestTopic = topicSetting?.latest ?? '';
  // 按话题看时发到这个话题；否则本人没改过就跟随最近一条消息的话题。
  useEffect(() => {
    if (filterTopic !== null) changeTopic(filterTopic, false);
    else if (!topicTouched.current && latestTopic) changeTopic(latestTopic, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filterTopic, latestTopic]);

  useEffect(() => {
    input.current?.focus();
    const current = slot.current;
    if (current) attach(current);
    refreshRef.current();
    // 每次 setup 新建 controller：开发期 StrictMode 会先 cleanup 再 setup 一次。
    const controller = new AbortController();
    abort.current = controller;
    return () => {
      // 切换会话（本组件按会话 key 重新挂载）时保存草稿，并中止未完成的上传。
      persistRef.current();
      controller.abort();
      if (current) {
        current.onChange = null;
        current.onError = null;
      }
    };
  }, []);

  // 服务端草稿变化（另一端修改或删除当前草稿，见 drafts 事件）：本地没改动时采纳新内容；当前草稿被删时
  // 解除旧 id，没发出的文字作为新草稿待存，不再显示「已保存」、也不再改已删除的草稿。
  useEffect(() => {
    const current = slot.current;
    if (!syncDraft || !current || !conversationKey) return;
    if (current.id === null || draftBusy(current) || editing) return;
    const server = state.drafts[current.id];
    if (!server) {
      current.id = null;
      current.saved = '';
      refreshRef.current();
      return;
    }
    if (server.content === current.saved && server.topic === current.savedTopic) return;
    const clean = latestText.current === current.saved && current.topic === current.savedTopic;
    current.saved = server.content;
    current.savedTopic = server.topic;
    if (clean) {
      current.topic = server.topic;
      setTopicState(server.topic);
      setText(server.content);
      latestText.current = server.content;
      if (memoryKey) interopDrafts.set(draftKey(memoryKey, 'new'), server.content);
      if (!localDraft && server.content) unsent.set(conversationKey, server.content);
      else unsent.delete(conversationKey);
    }
    refreshRef.current();
  }, [state.drafts, editing, conversationKey, localDraft, memoryKey, syncDraft]);

  // 预览图的对象 URL 在移除、发出或离开会话时释放。
  const attachmentsRef = useRef(attachments);
  attachmentsRef.current = attachments;
  useEffect(() => () => {
    for (const item of attachmentsRef.current) if (item.preview) URL.revokeObjectURL(item.preview);
  }, []);
  const releaseAll = () => {
    for (const item of attachmentsRef.current) if (item.preview) URL.revokeObjectURL(item.preview);
    setAttachments([]);
  };

  useEffect(() => {
    if (draftEpoch.current === oldEpoch) return;
    draftEpoch.current = oldEpoch;
    if (oldSubmission?.media?.lost) return;
    if (pinned !== 'old' && pinned !== null) return;
    const restored = slot.current?.saved ?? '';
    setPinned(restored ? 'new' : undefined);
    setText(restored);
    latestText.current = restored;
    rememberReply(undefined);
    releaseAll();
    setError(null);
    // 旧连接换代时只丢弃旧来源的草稿。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [oldEpoch]);

  useEffect(() => {
    const media = oldSubmission?.media;
    if (!oldSubmission || !media?.lost || !memoryKey || latestText.current || attachmentsRef.current.length) return;
    latestText.current = oldSubmission.text;
    setText(oldSubmission.text);
    setPinned('old');
    interopChannels.set(memoryKey, 'old');
    saveInMemory(oldSubmission.text, 'old');
    setAttachments(media.files.map((item) => ({ ...item, preview: null, progress: 0 })));
    // Restore the saved action once after the same binding is confirmed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [oldSubmission?.media?.lost, oldSubmission?.id, memoryKey]);

  const update = (value: string, caret?: number) => {
    const starting = latestText.current === '' && attachments.length === 0;
    setText(value);
    latestText.current = value;
    const query = mentionQuery(value, caret ?? value.length);
    setMention(query && members.length > 0 ? { ...query, index: 0 } : null);
    // 编辑模式下文字只是编辑缓冲，不写进未发送缓存和草稿。
    if (editing) return;
    if (interop) {
      const source = starting && value ? startRoute() : pinned;
      if (!value && attachments.length === 0) {
        rememberReply(undefined);
        if (memoryKey) {
          interopRoutes.delete(memoryKey);
          if (oldSubmission?.phase === 'unconfirmed') settleOldDraftSend(memoryKey, oldSubmission.id);
        }
      }
      draftSyncAllowed.current = source === 'new';
      if (source !== undefined && memoryKey) {
        if (pinned == null && source !== null) interopDrafts.delete(draftKey(memoryKey, null));
        interopChannels.set(memoryKey, source);
      }
      setPinned(source);
      saveInMemory(value, source);
      if (!draftSyncAllowed.current) return;
    }
    if (!interop && conversationKey) {
      if (value) unsent.set(conversationKey, value);
      else unsent.delete(conversationKey);
    }
    refreshStatus();
    window.clearTimeout(idleTimer.current);
    idleTimer.current = window.setTimeout(() => persistRef.current(), DRAFT_IDLE_MS);
  };

  /** 在光标处插入文字；`select` 为插入后要选中的片段（格式占位文字）。 */
  const insertAtCaret = (snippet: string, select?: { from: number; to: number }) => {
    const element = input.current;
    const from = element?.selectionStart ?? text.length;
    const to = element?.selectionEnd ?? text.length;
    const value = text.slice(0, from) + snippet + text.slice(to);
    update(value, from + snippet.length);
    requestAnimationFrame(() => {
      if (!element) return;
      element.focus();
      if (select) element.setSelectionRange(from + select.from, from + select.to);
      else element.setSelectionRange(from + snippet.length, from + snippet.length);
    });
  };

  // 右键菜单「回复」「引用」。
  useEffect(() => {
    const bridge = useComposerBridge.getState();
    if (!insert || bridge.insert?.nonce !== insert.nonce) return;
    const target = insert.source === 'old' ? oldKey : conversationKey;
    if (insert.key !== target || insert.session !== state.session
      || (insert.source === 'old' && insert.oldEpoch !== useEMobile.getState().clearEpoch)) return;
    bridge.consumeInsert(insert.nonce);
    if (interop && insert.reply) insertReply(insert.source, insert.text, insert.reply);
    else insertAtCaret(insert.text);
    // 只响应新的插入请求。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [insert?.nonce]);

  // 「编辑」或 ↑：输入框切到编辑模式，Esc 取消后恢复原来的文字。
  useEffect(() => {
    if (!editing) return;
    beforeEdit.current = latestText.current;
    setText(editing.raw);
    latestText.current = editing.raw;
    releaseAll();
    requestAnimationFrame(() => input.current?.focus());
  }, [editing]);

  /** 退出编辑模式（保存成功或取消），恢复进入编辑前的输入。 */
  const leaveEditing = () => {
    const restore = beforeEdit.current ?? '';
    beforeEdit.current = null;
    useComposerBridge.getState().stopEditing();
    setText(restore);
    latestText.current = restore;
  };
  const cancelEditing = leaveEditing;

  const chooseMention = (userId: number) => {
    if (!mention) return;
    const caret = input.current?.selectionStart ?? text.length;
    const snippet = `@**${userName(state, userId)}|${userId}** `;
    const value = text.slice(0, mention.start) + snippet + text.slice(caret);
    update(value, mention.start + snippet.length);
    setMention(null);
    requestAnimationFrame(() => input.current?.setSelectionRange(mention.start + snippet.length, mention.start + snippet.length));
  };

  /* ---------- 附件 ---------- */
  const addFiles = (files: FileList | File[]) => {
    const limit = state.maxUploadMib * 1024 * 1024;
    const accepted: Attachment[] = [];
    for (const file of Array.from(files)) {
      if (file.size > limit) {
        setError(`「${file.name}」超过 ${state.maxUploadMib} MB，不能发送。`);
        continue;
      }
      accepted.push({
        id: nextAttachment++, file, progress: 0,
        preview: file.type.startsWith('image/') ? URL.createObjectURL(file) : null,
      });
    }
    if (accepted.length > 0) {
      if (interop && latestText.current === '' && attachments.length === 0 && memoryKey) {
        const source = startRoute();
        interopChannels.set(memoryKey, source);
        setPinned(source);
      }
      setAttachments((current) => [...current, ...accepted]);
    }
  };

  const removeAttachment = (id: number) => {
    const removed = attachmentsRef.current.find((item) => item.id === id);
    if (removed?.preview) URL.revokeObjectURL(removed.preview);
    setAttachments((current) => current.filter((item) => item.id !== id));
    if (memoryKey && oldSubmission?.media && oldSubmission.phase === 'unconfirmed'
      && attachmentsRef.current.length === 1 && !latestText.current) {
      settleOldDraftSend(memoryKey, oldSubmission.id);
    }
  };

  const onPaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    if (editing || event.clipboardData.files.length === 0) return;
    event.preventDefault();
    addFiles(event.clipboardData.files);
  };

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    setDropping(false);
    if (editing || event.dataTransfer.files.length === 0) return;
    event.preventDefault();
    addFiles(event.dataTransfer.files);
  };

  /* ---------- 发送与编辑 ---------- */
  const finishOldSend = (key: string, messageId: string, sentText: string) => {
    const submitted = useEMobile.getState().draftSends[key];
    if (submitted?.id !== messageId) return;
    interopReplies.delete(key);
    const storedText = interopDrafts.get(draftKey(key, 'old')) ?? interopDrafts.get(draftKey(key, null)) ?? '';
    if (storedText === sentText) {
      saveInMemory('', 'old');
      saveInMemory('', null);
      const remaining = submitted.media && attachmentsRef.current.some((item) =>
        !submitted.media?.files.some(({ id }) => id === item.id));
      if (!remaining) {
        interopChannels.delete(key);
        interopRoutes.delete(key);
      }
    }
    settleOldDraftSend(key, messageId, 'queued');
  };

  const submitOldMedia = async (key: string, id: string, sentText: string) => {
    const signal = abort.current?.signal ?? AbortSignal.abort();
    try {
      await sendOldMedia(key, id, signal);
    } catch (failure) {
      const media = useEMobile.getState().draftSends[key]?.media;
      if (media?.actionId) {
        const code = failure instanceof ApiError ? failure.code : null;
        const lost = media.lost || code === 'EMOBILE_MEDIA_PROGRESS_LOST';
        const queued = Number(media.textQueued ?? false) + (media.nextFile ?? 0) - (media.unconfirmedFiles ?? 0);
        const progress = queued ? `${queued} 项已在旧端连接排队。` : '';
        const unconfirmed = Number(media.textUnconfirmed ?? false) + (media.unconfirmedFiles ?? 0);
        const prior = unconfirmed ? `${unconfirmed} 项结果待确认，续接时已跳过。` : '';
        const stage = code === 'EMOBILE_MEDIA_UPLOADED_NOT_SENT' ? '本件已上传，本次提交前复核未通过。'
          : code === 'EMOBILE_MEDIA_UPLOADED_UNCONFIRMED' ? '本件已上传，消息结果待确认。'
            : '附件发送结果待确认。';
        settleOldDraftSend(key, id, 'unconfirmed', { lost, warning: progress + prior + (media.finished ? '' : stage) });
        return;
      }
      if (media && signal.aborted) {
        settleOldDraftSend(key, id, 'unconfirmed', { warning: '发送准备已中断，附件仍在草稿。' });
        return;
      }
      settleOldDraftSend(key, id);
      throw failure;
    }
    finishOldSend(key, id, sentText);
  };

  const submit = async () => {
    const content = text.trim();
    if (busy || unavailable || (!content && attachments.length === 0)) return;
    const pendingOld = memoryKey ? useEMobile.getState().draftSends[memoryKey] : undefined;
    if (!editing && pendingOld && !pendingOld.media) {
      if (pendingOld.phase === 'unconfirmed') {
        setError('发送结果待确认。请先核对旧端记录，清空草稿后可开始新消息。');
      }
      return;
    }
    if (!editing && topicSetting && !topic.trim()) {
      setError('请先在上方选择或填写发送到的话题。');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      if (editing) {
        await editMessage(editing.messageId, content);
        leaveEditing();
        return;
      }
      // 只处理点发送这一刻的附件和文字；发送期间新加的附件、新输入的文字都保留。
      const sending = attachments;
      const sentText = text;
      const body = content;
      if (pendingOld?.media && memoryKey) {
        if (pendingOld.phase !== 'unconfirmed') return;
        if (pendingOld.media.lost) {
          setError('原发送进度已无法续接。请核对旧端记录后清空草稿。');
          return;
        }
        if (pendingOld.media.finished) return;
        if (pendingOld.text !== sentText || pendingOld.media.files.length !== sending.length
          || pendingOld.media.files.some((item, index) => item.id !== sending[index]?.id)) {
          setError('上次附件发送待确认。请恢复原草稿以继续，或核对旧端记录后清空草稿。');
          return;
        }
        settleOldDraftSend(memoryKey, pendingOld.id, 'sending');
        await submitOldMedia(memoryKey, pendingOld.id, sentText);
        return;
      }
      const route = memoryKey ? await interopRoutes.get(memoryKey) : undefined;
      if (abort.current?.signal.aborted || draftEpoch.current !== oldEpoch) return;
      const source = channel ?? route?.channel;
      if (interop && !source) {
        setError(oldPhase === 'captcha' ? '旧端需要完成验证码，草稿已保留。' : '暂时无法确认消息去向，草稿已保留。');
        return;
      }
      if (source === 'old') {
        const target = route?.target ?? interop?.target;
        const { status, draftSends } = useEMobile.getState();
        if (!target || !memoryKey || status.phase !== 'ready' || !status.connection || !status.generation
          || draftEpoch.current !== oldEpoch
          || useEMobile.getState().clearEpoch !== oldEpoch) {
          setError(oldPhase === 'captcha' ? '旧端要求本人完成验证码，草稿已保留。' : '暂时无法确认旧端收件人或连接，草稿已保留。');
          return;
        }
        const messageId = randomUuid().replace(/-/g, '');
        if (draftSends[memoryKey]) return;
        if (sending.length) {
          useEMobile.setState({ draftSends: {
            ...draftSends, [memoryKey]: {
              id: messageId, phase: 'sending', text: sentText,
              media: {
                target, replyKey: replyKey.current, connection: status.connection, generation: status.generation,
                files: sending.map(({ id, file }) => ({ id, file })),
              },
            },
          } });
          await submitOldMedia(memoryKey, messageId, sentText);
          return;
        }
        useEMobile.setState({ draftSends: {
          ...draftSends, [memoryKey]: { id: messageId, phase: 'sending', text: sentText },
        } });
        try {
          await sendOld(target, body, messageId, replyKey.current);
        } catch (failure) {
          settleOldDraftSend(memoryKey, messageId,
            failure instanceof ApiError && failure.code === 'EMOBILE_SEND_UNCONFIRMED' ? 'unconfirmed' : undefined);
          throw failure;
        }
        finishOldSend(memoryKey, messageId, sentText);
        return;
      }
      if (!conversationKey) return;
      const signal = abort.current?.signal ?? AbortSignal.abort();
      const links: string[] = [];
      for (const item of sending) {
        const result = await uploadAttachment(item.file, (ratio) => {
          setAttachments((current) => current.map((entry) => (entry.id === item.id ? { ...entry, progress: ratio } : entry)));
        }, signal);
        links.push(`[${result.filename}](${result.url})`);
      }
      await sendMessage(conversationKey, [body, ...links].filter(Boolean).join('\n'), topicSetting ? topic.trim() : '');
      const sent = new Set(sending.map((item) => item.id));
      for (const item of sending) if (item.preview) URL.revokeObjectURL(item.preview);
      setAttachments((current) => current.filter((item) => !sent.has(item.id)));
      if (latestText.current === sentText) {
        window.clearTimeout(idleTimer.current);
        setText('');
        latestText.current = '';
        if (interop) {
          setPinned(undefined);
          if (memoryKey) {
            interopChannels.delete(memoryKey);
            interopRoutes.delete(memoryKey);
          }
          saveInMemory('', 'new');
          saveInMemory('', null);
          draftSyncAllowed.current = false;
        }
        unsent.delete(conversationKey);
        // 草稿里存的就是刚发出的内容（或首次保存还在途），排在已有保存之后删掉；失败时明确提示，不重发消息。
        const target = slot.current;
        if (target && (target.id !== null || draftBusy(target))) {
          requestDraftSave(target, '', '消息已发出，但草稿没有删掉；离开输入框时会再删一次。');
        }
        refreshStatus();
      }
    } catch (failure) {
      if (!(failure instanceof DOMException && failure.name === 'AbortError')) {
        setError(failureText(failure, editing ? '编辑' : '发送'));
      }
    } finally {
      setBusy(false);
    }
  };

  const editLastOwn = () => {
    if (!conversationKey) return;
    const messages = state.windows[conversationKey]?.messages ?? [];
    const last = [...messages].reverse().find((message) => message.sender_id === state.selfId);
    if (!last) return;
    readRawContent(last.id).then(
      (raw) => useComposerBridge.getState().startEditing(conversationKey, state.session, last.id, raw),
      () => setError('读取原文失败，暂时不能编辑。'),
    );
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    const composing = event.nativeEvent.isComposing || event.keyCode === 229;
    if (mention && candidates.length > 0 && !composing) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        const step = event.key === 'ArrowDown' ? 1 : -1;
        setMention({ ...mention, index: (mention.index + step + candidates.length) % candidates.length });
        return;
      }
      if (event.key === 'Enter' || event.key === 'Tab') {
        event.preventDefault();
        chooseMention(candidates[mention.index]!);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        setMention(null);
        return;
      }
    }
    if (event.key === 'Escape' && editing) {
      event.preventDefault();
      cancelEditing();
      return;
    }
    if (event.key === 'ArrowUp' && conversationKey && !composing && text === '' && attachments.length === 0 && !editing) {
      event.preventDefault();
      editLastOwn();
      return;
    }
    if (event.key !== 'Enter' || composing) return;
    const wantsSend = enterSends ? !event.shiftKey && !event.ctrlKey : event.ctrlKey || event.metaKey;
    if (!wantsSend) return;
    event.preventDefault();
    void submit();
  };

  /* ---------- 高度拖动 ---------- */
  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    start.current = { y: event.clientY, height };
    setDragging(true);
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (start.current) setHeight(clampComposerHeight(start.current.height + start.current.y - event.clientY));
  };
  const finish = () => {
    if (!start.current) return;
    start.current = null;
    setDragging(false);
    writeImPrefs({ composerHeight: height });
  };
  const onGripKey = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = event.key === 'ArrowUp' ? 16 : event.key === 'ArrowDown' ? -16 : 0;
    if (step === 0) return;
    event.preventDefault();
    setHeight(writeImPrefs({ composerHeight: height + step }).composerHeight);
  };

  const emojiPanel = (
    <div aria-label="选择表情" className={styles.emojiGrid} role="group">
      {COMMON_EMOJI.map((emoji) => (
        <button aria-label={emoji.name} key={emoji.code} onClick={() => insertAtCaret(emojiChar(emoji.code))} type="button">
          {emojiChar(emoji.code)}
        </button>
      ))}
      {state.realmEmoji.map((emoji) => (
        <button aria-label={emoji.name} key={emoji.id} onClick={() => insertAtCaret(`:${emoji.name}: `)} type="button">
          :{emoji.name}:
        </button>
      ))}
    </div>
  );

  const otherDrafts = interop && channel !== 'new' ? []
    : drafts.filter((draft) => !syncDraft || draft.id !== slot.current?.id);

  const topicBar = topicSetting ? (
    <div className={styles.topicBar}>
      <span>发送到话题</span>
      <AutoComplete
        aria-label="发送到话题"
        className={styles.topicInput}
        onChange={(value: string) => changeTopic(value, true)}
        options={topicSetting.names.map((name) => ({ value: name }))}
        placeholder="选择已有话题或输入新话题"
        size="small"
        value={topic}
        variant="filled"
      />
      {topicSetting.note ? <span className={styles.topicNote}>{topicSetting.note}</span> : null}
    </div>
  ) : null;

  return (
    <div
      className={styles.composer}
      data-dropping={dropping ? 'true' : 'false'}
      data-testid="im-composer"
      onDragLeave={() => setDropping(false)}
      onDragOver={(event) => {
        if (editing || !event.dataTransfer.types.includes('Files')) return;
        event.preventDefault();
        setDropping(true);
      }}
      onDrop={onDrop}
    >
      {topicBar}
      <div
        aria-label="调整输入框高度"
        aria-orientation="horizontal"
        aria-valuemax={COMPOSER_HEIGHT.max}
        aria-valuemin={COMPOSER_HEIGHT.min}
        aria-valuenow={height}
        className={styles.hgrip}
        data-dragging={dragging ? 'true' : 'false'}
        onKeyDown={onGripKey}
        onLostPointerCapture={finish}
        onPointerCancel={finish}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={finish}
        role="separator"
        tabIndex={0}
      />
      {editing ? (
        <div className={styles.editing} role="status">
          <Icon name="pencil" size={14} />正在编辑消息
          <button onClick={cancelEditing} type="button">取消（Esc）</button>
        </div>
      ) : null}
      <div className={styles.tools}>
        <Popover content={emojiPanel} placement="topLeft" trigger="click">
          <button aria-label="表情" className={styles.tool} title="表情" type="button"><Icon name="smile" size={19} /></button>
        </Popover>
        <button aria-label="提及成员" className={styles.tool} onClick={() => insertAtCaret('@')} title="提及成员" type="button">
          <Icon name="atsign" size={19} />
        </button>
        <button aria-label="图片" className={styles.tool} disabled={Boolean(editing)} onClick={() => imagePicker.current?.click()} title="图片" type="button">
          <Icon name="image" size={19} />
        </button>
        <button aria-label="文件" className={styles.tool} disabled={Boolean(editing)} onClick={() => filePicker.current?.click()} title="文件" type="button">
          <Icon name="folder" size={19} />
        </button>
        <Dropdown
          menu={{
            items: FORMATS.map((format) => ({ key: format.key, label: format.label })),
            onClick: ({ key }) => {
              const format = FORMATS.find((item) => item.key === key)!;
              insertAtCaret(`${format.before}${format.placeholder}${format.after}`, {
                from: format.before.length, to: format.before.length + format.placeholder.length,
              });
            },
          }}
          placement="topLeft"
          trigger={['click']}
        >
          <button aria-label="格式" className={styles.tool} title="格式" type="button"><Icon name="type" size={19} /></button>
        </Dropdown>
        {otherDrafts.length > 0 ? (
          <Dropdown
            menu={{
              items: otherDrafts.map((draft) => ({ key: String(draft.id), label: draft.content.slice(0, 24) || '（空草稿）' })),
              onClick: ({ key }) => {
                const draft = otherDrafts.find((item) => String(item.id) === key);
                if (!draft || !conversationKey || !slot.current) return;
                // 先把当前草稿的改动排进它自己的保存，再换到另一份；旧保存完成后只改旧草稿位。
                persistRef.current();
                const previous = slot.current;
                previous.onChange = null;
                previous.onError = null;
                slot.current = switchDraftSlot(conversationKey, draft);
                attach(slot.current);
                if (draft.topic) {
                  topicTouched.current = true;
                  setTopicState(draft.topic);
                }
                setText(draft.content);
                latestText.current = draft.content;
                if (interop) {
                  setPinned('new');
                  rememberReply(undefined);
                  if (memoryKey) {
                    interopRoutes.delete(memoryKey);
                    interopChannels.set(memoryKey, 'new');
                  }
                  draftSyncAllowed.current = true;
                  saveInMemory(draft.content, 'new');
                } else unsent.set(conversationKey, draft.content);
                setDraftStatus('saved');
              },
            }}
            trigger={['click']}
          >
            <button className={styles.draftPick} type="button">草稿 {otherDrafts.length}<Icon name="chevron" size={14} /></button>
          </Dropdown>
        ) : null}
        <button
          aria-label="聊天记录"
          className={`${styles.tool} ${styles.toolEnd}`}
          onClick={() => window.dispatchEvent(new CustomEvent('eternalai:im-search'))}
          title="聊天记录（Ctrl+F）"
          type="button"
        >
          <Icon name="history" size={19} />
        </button>
        <input accept="image/*" hidden multiple onChange={(event) => { if (event.target.files) addFiles(event.target.files); event.target.value = ''; }} ref={imagePicker} type="file" />
        <input hidden multiple onChange={(event) => { if (event.target.files) addFiles(event.target.files); event.target.value = ''; }} ref={filePicker} type="file" />
      </div>
      {attachments.length > 0 ? (
        <ul aria-label="待发送的附件" className={styles.tray}>
          {attachments.map((item) => (
            <li className={styles.trayItem} key={item.id}>
              {item.preview ? <img alt="" src={item.preview} /> : <span className={styles.trayFile}><Icon name="file" size={18} /></span>}
              <span className={styles.trayName} title={item.file.name}>{item.file.name}</span>
              {busy ? <span className={styles.trayProgress}>{oldSubmission?.media ? '发送中' : `${Math.round(item.progress * 100)}%`}</span> : (
                <button aria-label={`移除 ${item.file.name}`} onClick={() => removeAttachment(item.id)} type="button">
                  <Icon name="close" size={14} />
                </button>
              )}
            </li>
          ))}
        </ul>
      ) : null}
      <div className={styles.inputWrap}>
        {mention && candidates.length > 0 ? (
          <ul aria-label="选择要提及的人" className={styles.mentions} role="listbox">
            {candidates.map((id, index) => (
              <li
                aria-selected={index === mention.index}
                key={id}
                onMouseDown={(event) => { event.preventDefault(); chooseMention(id); }}
                role="option"
              >
                {userName(state, id)}
              </li>
            ))}
          </ul>
        ) : null}
        <textarea
          aria-label={editing ? '编辑消息' : '输入消息'}
          className={styles.input}
          onBlur={() => persistRef.current()}
          onChange={(event) => update(event.target.value, event.target.selectionStart)}
          onKeyDown={onKeyDown}
          onPaste={onPaste}
          placeholder={placeholder}
          ref={input}
          style={{ height }}
          value={text}
        />
      </div>
      <div className={styles.foot}>
        {error || mediaWarning ? <span className={styles.error} role="alert">{error || mediaWarning}</span> : null}
        {!error && !mediaWarning && draftStatus ? <span className={styles.draftStatus}>草稿{DRAFT_LABEL[draftStatus]}</span> : null}
        <span className={styles.hint}>{enterSends ? 'Enter 发送 · Shift + Enter 换行' : 'Ctrl + Enter 发送 · Enter 换行'}</span>
        <button className={styles.send} disabled={busy || (!editing && oldSubmission?.phase === 'sending') || unavailable || (text.trim() === '' && attachments.length === 0)} onClick={() => void submit()} type="button">
          {busy ? (editing ? '保存中' : '发送中') : editing ? '保存' : '发送'}
        </button>
      </div>
    </div>
  );
}
