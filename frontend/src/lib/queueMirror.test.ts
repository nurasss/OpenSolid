import { afterEach, describe, expect, it } from 'vitest';
import { changeOutbox, loadOutbox, newRebuildEntry, OUTBOX_KEY } from './outbox';
import { copyQueue, queueCopied, restoreQueue, type CopyStore } from './queueMirror';
import type { OutboxEntry } from './types';

const who = { orgId: 'o', userId: 'u' };
const target = { projectId: 'pr', artifactId: 'p1', baseRev: 1, snapshotVersion: 1 };
const edit = (h: number) => newRebuildEntry(who, target, { features: [h] }, 'pending');

function copy(): CopyStore & { kept: OutboxEntry[] } {
  const store = {
    kept: [] as OutboxEntry[],
    read: async () => store.kept,
    write: async (entries: OutboxEntry[]) => {
      store.kept = entries;
    },
  };
  return store;
}

describe('copy of the queue (LOC-02)', () => {
  afterEach(() => localStorage.clear());

  it('brings back an edit that localStorage lost, once', async () => {
    const disk = copy();
    const entry = edit(14);
    changeOutbox((all) => [...all, entry]);
    copyQueue(loadOutbox(), disk);
    await queueCopied();
    localStorage.removeItem(OUTBOX_KEY); // the crash came before the web view wrote it
    await restoreQueue(disk);
    await restoreQueue(disk);
    expect(loadOutbox().map((e) => e.idempotencyKey)).toEqual([entry.idempotencyKey]);
  });

  it('adds nothing to a queue that is whole', async () => {
    const disk = copy();
    changeOutbox((all) => [...all, edit(1)]);
    disk.kept = loadOutbox();
    const before = localStorage.getItem(OUTBOX_KEY);
    await restoreQueue(disk);
    expect(localStorage.getItem(OUTBOX_KEY)).toBe(before);
  });

  it('does not stop the start when the copy cannot be read', async () => {
    await restoreQueue({ read: () => Promise.reject(new Error('no')), write: async () => {} });
    await restoreQueue(null);
    expect(loadOutbox()).toEqual([]);
  });
});
