import { assertLogoutCache, trackAuthGenerations } from '../../test/logoutCache';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ConfigProvider } from 'antd';
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';
import { WORKBENCH_BUTTON_CONFIG } from '../../app/theme';
import { identityQueryKey, useIdentityRevalidation } from '../../app/identity';
import { AuthenticationEffects, ProtectedRoute } from '../../App';
import { RecordsList } from '../../components/RecordsList';
import {
  projectRecords,
  projectResponse,
} from '../../contracts/runtimeProjection';
import { useAIDockStore } from '../../stores/aiDockStore';
import { useAuthStore } from '../../stores/authStore';
import ChatPage from '../ChatPage';
import { greetingByHour, greetingWithName } from '../chatGreeting';

const runtimeMock = vi.hoisted(() => ({
  action: vi.fn(),
  handle: vi.fn(),
}));

/*
 * 身份读取提供当前用户元数据，走的是自己的合同测试。这里把它挡在 `fetch` 之外：本文件
 * 大量用 `vi.stubGlobal('fetch', ...)` 断言 runtime 请求的**唯一一次**调用与参数，而一个 `Response`
 * 实例的 body 只能读一次——放任 `/api/v1/me` 也走同一个替身，会把 runtime 那次请求的响应吃掉。
 */
const identityMock = vi.hoisted(() => ({ readMe: vi.fn() }));

vi.mock('../../generated/me/me', () => ({
  readMeApiV1MeGet: identityMock.readMe,
}));

// 首页独立取数，不能消耗下面各业务用例专用的 fetch 响应。
const deskMock = vi.hoisted(() => ({
  listWorkObjects: vi.fn(),
  readWorkQueue: vi.fn(),
  getBinding: vi.fn(),
  getDeskOaPendingDocuments: vi.fn(),
  getDeskOaSystemMessages: vi.fn(),
  getDeskZhywSummary: vi.fn(),
  getDeskZhywTodos: vi.fn(),
  getDeskZhzxSituation: vi.fn(),
  searchDeskZhywInmates: vi.fn(),
  drilldownDeskZhyw: vi.fn(),
  getDeskU8Budget: vi.fn(),
  createDeskU8Session: vi.fn(),
  listDeskMemos: vi.fn(),
  getDeskWorkSummary: vi.fn(),
}));
vi.mock('../../api/desk', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/desk')>(),
  getDeskOaPendingDocuments: deskMock.getDeskOaPendingDocuments,
  getDeskOaSystemMessages: deskMock.getDeskOaSystemMessages,
  getDeskZhywSummary: deskMock.getDeskZhywSummary,
  getDeskZhywTodos: deskMock.getDeskZhywTodos,
  getDeskZhzxSituation: deskMock.getDeskZhzxSituation,
  searchDeskZhywInmates: deskMock.searchDeskZhywInmates,
  drilldownDeskZhyw: deskMock.drilldownDeskZhyw,
  getDeskU8Budget: deskMock.getDeskU8Budget,
  createDeskU8Session: deskMock.createDeskU8Session,
  listDeskMemos: deskMock.listDeskMemos,
  getDeskWorkSummary: deskMock.getDeskWorkSummary,
}));
vi.mock('../../generated/work-objects/work-objects', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../generated/work-objects/work-objects')>(),
  listWorkObjectsApiV1WorkObjectsGet: deskMock.listWorkObjects,
}));

vi.mock('../../features/work-dispatch/workObjectLifecycleApi', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../features/work-dispatch/workObjectLifecycleApi')>(),
  readWorkQueue: deskMock.readWorkQueue,
}));

vi.mock('../../generated/credential-bindings/credential-bindings', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../generated/credential-bindings/credential-bindings')>(),
  getBindingApiV1CredentialBindingsTargetSystemGet: deskMock.getBinding,
}));

const sheetWorkbenchMock = vi.hoisted(() => ({
  getSessionWorkbook: vi.fn(),
  deleteSessionWorkbook: vi.fn(),
}));
vi.mock('../../api/sheetWorkbench', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/sheetWorkbench')>(),
  getSessionWorkbook: sheetWorkbenchMock.getSessionWorkbook,
  deleteSessionWorkbook: sheetWorkbenchMock.deleteSessionWorkbook,
}));

const DISPLAY_NAME = '甲用户';

vi.mock('../../generated/runtime/runtime', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('../../generated/runtime/runtime')>();
  return {
    ...actual,
    handleActionApiV1RuntimeActionPost: (
      ...args: Parameters<typeof actual.handleActionApiV1RuntimeActionPost>
    ) => {
      runtimeMock.action(...args);
      return actual.handleActionApiV1RuntimeActionPost(...args);
    },
    handleApiV1RuntimeHandlePost: (
      ...args: Parameters<typeof actual.handleApiV1RuntimeHandlePost>
    ) => {
      runtimeMock.handle(...args);
      return actual.handleApiV1RuntimeHandlePost(...args);
    },
  };
});

const SESSION_A = '11111111-1111-4111-8111-111111111111';
const BROWSER_STORAGE_KEY = 'eternalai.browser.accepted.v1';

function browserMe(userId: string) {
  return {
    authenticated: true,
    display_name: DISPLAY_NAME,
    org: null,
    org_status: 'ok',
    avatar_path: null,
    browser_owner_scope: { tenant_id: 'tenant_alias', user_id: userId },
    browser_skill_id: 'browser_read_skill_1',
  };
}

function verifiedBrowserRun() {
  return {
    schema_version: 'browser.run.v1', task_id: 'task_1', run_id: 'run_1',
    state_revision: 2, status: 'completed', progress: null,
    cancel: { requested: false, acknowledged: false },
    result: {
      business: 'completed', effect: 'acknowledged', verification: 'verified',
      cleanup: 'pending', error_code: null, dispatch_failure_code: null,
      terminal_revision: 2, automatic_replay: false,
    },
    artifacts: [], draft: null,
  };
}

function acceptedBrowserEnvelope() {
  return envelope({
    status: 'running',
    data: { kind: 'accepted', task_id: 'task_1', run_id: 'run_1', state_revision: 1 },
  });
}

function response(
  body: unknown,
  init: { ok?: boolean; status?: number; statusText?: string } = {},
): Response {
  const status = init.status ?? (init.ok === false ? 500 : 200);
  return new Response(JSON.stringify(body), {
    status,
    statusText: init.statusText ?? 'OK',
    headers: { 'Content-Type': 'application/json' },
  });
}

function envelope(overrides: Record<string, unknown> = {}) {
  const base = {
    schema_version: 'phase0.sdui.v1',
    response_id: 'response-internal',
    task_id: 'task-internal',
    session_id: 'session-server-internal',
    status: 'completed',
    message: '业务请求已完成',
    fallback_text: 'Operation completed.',
    ui: {
      component_type: 'none',
      action: 'none',
      target_system: null,
      reason_code: null,
      payload: {},
    },
    data: null,
    trace_id: 'trace-internal',
    trace_summary: null,
  };
  return { ...base, ...overrides };
}

function confirmPayload(overrides: Record<string, unknown> = {}) {
  return {
    capability_id: 'oa.approval.confirm',
    operation_summary: '提交 OA 审批同意操作',
    target_system: 'oa',
    field_names: ['decision', 'comment'],
    displayed_argument_values: { decision: '同意' },
    ...overrides,
  };
}

function confirmEnvelope(overrides: Record<string, unknown> = {}) {
  return envelope({
    status: 'waiting_user',
    response_id: 'response-confirm-1',
    message: '请复核后提交操作',
    ui: {
      component_type: 'confirm_card',
      action: 'confirm',
      target_system: 'oa',
      payload: confirmPayload(),
    },
    ...overrides,
  });
}

it('provides the bound Apps recovery link after an unknown business operation', () => {
  useAIDockStore.setState({ transcript: [projectResponse(envelope({ status: 'failed',
    data: { action_outcome: 'accepted', result: { operation_id: 'a'.repeat(32), state: 'UNKNOWN' } },
  }))] });
  renderChat();
  expect(screen.getByRole('link', { name: '查看原操作并恢复' })).toHaveAttribute('href', `/settings/bindings?operation=${'a'.repeat(32)}`);
  expect(runtimeMock.action).not.toHaveBeenCalled();
});

function pendingWorkflow(overrides: Record<string, unknown> = {}) {
  return {
    todo_id: 'todo-001',
    title: '采购申请审批',
    status: 'pending',
    received_at: '2026-08-29T08:00:00Z',
    created_at: '2026-08-29T07:30:00Z',
    workflow_type_id: 'purchase-approval',
    ...overrides,
  };
}

function pendingWorkflowsData(overrides: Record<string, unknown> = {}) {
  return {
    workflows: [pendingWorkflow()],
    returned_count: 1,
    authoritative_count: 1,
    is_complete: true,
    ...overrides,
  };
}

function systemMessage(overrides: Record<string, unknown> = {}) {
  return {
    message_id: 'message-001',
    title: '流程提醒',
    content: '采购流程已到达审批节点。',
    source_name: 'OA 消息中心',
    occurred_at: '2026-08-29T08:30:00Z',
    business_state: 'unread',
    link: null,
    mobile_link: null,
    ...overrides,
  };
}

function systemMessagesData(overrides: Record<string, unknown> = {}) {
  return {
    messages: [systemMessage()],
    returned_count: 1,
    is_complete: true,
    ...overrides,
  };
}

function makeClient() {
  return new QueryClient({
    defaultOptions: {
      mutations: { retry: false },
      queries: { retry: false },
    },
  });
}

