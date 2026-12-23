/**
 * Sheet fill result v1 (`sheet_fill_result`): pure TypeScript contract shared by
 * live runtime projection, conversation history restore, reauth persistence, and UI cards.
 * Must stay free of React / Antd imports (enforced by frontend layer architecture tests).
 */

export type SheetFillResultStatus = 'published' | 'failed';
export type SheetFillResultEngine = 'run_python' | 'fill_table';

export type SheetWarningCode =
  | 'non_cell_objects_present'
  | 'source_truncated'
  | 'sample_row_mismatch'
  | 'unmatched_items'
  | 'declared_constants'
  | 'empty_dataset';

export type SheetUnmatchedKind = 'key' | 'header' | 'column';

export interface SheetDiffSummary {
  readonly sheetsModified: readonly string[];
  readonly cellsChanged: number;
  readonly rowsInserted: number;
  readonly rowsDeleted: number;
  readonly formulasWritten: number;
  readonly cellsCleared: number;
}

export interface SheetSourceRef {
  readonly datasetId: string;
  readonly label: string;
  readonly rowCount: number | null;
  readonly truncated: boolean;
  readonly observedAt: string | null;
}

export interface SheetNote {
  readonly title: string;
  readonly text: string;
}

export interface SheetWarning {
  readonly code: SheetWarningCode;
  readonly message: string;
}

export interface SampleCalibration {
  readonly sheet: string;
  readonly keyLabel: string;
  readonly matched: boolean;
  readonly summary: string;
}

export interface SheetFillError {
  readonly code: string;
  readonly message: string;
  readonly retryable: boolean;
}

export interface HeaderMappingItem {
  readonly sheet: string;
  readonly sourceName: string;
  readonly column: string;
  readonly header: string;
}

export interface DeclaredConstant {
  readonly sheet: string;
  readonly cell: string;
  readonly valuePreview: string;
  readonly reason: string;
}

export interface UnmatchedItem {
  readonly sheet: string;
  readonly kind: SheetUnmatchedKind;
  readonly label: string;
  readonly reason: string;
}

export interface CellChangeSample {
  readonly sheet: string;
  readonly cell: string;
  readonly before: string | null;
  readonly after: string | null;
}

export interface SheetFillDetails {
  readonly headerMapping: readonly HeaderMappingItem[];
  readonly constants: readonly DeclaredConstant[];
  readonly unmatched: readonly UnmatchedItem[];
  readonly sampleCells: readonly CellChangeSample[];
  readonly attempts: number;
  readonly elapsedMs: number | null;
}

export interface SheetFillResultView {
  readonly version: 1;
  readonly status: SheetFillResultStatus;
  readonly engine: SheetFillResultEngine;
  readonly jobId: string | null;
  readonly artifactId: string | null;
  readonly filename: string;
  readonly workbookVersion: number | null;
  readonly summary: SheetDiffSummary | null;
  readonly sourcesUsed: readonly SheetSourceRef[];
  readonly notes: readonly SheetNote[];
  readonly warnings: readonly SheetWarning[];
  readonly sampleCalibration: SampleCalibration | null;
  readonly error: SheetFillError | null;
  readonly details: SheetFillDetails;
}

export const SHEET_FILL_ERROR_MESSAGES: Readonly<Record<string, string>> = {
  sheet_workbook_missing: '当前对话没有可用的表格文件，请重新上传 .xlsx 后再试。',
  sheet_workbook_expired: '当前表格文件已过期或不可用，请重新上传后再试。',
  sheet_snapshot_expired: '本轮查询数据快照已失效，请重新查询后再填表。',
  sheet_run_timeout: '表格处理超时，请减少单次处理范围或稍后重试。',
  sheet_run_script_error: '自动填表脚本多次重试后仍未通过，请补充表头或填写规则说明后重试。',
  sheet_run_verify_failed: '生成结果未通过安全与结构核验，未输出文件，请检查表格结构或调整要求后重试。',
  sheet_run_sandbox_unavailable: '表格执行环境暂不可用，请稍后重试或联系管理员。',
  sheet_run_limit_reached: '进行中的后台任务已达上限，请等待已有任务完成后再试。',
  sheet_run_cancelled: '本次填表任务已取消。',
  sheet_run_publish_failed: '表格已生成但保存文件失败，请稍后重试。',
};

export function sheetFillResultErrorMessage(
  code: string | null,
  backendMessage?: string | null,
): string {
  if (typeof backendMessage === 'string' && backendMessage.trim().length > 0) {
    return backendMessage.trim();
  }
  if (code !== null) {
    const known = SHEET_FILL_ERROR_MESSAGES[code];
    if (known !== undefined) return known;
  }
  return '表格未能生成，请调整要求后重试。';
}

