import { create } from 'zustand';
import { randomUuid } from '../shared/lib/randomUuid';
import type { SourceResponse } from '../generated/im-context/im-context.schemas';
import {
  createGeneralPageContext,
  PageContextValidationError,
  parsePageContext,
} from '../contracts/pageContext';
import type { PageContextDeclaration } from '../contracts/pageContext';
import type { UserActionOutcome } from '../contracts/userActionOutcome';
import { projectTextResponse } from '../contracts/runtimeProjection';
import type { DFormCollectionReference, ProjectedResponse } from '../contracts/runtimeProjection';
import type { MultiSourceResultView } from '../contracts/multiSourceResult';
import { isPersistableNormalDeskContext, isSensitiveDeskContext } from '../contracts/deskContext';
import type { DeskChatContext, DeskChatContextCardId } from '../generated/runtime/runtime.schemas';

export type NormalDraftSource =
  | 'normal_desk_card'
  | 'normal_branch_clarify'
  | 'restored_verified_normal';

/**
 * Explicit allowlist provenance for a draft eligible to survive re-authentication via
 * sessionStorage. Any text edit, context switch, or session change clears this tag so
 * unclassified free text never falls through into persistent storage.
 */
export interface VerifiedNormalDraft {
  readonly text: string;
  readonly source: NormalDraftSource;
  readonly sessionId: string | null;
  readonly conversationGeneration: number;
  readonly deskCardId: DeskChatContextCardId | null;
  readonly pageContextKey: string | null;
}

export function pageContextFingerprint(
  context: PageContextDeclaration | null,
): string | null {
  if (context === null) return null;
  return JSON.stringify({
    surface_id: context.surface_id,
    organization_scope: context.organization_scope,
    visibility: context.visibility,
    selected_metric: context.selected_metric,
    work_object_refs: context.work_object_refs,
    source_refs: context.source_refs,
    filters: context.filters,
    allowed_capabilities: context.allowed_capabilities,
  });
}

export type AIDockMode = 'closed' | 'drawer' | 'pinned';
type OpenAIDockMode = Exclude<AIDockMode, 'closed'>;
type AIDockSessionContextMode = 'general' | 'page';

/**
 * The reply the last D collection card waits for. Only a reference: the backend re-checks
 * owner, session, version and expiry on every continuation. ``authGeneration`` is the auth
 * generation it is valid under; a restored reference is bound to the generation that restored it.
 */
export interface PendingCollection {
  reference: DFormCollectionReference;
  /** Client conversation id the card belongs to. */
  sessionId: string;
  /** Backend session id that issued the card; a continuation must come back on it. */
  serverSessionId: string;
  ownerKey: string | null;
  authGeneration: number;
}

/** Fixed notice when a restored conversation's pending collection can no longer continue. */
export const COLLECTION_LOST_NOTICE = '原追问已失效，请重新发起报修。';

/**
 * A sealed chat upload of this conversation. Only a reference: the backend re-checks owner,
 * session, state and expiry whenever a message names it. ``sheetNames`` are display only.
 */
export interface ChatAttachment {
  readonly artifact_id: string;
  readonly filename: string;
  readonly sheetNames: readonly string[];
  /** Server-reported expiry ISO timestamp; checked before restoring after reload/reauth. */
  readonly expires_at?: string;
  /** Conversation session id this upload belongs to. */
  readonly sessionId?: string;
  /** In-memory only: restored from reauth snapshot and awaiting live server ownership/expiry probe. */
  readonly needsReverify?: true;
}

/** Where a conversation opened from history came from, and whether it can continue. */
export interface SavedConversation {
  sessionId: string;
  continuable: boolean;
  /** Id of the history row it was opened from (the bound server session); null in older copies. */
  historyId: string | null;
  /** Spreadsheet/report background job ids belonging to this saved conversation. */
  reportJobIds?: readonly string[];
}

/** Composer notice of a saved conversation that can only be viewed. */
export const VIEW_ONLY_NOTICE = '这段对话只能查看，请新建对话继续。';

/** Send refusals of the history store, shared by the assistant page and the floating dock. */
export const SESSION_NOT_FOUND_NOTICE = '这段对话已删除或不可用，已为你新建对话。';
export const HISTORY_UNAVAILABLE_NOTICE = '对话记录服务暂时不可用，请稍后再试。';

