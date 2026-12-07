import { useState } from 'react';
import type { FormEvent } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { bindZhyw, systemEntryErrorMessage } from '../../api/systemEntry';
import type { ZhywBinding } from '../../api/systemEntry';
import { identityQueryKey } from '../../app/identity';
import type { MeResponse } from '../../generated/me/me.schemas';
import { useAuthStore } from '../../stores/authStore';
import {
  deskZhywSummaryQueryKey,
  deskZhywTodosQueryPrefix,
  notifyZhywBindingChanged,
  useZhywBinding,
  zhywBindingKey,
} from './zhywBindingState';
import styles from './Systems.module.css';

export function ZhywAccountSettings() {
  const generation = useAuthStore((state) => state.generation);
  const binding = useZhywBinding();

  if (binding.isPending) return <p className={styles.bindingFact} role="status">正在读取综合业务登录设置…</p>;
  if (binding.isError) return <p className={styles.bindingNote} data-tone="error" role="alert">暂时读不到综合业务登录设置。</p>;
  if (!binding.data?.configured) return <p className={styles.bindingFact}>综合业务免登入口未配置。</p>;

  return <BindingForm key={generation} binding={binding.data} generation={generation} />;
}

function BindingForm({ binding, generation }: { binding: ZhywBinding; generation: number }) {
  const queryClient = useQueryClient();
  // Keep the scopes of the form as opened, even if another tab changes the cookie before submission.
  const [verificationScope] = useState(() => {
    const expectedRestoreScope = queryClient.getQueryData<MeResponse>(identityQueryKey(generation))?.restore_scope;
    const expectedBindingScope = binding.binding_scope;
    return expectedRestoreScope && expectedBindingScope ? { expectedRestoreScope, expectedBindingScope } : null;
  });
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<{ tone: 'ok' | 'error'; text: string } | null>(null);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const loginId = String(data.get('login_id') ?? '').trim();
    if (!loginId || saving) return;
    const oaPassword = String(data.get('oa_password') ?? '');
    const passwordField = form.elements.namedItem('oa_password');
    if (passwordField instanceof HTMLInputElement) passwordField.value = '';
    const verification = oaPassword && verificationScope ? { oaPassword, ...verificationScope } : undefined;
    if (oaPassword && !verification) return;
    const current = () => useAuthStore.getState().generation === generation;
    setSaving(true);
    setMessage(null);
    try {
      const updated = await bindZhyw(loginId, verification);
      if (!current()) return;
      await queryClient.cancelQueries({ queryKey: zhywBindingKey(generation) });
      if (!current()) return;
      queryClient.setQueryData(zhywBindingKey(generation), updated);
      await queryClient.cancelQueries({ queryKey: deskZhywSummaryQueryKey(generation) });
      await queryClient.cancelQueries({ queryKey: deskZhywTodosQueryPrefix(generation) });
      void queryClient.resetQueries({ queryKey: deskZhywSummaryQueryKey(generation) });
      void queryClient.resetQueries({ queryKey: deskZhywTodosQueryPrefix(generation) });
      notifyZhywBindingChanged();
      form.reset();
      setMessage({ tone: 'ok', text: binding.bound ? '绑定已更新。' : '已绑定，可以点击卡片登录。' });
    } catch (error) {
      if (current()) setMessage({ tone: 'error', text: systemEntryErrorMessage(error) });
    } finally {
      if (current()) setSaving(false);
    }
  }

  return (
    <form aria-label="综合业务登录账号" autoComplete="off" className={styles.binding}
      onSubmit={(event) => { void save(event); }}>
      <label className={styles.bindingField} data-focus-ring="host">
        <span>OA 登录账号</span>
        <input disabled={saving} name="login_id" required type="text" />
      </label>
      <label className={styles.bindingField} data-focus-ring="host">
        <span>目标账号的 OA 密码</span>
        <input disabled={saving || !verificationScope} name="oa_password" type="password" />
      </label>
      <p className={styles.bindingFact}>绑定本人 OA 账号时可留空。换绑其他账号时，请输入该账号的密码完成一次核验。</p>
      {!verificationScope ? <p className={styles.bindingNote} role="status">暂时无法确认账号归属，请刷新页面后再换绑其他账号。</p> : null}
      {message ? <p className={styles.bindingNote} data-tone={message.tone}
        role={message.tone === 'error' ? 'alert' : 'status'}>{message.text}</p> : null}
      <div className={styles.bindingActions}>
        <button className="wb-btn wb-btn-primary wb-btn-sm" disabled={saving} type="submit">
          {binding.bound ? '更新绑定' : '绑定'}
        </button>
      </div>
    </form>
  );
}
