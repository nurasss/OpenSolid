import type { ApiAuth } from './api';
import { fnv1aHex } from './outbox';

/** Signed session as issued by POST /v1/auth/session. The client never builds one itself. */
export interface Session {
  sessionToken: string;
  orgId: string;
  userId: string;
  role: string;
  canExport: boolean;
}

/**
 * Local mode has one fixed user and lets the person at the screen narrow their own role.
 * With a server session the identity and the role are the ones the server issued.
 */
export function authFor(session: Session | null, chosenRole: string): ApiAuth {
  if (session) {
    const { orgId, userId, role, canExport, sessionToken } = session;
    return { orgId, userId, role, canExport, sessionToken };
  }
  return {
    orgId: 'org_local',
    userId: 'usr_local_admin',
    role: chosenRole,
    canExport: chosenRole !== 'reader',
  };
}

export const LOCAL_CREDENTIAL = 'local';

/** Identifies what the server was shown, without storing the token itself next to the queue */
export function credentialOf(auth: Pick<ApiAuth, 'sessionToken'>): string {
  return auth.sessionToken ? `session:${fnv1aHex(auth.sessionToken)}` : LOCAL_CREDENTIAL;
}
