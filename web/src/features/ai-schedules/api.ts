import { customInstance } from '../../api/mutator';

const BASE = '/api/v1/ai-schedules';

export type Frequency = 'daily' | 'weekly';
export type TargetType = 'work_dispatch_progress' | 'zhzx_duty_status' | 'user_skill';
export type RemindCondition = 'on_issue' | 'always';
export type RunTriggerSource = 'scheduled' | 'manual';
export type RunStatus =
  | 'queued'
  | 'running'
  | 'ok'
  | 'issue_detected'
  | 'credential_invalid'
  | 'failed'
  | 'cancelled';
export type InAppStatus = 'not_needed' | 'delivered' | 'acknowledged';
export type IMStatus =
  | 'not_needed'
  | 'sending'
  | 'sent'
  | 'failed'
  | 'skipped_unconfigured'
  | 'unknown';

export interface UserSkillFormProperty {
  type?: string;
  enum?: unknown[];
  description?: string;
  minimum?: number;
  maximum?: number;
  minLength?: number;
  maxLength?: number;
  minItems?: number;
  maxItems?: number;
  items?: UserSkillFormProperty;
  pattern?: string;
  format?: string;
}

export interface UserSkillFormSpec {
  schema: {
    type?: string;
    properties?: Record<string, UserSkillFormProperty>;
    required?: string[];
  };
  labels: Record<string, string>;
}

export interface UserSkillOption {
  skill_id: string;
  name: string;
  purpose: string;
  current_version: number;
  form: UserSkillFormSpec;
}

export interface IMRecipientOption {
  ai_user_id: string;
  display_name: string;
  is_self: boolean;
}

export interface AIScheduleOptionsResponse {
  user_skills: UserSkillOption[];
  zhzx_available: boolean;
  im_available: boolean;
  im_recipients: IMRecipientOption[];
}

export interface AIScheduleRunView {
  run_id: string;
  schedule_id: string;
  schedule_name: string | null;
  trigger_source: RunTriggerSource;
  window_key: string;
  scheduled_for: string | null;
  data_date: string | null;
  status: RunStatus;
  summary: string;
  metrics: Record<string, unknown>;
  error_code: string | null;
  in_app_status: InAppStatus;
  im_status: IMStatus;
  im_remote_message_id: string | null;
  im_error_code: string | null;
  acknowledged_at: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface AIScheduleView {
  schedule_id: string;
  name: string;
  enabled: boolean;
  frequency: Frequency;
  weekdays: number[];
  run_time: string;
  next_run_at: string | null;
  target_type: TargetType;
  target_config: Record<string, unknown>;
  remind_condition: RemindCondition;
  notify_in_app: boolean;
  notify_im: boolean;
  im_recipient_ai_user_id: string | null;
  im_recipient_display_name: string | null;
  action_confirmed_at: string;
  created_at: string;
  updated_at: string;
  latest_run: AIScheduleRunView | null;
}

export interface AIScheduleWriteRequest {
  name: string;
  enabled: boolean;
  frequency: Frequency;
  weekdays: number[];
  run_time: string;
  target_type: TargetType;
  target_config: Record<string, unknown>;
  remind_condition: RemindCondition;
  notify_in_app: boolean;
  notify_im: boolean;
  im_recipient_ai_user_id: string | null;
  action_confirmed: true;
}

export function getScheduleOptions(signal?: AbortSignal): Promise<AIScheduleOptionsResponse> {
  return customInstance({ url: `${BASE}/options`, method: 'GET', signal });
}

export function listSchedules(signal?: AbortSignal): Promise<{ items: AIScheduleView[] }> {
  return customInstance({ url: BASE, method: 'GET', signal });
}

export function createSchedule(body: AIScheduleWriteRequest): Promise<AIScheduleView> {
  return customInstance({ url: BASE, method: 'POST', data: body });
}

export function updateSchedule(
  scheduleId: string,
  body: AIScheduleWriteRequest,
): Promise<AIScheduleView> {
  return customInstance({
    url: `${BASE}/${encodeURIComponent(scheduleId)}`,
    method: 'PATCH',
    data: body,
  });
}

export function toggleSchedule(scheduleId: string, enabled: boolean): Promise<AIScheduleView> {
  return customInstance({
    url: `${BASE}/${encodeURIComponent(scheduleId)}/toggle`,
    method: 'POST',
    data: { enabled },
  });
}

export function deleteSchedule(scheduleId: string): Promise<null> {
  return customInstance({
    url: `${BASE}/${encodeURIComponent(scheduleId)}`,
    method: 'DELETE',
  });
}

export function runScheduleNow(
  scheduleId: string,
  idempotencyKey: string,
): Promise<AIScheduleRunView> {
  return customInstance({
    url: `${BASE}/${encodeURIComponent(scheduleId)}/run-now`,
    method: 'POST',
    headers: { 'Idempotency-Key': idempotencyKey },
  });
}

export function listScheduleRuns(
  scheduleId: string,
  limit = 20,
  signal?: AbortSignal,
): Promise<{ items: AIScheduleRunView[] }> {
  return customInstance({
    url: `${BASE}/${encodeURIComponent(scheduleId)}/runs`,
    method: 'GET',
    params: { limit },
    signal,
  });
}

export function listScheduleNotifications(
  signal?: AbortSignal,
): Promise<{ items: AIScheduleRunView[] }> {
  return customInstance({ url: `${BASE}/notifications`, method: 'GET', signal });
}

export function ackScheduleRun(runId: string): Promise<AIScheduleRunView> {
  return customInstance({
    url: `${BASE}/runs/${encodeURIComponent(runId)}/ack`,
    method: 'POST',
  });
}

export function isRunInFlight(run: AIScheduleRunView | null | undefined): boolean {
  if (run == null) return false;
  return run.status === 'queued' || run.status === 'running' || run.im_status === 'sending';
}

export function isRunBlockingDelete(run: AIScheduleRunView | null | undefined): boolean {
  if (run == null) return false;
  return run.status === 'running' || run.im_status === 'sending';
}
