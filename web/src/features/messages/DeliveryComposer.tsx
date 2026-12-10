import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Input, Modal, Select } from 'antd';
import { ApiError } from '../../api/mutator';
import { randomUuid } from '../../shared/lib/randomUuid';
import { Icon } from '../../shared/ui/Icon';
import { useAuthStore } from '../../stores/authStore';
import { DeliveryPanel } from './DeliveryPanel';
import {
  deliveryError,
  deliveryFileDownloadUrl,
  prepareDelivery,
  readDeliveryRecipients,
} from './deliveryApi';
import type { DeliveryRecipient, DeliveryView, PrepareDelivery } from './deliveryApi';
import styles from './delivery.module.css';

export interface LockedDeliveryAttachment {
  readonly artifact_id: string;
  readonly filename: string;
  readonly job_id?: string;
}

interface ComposerProps {
  text: string;
  attachments?: readonly { artifact_id: string; filename: string }[];
  /** Fixed verified original artifact (e.g. a succeeded report); cannot be swapped to another file. */
  lockedAttachment?: LockedDeliveryAttachment;
}

export function DeliveryComposer({ text, attachments = [], lockedAttachment }: ComposerProps) {
  const generation = useAuthStore((state) => state.generation);
  const [recipients, setRecipients] = useState<DeliveryRecipient[]>([]);
  const [recipient, setRecipient] = useState<string>();
  const [note, setNote] = useState(text);
  const [deadline, setDeadline] = useState('');
  const [selectedArtifactId, setSelectedArtifactId] = useState(lockedAttachment?.artifact_id ?? '');
  const artifactId = lockedAttachment?.artifact_id ?? selectedArtifactId;
  const [grantDeadline, setGrantDeadline] = useState('');
  const [view, setView] = useState<DeliveryView | null>(null);
  const [pending, setPending] = useState<PrepareDelivery | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loadingRecipients, setLoadingRecipients] = useState(true);
  const live = useRef(true);
  const inFlight = useRef(false);
  const current = () => live.current && useAuthStore.getState().generation === generation
    && useAuthStore.getState().status === 'authenticated';

  useEffect(() => {
    live.current = true;
    void readDeliveryRecipients().then((result) => {
      if (live.current && useAuthStore.getState().generation === generation) setRecipients(result.items);
    }).catch((failure: unknown) => {
      if (live.current && useAuthStore.getState().generation === generation) setError(deliveryError(failure));
    }).finally(() => {
      if (live.current && useAuthStore.getState().generation === generation) setLoadingRecipients(false);
    });
    return () => { live.current = false; };
  }, [generation]);

  const expiresAt = Date.parse(deadline);
  const grantExpiresAt = Date.parse(grantDeadline);
  const valid = recipient !== undefined && note.trim().length > 0 && Number.isFinite(expiresAt)
    && expiresAt > Date.now() && (artifactId === '' || grantDeadline === ''
      || Number.isFinite(grantExpiresAt) && grantExpiresAt >= expiresAt);
  const prepare = async () => {
    if (inFlight.current || !current() || pending === null && !valid) return;
    const request = pending ?? { recipient_ai_user_id: recipient!, note,
      send_expires_at: new Date(expiresAt).toISOString(), idempotency_key: randomUuid(),
      ...(artifactId === '' ? {} : { artifact_id: artifactId,
        grant_expires_at: grantDeadline === '' ? null : new Date(grantExpiresAt).toISOString() }) };
    inFlight.current = true;
    setPending(request);
    setBusy(true);
    setError(null);
    try {
      const preview = await prepareDelivery(request);
      if (current()) setView(preview);
    } catch (failure) {
      if (current()) {
        setError(deliveryError(failure));
        if (failure instanceof ApiError && (
          failure.status === 422 && ['im_delivery_expiry_invalid', 'im_delivery_recipient_invalid'].includes(failure.code)
          || failure.status === 409 && ['im_delivery_mapping_invalid', 'im_delivery_mapping_unavailable', 'im_delivery_recipient_unavailable'].includes(failure.code)
          || ['file_artifact_not_found', 'file_artifact_expired'].includes(failure.code)
        )) setPending(null);
      }
    } finally {
      inFlight.current = false;
      if (current()) setBusy(false);
    }
  };

  if (view !== null) return <DeliveryPanel deliveryId={view.delivery_id} initial={view} />;
  return <div className={styles.form}>
    {error ? <Alert type="warning" showIcon title={error} /> : null}
    <label htmlFor="delivery-recipient">收件人</label>
    <Select id="delivery-recipient" value={recipient} loading={loadingRecipients}
      disabled={busy || pending !== null} showSearch={{ optionFilterProp: 'label' }}
      placeholder="选择已核验 IM 身份的同事"
      options={recipients.map((person) => ({ value: person.ai_user_id,
        label: `${person.display_name}（${person.ai_user_id}，IM ${person.im_user_id}）` }))}
      onChange={setRecipient} />
    {!loadingRecipients && error === null && recipients.length === 0 ? <p>当前没有可选的已核验 IM 收件人，请联系维护人员核对试点名单。</p> : null}
    {lockedAttachment !== undefined ? (
      <div role="group" aria-label="原送核附件">
        <p>
          <strong>原报告/附件：</strong>
          {lockedAttachment.filename}{' '}
          <a href={deliveryFileDownloadUrl(lockedAttachment.artifact_id)} download>查看原件</a>
        </p>
        <p>已锁定为该原件（{lockedAttachment.artifact_id}），不会改选其他附件，也不会自动发送。</p>
      </div>
    ) : attachments.length > 0 ? <>
      <label htmlFor="delivery-file">本会话文件</label>
      <Select id="delivery-file" value={selectedArtifactId} disabled={busy || pending !== null}
        options={[{ value: '', label: '无文件（文字）' }, ...attachments.map((file) => ({
          value: file.artifact_id, label: file.filename,
        }))]} onChange={setSelectedArtifactId} />
    </> : null}
    <label htmlFor="delivery-note">要发给同事核实的文字与留言</label>
    <Input.TextArea id="delivery-note" value={note} disabled={busy || pending !== null}
      autoSize={{ minRows: 5, maxRows: 14 }} onChange={(event) => setNote(event.target.value)} />
    <label htmlFor="delivery-deadline">最迟发送时间（本机时间）</label>
    <Input id="delivery-deadline" type="datetime-local" value={deadline} disabled={busy || pending !== null}
      onChange={(event) => setDeadline(event.target.value)} />
    {artifactId !== '' ? <>
      <label htmlFor="delivery-grant-deadline">文件授权截止（本机时间，可不填）</label>
      <Input id="delivery-grant-deadline" type="datetime-local" value={grantDeadline}
        disabled={busy || pending !== null} onChange={(event) => setGrantDeadline(event.target.value)} />
      <p>不填则授权到文件到期；可缩短，但不能早于最迟发送时间。预览会显示实际文件版本和授权截止。</p>
    </> : null}
    <p>预览后由你明确确认；确认后可关闭页面，尚未开始的发送可在消息页取消。</p>
    <Button type="primary" loading={busy} disabled={busy || pending === null && !valid}
      onClick={() => { void prepare(); }}>{pending === null ? (artifactId === '' ? '预览实际文字卡' : '预览文件与留言') : '检查原预览请求'}</Button>
  </div>;
}

