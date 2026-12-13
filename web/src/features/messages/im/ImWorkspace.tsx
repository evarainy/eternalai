import { useEffect } from 'react';
import { App as AntApp } from 'antd';
import { useLocation, useSearchParams } from 'react-router-dom';
import type { KeyboardEvent } from 'react';
import { currentOldSourceKey } from '../hostBridge';
import { oldMessageKeyFromLink } from '../zulip/links';
import { locateMessage, useImStore } from '../zulip/imStore';
import { SYSTEM_NOTIFICATIONS_KEY, loadOldConversations, refreshOldOnEntry, startOldOnce, useEMobile } from '../emobile/store';
import { ChatPane } from './ChatPane';
import { ContactDetail } from './ContactDetail';
import { ContactList } from './ContactList';
import { ConversationList } from './ConversationList';
import { ImLayout } from './ImLayout';
import { pairedUser, selectOld, selectWorkspaceRow, workspaceRows } from './interop';
import { ListTabs } from './ListTabs';
import { NotificationPane } from './NotificationPane';
import { getOwnAgentsState, useOwnAgentBots } from './ownAgents';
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
  const location = useLocation();
  const sourceLink = location.pathname + location.search + location.hash;
  const linkedOldMessage = oldMessageKeyFromLink(sourceLink);

  const oldPhase = useEMobile((state) => state.status.phase);
  const bindingEpoch = useEMobile((state) => state.status.bindingEpoch);
  const ownAgents = useOwnAgentBots();
  useEffect(() => { refreshOldOnEntry(); }, []);
  useEffect(() => { startOldOnce(); }, [oldPhase, bindingEpoch]);

  useEffect(() => {
    if (phase === 'ready' && useEMobile.getState().status.phase === 'ready') {
      void loadOldConversations(false);
    }
  }, [phase]);
  useEffect(() => {
    const old = oldSelected && oldSelected !== SYSTEM_NOTIFICATIONS_KEY ? oldTargets[oldSelected] : undefined;
    if (!old || phase !== 'ready') return;
    const peer = pairedUser(old, oldTargets, useImStore.getState());
    if (peer !== null) selectOld(old, peer, useEMobile.getState().sourceAnchor);
  }, [oldSelected, oldTargets, phase]);

  // 首次就绪时打开最上面的会话，之后保持用户的选择；新端就绪时等待本人助手查询（含就绪自动重试）落定，避免与置顶顺序竞态。
  useEffect(() => {
    const latestOwnAgents = getOwnAgentsState();
    if ((phase !== 'ready' && oldPhase !== 'ready')
      || (phase === 'ready' && (!ownAgents.settled || !latestOwnAgents.settled))
      || selected || oldSelected || linkedOldMessage) return;
    const bots = latestOwnAgents.bots === ownAgents.bots ? ownAgents.bots : latestOwnAgents.bots;
    const first = workspaceRows(useImStore.getState(), useEMobile.getState(), bots)[0];
    if (first) selectWorkspaceRow(first);
  }, [phase, selected, oldSelected, oldPhase, oldTargets, linkedOldMessage, ownAgents.bots, ownAgents.settled]);

  // 消息链接与返回原消息（`?im_message=<id>&im_stream=<id>`）：IM 就绪后定位一次，并去掉参数。
  const { message: toast } = AntApp.useApp();
  const [params, setParams] = useSearchParams();
  const linkedMessage = params.get('im_message');
  const linkedStream = params.get('im_stream');
  useEffect(() => {
    if (phase !== 'ready' || !linkedMessage) return;
    useEMobile.setState({ selected: null, sourceAnchor: null });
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
      useEMobile.setState({ selected: null, sourceAnchor: null });
      useImView.getState().showMessages();
    }
  }, [anchor]);
  useEffect(() => {
    if (tab === 'contacts') useEMobile.setState({ selected: null, sourceAnchor: null });
  }, [tab]);

  useEffect(() => {
    if (!linkedOldMessage) return;
    setParams({}, { replace: true });
    const old = useEMobile.getState();
    const sourceKey = currentOldSourceKey(sourceLink);
    const matches = sourceKey ? Object.entries(old.histories).flatMap(([key, page]) => {
      const found = page.messages.some((row) => row.key === linkedOldMessage && row.sourceKey === sourceKey);
      const target = old.targets[key];
      return target && found ? [{ target, targetKey: key }] : [];
    }) : [];
    const match = matches.length === 1 ? matches[0] : undefined;
    if (!match || !sourceKey) {
      void toast.warning({ key: 'emobile-source-missing', content: '这条旧端消息不在当前账号已加载的记录中。' });
      return;
    }
    const im = useImStore.getState();
    useImView.getState().showMessages();
    selectOld(match.target, im.phase === 'ready' && !im.offline ? pairedUser(match.target, old.targets, im) : null, {
      targetKey: match.targetKey, messageKey: linkedOldMessage, sourceKey,
    });
  }, [linkedOldMessage, sourceLink, setParams, toast]);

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
      const old = useEMobile.getState();
      const rows = workspaceRows(state, old, ownAgents.bots);
      const index = rows.findIndex((row) => row.key === (old.selected ?? state.selected));
      const next = rows[index + (event.key === 'ArrowDown' ? 1 : -1)];
      if (next) selectWorkspaceRow(next);
    }
  };

  const showNotifications = oldSelected === SYSTEM_NOTIFICATIONS_KEY
    || (oldSelected !== null && oldTargets[oldSelected]?.isNotification === true);

  return (
    <div className={styles.page} onKeyDown={onKeyDown}>
      <h1 className={styles.srOnly}>消息</h1>
      <ImLayout
        chat={tab === 'contacts' ? <ContactDetail /> : showNotifications ? <NotificationPane /> : <ChatPane />}
        list={<><ListTabs />{tab === 'contacts' ? <ContactList /> : <ConversationList />}</>}
      />
    </div>
  );
}