/*
 * 按钮配置必须和 `App.tsx` 用同一份：antd 默认会给两个汉字的按钮文案中间插一个空格（「发送」→
 * 「发 送」），应用侧用 `WORKBENCH_BUTTON_CONFIG` 关掉了这个行为。测试里不带它，可及名称就和实机
 * 不一致，按名字找按钮的断言会对着一个真实界面里并不存在的名字通过或失败。
 */
function Revalidation() {
  useIdentityRevalidation();
  return null;
}

function renderChat(client = makeClient(), { revalidation = false } = {}) {
  const rendered = render(
    <ConfigProvider button={WORKBENCH_BUTTON_CONFIG}>
      <QueryClientProvider client={client}>
        <MemoryRouter>
          {revalidation ? <Revalidation /> : null}
          <ChatPage />
        </MemoryRouter>
      </QueryClientProvider>
    </ConfigProvider>,
  );
  return { client, ...rendered };
}

function attemptSendMessage(message: string) {
  fireEvent.change(screen.getByLabelText('办理请求'), {
    target: { value: message },
  });
  fireEvent.click(screen.getByRole('button', { name: '发送' }));
}

async function sendMessage(message: string) {
  fireEvent.change(screen.getByLabelText('办理请求'), {
    target: { value: message },
  });
  // A normal send requires the current generation /me response, just as the UI
  // does. Readiness races use attemptSendMessage to exercise the blocked path.
  await waitFor(() => expect(screen.getByRole('button', { name: '发送' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: '发送' }));
}

function storageText(storage: Storage): string {
  const values: string[] = [];
  for (let index = 0; index < storage.length; index += 1) {
    const key = storage.key(index);
    if (key !== null) {
      values.push(`${key}:${storage.getItem(key) ?? ''}`);
    }
  }
  return values.join('|');
}

beforeEach(() => {
  // Restore before re-establishing the identity response for this test.
  vi.restoreAllMocks();
  // 本文件验证业务请求和结果，使用本轮提供的轻动效模式，数字直接落到真实值。
  const previousFx = document.documentElement.dataset.fx;
  document.documentElement.dataset.fx = 'lite';
  onTestFinished(() => {
    if (previousFx === undefined) delete document.documentElement.dataset.fx;
    else document.documentElement.dataset.fx = previousFx;
  });
  const emptyWork = { items: [], limit: 200, limit_exceeded: false, oa_sync: { last_success_at: null } };
  deskMock.listWorkObjects.mockResolvedValue(emptyWork);
  deskMock.readWorkQueue.mockResolvedValue(emptyWork);
  deskMock.getBinding.mockResolvedValue({
    bound: false, poll_failure_count: 0, poll_status: 'active', target_system: 'oa', updated_at: null,
  });
  deskMock.getDeskOaPendingDocuments.mockResolvedValue({
    status: 'unbound', items: [], total: 0, page: 1, page_size: 10, page_count: 0, synced_at: null, message: null,
  });
  deskMock.getDeskOaSystemMessages.mockResolvedValue({
    status: 'unbound', items: [], has_more: false, synced_at: null, message: null,
  });
  deskMock.getDeskZhywSummary.mockResolvedValue({
    status: 'unbound', scope_label: null, counts: null, synced_at: null, message: null,
  });
  deskMock.getDeskZhywTodos.mockResolvedValue({
    status: 'unbound', items: [], total: 0, page: 1, page_size: 20, page_count: 0, synced_at: null, message: null,
  });
  deskMock.getDeskZhzxSituation.mockResolvedValue({
    status: 'unbound', date: '2026-12-08', is_today: true,
    registered_total: null, in_custody_total: null,
    prev_registered_total: null, prev_in_custody_total: null,
    commander: null, duty_leader: null, duty_police: null, reserve_police: null,
    roster_leaders: [], roster_officers: [], units: [], data_level: 'none',
    portal_url: null, synced_at: null, message: null,
  });
  deskMock.searchDeskZhywInmates.mockResolvedValue({
    status: 'unbound', items: [], total: null, page: 1, page_size: 20, has_more: false, scope_label: null, synced_at: null, message: null,
  });
  deskMock.drilldownDeskZhyw.mockResolvedValue({
    status: 'unbound', items: [], total: null, page: 1, page_size: 20, has_more: false, scope_label: null, synced_at: null, message: null,
  });
  deskMock.getDeskU8Budget.mockResolvedValue({
    status: 'unbound', data: null, synced_at: null, message: null,
  });
  deskMock.createDeskU8Session.mockResolvedValue({ status: 'ready' });
  deskMock.listDeskMemos.mockResolvedValue({ items: [] });
  deskMock.getDeskWorkSummary.mockImplementation(async (view: string) => {
    const coverage = {
      page: null, page_size: null, total: 0, raw_count: null, distinct_count: null,
      returned_count: 0, has_more: false, has_more_basis: 'work_store_limit', truncated: false,
    };
    const base = {
      summary: '', scope: { kind: 'self', business_date: '2026-12-08' }, coverage,
      observed_at: null, read_at: '2026-12-08T02:00:00+00:00', error_code: null, actions: [], retention: 'normal' as const,
    };
    if (view === 'list_sent') {
      return { ...base, data: { items: [], active: 0, overdue: 0, due_today: 0 } };
    }
    if (view === 'list_completed') {
      return {
        ...base,
        read_at: null,
        scope: { kind: 'self', business_date: '2026-12-08', window_days: 30, source: 'internal' },
        data: { completed: 0, with_due: 0, on_time: 0 },
      };
    }
    return {
      ...base,
      data: {
        due: { overdue: [], today: [], tomorrow: [] },
        week: [
          { date: '2026-12-08', count: 0 },
          { date: '2026-12-09', count: 0 },
          { date: '2026-12-10', count: 0 },
          { date: '2026-12-11', count: 0 },
          { date: '2026-12-12', count: 0 },
          { date: '2026-12-13', count: 0 },
          { date: '2026-12-14', count: 0 },
        ],
        without_due: 0,
        handling: [],
        oa_sync: { status: 'never', last_success_at: null },
        oa_total: 0,
        oa_recent: [],
      },
    };
  });
  sheetWorkbenchMock.getSessionWorkbook.mockReset();
  sheetWorkbenchMock.getSessionWorkbook.mockResolvedValue({ workbook: null });
  sheetWorkbenchMock.deleteSessionWorkbook.mockReset();
  sheetWorkbenchMock.deleteSessionWorkbook.mockResolvedValue(undefined);
  identityMock.readMe.mockReset();
  identityMock.readMe.mockResolvedValue({
    authenticated: true,
    display_name: DISPLAY_NAME,
    org: { department_name: '部门乙', department_id: '22' },
    org_status: 'ok',
    avatar_path: '/api/v1/me/avatar',
  });
  useAIDockStore.setState({
    contextNotice: null,
    draft: '',
    lastOpenMode: 'drawer',
    mode: 'closed',
    pageContextDeclaration: null,
    sessionContextMode: 'page',
    sessionId: null,
    transcript: [],
    confirmationResults: {},
  });
});

describe('ChatPage request boundary', () => {
  beforeEach(() => {
    runtimeMock.action.mockClear();
    runtimeMock.handle.mockClear();
    localStorage.clear();
    sessionStorage.clear();
    useAuthStore.setState({ generation: 1, status: 'authenticated' });
    vi.spyOn(globalThis.crypto, 'randomUUID').mockReturnValue(SESSION_A);
  });

  it('blocks ordinary Chat until the current generation me query succeeds', async () => {
    let resolveMe!: (value: ReturnType<typeof browserMe>) => void;
    identityMock.readMe.mockReturnValueOnce(new Promise((resolve) => { resolveMe = resolve; }));
    const fetchMock = vi.fn().mockResolvedValue(response(envelope()));
    vi.stubGlobal('fetch', fetchMock);
    const { client } = renderChat();
    await waitFor(() => expect(identityMock.readMe).toHaveBeenCalledTimes(1));
    attemptSendMessage('查询虚构记录 DEMO-731');
    expect(fetchMock).not.toHaveBeenCalled();
    expect(runtimeMock.handle).not.toHaveBeenCalled();

    await act(async () => { resolveMe(browserMe('owner_a')); });
    await waitFor(() => expect(client.getQueryState(identityQueryKey(1))?.status).toBe('success'));
    expect(await screen.findByRole('checkbox', { name: '使用浏览器只读技能' })).not.toBeChecked();
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, options] = fetchMock.mock.calls[0]!;
    expect(url).toBe('/api/v1/runtime/handle');
    expect(JSON.parse(options.body)).toMatchObject({
      channel: 'web', message: '查询虚构记录 DEMO-731', client_request_id: SESSION_A,
      client_capabilities: { chat_progress_v1: true },
    });
  });

  it('does not use a late old-generation me response to enable a new Chat send', async () => {
    let oldMe!: (value: ReturnType<typeof browserMe>) => void;
    let newMe!: (value: ReturnType<typeof browserMe>) => void;
    identityMock.readMe.mockReturnValueOnce(new Promise((resolve) => { oldMe = resolve; }))
      .mockReturnValueOnce(new Promise((resolve) => { newMe = resolve; }));
    const fetchMock = vi.fn().mockResolvedValue(response(envelope()));
    vi.stubGlobal('fetch', fetchMock);
    const { client } = renderChat();
    await waitFor(() => expect(identityMock.readMe).toHaveBeenCalledTimes(1));
    act(() => { useAuthStore.setState({ generation: 2, status: 'authenticated' }); });
    await waitFor(() => expect(identityMock.readMe).toHaveBeenCalledTimes(2));
    await act(async () => { oldMe(browserMe('old_owner')); });
    await waitFor(() => expect(client.getQueryState(identityQueryKey(1))?.status).toBe('success'));
    expect(client.getQueryState(identityQueryKey(2))?.status).toBe('pending');
    attemptSendMessage('查询虚构记录 DEMO-842');
    expect(fetchMock).not.toHaveBeenCalled();
    expect(sessionStorage.getItem(BROWSER_STORAGE_KEY)).toBeNull();
    expect(screen.queryByRole('region', { name: '浏览器结果' })).not.toBeInTheDocument();

    await act(async () => { newMe(browserMe('new_owner')); });
    await waitFor(() => expect(client.getQueryState(identityQueryKey(2))?.status).toBe('success'));
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(JSON.parse(fetchMock.mock.calls[0]![1].body).message).toBe('查询虚构记录 DEMO-842');
  });

  it('discards an old-owner ordinary Chat admission after an auth generation change', async () => {
    identityMock.readMe.mockResolvedValue(browserMe('owner_a'));
    let resolveHandle!: (value: Response) => void;
    const fetchMock = vi.fn().mockReturnValue(new Promise((resolve) => { resolveHandle = resolve; }));
    vi.stubGlobal('fetch', fetchMock);
    const { client } = renderChat();
    await waitFor(() => expect(client.getQueryState(identityQueryKey(1))?.status).toBe('success'));
    await sendMessage('查询虚构记录 DEMO-731');
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const signal = fetchMock.mock.calls[0]![1].signal as AbortSignal;
    identityMock.readMe.mockResolvedValue(browserMe('owner_b'));
    act(() => { useAuthStore.setState({ generation: 2, status: 'authenticated' }); });
    expect(signal.aborted).toBe(true);
    await act(async () => { resolveHandle(response(acceptedBrowserEnvelope())); });
    await waitFor(() => expect(client.getQueryState(identityQueryKey(2))?.status).toBe('success'));
    expect(sessionStorage.getItem(BROWSER_STORAGE_KEY)).toBeNull();
    expect(screen.queryByRole('region', { name: '浏览器结果' })).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(useAIDockStore.getState().transcript.filter((item) => item.role === 'assistant')).toEqual([]);
  });

  it('hides a verified value and clears accepted IDs after a cross-tab owner switch', async () => {
    identityMock.readMe.mockResolvedValueOnce(browserMe('owner_a'))
      .mockResolvedValueOnce(browserMe('owner_b'));
    const fetchMock = vi.fn((url: string) => (url === '/api/v1/me'
      // App-wide revalidation reads /me through the request layer; serve the same identity mock.
      ? Promise.resolve(identityMock.readMe()).then((me: unknown) => response(me))
      : Promise.resolve(response(
        url === '/api/v1/runtime/handle' ? acceptedBrowserEnvelope()
          : { run: verifiedBrowserRun(), value: { synthetic_value: 'visible_to_owner_a' } },
      ))));
    vi.stubGlobal('fetch', fetchMock);
    // Focus revalidation is app-wide; the page follows its result.
    renderChat(makeClient(), { revalidation: true });
    fireEvent.click(await screen.findByRole('checkbox', { name: '使用浏览器只读技能' }));
    await sendMessage('synthetic read');
    expect(await screen.findByRole('region', { name: '浏览器结果' }))
      .toHaveTextContent('visible_to_owner_a');
    expect(sessionStorage.getItem(BROWSER_STORAGE_KEY)).not.toBeNull();

    fireEvent.focus(window);
    expect(screen.queryByText(/visible_to_owner_a/)).not.toBeInTheDocument();
    await waitFor(() => expect(sessionStorage.getItem(BROWSER_STORAGE_KEY)).toBeNull());
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/v1/runtime/handle'))
      .toHaveLength(1);
  });

  it('keeps a verified value hidden while fresh identity is unavailable', async () => {
    identityMock.readMe.mockResolvedValueOnce(browserMe('owner_a'))
      .mockRejectedValueOnce(new Error('synthetic_identity_unavailable'));
    const fetchMock = vi.fn((url: string) => (url === '/api/v1/me'
      // App-wide revalidation reads /me through the request layer; serve the same identity mock.
      ? Promise.resolve(identityMock.readMe()).then((me: unknown) => response(me))
      : Promise.resolve(response(
        url === '/api/v1/runtime/handle' ? acceptedBrowserEnvelope()
          : { run: verifiedBrowserRun(), value: { synthetic_value: 'visible_to_owner_a' } },
      ))));
    vi.stubGlobal('fetch', fetchMock);
    // Focus revalidation is app-wide; the page follows its result.
    renderChat(makeClient(), { revalidation: true });
    fireEvent.click(await screen.findByRole('checkbox', { name: '使用浏览器只读技能' }));
    await sendMessage('synthetic read');
    expect(await screen.findByRole('region', { name: '浏览器结果' }))
      .toHaveTextContent('visible_to_owner_a');

    fireEvent.focus(window);
    expect(screen.queryByText(/visible_to_owner_a/)).not.toBeInTheDocument();
    expect(await screen.findByText('正在核对浏览器任务身份')).toBeInTheDocument();
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/v1/runtime/handle'))
      .toHaveLength(1);
  });

  it('uses the generated client with the fixed web request and one shared CSRF header', async () => {
    const fetchMock = vi.fn().mockResolvedValue(response(envelope()));
    vi.stubGlobal('fetch', fetchMock);
    renderChat();

    await sendMessage('  查询我的 OA 待办  ');

    await screen.findByText('办理完成');
    expect(runtimeMock.handle).toHaveBeenCalledTimes(1);
    expect(runtimeMock.handle).toHaveBeenCalledWith({
      channel: 'web',
      client_request_id: SESSION_A,
      client_capabilities: { chat_progress_v1: true, im_broadcast_card_v1: true, im_broadcast_org_v1: true },
      message: '查询我的 OA 待办',
      session_id: SESSION_A,
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/runtime/handle',
      expect.objectContaining({ method: 'POST' }),
    );
    const request = fetchMock.mock.calls[0]?.[1] as RequestInit;
    const headers = Object.entries(request.headers as Record<string, string>);
    expect(
      headers.filter(([name]) => name.toLowerCase() === 'x-eternalai-csrf'),
    ).toEqual([['X-EternalAI-CSRF', '1']]);
    expect(
      headers.some(([name]) => name.toLowerCase() === 'x-eternalai-roles'),
    ).toBe(false);
  });

  it('sends on Enter only outside IME composition and without Shift', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(envelope())));
    renderChat();
    const input = screen.getByLabelText('办理请求');
    fireEvent.change(input, { target: { value: '查询我的 OA 待办' } });
    await waitFor(() => expect(screen.getByRole('button', { name: '发送' })).toBeEnabled());

    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    fireEvent.keyDown(input, { key: 'Enter', keyCode: 229 });
    fireEvent.keyDown(input, { key: 'Enter', isComposing: true });
    expect(runtimeMock.handle).not.toHaveBeenCalled();

    fireEvent.keyDown(input, { key: 'Enter' });
    await screen.findByText('办理完成');
    expect(runtimeMock.handle).toHaveBeenCalledTimes(1);
  });

  it('reuses one client session across a normal page remount', async () => {
    vi.mocked(globalThis.crypto.randomUUID).mockReturnValue(SESSION_A);
    const fetchMock = vi.fn().mockResolvedValue(response(envelope()));
    vi.stubGlobal('fetch', fetchMock);
    const firstMount = renderChat();

    await sendMessage('第一条请求');
    await waitFor(() => expect(runtimeMock.handle).toHaveBeenCalledTimes(1));
    await screen.findByText('办理完成');
    await sendMessage('第二条请求');
    await waitFor(() => expect(runtimeMock.handle).toHaveBeenCalledTimes(2));
    firstMount.unmount();

    renderChat();
    await sendMessage('新页面请求');
    await waitFor(() => expect(runtimeMock.handle).toHaveBeenCalledTimes(3));

    expect(runtimeMock.handle.mock.calls.map(([request]) => request.session_id)).toEqual([
      SESSION_A,
      SESSION_A,
      SESSION_A,
    ]);
    expect(runtimeMock.handle.mock.calls.map(([request]) => request.client_request_id)).toEqual([
      SESSION_A, SESSION_A, SESSION_A,
    ]);
  });

  it('blocks duplicate submission while the POST is pending', async () => {
    let resolveRequest!: (value: Response) => void;
    const fetchMock = vi.fn().mockReturnValue(
      new Promise<Response>((resolve) => {
        resolveRequest = resolve;
      }),
    );
    vi.stubGlobal('fetch', fetchMock);
    renderChat();

    await sendMessage('只发送一次');
    expect(runtimeMock.handle).toHaveBeenCalledWith({
      channel: 'web', session_id: SESSION_A, client_request_id: SESSION_A,
      message: '只发送一次', client_capabilities: { chat_progress_v1: true, im_broadcast_card_v1: true, im_broadcast_org_v1: true },
    });
    expect(await screen.findByRole('status')).toHaveTextContent('正在办理');
    expect(screen.getByLabelText('办理请求')).toBeDisabled();
    const pendingButton = screen.getByRole('button', { name: '发送' });
    expect(pendingButton).not.toBeNull();
    fireEvent.click(pendingButton as HTMLButtonElement);
    const form = screen.getByLabelText('办理请求').closest('form');
    expect(form).not.toBeNull();
    fireEvent.submit(form as HTMLFormElement);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    act(() => resolveRequest(response(envelope())));
    await screen.findByText('办理完成');
    await waitFor(() => expect(screen.getByLabelText('办理请求')).toBeEnabled());
  });
});

