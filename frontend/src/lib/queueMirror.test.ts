import { afterEach, describe, expect, it, vi } from 'vitest';
import { changeOutbox, loadOutbox, newRebuildEntry, OUTBOX_KEY } from './outbox';
import { copyQueue, diskTakes, queueCopied, restoreQueue, type CopyStore } from './queueMirror';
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
    probe: async () => {},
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
    await restoreQueue({ ...copy(), read: () => Promise.reject(new Error('no')) });
    await restoreQueue(null);
    expect(loadOutbox()).toEqual([]);
  });
});

describe('a copy the disk did not take (SLD-DISK-FULL)', () => {
  const full = () => Promise.reject(null); // what an aborted transaction gives on a full disk

  it('is not reported as saved, and the next good write is', async () => {
    copyQueue([], { ...copy(), write: full });
    expect(await queueCopied()).toBe(false);
    expect(await diskTakes('draft', { ...copy(), probe: full })).toBe(false);
    copyQueue([], copy());
    expect(await queueCopied()).toBe(true);
  });

  it('is not reported as saved when the storage does not answer', async () => {
    vi.useFakeTimers();
    copyQueue([], { ...copy(), write: () => new Promise<void>(() => {}) });
    const answer = queueCopied();
    await vi.advanceTimersByTimeAsync(3000);
    expect(await answer).toBe(false);
    vi.useRealTimers();
  });
});
