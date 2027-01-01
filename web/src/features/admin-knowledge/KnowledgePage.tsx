import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App as AntApp, Button, Drawer, Input, Modal, Select, Spin } from 'antd';
import {
  KNOWLEDGE_ENTRY_KIND_LABELS,
  KNOWLEDGE_ENTRY_KIND_ORDER,
  KNOWLEDGE_IDENTIFIER_MAX_LENGTH,
  createKnowledgeDraft,
  listKnowledgeVersions,
  previewKnowledgeDiff,
  publishKnowledgeVersion,
  rollbackKnowledgeVersion,
} from '../../api/adminKnowledge';
import type {
  KnowledgeEntry,
  KnowledgeEntryDiff,
  KnowledgeEntryKind,
  KnowledgeVersionRecord,
  KnowledgeVersionStatus,
} from '../../api/adminKnowledge';
import { ApiError } from '../../api/mutator';
import { useIdentityUnconfirmed } from '../../app/identity';
import { Icon } from '../../shared/ui/Icon';
import { PageFrame } from '../../shared/ui/PageFrame';
import { useAuthStore } from '../../stores/authStore';
import styles from './KnowledgePage.module.css';

const { TextArea } = Input;

type StatusTone = 'ok' | 'info' | 'warn' | 'hot' | 'mute';

interface DraftEntryRow {
  localKey: string;
  entry_id: string;
  kind: KnowledgeEntryKind;
  title: string;
  content: string;
  departmentsText: string;
  permissionsText: string;
}

const VERSION_STATUS_META: Record<KnowledgeVersionStatus, { label: string; tone: StatusTone }> = {
  draft: { label: '草稿', tone: 'info' },
  published: { label: '已发布', tone: 'ok' },
  archived: { label: '已归档', tone: 'mute' },
};

const KIND_OPTIONS = KNOWLEDGE_ENTRY_KIND_ORDER.map((kind) => ({
  value: kind,
  label: `${KNOWLEDGE_ENTRY_KIND_LABELS[kind]}（${kind}）`,
}));

const EMPTY_VERSIONS: KnowledgeVersionRecord[] = [];

const KNOWLEDGE_ERROR_LABELS: Record<string, string> = {
  role_not_allowed: '当前账号缺少业务知识库管理权限，请联系系统管理员授权。',
  evidence_unavailable: '业务知识库存储服务暂未配置或不可用，请稍后重试。',
  admin_registry_unavailable: '管理端服务暂不可用，请稍后重试。',
  invalid_evidence_request:
    '知识条目或版本状态未通过服务端校验（请检查条目编号格式与唯一性、是否包含路由/公式/统计数字或敏感词，以及版本状态是否允许当前操作）。',
  identity_changed: '当前登录身份已变化，请刷新页面后重试。',
  authentication_required: '登录状态已失效，请重新登录。',
};

let draftKeySeq = 1;

function nextLocalKey(): string {
  draftKeySeq += 1;
  return `kb-draft-${draftKeySeq}`;
}

function pad2(value: number): string {
  return String(value).padStart(2, '0');
}

function formatDateTime(iso: string | null): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
}

function shortId(value: string, length = 12): string {
  if (value.length <= length) return value;
  return `${value.slice(0, length)}…`;
}

function isForbiddenError(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 403;
}

function describeKnowledgeError(error: unknown): { summary: string; raw: string } {
  if (error instanceof ApiError) {
    if (error.status === 422 && error.code === 'http_422') {
      return {
        summary: KNOWLEDGE_ERROR_LABELS.invalid_evidence_request!,
        raw: `${error.code}: ${error.message}`,
      };
    }
    return {
      summary: KNOWLEDGE_ERROR_LABELS[error.code] ?? '请求失败，请结合错误码排查或稍后重试。',
      raw: `${error.code}: ${error.message}`,
    };
  }
  if (error instanceof Error) {
    return { summary: '请求发生异常，请稍后重试。', raw: error.message };
  }
  return { summary: '请求发生未知错误，请稍后重试。', raw: 'unknown_error: 请求失败' };
}

function createBlankDraftRow(): DraftEntryRow {
  return {
    localKey: nextLocalKey(),
    entry_id: '',
    kind: 'unit_overview',
    title: '',
    content: '',
    departmentsText: '',
    permissionsText: '',
  };
}

function toDraftRows(entries: readonly KnowledgeEntry[]): DraftEntryRow[] {
  if (entries.length === 0) return [createBlankDraftRow()];
  return entries.map((entry) => ({
    localKey: nextLocalKey(),
    entry_id: entry.entry_id,
    kind: entry.kind,
    title: entry.title,
    content: entry.content,
    departmentsText: entry.departments.join(', '),
    permissionsText: entry.required_permissions.join(', '),
  }));
}

function parseIdentifiers(text: string): string[] {
  const tokens = text
    .split(/[\n,，]+/)
    .map((part) => part.trim())
    .filter((part) => part.length > 0);
  return Array.from(new Set(tokens));
}

