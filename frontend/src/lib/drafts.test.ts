import { afterEach, describe, expect, it, vi } from 'vitest';
import { loadDraft, loadDrafts, restoreDrafts, saveDraft } from './drafts';
import type { DraftCopy, DraftRecord } from './queueMirror';

function disk(): DraftCopy & { kept: Map<string, DraftRecord> } {
  const kept = new Map<string, DraftRecord>();
  return {
    kept,
    writeDraft: async (key, record) => {
      kept.set(key, record);
      return true;
    },
    readDrafts: async () => [...kept],
  };
}

const me = { orgId: 'o', userId: 'u' };

describe('drafts', () => {
  afterEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('keeps one draft per thing and per user, and removes a finished one', async () => {
    expect(await saveDraft(me, 'asm', 'a1', { n: 1 })).toBe(true);
    saveDraft(me, 'asm', 'a2', { n: 2 });
    saveDraft({ orgId: 'o', userId: 'other' }, 'asm', 'a3', { n: 3 });
    expect(loadDrafts(me, 'asm')).toEqual({ a1: { n: 1 }, a2: { n: 2 } });
    saveDraft(me, 'asm', 'a1', null);
    expect(loadDrafts(me, 'asm')).toEqual({ a2: { n: 2 } });
  });

  it('brings back from the disk copy what localStorage lost, and not what was discarded (LOC-03)', async () => {
    const copy = disk();
    await saveDraft(me, 'asm', 'a1', { n: 1 }, copy);
    const old = { ...localStorage };
    await saveDraft(me, 'asm', 'a1', { n: 2 }, copy);
    await saveDraft(me, 'asm', 'a2', { n: 7 }, copy);
    // the crash: localStorage is as it was long ago
    localStorage.clear();
    for (const [key, value] of Object.entries(old)) localStorage.setItem(key, value as string);
    await restoreDrafts(copy);
    expect(loadDrafts(me, 'asm')).toEqual({ a1: { n: 2 }, a2: { n: 7 } });
    const before = { ...localStorage };
    await saveDraft(me, 'asm', 'a1', null, copy);
    for (const [key, value] of Object.entries(before)) localStorage.setItem(key, value as string);
    await restoreDrafts(copy);
    expect(loadDrafts(me, 'asm')).toEqual({ a2: { n: 7 } });
  });

  it('keeps the later of two versions, and reads a draft saved without a time', async () => {
    const copy = disk();
    await saveDraft(me, 'sketch', 'p', { n: 1 }, copy);
    await saveDraft(me, 'sketch', 'p', { n: 2 }, null); // the copy is behind
    await restoreDrafts(copy);
    expect(loadDraft(me, 'sketch', 'p')).toEqual({ n: 2 });
    localStorage.setItem(localStorage.key(0)!, '{"base":"x"}');
    expect(loadDraft(me, 'sketch', 'p')).toEqual({ base: 'x' });
  });

  it('says so when storage refuses, and survives a damaged value', async () => {
    void saveDraft(me, 'sketch', 'p', { n: 1 });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError');
    });
    expect(await saveDraft(me, 'sketch', 'p', { n: 2 })).toBe(false);
    expect(loadDraft(me, 'sketch', 'p')).toEqual({ n: 1 });
    vi.restoreAllMocks();
    localStorage.setItem(localStorage.key(0)!, '{broken');
    expect(loadDraft(me, 'sketch', 'p')).toBeNull();
  });
});
