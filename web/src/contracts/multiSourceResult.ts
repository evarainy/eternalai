import { parseSheetFillResult, type SheetFillResultView } from './sheetFillResult';

export type SourceRetention = 'normal' | 'temporary';

export type SourceCompletion = 'complete' | 'partial' | 'none';

export type SourceBranchStatus =
  | 'completed'
  | 'stale'
  | 'blocked'
  | 'failed'
  | 'timeout'
  | 'cancelled'
  | 'not_run';

export type SourceActionKind =
  | 'u8_verify'
  | 'bind_oa'
  | 'bind_zhyw'
  | 'bind_u8'
  | 'bind_zhzx'
  | 'connect_emobile'
  | 'clarify_scope'
  | 'next_page'
  | 'open_source';

export interface SourceActionView {
  readonly kind: SourceActionKind;
  readonly label: string;
  readonly reference: string | null;
  readonly destination?: string | null;
  readonly resourceId?: string | null;
}

export interface SourceCoverageView {
  readonly page: number | null;
  readonly pageSize: number | null;
  readonly total: number | null;
  readonly rawCount: number | null;
  readonly distinctCount: number | null;
  readonly returnedCount: number | null;
  readonly hasMore: boolean | null;
  readonly hasMoreBasis: string | null;
  readonly truncated: boolean;
}

export type SummaryCoverageKind = 'complete' | 'partial' | 'unknown';

export type RawRowCoverageKind =
  | 'complete'
  | 'partial_paginated'
  | 'partial_fuzzy'
  | 'unknown';

export type FieldReturnKind = 'complete' | 'partial' | 'unknown';

export type ModelViewTruncationKind = 'none' | 'truncated' | 'unknown';

export interface SourceBranchCoverage4DView {
  readonly summaryCoverage: SummaryCoverageKind;
  readonly rawRowCoverage: RawRowCoverageKind;
  readonly fieldReturn: FieldReturnKind;
  readonly modelViewTruncation: ModelViewTruncationKind;
}

export type FieldObservationKind =
  | 'present'
  | 'explicit_zero'
  | 'empty_value'
  | 'field_missing_or_invisible'
  | 'proven_row_absent'
  | 'unknown';

export interface FieldObservationView {
  readonly kind: FieldObservationKind;
  readonly value?: unknown;
}

export interface SourceBranchDisplayMetaView {
  readonly coverage4d?: SourceBranchCoverage4DView;
  readonly fieldObservations?: readonly Readonly<Record<string, FieldObservationView>>[];
  readonly rowAbsence?: string;
  readonly matchMode?: string;
  readonly summaryConfirmedScope?: Record<string, unknown>;
  readonly sourceConfirmedScope?: Record<string, unknown>;
  readonly parameterDifferences?: readonly string[];
  readonly gaps?: readonly string[];
}

export interface SourceBranchView {
  readonly id: string;
  readonly target: string;
  readonly source: string;
  readonly capabilityId: string | null;
  readonly capabilityVersion: string | null;
  readonly status: SourceBranchStatus;
  readonly errorCode: string | null;
  readonly summary: string;
  readonly scope: Record<string, unknown>;
  readonly observedAt: string | null;
  readonly readAt: string | null;
  readonly data: Record<string, unknown> | null;
  readonly coverage: SourceCoverageView | null;
  readonly actions: readonly SourceActionView[];
  readonly retention: SourceRetention;
  readonly displayMeta?: SourceBranchDisplayMetaView;
}

interface SourceClarificationView {
  readonly version: 1;
  readonly question: string;
  readonly branchId: string | null;
}

export interface MultiSourceResultView {
  readonly kind: 'multi_source_result';
  readonly version: 1;
  readonly completion: SourceCompletion;
  readonly retention: SourceRetention;
  readonly branches: readonly SourceBranchView[];
  readonly clarification?: SourceClarificationView;
  readonly hasConfirmationData: boolean;
  readonly sheetFillResult?: SheetFillResultView;
}

export const SOURCE_ACTION_REF_PATTERN = /^[A-Za-z0-9_-]{32}$/;

