import { App as AntApp } from 'antd';
import { useState } from 'react';
import type { MouseEvent } from 'react';
import type { AgentRecord, PersonalAgent } from '../personalAgentApi';
import { toggleReaction, useImStore } from '../zulip/imStore';
import type { ImState } from '../zulip/imStore';
import type { ConversationKey } from '../zulip/narrow';
import type { ZulipMessage } from '../zulip/types';
import { agentRecordTimestampMs, agentRecordUpdatedMs, ownerNoticeTitle } from './agentRecordTimeline';
import { Avatar } from './Avatar';
import { MessageMenu } from './MessageMenu';
import { useSelection } from './selectionStore';
import { absoluteTime, clockTime, groupReactions, personAvatar, separatorTime } from './viewModel';
import styles from './MessageItem.module.css';

function recordStatusTitle(record: AgentRecord): string {
  const noticeTitle = ownerNoticeTitle(record);
  if (noticeTitle !== null) return noticeTitle;
  if (record.delivery_state === 'cancelled') return '回复已取消';
  if (record.delivery_state === 'expired') return '回复发送窗口已过期';
  if (record.state === 'queued') return '已接收等待处理';
  if (record.state === 'running') return '正在代答';
  if (record.state === 'completed') return '已生成答复';
  if (record.state === 'refused') return '已拒答';
  return '处理失败';
}

function fallbackReplyText(record: AgentRecord): string {
  if (record.delivery_state === 'cancelled') return '发送前来源或身份已变化，回复已取消未发出。';
  if (record.delivery_state === 'expired') return '回复发送窗口已过期，未能发出。';
  if (record.state === 'queued' || record.state === 'running') return '助手正在处理，尚未生成回复。';
  if (record.state === 'failed') return '处理未成功，未发出回复。';
  if (record.state === 'refused') return '本次咨询未获有效授权，未生成代答正文。';
  return '暂无可展示的助手回复正文。';
}

export function AgentRecordMessage({
  agent,
  conversationKey,
  record,
  state,
  matchedMessage,
  highlighted,
}: {
  agent: PersonalAgent;
  conversationKey: ConversationKey | null;
  record: AgentRecord;
  state: ImState;
  matchedMessage?: ZulipMessage;
  highlighted: boolean;
}) {
  const { message: toast } = AntApp.useApp();
  const [open, setOpen] = useState(false);
  const botUserId = Number(agent.bot_user_id);
  const avatar = personAvatar(state, botUserId);
  const tsSec = Math.floor(agentRecordTimestampMs(record) / 1000);
  const updatedTsSec = Math.floor(agentRecordUpdatedMs(record) / 1000);
  const statusTitle = recordStatusTitle(record);
  const requester = record.requester_department_name
    ? `${record.requester_display_name}（${record.requester_department_name}）`
    : record.requester_display_name;
  const sourceParts = [statusTitle, requester];
  if (record.delegated_from_agent_display_name?.trim()) {
    sourceParts.push(`委托自${record.delegated_from_agent_display_name.trim()}`);
  }
  const sourceLabel = sourceParts.join(' · ');
  const questionText = record.question_text?.trim() ? record.question_text : '（原提问内容暂不可读取）';
  const hasReply = Boolean(record.reply_text?.trim());
  const replyText = hasReply ? record.reply_text! : fallbackReplyText(record);

  const selecting = useSelection((selection) =>
    matchedMessage !== undefined && conversationKey !== null && selection.key === conversationKey);
  const selected = useSelection((selection) =>
    matchedMessage !== undefined && selection.ids.includes(matchedMessage.id));
  const reactions = matchedMessage ? groupReactions(matchedMessage, state.selfId) : [];

  const onPick = (event: MouseEvent) => {
    if (!selecting || !matchedMessage || !conversationKey) return;
    event.preventDefault();
    event.stopPropagation();
    const ordered = (useImStore.getState().windows[conversationKey]?.messages ?? []).map((item) => item.id);
    useSelection.getState().toggle(matchedMessage.id, event.shiftKey, ordered);
  };

  const card = (
    <div className={styles.bubble} data-merged={open ? 'open' : 'closed'} data-mine="false">
      <div className={styles.mergedBody}>
        <p className={styles.agentRecordHead}>
          <span className={styles.agentBadge}>AI 代答</span>
          <strong>聊天记录</strong>
          {hasReply ? `（2 条，来自「${sourceLabel}」）` : `（来自「${sourceLabel}」）`}
        </p>
        <p><strong>{requester}</strong></p>
        <blockquote className={styles.plainText}>{questionText}</blockquote>
        <p>
          <strong>{agent.display_name}</strong>
          {hasReply ? ` 更新于 ${absoluteTime(updatedTsSec)}` : ` · ${statusTitle}`}
        </p>
        <blockquote className={styles.plainText}>{replyText}</blockquote>
      </div>
      <button
        className={styles.mergedToggle}
        onClick={() => setOpen((value) => !value)}
        type="button"
      >
        {open ? '收起' : '展开全部'}
      </button>
    </div>
  );

  return (
    <article
      aria-label={`${agent.display_name} AI 代答 ${separatorTime(tsSec)}`}
      aria-selected={selecting ? selected : undefined}
      className={styles.message}
      data-highlighted={highlighted ? 'true' : 'false'}
      data-message-id={matchedMessage?.id}
      data-selecting={selecting ? 'true' : 'false'}
      data-self="false"
      data-timeline-key={`agent-record:${record.inbox_id}`}
      onClickCapture={onPick}
    >
      {selecting ? (
        <span aria-hidden="true" className={styles.check} data-checked={selected ? 'true' : 'false'} />
      ) : null}
      <Avatar avatar={avatar} size={36} />
      <div className={styles.body}>
        <div className={styles.name}>
          <b>{agent.display_name}</b>
          {clockTime(tsSec)}
        </div>
        {matchedMessage && conversationKey ? (
          <MessageMenu conversationKey={conversationKey} message={matchedMessage}>
            <div className={styles.target}>{card}</div>
          </MessageMenu>
        ) : card}
        {matchedMessage && (matchedMessage.last_edit_timestamp || matchedMessage.flags.includes('starred')) ? (
          <div className={styles.marks}>
            {matchedMessage.last_edit_timestamp ? <span>已编辑</span> : null}
            {matchedMessage.flags.includes('starred') ? <span>已收藏</span> : null}
          </div>
        ) : null}
        {matchedMessage && reactions.length > 0 ? (
          <div className={styles.reactions}>
            {reactions.map((reaction) => (
              <button
                aria-label={`${reaction.label} ${reaction.count} 人，${reaction.mine ? '点击取消' : '点击跟随'}`}
                aria-pressed={reaction.mine}
                className={styles.reaction}
                data-mine={reaction.mine ? 'true' : 'false'}
                key={reaction.key}
                onClick={() => {
                  toggleReaction(matchedMessage, reaction.emoji).catch(() => void toast.error('表态没有成功，请重试'));
                }}
                type="button"
              >
                {reaction.label} {reaction.count}
              </button>
            ))}
          </div>
        ) : null}
      </div>
    </article>
  );
}