describe('ChatPage response projection', () => {
  beforeEach(() => {
    runtimeMock.action.mockClear();
    runtimeMock.handle.mockClear();
    useAuthStore.setState({ generation: 1, status: 'authenticated' });
    vi.spyOn(globalThis.crypto, 'randomUUID').mockReturnValue(SESSION_A);
  });

  it.each([
    ['completed', 'none', '业务已完成', '办理完成'],
    ['blocked', 'none', '无权限，操作被拒绝', '请求被拒绝'],
    ['waiting_user', 'confirm', '请确认提交操作', '需要确认'],
    ['failed', 'none', '操作超时，请重试', '办理失败'],
    ['no_capability_found', 'none', '暂未接入该能力', '暂不可办理'],
  ])('renders %s with a distinct textual status', async (status, action, message, label) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({
            status,
            message,
            ui: {
              component_type: action === 'confirm' ? 'confirm_card' : 'none',
              action,
              target_system: action === 'confirm' ? 'oa' : null,
              payload: {},
            },
          }),
        ),
      ),
    );
    renderChat();

    await sendMessage('状态测试');

    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByText(label)).toBeInTheDocument();
  });

  it('uses fallback text only when the safe message is empty', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(envelope({ message: '   ', fallback_text: '安全降级文本' })),
      ),
    );
    renderChat();

    await sendMessage('需要降级文本');

    expect(await screen.findByText('安全降级文本')).toBeInTheDocument();
  });

  it('treats clarification as a new explicit request without inventing options', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        response(
          envelope({
            status: 'blocked',
            message: '请先选择明确的账套后继续',
            ui: {
              component_type: 'operator_handback_card',
              action: 'clarify_scope',
              target_system: 'u8',
              payload: { options: ['RAW_OPTION_A', 'RAW_OPTION_B'] },
            },
          }),
        ),
      )
      .mockResolvedValueOnce(response(envelope({ message: '已查询指定账套' })));
    vi.stubGlobal('fetch', fetchMock);
    renderChat();

    await sendMessage('查询单据状态');
    expect(await screen.findByText('请先选择明确的账套后继续')).toBeInTheDocument();
    expect(screen.getByText(/完整重述为一条新请求/)).toBeInTheDocument();
    expect(screen.queryByText(/RAW_OPTION/)).not.toBeInTheDocument();

    await sendMessage('查询湖南账套的 U8-AP-0033 单据状态');
    expect(await screen.findByText('已查询指定账套')).toBeInTheDocument();
    expect(runtimeMock.handle).toHaveBeenCalledTimes(2);
    expect(runtimeMock.handle.mock.calls[1]?.[0]).toEqual({
      channel: 'web',
      client_request_id: SESSION_A,
      client_capabilities: { chat_progress_v1: true, im_broadcast_card_v1: true, im_broadcast_org_v1: true },
      message: '查询湖南账套的 U8-AP-0033 单据状态',
      session_id: SESSION_A,
    });
  });

  it.each([
    [
      'a non-string displayed argument value',
      'confirm_card',
      confirmPayload({ displayed_argument_values: { decision: 1 } }),
    ],
    [
      'a non-string field name',
      'confirm_card',
      confirmPayload({ field_names: ['decision', 2] }),
    ],
    [
      'an empty capability id',
      'confirm_card',
      confirmPayload({ capability_id: '   ' }),
    ],
    [
      'a missing capability id',
      'confirm_card',
      confirmPayload({ capability_id: undefined }),
    ],
    [
      'a non-confirm component type',
      'operator_handback_card',
      confirmPayload(),
    ],
  ])('fails closed for confirmation payload with %s', async (_label, componentType, payload) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          confirmEnvelope({
            ui: {
              component_type: componentType,
              action: 'confirm',
              target_system: 'oa',
              payload,
            },
          }),
        ),
      ),
    );
    renderChat();

    await sendMessage('提交请假流程');

    expect(await screen.findByText('请复核后提交操作')).toBeInTheDocument();
    expect(
      screen.queryByRole('region', { name: '操作提交前复核' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: '确认提交' }),
    ).not.toBeInTheDocument();
  });

  it('shows a field name without looking up or inventing its missing value', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          confirmEnvelope({
            data: { private_note: 'RAW_HIDDEN_ARGUMENT_VALUE' },
            ui: {
              component_type: 'confirm_card',
              action: 'confirm',
              target_system: 'oa',
              payload: confirmPayload({
                field_names: ['decision', 'private_note'],
                displayed_argument_values: { decision: '同意' },
              }),
            },
          }),
        ),
      ),
    );
    const { container } = renderChat();

    await sendMessage('复核参数展示');

    expect(await screen.findByText('private_note')).toBeInTheDocument();
    expect(screen.getByText('decision')).toBeInTheDocument();
    expect(screen.getByText('同意')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('RAW_HIDDEN_ARGUMENT_VALUE');
    expect(screen.getByText('未提供可展示值')).toBeInTheDocument();
    const card = screen.getByRole('region', { name: '操作提交前复核' });
    const argumentList = card.querySelector('dl');
    expect(argumentList?.tagName).toBe('DL');
    expect(
      Array.from(argumentList?.children ?? []).every(
        (child) =>
          child.tagName === 'DIV' &&
          child.querySelector(':scope > dt') !== null &&
          child.querySelector(':scope > dd') !== null,
      ),
    ).toBe(true);
    expect(container.querySelector('dl dt:last-child')).toBeNull();
  });

  it.each([
    ['missing', undefined],
    ['non-string', 42],
  ])('keeps confirmation text but hides the button for a %s response id', async (_label, responseId) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(confirmEnvelope({ response_id: responseId })),
      ),
    );
    renderChat();

    await sendMessage('缺少响应引用');

    expect(await screen.findByText('请复核后提交操作')).toBeInTheDocument();
    expect(
      screen.getByRole('region', { name: '操作提交前复核' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: '确认提交' }),
    ).not.toBeInTheDocument();
  });

  it('rejects the entire pending-workflow list when a record lacks todo_id', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({
            message: '待办查询完成',
            data: pendingWorkflowsData({
              workflows: [pendingWorkflow({ todo_id: undefined })],
            }),
          }),
        ),
      ),
    );
    renderChat();

    await sendMessage('查询待办');

    expect(await screen.findByText('待办查询完成')).toBeInTheDocument();
    expect(screen.queryByText('待办记录')).not.toBeInTheDocument();
    expect(screen.queryByText('采购申请审批')).not.toBeInTheDocument();
  });

  it('rejects the entire system-message list when link is not string or null', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({
            message: '消息查询完成',
            data: systemMessagesData({
              messages: [systemMessage({ link: 7 })],
            }),
          }),
        ),
      ),
    );
    renderChat();

    await sendMessage('查询消息');

    expect(await screen.findByText('消息查询完成')).toBeInTheDocument();
    expect(screen.queryByText('系统消息')).not.toBeInTheDocument();
    expect(screen.queryByText('流程提醒')).not.toBeInTheDocument();
  });

  it('leaves an unknown data shape as text-only output', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(envelope({ message: '通用完成文本', data: { foo: 1 } })),
      ),
    );
    renderChat();

    await sendMessage('未知数据');

    expect(await screen.findByText('通用完成文本')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: /待办记录|系统消息/ })).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('foo');
  });

  it('marks pending workflows incomplete from count mismatches', async () => {
    renderChat();
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({
            data: pendingWorkflowsData({ authoritative_count: 2 }),
          }),
        ),
      ),
    );

    await sendMessage('数量不一致');
    expect(await screen.findByText('列表可能不完整')).toBeInTheDocument();
    expect(screen.getByText('当前仅展示已取回的 1 条记录。')).toBeInTheDocument();
    expect(screen.getByText('OA 标示共有 2 条。')).toBeInTheDocument();
    expect(screen.getByText('OA 总记录数与实际展示记录数不一致。')).toBeInTheDocument();
    expect(screen.getByText('下一步：到 OA 查看完整列表或稍后重试。')).toBeInTheDocument();
  });

  it('marks pending workflows incomplete when is_complete is false', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({ data: pendingWorkflowsData({ is_complete: false }) }),
        ),
      ),
    );
    renderChat();

    await sendMessage('查询不完整待办');

    expect(await screen.findByText('列表可能不完整')).toBeInTheDocument();
    expect(screen.getByText('采购申请审批')).toBeInTheDocument();
    expect(screen.getByText('OA 表示本次结果尚未完整返回。')).toBeInTheDocument();
    expect(screen.getByText('下一步：到 OA 查看完整列表或稍后重试。')).toBeInTheDocument();
  });

  it('marks system messages incomplete when returned_count is missing', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({ data: systemMessagesData({ returned_count: undefined }) }),
        ),
      ),
    );
    renderChat();

    await sendMessage('查询不完整消息');

    expect(await screen.findByText('列表可能不完整')).toBeInTheDocument();
    expect(screen.getByText('流程提醒')).toBeInTheDocument();
    expect(screen.getByText('OA 未提供本次返回记录数。')).toBeInTheDocument();
    expect(screen.getByText('下一步：到 OA 查看完整列表或稍后重试。')).toBeInTheDocument();
  });

  it('marks system messages incomplete when is_complete is false', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({ data: systemMessagesData({ is_complete: false }) }),
        ),
      ),
    );
    renderChat();

    await sendMessage('查询生产方声明不完整的消息');

    expect(await screen.findByText('列表可能不完整')).toBeInTheDocument();
    expect(screen.getByText('流程提醒')).toBeInTheDocument();
    expect(screen.getByText('OA 表示本次结果尚未完整返回。')).toBeInTheDocument();
    expect(screen.getByText('下一步：到 OA 查看完整列表或稍后重试。')).toBeInTheDocument();
  });

  it('does not render an incomplete zero-row response as a normal empty state', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({
            data: pendingWorkflowsData({
              workflows: [],
              returned_count: 0,
              authoritative_count: 0,
              is_complete: false,
            }),
          }),
        ),
      ),
    );
    renderChat();

    await sendMessage('查询零行不完整待办');

    expect(await screen.findByText('当前仅展示已取回的 0 条记录。')).toBeInTheDocument();
    expect(screen.getByText('OA 表示本次结果尚未完整返回。')).toBeInTheDocument();
    expect(screen.getByText('下一步：到 OA 查看完整列表或稍后重试。')).toBeInTheDocument();
  });

  it('renders only an allowlisted OA href with the required new-window attributes', () => {
    const records = projectRecords(
      systemMessagesData({
        messages: [systemMessage({ link: '/oa/messages/001' })],
      }),
      {
        baseUrl: 'http://oa.synthetic.invalid',
        pathPrefixes: ['/oa'],
      },
    );
    if (records === null) throw new Error('records projection failed');

    const { container } = render(<RecordsList records={records} />);
    const link = screen.getByRole('link', { name: '去 OA 查看（新窗口）' });

    expect(link).toHaveAttribute(
      'href',
      'http://oa.synthetic.invalid/oa/messages/001',
    );
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(link.className).toContain('oaLink');
    expect(container.textContent).not.toContain('/oa/messages/001');
  });

  it('keeps the OA navigation click target at least 44 by 44 CSS pixels', () => {
    const stylesheet = readFileSync(
      resolve(process.cwd(), 'src/components/RuntimeViews.module.css'),
      'utf8',
    );
    const oaLinkRule = /\.oaLink\s*\{(?<body>[^}]*)\}/.exec(stylesheet);

    expect(oaLinkRule?.groups?.body).toMatch(/min-width:\s*44px\s*;/);
    expect(oaLinkRule?.groups?.body).toMatch(/min-height:\s*44px\s*;/);
  });

  it('retains a record but removes an untrusted OA link and gives recovery guidance', () => {
    const untrustedLink = 'https://evil.synthetic.invalid/oa/messages/001';
    const records = projectRecords(
      systemMessagesData({
        messages: [systemMessage({ link: untrustedLink })],
      }),
      {
        baseUrl: 'http://oa.synthetic.invalid',
        pathPrefixes: ['/oa'],
      },
    );
    if (records === null) throw new Error('records projection failed');

    const { container } = render(<RecordsList records={records} />);

    expect(screen.getByText('流程提醒')).toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText(/OA 提供的链接未通过安全校验/)).toBeInTheDocument();
    expect(screen.getByText(/到 OA 消息中心查找或联系管理员/)).toBeInTheDocument();
    expect(container.textContent).not.toContain(untrustedLink);
  });

  it('retains a record and gives recovery guidance when OA supplies no link', () => {
    const records = projectRecords(
      systemMessagesData({
        messages: [systemMessage({ link: null })],
      }),
      {
        baseUrl: 'http://oa.synthetic.invalid',
        pathPrefixes: ['/oa'],
      },
    );
    if (records === null) throw new Error('records projection failed');

    render(<RecordsList records={records} />);

    expect(screen.getByText('流程提醒')).toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText(/OA 未提供可打开的链接/)).toBeInTheDocument();
    expect(screen.getByText(/到 OA 消息中心查找或联系管理员/)).toBeInTheDocument();
  });

  it('renders long message content as folded plain text and never exposes OA links', async () => {
    const content = `<script>alert(1)</script>${' 正文'.repeat(50)}`;
    const link = '/desktop/messages/001';
    const mobileLink = '/mobile/messages/001';
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({
            data: systemMessagesData({
              messages: [systemMessage({ content, link, mobile_link: mobileLink })],
            }),
          }),
        ),
      ),
    );
    const { container } = renderChat();

    await sendMessage('安全展示消息正文');

    expect(await screen.findByText('展开完整正文')).toBeInTheDocument();
    expect(screen.getByText(content)).toBeInTheDocument();
    expect(container.querySelector('details')).not.toHaveAttribute('open');
    expect(container.querySelector('script')).toBeNull();
    expect(screen.getByRole('region', { name: '办理会话' }).querySelector('a')).toBeNull();
    expect(screen.getByText(/当前部署未配置可信 OA 地址/)).toBeInTheDocument();
    expect(screen.getByText(/到 OA 消息中心查找或联系管理员/)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain(link);
    expect(document.body.textContent).not.toContain(mobileLink);
  });

  it('fails closed for an action outcome outside the nine-value contract', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({
            message: 'RAW_FUTURE_OUTCOME',
            data: {
              action_outcome: 'future_outcome',
              result: pendingWorkflowsData(),
            },
          }),
        ),
      ),
    );
    renderChat();

    await sendMessage('未知动作结果');

    expect(
      await screen.findByText('当前响应无法安全显示，请稍后重试。'),
    ).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/RAW_FUTURE_OUTCOME|采购申请审批/);
  });

  const actionOutcomeCases = [
    ['accepted', '操作已受理，已进入本次执行流程。'],
    [
      'action_gate_unavailable',
      '确认通道暂不可用，无法确认本次操作结果。请先核对业务状态，避免重复提交。',
    ],
    ['no_pending_action', '未找到可继续的待确认操作，本次操作未执行。'],
    ['action_binding_incomplete', '操作绑定信息不完整，本次操作未执行。'],
    ['action_reference_mismatch', '确认引用与当前待办不匹配，本次操作未执行。'],
    ['action_pending_changed', '待确认内容已发生变化，本次操作未执行。'],
    ['action_already_claimed', '这项操作已经处理过，未重复执行；本次未执行新的操作。'],
    ['action_stale', '确认已过期，本次操作未执行。'],
    ['action_version_conflict', '操作版本已变化，本次操作未执行。'],
  ] as const;

  it.each(actionOutcomeCases)(
    'renders the distinct closed message for action outcome %s',
    async (actionOutcome, expected) => {
      const accepted = actionOutcome === 'accepted';
      vi.stubGlobal(
        'fetch',
        vi.fn().mockResolvedValue(
          response(
            envelope({
              status: accepted ? 'completed' : 'failed',
              message: accepted
                ? '操作已完成。'
                : '结构化操作未被受理，本次未执行。',
              data: { action_outcome: actionOutcome, result: null },
            }),
          ),
        ),
      );
      renderChat();

      await sendMessage('动作结果文案');

      expect(await screen.findByText(expected)).toBeInTheDocument();
      expect(new Set(actionOutcomeCases.map(([, message]) => message)).size).toBe(9);
      if (actionOutcome === 'action_gate_unavailable') {
        expect(expected).toContain('无法确认');
        expect(expected).not.toContain('未执行');
      } else if (!accepted) {
        expect(expected).toContain('未执行');
      }
      if (actionOutcome === 'action_already_claimed') {
        expect(expected).toContain('已经处理过，未重复执行');
      }
    },
  );

  it('submits one structured action, keeps its pending state independent, and appends the result', async () => {
    let resolveAction!: (value: Response) => void;
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(response(confirmEnvelope()))
      .mockReturnValueOnce(
        new Promise<Response>((resolve) => {
          resolveAction = resolve;
        }),
      );
    vi.stubGlobal('fetch', fetchMock);
    renderChat();

    await sendMessage('提交审批同意');
    const confirmButton = await screen.findByRole('button', {
      name: '确认提交',
    });
    // Business wording only: no capability id and no protocol enum on the card.
    expect(screen.queryByText('oa.approval.confirm')).not.toBeInTheDocument();
    expect(screen.getByText('提交 OA 审批同意操作')).toBeInTheDocument();
    expect(screen.queryByText('oa')).not.toBeInTheDocument();
    expect(screen.getByText('OA')).toBeInTheDocument();
    expect(screen.getByText('decision')).toBeInTheDocument();
    expect(screen.getByText('同意')).toBeInTheDocument();
    expect(screen.getByText('comment')).toBeInTheDocument();

    fireEvent.click(confirmButton);
    fireEvent.click(confirmButton);

    await waitFor(() => expect(runtimeMock.action).toHaveBeenCalledTimes(1));
    expect(runtimeMock.action).toHaveBeenCalledWith({
      channel: 'web',
      session_id: SESSION_A,
      action: {
        action_type: 'confirm',
        response_id: 'response-confirm-1',
        confirmed: true,
      },
    });
    expect(confirmButton).toBeDisabled();
    expect(screen.getByLabelText('办理请求')).toBeEnabled();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[1]?.[0]).toBe('/api/v1/runtime/action');
    expect(fetchMock.mock.calls.slice(1).some(([path]) => path === '/api/v1/runtime/handle')).toBe(false);
    expect(runtimeMock.handle).toHaveBeenCalledTimes(1);

    act(() =>
      resolveAction(
        response(
          envelope({
            response_id: 'response-action-result',
            message: '操作已完成。',
            data: {
              action_outcome: 'accepted',
              result: pendingWorkflowsData(),
            },
          }),
        ),
      ),
    );

    expect(
      (await screen.findAllByText('操作已受理，已进入本次执行流程。'))[0],
    ).toBeInTheDocument();
    expect(screen.getByText('采购申请审批')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('button', { name: '确认提交' })).not.toBeInTheDocument());
    expect(screen.getByText('提交 OA 审批同意操作')).toBeInTheDocument();
    // 保留旧测试保护的 44×44 点击区域；新版卡片尚无等价样式，交主控修复。
    expect(confirmButton.className).toContain('minimumActionTarget');
  });

  it('keeps action result business keys nested and projects only data.result', () => {
    const projected = projectResponse(
      envelope({
        data: {
          action_outcome: 'accepted',
          result: systemMessagesData(),
          workflows: [pendingWorkflow({ title: 'RAW_FLATTENED_WORKFLOW' })],
          returned_count: 1,
          authoritative_count: 1,
          is_complete: true,
        },
      }),
    );

    expect(projected.actionOutcome).toBe('accepted');
    expect(projected.records?.kind).toBe('system_messages');
    expect(projected).not.toHaveProperty('result');
    expect(projected).not.toHaveProperty('workflows');
    expect(JSON.stringify(projected)).not.toContain('RAW_FLATTENED_WORKFLOW');
  });

  it('keeps policy denial distinct from failure, missing capability, and binding', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({
            status: 'blocked',
            message: '无权限，操作被拒绝',
            ui: {
              component_type: 'operator_handback_card',
              action: 'none',
              reason_code: 'RAW_POLICY_REASON',
              payload: {},
            },
          }),
        ),
      ),
    );
    renderChat();

    await sendMessage('查询敏感汇总');

    expect(await screen.findByText('无权限，操作被拒绝')).toBeInTheDocument();
    expect(screen.getByText('请求被拒绝')).toBeInTheDocument();
    expect(screen.queryByText(/办理失败|暂不可办理|需要账号绑定/)).not.toBeInTheDocument();
    expect(screen.queryByText('RAW_POLICY_REASON')).not.toBeInTheDocument();
  });

  it.each([['oa', 'OA'], ['business_platform', '业务平台']] as const)(
    'shows only an allowlisted target-system label for binding: %s', async (target, label) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({
            status: 'blocked',
            message: '需要绑定账号才能继续',
            ui: {
              component_type: 'operator_handback_card',
              action: 'bind_required',
              target_system: target,
              reason_code: 'RAW_BIND_REASON',
              payload: {},
            },
          }),
        ),
      ),
    );
    renderChat();

    await sendMessage('查询 OA 待办');

    expect(await screen.findByText(`目标系统：${label}`)).toBeInTheDocument();
    expect(screen.queryByText('RAW_BIND_REASON')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /绑定|解绑/ })).not.toBeInTheDocument();
  });

  it.each([
    ['unknown schema', { schema_version: 'future.v9', message: 'RAW_SCHEMA' }],
    ['missing schema', { schema_version: undefined, message: 'RAW_MISSING_SCHEMA' }],
    ['unknown status', { status: 'queued', message: 'RAW_STATUS' }],
    ['non-string message', { message: { raw: 'RAW_MESSAGE' } }],
    ['missing UI', { ui: null, message: 'RAW_UI' }],
    [
      'unknown action',
      {
        message: 'RAW_ACTION',
        ui: { component_type: 'none', action: 'execute_now', target_system: null },
      },
    ],
    [
      'unknown target',
      {
        status: 'blocked',
        message: 'RAW_TARGET',
        ui: { component_type: 'none', action: 'bind_required', target_system: 'evil' },
      },
    ],
  ])('fails closed for %s', async (_label, overrides) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(response(envelope(overrides))),
    );
    renderChat();

    await sendMessage('不兼容响应测试');

    expect(
      await screen.findByText('当前响应无法安全显示，请稍后重试。'),
    ).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/RAW_/);
  });

  it('fails closed for a non-JSON success response', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response('RAW_NON_JSON_RESPONSE', {
          status: 200,
          headers: { 'Content-Type': 'text/plain' },
        }),
      ),
    );
    renderChat();

    await sendMessage('非 JSON 响应测试');

    expect(
      await screen.findByText('当前响应无法安全显示，请稍后重试。'),
    ).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('RAW_NON_JSON_RESPONSE');
  });

  it('keeps submission context out of mutation variables while pending and after completion', async () => {
    let resolveResponse!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => { resolveResponse = resolve; });
    const fetchMock = vi.fn().mockReturnValue(pending);
    vi.stubGlobal('fetch', fetchMock);
    const { client } = renderChat();
    const message = '私有执行上下文测试';
    await sendMessage(message);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const variables = () => client.getMutationCache().getAll().map((item) => item.state.variables);
    expect(useAIDockStore.getState().sessionId).toBe(SESSION_A);
    expect(variables()).toEqual([message]);
    await act(async () => { resolveResponse(response(envelope())); });
    await screen.findByText('办理完成');
    expect(variables()).toEqual([message]);
    expect(JSON.stringify(variables())).not.toContain(SESSION_A);
  });

  it('retains only approved projections and does not expose other raw envelope fields', async () => {
    const sensitiveMarkers = [
      'RAW_DATA_SECRET',
      'RAW_PAYLOAD_SECRET',
      'RAW_TRACE_SUMMARY',
      'RAW_REASON_CODE',
      'RAW_TASK_ID',
      'RAW_SERVER_SESSION',
      'RAW_TRACE_ID',
    ];
    const consoleSpies = [
      vi.spyOn(console, 'debug').mockImplementation(() => undefined),
      vi.spyOn(console, 'error').mockImplementation(() => undefined),
      vi.spyOn(console, 'info').mockImplementation(() => undefined),
      vi.spyOn(console, 'log').mockImplementation(() => undefined),
      vi.spyOn(console, 'warn').mockImplementation(() => undefined),
    ];
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          envelope({
            response_id: 'RAW_RESPONSE_ID',
            task_id: 'RAW_TASK_ID',
            session_id: 'RAW_SERVER_SESSION',
            trace_id: 'RAW_TRACE_ID',
            trace_summary: 'RAW_TRACE_SUMMARY',
            data: { password: 'RAW_DATA_SECRET' },
            ui: {
              component_type: 'none',
              action: 'none',
              reason_code: 'RAW_REASON_CODE',
              payload: { access_token: 'RAW_PAYLOAD_SECRET' },
            },
          }),
        ),
      ),
    );
    const { client } = renderChat();

    await sendMessage('安全投影测试');
    await screen.findByText('办理完成');

    const observableState = [
      document.body.innerHTML,
      storageText(localStorage),
      storageText(sessionStorage),
      window.location.href,
      JSON.stringify(useAuthStore.getState()),
      JSON.stringify(
        client.getMutationCache().getAll().map((mutation) => ({
          data: mutation.state.data,
          variables: mutation.state.variables,
        })),
      ),
      ...consoleSpies.flatMap((spy) => spy.mock.calls.flat().map(String)),
    ].join('|');
    sensitiveMarkers.forEach((marker) => expect(observableState).not.toContain(marker));
    expect(document.body.textContent).not.toContain('RAW_RESPONSE_ID');
    expect(observableState).not.toContain(SESSION_A);
  });
});

