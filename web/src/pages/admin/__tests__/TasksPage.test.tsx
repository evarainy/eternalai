import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { App as AntApp, ConfigProvider } from 'antd';
import type {
  AdminTaskAccountOption,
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

vi.mock('../../../api/adminTaskEvidence', () => evidenceApiMocks);
vi.mock('../../../generated/admin/admin', () => generatedAdminMocks);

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

describe('TasksPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    evidenceApiMocks.listTaskEvidenceTasks.mockResolvedValue({
      items: sampleTasks,
      total: sampleTasks.length,
    });
    evidenceApiMocks.listTaskEvidenceAccounts.mockResolvedValue({
      items: sampleAccounts,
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

  it('supports one-click only-self toggle, KPI status filtering, and reset', async () => {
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

    fireEvent.click(screen.getByRole('button', { name: /异常 \/ 失败/ }));
    await waitFor(() => {
      expect(evidenceApiMocks.listTaskEvidenceTasks).toHaveBeenLastCalledWith(
        { account: 'usr_v1_current_admin_0001', status: 'failed' },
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
    expect(screen.getByText('流程编号')).toBeInTheDocument();
    expect(screen.getByText('workflow-1')).toBeInTheDocument();
    expect(screen.getByText('步骤输出字段键')).toBeInTheDocument();
    expect(screen.getByText('document_id')).toBeInTheDocument();
    expect(screen.getAllByText('step-1').length).toBeGreaterThanOrEqual(2);

    // 严格白名单校验：默认中文视图不渲染任何非白名单字段
    expect(screen.queryByText('raw_payload')).not.toBeInTheDocument();
    expect(screen.queryByText('must-not-render')).not.toBeInTheDocument();
    expect(screen.queryByText('credential')).not.toBeInTheDocument();
    expect(screen.queryByText('must-not-render-either')).not.toBeInTheDocument();

    // 打开「显示原始字段名」开关后展示白名单英文键，但非白名单字段仍严禁出现
    fireEvent.click(screen.getByRole('switch'));
    expect(await screen.findByText('workflow_step_completed')).toBeInTheDocument();
    expect(screen.getByText('workflow_id')).toBeInTheDocument();
    expect(screen.getByText('event-1')).toBeInTheDocument();
    expect(screen.queryByText('raw_payload')).not.toBeInTheDocument();
    expect(screen.queryByText('must-not-render')).not.toBeInTheDocument();
    expect(screen.queryByText('credential')).not.toBeInTheDocument();
    expect(screen.queryByText('must-not-render-either')).not.toBeInTheDocument();
  });

  it('shows the backend 403 code and message for the Task list without false empty state', async () => {
    evidenceApiMocks.listTaskEvidenceTasks.mockRejectedValueOnce(
      new ApiError(403, 'role_not_allowed', 'Management role is required.'),
    );
    renderPage();

    expect(
      await screen.findByText('role_not_allowed: Management role is required.'),
    ).toBeInTheDocument();
    expect(screen.queryByText('租户下暂无任务执行记录')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));

    expect(await screen.findByText('OA 待办总览查询')).toBeInTheDocument();
    expect(evidenceApiMocks.listTaskEvidenceTasks).toHaveBeenCalledTimes(2);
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

  it('shows a real Task event request error without the empty state', async () => {
    generatedAdminMocks.listTaskEvents.mockRejectedValueOnce(
      new ApiError(503, 'admin_registry_unavailable', 'Admin Registry provider is not configured.'),
    );
    renderPage();
    await screen.findByText('OA 待办总览查询');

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
