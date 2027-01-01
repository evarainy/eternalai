import type {
  AdminTracePersistedView,
  TraceCompletenessStatus,
  TraceDetailStatus,
  TraceQueryMode,
} from '../../api/adminTaskEvidence';
import { ApiError } from '../../api/mutator';

export type ReviewTone = 'ok' | 'hot' | 'warn' | 'info' | 'mute';

export const TRACE_COMPLETENESS_META: Record<
  TraceCompletenessStatus,
  { label: string; tone: ReviewTone; desc: string }
> = {
  complete: {
    label: '完整（complete）',
    tone: 'ok',
    desc: '预期派发与实测返回完全对齐，无缺失、意外、非法尝试或未归属事件。',
  },
  incomplete: {
    label: '不完整（incomplete）',
    tone: 'hot',
    desc: '检测到缺失、意外、非法尝试或未归属事件，请结合下方清单排查。',
  },
  in_progress: {
    label: '进行中（in_progress）',
    tone: 'info',
    desc: '运行尚未终态封口，当前展示过程态统计。',
  },
  unknown: {
    label: '未登记 / 未知（unknown）',
    tone: 'mute',
    desc: '未找到该运行的封口清单（TraceRunManifest）或尚未封口，无法判定完整度。',
  },
};

export const TRACE_QUERY_MODE_LABELS: Record<TraceQueryMode, string> = {
  in_progress: '进行中（in_progress）',
  finalized: '终态复查（finalized）',
};

export const TRACE_EVENT_STATUS_META: Record<string, { label: string; tone: ReviewTone }> = {
  ok: { label: '正常', tone: 'ok' },
  blocked: { label: '已拦截', tone: 'hot' },
  failed: { label: '失败', tone: 'hot' },
  skipped: { label: '已跳过', tone: 'mute' },
};

export const L2_DETAIL_STATUS_META: Record<
  TraceDetailStatus,
  { label: string; tone: ReviewTone; allowPayload: boolean; hint: string }
> = {
  full: {
    label: '完整投影 (full)',
    tone: 'ok',
    allowPayload: true,
    hint: '已通过授权核验并解密返回完整受控投影。',
  },
  redacted: {
    label: '已脱敏 (redacted)',
    tone: 'info',
    allowPayload: true,
    hint: '敏感凭据或受保护字段已由服务端脱敏后返回。',
  },
  truncated: {
    label: '已截断 (truncated)',
    tone: 'warn',
    allowPayload: true,
    hint: '明细内容超过上限，已由服务端截断后返回。',
  },
  not_recorded: {
    label: '未留存 (not_recorded)',
    tone: 'mute',
    allowPayload: false,
    hint: 'L2 明细留存未开启、该明细未记录，或因涉及个人记忆而跳过留存。',
  },
  invisible: {
    label: '不可见 (invisible)',
    tone: 'hot',
    allowPayload: false,
    hint: '授权不存在、已撤销，或当前账号不在该授权的复查人名单中，严禁展示原文。',
  },
  expired: {
    label: '已过期 (expired)',
    tone: 'warn',
    allowPayload: false,
    hint: '该 L2 临时授权已过期，不可再读取对应明细。',
  },
  simulated: {
    label: '模拟态 (simulated)',
    tone: 'info',
    allowPayload: true,
    hint: '当前返回为模拟态受控投影记录。',
  },
};

export const L2_DETAIL_STATUS_ORDER: readonly TraceDetailStatus[] = [
  'full',
  'redacted',
  'truncated',
  'not_recorded',
  'invisible',
  'expired',
  'simulated',
];

function pad2(value: number): string {
  return String(value).padStart(2, '0');
}

export function formatReviewDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
}

export function shortReviewId(value: string | null | undefined, length = 16): string {
  if (!value) return '—';
  if (value.length <= length) return value;
  return `${value.slice(0, length)}…`;
}

export function parseReviewTokens(raw: string): string[] {
  return Array.from(
    new Set(
      raw
        .split(/[\n,，]+/)
        .map((item) => item.trim())
        .filter((item) => item.length > 0),
    ),
  );
}