export function sheetFillResultSummaryText(summary: SheetDiffSummary): string {
  const parts: string[] = [];
  if (summary.sheetsModified.length > 0) {
    const names = summary.sheetsModified.length <= 2
      ? `（${summary.sheetsModified.join('、')}）`
      : '';
    parts.push(`修改 ${summary.sheetsModified.length} 张表${names}`);
  }
  parts.push(`变更 ${summary.cellsChanged} 格`);
  if (summary.rowsInserted > 0) parts.push(`新增 ${summary.rowsInserted} 行`);
  if (summary.rowsDeleted > 0) parts.push(`删除 ${summary.rowsDeleted} 行`);
  if (summary.formulasWritten > 0) parts.push(`写入 ${summary.formulasWritten} 个公式`);
  if (summary.cellsCleared > 0) parts.push(`清空 ${summary.cellsCleared} 格`);
  return parts.join(' · ');
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const COLUMN_RE = /^[A-Z]{1,3}$/;
const CELL_RE = /^[A-Z]{1,3}[1-9][0-9]{0,6}$/;

const STATUSES = new Set<SheetFillResultStatus>(['published', 'failed']);
const ENGINES = new Set<SheetFillResultEngine>(['run_python', 'fill_table']);
const WARNING_CODES = new Set<SheetWarningCode>([
  'non_cell_objects_present',
  'source_truncated',
  'sample_row_mismatch',
  'unmatched_items',
  'declared_constants',
  'empty_dataset',
]);
const UNMATCHED_KINDS = new Set<SheetUnmatchedKind>(['key', 'header', 'column']);

const ROOT_KEYS = new Set([
  'version',
  'status',
  'engine',
  'job_id',
  'artifact_id',
  'filename',
  'workbook_version',
  'summary',
  'sources_used',
  'notes',
  'warnings',
  'sample_calibration',
  'error',
  'details',
]);
const SUMMARY_KEYS = new Set([
  'sheets_modified',
  'cells_changed',
  'rows_inserted',
  'rows_deleted',
  'formulas_written',
  'cells_cleared',
]);
const SOURCE_REF_KEYS = new Set([
  'dataset_id',
  'label',
  'row_count',
  'truncated',
  'observed_at',
]);
const NOTE_KEYS = new Set(['title', 'text']);
const WARNING_KEYS = new Set(['code', 'message']);
const CALIBRATION_KEYS = new Set(['sheet', 'key_label', 'matched', 'summary']);
const ERROR_KEYS = new Set(['code', 'message', 'retryable']);
const HEADER_MAPPING_KEYS = new Set(['sheet', 'source_name', 'column', 'header']);
const CONSTANT_KEYS = new Set(['sheet', 'cell', 'value_preview', 'reason']);
const UNMATCHED_KEYS = new Set(['sheet', 'kind', 'label', 'reason']);
const SAMPLE_CELL_KEYS = new Set(['sheet', 'cell', 'before', 'after']);
const DETAILS_KEYS = new Set([
  'header_mapping',
  'constants',
  'unmatched',
  'sample_cells',
  'attempts',
  'elapsed_ms',
]);

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function onlyAllowedKeys(record: Record<string, unknown>, allowed: ReadonlySet<string>): boolean {
  return Object.keys(record).every((key) => allowed.has(key));
}

function charLength(value: string): number {
  return Array.from(value).length;
}

function boundedString(value: unknown, min: number, max: number): value is string {
  if (typeof value !== 'string') return false;
  const len = charLength(value);
  return len >= min && len <= max;
}

function nullableBoundedString(value: unknown, max: number): string | null | undefined {
  if (value === null || value === undefined) return null;
  return boundedString(value, 0, max) ? value : undefined;
}

function nonNegInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function optionalNonNegInt(value: unknown, fallback: number): number | null {
  if (value === undefined) return fallback;
  return nonNegInt(value) ? value : null;
}

function nullableNonNegInt(value: unknown): number | null | undefined {
  if (value === null || value === undefined) return null;
  return nonNegInt(value) ? value : undefined;
}

function nullableUuid(value: unknown): string | null | undefined {
  if (value === null || value === undefined) return null;
  return typeof value === 'string' && UUID_RE.test(value) ? value : undefined;
}

function parseSummary(value: unknown): SheetDiffSummary | null {
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, SUMMARY_KEYS)) return null;
  const rawSheets = value.sheets_modified ?? [];
  if (
    !Array.isArray(rawSheets)
    || rawSheets.length > 64
    || !rawSheets.every((item) => typeof item === 'string')
  ) {
    return null;
  }
  if (!nonNegInt(value.cells_changed)) return null;
  const rowsInserted = optionalNonNegInt(value.rows_inserted, 0);
  const rowsDeleted = optionalNonNegInt(value.rows_deleted, 0);
  const formulasWritten = optionalNonNegInt(value.formulas_written, 0);
  const cellsCleared = optionalNonNegInt(value.cells_cleared, 0);
  if (
    rowsInserted === null
    || rowsDeleted === null
    || formulasWritten === null
    || cellsCleared === null
  ) {
    return null;
  }
  return {
    sheetsModified: [...rawSheets],
    cellsChanged: value.cells_changed,
    rowsInserted,
    rowsDeleted,
    formulasWritten,
    cellsCleared,
  };
}

