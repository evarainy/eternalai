const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MAX_RECIPIENTS = 80;
const MAX_RECIPIENT_NAME_CHARS = 64;
const MAX_TEXT_CHARS = 10_000;
const MAX_ATTACHMENTS = 5;
const MAX_FILENAME_CHARS = 255;

const TOP_LEVEL_KEYS: ReadonlySet<string> = new Set([
  'proposal_id',
  'recipients',
  'text',
  'attachments',
  'resolved_recipients',
  'audience_meta',
]);

const RESOLVED_RECIPIENT_KEYS: ReadonlySet<string> = new Set([
  'key',
  'name',
  'department',
  'job_title',
  'matched_by',
  'identity_status',
  'zulip_user_id',
  'directory_ref',
  'is_unit_leader',
]);

const AUDIENCE_META_KEYS: ReadonlySet<string> = new Set([
  'summary',
  'original_scope',
  'total_matched',
  'included_count',
  'excluded_self',
  'directory_stale',
  'directory_synced_at',
  'snapshot_version',
  'unresolved_count',
  'deputy_excluded_count',
  'empty_head_departments',
  'notes',
]);

export type ImBroadcastIdentityStatus =
  | 'zulip_verified'
  | 'old_directory_ref'
  | 'mapping_unavailable';

export interface ImBroadcastProposalAttachment {
  readonly artifactId: string;
  readonly filename: string;
}

export interface ImBroadcastResolvedRecipient {
  readonly key: string;
  readonly name: string;
  readonly department: string;
  readonly jobTitle?: string;
  readonly matchedBy: string;
  readonly identityStatus: ImBroadcastIdentityStatus;
  readonly zulipUserId?: number;
  readonly directoryRef?: string;
  readonly isUnitLeader?: boolean;
}

export interface ImBroadcastAudienceMeta {
  readonly summary: string;
  readonly originalScope: string;
  readonly totalMatched: number;
  readonly includedCount: number;
  readonly excludedSelf: boolean;
  readonly directoryStale: boolean;
  readonly directorySyncedAt: string | null;
  readonly snapshotVersion: number;
  readonly unresolvedCount: number;
  readonly deputyExcludedCount: number;
  readonly emptyHeadDepartments: readonly string[];
  readonly notes: readonly string[];
}

export interface ImBroadcastProposal {
  readonly proposalId: string;
  readonly recipients: readonly string[];
  readonly text: string;
  readonly attachments: readonly ImBroadcastProposalAttachment[];
  readonly resolvedRecipients?: readonly ImBroadcastResolvedRecipient[];
  readonly audienceMeta?: ImBroadcastAudienceMeta;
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

function isNonNegativeInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function isPositiveInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0;
}

function parseSingleLineNonEmpty(value: unknown, maxChars?: number): string | null {
  if (typeof value !== 'string' || hasControlChar(value)) return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  if (maxChars !== undefined && Array.from(trimmed).length > maxChars) return null;
  return trimmed;
}

function parseResolvedRecipients(value: unknown): readonly ImBroadcastResolvedRecipient[] | null {
  if (!Array.isArray(value) || value.length > MAX_RECIPIENTS) return null;
  const out: ImBroadcastResolvedRecipient[] = [];
  const seenKeys = new Set<string>();
  for (const item of value) {
    if (!isPlainRecord(item)) return null;
    for (const k of Object.keys(item)) {
      if (!RESOLVED_RECIPIENT_KEYS.has(k)) return null;
    }

    if (typeof item.key !== 'string' || hasControlChar(item.key) || !item.key.trim()) {
      return null;
    }
    if (seenKeys.has(item.key)) return null;
    seenKeys.add(item.key);

    const name = parseSingleLineNonEmpty(item.name, MAX_RECIPIENT_NAME_CHARS);
    const department = parseSingleLineNonEmpty(item.department);
    const matchedBy = parseSingleLineNonEmpty(item.matched_by);
    if (name === null || department === null || matchedBy === null) return null;

    let jobTitle: string | undefined;
    if ('job_title' in item && item.job_title !== null && item.job_title !== undefined) {
      if (typeof item.job_title !== 'string' || hasControlChar(item.job_title)) return null;
      const trimmedTitle = item.job_title.trim();
      if (trimmedTitle) jobTitle = trimmedTitle;
    }

    const identityStatus = item.identity_status;
    if (
      identityStatus !== 'zulip_verified'
      && identityStatus !== 'old_directory_ref'
      && identityStatus !== 'mapping_unavailable'
    ) {
      return null;
    }

    const hasZulipId = 'zulip_user_id' in item && item.zulip_user_id !== undefined;
    const hasDirectoryRef = 'directory_ref' in item && item.directory_ref !== undefined;
    let zulipUserId: number | undefined;
    let directoryRef: string | undefined;

    if (identityStatus === 'zulip_verified') {
      if (!hasZulipId || hasDirectoryRef || !isPositiveInt(item.zulip_user_id)) return null;
      zulipUserId = item.zulip_user_id;
    } else if (identityStatus === 'old_directory_ref') {
      if (
        !hasDirectoryRef
        || hasZulipId
        || typeof item.directory_ref !== 'string'
        || hasControlChar(item.directory_ref)
        || !item.directory_ref.trim()
      ) {
        return null;
      }
      directoryRef = item.directory_ref;
    } else if (hasZulipId || hasDirectoryRef) {
      return null;
    }

    let isUnitLeader: boolean | undefined;
    if ('is_unit_leader' in item && item.is_unit_leader !== undefined) {
      if (typeof item.is_unit_leader !== 'boolean') return null;
      isUnitLeader = item.is_unit_leader;
    }

    out.push({
      key: item.key,
      name,
      department,
      ...(jobTitle !== undefined ? { jobTitle } : {}),
      matchedBy,
      identityStatus,
      ...(zulipUserId !== undefined ? { zulipUserId } : {}),
      ...(directoryRef !== undefined ? { directoryRef } : {}),
      ...(isUnitLeader !== undefined ? { isUnitLeader } : {}),
    });
  }
  return out;
}

