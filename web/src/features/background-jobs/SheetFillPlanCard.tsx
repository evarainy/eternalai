/** Sheet fill confirmation card: shows the server-validated plan in business terms; "确认填表"
 * submits the background job (same key, plan and session on every retry); the accepted job
 * or a cancellation is kept with the transcript entry, so a remounted card never offers a
 * second submission. Nothing is queued before the user confirms. */

import { useState } from 'react';
import { Alert, Button, Card, Flex, Space, Tag, Typography } from 'antd';
import type { SheetFillMapping, SheetFillPlan } from '../../contracts/sheetFillPlan';
import { randomUuid } from '../../shared/lib/randomUuid';
import { useAuthStore } from '../../stores/authStore';
import { rememberReportJob } from './reportJob';
import {
  FIELD_LABELS,
  SOURCE_LABELS,
  forgetPendingSheetFill,
  loadPendingSheetFills,
  rememberPendingSheetFill,
  sheetFillRefusalText,
  submitSheetFill,
} from './sheetFill';

const { Text, Title } = Typography;

type Phase = 'idle' | 'submitting' | 'unconfirmed' | 'refused' | 'cancelled';

interface SheetFillPlanCardProps {
  plan: SheetFillPlan;
  responseId: string;
  /** The chat session the plan was proposed in; null cannot be confirmed. */
  sessionId: string | null;
  /** /me account scope of the current login; null keeps no same-tab recovery record. */
  recoveryScope: string | null;
  /** Cancelled earlier (shared transcript state): shown as the terminal state. */
  cancelled?: boolean;
  onAccepted: (jobId: string) => void;
  /** Records the cancellation where a remounted card reads it back. */
  onCancel?: () => void;
  /** Removes a recovered card from this tab's recovery list. */
  onDismiss?: () => void;
}

function MappingLine({ mapping }: { mapping: SheetFillMapping }) {
  if (mapping.source === 'dataset') {
    const fills = mapping.fills
      .map((fill) => `「${fill.header}」列（${fill.column}）填 ${fill.field}`)
      .join('，');
    const countNote = mapping.dataset_truncated
      ? `本次已取 ${mapping.dataset_rows} 条，来源仍有更多数据`
      : `本次已取 ${mapping.dataset_rows} 条`;
    if (mapping.mode === 'append') {
      const rowCount = mapping.last_row - mapping.first_row + 1;
      const extras: string[] = [];
      if (mapping.seq_column && mapping.seq_header) {
        extras.push(`「${mapping.seq_header}」列（${mapping.seq_column}）自动编号 1–${rowCount}`);
      }
      if (mapping.replace_existing) {
        extras.push('替换示例/预置行并沿用首行样式');
      }
      if (mapping.footer_row !== undefined) {
        extras.push(`原第 ${mapping.footer_row} 行合计下移至第 ${mapping.last_row + 1} 行并自动汇总数值列`);
      }
      const extraText = extras.length > 0 ? `；${extras.join('；')}` : '';
      return (
        <li>
          <Text>
            工作表「{mapping.sheet}」第 {mapping.first_row}–{mapping.last_row} 行（按行填入 {rowCount} 行）：
            来源「{mapping.source_label}」（{countNote}）；{fills}{extraText}。
          </Text>
        </li>
      );
    }
    return (
      <li>
        <Text>
          工作表「{mapping.sheet}」第 {mapping.first_row}–{mapping.last_row} 行：
          按「{mapping.key_header}」列（{mapping.key_column}）匹配「{mapping.source_label}」（{countNote}）的 {mapping.key_field}；
          {fills}。
        </Text>
      </li>
    );
  }
  const labels = SOURCE_LABELS[mapping.source];
  const fills = mapping.fills
    .map((fill) => `「${fill.header}」列（${fill.column}）填${FIELD_LABELS[fill.field]}`)
    .join('，');
  return (
    <li>
      <Text>
        工作表「{mapping.sheet}」第 {mapping.first_row}–{mapping.last_row} 行：
        按「{mapping.key_header}」列（{mapping.key_column}）作为{labels.key}，查{labels.source}；
        {fills}。
      </Text>
    </li>
  );
}

