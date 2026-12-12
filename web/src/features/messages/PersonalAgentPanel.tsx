import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, Modal, Select, Space, Tabs, Tag } from 'antd';
import { useAuthStore } from '../../stores/authStore';
import { DELIVERY_STATE_LABELS, deliveryTime } from './deliveryApi';
import {
  ANSWER_MODE_LABELS, formatGranteeLabel, grantAgentMaterial, grantPersonalAgentLiveQuery,
  listPersonalAgentQueryGrants, listPersonalAgentQuerySources, personalAgentError,
  publishAgentMaterial, QUERY_GRANT_STATUS_LABELS, QUERY_SOURCE_STATUS_LABELS,
  readAgentGrants, readAgentMaterials, readAgentRecipients, readAgentRequests,
  readPersonalAgents, REQUEST_STATE_LABELS, requestResultNote, revokeAgentGrant,
  revokePersonalAgentQueryGrant, SOURCE_SYSTEM_LABELS, withdrawAgentMaterial,
} from './personalAgentApi';
import type {
  AgentGrant, AgentMaterial, AgentQueryGrant, AgentQuerySource, AgentRecipient,
  AgentRequest, GrantLiveQuery, GrantMaterial, PersonalAgent, PublishMaterial,
  QueryGrantViewStatus, QuerySourceViewOwnerStatus,
} from './personalAgentApi';
import { RecipientPicker } from './RecipientPicker';
import { useImStore } from './zulip/imStore';
import styles from './personalAgent.module.css';

interface ScopePropertyRule {
  pattern?: string;
  minLength?: number;
  maxLength?: number;
}

interface ScopeFieldMeta {
  label: string;
  placeholder: string;
  hint: string;
  formatLabel: string;
  patternError: string;
}

const SCOPE_FIELD_META: Record<string, ScopeFieldMeta> = {
  fiscal_year: {
    label: '限定预算年度（选填）',
    placeholder: '例如 2026',
    hint: '填写 4 位年份数字；留空表示不额外限定年度。',
    formatLabel: '预算年度',
    patternError: '预算年度须为 4 位数字，例如 2026。',
  },
  dept: {
    label: '限定分公司名称（选填）',
    placeholder: '例如 一分公司',
    hint: '填写 1 至 32 个字符的分公司名称；留空表示不额外限定。',
    formatLabel: '分公司',
    patternError: '分公司名称格式无效，请检查后重试。',
  },
};

const SOURCE_STATUS_COLORS: Record<QuerySourceViewOwnerStatus, string> = {
  ready: 'success',
  bound: 'processing',
  session_required: 'warning',
  unbound: 'default',
  not_configured: 'default',
};

const QUERY_GRANT_STATUS_COLORS: Record<QueryGrantViewStatus, string> = {
  active: 'success',
  binding_changed: 'warning',
  expired: 'default',
  revoked: 'default',
};

type DurationPreset = '2h' | 'today' | '3d' | '7d';

const DURATION_PRESETS: Array<{ key: DurationPreset; label: string }> = [
  { key: '2h', label: '2 小时' },
  { key: 'today', label: '今日有效' },
  { key: '3d', label: '3 天' },
  { key: '7d', label: '7 天' },
];

function pad2(value: number): string {
  return String(value).padStart(2, '0');
}

function formatLocalDateTimeInput(date: Date): string {
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}T${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
}

function isPresetAvailable(preset: DurationPreset, now: Date = new Date()): boolean {
  if (preset !== 'today') return true;
  const endOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 23, 59);
  return endOfToday.getTime() > now.getTime() + 60_000;
}

function presetDeadlineValue(preset: DurationPreset): string | null {
  const now = new Date();
  if (preset === '2h') return formatLocalDateTimeInput(new Date(now.getTime() + 2 * 60 * 60 * 1000));
  if (preset === '3d') return formatLocalDateTimeInput(new Date(now.getTime() + 3 * 24 * 60 * 60 * 1000));
  if (preset === '7d') return formatLocalDateTimeInput(new Date(now.getTime() + 7 * 24 * 60 * 60 * 1000));
  const endOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 23, 59);
  if (endOfToday.getTime() > now.getTime() + 60_000) return formatLocalDateTimeInput(endOfToday);
  return null;
}

function sortQuerySources(sources: AgentQuerySource[]): AgentQuerySource[] {
  return [...sources].sort((a, b) => {
    if (a.source_system === 'u8' && b.source_system !== 'u8') return -1;
    if (b.source_system === 'u8' && a.source_system !== 'u8') return 1;
    return 0;
  });
}

function readScopeProperties(
  schema: AgentQuerySource['scope_constraint_schema'] | undefined,
): Array<[string, ScopePropertyRule]> {
  if (!schema || typeof schema !== 'object') return [];
  const rawProps = schema.properties;
  if (!rawProps || typeof rawProps !== 'object' || Array.isArray(rawProps)) return [];
  const entries: Array<[string, ScopePropertyRule]> = [];
  for (const [key, value] of Object.entries(rawProps as Record<string, unknown>)) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
      entries.push([key, {}]);
      continue;
    }
    const spec = value as Record<string, unknown>;
    entries.push([key, {
      pattern: typeof spec.pattern === 'string' ? spec.pattern : undefined,
      minLength: typeof spec.minLength === 'number' ? spec.minLength : undefined,
      maxLength: typeof spec.maxLength === 'number' ? spec.maxLength : undefined,
    }]);
  }
  return entries;
}

function validateScopeEntry(key: string, raw: string, rule: ScopePropertyRule): string | null {
  const trimmed = raw.trim();
  if (trimmed.length === 0) return null;
  if (rule.pattern && !new RegExp(rule.pattern).test(trimmed)) {
    return SCOPE_FIELD_META[key]?.patternError ?? '输入格式不符合要求，请检查后重试。';
  }
  if (rule.minLength !== undefined && trimmed.length < rule.minLength) {
    return `至少需要 ${rule.minLength} 个字符。`;
  }
  if (rule.maxLength !== undefined && trimmed.length > rule.maxLength) {
    return `最多不超过 ${rule.maxLength} 个字符。`;
  }
  return null;
}

