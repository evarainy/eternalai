import { useQuery } from '@tanstack/react-query';
import { getZhywBinding } from '../../api/systemEntry';
import { useAuthStore } from '../../stores/authStore';

export const zhywBindingKey = (generation: number) => ['zhyw-binding', generation] as const;

export function deskZhywSummaryQueryKey(generation: number) {
  return ['desk', generation, 'zhyw-summary'] as const;
}

export function deskZhywTodosQueryPrefix(generation: number) {
  return ['desk', generation, 'zhyw-todos'] as const;
}

export function deskZhywDrilldownQueryPrefix(generation: number) {
  return ['desk', generation, 'zhyw-drilldown'] as const;
}

const ZHYW_BINDING_CHANNEL = 'eternalai-zhyw-binding';
const ZHYW_BINDING_CHANGED_MESSAGE = 'zhyw-binding-changed';

/** 向同源其他标签页广播无业务数据的综合业务绑定变更。 */
export function notifyZhywBindingChanged(): void {
  try {
    if (typeof BroadcastChannel === 'undefined') return;
    const channel = new BroadcastChannel(ZHYW_BINDING_CHANNEL);
    channel.postMessage(ZHYW_BINDING_CHANGED_MESSAGE);
    channel.close();
  } catch { /* Same-tab invalidation already completed. */ }
}

export function subscribeZhywBindingChanged(listener: () => void): () => void {
  if (typeof BroadcastChannel === 'undefined') return () => {};
  try {
    const channel = new BroadcastChannel(ZHYW_BINDING_CHANNEL);
    channel.onmessage = (event: MessageEvent) => {
      if (event.data === ZHYW_BINDING_CHANGED_MESSAGE) listener();
    };
    return () => channel.close();
  } catch {
    return () => {};
  }
}

export function useZhywBinding(enabled = true) {
  const generation = useAuthStore((state) => state.generation);
  return useQuery({
    queryKey: zhywBindingKey(generation),
    queryFn: ({ signal }) => getZhywBinding(signal),
    enabled,
    retry: false,
  });
}
