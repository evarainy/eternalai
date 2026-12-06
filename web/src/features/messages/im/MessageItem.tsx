import { App as AntApp } from 'antd';
import type { MouseEvent } from 'react';
import { toggleReaction, useImStore } from '../zulip/imStore';
import type { ImState } from '../zulip/imStore';
import type { ConversationKey } from '../zulip/narrow';
import type { ZulipMessage } from '../zulip/types';
import { oldAttachmentUrl } from '../zulip/links';
import { safeNotificationLink, tracksPeerRead, tracksRecipientRead, useEMobile } from '../emobile/store';
import type { OldMessage, OldTarget } from '../emobile/store';
import { MessageMenu } from './MessageMenu';
import { Avatar } from './Avatar';
import { MessageBody } from './MessageBody';
import { ProfileCard } from './ProfileCard';
import { useSelection } from './selectionStore';
import { clockTime, fileMessageShape, groupReactions, oldAvatar, personAvatar, separatorTime, topicLabel, userDept, userName } from './viewModel';
import type { MessageShape } from './viewModel';
import styles from './MessageItem.module.css';

/** 单条消息：「自己」按真实 sender_id 判断（FE_PLAN §3）；发送人旁的部门没有值时不显示。 */
export function MessageItem(props: {
  conversationKey: ConversationKey;
  highlighted: boolean;
  message: ZulipMessage;
  state: ImState;
  /** 多话题群看全部话题时标出每条消息的话题；其余为 null。 */
  topic: string | null;
} | {
  item: OldMessage;
  highlighted: boolean;
  target: OldTarget;
  state: ImState;
  ownAvatarPath?: string | null;
  timelineKey?: string;
  latestSourceKey?: string;
}) {
  const { message: toast } = AntApp.useApp();
  const native = 'message' in props ? props : null;
  const legacy = 'item' in props ? props : null;
  const { state } = props;
  const avatarPath = legacy?.ownAvatarPath;
  const slotEnabled = useEMobile((value) => value.probed && value.status.phase !== 'disabled');
  const message = native?.message;
  const item = legacy?.item;
  const notification = legacy?.target.isNotification || item?.isNotification;
  const readOnly = notification || legacy?.target.unresolved;
  const mine = item ? item.outgoing : message?.sender_id === state.selfId;
  const legacySender = notification ? undefined : item?.senderName;
  const sender = message ? userName(state, message.sender_id)
    : legacySender ?? (legacy?.target.isGroup ? '群成员' : legacy?.target.title ?? '');
  const timestamp = message?.timestamp ?? (item ? (item.timestamp ?? item.receivedAt) / 1000 : 0);
  const senderId = message?.sender_id ?? (mine ? state.selfId : item?.senderZulipId
    ?? (!legacy?.target.isGroup ? legacy?.target.zulipUserId : undefined));
  const mapped = senderId != null && state.users[senderId] ? personAvatar(state, senderId) : undefined;
  const avatar = mapped?.kind === 'person' && mapped.url ? mapped
    : mine && item && avatarPath === '/api/v1/me/avatar'
      ? { kind: 'person' as const, userId: state.selfId, bot: false, text: '我', tone: 'c2' as const, url: avatarPath }
      : mapped ?? oldAvatar(mine ? '我' : sender);
  const legacyContact = notification || item?.senderIsPeer ? legacy?.target : undefined;
  const senderAvatar = item?.isGroup && !item.pending ? item.senderAvatar : undefined;
  const topic = native?.topic ?? null;
  const dept = message && !mine ? userDept(state, message.sender_id) : null;
  const reactions = message ? groupReactions(message, state.selfId) : [];
  const selecting = useSelection((selection) => native !== null && selection.key === native.conversationKey);
  const selected = useSelection((selection) => message !== undefined && selection.ids.includes(message.id));

  // 多选时点消息任意处即勾选（链接、表态都不触发），按住 Shift 连选。
  const onPick = (event: MouseEvent) => {
    if (!selecting || !native || !message) return;
    event.preventDefault();
    event.stopPropagation();
    const ordered = (useImStore.getState().windows[native.conversationKey]?.messages ?? []).map((item) => item.id);
    useSelection.getState().toggle(message.id, event.shiftKey, ordered);
  };

  const rawAttachment = item?.attachment;
  const attachment = notification ? undefined : rawAttachment;
  let media: Exclude<MessageShape, { kind: 'html' }> | undefined;
  if (attachment?.kind === 'file') {
    const href = attachment.reference ? oldAttachmentUrl(attachment.reference, 'original') : '';
    const file = fileMessageShape(attachment.name ?? '文件', href);
    media = { ...file, size: attachment.size, preview: file.fileKind === 'pdf' };
  } else if (attachment?.reference) {
    const href = attachment.hasOriginal ? oldAttachmentUrl(attachment.reference, 'original') : '';
    const src = attachment.hasThumbnail ? oldAttachmentUrl(attachment.reference, 'thumbnail') : href;
    media = { kind: 'image', src, href, title: '图片' };
  }
  const oldText = item ? item.card?.title || item.text || item.card?.description || (rawAttachment
    ? rawAttachment.kind === 'image' ? '[图片]' : rawAttachment.name ?? '[文件]'
    : item.kind === 'private' ? '私密消息' : `[${item.kind}]`) : null;
  const unavailableImage = attachment?.kind === 'image' && !attachment.reference;
  const imageLabel = item?.pending ? '图片' : '图片（暂不可查看）';
  const canTrackOutgoingRead = Boolean(item && legacy && !legacy.target.isGroup && !readOnly && tracksPeerRead(item));
  const canTrackIncomingRead = Boolean(item && legacy && !legacy.target.isGroup && !readOnly && tracksRecipientRead(item));
  const canTrackRead = canTrackOutgoingRead || canTrackIncomingRead;
  const readState = canTrackOutgoingRead ? item?.peerReadState
    : canTrackIncomingRead ? item?.recipientReadState : undefined;
  const readLabel = readState === 'read' ? '已读'
    : readState === 'unread' ? '未读'
      : canTrackRead && !item?.pending ? '阅读状态待确认' : null;
  const notificationHref = notification ? safeNotificationLink(item?.notificationLink) : null;
  const card = item?.card;
  const hasCard = Boolean(card && (card.title || card.description || card.label));
  const oldBody = oldText === null ? null : <div className={styles.target}>
    {hasCard && card ? (
      <div className={`${styles.bubble} ${styles.card}`}>
        {card.label ? <span className={styles.cardLabel}>{card.label}</span> : null}
        {card.title ? <strong>{card.title}</strong> : null}
        {card.description ? <p>{card.description}</p> : null}
        {notificationHref ? (
          <a className={styles.cardLink} href={notificationHref} rel="noopener noreferrer" target="_blank">查看详情</a>
        ) : null}
      </div>
    ) : notification && notificationHref ? (
      <div className={`${styles.bubble} ${styles.card}`}>
        <span>{oldText}</span>
        <a className={styles.cardLink} href={notificationHref} rel="noopener noreferrer" target="_blank">查看详情</a>
      </div>
    ) : <MessageBody media={media} mine={mine} plain={media ? undefined : unavailableImage ? imageLabel : oldText} />}
  </div>;

  return (
    <article
      aria-label={`${mine ? '我' : sender} ${separatorTime(timestamp)}`}
      aria-selected={selecting ? selected : undefined}
      className={styles.message}
      data-message-id={message?.id}
      data-old-incoming-key={canTrackIncomingRead && item?.recipientReadState !== 'read' ? item?.key : undefined}
      data-timeline-key={message?.id ?? legacy?.timelineKey ?? item?.key}
      data-source-latest={legacy?.latestSourceKey}
      data-source-latest-key={legacy?.latestSourceKey ? item?.key : undefined}
      data-selecting={selecting ? 'true' : 'false'}
      onClickCapture={onPick}
      data-highlighted={props.highlighted ? 'true' : 'false'}
      data-self={mine ? 'true' : 'false'}
    >
      {selecting ? (
        <span aria-hidden="true" className={styles.check} data-checked={selected ? 'true' : 'false'} />
      ) : null}
      {mine || selecting || !message ? (
        <Avatar avatar={avatar} legacy={legacyContact} senderAvatar={senderAvatar} size={36} own={item !== undefined && mine} />
      ) : (
        <ProfileCard userId={message.sender_id}>
          <button aria-label={`${sender}的资料`} className={styles.avatarButton} type="button">
            <Avatar avatar={avatar} size={36} />
          </button>
        </ProfileCard>
      )}
      <div className={styles.body} title={mine ? separatorTime(timestamp) : undefined}>
        {mine ? (topic !== null ? <div className={styles.name}><span className={styles.topic}>{topicLabel(topic)}</span></div> : null) : (
          <div className={styles.name}>
            <b>{sender}</b>
            {dept ? <span className={styles.dept}>{dept}</span> : null}
            {clockTime(timestamp)}
            {topic !== null ? <span className={styles.topic}>{topicLabel(topic)}</span> : null}
          </div>
        )}
        {native && message ? <MessageMenu conversationKey={native.conversationKey} message={message}>
          <div className={styles.target}>
            <MessageBody html={message.content} mine={mine} />
          </div>
        </MessageMenu> : item && oldText !== null && !readOnly && item.kind !== 'private' && !item.pending ? (
          <MessageMenu oldText={oldText} oldMessage={item}>{oldBody}</MessageMenu>
        ) : oldBody}
        {readLabel ? (
          <div className={styles.readState} data-read-state={readState ?? 'pending'}>
            {readLabel}
          </div>
        ) : null}
        {slotEnabled ? <span className={styles.source}>{item ? '旧端' : '新端'}</span> : null}
        {item?.pending && !readState ? <div className={styles.marks}>待确认</div> : null}
        {message && (message.last_edit_timestamp || message.flags.includes('starred')) ? (
          <div className={styles.marks}>
            {message.last_edit_timestamp ? <span>已编辑</span> : null}
            {message.flags.includes('starred') ? <span>已收藏</span> : null}
          </div>
        ) : null}
        {message && reactions.length > 0 ? (
          <div className={styles.reactions}>
            {reactions.map((reaction) => (
              <button
                aria-label={`${reaction.label} ${reaction.count} 人，${reaction.mine ? '点击取消' : '点击跟随'}`}
                aria-pressed={reaction.mine}
                className={styles.reaction}
                data-mine={reaction.mine ? 'true' : 'false'}
                key={reaction.key}
                onClick={() => {
                  toggleReaction(message, reaction.emoji).catch(() => void toast.error('表态没有成功，请重试'));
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
