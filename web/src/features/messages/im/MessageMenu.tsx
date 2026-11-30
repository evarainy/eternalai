import { cloneElement, isValidElement, useState } from 'react';
import type { MouseEvent, MouseEventHandler, ReactNode } from 'react';
import { App as AntApp, Dropdown } from 'antd';
import type { MenuProps } from 'antd';
import { Icon } from '../../../shared/ui/Icon';
import { targetKey, useEMobile } from '../emobile/store';
import type { OldMessage } from '../emobile/store';
import {
  deleteMessage, markUnread, readRawContent, toggleReaction, toggleStar, useImStore,
} from '../zulip/imStore';
import type { ConversationKey } from '../zulip/narrow';
import { messageLink } from '../zulip/links';
import type { ZulipMessage } from '../zulip/types';
import { canUseOldMessageAsSource, sendToAi } from '../zulip/aiSource';
import { useComposerBridge } from './composerStore';
import { useSelection } from './selectionStore';
import { QUICK_REACTIONS, emojiChar, unicodeEmojiRef } from './emoji';
import { messageText, userName } from './viewModel';
import styles from './MessageMenu.module.css';

function quoteBlock(text: string): string {
  return text.split('\n').map((line) => `> ${line}`).join('\n');
}

/**
 * 右键菜单（FE_PLAN §3）：表态、回复、引用、复制、收藏、标为未读、复制消息链接、交给我的 AI，
 * 自己的消息另有编辑、撤回。「回复」是 @发送人加引用块，「引用」只插入引用块；收藏只对本人生效。
 */
