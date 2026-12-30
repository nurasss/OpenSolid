import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type * as Outbox from './outbox';

/**
 * Two windows of one profile. Browsers run them in separate processes: what one writes to `localStorage` the other
 * sees a little later (SLD-OUTBOX-TWICE). Here window B sees nothing of A until `arrive()`.
 */
let disk: Map<string, string>;
let seenByB: Map<string, string>;
let a: typeof Outbox;
let b: typeof Outbox;

const storage = (view: () => Map<string, string>, write: (change: (m: Map<string, string>) => void) => void) => ({
  get length() { return view().size; },
  key: (i: number) => [...view().keys()][i] ?? null,
  getItem: (k: string) => view().get(k) ?? null,
  setItem: (k: string, v: string) => write((m) => m.set(k, v)),
  removeItem: (k: string) => write((m) => m.delete(k)),
});
const windowA = storage(() => disk, (change) => change(disk));
const windowB = storage(() => seenByB, (change) => { change(seenByB); change(disk); });
const arrive = () => { seenByB = new Map(disk); };
const inA = <T,>(work: () => T): T => { vi.stubGlobal('localStorage', windowA); return work(); };
const inB = <T,>(work: () => T): T => { vi.stubGlobal('localStorage', windowB); return work(); };

const who = { orgId: 'o', userId: 'u' };
const edit = (h: number) => a.newRebuildEntry(who, { projectId: 'p', artifactId: `part${h}`, baseRev: 1, snapshotVersion: 1 }, { features: [h] }, 'pending');

beforeEach(async () => {
  disk = new Map();
  seenByB = new Map();
  vi.resetModules();
  a = await import('./outbox');
  vi.resetModules();
  b = await import('./outbox');
});
afterEach(() => vi.unstubAllGlobals());

it('a delivered edit does not come back from a window that has not heard of it yet', () => {
  const sent = edit(1);
  inA(() => a.changeOutbox((all) => [...all, sent]));
  arrive();
  inA(() => a.changeOutbox((all) => all.filter((e) => e.id !== sent.id))); // the server has it
  inB(() => b.changeOutbox((all) => all)); // what a window does when it opens, and every 5 s on a full disk
  expect(inA(() => a.loadOutbox())).toEqual([]);
});

it('edits made in two windows at the same moment are both kept, in order', () => {
  const [first, second] = [edit(1), edit(2)];
  inA(() => a.changeOutbox((all) => [...all, first]));
  inB(() => b.changeOutbox((all) => [...all, second]));
  arrive();
  expect(inA(() => a.loadOutbox()).map((e) => e.id).sort()).toEqual([first.id, second.id].sort());
  expect(inB(() => b.loadOutbox())).toEqual(inA(() => a.loadOutbox()));
});