export function SheetFillPlanCard({
  plan, responseId, sessionId, recoveryScope, cancelled = false, onAccepted, onCancel, onDismiss,
}: SheetFillPlanCardProps) {
  const [stored] = useState(() => (recoveryScope === null ? [] : loadPendingSheetFills(recoveryScope))
    .find((item) => item.responseId === responseId) ?? null);
  // Generated once per card; a retry always reuses it so the server deduplicates.
  const [idempotencyKey] = useState(() => stored?.idempotencyKey ?? randomUuid());
  const [localPhase, setPhase] = useState<Phase>(stored === null ? 'idle' : 'unconfirmed');
  const [dismissed, setDismissed] = useState(false);
  const phase: Phase = cancelled ? 'cancelled' : localPhase;
  const [refusal, setRefusal] = useState('');
  const submitSession = stored?.sessionId ?? sessionId;

  if (dismissed) return null;

  const confirm = async () => {
    if (submitSession === null) return;
    const wasUnconfirmed = phase === 'unconfirmed';
    const item = { responseId, sessionId: submitSession, idempotencyKey, plan };
    rememberPendingSheetFill(recoveryScope, item);
    setPhase('submitting');
    const generation = useAuthStore.getState().generation;
    const outcome = await submitSheetFill(item, { wasUnconfirmed });
    // The login changed while the request was in flight: this card belongs to the earlier
    // account and must not touch the current account's recovery records or transcript.
    if (useAuthStore.getState().generation !== generation) return;
    if (outcome.kind === 'accepted') {
      forgetPendingSheetFill(recoveryScope, responseId);
      rememberReportJob(recoveryScope, outcome.jobId);
      onAccepted(outcome.jobId);
      return;
    }
    if (outcome.kind === 'refused') {
      forgetPendingSheetFill(recoveryScope, responseId);
      setRefusal(
        (wasUnconfirmed || outcome.afterUnknown) && outcome.code === 'sheet_fill_dataset_expired'
          ? '本次数据快照已过期；若刚才实际已提交成功，系统会在后台继续处理，否则请重新查询后再填表。'
          : sheetFillRefusalText(outcome.code),
      );
      setPhase('refused');
      return;
    }
    setPhase('unconfirmed');
  };

  const hasDocument = plan.mappings.some((mapping) => mapping.source === 'document');
  const hasLookup = plan.mappings.some((mapping) => mapping.source !== 'dataset' || mapping.mode === 'lookup');
  const hasReplace = plan.mappings.some(
    (mapping) => mapping.source === 'dataset' && mapping.mode === 'append' && mapping.replace_existing === true,
  );

  return (
    <Card aria-label="填表确认" size="small">
      <Flex align="center" justify="space-between" gap={12} wrap>
        <Space wrap>
          <Title level={5} style={{ margin: 0 }}>填表确认</Title>
          {phase === 'cancelled' ? <Tag>已取消</Tag> : null}
          {phase === 'unconfirmed' ? <Tag color="orange">提交结果未确认</Tag> : null}
        </Space>
        {phase === 'refused' ? (
          <Button onClick={onDismiss ?? (() => setDismissed(true))}>移除</Button>
        ) : null}
      </Flex>
      <p><Text>文件：{plan.filename}</Text></p>
      <ul>
        {plan.mappings.map((mapping) => <MappingLine key={mapping.sheet} mapping={mapping} />)}
      </ul>
      {plan.skipped_sheets.length > 0 ? (
        <p><Text>这次不填的工作表：{plan.skipped_sheets.map((sheet) => `「${sheet}」`).join('、')}。</Text></p>
      ) : null}
      <p>
        <Text type="secondary">
          {hasReplace ? '按方案替换示例/预置行，其余已有内容不会覆盖；' : '只填写空白格，已有内容不会覆盖；'}
          {hasLookup ? '按键匹配时，匹配列为空的行会跳过；' : ''}
          查不到或字段为空时写入标注并标浅黄色。
          {hasDocument ? '文档问答只填写文档原文。' : ''}
          结果另存为新文件，原表不变。
        </Text>
      </p>
      {phase === 'idle' || phase === 'submitting' ? (
        <Space>
          <Button type="primary" loading={phase === 'submitting'}
            disabled={phase === 'submitting' || submitSession === null}
            onClick={() => void confirm()}>
            确认填表
          </Button>
          <Button disabled={phase === 'submitting'} onClick={onCancel ?? (() => setPhase('cancelled'))}>
            取消
          </Button>
        </Space>
      ) : null}
      {phase === 'unconfirmed' ? (
        <Alert type="warning" showIcon title="填表任务提交结果未确认，可以重试，不会重复填写"
          action={<Button size="small" onClick={() => void confirm()}>重试</Button>} />
      ) : null}
      {phase === 'refused' ? <Alert type="error" showIcon title={refusal} /> : null}
      {phase === 'cancelled' ? <p>已取消，未提交填表。</p> : null}
    </Card>
  );
}
