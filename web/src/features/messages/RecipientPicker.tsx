import { useMemo, useState } from 'react';
import { Input, Select } from 'antd';
import { resolveRecipient } from './personalAgentApi';
import type { AgentRecipient, ResolvedPerson } from './personalAgentApi';
import { useImStore } from './zulip/imStore';
import styles from './personalAgent.module.css';

const zhCollator = new Intl.Collator('zh-CN');

interface RecipientPickerProps {
  idPrefix: string;
  label: string;
  recipients: AgentRecipient[];
  value?: string;
  onChange: (aiUserId: string | undefined) => void;
  disabled?: boolean;
  loading?: boolean;
}

export function RecipientPicker({
  idPrefix,
  label,
  recipients,
  value,
  onChange,
  disabled = false,
  loading = false,
}: RecipientPickerProps) {
  const imState = useImStore();
  const [department, setDepartment] = useState<string | undefined>(undefined);
  const [keyword, setKeyword] = useState('');

  const resolved = useMemo(() => {
    const byId = new Map<string, ResolvedPerson>();
    for (const recipient of recipients) {
      if (!byId.has(recipient.ai_user_id)) {
        byId.set(recipient.ai_user_id, resolveRecipient(recipient, imState));
      }
    }
    return [...byId.values()].sort((a, b) => zhCollator.compare(a.name, b.name));
  }, [recipients, imState]);

  const departmentOptions = useMemo(() => {
    const names = new Set<string>();
    for (const person of resolved) {
      for (const dept of person.departments) names.add(dept);
    }
    return [...names]
      .sort((a, b) => zhCollator.compare(a, b))
      .map((name) => ({ value: name, label: name }));
  }, [resolved]);

  const normalizedKeyword = keyword.trim().toLowerCase();

  const filtered = useMemo(() => resolved.filter((person) => {
    if (department !== undefined && !person.departments.includes(department)) return false;
    if (normalizedKeyword.length > 0 && !person.searchText.includes(normalizedKeyword)) return false;
    return true;
  }), [resolved, department, normalizedKeyword]);

  const selectOptions = useMemo(() => {
    const base = filtered.map((person) => ({ value: person.aiUserId, label: person.label }));
    if (value !== undefined && !filtered.some((person) => person.aiUserId === value)) {
      const selected = resolved.find((person) => person.aiUserId === value);
      if (selected) {
        return [{ value: selected.aiUserId, label: `${selected.label}（当前已选）` }, ...base];
      }
    }
    return base;
  }, [filtered, resolved, value]);

  const isFiltered = department !== undefined || normalizedKeyword.length > 0;

  return (
    <div className={styles.picker}>
      <div className={styles.pickerFilters}>
        <div className={styles.field}>
          <label htmlFor={`${idPrefix}-dept`}>按部门筛选</label>
          <Select
            id={`${idPrefix}-dept`}
            allowClear
            disabled={disabled || departmentOptions.length === 0}
            placeholder={departmentOptions.length > 0 ? '全部部门' : '暂无部门信息'}
            value={department}
            onChange={(next) => setDepartment(next || undefined)}
            options={departmentOptions}
          />
        </div>
        <div className={styles.field}>
          <label htmlFor={`${idPrefix}-search`}>搜索同事</label>
          <Input
            id={`${idPrefix}-search`}
            allowClear
            disabled={disabled}
            placeholder="按姓名、部门或职务搜索"
            value={keyword}
            onChange={(event) => setKeyword(event.target.value)}
          />
        </div>
      </div>
      <div className={styles.field}>
        <label htmlFor={`${idPrefix}-select`}>{label}</label>
        <Select
          id={`${idPrefix}-select`}
          allowClear
          showSearch={{ optionFilterProp: 'label' }}
          disabled={disabled}
          loading={loading}
          value={value}
          placeholder={recipients.length === 0 ? '暂无可选同事' : `请选择同事（当前 ${filtered.length} 人）`}
          notFoundContent={recipients.length === 0 ? '暂无已核验 IM 身份的可选同事' : '当前筛选条件下没有匹配的同事'}
          onChange={(next) => onChange(next || undefined)}
          options={selectOptions}
        />
      </div>
      {loading && recipients.length === 0 ? (
        <p className={styles.hint} role="status">正在读取可选同事…</p>
      ) : recipients.length === 0 ? (
        <p className={styles.hint}>暂无已核验 IM 身份的可选同事，请联系维护人员确认同事的 IM 绑定。</p>
      ) : filtered.length === 0 ? (
        <p className={styles.hint}>当前筛选条件下没有匹配的同事，可清空搜索关键词或切换部门。</p>
      ) : isFiltered ? (
        <p className={styles.hint}>已筛选出 {filtered.length} / {resolved.length} 位同事。</p>
      ) : null}
    </div>
  );
}
