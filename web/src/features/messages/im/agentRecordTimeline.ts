import type { AgentRecord } from '../personalAgentApi';
import type { ZulipMessage } from '../zulip/types';
import { messageText } from './viewModel';

const NOTICE_TITLES = '(?:助手已回复（处理异常说明）|助手已回复|助手已拒答|助手已尝试回复（送达结果待核实）|助手回复未送达对方)';
const PR370_HEADER_RE = new RegExp(`^聊天记录\\s*（2\\s*条，来自「(${NOTICE_TITLES})\\s*·\\s*([^」]+)」）`, 'u');
const PR369_HEADER_RE = new RegExp(`^(${NOTICE_TITLES})\\s+提问人：(.+)`, 'u');
const UPLOAD_LINK_RE = /!?\[[^[\]\r\n]*\]\(\/user_uploads\/[^)\r\n]*\)|\/user_uploads\/[^\s<>()[\]，。；！？、（）]*/gu;
const MD_LINK_RE = /\[([^\]\r\n]+)\]\([^)\r\n]+\)/gu;
const MATCH_NOISE_RE = /[\s*_`~#>[\]()\\]+/gu;
const PREFIX_LIMIT = 48;

interface MatchKey {
  key: string;
  truncated: boolean;
}

function normalizeForMatch(value: string): string {
  return value.replace(MD_LINK_RE, '$1').replace(MATCH_NOISE_RE, '');
}

function makeMatchKey(raw: string | null | undefined, sanitizeUploads = false): MatchKey {
  if (!raw?.trim()) return { key: '', truncated: false };
  const text = sanitizeUploads ? raw.replace(UPLOAD_LINK_RE, '（附件链接已省略，请在原消息查看）') : raw;
  const normalized = normalizeForMatch(text);
  return {
    key: normalized.slice(0, PREFIX_LIMIT),
    truncated: normalized.length > PREFIX_LIMIT,
  };
}

function segmentMatches(noticeSegment: string, recordKey: MatchKey): boolean {
  if (!recordKey.key) return true;
  const noticeKey = normalizeForMatch(noticeSegment);
  if (!noticeKey) return false;
  return recordKey.truncated ? noticeKey.startsWith(recordKey.key) : noticeKey === recordKey.key;
}

/** 后端 `notify_owner` 实际可能推送私聊通知的投递状态与标题映射。 */
export function ownerNoticeTitle(record: AgentRecord): string | null {
  if (record.delivery_state === 'accepted') {
    if (record.state === 'completed') return '助手已回复';
    if (record.state === 'refused') return '助手已拒答';
    if (record.state === 'failed') return '助手已回复（处理异常说明）';
    return null;
  }
  if (record.delivery_state === 'unknown') return '助手已尝试回复（送达结果待核实）';
  if (record.delivery_state === 'known_rejected') return '助手回复未送达对方';
  return null;
}

interface ParsedOwnerNotice {
  title: string;
  actorSegment: string;
  question: string;
  reply: string;
}

function parseOwnerNotice(html: string): ParsedOwnerNotice | null {
  const plain = messageText(html);
  const folded = PR370_HEADER_RE.exec(plain);
  if (folded) {
    const doc = new DOMParser().parseFromString(html, 'text/html');
    const quotes = doc.body.querySelectorAll('blockquote');
    return {
      title: folded[1]!,
      actorSegment: folded[2]!.trim(),
      question: quotes[0] ? messageText(quotes[0].innerHTML) : '',
      reply: quotes[1] ? messageText(quotes[1].innerHTML) : '',
    };
  }
  const legacy = PR369_HEADER_RE.exec(plain);
  if (legacy) {
    const qIndex = plain.indexOf('提问：');
    const rIndex = qIndex >= 0 ? plain.indexOf('回复：', qIndex + 3) : -1;
    return {
      title: legacy[1]!,
      actorSegment: legacy[2]!.trim(),
      question: qIndex >= 0 && rIndex > qIndex ? plain.slice(qIndex + 3, rIndex).trim() : '',
      reply: rIndex >= 0 ? plain.slice(rIndex + 3).trim() : '',
    };
  }
  return null;
}

function actorPrefixMatches(actorSegment: string, displayName: string): boolean {
  if (!actorSegment.startsWith(displayName)) return false;
  const next = actorSegment[displayName.length];
  return next === undefined || next === '（' || next === ' ' || next === '·';
}

export function agentRecordTimestampMs(record: AgentRecord): number {
  return Date.parse(record.received_at);
}

export function agentRecordUpdatedMs(record: AgentRecord): number {
  return Date.parse(record.updated_at);
}

/**
 * 将已加载的 `/records` 列表与聊天流中的实时同步通知做 1 对 1 去重匹配：
 * - 仅匹配后端实际可能触发通知的投递状态，分别核对标题状态、提问人边界、提问段与回复段；
 * - 短文本采用完整相等比对，避免相似提问跨页误匹配；存在歧义时保守保留原通知；
 * - 被吸收通知保留原 `ZulipMessage`，供卡片继承标读、锚点高亮、右键菜单与多选操作。
 */
export function matchOwnerSyncNotices(
  messages: ZulipMessage[],
  botUserId: number,
  records: AgentRecord[],
): { suppressedMessageIds: Set<number>; matchedMessageByInbox: Map<string, ZulipMessage> } {
  const suppressedMessageIds = new Set<number>();
  const matchedMessageByInbox = new Map<string, ZulipMessage>();

  const candidates = records
    .map((record) => {
      const expectedTitle = ownerNoticeTitle(record);
      if (expectedTitle === null) return null;
      const startMs = agentRecordTimestampMs(record);
      const endMs = Math.max(startMs, agentRecordUpdatedMs(record));
      return {
        record,
        expectedTitle,
        startMs,
        endMs,
        questionKey: makeMatchKey(record.question_text, true),
        replyKey: makeMatchKey(record.reply_text),
      };
    })
    .filter((item): item is NonNullable<typeof item> => item !== null);

  if (candidates.length === 0) return { suppressedMessageIds, matchedMessageByInbox };

  for (const message of messages) {
    if (message.sender_id !== botUserId) continue;
    const notice = parseOwnerNotice(message.content);
    if (notice === null) continue;

    const msgMs = message.timestamp * 1000;
    const matched: Array<{ inboxId: string; distance: number }> = [];

    for (const item of candidates) {
      const { record, expectedTitle, startMs, endMs, questionKey, replyKey } = item;
      if (matchedMessageByInbox.has(record.inbox_id)) continue;
      if (msgMs < startMs - 60_000 || msgMs > endMs + 300_000) continue;
      if (notice.title !== expectedTitle) continue;

      if (record.requester_binding_changed === true) {
        if (!questionKey.key && !replyKey.key) continue;
      } else {
        const displayName = record.requester_display_name.trim();
        if (!displayName || !actorPrefixMatches(notice.actorSegment, displayName)) continue;
      }
      if (!segmentMatches(notice.question, questionKey)) continue;
      if (!segmentMatches(notice.reply, replyKey)) continue;

      matched.push({ inboxId: record.inbox_id, distance: Math.abs(msgMs - endMs) });
    }

    if (matched.length === 1) {
      const chosen = matched[0]!;
      suppressedMessageIds.add(message.id);
      matchedMessageByInbox.set(chosen.inboxId, message);
    } else if (matched.length > 1) {
      matched.sort((a, b) => a.distance - b.distance);
      const [first, second] = matched;
      if (first!.distance <= 15_000 && second!.distance > first!.distance + 30_000) {
        suppressedMessageIds.add(message.id);
        matchedMessageByInbox.set(first!.inboxId, message);
      }
    }
  }

  return { suppressedMessageIds, matchedMessageByInbox };
}