export function MessageMenu(props: {
  children: ReactNode;
  conversationKey: ConversationKey;
  message: ZulipMessage;
} | {
  children: ReactNode;
  oldText: string;
  oldMessage: OldMessage;
}) {
  const { message: toast, modal } = AntApp.useApp();
  const selfId = useImStore((state) => state.selfId);
  const native = 'message' in props ? props : null;
  const oldReady = useEMobile((state) => !native && state.status.phase === 'ready' && Boolean(state.status.generation));
  const oldAi = oldReady && 'oldMessage' in props && canUseOldMessageAsSource(props.oldMessage);
  const [oldPoint, setOldPoint] = useState<{ x: number; y: number } | null>(null);
  const children = !native && isValidElement<{ onContextMenu: MouseEventHandler }>(props.children)
    ? cloneElement(props.children, { onContextMenu: ({ clientX, clientY }: MouseEvent) => {
      setOldPoint({
        x: Math.max(0, Math.min(clientX, window.innerWidth - 216)),
        y: Math.max(0, Math.min(clientY, window.innerHeight - (oldAi ? 172 : 128))),
      });
    } }) : props.children;
  const message = native?.message;
  const mine = message?.sender_id === selfId;
  const starred = message?.flags.includes('starred');

  const run = (action: () => Promise<void>, failure: string) => {
    action().catch(() => void toast.error(failure));
  };
  const copy = (text: string, done: string) => {
    navigator.clipboard.writeText(text).then(() => void toast.success(done), () => void toast.error('复制失败，请手动选择文字复制'));
  };

  const common: MenuProps['items'] = [
    { key: 'reply', label: '回复', icon: <Icon name="reply" size={16} /> },
    { key: 'quote', label: '引用', icon: <Icon name="quote" size={16} /> },
    { key: 'copy', label: '复制', icon: <Icon name="copy" size={16} /> },
  ];
  const aiItems: MenuProps['items'] = [
    { type: 'divider' },
    { key: 'ai', label: '交给我的 AI', icon: <Icon name="spark" size={16} />, className: styles.toAi },
  ];
  const items: MenuProps['items'] = native ? [
    ...common,
    { key: 'star', label: starred ? '取消收藏' : '收藏', icon: <Icon name="star" size={16} /> },
    ...(mine ? [] : [{ key: 'unread', label: '标为未读', icon: <Icon name="mail" size={16} /> }]),
    { key: 'link', label: '复制消息链接', icon: <Icon name="link" size={16} /> },
    { key: 'select', label: '多选', icon: <Icon name="checkdouble" size={16} /> },
    ...aiItems,
    ...(mine ? [
      { type: 'divider' as const },
      { key: 'edit', label: '编辑', icon: <Icon name="pencil" size={16} />, extra: '↑' },
      { key: 'delete', label: '撤回（删除原消息）', icon: <Icon name="trash" size={16} />, danger: true },
    ] : []),
  ] : oldAi ? [...common, ...aiItems] : common;

  const onClick: MenuProps['onClick'] = ({ key }) => {
    const bridge = useComposerBridge.getState();
    if (key === 'ai') {
      const handoff = 'oldMessage' in props
        ? sendToAi(props.oldMessage)
        : sendToAi(props.conversationKey, [props.message.id]);
      void handoff.then((result) => {
        if (result.kind === 'failed') void toast.error(result.text);
      });
      return;
    }
    if ('oldText' in props) {
      if (key === 'copy') copy(props.oldText, '已复制');
      else if (key === 'reply' || key === 'quote') {
        bridge.requestInsert(`${quoteBlock(props.oldText)}\n\n`, 'old', targetKey(props.oldMessage), key === 'reply' ? props.oldMessage.key : undefined);
      }
      return;
    }
    const { conversationKey, message } = props;
    const state = useImStore.getState();
    const text = messageText(message.content);
    if (key === 'reply') {
      bridge.requestInsert(`@**${userName(state, message.sender_id)}|${message.sender_id}**\n${quoteBlock(text)}\n\n`, 'new', conversationKey, String(message.id));
    } else if (key === 'quote') {
      bridge.requestInsert(`${quoteBlock(text)}\n\n`, 'new', conversationKey);
    } else if (key === 'copy') {
      copy(text, '已复制');
    } else if (key === 'star') {
      run(() => toggleStar(message), '收藏没有成功，请重试');
    } else if (key === 'unread') {
      run(() => markUnread(conversationKey, message), '标为未读没有成功，请重试');
    } else if (key === 'select') {
      useSelection.getState().start(conversationKey, message.id);
    } else if (key === 'link') {
      copy(messageLink(message.id, message.type === 'stream' ? message.stream_id : null), '已复制消息链接');
    } else if (key === 'edit') {
      readRawContent(message.id).then(
        (raw) => useComposerBridge.getState().startEditing(conversationKey, state.session, message.id, raw),
        () => void toast.error('读取原文失败，暂时不能编辑'),
      );
    } else if (key === 'delete') {
      void modal.confirm({
        title: '撤回这条消息？',
        content: '撤回会删除原消息，所有人都将看不到它。',
        okText: '撤回',
        okButtonProps: { danger: true },
        cancelText: '取消',
        onOk: () => deleteMessage(message.id).catch(() => {
          void toast.error('撤回没有成功：可能已超过可撤回时间或没有权限');
        }),
      });
    }
  };

  return (
    <Dropdown
      menu={{ items, onClick }}
      popupRender={(menu) => (
        <div className={styles.pop}>
          {message ? <div aria-label="表态" className={styles.quick} role="group">
            {QUICK_REACTIONS.map((emoji) => (
              <button
                aria-label={`表态 ${emoji.name}`}
                className={styles.quickButton}
                key={emoji.code}
                onClick={() => run(() => toggleReaction(message, unicodeEmojiRef(emoji)), '表态没有成功，请重试')}
                type="button"
              >
                {emojiChar(emoji.code)}
              </button>
            ))}
          </div> : null}
          {menu}
        </div>
      )}
      styles={oldPoint ? { root: { position: 'fixed', left: oldPoint.x, top: oldPoint.y, right: 'auto', bottom: 'auto' } } : undefined}
      trigger={['contextMenu']}
    >
      {children}
    </Dropdown>
  );
}
