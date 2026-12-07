import { customInstance } from './mutator';

export type DeskOAStatus =
  | 'ok'
  | 'unbound'
  | 'expired'
  | 'permission_denied'
  | 'timeout'
  | 'upstream_error'
  | 'protocol_error'
  | 'not_configured';

export interface OAPendingDocumentItem {
  document_ref: string;
  title: string;
  drafter: string | null;
  drafted_at: string | null;
  link: string | null;
}

export interface OAPendingDocumentsResult {
  status: DeskOAStatus;
  items: OAPendingDocumentItem[];
  total: number;
  page: number;
  page_size: number;
  page_count: number;
  synced_at: string | null;
  message: string | null;
}

export interface OASystemMessageItem {
  message_id: string;
  title: string;
  content: string;
  source_name: string;
  occurred_at: string;
  business_state: string;
  link: string | null;
}

export interface OASystemMessagesResult {
  status: DeskOAStatus;
  items: OASystemMessageItem[];
  has_more: boolean;
  synced_at: string | null;
  message: string | null;
}

export function getDeskOaPendingDocuments(
  page = 1,
  signal?: AbortSignal,
): Promise<OAPendingDocumentsResult> {
  return customInstance({
    url: '/api/v1/desk/oa/pending-documents',
    method: 'GET',
    params: { page },
    signal,
  });
}

export function getDeskOaSystemMessages(
  signal?: AbortSignal,
): Promise<OASystemMessagesResult> {
  return customInstance({
    url: '/api/v1/desk/oa/system-messages',
    method: 'GET',
    signal,
  });
}
