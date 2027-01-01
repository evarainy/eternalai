import { useAuthStore } from '../stores/authStore';

interface AdminErrorEnvelope {
  detail: {
    code: string;
    message: string;
  };
}

/** The runtime's session-busy 409 carries only a code in `detail`, never a message. */
export const RUNTIME_SESSION_BUSY_CODE = 'runtime_session_busy';
export const MEMORY_INPUT_INVALID_CODE = 'memory_input_invalid';
/** Code-only protocol errors returned by `POST /api/v1/runtime/handle`. */
const RUNTIME_CODE_ONLY_422_CODES = new Set([
  'runtime_request_input_invalid',
  'im_source_combination_invalid',
  'desk_context_combination_invalid',
  'source_reference_combination_invalid',
  'collection_not_found',
  'adapter_payload_invalid',
]);
const RUNTIME_CODE_ONLY_409_CODES = new Set([
  'source_reference_stale',
  'chat_progress_id_already_used',
]);
const RUNTIME_CODE_ONLY_503_CODES = new Set([
  'im_not_enabled',
  'source_reference_unavailable',
  'desk_memo_unavailable',
]);
const CHAT_PROGRESS_CANCEL_CODE_ONLY_STATUSES = new Set([404, 409, 422, 503]);
const CHAT_PROGRESS_CANCEL_CODES = new Set([
  'chat_progress_not_cancellable',
  'chat_progress_unavailable',
  'runtime_request_input_invalid',
]);
const DESK_WORK_SUMMARY_503_CODES = new Set(['source_not_configured']);
const ADMIN_EVIDENCE_CODE_ONLY_422_CODES = new Set(['invalid_evidence_request']);
const ADMIN_EVIDENCE_CODE_ONLY_503_CODES = new Set(['evidence_unavailable']);
const D_FORM_COLLECTION_409_CODES = new Set([
  'collection_expired',
  'collection_version_conflict',
  'collection_consumed',
  'collection_request_conflict',
  'collection_limit_reached',
]);

export function isDFormCollectionError(status: number, code: string): boolean {
  return (status === 404 && code === 'collection_not_found')
    || (status === 409 && D_FORM_COLLECTION_409_CODES.has(code));
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  /** 后端在 `detail.reason` 里给出的闭集原因（如个人记忆修改被拒的原因）；没有就不带。 */
  readonly reason?: string;

  constructor(status: number, code: string, message: string, reason?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.reason = reason;
  }
}

/** 个人记忆修改被拒的 422：`detail` 只有 `code` 与闭集 `reason`，没有 message。 */
function memoryInputReason(value: unknown): string | null {
  if (typeof value !== 'object' || value === null || !('detail' in value)) return null;
  const detail = value.detail;
  return typeof detail === 'object' && detail !== null && 'code' in detail
    && detail.code === MEMORY_INPUT_INVALID_CODE && 'reason' in detail && typeof detail.reason === 'string'
    ? detail.reason
    : null;
}

function isSessionBusyBody(value: unknown): boolean {
  if (typeof value !== 'object' || value === null || !('detail' in value)) return false;
  const detail = value.detail;
  return typeof detail === 'object' && detail !== null && 'code' in detail
    && detail.code === RUNTIME_SESSION_BUSY_CODE;
}

function runtimeHandleCodeOnlyError(status: number, value: unknown): string | null {
  if (typeof value !== 'object' || value === null || !('detail' in value)) return null;
  const detail = value.detail;
  if (typeof detail !== 'object' || detail === null || !('code' in detail) || typeof detail.code !== 'string') {
    return null;
  }
  if (status === 422 && RUNTIME_CODE_ONLY_422_CODES.has(detail.code)) return detail.code;
  if (status === 409 && RUNTIME_CODE_ONLY_409_CODES.has(detail.code)) return detail.code;
  if (status === 404 && detail.code === 'desk_memo_not_found') return detail.code;
  if (status === 503 && RUNTIME_CODE_ONLY_503_CODES.has(detail.code)) return detail.code;
  if (isDFormCollectionError(status, detail.code)) return detail.code;
  return null;
}

