import { requestWorkDispatch } from '../../api/workDispatchTransport';
import type { AttachmentView } from '../../api/workDispatchTransport';
import type { DepartmentDispatchOption, UserDispatchOption, DispatchOptionsResponse as GeneratedOptions, DispatchWorkObjectsRequest, DispatchWorkObjectsResponse } from '../../generated/work-objects/work-objects.schemas';

export type DispatchOption = DepartmentDispatchOption | UserDispatchOption;
export type OptionScope = { kind: 'department' } | { kind: 'user'; department_id?: string };
export type DispatchTarget = DispatchWorkObjectsRequest['targets'][number];
export type DispatchMode = 'independent' | 'collaborative';
export type CompletionMode = 'submit_completes' | 'confirm_required';
export type DispatchRequest = DispatchWorkObjectsRequest & {
  dispatch_mode: DispatchMode;
  completion_mode: CompletionMode;
  lead_target: DispatchTarget | null;
  attachment_ids: string[];
};
export type DispatchOptionsResponse = GeneratedOptions & {
  can_dispatch_departments: boolean;
  can_dispatch_others: boolean;
  can_self_dispatch: boolean;
};

export type ParsedDueStatus =
  | 'resolved'
  | 'none'
  | 'past'
  | 'date_only'
  | 'ambiguous'
  | 'contradictory';

export type ParsedTargetIssueStatus =
  | 'ambiguous'
  | 'unmatched'
  | 'unauthorized'
  | 'unselectable';

export type ParsedFieldKey =
  | 'title'
  | 'kind'
  | 'requirement'
  | 'receipt_requirement'
  | 'due_at'
  | 'targets';

export interface ParsedDispatchDraft {
  title: string | null;
  kind: '通知' | '督办令' | '工作任务' | '提醒' | null;
  requirement: string | null;
  receipt_requirement: string | null;
}

export interface ParsedDispatchDue {
  status: ParsedDueStatus;
  raw_expression: string | null;
  due_at: string | null;
  beijing_display: string | null;
  resolved_date: string | null;
  message: string | null;
}

export interface ParsedTargetIssue {
  target_kind: 'department' | 'user';
  mention: string;
  status: ParsedTargetIssueStatus;
  message: string;
  candidates: DispatchOption[];
}

export interface ParsedDispatchTargets {
  scope: 'none' | 'explicit' | 'all_departments';
  matched: DispatchOption[];
  issues: ParsedTargetIssue[];
  reporting_destinations: string[];
  excluded_destinations: string[];
  unselectable_department_count: number;
  total_selectable_department_count: number;
  truncated: boolean;
}

export interface ParseDispatchNoticeResponse {
  reference_time_beijing: string;
  draft: ParsedDispatchDraft;
  due: ParsedDispatchDue;
  targets: ParsedDispatchTargets;
  unrecognized_fields: ParsedFieldKey[];
  warnings: string[];
  snapshot_version: number;
  can_dispatch_departments: boolean;
  can_dispatch_others: boolean;
  can_self_dispatch: boolean;
  directory_stale: boolean;
  directory_last_synced_at: string | null;
}

const record = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null;
const plainRecord = (v: unknown): v is Record<string, unknown> => record(v) && !Array.isArray(v);
const id = (v: unknown): v is string => typeof v === 'string' && v.length > 0 && v.length <= 128;
const nullableString = (v: unknown): v is string | null => v === null || typeof v === 'string';
const stringArray = (v: unknown): v is string[] => Array.isArray(v) && v.every((item) => typeof item === 'string');
const nonNegativeInt = (v: unknown): v is number => Number.isInteger(v) && (v as number) >= 0;

const PARSED_KINDS = new Set<string>(['通知', '督办令', '工作任务', '提醒']);
const PARSED_DUE_STATUSES = new Set<string>(['resolved', 'none', 'past', 'date_only', 'ambiguous', 'contradictory']);
const PARSED_TARGET_ISSUE_STATUSES = new Set<string>(['ambiguous', 'unmatched', 'unauthorized', 'unselectable']);
const PARSED_TARGET_SCOPES = new Set<string>(['none', 'explicit', 'all_departments']);
const PARSED_FIELD_KEYS = new Set<string>(['title', 'kind', 'requirement', 'receipt_requirement', 'due_at', 'targets']);
const UTC_SECOND_PATTERN = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;
const DATE_YMD_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

