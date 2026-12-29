/**
 * Work that has not been sent yet (an assembly being edited, a sketch) lives in storage from the first change, so
 * closing or losing the window does not take it away (TZ p. 9, LOC-03). One key per draft: windows that edit
 * different things do not overwrite each other.
 *
 * Chromium writes a busy `localStorage` to disk tens of seconds late, so every draft also goes to the IndexedDB copy
 * (SLD-DRAFT-LOSS). Both carry the time of the change and the newer one wins at the next start. A draft that was sent
 * or discarded leaves a mark with its time behind, so an older copy of it does not come back.
 */
import { draftCopy, type DraftCopy, type DraftRecord } from './queueMirror';

export interface DraftOwner {
  orgId: string;
  userId: string;
}

const EVERY_DRAFT = 'opensolid_draft_v1:';

const prefix = (owner: DraftOwner, kind: string) => `${EVERY_DRAFT}${JSON.stringify([owner.orgId, owner.userId])}:${kind}:`;

function parse(raw: string | null): DraftRecord | null {
  if (raw === null) return null;
  try {
    const found = JSON.parse(raw) as DraftRecord | null;
    if (found && typeof found === 'object' && typeof found.draftAt === 'number') return found;
    // Written before the drafts had a time: older than anything with one
    return found === null ? null : { draftAt: 0, value: found };
  } catch {
    return null;
  }
}

const read = (key: string) => parse(localStorage.getItem(key));

/**
 * false: the draft could not be stored and exists only while the window is open. `localStorage` is written before the
 * function returns; the answer comes when the disk has confirmed the copy.
 */
export function saveDraft(
  owner: DraftOwner,
  kind: string,
  id: string,
  value: unknown,
  to: DraftCopy | null = draftCopy,
): Promise<boolean> {
  const key = prefix(owner, kind) + id;
  const record: DraftRecord = { draftAt: Math.max(Date.now(), (read(key)?.draftAt ?? 0) + 1), value };
  let local = true;
  try {
    localStorage.setItem(key, JSON.stringify(record));
  } catch {
    local = false;
    // No room even for the mark: better no draft here than the one that was discarded
    if (value === null) localStorage.removeItem(key);
  }
  return to ? to.writeDraft(key, record).then((taken) => taken && local) : Promise.resolve(local);
}

export function loadDraft<T>(owner: DraftOwner, kind: string, id: string): T | null {
  return (read(prefix(owner, kind) + id)?.value ?? null) as T | null;
}

export function loadDrafts<T>(owner: DraftOwner, kind: string): Record<string, T> {
  const start = prefix(owner, kind);
  const found: Record<string, T> = {};
  for (let i = 0; i < localStorage.length; i++) {
    const key = localStorage.key(i);
    if (!key?.startsWith(start)) continue;
    const value = loadDraft<T>(owner, kind, key.slice(start.length));
    if (value !== null) found[key.slice(start.length)] = value;
  }
  return found;
}

/** Before the first screen: what the disk copy knows better than `localStorage` returns there */
export async function restoreDrafts(from: DraftCopy | null = draftCopy): Promise<void> {
  if (!from) return;
  for (const [key, record] of await from.readDrafts(EVERY_DRAFT)) {
    if (!record || typeof record.draftAt !== 'number' || record.draftAt <= (read(key)?.draftAt ?? -1)) continue;
    try {
      localStorage.setItem(key, JSON.stringify(record));
    } catch {
      /* no room in localStorage: the copy stays for a later start */
    }
  }
}
