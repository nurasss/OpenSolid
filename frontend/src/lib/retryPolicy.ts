import { ApiProblemError, type ApiAuth } from './api';
import { isOwnEntry } from './outbox';
import { MAX_PAUSE_MS } from './retryAfter';
import { credentialOf, LOCAL_CREDENTIAL } from './session';
import type { OutboxEntry } from './types';

const FIRST_DELAY_MS = 5_000;
const MAX_DELAY_MS = 300_000;
/** A server error that is not "try later" is most likely caused by the edit itself */
export const MAX_SERVER_ERRORS = 5;
const TRY_LATER = [408, 425, 429, 502, 503, 504];
/** The server reports a lost session with 403 as well (backend/app/core/security.py) */
const SESSION_LOST = ['SESSION_REVOKED', 'INVALID_SESSION'];

/**
 * schedule: the timer or a restart. now: the network came back or the user asked. "now" skips our own
 * back-off after a lost connection, but never a pause that follows an answer of the server.
 */
export type Trigger = 'schedule' | 'now';

export function afterFailure(
  entry: OutboxEntry,
  err: unknown,
  auth: Pick<ApiAuth, 'sessionToken'>,
  now: number,
): Partial<OutboxEntry> & Pick<OutboxEntry, 'status'> {
  const problem = err instanceof ApiProblemError ? err.problem : null;
  const lastError = problem ? `${problem.status} ${problem.code}: ${problem.detail}` : String(err);
  const backoff = Math.min(MAX_DELAY_MS, FIRST_DELAY_MS * 2 ** entry.attempts);
  if (!problem) {
    return { status: 'pending', attempts: entry.attempts + 1, nextRetryAt: now + backoff, notBefore: undefined, lastError };
  }
  const { status, code, diagnostics } = problem;
  if (status === 409 || status === 412) {
    const conflictId = diagnostics?.conflictId;
    return { status: 'needs_resolution', lastError, conflictId: typeof conflictId === 'string' ? conflictId : undefined };
  }
  if (status === 401 || (status === 403 && SESSION_LOST.includes(code))) {
    return { status: 'paused_auth', lastError, rejectedCredential: credentialOf(auth) };
  }
  if (status === 403) return { status: 'stopped_403', lastError };
  const tryLater = TRY_LATER.includes(status);
  // Repeating a request the server understood and refused gives the same refusal
  if (status < 500 && !tryLater) return { status: 'needs_resolution', lastError };
  const serverErrors = (entry.serverErrors ?? 0) + (tryLater ? 0 : 1);
  if (serverErrors >= MAX_SERVER_ERRORS) return { status: 'failed', serverErrors, lastError };
  const at = now + Math.max(backoff, (err as ApiProblemError).retryAfterMs ?? 0);
  return { status: 'pending', attempts: entry.attempts + 1, serverErrors, nextRetryAt: at, notBefore: at, lastError };
}

export function isWaiting(entry: OutboxEntry): boolean {
  return Boolean(entry.artifactId) && ['pending', 'sending', 'paused_auth'].includes(entry.status);
}

/** Edits go strictly in the order they were made, so only the oldest waiting one is ever considered */
function oldestWaiting(entries: OutboxEntry[], auth: ApiAuth): OutboxEntry | undefined {
  return entries.find((e) => isOwnEntry(e, auth) && isWaiting(e));
}

function timeLeft(entry: OutboxEntry, auth: ApiAuth, now: number, trigger: Trigger): number {
  if (entry.status === 'paused_auth') {
    return credentialOf(auth) === (entry.rejectedCredential ?? LOCAL_CREDENTIAL) ? Infinity : 0;
  }
  const left = (trigger === 'now' ? (entry.notBefore ?? 0) : entry.nextRetryAt) - now;
  return left > MAX_PAUSE_MS ? 0 : Math.max(0, left);
}

export function nextToSend(entries: OutboxEntry[], auth: ApiAuth, now: number, trigger: Trigger): OutboxEntry | undefined {
  const entry = oldestWaiting(entries, auth);
  return entry && timeLeft(entry, auth, now, trigger) === 0 ? entry : undefined;
}

/** Milliseconds until the queue needs attention, Infinity when only the user can move it on */
export function untilNext(entries: OutboxEntry[], auth: ApiAuth, now: number): number {
  const entry = oldestWaiting(entries, auth);
  return entry ? timeLeft(entry, auth, now, 'schedule') : Infinity;
}