function parseSourceRef(value: unknown): SheetSourceRef | null {
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, SOURCE_REF_KEYS)) return null;
  if (!boundedString(value.dataset_id, 1, 32) || !boundedString(value.label, 1, 120)) return null;
  const rowCount = nullableNonNegInt(value.row_count);
  if (rowCount === undefined) return null;
  const truncated = value.truncated === undefined ? false : value.truncated;
  if (typeof truncated !== 'boolean') return null;
  const observedAt = nullableBoundedString(value.observed_at, 64);
  if (observedAt === undefined) return null;
  return {
    datasetId: value.dataset_id,
    label: value.label,
    rowCount,
    truncated,
    observedAt,
  };
}

function parseNote(value: unknown): SheetNote | null {
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, NOTE_KEYS)) return null;
  if (!boundedString(value.title, 1, 80) || !boundedString(value.text, 1, 400)) return null;
  return { title: value.title, text: value.text };
}

function parseWarning(value: unknown): SheetWarning | null {
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, WARNING_KEYS)) return null;
  if (
    typeof value.code !== 'string'
    || !WARNING_CODES.has(value.code as SheetWarningCode)
    || !boundedString(value.message, 1, 240)
  ) {
    return null;
  }
  return { code: value.code as SheetWarningCode, message: value.message };
}

function parseSampleCalibration(value: unknown): SampleCalibration | null {
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, CALIBRATION_KEYS)) return null;
  if (
    !boundedString(value.sheet, 1, 31)
    || !boundedString(value.key_label, 1, 80)
    || typeof value.matched !== 'boolean'
    || !boundedString(value.summary, 1, 240)
  ) {
    return null;
  }
  return {
    sheet: value.sheet,
    keyLabel: value.key_label,
    matched: value.matched,
    summary: value.summary,
  };
}

function parseError(value: unknown): SheetFillError | null {
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, ERROR_KEYS)) return null;
  if (!boundedString(value.code, 1, 64) || !boundedString(value.message, 1, 300)) return null;
  const retryable = value.retryable === undefined ? true : value.retryable;
  if (typeof retryable !== 'boolean') return null;
  return { code: value.code, message: value.message, retryable };
}

function parseHeaderMapping(value: unknown): HeaderMappingItem | null {
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, HEADER_MAPPING_KEYS)) return null;
  if (
    !boundedString(value.sheet, 1, 31)
    || !boundedString(value.source_name, 1, 80)
    || typeof value.column !== 'string'
    || !COLUMN_RE.test(value.column)
    || !boundedString(value.header, 0, 80)
  ) {
    return null;
  }
  return {
    sheet: value.sheet,
    sourceName: value.source_name,
    column: value.column,
    header: value.header,
  };
}

function parseConstant(value: unknown): DeclaredConstant | null {
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, CONSTANT_KEYS)) return null;
  if (
    !boundedString(value.sheet, 1, 31)
    || typeof value.cell !== 'string'
    || !CELL_RE.test(value.cell)
    || !boundedString(value.value_preview, 0, 120)
    || !boundedString(value.reason, 1, 160)
  ) {
    return null;
  }
  return {
    sheet: value.sheet,
    cell: value.cell,
    valuePreview: value.value_preview,
    reason: value.reason,
  };
}

function parseUnmatched(value: unknown): UnmatchedItem | null {
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, UNMATCHED_KEYS)) return null;
  if (
    !boundedString(value.sheet, 1, 31)
    || typeof value.kind !== 'string'
    || !UNMATCHED_KINDS.has(value.kind as SheetUnmatchedKind)
    || !boundedString(value.label, 1, 120)
    || !boundedString(value.reason, 1, 160)
  ) {
    return null;
  }
  return {
    sheet: value.sheet,
    kind: value.kind as SheetUnmatchedKind,
    label: value.label,
    reason: value.reason,
  };
}

