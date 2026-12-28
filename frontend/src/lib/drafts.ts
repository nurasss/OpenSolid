/**
 * Work that has not been sent yet (an assembly being edited, a sketch) lives in storage from the first change, so
 * closing or losing the window does not take it away (TZ p. 9, LOC-03). One key per draft: windows that edit
 * different things do not overwrite each other.
 */
export interface DraftOwner {
  orgId: string;
  userId: string;
}

const prefix = (owner: DraftOwner, kind: string) => `opensolid_draft_v1:${JSON.stringify([owner.orgId, owner.userId])}:${kind}:`;

/** false: the draft could not be stored and exists only while the window is open */
export function saveDraft(owner: DraftOwner, kind: string, id: string, value: unknown): boolean {
  try {
    if (value === null) localStorage.removeItem(prefix(owner, kind) + id);
    else localStorage.setItem(prefix(owner, kind) + id, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

export function loadDraft<T>(owner: DraftOwner, kind: string, id: string): T | null {
  try {
    return JSON.parse(localStorage.getItem(prefix(owner, kind) + id) ?? 'null') as T | null;
  } catch {
    return null;
  }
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
