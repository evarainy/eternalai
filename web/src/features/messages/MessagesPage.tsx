import { useEffect, useState } from 'react';
import { Alert, Button, Drawer } from 'antd';
import { Link, useLocation, useSearchParams } from 'react-router-dom';
import { ApiError } from '../../api/mutator';
import { isRecord } from '../../contracts/runtimeProjection';
import { PlaceholderPage } from '../../shared/ui/PlaceholderPage';
import { useAuthStore } from '../../stores/authStore';
import { useDraftSession } from '../../stores/sessionDraftStore';
import { readJob } from '../../api/selfCheck';
import { checkFileArtifactAccess } from '../../api/chatUpload';
import { DeliveryComposer, type LockedDeliveryAttachment } from './DeliveryComposer';
import { DeliveryPanel } from './DeliveryPanel';
import { PersonalAgentPanel } from './PersonalAgentPanel';
import { DELIVERY_STATE_LABELS, deliveryError, deliveryTime, readDeliveries } from './deliveryApi';
import type { DeliveryView } from './deliveryApi';
import { BroadcastDrawer } from './im/BroadcastDrawer';
import { ImWorkspace } from './im/ImWorkspace';
import styles from './delivery.module.css';

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function DeliveryWorkspace() {
  const generation = useAuthStore((state) => state.generation);
  const [params] = useSearchParams();
  const selected = params.get('delivery') || null;
  const locationState: unknown = useLocation().state;
  const viewerRole = isRecord(locationState) ? locationState.deliveryViewerRole : null;
  const expectedRole = viewerRole === 'initiator' || viewerRole === 'recipient' ? viewerRole : undefined;
  const [items, setItems] = useState<DeliveryView[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let live = true;
    setBusy(true);
    setError(null);
    void readDeliveries().then((result) => {
      if (live && useAuthStore.getState().generation === generation) setItems(result.items);
    }).catch((failure: unknown) => {
      if (live && useAuthStore.getState().generation === generation) setError(deliveryError(failure));
    }).finally(() => {
      if (live && useAuthStore.getState().generation === generation) setBusy(false);
    });
    return () => { live = false; };
  }, [generation, revision]);

  return <section className={styles.workspace}>
    <Button loading={busy} onClick={() => setRevision((value) => value + 1)}>刷新送核记录</Button>
    <p>从 Chat 的附件区或 AI 助手结果选择“发给同事核实”，在这里查看原发送结果与本人回执。</p>
    {error ? <Alert type="warning" showIcon title={error} /> : null}
    <div className={styles.columns}>
      <nav aria-label="文字送核记录">
        {items.length === 0 && error === null ? <p>{busy ? '正在读取送核记录。' : '还没有可查看的送核记录。'}</p> : null}
        <ul className={styles.list}>{items.map((item) => <li key={item.delivery_id}>
          <Link to={`/messages?delivery=${encodeURIComponent(item.delivery_id)}`} aria-current={selected === item.delivery_id ? 'true' : undefined}>
            {item.viewer_role === 'initiator' ? `发给 ${item.recipient_ai_user_id}` : `来自 ${item.initiator_ai_user_id}`}
            <small>{DELIVERY_STATE_LABELS[item.state]} · {deliveryTime(item.created_at)}</small>
          </Link>
        </li>)}</ul>
      </nav>
      {selected ? <DeliveryPanel key={`${generation}/${selected}/${expectedRole ?? ''}`}
        deliveryId={selected} expectedRole={expectedRole} /> : <p>选择一条记录查看原卡片与核实结果。</p>}
    </div>
  </section>;
}