const COMPLETIONS = new Set<SourceCompletion>(['complete', 'partial', 'none']);
const RETENTIONS = new Set<SourceRetention>(['normal', 'temporary']);
const BRANCH_STATUSES = new Set<SourceBranchStatus>([
  'completed',
  'stale',
  'blocked',
  'failed',
  'timeout',
  'cancelled',
  'not_run',
]);
const ACTION_KINDS = new Set<SourceActionKind>([
  'u8_verify',
  'bind_oa',
  'bind_zhyw',
  'bind_u8',
  'bind_zhzx',
  'connect_emobile',
  'clarify_scope',
  'next_page',
  'open_source',
]);
const EPHEMERAL_OPEN_SOURCE_DESTINATIONS = new Set<string>([
  'file_download',
  'zulip_attachment',
  'emobile_attachment',
  'browser_run',
  'mcp_operation',
]);
const SUMMARY_COVERAGES = new Set<SummaryCoverageKind>(['complete', 'partial', 'unknown']);
const RAW_ROW_COVERAGES = new Set<RawRowCoverageKind>([
  'complete',
  'partial_paginated',
  'partial_fuzzy',
  'unknown',
]);
const FIELD_RETURNS = new Set<FieldReturnKind>(['complete', 'partial', 'unknown']);
const MODEL_VIEW_TRUNCATIONS = new Set<ModelViewTruncationKind>([
  'none',
  'truncated',
  'unknown',
]);
const FIELD_OBSERVATION_KINDS = new Set<FieldObservationKind>([
  'present',
  'explicit_zero',
  'empty_value',
  'field_missing_or_invisible',
  'proven_row_absent',
  'unknown',
]);
// Mirrors backend `app/chat_sources.py` `history_projection` allowlist for temporary/mixed turns.
const TEMPORARY_HISTORY_CAPABILITIES: Readonly<Record<string, { readonly source: string; readonly title: string }>> = {
  'menjin.get_stats': { source: 'menjin', title: '智能门禁期间进出统计' },
  'menjin.get_in_prison': { source: 'menjin', title: '智能门禁当前在内' },
  'menjin.list_gates': { source: 'menjin', title: '智能门禁门岗' },
  'zhzx.get_situation': { source: 'zhzx', title: '指挥中心监管态势' },
  'zhzx.get_duty_roster': { source: 'zhzx', title: '指挥中心月度值班表' },
  'zhzx.list_duty_logs': { source: 'zhzx', title: '指挥中心值班日志' },
  'zhzx.list_supervision': { source: 'zhzx', title: '指挥中心督察督导' },
  'zhzx.list_hazards': { source: 'zhzx', title: '指挥中心问题隐患' },
  'zhzx.list_reports': { source: 'zhzx', title: '指挥中心协调处置报表' },
  'zhzx.list_daily_reports': { source: 'zhzx', title: '指挥中心数据日报' },
  'zhyw.get_summary': { source: 'zhyw', title: '综合业务押犯态势' },
  'zhyw.list_todos': { source: 'zhyw', title: '综合业务待办' },
  'tijian.list_events': { source: 'tijian', title: '职工体检活动列表' },
  'erp.list_depts': { source: 'erp', title: 'ERP 分公司目录' },
  'oa.list_pending_documents': { source: 'oa', title: 'OA 待阅公文' },
  'oa.list_pending_workflows': { source: 'oa', title: 'OA 待办事宜' },
  'oa.list_system_messages': { source: 'oa', title: 'OA 系统消息' },
  'desk.list_memos': { source: 'desk', title: '我的备忘录' },
  'work.list_assigned': { source: 'work', title: '工作台到期与待办分类' },
  'work.list_sent': { source: 'work', title: '我交办的事项' },
  'work.list_series': { source: 'work', title: '周期事项' },
  'work.list_completed': { source: 'work', title: '工作台近三十天办结' },
  'u8.get_budget': { source: 'u8', title: 'U8 预算执行' },
};
const HISTORY_TIMESTAMP_PATTERN = /^[0-9T Z:+.-]+$/;