describe('ChatPage HTTP failures', () => {
  beforeEach(() => {
    runtimeMock.action.mockClear();
    runtimeMock.handle.mockClear();
    useAuthStore.setState({ generation: 1, status: 'authenticated' });
    vi.spyOn(globalThis.crypto, 'randomUUID').mockReturnValue(SESSION_A);
  });

  it('uses the unified 401 reauthentication chain without a chat error bubble', async () => {
    const generations = trackAuthGenerations(useAuthStore);
    onTestFinished(generations.stop);
    const client = makeClient();
    const oldGeneration = useAuthStore.getState().generation;
    const oldIdentity = {
      authenticated: true, display_name: DISPLAY_NAME, org: null,
      org_status: 'ok', avatar_path: null,
    };
    const seededKeys = [
      ['private'], ['private', 'unobserved'], ['me', oldGeneration],
      ['work-objects', oldGeneration, 'list', 'active', 'active'],
      ['work-objects', oldGeneration, 'list', 'unconfirmed', ''],
      ['work-objects', oldGeneration, 'list', 'active', 'completed'],
      ['work-objects', oldGeneration, 'detail', 'synthetic-a'],
      ['work-objects', oldGeneration, 'search', 'all', 'synthetic'],
      ['credential-binding', oldGeneration, 'oa'], ['admin', 'registry'],
    ];
    for (const key of seededKeys) {
      client.setQueryData(key, key[0] === 'me' ? oldIdentity : { value: 'cached response' });
    }
    let releaseIdentity!: (value: typeof oldIdentity) => void;
    const lateIdentity = new Promise<typeof oldIdentity>((resolve) => { releaseIdentity = resolve; });
    identityMock.readMe.mockReturnValue(lateIdentity);
    const failedResponse = response(
      { detail: 'RAW_401_BODY' },
      { ok: false, status: 401, statusText: 'Unauthorized' },
    );
    const jsonSpy = vi.spyOn(failedResponse, 'json');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(failedResponse));
    const tree = () => (
      <ConfigProvider button={WORKBENCH_BUTTON_CONFIG}>
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={['/chat']}>
            <AuthenticationEffects />
            <Routes>
              <Route path="/login" element={<div>重新认证</div>} />
              <Route element={<ProtectedRoute />}>
                <Route path="/chat" element={<ChatPage />} />
              </Route>
            </Routes>
          </MemoryRouter>
        </QueryClientProvider>
      </ConfigProvider>
    );
    const mounted = render(tree());
    let refetch!: Promise<void>;
    act(() => { refetch = client.refetchQueries({ queryKey: ['me', oldGeneration], exact: true }); });
    await waitFor(() => expect(identityMock.readMe).toHaveBeenCalledTimes(1));
    for (const key of seededKeys) expect(client.getQueryData(key)).toBeDefined();
    const previousQueries = client.getQueryCache().getAll();

    await sendMessage('触发重新认证');

    expect(await screen.findByText('重新认证')).toBeInTheDocument();
    expect(useAuthStore.getState().status).toBe('unauthenticated');
    const currentGeneration = useAuthStore.getState().generation;
    expect(currentGeneration).toBe(oldGeneration + 1);
    const assertNoPreviousIdentity = (phase: string) => {
      const queries = client.getQueryCache().getAll();
      assertLogoutCache(client, { generations, phase: 'unauthenticated', currentGeneration });
      for (const query of queries) {
        expect.soft(query.queryKey, `${phase}: allowed current identity only`).toEqual(['me', currentGeneration]);
        for (const observer of query.observers) expect.soft(observer.options.enabled).toBe(false);
      }
      expect.soft(previousQueries.every((query) => !queries.includes(query))).toBe(true);
    };
    assertNoPreviousIdentity('cleanup committed');
    await act(async () => { releaseIdentity(oldIdentity); await lateIdentity; await refetch; });
    assertNoPreviousIdentity('late response settled');
    mounted.rerender(tree());
    assertNoPreviousIdentity('subsequent render');
    expect(jsonSpy).not.toHaveBeenCalled();
    expect(screen.queryByText(/请求失败|网络异常|RAW_401_BODY/)).not.toBeInTheDocument();
  });

  it('maps CSRF 403 safely without reauthentication or retry', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      response(
        {
          detail: {
            code: 'csrf_validation_failed',
            message: 'RAW_CSRF_BACKEND_DETAIL',
          },
        },
        { ok: false, status: 403, statusText: 'Forbidden' },
      ),
    );
    vi.stubGlobal('fetch', fetchMock);
    renderChat();

    await sendMessage('CSRF 测试');

    expect(
      await screen.findByText('当前请求来源未通过安全校验，请联系管理员检查部署配置。'),
    ).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/RAW_CSRF|csrf_validation_failed/);
    expect(useAuthStore.getState().status).toBe('authenticated');
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(runtimeMock.handle).toHaveBeenCalledTimes(1);
  });

  it.each([
    [404, 'Not Found', '当前会话不可用，请刷新页面后重试。'],
    [422, 'Unprocessable Entity', '请求格式未通过校验，请重新输入后再试。'],
    [503, 'Service Unavailable', '办理服务暂时不可用，请稍后再试。'],
  ])('maps HTTP %s to fixed safe text', async (status, statusText, expected) => {
    const fetchMock = vi.fn().mockResolvedValue(
      response(
        { detail: { code: `RAW_HTTP_${status}`, message: 'RAW_BACKEND_BODY' } },
        { ok: false, status, statusText },
      ),
    );
    vi.stubGlobal('fetch', fetchMock);
    renderChat();

    await sendMessage(`HTTP ${status}`);

    expect(await screen.findByText(expected)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/RAW_HTTP|RAW_BACKEND_BODY/);
    expect(useAuthStore.getState().status).toBe('authenticated');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('keeps the input and says the previous message is still being handled on a busy session', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      response(
        { detail: { code: 'runtime_session_busy' } },
        { ok: false, status: 409, statusText: 'Conflict' },
      ),
    );
    vi.stubGlobal('fetch', fetchMock);
    renderChat();

    await sendMessage('请再查一下待办');

    expect(await screen.findByText('上一条仍在处理，请稍后再发')).toBeInTheDocument();
    expect(useAIDockStore.getState().draft).toBe('请再查一下待办');
    expect(screen.getByLabelText('办理请求')).toHaveValue('请再查一下待办');
    expect(useAuthStore.getState().status).toBe('authenticated');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('maps a network rejection to fixed safe text without exposing the error', async () => {
    const fetchMock = vi.fn().mockRejectedValue(new Error('RAW_NETWORK_DETAIL'));
    vi.stubGlobal('fetch', fetchMock);
    renderChat();

    await sendMessage('网络失败测试');

    expect(await screen.findByText('网络连接异常，请稍后再试。')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('RAW_NETWORK_DETAIL');
    expect(useAuthStore.getState().status).toBe('authenticated');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

/*
 * 2026-09-02 裁决把「我问过的」从工作事项页迁到 AI 助手页左栏；2026-11-20 起对话历史由后端保存，
 * 左栏只列本人已保存的对话，不再写「存不起来」的限制说明。
 */
describe('ChatPage assistant surfaces', () => {
  it('offers the starter prompts instead of an empty box, and a prompt fills the request', () => {
    renderChat();

    const prompts = screen.getByRole('group', { name: '可以这样问我' });
    expect(within(prompts).getAllByRole('button')).toHaveLength(4);

    fireEvent.click(within(prompts).getByRole('button', { name: '我今天有什么要办的？' }));

    expect(useAIDockStore.getState().draft).toBe('我今天有什么要办的？');
    expect(screen.getByLabelText('办理请求')).toHaveValue('我今天有什么要办的？');
    expect(screen.getByLabelText('办理请求')).toHaveFocus();
    expect(screen.queryByRole('region', { name: '办理会话' })).not.toBeInTheDocument();
  });

  /*
   * 雨爷 2026-09-04 返修第 4 条：删掉输入框上方那个可见标签「办理请求」（画板 `Chat.dc.html` 上没有
   * 这一行），同轮删掉底注「回答基于 OA 实时数据，正式办理以 OA 为准」。**无障碍名称不许跟着丢**：
   * 输入框仍必须有「办理请求」这个可及名称，且不再指向一个已被删掉的 `aria-describedby` 目标。
   */
  it('drops the visible label and footnote while keeping the accessible name', () => {
    renderChat();

    const input = screen.getByLabelText('办理请求');
    expect(input.tagName).toBe('TEXTAREA');
    expect(input).toHaveAttribute('id', 'chat-request');
    expect(input).toHaveAttribute('aria-label', '办理请求');
    // 可见标签与底注都不该再出现，`aria-describedby` 不许指向不存在的 id。
    expect(document.querySelector('label[for="chat-request"]')).toBeNull();
    expect(input).not.toHaveAttribute('aria-describedby');
    expect(document.getElementById('chat-request-hint')).toBeNull();
    expect(document.body.textContent).not.toContain(
      '回答基于 OA 实时数据，正式办理以 OA 为准',
    );
  });

  it('adds the form of address only when a name is actually available', () => {
    expect(greetingWithName(null, new Date(2026, 8, 4, 8, 0, 0))).toBe('早上好');
    expect(greetingWithName('   ', new Date(2026, 8, 4, 8, 0, 0))).toBe('早上好');
    expect(greetingWithName(DISPLAY_NAME, new Date(2026, 8, 4, 8, 0, 0))).toBe(
      `${DISPLAY_NAME}，早上好`,
    );
  });

  it('maps every part of the day to a greeting without a form of address', () => {
    const cases: [number, string][] = [
      [2, '夜里好'],
      [8, '早上好'],
      [12, '中午好'],
      [15, '下午好'],
      [21, '晚上好'],
    ];
    for (const [hour, expected] of cases) {
      expect(greetingByHour(new Date(2026, 8, 4, hour, 0, 0))).toBe(expected);
    }
  });

  it('lists no conversation and no stale limitation when nothing is saved yet', async () => {
    useAuthStore.setState({ generation: 1, status: 'authenticated' });
    const fetchMock = vi.fn().mockResolvedValue(response({ items: [], next_cursor: null }));
    vi.stubGlobal('fetch', fetchMock);
    renderChat();

    fireEvent.click(screen.getByRole('button', { name: '历史对话' }));
    const rail = screen.getByRole('complementary', { name: '我问过的' });
    expect(within(rail).getByRole('heading', { name: '我问过的' })).toBeInTheDocument();
    expect(await within(rail).findByText('还没有保存的对话。')).toBeInTheDocument();
    expect(String(fetchMock.mock.calls[0]?.[0])).toBe('/api/v1/conversations?limit=20');
    expect(rail.textContent).not.toContain('现在没有正在进行的对话。');
    expect(rail.textContent).not.toContain('要留档请到「工作事项」里办。');
    expect(within(rail).queryAllByText(/存不起来|留档|没有正在进行/)).toHaveLength(0);
    expect(within(rail).queryAllByRole('listitem')).toHaveLength(0);
  });

  it('lists the saved conversations and marks the one currently open', async () => {
    useAuthStore.setState({ generation: 1, status: 'authenticated' });
    const current = `sid_v1.${'a'.repeat(43)}.${'b'.repeat(43)}`;
    const other = `sid_v1.${'c'.repeat(43)}.${'d'.repeat(43)}`;
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response({
      items: [
        {
          session_id: current, client_session_id: SESSION_A, title: '先问一句',
          updated_at: '2026-11-20T09:00:00+09:00',
        },
        {
          session_id: other, client_session_id: null, title: '昨天的待办',
          updated_at: '2026-11-19T09:00:00+09:00',
        },
      ],
      next_cursor: null,
    })));
    renderChat();

    act(() => {
      useAIDockStore.setState({ sessionId: SESSION_A });
      useAIDockStore.getState().appendTranscript({ role: 'user', text: '先问一句' });
      useAIDockStore.getState().appendTranscript({ role: 'user', text: '再问一句' });
    });

    fireEvent.click(screen.getByRole('button', { name: '历史对话' }));
    const rail = screen.getByRole('complementary', { name: '我问过的' });
    const entries = await within(rail).findAllByRole('listitem');
    expect(entries).toHaveLength(2);
    expect(within(entries[0]!).getByRole('button', { name: /^先问一句/ }))
      .toHaveAttribute('aria-current', 'true');
    expect(within(entries[1]!).getByRole('button', { name: /^昨天的待办/ }))
      .not.toHaveAttribute('aria-current');
    expect(rail.textContent).not.toContain('再问一句');
    expect(within(rail).queryAllByText(/存不起来/)).toHaveLength(0);
  });

  it('separates the loading, empty and failed states of the conversation', async () => {
    let resolveRequest!: (value: Response) => void;
    const fetchMock = vi.fn().mockReturnValue(
      new Promise<Response>((resolve) => {
        resolveRequest = resolve;
      }),
    );
    vi.stubGlobal('fetch', fetchMock);
    renderChat();

    // 空：首页与快捷指令可用，消息线程尚未出现。
    expect(screen.getByRole('group', { name: '可以这样问我' })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '办理会话' })).not.toBeInTheDocument();

    await sendMessage('查一下我的待办');

    // 加载中：有明确的进行中提示。
    const conversation = await screen.findByRole('region', { name: '办理会话' });
    expect(within(conversation).getByRole('status')).toHaveTextContent('正在办理');
    expect(screen.queryByRole('group', { name: '可以这样问我' })).not.toBeInTheDocument();

    act(() =>
      resolveRequest(
        response(
          { detail: { code: 'RAW_HTTP_503', message: 'RAW_BACKEND_BODY' } },
          { ok: false, status: 503, statusText: 'Service Unavailable' },
        ),
      ),
    );

    // 出错：说明这一条没办成，不把失败伪装成「没有数据」。
    expect(
      await screen.findByText('办理服务暂时不可用，请稍后再试。'),
    ).toBeInTheDocument();
    expect(screen.getByText('服务不可用')).toBeInTheDocument();
    expect(
      await screen.findByText(
        '上面这一条没有办成。这里显示的是原因，不是「你没有要办的事」。',
      ),
    ).toBeInTheDocument();
    expect(within(conversation).queryByRole('status')).not.toBeInTheDocument();
    expect(screen.queryByRole('group', { name: '可以这样问我' })).not.toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/RAW_HTTP|RAW_BACKEND_BODY/);
  });
});

