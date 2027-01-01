import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { attachmentDownloadUrl } from '../../api/chatUpload';
import {
  DELIVERY_STATE_LABELS,
  deliveryFileDownloadUrl,
  deliveryResultReason,
  prepareDeliveryHref,
  type DeliveryState,
} from '../../api/delivery';
import { createDeskU8Session } from '../../api/desk';
import { imDownloadUrl, imFileUrl } from '../../api/imLinks';
import { systemEntryErrorMessage, type U8CaptchaAnswer } from '../../api/systemEntry';
import { isSafeBrowserId } from '../../contracts/browserRunProjection';
import { parseDeskMemoEntry, ZHYW_METRIC_LABELS, type DeskMemoEntry } from '../../contracts/deskContext';
import {
  getDirectlyVisibleNormalBranches,
  isTemporaryMultiSource,
  type FieldObservationView,
  type MultiSourceResultView,
  type SourceActionView,
  type SourceBranchCoverage4DView,
  type SourceBranchDisplayMetaView,
  type SourceBranchStatus,
  type SourceBranchView,
  type SourceCoverageView,
} from '../../contracts/multiSourceResult';
import { isRecord, MCP_CONNECTIONS_ANCHOR, oaLinkNavigation } from '../../contracts/runtimeProjection';
import { parseShanghaiTimestampMs } from '../../shared/lib/shanghaiTime';
import { Icon } from '../../shared/ui/Icon';
import { deskU8BudgetQueryKey } from '../../shared/systems/passwordAccounts';
import { U8EntryCaptcha } from '../../shared/systems/U8Captcha';
import { useAuthStore } from '../../stores/authStore';
import { MenjinAccessSummaryTable } from './MenjinAccessSummaryTable';
import styles from './MultiSourceResultCard.module.css';

const SOURCE_LABELS: Record<string, string> = {
  oa: 'OA',
  zhyw: '综合业务',
  menjin: '智能门禁',
  zhzx: '指挥中心',
  erp: 'ERP 生产经营',
  tijian: '职工体检',
  u8: 'U8 财务',
  desk: '案头',
  work: '工作事项',
  emobile: 'E-Mobile',
  zulip: 'Zulip 消息',
  business_platform: '业务 MCP',
  mcp_status: '业务 MCP',
  directory: '组织目录',
  identity: '本人资料',
  delivery: 'IM 送核',
  browser_runs: '浏览器任务',
  files: '文件与任务',
  history: '历史与偏好',
  knowledge: '知识与资料',
  platform: '平台入口',
  unknown: '来源待明确',
};

const COMPLETION_LABELS: Record<MultiSourceResultView['completion'], string> = {
  complete: '全部来源已返回',
  partial: '部分来源已返回',
  none: '暂无可用来源结果',
};

const BRANCH_STATUS_LABELS: Record<SourceBranchStatus, string> = {
  completed: '已返回',
  stale: '历史快照 · 待验证',
  blocked: '需处理',
  failed: '读取失败',
  timeout: '查询超时',
  cancelled: '已取消',
  not_run: '未执行',
};

const ERROR_CODE_LABELS: Record<string, string> = {
  u8_captcha_required: '财务会话需要验证码验证后才能读取最新数据',
  identity_unbound: '当前账号尚未绑定该业务来源',
  identity_expired: '当前来源会话已失效，请重新验证或绑定',
  identity_revoked: '当前来源绑定已撤销，请前往核对',
  needs_binding_scope: '存在多个可用范围或门岗，请补充明确范围',
  source_session_required: '需先验证本人 OA 登录会话',
  source_account_mismatch: '来源账号或账套与当前绑定不一致',
  upstream_permission_denied: '源系统拒绝当前范围的查询请求',
  source_not_configured: '当前环境尚未配置该数据源',
  adapter_timeout: '源系统响应超时，请稍后重试',
  adapter_error: '源系统暂未能返回数据',
  adapter_payload_invalid: '源系统返回格式不符合当前合同',
  emobile_connection_required: '旧版消息需在原入口连接或验证后继续',
  emobile_target_not_visible: '该会话目标在当前连接下不可见',
  im_mapping_required: '尚未完成即时通讯账号映射',
  im_unavailable: '即时通讯服务暂不可用',
  mcp_service_unavailable: '当前环境没有已启用的业务 MCP 服务',
  mcp_operation_unavailable: '当前授权下无法读取该业务操作记录',
  work_object_not_found: '未找到本人可见的该工作事项',
  im_delivery_not_found: '未找到本人可见的该送核记录',
  im_delivery_role_denied: '当前送核记录无对应角色操作权限',
  desk_memo_not_found: '未找到本人的该备忘录',
  directory_scope_denied: '当前账号无该组织目录范围权限',
  organization_directory_unavailable: '组织目录服务暂不可用',
  tijian_not_found: '未找到指定的体检活动',
  tijian_rate_limited: '体检系统接口触发限流，请稍后重试',
};

const SCOPE_KIND_LABELS: Record<string, string> = {
  self: '本人范围',
  delegated_scope: '本人授权范围',
  current_account_set: '当前账套',
  approved_pilot: '试点可见范围',
  visible_conversation: '可见会话范围',
  self_recent: '本人近期范围',
  visible_notifications: '可见应用通知',
  visible_contacts: '可见联系人与群',
  current_business_grant: '当前业务授权范围',
};

const PERIOD_LABELS: Record<string, string> = {
  today: '今日',
  '7d': '近 7 天',
  month: '本月',
};

const ITEM_FIELD_LABELS: Record<string, string> = {
  title: '标题',
  name: '名称',
  xm: '姓名',
  bh: '编号',
  jq_name: '监区',
  zf_zt1_label: '状态',
  zf_zt2_label: '细类状态',
  release_date: '预计释放',
  drafter: '拟稿人',
  drafted_at: '拟稿时间',
  proc_inst_name: '流程名称',
  proc_def_name: '流程类型',
  start_dept_name: '发起部门',
  create_time: '创建时间',
  status: '状态',
  received_at: '接收时间',
  created_at: '创建时间',
  updated_at: '更新时间',
  occurred_at: '时间',
  source_name: '来源',
  business_state: '业务状态',
  type_label: '人员类别',
  org_name: '单位',
  in_time: '进门时间',
  in_gate: '进门岗',
  out_time: '出门时间',
  out_gate: '出门岗',
  staying: '在监状态',
  duration_minutes: '停留时长',
  person_num: '人数',
  content: '内容',
  tag: '标签',
  done: '已完成',
  bound: '已绑定',
  entry_configured: '入口已配置',
  card_session_status: '会话状态',
  due_at: '截止时间',
  next_due_at: '下次到期',
  enabled: '启用状态',
  completed: '已完成数',
  assigned: '交办人数',
  unread: '未读数',
  summary: '摘要',
  department: '部门',
  function_subject: '功能科目',
  budget_amount: '预算',
  exec_amount: '已执行',
  remaining_amount: '结余',
  exec_rate: '执行率',
  is_primary: '核心门岗',
  app_type_name: '门岗分类',
  text: '内容',
  sender_full_name: '发送人',
  senderName: '发送人',
  subject: '话题',
  service_name: '服务名称',
  state: '状态',
  recovery_action: '恢复操作',
  expires_at: '有效期至',
  filename: '文件名',
  size_bytes: '文件大小',
  size: '大小',
  category: '分类',
  version: '版本',
  job_id: '任务编号',
  row_count: '行数',
  verified: '已核验',
  reading_status: '读取状态',
  source_observed_at: '观测时间',
  viewer_role: '当前角色',
  confirmed_at: '确认时间',
  accepted_at: '受理时间',
  result_code: '结果码',
  unit_name: '单位',
  department_name: '科室',
  org_status: '组织状态',
  display_name: '显示名称',
  snapshot_version: '目录版本',
  operation: '办理动作',
  action: '动作',
  isGroup: '群聊',
  isNotification: '应用通知',
  personId: '人员编号',
  number: '编号',
  batchNo: '批次号',
  quantity: '数量',
  physicalHandover: '实物交接',
  available_commands: '可用动作',
  capabilities: '可用能力',
  timezone: '时区',
  date: '日期',
  date_from: '开始日期',
  date_to: '结束日期',
  is_today: '是否今日',
  registered_total: '在册人数',
  in_custody_total: '实际在押人数',
  prev_registered_total: '前日在册',
  prev_in_custody_total: '前日在押',
  commander: '指挥长',
  duty_leader: '值班长',
  duty_police: '值班警力',
  reserve_police: '备勤警力',
  police_count: '警力数',
  roster_leaders: '值班领导',
  roster_officers: '值班干警',
  unit_leader_names: '各单位主班领导',
  data_level: '统计层级',
  prison: '所属单位',
  unit: '单位',
  row_level: '数据层级',
  registered: '在册',
  actual_custody: '实际在押',
  in_custody: '实际在押',
  在册: '在册',
  实际在押: '实际在押',
  unit_count: '单位数',
  period: '时段',
  year: '年份',
  month: '月份',
  approval_status: '审批状态',
  is_closed: '是否闭环',
  responsible_unit: '责任单位',
  leaders: '值班领导',
  officers: '值班干警',
  problem: '问题描述',
  measure: '整改措施',
  deadline: '整改期限',
  report_type: '报表类型',
  message: '说明',
  dept: '分公司',
  default_dept: '默认分公司',
  available_depts: '可选分公司',
  project: '项目',
  effective_month: '统计月份',
  effective_month_label: '统计月份',
  latest_work_date: '最近出工日',
  work_date: '日期',
  date_label: '日期',
  planned_weight: '计划工日权重',
  is_planned_workday: '计划工作日',
  in_count: '入库笔数',
  avg_headcount: '平均人数',
  line_name: '产线',
  mtd_output: '月累计产值',
  actual_output: '当日产值',
  est_month_output: '预估月产值',
  est_month_per_capita: '本月预估人均',
  prev_month_per_capita: '上月人均',
  est_month_mom_rate: '预估人均环比',
  week_daily_per_capita: '本周日人均',
  prev_week_daily_per_capita: '上周日人均',
  week_daily_wow_rate: '周日人均环比',
  change_rate: '环比变化',
  latest_day_output: '最近出工日产值',
  latest_day_per_capita: '最近出工日人均',
  latest_day_headcount: '最近出工人数',
  month_per_capita: '月累计人均',
  month_to_latest_output: '截至最近出工月产值（全有效）',
  realtime_month_output: '实时月产值',
  prev_month_output: '上月全月（已过账）',
  month_min_task_total: '月确保任务',
  month_strive_task_total: '月争取任务',
  month_progress_rate: '月任务进度',
  week_task: '本周任务',
  weekly_actual: '本周完成',
  realtime_week_output: '实时周产值',
  prev_week_output: '上周产值',
  weekly_progress_rate: '周任务进度',
  target_ensure: '确保目标',
  target_strive: '争取目标',
  target_stretch: '超争目标',
  daily_min_target: '日确保目标',
  daily_strive_target: '日争取目标',
  daily_stretch_target: '日超争目标',
  strive_rate: '争取率',
  achieved_tier: '达标档次',
  owner_name: '责任人',
  owners: '责任人',
  customer_short: '客户',
  product_short: '产品',
  output_amount: '产值',
  line_total_amount: '产线总产值',
  share_ratio: '产值占比',
  stage_goal: '阶段目标',
  problem_desc: '存在问题',
  improvement_plan: '改进对策',
  active_customer_initials: '近7天活跃客户',
  working: '开工',
  hospitalized: '住院',
  outside: '外出',
  on_duty: '值班',
  auxiliary: '辅岗',
  new_staff: '新员工',
  snapshot_date: '快照日期',
  role: '职务',
  source_date: '排班日期',
  labor_deputy: '分管劳务',
  daily_notice: '生产提示',
  current_date: '统计日期',
  dashboard_title: '大屏标题',
  month_planned_workdays: '月计划出工天数',
  month_worked_days: '月实际出工天数',
  week_worked_days: '本周出工天数',
  prev_week_worked_days: '上周出工天数',
  diff_amount: '差额产值',
  registrations: '已报名',
  quota: '总名额',
  remaining: '剩余名额',
  today: '今日新增',
  rate_pct: '报名率',
  institution_name: '体检机构',
  id_card_masked: '身份证（脱敏）',
  phone: '手机号',
  phone_masked: '手机号',
  gender: '性别',
  age: '年龄',
  phase_label: '阶段',
  status_label: '状态',
  start_at: '开始时间',
  end_at: '结束时间',
  address: '地址',
  note: '备注',
  institution_count: '机构数',
  quota_total: '总名额',
  registration_count: '已报名',
  remaining_total: '剩余名额',
};

const ERP_STATUS_LABELS: Record<string, string> = {
  met_stretch: '超争达标',
  met_strive: '争取达标',
  met_ensure: '确保达标',
  below_ensure: '未达确保',
  zero_output: '零入库工作日',
  in_progress: '今日进行中',
  undetermined: '待判定',
  rest_day: '休息日',
};

const ERP_TIER_LABELS: Record<string, string> = {
  stretch: '超争',
  strive: '争取',
  ensure: '确保',
};

const SAFE_RESOURCE_ID_PATTERN = /^[A-Za-z0-9_-]{1,96}$/;
const SAFE_SESSION_ID_PATTERN = /^[A-Za-z0-9._-]{1,192}$/;
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const EMOBILE_ATTACHMENT_RESOURCE = /^[0-9a-f]{64}\/(?:thumbnail|original|download)$/;
const BROWSER_ARTIFACT_KINDS: Record<string, string> = {
  result: '结果',
  report: '报告',
  download: '资料',
  draft: '草稿',
};
const BROWSER_RUN_STATUS_LABELS: Record<string, string> = {
  running: '执行中',
  waiting_user: '等待人工处理',
  completed: '已完成',
  failed: '未完成',
  cancelled: '已取消',
};
const BROWSER_ALLOWED_MEDIA_TYPES = new Set<string>([
  'application/json',
  'application/pdf',
  'text/plain',
  'text/csv',
  'image/png',
]);
const JOB_KIND_LABELS: Record<string, string> = {
  'report.oa_pending_workflows_xlsx': 'OA 待办报表',
  'report.user_skill_xlsx': '功能导出报表',
  'report.chat_dataset_xlsx': '查询结果导出表',
  'sheet.fill_blank_xlsx': '表格填写结果',
};
const JOB_STATUS_LABELS: Record<string, string> = {
  accepted: '排队中',
  running: '生成中',
  cancel_requested: '正在取消',
  succeeded: '已完成',
  failed: '未完成',
  cancelled: '已取消',
};
const SHANGHAI_TS_FORMATTER = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});

