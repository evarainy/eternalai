import { useState } from 'react';
import type { AgentRecord, PersonalAgent } from '../personalAgentApi';
import type { ImState } from '../zulip/imStore';
import { agentRecordTimestampMs, agentRecordUpdatedMs } from './agentRecordTimeline';
import { Avatar } from './Avatar';
import { absoluteTime, clockTime, personAvatar, separatorTime } from './viewModel';
import styles from './MessageItem.module.css';

function recordStatusTitle(record: AgentRecord): string {
  if (record.delivery_state === 'accepted') {
    if (record.state === 'completed') return '助手已回复';
    if (record.state === 'refused') return '助手已拒答';
    if (record.state === 'failed') return '助手已回复（处理异常说明）';
  }
  if (record.delivery_state === 'unknown') return '助手已尝试回复（送达结果待核实）';
  if (record.delivery_state === 'known_rejected') return '助手回复未送达对方';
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
  record,
  state,
  matchedMessageId,
  highlighted,
}: {
  agent: PersonalAgent;
  record: AgentRecord;
  state: ImState;
  matchedMessageId?: number;
  highlighted: boolean;
}) {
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

  return (
    <article
      aria-label={`${agent.display_name} AI 代答 ${separatorTime(tsSec)}`}
      className={styles.message}
      data-highlighted={highlighted ? 'true' : 'false'}
      data-message-id={matchedMessageId}
      data-self="false"
      data-timeline-key={`agent-record:${record.inbox_id}`}
    >
      <Avatar avatar={avatar} size={36} />
      <div className={styles.body}>
        <div className={styles.name}>
          <b>{agent.display_name}</b>
          {clockTime(tsSec)}
        </div>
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
      </div>
    </article>
  );
}
