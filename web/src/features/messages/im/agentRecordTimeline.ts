import type { AgentRecord } from '../personalAgentApi';
import type { ZulipMessage } from '../zulip/types';

const HTML_ENTITIES: Record<string, string> = {
  lt: '<',
  gt: '>',
  amp: '&',
  quot: '"',
  apos: "'",
  nbsp: ' ',
};

const OWNER_SYNC_PREFIX_RE = /^(?:【代答记录\s*·\s*|聊天记录（2\s*条，来自「(?:助手已回复|助手已拒答|助手已尝试回复|助手回复未送达对方))/u;

function decodeHtmlEntities(value: string): string {
  return value.replace(/&(lt|gt|amp|quot|apos|nbsp|#\d{1,7}|#x[0-9a-f]{1,6});/giu, (entity, body: string) => {
    const key = body.toLowerCase();
    if (!key.startsWith('#')) return HTML_ENTITIES[key] ?? entity;
    const codePoint = key.startsWith('#x') ? Number.parseInt(key.slice(2), 16) : Number.parseInt(key.slice(1), 10);
    return Number.isFinite(codePoint) && codePoint <= 0x10ffff ? String.fromCodePoint(codePoint) : entity;
  });
}

function htmlPlainPrefix(html: string, maxLen = 600): string {
  const stripped = html.slice(0, maxLen * 3).replace(/<[^>]+>/gu, ' ');
  return decodeHtmlEntities(stripped).replace(/\s+/gu, ' ').trim().slice(0, maxLen);
}

/** 识别主人与本人 AI 助手私聊中由服务端实时同步推送的代答通知消息（兼容 PR #369 与 PR #370 两种正文格式）。 */
export function isOwnerSyncNotice(message: ZulipMessage, botUserId: number): boolean {
  if (message.sender_id !== botUserId) return false;
  return OWNER_SYNC_PREFIX_RE.test(htmlPlainPrefix(message.content, 240));
}

export function agentRecordTimestampMs(record: AgentRecord): number {
  const received = Date.parse(record.received_at);
  if (Number.isFinite(received)) return received;
  const updated = Date.parse(record.updated_at);
  return Number.isFinite(updated) ? updated : 0;
}

export function agentRecordReplyTimestampMs(record: AgentRecord): number {
  const updated = Date.parse(record.updated_at);
  if (Number.isFinite(updated)) return updated;
  return agentRecordTimestampMs(record);
}

/**
 * 将已加载的 `/records` 列表与聊天流中的实时同步通知做 1 对 1 去重匹配：
 * - 每条 `/records` 最多吸收一条实时通知；
 * - 未加载到更早分页前的旧通知、以及尚未刷新进 `/records` 的刚到达通知均不会被吞掉；
 * - 被吸收通知的 Zulip `message.id` 会保留给对应卡片，用于未读标读与锚点高亮。
 */
export function matchOwnerSyncNotices(
  messages: ZulipMessage[],
  botUserId: number,
  records: AgentRecord[],
  hasMoreRecords: boolean,
): { suppressedMessageIds: Set<number>; matchedMessageIdByInbox: Map<string, number> } {
  const suppressedMessageIds = new Set<number>();
  const matchedMessageIdByInbox = new Map<string, number>();
  if (records.length === 0) return { suppressedMessageIds, matchedMessageIdByInbox };

  const bounds = records.map((record) => {
    const startMs = agentRecordTimestampMs(record);
    const endMs = Math.max(startMs, agentRecordReplyTimestampMs(record));
    return { record, startMs, endMs };
  });
  let oldestRecordMs: number | null = null;
  for (const item of bounds) {
    if (item.startMs > 0 && (oldestRecordMs === null || item.startMs < oldestRecordMs)) {
      oldestRecordMs = item.startMs;
    }
  }

  for (const message of messages) {
    if (!isOwnerSyncNotice(message, botUserId)) continue;
    const msgMs = message.timestamp * 1000;
    if (hasMoreRecords && oldestRecordMs !== null && msgMs < oldestRecordMs - 120_000) continue;

    const plain = htmlPlainPrefix(message.content, 600);
    let best: { inboxId: string; distance: number } | null = null;
    for (const { record, startMs, endMs } of bounds) {
      if (matchedMessageIdByInbox.has(record.inbox_id) || startMs <= 0) continue;
      if (msgMs < startMs - 60_000 || msgMs > endMs + 300_000) continue;
      const displayName = record.requester_display_name.trim();
      const nameMatched = record.requester_binding_changed === true
        || (displayName.length > 0 && plain.includes(displayName));
      if (!nameMatched) continue;
      const distance = Math.abs(msgMs - endMs);
      if (best === null || distance < best.distance) {
        best = { inboxId: record.inbox_id, distance };
      }
    }
    if (best !== null) {
      suppressedMessageIds.add(message.id);
      matchedMessageIdByInbox.set(best.inboxId, message.id);
    }
  }

  return { suppressedMessageIds, matchedMessageIdByInbox };
}