function safeHistoryTimestamp(value: string | null): string | null {
  if (value === null || !HISTORY_TIMESTAMP_PATTERN.test(value)) return null;
  return Number.isFinite(Date.parse(value)) ? value : null;
}

function hasBranchClarificationOrCandidates(branch: SourceBranchView): boolean {
  if (branch.errorCode === 'needs_binding_scope') return true;
  if (Array.isArray(branch.actions) && branch.actions.some((action) => action.kind === 'clarify_scope')) {
    return true;
  }
  if (Array.isArray(branch.data?.candidates) && branch.data.candidates.length > 0) {
    return true;
  }
  return false;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function optionalInt(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) ? value : null;
}

function optionalString(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null;
}

function optionalBoolean(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null;
}

function parseCoverage(value: unknown): SourceCoverageView | null {
  if (!isPlainRecord(value)) return null;
  return {
    page: optionalInt(value.page),
    pageSize: optionalInt(value.page_size),
    total: optionalInt(value.total),
    rawCount: optionalInt(value.raw_count),
    distinctCount: optionalInt(value.distinct_count),
    returnedCount: optionalInt(value.returned_count),
    hasMore: optionalBoolean(value.has_more),
    hasMoreBasis: optionalString(value.has_more_basis),
    truncated: value.truncated === true,
  };
}

function parseActions(value: unknown, readOnly: boolean): readonly SourceActionView[] {
  if (readOnly || !Array.isArray(value)) return [];
  const actions: SourceActionView[] = [];
  for (const item of value) {
    if (!isPlainRecord(item)) continue;
    if (typeof item.kind !== 'string' || !ACTION_KINDS.has(item.kind as SourceActionKind)) continue;
    if (typeof item.label !== 'string' || !item.label.trim()) continue;
    const kind = item.kind as SourceActionKind;
    const rawRef = item.reference;
    const reference =
      typeof rawRef === 'string' && SOURCE_ACTION_REF_PATTERN.test(rawRef) ? rawRef : null;
    // Per contract, next_page is only shown when it carries a valid opaque continuation reference.
    if (kind === 'next_page' && reference === null) continue;
    const destination = optionalString(item.destination);
    if (kind === 'open_source' && destination === null) continue;
    const rawResourceId = optionalString(item.resource_id);
    const resourceId = rawResourceId !== null && rawResourceId.length <= 512 ? rawResourceId : null;
    actions.push({
      kind,
      label: item.label.trim(),
      reference,
      ...(destination !== null ? { destination } : {}),
      ...(resourceId !== null ? { resourceId } : {}),
    });
  }
  return actions;
}

function optionalNonEmptyStringArray(value: unknown): readonly string[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const items = value
    .filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
    .map((item) => item.trim());
  return items.length > 0 ? items : undefined;
}

function parseCoverage4D(value: unknown): SourceBranchCoverage4DView | undefined {
  if (!isPlainRecord(value)) return undefined;
  const hasKnownKey =
    typeof value.summary_coverage === 'string' ||
    typeof value.raw_row_coverage === 'string' ||
    typeof value.field_return === 'string' ||
    typeof value.model_view_truncation === 'string';
  if (!hasKnownKey) return undefined;
  const summaryCoverage =
    typeof value.summary_coverage === 'string' &&
    SUMMARY_COVERAGES.has(value.summary_coverage as SummaryCoverageKind)
      ? (value.summary_coverage as SummaryCoverageKind)
      : 'unknown';
  const rawRowCoverage =
    typeof value.raw_row_coverage === 'string' &&
    RAW_ROW_COVERAGES.has(value.raw_row_coverage as RawRowCoverageKind)
      ? (value.raw_row_coverage as RawRowCoverageKind)
      : 'unknown';
  const fieldReturn =
    typeof value.field_return === 'string' &&
    FIELD_RETURNS.has(value.field_return as FieldReturnKind)
      ? (value.field_return as FieldReturnKind)
      : 'unknown';
  const modelViewTruncation =
    typeof value.model_view_truncation === 'string' &&
    MODEL_VIEW_TRUNCATIONS.has(value.model_view_truncation as ModelViewTruncationKind)
      ? (value.model_view_truncation as ModelViewTruncationKind)
      : 'unknown';
  return {
    summaryCoverage,
    rawRowCoverage,
    fieldReturn,
    modelViewTruncation,
  };
}

