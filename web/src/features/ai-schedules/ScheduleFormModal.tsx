import { useMemo, useState } from 'react';
import { Alert, Button, Checkbox, Input, InputNumber, Modal, Radio, Select, Switch } from 'antd';
import { ApiError } from '../../api/mutator';
import type {
  AIScheduleOptionsResponse,
  AIScheduleView,
  AIScheduleWriteRequest,
  Frequency,
  RemindCondition,
  TargetType,
  UserSkillFormProperty,
  UserSkillOption,
} from './api';
import styles from './AISchedulesPage.module.css';

const WEEKDAY_OPTIONS = [
  { label: '周一', value: 1 },
  { label: '周二', value: 2 },
  { label: '周三', value: 3 },
  { label: '周四', value: 4 },
  { label: '周五', value: 5 },
  { label: '周六', value: 6 },
  { label: '周日', value: 7 },
];

const HOURS = Array.from({ length: 24 }, (_, idx) => String(idx).padStart(2, '0'));
const MINUTES = Array.from({ length: 60 }, (_, idx) => String(idx).padStart(2, '0'));

function defaultBeijingSlot(): { hour: string; minute: string; weekday: number } {
  const future = new Date(Date.now() + 2 * 60_000);
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Shanghai',
    hour: '2-digit',
    minute: '2-digit',
    weekday: 'short',
    hourCycle: 'h23',
  }).formatToParts(future);
  const byType = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  const weekdayMap: Record<string, number> = {
    Mon: 1,
    Tue: 2,
    Wed: 3,
    Thu: 4,
    Fri: 5,
    Sat: 6,
    Sun: 7,
  };
  return {
    hour: byType.hour ?? '09',
    minute: byType.minute ?? '00',
    weekday: weekdayMap[byType.weekday ?? 'Mon'] ?? 1,
  };
}

function initialSkillInputs(schedule: AIScheduleView | null): Record<string, unknown> {
  if (schedule?.target_type !== 'user_skill') return {};
  const raw = schedule.target_config.input;
  if (typeof raw === 'object' && raw !== null && !Array.isArray(raw)) {
    return { ...(raw as Record<string, unknown>) };
  }
  return {};
}

function parseClock(runTime: string | undefined, fallback: { hour: string; minute: string }) {
  if (!runTime || !/^\d{2}:\d{2}$/.test(runTime)) return fallback;
  const [hour, minute] = runTime.split(':');
  return { hour: hour ?? fallback.hour, minute: minute ?? fallback.minute };
}

function isIsoDate(text: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(text)) return false;
  const [y, m, d] = text.split('-').map(Number);
  if (y === undefined || m === undefined || d === undefined) return false;
  const parsed = new Date(Date.UTC(y, m - 1, d));
  return (
    parsed.getUTCFullYear() === y &&
    parsed.getUTCMonth() === m - 1 &&
    parsed.getUTCDate() === d
  );
}

function arrayLimitHint(prop: UserSkillFormProperty): string {
  const minItems = typeof prop.minItems === 'number' ? prop.minItems : undefined;
  const maxItems = typeof prop.maxItems === 'number' ? prop.maxItems : undefined;
  if (minItems !== undefined && minItems > 1 && maxItems !== undefined) {
    return `，需填 ${minItems} 至 ${maxItems} 项`;
  }
  if (maxItems !== undefined) return `，最多 ${maxItems} 项`;
  if (minItems !== undefined && minItems >= 1) return `，至少 ${minItems} 项`;
  return '';
}

