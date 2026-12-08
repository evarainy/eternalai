import { useEffect, useRef } from 'react';
import { create } from 'zustand';
import type { SkillSelection } from '../features/my-skills/useSkillMention';
import { getReturnPath } from '../pages/loginNavigation';
import {
  pageContextFingerprint,
  useAIDockStore,
} from '../stores/aiDockStore';
import type {
  AIDockMode,
  ChatAttachment,
  PendingCollection,
  SavedConversation,
  TranscriptEntry,
  VerifiedNormalDraft,
} from '../stores/aiDockStore';
import { PAGE_CONTEXT_SENSITIVE_VALUE_PATTERNS, parsePageContext } from '../contracts/pageContext';
import type { PageContextDeclaration } from '../contracts/pageContext';
import {
  buildDeskChatContext,
  DESK_CARD_LABELS,
  isPersistableNormalDeskContext,
  isSensitiveDeskContext,
} from '../contracts/deskContext';
import {
  multiSourceSafeSummaryText,
  sanitizeMultiSourceForPersistence,
} from '../contracts/multiSourceResult';
import { isTemporaryChatReply, type PresentationKind, type ProjectedResponse } from '../contracts/runtimeProjection';
import type {
  DeskChatContext,
  DeskChatContextCardId,
} from '../generated/runtime/runtime.schemas';
import { useAuthStore } from '../stores/authStore';
import { setBeforeInvalidate } from '../stores/sessionDraftStore';
import type { InvalidateReason } from '../stores/sessionDraftStore';
import type { UserActionOutcome } from '../contracts/userActionOutcome';
import { checkFileArtifactAccess } from '../features/chat-upload/chatUploadApi';
import { useIdentityQuery } from './identity';

/**
 * One-shot restore for a re-login in this tab (D1: 401 keeps unsent input and the page).
 *
 * Persistent storage (`sessionStorage`) only ever receives explicitly verified-normal unmodified
 * drafts, sanitized settled normal transcript branches, server-sealed unexpired safe attachments,
 * and normalized page forms. Unclassified or user-edited ordinary drafts NEVER enter
 * `sessionStorage`/`localStorage`/URL; they are held strictly in module memory across a same-tab
 * SPA 401 -> /login -> return round-trip, bound to the original account scope/session/context,
 * restored once only after a fresh `/me` confirms the same principal, and discarded on pagehide,
 * BFCache, logout, principal change, account switch, or mismatch. Nothing is ever auto-sent.
 */

export const REAUTH_STORAGE_KEY = 'eternalai.reauth.v1';

export const REAUTH_NOTICES = {
  sealed: '登录已失效，请重新登录。重新登录同一账号后，将回到刚才的页面并恢复未发送的内容。',
  expired: '登录已失效，请重新登录。',
  principalChanged: '您的账号权限已变更，请重新登录。为安全起见，未发送的内容不会恢复。',
} as const;

type OpenDockMode = Exclude<AIDockMode, 'closed'>;

interface DockSnapshot {
  draft: string;
  /** Explicit provenance flag; old or unverified snapshots without `true` never unseal `draft`. */
  draftVerified?: boolean;
  /** Non-credential strictly-normal card context kept alongside a verified card draft. */
  pendingDeskContext?: DeskChatContext | null;
  skillSelection?: SkillSelection;
  pageContext?: PageContextDeclaration | null;
  mode: AIDockMode;
  lastOpenMode: OpenDockMode;
  sessionContextMode: 'general' | 'page';
  sessionId: string | null;
  transcript: TranscriptEntry[];
  confirmationResults: Record<string, UserActionOutcome>;
  /** Pending D collection reference; absent in copies written before it was kept. */
  collection?: StoredCollection | null;
  /** Finished uploads waiting to be sent; absent in copies written before they were kept. */
  draftAttachments?: ChatAttachment[];
  /** History origin of the conversation and whether it can continue; absent in older copies. */
  savedConversation?: SavedConversation | null;
}

/** A pending collection without its generation: generations restart on a full reload. */
type StoredCollection = Omit<PendingCollection, 'authGeneration'>;

interface ReauthSnapshot {
  v: 1;
  scope: string;
  generation: number;
  path: string;
  dock: DockSnapshot;
  /** §3.7 unsaved page forms, already normalized by each form's own parser. */
  forms?: Record<string, unknown>;
  returned: string[];
}

export interface UnsentIdentity {
  readonly generation: number;
  readonly sessionId: string;
  readonly requestId: string;
}

interface FormReader {
  read: () => unknown;
  isPristine: () => boolean;
}

let knownScope: { generation: number; scope: string } | null = null;
const formReaders = new Map<string, FormReader>();
let readSkillSelection: ((generation: number) => SkillSelection | null) | null = null;
const usePendingSkillSelection = create<{ pending: {
  scope: string;
  generation: number;
  conversationGeneration: number;
  sessionId: string | null;
  draft: string;
  selection: SkillSelection;
} | null }>(() => ({ pending: null }));
// Restored forms wait here until their component is mounted and still untouched.
const usePendingForms = create<{ forms: Record<string, unknown> }>(() => ({ forms: {} }));
interface PendingMemoryDraft {
  readonly scope: string;
  readonly generation: number;
  readonly path: string;
  readonly sessionId: string | null;
  readonly pageContext: PageContextDeclaration | null;
  readonly mode: AIDockMode;
  readonly lastOpenMode: OpenDockMode;
  readonly sessionContextMode: 'general' | 'page';
  readonly draft: string;
  readonly skillSelection: SkillSelection | null;
}