function parseFieldObservations(
  value: unknown,
): readonly Readonly<Record<string, FieldObservationView>>[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const rows: Readonly<Record<string, FieldObservationView>>[] = [];
  for (const rawRow of value) {
    if (!isPlainRecord(rawRow)) continue;
    const row: Record<string, FieldObservationView> = {};
    for (const [key, rawObs] of Object.entries(rawRow)) {
      if (
        !isPlainRecord(rawObs) ||
        typeof rawObs.kind !== 'string' ||
        !FIELD_OBSERVATION_KINDS.has(rawObs.kind as FieldObservationKind)
      ) {
        continue;
      }
      const kind = rawObs.kind as FieldObservationKind;
      row[key] = Object.prototype.hasOwnProperty.call(rawObs, 'value')
        ? { kind, value: rawObs.value }
        : { kind };
    }
    if (Object.keys(row).length > 0) {
      rows.push(row);
    }
  }
  return rows.length > 0 ? rows : undefined;
}

function parseDisplayMeta(value: unknown): SourceBranchDisplayMetaView | undefined {
  if (!isPlainRecord(value)) return undefined;
  // Never duplicate observed_at / read_at in displayMeta; reuse branch.observedAt / branch.readAt.
  const coverage4d = parseCoverage4D(value.coverage_4d);
  const fieldObservations = parseFieldObservations(value.field_observations);
  const rowAbsence =
    typeof value.row_absence === 'string' && value.row_absence.trim().length > 0
      ? value.row_absence.trim()
      : undefined;
  const matchMode =
    typeof value.match_mode === 'string' && value.match_mode.trim().length > 0
      ? value.match_mode.trim()
      : undefined;
  const summaryConfirmedScope =
    isPlainRecord(value.summary_confirmed_scope) &&
    Object.keys(value.summary_confirmed_scope).length > 0
      ? { ...value.summary_confirmed_scope }
      : undefined;
  const sourceConfirmedScope =
    isPlainRecord(value.source_confirmed_scope) &&
    Object.keys(value.source_confirmed_scope).length > 0
      ? { ...value.source_confirmed_scope }
      : undefined;
  const parameterDifferences = optionalNonEmptyStringArray(value.parameter_differences);
  const gaps = optionalNonEmptyStringArray(value.gaps);
  if (
    coverage4d === undefined &&
    fieldObservations === undefined &&
    rowAbsence === undefined &&
    matchMode === undefined &&
    summaryConfirmedScope === undefined &&
    sourceConfirmedScope === undefined &&
    parameterDifferences === undefined &&
    gaps === undefined
  ) {
    return undefined;
  }
  return {
    ...(coverage4d === undefined ? {} : { coverage4d }),
    ...(fieldObservations === undefined ? {} : { fieldObservations }),
    ...(rowAbsence === undefined ? {} : { rowAbsence }),
    ...(matchMode === undefined ? {} : { matchMode }),
    ...(summaryConfirmedScope === undefined ? {} : { summaryConfirmedScope }),
    ...(sourceConfirmedScope === undefined ? {} : { sourceConfirmedScope }),
    ...(parameterDifferences === undefined ? {} : { parameterDifferences }),
    ...(gaps === undefined ? {} : { gaps }),
  };
}