function isSkillValueValid(value: unknown, prop: UserSkillFormProperty): boolean {
  if (Array.isArray(prop.enum) && !prop.enum.some((choice) => Object.is(choice, value))) {
    return false;
  }
  if (prop.type === 'boolean') return typeof value === 'boolean';
  if (prop.type === 'integer' || prop.type === 'number') {
    if (typeof value !== 'number' || !Number.isFinite(value)) return false;
    if (prop.type === 'integer' && !Number.isInteger(value)) return false;
    if (typeof prop.minimum === 'number' && value < prop.minimum) return false;
    if (typeof prop.maximum === 'number' && value > prop.maximum) return false;
    return true;
  }
  if (prop.type === 'array') {
    if (!Array.isArray(value)) return false;
    if (typeof prop.minItems === 'number' && value.length < prop.minItems) return false;
    if (typeof prop.maxItems === 'number' && value.length > prop.maxItems) return false;
    const itemSchema = prop.items;
    return value.every((item) =>
      itemSchema !== undefined
        ? isSkillValueValid(item, itemSchema)
        : typeof item === 'string' && item.trim().length > 0,
    );
  }
  if (prop.type === 'string' || prop.type === undefined) {
    if (typeof value !== 'string') return false;
    if (typeof prop.minLength === 'number' && value.length < prop.minLength) return false;
    if (typeof prop.maxLength === 'number' && value.length > prop.maxLength) return false;
    if (prop.format === 'date' && !isIsoDate(value)) return false;
    if (typeof prop.pattern === 'string') {
      try {
        if (!new RegExp(prop.pattern).test(value)) return false;
      } catch {
        // Ignore non-ECMA regex patterns on client; backend Draft202012Validator enforces them.
      }
    }
    return true;
  }
  return true;
}

