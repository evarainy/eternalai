import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Select, Tag } from 'antd';
import { useAuthStore } from '../../stores/authStore';
import { DELIVERY_STATE_LABELS, deliveryTime } from './deliveryApi';
import type { DeliveryState } from './deliveryApi';
import {
  ANSWER_MODE_LABELS,
  personalAgentError,
  recordResultNote,
  resolveRecipients,
} from './personalAgentApi';
import type {
  AgentRecipient,
  AgentRecord,
  ListPersonalAgentRecordsParams,
  PersonalAgent,
  RecordList,
  ResolvedPerson,
} from './personalAgentApi';
import { useImStore } from './zulip/imStore';
import styles from './personalAgent.module.css';

export const RECORD_FILTER_OTHERS = '__others__';
export const RECORD_FILTER_ALL = '__all__';

const PAGE_LIMIT = 50;
const zhCollator = new Intl.Collator('zh-CN');

export interface AgentRecordsTabProps {
  agent: Pick<PersonalAgent, 'agent_id' | 'display_name' | 'status'>;
  fetchRecords: (agentId: string, params: ListPersonalAgentRecordsParams) => Promise<RecordList>;
  fetchRecipients: (agentId: string) => Promise<AgentRecipient[]>;
}

interface RecordsCursor {
  before_received_at: string;
  before_inbox_id: string;
}

const RECORD_STATE_LABELS: Record<AgentRecord['state'], string> = {
  queued: '已接收等待处理',
  running: '正在代答',
  completed: '已生成答复',
  refused: '已拒答',
  failed: '处理失败',
};

const RECORD_STATE_COLORS: Record<AgentRecord['state'], string> = {
  queued: 'default',
  running: 'processing',
  completed: 'default',
  refused: 'warning',
  failed: 'error',
};

const DELIVERY_STATE_COLORS: Record<DeliveryState, string> = {
  prepared: 'default',
  ready: 'processing',
  sending: 'processing',
  accepted: 'success',
  known_rejected: 'error',
  unknown: 'warning',
  cancelled: 'warning',
  expired: 'default',
};

function hasNonEmptyText(value: string | null | undefined): value is string {
  return typeof value === 'string' && value.trim().length > 0;
}

function buildRecordsQuery(
  filterValue: string,
  cursor?: RecordsCursor,
): ListPersonalAgentRecordsParams {
  const query: ListPersonalAgentRecordsParams = { limit: PAGE_LIMIT };
  if (filterValue === RECORD_FILTER_OTHERS) {
    query.exclude_owner_self = true;
  } else if (filterValue !== RECORD_FILTER_ALL) {
    query.requester_ai_user_id = filterValue;
  }
  if (cursor !== undefined) {
    query.before_received_at = cursor.before_received_at;
    query.before_inbox_id = cursor.before_inbox_id;
  }
  return query;
}

function mergeRecordsById(
  existing: AgentRecord[],
  incoming: AgentRecord[],
): AgentRecord[] {
  const seen = new Set(existing.map((item) => item.inbox_id));
  const appended: AgentRecord[] = [];
  for (const item of incoming) {
    if (!seen.has(item.inbox_id)) {
      seen.add(item.inbox_id);
      appended.push(item);
    }
  }
  return appended.length > 0 ? [...existing, ...appended] : existing;
}

function mergeSeenRequesters(
  existing: AgentRecipient[],
  incomingRecords: AgentRecord[],
): AgentRecipient[] {
  const byId = new Map<string, AgentRecipient>();
  for (const person of existing) {
    byId.set(person.ai_user_id, person);
  }
  let changed = false;
  for (const record of incomingRecords) {
    if (record.requester_binding_changed || !record.requester_ai_user_id) continue;
    const prev = byId.get(record.requester_ai_user_id);
    if (!prev) {
      byId.set(record.requester_ai_user_id, {
        ai_user_id: record.requester_ai_user_id,
        display_name: record.requester_display_name,
        department_name: record.requester_department_name ?? null,
        im_user_id: record.requester_im_user_id ?? null,
      });
      changed = true;
    } else if (
      (!prev.department_name && record.requester_department_name)
      || (!prev.im_user_id && record.requester_im_user_id)
    ) {
      byId.set(record.requester_ai_user_id, {
        ...prev,
        department_name: prev.department_name ?? record.requester_department_name ?? null,
        im_user_id: prev.im_user_id ?? record.requester_im_user_id ?? null,
      });
      changed = true;
    }
  }
  return changed ? [...byId.values()] : existing;
}

