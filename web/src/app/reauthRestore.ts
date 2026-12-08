import { useEffect, useRef } from 'react';
import { create } from 'zustand';
import type { SkillSelection } from '../features/my-skills/useSkillMention';
import { getReturnPath } from '../pages/loginNavigation';
import { useAIDockStore } from '../stores/aiDockStore';
import type {
  AIDockMode, ChatAttachment, PendingCollection, SavedConversation, TranscriptEntry,
} from '../stores/aiDockStore';
import { PAGE_CONTEXT_SENSITIVE_VALUE_PATTERNS, parsePageContext } from '../contracts/pageContext';
import type { PageContextDeclaration } from '../contracts/pageContext';
import { isSensitiveDeskContext } from '../contracts/deskContext';
import {
  isTemporaryMultiSource,
  multiSourceSafeSummaryText,
  sanitizeMultiSourceForPersistence,
} from '../contracts/multiSourceResult';
import type { PresentationKind, ProjectedResponse } from '../contracts/runtimeProjection';
import type { DeskChatContext } from '../generated/runtime/runtime.schemas';
import { useAuthStore } from '../stores/authStore';
import { setBeforeInvalidate } from '../stores/sessionDraftStore';
import type { InvalidateReason } from '../stores/sessionDraftStore';
import type { UserActionOutcome } from '../contracts/userActionOutcome';
import { useIdentityQuery } from './identity';

/**
 * One-shot restore copy for a re-login in this tab (D1: 401 keeps unsent input and the page).
 *
 * The copy lives only in this tab's sessionStorage, is captured just before the draft slots are
 * invalidated, stays sealed until a fresh /me of the *current* generation proves the same
 * account scope, and is deleted on first consumption, mismatch, logout or principal change.
 * It never holds passwords, cookies, tickets or login form content, and nothing is resent.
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
// Why the session ended in this tab; null until it ends, 'logged_out' for a deliberate logout.
let notice: 'expired' | 'principal_changed' | 'logged_out' | null = null;
// Unclassified in-flight chat request IDs; never persisted to sessionStorage before settlement.
const inFlightRequests = new Set<string>();

const SENSITIVE_DRAFT_PATTERNS: readonly RegExp[] = [
  ...PAGE_CONTEXT_SENSITIVE_VALUE_PATTERNS.map((pattern) => new RegExp(pattern, 'i')),
  /(?:罪犯快查|检索罪犯|查罪犯|找罪犯|罪犯编号|犯人编号|押犯名单|在押人员名单|释放名单|下钻名单|人员名单|进出门(?:核验)?记录|门禁(?:核验)?记录|进出记录|门禁查询|人员进出门|旧\s*im|e-?mobile|私聊|聊天记录|身份证|证件号)/i,
];

const UNSUCCESSFUL_REAUTH_KINDS: ReadonlySet<PresentationKind> = new Set<PresentationKind>([
  'cancelled',
  'unconfirmed',
  'denied',
  'unavailable',
  'failed',
  'incompatible',
  'csrf',
  'session',
  'validation',
  'service',
  'network',
  'request_error',
]);

export function markChatRequestInFlight(requestId: string): void {
  if (requestId.length > 0) inFlightRequests.add(requestId);
}

export function clearChatRequestInFlight(requestId: string): void {
  inFlightRequests.delete(requestId);
}

/**
 * Exclude sensitive or restricted-search drafts from sessionStorage persistence while
 * preserving ordinary known drafts.
 */
export function isSensitiveDraft(
  draft: string,
  deskContext: DeskChatContext | null | undefined = null,
): boolean {
  if (isSensitiveDeskContext(deskContext)) return true;
  if (!draft.trim()) return false;
  return SENSITIVE_DRAFT_PATTERNS.some((pattern) => pattern.test(draft));
}

function sanitizeAssistantForPersistence(entry: ProjectedResponse): ProjectedResponse | null {
  if (entry.multiSource !== undefined) {
    const safeMulti = sanitizeMultiSourceForPersistence(entry.multiSource);
    if (safeMulti === null) return null;
    const hadTemporary = isTemporaryMultiSource(entry.multiSource);
    return {
      ...entry,
      text: hadTemporary ? multiSourceSafeSummaryText(safeMulti) : entry.text,
      confirm: hadTemporary ? null : entry.confirm,
      multiSource: safeMulti,
    };
  }
  if (entry.presentationKind === 'cancelled') return null;
  return entry;
}

