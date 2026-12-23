import { customInstance } from './mutator';

export interface SessionWorkbookSheet {
  readonly name: string;
  readonly max_row: number | null;
  readonly max_column: number | null;
}

export interface SessionWorkbook {
  readonly artifact_id: string;
  readonly original_artifact_id: string;
  readonly filename: string;
  readonly version: number;
  readonly sheets: readonly SessionWorkbookSheet[];
  readonly updated_at: string;
  readonly expires_at: string;
  readonly can_undo: boolean;
}

export interface SessionWorkbookResponse {
  readonly workbook: SessionWorkbook | null;
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function parseSheet(value: unknown): SessionWorkbookSheet | null {
  if (!isRecord(value) || typeof value.name !== 'string') return null;
  const maxRow = value.max_row === null || (typeof value.max_row === 'number' && Number.isSafeInteger(value.max_row))
    ? value.max_row
    : undefined;
  const maxColumn = value.max_column === null
    || (typeof value.max_column === 'number' && Number.isSafeInteger(value.max_column))
    ? value.max_column
    : undefined;
  if (maxRow === undefined || maxColumn === undefined) return null;
  return { name: value.name, max_row: maxRow, max_column: maxColumn };
}

function parseWorkbook(value: unknown): SessionWorkbook | null {
  if (!isRecord(value)) return null;
  if (
    typeof value.artifact_id !== 'string'
    || !UUID_RE.test(value.artifact_id)
    || typeof value.original_artifact_id !== 'string'
    || !UUID_RE.test(value.original_artifact_id)
    || typeof value.filename !== 'string'
    || value.filename.length === 0
    || typeof value.version !== 'number'
    || !Number.isSafeInteger(value.version)
    || value.version < 1
    || !Array.isArray(value.sheets)
    || typeof value.updated_at !== 'string'
    || typeof value.expires_at !== 'string'
    || typeof value.can_undo !== 'boolean'
  ) {
    return null;
  }
  const sheets: SessionWorkbookSheet[] = [];
  for (const item of value.sheets) {
    const parsed = parseSheet(item);
    if (parsed === null) return null;
    sheets.push(parsed);
  }
  return {
    artifact_id: value.artifact_id,
    original_artifact_id: value.original_artifact_id,
    filename: value.filename,
    version: value.version,
    sheets,
    updated_at: value.updated_at,
    expires_at: value.expires_at,
    can_undo: value.can_undo,
  };
}

function parseResponse(value: unknown): SessionWorkbookResponse {
  if (!isRecord(value) || !Object.prototype.hasOwnProperty.call(value, 'workbook')) {
    throw new SyntaxError('session_workbook_response_invalid');
  }
  if (value.workbook === null) {
    return { workbook: null };
  }
  const workbook = parseWorkbook(value.workbook);
  if (workbook === null) {
    throw new SyntaxError('session_workbook_response_invalid');
  }
  return { workbook };
}

export async function getSessionWorkbook(
  sessionId: string,
  signal?: AbortSignal,
): Promise<SessionWorkbookResponse> {
  const payload = await customInstance<unknown>({
    url: `/api/v1/conversations/${encodeURIComponent(sessionId)}/workbook`,
    method: 'GET',
    signal,
  });
  return parseResponse(payload);
}

export async function deleteSessionWorkbook(sessionId: string): Promise<void> {
  await customInstance<null>({
    url: `/api/v1/conversations/${encodeURIComponent(sessionId)}/workbook`,
    method: 'DELETE',
  });
}
