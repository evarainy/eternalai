import {
  getDirectlyVisibleNormalBranches,
  hasRestrictedOrClarificationBranch,
  multiSourceNormalSummaryText,
  type SourceBranchView,
} from '../contracts/multiSourceResult';
import {
  isRecord,
  isTemporaryChatReply,
  shouldShowMultiSourceAnswer,
  type ProjectedResponse,
} from '../contracts/runtimeProjection';
import { createSessionDraftStore } from './sessionDraftStore';

export const NEW_DISPATCH_HREF = '/work-dispatch?tab=new';

export interface PendingDispatchMessage {
  readonly id: string;
  readonly text: string;
  readonly artifactId?: string;
}

/** 两页只传递当前认证会话中的交办草稿与可选产物编号，浏览器历史仅记录交接编号。 */
export const pendingDispatchMessage = createSessionDraftStore<PendingDispatchMessage>(
  ({ id, text, artifactId }) => ({ id, text, ...(artifactId !== undefined ? { artifactId } : {}) }),
);
if (import.meta.hot) import.meta.hot.dispose(() => pendingDispatchMessage.dispose());

function menjinSummaryText(branches: readonly SourceBranchView[]): string {
  const people = new Map<string, { status: string; count: number; hasMore: boolean }>();
  let totalRows = 0;
  const stayingNames: string[] = [];
  const stayingSeen = new Set<string>();
  for (const branch of branches) {
    const data = branch.data;
    const items = Array.isArray(data?.items) ? data.items.filter(isRecord) : [];
    totalRows += items.length;
    for (const item of items) {
      const name = typeof item.name === 'string' ? item.name.trim() : '';
      if (item.staying === true && name && !stayingSeen.has(name)) {
        stayingSeen.add(name);
        stayingNames.push(name);
      }
    }
    if (Array.isArray(data?.person_summaries)) {
      for (const raw of data.person_summaries) {
        if (!isRecord(raw) || typeof raw.name !== 'string' || !raw.name.trim()) continue;
        const name = raw.name.trim();
        const status = typeof raw.status === 'string' && raw.status.trim() ? raw.status.trim() : 'error';
        const count = typeof raw.returned_count === 'number' && Number.isFinite(raw.returned_count)
          ? raw.returned_count : 0;
        const prev = people.get(name);
        const ok = prev?.status === 'ok' || status === 'ok';
        people.set(name, {
          status: ok ? 'ok' : status,
          count: (prev?.count ?? 0) + count,
          hasMore: Boolean(prev?.hasMore || raw.has_more === true),
        });
      }
    } else {
      const ok = branch.status === 'completed' || branch.status === 'stale';
      const rawNames = Array.isArray(data?.query_names) ? data.query_names
        : Array.isArray(branch.scope.query_names) ? branch.scope.query_names : [];
      const names = rawNames.filter((v): v is string => typeof v === 'string' && v.trim().length > 0)
        .map((v) => v.trim());
      const single = typeof branch.scope.query_name === 'string' && branch.scope.query_name.trim()
        ? branch.scope.query_name.trim() : null;
      const itemNames = Array.from(new Set(
        items.map((item) => (typeof item.name === 'string' ? item.name.trim() : '')).filter(Boolean),
      ));
      const effective = names.length > 0 ? names : single ? [single] : itemNames.length > 0 ? itemNames : [branch.target];
      for (const name of effective) {
        const count = effective.length === 1 ? items.length
          : items.filter((item) => typeof item.name === 'string' && item.name.trim() === name).length;
        const prev = people.get(name);
        const mergedOk = prev?.status === 'ok' || ok;
        people.set(name, {
          status: mergedOk ? 'ok' : branch.status,
          count: (prev?.count ?? 0) + (ok ? count : 0),
          hasMore: Boolean(prev?.hasMore || (ok && branch.coverage?.hasMore === true)),
        });
      }
    }
  }
  const list = Array.from(people.entries());
  const withRecords = list.filter(([, p]) => p.status === 'ok' && p.count > 0);
  const empty = list.filter(([, p]) => p.status === 'ok' && p.count === 0);
  const failed = list.filter(([, p]) => p.status !== 'ok');
  const hasMore = list.filter(([, p]) => p.hasMore);
  const lines = [
    `智能门禁进出汇总（共 ${list.length} 人，记录 ${totalRows} 条）`,
    `汇总统计：有记录 ${withRecords.length} 人，无记录 ${empty.length} 人，查询异常 ${failed.length} 人。`,
  ];
  if (stayingNames.length > 0) {
    lines.push(`当前在监未出（${stayingNames.length} 人）：${stayingNames.join('、')}。`);
  }
  if (withRecords.length > 0) {
    lines.push(`有记录人员：${withRecords.map(([n, p]) => `${n}（${p.count}${p.hasMore ? '+' : ''}条）`).join('、')}。`);
  }
  if (failed.length > 0) lines.push(`查询未成功：${failed.map(([n]) => n).join('、')}。`);
  if (hasMore.length > 0) lines.push(`超过单页上限：${hasMore.map(([n]) => n).join('、')}。`);
  return lines.join('\n');
}

/** 提取允许带入本次会话交办草稿的可见业务摘要；严守只读历史与其他临时来源限制。 */
export function chatReplyDispatchText(entry: ProjectedResponse): string | null {
  if (
    entry.presentationKind !== 'completed'
    || entry.readOnly !== undefined
    || entry.reportJobId !== undefined
    || entry.sheetFillPlan !== undefined
    || entry.sheetFillResult !== undefined
    || entry.userSkill !== undefined
    || entry.multiSource?.completion === 'none'
  ) return null;
  if (!isTemporaryChatReply(entry)) {
    if (hasRestrictedOrClarificationBranch(entry.multiSource)) {
      return entry.multiSource === undefined
        ? null
        : multiSourceNormalSummaryText(entry.multiSource);
    }
    return (entry.multiSource === undefined || shouldShowMultiSourceAnswer(entry)) && entry.text.trim()
      ? entry.text
      : null;
  }
  if (
    entry.temporaryTurn === true
    || entry.ephemeralTurn === true
    || entry.multiSource === undefined
    || entry.multiSource.hasConfirmationData
    || entry.multiSource.clarification !== undefined
  ) return null;
  const normalBranches = getDirectlyVisibleNormalBranches(entry.multiSource);
  if (normalBranches.length === 0) return null;
  const normalMenjinBranches = normalBranches.filter(
    (branch) => branch.capabilityId === 'menjin.search_access',
  );
  if (normalMenjinBranches.length === 0) {
    return multiSourceNormalSummaryText(entry.multiSource);
  }
  const parts: string[] = [menjinSummaryText(normalMenjinBranches)];
  for (const branch of normalBranches) {
    if (branch.capabilityId !== 'menjin.search_access' && branch.summary.trim()) {
      parts.push(`${branch.target}：${branch.summary.trim()}`);
    }
  }
  return parts.join('\n');
}
