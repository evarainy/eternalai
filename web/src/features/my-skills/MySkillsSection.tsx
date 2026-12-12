/** 软件中心里的「我的功能」：本人保存过的查询功能，只给本人看。
 * 「运行」按所选功能与版本打开表单，直接调运行接口，不经模型重新选择；
 * 停用、启用只在可用与停用之间切换；已暂停且依赖的查询还在的功能可「重新生成」：
 * 步骤、列和检查不变，按新的查询合同试运行一次，确认后保存为新版本；
 * 可用的功能可分享到组织「功能广场」，也可随时同步最新版本或取消分享。 */

import { useRef, useState } from 'react';
import { Alert, Button, Input, Modal, Popconfirm, Space, Tag, Typography } from 'antd';
import { ApiError } from '../../api/mutator';
import {
  deleteSkill, regenerateSkill, renameSkill, runSkill, saveSkill, setSkillState,
  shareSkill, unpublishSharedSkill, type SkillListItem, type TrialResponse,
} from '../../api/userSkills';
import { currentIdentityPending, useIdentityPending } from '../../app/identity';
import { useAIDockStore } from '../../stores/aiDockStore';
import { FormFields, UserSkillCard } from './UserSkillCard';
import { SkillRunPanel, type RenderExportJob } from './SkillRunPanel';
import { STATE_TAG, skillErrorText } from './skillState';
import { useMySkills, useRefreshMySkills } from './useMySkills';
import { useRefreshSharedSkills } from './useSharedSkills';
import styles from './MySkills.module.css';

const { Text } = Typography;

function RegeneratePanel({ item, onSaved }: { item: SkillListItem; onSaved: () => void }) {
  const identityPending = useIdentityPending() !== null;
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [phase, setPhase] = useState<'edit' | 'trying' | 'saving' | 'saved'>('edit');
  const [notice, setNotice] = useState('');
  const [trial, setTrial] = useState<{ sessionId: string; response: TrialResponse } | null>(null);
  // An answer for inputs the user has since changed is dropped.
  const editVersion = useRef(0);
  const hasFields = Object.keys(item.form.schema.properties ?? {}).length > 0;
  const tryRun = async () => {
    if (currentIdentityPending() !== null) return;
    const version = editVersion.current;
    setPhase('trying');
    setNotice('');
    setTrial(null);
    try {
      const session = useAIDockStore.getState().ensureSession();
      const response = await regenerateSkill(session, item.skill_id, item.current_version, values);
      if (version === editVersion.current) setTrial({ sessionId: session, response });
    } catch (error) {
      if (version === editVersion.current) setNotice(skillErrorText(error));
    } finally {
      setPhase('edit');
    }
  };
  const save = async () => {
    if (currentIdentityPending() !== null) return;
    if (trial === null) return;
    setPhase('saving');
    try {
      await saveSkill(trial.sessionId, trial.response.trial_id);
      setPhase('saved');
      onSaved();
    } catch (error) {
      setNotice(skillErrorText(error));
      setPhase('edit');
    }
  };
  if (phase === 'saved') {
    return <Alert className={styles.panel} type="success" showIcon title="已保存为新版本，功能恢复可用。" />;
  }
  return (
    <div className={styles.panel}>
      <Text type="secondary">步骤、显示的列和结果检查都不变，按现在的查询方式试运行一次，确认结果后保存为新版本。</Text>
      {hasFields ? (
        <FormFields form={item.form} values={values}
          onChange={(name, value) => {
            setValues((old) => ({ ...old, [name]: value }));
            editVersion.current += 1;
            setTrial(null);
          }} />
      ) : null}
      <Space style={{ marginTop: 8 }}>
        <Button size="small" loading={phase === 'trying'} disabled={phase !== 'edit' || identityPending}
          onClick={() => void tryRun()}>试运行</Button>
        <Button type="primary" size="small" loading={phase === 'saving'}
          disabled={trial === null || !trial.response.savable || phase !== 'edit' || identityPending}
          onClick={() => void save()}>保存为新版本</Button>
      </Space>
      {trial !== null && !trial.response.savable ? (
        <Alert style={{ marginTop: 8 }} type="warning" showIcon
          title={trial.response.not_savable_reason ?? '试运行没有成功，不能保存'} />
      ) : null}
      {trial !== null ? <UserSkillCard payload={trial.response.result} sessionId={null} /> : null}
      {notice ? <Alert style={{ marginTop: 8 }} type="warning" showIcon title={notice} /> : null}
    </div>
  );
}