function parseBranch(value: unknown, readOnly: boolean): SourceBranchView | null {
  if (!isPlainRecord(value)) return null;
  if (
    typeof value.id !== 'string' ||
    !value.id.trim() ||
    typeof value.target !== 'string' ||
    typeof value.source !== 'string' ||
    !value.source.trim() ||
    typeof value.status !== 'string' ||
    !BRANCH_STATUSES.has(value.status as SourceBranchStatus) ||
    typeof value.summary !== 'string'
  ) {
    return null;
  }
  if (
    value.capability_id !== null &&
    value.capability_id !== undefined &&
    typeof value.capability_id !== 'string'
  ) {
    return null;
  }
  if (
    value.capability_version !== null &&
    value.capability_version !== undefined &&
    typeof value.capability_version !== 'string'
  ) {
    return null;
  }
  const retentionRaw = value.retention ?? 'normal';
  if (typeof retentionRaw !== 'string' || !RETENTIONS.has(retentionRaw as SourceRetention)) {
    return null;
  }
  const scope = isPlainRecord(value.scope) ? value.scope : {};
  const data = isPlainRecord(value.data) ? value.data : null;
  const displayMeta =
    readOnly && retentionRaw === 'temporary' ? undefined : parseDisplayMeta(value.display_meta);
  return {
    id: value.id,
    target: value.target,
    source: value.source,
    capabilityId: optionalString(value.capability_id),
    capabilityVersion: optionalString(value.capability_version),
    status: value.status as SourceBranchStatus,
    errorCode: optionalString(value.error_code),
    summary: value.summary,
    scope,
    observedAt: optionalString(value.observed_at),
    readAt: optionalString(value.read_at),
    data,
    coverage: parseCoverage(value.coverage),
    actions: parseActions(value.actions, readOnly),
    retention: retentionRaw as SourceRetention,
    ...(displayMeta === undefined ? {} : { displayMeta }),
  };
}

function parseClarification(
  value: unknown,
  branchIds: ReadonlySet<string>,
): SourceClarificationView | undefined {
  if (!isPlainRecord(value) || value.version !== 1 || typeof value.question !== 'string') {
    return undefined;
  }
  const question = value.question.trim();
  if (!question || [...value.question].length > 200) return undefined;
  return {
    version: 1,
    question,
    branchId: typeof value.branch_id === 'string' && branchIds.has(value.branch_id)
      ? value.branch_id
      : null,
  };
}

export function parseMultiSourceResult(
  value: unknown,
  options?: { readonly readOnly?: boolean },
): MultiSourceResultView | null {
  if (!isPlainRecord(value)) return null;
  if (value.kind !== 'multi_source_result' || value.version !== 1) return null;
  if (
    typeof value.completion !== 'string' ||
    !COMPLETIONS.has(value.completion as SourceCompletion) ||
    typeof value.retention !== 'string' ||
    !RETENTIONS.has(value.retention as SourceRetention) ||
    !Array.isArray(value.branches)
  ) {
    return null;
  }
  const readOnly = options?.readOnly === true;
  const branches: SourceBranchView[] = [];
  const seenIds = new Set<string>();
  for (const rawBranch of value.branches) {
    const parsed = parseBranch(rawBranch, readOnly);
    if (parsed === null || seenIds.has(parsed.id)) return null;
    seenIds.add(parsed.id);
    branches.push(parsed);
  }
  const clarification = readOnly ? undefined : parseClarification(value.clarification, seenIds);
  let sheetFillResult: SheetFillResultView | undefined;
  if (
    Object.prototype.hasOwnProperty.call(value, 'sheet_fill_result')
    && value.sheet_fill_result !== null
    && value.sheet_fill_result !== undefined
  ) {
    const parsedSheet = parseSheetFillResult(value.sheet_fill_result);
    if (parsedSheet === null) {
      if (!readOnly) return null;
    } else {
      sheetFillResult = parsedSheet;
    }
  }
  const hasTemporaryBranch = branches.some((branch) => branch.retention === 'temporary');
  const rawCompletion = value.completion as SourceCompletion;
  const hasPartialBranch = branches.some((branch) => isPartialBranchCoverage(branch));
  const completion: SourceCompletion =
    rawCompletion === 'complete' && (hasPartialBranch || value.clarification != null)
      ? 'partial'
      : rawCompletion;
  return {
    kind: 'multi_source_result',
    version: 1,
    completion,
    retention:
      value.clarification != null || hasTemporaryBranch
        ? 'temporary'
        : (value.retention as SourceRetention),
    branches,
    ...(clarification === undefined ? {} : { clarification }),
    hasConfirmationData:
      isPlainRecord(value.confirmation_data),
    ...(sheetFillResult === undefined ? {} : { sheetFillResult }),
  };
}

