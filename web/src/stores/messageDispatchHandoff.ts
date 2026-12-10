import { createSessionDraftStore } from './sessionDraftStore';

export const NEW_DISPATCH_HREF = '/work-dispatch?tab=new';

export interface PendingDispatchMessage {
  readonly id: string;
  readonly text: string;
  readonly artifactId?: string;
}

/** 两页只传递当前认证会话中的交办草稿与可选产物编号，浏览器历史仅记录交接编号。 */
export const pendingDispatchMessage = createSessionDraftStore<PendingDispatchMessage>(
  ({ id, text, artifactId }) => ({ id, text, ...(artifactId !== undefined ? { artifactId } : {}) }),
);
if (import.meta.hot) import.meta.hot.dispose(() => pendingDispatchMessage.dispose());
