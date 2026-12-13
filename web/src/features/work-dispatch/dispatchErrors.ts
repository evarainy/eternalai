import { ApiError } from '../../api/mutator';

type Category = 'reject' | 'directory' | 'snapshot' | 'stop' | 'uncertain' | 'read';
export interface DispatchFailure { text: string; category: Category }
const shared: Record<string, DispatchFailure> = {
  '401:authentication_required': { text: '登录状态已失效；请重新登录，登录后不会自动发布。', category: 'reject' },
  '403:directory_membership_missing': { text: '未找到您的部门归属；请联系管理员核对目录。', category: 'reject' },
  '403:directory_membership_ambiguous': { text: '您有多个部门归属；请联系管理员核实。', category: 'reject' },
  '403:not_department_head': { text: '当前账号没有任务派发权限；请联系管理员核对。', category: 'reject' },
  '403:cross_department_dispatch_denied': { text: '所选对象不在可派发范围；请重新读取候选并核对。', category: 'reject' },
  '404:dispatch_target_not_found': { text: '部分对象已无法确认；请返回部门首页重载核对。', category: 'reject' },
  '403:dispatch_department_head_missing': { text: '所选部门无负责人且成员不足 2 人，本批未创建，请核对目录。', category: 'reject' },
  '403:dispatch_department_head_ambiguous': { text: '所选部门存在多归属负责人，本批未创建，请核对目录。', category: 'reject' },
  '409:dispatch_department_head_missing': { text: '所选部门无负责人且成员不足 2 人，本批未创建，请核对目录。', category: 'reject' },
  '409:dispatch_department_head_ambiguous': { text: '所选部门存在多归属负责人，本批未创建，请核对目录。', category: 'reject' },
  '503:organization_directory_missing': { text: '目录尚未完成首次同步；暂不能选人或发布，请联系维护人员。', category: 'directory' },
  '503:organization_directory_stale': { text: '目录已过期；请等待同步恢复后重载并核对。', category: 'directory' },
  '503:organization_directory_unavailable': { text: '部门和人员目录暂时不可用；请主动重试读取目录。', category: 'directory' },
  '503:work_object_unavailable': { text: '工作事项服务尚未配置；请保留正文并联系维护人员。', category: 'uncertain' },
};
const getErrors: Record<string, DispatchFailure> = {
  ...shared,
  '403:directory_scope_denied': { text: '当前身份暂不能使用人员目录；请联系管理员。', category: 'read' },
  '409:organization_directory_snapshot_changed': { text: '目录已更新，请重新确认所有交办对象。', category: 'snapshot' },
  '422:dispatch_options_request_invalid': { text: '目录查询信息有误；请重载首页或联系维护人员。', category: 'read' },
};
const postErrors: Record<string, DispatchFailure> = {
  ...shared,
  '403:csrf_validation_failed': { text: '页面校验未通过；请刷新后到工作事项核对。', category: 'stop' },
  '403:dispatch_target_membership_ambiguous': { text: '所选人员有多个归属，本次整批未获准；请核实后人工调整。', category: 'reject' },
  '409:idempotency_key_reused': { text: '提交标识与内容不一致；请停止提交，核对原结果并联系维护人员。', category: 'stop' },
  '422:idempotency_key_invalid': { text: '提交标识有误；请保留内容并联系维护人员。', category: 'stop' },
  '422:dispatch_request_invalid': { text: '交办信息有误；请核对标题、对象、时间与提醒。', category: 'reject' },
  '503:work_object_audit_unavailable': { text: '提交记录暂无法确认；请在本页面主动重试原请求。', category: 'uncertain' },
  '503:work_object_dispatch_failed': { text: '结果待确认；请在本页面主动重试原请求。', category: 'uncertain' },
};

