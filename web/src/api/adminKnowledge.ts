import { customInstance } from './mutator';

export type KnowledgeEntryKind =
  | 'unit_overview'
  | 'department_profile'
  | 'domain_glossary'
  | 'system_catalog'
  | 'source_lineage';

export type KnowledgeVersionStatus = 'draft' | 'published' | 'archived';

export interface KnowledgeEntry {
  entry_id: string;
  kind: KnowledgeEntryKind;
  title: string;
  content: string;
  departments: string[];
  required_permissions: string[];
}

export interface KnowledgeVersionRecord {
  tenant_id: string;
  version_id: string;
  digest: string;
  status: KnowledgeVersionStatus;
  entries: KnowledgeEntry[];
  created_by: string;
  created_at: string;
  published_at: string | null;
  active: boolean;
}

export interface KnowledgeEntryDiff {
  entry_id: string;
  before: KnowledgeEntry | null;
  after: KnowledgeEntry | null;
}

export interface KnowledgeDiff {
  base_version_id: string | null;
  version_id: string;
  changes: KnowledgeEntryDiff[];
}

export interface AdminKnowledgeDraftRequest {
  entries: KnowledgeEntry[];
}

export const KNOWLEDGE_ENTRY_KIND_ORDER: readonly KnowledgeEntryKind[] = [
  'unit_overview',
  'department_profile',
  'domain_glossary',
  'system_catalog',
  'source_lineage',
];

export const KNOWLEDGE_ENTRY_KIND_LABELS: Record<KnowledgeEntryKind, string> = {
  unit_overview: '单位概况',
  department_profile: '部门职责',
  domain_glossary: '业务术语',
  system_catalog: '系统目录',
  source_lineage: '数据口径来源',
};

export const KNOWLEDGE_IDENTIFIER_PATTERN = /^[\w.-]{1,96}$/;

/** 查询当前租户的全部业务知识库版本（按创建时间倒序）。 */
export function listKnowledgeVersions(
  signal?: AbortSignal,
): Promise<KnowledgeVersionRecord[]> {
  return customInstance<KnowledgeVersionRecord[]>({
    url: '/api/v1/admin/knowledge/versions',
    method: 'GET',
    signal,
  });
}

/** 创建新的业务知识库草稿版本（至少 1 条、最多 500 条声明式知识）。 */
export function createKnowledgeDraft(
  payload: AdminKnowledgeDraftRequest,
): Promise<KnowledgeVersionRecord> {
  return customInstance<KnowledgeVersionRecord>({
    url: '/api/v1/admin/knowledge/versions',
    method: 'POST',
    data: payload,
  });
}

/** 预览指定版本与基准版本的条目差异；未传 baseVersionId 时后端默认对比当前生效版本。 */
export function previewKnowledgeDiff(
  versionId: string,
  baseVersionId?: string | null,
  signal?: AbortSignal,
): Promise<KnowledgeDiff> {
  const trimmedBase = baseVersionId?.trim() || undefined;
  return customInstance<KnowledgeDiff>({
    url: `/api/v1/admin/knowledge/versions/${encodeURIComponent(versionId)}/diff`,
    method: 'GET',
    params: trimmedBase ? { base_version_id: trimmedBase } : undefined,
    signal,
  });
}

/** 将草稿版本发布并切换为当前生效版本。 */
export function publishKnowledgeVersion(
  versionId: string,
): Promise<KnowledgeVersionRecord> {
  return customInstance<KnowledgeVersionRecord>({
    url: `/api/v1/admin/knowledge/versions/${encodeURIComponent(versionId)}/publish`,
    method: 'POST',
  });
}

/** 将当前生效版本回退至指定历史已发布版本。 */
export function rollbackKnowledgeVersion(
  versionId: string,
): Promise<KnowledgeVersionRecord> {
  return customInstance<KnowledgeVersionRecord>({
    url: `/api/v1/admin/knowledge/versions/${encodeURIComponent(versionId)}/rollback`,
    method: 'POST',
  });
}
