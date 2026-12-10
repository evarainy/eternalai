import { ApiError } from '../../api/mutator';
import { createSystemEntry, systemEntryErrorMessage } from '../../api/systemEntry';
import type {
  SystemEntryAvailability,
  U8CaptchaAnswer,
  ZhywBinding,
} from '../../api/systemEntry';
import { oaWorkbenchNavigation } from '../../contracts/runtimeProjection';
import { useAuthStore } from '../../stores/authStore';

export type SystemEntryTarget = 'oa' | 'u8' | 'zhyw';

/**
 * 软件中心、账号绑定页与首页常用应用卡片共用的业务系统清单。
 *
 * 每个系统说清三件事：长什么样（单字、名称、颜色）、账号怎么绑（`account`）、从哪里打开（`systemHref`）。
 * 接入一个新系统：在这里把它的 `account` 从 `none` 换成真实的绑定方式，再给 `systemHref` 加一条地址。
 */
export type PasswordTarget = 'oa' | 'u8' | 'zhzx';

export type SystemAccount =
  /** 账号加密码，交给凭证绑定接口保存。 */
  | { kind: 'password'; target: PasswordTarget }
  /** 到业务平台本人授权（业务服务连接）。 */
  | { kind: 'service' }
  /** 还没有接入，绑定入口只占位置。 */
  | { kind: 'none' };

export interface BusinessSystem {
  key: 'oa' | 'finance' | 'integrated' | 'command' | 'data' | 'enforcement';
  mark: string;
  name: string;
  color: string;
  account: SystemAccount;
}

export const SYSTEMS: readonly BusinessSystem[] = [
  { key: 'oa', mark: '文', name: 'OA 办公系统', color: '#2450c8', account: { kind: 'password', target: 'oa' } },
  { key: 'finance', mark: '财', name: '财务软件', color: '#b06a12', account: { kind: 'password', target: 'u8' } },
  { key: 'integrated', mark: '综', name: '综合业务平台', color: '#0f7b7b', account: { kind: 'service' } },
  { key: 'command', mark: '指', name: '指挥中心', color: '#7d2e46', account: { kind: 'password', target: 'zhzx' } },
  { key: 'data', mark: '数', name: '数据中台', color: '#3b3fae', account: { kind: 'none' } },
  { key: 'enforcement', mark: '法', name: '执法办案平台', color: '#8a4b2a', account: { kind: 'none' } },
];

/** 打开一个业务系统的地址；还没接进来、或地址没配好时是 `null`。 */
export function systemHref(key: BusinessSystem['key']): string | null {
  if (key === 'oa') {
    const navigation = oaWorkbenchNavigation();
    return navigation.kind === 'allowed' ? navigation.href : null;
  }
  return null;
}

/** 未配置免登时，明确提示后使用现有直链。 */
export function openSystem(href: string): void {
  window.open(href, '_blank', 'noopener,noreferrer');
}

export interface ResolvedSystemEntry {
  href: string | null;
  target: SystemEntryTarget | null;
  sso: boolean;
  canEnter: boolean;
}

/** 统一计算业务系统的免登目标与可进入状态，供软件中心与首页常用应用卡共用。 */
export function resolveSystemEntry(
  system: BusinessSystem,
  availability: SystemEntryAvailability | undefined,
  zhywBinding: { data?: ZhywBinding; isError?: boolean },
): ResolvedSystemEntry {
  const href = systemHref(system.key);
  const target: SystemEntryTarget | null = system.key === 'integrated'
    ? 'zhyw'
    : system.account.kind === 'password'
      && (system.account.target === 'oa' || system.account.target === 'u8')
      ? system.account.target
      : null;
  const sso = target === 'zhyw'
    ? !zhywBinding.isError && zhywBinding.data?.configured === true
    : target !== null && availability?.[target] === true;
  const canEnter = sso || (target === 'oa' && availability !== undefined && href !== null);
  return { href, target, sso, canEnter };
}

export type LaunchSystemOutcome =
  | { kind: 'opened' }
  | { kind: 'stale' }
  | { kind: 'error'; message: string };

/** 统一以新窗口打开免登入口：先同步开窗防拦截、剥离 opener、异步完成后校验登录代次再跳转。 */
export async function launchSystemSso(
  target: SystemEntryTarget,
  generation: number,
  captcha?: U8CaptchaAnswer,
): Promise<LaunchSystemOutcome> {
  const popup = window.open('about:blank', '_blank');
  if (popup === null) {
    return { kind: 'error', message: '浏览器拦截了新窗口，请允许本站弹窗后重试。' };
  }
  popup.opener = null;
  const current = () => useAuthStore.getState().generation === generation;
  try {
    const entry = await createSystemEntry(target, captcha);
    if (!current()) {
      popup.close();
      return { kind: 'stale' };
    }
    if (!popup.closed) popup.location.replace(entry.url);
    return { kind: 'opened' };
  } catch (error) {
    popup.close();
    if (!current()) return { kind: 'stale' };
    const message = target !== 'oa'
      ? systemEntryErrorMessage(error)
      : error instanceof ApiError
        ? error.message
        : '暂时无法进入系统，请稍后再试。';
    return { kind: 'error', message };
  }
}

/** 指示灯：亮（绿）、要处理（红）、暂时连不上（黄）、没绑（灰）、读取中、没接入。 */
export type LightState = 'on' | 'alert' | 'warn' | 'off' | 'busy' | 'none';

export interface AccountStatus {
  light: LightState;
  text: string;
}
