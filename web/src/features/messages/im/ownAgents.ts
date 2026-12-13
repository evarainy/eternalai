import { useEffect } from 'react';
import { create } from 'zustand';
import { readPersonalAgents } from '../personalAgentApi';
import { onImReset } from '../zulip/imStore';

/**
 * 本人名下 AI 助手的 bot 用户 id（V3 入口：会话列表常驻置顶 & ChatPane「更多」面板）。
 * 所有读取方共享同一份 store 状态；换身份随 resetIm 清空，读取失败不缓存成功态并可由任意入口重试。
 */
interface OwnAgentsState {
  bots: Set<number>;
  settled: boolean;
  failed: boolean;
}

const INITIAL: OwnAgentsState = { bots: new Set(), settled: false, failed: false };
const useOwnAgentsStore = create<OwnAgentsState>()(() => INITIAL);

let inflight: Promise<void> | null = null;
let epoch = 0;

onImReset(() => {
  epoch += 1;
  inflight = null;
  useOwnAgentsStore.setState({ bots: new Set(), settled: false, failed: false });
});

function load(force = false): void {
  const current = useOwnAgentsStore.getState();
  if (inflight || (!force && current.settled && !current.failed)) return;
  const runEpoch = epoch;
  if (force) useOwnAgentsStore.setState({ settled: false, failed: false });
  inflight = readPersonalAgents().then(
    (result) => {
      if (runEpoch !== epoch) return;
      useOwnAgentsStore.setState({
        bots: new Set(result.agents.map((agent) => Number(agent.bot_user_id))),
        settled: true,
        failed: false,
      });
    },
    () => {
      if (runEpoch !== epoch) return;
      useOwnAgentsStore.setState({ settled: true, failed: true });
    },
  ).finally(() => {
    if (runEpoch === epoch) inflight = null;
  });
}

function retry(): void {
  load(true);
}

export function useOwnAgentBots(): { bots: Set<number>; settled: boolean; failed: boolean; retry: () => void } {
  const bots = useOwnAgentsStore((state) => state.bots);
  const settled = useOwnAgentsStore((state) => state.settled);
  const failed = useOwnAgentsStore((state) => state.failed);
  useEffect(() => {
    if (!settled) load(false);
  }, [settled]);
  return { bots, settled, failed, retry };
}
