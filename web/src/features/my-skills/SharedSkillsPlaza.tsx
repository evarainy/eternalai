/** 软件中心里的「功能广场」：组织成员共享的查询功能。
 * 任何人使用广场功能时都以本人身份和权限查询数据，不共享作者的个人凭据或个人数据。 */

import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Alert, Button, Input, Modal, Popconfirm, Space, Typography } from 'antd';
import { ApiError } from '../../api/mutator';
import {
  adminRemoveSharedSkill, runSharedSkill, unpublishSharedSkill, type SharedSkillItem,
} from '../../api/userSkills';
import { currentIdentityPending, useIdentityPending } from '../../app/identity';
import { Icon } from '../../shared/ui/Icon';
import { SkillRunPanel, type RenderExportJob } from './SkillRunPanel';
import { skillErrorText } from './skillState';
import { useRefreshMySkills } from './useMySkills';
import { useRefreshSharedSkills, useSharedSkills } from './useSharedSkills';
import styles from './MySkills.module.css';

const { Text } = Typography;

function matchesQuery(item: SharedSkillItem, rawQuery: string): boolean {
  const tokens = rawQuery.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return true;
  const haystack = [
    item.name,
    item.purpose,
    item.author_display_name,
    item.author_department_name ?? '',
  ].join('\n').toLowerCase();
  return tokens.every((token) => haystack.includes(token));
}

