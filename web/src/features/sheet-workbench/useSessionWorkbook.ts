import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError } from '../../api/mutator';
import {
  deleteSessionWorkbook,
  getSessionWorkbook,
  type SessionWorkbook,
} from '../../api/sheetWorkbench';
import type { SheetFillResultView } from '../../contracts/sheetFillResult';

export interface UseSessionWorkbookOptions {
  readonly sessionId: string | null;
  readonly authGeneration: number;
  readonly authStatus: 'unknown' | 'authenticated' | 'unauthenticated';
  readonly conversationGeneration: number;
  readonly viewOnly: boolean;
}

export type SessionWorkbookBarItem = Pick<
  SessionWorkbook,
  'artifact_id' | 'filename' | 'version'
>;

export interface SessionWorkbookController {
  readonly workbook: SessionWorkbookBarItem | null;
  readonly removing: boolean;
  readonly removeError: string | null;
  readonly refresh: () => void;
  readonly applyPublished: (result: SheetFillResultView) => void;
  readonly clear: () => Promise<void>;
  readonly resetLocal: () => void;
}

/**
 * Authoritative session-scoped workbook bar state.
 * Never persisted in sessionStorage; fetched on demand via `GET .../workbook` on login,
 * session switch, attachment turn completion, or published sheet fill.
 */
export function useSessionWorkbook({
  sessionId,
  authGeneration,
  authStatus,
  conversationGeneration,
  viewOnly,
}: UseSessionWorkbookOptions): SessionWorkbookController {
  const [workbook, setWorkbook] = useState<SessionWorkbookBarItem | null>(null);
  const [removing, setRemoving] = useState(false);
  const [removeError, setRemoveError] = useState<string | null>(null);

  const controllerRef = useRef<AbortController | null>(null);
  const seqRef = useRef(0);
  const contextRef = useRef({
    sessionId,
    authGeneration,
    authStatus,
    conversationGeneration,
    viewOnly,
  });
  contextRef.current = {
    sessionId,
    authGeneration,
    authStatus,
    conversationGeneration,
    viewOnly,
  };

  const fetchWorkbook = useCallback((targetSessionId: string) => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const seq = ++seqRef.current;
    const {
      authGeneration: expectedAuthGen,
      conversationGeneration: expectedConvGen,
    } = contextRef.current;

    void getSessionWorkbook(targetSessionId, controller.signal).then(
      (response) => {
        if (controller.signal.aborted || seqRef.current !== seq) return;
        const current = contextRef.current;
        if (
          current.authStatus !== 'authenticated'
          || current.authGeneration !== expectedAuthGen
          || current.sessionId !== targetSessionId
          || current.conversationGeneration !== expectedConvGen
          || current.viewOnly
        ) {
          return;
        }
        setWorkbook(response.workbook);
        setRemoveError(null);
      },
      (error: unknown) => {
        if (controller.signal.aborted || seqRef.current !== seq) return;
        const current = contextRef.current;
        if (
          current.authGeneration !== expectedAuthGen
          || current.sessionId !== targetSessionId
          || current.conversationGeneration !== expectedConvGen
        ) {
          return;
        }
        if (!(error instanceof ApiError && error.status === 404)) {
          console.warn('[sheet-workbench]', {
            stage: 'workbook_load_failed',
            status: error instanceof ApiError ? error.status : null,
          });
        }
        setWorkbook(null);
      },
    );
  }, []);

  useEffect(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
    seqRef.current += 1;
    setWorkbook(null);
    setRemoving(false);
    setRemoveError(null);

    if (authStatus !== 'authenticated' || sessionId === null || viewOnly) {
      return undefined;
    }
    fetchWorkbook(sessionId);
    return () => {
      controllerRef.current?.abort();
      controllerRef.current = null;
    };
  }, [authStatus, authGeneration, sessionId, conversationGeneration, viewOnly, fetchWorkbook]);

  const refresh = useCallback(() => {
    const current = contextRef.current;
    if (
      current.authStatus !== 'authenticated'
      || current.sessionId === null
      || current.viewOnly
    ) {
      return;
    }
    fetchWorkbook(current.sessionId);
  }, [fetchWorkbook]);

  const applyPublished = useCallback((result: SheetFillResultView) => {
    if (result.status !== 'published' || result.artifactId === null) return;
    const current = contextRef.current;
    if (
      current.authStatus !== 'authenticated'
      || current.sessionId === null
      || current.viewOnly
    ) {
      return;
    }
    const publishedArtifactId = result.artifactId;
    setWorkbook((prev) => ({
      artifact_id: publishedArtifactId,
      filename: result.filename,
      version: result.workbookVersion ?? (prev !== null ? prev.version + 1 : 1),
    }));
    setRemoveError(null);
    fetchWorkbook(current.sessionId);
  }, [fetchWorkbook]);

  const clear = useCallback(async () => {
    const current = contextRef.current;
    if (
      current.authStatus !== 'authenticated'
      || current.sessionId === null
      || current.viewOnly
    ) {
      return;
    }
    const targetSessionId = current.sessionId;
    const expectedAuthGen = current.authGeneration;
    const expectedConvGen = current.conversationGeneration;

    controllerRef.current?.abort();
    controllerRef.current = null;
    const seq = ++seqRef.current;
    setRemoving(true);
    setRemoveError(null);

    try {
      await deleteSessionWorkbook(targetSessionId);
      if (seqRef.current !== seq) return;
      const latest = contextRef.current;
      if (
        latest.authStatus !== 'authenticated'
        || latest.authGeneration !== expectedAuthGen
        || latest.sessionId !== targetSessionId
        || latest.conversationGeneration !== expectedConvGen
      ) {
        return;
      }
      setWorkbook(null);
      console.info('[sheet-workbench]', { stage: 'workbook_removed' });
    } catch (error: unknown) {
      if (seqRef.current !== seq) return;
      const latest = contextRef.current;
      if (
        latest.authGeneration !== expectedAuthGen
        || latest.sessionId !== targetSessionId
        || latest.conversationGeneration !== expectedConvGen
      ) {
        return;
      }
      if (error instanceof ApiError && error.status === 404) {
        setWorkbook(null);
        return;
      }
      console.warn('[sheet-workbench]', {
        stage: 'workbook_remove_failed',
        status: error instanceof ApiError ? error.status : null,
      });
      setRemoveError('移除当前表格失败，请稍后重试。');
    } finally {
      if (seqRef.current === seq) {
        setRemoving(false);
      }
    }
  }, []);

  const resetLocal = useCallback(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
    seqRef.current += 1;
    setWorkbook(null);
    setRemoving(false);
    setRemoveError(null);
  }, []);

  return {
    workbook,
    removing,
    removeError,
    refresh,
    applyPublished,
    clear,
    resetLocal,
  };
}