/**
 * Strip unclassified in-flight turns, temporary branches, action short references, and
 * prompts of failed/empty/cancelled/restricted turns before writing or unsealing snapshots.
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
      if (next !== undefined && next.role === 'assistant') {
        i += 1;
        if (next.multiSource !== undefined) {
          const temporaryTurn = isTemporaryMultiSource(next.multiSource);
          const emptyTurn = next.multiSource.completion === 'none';
          const safeAssistant = sanitizeAssistantForPersistence(next);
          if (!temporaryTurn && !emptyTurn && !isSensitiveDraft(entry.text, null)) {
            result.push(entry);
          }
          if (
            safeAssistant !== null &&
            safeAssistant.multiSource !== undefined &&
            safeAssistant.multiSource.completion !== 'none'
          ) {
            result.push(safeAssistant);
          }
          continue;
        }
        if (UNSUCCESSFUL_REAUTH_KINDS.has(next.presentationKind)) {
          // Drop raw prompt of failed/cancelled/empty/unconfirmed turns so uncategorized inputs never leak.
          continue;
        }
        if (!isSensitiveDraft(entry.text, null)) {
          result.push(entry);
        }
        result.push(next);
        continue;
      }
      if (!isSensitiveDraft(entry.text, null)) {
        result.push(entry);
      }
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
  if (reason === 'pageshow') {
    // Restored from the back/forward cache with live state: the sealed copy is not needed.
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
  if (reason === 'auth' && next.status === 'authenticated') {
    notice = null;
    usePendingSkillSelection.setState({ pending: null });
    return;
  }
  if (previous.status !== 'authenticated' || (reason !== 'auth' && reason !== 'pagehide')) return;
  if (reason === 'auth' && notice === null) notice = 'expired';
  const forms = captureForms();
  const pendingSelection = usePendingSkillSelection.getState().pending;
  if (reason === 'auth') {
    usePendingForms.setState({ forms: {} });
    usePendingSkillSelection.setState({ pending: null });
  }
  if (knownScope === null || knownScope.generation !== previous.generation) return;
  const dock = useAIDockStore.getState();
  const threadHasTemporary = dock.transcript.some(
    (entry) => entry.role === 'assistant' && isTemporaryMultiSource(entry.multiSource),
  );
  const knownNormalCard =
    dock.pendingDeskContext !== null && !isSensitiveDeskContext(dock.pendingDeskContext);
  const dropDraft =
    isSensitiveDraft(dock.draft, dock.pendingDeskContext) ||
    (threadHasTemporary && !knownNormalCard);
  const safeDraft = dropDraft ? '' : dock.draft;
  const rawSelection = dropDraft
    ? null
    : readSkillSelection !== null
      ? readSkillSelection(previous.generation)
      : pendingSelection !== null
        && pendingSelection.scope === knownScope.scope
        && pendingSelection.generation === previous.generation
        && pendingSelection.conversationGeneration === dock.conversationGeneration
        && pendingSelection.sessionId === dock.sessionId
        && pendingSelection.draft === dock.draft
        ? pendingSelection.selection
        : null;
  const skillSelection = storedSkillSelection(rawSelection, safeDraft);
  const safeTranscript = sanitizeTranscriptForReauth(dock.transcript);
  writeStored({
    v: 1,
    scope: knownScope.scope,
    generation: previous.generation,
    path: getReturnPath({ from: `${window.location.pathname}${window.location.search}` }),
    dock: {
      draft: safeDraft,
      ...(skillSelection === null ? {} : { skillSelection }),
      pageContext: dock.pageContextDeclaration ?? dock.restoredPageContext,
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
      draftAttachments: dropDraft ? [] : dock.draftAttachments,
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

/** Logout and principal change: forget the copy before the state transition can capture it. */
export function discardReauthSnapshot(reason: 'logged_out' | 'principal_changed'): void {
  knownScope = null;
  notice = reason;
  inFlightRequests.clear();
  usePendingForms.setState({ forms: {} });
  usePendingSkillSelection.setState({ pending: null });
  removeStored();
}

export function hasReauthSnapshot(): boolean {
  return readStored() !== null;
}