function parseAudienceMeta(value: unknown): ImBroadcastAudienceMeta | null {
  if (!isPlainRecord(value)) return null;
  const keys = Object.keys(value);
  if (keys.length !== AUDIENCE_META_KEYS.size) return null;
  for (const k of keys) {
    if (!AUDIENCE_META_KEYS.has(k)) return null;
  }

  if (typeof value.summary !== 'string' || typeof value.original_scope !== 'string') return null;
  if (
    !isNonNegativeInt(value.total_matched)
    || !isNonNegativeInt(value.included_count)
    || !isNonNegativeInt(value.snapshot_version)
    || !isNonNegativeInt(value.unresolved_count)
    || !isNonNegativeInt(value.deputy_excluded_count)
  ) {
    return null;
  }
  if (
    typeof value.excluded_self !== 'boolean'
    || typeof value.directory_stale !== 'boolean'
  ) {
    return null;
  }
  let directorySyncedAt: string | null;
  if (value.directory_synced_at === null) {
    directorySyncedAt = null;
  } else if (typeof value.directory_synced_at === 'string' && !hasControlChar(value.directory_synced_at)) {
    directorySyncedAt = value.directory_synced_at;
  } else {
    return null;
  }

  if (!Array.isArray(value.empty_head_departments)) return null;
  const emptyHeadDepartments: string[] = [];
  for (const dept of value.empty_head_departments) {
    const parsed = parseSingleLineNonEmpty(dept);
    if (parsed === null) return null;
    emptyHeadDepartments.push(parsed);
  }

  if (!Array.isArray(value.notes)) return null;
  const notes: string[] = [];
  for (const note of value.notes) {
    if (typeof note !== 'string') return null;
    notes.push(note);
  }

  return {
    summary: value.summary,
    originalScope: value.original_scope,
    totalMatched: value.total_matched,
    includedCount: value.included_count,
    excludedSelf: value.excluded_self,
    directoryStale: value.directory_stale,
    directorySyncedAt,
    snapshotVersion: value.snapshot_version,
    unresolvedCount: value.unresolved_count,
    deputyExcludedCount: value.deputy_excluded_count,
    emptyHeadDepartments,
    notes,
  };
}

export function parseImBroadcastProposal(value: unknown): ImBroadcastProposal | null {
  if (!isPlainRecord(value)) return null;
  const keys = Object.keys(value);
  if (
    !('proposal_id' in value)
    || !('recipients' in value)
    || !('text' in value)
    || !('attachments' in value)
  ) {
    return null;
  }
  for (const k of keys) {
    if (!TOP_LEVEL_KEYS.has(k)) return null;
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

  let resolvedRecipients: readonly ImBroadcastResolvedRecipient[] | undefined;
  if ('resolved_recipients' in value && value.resolved_recipients !== undefined) {
    const parsed = parseResolvedRecipients(value.resolved_recipients);
    if (parsed === null) return null;
    resolvedRecipients = parsed;
  }

  if (recipients.length + (resolvedRecipients?.length ?? 0) > MAX_RECIPIENTS) {
    return null;
  }

  let audienceMeta: ImBroadcastAudienceMeta | undefined;
  if ('audience_meta' in value && value.audience_meta !== undefined) {
    const parsed = parseAudienceMeta(value.audience_meta);
    if (parsed === null) return null;
    audienceMeta = parsed;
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
    ...(resolvedRecipients !== undefined ? { resolvedRecipients } : {}),
    ...(audienceMeta !== undefined ? { audienceMeta } : {}),
  };
}