describe('confirmation terminal cards', () => {
  beforeEach(() => {
    runtimeMock.action.mockClear();
    runtimeMock.handle.mockClear();
    useAuthStore.setState({ generation: 1, status: 'authenticated' });
    vi.spyOn(globalThis.crypto, 'randomUUID').mockReturnValue(SESSION_A);
  });
  it.each(['cancelled', 'confirmation_invalidated'] as const)(
    'retires only the original card after %s and keeps a later card usable', async (status) => {
      let resolveAction!: (value: Response) => void;
      const fetchMock = vi.fn()
        .mockResolvedValueOnce(response(confirmEnvelope()))
        .mockReturnValueOnce(new Promise<Response>((resolve) => { resolveAction = resolve; }))
        .mockResolvedValueOnce(response(confirmEnvelope({ response_id: 'fresh-card' })))
        .mockResolvedValueOnce(response(envelope({ data: { action_outcome: 'accepted', result: null } })));
      vi.stubGlobal('fetch', fetchMock);
      renderChat();
      await sendMessage('发起操作');
      const oldCard = await screen.findByRole('region', { name: '操作提交前复核' });
      const cancel = within(oldCard).getByRole('button', { name: '取消' });
      const confirm = within(oldCard).getByRole('button', { name: '确认提交' });
      fireEvent.click(cancel); fireEvent.click(cancel); fireEvent.click(confirm);
      await waitFor(() => expect(runtimeMock.action).toHaveBeenCalledTimes(1));
      expect(cancel).toBeDisabled(); expect(confirm).toBeDisabled();
      expect(runtimeMock.action).toHaveBeenCalledWith({
        channel: 'web', session_id: SESSION_A,
        action: { action_type: 'cancel', response_id: 'response-confirm-1' },
      });
      await sendMessage('发起新操作');
      await waitFor(() => expect(screen.getAllByRole('region', { name: '操作提交前复核' })).toHaveLength(2));
      const notice = status === 'cancelled' ? '已取消这项操作，本次未执行。'
        : '此确认已失效，请重新发起。若此前已提交，请先核对业务状态，避免重复操作。';
      act(() => resolveAction(response(envelope({ status, message: notice, data: { action_outcome: status, result: null } }))));
      await waitFor(() => expect(within(oldCard).queryByRole('button')).not.toBeInTheDocument());
      expect(within(oldCard).getByRole('status')).toHaveTextContent(notice);
      expect(within(oldCard).getByText('提交 OA 审批同意操作')).toBeInTheDocument();
      expect(fetchMock.mock.calls[1]?.[0]).toBe('/api/v1/runtime/action');
      expect(runtimeMock.handle).toHaveBeenCalledTimes(2);
      const fresh = screen.getByRole('button', { name: '确认提交' });
      expect(fresh).toBeEnabled(); fireEvent.click(fresh);
      await waitFor(() => expect(runtimeMock.action).toHaveBeenCalledTimes(2));
      expect(runtimeMock.action.mock.calls[1]?.[0].action).toEqual({ action_type: 'confirm', response_id: 'fresh-card', confirmed: true });
      await waitFor(() => expect(screen.queryByRole('button', { name: '确认提交' })).not.toBeInTheDocument());
    },
  );
  it('does not claim cancellation when the network result is unknown', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(response(confirmEnvelope())).mockRejectedValueOnce(new TypeError('network failure')));
    renderChat(); await sendMessage('发起操作');
    fireEvent.click(await screen.findByRole('button', { name: '取消' }));
    await screen.findByText('网络异常');
    expect(useAIDockStore.getState().confirmationResults).toEqual({});
    expect(screen.getByRole('button', { name: '取消' })).toBeEnabled();
    expect(screen.queryByText('已取消这项操作，本次未执行。')).not.toBeInTheDocument();
  });
});