export function dispatchFailure(method: 'GET' | 'POST', error: unknown): DispatchFailure {
  const match = error instanceof ApiError ? (method === 'GET' ? getErrors : postErrors)[`${error.status}:${error.code}`] : undefined;
  if (match) return match;
  if (error instanceof ApiError && (error.status === 403 || error.status === 404)) {
    return { text: '当前身份不能访问该对象或执行此操作，已清除原引用，请重新读取核对。', category: 'reject' };
  }
  if (error instanceof ApiError && error.status === 422) {
    return { text: '请求信息有误，请核对输入后重新提交。', category: 'reject' };
  }
  return method === 'GET'
    ? { text: '目录读取失败；请重载目录或联系维护人员。', category: 'read' }
    : { text: '结果待确认；请主动重试原请求，或到工作事项核对。', category: 'uncertain' };
}

export function accessLost(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 401 || error.status === 403 || error.status === 404);
}

/** Only bounded request metadata. Never pass server messages or business values. */
export function logDispatchFailure(operation: string, error: unknown): void {
  console.warn('[work-dispatch]', { stage: 'request_failed', operation,
    status: error instanceof ApiError ? error.status : undefined,
    code: error instanceof ApiError ? error.code : 'transport_or_contract_error' });
}

export function seriesFailure(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return '登录状态已失效，请重新登录。';
    if (error.status === 403 || error.status === 404) return '周期规则或关联事项当前不可访问，已清除原展示。';
    if (error.status === 412) return '规则已更新，请重新读取后修改；尚未覆盖最新内容。';
    if (error.code === 'idempotency_key_reused') return '请求标识与内容不一致，请核对原操作结果。';
    if (error.status === 422) return '请核对规则时区、星期、日期、截止表达及派发模板。';
    if (error.code.startsWith('organization_directory') || error.code.startsWith('dispatch_')) return dispatchFailure('POST', error).text;
  }
  return '请求未确认成功，请主动重试原请求或重新读取核对。';
}

const PARSE_AUTH_LOSS_CODES = new Set([
  'directory_scope_denied',
  'directory_membership_missing',
  'directory_membership_ambiguous',
]);

export function parseAccessLost(error: unknown): boolean {
  return error instanceof ApiError
    && (error.status === 401 || (error.status === 403 && PARSE_AUTH_LOSS_CODES.has(error.code)));
}

const parseErrors: Record<string, string> = {
  '403:directory_scope_denied': getErrors['403:directory_scope_denied']!.text,
  '403:directory_membership_missing': shared['403:directory_membership_missing']!.text,
  '403:directory_membership_ambiguous': shared['403:directory_membership_ambiguous']!.text,
  '403:not_department_head': shared['403:not_department_head']!.text,
  '403:csrf_validation_failed': postErrors['403:csrf_validation_failed']!.text,
  '503:organization_directory_missing': shared['503:organization_directory_missing']!.text,
  '503:organization_directory_stale': shared['503:organization_directory_stale']!.text,
  '503:organization_directory_unavailable': shared['503:organization_directory_unavailable']!.text,
  '503:work_object_unavailable': shared['503:work_object_unavailable']!.text,
  '503:dispatch_parse_timeout': 'AI 解析超时，本次未修改表单内容，请重试或手工填写。',
  '503:dispatch_parse_unavailable': '智能解析服务暂不可用，请稍后重试或手工填写。',
  '502:dispatch_parse_invalid': '未能从模型获得有效解析结果，请调整原文重试或手工填写。',
};

export function parseFailure(error: unknown): string {
  if (error instanceof ApiError) {
    const exact = parseErrors[`${error.status}:${error.code}`];
    if (exact) return exact;
    if (error.status === 401) return shared['401:authentication_required']!.text;
    if (error.status === 403 || error.status === 404) {
      return '当前身份暂不能使用智能解析，请核对权限后重试或手工填写。';
    }
    if (error.status === 422) {
      return '通知原文不能为空且需在 10000 字以内，请检查后重试。';
    }
  }
  return '智能解析未能完成，本次未覆盖已有表单，请重试或手工填写。';
}
