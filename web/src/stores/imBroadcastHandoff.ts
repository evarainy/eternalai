import { createSessionDraftStore } from './sessionDraftStore';

export const IM_BROADCAST_HREF_PREFIX = '/messages?broadcast=';

export interface BroadcastArtifactRef {
  readonly artifactId: string;
  readonly filename?: string;
  readonly jobId?: string;
}

export interface PendingImBroadcast {
  readonly id: string;
  readonly text: string;
  readonly artifacts: readonly BroadcastArtifactRef[];
  readonly defaultSelectedArtifacts: boolean;
}

export function imBroadcastHref(draftId?: string): string {
  return `${IM_BROADCAST_HREF_PREFIX}${draftId ? encodeURIComponent(draftId) : '1'}`;
}

/** 仅在当前认证会话的内存中传递群发草稿与产物编号，URL 只携带交接编号。 */
export const pendingImBroadcast = createSessionDraftStore<PendingImBroadcast>(
  ({ id, text, artifacts, defaultSelectedArtifacts }) => ({
    id,
    text,
    artifacts: artifacts.map(({ artifactId, filename, jobId }) => ({
      artifactId,
      ...(filename !== undefined ? { filename } : {}),
      ...(jobId !== undefined ? { jobId } : {}),
    })),
    defaultSelectedArtifacts,
  }),
);
if (import.meta.hot) import.meta.hot.dispose(() => pendingImBroadcast.dispose());
