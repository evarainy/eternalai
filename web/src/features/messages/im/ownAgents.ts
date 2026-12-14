import { useEffect } from 'react';
import { create } from 'zustand';
import { readPersonalAgents } from '../personalAgentApi';
import type { PersonalAgent } from '../personalAgentApi';
import { onImReset, useImStore } from '../zulip/imStore';

/**
 * 本人名下 AI 助手的 bot 用户 id 与详情（V3 入口：会话列表常驻置顶、ChatPane「更多」面板与聊天窗代答记录）。
 * 所有读取方共享同一份 store 状态；换身份随 resetIm 清空，读取失败不缓存成功态并可由任意入口重试。
 */
interface OwnAgentsState {
  bots: Set<number>;
  agentsByBot: Map<number, PersonalAgent>;
  settled: boolean;
  failed: boolean;
  epoch: number;
}

const INITIAL: OwnAgentsState = {
  bots: new Set(),
  agentsByBot: new Map(),
  settled: false,
  failed: false,
  epoch: 0,
};
const useOwnAgentsStore = create<OwnAgentsState>()(() => INITIAL);

let inflight: Promise<void> | null = null;

function clearOwnAgents(): void {
  inflight = null;
  useOwnAgentsStore.setState((state) => ({
    bots: new Set(),
    agentsByBot: new Map(),
    settled: false,
    failed: false,
    epoch: state.epoch + 1,
  }));
}

onImReset(clearOwnAgents);
useImStore.subscribe((state, previous) => {
  if (state.phase === 'failed' && previous.phase !== 'failed') clearOwnAgents();
});

export function getOwnAgentsState(): { bots: Set<number>; settled: boolean; failed: boolean } {
  const { bots, settled, failed } = useOwnAgentsStore.getState();
  return { bots, settled, failed };
}

function load(expectedEpoch: number, force = false): void {
  const current = useOwnAgentsStore.getState();
  if (inflight || current.epoch !== expectedEpoch || (!force && current.settled && !current.failed)) return;
  if (force) useOwnAgentsStore.setState({ settled: false, failed: false });
  inflight = readPersonalAgents().then(
    (result) => {
      if (useOwnAgentsStore.getState().epoch !== expectedEpoch) return;
      const bots = new Set<number>();
      const agentsByBot = new Map<number, PersonalAgent>();
      for (const agent of result.agents) {
        const botId = Number(agent.bot_user_id);
        bots.add(botId);
        agentsByBot.set(botId, agent);
      }
      useOwnAgentsStore.setState({
        bots,
        agentsByBot,
        settled: true,
        failed: false,
      });
    },
    () => {
      if (useOwnAgentsStore.getState().epoch !== expectedEpoch) return;
      useOwnAgentsStore.setState({ settled: true, failed: true });
    },
  ).finally(() => {
    if (useOwnAgentsStore.getState().epoch === expectedEpoch) inflight = null;
  });
}

function retry(): void {
  load(useOwnAgentsStore.getState().epoch, true);
}

export function useOwnAgentBots(): {
  bots: Set<number>;
  agentsByBot: Map<number, PersonalAgent>;
  settled: boolean;
  failed: boolean;
  retry: () => void;
} {
  const bots = useOwnAgentsStore((state) => state.bots);
  const agentsByBot = useOwnAgentsStore((state) => state.agentsByBot);
  const settled = useOwnAgentsStore((state) => state.settled);
  const failed = useOwnAgentsStore((state) => state.failed);
  const epoch = useOwnAgentsStore((state) => state.epoch);
  const imPhase = useImStore((state) => state.phase);
  useEffect(() => {
    if (imPhase !== 'loading' && imPhase !== 'ready') return;
    if (!settled) load(epoch, false);
  }, [epoch, imPhase, settled]);
  useEffect(() => {
    if (imPhase === 'ready' && useOwnAgentsStore.getState().failed) load(epoch, true);
  }, [epoch, imPhase]);
  return { bots, agentsByBot, settled, failed, retry };
}