function formatScopeSummary(constraints: Record<string, string> | undefined): string {
  if (!constraints) return '不额外限定';
  const parts = Object.entries(constraints)
    .filter(([, value]) => value.trim().length > 0)
    .map(([key, value]) => `${SCOPE_FIELD_META[key]?.formatLabel ?? key}：${value}`);
  return parts.length > 0 ? parts.join(' · ') : '不额外限定';
}

function useCurrentIdentity() {
  const generation = useAuthStore((state) => state.generation);
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);
  return useCallback(() => live.current && useAuthStore.getState().generation === generation
    && useAuthStore.getState().status === 'authenticated', [generation]);
}

interface LiveQueryDraft {
  sourceSystem?: AgentQuerySource['source_system'];
  capabilities: string[];
  scopeValues: Record<string, string>;
}

function AgentLiveQuery({ agent }: { agent: PersonalAgent }) {
  const current = useCurrentIdentity();
  const imState = useImStore();
  const [sources, setSources] = useState<AgentQuerySource[]>([]);
  const [grants, setGrants] = useState<AgentQueryGrant[]>([]);
  const [recipients, setRecipients] = useState<AgentRecipient[]>([]);
  const [initialized, setInitialized] = useState(false);
  const [sourcesLoaded, setSourcesLoaded] = useState(false);
  const [grantsLoaded, setGrantsLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);

  const [granteeId, setGranteeId] = useState<string>();
  const [draft, setDraft] = useState<LiveQueryDraft>({ capabilities: [], scopeValues: {} });
  const [deadline, setDeadline] = useState('');
  const [pendingGrant, setPendingGrant] = useState<GrantLiveQuery | null>(null);

  const refresh = useCallback(async () => {
    const [sourcesRes, grantsRes, recipientsRes] = await Promise.allSettled([
      listPersonalAgentQuerySources(agent.agent_id),
      listPersonalAgentQueryGrants(agent.agent_id),
      readAgentRecipients(agent.agent_id),
    ]);
    if (!current()) return;
    const errors: string[] = [];
    if (sourcesRes.status === 'fulfilled') {
      const orderedSources = sortQuerySources(sourcesRes.value.sources);
      setSources(orderedSources);
      setSourcesLoaded(true);
      setDraft((prev) => {
        const matched = prev.sourceSystem
          ? orderedSources.find((item) => item.source_system === prev.sourceSystem)
          : undefined;
        if (matched) return prev;
        const first = orderedSources[0];
        return first
          ? {
            sourceSystem: first.source_system,
            capabilities: first.capabilities.map((cap) => cap.capability_id),
            scopeValues: {},
          }
          : { sourceSystem: undefined, capabilities: [], scopeValues: {} };
      });
    } else {
      errors.push(`业务系统来源读取失败：${personalAgentError(sourcesRes.reason)}`);
    }
    if (grantsRes.status === 'fulfilled') {
      setGrants(grantsRes.value.grants);
      setGrantsLoaded(true);
    } else {
      errors.push(`授权记录读取失败：${personalAgentError(grantsRes.reason)}`);
    }
    if (recipientsRes.status === 'fulfilled') {
      setRecipients(recipientsRes.value.recipients);
    } else {
      errors.push(`同事列表读取失败：${personalAgentError(recipientsRes.reason)}`);
    }
    setInitialized(true);
    setError(errors.length > 0 ? errors.join('；') : null);
  }, [agent.agent_id, current]);

  const run = useCallback(async (action: () => Promise<unknown>) => {
    if (inFlight.current || !current()) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try { await action(); }
    catch (failure) { if (current()) setError(personalAgentError(failure)); }
    finally {
      inFlight.current = false;
      if (current()) setBusy(false);
    }
  }, [current]);

  useEffect(() => { void run(refresh); }, [refresh, run]);

  const selectedSource = useMemo(
    () => sources.find((item) => item.source_system === draft.sourceSystem),
    [sources, draft.sourceSystem],
  );

  const capabilityNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const source of sources) {
      for (const cap of source.capabilities) map.set(cap.capability_id, cap.name);
    }
    return map;
  }, [sources]);

  const scopeProperties = useMemo(
    () => readScopeProperties(selectedSource?.scope_constraint_schema),
    [selectedSource],
  );

  const scopeErrors = useMemo(() => {
    const result: Record<string, string> = {};
    for (const [key, rule] of scopeProperties) {
      const msg = validateScopeEntry(key, draft.scopeValues[key] ?? '', rule);
      if (msg) result[key] = msg;
    }
    return result;
  }, [scopeProperties, draft.scopeValues]);

  const handleSelectSource = (source: AgentQuerySource) => {
    setDraft((prev) => (
      prev.sourceSystem === source.source_system
        ? prev
        : {
          sourceSystem: source.source_system,
          capabilities: source.capabilities.map((cap) => cap.capability_id),
          scopeValues: {},
        }
    ));
  };

  const toggleCapability = (capabilityId: string, checked: boolean) => {
    setDraft((prev) => ({
      ...prev,
      capabilities: checked
        ? (prev.capabilities.includes(capabilityId) ? prev.capabilities : [...prev.capabilities, capabilityId])
        : prev.capabilities.filter((item) => item !== capabilityId),
    }));
  };

  const sourceGrantable = selectedSource !== undefined
    && selectedSource.owner_status !== 'unbound'
    && selectedSource.owner_status !== 'not_configured';
  const expiryMs = Date.parse(deadline);
  const scopeValid = Object.keys(scopeErrors).length === 0;
  const canPreview = agent.status === 'active'
    && !busy
    && granteeId !== undefined
    && selectedSource !== undefined
    && sourceGrantable
    && draft.capabilities.length > 0
    && scopeValid
    && Number.isFinite(expiryMs)
    && expiryMs > Date.now();

  const openConfirmModal = () => {
    if (!canPreview || !selectedSource || !granteeId) return;
    const constraints: Record<string, string> = {};
    for (const [key] of scopeProperties) {
      const trimmed = (draft.scopeValues[key] ?? '').trim();
      if (trimmed.length > 0) constraints[key] = trimmed;
    }
    const orderedCaps = selectedSource.capabilities
      .map((cap) => cap.capability_id)
      .filter((id) => draft.capabilities.includes(id));
    setPendingGrant({
      grantee_ai_user_id: granteeId,
      source_system: selectedSource.source_system,
      allowed_capabilities: orderedCaps,
      scope_constraints: constraints,
      expires_at: new Date(expiryMs).toISOString(),
    });
  };

  const confirmLiveGrant = () => {
    if (pendingGrant === null) return;
    const payload = pendingGrant;
    setPendingGrant(null);
    void run(async () => {
      await grantPersonalAgentLiveQuery(agent.agent_id, payload);
      if (current()) await refresh();
    });
  };

  const pendingSource = pendingGrant
    ? sources.find((item) => item.source_system === pendingGrant.source_system)
    : undefined;

  return (
    <div className={styles.sectionStack}>
      <div className={styles.cardHeader}>
        <p className={styles.lead}>
          被授权同事在 IM 向你的具名助手提问时，服务端按授权范围实时查询你已接入的业务系统并仅私聊回复该同事；经办人锁屏或离开电脑不影响有效会话内代答，可随时撤销；不暴露凭据与未授权数据。
        </p>
        <Button loading={busy} onClick={() => { void run(refresh); }}>刷新状态与授权</Button>
      </div>

      {error ? (
        <Alert
          type="warning"
          showIcon
          title={error}
          action={<Button onClick={() => { void run(refresh); }}>重新读取</Button>}
        />
      ) : null}

      {!initialized && busy ? (
        <p role="status">正在读取业务系统与实时查询授权…</p>
      ) : null}

      {initialized ? (
        <>
          <section className={styles.card} aria-label="创建实时查询授权">
            <div className={styles.cardHeader}>
              <h3>新建实时查询授权</h3>
            </div>

            <RecipientPicker
              idPrefix="live-query-recipient"
              label="被授权同事（仅私聊回复此人）"
              recipients={recipients}
              value={granteeId}
              onChange={setGranteeId}
              disabled={busy || agent.status !== 'active'}
              loading={busy}
            />

            <div className={styles.field}>
              <label id="live-query-source-label">选择业务系统</label>
              {!sourcesLoaded ? (
                <p className={styles.hint}>业务系统来源暂未加载成功，请点击上方“重新读取”重试；下方已有授权记录仍可正常查看和撤回。</p>
              ) : sources.length === 0 ? (
                <p className={styles.hint}>暂无可配置的业务系统来源，请联系维护人员核对。</p>
              ) : (
                <div
                  className={styles.sourceGrid}
                  role="radiogroup"
                  aria-labelledby="live-query-source-label"
                >
                  {sources.map((source) => {
                    const active = selectedSource?.source_system === source.source_system;
                    const unavailable = source.owner_status === 'unbound' || source.owner_status === 'not_configured';
                    return (
                      <button
                        key={source.source_system}
                        type="button"
                        role="radio"
                        aria-checked={active}
                        className={[
                          styles.sourceCard,
                          active ? styles.sourceCardActive : '',
                          unavailable ? styles.sourceCardMuted : '',
                        ].filter(Boolean).join(' ')}
                        disabled={busy || agent.status !== 'active'}
                        onClick={() => handleSelectSource(source)}
                      >
                        <div className={styles.sourceCardTop}>
                          <strong>{source.name}</strong>
                          <Tag color={SOURCE_STATUS_COLORS[source.owner_status]}>
                            {QUERY_SOURCE_STATUS_LABELS[source.owner_status]}
                          </Tag>
                        </div>
                        <div className={styles.sourceMeta}>
                          <Tag>{source.scope_kind === 'owner_binding' ? '本人账号绑定' : '单位服务范围'}</Tag>
                          <Tag>{source.capabilities.length} 项只读查询</Tag>
                        </div>
                        <p className={styles.sourceCardDesc}>{source.description}</p>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

            {selectedSource ? (
              <>
                {selectedSource.owner_status === 'session_required' ? (
                  <Alert
                    type="warning"
                    showIcon
                    title="可先授权，请经办人在工作台 U8 卡片完成验证码验证后即可实时查询。"
                  />
                ) : null}
                {selectedSource.owner_status === 'bound' ? (
                  <p className={styles.hint}>
                    当前账号已绑定，实际代答时将以「{selectedSource.name}」上游实时会话状态为准。
                  </p>
                ) : null}
                {selectedSource.owner_status === 'unbound' ? (
                  <Alert
                    type="warning"
                    showIcon
                    title={`你尚未绑定「${selectedSource.name}」账号，暂无法提交该系统的实时查询授权。请先前往工作台完成账号绑定后再刷新授权。`}
                  />
                ) : null}
                {selectedSource.owner_status === 'not_configured' ? (
                  <Alert
                    type="warning"
                    showIcon
                    title={`当前环境尚未接入「${selectedSource.name}」，暂无法提交该系统的实时查询授权。`}
                  />
                ) : null}

                <div className={styles.field}>
                  <div className={styles.capabilityHeader}>
                    <label id="live-query-caps-label">
                      允许的只读查询项（已选 {draft.capabilities.length} / {selectedSource.capabilities.length} 项）
                    </label>
                    <Space wrap>
                      <Button
                        disabled={busy || agent.status !== 'active' || draft.capabilities.length === selectedSource.capabilities.length}
                        onClick={() => setDraft((prev) => ({
                          ...prev,
                          capabilities: selectedSource.capabilities.map((cap) => cap.capability_id),
                        }))}
                      >
                        全选
                      </Button>
                      <Button
                        disabled={busy || agent.status !== 'active' || draft.capabilities.length === 0}
                        onClick={() => setDraft((prev) => ({ ...prev, capabilities: [] }))}
                      >
                        清空
                      </Button>
                    </Space>
                  </div>
                  <div
                    className={styles.capabilityList}
                    role="group"
                    aria-labelledby="live-query-caps-label"
                  >
                    {selectedSource.capabilities.map((cap) => {
                      const checked = draft.capabilities.includes(cap.capability_id);
                      return (
                        <Checkbox
                          key={cap.capability_id}
                          className={styles.capabilityItem}
                          checked={checked}
                          disabled={busy || agent.status !== 'active'}
                          onChange={(event) => toggleCapability(cap.capability_id, event.target.checked)}
                        >
                          <span className={styles.capabilityText}>
                            <span className={styles.capabilityName}>{cap.name}</span>
                            <span className={styles.capabilityDesc}>{cap.description}</span>
                          </span>
                        </Checkbox>
                      );
                    })}
                  </div>
                  {draft.capabilities.length === 0 ? (
                    <p className={styles.fieldError}>请至少勾选一项只读查询项。</p>
                  ) : null}
                </div>

                {scopeProperties.map(([key]) => {
                  const meta = SCOPE_FIELD_META[key];
                  const inputId = `live-query-scope-${key}`;
                  const errMsg = scopeErrors[key];
                  return (
                    <div key={key} className={styles.field}>
                      <label htmlFor={inputId}>{meta?.label ?? `限定 ${key}（选填）`}</label>
                      <Input
                        id={inputId}
                        allowClear
                        disabled={busy || agent.status !== 'active'}
                        placeholder={meta?.placeholder ?? '留空表示不额外限定'}
                        value={draft.scopeValues[key] ?? ''}
                        status={errMsg ? 'error' : undefined}
                        onChange={(event) => setDraft((prev) => ({
                          ...prev,
                          scopeValues: {
                            ...prev.scopeValues,
                            [key]: event.target.value,
                          },
                        }))}
                      />
                      <p className={errMsg ? styles.fieldError : styles.hint}>
                        {errMsg ?? meta?.hint ?? '留空表示不额外限定。'}
                      </p>
                    </div>
                  );
                })}
              </>
            ) : null}

            <div className={styles.field}>
              <label htmlFor="live-query-deadline">授权截止时间（本机时间）</label>
              <div className={styles.presetRow} role="group" aria-label="快捷授权时长">
                {DURATION_PRESETS.map((preset) => {
                  const presetAvailable = isPresetAvailable(preset.key);
                  return (
                    <Button
                      key={preset.key}
                      disabled={busy || agent.status !== 'active' || !presetAvailable}
                      onClick={() => {
                        const next = presetDeadlineValue(preset.key);
                        if (next !== null) setDeadline(next);
                      }}
                    >
                      {preset.label}
                    </Button>
                  );
                })}
              </div>
              <Input
                id="live-query-deadline"
                type="datetime-local"
                value={deadline}
                disabled={busy || agent.status !== 'active'}
                onChange={(event) => setDeadline(event.target.value)}
              />
              <p className={styles.hint}>
                可点上方快捷时长一键填写，或手动选择具体截止时间；同一同事对同一业务系统的新授权会自动撤回旧授权。
              </p>
            </div>

            <div>
              <Button type="primary" disabled={!canPreview} onClick={openConfirmModal}>
                查看待授权内容
              </Button>
            </div>
          </section>

          <section className={styles.sectionStack} aria-label="已授权实时查询记录">
            <div className={styles.cardHeader}>
              <h3>已授权实时查询记录（{grants.length}）</h3>
            </div>

            {!busy && grantsLoaded && grants.length === 0 ? (
              <p className={styles.hint}>
                还没有实时查询授权记录。请在上方选择同事、业务系统与有效期后创建授权。
              </p>
            ) : null}

            <ul className={styles.records} aria-label="实时查询授权列表">
              {grants.map((item) => {
                const peerGrantees = grants.map((entry) => ({
                  aiUserId: entry.grantee_ai_user_id,
                  displayName: entry.grantee_display_name,
                  departmentName: entry.grantee_department_name,
                  imUserId: entry.grantee_im_user_id,
                }));
                const colleague = formatGranteeLabel({
                  aiUserId: item.grantee_ai_user_id,
                  displayName: item.grantee_display_name,
                  departmentName: item.grantee_department_name,
                  imUserId: item.grantee_im_user_id,
                }, recipients, imState, peerGrantees);
                const systemName = SOURCE_SYSTEM_LABELS[item.source_system] ?? item.source_system;
                const canRevoke = item.revoked_at === null && item.status !== 'expired';
                return (
                  <li key={item.grant_id} className={styles.record}>
                    <Space wrap>
                      <strong>{colleague}</strong>
                      <Tag color="blue">{systemName}</Tag>
                      <Tag color={QUERY_GRANT_STATUS_COLORS[item.status]}>
                        {QUERY_GRANT_STATUS_LABELS[item.status]}
                      </Tag>
                    </Space>
                    <div className={styles.tagRow}>
                      {item.allowed_capabilities.map((capId) => (
                        <Tag key={capId}>{capabilityNameById.get(capId) ?? capId}</Tag>
                      ))}
                    </div>
                    <p className={styles.hint}>
                      范围限定：{formatScopeSummary(item.scope_constraints)}
                    </p>
                    <p className={styles.hint}>
                      仅私聊回复此人 · 创建于 {deliveryTime(item.created_at)} · 截止 {deliveryTime(item.expires_at)}
                      {item.revoked_at ? ` · 撤回于 ${deliveryTime(item.revoked_at)}` : ''}
                    </p>
                    {canRevoke ? (
                      <div>
                        <Button
                          danger
                          disabled={busy}
                          onClick={() => {
                            void run(async () => {
                              await revokePersonalAgentQueryGrant(agent.agent_id, item.grant_id);
                              if (current()) await refresh();
                            });
                          }}
                        >
                          撤回此查询授权
                        </Button>
                      </div>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </section>
        </>
      ) : null}

      <Modal
        title="确认授予实时查询权限"
        open={pendingGrant !== null}
        onCancel={() => setPendingGrant(null)}
        okText="确认授权，仅私聊回复该同事"
        cancelText="返回修改"
        onOk={confirmLiveGrant}
        confirmLoading={busy}
      >
        {pendingGrant ? (
          <div className={styles.confirmSummary}>
            <div className={styles.confirmRow}>
              <span className={styles.confirmLabel}>被授权同事</span>
              <span className={styles.confirmValue}>
                {formatGranteeLabel({
                  aiUserId: pendingGrant.grantee_ai_user_id,
                  displayName: pendingGrant.grantee_ai_user_id,
                }, recipients, imState)}
              </span>
            </div>
            <div className={styles.confirmRow}>
              <span className={styles.confirmLabel}>业务系统与权限口径</span>
              <span className={styles.confirmValue}>
                {pendingSource?.name ?? SOURCE_SYSTEM_LABELS[pendingGrant.source_system]}
                （{pendingSource?.scope_kind === 'owner_binding' ? '本人账号绑定' : '单位服务范围'}）
              </span>
            </div>
            <div className={styles.confirmRow}>
              <span className={styles.confirmLabel}>允许的只读查询项</span>
              <div className={styles.tagRow}>
                {pendingGrant.allowed_capabilities.map((capId) => (
                  <Tag key={capId}>{capabilityNameById.get(capId) ?? capId}</Tag>
                ))}
              </div>
            </div>
            <div className={styles.confirmRow}>
              <span className={styles.confirmLabel}>范围限定</span>
              <span className={styles.confirmValue}>
                {formatScopeSummary(pendingGrant.scope_constraints)}
              </span>
            </div>
            <div className={styles.confirmRow}>
              <span className={styles.confirmLabel}>授权截止时间</span>
              <span className={styles.confirmValue}>{deliveryTime(pendingGrant.expires_at)}</span>
            </div>
            {pendingSource?.owner_status === 'session_required' ? (
              <Alert
                type="warning"
                showIcon
                title="当前 U8 会话待验证：确认授权后，请前往工作台 U8 卡片完成验证码验证，以便同事提问时实时查询立即生效。"
              />
            ) : null}
            <p className={styles.hint}>
              安全说明：服务端仅按以上只读范围查询并仅私聊回复该同事，不暴露业务系统凭据与未授权数据；经办人锁屏或离开电脑不影响有效会话内代答；可随时撤回，同一同事对同一业务系统的新授权会自动撤回旧授权。
            </p>
          </div>
        ) : null}
      </Modal>
    </div>
  );
}

function AgentMaterials({ agent }: { agent: PersonalAgent }) {
  const current = useCurrentIdentity();
  const imState = useImStore();
  const [materials, setMaterials] = useState<AgentMaterial[]>([]);
  const [grants, setGrants] = useState<AgentGrant[]>([]);
  const [recipients, setRecipients] = useState<AgentRecipient[]>([]);
  const [initialized, setInitialized] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [title, setTitle] = useState('');
  const [body, setBody] = useState('');
  const [materialDeadline, setMaterialDeadline] = useState('');
  const [version, setVersion] = useState<number>();
  const [recipient, setRecipient] = useState<string>();
  const [grantDeadline, setGrantDeadline] = useState('');
  const [publication, setPublication] = useState<PublishMaterial | null>(null);
  const [authorization, setAuthorization] = useState<GrantMaterial | null>(null);

  const refresh = useCallback(async () => {
    const [materialsRes, grantsRes, recipientsRes] = await Promise.allSettled([
      readAgentMaterials(agent.agent_id), readAgentGrants(agent.agent_id), readAgentRecipients(agent.agent_id),
    ]);
    if (!current()) return;
    const errors: string[] = [];
    if (materialsRes.status === 'fulfilled') setMaterials(materialsRes.value.materials);
    else errors.push(`资料列表读取失败：${personalAgentError(materialsRes.reason)}`);
    if (grantsRes.status === 'fulfilled') setGrants(grantsRes.value.grants);
    else errors.push(`资料授权读取失败：${personalAgentError(grantsRes.reason)}`);
    if (recipientsRes.status === 'fulfilled') setRecipients(recipientsRes.value.recipients);
    else errors.push(`同事列表读取失败：${personalAgentError(recipientsRes.reason)}`);
    setInitialized(true);
    setError(errors.length > 0 ? errors.join('；') : null);
  }, [agent.agent_id, current]);

  const run = useCallback(async (action: () => Promise<unknown>) => {
    if (inFlight.current || !current()) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try { await action(); }
    catch (failure) { if (current()) setError(personalAgentError(failure)); }
    finally {
      inFlight.current = false;
      if (current()) setBusy(false);
    }
  }, [current]);

  useEffect(() => { void run(refresh); }, [refresh, run]);

  const materialExpiry = Date.parse(materialDeadline);
  const grantExpiry = Date.parse(grantDeadline);
  const selectedMaterial = materials.find((material) => material.version === version);
  const publishValid = title.trim().length > 0 && body.trim().length > 0
    && Number.isFinite(materialExpiry) && materialExpiry > Date.now();
  const grantValid = recipient !== undefined && selectedMaterial !== undefined
    && selectedMaterial.withdrawn_at === null && Number.isFinite(grantExpiry)
    && grantExpiry > Date.now() && grantExpiry <= Date.parse(selectedMaterial.expires_at);
  const publish = () => {
    if (publication === null) return;
    const fixed = publication;
    setPublication(null);
    void run(async () => {
      await publishAgentMaterial(agent.agent_id, fixed);
      if (!current()) return;
      setTitle(''); setBody(''); setMaterialDeadline('');
      await refresh();
    });
  };
  const grant = () => {
    if (authorization === null) return;
    const fixed = authorization;
    setAuthorization(null);
    void run(async () => {
      await grantAgentMaterial(agent.agent_id, fixed);
      if (current()) await refresh();
    });
  };

  return (
    <div className={styles.sectionStack}>
      <div className={styles.cardHeader}>
        <p className={styles.lead}>
          助手仅依据你明确发布并按人授权的资料代答。你退出登录后授权继续有效，已发出的消息无法召回。
        </p>
        <Button loading={busy} onClick={() => { void run(refresh); }}>刷新资料与授权</Button>
      </div>
      {error ? (
        <Alert
          type="warning"
          showIcon
          title={error}
          action={<Button onClick={() => { void run(refresh); }}>重新读取</Button>}
        />
      ) : null}
      {!initialized && busy ? <p role="status">正在读取已发布资料与授权…</p> : null}
      <div className={styles.columns}>
        <section className={`${styles.card} ${styles.form}`} aria-label="发布助手资料">
          <strong>发布新版本</strong>
          <div className={styles.field}>
            <label htmlFor="agent-material-title">资料标题</label>
            <Input id="agent-material-title" value={title} disabled={busy || agent.status !== 'active'}
              onChange={(event) => setTitle(event.target.value)} />
          </div>
          <div className={styles.field}>
            <label htmlFor="agent-material-body">我有权分享的文本</label>
            <Input.TextArea id="agent-material-body" value={body} disabled={busy || agent.status !== 'active'}
              autoSize={{ minRows: 5, maxRows: 14 }} onChange={(event) => setBody(event.target.value)} />
          </div>
          <div className={styles.field}>
            <label htmlFor="agent-material-deadline">资料到期时间（本机时间）</label>
            <Input id="agent-material-deadline" type="datetime-local" value={materialDeadline}
              disabled={busy || agent.status !== 'active'} onChange={(event) => setMaterialDeadline(event.target.value)} />
          </div>
          <p className={styles.hint}>发布后正文不可修改；更新内容请另发新版本，已有授权不会自动改为新版本。</p>
          <div>
            <Button disabled={busy || agent.status !== 'active' || !publishValid} onClick={() => {
              setPublication({ title, body, expires_at: new Date(materialExpiry).toISOString() });
            }}>查看待发布内容</Button>
          </div>
        </section>
        <section className={`${styles.card} ${styles.form}`} aria-label="授予资料代答权限">
          <strong>按人授权</strong>
          <div className={styles.field}>
            <label htmlFor="agent-grant-material">资料版本</label>
            <Select id="agent-grant-material" value={version} disabled={busy || agent.status !== 'active'}
              placeholder="选择已发布且有效的版本" onChange={setVersion}
              options={materials.filter((material) => material.withdrawn_at === null
                && Date.parse(material.expires_at) > Date.now()).map((material) => ({
                value: material.version, label: `v${material.version} · ${material.title}`,
              }))} />
          </div>
          <RecipientPicker
            idPrefix="material-recipient"
            label="仅向这位同事私回"
            recipients={recipients}
            value={recipient}
            onChange={setRecipient}
            disabled={busy || agent.status !== 'active'}
            loading={busy && !initialized}
          />
          <div className={styles.field}>
            <label htmlFor="agent-grant-deadline">授权截止时间（本机时间）</label>
            <Input id="agent-grant-deadline" type="datetime-local" value={grantDeadline}
              disabled={busy || agent.status !== 'active'} onChange={(event) => setGrantDeadline(event.target.value)} />
          </div>
          {selectedMaterial ? <p className={styles.hint}>不得晚于资料到期时间：{deliveryTime(selectedMaterial.expires_at)}。</p> : null}
          <p className={styles.hint}>同一人的新授权会撤回旧授权；每次只回答这里选定的版本。</p>
          <div>
            <Button disabled={busy || agent.status !== 'active' || !grantValid} onClick={() => {
              setAuthorization({ material_version: version!, grantee_ai_user_id: recipient!,
                expires_at: new Date(grantExpiry).toISOString() });
            }}>查看待授权内容</Button>
          </div>
        </section>
      </div>
      <ul className={styles.records} aria-label="已发布资料版本">
        {materials.map((material) => <li key={material.version} className={styles.record}>
          <Space wrap><strong>v{material.version} · {material.title}</strong>
            <Tag>{material.withdrawn_at !== null ? '已撤回' : Date.parse(material.expires_at) <= Date.now() ? '已到期' : '有效'}</Tag>
          </Space>
          <p className={styles.hint}>发布于 {deliveryTime(material.published_at)} · 到期 {deliveryTime(material.expires_at)}</p>
          <details><summary className={styles.summary}>查看此版本正文</summary><pre className={styles.body}>{material.body}</pre></details>
          <p className={styles.hash}>SHA256 {material.content_sha256}</p>
          {material.withdrawn_at === null ? (
            <div>
              <Button danger disabled={busy} onClick={() => {
                void run(async () => { await withdrawAgentMaterial(agent.agent_id, material.version); if (current()) await refresh(); });
              }}>撤回此版本</Button>
            </div>
          ) : null}
        </li>)}
      </ul>
      {initialized && !busy && materials.length === 0 && error === null ? (
        <p className={styles.hint}>还未发布资料。先录入你有权分享的文本，再为同事授权。</p>
      ) : null}
      <ul className={styles.records} aria-label="资料授权记录">
        {grants.map((item) => {
          const material = materials.find((entry) => entry.version === item.material_version);
          const materialAvailable = material !== undefined && material.withdrawn_at === null
            && Date.parse(material.expires_at) > Date.now();
          const peerGrantees = grants.map((entry) => ({
            aiUserId: entry.grantee_ai_user_id,
            displayName: entry.grantee_display_name,
            departmentName: entry.grantee_department_name,
            imUserId: entry.grantee_im_user_id,
          }));
          const colleague = formatGranteeLabel({
            aiUserId: item.grantee_ai_user_id,
            displayName: item.grantee_display_name,
            departmentName: item.grantee_department_name,
            imUserId: item.grantee_im_user_id,
          }, recipients, imState, peerGrantees);
          return <li key={item.grant_id} className={styles.record}>
            <Space wrap><strong>{colleague}</strong>
              <Tag>{item.revoked_at !== null ? '已撤回' : Date.parse(item.expires_at) <= Date.now()
                ? '已到期' : !materialAvailable ? '资料已失效' : '有效'}</Tag>
            </Space>
            <p className={styles.hint}>资料 v{item.material_version} · 仅私回此人 · 截止 {deliveryTime(item.expires_at)}</p>
            {item.revoked_at === null ? (
              <div>
                <Button danger disabled={busy} onClick={() => {
                  void run(async () => { await revokeAgentGrant(agent.agent_id, item.grant_id); if (current()) await refresh(); });
                }}>撤回对该同事的授权</Button>
              </div>
            ) : null}
          </li>;
        })}
      </ul>
      <Modal title="发布此资料版本" open={publication !== null} onCancel={() => setPublication(null)}
        okText="发布此版本" cancelText="返回修改" onOk={publish} confirmLoading={busy}>
        {publication ? <div className={styles.form}>
          <strong>{publication.title}</strong><pre className={styles.body}>{publication.body}</pre>
          <p>到期：{deliveryTime(publication.expires_at)}</p><p>我确认有权分享以上文本，并允许获授权的同事通过我的助手查询。</p>
        </div> : null}
      </Modal>
      <Modal title="授予资料代答权限" open={authorization !== null} onCancel={() => setAuthorization(null)}
        okText="确认授权，仅私回该同事" cancelText="返回修改" onOk={grant} confirmLoading={busy}>
        {authorization ? <div className={styles.form}>
          <p>同事：{formatGranteeLabel({
            aiUserId: authorization.grantee_ai_user_id,
            displayName: authorization.grantee_ai_user_id,
          }, recipients, imState)}</p>
          <p>资料：v{authorization.material_version} · {materials.find((material) => material.version === authorization.material_version)?.title}</p>
          <p>截止：{deliveryTime(authorization.expires_at)}</p><p>仅回答该版本资料，仅私回此人。同一人的旧授权将被撤回。</p>
        </div> : null}
      </Modal>
    </div>
  );
}

function OwnedAgentWorkspace({ agent }: { agent: PersonalAgent }) {
  const [innerTab, setInnerTab] = useState<'live-query' | 'materials'>('live-query');
  return (
    <div className={styles.sectionStack}>
      <div className={styles.agentHeader}>
        <Space wrap>
          <strong>{agent.display_name}</strong>
          <Tag color={agent.status === 'active' ? 'success' : 'default'}>
            {agent.status === 'active' ? '已开通' : '已停用'}
          </Tag>
        </Space>
      </div>
      <Tabs
        activeKey={innerTab}
        destroyOnHidden
        onChange={(key) => setInnerTab(key === 'materials' ? 'materials' : 'live-query')}
        items={[
          {
            key: 'live-query',
            label: '实时查询授权',
            children: <AgentLiveQuery agent={agent} />,
          },
          {
            key: 'materials',
            label: '资料代答',
            children: <AgentMaterials agent={agent} />,
          },
        ]}
      />
    </div>
  );
}

function completedSourceExplanation(answerMode: AgentRequest['answer_mode']): string {
  if (answerMode === 'live_query') {
    return 'AI 按授权范围实时查询经办人已接入的业务系统代答，未经对方本人核实。处理完成不代表 IM 已接受回复。';
  }
  if (answerMode === 'hybrid') {
    return 'AI 结合实时系统查询与对方已发布授权资料联合代答，未经对方本人核实。处理完成不代表 IM 已接受回复。';
  }
  return 'AI 根据对方发布的授权资料代答，未经对方本人核实。处理完成不代表 IM 已接受回复。';
}

function AgentRequests() {
  const current = useCurrentIdentity();
  const [requests, setRequests] = useState<AgentRequest[]>([]);
  const [initialized, setInitialized] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const refresh = useCallback(async () => {
    if (!current()) return;
    setBusy(true); setError(null);
    try {
      const result = await readAgentRequests();
      if (current()) {
        setRequests(result.requests);
        setInitialized(true);
      }
    } catch (failure) { if (current()) setError(personalAgentError(failure)); }
    finally { if (current()) setBusy(false); }
  }, [current]);
  useEffect(() => { void refresh(); }, [refresh]);
  return <section className={styles.sectionStack} aria-label="我的助手提问记录">
    <div className={styles.cardHeader}>
      <p className={styles.lead}>这里只列出你本人的提问状态。回复请在与相应助手的一对一私聊中查看。</p>
      <Button loading={busy} onClick={() => { void refresh(); }}>刷新提问状态</Button>
    </div>
    {error ? (
      <Alert
        type="warning"
        showIcon
        title={error}
        action={<Button onClick={() => { void refresh(); }}>重新读取</Button>}
      />
    ) : null}
    {!initialized && busy ? <p role="status">正在读取我的提问记录…</p> : null}
    {initialized && !busy && requests.length === 0 && error === null ? (
      <p className={styles.hint}>还没有提问记录。请在单位消息中私聊同事的助手，或在群中明确点名该助手。</p>
    ) : null}
    <ul className={styles.records}>{requests.map((request) => {
      const note = requestResultNote(request.result_code);
      return <li key={request.inbox_id} className={styles.record}>
        <Space wrap>
          <strong>{request.delegation
            ? `经 ${request.agent_display_name} 转 ${request.delegation.target_agent_display_name}`
            : request.agent_display_name}</strong>
          <Tag>{REQUEST_STATE_LABELS[request.state]}</Tag>
          {request.answer_mode ? (
            <Tag color="blue">{ANSWER_MODE_LABELS[request.answer_mode]}</Tag>
          ) : null}
        </Space>
        <p className={styles.hint}>提问于 {deliveryTime(request.received_at)} · 更新于 {deliveryTime(request.updated_at)}</p>
        {note ? (
          <Alert
            type={request.result_code === 'partial_answer' ? 'info' : 'warning'}
            showIcon
            title={note}
          />
        ) : request.state === 'failed' ? (
          <Alert
            type="warning"
            showIcon
            title={`处理失败（${request.result_code ?? '未知原因'}），请在 IM 中重新提问。`}
          />
        ) : null}
        {request.state === 'completed' ? (
          <p className={styles.hint}>{completedSourceExplanation(request.answer_mode)}</p>
        ) : null}
        {request.deliveries.map((delivery) => <p key={delivery.delivery_id}>
          {delivery.reply_slot === 'private' ? '私聊回复' : '群内固定状态'}：{DELIVERY_STATE_LABELS[delivery.state]}
          {request.delegation ? ` · 发送者 ${delivery.reply_slot === 'private'
            ? request.delegation.target_agent_display_name : request.agent_display_name}` : ''}
          {delivery.remote_message_id ? ` · 消息编号 ${delivery.remote_message_id}` : ''}
          <span className={styles.hash}> · 投递编号 {delivery.delivery_id}</span>
        </p>)}
        {request.deliveries.some((delivery) => delivery.state === 'unknown' || delivery.state === 'sending')
          ? <p className={styles.hint}>发送结果待核实，消息可能已经发送，不会自动重发。</p> : null}
      </li>;
    })}</ul>
  </section>;
}

function OwnedAgents({
  targetAgentId = null,
  onShowRequests,
}: {
  targetAgentId?: string | null;
  onShowRequests: () => void;
}) {
  const current = useCurrentIdentity();
  const [agents, setAgents] = useState<PersonalAgent[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const refresh = useCallback(async () => {
    setBusy(true); setError(null);
    try {
      const result = await readPersonalAgents();
      if (current()) setAgents(result.agents);
    } catch (failure) { if (current()) setError(personalAgentError(failure)); }
    finally { if (current()) setBusy(false); }
  }, [current]);
  useEffect(() => { void refresh(); }, [refresh]);

  const normalizedTarget = targetAgentId?.toLowerCase() ?? null;
  const targetMissing = normalizedTarget !== null && !busy && error === null
    && !agents.some((item) => item.agent_id.toLowerCase() === normalizedTarget);
  const agent = normalizedTarget !== null
    ? agents.find((item) => item.agent_id.toLowerCase() === normalizedTarget)
    : (selectedId !== null ? agents.find((item) => item.agent_id === selectedId) : undefined) ?? agents[0];

  return <div className={styles.sectionStack}>
    {error ? <Alert type="warning" showIcon title={error} action={<Button onClick={() => { void refresh(); }}>重新读取</Button>} /> : null}
    {busy ? <p role="status">正在读取我的助手。</p> : null}
    {targetMissing ? (
      <Alert
        type="warning"
        showIcon
        title="当前账号没有该个人助手的管理权限，或该助手不存在。"
        description="如果你仅获授权查阅该助手的已发布资料或实时查询，请通过对话提问，或在「我的提问」中查看本人提问记录。"
        action={<Button onClick={onShowRequests}>查看我的提问</Button>}
      />
    ) : null}
    {!busy && normalizedTarget === null && agents.length === 0 && error === null ? (
      <p className={styles.hint}>你的个人助手尚未开通，请联系维护人员核验并绑定具名助手账号。开通后可在这里管理实时查询授权与资料代答。</p>
    ) : null}
    {!busy && normalizedTarget === null && agents.length > 1 ? (
      <div className={styles.field}>
        <label htmlFor="owned-personal-agent">选择本人可管理的助手</label>
        <Select
          id="owned-personal-agent"
          value={agent?.agent_id}
          options={agents.map((item) => ({
            value: item.agent_id,
            label: `${item.display_name}（${item.status === 'active' ? '已开通' : '已停用'}）`,
          }))}
          onChange={setSelectedId}
        />
      </div>
    ) : null}
    {agent ? <OwnedAgentWorkspace key={agent.agent_id} agent={agent} /> : null}
  </div>;
}

export function PersonalAgentPanel({ targetAgentId = null }: { targetAgentId?: string | null } = {}) {
  const [activeTab, setActiveTab] = useState<'agent' | 'requests'>('agent');
  return <section className={styles.workspace} aria-label="个人助手授权与提问">
    <h2>个人助手</h2>
    <Tabs
      activeKey={activeTab}
      destroyOnHidden
      onChange={(key) => setActiveTab(key === 'requests' ? 'requests' : 'agent')}
      items={[
        {
          key: 'agent',
          label: '我的助手',
          children: (
            <OwnedAgents
              targetAgentId={targetAgentId}
              onShowRequests={() => setActiveTab('requests')}
            />
          ),
        },
        { key: 'requests', label: '我的提问', children: <AgentRequests /> },
      ]}
    />
  </section>;
}