// Why the session ended in this tab; null until it ends, 'logged_out' for a deliberate logout.
let notice: 'expired' | 'principal_changed' | 'logged_out' | null = null;
// Unclassified in-flight chat requests (requestId -> authGeneration); never persisted or restored.
const inFlightRequests = new Map<string, number>();
// Short-lived in-memory registry for verified-normal submissions; cleared on logout/reauth/pagehide.
const verifiedNormalSubmissions = new Map<
  string,
  { generation: number; sessionId: string; text: string }
>();
// In-memory one-shot draft for same-tab SPA 401 re-login only; NEVER written to persistent storage.
let pendingMemoryDraft: PendingMemoryDraft | null = null;
// Active controller for live ownership/expiry revalidation of restored draft attachments.
let attachmentReverifyController: AbortController | null = null;

/** Secondary defense-in-depth for credentials and ID numbers; never an allowlist gate. */
const CREDENTIAL_OR_ID_PATTERNS: readonly RegExp[] =
  PAGE_CONTEXT_SENSITIVE_VALUE_PATTERNS.map((pattern) => new RegExp(pattern, 'i'));

/** Legacy non-multiSource assistant states proven settled/normal and safe to survive reauth. */
const SETTLED_LEGACY_NORMAL_KINDS: ReadonlySet<PresentationKind> = new Set<PresentationKind>([
  'completed',
  'confirmation',
]);

export function markChatRequestInFlight(requestId: string): void {
  if (requestId.length > 0) {
    inFlightRequests.set(requestId, useAuthStore.getState().generation);
  }
}

export function clearChatRequestInFlight(requestId: string): void {
  inFlightRequests.delete(requestId);
  verifiedNormalSubmissions.delete(requestId);
}

function hasInFlightForGeneration(generation: number): boolean {
  for (const requestGeneration of inFlightRequests.values()) {
    if (requestGeneration === generation) return true;
  }
  return false;
}

function containsCredentialOrIdPattern(text: string): boolean {
  if (!text.trim()) return false;
  return CREDENTIAL_OR_ID_PATTERNS.some((pattern) => pattern.test(text));
}

/**
 * True when the active composer state is tied to a known restricted/temporary/ephemeral context
 * (selected IM messages, a sensitive desk card or restricted prefill/return, or an unanswered
 * temporary clarification/IM summary turn), in which case unsent input and attachments must not
 * survive re-authentication in either persistent storage or memory.
 * Earlier settled mixed multi-source turns do NOT poison subsequent ordinary drafts.
 */
function hasActiveBlockingTemporaryState(dock: {
  readonly pendingDeskContext: DeskChatContext | null;
  readonly imSource: unknown;
  readonly draftRestricted?: boolean;
  readonly transcript: readonly TranscriptEntry[];
}): boolean {
  if (dock.imSource !== null) return true;
  if (dock.draftRestricted === true) return true;
  if (isSensitiveDeskContext(dock.pendingDeskContext)) return true;
  const last = dock.transcript[dock.transcript.length - 1];
  if (last === undefined) return false;
  if (last.role === 'user') {
    return last.temporaryTurn === true || last.ephemeralTurn === true;
  }
  return last.ephemeralTurn === true || last.multiSource?.clarification !== undefined;
}

/**
 * Strict allowlist gate for persisting `draft` into same-tab `sessionStorage`.
 * Only an active, unedited, context-matched trusted normal classification (`normal_desk_card`,
 * `normal_branch_clarify`, `restored_verified_normal`) outside any temporary/restricted context
 * qualifies. Unclassified free text or user-edited drafts NEVER enter `sessionStorage`.
 */
export function canPersistVerifiedNormalDraft(dock: {
  readonly draft: string;
  readonly verifiedNormalDraft: VerifiedNormalDraft | null;
  readonly draftRestricted?: boolean;
  readonly sessionId: string | null;
  readonly conversationGeneration: number;
  readonly pendingDeskContext: DeskChatContext | null;
  readonly pageContextDeclaration: PageContextDeclaration | null;
  readonly restoredPageContext: PageContextDeclaration | null;
  readonly imSource: unknown;
  readonly transcript: readonly TranscriptEntry[];
}): boolean {
  if (!dock.draft.trim()) return false;
  if (hasActiveBlockingTemporaryState(dock)) return false;
  if (containsCredentialOrIdPattern(dock.draft)) return false;
  const tag = dock.verifiedNormalDraft;
  if (tag === null || tag.text !== dock.draft) return false;
  const activePageKey = pageContextFingerprint(
    dock.pageContextDeclaration ?? dock.restoredPageContext,
  );
  if (
    tag.sessionId !== dock.sessionId ||
    tag.conversationGeneration !== dock.conversationGeneration ||
    tag.pageContextKey !== activePageKey
  ) {
    return false;
  }
  if (tag.source === 'normal_desk_card') {
    return (
      isPersistableNormalDeskContext(dock.pendingDeskContext) &&
      dock.pendingDeskContext.card_id === tag.deskCardId
    );
  }
  return dock.pendingDeskContext === null || isPersistableNormalDeskContext(dock.pendingDeskContext);
}