export function peekReauthPath(): string | undefined {
  return readStored()?.path;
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
  if (inFlightRequests.has(identity.requestId) || isSensitiveDraft(message, null)) return;
  const snapshot = readStored();
  if (snapshot === null || snapshot.generation !== identity.generation
      || snapshot.dock.sessionId !== identity.sessionId
      || snapshot.returned.includes(identity.requestId)) return;
  const index = snapshot.dock.transcript.findIndex((entry) =>
    entry.role === 'user' && entry.requestId === identity.requestId);
  if (index === -1) return;
  const draft = snapshot.dock.draft;
  const kept = storedSkillSelection(snapshot.dock.skillSelection, draft);
  const offset = message.length + 1;
  const skillSelection = storedSkillSelection(selection, message) ?? (
    kept?.span == null ? undefined : {
      ...kept, span: { ...kept.span, start: kept.span.start + offset, end: kept.span.end + offset },
    }
  );
  const waiting = storedAttachments(snapshot.dock.draftAttachments);
  const returned = attachments.filter((attachment) =>
    !waiting.some((kept) => kept.artifact_id === attachment.artifact_id));
  writeStored({
    ...snapshot,
    dock: {
      ...snapshot.dock,
      draft: draft.length > 0 ? `${message}\n${draft}` : message,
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

/** Every entry must be a well-formed reference, or none is restored. */
function storedAttachments(value: unknown): ChatAttachment[] {
  if (!Array.isArray(value) || value.length > MAX_DRAFT_ATTACHMENTS) return [];
  const attachments: ChatAttachment[] = [];
  for (const item of value as unknown[]) {
    if (!isRecord(item) || typeof item.artifact_id !== 'string'
        || !UUID_PATTERN.test(item.artifact_id) || typeof item.filename !== 'string'
        || item.filename.length === 0 || item.filename.length > 255
        || !Array.isArray(item.sheetNames) || item.sheetNames.length > 64
        || !item.sheetNames.every((name) => typeof name === 'string' && name.length <= 31)) {
      return [];
    }
    attachments.push({
      artifact_id: item.artifact_id,
      filename: item.filename,
      sheetNames: item.sheetNames as string[],
    });
  }
  return attachments;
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

function consumeSnapshot(scope: string | null, generation: number): void {
  const snapshot = readStored();
  removeStored();
  const previousScope = knownScope;
  knownScope = scope === null ? null : { generation, scope };
  // Generations restart on a full reload, so only the account scope decides here.
  if (snapshot === null || scope === null || snapshot.scope !== scope) {
    const pending = usePendingSkillSelection.getState().pending;
    const sameActiveSession = snapshot === null && scope !== null && pending !== null
      && pending.scope === scope && pending.generation === generation
      && (previousScope === null || previousScope.generation !== generation || previousScope.scope === scope);
    if (!sameActiveSession) usePendingSkillSelection.setState({ pending: null });
    return;
  }
  const current = useAIDockStore.getState();
  const previousGeneration = current.conversationGeneration;
  const draftWasEmpty = current.draft.length === 0;
  const collection = storedCollection(snapshot.dock.collection);
  const safeRestoredDraft = isSensitiveDraft(snapshot.dock.draft, null) ? '' : snapshot.dock.draft;
  const safeRestoredTranscript = sanitizeTranscriptForReauth(
    transcriptWithCheckedAttachments(snapshot.dock.transcript),
  );
  current.restoreSession({
    draft: safeRestoredDraft,
    sessionId: snapshot.dock.sessionId,
    sessionContextMode: snapshot.dock.sessionContextMode === 'general' ? 'general' : 'page',
    transcript: safeRestoredTranscript,
    confirmationResults: snapshot.dock.confirmationResults,
    pageContext: parsedPageContext(snapshot.dock.pageContext),
    // Bound to the generation whose fresh /me just proved the same account scope.
    collection: collection === null ? null : { ...collection, authGeneration: generation },
    // Never searched in the history: a card without its kept reference only says it expired.
    collectionLost: collection === null && endsOnCollectionCard(safeRestoredTranscript),
    draftAttachments: safeRestoredDraft === '' && snapshot.dock.draft !== ''
      ? [] : storedAttachments(snapshot.dock.draftAttachments),
    savedConversation: storedSavedConversation(snapshot.dock.savedConversation),
  });
  const restored = useAIDockStore.getState();
  const sessionRestored = restored.conversationGeneration !== previousGeneration
    && restored.sessionId === snapshot.dock.sessionId;
  const selection = sessionRestored && draftWasEmpty && restored.draft === safeRestoredDraft
    ? storedSkillSelection(snapshot.dock.skillSelection, safeRestoredDraft)
    : null;
  usePendingSkillSelection.setState({ pending: selection === null ? null : {
    scope, generation, conversationGeneration: restored.conversationGeneration,
    sessionId: restored.sessionId, draft: safeRestoredDraft, selection,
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
