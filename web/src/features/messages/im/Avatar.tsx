import { useState } from 'react';
import type { ReactNode } from 'react';
import { Icon } from '../../../shared/ui/Icon';
import { oldAvatarUrl, useEMobile } from '../emobile/store';
import type { OldMessage, OldTarget } from '../emobile/store';
import { imFileUrl } from '../zulip/links';
import type { ConversationAvatar, PresenceState } from './viewModel';
import styles from './Avatar.module.css';

type AvatarSize = 40 | 36 | 28 | 56 | 72;
const SIZE_CLASS: Record<AvatarSize, string> = { 40: '', 36: styles.s36!, 28: styles.s28!, 56: styles.s56!, 72: styles.s72! };

function Photo({ src, children }: { src: string; children: ReactNode }) {
  const [broken, setBroken] = useState(false);
  return broken ? children : <img alt="" onError={() => setBroken(true)} src={src} />;
}

/**
 * 头像只是装饰：名字由旁边的文字承担。群成员的旧端头像找不到时继续尝试原来的头像。
 */
export function Avatar({ avatar, presence, size = 40, own = false, legacy, senderAvatar, notification = false }: {
  avatar: ConversationAvatar;
  presence?: PresenceState | null;
  size?: AvatarSize;
  own?: boolean;
  legacy?: OldTarget;
  senderAvatar?: OldMessage['senderAvatar'];
  notification?: boolean;
}) {
  const oldGeneration = useEMobile((state) =>
    senderAvatar && state.status.phase !== 'ready' ? null : state.status.generation);
  const isNotification = notification || legacy?.isNotification === true;
  let face;
  if (isNotification) {
    face = <div className={`${styles.av} ${styles.c1} ${SIZE_CLASS[size]}`}><Icon name="bell" size={20} /></div>;
  } else if (avatar.kind === 'group') {
    face = (
      <div className={styles.group}>
        {avatar.cells.map((cell, index) => <i className={styles[cell.tone]} key={index}>{cell.text}</i>)}
      </div>
    );
  } else {
    const mapped = own && avatar.url === '/api/v1/me/avatar' ? avatar.url : avatar.url ? imFileUrl(avatar.url) : null;
    const url = mapped ?? (legacy ? oldAvatarUrl(legacy, oldGeneration) : null);
    const fallback = avatar.bot ? <Icon name="spark" size={20} />
      : url ? <Photo key={`${avatar.userId}:${url}`} src={url}>{avatar.text}</Photo> : avatar.text;
    const senderUrl = senderAvatar && oldAvatarUrl(senderAvatar, oldGeneration);
    face = (
      <div className={`${styles.av} ${avatar.bot ? styles.bot : styles[avatar.tone]} ${SIZE_CLASS[size]}`}>
        {senderUrl ? <Photo key={senderUrl} src={senderUrl}>{fallback}</Photo> : fallback}
      </div>
    );
  }
  return (
    <div aria-hidden="true" className={styles.wrap}>
      {face}
      {presence && !isNotification ? <span className={styles.dot} data-presence={presence} /> : null}
    </div>
  );
}