export function DeliveryComposerButton({
  text,
  attachments,
  disabled = false,
  compact = false,
  className,
}: ComposerProps & {
  disabled?: boolean;
  compact?: boolean;
  className?: string;
}) {
  const generation = useAuthStore((state) => state.generation);
  const status = useAuthStore((state) => state.status);
  const [open, setOpen] = useState(false);
  const [openedGeneration, setOpenedGeneration] = useState(generation);
  const visible = open && status === 'authenticated' && openedGeneration === generation;
  const isDisabled = disabled || status !== 'authenticated';
  const openModal = () => {
    setOpenedGeneration(generation);
    setOpen(true);
  };
  return <>
    {compact ? (
      <button
        className={className}
        disabled={isDisabled}
        onClick={openModal}
        type="button"
      >
        <Icon name="send" size={13} strokeWidth={1.9} />
        <span>发给同事核实</span>
      </button>
    ) : (
      <Button className={className} disabled={isDisabled} onClick={openModal}>发给同事核实</Button>
    )}
    <Modal title="发给同事核实" open={visible} footer={null} width={760} destroyOnHidden
      onCancel={() => setOpen(false)}>
      {visible ? <DeliveryComposer key={generation} text={text} attachments={attachments} /> : null}
    </Modal>
  </>;
}