function sourceScenarioLabel(record: AgentRecord): string {
  if (hasNonEmptyText(record.delegated_from_agent_display_name)) {
    return `经 ${record.delegated_from_agent_display_name} 转交`;
  }
  return record.conversation_kind === 'group' ? '群聊 @ 提及' : '私聊咨询';
}

function missingReplyExplanation(record: AgentRecord): string {
  if (record.delivery_state === 'cancelled') {
    return '发送前来源或身份已变化，回复已取消未发出。';
  }
  if (record.delivery_state === 'expired') {
    return '回复发送窗口已过期，未能发出。';
  }
  if (record.state === 'queued' || record.state === 'running') {
    return '助手正在处理，尚未生成回复。';
  }
  if (record.state === 'failed') {
    return '处理未成功，未发出回复。';
  }
  if (record.state === 'refused') {
    return '本次咨询未获有效授权，未生成代答正文。';
  }
  return '暂无可展示的助手回复正文。';
}

function replyDeliveryNotice(deliveryState: DeliveryState | null | undefined): string | null {
  if (deliveryState === 'ready') {
    return '回复已生成，等待发送，最终送达状态请稍后刷新核对。';
  }
  if (deliveryState === 'sending') {
    return '回复正在发送中，最终送达状态请稍后刷新核对。';
  }
  if (deliveryState === 'unknown') {
    return '发送结果待核实，消息可能已经发送，不会自动重发。';
  }
  if (deliveryState === 'known_rejected') {
    return 'IM 已拒收本次回复，对方未收到该消息。';
  }
  return null;
}

