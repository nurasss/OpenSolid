import type { ApiAuth } from './api';

export type Permission =
  | 'read_draft'
  | 'edit'
  | 'submit_review'
  | 'review'
  | 'publish'
  | 'transfer_propose'
  | 'transfer_decide'
  | 'export';

/**
 * Mirror of ROLE_PERMISSIONS in backend/app/core/security.py. It only ever narrows what this client
 * sends: the server decides again from its own membership record. In local mode that record is always
 * the administrator, so without this check choosing "reader" would restrict nothing.
 */
const ROLE_PERMISSIONS: Record<string, readonly Permission[]> = {
  reader: [],
  commenter: ['read_draft'],
  editor: ['read_draft', 'edit', 'submit_review', 'transfer_propose'],
  reviewer: ['read_draft', 'review', 'transfer_decide'],
  publisher: ['read_draft', 'publish', 'transfer_decide'],
  admin: ['read_draft', 'edit', 'submit_review', 'review', 'publish', 'transfer_propose', 'transfer_decide'],
  auditor: [],
};

export function can(auth: Pick<ApiAuth, 'role' | 'canExport'>, permission: Permission): boolean {
  if (permission === 'export') return auth.canExport !== false;
  return (ROLE_PERMISSIONS[auth.role] ?? []).includes(permission);
}
