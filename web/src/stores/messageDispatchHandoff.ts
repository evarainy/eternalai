import { createSessionDraftStore } from './sessionDraftStore';

export const NEW_DISPATCH_HREF = '/work-dispatch?tab=new';

/** 两页只传递当前认证会话中的消息文字，浏览器历史仅记录对应编号。 */
export const pendingDispatchMessage = createSessionDraftStore<{ id: string; text: string }>(
  ({ id, text }) => ({ id, text }),
);
if (import.meta.hot) import.meta.hot.dispose(() => pendingDispatchMessage.dispose());
