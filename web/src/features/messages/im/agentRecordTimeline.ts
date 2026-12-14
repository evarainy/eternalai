import type { AgentRecord } from '../personalAgentApi';
import type { ZulipMessage } from '../zulip/types';
import { messageText } from './viewModel';

const NOTICE_TITLES = '(?:助手已回复（处理异常说明）|助手已回复|助手已拒答|助手已尝试回复（送达结果待核实）|助手回复未送达对方)';
const PR370_HEADER_RE = new RegExp(`^聊天记录\\s*（2\\s*条，来自「(${NOTICE_TITLES})\\s*·\\s*([^」]+)」）`, 'u');
const PR369_HEADER_RE = new RegExp(`^(${NOTICE_TITLES})\\s+提问人：(.+)`, 'u');
const UPLOAD_LINK_RE = /!?\[[^[\]\r\n]*\]\(\/user_uploads\/[^)\r\n]*\)|\/user_uploads\/[^\s<>()[\]，。；！？、（）]*/gu;
const MD_LINK_RE = /\[([^\]\r\n]+)\]\([^)\r\n]+\)/gu;
const MATCH_NOISE_RE = /[\s*_`~#>[\]()\\]+/gu;

function normalizeForMatch(value: string): string {
  return value.replace(MD_LINK_RE, '$1').replace(MATCH_NOISE_RE, '');
}

function noticeQuestionMatchKey(questionText: string | null | undefined): string {
  if (!questionText?.trim()) return '';
  const sanitized = questionText.replace(UPLOAD_LINK_RE, '（附件链接已省略，请在原消息查看）');
  return normalizeForMatch(sanitized).slice(0, 48);
}

function noticeReplyMatchKey(replyText: string | null | undefined): string {
  if (!replyText?.trim()) return '';
  return normalizeForMatch(replyText).slice(0, 48);
}

/** 后端 `notify_owner` 仅在以下投递状态才会推送私聊通知。 */
function expectedOwnerNoticeTitle(record: AgentRecord): string | null {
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

function parseNoticeHeader(plain: string): { title: string; actorSegment: string } | null {
  const folded = PR370_HEADER_RE.exec(plain);
  if (folded) return { title: folded[1]!, actorSegment: folded[2]!.trim() };
  const legacy = PR369_HEADER_RE.exec(plain);
  if (legacy) return { title: legacy[1]!, actorSegment: legacy[2]!.trim() };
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
 * - 仅匹配后端实际可能触发通知的投递状态，并核对通知标题中的状态/提问人与问答正文特征；
 * - 存在歧义时保守保留原通知，避免误吞未加载记录或将 `data-message-id` 挂到错误卡片；
 * - 被吸收通知的 Zulip `message.id` 会保留给对应卡片，用于未读标读与锚点高亮。
 */
export function matchOwnerSyncNotices(
  messages: ZulipMessage[],
  botUserId: number,
  records: AgentRecord[],
): { suppressedMessageIds: Set<number>; matchedMessageIdByInbox: Map<string, number> } {
  const suppressedMessageIds = new Set<number>();
  const matchedMessageIdByInbox = new Map<string, number>();
  if (records.length === 0) return { suppressedMessageIds, matchedMessageIdByInbox };

  const candidates = records
    .map((record) => {
      const expectedTitle = expectedOwnerNoticeTitle(record);
      if (expectedTitle === null) return null;
      const startMs = agentRecordTimestampMs(record);
      const endMs = Math.max(startMs, agentRecordUpdatedMs(record));
      return {
        record,
        expectedTitle,
        startMs,
        endMs,
        questionKey: noticeQuestionMatchKey(record.question_text),
        replyKey: noticeReplyMatchKey(record.reply_text),
      };
    })
    .filter((item): item is NonNullable<typeof item> => item !== null);

  if (candidates.length === 0) return { suppressedMessageIds, matchedMessageIdByInbox };

  for (const message of messages) {
    if (message.sender_id !== botUserId) continue;
    const plain = messageText(message.content);
    const header = parseNoticeHeader(plain);
    if (header === null) continue;

    const msgMs = message.timestamp * 1000;
    const plainKey = normalizeForMatch(plain);
    const matched: Array<{ inboxId: string; distance: number }> = [];

    for (const item of candidates) {
      const { record, expectedTitle, startMs, endMs, questionKey, replyKey } = item;
      if (matchedMessageIdByInbox.has(record.inbox_id)) continue;
      if (msgMs < startMs - 60_000 || msgMs > endMs + 300_000) continue;
      if (header.title !== expectedTitle) continue;

      if (record.requester_binding_changed === true) {
        if (questionKey.length < 2 && replyKey.length < 2) continue;
      } else {
        const displayName = record.requester_display_name.trim();
        if (!displayName || !actorPrefixMatches(header.actorSegment, displayName)) continue;
      }
      if (questionKey.length >= 2 && !plainKey.includes(questionKey)) continue;
      if (replyKey.length >= 2 && !plainKey.includes(replyKey)) continue;

      matched.push({ inboxId: record.inbox_id, distance: Math.abs(msgMs - endMs) });
    }

    if (matched.length === 1) {
      const chosen = matched[0]!;
      suppressedMessageIds.add(message.id);
      matchedMessageIdByInbox.set(chosen.inboxId, message.id);
    } else if (matched.length > 1) {
      matched.sort((a, b) => a.distance - b.distance);
      const [first, second] = matched;
      if (first!.distance <= 15_000 && second!.distance > first!.distance + 30_000) {
        suppressedMessageIds.add(message.id);
        matchedMessageIdByInbox.set(first!.inboxId, message.id);
      }
    }
  }

  return { suppressedMessageIds, matchedMessageIdByInbox };
}