describe('confirmation response routing', () => {
  beforeEach(() => {
    runtimeMock.action.mockClear(); runtimeMock.handle.mockClear();
    useAuthStore.setState({ generation: 1, status: 'authenticated' });
    vi.spyOn(globalThis.crypto, 'randomUUID').mockReturnValue(SESSION_A);
    useAIDockStore.setState({ sessionId: SESSION_A, transcript: [projectResponse(confirmEnvelope())] });
  });
  it.each(['action', 'text'] as const)('ignores a late %s result after a new conversation starts', async (kind) => {
    let resolveRequest!: (value: Response) => void;
    vi.stubGlobal('fetch', vi.fn().mockReturnValue(new Promise<Response>((resolve) => { resolveRequest = resolve; })));
    renderChat();
    if (kind === 'action') fireEvent.click(screen.getByRole('button', { name: '取消' }));
    else await sendMessage('确认 response-confirm-1');
    await waitFor(() => expect(kind === 'action' ? runtimeMock.action : runtimeMock.handle).toHaveBeenCalledTimes(1));
    vi.mocked(crypto.randomUUID).mockReturnValue('22222222-2222-4222-8222-222222222222');
    fireEvent.click(screen.getByRole('button', { name: '新对话' }));
    await act(async () => resolveRequest(response(envelope({ status: 'cancelled', data: { action_outcome: 'cancelled', result: null } }))));
    expect(useAIDockStore.getState().sessionId).toBe('22222222-2222-4222-8222-222222222222');
    expect(useAIDockStore.getState().transcript).toEqual([]);
    expect(useAIDockStore.getState().confirmationResults).toEqual({});
    expect(screen.queryByText('已取消')).not.toBeInTheDocument();
  });
  it.each(['确认 response-confirm-1', '确认'])(
    'uses only an explicit local reference to retire a text confirmation: %s', async (message) => {
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(envelope({ status: 'confirmation_invalidated', data: { action_outcome: 'confirmation_invalidated', result: null } }))));
      renderChat(); await sendMessage(message);
      await screen.findByText('确认已失效');
      expect(runtimeMock.action).not.toHaveBeenCalled();
      expect(runtimeMock.handle).toHaveBeenCalledTimes(1);
      expect(useAIDockStore.getState().confirmationResults).toEqual(
        message === '确认' ? {} : { 'response-confirm-1': 'confirmation_invalidated' },
      );
      if (message === '确认') expect(screen.getByRole('button', { name: '确认提交' })).toBeEnabled();
      else expect(screen.queryByRole('button', { name: '确认提交' })).not.toBeInTheDocument();
    },
  );
  it('retires the accepted card while keeping its next waiting confirmation usable', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(response(confirmEnvelope({ response_id: 'next-round', data: { action_outcome: 'accepted', result: null } }))));
    renderChat();
    const old = screen.getByRole('region', { name: '操作提交前复核' });
    fireEvent.click(within(old).getByRole('button', { name: '确认提交' }));
    await waitFor(() => expect(screen.getAllByRole('region', { name: '操作提交前复核' })).toHaveLength(2));
    expect(within(old).queryByRole('button')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '确认提交' })).toBeEnabled();
    expect(useAIDockStore.getState().confirmationResults).toEqual({ 'response-confirm-1': 'accepted' });
    expect(runtimeMock.handle).not.toHaveBeenCalled();
    expect(runtimeMock.action).toHaveBeenCalledTimes(1);
  });
});
