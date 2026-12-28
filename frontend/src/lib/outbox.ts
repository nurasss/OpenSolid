import type { ApiAuth } from './api';
import { copyQueue } from './queueMirror';
import type { OutboxEntry } from './types';

export const OUTBOX_KEY = 'opensolid_offline_outbox_v1';

export function parsePartIdFromPath(path: string): string {
  const m = path.match(/^\/v1\/(?:parts|artifacts)\/([^/?]+)/);
  return m ? decodeURIComponent(m[1]) : '';
}

export function fnv1aHex(str: string): string {
  let h1 = 0xdeadbeef ^ str.length;
  let h2 = 0x41c6ce57 ^ str.length;
  for (let i = 0; i < str.length; i++) {
    const ch = str.charCodeAt(i);
    h1 = Math.imul(h1 ^ ch, 2654435761);
    h2 = Math.imul(h2 ^ ch, 1597334677);
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
  return `${(h2 >>> 0).toString(16).padStart(8, '0')}${(h1 >>> 0).toString(16).padStart(8, '0')}`;
}

function normalizeEntry(raw: Partial<OutboxEntry>): OutboxEntry {
  const path = typeof raw.path === 'string' ? raw.path : '';
  const artifactId = (raw.artifactId && raw.artifactId.trim()) || parsePartIdFromPath(path);
  const status = raw.status || (artifactId ? 'pending' : 'needs_resolution');
  // Derived from the content: the same stored edit gets the same key every time it is read
  const legacy = raw.id && raw.idempotencyKey ? '' : fnv1aHex(JSON.stringify(raw));
  return {
    id: raw.id || `obx-legacy-${legacy}`,
    schemaVersion: raw.schemaVersion || '1.2',
    orgId: raw.orgId || 'org_local',
    userId: raw.userId || 'usr_local_admin',
    projectId: raw.projectId || '',
    artifactId,
    baseRev: raw.baseRev ?? null,
    snapshotVersion: raw.snapshotVersion ?? null,
    operationKind: raw.operationKind || 'rebuild_part',
    method: raw.method || 'POST',
    path,
    body: raw.body ?? {},
    idempotencyKey: raw.idempotencyKey || `idem-legacy-${legacy}`,
    fingerprint: raw.fingerprint,
    createdAtUtc: raw.createdAtUtc || new Date().toISOString(),
    attempts: typeof raw.attempts === 'number' ? raw.attempts : 0,
    nextRetryAt: typeof raw.nextRetryAt === 'number' ? raw.nextRetryAt : Date.now(),
    notBefore: typeof raw.notBefore === 'number' ? raw.notBefore : undefined,
    serverErrors: typeof raw.serverErrors === 'number' ? raw.serverErrors : undefined,
    rejectedCredential: raw.rejectedCredential,
    status: artifactId ? status : 'needs_resolution',
    lastError: artifactId ? raw.lastError : 'Missing explicit target artifactId; manual resolution required.',
    conflictId: raw.conflictId,
  };
}

/** Records the client cannot read. They are kept here, apart, so that writing the queue never destroys them */
export const DAMAGED_KEY = 'opensolid_offline_outbox_damaged_v1';

export function damagedRecords(): string[] {
  try {
    const kept = JSON.parse(localStorage.getItem(DAMAGED_KEY) || '[]');
    return Array.isArray(kept) ? kept.filter((x): x is string => typeof x === 'string') : [];
  } catch {
    return [];
  }
}

function keepDamaged(raw: string): boolean {
  const kept = damagedRecords();
  if (kept.includes(raw)) return true;
  try {
    localStorage.setItem(DAMAGED_KEY, JSON.stringify([...kept, raw]));
    return true;
  } catch {
    return false;
  }
}

/** `blocked`: storage holds something unreadable that could not be copied aside, so it must not be written over */
function readStored(): { entries: OutboxEntry[]; blocked: boolean } {
  const raw = localStorage.getItem(OUTBOX_KEY);
  let parsed: unknown = [];
  try {
    parsed = JSON.parse(raw || '[]');
  } catch {
    parsed = null;
  }
  const readable = Array.isArray(parsed) && parsed.every((item) => item && typeof item === 'object' && !Array.isArray(item));
  const blocked = !readable && raw !== null && !keepDamaged(raw);
  if (!Array.isArray(parsed)) return { entries: [], blocked };
  const seen = new Set<string>();
  const entries: OutboxEntry[] = [];
  for (const item of parsed) {
    if (item && typeof item === 'object' && !Array.isArray(item)) {
      const norm = normalizeEntry(item as Partial<OutboxEntry>);
      if (!seen.has(norm.idempotencyKey)) {
        seen.add(norm.idempotencyKey);
        entries.push(norm);
      }
    }
  }
  return { entries, blocked };
}

type Change = (entries: OutboxEntry[]) => OutboxEntry[];

/** Changes storage refused to take: repeated over what is stored until a write succeeds */
let unsaved: Change[] = [];

export function loadOutbox(): OutboxEntry[] {
  return unsaved.reduce((entries, change) => change(entries), readStored().entries);
}

/**
 * The outbox is shared by all windows of the profile, so every change is applied to what is stored
 * now, never to a copy a window has been holding. `saved: false` means the edit lives only in memory.
 */
export function changeOutbox(change: Change): {
  entries: OutboxEntry[];
  saved: boolean;
} {
  const entries = change(loadOutbox());
  // Also when localStorage refuses the write: the copy is then all that outlives the window
  copyQueue(entries);
  try {
    if (readStored().blocked) throw new Error('unreadable queue without a copy');
    localStorage.setItem(OUTBOX_KEY, JSON.stringify(entries));
    unsaved = [];
    return { entries, saved: true };
  } catch {
    unsaved = [...unsaved, change];
    return { entries, saved: false };
  }
}

export function isOwnEntry(entry: OutboxEntry, auth: Pick<ApiAuth, 'orgId' | 'userId'>): boolean {
  return entry.orgId === auth.orgId && entry.userId === auth.userId;
}

export function newRebuildEntry(
  auth: Pick<ApiAuth, 'orgId' | 'userId'>,
  target: { projectId: string; artifactId: string; baseRev: number; snapshotVersion: number },
  body: OutboxEntry['body'],
  status: OutboxEntry['status'],
): OutboxEntry {
  const suffix = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  return {
    id: `obx-${suffix}`,
    schemaVersion: '1.2',
    orgId: auth.orgId,
    userId: auth.userId,
    ...target,
    operationKind: 'rebuild_part',
    method: 'POST',
    path: `/v1/parts/${target.artifactId}/rebuild`,
    body,
    idempotencyKey: `idem-${suffix}`,
    fingerprint: fnv1aHex(JSON.stringify({ orgId: auth.orgId, userId: auth.userId, ...target, body })),
    createdAtUtc: new Date().toISOString(),
    attempts: 0,
    nextRetryAt: Date.now(),
    status,
  };
}

/** A new revision of an assembly: the same queue, keys and conflict rules as an edit of a part */
export function newRevisionEntry(
  auth: Pick<ApiAuth, 'orgId' | 'userId'>,
  target: { projectId: string; artifactId: string; baseRev: number; snapshotVersion: number },
  snapshot: unknown,
  status: OutboxEntry['status'],
): OutboxEntry {
  return {
    ...newRebuildEntry(auth, target, { snapshot }, status),
    operationKind: 'create_revision',
    path: `/v1/artifacts/${target.artifactId}/revisions`,
  };
}