/** The one rule both send entries (assistant page and floating dock) apply. */
export function isViewOnlyConversation(
  state: { savedConversation: SavedConversation | null; sessionId: string | null },
): boolean {
  return state.savedConversation !== null && state.savedConversation.sessionId === state.sessionId
    && !state.savedConversation.continuable;
}

/** A conversation brought back by a same-account re-login (see app/reauthRestore.ts). */
export interface RestoredDockSession {
  draft: string;
  /** True only when the snapshot carried a verified normal draft classification. */
  draftVerified?: boolean;
  /** Non-credential strictly-normal desk context restored alongside a verified card draft. */
  pendingDeskContext?: DeskChatContext | null;
  sessionId: string | null;
  sessionContextMode: AIDockSessionContextMode;
  transcript: TranscriptEntry[];
  confirmationResults: Record<string, UserActionOutcome>;
  /** The page context the conversation was bound to when it was captured. */
  pageContext: PageContextDeclaration | null;
  /** Pending collection, already bound to the restoring generation; applied only with the rest. */
  collection: PendingCollection | null;
  /** The transcript ends on a collection card whose reference was not kept (older copy). */
  collectionLost: boolean;
  /** Finished uploads waiting to be sent; they belong to the restored conversation only. */
  draftAttachments?: ChatAttachment[];
  /** Kept with the conversation it was opened as; absent in older copies. */
  savedConversation?: SavedConversation | null;
  /** Whether the assistant page chat sheet was open before reload/reauth; defaults to closed when absent. */
  chatSheetOpen?: boolean;
}

export type TranscriptEntry =
  | {
      role: 'user';
      text: string;
      /** Local-only submission id, so a 401 can withdraw exactly this echo. */
      requestId?: string;
      /** Attachments frozen with this message, shown as download links. */
      attachments?: readonly ChatAttachment[];
      /** Trusted temporary provenance (e.g. sensitive card context or selected private IM source). */
      temporaryTurn?: true;
      /** Whole turn came from an ephemeral private source and must never enter reauth storage. */
      ephemeralTurn?: true;
      /** Restored from saved conversation history. */
      readonly readOnly?: true;
    }
  | ProjectedResponse;

