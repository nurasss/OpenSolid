import type { ApiAuth } from './api';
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
  return {
    id: raw.id || `obx-legacy-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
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
    idempotencyKey: raw.idempotencyKey || `idem-legacy-${Date.now()}`,
    fingerprint: raw.fingerprint,
    createdAtUtc: raw.createdAtUtc || new Date().toISOString(),
    attempts: typeof raw.attempts === 'number' ? raw.attempts : 0,
    nextRetryAt: typeof raw.nextRetryAt === 'number' ? raw.nextRetryAt : Date.now(),
    status: artifactId ? status : 'needs_resolution',
    lastError: artifactId ? raw.lastError : 'Missing explicit target artifactId; manual resolution required.',
    conflictId: raw.conflictId,
  };
}

export function loadOutbox(): OutboxEntry[] {
  try {
    const parsed = JSON.parse(localStorage.getItem(OUTBOX_KEY) || '[]');
    if (!Array.isArray(parsed)) return [];
    const seen = new Set<string>();
    const out: OutboxEntry[] = [];
    for (const item of parsed) {
      if (item && typeof item === 'object') {
        const norm = normalizeEntry(item as Partial<OutboxEntry>);
        if (!seen.has(norm.idempotencyKey)) {
          seen.add(norm.idempotencyKey);
          out.push(norm);
        }
      }
    }
    return out;
  } catch {
    return [];
  }
}

/**
 * The outbox is shared by all windows of the profile, so every change is applied to what is stored
 * now, never to a copy a window has been holding. `saved: false` means the edit lives only in memory.
 */
export function changeOutbox(change: (entries: OutboxEntry[]) => OutboxEntry[]): {
  entries: OutboxEntry[];
  saved: boolean;
} {
  const entries = change(loadOutbox());
  try {
    localStorage.setItem(OUTBOX_KEY, JSON.stringify(entries));
    return { entries, saved: true };
  } catch {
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
