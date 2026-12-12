/** 功能状态在列表、面板里的同一套显示与错误文案提取。 */

import { ApiError } from '../../api/mutator';
import type { SkillListItem } from '../../api/userSkills';

export const STATE_TAG: Record<SkillListItem['state'], { label: string; color: string }> = {
  usable: { label: '可用', color: 'green' },
  paused: { label: '已暂停', color: 'orange' },
  disabled: { label: '已停用', color: 'default' },
};

/** 优先透出后端 detail.message，未携带业务文案时回落到清晰中文提示。 */
export function skillErrorText(error: unknown): string {
  if (error instanceof ApiError && error.message && !error.code.startsWith('http_')) {
    return error.message;
  }
  if (error instanceof ApiError) {
    if (error.status === 404) return '该功能已取消分享或已下架，请刷新后查看。';
    if (error.status === 409) return '该功能状态或版本已更新，请刷新后重试。';
  }
  return '操作没有成功，请稍后再试。';
}