function validUtcSecond(value: unknown): value is string {
  if (typeof value !== 'string' || !UTC_SECOND_PATTERN.test(value)) return false;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) && new Date(parsed).toISOString().replace('.000Z', 'Z') === value;
}

function validDateYmd(value: unknown): value is string {
  if (typeof value !== 'string' || !DATE_YMD_PATTERN.test(value)) return false;
  const parsed = Date.parse(`${value}T00:00:00Z`);
  return Number.isFinite(parsed) && new Date(parsed).toISOString().slice(0, 10) === value;
}

function validDispatchOption(item: unknown): item is DispatchOption {
  if (!plainRecord(item) || !id(item.department_id) || typeof item.department_display_name !== 'string') return false;
  if (item.kind === 'department') return true;
  if (item.kind === 'user') return id(item.directory_user_id) && typeof item.display_name === 'string';
  return false;
}

function validParsedTargetIssue(item: unknown): item is ParsedTargetIssue {
  if (!plainRecord(item)) return false;
  if (item.target_kind !== 'department' && item.target_kind !== 'user') return false;
  if (typeof item.mention !== 'string' || typeof item.message !== 'string') return false;
  if (typeof item.status !== 'string' || !PARSED_TARGET_ISSUE_STATUSES.has(item.status)) return false;
  if (!Array.isArray(item.candidates)) return false;
  if (item.status === 'ambiguous') {
    return item.candidates.every(validDispatchOption);
  }
  return item.candidates.length === 0;
}

export function validParseNoticeResponse(value: unknown): value is ParseDispatchNoticeResponse {
  if (!plainRecord(value)) return false;
  if (typeof value.reference_time_beijing !== 'string'
    || value.reference_time_beijing.length === 0
    || !Number.isFinite(Date.parse(value.reference_time_beijing))) return false;
  if (!Number.isInteger(value.snapshot_version) || (value.snapshot_version as number) < 1) return false;
  if (typeof value.can_dispatch_departments !== 'boolean'
    || typeof value.can_dispatch_others !== 'boolean'
    || typeof value.can_self_dispatch !== 'boolean'
    || typeof value.directory_stale !== 'boolean'
    || !nullableString(value.directory_last_synced_at)) return false;
  if (!Array.isArray(value.unrecognized_fields)
    || !value.unrecognized_fields.every((field) => typeof field === 'string' && PARSED_FIELD_KEYS.has(field))) return false;
  if (!stringArray(value.warnings)) return false;

  if (!plainRecord(value.draft)) return false;
  if (!nullableString(value.draft.title)
    || !(value.draft.kind === null || (typeof value.draft.kind === 'string' && PARSED_KINDS.has(value.draft.kind)))
    || !nullableString(value.draft.requirement)
    || !nullableString(value.draft.receipt_requirement)) return false;

  if (!plainRecord(value.due)) return false;
  if (typeof value.due.status !== 'string' || !PARSED_DUE_STATUSES.has(value.due.status)) return false;
  if (!nullableString(value.due.raw_expression)
    || !nullableString(value.due.beijing_display)
    || !(value.due.resolved_date === null || validDateYmd(value.due.resolved_date))
    || !nullableString(value.due.message)) return false;
  if (value.due.status === 'resolved') {
    if (!validUtcSecond(value.due.due_at)) return false;
  } else if (value.due.due_at !== null) {
    return false;
  }

  if (!plainRecord(value.targets)) return false;
  if (typeof value.targets.scope !== 'string' || !PARSED_TARGET_SCOPES.has(value.targets.scope)) return false;
  if (!Array.isArray(value.targets.matched)
    || value.targets.matched.length > 100
    || !value.targets.matched.every(validDispatchOption)) return false;
  if (!Array.isArray(value.targets.issues) || !value.targets.issues.every(validParsedTargetIssue)) return false;
  if (!stringArray(value.targets.reporting_destinations)
    || !stringArray(value.targets.excluded_destinations)
    || !nonNegativeInt(value.targets.unselectable_department_count)
    || !nonNegativeInt(value.targets.total_selectable_department_count)
    || typeof value.targets.truncated !== 'boolean') return false;

  return true;
}