interface AIDockState {
  imSource: { source: SourceResponse; authGeneration: number; sessionId: string; emobileGeneration?: string } | null;
  setIMSource: (source: AIDockState['imSource']) => void;
  contextNotice: string | null;
  draft: string;
  /** Provenance tag when `draft` came from a verified normal source and has not been edited. */
  verifiedNormalDraft: VerifiedNormalDraft | null;
  /** In-memory flag: current draft originated from a trusted restricted/temporary source and must never survive reauth. */
  draftRestricted: boolean;
  /** Non-credential card controls attached to the next ordinary Chat question; consumed once. */
  pendingDeskContext: DeskChatContext | null;
  /** Finished uploads of the current conversation that the next message will carry. */
  draftAttachments: ChatAttachment[];
  /** True once the user locally modified draft attachments in this page lifetime; prevents stale restore overwrite. */
  draftAttachmentsDirty: boolean;
  lastOpenMode: OpenAIDockMode;
  mode: AIDockMode;
  pageContextDeclaration: PageContextDeclaration | null;
  /** Context of a restored conversation, held until the page declares its own context again. */
  restoredPageContext: PageContextDeclaration | null;
  sessionContextMode: AIDockSessionContextMode;
  sessionId: string | null;
  transcript: TranscriptEntry[];
  /**
   * 助手页的对话层是否摊开。用户收起后回到案头，对话还在；再发一句话或新开对话时重新摊开。
   * 放在这里是为了换页再回来仍记得用户的选择。
   */
  chatSheetOpen: boolean;
  setChatSheetOpen: (open: boolean) => void;
  confirmationResults: Record<string, UserActionOutcome>;
  collection: PendingCollection | null;
  applyConfirmationResult: (sessionId: string, responseId: string | null, result: ProjectedResponse) => void;
  appendTranscript: (entry: TranscriptEntry) => void;
  /**
   * Bumped whenever the transcript is replaced by a new or a saved conversation; a reply or
   * confirmation started under an older generation is dropped even on the same session id.
   */
  conversationGeneration: number;
  /**
   * The saved conversation opened from history, while it is the current one. Without its
   * client session id it can only be viewed; account-wide recovery cards stay hidden for it.
   */
  savedConversation: SavedConversation | null;
  /**
   * Opens a saved conversation in place of the current one; nothing of the old one is kept.
   * ``historyId`` is the history row; ``clientSessionId`` is the local id it was started with,
   * null opens it view-only.
   */
  openConversation: (
    historyId: string,
    clientSessionId: string | null,
    transcript: TranscriptEntry[],
    reportJobIds?: readonly string[],
  ) => void;
  /** An export accepted from this live entry: its progress card shows on the entry. */
  attachReportJob: (entry: TranscriptEntry, jobId: string) => void;
  /** Settles a sheet fill plan card of the current transcript: accepted job or cancelled. */
  settleSheetFill: (responseId: string, outcome: { readonly jobId: string } | 'cancelled') => void;
  /** Merges a single-branch continuation into an existing multi-source transcript entry in-place. */
  updateMultiSourceEntry: (
    entry: TranscriptEntry,
    multiSource: MultiSourceResultView,
    text: string,
    hasMultiSourceAnswer?: boolean,
  ) => void;
  invalidateSourceAction: (reference: string) => void;
  clearSession: () => void;
  clearPageContext: (expectedSurfaceId?: string) => void;
  closeDock: () => void;
  dismissContextNotice: () => void;
  ensureSession: () => string;
  openDock: () => void;
  registerPageContext: (candidate: unknown) => void;
  restoreSession: (restored: RestoredDockSession) => void;
  setCollection: (collection: PendingCollection | null) => void;
  setDraft: (draft: string) => void;
  setVerifiedNormalDraft: (
    draft: string,
    source: NormalDraftSource,
    deskContext?: DeskChatContext | null,
  ) => void;
  /** Prefill or return a draft from a known restricted/temporary source (never restored across reauth). */
  setRestrictedDraft: (draft: string, deskContext?: DeskChatContext | null) => void;
  invalidateDraftClassification: () => void;
  setPendingDeskContext: (context: DeskChatContext | null) => void;
  setDraftAttachments: (attachments: ChatAttachment[]) => void;
  /** Remove or confirm a single restored attachment after live server revalidation without touching newer edits. */
  settleRestoredAttachment: (
    artifactId: string,
    outcome: 'valid' | 'invalid',
    expectedSessionId: string | null,
    expectedConversationGeneration: number,
  ) => void;
  setMode: (mode: AIDockMode) => void;
  startNewSession: () => void;
}

function newSessionId(): string {
  return randomUuid();
}

function authorityScopeChanged(
  previous: PageContextDeclaration,
  next: PageContextDeclaration,
): boolean {
  return (
    previous.visibility !== next.visibility ||
    previous.organization_scope?.tenant_id !== next.organization_scope?.tenant_id ||
    previous.organization_scope?.organization_id !==
      next.organization_scope?.organization_id ||
    previous.organization_scope?.department_id !==
      next.organization_scope?.department_id
  );
}

function pageBindingChanged(
  previous: PageContextDeclaration,
  next: PageContextDeclaration,
): boolean {
  return (
    previous.surface_id !== next.surface_id ||
    previous.selected_metric !== next.selected_metric ||
    JSON.stringify(previous.work_object_refs) !==
      JSON.stringify(next.work_object_refs) ||
    JSON.stringify(previous.source_refs) !== JSON.stringify(next.source_refs) ||
    JSON.stringify(previous.filters) !== JSON.stringify(next.filters) ||
    JSON.stringify(previous.allowed_capabilities) !==
      JSON.stringify(next.allowed_capabilities)
  );
}

function withoutSourceAction(transcript: TranscriptEntry[], reference: string): TranscriptEntry[] {
  return transcript.map((entry) => {
    if (entry.role !== 'assistant' || entry.multiSource === undefined) return entry;
    const branches = entry.multiSource.branches;
    const updated = branches.map((branch) => {
      if (!branch.actions.some((action) => action.reference === reference)) return branch;
      return { ...branch, actions: branch.actions.filter((action) => action.reference !== reference) };
    });
    return updated.some((branch, index) => branch !== branches[index])
      ? { ...entry, multiSource: { ...entry.multiSource, branches: updated } }
      : entry;
  });
}

function appendEntry(transcript: TranscriptEntry[], entry: TranscriptEntry): TranscriptEntry[] {
  if (entry.role === 'user' || entry.invalidatedSourceActionRef === undefined) return [...transcript, entry];
  const { invalidatedSourceActionRef, ...reply } = entry;
  return [...withoutSourceAction(transcript, invalidatedSourceActionRef), reply];
}

