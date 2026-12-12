/** 通用功能运行面板：供「我的功能」与「功能广场」共用。 */

import { useState, type ReactNode } from 'react';
import { Alert, Button, Space } from 'antd';
import type { UserSkillForm, UserSkillPayload } from '../../contracts/userSkill';
import { useAIDockStore } from '../../stores/aiDockStore';
import { FormFields, UserSkillCard } from './UserSkillCard';
import { skillErrorText } from './skillState';
import styles from './MySkills.module.css';

export type RenderExportJob = (jobId: string, onDismiss: () => void) => ReactNode;

export interface SkillRunPanelProps {
  skillId: string;
  version: number;
  form: UserSkillForm;
  onRun: (sessionId: string, input: Record<string, unknown>) => Promise<{ user_skill: UserSkillPayload }>;
  onClose?: () => void;
  onRunError?: (error: unknown) => void;
  renderExportJob?: RenderExportJob;
}

export function SkillRunPanel({
  skillId,
  version,
  form,
  onRun,
  onClose,
  onRunError,
  renderExportJob,
}: SkillRunPanelProps) {
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [payload, setPayload] = useState<UserSkillPayload | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [runCount, setRunCount] = useState(0);
  const [exportJobId, setExportJobId] = useState<string | null>(null);
  const hasFields = Object.keys(form.schema.properties ?? {}).length > 0;

  const run = async () => {
    setBusy(true);
    setNotice('');
    try {
      const session = useAIDockStore.getState().ensureSession();
      const response = await onRun(session, values);
      setSessionId(session);
      setPayload(response.user_skill);
      setRunCount((count) => count + 1);
    } catch (error) {
      setNotice(skillErrorText(error));
      onRunError?.(error);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={styles.panel}>
      {hasFields ? (
        <FormFields
          form={form}
          values={values}
          onChange={(name, value) => setValues((old) => ({ ...old, [name]: value }))}
        />
      ) : null}
      <Space style={{ marginTop: 8 }}>
        <Button type="primary" size="small" loading={busy} onClick={() => void run()}>
          开始查询
        </Button>
        {onClose ? (
          <Button size="small" disabled={busy} onClick={onClose}>
            收起
          </Button>
        ) : null}
      </Space>
      {notice ? <Alert style={{ marginTop: 8 }} type="warning" showIcon title={notice} /> : null}
      {payload !== null ? (
        <div className={styles.panel}>
          <UserSkillCard
            key={`${skillId}/${version}/${runCount}`}
            payload={payload}
            sessionId={sessionId}
            onExportAccepted={renderExportJob ? setExportJobId : undefined}
          />
        </div>
      ) : null}
      {exportJobId !== null && renderExportJob ? (
        <div className={styles.panel}>
          {renderExportJob(exportJobId, () => setExportJobId(null))}
        </div>
      ) : null}
    </div>
  );
}