function parseSampleCell(value: unknown): CellChangeSample | null {
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, SAMPLE_CELL_KEYS)) return null;
  if (
    !boundedString(value.sheet, 1, 31)
    || typeof value.cell !== 'string'
    || !CELL_RE.test(value.cell)
  ) {
    return null;
  }
  const before = nullableBoundedString(value.before, 120);
  const after = nullableBoundedString(value.after, 120);
  if (before === undefined || after === undefined) return null;
  return { sheet: value.sheet, cell: value.cell, before, after };
}

function parseBoundedList<T>(
  value: unknown,
  max: number,
  parser: (item: unknown) => T | null,
): readonly T[] | null {
  if (value === undefined) return [];
  if (!Array.isArray(value) || value.length > max) return null;
  const items: T[] = [];
  for (const raw of value) {
    const parsed = parser(raw);
    if (parsed === null) return null;
    items.push(parsed);
  }
  return items;
}

const EMPTY_DETAILS: SheetFillDetails = {
  headerMapping: [],
  constants: [],
  unmatched: [],
  sampleCells: [],
  attempts: 1,
  elapsedMs: null,
};

function parseDetails(value: unknown): SheetFillDetails | null {
  if (value === undefined) return EMPTY_DETAILS;
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, DETAILS_KEYS)) return null;
  const headerMapping = parseBoundedList(value.header_mapping, 100, parseHeaderMapping);
  const constants = parseBoundedList(value.constants, 30, parseConstant);
  const unmatched = parseBoundedList(value.unmatched, 50, parseUnmatched);
  const sampleCells = parseBoundedList(value.sample_cells, 20, parseSampleCell);
  if (headerMapping === null || constants === null || unmatched === null || sampleCells === null) {
    return null;
  }
  const attempts = value.attempts === undefined ? 1 : value.attempts;
  if (typeof attempts !== 'number' || !Number.isSafeInteger(attempts) || attempts < 1 || attempts > 5) {
    return null;
  }
  const elapsedMs = nullableNonNegInt(value.elapsed_ms);
  if (elapsedMs === undefined) return null;
  return {
    headerMapping,
    constants,
    unmatched,
    sampleCells,
    attempts,
    elapsedMs,
  };
}

/**
 * Strict parser for `SheetFillResultPayload` (v1). Returns `null` on any schema,
 * field-range, or status invariant violation so malformed payloads never crash rendering.
 */
export function parseSheetFillResult(value: unknown): SheetFillResultView | null {
  if (!isPlainRecord(value) || !onlyAllowedKeys(value, ROOT_KEYS)) return null;
  if (value.version !== 1) return null;
  if (typeof value.status !== 'string' || !STATUSES.has(value.status as SheetFillResultStatus)) {
    return null;
  }
  if (typeof value.engine !== 'string' || !ENGINES.has(value.engine as SheetFillResultEngine)) {
    return null;
  }
  const jobId = nullableUuid(value.job_id);
  const artifactId = nullableUuid(value.artifact_id);
  if (jobId === undefined || artifactId === undefined) return null;
  if (!boundedString(value.filename, 1, 255)) return null;

  let workbookVersion: number | null = null;
  if (value.workbook_version !== null && value.workbook_version !== undefined) {
    if (
      typeof value.workbook_version !== 'number'
      || !Number.isSafeInteger(value.workbook_version)
      || value.workbook_version < 1
    ) {
      return null;
    }
    workbookVersion = value.workbook_version;
  }

  let summary: SheetDiffSummary | null = null;
  if (value.summary !== null && value.summary !== undefined) {
    summary = parseSummary(value.summary);
    if (summary === null) return null;
  }

  const sourcesUsed = parseBoundedList(value.sources_used, 20, parseSourceRef);
  const notes = parseBoundedList(value.notes, 20, parseNote);
  const warnings = parseBoundedList(value.warnings, 10, parseWarning);
  if (sourcesUsed === null || notes === null || warnings === null) return null;

  let sampleCalibration: SampleCalibration | null = null;
  if (value.sample_calibration !== null && value.sample_calibration !== undefined) {
    sampleCalibration = parseSampleCalibration(value.sample_calibration);
    if (sampleCalibration === null) return null;
  }

  let error: SheetFillError | null = null;
  if (value.error !== null && value.error !== undefined) {
    error = parseError(value.error);
    if (error === null) return null;
  }

  const details = parseDetails(value.details);
  if (details === null) return null;

  const status = value.status as SheetFillResultStatus;
  if (status === 'published') {
    if (artifactId === null || summary === null || error !== null) return null;
  } else if (artifactId !== null || error === null) {
    return null;
  }

  return {
    version: 1,
    status,
    engine: value.engine as SheetFillResultEngine,
    jobId,
    artifactId,
    filename: value.filename,
    workbookVersion,
    summary,
    sourcesUsed,
    notes,
    warnings,
    sampleCalibration,
    error,
    details,
  };
}
