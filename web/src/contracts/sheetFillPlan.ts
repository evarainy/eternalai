/**
 * Sheet fill plan v1 (`data.sheet_fill_plan`): the server-validated mapping a confirmation
 * card shows and resubmits unchanged. Any other shape is not a plan.
 */

export type SheetFillLegacySource = 'oa_pending' | 'document';
export type SheetFillSource = SheetFillLegacySource | 'dataset';
export type SheetFillDatasetMode = 'append' | 'lookup';
export type SheetFillField =
  | 'status' | 'received_at' | 'created_at' | 'workflow_type_id' | 'todo_id' | 'quote';

export interface SheetFillTarget {
  readonly column: string;
  readonly header: string;
  readonly field: SheetFillField;
}

export interface SheetFillDatasetTarget {
  readonly column: string;
  readonly header: string;
  readonly field: string;
}

export interface SheetFillLegacyMapping {
  readonly sheet: string;
  readonly first_row: number;
  readonly last_row: number;
  readonly source: SheetFillLegacySource;
  readonly key_column: string;
  readonly key_header: string;
  readonly fills: readonly SheetFillTarget[];
}

interface SheetFillDatasetMappingBase {
  readonly sheet: string;
  readonly first_row: number;
  readonly last_row: number;
  readonly source: 'dataset';
  readonly source_label: string;
  readonly dataset_id: string;
  readonly dataset_sha256: string;
  readonly dataset_rows: number;
  readonly dataset_truncated: boolean;
  readonly fills: readonly SheetFillDatasetTarget[];
}

export interface SheetFillDatasetAppendMapping extends SheetFillDatasetMappingBase {
  readonly mode: 'append';
}

export interface SheetFillDatasetLookupMapping extends SheetFillDatasetMappingBase {
  readonly mode: 'lookup';
  readonly key_column: string;
  readonly key_header: string;
  readonly key_field: string;
}

export type SheetFillDatasetMapping = SheetFillDatasetAppendMapping | SheetFillDatasetLookupMapping;
export type SheetFillMapping = SheetFillLegacyMapping | SheetFillDatasetMapping;