function SkillInputFields({
  skill,
  values,
  onChange,
  disabled,
}: {
  skill: UserSkillOption;
  values: Record<string, unknown>;
  onChange: (key: string, value: unknown) => void;
  disabled: boolean;
}) {
  const entries = Object.entries(skill.form.schema.properties ?? {});
  if (entries.length === 0) return null;
  const required = new Set(skill.form.schema.required ?? []);
  return (
    <div className={styles.subBox}>
      <span className={styles.fieldHint}>查询填写项</span>
      {entries.map(([key, prop]: [string, UserSkillFormProperty]) => {
        const label = skill.form.labels[key] ?? key;
        const isReq = required.has(key);
        const current = values[key];
        const hasValue =
          current !== undefined &&
          current !== null &&
          !(typeof current === 'string' && current.trim() === '') &&
          !(Array.isArray(current) && current.length === 0);
        const normalizedCurrent = typeof current === 'string' ? current.trim() : current;
        const staleInvalid = hasValue && !isSkillValueValid(normalizedCurrent, prop);
        const choices = Array.isArray(prop.enum) ? prop.enum : null;
        return (
          <div className={styles.field} key={key}>
            <label className={styles.fieldLabel} htmlFor={`ai-sched-skill-${key}`}>
              {label}
              {isReq ? ' *' : ''}
            </label>
            {choices !== null ? (
              <Select
                allowClear={!isReq}
                disabled={disabled}
                id={`ai-sched-skill-${key}`}
                onChange={(val) => onChange(key, val === undefined ? undefined : val)}
                options={choices.map((item) => ({ label: String(item), value: item }))}
                placeholder={`请选择${label}`}
                status={staleInvalid ? 'error' : undefined}
                value={hasValue && !staleInvalid ? current : undefined}
              />
            ) : prop.type === 'boolean' ? (
              <Select
                allowClear={!isReq}
                disabled={disabled}
                id={`ai-sched-skill-${key}`}
                onChange={(val: boolean | undefined) => onChange(key, val)}
                options={[
                  { label: '是', value: true },
                  { label: '否', value: false },
                ]}
                placeholder={`请选择${label}`}
                status={staleInvalid ? 'error' : undefined}
                value={typeof current === 'boolean' ? current : undefined}
              />
            ) : prop.type === 'integer' || prop.type === 'number' ? (
              <InputNumber
                disabled={disabled}
                id={`ai-sched-skill-${key}`}
                max={prop.maximum}
                min={prop.minimum}
                onChange={(val) => onChange(key, val)}
                precision={prop.type === 'integer' ? 0 : undefined}
                status={staleInvalid ? 'error' : undefined}
                style={{ width: '100%' }}
                value={typeof current === 'number' ? current : undefined}
              />
            ) : prop.type === 'array' ? (
              <Select<string[]>
                disabled={disabled}
                id={`ai-sched-skill-${key}`}
                mode="tags"
                notFoundContent={null}
                onChange={(next) => {
                  const cleaned = Array.from(
                    new Set(next.map((item) => item.trim()).filter((item) => item.length > 0)),
                  );
                  onChange(key, cleaned.length > 0 ? cleaned : undefined);
                }}
                placeholder={prop.description ?? `输入后回车，可填多个${arrayLimitHint(prop)}`}
                status={staleInvalid ? 'error' : undefined}
                style={{ width: '100%' }}
                tokenSeparators={[',', '，', '、', '\n', ' ']}
                value={
                  Array.isArray(current)
                    ? current.filter((item): item is string => typeof item === 'string')
                    : []
                }
              />
            ) : (
              <Input
                disabled={disabled}
                id={`ai-sched-skill-${key}`}
                maxLength={prop.maxLength ?? 120}
                onChange={(event) => onChange(key, event.target.value)}
                placeholder={prop.description ?? `请输入${label}`}
                status={staleInvalid ? 'error' : undefined}
                value={typeof current === 'string' ? current : ''}
              />
            )}
            {staleInvalid ? (
              <span className={styles.fieldHint}>
                当前值不符合此版本要求，请重新填写或选择。
              </span>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

export interface ScheduleFormModalProps {
  editing: AIScheduleView | null;
  options: AIScheduleOptionsResponse | undefined;
  optionsLoading: boolean;
  optionsError: boolean;
  paused: boolean;
  onRetryOptions: () => void;
  saving: boolean;
  onCancel: () => void;
  onSubmit: (body: AIScheduleWriteRequest) => Promise<void>;
}

export function ScheduleFormModal({
  editing,
  options,
  optionsLoading,
  optionsError,
  paused,
  onRetryOptions,
  saving,
  onCancel,
  onSubmit,
}: ScheduleFormModalProps) {
  const slot = useMemo(defaultBeijingSlot, []);
  const initialClock = parseClock(editing?.run_time, slot);
  const originalSkillId =
    editing?.target_type === 'user_skill' && typeof editing.target_config.skill_id === 'string'
      ? editing.target_config.skill_id
      : undefined;
  const originalSkillVersion =
    editing?.target_type === 'user_skill' && typeof editing.target_config.skill_version === 'number'
      ? editing.target_config.skill_version
      : undefined;

  const [name, setName] = useState(editing?.name ?? '');
  const [enabled, setEnabled] = useState(editing?.enabled ?? true);
  const [frequency, setFrequency] = useState<Frequency>(editing?.frequency ?? 'weekly');
  const [weekdays, setWeekdays] = useState<number[]>(
    editing?.frequency === 'weekly' && editing.weekdays.length > 0
      ? editing.weekdays
      : [slot.weekday],
  );
  const [hour, setHour] = useState(initialClock.hour);
  const [minute, setMinute] = useState(initialClock.minute);
  const [targetType, setTargetType] = useState<TargetType>(
    editing?.target_type ?? 'work_dispatch_progress',
  );
  const [keyword, setKeyword] = useState(
    editing?.target_type === 'work_dispatch_progress' &&
      typeof editing.target_config.keyword === 'string'
      ? editing.target_config.keyword
      : '',
  );
  const [unit, setUnit] = useState(
    editing?.target_type === 'zhzx_duty_status' && typeof editing.target_config.unit === 'string'
      ? editing.target_config.unit
      : '',
  );
  const [skillId, setSkillId] = useState<string | undefined>(
    originalSkillId ?? (editing === null ? options?.user_skills[0]?.skill_id : undefined),
  );
  const [skillInputs, setSkillInputs] = useState<Record<string, unknown>>(() =>
    initialSkillInputs(editing),
  );
  const [remindCondition, setRemindCondition] = useState<RemindCondition>(
    editing?.remind_condition ?? 'on_issue',
  );
  const [notifyInApp, setNotifyInApp] = useState(editing?.notify_in_app ?? true);
  const [notifyIm, setNotifyIm] = useState(editing?.notify_im ?? false);
  const [imRecipientId, setImRecipientId] = useState<string | undefined>(
    editing?.im_recipient_ai_user_id ?? options?.im_recipients[0]?.ai_user_id,
  );
  const [actionConfirmed, setActionConfirmed] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);

  const userSkills = options?.user_skills ?? [];
  const imRecipients = options?.im_recipients ?? [];
  const zhzxAvailable = options?.zhzx_available ?? false;
  const imAvailable = options?.im_available ?? false;
  const imSelectable = imAvailable && imRecipients.length > 0;

  const selectedSkill = userSkills.find((item) => item.skill_id === skillId) ?? null;
  const originalSkillMissing =
    !optionsLoading &&
    !optionsError &&
    targetType === 'user_skill' &&
    originalSkillId !== undefined &&
    skillId === originalSkillId &&
    selectedSkill === null;
  const updatedSkill =
    selectedSkill !== null &&
    originalSkillId !== undefined &&
    selectedSkill.skill_id === originalSkillId &&
    originalSkillVersion !== undefined &&
    originalSkillVersion !== selectedSkill.current_version
      ? selectedSkill
      : null;

  const selectedRecipientValid =
    imRecipientId !== undefined &&
    imRecipients.some((person) => person.ai_user_id === imRecipientId);
  const staleImRecipient =
    !optionsLoading && !optionsError && notifyIm && (!imSelectable || !selectedRecipientValid);

  const handleClose = () => {
    if (!saving) onCancel();
  };

  const validateAndSubmit = async () => {
    setErrorText(null);
    const trimmedName = name.trim();
    if (!trimmedName) {
      setErrorText('请填写规则名称。');
      return;
    }
    const normalizedDays =
      frequency === 'daily'
        ? [1, 2, 3, 4, 5, 6, 7]
        : [...new Set(weekdays)].sort((a, b) => a - b);
    if (frequency === 'weekly' && normalizedDays.length === 0) {
      setErrorText('每周执行时请至少选择一个星期。');
      return;
    }

    let targetConfig: Record<string, unknown>;
    if (targetType === 'work_dispatch_progress') {
      targetConfig = { keyword: keyword.trim() };
    } else if (targetType === 'zhzx_duty_status') {
      targetConfig = { unit: unit.trim() };
    } else {
      if (selectedSkill === null) {
        setErrorText('请选择一个当前可用的个人查询功能。');
        return;
      }
      const properties = selectedSkill.form.schema.properties ?? {};
      const requiredKeys = selectedSkill.form.schema.required ?? [];
      const cleanedInput: Record<string, unknown> = {};
      for (const [propKey, prop] of Object.entries(properties)) {
        const val = skillInputs[propKey];
        const missing =
          val === undefined ||
          val === null ||
          (typeof val === 'string' && val.trim() === '') ||
          (Array.isArray(val) && val.length === 0);
        if (missing) {
          if (requiredKeys.includes(propKey)) {
            const label = selectedSkill.form.labels[propKey] ?? propKey;
            setErrorText(`请填写「${label}」。`);
            return;
          }
          continue;
        }
        const normalized = typeof val === 'string' ? val.trim() : val;
        if (!isSkillValueValid(normalized, prop)) {
          const label = selectedSkill.form.labels[propKey] ?? propKey;
          setErrorText(`「${label}」的值不符合当前版本要求，请重新选择或填写。`);
          return;
        }
        cleanedInput[propKey] = normalized;
      }
      targetConfig = {
        skill_id: selectedSkill.skill_id,
        skill_version: selectedSkill.current_version,
        input: cleanedInput,
      };
    }

    if (!notifyInApp && !notifyIm) {
      setErrorText('请至少勾选一种提醒渠道（站内提醒或授权 IM 单聊）。');
      return;
    }
    if (notifyIm && (!imSelectable || !selectedRecipientValid)) {
      setErrorText('请先选择当前可用的授权 IM 接收人，或取消勾选 IM 单聊提醒。');
      return;
    }

    const body: AIScheduleWriteRequest = {
      name: trimmedName,
      enabled,
      frequency,
      weekdays: normalizedDays,
      run_time: `${hour}:${minute}`,
      target_type: targetType,
      target_config: targetConfig,
      remind_condition: remindCondition,
      notify_in_app: notifyInApp,
      notify_im: notifyIm,
      im_recipient_ai_user_id: notifyIm ? (imRecipientId ?? null) : null,
      action_confirmed: true,
    };
    try {
      await onSubmit(body);
    } catch (error) {
      if (error instanceof ApiError) {
        if (
          error.code === 'im_binding_changed' ||
          error.code === 'im_unconfigured' ||
          error.code === 'user_skill_unavailable' ||
          error.code === 'user_skill_changed'
        ) {
          onRetryOptions();
        }
        setErrorText(error.message || '保存失败，请稍后重试。');
      } else {
        setErrorText('保存失败，请稍后重试。');
      }
    }
  };

  if (paused) return null;

  return (
    <Modal
      closable={!saving}
      footer={[
        <Button disabled={saving} key="cancel" onClick={handleClose}>
          取消
        </Button>,
        <Button
          disabled={!actionConfirmed || optionsLoading || optionsError}
          key="submit"
          loading={saving}
          onClick={() => void validateAndSubmit()}
          type="primary"
        >
          {editing ? '保存修改' : '确认创建'}
        </Button>,
      ]}
      maskClosable={!saving}
      onCancel={handleClose}
      open
      title={editing ? '编辑定时巡检规则' : '新建定时巡检规则'}
      width={620}
    >
      <div className={styles.formGrid}>
        {optionsLoading ? (
          <Alert showIcon title="正在读取可用核查目标与提醒接收人…" type="info" />
        ) : null}
        {optionsError ? (
          <Alert
            action={
              <Button onClick={onRetryOptions} size="small">
                重试
              </Button>
            }
            showIcon
            title="可用配置项暂时无法读取，请重试后再保存。"
            type="error"
          />
        ) : null}
        {errorText !== null ? <Alert showIcon title={errorText} type="error" /> : null}

        <div className={styles.field}>
          <label className={styles.fieldLabel} htmlFor="ai-sched-name">
            规则名称
          </label>
          <Input
            disabled={saving}
            id="ai-sched-name"
            maxLength={80}
            onChange={(event) => setName(event.target.value)}
            placeholder="例如：每周五值班表填报巡检"
            value={name}
          />
        </div>

        <div className={styles.field}>
          <span className={styles.fieldLabel}>执行周期（北京时间）</span>
          <div className={styles.inlineRow}>
            <Radio.Group
              disabled={saving}
              onChange={(event) => setFrequency(event.target.value as Frequency)}
              optionType="button"
              options={[
                { label: '每日', value: 'daily' },
                { label: '每周', value: 'weekly' },
              ]}
              value={frequency}
            />
            <Select
              aria-label="执行小时"
              disabled={saving}
              onChange={setHour}
              options={HOURS.map((item) => ({ label: `${item} 时`, value: item }))}
              style={{ minWidth: 88 }}
              value={hour}
            />
            <Select
              aria-label="执行分钟"
              disabled={saving}
              onChange={setMinute}
              options={MINUTES.map((item) => ({ label: `${item} 分`, value: item }))}
              style={{ minWidth: 88 }}
              value={minute}
            />
            <span className={styles.inlineRow}>
              <Switch
                aria-label="创建后立即启用"
                checked={enabled}
                disabled={saving}
                onChange={setEnabled}
                size="small"
              />
              <span className={styles.fieldHint}>{enabled ? '启用' : '暂不启用'}</span>
            </span>
          </div>
          {frequency === 'weekly' ? (
            <Checkbox.Group
              disabled={saving}
              onChange={(vals) => setWeekdays(vals.map(Number))}
              options={WEEKDAY_OPTIONS}
              value={weekdays}
            />
          ) : null}
        </div>

        <div className={styles.field}>
          <span className={styles.fieldLabel}>核查目标（严格按本人权限只读查询）</span>
          <Radio.Group
            disabled={saving}
            onChange={(event) => setTargetType(event.target.value as TargetType)}
            value={targetType}
          >
            <div className={styles.formGrid}>
              <Radio value="work_dispatch_progress">本人交办与填报进度核查</Radio>
              <Radio disabled={!zhzxAvailable} value="zhzx_duty_status">
                指挥中心值班表与填报核查
                {!optionsLoading && !zhzxAvailable ? '（暂未配置）' : ''}
              </Radio>
              <Radio value="user_skill">「我的功能」只读查询核查</Radio>
            </div>
          </Radio.Group>

          {targetType === 'work_dispatch_progress' ? (
            <div className={styles.subBox}>
              <label className={styles.fieldLabel} htmlFor="ai-sched-keyword">
                交办标题关键词（可选）
              </label>
              <Input
                disabled={saving}
                id="ai-sched-keyword"
                maxLength={64}
                onChange={(event) => setKeyword(event.target.value)}
                placeholder="留空则核查本人全部在办交办，例如填写：值班表"
                value={keyword}
              />
              <span className={styles.fieldHint}>
                仅核查您本人发起且未办结/未撤回的交办事项，统计待回执关系数、已超期数与待验收数。
              </span>
            </div>
          ) : null}

          {targetType === 'zhzx_duty_status' ? (
            <div className={styles.subBox}>
              <label className={styles.fieldLabel} htmlFor="ai-sched-unit">
                指定单位筛选（可选）
              </label>
              <Input
                disabled={saving}
                id="ai-sched-unit"
                maxLength={64}
                onChange={(event) => setUnit(event.target.value)}
                placeholder="留空则核查本人可见范围的当日值班与填报情况"
                value={unit}
              />
              <span className={styles.fieldHint}>
                使用您本人已绑定的指挥中心账号核查当日值班安排与填报缺项；凭据失效时仅站内提醒您本人重新绑定。
              </span>
            </div>
          ) : null}

          {targetType === 'user_skill' ? (
            <div className={styles.subBox}>
              <label className={styles.fieldLabel} htmlFor="ai-sched-skill">
                选择「我的功能」
              </label>
              {originalSkillMissing ? (
                <Alert
                  showIcon
                  title="原关联的个人功能已暂停、删除或不再支持定时核查，请重新选择可用功能或更换核查目标。"
                  type="warning"
                />
              ) : null}
              {updatedSkill !== null ? (
                <Alert
                  showIcon
                  title={`该功能已更新至版本 v${updatedSkill.current_version}，请重新核对下方填写项后再保存。`}
                  type="info"
                />
              ) : null}
              {userSkills.length === 0 ? (
                <span className={styles.fieldHint}>
                  暂无可用于后台定时核查的个人功能（需先在 AI 助手中保存为「我的功能」且当前状态为可用）。
                </span>
              ) : (
                <>
                  <Select
                    disabled={saving}
                    id="ai-sched-skill"
                    onChange={(val) => {
                      setSkillId(val);
                      setSkillInputs({});
                    }}
                    options={userSkills.map((item) => ({
                      label: `${item.name}（v${item.current_version}）`,
                      value: item.skill_id,
                    }))}
                    placeholder="请选择本人可用的查询功能"
                    value={selectedSkill?.skill_id}
                  />
                  {selectedSkill ? (
                    <>
                      <span className={styles.fieldHint}>{selectedSkill.purpose}</span>
                      <SkillInputFields
                        disabled={saving}
                        onChange={(k, v) => setSkillInputs((prev) => ({ ...prev, [k]: v }))}
                        skill={selectedSkill}
                        values={skillInputs}
                      />
                    </>
                  ) : null}
                </>
              )}
            </div>
          ) : null}
        </div>

        <div className={styles.field}>
          <span className={styles.fieldLabel}>提醒触发条件</span>
          <Radio.Group
            disabled={saving}
            onChange={(event) => setRemindCondition(event.target.value as RemindCondition)}
            options={[
              { label: '仅发现待回执/缺项/异常时提醒', value: 'on_issue' },
              { label: '每次取得核查结果后发送汇总提醒', value: 'always' },
            ]}
            value={remindCondition}
          />
        </div>

        <div className={styles.field}>
          <span className={styles.fieldLabel}>提醒方式</span>
          <div className={styles.subBox}>
            <Checkbox
              checked={notifyInApp}
              disabled={saving}
              onChange={(event) => setNotifyInApp(event.target.checked)}
            >
              站内提醒通知（在本页顶部未读区展示，点击「已知悉」消掉）
            </Checkbox>

            <Checkbox
              checked={notifyIm}
              disabled={saving || (!notifyIm && !imSelectable)}
              onChange={(event) => {
                const next = event.target.checked;
                setNotifyIm(next);
                if (next && !selectedRecipientValid) {
                  setImRecipientId(imRecipients[0]?.ai_user_id);
                }
              }}
            >
              授权 IM 单聊提醒（仅限 1 对 1 私聊，严禁群发）
              {!optionsLoading && !imAvailable
                ? ' — 当前环境未启用 IM 投递'
                : !optionsLoading && imRecipients.length === 0
                  ? ' — 暂无可用授权接收人（需先完成 IM 账号绑定）'
                  : ''}
            </Checkbox>

            {staleImRecipient ? (
              <Alert
                showIcon
                title={
                  imSelectable
                    ? '原 IM 接收人当前不可用或绑定已变更，请重新选择可用接收人或取消勾选 IM 提醒。'
                    : '当前环境暂不可用 IM 提醒，请取消勾选 IM 单聊提醒后再保存。'
                }
                type="warning"
              />
            ) : null}

            {notifyIm && imSelectable ? (
              <div className={styles.field}>
                <label className={styles.fieldLabel} htmlFor="ai-sched-im-recipient">
                  IM 单聊接收人（仅限本人或已授权白名单）
                </label>
                <Select
                  disabled={saving}
                  id="ai-sched-im-recipient"
                  onChange={setImRecipientId}
                  options={imRecipients.map((person) => ({
                    label: person.is_self ? `${person.display_name}（本人）` : person.display_name,
                    value: person.ai_user_id,
                  }))}
                  placeholder="请选择接收人"
                  value={selectedRecipientValid ? imRecipientId : undefined}
                />
                <span className={styles.fieldHint}>
                  IM 仅发送固定脱敏提示文（类型、数据日期与状态），不外发规则名、人员姓名或业务正文；凭据失效仅站内提醒本人。
                </span>
              </div>
            ) : null}
          </div>
        </div>

        <div className={styles.confirmBox}>
          <Checkbox
            checked={actionConfirmed}
            disabled={saving}
            onChange={(event) => setActionConfirmed(event.target.checked)}
          >
            <span className={styles.confirmText}>
              <strong>本人确认授权：</strong>
              本定时规则仅以我本人权限执行外部只读核查，并按所选渠道发送固定脱敏提醒，不代替本人提交任何业务审批或向未授权对象群发消息。
            </span>
          </Checkbox>
        </div>
      </div>
    </Modal>
  );
}
