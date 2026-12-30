import type { ApiAuth } from './api';
import { copyQueue } from './queueMirror';
import type { OutboxEntry } from './types';

/** The queue of earlier releases: one list of everything. It is read, moved to keys of their own and removed */
export const OUTBOX_KEY = 'opensolid_offline_outbox_v1';

/**
 * One key per edit. Windows run in separate processes and see each other's writes a little late; a window that wrote
 * the whole queue back brought delivered edits to life again and dropped the ones it had not seen (SLD-OUTBOX-TWICE).
 */
export const ENTRY_KEY = 'opensolid_outbox_v2:';

export const isOutboxKey = (key: string | null): boolean => key === null || key === OUTBOX_KEY || key.startsWith(ENTRY_KEY);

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
    seq: typeof raw.seq === 'number' ? raw.seq : undefined,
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

interface Stored {
  entries: OutboxEntry[];
  /** Edits that already lie under a key of their own */
  own: Set<string>;
  /** The old list holds something unreadable that could not be copied aside, so it must not be removed */
  blocked: boolean;
}

const isRecord = (item: unknown): item is Partial<OutboxEntry> => !!item && typeof item === 'object' && !Array.isArray(item);

const byOrder = (a: OutboxEntry, b: OutboxEntry) =>
  (a.seq ?? 0) - (b.seq ?? 0) || (a.createdAtUtc ?? '').localeCompare(b.createdAtUtc ?? '') || a.id.localeCompare(b.id);

function readStored(): Stored {
  const entries: OutboxEntry[] = [];
  const own = new Set<string>();
  const seen = new Set<string>();
  const take = (entry: OutboxEntry) => {
    if (seen.has(entry.idempotencyKey)) return;
    seen.add(entry.idempotencyKey);
    entries.push(entry);
  };
  for (let i = 0; i < localStorage.length; i++) {
    const key = localStorage.key(i);
    const raw = key?.startsWith(ENTRY_KEY) ? localStorage.getItem(key) : null;
    if (key === null || raw === null) continue;
    let item: unknown = null;
    try {
      item = JSON.parse(raw);
    } catch {
      /* not readable */
    }
    if (!isRecord(item)) {
      keepDamaged(raw);
      continue;
    }
    own.add(key.slice(ENTRY_KEY.length));
    take(normalizeEntry(item));
  }

  const raw = localStorage.getItem(OUTBOX_KEY);
  let list: unknown = [];
  try {
    list = JSON.parse(raw || '[]');
  } catch {
    list = null;
  }
  const readable = Array.isArray(list) && list.every(isRecord);
  const blocked = !readable && raw !== null && !keepDamaged(raw);
  // They were made before everything that has a key of its own
  if (Array.isArray(list)) list.forEach((item, i) => isRecord(item) && take({ ...normalizeEntry(item), seq: i - list.length }));
  return { entries: entries.sort(byOrder), own, blocked };
}

type Change = (entries: OutboxEntry[]) => OutboxEntry[];

/** Changes storage refused to take: repeated over what is stored until a write succeeds */
let unsaved: Change[] = [];

/** A new edit goes behind all others, also behind those another window has added meanwhile */
function numbered(entries: OutboxEntry[]): OutboxEntry[] {
  let last = Math.max(0, ...entries.map((e) => e.seq ?? 0));
  return entries.map((e) => (e.seq === undefined ? { ...e, seq: ++last } : e));
}

export function loadOutbox(): OutboxEntry[] {
  return numbered(unsaved.reduce((entries, change) => change(entries), readStored().entries));
}

/**
 * The outbox is shared by all windows of the profile, so only what this change adds, alters or removes is written;
 * the edits of other windows are not touched. `saved: false` means the edit lives only in memory.
 */
export function changeOutbox(change: Change): {
  entries: OutboxEntry[];
  saved: boolean;
} {
  const stored = readStored();
  const entries = numbered(change(numbered(unsaved.reduce((all, earlier) => earlier(all), stored.entries))));
  const left = new Set(entries.map((e) => e.id));
  const removed = stored.entries.map((e) => e.id).filter((id) => !left.has(id));
  // A change returns the edits it leaves alone as they are, the same objects
  const alike = new Set(stored.entries);
  const altered = entries.filter((e) => !alike.has(e) || !stored.own.has(e.id));
  // Also when localStorage refuses the write: the copy is then all that outlives the window
  copyQueue(altered, removed, loadOutbox);
  try {
    if (stored.blocked) throw new Error('unreadable queue without a copy');
    for (const id of removed) localStorage.removeItem(ENTRY_KEY + id);
    for (const e of altered) localStorage.setItem(ENTRY_KEY + e.id, JSON.stringify(e));
    localStorage.removeItem(OUTBOX_KEY);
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