function DeliveryPrepareWorkspace() {
  const generation = useAuthStore((state) => state.generation);
  const [params] = useSearchParams();
  const hasArtifactParam = params.has('artifact');
  const rawArtifact = params.get('artifact')?.trim() ?? '';
  const hasJobParam = params.has('job');
  const rawJob = params.get('job')?.trim() ?? '';
  const artifactValid = UUID_PATTERN.test(rawArtifact);
  const jobValid = !hasJobParam || UUID_PATTERN.test(rawJob);
  const artifactId = artifactValid ? rawArtifact.toLowerCase() : null;
  const jobId = hasJobParam && jobValid ? rawJob.toLowerCase() : null;
  const [revision, setRevision] = useState(0);
  const [state, setState] = useState<
    | { kind: 'text_only' }
    | { kind: 'checking' }
    | { kind: 'ready'; attachment: LockedDeliveryAttachment }
    | { kind: 'unavailable'; message: string; retryable: boolean }
  >(() => {
    if (!hasArtifactParam) {
      return hasJobParam
        ? { kind: 'unavailable', message: '缺少原报告附件标识，无法继续准备送核。', retryable: false }
        : { kind: 'text_only' };
    }
    if (!artifactValid || !jobValid) {
      return { kind: 'unavailable', message: '原报告附件或任务标识无效，无法打开送核准备。', retryable: false };
    }
    return { kind: 'checking' };
  });

  useEffect(() => {
    if (!hasArtifactParam) {
      setState(
        hasJobParam
          ? { kind: 'unavailable', message: '缺少原报告附件标识，无法继续准备送核。', retryable: false }
          : { kind: 'text_only' },
      );
      return;
    }
    if (artifactId === null || !jobValid) {
      setState({ kind: 'unavailable', message: '原报告附件或任务标识无效，无法打开送核准备。', retryable: false });
      return;
    }
    const controller = new AbortController();
    let live = true;
    setState({ kind: 'checking' });
    const verify = async () => {
      if (jobId !== null) {
        try {
          const job = await readJob(jobId);
          if (!live || useAuthStore.getState().generation !== generation) return;
          const summary = isRecord(job.result_summary) ? job.result_summary : null;
          const summaryArtifact = typeof summary?.artifact_id === 'string'
            ? summary.artifact_id.toLowerCase() : null;
          if (
            job.job_id.toLowerCase() !== jobId ||
            job.status !== 'succeeded' ||
            summary?.verified === false ||
            summaryArtifact !== artifactId
          ) {
            setState({
              kind: 'unavailable',
              message: '原报告任务未成功或与所选原件标识不匹配，无法用于送核准备。',
              retryable: false,
            });
            return;
          }
        } catch (error) {
          if (!live || useAuthStore.getState().generation !== generation) return;
          const missing = error instanceof ApiError && (error.status === 404 || error.status === 403);
          setState({
            kind: 'unavailable',
            message: missing
              ? '未找到该原报告任务或当前账号无权使用，无法继续送核。'
              : '暂时无法核验原报告任务状态，请稍后重试。',
            retryable: !missing,
          });
          return;
        }
      }
      try {
        const access = await checkFileArtifactAccess(artifactId, controller.signal);
        if (!live || useAuthStore.getState().generation !== generation) return;
        if (!access.ok) {
          setState({
            kind: 'unavailable',
            message: access.message,
            retryable: access.reason === 'unavailable',
          });
          return;
        }
        setState({
          kind: 'ready',
          attachment: {
            artifact_id: artifactId,
            filename: access.filename ?? `原报告附件 (${artifactId.slice(0, 8)})`,
            ...(jobId === null ? {} : { job_id: jobId }),
          },
        });
      } catch {
        // Aborted on unmount / generation switch.
      }
    };
    void verify();
    return () => {
      live = false;
      controller.abort();
    };
  }, [generation, hasArtifactParam, hasJobParam, artifactId, jobId, jobValid, revision]);

  return (
    <section className={styles.workspace} aria-label="准备送核">
      {state.kind === 'checking' ? (
        <p role="status">正在核验原报告附件归属与有效期…</p>
      ) : null}
      {state.kind === 'unavailable' ? (
        <Alert
          type="warning"
          showIcon
          title={state.message}
          action={state.retryable ? (
            <Button size="small" onClick={() => setRevision((value) => value + 1)}>重新核验</Button>
          ) : undefined}
        />
      ) : null}
      {state.kind === 'ready' ? (
        <DeliveryComposer
          key={`${generation}/${state.attachment.artifact_id}`}
          text=""
          lockedAttachment={state.attachment}
        />
      ) : null}
      {state.kind === 'text_only' ? (
        <DeliveryComposer key={`${generation}/text-prepare`} text="" />
      ) : null}
    </section>
  );
}

