import { passwordStatus, usePasswordBinding } from './passwordAccounts';
import { serviceStatus, useServiceAccounts } from './serviceAccounts';
import { useZhywBinding } from './zhywBindingState';
import type { AccountStatus, BusinessSystem, PasswordTarget } from './systems';
import styles from './SystemStatus.module.css';

function StatusLine({ status, compact = false }: { status: AccountStatus; compact?: boolean }) {
  return (
    <span className={styles.status} title={compact ? status.text : undefined}>
      <span aria-hidden="true" className={styles.light} data-state={status.light} />
      {compact ? null : status.text}
    </span>
  );
}

function PasswordLight({ target, compact }: { target: PasswordTarget; compact?: boolean }) {
  return <StatusLine compact={compact} status={passwordStatus(usePasswordBinding(target), target)} />;
}

function ServiceLight({ compact }: { compact?: boolean }) {
  return <StatusLine compact={compact} status={serviceStatus(useServiceAccounts())} />;
}

function IntegratedLight({ compact }: { compact?: boolean }) {
  const binding = useZhywBinding();
  if (binding.isPending) return <StatusLine compact={compact} status={{ light: 'busy', text: '正在读取登录绑定' }} />;
  if (binding.isError) return <StatusLine compact={compact} status={{ light: 'warn', text: '读不到登录绑定' }} />;
  if (!binding.data.configured) return <ServiceLight compact={compact} />;
  return <StatusLine compact={compact} status={binding.data.bound
    ? { light: 'on', text: '已绑定登录账号' }
    : { light: 'off', text: '未绑定登录账号' }} />;
}

/** 一个系统的指示灯加一句状态：绿灯已绑定，红灯要处理，黄灯暂时连不上，空心没绑，虚线还没接入。 */
export function SystemLight({ system, compact = false }: { system: BusinessSystem; compact?: boolean }) {
  if (system.account.kind === 'password') return <PasswordLight compact={compact} target={system.account.target} />;
  if (system.account.kind === 'service') return <IntegratedLight compact={compact} />;
  return <StatusLine compact={compact} status={{ light: 'none', text: '待接入' }} />;
}