export const useAIDockStore = create<AIDockState>((set, get) => ({
  imSource: null,
  setIMSource: (imSource) =>
    set((state) => ({
      imSource,
      verifiedNormalDraft: imSource === null ? state.verifiedNormalDraft : null,
      draftRestricted: imSource !== null ? true : (state.draft.trim().length === 0 ? false : state.draftRestricted),
    })),
  contextNotice: null,
  draft: '',
  verifiedNormalDraft: null,
  draftRestricted: false,
  pendingDeskContext: null,
  draftAttachments: [],
  draftAttachmentsDirty: false,
  lastOpenMode: 'drawer',
  mode: 'closed',
  pageContextDeclaration: null,
  restoredPageContext: null,
  sessionContextMode: 'page',
  sessionId: null,
  transcript: [],
  chatSheetOpen: true,
  setChatSheetOpen: (chatSheetOpen) => set({ chatSheetOpen }),
  confirmationResults: {},
  collection: null,
  applyConfirmationResult: (sessionId, responseId, result) =>
    set((state) => {
      if (state.sessionId !== sessionId) return state;
      const outcome = result.actionOutcome;
      const terminal = outcome !== null && outcome !== 'action_gate_unavailable';
      const known = responseId !== null && state.transcript.some(
        (entry) => entry.role === 'assistant' && entry.responseId === responseId && entry.confirm !== null,
      );
      return {
        transcript: appendEntry(state.transcript, result),
        confirmationResults: terminal && known
          ? { ...state.confirmationResults, [responseId]: outcome }
          : state.confirmationResults,
      };
    }),
  appendTranscript: (entry) =>
    set((state) => ({
      transcript: appendEntry(state.transcript, entry),
      chatSheetOpen: entry.role === 'user' ? true : state.chatSheetOpen,
    })),
  conversationGeneration: 0,
  savedConversation: null,
  openConversation: (historyId, clientSessionId, transcript, reportJobIds) =>
    set((state) => {
      const sessionId = clientSessionId ?? newSessionId();
      return {
        conversationGeneration: state.conversationGeneration + 1,
        savedConversation: {
          sessionId,
          continuable: clientSessionId !== null,
          historyId,
          reportJobIds: reportJobIds ?? [],
        },
        imSource: null,
        contextNotice: null,
        draft: '',
        verifiedNormalDraft: null,
        draftRestricted: false,
        pendingDeskContext: null,
        draftAttachments: [],
        draftAttachmentsDirty: false,
        pageContextDeclaration:
          state.pageContextDeclaration === null
            ? null
            : createGeneralPageContext(state.pageContextDeclaration),
        restoredPageContext: null,
        sessionContextMode: 'general',
        sessionId,
        transcript,
        chatSheetOpen: true,
        confirmationResults: {},
        collection: null,
      };
    }),
  attachReportJob: (entry, jobId) =>
    set((state) => ({
      transcript: state.transcript.map((item) =>
        item === entry && item.role === 'assistant' ? { ...item, reportJobId: jobId } : item),
    })),
  settleSheetFill: (responseId, outcome) =>
    set((state) => ({
      transcript: state.transcript.map((entry) =>
        entry.role === 'assistant' && entry.responseId === responseId
          && entry.sheetFillPlan !== undefined && entry.reportJobId === undefined
          && entry.sheetFillCancelled === undefined
          ? outcome === 'cancelled'
            ? { ...entry, sheetFillCancelled: true }
            : { ...entry, reportJobId: outcome.jobId }
          : entry),
    })),
  updateMultiSourceEntry: (target, multiSource, text, hasMultiSourceAnswer) =>
    set((state) => ({
      transcript: state.transcript.map((item) =>
        item === target && item.role === 'assistant'
          ? {
              ...item,
              text,
              hasMultiSourceAnswer: hasMultiSourceAnswer === true ? true : undefined,
              presentationKind:
                item.confirm !== null
                  ? 'confirmation'
                  : multiSource.completion === 'none'
                    ? 'denied'
                    : 'completed',
              multiSource,
            }
          : item),
    })),
  invalidateSourceAction: (reference) =>
    set((state) => ({ transcript: withoutSourceAction(state.transcript, reference) })),
  clearSession: () =>
    set((state) => ({
      conversationGeneration: state.conversationGeneration + 1,
      imSource: null,
      draft: '',
      verifiedNormalDraft: null,
      draftRestricted: false,
      pendingDeskContext: null,
      draftAttachments: [],
      draftAttachmentsDirty: false,
      lastOpenMode: 'drawer',
      mode: 'closed',
      contextNotice: null,
      pageContextDeclaration: null,
      restoredPageContext: null,
      sessionContextMode: 'page',
      sessionId: null,
      transcript: [],
      chatSheetOpen: true,
      confirmationResults: {},
      collection: null,
      savedConversation: null,
    })),
  clearPageContext: (expectedSurfaceId) =>
    set((state) => {
      const current = state.pageContextDeclaration;
      if (current === null && state.restoredPageContext !== null && (expectedSurfaceId === undefined
          || state.restoredPageContext.surface_id === expectedSurfaceId)) {
        // Left before the page declared again: the restored binding no longer applies.
        return { restoredPageContext: null, verifiedNormalDraft: null };
      }
      if (current === null) {
        return expectedSurfaceId === undefined && state.sessionContextMode === 'general'
          ? { sessionContextMode: 'page', verifiedNormalDraft: null }
          : state;
      }
      if (
        expectedSurfaceId !== undefined &&
        current.surface_id !== expectedSurfaceId
      ) {
        return state;
      }
      return {
        pageContextDeclaration: null,
        contextNotice: '页面上下文已移除；AI 不会继续读取离开的页面。',
        sessionContextMode: 'page',
        verifiedNormalDraft: null,
      };
    }),
  closeDock: () => set({ mode: 'closed' }),
  dismissContextNotice: () => set({ contextNotice: null }),
  ensureSession: () => {
    const existing = get().sessionId;
    if (existing !== null) {
      return existing;
    }
    const sessionId = newSessionId();
    set({ sessionId });
    return sessionId;
  },
  openDock: () => set((state) => ({ mode: state.lastOpenMode })),
  registerPageContext: (candidate) => {
    let parsed: PageContextDeclaration;
    try {
      parsed = parsePageContext(candidate);
    } catch (error) {
      if (!(error instanceof PageContextValidationError)) {
        throw error;
      }
      set({
        contextNotice: '当前页面上下文不可用；AI 不会读取本页数据。',
        pageContextDeclaration: null,
        verifiedNormalDraft: null,
      });
      return;
    }
    set((state) => {
      const next =
        state.sessionContextMode === 'general'
          ? createGeneralPageContext(parsed)
          : parsed;
      // A restored conversation is checked against the context it was captured under, with the
      // same isolation rules as a live one; only an unchanged context keeps it.
      const previous = state.pageContextDeclaration ?? state.restoredPageContext;
      if (previous === null) {
        if (
          state.sessionId !== null ||
          state.transcript.length > 0 ||
          state.draft.length > 0
        ) {
          return {
            conversationGeneration: state.conversationGeneration + 1,
            contextNotice: '页面上下文已重新建立；已默认开始新的临时对话。',
            draft: '',
            verifiedNormalDraft: null,
            draftRestricted: false,
            pendingDeskContext: null,
            draftAttachments: [],
            draftAttachmentsDirty: false,
            pageContextDeclaration: next,
            sessionId: null,
            transcript: [],
            confirmationResults: {},
            collection: null,
            savedConversation: null,
          };
        }
        return { contextNotice: null, pageContextDeclaration: next, verifiedNormalDraft: null };
      }
      if (authorityScopeChanged(previous, next)) {
        return {
          conversationGeneration: state.conversationGeneration + 1,
          contextNotice: '权限或数据范围已切换；已默认开始新的临时对话。',
          draft: '',
          verifiedNormalDraft: null,
          draftRestricted: false,
          pendingDeskContext: null,
          draftAttachments: [],
          draftAttachmentsDirty: false,
          pageContextDeclaration: next,
          restoredPageContext: null,
          sessionId: null,
          transcript: [],
          confirmationResults: {},
          collection: null,
          savedConversation: null,
        };
      }
      if (pageBindingChanged(previous, next)) {
        return {
          conversationGeneration: state.conversationGeneration + 1,
          contextNotice: '页面对象或筛选已切换；已默认开始新的临时对话。',
          draft: '',
          verifiedNormalDraft: null,
          draftRestricted: false,
          pendingDeskContext: null,
          draftAttachments: [],
          draftAttachmentsDirty: false,
          pageContextDeclaration: next,
          restoredPageContext: null,
          sessionId: null,
          transcript: [],
          confirmationResults: {},
          collection: null,
          savedConversation: null,
        };
      }
      const nextKey = pageContextFingerprint(next);
      return {
        pageContextDeclaration: next,
        restoredPageContext: null,
        verifiedNormalDraft:
          state.verifiedNormalDraft !== null && state.verifiedNormalDraft.pageContextKey === nextKey
            ? state.verifiedNormalDraft
            : null,
      };
    });
  },
  restoreSession: (restored) =>
    set((state) => {
      const applyDraft = state.draft.length === 0 && restored.draft.length > 0;
      const draftUpdate = applyDraft ? { draft: restored.draft } : {};
      const occupiedEmptySameSession =
        state.sessionId !== null
        && state.sessionId === restored.sessionId
        && state.transcript.length === 0
        && state.savedConversation === null
        && state.collection === null
        && Object.keys(state.confirmationResults).length === 0;
      if (state.sessionId !== null && !occupiedEmptySameSession) return draftUpdate;
      const current = state.pageContextDeclaration;
      if (current !== null && (restored.pageContext === null
          || authorityScopeChanged(restored.pageContext, current)
          || pageBindingChanged(restored.pageContext, current))) {
        // The page already declared a different context: same outcome as a live context switch.
        return { contextNotice: '页面上下文已重新建立；已默认开始新的临时对话。' };
      }
      // The reference lands with the conversation it belongs to, or not at all.
      const collection = restored.collection !== null
        && restored.collection.sessionId === restored.sessionId ? restored.collection : null;
      const nextConversationGeneration = state.conversationGeneration + 1;
      const restoredCard =
        applyDraft && restored.draftVerified === true
        && isPersistableNormalDeskContext(restored.pendingDeskContext)
          ? restored.pendingDeskContext
          : null;
      const verifiedNormalDraft: VerifiedNormalDraft | null =
        applyDraft && restored.draftVerified === true && restored.draft.trim().length > 0
          ? {
              text: restored.draft,
              source: restoredCard !== null ? 'normal_desk_card' : 'restored_verified_normal',
              sessionId: restored.sessionId,
              conversationGeneration: nextConversationGeneration,
              deskCardId: restoredCard?.card_id ?? null,
              pageContextKey: pageContextFingerprint(current ?? restored.pageContext),
            }
          : null;
      const applyAttachments = !state.draftAttachmentsDirty && state.draftAttachments.length === 0;
      return {
        ...draftUpdate,
        verifiedNormalDraft,
        draftRestricted: false,
        pendingDeskContext: restoredCard,
        conversationGeneration: nextConversationGeneration,
        sessionId: restored.sessionId,
        sessionContextMode: restored.sessionContextMode,
        transcript: restored.collectionLost && collection === null
          ? [...restored.transcript, projectTextResponse(COLLECTION_LOST_NOTICE, 'session')]
          : restored.transcript,
        confirmationResults: restored.confirmationResults,
        restoredPageContext: current === null ? restored.pageContext : null,
        collection,
        draftAttachments: applyAttachments ? (restored.draftAttachments ?? []) : state.draftAttachments,
        draftAttachmentsDirty: state.draftAttachmentsDirty,
        savedConversation: restored.savedConversation ?? null,
        chatSheetOpen: restored.chatSheetOpen ?? false,
      };
    }),
  setCollection: (collection) =>
    set((state) => ({
      collection,
      verifiedNormalDraft: collection === null ? state.verifiedNormalDraft : null,
    })),
  setDraft: (draft) =>
    set((state) => ({
      draft,
      verifiedNormalDraft:
        state.verifiedNormalDraft !== null && state.verifiedNormalDraft.text === draft
          ? state.verifiedNormalDraft
          : null,
      draftRestricted: draft.trim().length === 0 ? false : state.draftRestricted,
    })),
  setVerifiedNormalDraft: (draft, source, deskContext) =>
    set((state) => {
      const nextDeskContext =
        deskContext !== undefined ? deskContext : state.pendingDeskContext;
      if (!draft.trim()) {
        return { draft, pendingDeskContext: nextDeskContext, verifiedNormalDraft: null, draftRestricted: false };
      }
      if (source === 'normal_desk_card' && !isPersistableNormalDeskContext(nextDeskContext)) {
        return {
          draft,
          pendingDeskContext: nextDeskContext,
          verifiedNormalDraft: null,
          draftRestricted: isSensitiveDeskContext(nextDeskContext),
        };
      }
      const activePageContext = state.pageContextDeclaration ?? state.restoredPageContext;
      return {
        draft,
        pendingDeskContext: nextDeskContext,
        draftRestricted: false,
        verifiedNormalDraft: {
          text: draft,
          source,
          sessionId: state.sessionId,
          conversationGeneration: state.conversationGeneration,
          deskCardId:
            source === 'normal_desk_card' && nextDeskContext !== null
              ? nextDeskContext.card_id
              : null,
          pageContextKey: pageContextFingerprint(activePageContext),
        },
      };
    }),
  setRestrictedDraft: (draft, deskContext) =>
    set({
      draft,
      verifiedNormalDraft: null,
      draftRestricted: draft.trim().length > 0,
      ...(deskContext !== undefined ? { pendingDeskContext: deskContext } : {}),
    }),
  invalidateDraftClassification: () => set({ verifiedNormalDraft: null }),
  setPendingDeskContext: (pendingDeskContext) =>
    set((state) => {
      const keepTag =
        state.verifiedNormalDraft !== null &&
        (state.verifiedNormalDraft.source !== 'normal_desk_card' ||
          (pendingDeskContext !== null &&
            pendingDeskContext.card_id === state.verifiedNormalDraft.deskCardId &&
            isPersistableNormalDeskContext(pendingDeskContext)));
      return {
        pendingDeskContext,
        verifiedNormalDraft: keepTag ? state.verifiedNormalDraft : null,
        draftRestricted: isSensitiveDeskContext(pendingDeskContext)
          ? true
          : state.draft.trim().length === 0
            ? false
            : state.draftRestricted,
      };
    }),
  setDraftAttachments: (draftAttachments) =>
    set((state) => ({
      draftAttachments,
      draftAttachmentsDirty: true,
      verifiedNormalDraft:
        draftAttachments.length === 0 || state.verifiedNormalDraft?.source !== 'normal_desk_card'
          ? state.verifiedNormalDraft
          : null,
    })),
  settleRestoredAttachment: (
    artifactId,
    outcome,
    expectedSessionId,
    expectedConversationGeneration,
  ) =>
    set((state) => {
      if (
        state.sessionId !== expectedSessionId ||
        state.conversationGeneration !== expectedConversationGeneration
      ) {
        return state;
      }
      const exists = state.draftAttachments.some(
        (item) => item.artifact_id === artifactId && item.needsReverify === true,
      );
      if (!exists) return state;
      if (outcome === 'invalid') {
        return {
          draftAttachments: state.draftAttachments.filter(
            (item) => item.artifact_id !== artifactId,
          ),
        };
      }
      return {
        draftAttachments: state.draftAttachments.map((item) => {
          if (item.artifact_id !== artifactId || item.needsReverify !== true) return item;
          return {
            artifact_id: item.artifact_id,
            filename: item.filename,
            sheetNames: item.sheetNames,
            ...(item.expires_at === undefined ? {} : { expires_at: item.expires_at }),
            ...(item.sessionId === undefined ? {} : { sessionId: item.sessionId }),
          };
        }),
      };
    }),
  setMode: (mode) =>
    set((state) => ({
      lastOpenMode: mode === 'closed' ? state.lastOpenMode : mode,
      mode,
    })),
  startNewSession: () =>
    set((state) => ({
      conversationGeneration: state.conversationGeneration + 1,
      savedConversation: null,
      imSource: null,
      contextNotice: '已新建通用会话；当前上下文不带工作事项引用。',
      draft: '',
      verifiedNormalDraft: null,
      draftRestricted: false,
      pendingDeskContext: null,
      draftAttachments: [],
      draftAttachmentsDirty: false,
      pageContextDeclaration:
        state.pageContextDeclaration === null
          ? null
          : createGeneralPageContext(state.pageContextDeclaration),
      restoredPageContext: null,
      sessionContextMode: 'general',
      sessionId: newSessionId(),
      transcript: [],
      chatSheetOpen: true,
      confirmationResults: {},
      collection: null,
    })),
}));
