import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { App as AntApp, ConfigProvider } from 'antd';
import type {
  AdminTaskAccountOption,
  AdminTaskCurrentUser,
  AdminTaskEvidenceItem,
} from '../../../api/adminTaskEvidence';
import { ApiError } from '../../../api/mutator';
import TasksPage from '../TasksPage';

const evidenceApiMocks = vi.hoisted(() => ({
  listTaskEvidenceTasks: vi.fn(),
  listTaskEvidenceAccounts: vi.fn(),
}));

const generatedAdminMocks = vi.hoisted(() => ({
  listTaskEvents: vi.fn(),
}));

vi.mock('../../../api/adminTaskEvidence', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api/adminTaskEvidence')>();
  return {
    ...actual,
    listTaskEvidenceTasks: evidenceApiMocks.listTaskEvidenceTasks,
    listTaskEvidenceAccounts: evidenceApiMocks.listTaskEvidenceAccounts,
  };
});
vi.mock('../../../generated/admin/admin', () => generatedAdminMocks);

const currentUser: AdminTaskCurrentUser = {
  ai_user_id: 'usr_v1_current_admin_0001',
  account_label: '张明',
};

const sampleAccounts: AdminTaskAccountOption[] = [
  {
    ai_user_id: 'usr_v1_current_admin_0001',
    account_label: '张明',
    is_current_user: true,
    task_count: 3,
    last_event_at: '2026-12-12T08:30:00Z',
  },
  {
    ai_user_id: 'usr_v1_other_member_9876543210',
    account_label: null,
    is_current_user: false,
    task_count: 1,
    last_event_at: '2026-12-12T07:15:00Z',
  },
];

const sampleTasks: AdminTaskEvidenceItem[] = [
  {
    task_id: 'task-1',
    session_id: 'session-1',
    ai_user_id: 'usr_v1_current_admin_0001',
    account_label: '张明',
    is_current_user: true,
    status: 'completed',
    capability_id: 'oa.read_overview',
    capability_name: 'OA 待办总览查询',
    error_code: null,
    event_count: 4,
    last_event_at: '2026-12-12T08:30:00Z',
  },
  {
    task_id: 'task-2',
    session_id: 'session-2',
    ai_user_id: 'usr_v1_other_member_9876543210',
    account_label: null,
    is_current_user: false,
    status: 'failed',
    capability_id: null,
    capability_name: null,
    error_code: 'adapter_timeout',
    event_count: 2,
    last_event_at: null,
  },
];

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });
  return render(
    <ConfigProvider>
      <AntApp>
        <QueryClientProvider client={queryClient}>
          <TasksPage />
        </QueryClientProvider>
      </AntApp>
    </ConfigProvider>,
  );
}

function getEvidenceRowByLabel(label: string): HTMLElement {
  const labelNode = screen.getByText(label);
  const row = labelNode.closest('[data-evidence-field]');
  if (!(row instanceof HTMLElement)) {
    throw new Error(`Missing evidence row container for label: ${label}`);
  }
  return row;
}