function RenameField({ item, onDone }: { item: SkillListItem; onDone: (renamed: boolean) => void }) {
  const identityPending = useIdentityPending() !== null;
  const [name, setName] = useState(item.name);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const submit = async () => {
    if (currentIdentityPending() !== null) return;
    setBusy(true);
    setNotice('');
    try {
      await renameSkill(item.skill_id, name);
      onDone(true);
    } catch (error) {
      setNotice(skillErrorText(error));
      setBusy(false);
    }
  };
  return (
    <div className={styles.panel}>
      <Space wrap>
        <Input aria-label="新的功能名称" value={name} maxLength={40} style={{ minWidth: 220 }}
          onChange={(event) => setName(event.target.value)} onPressEnter={() => void submit()} />
        <Button type="primary" size="small" loading={busy} disabled={!name.trim() || identityPending}
          onClick={() => void submit()}>保存名称</Button>
        <Button size="small" disabled={busy} onClick={() => onDone(false)}>取消</Button>
      </Space>
      {notice ? <Alert style={{ marginTop: 8 }} type="warning" showIcon title={notice} /> : null}
    </div>
  );
}

type Panel = { skillId: string; kind: 'run' | 'regenerate' | 'rename' } | null;
type ShareModalState = { item: SkillListItem; mode: 'share' | 'sync' } | null;