function sanitizeAssistantForPersistence(entry: ProjectedResponse): ProjectedResponse | null {
  if (entry.ephemeralTurn === true) return null;
  if (entry.multiSource !== undefined) {
    const safeMulti = sanitizeMultiSourceForPersistence(entry.temporaryTurn === true
      ? { ...entry.multiSource, retention: 'temporary' }
      : entry.multiSource);
    if (safeMulti === null || safeMulti.completion === 'none') return null;
    const hadTemporary = isTemporaryChatReply(entry);
    return {
      ...entry,
      ...(entry.temporaryTurn === true ? { temporaryTurn: undefined } : {}),
      text: hadTemporary ? multiSourceSafeSummaryText(safeMulti) : entry.text,
      confirm: hadTemporary ? null : entry.confirm,
      ...(entry.multiSource.clarification === undefined && entry.temporaryTurn !== true
        ? {}
        : { responseId: null, mcpRecoveryPath: undefined }),
      multiSource: safeMulti,
    };
  }
  if (entry.temporaryTurn === true) return null;
  if (entry.dFormCollection !== undefined) return entry;
  if (!SETTLED_LEGACY_NORMAL_KINDS.has(entry.presentationKind)) return null;
  return entry;
}

/**
 * Strip unclassified in-flight/unanswered user prompts, ephemeral private-IM Q&As, temporary
 * branches, action short references, and failed/empty/cancelled/blocked turns before writing or
 * unsealing snapshots. Mixed turns keep only independently persistable normal branches.
 */