/**
 * 消息页（FE_PLAN §4.2）：自建 IM 区。数据与接收器挂在 AppShell 的登录生命周期上（`useImLifecycle`），
 * 这里只负责呈现；按 auth generation 重新挂载，换身份时输入框里的上传随卸载中止。
 * 送核记录（`?delivery=`）、准备送核（`?prepare_delivery=`）与个人助手（`?assistant=`）按需在抽屉中打开。
 */
export default function MessagesPage() {
  const status = useAuthStore((state) => state.status);
  const generation = useAuthStore((state) => state.generation);
  const draftSession = useDraftSession();
  const [params, setParams] = useSearchParams();

  if (status !== 'authenticated') {
    return (
      <PlaceholderPage
        title="消息"
        icon="mail"
        reason="消息尚未启用，或当前登录状态还未确认。"
        nextStep="OA 里的通知和待办，请照原来的方式直接去 OA 查看。"
        actions={[{ label: '去工作事项', to: '/work-objects' }]}
      />
    );
  }
  const assistantParam = params.get('assistant')?.trim() ?? '';
  const assistantOpen = params.has('assistant');
  const assistantIdValid = assistantParam === '' || assistantParam === '1' || UUID_PATTERN.test(assistantParam);
  const targetAgentId = UUID_PATTERN.test(assistantParam) ? assistantParam.toLowerCase() : null;
  const broadcastOpen = params.has('broadcast');
  const broadcastParam = params.get('broadcast')?.trim() ?? '';

  return (
    <>
      <ImWorkspace key={generation} />
      {broadcastOpen ? (
        <BroadcastDrawer
          draftId={broadcastParam || null}
          key={`${generation}/${draftSession?.revision ?? 0}/${broadcastParam}`}
          onClose={() => setParams((current) => {
            const next = new URLSearchParams(current);
            next.delete('broadcast');
            return next;
          })}
          open
        />
      ) : null}
      <Drawer
        destroyOnHidden
        onClose={() => setParams((current) => {
          const next = new URLSearchParams(current);
          next.delete('delivery');
          return next;
        })}
        open={params.has('delivery')}
        size="large"
        title="送核记录"
      >
        <DeliveryWorkspace key={generation} />
      </Drawer>
      <Drawer
        destroyOnHidden
        onClose={() => setParams((current) => {
          const next = new URLSearchParams(current);
          next.delete('prepare_delivery');
          next.delete('artifact');
          next.delete('job');
          return next;
        })}
        open={params.has('prepare_delivery')}
        size="large"
        title="准备送核"
      >
        <DeliveryPrepareWorkspace key={`${generation}/${params.get('artifact') ?? ''}/${params.get('job') ?? ''}`} />
      </Drawer>
      <Drawer
        destroyOnHidden
        onClose={() => setParams((current) => {
          const next = new URLSearchParams(current);
          next.delete('assistant');
          return next;
        })}
        open={assistantOpen}
        size="large"
        title="个人助手"
      >
        {assistantIdValid ? (
          <PersonalAgentPanel
            key={`${generation}/${targetAgentId ?? 'default'}`}
            targetAgentId={targetAgentId}
          />
        ) : (
          <Alert type="warning" showIcon title="个人助手标识无效，无法定位对应助手。" />
        )}
      </Drawer>
    </>
  );
}