function validateAndBuildEntries(
  rows: readonly DraftEntryRow[],
): { entries: KnowledgeEntry[] } | { errors: string[] } {
  const errors: string[] = [];
  if (rows.length === 0) {
    return { errors: ['至少需要包含 1 条业务知识条目。'] };
  }
  if (rows.length > 500) {
    return { errors: ['单次草稿最多支持 500 条业务知识条目。'] };
  }
  const seenIds = new Set<string>();
  const entries: KnowledgeEntry[] = [];

  rows.forEach((row, index) => {
    const label = `第 ${index + 1} 条`;
    const entryId = row.entry_id.trim();
    const title = row.title.trim();
    const content = row.content.trim();
    const departments = parseIdentifiers(row.departmentsText);
    const permissions = parseIdentifiers(row.permissionsText);

    if (!entryId) {
      errors.push(`${label}：条目编号（entry_id）不能为空。`);
    } else if (entryId.length > KNOWLEDGE_IDENTIFIER_MAX_LENGTH) {
      errors.push(
        `${label}：条目编号 "${entryId}" 长度不能超过 ${KNOWLEDGE_IDENTIFIER_MAX_LENGTH} 个字符。`,
      );
    } else if (seenIds.has(entryId)) {
      errors.push(`${label}：条目编号 "${entryId}" 与其他条目重复。`);
    } else {
      seenIds.add(entryId);
    }

    if (!title) {
      errors.push(`${label}：标题不能为空。`);
    } else if (title.length > 128) {
      errors.push(`${label}：标题不能超过 128 个字符。`);
    }

    if (content.length > 2000) {
      errors.push(`${label}：内容不能超过 2000 个字符。`);
    } else if (!content && row.kind !== 'department_profile') {
      errors.push(`${label}：类型为「${KNOWLEDGE_ENTRY_KIND_LABELS[row.kind]}」时内容不能为空。`);
    }

    for (const dept of departments) {
      if (dept.length > KNOWLEDGE_IDENTIFIER_MAX_LENGTH) {
        errors.push(
          `${label}：部门标识 "${dept}" 长度不能超过 ${KNOWLEDGE_IDENTIFIER_MAX_LENGTH} 个字符。`,
        );
      }
    }
    for (const perm of permissions) {
      if (perm.length > KNOWLEDGE_IDENTIFIER_MAX_LENGTH) {
        errors.push(
          `${label}：权限标识 "${perm}" 长度不能超过 ${KNOWLEDGE_IDENTIFIER_MAX_LENGTH} 个字符。`,
        );
      }
    }

    entries.push({
      entry_id: entryId,
      kind: row.kind,
      title,
      content,
      departments,
      required_permissions: permissions,
    });
  });

  if (errors.length > 0) {
    return { errors };
  }
  return { entries };
}

function classifyDiffChange(change: KnowledgeEntryDiff): 'added' | 'removed' | 'modified' {
  if (change.before === null) return 'added';
  if (change.after === null) return 'removed';
  return 'modified';
}

function renderDiffEntrySide(entry: KnowledgeEntry | null, label: string, side: 'before' | 'after') {
  return (
    <div className={styles.diffColumn} data-side={side}>
      <span className={styles.diffColumnLabel}>{label}</span>
      {entry === null ? (
        <span className={styles.draftFieldHint}>无此条目</span>
      ) : (
        <>
          <div className={styles.diffFieldLine}>
            <span className={styles.diffFieldKey}>类型：</span>
            {KNOWLEDGE_ENTRY_KIND_LABELS[entry.kind]}（{entry.kind}）
          </div>
          <div className={styles.diffFieldLine}>
            <span className={styles.diffFieldKey}>标题：</span>
            {entry.title}
          </div>
          <div className={styles.diffFieldLine}>
            <span className={styles.diffFieldKey}>内容：</span>
            {entry.content || '（空）'}
          </div>
          <div className={styles.diffFieldLine}>
            <span className={styles.diffFieldKey}>可见部门：</span>
            {entry.departments.length > 0 ? entry.departments.join(', ') : '全部部门'}
          </div>
          <div className={styles.diffFieldLine}>
            <span className={styles.diffFieldKey}>所需权限：</span>
            {entry.required_permissions.length > 0 ? entry.required_permissions.join(', ') : '无额外限制'}
          </div>
        </>
      )}
    </div>
  );
}