function sanitizeTranscriptForReauth(transcript: TranscriptEntry[]): TranscriptEntry[] {
  const result: TranscriptEntry[] = [];
  for (let i = 0; i < transcript.length; i += 1) {
    const entry = transcript[i];
    if (entry === undefined) continue;
    if (entry.role === 'user') {
      if (entry.requestId !== undefined && inFlightRequests.has(entry.requestId)) {
        continue;
      }
      const next = transcript[i + 1];
      // Unanswered user entries have never been classified by the backend and must not persist.
      if (next === undefined || next.role !== 'assistant') {
        continue;
      }
      i += 1;
      if (entry.ephemeralTurn === true || next.ephemeralTurn === true) {
        continue;
      }
      if (entry.temporaryTurn === true) {
        const safeAssistant = next.multiSource !== undefined
          ? sanitizeAssistantForPersistence({ ...next, temporaryTurn: true })
          : null;
        if (safeAssistant !== null) {
          result.push(safeAssistant);
        }
        continue;
      }
      if (next.multiSource !== undefined) {
        const temporaryTurn = isTemporaryChatReply(next);
        const emptyTurn = next.multiSource.completion === 'none';
        const safeAssistant = sanitizeAssistantForPersistence(next);
        if (
          !temporaryTurn &&
          !emptyTurn &&
          safeAssistant !== null &&
          !containsCredentialOrIdPattern(entry.text)
        ) {
          result.push(entry);
        }
        if (safeAssistant !== null) {
          result.push(safeAssistant);
        }
        continue;
      }
      const safeAssistant = sanitizeAssistantForPersistence(next);
      if (safeAssistant === null) {
        continue;
      }
      if (!containsCredentialOrIdPattern(entry.text)) {
        result.push(entry);
      }
      result.push(safeAssistant);
      continue;
    }
    const safeAssistant = sanitizeAssistantForPersistence(entry);
    if (safeAssistant !== null) {
      result.push(safeAssistant);
    }
  }
  return result;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function readStored(): ReauthSnapshot | null {
  try {
    const raw = window.sessionStorage.getItem(REAUTH_STORAGE_KEY);
    if (raw === null) return null;
    const parsed: unknown = JSON.parse(raw);
    if (!isRecord(parsed) || parsed.v !== 1 || typeof parsed.scope !== 'string'
        || typeof parsed.generation !== 'number' || typeof parsed.path !== 'string'
        || !Array.isArray(parsed.returned) || !isRecord(parsed.dock)) return null;
    const dock = parsed.dock;
    if (typeof dock.draft !== 'string' || !Array.isArray(dock.transcript)
        || !(dock.sessionId === null || typeof dock.sessionId === 'string')
        || !isRecord(dock.confirmationResults)
        || !(parsed.forms === undefined || isRecord(parsed.forms))) return null;
    return parsed as unknown as ReauthSnapshot;
  } catch {
    return null;
  }
}

function writeStored(snapshot: ReauthSnapshot): void {
  try {
    window.sessionStorage.setItem(REAUTH_STORAGE_KEY, JSON.stringify(snapshot));
  } catch {
    removeStored();
  }
}

function removeStored(): void {
  try {
    window.sessionStorage.removeItem(REAUTH_STORAGE_KEY);
  } catch { /* Storage unavailable: nothing was kept either. */ }
}

function captureForReauth(
  reason: InvalidateReason,
  previous: { status: string; generation: number },
): void {
  const next = useAuthStore.getState();
  if (reason === 'dispose') {
    pendingMemoryDraft = null;
    return;
  }
  if (reason === 'pageshow') {
    // Restored from the back/forward cache with live state: no reauth copy is needed.
    pendingMemoryDraft = null;
    const stored = readStored();
    removeStored();
    // Unsaved forms were reset on pagehide; hand back the copy of this very session only.
    if (stored?.forms !== undefined && knownScope !== null && next.status === 'authenticated'
        && knownScope.generation === next.generation && stored.generation === next.generation
        && stored.scope === knownScope.scope) {
      usePendingForms.setState({ forms: stored.forms });
    }
    return;
  }
  if (reason === 'pagehide') {
    // Unclassified drafts never survive page destruction or BFCache boundaries.
    pendingMemoryDraft = null;
  }
  if (reason === 'auth' && next.status === 'authenticated') {
    notice = null;
    usePendingSkillSelection.setState({ pending: null });
    // Cross-tab account switch (authenticated -> authenticated) drops any prior in-memory draft.
    if (previous.status === 'authenticated') {
      pendingMemoryDraft = null;
    }
    return;
  }
  if (previous.status !== 'authenticated' || (reason !== 'auth' && reason !== 'pagehide')) return;
  if (reason === 'auth') {
    pendingMemoryDraft = null;
    if (notice === null) notice = 'expired';
  }
  const forms = captureForms();
  const pendingSelection = usePendingSkillSelection.getState().pending;
  if (reason === 'auth') {
    usePendingForms.setState({ forms: {} });
    usePendingSkillSelection.setState({ pending: null });
  }
  if (reason === 'pagehide') {
    verifiedNormalSubmissions.clear();
  }
  attachmentReverifyController?.abort();
  attachmentReverifyController = null;
  if (knownScope === null || knownScope.generation !== previous.generation) return;
  const dock = useAIDockStore.getState();
  const hasInFlight = hasInFlightForGeneration(previous.generation);
  const blockingTemporary = hasActiveBlockingTemporaryState(dock) || hasInFlight;
  const persistDraft = !hasInFlight && canPersistVerifiedNormalDraft(dock);
  const safeDraft = persistDraft ? dock.draft : '';
  const safePendingDeskContext =
    persistDraft &&
    dock.verifiedNormalDraft?.source === 'normal_desk_card' &&
    isPersistableNormalDeskContext(dock.pendingDeskContext)
      ? dock.pendingDeskContext
      : null;
  const readActiveSkillSelection = (draftText: string): SkillSelection | null => {
    const rawSelection = readSkillSelection !== null
      ? readSkillSelection(previous.generation)
      : pendingSelection !== null
        && pendingSelection.scope === knownScope?.scope
        && pendingSelection.generation === previous.generation
        && pendingSelection.conversationGeneration === dock.conversationGeneration
        && pendingSelection.sessionId === dock.sessionId
        && pendingSelection.draft === draftText
        ? pendingSelection.selection
        : null;
    return storedSkillSelection(rawSelection, draftText);
  };
  const skillSelection = persistDraft ? readActiveSkillSelection(safeDraft) : null;
  const safeTranscript = sanitizeTranscriptForReauth(dock.transcript);
  const keepAttachments = !blockingTemporary;
  const safeAttachments = keepAttachments
    ? storedAttachments(dock.draftAttachments, {
        expectedSessionId: dock.sessionId,
        nowMs: Date.now(),
        requireUnexpired: true,
      })
    : [];
  const returnPath = getReturnPath({ from: `${window.location.pathname}${window.location.search}` });
  const activePageContext = dock.pageContextDeclaration ?? dock.restoredPageContext;
  if (
    reason === 'auth' &&
    next.status === 'unauthenticated' &&
    !persistDraft &&
    !blockingTemporary &&
    dock.draft.trim().length > 0 &&
    !containsCredentialOrIdPattern(dock.draft)
  ) {
    pendingMemoryDraft = {
      scope: knownScope.scope,
      generation: previous.generation,
      path: returnPath,
      sessionId: dock.sessionId,
      pageContext: activePageContext,
      mode: dock.mode,
      lastOpenMode: dock.lastOpenMode,
      sessionContextMode: dock.sessionContextMode,
      draft: dock.draft,
      skillSelection: readActiveSkillSelection(dock.draft),
    };
  }
  writeStored({
    v: 1,
    scope: knownScope.scope,
    generation: previous.generation,
    path: returnPath,
    dock: {
      draft: safeDraft,
      draftVerified: persistDraft,
      ...(safePendingDeskContext === null ? {} : { pendingDeskContext: safePendingDeskContext }),
      ...(skillSelection === null ? {} : { skillSelection }),
      pageContext: activePageContext,
      mode: dock.mode,
      lastOpenMode: dock.lastOpenMode,
      sessionContextMode: dock.sessionContextMode,
      sessionId: dock.sessionId,
      transcript: safeTranscript,
      confirmationResults: dock.confirmationResults,
      collection: dock.collection === null
        || dock.collection.authGeneration !== previous.generation
        || dock.collection.sessionId !== dock.sessionId ? null : {
          reference: dock.collection.reference,
          sessionId: dock.collection.sessionId,
          serverSessionId: dock.collection.serverSessionId,
          ownerKey: dock.collection.ownerKey,
        },
      draftAttachments: safeAttachments,
      savedConversation: dock.savedConversation,
    },
    forms,
    returned: [],
  });
}

function captureForms(): Record<string, unknown> {
  const forms = { ...usePendingForms.getState().forms };
  for (const [name, reader] of formReaders) {
    if (!reader.isPristine()) forms[name] = reader.read();
  }
  return forms;
}

setBeforeInvalidate(captureForReauth);
if (import.meta.hot) import.meta.hot.dispose(() => setBeforeInvalidate(null));

/** Logout and principal change: forget every copy before the state transition can capture it. */
export function discardReauthSnapshot(reason: 'logged_out' | 'principal_changed'): void {
  knownScope = null;
  notice = reason;
  inFlightRequests.clear();
  verifiedNormalSubmissions.clear();
  pendingMemoryDraft = null;
  attachmentReverifyController?.abort();
  attachmentReverifyController = null;
  usePendingForms.setState({ forms: {} });
  usePendingSkillSelection.setState({ pending: null });
  removeStored();
}

export function hasReauthSnapshot(): boolean {
  return readStored() !== null || pendingMemoryDraft !== null;
}

export function peekReauthPath(): string | undefined {
  return readStored()?.path ?? pendingMemoryDraft?.path;
}

export function reauthLoginNotice(): string | null {
  if (notice === 'principal_changed') return REAUTH_NOTICES.principalChanged;
  if (hasReauthSnapshot()) return REAUTH_NOTICES.sealed;
  return notice === 'expired' ? REAUTH_NOTICES.expired : null;
}

/**
 * A 401 for a sent message puts it back, but only into the copy captured for that submission.
 * Idempotent; any other state (consumed, discarded, another account or generation) is untouched.
 * The message's frozen attachments go back to the waiting attachments of the same conversation.
 */
export function returnUnsentMessage(
  identity: UnsentIdentity, message: string, attachments: readonly ChatAttachment[] = [],
  selection: SkillSelection | null = null,
): void {
  if (inFlightRequests.has(identity.requestId) || containsCredentialOrIdPattern(message)) return;
  const verified = verifiedNormalSubmissions.get(identity.requestId);
  if (
    verified === undefined ||
    verified.generation !== identity.generation ||
    verified.sessionId !== identity.sessionId ||
    verified.text !== message
  ) {
    return;
  }
  const snapshot = readStored();
  if (snapshot === null || snapshot.generation !== identity.generation
      || snapshot.dock.sessionId !== identity.sessionId
      || snapshot.returned.includes(identity.requestId)) return;
  const index = snapshot.dock.transcript.findIndex((entry) =>
    entry.role === 'user' && entry.requestId === identity.requestId);
  if (index === -1) return;
  const draft = snapshot.dock.draftVerified === true ? snapshot.dock.draft : '';
  const kept = storedSkillSelection(snapshot.dock.skillSelection, draft);
  const offset = message.length + 1;
  const skillSelection = storedSkillSelection(selection, message) ?? (
    kept?.span == null ? undefined : {
      ...kept, span: { ...kept.span, start: kept.span.start + offset, end: kept.span.end + offset },
    }
  );
  const nowMs = Date.now();
  const waiting = storedAttachments(snapshot.dock.draftAttachments, {
    expectedSessionId: snapshot.dock.sessionId,
    nowMs,
    requireUnexpired: true,
  });
  const returned = storedAttachments(attachments, {
    expectedSessionId: snapshot.dock.sessionId,
    nowMs,
    requireUnexpired: true,
  }).filter((attachment) =>
    !waiting.some((keptItem) => keptItem.artifact_id === attachment.artifact_id));
  verifiedNormalSubmissions.delete(identity.requestId);
  writeStored({
    ...snapshot,
    dock: {
      ...snapshot.dock,
      draft: draft.length > 0 ? `${message}\n${draft}` : message,
      draftVerified: true,
      skillSelection,
      transcript: snapshot.dock.transcript.filter((_, position) => position !== index),
      draftAttachments: [...returned, ...waiting].slice(0, MAX_DRAFT_ATTACHMENTS),
    },
    returned: [...snapshot.returned, identity.requestId],
  });
}

function storedSkillSelection(value: unknown, draft: string): SkillSelection | null {
  if (!isRecord(value) || typeof value.skillId !== 'string' || value.skillId.length === 0
      || typeof value.name !== 'string' || value.name.length === 0 || !isRecord(value.span)
      || !(value.typed === undefined || typeof value.typed === 'boolean')) return null;
  const { start, end, text } = value.span;
  if (typeof start !== 'number' || !Number.isInteger(start) || start < 0
      || typeof end !== 'number' || !Number.isInteger(end) || end <= start || end > draft.length
      || typeof text !== 'string' || draft.slice(start, end) !== text
      || value.span.name !== value.name) return null;
  return { skillId: value.skillId, name: value.name, typed: value.typed,
    span: { name: value.name, text, start, end } };
}

const MAX_DRAFT_ATTACHMENTS = 5;
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * Validate persisted chat attachment metadata. For draft attachments (`requireUnexpired: true`),
 * requires a valid non-expired `expires_at` and matching session binding so expired or cross-session
 * references are never restored; strips any in-memory-only flags.
 */
function storedAttachments(
  value: unknown,
  options?: {
    readonly expectedSessionId?: string | null;
    readonly nowMs?: number;
    readonly requireUnexpired?: boolean;
    readonly markForReverify?: boolean;
  },
): ChatAttachment[] {
  if (!Array.isArray(value) || value.length > MAX_DRAFT_ATTACHMENTS) return [];
  const requireUnexpired = options?.requireUnexpired === true;
  const expectedSessionId = options?.expectedSessionId ?? null;
  const nowMs = options?.nowMs ?? Date.now();
  if (requireUnexpired && expectedSessionId === null) return [];
  const attachments: ChatAttachment[] = [];
  for (const item of value as unknown[]) {
    if (!isRecord(item) || typeof item.artifact_id !== 'string'
        || !UUID_PATTERN.test(item.artifact_id) || typeof item.filename !== 'string'
        || item.filename.length === 0 || item.filename.length > 255
        || !Array.isArray(item.sheetNames) || item.sheetNames.length > 64
        || !item.sheetNames.every((name) => typeof name === 'string' && name.length <= 31)) {
      return [];
    }
    const expiresAt = typeof item.expires_at === 'string' && item.expires_at.length <= 64
      ? item.expires_at : undefined;
    const itemSessionId = typeof item.sessionId === 'string' && item.sessionId.length > 0
      && item.sessionId.length <= 192 ? item.sessionId : undefined;
    if (requireUnexpired) {
      if (expiresAt === undefined) continue;
      const expiryMs = Date.parse(expiresAt);
      if (!Number.isFinite(expiryMs) || expiryMs <= nowMs) continue;
      if (itemSessionId !== undefined && itemSessionId !== expectedSessionId) continue;
    }
    attachments.push({
      artifact_id: item.artifact_id,
      filename: item.filename,
      sheetNames: item.sheetNames as string[],
      ...(expiresAt === undefined ? {} : { expires_at: expiresAt }),
      ...(itemSessionId !== undefined
        ? { sessionId: itemSessionId }
        : expectedSessionId !== null && requireUnexpired
          ? { sessionId: expectedSessionId }
          : {}),
      ...(options?.markForReverify === true ? { needsReverify: true as const } : {}),
    });
  }
  return attachments;
}

function reverifyRestoredAttachments(
  attachments: readonly ChatAttachment[],
  generation: number,
  sessionId: string | null,
  conversationGeneration: number,
): void {
  const pending = attachments.filter((item) => item.needsReverify === true);
  if (pending.length === 0 || sessionId === null) return;
  attachmentReverifyController?.abort();
  const controller = new AbortController();
  attachmentReverifyController = controller;
  for (const item of pending) {
    void checkFileArtifactAccess(item.artifact_id, controller.signal).then((check) => {
      if (controller.signal.aborted) return;
      const auth = useAuthStore.getState();
      if (auth.status !== 'authenticated' || auth.generation !== generation) return;
      if (check.ok) {
        useAIDockStore.getState().settleRestoredAttachment(
          item.artifact_id, 'valid', sessionId, conversationGeneration,
        );
      } else if (check.reason === 'not_found' || check.reason === 'expired' || check.reason === 'forbidden') {
        useAIDockStore.getState().settleRestoredAttachment(
          item.artifact_id, 'invalid', sessionId, conversationGeneration,
        );
      }
    }).catch(() => { /* Aborted on logout/pagehide/session change. */ });
  }
}

/** Only the optional attachments field is checked; an invalid one is dropped from its entry. */
function transcriptWithCheckedAttachments(transcript: TranscriptEntry[]): TranscriptEntry[] {
  return transcript.map((entry) => {
    if (entry?.role !== 'user' || entry.attachments === undefined) return entry;
    const { attachments, ...rest } = entry;
    const checked = storedAttachments(attachments);
    return checked.length === 0 ? rest : { ...rest, attachments: checked };
  });
}

function parsedPageContext(value: unknown): PageContextDeclaration | null {
  if (value === null || value === undefined) return null;
  try {
    return parsePageContext(value);
  } catch {
    // An unreadable binding never matches a page, so the page's own rule starts a new chat.
    return null;
  }
}

function storedCollection(value: unknown): StoredCollection | null {
  if (!isRecord(value) || Object.keys(value).length !== 4 || !isRecord(value.reference)
      || typeof value.sessionId !== 'string' || typeof value.serverSessionId !== 'string'
      || !/^sid_v1\.[A-Za-z0-9_-]{43}\.[A-Za-z0-9_-]{43}$/.test(value.serverSessionId)
      || !(value.ownerKey === null || typeof value.ownerKey === 'string')) return null;
  const reference = value.reference;
  if (Object.keys(reference).length !== 2 || typeof reference.task_id !== 'string'
      || !/^[A-Za-z0-9_-]{1,96}$/.test(reference.task_id) || typeof reference.version !== 'number'
      || !Number.isInteger(reference.version) || reference.version < 1
      || reference.version > 32) return null;
  return {
    reference: { task_id: reference.task_id, version: reference.version },
    sessionId: value.sessionId, serverSessionId: value.serverSessionId, ownerKey: value.ownerKey,
  };
}

function storedSavedConversation(value: unknown): SavedConversation | null {
  if (!isRecord(value) || typeof value.sessionId !== 'string'
      || typeof value.continuable !== 'boolean') return null;
  return {
    sessionId: value.sessionId, continuable: value.continuable,
    historyId: typeof value.historyId === 'string' ? value.historyId : null,
  };
}

/** The transcript ends on a D collection card (nothing answered after it). */
function endsOnCollectionCard(transcript: TranscriptEntry[]): boolean {
  const last = transcript[transcript.length - 1];
  return last !== undefined && last.role === 'assistant' && last.dFormCollection !== undefined;
}

function storedPendingDeskContext(value: unknown): DeskChatContext | null {
  if (!isRecord(value) || value.version !== 1 || typeof value.card_id !== 'string') return null;
  if (!Object.prototype.hasOwnProperty.call(DESK_CARD_LABELS, value.card_id)) return null;
  const normalized = buildDeskChatContext({
    card_id: value.card_id as DeskChatContextCardId,
    metric: typeof value.metric === 'string' ? (value.metric as never) : null,
    gate_id: typeof value.gate_id === 'string' ? value.gate_id : null,
    period:
      value.period === 'today' || value.period === '7d' || value.period === 'month'
        ? value.period
        : null,
    page: typeof value.page === 'number' ? value.page : null,
  });
  return isPersistableNormalDeskContext(normalized) ? normalized : null;
}

function consumeSnapshot(scope: string | null, generation: number): void {
  const snapshot = readStored();
  removeStored();
  const memoryDraft = pendingMemoryDraft;
  pendingMemoryDraft = null;
  verifiedNormalSubmissions.clear();
  for (const [reqId, reqGen] of inFlightRequests) {
    if (reqGen < generation) inFlightRequests.delete(reqId);
  }
  attachmentReverifyController?.abort();
  attachmentReverifyController = null;
  const previousScope = knownScope;
  knownScope = scope === null ? null : { generation, scope };
  const snapshotMatched = snapshot !== null && scope !== null && snapshot.scope === scope;
  const memoryOnlyMatched = snapshot === null && memoryDraft !== null && scope !== null
    && memoryDraft.scope === scope;
  // Generations restart on a full reload, so only the account scope decides here.
  if (!snapshotMatched && !memoryOnlyMatched) {
    const pending = usePendingSkillSelection.getState().pending;
    const sameActiveSession = snapshot === null && memoryDraft === null && scope !== null && pending !== null
      && pending.scope === scope && pending.generation === generation
      && (previousScope === null || previousScope.generation !== generation || previousScope.scope === scope);
    if (!sameActiveSession) usePendingSkillSelection.setState({ pending: null });
    return;
  }
  const current = useAIDockStore.getState();
  const previousGeneration = current.conversationGeneration;
  const draftWasEmpty = current.draft.length === 0;

  if (!snapshotMatched) {
    // Fallback when sessionStorage was unavailable during a same-tab SPA 401: restore memory draft only.
    if (
      memoryDraft !== null &&
      memoryDraft.draft.trim().length > 0 &&
      !containsCredentialOrIdPattern(memoryDraft.draft) &&
      (current.sessionId === null || current.sessionId === memoryDraft.sessionId)
    ) {
      current.restoreSession({
        draft: memoryDraft.draft,
        draftVerified: false,
        pendingDeskContext: null,
        sessionId: memoryDraft.sessionId,
        sessionContextMode: memoryDraft.sessionContextMode === 'general' ? 'general' : 'page',
        transcript: [],
        confirmationResults: {},
        pageContext: parsedPageContext(memoryDraft.pageContext),
        collection: null,
        collectionLost: false,
        draftAttachments: [],
        savedConversation: null,
      });
      const restored = useAIDockStore.getState();
      const sessionRestored = restored.conversationGeneration !== previousGeneration
        && restored.sessionId === memoryDraft.sessionId;
      const selection = sessionRestored && draftWasEmpty && restored.draft === memoryDraft.draft
        ? storedSkillSelection(memoryDraft.skillSelection, memoryDraft.draft)
        : null;
      usePendingSkillSelection.setState({
        pending: selection === null ? null : {
          scope: scope!, generation, conversationGeneration: restored.conversationGeneration,
          sessionId: restored.sessionId, draft: memoryDraft.draft, selection,
        },
      });
      useAIDockStore.setState({
        ...(current.mode === 'closed' && memoryDraft.mode !== 'closed' ? {
          mode: memoryDraft.mode === 'pinned' ? 'pinned' : 'drawer',
          lastOpenMode: memoryDraft.lastOpenMode === 'pinned' ? 'pinned' : 'drawer',
        } : {}),
      });
    }
    return;
  }

  const collection = storedCollection(snapshot.dock.collection);
  const snapshotHasBlockingTemporary = hasActiveBlockingTemporaryState({
    imSource: null,
    pendingDeskContext: null,
    transcript: snapshot.dock.transcript,
  });
  const hasStoredDeskContext =
    snapshot.dock.pendingDeskContext !== undefined && snapshot.dock.pendingDeskContext !== null;
  const safePendingDeskContext = hasStoredDeskContext
    ? storedPendingDeskContext(snapshot.dock.pendingDeskContext)
    : null;
  const deskContextValid = !hasStoredDeskContext || safePendingDeskContext !== null;
  // Fail closed: old or unverified snapshots without `draftVerified: true` never unseal `draft`.
  const restoredDraftVerified =
    snapshot.dock.draftVerified === true &&
    deskContextValid &&
    !snapshotHasBlockingTemporary &&
    snapshot.dock.draft.trim().length > 0 &&
    !containsCredentialOrIdPattern(snapshot.dock.draft);
  const snapshotPageContext = parsedPageContext(snapshot.dock.pageContext);
  const eligibleMemoryDraft =
    !restoredDraftVerified &&
    !snapshotHasBlockingTemporary &&
    memoryDraft !== null &&
    memoryDraft.scope === scope &&
    memoryDraft.generation === snapshot.generation &&
    memoryDraft.sessionId === snapshot.dock.sessionId &&
    pageContextFingerprint(snapshotPageContext) === pageContextFingerprint(memoryDraft.pageContext) &&
    memoryDraft.draft.trim().length > 0 &&
    !containsCredentialOrIdPattern(memoryDraft.draft) &&
    (current.sessionId === null || current.sessionId === memoryDraft.sessionId)
      ? memoryDraft
      : null;
  const finalRestoredDraft = restoredDraftVerified
    ? snapshot.dock.draft
    : (eligibleMemoryDraft?.draft ?? '');
  const safeRestoredTranscript = sanitizeTranscriptForReauth(
    transcriptWithCheckedAttachments(snapshot.dock.transcript),
  );
  const restoredDraftAttachments = !snapshotHasBlockingTemporary
    ? storedAttachments(snapshot.dock.draftAttachments, {
        expectedSessionId: snapshot.dock.sessionId,
        nowMs: Date.now(),
        requireUnexpired: true,
        markForReverify: true,
      })
    : [];
  current.restoreSession({
    draft: finalRestoredDraft,
    draftVerified: restoredDraftVerified,
    pendingDeskContext: restoredDraftVerified ? safePendingDeskContext : null,
    sessionId: snapshot.dock.sessionId,
    sessionContextMode: snapshot.dock.sessionContextMode === 'general' ? 'general' : 'page',
    transcript: safeRestoredTranscript,
    confirmationResults: snapshot.dock.confirmationResults,
    pageContext: snapshotPageContext,
    // Bound to the generation whose fresh /me just proved the same account scope.
    collection: collection === null ? null : { ...collection, authGeneration: generation },
    // Never searched in the history: a card without its kept reference only says it expired.
    collectionLost: collection === null && endsOnCollectionCard(safeRestoredTranscript),
    draftAttachments: restoredDraftAttachments,
    savedConversation: storedSavedConversation(snapshot.dock.savedConversation),
  });
  const restored = useAIDockStore.getState();
  const sessionRestored = restored.conversationGeneration !== previousGeneration
    && restored.sessionId === snapshot.dock.sessionId;
  if (sessionRestored && restored.draftAttachments.length > 0) {
    reverifyRestoredAttachments(
      restored.draftAttachments,
      generation,
      restored.sessionId,
      restored.conversationGeneration,
    );
  }
  const selectionSource = restoredDraftVerified
    ? snapshot.dock.skillSelection
    : eligibleMemoryDraft?.skillSelection ?? null;
  const selection = finalRestoredDraft.length > 0 && sessionRestored && draftWasEmpty
    && restored.draft === finalRestoredDraft
    ? storedSkillSelection(selectionSource, finalRestoredDraft)
    : null;
  usePendingSkillSelection.setState({ pending: selection === null ? null : {
    scope: scope!, generation, conversationGeneration: restored.conversationGeneration,
    sessionId: restored.sessionId, draft: finalRestoredDraft, selection,
  } });
  useAIDockStore.setState({
    ...(current.mode === 'closed' && snapshot.dock.mode !== 'closed' ? {
      mode: snapshot.dock.mode === 'pinned' ? 'pinned' : 'drawer',
      lastOpenMode: snapshot.dock.lastOpenMode === 'pinned' ? 'pinned' : 'drawer',
    } : {}),
  });
  usePendingForms.setState({ forms: snapshot.forms ?? {} });
}

/** Unseal only after a fresh /me of the current generation; every outcome consumes the copy. */
export function useReauthRestore(): void {
  const status = useAuthStore((state) => state.status);
  const generation = useAuthStore((state) => state.generation);
  const { data } = useIdentityQuery();

  useEffect(() => {
    const auth = useAuthStore.getState();
    if (status !== 'authenticated' || data === undefined
        || auth.status !== 'authenticated' || auth.generation !== generation) return;
    const scope = typeof data.restore_scope === 'string' && data.restore_scope.length > 0
      ? data.restore_scope : null;
    consumeSnapshot(scope, generation);
  }, [status, generation, data]);
}

/** Capture the visible chat tag and restore it once to the same unsealed draft. */
export function useReauthSkillSelection(
  generation: number,
  selection: SkillSelection | null,
  restore: (draft: string, selection: SkillSelection) => void,
): void {
  const latest = useRef(selection);
  latest.current = selection;
  useEffect(() => {
    const reader = (requested: number) => requested === generation ? latest.current : null;
    readSkillSelection = reader;
    return () => { if (readSkillSelection === reader) readSkillSelection = null; };
  }, [generation]);
  const pending = usePendingSkillSelection((state) => state.pending);
  useEffect(() => {
    if (pending === null || usePendingSkillSelection.getState().pending !== pending) return;
    usePendingSkillSelection.setState({ pending: null });
    const auth = useAuthStore.getState();
    const dock = useAIDockStore.getState();
    if (auth.status === 'authenticated' && auth.generation === generation
        && knownScope !== null && knownScope.generation === generation && knownScope.scope === pending.scope
        && pending.generation === generation
        && dock.conversationGeneration === pending.conversationGeneration
        && dock.sessionId === pending.sessionId
        && dock.draft === pending.draft) restore(pending.draft, pending.selection);
  }, [generation, pending, restore]);
}

interface ReauthForm<T> {
  /** False keeps the form out of capture and restore (e.g. series or prefilled composers). */
  enabled?: boolean;
  read: () => T;
  /** The form's own normalizer; it drops anything outside the draft type. */
  parse: (raw: unknown) => T;
  apply: (value: T) => void;
  isPristine: () => boolean;
}

/**
 * Let an unsaved page form survive a re-login of the same account. A restored value is applied
 * once, only while the form is still untouched; it is never saved to a slot or submitted.
 */
export function useReauthForm<T>(name: string, form: ReauthForm<T>): void {
  const latest = useRef(form);
  const enabled = form.enabled ?? true;
  useEffect(() => { latest.current = form; });
  useEffect(() => {
    if (!enabled) return undefined;
    const reader: FormReader = {
      read: () => latest.current.parse(latest.current.read()),
      isPristine: () => latest.current.isPristine(),
    };
    formReaders.set(name, reader);
    return () => {
      if (formReaders.get(name) === reader) formReaders.delete(name);
    };
  }, [name, enabled]);
  const pending = usePendingForms((state) => (enabled ? state.forms[name] : undefined));
  useEffect(() => {
    if (pending === undefined || !latest.current.isPristine()) return;
    usePendingForms.setState((state) => ({
      forms: Object.fromEntries(Object.entries(state.forms).filter(([key]) => key !== name)),
    }));
    latest.current.apply(latest.current.parse(pending));
  }, [name, pending]);
}