export async function parseDispatchNotice(
  text: string,
  signal?: AbortSignal,
): Promise<ParseDispatchNoticeResponse> {
  const { data: value } = await requestWorkDispatch<ParseDispatchNoticeResponse>({
    url: '/api/v1/work-objects/parse-notice',
    method: 'POST',
    data: { text },
    signal,
  });
  if (!validParseNoticeResponse(value)) throw new Error('invalid_parse_notice_response');
  return value;
}

export function validOptions(value: unknown, scope: OptionScope, limit: number): value is DispatchOptionsResponse {
  if (!record(value) || value.kind !== scope.kind || !Array.isArray(value.items) || value.items.length > limit
    || !Number.isInteger(value.snapshot_version) || (value.snapshot_version as number) < 1
    || !Number.isInteger(value.unselectable_count) || (value.unselectable_count as number) < 0
    || (value.directory_stale !== undefined && typeof value.directory_stale !== 'boolean')
    || (value.directory_last_synced_at !== undefined && value.directory_last_synced_at !== null
      && typeof value.directory_last_synced_at !== 'string')
    || !(value.next_cursor === null || (typeof value.next_cursor === 'string' && value.next_cursor.length > 0 && value.next_cursor.length <= 2048))
    || value.has_more !== (value.next_cursor !== null)) return false;
  return value.items.every((item: unknown) => record(item) && item.kind === scope.kind
    && id(item.department_id) && typeof item.department_display_name === 'string'
    && (scope.kind === 'department' || ((!scope.department_id || item.department_id === scope.department_id)
      && id(item.directory_user_id) && typeof item.display_name === 'string')));
}

export async function readOptions(
  scope: OptionScope,
  cursor?: string,
  query = '',
  signal?: AbortSignal,
): Promise<DispatchOptionsResponse> {
  const params = { ...scope, query, limit: scope.kind === 'department' ? 100 : 50, ...(cursor === undefined ? {} : { cursor }) };
  const { data: value } = await requestWorkDispatch<DispatchOptionsResponse>({
    url: '/api/v1/work-objects/dispatch-options',
    method: 'GET',
    params,
    signal,
  });
  if (!validOptions(value, scope, params.limit)) throw new Error('invalid_dispatch_options');
  return value;
}

export async function postDispatch(body: DispatchRequest, key: string): Promise<DispatchWorkObjectsResponse> {
  const result = await requestWorkDispatch<DispatchWorkObjectsResponse>({ url: '/api/v1/work-objects/dispatch', method: 'POST',
    headers: { 'Idempotency-Key': key }, data: body });
  return result.data;
}

export async function importArtifactAttachment(
  artifactId: string,
  idempotencyKey: string,
  signal?: AbortSignal,
): Promise<AttachmentView> {
  return (await requestWorkDispatch<AttachmentView>({
    url: '/api/v1/work-objects/attachments/from-artifact',
    method: 'POST',
    headers: { 'Idempotency-Key': idempotencyKey },
    data: { artifact_id: artifactId, purpose: 'task_material' },
    signal,
  })).data;
}

export function validReceipt(value: unknown, targetCount: number): value is DispatchWorkObjectsResponse {
  if (!record(value) || !Array.isArray(value.items) || value.items.length === 0
    || !Number.isInteger(value.created_count) || value.created_count !== targetCount
    || value.items.length !== targetCount || typeof value.replayed !== 'boolean') return false;
  const ids = new Set<string>();
  return value.items.every((item: unknown) => {
    if (!record(item) || typeof item.work_object_id !== 'string' || item.work_object_id.length === 0
      || ids.has(item.work_object_id) || item.state_authority !== 'internal' || item.handling_action !== 'view_only') return false;
    ids.add(item.work_object_id);
    return true;
  });
}

export function optionKey(option: DispatchOption | DispatchTarget): string {
  return JSON.stringify(option.kind === 'user'
    ? [option.kind, option.department_id, option.directory_user_id] : [option.kind, option.department_id]);
}

export function targetOf(option: DispatchOption): DispatchTarget {
  return option.kind === 'user'
    ? { kind: 'user', department_id: option.department_id, directory_user_id: option.directory_user_id }
    : { kind: 'department', department_id: option.department_id };
}

// The backend SEARCH_WHITESPACE contract includes these control separators.
export function trimDispatchText(value: string): string {
  // eslint-disable-next-line no-control-regex
  return value.replace(/^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+|[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+$/gu, '');
}
