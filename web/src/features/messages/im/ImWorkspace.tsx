import { useEffect } from 'react';
import { App as AntApp } from 'antd';
import { useSearchParams } from 'react-router-dom';
import type { KeyboardEvent } from 'react';
import { locateMessage, openConversation, useImStore } from '../zulip/imStore';
import { loadOldConversations, oldAction, useEMobile } from '../emobile/store';
import { ChatPane } from './ChatPane';
import { ContactDetail } from './ContactDetail';
import { ContactList } from './ContactList';
import { ConversationList } from './ConversationList';
import { ImLayout } from './ImLayout';
import { pairedUser, selectOld } from './interop';
import { ListTabs } from './ListTabs';
import { conversationRows } from './viewModel';
import { useImView } from './viewStore';
import styles from './ImLayout.module.css';

/**
 * 消息页 IM 区：只负责呈现。快照与事件接收挂在 AppShell 的登录生命周期上（`useImLifecycle`），
 * 离开消息页也继续接收、更新角标。
 */
export function ImWorkspace() {
  const phase = useImStore((state) => state.phase);
  const selected = useImStore((state) => state.selected);
  const oldSelected = useEMobile((state) => state.selected);
  const oldTargets = useEMobile((state) => state.targets);
  const tab = useImView((view) => view.tab);

  useEffect(() => { void oldAction('status'); }, []);

  useEffect(() => {
    if (phase === 'ready' && useEMobile.getState().status.phase === 'ready') {
      void loadOldConversations(false);
    }
  }, [phase]);
  useEffect(() => {
    const old = oldSelected ? oldTargets[oldSelected] : undefined;
    if (!old || phase !== 'ready') return;
    const peer = pairedUser(old, oldTargets, useImStore.getState());
    if (peer !== null) selectOld(old, peer);
  }, [oldSelected, oldTargets, phase]);

  // 首次就绪时打开最上面的会话，之后保持用户的选择。
  useEffect(() => {
    if (phase !== 'ready' || selected || oldSelected) return;
    const state = useImStore.getState();
    const first = conversationRows(state)[0];
    if (first) openConversation(first.key);
  }, [phase, selected, oldSelected]);

  // 消息链接与返回原消息（`?im_message=<id>&im_stream=<id>`）：IM 就绪后定位一次，并去掉参数。
  const { message: toast } = AntApp.useApp();
  const [params, setParams] = useSearchParams();
  const linkedMessage = params.get('im_message');
  const linkedStream = params.get('im_stream');
  useEffect(() => {
    if (phase !== 'ready' || !linkedMessage) return;
    useEMobile.setState({ selected: null });
    setParams((current) => {
      const next = new URLSearchParams(current);
      next.delete('im_message');
      next.delete('im_stream');
      return next;
    }, { replace: true });
    locateMessage(Number(linkedMessage), linkedStream ? Number(linkedStream) : null).then(
      (found) => {
        if (!found) void toast.warning('没有找到这条消息，可能已撤回或你无权查看。');
      },
      () => void toast.error('定位消息没有成功，请稍后重试。'),
    );
  }, [phase, linkedMessage, linkedStream, setParams, toast]);

  // 按锚点打开消息（返回原消息、消息链接）时，从联系人页签切回消息页签。
  const anchor = useImStore((state) => state.anchor);
  useEffect(() => {
    if (anchor) {
      useEMobile.setState({ selected: null });
      useImView.getState().showMessages();
    }
  }, [anchor]);
  useEffect(() => {
    if (tab === 'contacts') useEMobile.setState({ selected: null });
  }, [tab]);

  // 快捷键只在焦点处于 IM 区时生效（FE_PLAN §3「快捷键」）：Ctrl+F 会话内搜索，Alt+↑/↓ 切换会话。
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (tab !== 'messages') return;
    if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'f') {
      event.preventDefault();
      window.dispatchEvent(new CustomEvent('eternalai:im-search'));
      return;
    }
    if (event.altKey && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
      event.preventDefault();
      const state = useImStore.getState();
      const rows = conversationRows(state);
      const index = rows.findIndex((row) => row.key === state.selected);
      const next = rows[index + (event.key === 'ArrowDown' ? 1 : -1)];
      if (next) openConversation(next.key);
    }
  };

  return (
    <div className={styles.page} onKeyDown={onKeyDown}>
      <h1 className={styles.srOnly}>消息</h1>
      <ImLayout
        chat={tab === 'contacts' ? <ContactDetail /> : <ChatPane />}
        list={<><ListTabs />{tab === 'contacts' ? <ContactList /> : <ConversationList />}</>}
      />
    </div>
  );
}
