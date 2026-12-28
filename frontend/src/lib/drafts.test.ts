import { afterEach, describe, expect, it, vi } from 'vitest';
import { loadDraft, loadDrafts, saveDraft } from './drafts';

const me = { orgId: 'o', userId: 'u' };

describe('drafts', () => {
  afterEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('keeps one draft per thing and per user, and removes a finished one', () => {
    expect(saveDraft(me, 'asm', 'a1', { n: 1 })).toBe(true);
    saveDraft(me, 'asm', 'a2', { n: 2 });
    saveDraft({ orgId: 'o', userId: 'other' }, 'asm', 'a3', { n: 3 });
    expect(loadDrafts(me, 'asm')).toEqual({ a1: { n: 1 }, a2: { n: 2 } });
    saveDraft(me, 'asm', 'a1', null);
    expect(loadDrafts(me, 'asm')).toEqual({ a2: { n: 2 } });
  });

  it('says so when storage refuses, and survives a damaged value', () => {
    saveDraft(me, 'sketch', 'p', { n: 1 });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError');
    });
    expect(saveDraft(me, 'sketch', 'p', { n: 2 })).toBe(false);
    expect(loadDraft(me, 'sketch', 'p')).toEqual({ n: 1 });
    vi.restoreAllMocks();
    localStorage.setItem(localStorage.key(0)!, '{broken');
    expect(loadDraft(me, 'sketch', 'p')).toBeNull();
  });
});