function resolveOpenSourceTarget(
  action: SourceActionView,
  branch: SourceBranchView,
): {
  kind: 'route';
  to: string;
  state?: { deskMemoEntry: DeskMemoEntry } | { deliveryViewerRole: 'initiator' | 'recipient' };
} | { kind: 'download'; href: string } | null {
  const dest = action.destination ?? null;
  const resourceId = action.resourceId ?? null;
  if (dest === null) return null;
  if (dest === 'work_object') {
    return {
      kind: 'route',
      to:
        resourceId !== null && SAFE_RESOURCE_ID_PATTERN.test(resourceId)
          ? `/work-objects?work_object_id=${encodeURIComponent(resourceId)}`
          : '/work-objects',
    };
  }
  if (dest === 'work_dispatch') return { kind: 'route', to: '/work-dispatch' };
  if (dest === 'manage_work_series') return { kind: 'route', to: '/work-object-series' };
  if (dest === 'manage_memory') return { kind: 'route', to: '/settings/memories' };
  if (dest === 'mcp_connections') {
    return { kind: 'route', to: `/settings/bindings#${MCP_CONNECTIONS_ANCHOR}` };
  }
  if (dest === 'mcp_operation') {
    return {
      kind: 'route',
      to:
        resourceId !== null && SAFE_RESOURCE_ID_PATTERN.test(resourceId)
          ? `/settings/bindings?operation=${encodeURIComponent(resourceId)}`
          : '/settings/bindings',
    };
  }
  if (dest === 'im_deliveries') {
    const operation = branch.data?.operation;
    if (operation === 'confirm_delivery' || operation === 'verify_delivery') {
      const deliveryViewerRole = operation === 'confirm_delivery' ? 'initiator' : 'recipient';
      if (resourceId === null || !UUID_PATTERN.test(resourceId) || branch.data?.viewer_role !== deliveryViewerRole) {
        return null;
      }
      return {
        kind: 'route', to: `/messages?delivery=${encodeURIComponent(resourceId.toLowerCase())}`,
        state: { deliveryViewerRole },
      };
    }
    if (operation === 'prepare_delivery') {
      if (resourceId !== null) {
        return UUID_PATTERN.test(resourceId)
          ? { kind: 'route', to: prepareDeliveryHref(resourceId) }
          : null;
      }
      return { kind: 'route', to: prepareDeliveryHref() };
    }
    if (branch.capabilityId === 'platform.action_entry') return null;
    if (resourceId === null) return { kind: 'route', to: '/messages?delivery=' };
    if (!UUID_PATTERN.test(resourceId)) return null;
    const normalizedDeliveryId = resourceId.toLowerCase();
    const matchedItems = Array.isArray(branch.data?.items)
      ? branch.data.items.filter(
          (item): item is Record<string, unknown> =>
            isRecord(item) &&
            typeof item.delivery_id === 'string' &&
            item.delivery_id.toLowerCase() === normalizedDeliveryId,
        )
      : [];
    const matchedRole = matchedItems.length === 1 ? matchedItems[0]?.viewer_role : null;
    const deliveryViewerRole = matchedRole === 'initiator' || matchedRole === 'recipient'
      ? matchedRole
      : undefined;
    return {
      kind: 'route',
      to: `/messages?delivery=${encodeURIComponent(normalizedDeliveryId)}`,
      ...(deliveryViewerRole === undefined ? {} : { state: { deliveryViewerRole } }),
    };
  }
  if (dest === 'desk_memos') {
    const deskMemoEntry = parseDeskMemoEntry(branch.data?.operation, resourceId);
    return deskMemoEntry === null ? null : { kind: 'route', to: '/chat', state: { deskMemoEntry } };
  }
  if (dest === 'manage_assistant') {
    if (resourceId !== null) {
      return UUID_PATTERN.test(resourceId)
        ? { kind: 'route', to: `/messages?assistant=${encodeURIComponent(resourceId.toLowerCase())}` }
        : null;
    }
    return { kind: 'route', to: '/messages?assistant=1' };
  }
  if (dest === 'publish_artifact') {
    // No native generic artifact publication endpoint exists; fail closed rather than opening generic /messages.
    return null;
  }
  if (dest === 'send_message') {
    return { kind: 'route', to: '/messages' };
  }
  if (dest === 'manage_skill') {
    return { kind: 'route', to: '/apps#my-skills' };
  }
  if (dest === 'browser_run') {
    // Browser run artifacts expose validated native download links in-card; never claim generic /chat opens a run.
    return null;
  }
  if (
    dest === 'manage_history' ||
    dest === 'manage_preferences'
  ) {
    return { kind: 'route', to: '/chat' };
  }
  if (dest === 'file_download') {
    if (resourceId === null || !UUID_PATTERN.test(resourceId)) return null;
    return { kind: 'download', href: attachmentDownloadUrl(resourceId) };
  }
  if (dest === 'zulip_attachment') {
    if (resourceId === null) return null;
    const safeFile = imFileUrl(resourceId);
    if (safeFile === null) return null;
    return { kind: 'download', href: imDownloadUrl(safeFile) };
  }
  if (dest === 'emobile_attachment') {
    if (resourceId === null || !EMOBILE_ATTACHMENT_RESOURCE.test(resourceId)) return null;
    return { kind: 'download', href: `/api/v1/im-client/emobile/attachment/${resourceId}` };
  }
  return null;
}

function fmtNumber(value: number, digits?: number): string {
  if (!Number.isFinite(value)) return '–';
  return value.toLocaleString(
    'zh-CN',
    digits === undefined
      ? { maximumFractionDigits: 2 }
      : { minimumFractionDigits: digits, maximumFractionDigits: digits },
  );
}

const DATE_ONLY_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

function fmtTimestamp(raw: string | null): string | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (DATE_ONLY_PATTERN.test(trimmed)) return trimmed;
  const ms = parseShanghaiTimestampMs(trimmed);
  if (Number.isFinite(ms)) {
    return SHANGHAI_TS_FORMATTER.format(ms).replace(/\//g, '-');
  }
  return trimmed;
}

function formatScopeParts(scope: Record<string, unknown>): string[] {
  const parts: string[] = [];
  if (typeof scope.label === 'string' && scope.label.trim()) {
    parts.push(scope.label.trim());
  } else if (typeof scope.gate_name === 'string' && scope.gate_name.trim()) {
    parts.push(`门岗：${scope.gate_name.trim()}`);
  } else if (typeof scope.kind === 'string' && SCOPE_KIND_LABELS[scope.kind]) {
    parts.push(SCOPE_KIND_LABELS[scope.kind]!);
  }
  if (typeof scope.period === 'string' && PERIOD_LABELS[scope.period]) {
    parts.push(`周期：${PERIOD_LABELS[scope.period]}`);
  }
  if (typeof scope.range === 'string' && PERIOD_LABELS[scope.range]) {
    parts.push(`范围：${PERIOD_LABELS[scope.range]}`);
  }
  if (typeof scope.business_date === 'string' && scope.business_date.trim()) {
    parts.push(`业务日期：${scope.business_date.trim()}`);
  }
  if (typeof scope.window_days === 'number') {
    parts.push(`近 ${scope.window_days} 天`);
  }
  if (typeof scope.unit === 'string' && scope.unit.trim()) {
    parts.push(`单位：${scope.unit.trim()}`);
  } else if (typeof scope.person_flow_unit === 'string' && scope.person_flow_unit.trim()) {
    parts.push(`人员单位：${scope.person_flow_unit.trim()}`);
  }
  if (typeof scope.dept === 'string' && scope.dept.trim()) {
    parts.push(`分公司：${scope.dept.trim()}`);
  }
  if (typeof scope.line_name === 'string' && scope.line_name.trim()) {
    parts.push(`产线：${scope.line_name.trim()}`);
  }
  if (typeof scope.effective_month === 'string' && scope.effective_month.trim()) {
    parts.push(`月份：${scope.effective_month.trim()}`);
  }
  if (typeof scope.date === 'string' && scope.date.trim()) {
    parts.push(`日期：${scope.date.trim()}`);
  }
  return parts;
}

function formatScalar(key: string, value: unknown): string {
  if (value === null || value === undefined) return '未知';
  if (typeof value === 'boolean') {
    if (key === 'staying') return value ? '在监未出' : '已出';
    if (key === 'done') return value ? '已完成' : '未完成';
    if (key === 'bound') return value ? '已绑定' : '未绑定';
    if (key === 'enabled') return value ? '已启用' : '已停用';
    if (key === 'is_primary') return value ? '核心门岗' : '其他门岗';
    return value ? '是' : '否';
  }
  if (typeof value === 'number') {
    if (
      key === 'exec_rate' ||
      key === 'remaining_rate' ||
      key === 'monthly_rate' ||
      key === 'cumulative_rate'
    ) {
      return `${fmtNumber(value, 1)}%`;
    }
    if (
      key === 'est_month_mom_rate' ||
      key === 'week_daily_wow_rate' ||
      key === 'change_rate'
    ) {
      const pct = Math.round(value * 1000) / 10;
      const sign = pct > 0 ? '+' : '';
      return `${sign}${fmtNumber(pct, 1)}%`;
    }
    if (
      key === 'weekly_progress_rate' ||
      key === 'month_progress_rate' ||
      key === 'strive_rate' ||
      key === 'share_ratio'
    ) {
      return `${fmtNumber(value * 100, 1)}%`;
    }
    if (key === 'duration_minutes') {
      const mins = Math.round(value);
      return mins >= 60 ? `${Math.floor(mins / 60)}小时${mins % 60}分` : `${mins}分钟`;
    }
    return fmtNumber(value);
  }
  if (typeof value === 'string') {
    if (key === 'achieved_tier' && ERP_TIER_LABELS[value]) {
      return ERP_TIER_LABELS[value]!;
    }
    if (key === 'status' && ERP_STATUS_LABELS[value]) {
      return ERP_STATUS_LABELS[value]!;
    }
    if (key.endsWith('_at') || key.endsWith('_time')) {
      return fmtTimestamp(value) ?? value;
    }
    return value;
  }
  return '';
}

function renderCoverage(coverage: SourceCoverageView): ReactNode {
  const parts: string[] = [];
  if (coverage.page !== null) {
    parts.push(
      coverage.pageSize !== null
        ? `第 ${coverage.page} 页（每页 ${coverage.pageSize} 条）`
        : `第 ${coverage.page} 页`,
    );
  }
  if (coverage.returnedCount !== null) {
    parts.push(`本次返回 ${fmtNumber(coverage.returnedCount)} 条`);
  }
  if (coverage.total !== null) {
    parts.push(`来源共 ${fmtNumber(coverage.total)} 条`);
  } else {
    parts.push('来源总数未知');
  }
  if (
    coverage.rawCount !== null &&
    coverage.distinctCount !== null &&
    coverage.rawCount !== coverage.distinctCount
  ) {
    parts.push(`原始 ${fmtNumber(coverage.rawCount)} 条，去重后 ${fmtNumber(coverage.distinctCount)} 条`);
  }
  if (coverage.truncated) {
    parts.push('已按展示上限截断（非全量）');
  }
  if (coverage.hasMore === true) {
    parts.push(
      coverage.hasMoreBasis === 'nonempty_source_page'
        ? '本页非空，可能还有下一页'
        : '还有更多记录',
    );
  } else if (coverage.hasMore === false) {
    parts.push('已到末页');
  }
  return <div className={styles.coverage}>{parts.join(' · ')}</div>;
}

const ROW_LEVEL_LABELS: Record<string, string> = {
  prison: '监狱级',
  district: '监区级',
};

function scopeGranularityLabel(scope: Record<string, unknown> | undefined): '单日' | '范围' | null {
  if (scope === undefined) return null;
  const dateFrom =
    typeof scope.date_from === 'string' && scope.date_from.trim() ? scope.date_from.trim() : null;
  const dateTo =
    typeof scope.date_to === 'string' && scope.date_to.trim() ? scope.date_to.trim() : null;
  if (dateFrom !== null && dateTo !== null) {
    return dateFrom === dateTo ? '单日' : '范围';
  }
  if (typeof scope.date === 'string' && scope.date.trim()) {
    return '单日';
  }
  return null;
}

function formatConfirmedScopeParts(scope: Record<string, unknown>): string[] {
  const parts: string[] = [];
  const dateFrom =
    typeof scope.date_from === 'string' && scope.date_from.trim() ? scope.date_from.trim() : null;
  const dateTo =
    typeof scope.date_to === 'string' && scope.date_to.trim() ? scope.date_to.trim() : null;
  if (dateFrom !== null && dateTo !== null) {
    parts.push(dateFrom === dateTo ? `日期：${dateFrom}（单日）` : `日期范围：${dateFrom} ~ ${dateTo}`);
  }
  for (const [key, value] of Object.entries(scope)) {
    if ((key === 'date_from' || key === 'date_to') && dateFrom !== null && dateTo !== null) {
      continue;
    }
    if (value === null || value === undefined || value === '') continue;
    const label = ITEM_FIELD_LABELS[key] ?? key;
    if (typeof value === 'string') {
      const displayValue = key === 'row_level' ? (ROW_LEVEL_LABELS[value] ?? value) : value;
      parts.push(`${label}：${displayValue}`);
    } else if (typeof value === 'number' || typeof value === 'boolean') {
      parts.push(`${label}：${formatScalar(key, value)}`);
    } else if (Array.isArray(value) && value.every((item) => typeof item === 'string')) {
      if (value.length > 0) parts.push(`${label}：${value.join('、')}`);
    }
  }
  return parts;
}

function describeCoverage4D(
  coverage4d: SourceBranchCoverage4DView,
  displayMeta: SourceBranchDisplayMetaView,
): Array<{ key: string; label: string; tone: 'ok' | 'warn' | 'mute' }> {
  const summaryKind = scopeGranularityLabel(displayMeta.summaryConfirmedScope);
  const sourceKind = scopeGranularityLabel(displayMeta.sourceConfirmedScope);

  const summaryBadge: { label: string; tone: 'ok' | 'warn' | 'mute' } =
    coverage4d.summaryCoverage === 'complete'
      ? {
          label:
            summaryKind === '范围'
              ? '汇总覆盖：独立范围汇总完整'
              : summaryKind === '单日'
                ? '汇总覆盖：独立单日汇总完整'
                : '汇总覆盖：完整',
          tone: 'ok',
        }
      : coverage4d.summaryCoverage === 'partial'
        ? { label: '汇总覆盖：部分汇总', tone: 'warn' }
        : { label: '汇总覆盖：未知', tone: 'mute' };

  const rawRowBadge: { label: string; tone: 'ok' | 'warn' | 'mute' } =
    coverage4d.rawRowCoverage === 'complete'
      ? {
          label:
            sourceKind === '范围'
              ? '原始行覆盖：范围明细完整'
              : sourceKind === '单日'
                ? '原始行覆盖：单日明细完整'
                : '原始行覆盖：完整',
          tone: 'ok',
        }
      : coverage4d.rawRowCoverage === 'partial_paginated'
        ? { label: '原始行覆盖：分页未全', tone: 'warn' }
        : coverage4d.rawRowCoverage === 'partial_fuzzy'
          ? { label: '原始行覆盖：模糊匹配未全', tone: 'warn' }
          : { label: '原始行覆盖：未知', tone: 'mute' };

  const fieldBadge: { label: string; tone: 'ok' | 'warn' | 'mute' } =
    coverage4d.fieldReturn === 'complete'
      ? { label: '字段返回：完整', tone: 'ok' }
      : coverage4d.fieldReturn === 'partial'
        ? { label: '字段返回：部分返回', tone: 'warn' }
        : { label: '字段返回：未知', tone: 'mute' };

  const truncationBadge: { label: string; tone: 'ok' | 'warn' | 'mute' } =
    coverage4d.modelViewTruncation === 'none'
      ? { label: '模型视图：未截断', tone: 'ok' }
      : coverage4d.modelViewTruncation === 'truncated'
        ? { label: '模型视图：已截断', tone: 'warn' }
        : { label: '模型视图：未知', tone: 'mute' };

  return [
    { key: 'summary_coverage', ...summaryBadge },
    { key: 'raw_row_coverage', ...rawRowBadge },
    { key: 'field_return', ...fieldBadge },
    { key: 'model_view_truncation', ...truncationBadge },
  ];
}