export function isTemporaryMultiSource(result: MultiSourceResultView | undefined): boolean {
  if (result === undefined) return false;
  if (!Array.isArray(result.branches)) return true;
  return (
    result.clarification !== undefined ||
    result.retention !== 'normal' ||
    result.branches.some((branch) => branch?.retention !== 'normal')
  );
}

/**
 * True when a multi-source result has top-level temporary retention / top-level clarification OR
 * any blocked / in-branch scope-clarification / candidate-list branch whose raw summary must not
 * leak through copy, forward/delivery, broadcast, or work-dispatch exits.
 */
export function hasRestrictedOrClarificationBranch(
  result: MultiSourceResultView | undefined,
): boolean {
  if (result === undefined) return false;
  if (isTemporaryMultiSource(result)) return true;
  return result.branches.some(
    (branch) =>
      branch === null ||
      typeof branch !== 'object' ||
      branch.status === 'blocked' ||
      hasBranchClarificationOrCandidates(branch),
  );
}

/**
 * Single authoritative selector for independently deliverable normal branches across mixed and
 * ordinary turns. Excludes every temporary branch, non-completed/errored branch, branch with
 * in-branch scope clarification or candidates, and any branch bound to a local clarification.
 */
export function getDirectlyVisibleNormalBranches(
  result: MultiSourceResultView,
): readonly SourceBranchView[] {
  if (!Array.isArray(result.branches)) return [];
  const clarificationBranchId = result.clarification?.branchId ?? null;
  return result.branches.filter(
    (branch) =>
      branch !== null &&
      typeof branch === 'object' &&
      branch.retention === 'normal' &&
      branch.status === 'completed' &&
      branch.errorCode === null &&
      !hasBranchClarificationOrCandidates(branch) &&
      (clarificationBranchId === null || branch.id !== clarificationBranchId),
  );
}

export function isPartialBranchCoverage(branch: SourceBranchView): boolean {
  if (branch.capabilityId === 'menjin.search_access' && branch.data?.partial === true) {
    return true;
  }
  const rawRowCoverage = branch.displayMeta?.coverage4d?.rawRowCoverage;
  if (rawRowCoverage === 'partial_paginated' || rawRowCoverage === 'partial_fuzzy') {
    return true;
  }
  const coverage = branch.coverage;
  if (coverage === null) return false;
  return coverage.truncated || coverage.hasMore === true;
}

/**
 * Merge a single-branch continuation response (`source_action_ref`) into the existing
 * multi-source card in-place, preserving every other branch and the original order.
 */
export function mergeContinuationBranch(
  existing: MultiSourceResultView,
  incoming: MultiSourceResultView,
  targetBranchId: string,
): MultiSourceResultView | null {
  const replacement = incoming.branches[0];
  if (replacement === undefined) return null;
  const index = existing.branches.findIndex((branch) => branch.id === targetBranchId);
  if (index === -1) return null;
  const replacedBranch = existing.branches[index]!;
  // Retention is monotonic: a previously temporary branch may never be promoted back to normal.
  const mergedBranchRetention: SourceRetention =
    replacedBranch.retention === 'temporary' || replacement.retention === 'temporary'
      ? 'temporary'
      : 'normal';
  const updatedBranches = existing.branches.map((branch, idx) =>
    idx === index
      ? {
          ...replacement,
          id: branch.id,
          retention: mergedBranchRetention,
        }
      : branch,
  );
  // A page read uses the original scope, so a pending clarification still needs an answer.
  // Only replacing a previously uncompleted branch (e.g. u8_verify) may lift an incomplete
  // result to `complete`, provided no other branch is already showing a later page (> 1).
  const otherBranchesUnpaginated = existing.branches.every(
    (branch, idx) =>
      idx === index || branch.coverage?.page == null || branch.coverage.page <= 1,
  );
  const canPromoteCompletion =
    existing.completion === 'complete' ||
    (replacedBranch.status !== 'completed' && otherBranchesUnpaginated);
  const complete =
    existing.clarification === undefined &&
    incoming.completion === 'complete' &&
    canPromoteCompletion &&
    updatedBranches.every(
      (branch) => branch.status === 'completed' && !isPartialBranchCoverage(branch),
    );
  const usable = updatedBranches.some(
    (branch) => branch.status === 'completed' || branch.status === 'stale',
  );
  const retention: SourceRetention =
    existing.retention === 'temporary' ||
    incoming.retention === 'temporary' ||
    existing.clarification !== undefined ||
    updatedBranches.some((branch) => branch.retention === 'temporary')
      ? 'temporary'
      : 'normal';
  return {
    ...existing,
    completion: complete ? 'complete' : usable ? 'partial' : 'none',
    retention,
    branches: updatedBranches,
  };
}