function chatProgressCancelCodeOnlyError(status: number, value: unknown): string | null {
  if (!CHAT_PROGRESS_CANCEL_CODE_ONLY_STATUSES.has(status)
      || typeof value !== 'object' || value === null || !('detail' in value)) return null;
  const detail = value.detail;
  if (typeof detail !== 'object' || detail === null || !('code' in detail) || typeof detail.code !== 'string') {
    return null;
  }
  return CHAT_PROGRESS_CANCEL_CODES.has(detail.code) ? detail.code : null;
}

function deskWorkSummaryCodeOnlyError(status: number, value: unknown): string | null {
  if (status !== 503 || typeof value !== 'object' || value === null || !('detail' in value)) {
    return null;
  }
  const detail = value.detail;
  if (typeof detail !== 'object' || detail === null || !('code' in detail) || typeof detail.code !== 'string') {
    return null;
  }
  return DESK_WORK_SUMMARY_503_CODES.has(detail.code) ? detail.code : null;
}

function adminEvidenceCodeOnlyError(status: number, value: unknown): string | null {
  if (typeof value !== 'object' || value === null || !('detail' in value)) return null;
  const detail = value.detail;
  if (typeof detail !== 'object' || detail === null || !('code' in detail) || typeof detail.code !== 'string') {
    return null;
  }
  if (status === 422 && ADMIN_EVIDENCE_CODE_ONLY_422_CODES.has(detail.code)) return detail.code;
  if (status === 503 && ADMIN_EVIDENCE_CODE_ONLY_503_CODES.has(detail.code)) return detail.code;
  return null;
}

function isAdminErrorEnvelope(value: unknown): value is AdminErrorEnvelope {
  if (typeof value !== 'object' || value === null || !('detail' in value)) {
    return false;
  }
  const detail = value.detail;
  return (
    typeof detail === 'object' &&
    detail !== null &&
    'code' in detail &&
    typeof detail.code === 'string' &&
    'message' in detail &&
    typeof detail.message === 'string'
  );
}

const CSRF_HEADER_NAME = 'X-EternalAI-CSRF';
const SAFE_HTTP_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

function removeHeaderCaseInsensitive(headers: Record<string, string>, name: string): void {
  const normalizedName = name.toLowerCase();
  for (const headerName of Object.keys(headers)) {
    if (headerName.toLowerCase() === normalizedName) {
      delete headers[headerName];
    }
  }
}

export interface ApiRequestConfig {
  url: string;
  method: string;
  headers?: Record<string, string>;
  params?: Record<string, unknown>;
  data?: unknown;
  signal?: AbortSignal;
  keepalive?: boolean;
  responseType?: 'json' | 'blob';
  rawBody?: BodyInit;
}