function renderDisplayMeta(displayMeta: SourceBranchDisplayMetaView): ReactNode {
  const badges: Array<{ key: string; label: string; tone: 'ok' | 'warn' | 'mute' }> = [];
  if (displayMeta.coverage4d !== undefined) {
    badges.push(...describeCoverage4D(displayMeta.coverage4d, displayMeta));
  }
  if (displayMeta.matchMode !== undefined) {
    if (displayMeta.matchMode === 'fuzzy') {
      badges.push({
        key: 'match_mode',
        label: '模糊匹配：未确认唯一精确单位',
        tone: 'warn',
      });
    } else if (displayMeta.matchMode === 'exact') {
      badges.push({
        key: 'match_mode',
        label: '精确匹配',
        tone: 'ok',
      });
    } else {
      badges.push({
        key: 'match_mode',
        label: `匹配方式：${displayMeta.matchMode}`,
        tone: 'mute',
      });
    }
  }
  if (displayMeta.rowAbsence !== undefined) {
    if (displayMeta.rowAbsence === 'proven_row_absent') {
      badges.push({
        key: 'row_absence',
        label: '已证缺行：截至读取时点未发现',
        tone: 'warn',
      });
    } else {
      badges.push({
        key: 'row_absence',
        label: `缺行状态：${displayMeta.rowAbsence}`,
        tone: 'mute',
      });
    }
  }

  const sourceScopeParts =
    displayMeta.sourceConfirmedScope !== undefined
      ? formatConfirmedScopeParts(displayMeta.sourceConfirmedScope)
      : [];
  const summaryScopeParts =
    displayMeta.summaryConfirmedScope !== undefined
      ? formatConfirmedScopeParts(displayMeta.summaryConfirmedScope)
      : [];
  const paramDiffs = displayMeta.parameterDifferences ?? [];
  const gaps = displayMeta.gaps ?? [];

  if (
    badges.length === 0 &&
    sourceScopeParts.length === 0 &&
    summaryScopeParts.length === 0 &&
    paramDiffs.length === 0 &&
    gaps.length === 0
  ) {
    return null;
  }

  return (
    <div className={styles.displayMetaBox}>
      {badges.length > 0 ? (
        <ul aria-label="覆盖与核验维度" className={styles.metaBadgeList}>
          {badges.map((badge) => (
            <li
              className={styles.metaBadge}
              data-tone={badge.tone}
              key={badge.key}
            >
              {badge.label}
            </li>
          ))}
        </ul>
      ) : null}
      {sourceScopeParts.length > 0 ? (
        <div className={styles.scopeProofLine}>
          <strong>源端生效口径：</strong>
          <span>{sourceScopeParts.join(' · ')}</span>
        </div>
      ) : null}
      {summaryScopeParts.length > 0 ? (
        <div className={styles.scopeProofLine}>
          <strong>独立汇总口径：</strong>
          <span>{summaryScopeParts.join(' · ')}</span>
        </div>
      ) : null}
      {paramDiffs.length > 0 ? (
        <div className={styles.warnNotice}>
          <strong>参数差异：</strong>
          <span>
            请求参数与源端生效口径不一致（
            {paramDiffs.map((key) => ITEM_FIELD_LABELS[key] ?? key).join('、')}
            ）
          </span>
        </div>
      ) : null}
      {gaps.length > 0 ? (
        <ul aria-label="覆盖缺口与局限" className={styles.gapList}>
          {gaps.map((gap, idx) => (
            <li key={`${idx}-${gap}`}>{gap}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function formatEmptyRawValue(value: unknown): string | null {
  if (value === null) return 'null';
  if (typeof value === 'string') return JSON.stringify(value);
  return null;
}

function renderFieldObservationCell(obs: FieldObservationView | undefined): ReactNode {
  if (obs === undefined) return <span className={styles.obsMute}>—</span>;
  if (obs.kind === 'explicit_zero') {
    const rawText = typeof obs.value === 'number' ? String(obs.value) : '0';
    return (
      <span className={styles.obsCell}>
        <strong className="wb-num">{rawText}</strong>
        <span className={styles.obsTag} data-obs-kind="explicit_zero">
          明确为零
        </span>
      </span>
    );
  }
  if (obs.kind === 'empty_value') {
    const rawDetail = formatEmptyRawValue(obs.value);
    return (
      <span className={styles.obsCell}>
        <span className={styles.obsTag} data-obs-kind="empty_value">
          值为空
        </span>
        {rawDetail !== null ? (
          <code className={styles.obsRawCode}>{rawDetail}</code>
        ) : null}
      </span>
    );
  }
  if (obs.kind === 'field_missing_or_invisible') {
    return (
      <span className={styles.obsCell}>
        <span className={styles.obsTag} data-obs-kind="field_missing_or_invisible">
          字段未取得/不可见
        </span>
      </span>
    );
  }
  if (obs.kind === 'proven_row_absent') {
    return (
      <span className={styles.obsCell}>
        <span className={styles.obsTag} data-obs-kind="proven_row_absent">
          已证缺行（截至读取时点未发现）
        </span>
      </span>
    );
  }
  if (obs.kind === 'unknown') {
    return (
      <span className={styles.obsCell}>
        <span className={styles.obsTag} data-obs-kind="unknown">
          未知
        </span>
      </span>
    );
  }
  // 'present': render raw value preserving type distinction (number 0 vs string "0").
  if (typeof obs.value === 'number') {
    return obs.value === 0 ? (
      <span className={styles.obsCell}>
        <strong className="wb-num">0</strong>
        <span className={styles.obsTag} data-obs-kind="explicit_zero">
          数值 0
        </span>
      </span>
    ) : (
      <span className={styles.obsCell}>
        <span className="wb-num">{String(obs.value)}</span>
      </span>
    );
  }
  if (typeof obs.value === 'string') {
    if (obs.value.trim() === '0') {
      return (
        <span className={styles.obsCell}>
          <code className={styles.obsRawCode}>{JSON.stringify(obs.value)}</code>
          <span className={styles.obsTag} data-obs-kind="text_zero">
            文本原值
          </span>
        </span>
      );
    }
    return (
      <span className={styles.obsCell}>
        <span>{obs.value}</span>
      </span>
    );
  }
  if (typeof obs.value === 'boolean') {
    return (
      <span className={styles.obsCell}>
        <span>{obs.value ? '是' : '否'}</span>
      </span>
    );
  }
  if (obs.value === null || obs.value === undefined) {
    const rawDetail = formatEmptyRawValue(obs.value);
    return (
      <span className={styles.obsCell}>
        <span className={styles.obsTag} data-obs-kind="empty_value">
          值为空
        </span>
        {rawDetail !== null ? (
          <code className={styles.obsRawCode}>{rawDetail}</code>
        ) : null}
      </span>
    );
  }
  return (
    <span className={styles.obsCell}>
      <span>{JSON.stringify(obs.value)}</span>
    </span>
  );
}

function renderFieldObservationsTable(
  observations: readonly Readonly<Record<string, FieldObservationView>>[],
): ReactNode {
  if (observations.length === 0) return null;
  const columns: string[] = [];
  const seen = new Set<string>();
  for (const row of observations) {
    for (const key of Object.keys(row)) {
      if (!seen.has(key)) {
        seen.add(key);
        columns.push(key);
      }
    }
  }
  if (columns.length === 0) return null;
  return (
    <div className={styles.dataStack}>
      <span className={styles.subMeta}>
        字段原值核验（按批准类型照录，严格区分数值 0 与文本 &quot;0&quot;）
      </span>
      <div className={styles.tableWrap}>
        <table aria-label="字段原值与状态核验" className={`${styles.table} wb-num`}>
          <thead>
            <tr>
              {columns.map((key) => (
                <th key={key}>{ITEM_FIELD_LABELS[key] ?? key}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {observations.map((row, rowIdx) => (
              <tr key={rowIdx}>
                {columns.map((key) => (
                  <td key={key}>{renderFieldObservationCell(row[key])}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function renderZhywCounts(data: Record<string, unknown>, unit: string): ReactNode {
  if (!isRecord(data.counts)) return null;
  const labels = isRecord(data.metric_labels) ? data.metric_labels : {};
  const entries = Object.entries(data.counts);
  if (entries.length === 0) return null;
  return (
    <dl className={styles.kpiGrid}>
      {entries.map(([key, raw]) => {
        const label =
          (typeof labels[key] === 'string' && labels[key]) ||
          (Object.prototype.hasOwnProperty.call(ZHYW_METRIC_LABELS, key)
            ? ZHYW_METRIC_LABELS[key as keyof typeof ZHYW_METRIC_LABELS]
            : key);
        const display =
          typeof raw === 'number' && Number.isFinite(raw) ? `${fmtNumber(raw)} ${unit}` : '未知';
        return (
          <div className={styles.kpiBox} key={key}>
            <dt>{label}</dt>
            <dd className="wb-num">{display}</dd>
          </div>
        );
      })}
    </dl>
  );
}

function renderU8Budget(data: Record<string, unknown>, unit: string): ReactNode {
  const year = typeof data.fiscal_year === 'string' ? data.fiscal_year : null;
  const schemes = Array.isArray(data.schemes) ? data.schemes.filter((s): s is string => typeof s === 'string') : null;
  if (schemes !== null && schemes.length === 0) {
    return <p className={styles.emptyNote}>{year ? `${year} 年度` : '当前账套'}暂无可用预算方案。</p>;
  }
  const summary = isRecord(data.summary) ? data.summary : null;
  const months = Array.isArray(data.months) ? data.months.filter(isRecord) : null;
  const rows = Array.isArray(data.items) ? data.items.filter(isRecord) : null;
  const totalRow = isRecord(data.total_row) ? data.total_row : null;

  return (
    <div className={styles.dataStack}>
      {year !== null || (schemes !== null && schemes.length > 0) ? (
        <div className={styles.subMeta}>
          {year !== null ? <span>{year} 年度</span> : null}
          {schemes !== null && schemes.length > 0 ? <span>方案：{schemes.join('、')}</span> : null}
          <span>单位：{unit}</span>
        </div>
      ) : null}
      {summary !== null ? (
        <dl className={styles.kpiGrid}>
          {typeof summary.exec_rate === 'number' ? (
            <div className={styles.kpiBox}>
              <dt>总执行率</dt>
              <dd className="wb-num">{fmtNumber(summary.exec_rate, 1)}%</dd>
            </div>
          ) : null}
          {typeof summary.total_amount === 'number' ? (
            <div className={styles.kpiBox}>
              <dt>预算总额</dt>
              <dd className="wb-num">{fmtNumber(summary.total_amount, 2)} {unit}</dd>
            </div>
          ) : null}
          {typeof summary.exec_amount === 'number' ? (
            <div className={styles.kpiBox}>
              <dt>已执行</dt>
              <dd className="wb-num">{fmtNumber(summary.exec_amount, 2)} {unit}</dd>
            </div>
          ) : null}
          {typeof summary.remaining_amount === 'number' ? (
            <div className={styles.kpiBox}>
              <dt>待执行</dt>
              <dd className="wb-num">{fmtNumber(summary.remaining_amount, 2)} {unit}</dd>
            </div>
          ) : null}
        </dl>
      ) : null}
      {months !== null && months.length > 0 ? (
        <div className={styles.tableWrap}>
          <table className={`${styles.table} wb-num`}>
            <thead>
              <tr>
                <th>月份</th>
                <th>当月执行（{unit}）</th>
                <th>当月率</th>
                <th>累计率</th>
              </tr>
            </thead>
            <tbody>
              {months.map((m, idx) => (
                <tr key={String(m.month ?? idx)}>
                  <td>{typeof m.month === 'number' ? `${m.month} 月` : '–'}</td>
                  <td>{typeof m.exec_amount === 'number' ? fmtNumber(m.exec_amount, 2) : '–'}</td>
                  <td>{typeof m.monthly_rate === 'number' ? `${fmtNumber(m.monthly_rate, 1)}%` : '–'}</td>
                  <td>{typeof m.cumulative_rate === 'number' ? `${fmtNumber(m.cumulative_rate, 1)}%` : '–'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {rows !== null && rows.length > 0 ? (
        <div className={styles.tableWrap}>
          <table className={`${styles.table} wb-num`}>
            <thead>
              <tr>
                <th>项目名称</th>
                <th>预算</th>
                <th>已执行</th>
                <th>结余</th>
                <th>执行率</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row, idx) => {
                const sub = [row.department, row.function_subject]
                  .filter((v): v is string => typeof v === 'string' && v.trim().length > 0)
                  .join(' · ');
                return (
                  <tr key={typeof row.zbid === 'string' ? row.zbid : idx}>
                    <td>
                      <div className={styles.cellMain}>{typeof row.name === 'string' ? row.name : '未命名指标'}</div>
                      {sub ? <div className={styles.cellSub}>{sub}</div> : null}
                    </td>
                    <td>{typeof row.budget_amount === 'number' ? fmtNumber(row.budget_amount, 2) : '–'}</td>
                    <td>{typeof row.exec_amount === 'number' ? fmtNumber(row.exec_amount, 2) : '–'}</td>
                    <td>{typeof row.remaining_amount === 'number' ? fmtNumber(row.remaining_amount, 2) : '–'}</td>
                    <td>{typeof row.exec_rate === 'number' ? `${fmtNumber(row.exec_rate, 1)}%` : '–'}</td>
                  </tr>
                );
              })}
            </tbody>
            {totalRow !== null ? (
              <tfoot>
                <tr>
                  <td>合计（{unit}）</td>
                  <td>{typeof totalRow.budget_amount === 'number' ? fmtNumber(totalRow.budget_amount, 2) : '–'}</td>
                  <td>{typeof totalRow.exec_amount === 'number' ? fmtNumber(totalRow.exec_amount, 2) : '–'}</td>
                  <td>{typeof totalRow.remaining_amount === 'number' ? fmtNumber(totalRow.remaining_amount, 2) : '–'}</td>
                  <td>{typeof totalRow.exec_rate === 'number' ? `${fmtNumber(totalRow.exec_rate, 1)}%` : '–'}</td>
                </tr>
              </tfoot>
            ) : null}
          </table>
        </div>
      ) : totalRow !== null ? (
        <dl className={styles.kpiGrid}>
          {typeof totalRow.budget_amount === 'number' ? (
            <div className={styles.kpiBox}>
              <dt>表合计预算</dt>
              <dd className="wb-num">{fmtNumber(totalRow.budget_amount, 2)} {unit}</dd>
            </div>
          ) : null}
          {typeof totalRow.exec_amount === 'number' ? (
            <div className={styles.kpiBox}>
              <dt>表合计已执行</dt>
              <dd className="wb-num">{fmtNumber(totalRow.exec_amount, 2)} {unit}</dd>
            </div>
          ) : null}
          {typeof totalRow.remaining_amount === 'number' ? (
            <div className={styles.kpiBox}>
              <dt>表合计结余</dt>
              <dd className="wb-num">{fmtNumber(totalRow.remaining_amount, 2)} {unit}</dd>
            </div>
          ) : null}
          {typeof totalRow.exec_rate === 'number' ? (
            <div className={styles.kpiBox}>
              <dt>表合计执行率</dt>
              <dd className="wb-num">{fmtNumber(totalRow.exec_rate, 1)}%</dd>
            </div>
          ) : null}
        </dl>
      ) : null}
    </div>
  );
}

function renderTijianData(data: Record<string, unknown>): ReactNode {
  const kind = typeof data.tijian_kind === 'string' ? data.tijian_kind : null;
  if (kind === null) return null;
  const ev = isRecord(data.event) ? data.event : null;
  const evHeader = ev !== null ? (
    <div className={styles.subMeta}>
      {typeof ev.title === 'string' ? <span>{ev.title}</span> : null}
      {typeof ev.phase_label === 'string' ? <span>状态：{ev.phase_label}</span> : null}
      {typeof ev.start_at === 'string' && typeof ev.end_at === 'string' ? (
        <span className="wb-num">{ev.start_at} ~ {ev.end_at}</span>
      ) : null}
    </div>
  ) : null;

  if (kind === 'events') {
    const items = Array.isArray(data.items) ? data.items.filter(isRecord) : [];
    if (items.length === 0) return <p className={styles.emptyNote}>当前暂无体检活动。</p>;
    return (
      <div className={styles.tableWrap}>
        <table className={`${styles.table} wb-num`}>
          <thead>
            <tr>
              <th>活动名称</th>
              <th>阶段</th>
              <th>机构数</th>
              <th>已报 / 名额</th>
              <th>剩余</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item, idx) => {
              const quota = typeof item.quota_total === 'number' ? item.quota_total : null;
              const remaining = typeof item.remaining_total === 'number' ? item.remaining_total : null;
              return (
                <tr key={String(item.id ?? idx)}>
                  <td>
                    <div className={styles.cellMain}>{typeof item.title === 'string' ? item.title : '未命名活动'}</div>
                    {typeof item.start_at === 'string' && typeof item.end_at === 'string' ? (
                      <div className={styles.cellSub}>{item.start_at} ~ {item.end_at}</div>
                    ) : null}
                  </td>
                  <td>{typeof item.phase_label === 'string' ? item.phase_label : '—'}</td>
                  <td>{typeof item.institution_count === 'number' ? fmtNumber(item.institution_count) : '—'}</td>
                  <td>
                    {typeof item.registration_count === 'number' ? fmtNumber(item.registration_count) : '—'}
                    {' / '}
                    {quota !== null ? fmtNumber(quota) : '—'}
                  </td>
                  <td>
                    {remaining === null
                      ? '—'
                      : quota !== null && quota > 0 && remaining <= 0
                        ? '已满'
                        : fmtNumber(remaining)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    );
  }

  if (kind === 'event_detail') {
    if (ev === null) return <p className={styles.emptyNote}>当前暂无已发布的体检活动。</p>;
    const totals = isRecord(data.totals) ? data.totals : null;
    const institutions = Array.isArray(data.institutions) ? data.institutions.filter(isRecord) : [];
    const description = typeof ev.description === 'string' && ev.description.trim() ? ev.description.trim() : null;
    return (
      <div className={styles.dataStack}>
        {evHeader}
        {description !== null ? <p className={styles.errorHint}>{description}</p> : null}
        {totals !== null ? (
          <dl className={styles.kpiGrid}>
            {typeof totals.registrations === 'number' ? (
              <div className={styles.kpiBox}>
                <dt>已报名</dt>
                <dd className="wb-num">{fmtNumber(totals.registrations)} 人</dd>
              </div>
            ) : null}
            {typeof totals.quota === 'number' ? (
              <div className={styles.kpiBox}>
                <dt>总名额</dt>
                <dd className="wb-num">{fmtNumber(totals.quota)} 人</dd>
              </div>
            ) : null}
            {typeof totals.remaining === 'number' ? (
              <div className={styles.kpiBox}>
                <dt>剩余名额</dt>
                <dd className="wb-num">{fmtNumber(totals.remaining)} 人</dd>
              </div>
            ) : null}
          </dl>
        ) : null}
        {institutions.length === 0 ? (
          <p className={styles.emptyNote}>该活动暂未配置体检机构。</p>
        ) : (
          <div className={styles.tableWrap}>
            <table className={`${styles.table} wb-num`}>
              <thead>
                <tr>
                  <th>体检机构</th>
                  <th>已报</th>
                  <th>名额</th>
                  <th>剩余</th>
                </tr>
              </thead>
              <tbody>
                {institutions.map((inst, idx) => {
                  const sub = [inst.address, inst.note]
                    .filter((v): v is string => typeof v === 'string' && v.trim().length > 0)
                    .join(' · ');
                  const quota = typeof inst.quota === 'number' ? inst.quota : null;
                  const remaining = typeof inst.remaining === 'number' ? inst.remaining : null;
                  return (
                    <tr key={String(inst.id ?? idx)}>
                      <td>
                        <div className={styles.cellMain}>{typeof inst.name === 'string' ? inst.name : '—'}</div>
                        {sub ? <div className={styles.cellSub}>{sub}</div> : null}
                      </td>
                      <td>{typeof inst.count === 'number' ? fmtNumber(inst.count) : '—'}</td>
                      <td>{quota !== null ? fmtNumber(quota) : '—'}</td>
                      <td>
                        {remaining === null
                          ? '—'
                          : quota !== null && quota > 0 && remaining <= 0
                            ? '已满'
                            : fmtNumber(remaining)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    );
  }

  if (kind === 'stats') {
    if (ev === null) return <p className={styles.emptyNote}>当前暂无可统计的体检活动。</p>;
    const totals = isRecord(data.totals) ? data.totals : null;
    const institutions = Array.isArray(data.institutions) ? data.institutions.filter(isRecord) : [];
    const departments = Array.isArray(data.departments) ? data.departments.filter(isRecord) : [];
    const gender = isRecord(data.gender) ? data.gender : null;
    const ageGroups = Array.isArray(data.age_groups) ? data.age_groups.filter(isRecord) : [];
    const daily = Array.isArray(data.daily) ? data.daily.filter(isRecord) : [];
    const breakdown = Array.isArray(data.breakdown) ? data.breakdown.filter(isRecord) : [];
    return (
      <div className={styles.dataStack}>
        {evHeader}
        {totals !== null ? (
          <dl className={styles.kpiGrid}>
            {typeof totals.registrations === 'number' ? (
              <div className={styles.kpiBox}>
                <dt>已报名</dt>
                <dd className="wb-num">{fmtNumber(totals.registrations)} 人</dd>
              </div>
            ) : null}
            {typeof totals.quota === 'number' ? (
              <div className={styles.kpiBox}>
                <dt>总名额</dt>
                <dd className="wb-num">{fmtNumber(totals.quota)} 人</dd>
              </div>
            ) : null}
            {typeof totals.remaining === 'number' ? (
              <div className={styles.kpiBox}>
                <dt>剩余名额</dt>
                <dd className="wb-num">{fmtNumber(totals.remaining)} 人</dd>
              </div>
            ) : null}
            {typeof totals.today === 'number' ? (
              <div className={styles.kpiBox}>
                <dt>今日新增</dt>
                <dd className="wb-num">{fmtNumber(totals.today)} 人</dd>
              </div>
            ) : null}
            {typeof totals.rate_pct === 'number' ? (
              <div className={styles.kpiBox}>
                <dt>报名率</dt>
                <dd className="wb-num">{fmtNumber(totals.rate_pct, 1)}%</dd>
              </div>
            ) : null}
          </dl>
        ) : null}
        {institutions.length > 0 ? (
          <div className={styles.tableWrap}>
            <table className={`${styles.table} wb-num`}>
              <thead>
                <tr>
                  <th>体检机构</th>
                  <th>已报</th>
                  <th>名额</th>
                  <th>剩余</th>
                </tr>
              </thead>
              <tbody>
                {institutions.map((inst, idx) => {
                  const quota = typeof inst.quota === 'number' ? inst.quota : null;
                  const remaining = typeof inst.remaining === 'number' ? inst.remaining : null;
                  return (
                    <tr key={String(inst.id ?? idx)}>
                      <td>{typeof inst.name === 'string' ? inst.name : '—'}</td>
                      <td>{typeof inst.count === 'number' ? fmtNumber(inst.count) : '—'}</td>
                      <td>{quota !== null ? fmtNumber(quota) : '—'}</td>
                      <td>
                        {remaining === null
                          ? '—'
                          : quota !== null && quota > 0 && remaining <= 0
                            ? '已满'
                            : fmtNumber(remaining)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : null}
        {departments.length > 0 ? (
          <>
            <span className={styles.subMeta}>各部门报名（共 {departments.length} 个部门）</span>
            <ul className={styles.tagList}>
              {departments.map((dept, idx) => {
                const count = typeof dept.count === 'number' ? dept.count : 0;
                return (
                  <li
                    className={count === 0 ? `${styles.tagChip} ${styles.tagWarn}` : styles.tagChip}
                    key={String(dept.name ?? idx)}
                  >
                    <span>{typeof dept.name === 'string' ? dept.name : '—'}</span>
                    <b className="wb-num">{count === 0 ? '暂未报名' : `${fmtNumber(count)} 人`}</b>
                  </li>
                );
              })}
            </ul>
          </>
        ) : null}
        {gender !== null || ageGroups.length > 0 ? (
          <ul className={styles.tagList}>
            {gender !== null && typeof gender.male === 'number' ? (
              <li className={styles.tagChip}>
                <span>男</span>
                <b className="wb-num">{fmtNumber(gender.male)} 人</b>
              </li>
            ) : null}
            {gender !== null && typeof gender.female === 'number' ? (
              <li className={styles.tagChip}>
                <span>女</span>
                <b className="wb-num">{fmtNumber(gender.female)} 人</b>
              </li>
            ) : null}
            {ageGroups.map((g, idx) => (
              <li className={styles.tagChip} key={String(g.label ?? idx)}>
                <span>{typeof g.label === 'string' ? g.label : '—'}</span>
                <b className="wb-num">{typeof g.count === 'number' ? `${fmtNumber(g.count)} 人` : '—'}</b>
              </li>
            ))}
          </ul>
        ) : null}
        {daily.length > 0 ? (
          <>
            <span className={styles.subMeta}>每日报名（共 {daily.length} 天）</span>
            <div className={styles.tableWrap}>
              <table className={`${styles.table} wb-num`}>
                <thead>
                  <tr>
                    <th>日期</th>
                    <th>报名人数</th>
                  </tr>
                </thead>
                <tbody>
                  {daily.map((day, idx) => (
                    <tr key={String(day.date ?? idx)}>
                      <td>{typeof day.date === 'string' && day.date.trim() ? day.date : '—'}</td>
                      <td>{typeof day.count === 'number' ? `${fmtNumber(day.count)} 人` : '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : null}
        {breakdown.length > 0 ? (
          <>
            <span className={styles.subMeta}>机构 × 部门 × 性别明细（共 {breakdown.length} 项）</span>
            <div className={styles.tableWrap}>
              <table className={`${styles.table} wb-num`}>
                <thead>
                  <tr>
                    <th>体检机构</th>
                    <th>部门</th>
                    <th>性别</th>
                    <th>人数</th>
                  </tr>
                </thead>
                <tbody>
                  {breakdown.map((row, idx) => (
                    <tr key={`${String(row.institution_id ?? idx)}-${String(row.department_name ?? '')}-${String(row.gender ?? '')}-${idx}`}>
                      <td>{typeof row.institution_name === 'string' ? row.institution_name : '—'}</td>
                      <td>{typeof row.department_name === 'string' ? row.department_name : '—'}</td>
                      <td>{typeof row.gender === 'string' ? row.gender : '—'}</td>
                      <td>{typeof row.count === 'number' ? fmtNumber(row.count) : '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : null}
      </div>
    );
  }

  if (kind === 'registrations') {
    const items = Array.isArray(data.items) ? data.items.filter(isRecord) : [];
    const readPhone = (row: Record<string, unknown>): string | null => {
      const value = typeof row.phone === 'string' && row.phone.trim()
        ? row.phone
        : typeof row.phone_masked === 'string' && row.phone_masked.trim()
          ? row.phone_masked
          : null;
      return value;
    };
    const showPhone = items.some((row) => readPhone(row) !== null);
    return (
      <div className={styles.dataStack}>
        {evHeader}
        {items.length === 0 ? (
          <p className={styles.emptyNote}>
            {ev === null ? '当前暂无体检活动及报名记录。' : '当前条件下暂无符合条件的报名记录。'}
          </p>
        ) : (
          <div className={styles.tableWrap}>
            <table className={`${styles.table} wb-num`}>
              <thead>
                <tr>
                  <th>姓名</th>
                  <th>性别/年龄</th>
                  <th>部门</th>
                  <th>体检机构</th>
                  <th>来源</th>
                  <th>身份证（脱敏）</th>
                  {showPhone ? <th>手机号</th> : null}
                  <th>报名时间</th>
                </tr>
              </thead>
              <tbody>
                {items.map((row, idx) => (
                  <tr key={String(row.id ?? idx)}>
                    <td><b>{typeof row.name === 'string' ? row.name : '—'}</b></td>
                    <td>
                      {typeof row.gender === 'string' ? row.gender : '—'}
                      {typeof row.age === 'number' ? ` · ${row.age}` : ''}
                    </td>
                    <td>{typeof row.department_name === 'string' ? row.department_name : '—'}</td>
                    <td>{typeof row.institution_name === 'string' ? row.institution_name : '—'}</td>
                    <td>{typeof row.source === 'string' ? row.source : '—'}</td>
                    <td>{typeof row.id_card_masked === 'string' ? row.id_card_masked : '—'}</td>
                    {showPhone ? (
                      <td>{readPhone(row) ?? '—'}</td>
                    ) : null}
                    <td>{typeof row.created_at === 'string' ? row.created_at : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    );
  }
  return null;
}

function renderMenjinData(data: Record<string, unknown>): ReactNode {
  const kpis: Array<{ label: string; value: string }> = [];
  if (typeof data.external_person_total === 'number') {
    kpis.push({ label: '当前在外来人员', value: `${fmtNumber(data.external_person_total)} 人` });
  }
  if (typeof data.internal_person_total === 'number') {
    kpis.push({ label: '内部在监人员', value: `${fmtNumber(data.internal_person_total)} 人` });
  }
  if (typeof data.staff_and_visitor_total === 'number') {
    kpis.push({ label: '在监通行人员', value: `${fmtNumber(data.staff_and_visitor_total)} 人` });
  }
  if (typeof data.inmate_total === 'number') {
    kpis.push({ label: '门禁 C 类在监罪犯', value: `${fmtNumber(data.inmate_total)} 人` });
  }
  if (typeof data.vehicle_total === 'number') {
    kpis.push({ label: '当前在监车辆', value: `${fmtNumber(data.vehicle_total)} 辆` });
  }
  if (typeof data.external_vehicle_total === 'number') {
    kpis.push({ label: '其中外来车辆', value: `${fmtNumber(data.external_vehicle_total)} 辆` });
  }
  if (typeof data.person_in_total === 'number') {
    kpis.push({ label: '人员进门', value: `${fmtNumber(data.person_in_total)} 人次` });
  }
  if (typeof data.person_out_total === 'number') {
    kpis.push({ label: '人员出门', value: `${fmtNumber(data.person_out_total)} 人次` });
  }
  if (typeof data.vehicle_in_total === 'number') {
    kpis.push({ label: '车辆进门', value: `${fmtNumber(data.vehicle_in_total)} 车次` });
  }
  if (typeof data.vehicle_out_total === 'number') {
    kpis.push({ label: '车辆出门', value: `${fmtNumber(data.vehicle_out_total)} 车次` });
  }
  if (typeof data.person_in_prison_total === 'number') {
    kpis.push({ label: '实时在监人员', value: `${fmtNumber(data.person_in_prison_total)} 人` });
  }
  const categories = Array.isArray(data.categories) ? data.categories.filter(isRecord) : [];
  const nonZero = categories.filter(
    (c) =>
      (typeof c.total === 'number' && c.total > 0) ||
      (typeof c.in_count === 'number' && c.in_count > 0) ||
      (typeof c.out_count === 'number' && c.out_count > 0) ||
      (typeof c.in_prison === 'number' && c.in_prison > 0),
  );

  return (
    <div className={styles.dataStack}>
      {kpis.length > 0 ? (
        <dl className={styles.kpiGrid}>
          {kpis.map((item) => (
            <div className={styles.kpiBox} key={item.label}>
              <dt>{item.label}</dt>
              <dd className="wb-num">{item.value}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      {nonZero.length > 0 ? (
        <ul className={styles.tagList}>
          {nonZero.map((cat, idx) => {
            const name = typeof cat.name === 'string' ? cat.name : String(cat.code ?? idx);
            const detail =
              typeof cat.total === 'number'
                ? `${fmtNumber(cat.total)}`
                : `进 ${fmtNumber(Number(cat.in_count ?? 0))} / 出 ${fmtNumber(Number(cat.out_count ?? 0))}`;
            return (
              <li
                className={cat.is_alarm === true ? `${styles.tagChip} ${styles.tagWarn}` : styles.tagChip}
                key={String(cat.code ?? idx)}
              >
                <span>{name}</span>
                <b className="wb-num">{detail}</b>
                {cat.is_alarm === true ? <em>滞留预警</em> : null}
              </li>
            );
          })}
        </ul>
      ) : null}
    </div>
  );
}

function renderWorkSummary(data: Record<string, unknown>): ReactNode {
  if (isRecord(data.due)) {
    const due = data.due;
    const groups: Array<{ label: string; rows: Record<string, unknown>[] }> = [
      { label: '已超期', rows: Array.isArray(due.overdue) ? due.overdue.filter(isRecord) : [] },
      { label: '今日到期', rows: Array.isArray(due.today) ? due.today.filter(isRecord) : [] },
      { label: '明日到期', rows: Array.isArray(due.tomorrow) ? due.tomorrow.filter(isRecord) : [] },
    ];
    const week = Array.isArray(data.week) ? data.week.filter(isRecord) : [];
    const handling = Array.isArray(data.handling) ? data.handling.filter(isRecord) : [];
    return (
      <div className={styles.dataStack}>
        <dl className={styles.kpiGrid}>
          {groups.map((g) => (
            <div className={styles.kpiBox} key={g.label}>
              <dt>{g.label}</dt>
              <dd className="wb-num">{fmtNumber(g.rows.length)} 件</dd>
            </div>
          ))}
          {typeof data.without_due === 'number' ? (
            <div className={styles.kpiBox}>
              <dt>无截止日</dt>
              <dd className="wb-num">{fmtNumber(data.without_due)} 件</dd>
            </div>
          ) : null}
        </dl>
        {handling.length > 0 ? (
          <ul className={styles.tagList}>
            {handling.map((h, idx) => (
              <li className={styles.tagChip} key={String(h.action ?? idx)}>
                <span>{typeof h.label === 'string' ? h.label : String(h.action ?? '')}</span>
                <b className="wb-num">{fmtNumber(Number(h.count ?? 0))} 件</b>
              </li>
            ))}
          </ul>
        ) : null}
        {groups.some((g) => g.rows.length > 0) ? (
          <div className={styles.rowList}>
            {groups.flatMap((g) =>
              g.rows.slice(0, 6).map((row, idx) => (
                <div className={styles.itemRow} key={`${g.label}-${String(row.id ?? idx)}`}>
                  <span className={styles.itemPrimary}>
                    <strong>{typeof row.title === 'string' ? row.title : '未命名事项'}</strong>
                    <span className={styles.itemMeta}>{g.label}</span>
                  </span>
                  {typeof row.due_at === 'string' ? (
                    <small className="wb-num">{fmtTimestamp(row.due_at)}</small>
                  ) : null}
                </div>
              )),
            )}
          </div>
        ) : null}
        {week.length > 0 ? (
          <ul className={styles.tagList}>
            {week.map((day, idx) => (
              <li className={styles.tagChip} key={String(day.date ?? idx)}>
                <span className="wb-num">{typeof day.date === 'string' ? day.date.slice(5) : ''}</span>
                <b className="wb-num">{fmtNumber(Number(day.count ?? 0))} 件</b>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    );
  }

  if (typeof data.completed === 'number' && typeof data.with_due === 'number') {
    return (
      <dl className={styles.kpiGrid}>
        <div className={styles.kpiBox}>
          <dt>近 30 天内部办结</dt>
          <dd className="wb-num">{fmtNumber(data.completed)} 件</dd>
        </div>
        <div className={styles.kpiBox}>
          <dt>含截止时间</dt>
          <dd className="wb-num">{fmtNumber(data.with_due)} 件</dd>
        </div>
        {typeof data.on_time === 'number' ? (
          <div className={styles.kpiBox}>
            <dt>按期办结</dt>
            <dd className="wb-num">{fmtNumber(data.on_time)} 件</dd>
          </div>
        ) : null}
      </dl>
    );
  }

  return null;
}

function renderItemList(items: Record<string, unknown>[]): ReactNode {
  if (items.length === 0) {
    return <p className={styles.emptyNote}>当前查询条件暂无记录。</p>;
  }
  return (
    <ul className={styles.itemList}>
      {items.map((item, idx) => {
        const card = isRecord(item.card) ? item.card : null;
        const cardTitle = card !== null && typeof card.title === 'string' && card.title.trim().length > 0
          ? card.title.trim()
          : null;
        const primaryKey = [
          'title', 'proc_inst_name', 'line_name', 'xm', 'name', 'service_name', 'display_name',
          'filename', 'subject', 'stage_goal', 'product_short', 'date_label', 'work_date',
          'content', 'text', 'operation', 'kind',
        ].find(
          (k) => typeof item[k] === 'string' && String(item[k]).trim().length > 0,
        );
        const primary = cardTitle ?? (primaryKey !== undefined ? String(item[primaryKey]) : `第 ${idx + 1} 项`);
        const rawLink = typeof item.link === 'string'
          ? item.link
          : typeof item.notification_link === 'string'
            ? item.notification_link
            : null;
        const linkNav = rawLink !== null ? oaLinkNavigation(rawLink) : null;
        const details: string[] = [];
        if (card !== null) {
          if (typeof card.label === 'string' && card.label.trim()) details.push(card.label.trim());
          if (typeof card.description === 'string' && card.description.trim()) {
            details.push(card.description.trim());
          }
        }
        for (const [key, val] of Object.entries(item)) {
          if (
            key === primaryKey ||
            key === 'id' ||
            key === 'key' ||
            key === 'originalId' ||
            key === 'link' ||
            key === 'notification_link' ||
            key === 'mobile_link' ||
            key === 'series_id' ||
            key === 'todo_id' ||
            key === 'message_id' ||
            key === 'card' ||
            key === 'avatar_file' ||
            key === 'owner_avatar_file' ||
            key === 'matched_fields' ||
            val === null ||
            val === undefined ||
            val === ''
          ) {
            continue;
          }
          if (typeof val !== 'object') {
            details.push(`${ITEM_FIELD_LABELS[key] ?? key}：${formatScalar(key, val)}`);
          } else if (isRecord(val)) {
            for (const [subKey, subVal] of Object.entries(val)) {
              if (
                subKey !== 'artifact_id' &&
                subVal !== null &&
                subVal !== undefined &&
                subVal !== '' &&
                typeof subVal !== 'object'
              ) {
                details.push(`${ITEM_FIELD_LABELS[subKey] ?? subKey}：${formatScalar(subKey, subVal)}`);
              }
            }
          }
        }
        return (
          <li className={styles.itemCard} key={String(item.id ?? item.key ?? item.todo_id ?? item.message_id ?? item.job_id ?? item.operation_id ?? idx)}>
            <div className={styles.itemHead}>
              {linkNav !== null && linkNav.kind === 'allowed' ? (
                <a href={linkNav.href} rel="noopener noreferrer" target="_blank">
                  {primary}
                </a>
              ) : (
                <strong>{primary}</strong>
              )}
            </div>
            {details.length > 0 ? (
              <div className={styles.itemDetails}>{details.join(' · ')}</div>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

function renderSheetIntakeData(
  branch: SourceBranchView,
  data: Record<string, unknown>,
  readOnly: boolean,
): ReactNode {
  if (!Array.isArray(data.items)) return null;
  const items = data.items.filter(isRecord);
  if (items.length === 0) {
    return <p className={styles.emptyNote}>当前会话暂无可查看的附件结构。</p>;
  }
  const showHeaders = branch.capabilityId === 'files.sheet_intake';
  return (
    <div className={styles.dataStack}>
      {showHeaders ? (
        <span className={styles.subMeta}>仅展示当前本人会话获准附件的工作表规模与首行表头，不含业务数据行。</span>
      ) : null}
      <ul className={styles.itemList}>
        {items.map((item, idx) => {
          const artifactId = typeof item.artifact_id === 'string' && UUID_PATTERN.test(item.artifact_id)
            ? item.artifact_id : null;
          const filename = typeof item.filename === 'string' && item.filename.trim()
            ? item.filename.trim() : `表格附件 ${idx + 1}`;
          const sheets = Array.isArray(item.sheets) ? item.sheets.filter(isRecord) : [];
          return (
            <li className={styles.itemCard} key={artifactId ?? idx}>
              <div className={styles.itemHead}>
                <strong>{filename}</strong>
              </div>
              {sheets.length === 0 ? (
                <div className={styles.itemDetails}>未读取到工作表结构。</div>
              ) : (
                <ul className={styles.nestedList}>
                  {sheets.map((sheet, sIdx) => {
                    const name = typeof sheet.name === 'string' && sheet.name.trim()
                      ? sheet.name : `工作表 ${sIdx + 1}`;
                    const rowsText = typeof sheet.max_row === 'number' && Number.isFinite(sheet.max_row)
                      ? `${fmtNumber(sheet.max_row)} 行` : '行数未知';
                    const colsText = typeof sheet.max_column === 'number' && Number.isFinite(sheet.max_column)
                      ? `${fmtNumber(sheet.max_column)} 列` : '列数未知';
                    const hasHeaderArray = Array.isArray(sheet.header);
                    const headerCells = hasHeaderArray
                      ? (sheet.header as unknown[]).map((cell) =>
                          typeof cell === 'string' ? cell.trim() : '',
                        )
                      : null;
                    return (
                      <li className={styles.nestedRow} key={`${name}-${sIdx}`}>
                        <div>
                          <strong>{name}</strong>
                          {' · '}
                          <span className="wb-num">{`${rowsText} × ${colsText}`}</span>
                        </div>
                        {showHeaders ? (
                          headerCells === null ? (
                            <span className={styles.itemMeta}>未提供首行表头</span>
                          ) : headerCells.length === 0 ? (
                            <span className={styles.itemMeta}>首行表头为空</span>
                          ) : (
                            <ul aria-label={`${name} 首行表头`} className={styles.tagList}>
                              {headerCells.map((col, cIdx) => (
                                <li className={styles.tagChip} key={`${sIdx}-${cIdx}`}>
                                  <span className="wb-num">{cIdx + 1}.</span>
                                  <span>{col || '（空列）'}</span>
                                </li>
                              ))}
                            </ul>
                          )
                        ) : null}
                      </li>
                    );
                  })}
                </ul>
              )}
              {!readOnly && artifactId !== null ? (
                <div className={styles.inlineActions}>
                  <a
                    className="wb-btn wb-btn-sm"
                    download
                    href={attachmentDownloadUrl(artifactId)}
                    rel="noopener noreferrer"
                  >
                    下载原件
                  </a>
                  <Link className="wb-btn wb-btn-sm" to={prepareDeliveryHref(artifactId)}>
                    准备送核
                  </Link>
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function renderJobsStatusData(
  data: Record<string, unknown>,
  readOnly: boolean,
): ReactNode {
  if (!Array.isArray(data.items)) return null;
  const items = data.items.filter(isRecord);
  if (items.length === 0) {
    return <p className={styles.emptyNote}>当前暂无后台任务记录。</p>;
  }
  return (
    <ul className={styles.itemList}>
      {items.map((item, idx) => {
        const jobId = typeof item.job_id === 'string' && UUID_PATTERN.test(item.job_id)
          ? item.job_id : null;
        const kind = typeof item.kind === 'string' ? item.kind : '';
        const kindLabel = JOB_KIND_LABELS[kind] ?? (kind || `后台任务 ${idx + 1}`);
        const status = typeof item.status === 'string' ? item.status : '';
        const statusLabel = JOB_STATUS_LABELS[status] ?? status;
        const report = isRecord(item.report) ? item.report : null;
        const rawArtifactId = typeof report?.artifact_id === 'string' ? report.artifact_id : null;
        const reportArtifactId = rawArtifactId !== null && UUID_PATTERN.test(rawArtifactId)
          ? rawArtifactId : null;
        const reportUsable = status === 'succeeded' && reportArtifactId !== null && report?.verified !== false;
        const details: string[] = [];
        if (statusLabel) details.push(`状态：${statusLabel}`);
        if (typeof item.result_code === 'string' && item.result_code) details.push(`结果码：${item.result_code}`);
        if (typeof report?.row_count === 'number') details.push(`行数：${fmtNumber(report.row_count)}`);
        if (typeof report?.verified === 'boolean') details.push(`已核验：${report.verified ? '是' : '否'}`);
        if (typeof report?.reading_status === 'string' && report.reading_status) {
          details.push(`读取状态：${report.reading_status}`);
        }
        if (typeof report?.source_observed_at === 'string') {
          const ts = fmtTimestamp(report.source_observed_at);
          if (ts) details.push(`观测时间：${ts}`);
        }
        if (typeof item.finished_at === 'string') {
          const ts = fmtTimestamp(item.finished_at);
          if (ts) details.push(`完成时间：${ts}`);
        } else if (typeof item.created_at === 'string') {
          const ts = fmtTimestamp(item.created_at);
          if (ts) details.push(`创建时间：${ts}`);
        }
        return (
          <li className={styles.itemCard} key={jobId ?? idx}>
            <div className={styles.itemHead}>
              <strong>{kindLabel}</strong>
            </div>
            {details.length > 0 ? (
              <div className={styles.itemDetails}>{details.join(' · ')}</div>
            ) : null}
            {!readOnly ? (
              reportUsable ? (
                <div className={styles.inlineActions}>
                  <a
                    className="wb-btn wb-btn-sm"
                    download
                    href={attachmentDownloadUrl(reportArtifactId)}
                    rel="noopener noreferrer"
                  >
                    下载原件
                  </a>
                  <Link
                    className="wb-btn wb-btn-primary wb-btn-sm"
                    to={prepareDeliveryHref(reportArtifactId, jobId)}
                  >
                    准备送核
                  </Link>
                </div>
              ) : status === 'succeeded' ? (
                <span className={styles.errorHint}>该任务缺少有效的原报告附件标识，暂不可准备送核。</span>
              ) : null
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

function renderDeliveryRecordsData(
  data: Record<string, unknown>,
  readOnly: boolean,
): ReactNode {
  if (!Array.isArray(data.items)) return null;
  const items = data.items.filter(isRecord);
  if (items.length === 0) {
    return <p className={styles.emptyNote}>当前暂无本人可见的送核记录。</p>;
  }
  const nowMs = Date.now();
  return (
    <ul className={styles.itemList}>
      {items.map((item, idx) => {
        const deliveryId = typeof item.delivery_id === 'string' && UUID_PATTERN.test(item.delivery_id)
          ? item.delivery_id.toLowerCase() : null;
        const viewerRole = item.viewer_role === 'initiator' || item.viewer_role === 'recipient'
          ? item.viewer_role : null;
        const roleLabel = viewerRole === 'initiator'
          ? '我发起的送核'
          : viewerRole === 'recipient'
            ? '发给我核实'
            : '送核记录';
        const state = typeof item.state === 'string' ? item.state : '';
        const stateLabel = Object.prototype.hasOwnProperty.call(DELIVERY_STATE_LABELS, state)
          ? DELIVERY_STATE_LABELS[state as DeliveryState]
          : state;
        const resultCode = typeof item.result_code === 'string' ? item.result_code : null;
        const resultText = deliveryResultReason(resultCode) ?? resultCode;
        const confirmedAt = typeof item.confirmed_at === 'string' ? item.confirmed_at : null;
        const details: string[] = [];
        if (stateLabel) details.push(`状态：${stateLabel}`);
        const createdText = typeof item.created_at === 'string' ? fmtTimestamp(item.created_at) : null;
        if (createdText) details.push(`创建：${createdText}`);
        const confirmedText = fmtTimestamp(confirmedAt);
        if (confirmedText) details.push(`确认：${confirmedText}`);
        const acceptedText = typeof item.accepted_at === 'string' ? fmtTimestamp(item.accepted_at) : null;
        if (acceptedText) details.push(`受理：${acceptedText}`);
        const updatedText = typeof item.updated_at === 'string' ? fmtTimestamp(item.updated_at) : null;
        if (updatedText) details.push(`更新：${updatedText}`);
        if (resultText) details.push(`结果：${resultText}`);

        const file = isRecord(item.file) ? item.file : null;
        const fileArtifactId = typeof file?.artifact_id === 'string' && UUID_PATTERN.test(file.artifact_id)
          ? file.artifact_id : null;
        const fileName = typeof file?.filename === 'string' && file.filename.trim()
          ? file.filename.trim() : null;
        const fileSize = typeof file?.size_bytes === 'number' && Number.isFinite(file.size_bytes)
          ? file.size_bytes : null;
        const grantExpiresAt = typeof file?.grant_expires_at === 'string' ? file.grant_expires_at : null;
        const grantRevokedAt = typeof file?.grant_revoked_at === 'string' ? file.grant_revoked_at : null;
        const grantExpiresMs = grantExpiresAt === null ? Number.NaN : parseShanghaiTimestampMs(grantExpiresAt);
        const grantExpired = Number.isFinite(grantExpiresMs) && grantExpiresMs <= nowMs;
        const grantActive = file !== null && grantRevokedAt === null && Number.isFinite(grantExpiresMs) && !grantExpired;
        const deliveryClosed = state === 'cancelled' || state === 'expired';
        const canDownloadFile =
          !readOnly &&
          file !== null &&
          fileArtifactId !== null &&
          (viewerRole === 'initiator' ||
            (viewerRole === 'recipient' && confirmedAt !== null && grantActive && !deliveryClosed));

        let fileGrantNote: string | null = null;
        if (file !== null) {
          if (grantRevokedAt !== null) {
            fileGrantNote = `文件授权已撤销（${fmtTimestamp(grantRevokedAt) ?? grantRevokedAt}），原件不可通过此记录读取`;
          } else if (grantExpired) {
            fileGrantNote = `文件授权已到期（${fmtTimestamp(grantExpiresAt) ?? grantExpiresAt}），原件不可通过此记录读取`;
          } else if (deliveryClosed) {
            fileGrantNote = '送核已取消或过期，原件不可通过此记录读取';
          } else if (confirmedAt === null) {
            fileGrantNote = `授权待发起人确认后生效（截止 ${fmtTimestamp(grantExpiresAt) ?? '未知'}）`;
          } else if (grantExpiresAt !== null) {
            fileGrantNote = `文件授权有效至 ${fmtTimestamp(grantExpiresAt) ?? grantExpiresAt}`;
          }
        }

        const verifications = Array.isArray(item.verifications)
          ? item.verifications.filter(isRecord)
          : [];

        return (
          <li className={styles.itemCard} key={deliveryId ?? idx}>
            <div className={styles.itemHead}>
              <strong>{roleLabel}</strong>
              {stateLabel ? <span className={styles.itemMeta}>{` · ${stateLabel}`}</span> : null}
            </div>
            {details.length > 0 ? (
              <div className={styles.itemDetails}>{details.join(' · ')}</div>
            ) : null}
            {file !== null ? (
              <div className={styles.nestedList}>
                <div className={styles.nestedRow}>
                  <div>
                    <strong>附件：</strong>
                    {fileName ?? '未命名文件'}
                    {fileSize !== null ? `（${fmtNumber(fileSize)} 字节）` : ''}
                  </div>
                  {fileGrantNote !== null ? <span>{fileGrantNote}</span> : null}
                  {canDownloadFile ? (
                    <div className={styles.inlineActions}>
                      <a
                        className="wb-btn wb-btn-sm"
                        download
                        href={deliveryFileDownloadUrl(fileArtifactId)}
                        rel="noopener noreferrer"
                      >
                        下载原件
                      </a>
                    </div>
                  ) : null}
                </div>
              </div>
            ) : null}
            <div className={styles.nestedList}>
              <div className={styles.nestedRow}>
                <strong>核实明细</strong>
                {verifications.length === 0 ? (
                  <span className={styles.itemMeta}>暂无核实回执</span>
                ) : (
                  <ol className={styles.nestedList}>
                    {verifications.map((entry, vIdx) => {
                      const res = entry.result === 'verified'
                        ? '已核实'
                        : entry.result === 'needs_changes'
                          ? '需修改'
                          : typeof entry.result === 'string'
                            ? entry.result
                            : '未知结果';
                      const at = typeof entry.created_at === 'string'
                        ? fmtTimestamp(entry.created_at) ?? entry.created_at
                        : '时间未知';
                      return (
                        <li className={styles.nestedRow} key={`${deliveryId ?? idx}-v-${vIdx}`}>
                          <span>
                            <strong>{res}</strong>
                            {' · '}
                            <span className="wb-num">{at}</span>
                          </span>
                        </li>
                      );
                    })}
                  </ol>
                )}
              </div>
            </div>
            {!readOnly && deliveryId !== null ? (
              <div className={styles.inlineActions}>
                <Link
                  className="wb-btn wb-btn-sm"
                  state={viewerRole !== null ? { deliveryViewerRole: viewerRole } : undefined}
                  to={`/messages?delivery=${encodeURIComponent(deliveryId)}`}
                >
                  打开送核记录
                </Link>
              </div>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

function renderBrowserRunData(
  data: Record<string, unknown>,
  readOnly: boolean,
  sessionId: string | null,
): ReactNode {
  const taskId = typeof data.task_id === 'string' && isSafeBrowserId(data.task_id) ? data.task_id : null;
  const runId = typeof data.run_id === 'string' && isSafeBrowserId(data.run_id) ? data.run_id : null;
  const status = typeof data.status === 'string' ? data.status : '';
  const stateRevision = typeof data.state_revision === 'number' && Number.isSafeInteger(data.state_revision)
    ? data.state_revision : null;
  const resultObj = isRecord(data.result) ? data.result : null;
  const business = typeof resultObj?.business === 'string' ? resultObj.business : null;
  const errorCode = typeof resultObj?.error_code === 'string' ? resultObj.error_code : null;
  const validSessionId =
    sessionId !== null && SAFE_SESSION_ID_PATTERN.test(sessionId) ? sessionId : null;
  const artifacts = Array.isArray(data.artifacts) ? data.artifacts.filter(isRecord) : [];
  const nowMs = Date.now();

  const kpis: Array<{ label: string; value: string }> = [];
  if (status) kpis.push({ label: '运行状态', value: BROWSER_RUN_STATUS_LABELS[status] ?? status });
  if (taskId) kpis.push({ label: '任务编号', value: taskId });
  if (runId) kpis.push({ label: '运行编号', value: runId });
  if (stateRevision !== null) kpis.push({ label: '状态版本', value: fmtNumber(stateRevision) });
  if (business) kpis.push({ label: '业务结果', value: BROWSER_RUN_STATUS_LABELS[business] ?? business });
  if (errorCode) kpis.push({ label: '错误码', value: errorCode });

  return (
    <div className={styles.dataStack}>
      {kpis.length > 0 ? (
        <dl className={styles.kpiGrid}>
          {kpis.map((item) => (
            <div className={styles.kpiBox} key={item.label}>
              <dt>{item.label}</dt>
              <dd className="wb-num">{item.value}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      {artifacts.length === 0 ? (
        <p className={styles.emptyNote}>当前运行暂无可用产物。</p>
      ) : (
        <ul aria-label="浏览器运行产物" className={styles.itemList}>
          {artifacts.map((artifact, idx) => {
            const opaqueRef = typeof artifact.artifact_id === 'string' && isSafeBrowserId(artifact.artifact_id)
              ? artifact.artifact_id : null;
            const kind = typeof artifact.kind === 'string' ? artifact.kind : '';
            const kindLabel = BROWSER_ARTIFACT_KINDS[kind] ?? '产物';
            const mediaType = typeof artifact.media_type === 'string' ? artifact.media_type : null;
            const sizeBytes = typeof artifact.size_bytes === 'number' && Number.isSafeInteger(artifact.size_bytes) && artifact.size_bytes >= 0
              ? artifact.size_bytes : null;
            const expiresAt = typeof artifact.expires_at === 'string' ? artifact.expires_at : null;
            const expiresMs = expiresAt === null ? Number.NaN : parseShanghaiTimestampMs(expiresAt);
            const expired = !Number.isFinite(expiresMs) || expiresMs <= nowMs;
            const availability = typeof artifact.availability === 'string' ? artifact.availability : 'unavailable';
            const mediaAllowed = mediaType !== null && BROWSER_ALLOWED_MEDIA_TYPES.has(mediaType);

            const canFetch =
              !readOnly &&
              status === 'completed' &&
              taskId !== null &&
              runId !== null &&
              opaqueRef !== null &&
              validSessionId !== null &&
              availability === 'available' &&
              !expired &&
              mediaAllowed;

            const artifactHref = canFetch
              ? `/api/v1/browser-runs/${encodeURIComponent(taskId)}/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(opaqueRef)}?session_id=${encodeURIComponent(validSessionId)}`
              : null;

            let unavailableLabel = '暂不可取件';
            if (readOnly) unavailableLabel = '历史记录不提供取件';
            else if (availability === 'expired' || (availability === 'available' && expired)) unavailableLabel = '已过期';
            else if (availability !== 'available') unavailableLabel = '暂不可用';
            else if (status !== 'completed') unavailableLabel = '运行未完成，暂不可取件';
            else if (taskId === null || runId === null || opaqueRef === null || validSessionId === null || !mediaAllowed) {
              unavailableLabel = '缺少有效会话或产物引用，暂不可取件';
            }

            const metaParts: string[] = [];
            if (mediaType) metaParts.push(mediaType);
            if (sizeBytes !== null) metaParts.push(`${fmtNumber(sizeBytes)} 字节`);
            if (expiresAt !== null) {
              const ts = fmtTimestamp(expiresAt);
              if (ts) metaParts.push(`有效期至 ${ts}`);
            }

            return (
              <li className={styles.itemCard} key={opaqueRef ?? idx}>
                <div className={styles.itemHead}>
                  <strong>{kindLabel}</strong>
                  {opaqueRef !== null ? <span className={styles.itemMeta}>{` · ${opaqueRef}`}</span> : null}
                </div>
                {metaParts.length > 0 ? (
                  <div className={styles.itemDetails}>{metaParts.join(' · ')}</div>
                ) : null}
                <div className={styles.inlineActions}>
                  {artifactHref !== null ? (
                    <a
                      className="wb-btn wb-btn-sm"
                      download
                      href={artifactHref}
                      rel="noopener noreferrer"
                    >
                      获取产物
                    </a>
                  ) : (
                    <span className={styles.errorHint}>{unavailableLabel}</span>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

function formatSignedRatioPercent(value: number): string {
  const pct = Math.round(value * 1000) / 10;
  return `${pct > 0 ? '+' : ''}${fmtNumber(pct, 1)}%`;
}

function renderErpData(
  branch: SourceBranchView,
  data: Record<string, unknown>,
): ReactNode {
  const capabilityId = branch.capabilityId;

  if (capabilityId === 'erp.get_task_progress' && isRecord(data.data)) {
    const tp = data.data;
    const kpis: Array<{ label: string; value: string }> = [];
    if (typeof tp.est_month_per_capita === 'number') {
      kpis.push({ label: '本月预估人均', value: `${fmtNumber(tp.est_month_per_capita, 1)} 元` });
    }
    if (typeof tp.est_month_mom_rate === 'number') {
      kpis.push({ label: '预估人均较上月', value: formatSignedRatioPercent(tp.est_month_mom_rate) });
    }
    if (typeof tp.week_daily_per_capita === 'number') {
      kpis.push({ label: '本周日人均', value: `${fmtNumber(tp.week_daily_per_capita, 1)} 元` });
    }
    if (typeof tp.week_daily_wow_rate === 'number') {
      kpis.push({ label: '周日人均较上周', value: formatSignedRatioPercent(tp.week_daily_wow_rate) });
    }
    if (typeof tp.latest_day_output === 'number') {
      kpis.push({ label: '最近出工日产值', value: `${fmtNumber(tp.latest_day_output)} 元` });
    }
    if (typeof tp.month_to_latest_output === 'number') {
      kpis.push({ label: '截至最近出工月产值（全有效）', value: `${fmtNumber(tp.month_to_latest_output)} 元` });
    }
    if (typeof tp.month_min_task_total === 'number') {
      kpis.push({ label: '月确保任务', value: `${fmtNumber(tp.month_min_task_total)} 元` });
    }
    if (typeof tp.month_strive_task_total === 'number') {
      kpis.push({ label: '月争取任务', value: `${fmtNumber(tp.month_strive_task_total)} 元` });
    }
    if (typeof tp.month_progress_rate === 'number') {
      kpis.push({ label: '月任务进度', value: `${fmtNumber(tp.month_progress_rate * 100, 1)}%` });
    }
    if (typeof tp.weekly_actual === 'number') {
      kpis.push({ label: '本周完成', value: `${fmtNumber(tp.weekly_actual)} 元` });
    }
    if (typeof tp.week_task === 'number') {
      kpis.push({ label: '本周任务', value: `${fmtNumber(tp.week_task)} 元` });
    }
    if (typeof tp.weekly_progress_rate === 'number') {
      kpis.push({ label: '周任务进度', value: `${fmtNumber(tp.weekly_progress_rate * 100, 1)}%` });
    }
    if (typeof tp.prev_month_output === 'number') {
      kpis.push({ label: '上月全月（已过账）', value: `${fmtNumber(tp.prev_month_output)} 元` });
    }
    if (kpis.length === 0) return null;
    return (
      <div className={styles.dataStack}>
        <dl className={styles.kpiGrid}>
          {kpis.map((item) => (
            <div className={styles.kpiBox} key={item.label}>
              <dt>{item.label}</dt>
              <dd className="wb-num">{item.value}</dd>
            </div>
          ))}
        </dl>
        {typeof tp.daily_notice === 'string' && tp.daily_notice.trim() ? (
          <p className={styles.subMeta}>{tp.daily_notice.trim()}</p>
        ) : null}
      </div>
    );
  }

  if (capabilityId === 'erp.list_line_progress' && Array.isArray(data.items)) {
    const items = data.items.filter(isRecord);
    if (items.length === 0) {
      return <p className={styles.emptyNote}>当前查询条件暂无产线进度记录。</p>;
    }
    return (
      <div className={styles.tableWrap}>
        <table className={`${styles.table} wb-num`}>
          <thead>
            <tr>
              <th>产线</th>
              <th>人数</th>
              <th>月累计产值</th>
              <th>预估月人均</th>
              <th>达标档次</th>
              <th>责任人</th>
            </tr>
          </thead>
          <tbody>
            {items.map((line, idx) => {
              const tierLabel = typeof line.achieved_tier === 'string'
                ? (ERP_TIER_LABELS[line.achieved_tier] ?? line.achieved_tier)
                : line.est_month_per_capita === null || line.est_month_per_capita === undefined
                  ? '待判定'
                  : line.target_source === 'none'
                    ? '无目标'
                    : '未达标';
              return (
                <tr key={typeof line.line_name === 'string' ? line.line_name : idx}>
                  <td>{typeof line.line_name === 'string' ? line.line_name : '—'}</td>
                  <td>{typeof line.avg_headcount === 'number' ? fmtNumber(line.avg_headcount, 1) : '—'}</td>
                  <td>{typeof line.mtd_output === 'number' ? fmtNumber(line.mtd_output) : '—'}</td>
                  <td>{typeof line.est_month_per_capita === 'number' ? fmtNumber(line.est_month_per_capita, 1) : '—'}</td>
                  <td>{tierLabel}</td>
                  <td>{typeof line.owner_name === 'string' && line.owner_name ? line.owner_name : '—'}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    );
  }

  if (capabilityId === 'erp.list_daily_progress' && Array.isArray(data.items)) {
    const items = data.items.filter(isRecord);
    if (items.length === 0) {
      return <p className={styles.emptyNote}>当前查询条件暂无逐日进度记录。</p>;
    }
    const currentDate = typeof data.current_date === 'string'
      ? data.current_date
      : typeof branch.scope.business_date === 'string'
        ? branch.scope.business_date
        : null;
    return (
      <div className={styles.tableWrap}>
        <table className={`${styles.table} wb-num`}>
          <thead>
            <tr>
              <th>日期</th>
              <th>当日产值</th>
              <th>争取目标</th>
              <th>争取率</th>
              <th>状态</th>
              <th>责任人</th>
            </tr>
          </thead>
          <tbody>
            {items.map((row, idx) => {
              const rawStatus = typeof row.status === 'string' ? row.status : '';
              const workDate = typeof row.work_date === 'string' ? row.work_date : '';
              const statusLabel = rawStatus === 'in_progress' && currentDate !== null && workDate > currentDate
                ? '未来计划日'
                : (ERP_STATUS_LABELS[rawStatus] ?? (rawStatus || '—'));
              return (
                <tr key={workDate || idx}>
                  <td>{typeof row.date_label === 'string' && row.date_label ? row.date_label : (workDate || '—')}</td>
                  <td>{typeof row.actual_output === 'number' ? fmtNumber(row.actual_output) : '—'}</td>
                  <td>{typeof row.daily_strive_target === 'number' ? fmtNumber(row.daily_strive_target) : '—'}</td>
                  <td>{typeof row.strive_rate === 'number' ? `${fmtNumber(row.strive_rate * 100, 1)}%` : '—'}</td>
                  <td>{statusLabel}</td>
                  <td>{typeof row.owners === 'string' && row.owners ? row.owners : '—'}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    );
  }

  if (capabilityId === 'erp.search_stage_targets' && Array.isArray(data.items)) {
    const items = data.items.filter(isRecord);
    const activeCustomers = typeof data.active_customer_initials === 'string' && data.active_customer_initials.trim()
      ? data.active_customer_initials.trim()
      : null;
    return (
      <div className={styles.dataStack}>
        {activeCustomers !== null ? (
          <div className={styles.subMeta}>近 7 天活跃客户（脱敏首字）：{activeCustomers}</div>
        ) : null}
        {renderItemList(items)}
      </div>
    );
  }

  if (capabilityId === 'erp.get_duty') {
    const duty = isRecord(data.duty_leader) ? data.duty_leader : null;
    const deputy = isRecord(data.labor_deputy) ? data.labor_deputy : null;
    const kpis: Array<{ label: string; value: string }> = [];
    if (duty !== null && typeof duty.name === 'string') {
      const dateSuffix = typeof duty.source_date === 'string' && duty.source_date ? `（${duty.source_date}）` : '';
      kpis.push({
        label: typeof duty.role === 'string' && duty.role ? duty.role : '值班领导',
        value: `${duty.name}${dateSuffix}`,
      });
    }
    if (deputy !== null && typeof deputy.name === 'string') {
      const dateSuffix = typeof deputy.source_date === 'string' && deputy.source_date ? `（${deputy.source_date}）` : '';
      kpis.push({
        label: typeof deputy.role === 'string' && deputy.role ? deputy.role : '分管劳务',
        value: `${deputy.name}${dateSuffix}`,
      });
    }
    if (kpis.length === 0) {
      return <p className={styles.emptyNote}>当前暂无值班领导与分管劳务记录。</p>;
    }
    return (
      <dl className={styles.kpiGrid}>
        {kpis.map((item) => (
          <div className={styles.kpiBox} key={item.label}>
            <dt>{item.label}</dt>
            <dd className="wb-num">{item.value}</dd>
          </div>
        ))}
      </dl>
    );
  }

  return null;
}

function renderBranchData(
  branch: SourceBranchView,
  readOnly: boolean,
  sessionId: string | null,
): ReactNode {
  const data = branch.data;
  if (data === null) return null;
  if (readOnly && branch.retention === 'temporary') {
    return null;
  }
  const unit =
    typeof branch.scope.unit === 'string' && branch.scope.unit.trim()
      ? branch.scope.unit.trim()
      : branch.source === 'u8'
        ? '万元'
        : '人';

  if (
    branch.capabilityId === 'files.sheet_intake' ||
    branch.capabilityId === 'files.chat_artifacts'
  ) {
    return renderSheetIntakeData(branch, data, readOnly);
  }
  if (branch.capabilityId === 'files.jobs_status') {
    return renderJobsStatusData(data, readOnly);
  }
  if (branch.capabilityId === 'delivery.records') {
    return renderDeliveryRecordsData(data, readOnly);
  }
  if (
    branch.capabilityId === 'browser_runs.current' ||
    branch.capabilityId === 'browser_runs.artifacts' ||
    branch.source === 'browser_runs'
  ) {
    return renderBrowserRunData(data, readOnly, sessionId);
  }
  if (branch.source === 'erp') {
    const erpView = renderErpData(branch, data);
    if (erpView !== null) return erpView;
  }

  if (Array.isArray(data.candidates)) {
    const candidates = data.candidates.filter(isRecord);
    if (candidates.length > 0) {
      return (
        <div className={styles.dataStack}>
          <span className={styles.subMeta}>候选范围：</span>
          <ul className={styles.tagList}>
            {candidates.map((cand, idx) => (
              <li className={styles.tagChip} key={String(cand.id ?? idx)}>
                <span>{typeof cand.name === 'string' ? cand.name : String(cand.id ?? '')}</span>
                {typeof cand.id === 'string' ? <small className="wb-num">{cand.id}</small> : null}
              </li>
            ))}
          </ul>
        </div>
      );
    }
  }

  if (isRecord(data.counts)) {
    return renderZhywCounts(data, unit);
  }
  if (
    typeof data.fiscal_year === 'string' ||
    isRecord(data.summary) ||
    isRecord(data.total_row)
  ) {
    return renderU8Budget(data, unit);
  }
  if (branch.source === 'tijian') {
    const tijianView = renderTijianData(data);
    if (tijianView !== null) return tijianView;
  }
  if (
    typeof data.external_person_total === 'number' ||
    typeof data.person_in_total === 'number' ||
    typeof data.staff_and_visitor_total === 'number'
  ) {
    return renderMenjinData(data);
  }
  const workView = renderWorkSummary(data);
  if (workView !== null) return workView;

  if (Array.isArray(data.workflows)) {
    return renderItemList(data.workflows.filter(isRecord));
  }
  if (Array.isArray(data.messages)) {
    return renderItemList(data.messages.filter(isRecord));
  }
  if (Array.isArray(data.items)) {
    const items = data.items.filter(isRecord);
    const dailyTotals = Array.isArray(data.daily_totals)
      ? data.daily_totals.filter(isRecord)
      : [];
    const dailyNotice =
      typeof data.message === 'string' && data.message.trim()
        ? data.message.trim()
        : null;
    const services = items.length === 0 && Array.isArray(data.services)
      ? data.services.filter(isRecord)
      : [];
    const summaryKpis: Array<{ label: string; value: string }> = [];
    if (typeof data.active === 'number') summaryKpis.push({ label: '进行中', value: `${fmtNumber(data.active)} 件` });
    if (typeof data.overdue === 'number') summaryKpis.push({ label: '已超期', value: `${fmtNumber(data.overdue)} 件` });
    if (typeof data.due_today === 'number') summaryKpis.push({ label: '今日到期', value: `${fmtNumber(data.due_today)} 件` });
    return (
      <div className={styles.dataStack}>
        {summaryKpis.length > 0 ? (
          <dl className={styles.kpiGrid}>
            {summaryKpis.map((item) => (
              <div className={styles.kpiBox} key={item.label}>
                <dt>{item.label}</dt>
                <dd className="wb-num">{item.value}</dd>
              </div>
            ))}
          </dl>
        ) : null}
        {dailyTotals.length > 0 ? (
          <>
            <span className={styles.subMeta}>按日汇总</span>
            <div className={styles.tableWrap}>
              <table className={`${styles.table} wb-num`}>
                <thead>
                  <tr>
                    <th>日期</th>
                    <th>在册</th>
                    <th>实际在押</th>
                    <th>单位数</th>
                  </tr>
                </thead>
                <tbody>
                  {dailyTotals.map((day, idx) => (
                    <tr key={typeof day.date === 'string' ? day.date : idx}>
                      <td>{typeof day.date === 'string' && day.date.trim() ? day.date : '—'}</td>
                      <td>{typeof day.registered === 'number' ? fmtNumber(day.registered) : '—'}</td>
                      <td>{typeof day.in_custody === 'number' ? fmtNumber(day.in_custody) : '—'}</td>
                      <td>{typeof day.unit_count === 'number' ? fmtNumber(day.unit_count) : '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : null}
        {dailyNotice !== null && (dailyTotals.length > 0 || branch.source === 'zhzx') ? (
          <p className={styles.errorHint}>{dailyNotice}</p>
        ) : null}
        {branch.displayMeta?.fieldObservations !== undefined &&
        branch.displayMeta.fieldObservations.length > 0
          ? renderFieldObservationsTable(branch.displayMeta.fieldObservations)
          : services.length > 0
            ? renderItemList(services)
            : renderItemList(items)}
      </div>
    );
  }
  if (Array.isArray(data.tasks)) {
    return renderItemList(data.tasks.filter(isRecord));
  }

  const kpiPairs: Array<{ key: string; label: string; value: string }> = [];
  for (const [key, val] of Object.entries(data)) {
    if (key === 'next_cursor' || key === 'avatar_file' || key === 'owner_avatar_file') continue;
    if (val === null || typeof val === 'string' || typeof val === 'number' || typeof val === 'boolean') {
      kpiPairs.push({ key, label: ITEM_FIELD_LABELS[key] ?? key, value: formatScalar(key, val) });
    } else if (Array.isArray(val) && val.every((item) => typeof item === 'string') && val.length > 0) {
      kpiPairs.push({ key, label: ITEM_FIELD_LABELS[key] ?? key, value: val.join('、') });
    } else if (isRecord(val)) {
      for (const [subKey, subVal] of Object.entries(val)) {
        if (
          subVal !== null &&
          subVal !== undefined &&
          subVal !== '' &&
          typeof subVal !== 'object'
        ) {
          kpiPairs.push({
            key: `${key}.${subKey}`,
            label: ITEM_FIELD_LABELS[subKey] ?? subKey,
            value: formatScalar(subKey, subVal),
          });
        }
      }
    }
  }
  if (kpiPairs.length > 0) {
    return (
      <dl className={styles.kpiGrid}>
        {kpiPairs.map((pair) => (
          <div className={styles.kpiBox} key={pair.key}>
            <dt>{pair.label}</dt>
            <dd className="wb-num">{pair.value}</dd>
          </div>
        ))}
      </dl>
    );
  }
  return null;
}

export interface MultiSourceBranchContinuationResult {
  readonly status: 'updated' | 'stale' | 'failed';
  readonly message?: string;
}

const INLINE_RECOVERY_ACTION_KINDS = new Set<SourceActionView['kind']>([
  'u8_verify',
  'bind_oa',
  'bind_zhyw',
  'bind_u8',
  'bind_zhzx',
  'connect_emobile',
  'clarify_scope',
]);

export function MultiSourceResultCard({
  result,
  readOnly = false,
  compact = false,
  disabled = false,
  sessionId = null,
  onContinueBranch,
  onClarifyScope,
}: {
  result: MultiSourceResultView;
  readOnly?: boolean;
  compact?: boolean;
  disabled?: boolean;
  sessionId?: string | null;
  onContinueBranch?: (
    branchId: string,
    reference: string,
  ) => Promise<MultiSourceBranchContinuationResult>;
  onClarifyScope?: (branch: SourceBranchView) => void;
}) {
  const authGeneration = useAuthStore((state) => state.generation);
  const queryClient = useQueryClient();
  const [expanded, setExpanded] = useState(false);
  const [u8Modal, setU8Modal] = useState<{
    branchId: string;
    reference: string | null;
  } | null>(null);
  const [u8Busy, setU8Busy] = useState(false);
  const [u8Error, setU8Error] = useState<string | null>(null);
  const [u8Revision, setU8Revision] = useState(0);
  const [busyBranchIds, setBusyBranchIds] = useState<ReadonlySet<string>>(() => new Set());
  const [branchNotices, setBranchNotices] = useState<Record<string, string>>({});
  const clarification = readOnly ? undefined : result.clarification;

  useEffect(() => {
    setU8Modal(null);
    setU8Busy(false);
    setU8Error(null);
  }, [authGeneration]);

  const setBranchBusy = (branchId: string, busy: boolean) => {
    setBusyBranchIds((prev) => {
      const next = new Set(prev);
      if (busy) next.add(branchId);
      else next.delete(branchId);
      return next;
    });
  };

  const runContinuation = async (branchId: string, reference: string) => {
    if (readOnly || disabled || onContinueBranch === undefined || busyBranchIds.has(branchId)) return;
    setBranchBusy(branchId, true);
    setBranchNotices((prev) => {
      const next = { ...prev };
      delete next[branchId];
      return next;
    });
    try {
      const outcome = await onContinueBranch(branchId, reference);
      if (outcome.status === 'stale') {
        setBranchNotices((prev) => ({
          ...prev,
          [branchId]: outcome.message ?? '续查引用已过期或绑定已变更，请重新发起查询。',
        }));
      } else if (outcome.status === 'failed') {
        setBranchNotices((prev) => ({
          ...prev,
          [branchId]: outcome.message ?? '继续查询该来源未完成，请稍后重试或重新提问。',
        }));
      }
    } finally {
      setBranchBusy(branchId, false);
    }
  };

  const handleU8Submit = async (answer: U8CaptchaAnswer) => {
    if (u8Modal === null) return;
    const { branchId, reference } = u8Modal;
    const reqGen = authGeneration;
    setU8Busy(true);
    setU8Error(null);
    try {
      await createDeskU8Session(answer);
      if (useAuthStore.getState().generation !== reqGen) return;
      setU8Modal(null);
      void queryClient.invalidateQueries({ queryKey: deskU8BudgetQueryKey(reqGen) });
      if (reference !== null && onContinueBranch !== undefined) {
        await runContinuation(branchId, reference);
      } else {
        setBranchNotices((prev) => ({
          ...prev,
          [branchId]: '财务会话已验证，请重新发起查询以获取最新预算数据。',
        }));
      }
    } catch (err) {
      if (useAuthStore.getState().generation !== reqGen) return;
      setU8Error(systemEntryErrorMessage(err));
      setU8Revision((v) => v + 1);
    } finally {
      if (useAuthStore.getState().generation === reqGen) {
        setU8Busy(false);
      }
    }
  };

  const renderAction = (branch: SourceBranchView, action: SourceActionView, idx: number): ReactNode => {
    const key = `${branch.id}-${action.kind}-${idx}`;
    const branchBusy = busyBranchIds.has(branch.id);

    if (action.kind === 'u8_verify') {
      return (
        <button
          className="wb-btn wb-btn-primary wb-btn-sm"
          disabled={disabled || branchBusy || u8Busy}
          key={key}
          onClick={() => {
            setU8Error(null);
            setU8Modal({
              branchId: branch.id,
              reference: action.reference,
            });
          }}
          type="button"
        >
          {branchBusy ? '正在继续查询财务…' : action.label}
        </button>
      );
    }
    if (action.kind === 'next_page') {
      if (action.reference === null || onContinueBranch === undefined) return null;
      return (
        <button
          className="wb-btn wb-btn-sm"
          disabled={disabled || branchBusy}
          key={key}
          onClick={() => {
            void runContinuation(branch.id, action.reference!);
          }}
          type="button"
        >
          {branchBusy ? '正在读取下一页…' : action.label}
        </button>
      );
    }
    if (action.kind === 'bind_oa' || action.kind === 'bind_u8') {
      return (
        <Link className="wb-btn wb-btn-sm" key={key} to="/settings/bindings">
          {action.label}
        </Link>
      );
    }
    if (action.kind === 'bind_zhyw' || action.kind === 'bind_zhzx') {
      return (
        <Link className="wb-btn wb-btn-sm" key={key} to="/apps">
          {action.label}
        </Link>
      );
    }
    if (action.kind === 'connect_emobile') {
      return (
        <Link className="wb-btn wb-btn-sm" key={key} to="/messages">
          {action.label}
        </Link>
      );
    }
    if (action.kind === 'clarify_scope') {
      return (
        <button
          className="wb-btn wb-btn-sm"
          disabled={disabled}
          key={key}
          onClick={() => onClarifyScope?.(branch)}
          type="button"
        >
          {action.label}
        </button>
      );
    }
    if (action.kind === 'open_source') {
      const target = resolveOpenSourceTarget(action, branch);
      if (target === null) {
        if (action.destination === 'publish_artifact') {
          return (
            <span className={styles.errorHint} key={key}>
              该对象暂不支持直接发布，不会自动发布或创建副本。
            </span>
          );
        }
        if (
          action.destination === 'im_deliveries' ||
          action.destination === 'desk_memos' ||
          action.destination === 'manage_assistant'
        ) {
          return <span className={styles.errorHint} key={key}>此记录的办理入口不可用，请重新查询。</span>;
        }
        return null;
      }
      if (target.kind === 'download') {
        return (
          <a
            className="wb-btn wb-btn-sm"
            href={target.href}
            key={key}
            rel="noopener noreferrer"
            target="_blank"
          >
            {action.label}
          </a>
        );
      }
      return (
        <Link className="wb-btn wb-btn-sm" key={key} state={target.state} to={target.to}>
          {action.label}
        </Link>
      );
    }
    return null;
  };

  const isSummaryMenjinBranch = (branch: SourceBranchView): boolean =>
    branch.capabilityId === 'menjin.search_access'
    && (!readOnly || branch.retention !== 'temporary');
  const menjinAccessBranches = result.branches.filter(isSummaryMenjinBranch);
  const showMenjinSummary = menjinAccessBranches.length > 0;
  const nonMenjinBranches = showMenjinSummary
    ? result.branches.filter((branch) => !isSummaryMenjinBranch(branch))
    : result.branches;
  const directlyVisibleNormalBranches = getDirectlyVisibleNormalBranches(result);
  const exportableMenjinBranches = directlyVisibleNormalBranches.filter(isSummaryMenjinBranch);
  const isMixedTurn =
    isTemporaryMultiSource(result) && directlyVisibleNormalBranches.length > 0;
  const clarificationTargetBranch =
    clarification?.branchId != null
      ? result.branches.find((branch) => branch.id === clarification.branchId) ?? null
      : null;

  const renderClarificationCallout = (): ReactNode => {
    if (clarification === undefined) return null;
    return (
      <div className={styles.clarificationBox} role="note">
        <div className={styles.clarificationHead}>
          <span className={styles.clarificationTag}>
            {clarificationTargetBranch !== null
              ? `局部补充说明 · 仅针对「${clarificationTargetBranch.target}」`
              : '局部补充说明'}
          </span>
          {directlyVisibleNormalBranches.length > 0 ? (
            <span className={styles.clarificationScopeNote}>
              不影响已完成的正常来源结果
            </span>
          ) : null}
        </div>
        <p className={styles.summary}>{clarification.question}</p>
      </div>
    );
  };

  const renderBranchSection = (branch: SourceBranchView): ReactNode => {
    const scopeParts = formatScopeParts(branch.scope);
    const observedText = fmtTimestamp(branch.observedAt);
    const readText = fmtTimestamp(branch.readAt);
    const errorDetail =
      branch.status !== 'completed' && branch.errorCode !== null
        ? ERROR_CODE_LABELS[branch.errorCode] ?? null
        : null;
    const renderedActions = readOnly
      ? []
      : branch.actions
          .map((action, idx) => renderAction(branch, action, idx))
          .filter((node): node is Exclude<ReactNode, null | undefined | boolean> => Boolean(node));
    const notice = branchNotices[branch.id];
    const renderedData = renderBranchData(branch, readOnly, sessionId);
    const standaloneObservations =
      renderedData === null &&
      branch.displayMeta?.fieldObservations !== undefined &&
      branch.displayMeta.fieldObservations.length > 0 &&
      !(readOnly && branch.retention === 'temporary')
        ? renderFieldObservationsTable(branch.displayMeta.fieldObservations)
        : null;

    return (
      <section
        aria-label={`${SOURCE_LABELS[branch.source] ?? branch.source}：${branch.target}`}
        className={styles.branch}
        data-status={branch.status}
        key={branch.id}
      >
        <header className={styles.branchHead}>
          <span className={styles.sourceTag}>
            {SOURCE_LABELS[branch.source] ?? branch.source}
          </span>
          <h4 className={styles.branchTitle}>{branch.target}</h4>
          <span className={styles.statusTag} data-status={branch.status}>
            {BRANCH_STATUS_LABELS[branch.status]}
          </span>
          {branch.retention === 'temporary' ? (
            <span className={styles.tempTag}>仅当前展示</span>
          ) : null}
        </header>

        {scopeParts.length > 0 || observedText !== null || readText !== null ? (
          <div className={styles.metaLine}>
            {scopeParts.map((part) => (
              <span key={part}>{part}</span>
            ))}
            {observedText !== null ? (
              <span className="wb-num">
                {branch.status === 'stale' ? `快照时点：${observedText}` : `业务观测时点：${observedText}`}
              </span>
            ) : null}
            {readText !== null ? (
              <span className="wb-num">读取时点：{readText}</span>
            ) : null}
          </div>
        ) : null}

        <p className={styles.summary}>{branch.summary}</p>

        {errorDetail !== null && !branch.summary.includes(errorDetail) ? (
          <p className={styles.errorHint}>{errorDetail}</p>
        ) : null}

        {renderedData}
        {standaloneObservations}

        {branch.displayMeta !== undefined && !(readOnly && branch.retention === 'temporary')
          ? renderDisplayMeta(branch.displayMeta)
          : null}

        {branch.coverage !== null ? renderCoverage(branch.coverage) : null}

        {renderedActions.length > 0 ? (
          <div className={styles.actions}>{renderedActions}</div>
        ) : null}

        {notice !== undefined ? (
          <p className={styles.branchNotice} role="status">{notice}</p>
        ) : null}
      </section>
    );
  };

  const sourceNames = [...new Set(
    result.branches.map((branch) => SOURCE_LABELS[branch.source] ?? branch.source),
  )];
  const sourceSummaryLabel = sourceNames.length > 0
    ? `${sourceNames.slice(0, 3).join('、')}${sourceNames.length > 3 ? ` 等 ${sourceNames.length} 类` : ''}（${result.branches.length}）`
    : '';
  const collapsedInlineBranchIds = new Set(
    !expanded && isMixedTurn ? directlyVisibleNormalBranches.map((branch) => branch.id) : [],
  );
  const collapsedRecoveryActions = readOnly || expanded
    ? []
    : result.branches
        .filter((branch) => branch.status === 'blocked' && !collapsedInlineBranchIds.has(branch.id))
        .flatMap((branch) =>
          branch.actions
            .filter((action) => INLINE_RECOVERY_ACTION_KINDS.has(action.kind))
            .map((action, idx) => renderAction(branch, action, idx)),
        )
        .filter((node): node is Exclude<ReactNode, null | undefined | boolean> => Boolean(node));
  const collapsedNotices = expanded
    ? []
    : Object.entries(branchNotices).filter(([branchId]) => !collapsedInlineBranchIds.has(branchId));

  return (
    <div
      className={compact ? `${styles.container} ${styles.compact}` : styles.container}
      data-completion={result.completion}
    >
      {!expanded && isMixedTurn ? (
        <div aria-label="可直接展示的正常来源结果" className={styles.branchList}>
          {directlyVisibleNormalBranches.map(renderBranchSection)}
        </div>
      ) : null}

      {clarification !== undefined ? renderClarificationCallout() : null}

      {result.branches.length === 0 ? (
        clarification === undefined
          ? <p className={styles.emptyNote}>本轮来源均为仅当前展示的受限内容，历史记录中未保存明细。</p>
          : null
      ) : (
        <>
          <button
            aria-expanded={expanded}
            className={styles.sourceToggle}
            data-open={expanded ? 'true' : 'false'}
            onClick={() => setExpanded((open) => !open)}
            type="button"
          >
            <Icon
              className={styles.sourceToggleIcon}
              name="right"
              size={14}
              strokeWidth={2.2}
            />
            <span className={styles.sourceToggleTitle}>数据来源</span>
            {sourceSummaryLabel ? (
              <span className={styles.sourceToggleMeta}>{sourceSummaryLabel}</span>
            ) : null}
            <span className={styles.completionBadge} data-completion={result.completion}>
              {COMPLETION_LABELS[result.completion]}
            </span>
            {result.retention === 'temporary' ? (
              <span className={styles.tempTag}>
                {readOnly ? '明细未保存' : '仅当前展示'}
              </span>
            ) : null}
            <span className={styles.sourceToggleHint}>{expanded ? '收起' : '展开'}</span>
          </button>

          {!expanded && collapsedRecoveryActions.length > 0 ? (
            <div className={styles.actions}>{collapsedRecoveryActions}</div>
          ) : null}

          {!expanded && collapsedNotices.length > 0 ? (
            collapsedNotices.map(([branchId, notice]) => (
              <p className={styles.branchNotice} key={branchId} role="status">{notice}</p>
            ))
          ) : null}

          {expanded ? (
            <>
              {result.retention === 'temporary' ? (
                <div className={styles.header}>
                  <span className={styles.retentionBadge}>
                    {readOnly ? '受限来源明细未保存' : '含仅当前展示来源（不落历史/重登副本）'}
                  </span>
                </div>
              ) : null}
              <div className={styles.branchList}>
                {nonMenjinBranches.map(renderBranchSection)}
                {showMenjinSummary ? (
                  <>
                    <MenjinAccessSummaryTable
                      branches={menjinAccessBranches}
                      exportableBranches={exportableMenjinBranches}
                      readOnly={readOnly}
                    />
                    <details className={styles.rawBranches}>
                      <summary className={styles.rawBranchesSummary}>
                        {readOnly
                          ? `查看各人原始分支（${menjinAccessBranches.length}）`
                          : `查看各人原始分支与翻页（${menjinAccessBranches.length}）`}
                      </summary>
                      <div className={styles.branchList}>
                        {menjinAccessBranches.map(renderBranchSection)}
                      </div>
                    </details>
                  </>
                ) : null}
              </div>
            </>
          ) : null}
        </>
      )}

      {u8Modal !== null && !readOnly ? (
        <U8EntryCaptcha
          busy={u8Busy}
          description="填写下图验证码以刷新本人财务保活会话，验证成功后仅继续读取当前财务分支。"
          error={u8Error}
          onCancel={() => setU8Modal(null)}
          onSubmit={(answer) => {
            void handleU8Submit(answer);
          }}
          revision={u8Revision}
          submitLabel="验证并继续财务查询"
          title="验证财务会话"
        />
      ) : null}
    </div>
  );
}