function rebuildTemporarySafeBranch(
  branch: SourceBranchView,
  nextIndex: number,
): SourceBranchView | null {
  const capability = branch.capabilityId;
  if (capability === null) return null;
  const allowed = Object.prototype.hasOwnProperty.call(TEMPORARY_HISTORY_CAPABILITIES, capability)
    ? TEMPORARY_HISTORY_CAPABILITIES[capability]
    : undefined;
  if (allowed === undefined || allowed.source !== branch.source) {
    return null;
  }
  let safeSummary = '来源查询已完成。';
  if (branch.coverage !== null) {
    if (branch.coverage.total !== null && branch.coverage.total >= 0) {
      safeSummary = `来源共 ${branch.coverage.total} 条`;
    } else if (branch.coverage.returnedCount !== null && branch.coverage.returnedCount >= 0) {
      safeSummary = `本次返回 ${branch.coverage.returnedCount} 条`;
    }
  }
  return {
    id: `b${nextIndex + 1}`,
    target: allowed.title,
    source: branch.source,
    capabilityId: capability,
    capabilityVersion: branch.capabilityVersion,
    status: 'completed',
    errorCode: null,
    summary: safeSummary,
    scope: {},
    observedAt: safeHistoryTimestamp(branch.observedAt),
    readAt: safeHistoryTimestamp(branch.readAt),
    data: null,
    coverage: null,
    actions: [],
    retention: 'normal',
  };
}

/**
 * Strip temporary branches, in-branch clarification/candidate branches, and every continuation
 * reference before writing a reauth restore copy to sessionStorage (or unsealing a restored copy).
 * For mixed/temporary turns, rebuilds surviving allowlisted normal branches into minimal safe
 * projections matching backend `app/chat_sources.py` `history_projection`.
 */
export function sanitizeMultiSourceForPersistence(
  result: MultiSourceResultView,
): MultiSourceResultView | null {
  if (
    result.kind !== 'multi_source_result' ||
    result.version !== 1 ||
    !Array.isArray(result.branches)
  ) {
    return null;
  }
  const hadTemporary = isTemporaryMultiSource(result);
  let normalBranches: SourceBranchView[];
  if (hadTemporary) {
    normalBranches = [];
    for (const branch of getDirectlyVisibleNormalBranches(result)) {
      const rebuilt = rebuildTemporarySafeBranch(branch, normalBranches.length);
      if (rebuilt !== null) {
        normalBranches.push(rebuilt);
      }
    }
  } else {
    normalBranches = result.branches
      .filter(
        (branch) =>
          branch !== null &&
          typeof branch === 'object' &&
          branch.retention === 'normal' &&
          !hasBranchClarificationOrCandidates(branch),
      )
      .map((branch) => ({
        ...branch,
        actions: Array.isArray(branch.actions)
          ? (branch.actions as readonly SourceActionView[])
              .filter(
                (action) =>
                  action.kind !== 'next_page' &&
                  !(
                    action.kind === 'open_source' &&
                    typeof action.destination === 'string' &&
                    EPHEMERAL_OPEN_SOURCE_DESTINATIONS.has(action.destination)
                  ),
              )
              .map((action) => ({
                kind: action.kind,
                label: action.label,
                reference: null,
                ...(action.destination ? { destination: action.destination } : {}),
              }))
          : [],
      }));
  }
  if (normalBranches.length === 0) return null;
  const usable = normalBranches.some(
    (branch) => branch.status === 'completed' || branch.status === 'stale',
  );
  const complete =
    result.completion === 'complete' &&
    !hadTemporary &&
    normalBranches.length === result.branches.length &&
    normalBranches.every((branch) => branch.status === 'completed' && !isPartialBranchCoverage(branch));
  const safeSheetFillResult =
    !hadTemporary && result.sheetFillResult?.status === 'published'
      ? result.sheetFillResult
      : undefined;
  return {
    kind: 'multi_source_result',
    version: 1,
    completion: complete ? 'complete' : usable ? 'partial' : 'none',
    retention: 'normal',
    branches: normalBranches,
    hasConfirmationData: false,
    ...(safeSheetFillResult === undefined ? {} : { sheetFillResult: safeSheetFillResult }),
  };
}

