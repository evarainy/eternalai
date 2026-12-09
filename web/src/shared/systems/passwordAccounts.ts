import { useQuery } from '@tanstack/react-query';
import type { UseQueryResult } from '@tanstack/react-query';
import { getBindingApiV1CredentialBindingsTargetSystemGet as getBinding } from '../../generated/credential-bindings/credential-bindings';
import type { CredentialBindingView } from '../../generated/credential-bindings/credential-bindings.schemas';
import { useAuthStore } from '../../stores/authStore';
import type { AccountStatus, PasswordTarget } from './systems';

export function passwordBindingQueryKey(generation: number, target: PasswordTarget) {
  return ['credential-binding', generation, target] as const;
}

export function deskU8BudgetQueryKey(generation: number) {
  return ['desk', generation, 'u8-budget'] as const;
}

export function deskZhzxQueryKeyPrefix(generation: number) {
  return ['desk', generation, 'zhzx'] as const;
}

const U8_BINDING_CHANNEL = 'eternalai-u8-binding';
const U8_BINDING_CHANGED_MESSAGE = 'u8-binding-changed';
const ZHZX_BINDING_CHANNEL = 'eternalai-zhzx-binding';
const ZHZX_BINDING_CHANGED_MESSAGE = 'zhzx-binding-changed';

/** 向同源其他标签页广播无业务数据的 U8 绑定变更，用于立即清理旧预算缓存。 */
export function notifyU8BindingChanged(): void {
  try {
    if (typeof BroadcastChannel === 'undefined') return;
    const channel = new BroadcastChannel(U8_BINDING_CHANNEL);
    channel.postMessage(U8_BINDING_CHANGED_MESSAGE);
    channel.close();
  } catch { /* Same-tab cleanup already completed. */ }
}

export function subscribeU8BindingChanged(listener: () => void): () => void {
  if (typeof BroadcastChannel === 'undefined') return () => {};
  try {
    const channel = new BroadcastChannel(U8_BINDING_CHANNEL);
    channel.onmessage = (event: MessageEvent) => {
      if (event.data === U8_BINDING_CHANGED_MESSAGE) listener();
    };
    return () => channel.close();
  } catch {
    return () => {};
  }
}

/** 向同源其他标签页广播无业务数据的指挥中心绑定变更，用于立即清理旧态势/押犯缓存。 */
export function notifyZhzxBindingChanged(): void {
  try {
    if (typeof BroadcastChannel === 'undefined') return;
    const channel = new BroadcastChannel(ZHZX_BINDING_CHANNEL);
    channel.postMessage(ZHZX_BINDING_CHANGED_MESSAGE);
    channel.close();
  } catch { /* Same-tab cleanup already completed. */ }
}

export function subscribeZhzxBindingChanged(listener: () => void): () => void {
  if (typeof BroadcastChannel === 'undefined') return () => {};
  try {
    const channel = new BroadcastChannel(ZHZX_BINDING_CHANNEL);
    channel.onmessage = (event: MessageEvent) => {
      if (event.data === ZHZX_BINDING_CHANGED_MESSAGE) listener();
    };
    return () => channel.close();
  } catch {
    return () => {};
  }
}

/** 某个系统的密码绑定状态；软件中心、账号设置与首页卡片读的是同一份。 */
export function usePasswordBinding(target: PasswordTarget): UseQueryResult<CredentialBindingView> {
  const generation = useAuthStore((state) => state.generation);
  return useQuery({
    queryKey: passwordBindingQueryKey(generation, target),
    queryFn: () => getBinding(target),
  });
}

export function passwordStatus(query: UseQueryResult<CredentialBindingView>, target: PasswordTarget): AccountStatus {
  if (query.isPending) return { light: 'busy', text: '正在读取' };
  if (query.isError || query.data === undefined) return { light: 'off', text: '读不到状态' };
  const binding = query.data;
  if (!binding.bound) return { light: 'off', text: '未绑定' };
  if (binding.poll_status === 'invalid') return { light: 'alert', text: '密码已失效' };
  if (binding.poll_status === 'captcha_required') return { light: 'alert', text: '要验证码，已停用' };
  if (binding.poll_status === 'retrying') return { light: 'warn', text: '已绑定，暂时连不上' };
  return { light: 'on', text: target === 'u8' ? '已保存' : '已绑定' };
}