export function extractUniqueTraceIds(events: readonly AdminTracePersistedView[]): string[] {
  const seen = new Set<string>();
  const ordered: string[] = [];
  for (const event of events) {
    if (event.trace_id && !seen.has(event.trace_id)) {
      seen.add(event.trace_id);
      ordered.push(event.trace_id);
    }
  }
  return ordered;
}

export function extractPrioritizedRunIds(events: readonly AdminTracePersistedView[]): string[] {
  const seen = new Set<string>();
  const prioritized: string[] = [];
  for (const event of events) {
    const attrs = event.attributes;
    if (
      attrs &&
      typeof attrs === 'object' &&
      attrs.decision_engine === 'v2' &&
      typeof attrs.run_id === 'string'
    ) {
      const v2RunId = attrs.run_id.trim();
      if (v2RunId && !seen.has(v2RunId)) {
        seen.add(v2RunId);
        prioritized.push(v2RunId);
      }
    }
  }
  for (const traceId of extractUniqueTraceIds(events)) {
    if (!seen.has(traceId)) {
      seen.add(traceId);
      prioritized.push(traceId);
    }
  }
  return prioritized;
}

export function extractDetailIdsFromTraceEvents(
  events: readonly AdminTracePersistedView[],
): string[] {
  const found = new Set<string>();
  for (const event of events) {
    const attrs = event.attributes;
    if (!attrs || typeof attrs !== 'object') continue;
    for (const key of ['detail_id', 'l2_detail_id'] as const) {
      const candidate = attrs[key];
      if (typeof candidate === 'string' && candidate.trim().length > 0) {
        found.add(candidate.trim());
      }
    }
  }
  return Array.from(found);
}

export function describeTraceReviewError(
  error: unknown,
  scope: 'trace' | 'completeness' | 'notes' | 'note_add' | 'l2' = 'trace',
): { summary: string; raw: string; isForbidden: boolean } {
  if (error instanceof ApiError) {
    const raw = `${error.code}: ${error.message}`;
    if (error.status === 403 || error.code === 'role_not_allowed') {
      const summary =
        scope === 'l2'
          ? 'L2 明细留存默认关闭或当前账号未获专项授权（403）。'
          : scope === 'note_add'
            ? '当前账号无权追加人工复查批注（需要管理员写权限，仅 audit_reader 角色为只读）。'
            : '当前账号缺少调用记录复查权限（403），请联系管理员授权。';
      return { summary, raw, isForbidden: true };
    }
    if (error.status === 503 || error.code === 'evidence_unavailable') {
      const summary =
        scope === 'l2'
          ? 'L2 明细留存默认关闭或服务未启用（503）。'
          : '调用记录复查存储服务暂未配置或不可用（503）。';
      return { summary, raw, isForbidden: false };
    }
    if (error.status === 404 && scope === 'l2') {
      return {
        summary: 'L2 明细留存默认关闭或对应的授权/明细标识不存在（404）。',
        raw,
        isForbidden: false,
      };
    }
    if (error.status === 422) {
      if (error.code === 'trace_filter_required') {
        return {
          summary: '请至少填写 Trace / Run ID、任务编号或会话编号之一后再查询。',
          raw,
          isForbidden: false,
        };
      }
      const summary =
        scope === 'l2'
          ? 'L2 明细留存默认关闭、授权参数无效（如有效期早于当前时间/授权已撤销）或当前账号未获专项授权。'
          : scope === 'note_add'
            ? '批注内容未通过校验（不能为空、不超过 2000 字，且严禁包含明文凭据或敏感信息）。'
            : scope === 'trace'
              ? 'Trace 查询参数未通过校验（终态 finalized 模式必须提供 trace_id，或游标已失效请重新从首页查询）。'
              : '请求参数未通过服务端校验，请核对输入后重试。';
      return { summary, raw, isForbidden: false };
    }
    return { summary: '请求失败，请结合错误码排查或稍后重试。', raw, isForbidden: false };
  }
  if (error instanceof Error) {
    return { summary: '请求发生异常，请稍后重试。', raw: error.message, isForbidden: false };
  }
  return { summary: '请求发生未知错误，请稍后重试。', raw: 'unknown_error: 请求失败', isForbidden: false };
}