describe('TasksPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    evidenceApiMocks.listTaskEvidenceTasks.mockResolvedValue({
      items: sampleTasks,
      total: sampleTasks.length,
    });
    evidenceApiMocks.listTaskEvidenceAccounts.mockResolvedValue({
      items: sampleAccounts,
      current_user: currentUser,
    });
    generatedAdminMocks.listTaskEvents.mockResolvedValue({ items: [] });
  });

  it('auto-loads recent tasks and active accounts on mount with localized Chinese view fields', async () => {
    renderPage();

    expect(await screen.findByText('OA 待办总览查询')).toBeInTheDocument();
    expect(screen.getByText('oa.read_overview')).toBeInTheDocument();
    expect(screen.getByText('张明')).toBeInTheDocument();
    expect(screen.getByText('本人')).toBeInTheDocument();
    expect(screen.getByText('业务系统响应超时')).toBeInTheDocument();
    expect(screen.getByText('adapter_timeout')).toBeInTheDocument();
    expect(screen.getByText('未指定能力')).toBeInTheDocument();
    expect(screen.getByText('暂无时间')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /只看本人/ })).toBeInTheDocument();

    expect(evidenceApiMocks.listTaskEvidenceTasks).toHaveBeenCalledWith(
      {},
      expect.any(AbortSignal),
    );
    expect(evidenceApiMocks.listTaskEvidenceAccounts).toHaveBeenCalledTimes(1);
  });

  it('calls listTaskEvidenceTasks with only submitted non-empty trimmed filter keys', async () => {
    renderPage();
    await screen.findByText('OA 待办总览查询');

    fireEvent.change(screen.getByLabelText('账号查询'), {
      target: { value: '  zhangming  ' },
    });
    fireEvent.change(screen.getByLabelText('会话编号'), {
      target: { value: '  session-exact  ' },
    });
    fireEvent.click(screen.getByRole('button', { name: /查\s*询/ }));

    await waitFor(() => {
      expect(evidenceApiMocks.listTaskEvidenceTasks).toHaveBeenLastCalledWith(
        { account: 'zhangming', session_id: 'session-exact' },
        expect.any(AbortSignal),
      );
    });
  });

  it('supports one-click only-self toggle (independent of top-100 list), KPI status filtering, and reset', async () => {
    // 即使本人不在前 100 活跃账号列表内，只要 current_user 存在，只看本人仍可使用
    evidenceApiMocks.listTaskEvidenceAccounts.mockResolvedValueOnce({
      items: [sampleAccounts[1]!],
      current_user: currentUser,
    });
    renderPage();
    await screen.findByText('OA 待办总览查询');

    const onlySelfBtn = await screen.findByRole('button', { name: /只看本人/ });
    fireEvent.click(onlySelfBtn);

    await waitFor(() => {
      expect(evidenceApiMocks.listTaskEvidenceTasks).toHaveBeenLastCalledWith(
        { account: 'usr_v1_current_admin_0001' },
        expect.any(AbortSignal),
      );
    });

    fireEvent.click(screen.getByRole('button', { name: /执行失败/ }));
    await waitFor(() => {
      expect(evidenceApiMocks.listTaskEvidenceTasks).toHaveBeenLastCalledWith(
        { account: 'usr_v1_current_admin_0001', status: 'failed' },
        expect.any(AbortSignal),
      );
    });

    fireEvent.click(screen.getByRole('button', { name: /等待确认/ }));
    await waitFor(() => {
      expect(evidenceApiMocks.listTaskEvidenceTasks).toHaveBeenLastCalledWith(
        { account: 'usr_v1_current_admin_0001', status: 'waiting_user' },
        expect.any(AbortSignal),
      );
    });

    fireEvent.click(screen.getByRole('button', { name: /重\s*置/ }));
    await waitFor(() => {
      expect(evidenceApiMocks.listTaskEvidenceTasks).toHaveBeenLastCalledWith(
        {},
        expect.any(AbortSignal),
      );
    });
  });

  it('loads the selected Task events and renders only allowlisted evidence fields', async () => {
    generatedAdminMocks.listTaskEvents.mockResolvedValueOnce({
      items: [
        {
          event_id: 'event-1',
          task_id: 'task-1',
          event_type: 'workflow_step_completed',
          timestamp: '2026-07-23T01:02:03Z',
          evidence: {
            workflow_id: 'workflow-1',
            step_id: 'step-1',
            completed_step_ids: ['step-1'],
            step_output_keys: { 'step-1': ['document_id'] },
            raw_payload: 'must-not-render',
            credential: 'must-not-render-either',
          },
        },
        {
          event_id: 'event-2',
          task_id: 'task-1',
          event_type: 'workflow_completed',
          timestamp: '2026-07-23T01:02:04Z',
          evidence: {
            workflow_status: 'denied',
          },
        },
      ],
    });
    renderPage();
    await screen.findByText('OA 待办总览查询');

    const viewEvidenceButton = screen.getAllByRole('button', { name: '查看证据' })[0];
    if (!viewEvidenceButton) {
      throw new Error('Missing evidence button for task-1');
    }
    fireEvent.click(viewEvidenceButton);

    await waitFor(() => {
      expect(generatedAdminMocks.listTaskEvents).toHaveBeenCalledWith('task-1');
    });
    expect(await screen.findByText('步骤执行完成')).toBeInTheDocument();
    // 精确按各自白名单字段行分别验证（防止删掉任一字段仍通过）
    expect(within(getEvidenceRowByLabel('流程编号')).getByText('workflow-1')).toBeInTheDocument();
    expect(within(getEvidenceRowByLabel('步骤标识')).getByText('step-1')).toBeInTheDocument();
    expect(within(getEvidenceRowByLabel('已完成步骤')).getByText('step-1')).toBeInTheDocument();
    const outputKeysRow = getEvidenceRowByLabel('步骤输出字段键');
    expect(within(outputKeysRow).getByText('step-1')).toBeInTheDocument();
    expect(within(outputKeysRow).getByText('document_id')).toBeInTheDocument();
    // P2-01 & P2-09：非成功态 workflow_completed 不得标成成功完成，超过已返回数时提示截断
    expect(screen.getByText('流程被策略拒绝')).toBeInTheDocument();
    expect(screen.getByText('当前展示最早 2 条事件（该任务共 4 条）')).toBeInTheDocument();

    // 严格白名单校验：默认中文视图不渲染任何非白名单字段
    expect(screen.queryByText('raw_payload')).not.toBeInTheDocument();
    expect(screen.queryByText('must-not-render')).not.toBeInTheDocument();
    expect(screen.queryByText('credential')).not.toBeInTheDocument();
    expect(screen.queryByText('must-not-render-either')).not.toBeInTheDocument();

    // 打开「显示原始字段名」开关后展示白名单英文键，但非白名单字段仍严禁出现
    fireEvent.click(screen.getByRole('switch'));
    expect(await screen.findByText('workflow_step_completed')).toBeInTheDocument();
    expect(within(getEvidenceRowByLabel('流程编号')).getByText('workflow_id')).toBeInTheDocument();
    expect(within(getEvidenceRowByLabel('步骤标识')).getByText('step_id')).toBeInTheDocument();
    expect(screen.getByText('event-1')).toBeInTheDocument();
    expect(screen.queryByText('raw_payload')).not.toBeInTheDocument();
    expect(screen.queryByText('must-not-render')).not.toBeInTheDocument();
    expect(screen.queryByText('credential')).not.toBeInTheDocument();
    expect(screen.queryByText('must-not-render-either')).not.toBeInTheDocument();
  });

  it('shows the backend 403 code and message, clears stale evidence, and retries with exact filters', async () => {
    renderPage();
    expect(await screen.findByText('OA 待办总览查询')).toBeInTheDocument();

    // 打开抽屉后，在带筛选条件的再次查询中遇到 403，必须立即进入拒绝态并收起全部旧证据
    fireEvent.click(screen.getAllByRole('button', { name: '查看证据' })[0]!);
    expect(await screen.findByText('任务执行证据详情')).toBeInTheDocument();

    evidenceApiMocks.listTaskEvidenceTasks.mockRejectedValueOnce(
      new ApiError(403, 'role_not_allowed', 'Management role is required.'),
    );
    fireEvent.change(screen.getByLabelText('会话编号'), {
      target: { value: 'session-1' },
    });
    fireEvent.click(screen.getByRole('button', { name: /查\s*询/ }));

    expect(
      await screen.findByText('role_not_allowed: Management role is required.'),
    ).toBeInTheDocument();
    expect(screen.getByText('无权限查看任务执行证据')).toBeInTheDocument();
    expect(screen.getByText(/audit_reader/)).toBeInTheDocument();
    expect(screen.queryByText('OA 待办总览查询')).not.toBeInTheDocument();
    expect(screen.queryByText('匹配任务总数')).not.toBeInTheDocument();
    expect(screen.queryByText('租户下暂无任务执行记录')).not.toBeInTheDocument();
    expect(screen.queryByText('任务摘要')).not.toBeInTheDocument();

    // 点击错误提示条里的真实「重试」按钮，恢复查询并携带原精确筛选参数
    fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));

    expect(await screen.findByText('OA 待办总览查询')).toBeInTheDocument();
    expect(evidenceApiMocks.listTaskEvidenceTasks).toHaveBeenCalledTimes(3);
    expect(evidenceApiMocks.listTaskEvidenceTasks).toHaveBeenNthCalledWith(
      3,
      { session_id: 'session-1' },
      expect.any(AbortSignal),
    );
    expect(evidenceApiMocks.listTaskEvidenceAccounts).toHaveBeenCalledTimes(2);

    // 事件接口单独返回 403 时，整页进入统一拒绝态并清除旧列表与抽屉摘要，直到重试重新校验通过
    generatedAdminMocks.listTaskEvents.mockRejectedValueOnce(
      new ApiError(403, 'role_not_allowed', 'Audit reader role is required.'),
    );
    fireEvent.click(screen.getAllByRole('button', { name: '查看证据' })[0]!);

    expect(
      await screen.findByText('role_not_allowed: Audit reader role is required.'),
    ).toBeInTheDocument();
    expect(screen.getByText('无权限查看任务执行证据')).toBeInTheDocument();
    expect(screen.queryByText('OA 待办总览查询')).not.toBeInTheDocument();
    expect(screen.queryByText('任务摘要')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    expect(await screen.findByText('OA 待办总览查询')).toBeInTheDocument();
    expect(evidenceApiMocks.listTaskEvidenceTasks).toHaveBeenNthCalledWith(
      4,
      { session_id: 'session-1' },
      expect.any(AbortSignal),
    );
    expect(evidenceApiMocks.listTaskEvidenceAccounts).toHaveBeenCalledTimes(3);
  });

  it.each([
    { taskId: 'task-1', buttonIndex: 0, caseName: 'missing Task' },
    { taskId: 'task-2', buttonIndex: 1, caseName: 'Task without events' },
  ])('shows the shared empty state for $caseName', async ({ taskId, buttonIndex }) => {
    renderPage();
    await screen.findByText('OA 待办总览查询');

    const viewEvidenceButton = screen.getAllByRole('button', { name: '查看证据' })[buttonIndex];
    if (!viewEvidenceButton) {
      throw new Error(`Missing evidence button for ${taskId}`);
    }
    fireEvent.click(viewEvidenceButton);

    expect(await screen.findByText('任务不存在或暂无事件')).toBeInTheDocument();
    expect(generatedAdminMocks.listTaskEvents).toHaveBeenCalledWith(taskId);
  });

  it('shows a real Task event request error without the empty state even if accounts query fails with 503', async () => {
    evidenceApiMocks.listTaskEvidenceAccounts.mockRejectedValueOnce(
      new ApiError(503, 'task_browse_unavailable', 'Task accounts browse unavailable.'),
    );
    generatedAdminMocks.listTaskEvents.mockRejectedValueOnce(
      new ApiError(503, 'admin_registry_unavailable', 'Admin Registry provider is not configured.'),
    );
    renderPage();
    await screen.findByText('OA 待办总览查询');
    expect(await screen.findByText('近期活跃账号列表暂不可用')).toBeInTheDocument();

    const viewEvidenceButton = screen.getAllByRole('button', { name: '查看证据' })[0];
    if (!viewEvidenceButton) {
      throw new Error('Missing evidence button for task-1');
    }
    fireEvent.click(viewEvidenceButton);

    expect(
      await screen.findByText(
        'admin_registry_unavailable: Admin Registry provider is not configured.',
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText('任务不存在或暂无事件')).not.toBeInTheDocument();
  });

  it('distinguishes empty tenant state from filtered empty state with one-click reset', async () => {
    evidenceApiMocks.listTaskEvidenceTasks.mockResolvedValueOnce({ items: [], total: 0 });
    renderPage();

    expect(await screen.findByText('租户下暂无任务执行记录')).toBeInTheDocument();

    evidenceApiMocks.listTaskEvidenceTasks.mockResolvedValueOnce({ items: [], total: 0 });
    fireEvent.change(screen.getByLabelText('账号查询'), {
      target: { value: 'nonexistent-user' },
    });
    fireEvent.click(screen.getByRole('button', { name: /查\s*询/ }));

    expect(await screen.findByText('当前筛选条件下没有匹配的任务')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '清空筛选' }));

    expect(await screen.findByText('OA 待办总览查询')).toBeInTheDocument();
  });
});
