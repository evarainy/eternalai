/** 通用功能运行面板：供「我的功能」与「功能广场」共用。 */

import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Alert, Button } from 'antd';
import { currentIdentityPending, useIdentityPending } from '../../app/identity';
import type { UserSkillForm, UserSkillNeedsInput, UserSkillPayload } from '../../contracts/userSkill';
import { useAIDockStore } from '../../stores/aiDockStore';
import { FormFields, UserSkillCard } from './UserSkillCard';
import { skillErrorText } from './skillState';
import styles from './MySkills.module.css';

export type RenderExportJob = (jobId: string, onDismiss: () => void) => ReactNode;

export interface SkillRunPanelProps {
  form: UserSkillForm;
  onRun: (sessionId: string, input: Record<string, unknown>) => Promise<{ user_skill: UserSkillPayload }>;
  onRunError?: (error: unknown) => void;
  onBusyChange?: (busy: boolean) => void;
  renderExportJob?: RenderExportJob;
}

function needsInputNotice(payload: UserSkillNeedsInput): string {
  if (payload.notice_label) return payload.notice_label;
  const labels = payload.missing
    .map((key) => payload.form.labels[key])
    .filter((label): label is string => typeof label === 'string' && label.length > 0);
  return labels.length > 0
    ? `请先填写完整必填项：${labels.join('、')}。`
    : '请先填写完整必填项后再查询。';
}

export function SkillRunPanel({
  form,
  onRun,
  onRunError,
  onBusyChange,
  renderExportJob,
}: SkillRunPanelProps) {
  const identityPending = useIdentityPending() !== null;
  const [activeForm, setActiveForm] = useState<UserSkillForm>(form);
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [payload, setPayload] = useState<UserSkillPayload | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [activeRunSeq, setActiveRunSeq] = useState(0);
  const [exportJob, setExportJob] = useState<{ seq: number; jobId: string } | null>(null);
  const runSeqRef = useRef(0);
  const mountedRef = useRef(true);
  const hasFields = Object.keys(activeForm.schema.properties ?? {}).length > 0;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      onBusyChange?.(false);
    };
  }, [onBusyChange]);

  const run = async () => {
    if (currentIdentityPending() !== null) return;
    const seq = runSeqRef.current + 1;
    runSeqRef.current = seq;
    setBusy(true);
    onBusyChange?.(true);
    setNotice('');
    setExportJob(null);
    try {
      const session = useAIDockStore.getState().ensureSession();
      const response = await onRun(session, values);
      if (!mountedRef.current || runSeqRef.current !== seq) return;
      if (response.user_skill.kind === 'needs_input') {
        setActiveForm(response.user_skill.form);
        const prefill = response.user_skill.form.prefill;
        if (prefill) {
          setValues((old) => {
            const next = { ...old };
            for (const [key, value] of Object.entries(prefill)) {
              if (next[key] === undefined || next[key] === '') next[key] = value;
            }
            return next;
          });
        }
        setPayload(null);
        setNotice(needsInputNotice(response.user_skill));
        return;
      }
      setSessionId(session);
      setActiveRunSeq(seq);
      setPayload(response.user_skill);
    } catch (error) {
      if (!mountedRef.current || runSeqRef.current !== seq) return;
      setNotice(skillErrorText(error));
      onRunError?.(error);
    } finally {
      if (mountedRef.current && runSeqRef.current === seq) {
        setBusy(false);
        onBusyChange?.(false);
      }
    }
  };

  const handleExportAccepted = (seq: number) => (jobId: string) => {
    if (!mountedRef.current || runSeqRef.current !== seq) return;
    setExportJob({ seq, jobId });
  };

  const activeExportJobId = exportJob !== null && exportJob.seq === activeRunSeq
    ? exportJob.jobId : null;

  return (
    <div className={styles.panel}>
      {hasFields ? (
        <FormFields
          form={activeForm}
          values={values}
          onChange={(name, value) => setValues((old) => ({ ...old, [name]: value }))}
        />
      ) : null}
      <Button
        type="primary"
        size="small"
        style={{ marginTop: 8 }}
        loading={busy}
        disabled={identityPending}
        onClick={() => void run()}
      >
        开始查询
      </Button>
      {notice ? <Alert style={{ marginTop: 8 }} type="warning" showIcon title={notice} /> : null}
      {identityPending && (payload !== null || activeExportJobId !== null) ? (
        <Alert style={{ marginTop: 8 }} type="info" showIcon title="正在核对登录身份…" />
      ) : null}
      <div hidden={identityPending}>
        {payload !== null ? (
          <div className={styles.panel}>
            <UserSkillCard
              key={activeRunSeq}
              payload={payload}
              sessionId={sessionId}
              onExportAccepted={renderExportJob ? handleExportAccepted(activeRunSeq) : undefined}
              onRunError={onRunError}
            />
          </div>
        ) : null}
        {activeExportJobId !== null && renderExportJob ? (
          <div className={styles.panel}>
            {renderExportJob(activeExportJobId, () => {
              setExportJob((current) => (current?.seq === activeRunSeq ? null : current));
            })}
          </div>
        ) : null}
      </div>
    </div>
  );
}
