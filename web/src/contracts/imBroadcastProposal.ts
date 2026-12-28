const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MAX_RECIPIENTS = 80;
const MAX_RECIPIENT_NAME_CHARS = 64;
const MAX_TEXT_CHARS = 10_000;
const MAX_ATTACHMENTS = 5;
const MAX_FILENAME_CHARS = 255;

export interface ImBroadcastProposalAttachment {
  readonly artifactId: string;
  readonly filename: string;
}

export interface ImBroadcastProposal {
  readonly proposalId: string;
  readonly recipients: readonly string[];
  readonly text: string;
  readonly attachments: readonly ImBroadcastProposalAttachment[];
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function hasControlChar(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) return true;
  }
  return false;
}

export function parseImBroadcastProposal(value: unknown): ImBroadcastProposal | null {
  if (!isPlainRecord(value)) return null;
  const keys = Object.keys(value);
  if (
    keys.length !== 4
    || !('proposal_id' in value)
    || !('recipients' in value)
    || !('text' in value)
    || !('attachments' in value)
  ) {
    return null;
  }

  if (typeof value.proposal_id !== 'string' || !UUID_PATTERN.test(value.proposal_id)) {
    return null;
  }

  if (!Array.isArray(value.recipients) || value.recipients.length > MAX_RECIPIENTS) {
    return null;
  }
  const recipients: string[] = [];
  const seenRecipients = new Set<string>();
  for (const item of value.recipients) {
    if (typeof item !== 'string' || hasControlChar(item)) return null;
    const trimmed = item.trim();
    if (!trimmed || Array.from(trimmed).length > MAX_RECIPIENT_NAME_CHARS) return null;
    if (!seenRecipients.has(trimmed)) {
      seenRecipients.add(trimmed);
      recipients.push(trimmed);
    }
  }

  if (typeof value.text !== 'string' || Array.from(value.text).length > MAX_TEXT_CHARS) {
    return null;
  }

  if (!Array.isArray(value.attachments) || value.attachments.length > MAX_ATTACHMENTS) {
    return null;
  }
  const attachments: ImBroadcastProposalAttachment[] = [];
  const seenArtifacts = new Set<string>();
  for (const item of value.attachments) {
    if (!isPlainRecord(item)) return null;
    const itemKeys = Object.keys(item);
    if (itemKeys.length !== 2 || !('artifact_id' in item) || !('filename' in item)) {
      return null;
    }
    if (typeof item.artifact_id !== 'string' || !UUID_PATTERN.test(item.artifact_id)) {
      return null;
    }
    if (typeof item.filename !== 'string' || hasControlChar(item.filename)) {
      return null;
    }
    const filename = item.filename.trim();
    if (!filename || Array.from(filename).length > MAX_FILENAME_CHARS) {
      return null;
    }
    const normalizedId = item.artifact_id.toLowerCase();
    if (!seenArtifacts.has(normalizedId)) {
      seenArtifacts.add(normalizedId);
      attachments.push({ artifactId: item.artifact_id, filename });
    }
  }

  return {
    proposalId: value.proposal_id,
    recipients,
    text: value.text,
    attachments,
  };
}