export const requestWithResponse = async <T>(
  config: ApiRequestConfig,
): Promise<{ data: T; etag: string | null; headers: Headers }> => {
  const {
    url, method, headers, params, data, signal, keepalive, rawBody, responseType = 'json',
  } = config;
  const authGeneration = useAuthStore.getState().generation;
  const requestHeaders = { ...headers };
  removeHeaderCaseInsensitive(requestHeaders, 'X-EternalAI-Roles');
  removeHeaderCaseInsensitive(requestHeaders, CSRF_HEADER_NAME);
  if (!SAFE_HTTP_METHODS.has(method.toUpperCase())) requestHeaders[CSRF_HEADER_NAME] = '1';
  if (data !== undefined && !(data instanceof Blob) && !Object.keys(requestHeaders).some((key) => key.toLowerCase() === 'content-type')) {
    requestHeaders['Content-Type'] = 'application/json';
  }
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params ?? {})) {
    if (value !== undefined && value !== null) query.set(key, String(value));
  }
  // URLSearchParams.size only exists from Chrome 113; the field browser is Chrome 101.
  const queryString = query.toString();
  const suffix = queryString ? '?' + queryString : '';
  const response = await fetch(url + suffix, {
    method,
    headers: requestHeaders,
    body: rawBody ?? (data instanceof Blob ? data : data === undefined ? undefined : JSON.stringify(data)),
    signal,
    ...(keepalive !== undefined ? { keepalive } : {}),
  });
  if (response.status === 401) {
    useAuthStore.getState().markUnauthenticated(authGeneration);
    throw new ApiError(401, 'authentication_required', 'Authentication is required.');
  }
  if (method.toUpperCase() === 'POST' && url === '/api/v1/auth/logout' && response.ok && response.status !== 200) {
    throw new ApiError(response.status, 'logout_unconfirmed', 'Logout was not confirmed.');
  }
  if (!response.ok) {
    const errorBody: unknown = response.headers.get('content-type')?.includes('json') ? await response.json() : null;
    if (isAdminErrorEnvelope(errorBody)) throw new ApiError(response.status, errorBody.detail.code, errorBody.detail.message);
    if (response.status === 409 && isSessionBusyBody(errorBody)) {
      throw new ApiError(409, RUNTIME_SESSION_BUSY_CODE, 'The previous message is still being handled.');
    }
    const reason = response.status === 422 ? memoryInputReason(errorBody) : null;
    if (reason !== null) throw new ApiError(422, MEMORY_INPUT_INVALID_CODE, 'Memory input was rejected.', reason);
    const isRuntimeHandle = method.toUpperCase() === 'POST' && url === '/api/v1/runtime/handle';
    const runtimeCode = isRuntimeHandle ? runtimeHandleCodeOnlyError(response.status, errorBody) : null;
    if (runtimeCode !== null) {
      throw new ApiError(response.status, runtimeCode, `HTTP ${response.status}: ${response.statusText}`);
    }
    const isProgressCancel = method.toUpperCase() === 'POST'
      && /^\/api\/v1\/runtime\/progress\/[^/]+\/cancel$/.test(url);
    const progressCode = isProgressCancel ? chatProgressCancelCodeOnlyError(response.status, errorBody) : null;
    if (progressCode !== null) {
      throw new ApiError(response.status, progressCode, `HTTP ${response.status}: ${response.statusText}`);
    }
    const isDeskWorkSummary = method.toUpperCase() === 'GET' && url === '/api/v1/desk/work-summary';
    const workSummaryCode = isDeskWorkSummary ? deskWorkSummaryCodeOnlyError(response.status, errorBody) : null;
    if (workSummaryCode !== null) {
      throw new ApiError(response.status, workSummaryCode, `HTTP ${response.status}: ${response.statusText}`);
    }
    const isAdminRoute = url.startsWith('/api/v1/admin/');
    const adminEvidenceCode = isAdminRoute ? adminEvidenceCodeOnlyError(response.status, errorBody) : null;
    if (adminEvidenceCode !== null) {
      throw new ApiError(response.status, adminEvidenceCode, `HTTP ${response.status}: ${response.statusText}`);
    }
    throw new ApiError(response.status, `http_${response.status}`, `HTTP ${response.status}: ${response.statusText}`);
  }
  const binary = responseType === 'blob';
  const payload: unknown = response.status === 204 ? null : binary ? await response.blob() : await response.json();
  // Login establishes the new identity; a tab recheck must not discard its success.
  const isLogin = method.toUpperCase() === 'POST' && url === '/api/v1/auth/login';
  if (!isLogin && useAuthStore.getState().generation !== authGeneration) {
    throw new ApiError(409, 'identity_changed', '身份已变化，请重新读取。');
  }
  return { data: payload as T, etag: response.headers.get('ETag'), headers: response.headers };
};

export const customInstance = async <T>(config: ApiRequestConfig): Promise<T> =>
  (await requestWithResponse<T>(config)).data;