export function multiSourceNormalSummaryText(result: MultiSourceResultView): string | null {
  const lines = getDirectlyVisibleNormalBranches(result)
    .map((branch) => branch.summary.trim())
    .filter(Boolean);
  return lines.length > 0 ? lines.join('\n') : null;
}

export function multiSourceSafeSummaryText(result: MultiSourceResultView): string {
  const normalSummary = multiSourceNormalSummaryText(result);
  if (normalSummary !== null) return normalSummary;
  return isTemporaryMultiSource(result)
    ? '本轮含仅临时展示的来源，受限内容未保存。'
    : '已返回来源查询结果。';
}

function deterministicBranchLine(branch: SourceBranchView, firstLineOnly: boolean): string {
  const summary = firstLineOnly ? (branch.summary.split('\n', 1)[0] ?? '') : branch.summary;
  const line = `${branch.target}：${summary}`;
  const timestamp = branch.observedAt ?? branch.readAt;
  if (timestamp !== null) {
    const label = branch.observedAt !== null ? '数据时点' : '读取时间';
    return `${line}（${label} ${timestamp}）`;
  }
  return line;
}

function deterministicMultiSourceCandidates(result: MultiSourceResultView): readonly string[] {
  const fullFallback = result.branches
    .map((branch) => deterministicBranchLine(branch, false))
    .join('\n')
    .trim();
  const compactFallback = result.branches
    .map((branch) => deterministicBranchLine(branch, true))
    .join('\n')
    .trim();
  const safeSummary = multiSourceSafeSummaryText(result).trim();
  const allBranchSummary = result.branches
    .map((branch) => branch.summary.trim())
    .filter(Boolean)
    .join('\n')
    .trim();
  return [fullFallback, compactFallback, safeSummary, allBranchSummary].filter(
    (item) => item.length > 0,
  );
}

export function isDeterministicMultiSourceText(
  text: string,
  result: MultiSourceResultView,
): boolean {
  const trimmed = text.trim();
  if (!trimmed || trimmed.startsWith('本轮含仅临时展示的来源，受限内容未保存。')) return true;
  return deterministicMultiSourceCandidates(result).includes(trimmed);
}

/**
 * Strip the backend-appended deterministic source suffix from composite replies
 * (e.g. sheet fill conclusion + `_source_text(sources)`) so collapsed source lines
 * do not leak back outside `MultiSourceResultCard`.
 */
export function stripDeterministicMultiSourceSuffix(
  text: string,
  result: MultiSourceResultView,
): string {
  const trimmed = text.trim();
  if (!trimmed || trimmed.startsWith('本轮含仅临时展示的来源，受限内容未保存。')) return '';
  const tempMarkerIndex = trimmed.indexOf('\n本轮含仅临时展示的来源，受限内容未保存。');
  if (tempMarkerIndex !== -1) {
    return trimmed.slice(0, tempMarkerIndex).trim();
  }
  for (const candidate of deterministicMultiSourceCandidates(result)) {
    if (trimmed === candidate) return '';
    if (trimmed.endsWith(candidate)) {
      const prefix = trimmed.slice(0, trimmed.length - candidate.length);
      if (prefix.endsWith('\n')) return prefix.trim();
    }
  }
  return trimmed;
}

export function isValidSourceActionRef(value: unknown): value is string {
  return typeof value === 'string' && SOURCE_ACTION_REF_PATTERN.test(value);
}