function formatUpdatedAt(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

export function SharedSkillsPlaza({ renderExportJob }: { renderExportJob?: RenderExportJob }) {
  const identityPending = useIdentityPending() !== null;
  const shared = useSharedSkills();
  const refreshShared = useRefreshSharedSkills();
  const refreshMine = useRefreshMySkills();
  const [query, setQuery] = useState('');
  const [activeSkillId, setActiveSkillId] = useState<string | null>(null);
  const [runBusy, setRunBusy] = useState(false);
  const [expandedRules, setExpandedRules] = useState<Record<string, boolean>>({});
  const [busySkillId, setBusySkillId] = useState<string | null>(null);
  const [pageNotice, setPageNotice] = useState('');
  const [removeTarget, setRemoveTarget] = useState<SharedSkillItem | null>(null);
  const [removeReason, setRemoveReason] = useState('');
  const [removing, setRemoving] = useState(false);
  const [removeError, setRemoveError] = useState('');

  const items = useMemo(() => shared.data?.items ?? [], [shared.data]);
  const filtered = useMemo(
    () => items.filter((item) => matchesQuery(item, query)),
    [items, query],
  );
  const hasQuery = query.trim().length > 0;
  const trimmedReason = removeReason.trim();
  const reasonValid = trimmedReason.length >= 1 && trimmedReason.length <= 200;

  const handleRefresh = () => {
    if (currentIdentityPending() !== null) return;
    void shared.refetch();
  };

  const toggleRules = (skillId: string) => {
    setExpandedRules((old) => ({ ...old, [skillId]: !old[skillId] }));
  };

  const toggleRun = (skillId: string) => {
    if (currentIdentityPending() !== null) return;
    setPageNotice('');
    setRunBusy(false);
    setActiveSkillId((current) => (current === skillId ? null : skillId));
  };

  const handleRunError = (skillId: string, error: unknown) => {
    if (error instanceof ApiError && (error.status === 404 || error.status === 409)) {
      setPageNotice(skillErrorText(error));
      if (error.status === 404) {
        setActiveSkillId((current) => (current === skillId ? null : current));
        setRunBusy(false);
      }
      refreshShared();
    }
  };

  const handleUnpublish = async (item: SharedSkillItem) => {
    if (currentIdentityPending() !== null) return;
    setBusySkillId(item.skill_id);
    setPageNotice('');
    try {
      await unpublishSharedSkill(item.skill_id);
      setActiveSkillId((current) => (current === item.skill_id ? null : current));
      refreshShared();
      refreshMine();
    } catch (error) {
      setPageNotice(skillErrorText(error));
    } finally {
      setBusySkillId(null);
    }
  };

  const openAdminRemove = (item: SharedSkillItem) => {
    if (currentIdentityPending() !== null) return;
    setRemoveTarget(item);
    setRemoveReason('');
    setRemoveError('');
  };

  const closeAdminRemove = () => {
    if (removing) return;
    setRemoveTarget(null);
    setRemoveReason('');
    setRemoveError('');
  };

  const confirmAdminRemove = async () => {
    if (currentIdentityPending() !== null) return;
    if (removeTarget === null || !reasonValid) return;
    const removedId = removeTarget.skill_id;
    setRemoving(true);
    setRemoveError('');
    try {
      await adminRemoveSharedSkill(
        removedId,
        removeTarget.published_version,
        trimmedReason,
      );
      setRemoveTarget(null);
      setRemoveReason('');
      setActiveSkillId((current) => (current === removedId ? null : current));
      refreshShared();
      refreshMine();
    } catch (error) {
      if (error instanceof ApiError && error.status === 503 && error.code === 'shared_skill_audit_failed') {
        setRemoveTarget(null);
        setRemoveReason('');
        setRemoveError('');
        setActiveSkillId((current) => (current === removedId ? null : current));
        setPageNotice(error.message || '功能已下架，但审计记录写入失败。');
        refreshShared();
        refreshMine();
        return;
      }
      setRemoveError(skillErrorText(error));
      if (error instanceof ApiError && (error.status === 404 || error.status === 409)) {
        refreshShared();
      }
    } finally {
      setRemoving(false);
    }
  };

  return (
    <section aria-label="功能广场" className={styles.section}>
      <div className={styles.secRow}>
        <h2 className={styles.sec}>功能广场</h2>
        <span className={styles.plazaSummary}>组织共享 · 按本人权限查询</span>
      </div>

      <div className={styles.plazaToolbar}>
        <label className={`wb-field ${styles.plazaSearch}`} data-focus-ring="host">
          <Icon name="search" size={16} />
          <input
            aria-label="搜索功能广场"
            disabled={identityPending}
            placeholder="搜索功能名称、用途、作者或部门"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          {query ? (
            <button
              aria-label="清空搜索"
              className={styles.searchClear}
              disabled={identityPending}
              onClick={() => setQuery('')}
              type="button"
            >
              <Icon name="close" size={14} />
            </button>
          ) : null}
        </label>
        <span className="wb-grow" />
        {!identityPending && shared.isSuccess ? (
          <span className={`${styles.plazaSummary} wb-num`}>
            {hasQuery ? `显示 ${filtered.length} / ${items.length} 项` : `共 ${items.length} 项共享功能`}
          </span>
        ) : null}
        <button
          className="wb-btn wb-btn-quiet wb-btn-sm"
          disabled={shared.isFetching || identityPending}
          onClick={handleRefresh}
          type="button"
        >
          <Icon name="retry" size={15} />
          {shared.isFetching ? '正在刷新…' : '刷新'}
        </button>
      </div>

      {identityPending ? (
        <Alert style={{ marginBottom: 14 }} type="info" showIcon title="正在核对登录身份…" />
      ) : null}

      <div hidden={identityPending}>
        {pageNotice ? (
          <Alert
            style={{ marginBottom: 14 }}
            type="warning"
            showIcon
            closable
            onClose={() => setPageNotice('')}
            title={pageNotice}
          />
        ) : null}

        {shared.isLoading ? (
          <Text type="secondary" role="status">正在读取组织共享功能…</Text>
        ) : null}

        {shared.isError ? (
          <Alert
            type="warning"
            showIcon
            title="功能广场暂时无法读取，请稍后再试。"
            action={(
              <Button size="small" disabled={identityPending} onClick={handleRefresh}>重试</Button>
            )}
          />
        ) : null}

        {shared.isSuccess && items.length === 0 ? (
          <div className={styles.emptyBox}>
            <h3>功能广场还没有共享功能</h3>
            <p>
              可以在「我的功能」里将已验证可用的常用查询分享到广场，组织成员即可直接按本人权限使用。
            </p>
            <Link className="wb-btn wb-btn-sm" to="/apps?tab=mine">前往我的功能</Link>
          </div>
        ) : null}

        {shared.isSuccess && items.length > 0 && filtered.length === 0 ? (
          <div className={styles.emptyBox}>
            <h3>没有找到匹配的共享功能</h3>
            <p>未找到包含「{query.trim()}」的功能名称、用途、作者或部门。</p>
            <button
              className="wb-btn wb-btn-sm"
              onClick={() => setQuery('')}
              type="button"
            >
              清空搜索
            </button>
          </div>
        ) : null}

        {filtered.length > 0 ? (
          <div className={styles.plazaGrid}>
            {filtered.map((item) => {
              const isRunning = activeSkillId === item.skill_id;
              const rulesOpen = expandedRules[item.skill_id] === true;
              const viewOnlyLabel = item.temporary
                ? '仅页面查看 · 不可导出'
                : !item.exportable ? '仅页面查看' : null;
              const updatedLabel = formatUpdatedAt(item.updated_at);
              return (
                <article
                  className={styles.plazaCard}
                  data-expanded={isRunning ? 'true' : 'false'}
                  key={item.skill_id}
                >
                  <div className={styles.cardTop}>
                    <div className={styles.cardTitleGroup}>
                      <h3 className={styles.cardTitle}>{item.name}</h3>
                      <span className={styles.versionPill}>v{item.published_version}</span>
                    </div>
                    {(item.is_owner || viewOnlyLabel !== null) ? (
                      <div className={styles.cardBadges}>
                        {item.is_owner ? <span className="wb-tag wb-tag-info">我分享的</span> : null}
                        {viewOnlyLabel !== null ? (
                          <span className="wb-tag wb-tag-warn">{viewOnlyLabel}</span>
                        ) : null}
                      </div>
                    ) : null}
                  </div>

                  <p className={styles.cardPurpose}>{item.purpose}</p>

                  <div className={styles.cardMeta}>
                    <span className={styles.metaAuthor}>
                      <Icon name="user" size={14} />
                      {item.author_display_name}
                      {item.author_department_name ? ` · ${item.author_department_name}` : ''}
                    </span>
                    {updatedLabel ? <span className="wb-num">更新于 {updatedLabel}</span> : null}
                  </div>

                  <button
                    aria-expanded={rulesOpen}
                    className={styles.rulesToggle}
                    onClick={() => toggleRules(item.skill_id)}
                    type="button"
                  >
                    {rulesOpen ? '收起口径' : '查看口径'}
                    <Icon className={styles.rulesChevron} name="chevron" size={14} />
                  </button>
                  {rulesOpen ? (
                    <div className={styles.rulesBox}>{item.business_rules}</div>
                  ) : null}

                  <div className={styles.cardActions}>
                    <Button
                      type={isRunning ? 'default' : 'primary'}
                      size="small"
                      disabled={identityPending || (isRunning && runBusy)}
                      onClick={() => toggleRun(item.skill_id)}
                    >
                      {isRunning ? '收起' : '立即使用'}
                    </Button>
                    <Space size={6} wrap>
                      {item.is_owner ? (
                        <Popconfirm
                          open={identityPending ? false : undefined}
                          title={`取消分享「${item.name}」？`}
                          description="取消后将从功能广场移除，本人仍可在「我的功能」中保留使用。"
                          okText="取消分享"
                          cancelText="取消"
                          disabled={busySkillId !== null || identityPending}
                          onConfirm={() => handleUnpublish(item)}
                        >
                          <Button
                            size="small"
                            loading={busySkillId === item.skill_id}
                            disabled={busySkillId !== null || identityPending}
                          >
                            取消分享
                          </Button>
                        </Popconfirm>
                      ) : null}
                      {item.can_admin_remove ? (
                        <Button
                          size="small"
                          danger
                          disabled={busySkillId !== null || identityPending}
                          onClick={() => openAdminRemove(item)}
                        >
                          管理员下架
                        </Button>
                      ) : null}
                    </Space>
                  </div>

                  {isRunning ? (
                    <div className={styles.cardRunArea}>
                      <SkillRunPanel
                        key={`${item.skill_id}/${item.published_version}`}
                        form={item.form}
                        onRun={(sessionId, input) =>
                          runSharedSkill(sessionId, item.skill_id, item.published_version, input)}
                        onRunError={(error) => handleRunError(item.skill_id, error)}
                        onBusyChange={setRunBusy}
                        renderExportJob={renderExportJob}
                      />
                    </div>
                  ) : null}
                </article>
              );
            })}
          </div>
        ) : null}
      </div>

      <Modal
        open={removeTarget !== null}
        title="管理员下架共享功能"
        okText="确认下架"
        cancelText="取消"
        okButtonProps={{ danger: true, disabled: !reasonValid || identityPending }}
        confirmLoading={removing}
        closable={!removing}
        mask={{ closable: !removing }}
        destroyOnHidden
        onOk={() => void confirmAdminRemove()}
        onCancel={closeAdminRemove}
      >
        {removeTarget !== null ? (
          <>
            {identityPending ? (
              <Alert type="info" showIcon title="正在核对登录身份…" />
            ) : null}
            <div hidden={identityPending}>
              <div className={styles.modalPreview}>
                <div className={styles.modalRow}>
                  <span className={styles.modalLabel}>共享功能</span>
                  <span className={styles.modalValue}>
                    {removeTarget.name}（v{removeTarget.published_version}）
                  </span>
                </div>
                <div className={styles.modalRow}>
                  <span className={styles.modalLabel}>分享人</span>
                  <span className={styles.modalValue}>
                    {removeTarget.author_display_name}
                    {removeTarget.author_department_name ? ` · ${removeTarget.author_department_name}` : ''}
                  </span>
                </div>
              </div>
              <label style={{ display: 'block' }}>
                <Text>下架原因（必填，1 至 200 字）</Text>
                <Input.TextArea
                  aria-label="下架原因"
                  style={{ marginTop: 6 }}
                  rows={3}
                  maxLength={200}
                  showCount
                  disabled={removing || identityPending}
                  placeholder="请说明下架原因，作者将在「我的功能」中看到此说明"
                  value={removeReason}
                  onChange={(event) => setRemoveReason(event.target.value)}
                />
              </label>
              {removeError ? (
                <Alert style={{ marginTop: 12 }} type="warning" showIcon title={removeError} />
              ) : null}
            </div>
          </>
        ) : null}
      </Modal>
    </section>
  );
}
