import type { CSSProperties, ReactNode } from 'react';
import type { UseQueryResult } from '@tanstack/react-query';
import type { TijianRegistrationItem, ZhywMetricKey } from '../../api/desk';
import { ApiError } from '../../api/mutator';
import type { DeskChatContext, DeskChatContextCardId } from '../../generated/runtime/runtime.schemas';
import { buildDeskChatContext, type DeskContextInput } from '../../contracts/deskContext';
import { useIdentityUnconfirmed } from '../../app/identity';
import { Icon } from '../../shared/ui/Icon';
import type { IconName } from '../../shared/ui/Icon';
import type { OldNotificationsSnapshot } from './deskData';
import type { CardSize } from './homeLayout';
import styles from './Desk.module.css';

export type Ask = (question: string, deskContext?: DeskChatContext) => void;

export type ZhywSummaryCardId = Extract<
  DeskChatContextCardId,
  'zhyw_custody' | 'zhyw_release' | 'zhyw_key'
>;

export interface ZhywDrilldownTarget {
  cardId: ZhywSummaryCardId;
  metricKey: ZhywMetricKey;
  label: string;
  count: number | null;
  scopeLabel: string | null;
}

export type ZhzxDrilldownTarget =
  | { kind: 'situation'; date: string; portalUrl?: string | null }
  | { kind: 'custody'; date: string; portalUrl?: string | null }
  | { kind: 'unit'; unit: string; date: string; portalUrl?: string | null };

export interface ErpModalTarget {
  line?: string;
  day?: string;
}

export type TijianDrilldownTarget =
  | { kind: 'stats'; eventId: number | null; portalUrl?: string | null }
  | {
      kind: 'institution';
      eventId: number | null;
      institutionId: number;
      institutionName: string;
      portalUrl?: string | null;
    }
  | {
      kind: 'registrations';
      eventId: number | null;
      departmentName?: string;
      institutionId?: number;
      institutionName?: string;
      gender?: '男' | '女';
      keyword?: string;
      title?: string;
      portalUrl?: string | null;
    }
  | {
      kind: 'person';
      eventId: number | null;
      person: TijianRegistrationItem;
      portalUrl?: string | null;
    };

export interface CardProps {
  onAsk: Ask;
  size: CardSize | 'auto';
  oldNotifications?: OldNotificationsSnapshot;
  onDrilldown?: (target: ZhywDrilldownTarget) => void;
  onZhzxDrilldown?: (target: ZhzxDrilldownTarget) => void;
  erpDept?: string;
  onChangeErpDept?: (nextDept: string | undefined) => void;
  onOpenErpModal?: (target?: ErpModalTarget) => void;
  onTijianDrilldown?: (target: TijianDrilldownTarget) => void;
}

/** 取数的三种非正常状态都画在卡片里，卡片位置和大小不变。 */
export function CardState({
  action,
  icon,
  note,
  text,
}: {
  action?: ReactNode;
  icon: IconName;
  note?: string;
  text: string;
}) {
  return (
    <div className={styles.state}>
      <Icon name={icon} size={22} />
      <span>{text}</span>
      {note === undefined ? null : <small>{note}</small>}
      {action}
    </div>
  );
}

export function CardSkeleton() {
  return (
    <div aria-label="正在读取" className={styles.skeleton} role="status">
      <i /><i /><i /><i />
    </div>
  );
}

export function QueryBody<T>({
  query,
  render,
}: {
  query: UseQueryResult<T>;
  render: (data: T) => ReactNode;
}): ReactNode {
  const unconfirmed = useIdentityUnconfirmed();
  if (unconfirmed) {
    return <CardState icon="lock" text="正在核对当前账号身份…" />;
  }
  if (query.data !== undefined) return render(query.data);
  if (query.isError) {
    const error = query.error;
    if (error instanceof ApiError && error.status === 403) {
      return <CardState icon="lock" text="当前账号无权查看该来源数据" />;
    }
    if (error instanceof ApiError && error.status === 503 && error.code === 'source_not_configured') {
      return <CardState icon="alert" text="当前环境尚未配置该统计来源" />;
    }
    return (
      <CardState
        action={(
          <button className="wb-btn wb-btn-sm" onClick={() => { void query.refetch(); }} type="button">
            重试
          </button>
        )}
        icon="alert"
        text="暂时取不到数据"
      />
    );
  }
  return <CardSkeleton />;
}

export function DeskCard({
  ask,
  children,
  className,
  deskContext,
  foot,
  headExtra,
  mono,
  onAsk,
  size,
  sub,
  title,
}: {
  ask?: string;
  children: ReactNode;
  className?: string;
  deskContext?: DeskContextInput;
  foot?: ReactNode;
  headExtra?: ReactNode;
  mono?: readonly [string, string];
  onAsk: Ask;
  size: CardSize | 'auto';
  sub?: string;
  title: string;
}) {
  const unconfirmed = useIdentityUnconfirmed();
  return (
    <article
      aria-label={title}
      className={className ? `${styles.card} ${className}` : styles.card}
      data-size={size}
    >
      <header className={styles.cardHead}>
        {mono === undefined ? null : (
          <span
            aria-hidden="true"
            className={styles.cardMono}
            style={{ '--c': mono[1] } as CSSProperties}
          >
            {mono[0]}
          </span>
        )}
        <h2>{title}</h2>
        {!unconfirmed && sub !== undefined ? <small>{sub}</small> : null}
        {!unconfirmed && headExtra !== undefined ? (
          <div className={styles.cardHeadExtra}>{headExtra}</div>
        ) : null}
        {!unconfirmed && ask !== undefined ? (
          <button
            aria-label={`就「${title}」问 AI`}
            className={styles.ask}
            onClick={() => onAsk(ask, deskContext === undefined ? undefined : buildDeskChatContext(deskContext))}
            title="就这张卡片问 AI"
            type="button"
          >
            <Icon name="sparkle" size={17} />
          </button>
        ) : null}
      </header>
      <div className={styles.cardBody}>{children}</div>
      {!unconfirmed && foot !== undefined ? <footer className={styles.cardFoot}>{foot}</footer> : null}
    </article>
  );
}
