import { ApiError } from '../../../api/mutator';
import { selectApiV1ImContextSourcesPost } from '../../../generated/im-context/im-context';
import type { EMobileSourceRequest, SourceRequest } from '../../../generated/im-context/im-context.schemas';
import { isViewOnlyConversation, useAIDockStore, VIEW_ONLY_NOTICE } from '../../../stores/aiDockStore';
import { useAuthStore } from '../../../stores/authStore';
import { targetKey, useEMobile } from '../emobile/store';
import type { OldMessage } from '../emobile/store';
import { imBridgeBlocked, imLogoutInProgress } from '../hostBridge';
import { useImStore } from './imStore';
import { isOldMessageKey, oldMessageKeyFromLink } from './links';
import type { ConversationKey } from './narrow';
import type { ZulipMessage } from './types';

/**
 * 「交给我的 AI」（FE_PLAN §11、V1 多条来源 `P2-IM-V1-MULTISOURCE-001`）：把同一会话里所选的 1–50 条消息
 * 作为一组来源交给本人 AI 助手。旧端一次选一条可回读的文本。两端只提交引用，正文由后端以本人权限读回。
 * 迟到结果按身份、Dock 会话、选择序号和旧端连接代次丢弃。
 */

let sequence = 0;

/** 后端 V1 的会话引用：频道按 stream_id + 话题，私聊按除本人外的成员（自聊为本人）。 */
function conversationRef(messages: ZulipMessage[], selfId: number): string | null {
  const first = messages[0];
  if (!first) return null;
  if (first.type === 'stream') {
    const sameTopic = messages.every((message) => message.type === 'stream'
      && message.stream_id === first.stream_id && message.subject === first.subject);
    return sameTopic ? JSON.stringify({ type: 'stream', stream_id: first.stream_id, topic: first.subject }) : null;
  }
  const others = [...new Set(first.display_recipient.map((user) => user.id).filter((id) => id !== selfId))]
    .sort((a, b) => a - b);
  return JSON.stringify({ type: 'private', to_user_ids: others.length > 0 ? others : [selfId] });
}

function failureText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === 'im_source_not_found' || error.code === 'im_source_changed') {
      return '所选消息里有已撤回或无权查看的内容，请重新选择。';
    }
    if (error.code === 'im_mapping_required' || error.code === 'im_identity_mismatch') {
      return '消息账号与绑定的身份对不上，请联系管理员核对。';
    }
  }
  return '交给 AI 没有成功，请稍后重试。';
}

/** `ok`：已交给 AI；`stale`：被更新的一次发起或身份变化作废；其余为给使用者看的原因。 */
export type SendToAiResult = { kind: 'ok' } | { kind: 'stale' } | { kind: 'failed'; text: string };

export function canUseOldMessageAsSource(item: OldMessage): item is OldMessage & { sourceKey: string } {
  return typeof item.sourceKey === 'string' && isOldMessageKey(item.sourceKey) && isOldMessageKey(item.key)
    && !item.pending && !item.attachment && item.kind !== 'private' && Boolean(item.text);
}

type Selection = [key: ConversationKey, messageIds: number[]] | [old: OldMessage];
type PreparedSource = {
  request: Omit<SourceRequest, 'session_id'> | Omit<EMobileSourceRequest, 'session_id'>;
  clearEpoch?: number;
} | { error: string };

function prepareSource(selection: Selection): PreparedSource {
  const missing = '所选消息已不在当前窗口，请重新选择。';
  if (selection.length === 1) {
    const [selected] = selection;
    const { status, histories, clearEpoch } = useEMobile.getState();
    if (status.phase !== 'ready' || !status.generation || imBridgeBlocked() || imLogoutInProgress()) {
      return { error: '旧端消息还没有准备好，请稍后再试。' };
    }
    const item = histories[targetKey(selected)]?.messages.find((message) =>
      message.key === selected.key && message.sourceKey === selected.sourceKey);
    if (!item || !canUseOldMessageAsSource(item)) return { error: missing };
    return { request: { provider: 'emobile', message_key: item.sourceKey, generation: status.generation }, clearEpoch };
  }
  const [key, messageIds] = selection;
  const state = useImStore.getState();
  const identity = state.identity;
  if (!identity) return { error: '消息还没有准备好，请稍后再试。' };
  const loaded = new Map((state.windows[key]?.messages ?? []).map((message) => [message.id, message]));
  const messages = messageIds.map((id) => loaded.get(id)).filter((message): message is ZulipMessage => message !== undefined);
  if (messages.length !== messageIds.length) return { error: missing };
  const ref = conversationRef(messages, state.selfId);
  if (!ref) return { error: '旧群里请只选同一话题的消息交给 AI。' };
  return { request: {
    provider: identity.provider, im_instance_id: identity.im_instance_id,
    realm_id: identity.realm_id, im_user_id: identity.im_user_id,
    conversation_ref: ref, message_ids: messageIds.map(String),
  } };
}

export async function sendToAi(...selection: Selection): Promise<SendToAiResult> {
  const current = ++sequence;
  if (isViewOnlyConversation(useAIDockStore.getState())) return { kind: 'failed', text: VIEW_ONLY_NOTICE };
  useAIDockStore.getState().setIMSource(null);
  const prepared = prepareSource(selection);
  if ('error' in prepared) return { kind: 'failed', text: prepared.error };
  const old = 'message_key' in prepared.request ? prepared.request : null;
  const generation = useAuthStore.getState().generation;
  const sessionId = useAIDockStore.getState().ensureSession();
  const conversationGeneration = useAIDockStore.getState().conversationGeneration;
  const isCurrent = () => {
    const dock = useAIDockStore.getState();
    const legacy = useEMobile.getState();
    return current === sequence && useAuthStore.getState().generation === generation
      && dock.sessionId === sessionId && dock.conversationGeneration === conversationGeneration
      && (!old || (!imBridgeBlocked() && !imLogoutInProgress()
        && legacy.clearEpoch === prepared.clearEpoch && legacy.status.phase === 'ready'
        && legacy.status.generation === old.generation));
  };
  try {
    const source = await selectApiV1ImContextSourcesPost({ ...prepared.request, session_id: sessionId });
    if (!isCurrent()) return { kind: 'stale' };
    if (old && (oldMessageKeyFromLink(source.deep_link) === null || source.messages.length !== 1
      || source.messages[0]?.message_id !== old.message_key)) {
      return { kind: 'failed', text: '所选消息的来源无法确认，请重新选择。' };
    }
    useAIDockStore.getState().setIMSource({
      source, authGeneration: generation, sessionId, ...(old && { emobileGeneration: old.generation }),
    });
    useAIDockStore.getState().openDock();
    return { kind: 'ok' };
  } catch (error) {
    if (!isCurrent()) return { kind: 'stale' };
    return { kind: 'failed', text: failureText(error) };
  }
}