export function MySkillsSection({ renderExportJob }: { renderExportJob?: RenderExportJob }) {
  const identityPending = useIdentityPending() !== null;
  const refresh = useRefreshMySkills();
  const refreshShared = useRefreshSharedSkills();
  const [busy, setBusy] = useState<string | null>(null);
  const [runBusy, setRunBusy] = useState(false);
  const [panel, setPanel] = useState<Panel>(null);
  const [notice, setNotice] = useState('');
  const [shareModal, setShareModal] = useState<ShareModalState>(null);
  const [sharing, setSharing] = useState(false);
  const [shareError, setShareError] = useState('');
  const skills = useMySkills();

  const act = async (
    item: SkillListItem,
    action: () => Promise<unknown>,
    alsoRefreshShared = false,
  ) => {
    if (currentIdentityPending() !== null) return;
    setBusy(item.skill_id);
    setNotice('');
    try {
      await action();
      if (panel?.skillId === item.skill_id) {
        setPanel(null);
        setRunBusy(false);
      }
      refresh();
      if (alsoRefreshShared) refreshShared();
    } catch (error) {
      setNotice(skillErrorText(error));
    } finally {
      setBusy(null);
    }
  };
  const toggle = (item: SkillListItem) => act(item, () => setSkillState(
    item.skill_id, item.state === 'usable' ? 'disabled' : 'usable', item.current_version,
  ));
  const remove = (item: SkillListItem) => act(item, () => deleteSkill(item.skill_id), true);
  const unpublish = (item: SkillListItem) => act(item, () => unpublishSharedSkill(item.skill_id), true);

  const handleRunError = (skillId: string, error: unknown) => {
    if (error instanceof ApiError && (error.status === 404 || error.status === 409)) {
      setNotice(skillErrorText(error));
      if (error.status === 404) {
        setPanel((current) => (current?.skillId === skillId ? null : current));
        setRunBusy(false);
      }
      refresh();
    }
  };

  const openShareModal = (item: SkillListItem, mode: 'share' | 'sync') => {
    if (currentIdentityPending() !== null) return;
    setShareError('');
    setNotice('');
    setShareModal({ item, mode });
  };
  const closeShareModal = () => {
    if (sharing) return;
    setShareModal(null);
    setShareError('');
  };
  const confirmShare = async () => {
    if (currentIdentityPending() !== null) return;
    if (shareModal === null) return;
    const { item } = shareModal;
    setSharing(true);
    setShareError('');
    try {
      await shareSkill(item.skill_id, item.current_version, item.name);
      setShareModal(null);
      refresh();
      refreshShared();
    } catch (error) {
      setShareError(skillErrorText(error));
      if (error instanceof ApiError && error.status === 409) refresh();
    } finally {
      setSharing(false);
    }
  };

  const openPanel = (item: SkillListItem, kind: 'run' | 'regenerate' | 'rename') => {
    if (currentIdentityPending() !== null) return;
    setRunBusy(false);
    setPanel((current) => (current?.skillId === item.skill_id && current.kind === kind
      ? null : { skillId: item.skill_id, kind }));
  };
  const isOpen = (item: SkillListItem, kind: 'run' | 'regenerate' | 'rename') =>
    panel?.skillId === item.skill_id && panel.kind === kind;

  const items = skills.data?.items ?? [];
  return (
    <section aria-label="我的功能" className={styles.section} id="my-skills">
      <div className={styles.secRow}>
        <h2 className={styles.sec}>我的功能</h2>
        {!identityPending && skills.isSuccess && items.length > 0 ? (
          <span className={`${styles.plazaSummary} wb-num`}>共 {items.length} 项</span>
        ) : null}
      </div>
      {identityPending ? (
        <Alert style={{ marginBottom: 12 }} type="info" showIcon title="正在核对登录身份…" />
      ) : null}
      <div hidden={identityPending}>
        {skills.isLoading ? <Text type="secondary" role="status">正在读取我的功能…</Text> : null}
        {skills.isError ? <Alert type="warning" showIcon title="我的功能暂时无法读取，请稍后再试。" /> : null}
        {skills.isSuccess && items.length === 0 ? (
          <div className={styles.emptyBox}>
            <h3>还没有保存的功能</h3>
            <p>在 AI 助手里查完一次后，说「把刚才的查询保存为功能」即可保存，之后也可以分享到功能广场给组织成员共用。</p>
          </div>
        ) : null}
        {items.length > 0 ? (
          <ul aria-label="我的功能列表" className={styles.myList}>
            {items.map((item) => {
              const share = item.share ?? null;
              const isPublished = share?.status === 'published';
              const needsSync = isPublished && (share.has_newer_version || share.has_name_change);
              const isRemovedByAdmin = share?.status === 'removed_by_admin';
              const runOpen = isOpen(item, 'run');
              return (
                <li key={item.skill_id} className={styles.myCard}>
                  <div className={styles.myCardHead}>
                    <div className={styles.myCardInfo}>
                      <Text strong>{item.name}</Text>
                      <span className={styles.versionPill}>v{item.current_version}</span>
                      <Tag color={STATE_TAG[item.state].color}>
                        {STATE_TAG[item.state].label}
                        {item.pause_reason_label ? `：${item.pause_reason_label}` : ''}
                      </Tag>
                      {isPublished ? (
                        <Tag color="blue">已分享 v{share.published_version}</Tag>
                      ) : null}
                    </div>
                    <Space wrap size={6}>
                      {item.state === 'usable' ? (
                        <Button
                          size="small"
                          type={runOpen ? 'default' : 'primary'}
                          disabled={identityPending || (runOpen && runBusy)}
                          onClick={() => openPanel(item, 'run')}
                        >
                          {runOpen ? '收起' : '运行'}
                        </Button>
                      ) : null}
                      {item.state === 'usable' && !isPublished ? (
                        <Button size="small" disabled={busy !== null || identityPending}
                          onClick={() => openShareModal(item, 'share')}>
                          分享到广场
                        </Button>
                      ) : null}
                      {item.state === 'usable' && needsSync ? (
                        <Button size="small" disabled={busy !== null || identityPending}
                          onClick={() => openShareModal(item, 'sync')}>
                          同步到广场
                        </Button>
                      ) : null}
                      {isPublished ? (
                        <Popconfirm
                          open={identityPending ? false : undefined}
                          title={`取消分享「${item.name}」？`}
                          description="取消后将从功能广场移除，本人仍可在「我的功能」中保留使用。"
                          okText="取消分享"
                          cancelText="取消"
                          disabled={busy !== null || identityPending}
                          onConfirm={() => unpublish(item)}
                        >
                          <Button size="small" loading={busy === item.skill_id} disabled={busy !== null || identityPending}>
                            取消分享
                          </Button>
                        </Popconfirm>
                      ) : null}
                      {item.can_regenerate ? (
                        <Button size="small" disabled={identityPending} onClick={() => openPanel(item, 'regenerate')}>
                          {isOpen(item, 'regenerate') ? '收起' : '重新生成'}
                        </Button>
                      ) : null}
                      {item.state !== 'paused' ? (
                        <Button size="small" loading={busy === item.skill_id} disabled={busy !== null || identityPending}
                          onClick={() => void toggle(item)}>
                          {item.state === 'usable' ? '停用' : '启用'}
                        </Button>
                      ) : null}
                      <Button size="small" disabled={busy !== null || identityPending} onClick={() => openPanel(item, 'rename')}>
                        改名
                      </Button>
                      <Popconfirm
                        open={identityPending ? false : undefined}
                        title={`删除「${item.name}」？`}
                        description={isPublished
                          ? '删除后将同时从功能广场下架，历史版本会留档。'
                          : '删除后不能在列表中恢复。已保存的历史版本会留档，不再使用。'}
                        okText="删除"
                        cancelText="取消"
                        okButtonProps={{ danger: true }}
                        disabled={busy !== null || identityPending}
                        onConfirm={() => remove(item)}
                      >
                        <Button size="small" danger disabled={busy !== null || identityPending}>删除</Button>
                      </Popconfirm>
                    </Space>
                  </div>
                  <Text type="secondary">{item.purpose}</Text>
                  {isRemovedByAdmin ? (
                    <Alert
                      type="warning"
                      showIcon
                      title={`已被管理员下架（原因：${share.removed_reason?.trim() || '未提供原因'}），修改名称或更新版本后可重新分享。`}
                    />
                  ) : null}
                  {runOpen && item.state === 'usable' ? (
                    <SkillRunPanel
                      key={`${item.skill_id}/${item.current_version}`}
                      form={item.form}
                      onRun={(sessionId, input) => runSkill(sessionId, item.skill_id, item.current_version, input)}
                      onRunError={(error) => handleRunError(item.skill_id, error)}
                      onBusyChange={setRunBusy}
                      renderExportJob={renderExportJob}
                    />
                  ) : null}
                  {isOpen(item, 'regenerate') && item.can_regenerate ? (
                    <RegeneratePanel key={`${item.skill_id}/${item.current_version}`} item={item}
                      onSaved={refresh} />
                  ) : null}
                  {isOpen(item, 'rename') ? (
                    <RenameField key={`${item.skill_id}/rename`} item={item}
                      onDone={(renamed) => { setPanel(null); if (renamed) refresh(); }} />
                  ) : null}
                </li>
              );
            })}
          </ul>
        ) : null}
        {notice ? (
          <Alert style={{ marginTop: 12 }} type="warning" showIcon closable onClose={() => setNotice('')} title={notice} />
        ) : null}
      </div>

      <Modal
        open={shareModal !== null}
        title={shareModal?.mode === 'sync' ? '同步到功能广场' : '分享到功能广场'}
        okText={shareModal?.mode === 'sync' ? '确认同步' : '确认分享'}
        cancelText="取消"
        okButtonProps={{ disabled: identityPending }}
        confirmLoading={sharing}
        closable={!sharing}
        mask={{ closable: !sharing }}
        destroyOnHidden
        onOk={() => void confirmShare()}
        onCancel={closeShareModal}
      >
        {shareModal !== null ? (
          <>
            {identityPending ? (
              <Alert type="info" showIcon title="正在核对登录身份…" />
            ) : null}
            <div hidden={identityPending}>
              <div className={styles.modalPreview}>
                <div className={styles.modalRow}>
                  <span className={styles.modalLabel}>功能名称</span>
                  <span className={styles.modalValue}>
                    {shareModal.item.name}（v{shareModal.item.current_version}）
                    {shareModal.mode === 'sync' && shareModal.item.share?.has_name_change
                      ? `；原广场名称：${shareModal.item.share.published_name}` : ''}
                  </span>
                </div>
                <div className={styles.modalRow}>
                  <span className={styles.modalLabel}>用途</span>
                  <span className={styles.modalValue}>{shareModal.item.purpose}</span>
                </div>
                <div className={styles.modalRow}>
                  <span className={styles.modalLabel}>业务口径</span>
                  <span className={styles.modalValue}>
                    {shareModal.item.business_rules.trim() || '暂未填写业务口径说明。'}
                  </span>
                </div>
              </div>
              <Alert
                type="info"
                showIcon
                title="分享后组织内全员可见并可使用；他人使用时将以本人权限查询数据，不会共享你的个人凭据或个人数据。"
              />
              {shareError ? (
                <Alert style={{ marginTop: 10 }} type="warning" showIcon title={shareError} />
              ) : null}
            </div>
          </>
        ) : null}
      </Modal>
    </section>
  );
}
