import { beforeEach, describe, expect, it, vi } from 'vitest';
import { changeOutbox, isOwnEntry, loadOutbox, newRebuildEntry, OUTBOX_KEY } from './outbox';

const auth = { orgId: 'org_a', userId: 'usr_a' };
const target = { projectId: 'p1', artifactId: 'part_1', baseRev: 1, snapshotVersion: 3 };
const entry = () => newRebuildEntry(auth, target, { features: [{ h: 14 }] }, 'needs_resolution');

describe('persisted edits', () => {
  // Own storage: Node >= 25 defines a global localStorage that hides the jsdom one
  let data: Map<string, string>;
  let full: boolean;
  beforeEach(() => {
    data = new Map();
    full = false;
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => data.get(k) ?? null,
      setItem: (k: string, v: string) => {
        if (full) throw new Error('quota');
        data.set(k, v);
      },
    });
  });

  it('survives a reload with author, project, document, versions and conflict', () => {
    changeOutbox((all) => [...all, { ...entry(), conflictId: 'cfl-1' }]);
    expect(loadOutbox()).toMatchObject([{ ...auth, ...target, conflictId: 'cfl-1', body: { features: [{ h: 14 }] } }]);
  });

  it('applies changes to stored data, not to an outdated copy of another window', () => {
    const [a, b] = [entry(), entry()];
    changeOutbox((all) => [...all, a]);
    changeOutbox((all) => [...all, b]);
    changeOutbox((all) => all.filter((e) => e.id !== a.id));
    expect(loadOutbox().map((e) => e.id)).toEqual([b.id]);
  });

  it('separates entries of other users and organizations', () => {
    const e = entry();
    expect(isOwnEntry(e, auth)).toBe(true);
    expect(isOwnEntry(e, { ...auth, userId: 'usr_b' })).toBe(false);
    expect(isOwnEntry(e, { ...auth, orgId: 'org_b' })).toBe(false);
  });

  it('reports when the edit could not be written to storage', () => {
    full = true;
    const res = changeOutbox((all) => [...all, entry()]);
    expect(res.saved).toBe(false);
    expect(res.entries).toHaveLength(1);
    expect(data.has(OUTBOX_KEY)).toBe(false);
  });
});