export interface SheetFillPlan {
  readonly plan_version: 1;
  readonly artifact_id: string;
  readonly sha256: string;
  readonly filename: string;
  readonly mappings: readonly SheetFillMapping[];
  /** Sheets this plan deliberately leaves blank; shown on the card, resubmitted unchanged. */
  readonly skipped_sheets: readonly string[];
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const SHA256 = /^[0-9a-f]{64}$/;
const DATASET_ID = /^[A-Za-z0-9_-]{16,64}$/;
const COLUMN = /^[A-Z]{1,2}$/;
const MAX_EXCEL_ROW = 1048576;
const MAX_FILLS = 20;
const DATASET_MAX_ROWS = 2000;
const FIELDS: Record<SheetFillLegacySource, readonly SheetFillField[]> = {
  oa_pending: ['status', 'received_at', 'created_at', 'workflow_type_id', 'todo_id'],
  document: ['quote'],
};
const LEGACY_KEYS = [
  'sheet', 'first_row', 'last_row', 'source', 'key_column', 'key_header', 'fills',
] as const;
const DATASET_APPEND_KEYS = [
  'sheet', 'first_row', 'last_row', 'source', 'mode', 'source_label',
  'dataset_id', 'dataset_sha256', 'dataset_rows', 'dataset_truncated', 'fills',
] as const;
const DATASET_LOOKUP_KEYS = [
  ...DATASET_APPEND_KEYS, 'key_column', 'key_header', 'key_field',
] as const;

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function hasExactKeys(value: Record<string, unknown>, keys: readonly string[]): boolean {
  const actual = Object.keys(value);
  return actual.length === keys.length && keys.every((key) => Object.prototype.hasOwnProperty.call(value, key));
}

function text(value: unknown, max: number): value is string {
  return typeof value === 'string' && value.length >= 1 && value.length <= max;
}

function row(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 2 && value <= MAX_EXCEL_ROW;
}

function datasetRows(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 1 && value <= DATASET_MAX_ROWS;
}

function legacyTarget(value: unknown, source: SheetFillLegacySource): SheetFillTarget | null {
  if (!isObject(value) || !hasExactKeys(value, ['column', 'header', 'field'])) return null;
  const { column, header, field } = value;
  if (typeof column !== 'string' || !COLUMN.test(column) || !text(header, 65)
      || !FIELDS[source].includes(field as SheetFillField)) return null;
  return { column, header, field: field as SheetFillField };
}

function datasetTarget(value: unknown): SheetFillDatasetTarget | null {
  if (!isObject(value) || !hasExactKeys(value, ['column', 'header', 'field'])) return null;
  const { column, header, field } = value;
  if (typeof column !== 'string' || !COLUMN.test(column) || !text(header, 65)
      || !text(field, 64)) return null;
  return { column, header, field };
}

function datasetMapping(value: Record<string, unknown>): SheetFillDatasetMapping | null {
  const { mode } = value;
  if (mode !== 'append' && mode !== 'lookup') return null;
  const keys = mode === 'append' ? DATASET_APPEND_KEYS : DATASET_LOOKUP_KEYS;
  if (!hasExactKeys(value, keys)) return null;
  const {
    sheet, first_row: firstRow, last_row: lastRow, source_label: sourceLabel,
    dataset_id: datasetId, dataset_sha256: datasetSha256, dataset_rows: count,
    dataset_truncated: truncated, fills,
  } = value;
  if (!text(sheet, 31) || !row(firstRow) || !row(lastRow) || firstRow > lastRow
      || !text(sourceLabel, 120) || typeof datasetId !== 'string' || !DATASET_ID.test(datasetId)
      || typeof datasetSha256 !== 'string' || !SHA256.test(datasetSha256)
      || !datasetRows(count) || typeof truncated !== 'boolean'
      || !Array.isArray(fills) || fills.length < 1 || fills.length > MAX_FILLS) return null;
  const targets = fills.map(datasetTarget);
  if (targets.some((item) => item === null)) return null;
  const parsedTargets = targets as SheetFillDatasetTarget[];
  const fillColumns = new Set(parsedTargets.map((item) => item.column));
  if (fillColumns.size !== parsedTargets.length) return null;
  const rowCount = lastRow - firstRow + 1;
  if (rowCount > DATASET_MAX_ROWS) return null;
  const common: SheetFillDatasetMappingBase = {
    sheet, first_row: firstRow, last_row: lastRow, source: 'dataset',
    source_label: sourceLabel, dataset_id: datasetId, dataset_sha256: datasetSha256,
    dataset_rows: count, dataset_truncated: truncated, fills: parsedTargets,
  };
  if (mode === 'append') {
    if (rowCount > count) return null;
    return { ...common, mode: 'append' };
  }
  const { key_column: keyColumn, key_header: keyHeader, key_field: keyField } = value;
  if (typeof keyColumn !== 'string' || !COLUMN.test(keyColumn) || fillColumns.has(keyColumn)
      || !text(keyHeader, 65) || !text(keyField, 64)) return null;
  return { ...common, mode: 'lookup', key_column: keyColumn, key_header: keyHeader, key_field: keyField };
}

function mapping(value: unknown): SheetFillMapping | null {
  if (!isObject(value)) return null;
  if (value.source === 'dataset') return datasetMapping(value);
  if (!hasExactKeys(value, LEGACY_KEYS)) return null;
  const { sheet, first_row: firstRow, last_row: lastRow, source, key_column: keyColumn,
    key_header: keyHeader, fills } = value;
  if (!text(sheet, 31) || !row(firstRow) || !row(lastRow) || firstRow > lastRow
      || (source !== 'oa_pending' && source !== 'document')
      || typeof keyColumn !== 'string' || !COLUMN.test(keyColumn) || !text(keyHeader, 65)
      || !Array.isArray(fills) || fills.length < 1 || fills.length > MAX_FILLS) return null;
  const targets = fills.map((item: unknown) => legacyTarget(item, source));
  if (targets.some((item) => item === null)) return null;
  const columns = new Set([keyColumn, ...targets.map((item) => item!.column)]);
  if (columns.size !== targets.length + 1) return null;
  return {
    sheet, first_row: firstRow, last_row: lastRow, source, key_column: keyColumn,
    key_header: keyHeader, fills: targets as SheetFillTarget[],
  };
}

/** Strict plan v1 check; null for anything else. */
export function parseSheetFillPlan(value: unknown): SheetFillPlan | null {
  // The server omits `skipped_sheets` when nothing is skipped (and older plans never had it);
  // a missing key means none skipped, a present key must be a list of sheet names.
  if (!isObject(value)) return null;
  const hasSkipped = Object.prototype.hasOwnProperty.call(value, 'skipped_sheets');
  const keys = ['plan_version', 'artifact_id', 'sha256', 'filename', 'mappings'];
  if (!hasExactKeys(value, hasSkipped ? [...keys, 'skipped_sheets'] : keys)) return null;
  const { plan_version: version, artifact_id: artifactId, sha256, filename, mappings } = value;
  const skipped = hasSkipped ? value.skipped_sheets : [];
  if (!Array.isArray(skipped) || skipped.length > 100
      || !skipped.every((sheet: unknown) => typeof sheet === 'string')) return null;
  if (version !== 1 || typeof artifactId !== 'string' || !UUID.test(artifactId)
      || typeof sha256 !== 'string' || !SHA256.test(sha256) || !text(filename, 255)
      || !Array.isArray(mappings) || mappings.length < 1 || mappings.length > 5) return null;
  const parsed = mappings.map(mapping);
  if (parsed.some((item) => item === null)) return null;
  const sheets = new Set(parsed.map((item) => item!.sheet));
  if (sheets.size !== parsed.length) return null;
  return {
    plan_version: 1, artifact_id: artifactId, sha256, filename,
    mappings: parsed as SheetFillMapping[], skipped_sheets: skipped as string[],
  };
}
