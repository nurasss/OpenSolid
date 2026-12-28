import { afterEach, describe, expect, it, vi } from 'vitest';
import { changeOutbox, damagedRecords, loadOutbox, OUTBOX_KEY } from './outbox';

const legacy = { orgId: 'o', userId: 'u', path: '/v1/parts/p1/rebuild', body: { h: 1 } };

describe('an old or damaged queue (LOC-04)', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it('moves every valid action once, however often it is read and written', () => {
    localStorage.setItem(OUTBOX_KEY, JSON.stringify([legacy, legacy]));
    changeOutbox((all) => all);
    changeOutbox((all) => all);
    expect(loadOutbox()).toHaveLength(1);
    expect(damagedRecords()).toEqual([]);
  });

  it.each([['{not json'], ['{"a":1}'], [JSON.stringify([legacy, 'broken', null])]])(
    'keeps what cannot be read, apart, before writing over it: %s',
    (raw) => {
      localStorage.setItem(OUTBOX_KEY, raw);
      changeOutbox((all) => all);
      changeOutbox((all) => all);
      expect(damagedRecords()).toEqual([raw]);
      expect(loadOutbox().length).toBe(raw.includes('rebuild') ? 1 : 0);
    },
  );

  it('does not write over a damaged queue it cannot keep a copy of', () => {
    localStorage.setItem(OUTBOX_KEY, '{not json');
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError');
    });
    expect(changeOutbox((all) => all).saved).toBe(false);
    expect(localStorage.getItem(OUTBOX_KEY)).toBe('{not json');
  });
});