export function AgentRecordsTab({
  agent,
  fetchRecords,
  fetchRecipients,
}: AgentRecordsTabProps) {
  const generation = useAuthStore((state) => state.generation);
  const imState = useImStore();

  const mountedRef = useRef(true);
  const requestSeqRef = useRef(0);
  const recipientsSeqRef = useRef(0);

  const [filter, setFilter] = useState<string>(RECORD_FILTER_OTHERS);
  const [records, setRecords] = useState<AgentRecord[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [recipients, setRecipients] = useState<AgentRecipient[]>([]);
  const [seenRequesters, setSeenRequesters] = useState<AgentRecipient[]>([]);
  const [initialized, setInitialized] = useState(false);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [recipientsError, setRecipientsError] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const isCurrentIdentity = useCallback(
    () =>
      mountedRef.current
      && useAuthStore.getState().generation === generation
      && useAuthStore.getState().status === 'authenticated',
    [generation],
  );

  const loadRecipients = useCallback(async () => {
    if (!isCurrentIdentity()) return;
    const seq = ++recipientsSeqRef.current;
    try {
      const list = await fetchRecipients(agent.agent_id);
      if (!isCurrentIdentity() || recipientsSeqRef.current !== seq) return;
      setRecipients(list);
      setRecipientsError(null);
    } catch (failure) {
      if (!isCurrentIdentity() || recipientsSeqRef.current !== seq) return;
      setRecipientsError(`同事筛选列表读取失败：${personalAgentError(failure)}`);
    }
  }, [agent.agent_id, fetchRecipients, isCurrentIdentity]);

  const loadRecords = useCallback(
    async (
      targetFilter: string,
      options?: { cursor?: RecordsCursor; clearExisting?: boolean },
    ) => {
      if (!isCurrentIdentity()) return;
      const seq = ++requestSeqRef.current;
      const cursor = options?.cursor;
      const isAppend = cursor !== undefined;

      if (isAppend) {
        setLoadingMore(true);
      } else {
        if (options?.clearExisting) {
          setRecords([]);
          setHasMore(false);
        }
        setLoading(true);
        setLoadingMore(false);
      }
      setError(null);

      try {
        const page = await fetchRecords(
          agent.agent_id,
          buildRecordsQuery(targetFilter, cursor),
        );
        if (!isCurrentIdentity() || requestSeqRef.current !== seq) return;
        setSeenRequesters((prev) => mergeSeenRequesters(prev, page.records));
        setRecords((prev) => (isAppend ? mergeRecordsById(prev, page.records) : page.records));
        setHasMore(page.has_more);
        setInitialized(true);
      } catch (failure) {
        if (!isCurrentIdentity() || requestSeqRef.current !== seq) return;
        setError(personalAgentError(failure));
      } finally {
        if (isCurrentIdentity() && requestSeqRef.current === seq) {
          setLoading(false);
          setLoadingMore(false);
        }
      }
    },
    [agent.agent_id, fetchRecords, isCurrentIdentity],
  );

  useEffect(() => {
    setFilter(RECORD_FILTER_OTHERS);
    setRecords([]);
    setHasMore(false);
    setRecipients([]);
    setSeenRequesters([]);
    setInitialized(false);
    setLoading(false);
    setLoadingMore(false);
    setError(null);
    setRecipientsError(null);
    void loadRecords(RECORD_FILTER_OTHERS);
    void loadRecipients();

    return () => {
      requestSeqRef.current += 1;
      recipientsSeqRef.current += 1;
    };
  }, [agent.agent_id, loadRecords, loadRecipients]);

  const mergedRecipients = useMemo(() => {
    const byId = new Map<string, AgentRecipient>();
    for (const item of recipients) {
      byId.set(item.ai_user_id, item);
    }
    for (const item of seenRequesters) {
      if (!byId.has(item.ai_user_id)) {
        byId.set(item.ai_user_id, item);
      }
    }
    return [...byId.values()];
  }, [recipients, seenRequesters]);

  const resolvedColleagues = useMemo(
    () =>
      resolveRecipients(mergedRecipients, imState).sort((a, b) =>
        zhCollator.compare(a.name, b.name),
      ),
    [mergedRecipients, imState],
  );

  const resolvedById = useMemo(
    () => new Map<string, ResolvedPerson>(resolvedColleagues.map((person) => [person.aiUserId, person])),
    [resolvedColleagues],
  );

  const filterOptions = useMemo(
    () => [
      { value: RECORD_FILTER_OTHERS, label: '仅看他人咨询' },
      { value: RECORD_FILTER_ALL, label: '全部记录（含本人）' },
      ...resolvedColleagues.map((person) => ({
        value: person.aiUserId,
        label: person.label,
      })),
    ],
    [resolvedColleagues],
  );

  const selectedFilterLabel = useMemo(
    () => filterOptions.find((option) => option.value === filter)?.label ?? filter,
    [filterOptions, filter],
  );

  const handleFilterChange = (nextFilter: string) => {
    setFilter(nextFilter);
    void loadRecords(nextFilter, { clearExisting: true });
  };

  const handleRefresh = () => {
    void loadRecords(filter);
    void loadRecipients();
  };

  const handleLoadMore = () => {
    const last = records[records.length - 1];
    if (!last || loading || loadingMore) return;
    void loadRecords(filter, {
      cursor: {
        before_received_at: last.received_at,
        before_inbox_id: last.inbox_id,
      },
    });
  };

  const formatRequesterHeading = (record: AgentRecord): string => {
    if (record.requester_binding_changed) {
      return record.requester_display_name;
    }
    if (record.requester_ai_user_id) {
      const resolved = resolvedById.get(record.requester_ai_user_id);
      if (resolved) return resolved.label;
    }
    return record.requester_department_name
      ? `${record.requester_display_name} · ${record.requester_department_name}`
      : record.requester_display_name;
  };

  return (
    <section className={styles.sectionStack} aria-label="助手代答记录">
      <p className={styles.lead}>
        这里展示他人（及本人）向该助手发起的咨询与代答记录；其他同事的咨询处理后，助手会尝试通过私聊通知你，完整记录可在此查看。
      </p>

      <div className={styles.recordsToolbar}>
        <div className={styles.recordsFilterField}>
          <label htmlFor="agent-records-filter">按提问人筛选</label>
          <Select
            id="agent-records-filter"
            showSearch={{ optionFilterProp: 'label' }}
            value={filter}
            options={filterOptions}
            notFoundContent="没有匹配的同事，可清空搜索关键词后重试"
            onChange={handleFilterChange}
          />
        </div>
        <Button loading={loading} onClick={handleRefresh}>
          刷新记录
        </Button>
      </div>

      {error ? (
        <Alert
          type="warning"
          showIcon
          title={error}
          action={<Button onClick={handleRefresh}>重新读取</Button>}
        />
      ) : null}

      {!error && recipientsError ? (
        <Alert
          type="info"
          showIcon
          title={`${recipientsError}；当前仍可查看代答记录，并按已加载记录中的提问人筛选。`}
        />
      ) : null}

      {loading && records.length === 0 ? (
        <p role="status">正在读取代答记录…</p>
      ) : null}

      {initialized && !loading && error === null && records.length === 0 ? (
        <div className={styles.recordsEmpty}>
          {filter === RECORD_FILTER_OTHERS ? (
            <>
              <p className={styles.hint}>
                还没有其他同事向「{agent.display_name}」发起的咨询或代答记录。你可以先在「实时查询授权」或「资料代答」中为同事授权，或切换查看包含本人在内的全部记录。
              </p>
              <Button onClick={() => handleFilterChange(RECORD_FILTER_ALL)}>
                查看全部记录（含本人）
              </Button>
            </>
          ) : filter === RECORD_FILTER_ALL ? (
            <p className={styles.hint}>
              「{agent.display_name}」目前还没有收到任何咨询或代答记录。同事在单位消息中私聊该助手或在群聊中 @ 提及该助手后，问答记录会自动出现在这里。
            </p>
          ) : (
            <>
              <p className={styles.hint}>
                当前还没有来自「{selectedFilterLabel}」的咨询或代答记录。你可以切换筛选查看其他同事或全部记录。
              </p>
              <Button onClick={() => handleFilterChange(RECORD_FILTER_OTHERS)}>
                返回仅看他人咨询
              </Button>
            </>
          )}
        </div>
      ) : null}

      {records.length > 0 ? (
        <ul className={styles.records} aria-label="代答记录列表">
          {records.map((record) => {
            const requesterLabel = formatRequesterHeading(record);
            const hasQuestion = hasNonEmptyText(record.question_text);
            const hasReply = hasNonEmptyText(record.reply_text);
            const deliveryNotice = hasReply ? replyDeliveryNotice(record.delivery_state) : null;
            const resultNote = recordResultNote(record.result_code ?? null);

            return (
              <li key={record.inbox_id} className={styles.record}>
                <div className={styles.recordHead}>
                  <div className={styles.recordRequester}>
                    <strong>{requesterLabel}</strong>
                    {record.is_owner_self ? <Tag>本人</Tag> : null}
                  </div>
                  <time dateTime={record.received_at} className={styles.recordTime}>
                    {deliveryTime(record.received_at)}
                  </time>
                </div>

                <div className={styles.tagRow}>
                  <Tag
                    color={
                      hasNonEmptyText(record.delegated_from_agent_display_name)
                        ? 'geekblue'
                        : undefined
                    }
                  >
                    {sourceScenarioLabel(record)}
                  </Tag>
                  <Tag color={RECORD_STATE_COLORS[record.state]}>
                    {RECORD_STATE_LABELS[record.state]}
                  </Tag>
                  {record.answer_mode ? (
                    <Tag color="blue">{ANSWER_MODE_LABELS[record.answer_mode]}</Tag>
                  ) : null}
                  {record.delivery_state ? (
                    <Tag color={DELIVERY_STATE_COLORS[record.delivery_state]}>
                      {DELIVERY_STATE_LABELS[record.delivery_state]}
                    </Tag>
                  ) : null}
                </div>

                <div className={styles.recordDialogue}>
                  <div className={styles.recordQuestion}>
                    <span className={styles.recordSpeaker}>提问内容</span>
                    {hasQuestion ? (
                      <pre className={styles.recordContent}>{record.question_text}</pre>
                    ) : (
                      <p className={styles.recordMuted}>
                        原提问消息暂不可读取（可能已在 IM 中编辑、撤回或暂时无法连接消息服务）
                      </p>
                    )}
                  </div>

                  <div className={hasReply ? styles.recordReply : styles.recordReplyMuted}>
                    <span className={styles.recordSpeaker}>助手回复</span>
                    {hasReply ? (
                      <>
                        <pre className={styles.recordContent}>{record.reply_text}</pre>
                        {deliveryNotice ? (
                          <p className={styles.recordInlineNote}>{deliveryNotice}</p>
                        ) : null}
                      </>
                    ) : (
                      <p className={styles.recordMuted}>{missingReplyExplanation(record)}</p>
                    )}
                  </div>
                </div>

                {resultNote ? (
                  <Alert
                    type={record.result_code === 'partial_answer' ? 'info' : 'warning'}
                    showIcon
                    title={resultNote}
                  />
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}

      {records.length > 0 ? (
        <div className={styles.recordsFooter}>
          {hasMore ? (
            <Button
              loading={loadingMore}
              disabled={loading || loadingMore}
              onClick={handleLoadMore}
            >
              加载更早记录
            </Button>
          ) : (
            <p className={styles.hint}>已展示当前筛选条件下的全部 {records.length} 条记录。</p>
          )}
        </div>
      ) : null}
    </section>
  );
}