export default function KnowledgePage() {
  const generation = useAuthStore((state) => state.generation);
  const paused = useIdentityUnconfirmed();
  const queryClient = useQueryClient();
  const { message } = AntApp.useApp();

  const [selectedVersionId, setSelectedVersionId] = useState<string | null>(null);
  const [kindFilter, setKindFilter] = useState<KnowledgeEntryKind | 'all'>('all');
  const [writeForbiddenNotice, setWriteForbiddenNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<{ summary: string; raw: string } | null>(null);

  // 草稿编辑抽屉状态
  const [draftDrawerOpen, setDraftDrawerOpen] = useState(false);
  const [draftRows, setDraftRows] = useState<DraftEntryRow[]>([createBlankDraftRow()]);
  const [draftSourceLabel, setDraftSourceLabel] = useState<string>('空白草稿');
  const [draftValidationErrors, setDraftValidationErrors] = useState<string[]>([]);
  const [draftSubmitError, setDraftSubmitError] = useState<{ summary: string; raw: string } | null>(null);

  // 差异预览弹窗状态
  const [diffOpen, setDiffOpen] = useState(false);
  const [diffTargetVersionId, setDiffTargetVersionId] = useState<string | null>(null);
  const [diffBaseVersionId, setDiffBaseVersionId] = useState<string | undefined>(undefined);

  // 发布 / 回退二次确认弹窗状态
  const [confirmAction, setConfirmAction] = useState<{
    mode: 'publish' | 'rollback';
    version: KnowledgeVersionRecord;
  } | null>(null);

  const versionsQueryKey = useMemo(
    () => ['admin', 'knowledge', generation, 'versions'] as const,
    [generation],
  );

  useEffect(() => {
    if (!paused) return;
    setDraftDrawerOpen(false);
    setDiffOpen(false);
    setConfirmAction(null);
    void queryClient.cancelQueries({ queryKey: ['admin', 'knowledge', generation] });
  }, [generation, paused, queryClient]);

  const versionsQuery = useQuery({
    queryKey: versionsQueryKey,
    queryFn: ({ signal }) => listKnowledgeVersions(signal),
    enabled: !paused,
    refetchOnWindowFocus: false,
  });

  const versions =
    !paused && versionsQuery.isSuccess ? (versionsQuery.data ?? EMPTY_VERSIONS) : EMPTY_VERSIONS;

  const activeVersion = useMemo(
    () => versions.find((item) => item.active) ?? null,
    [versions],
  );

  const selectedVersion = useMemo(() => {
    if (versions.length === 0) return null;
    if (selectedVersionId) {
      const matched = versions.find((item) => item.version_id === selectedVersionId);
      if (matched) return matched;
    }
    return activeVersion ?? versions[0] ?? null;
  }, [activeVersion, selectedVersionId, versions]);

  const diffQuery = useQuery({
    queryKey: ['admin', 'knowledge', generation, 'diff', diffTargetVersionId, diffBaseVersionId ?? 'active'],
    queryFn: ({ signal }) => previewKnowledgeDiff(diffTargetVersionId!, diffBaseVersionId, signal),
    enabled: !paused && diffOpen && diffTargetVersionId !== null,
    refetchOnWindowFocus: false,
  });

  const handleWriteError = (error: unknown, isDraftSubmit = false) => {
    const info = describeKnowledgeError(error);
    if (isForbiddenError(error)) {
      setWriteForbiddenNotice(
        '当前账号没有业务知识库写入/发布权限（403），页面已保持只读，您仍可查看各版本条目或对比差异。',
      );
    }
    if (isDraftSubmit) {
      setDraftSubmitError(info);
    } else {
      setActionError(info);
    }
    void message.error(info.summary);
  };

  const createDraftMutation = useMutation({
    mutationFn: createKnowledgeDraft,
    onSuccess: async (created) => {
      setDraftDrawerOpen(false);
      setDraftValidationErrors([]);
      setDraftSubmitError(null);
      setActionError(null);
      setSelectedVersionId(created.version_id);
      await queryClient.invalidateQueries({ queryKey: versionsQueryKey });
      void message.success(`已创建草稿版本 ${shortId(created.version_id, 10)}，可对比差异后发布生效。`);
    },
    onError: (error) => handleWriteError(error, true),
  });

  const publishMutation = useMutation({
    mutationFn: (versionId: string) => publishKnowledgeVersion(versionId),
    onSuccess: async (published) => {
      setConfirmAction(null);
      setActionError(null);
      setSelectedVersionId(published.version_id);
      await queryClient.invalidateQueries({ queryKey: versionsQueryKey });
      void message.success(`版本 ${shortId(published.version_id, 10)} 已发布为当前生效版本。`);
    },
    onError: (error) => {
      setConfirmAction(null);
      handleWriteError(error);
    },
  });

  const rollbackMutation = useMutation({
    mutationFn: (versionId: string) => rollbackKnowledgeVersion(versionId),
    onSuccess: async (rolledBack) => {
      setConfirmAction(null);
      setActionError(null);
      setSelectedVersionId(rolledBack.version_id);
      await queryClient.invalidateQueries({ queryKey: versionsQueryKey });
      void message.success(`已将当前生效版本回退至 ${shortId(rolledBack.version_id, 10)}。`);
    },
    onError: (error) => {
      setConfirmAction(null);
      handleWriteError(error);
    },
  });

  const openDraftEditor = (sourceVersion: KnowledgeVersionRecord | null) => {
    setDraftValidationErrors([]);
    setDraftSubmitError(null);
    if (sourceVersion) {
      setDraftRows(toDraftRows(sourceVersion.entries));
      setDraftSourceLabel(
        `${sourceVersion.active ? '当前生效版本' : '历史版本'} ${shortId(sourceVersion.version_id, 10)}`,
      );
    } else {
      setDraftRows([createBlankDraftRow()]);
      setDraftSourceLabel('空白草稿');
    }
    setDraftDrawerOpen(true);
  };

  const handleLoadBaseIntoDraft = (baseId: string) => {
    if (baseId === '__blank__') {
      setDraftRows([createBlankDraftRow()]);
      setDraftSourceLabel('空白草稿');
      setDraftValidationErrors([]);
      return;
    }
    const matched = versions.find((item) => item.version_id === baseId);
    if (!matched) return;
    setDraftRows(toDraftRows(matched.entries));
    setDraftSourceLabel(
      `${matched.active ? '当前生效版本' : '历史版本'} ${shortId(matched.version_id, 10)}`,
    );
    setDraftValidationErrors([]);
  };

  const updateDraftRow = (localKey: string, patch: Partial<DraftEntryRow>) => {
    setDraftRows((current) =>
      current.map((row) => (row.localKey === localKey ? { ...row, ...patch } : row)),
    );
  };

  const duplicateDraftRow = (row: DraftEntryRow) => {
    setDraftRows((current) => [
      ...current,
      {
        ...row,
        localKey: nextLocalKey(),
        entry_id: row.entry_id ? `${row.entry_id}_copy` : '',
      },
    ]);
  };

  const removeDraftRow = (localKey: string) => {
    setDraftRows((current) => (current.length <= 1 ? current : current.filter((item) => item.localKey !== localKey)));
  };

  const handleSubmitDraft = () => {
    if (writeForbiddenNotice !== null) return;
    setDraftSubmitError(null);
    const result = validateAndBuildEntries(draftRows);
    if ('errors' in result) {
      setDraftValidationErrors(result.errors);
      return;
    }
    setDraftValidationErrors([]);
    createDraftMutation.mutate({ entries: result.entries });
  };

  const openDiffPreview = (version: KnowledgeVersionRecord) => {
    setDiffTargetVersionId(version.version_id);
    setDiffBaseVersionId(undefined);
    setDiffOpen(true);
  };

  const stats = useMemo(() => {
    let drafts = 0;
    let published = 0;
    for (const item of versions) {
      if (item.status === 'draft') drafts += 1;
      else if (item.status === 'published') published += 1;
    }
    return { drafts, published };
  }, [versions]);

  const kindCounts = useMemo(() => {
    const counts: Record<KnowledgeEntryKind, number> = {
      unit_overview: 0,
      department_profile: 0,
      domain_glossary: 0,
      system_catalog: 0,
      source_lineage: 0,
    };
    if (!selectedVersion) return counts;
    for (const entry of selectedVersion.entries) {
      counts[entry.kind] += 1;
    }
    return counts;
  }, [selectedVersion]);

  const visibleEntries = useMemo(() => {
    if (!selectedVersion) return [];
    if (kindFilter === 'all') return selectedVersion.entries;
    return selectedVersion.entries.filter((entry) => entry.kind === kindFilter);
  }, [kindFilter, selectedVersion]);

  const diffSummary = useMemo(() => {
    const changes = diffQuery.data?.changes ?? [];
    let added = 0;
    let modified = 0;
    let removed = 0;
    for (const change of changes) {
      const kind = classifyDiffChange(change);
      if (kind === 'added') added += 1;
      else if (kind === 'removed') removed += 1;
      else modified += 1;
    }
    return { total: changes.length, added, modified, removed };
  }, [diffQuery.data]);

  const listForbidden = isForbiddenError(versionsQuery.error);
  const isReadOnly = writeForbiddenNotice !== null;
  const listErrorInfo = versionsQuery.error ? describeKnowledgeError(versionsQuery.error) : null;
  const diffErrorInfo = diffQuery.error ? describeKnowledgeError(diffQuery.error) : null;

  const baseVersionOptions = useMemo(() => {
    const options: Array<{ value: string; label: string }> = [
      {
        value: '__active__',
        label: activeVersion
          ? `当前生效版本（${shortId(activeVersion.version_id, 10)}）`
          : '当前生效版本（当前无生效版本）',
      },
    ];
    for (const version of versions) {
      if (version.version_id === diffTargetVersionId) continue;
      options.push({
        value: version.version_id,
        label: `${shortId(version.version_id, 10)} · ${VERSION_STATUS_META[version.status].label}${version.active ? '（当前生效）' : ''} · ${formatDateTime(version.created_at)}`,
      });
    }
    return options;
  }, [activeVersion, diffTargetVersionId, versions]);

  return (
    <PageFrame
      actions={
        <div className={styles.headerActions}>
          <Button
            disabled={paused || listForbidden || isReadOnly}
            icon={<Icon name="plus" size={15} />}
            onClick={() => openDraftEditor(activeVersion ?? selectedVersion)}
            type="primary"
          >
            新建草稿
          </Button>
          <Button
            disabled={paused}
            icon={<Icon name="retry" size={15} />}
            loading={versionsQuery.isFetching}
            onClick={() => void versionsQuery.refetch()}
          >
            刷新
          </Button>
        </div>
      }
      title="业务知识库"
    >
      <div className={styles.page}>
        <p className={styles.subtitle}>
          管理本单位版本化的声明式业务知识（单位概况、部门职责、业务术语、系统目录、数据口径来源）。所有变更通过新建草稿、差异预览后发布生效，并支持一键回退至历史已发布版本。
        </p>

        {paused ? (
          <div className={styles.identityNotice} role="status">
            正在核对登录身份，确认后再加载业务知识库。
          </div>
        ) : listErrorInfo ? (
          <Alert
            action={
              <Button onClick={() => void versionsQuery.refetch()} size="small">
                重试
              </Button>
            }
            description={
              <div className={styles.errorBox}>
                <span>{listErrorInfo.summary}</span>
                <code className={styles.errorCodeLine}>{listErrorInfo.raw}</code>
              </div>
            }
            showIcon
            title={listForbidden ? '无权限访问业务知识库' : '业务知识库加载失败'}
            type="error"
          />
        ) : (
          <>
            {writeForbiddenNotice ? (
              <Alert
                description={writeForbiddenNotice}
                showIcon
                title="当前账号为只读模式"
                type="warning"
              />
            ) : null}

            {actionError ? (
              <Alert
                closable
                description={
                  <div className={styles.errorBox}>
                    <span>{actionError.summary}</span>
                    <code className={styles.errorCodeLine}>{actionError.raw}</code>
                  </div>
                }
                onClose={() => setActionError(null)}
                showIcon
                title="操作未完成"
                type="error"
              />
            ) : null}

            {/* 顶部概览状态条 */}
            <section aria-label="知识库版本概览" className={styles.statsStrip}>
              <div className={styles.statItem}>
                <span className={styles.statLabel}>当前生效版本</span>
                <strong
                  className={styles.statValue}
                  data-tone={activeVersion ? 'ok' : undefined}
                >
                  {activeVersion ? shortId(activeVersion.version_id, 10) : '未发布'}
                </strong>
                <span className={styles.statSub}>
                  {activeVersion
                    ? `发布于 ${formatDateTime(activeVersion.published_at)}`
                    : '发布草稿后开始对本单位生效'}
                </span>
              </div>

              <div className={styles.statItem}>
                <span className={styles.statLabel}>生效知识条目</span>
                <strong className={`${styles.statValue} wb-num`}>
                  {activeVersion ? activeVersion.entries.length : 0}
                </strong>
                <span className={styles.statSub}>
                  {activeVersion ? `摘要 ${shortId(activeVersion.digest, 12)}` : '暂无生效条目'}
                </span>
              </div>

              <div className={styles.statItem}>
                <span className={styles.statLabel}>版本总数</span>
                <strong className={`${styles.statValue} wb-num`}>{versions.length}</strong>
                <span className={styles.statSub}>
                  已发布 {stats.published} 个 · 草稿 {stats.drafts} 个
                </span>
              </div>

              <div className={styles.statItem}>
                <span className={styles.statLabel}>待发布草稿</span>
                <strong
                  className={`${styles.statValue} wb-num`}
                  data-tone={stats.drafts > 0 ? 'info' : undefined}
                >
                  {stats.drafts}
                </strong>
                <span className={styles.statSub}>草稿经差异核对后可发布替换生效指针</span>
              </div>
            </section>

            {versionsQuery.isLoading ? (
              <div className={styles.panelCard}>
                <div className={styles.loadingBox} role="status">
                  <Spin />
                  <span>正在加载业务知识库版本…</span>
                </div>
              </div>
            ) : versions.length === 0 ? (
              <section className={styles.panelCard}>
                <div className={styles.emptyBox}>
                  <div aria-hidden="true" className={styles.emptyIconWrap}>
                    <Icon name="folder" size={22} />
                  </div>
                  <h2 className={styles.emptyTitle}>尚未创建任何业务知识库版本</h2>
                  <p className={styles.emptyDesc}>
                    您可以先创建首份声明式知识草稿（涵盖单位概况、部门职责、业务术语、系统目录与数据口径来源），核对无误后发布生效。
                  </p>
                  <Button
                    disabled={paused || listForbidden || isReadOnly}
                    icon={<Icon name="plus" size={15} />}
                    onClick={() => openDraftEditor(null)}
                    type="primary"
                  >
                    创建首个草稿
                  </Button>
                </div>
              </section>
            ) : (
              <div className={styles.workspace}>
                {/* 左侧：版本列表 */}
                <section aria-label="知识库版本列表" className={styles.panelCard}>
                  <div className={styles.panelHead}>
                    <div className={styles.panelTitleGroup}>
                      <h2 className={styles.panelTitle}>版本历史</h2>
                      <span className={`${styles.countPill} wb-num`}>{versions.length} 个</span>
                    </div>
                  </div>
                  <ul className={styles.versionList}>
                    {versions.map((version) => {
                      const statusMeta = VERSION_STATUS_META[version.status];
                      const isSelected = selectedVersion?.version_id === version.version_id;
                      return (
                        <li className={styles.versionItem} key={version.version_id}>
                          <button
                            aria-current={isSelected ? 'true' : undefined}
                            className={styles.versionButton}
                            data-selected={isSelected ? 'true' : 'false'}
                            onClick={() => {
                              setSelectedVersionId(version.version_id);
                              setKindFilter('all');
                            }}
                            type="button"
                          >
                            <div className={styles.versionTopRow}>
                              <span className={styles.versionId} title={version.version_id}>
                                {shortId(version.version_id, 12)}
                              </span>
                              <div className={styles.versionBadges}>
                                {version.active ? (
                                  <span className={styles.statusBadge} data-tone="ok">
                                    <span aria-hidden="true" className={styles.statusDot} />
                                    当前生效
                                  </span>
                                ) : null}
                                <span
                                  className={styles.statusBadge}
                                  data-tone={version.active ? 'ok' : statusMeta.tone}
                                >
                                  <span aria-hidden="true" className={styles.statusDot} />
                                  {statusMeta.label}
                                </span>
                              </div>
                            </div>

                            <div className={styles.versionMeta}>
                              <div className={styles.versionMetaRow}>
                                <span>{version.entries.length} 条知识</span>
                                <span>创建人：{shortId(version.created_by, 16)}</span>
                              </div>
                              <div className={styles.versionMetaRow}>
                                <span className="wb-num">创建：{formatDateTime(version.created_at)}</span>
                              </div>
                              {version.published_at ? (
                                <div className={styles.versionMetaRow}>
                                  <span className="wb-num">发布：{formatDateTime(version.published_at)}</span>
                                </div>
                              ) : null}
                            </div>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                </section>

                {/* 右侧：选中版本详情与条目列表 */}
                {selectedVersion ? (
                  <section aria-label="选中版本详情" className={styles.panelCard}>
                    <div className={styles.detailHeader}>
                      <div className={styles.detailTop}>
                        <div className={styles.panelTitleGroup}>
                          <h2 className={styles.panelTitle}>版本条目明细</h2>
                          <span className={styles.codeChip} title={selectedVersion.version_id}>
                            {selectedVersion.version_id}
                          </span>
                          {selectedVersion.active ? (
                            <span className={styles.statusBadge} data-tone="ok">
                              <span aria-hidden="true" className={styles.statusDot} />
                              当前生效
                            </span>
                          ) : (
                            <span
                              className={styles.statusBadge}
                              data-tone={VERSION_STATUS_META[selectedVersion.status].tone}
                            >
                              <span aria-hidden="true" className={styles.statusDot} />
                              {VERSION_STATUS_META[selectedVersion.status].label}
                            </span>
                          )}
                        </div>

                        <div className={styles.actionRow}>
                          <Button
                            disabled={isReadOnly}
                            icon={<Icon name="copy" size={14} />}
                            onClick={() => openDraftEditor(selectedVersion)}
                          >
                            基于此版本新建草稿
                          </Button>
                          <Button
                            icon={<Icon name="history" size={14} />}
                            onClick={() => openDiffPreview(selectedVersion)}
                          >
                            对比差异
                          </Button>
                          {selectedVersion.status === 'draft' ? (
                            <Button
                              disabled={isReadOnly}
                              loading={
                                publishMutation.isPending &&
                                publishMutation.variables === selectedVersion.version_id
                              }
                              onClick={() =>
                                setConfirmAction({ mode: 'publish', version: selectedVersion })
                              }
                              type="primary"
                            >
                              发布为当前生效版本
                            </Button>
                          ) : null}
                          {!selectedVersion.active && selectedVersion.status === 'published' ? (
                            <Button
                              danger
                              disabled={isReadOnly}
                              loading={
                                rollbackMutation.isPending &&
                                rollbackMutation.variables === selectedVersion.version_id
                              }
                              onClick={() =>
                                setConfirmAction({ mode: 'rollback', version: selectedVersion })
                              }
                            >
                              回退到此版本
                            </Button>
                          ) : null}
                        </div>
                      </div>

                      <div className={styles.detailMetaGrid}>
                        <div className={styles.detailMetaCell}>
                          <span className={styles.detailMetaLabel}>创建人</span>
                          <span className={styles.detailMetaValue}>{selectedVersion.created_by}</span>
                        </div>
                        <div className={styles.detailMetaCell}>
                          <span className={styles.detailMetaLabel}>创建时间</span>
                          <span className={`${styles.detailMetaValue} wb-num`}>
                            {formatDateTime(selectedVersion.created_at)}
                          </span>
                        </div>
                        <div className={styles.detailMetaCell}>
                          <span className={styles.detailMetaLabel}>发布时间</span>
                          <span className={`${styles.detailMetaValue} wb-num`}>
                            {formatDateTime(selectedVersion.published_at)}
                          </span>
                        </div>
                        <div className={styles.detailMetaCell}>
                          <span className={styles.detailMetaLabel}>条目总数</span>
                          <span className={`${styles.detailMetaValue} wb-num`}>
                            {selectedVersion.entries.length} 条
                          </span>
                        </div>
                        <div className={styles.detailMetaCell}>
                          <span className={styles.detailMetaLabel}>内容摘要（SHA-256）</span>
                          <span className={styles.codeChip} title={selectedVersion.digest}>
                            {shortId(selectedVersion.digest, 18)}
                          </span>
                        </div>
                      </div>
                    </div>

                    {/* 五类声明式类型筛选 */}
                    <div aria-label="按知识类型筛选" className={styles.kindFilterBar} role="group">
                      <button
                        aria-pressed={kindFilter === 'all'}
                        className={styles.kindFilterBtn}
                        onClick={() => setKindFilter('all')}
                        type="button"
                      >
                        全部（{selectedVersion.entries.length}）
                      </button>
                      {KNOWLEDGE_ENTRY_KIND_ORDER.map((kind) => (
                        <button
                          aria-pressed={kindFilter === kind}
                          className={styles.kindFilterBtn}
                          key={kind}
                          onClick={() => setKindFilter(kind)}
                          type="button"
                        >
                          {KNOWLEDGE_ENTRY_KIND_LABELS[kind]}（{kindCounts[kind]}）
                        </button>
                      ))}
                    </div>

                    {/* 条目卡片列表 */}
                    {visibleEntries.length === 0 ? (
                      <div className={styles.emptyBox}>
                        <p className={styles.emptyDesc}>当前筛选分类下暂无知识条目。</p>
                      </div>
                    ) : (
                      <div className={styles.entryList}>
                        {visibleEntries.map((entry) => (
                          <article className={styles.entryCard} key={entry.entry_id}>
                            <header className={styles.entryHead}>
                              <div className={styles.entryTitleWrap}>
                                <span className={styles.statusBadge} data-tone="info">
                                  {KNOWLEDGE_ENTRY_KIND_LABELS[entry.kind]}
                                </span>
                                <h3 className={styles.entryTitle}>{entry.title}</h3>
                              </div>
                              <span className={styles.codeChip}>{entry.entry_id}</span>
                            </header>

                            <p className={styles.entryContent}>{entry.content || '（空）'}</p>

                            <footer className={styles.entryFoot}>
                              <div className={styles.tagGroup}>
                                <span>可见部门：</span>
                                {entry.departments.length > 0 ? (
                                  entry.departments.map((dept) => (
                                    <span className={styles.tagPill} key={dept}>
                                      {dept}
                                    </span>
                                  ))
                                ) : (
                                  <span>全单位可见</span>
                                )}
                              </div>

                              <div className={styles.tagGroup}>
                                <span>所需权限：</span>
                                {entry.required_permissions.length > 0 ? (
                                  entry.required_permissions.map((perm) => (
                                    <span className={styles.tagPill} key={perm}>
                                      {perm}
                                    </span>
                                  ))
                                ) : (
                                  <span>无额外限制</span>
                                )}
                              </div>
                            </footer>
                          </article>
                        ))}
                      </div>
                    )}
                  </section>
                ) : null}
              </div>
            )}
          </>
        )}

        {/* 草稿编辑与新建抽屉 */}
        <Drawer
          destroyOnHidden
          footer={
            <div className={styles.drawerFooter}>
              <span className={styles.draftFieldHint}>
                当前共 {draftRows.length} 条 · 提交后将生成新的草稿版本，不会立即影响线上生效版本
              </span>
              <div className={styles.actionRow}>
                <Button onClick={() => setDraftDrawerOpen(false)}>取消</Button>
                <Button
                  disabled={isReadOnly}
                  loading={createDraftMutation.isPending}
                  onClick={handleSubmitDraft}
                  type="primary"
                >
                  保存为新草稿
                </Button>
              </div>
            </div>
          }
          onClose={() => setDraftDrawerOpen(false)}
          open={draftDrawerOpen}
          size={820}
          title="编辑并创建业务知识库草稿"
        >
          <div className={styles.drawerBody}>
            <div className={styles.draftToolbar}>
              <div className={styles.draftBaseSelect}>
                <span className={styles.draftFieldLabel}>复制来源：</span>
                <Select<string>
                  aria-label="选择草稿复制来源"
                  onChange={handleLoadBaseIntoDraft}
                  options={[
                    { value: '__blank__', label: '空白草稿（从 1 条空条目开始）' },
                    ...versions.map((v) => ({
                      value: v.version_id,
                      label: `${shortId(v.version_id, 10)} · ${VERSION_STATUS_META[v.status].label}${v.active ? '（当前生效）' : ''} · ${v.entries.length} 条`,
                    })),
                  ]}
                  placeholder={draftSourceLabel}
                  style={{ width: 320 }}
                />
              </div>
              <Button
                icon={<Icon name="plus" size={14} />}
                onClick={() => setDraftRows((current) => [...current, createBlankDraftRow()])}
              >
                新增一条知识
              </Button>
            </div>

            <Alert
              description="每条知识须为声明式业务事实，条目编号（entry_id）长度不超过 96 个字符且同版本内不可重复（具体字符规则由服务端校验）；请勿写入工具路由指令、公式统计数字或敏感凭据。「部门职责」内容留空时服务端自动补全为「职责未知」。"
              showIcon
              title={`当前编辑基准：${draftSourceLabel}`}
              type="info"
            />

            {draftValidationErrors.length > 0 ? (
              <Alert
                description={
                  <ul style={{ margin: 0, paddingLeft: '1.1rem' }}>
                    {draftValidationErrors.map((err) => (
                      <li key={err}>{err}</li>
                    ))}
                  </ul>
                }
                showIcon
                title="请先修正以下表单校验项"
                type="error"
              />
            ) : null}

            {draftSubmitError ? (
              <Alert
                description={
                  <div className={styles.errorBox}>
                    <span>{draftSubmitError.summary}</span>
                    <code className={styles.errorCodeLine}>{draftSubmitError.raw}</code>
                  </div>
                }
                showIcon
                title="草稿保存失败"
                type="error"
              />
            ) : null}

            <div className={styles.draftEntryList}>
              {draftRows.map((row, index) => (
                <section className={styles.draftEntryCard} key={row.localKey}>
                  <header className={styles.draftEntryHead}>
                    <span className={styles.draftEntryTitle}>条目 #{index + 1}</span>
                    <div className={styles.actionRow}>
                      <Button onClick={() => duplicateDraftRow(row)} size="small">
                        复制
                      </Button>
                      <Button
                        danger
                        disabled={draftRows.length <= 1}
                        onClick={() => removeDraftRow(row.localKey)}
                        size="small"
                      >
                        删除
                      </Button>
                    </div>
                  </header>

                  <div className={styles.draftFieldGrid}>
                    <div className={styles.draftField}>
                      <label className={styles.draftFieldLabel} htmlFor={`${row.localKey}-id`}>
                        条目编号（entry_id）
                      </label>
                      <Input
                        id={`${row.localKey}-id`}
                        maxLength={96}
                        onChange={(event) =>
                          updateDraftRow(row.localKey, { entry_id: event.target.value })
                        }
                        placeholder="如 unit.overview 或 glossary.oa_todo"
                        value={row.entry_id}
                      />
                    </div>

                    <div className={styles.draftField}>
                      <label className={styles.draftFieldLabel} htmlFor={`${row.localKey}-kind`}>
                        知识类型（kind）
                      </label>
                      <Select<KnowledgeEntryKind>
                        aria-label={`条目 #${index + 1} 知识类型`}
                        id={`${row.localKey}-kind`}
                        onChange={(value) => updateDraftRow(row.localKey, { kind: value })}
                        options={KIND_OPTIONS}
                        value={row.kind}
                      />
                    </div>

                    <div className={`${styles.draftField} ${styles.draftFieldFull}`}>
                      <label className={styles.draftFieldLabel} htmlFor={`${row.localKey}-title`}>
                        标题（title）
                      </label>
                      <Input
                        id={`${row.localKey}-title`}
                        maxLength={128}
                        onChange={(event) =>
                          updateDraftRow(row.localKey, { title: event.target.value })
                        }
                        placeholder="简洁明确的事实标题（最多 128 字）"
                        value={row.title}
                      />
                    </div>

                    <div className={`${styles.draftField} ${styles.draftFieldFull}`}>
                      <label className={styles.draftFieldLabel} htmlFor={`${row.localKey}-content`}>
                        内容（content）
                      </label>
                      <TextArea
                        id={`${row.localKey}-content`}
                        maxLength={2000}
                        onChange={(event) =>
                          updateDraftRow(row.localKey, { content: event.target.value })
                        }
                        placeholder="输入声明式业务事实说明（最多 2000 字）"
                        rows={3}
                        showCount
                        value={row.content}
                      />
                    </div>

                    <div className={styles.draftField}>
                      <label className={styles.draftFieldLabel} htmlFor={`${row.localKey}-depts`}>
                        可见部门（可选，逗号分隔）
                      </label>
                      <Input
                        id={`${row.localKey}-depts`}
                        onChange={(event) =>
                          updateDraftRow(row.localKey, { departmentsText: event.target.value })
                        }
                        placeholder="留空表示全单位可见，如 dept_a, dept_b"
                        value={row.departmentsText}
                      />
                    </div>

                    <div className={styles.draftField}>
                      <label className={styles.draftFieldLabel} htmlFor={`${row.localKey}-perms`}>
                        所需权限（可选，逗号分隔）
                      </label>
                      <Input
                        id={`${row.localKey}-perms`}
                        onChange={(event) =>
                          updateDraftRow(row.localKey, { permissionsText: event.target.value })
                        }
                        placeholder="留空表示无额外限制，如 finance.read"
                        value={row.permissionsText}
                      />
                    </div>
                  </div>
                </section>
              ))}
            </div>
          </div>
        </Drawer>

        {/* 差异预览弹窗 */}
        <Modal
          destroyOnHidden
          footer={
            <Button onClick={() => setDiffOpen(false)} type="primary">
              关闭
            </Button>
          }
          onCancel={() => setDiffOpen(false)}
          open={diffOpen}
          title={`版本差异预览${diffTargetVersionId ? ` · ${shortId(diffTargetVersionId, 12)}` : ''}`}
          width={860}
        >
          <div className={styles.diffBody}>
            <div className={styles.diffControlBar}>
              <div className={styles.draftBaseSelect}>
                <span className={styles.draftFieldLabel}>对比基准版本：</span>
                <Select<string>
                  aria-label="选择对比基准版本"
                  onChange={(value) =>
                    setDiffBaseVersionId(value === '__active__' ? undefined : value)
                  }
                  options={baseVersionOptions}
                  style={{ width: 340 }}
                  value={diffBaseVersionId ?? '__active__'}
                />
              </div>

              {diffQuery.isSuccess ? (
                <div className={styles.diffSummaryPills}>
                  <span className={styles.statusBadge} data-tone="ok">
                    新增 {diffSummary.added}
                  </span>
                  <span className={styles.statusBadge} data-tone="info">
                    修改 {diffSummary.modified}
                  </span>
                  <span className={styles.statusBadge} data-tone="hot">
                    删除 {diffSummary.removed}
                  </span>
                </div>
              ) : null}
            </div>

            {diffErrorInfo ? (
              <Alert
                action={
                  <Button onClick={() => void diffQuery.refetch()} size="small">
                    重试
                  </Button>
                }
                description={
                  <div className={styles.errorBox}>
                    <span>{diffErrorInfo.summary}</span>
                    <code className={styles.errorCodeLine}>{diffErrorInfo.raw}</code>
                  </div>
                }
                showIcon
                title="差异预览加载失败"
                type="error"
              />
            ) : diffQuery.isLoading ? (
              <div className={styles.loadingBox} role="status">
                <Spin />
                <span>正在计算版本差异…</span>
              </div>
            ) : diffQuery.data && diffQuery.data.changes.length === 0 ? (
              <div className={styles.emptyBox}>
                <h3 className={styles.emptyTitle}>两个版本内容完全一致</h3>
                <p className={styles.emptyDesc}>
                  基准版本 {diffQuery.data.base_version_id ? shortId(diffQuery.data.base_version_id, 12) : '（无）'} 与目标版本之间没有条目增删改差异。
                </p>
              </div>
            ) : diffQuery.data ? (
              <div className={styles.diffList}>
                {diffQuery.data.changes.map((change) => {
                  const kind = classifyDiffChange(change);
                  const badgeMeta =
                    kind === 'added'
                      ? { label: '新增条目', tone: 'ok' as StatusTone }
                      : kind === 'removed'
                        ? { label: '删除条目', tone: 'hot' as StatusTone }
                        : { label: '修改条目', tone: 'info' as StatusTone };
                  return (
                    <article className={styles.diffItemCard} key={change.entry_id}>
                      <header className={styles.diffItemHead}>
                        <span className={styles.codeChip}>{change.entry_id}</span>
                        <span className={styles.statusBadge} data-tone={badgeMeta.tone}>
                          {badgeMeta.label}
                        </span>
                      </header>
                      <div className={styles.diffColumns}>
                        {renderDiffEntrySide(change.before, '基准版本（变更前）', 'before')}
                        {renderDiffEntrySide(change.after, '目标版本（变更后）', 'after')}
                      </div>
                    </article>
                  );
                })}
              </div>
            ) : null}
          </div>
        </Modal>

        {/* 发布 / 回退二次确认弹窗 */}
        <Modal
          cancelText="取消"
          confirmLoading={publishMutation.isPending || rollbackMutation.isPending}
          destroyOnHidden
          okButtonProps={{ danger: confirmAction?.mode === 'rollback', disabled: isReadOnly }}
          okText={confirmAction?.mode === 'publish' ? '确认发布生效' : '确认回退版本'}
          onCancel={() => setConfirmAction(null)}
          onOk={() => {
            if (!confirmAction || isReadOnly) return;
            if (confirmAction.mode === 'publish') {
              publishMutation.mutate(confirmAction.version.version_id);
            } else {
              rollbackMutation.mutate(confirmAction.version.version_id);
            }
          }}
          open={confirmAction !== null}
          title={
            confirmAction?.mode === 'publish'
              ? '确认发布为当前生效版本？'
              : '确认回退到此历史版本？'
          }
        >
          {confirmAction ? (
            <div className={styles.errorBox}>
              <p style={{ margin: 0 }}>
                {confirmAction.mode === 'publish'
                  ? `即将把草稿版本 ${shortId(confirmAction.version.version_id, 12)}（共 ${confirmAction.version.entries.length} 条知识）发布并切换为本单位当前生效版本。`
                  : `即将把本单位当前生效版本指针回退至历史版本 ${shortId(confirmAction.version.version_id, 12)}（共 ${confirmAction.version.entries.length} 条知识）。`}
              </p>
              <p className={styles.draftFieldHint} style={{ margin: 0 }}>
                此操作仅切换租户生效指针，所有历史版本记录均完整保留，随时可再次回退。
              </p>
            </div>
          ) : null}
        </Modal>
      </div>
    </PageFrame>
  );
}
