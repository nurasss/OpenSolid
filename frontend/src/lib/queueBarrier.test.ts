import { afterEach, describe, expect, it } from 'vitest';
import { queueBarrier, STAMP_KEY, type Ledger } from './queueBarrier';

/** Committed values are seen at once, as with IndexedDB; `onRead` plays the passing of time */
function ledger(onRead: () => void = () => {}): Ledger {
  let value = 0;
  return {
    read: async () => (onRead(), value),
    write: async (stamp) => {
      value = stamp;
    },
  };
}

describe('queue barrier', () => {
  afterEach(() => localStorage.clear());

  it('waits until storage shows what the previous holder of the lock wrote', async () => {
    let reads = 0;
    const shared = ledger(() => {
      if (++reads === 4) localStorage.setItem(STAMP_KEY, '1'); // the write of the other window arrives
    });
    await queueBarrier(shared).publish();
    localStorage.removeItem(STAMP_KEY); // this window has not seen it yet
    await queueBarrier(shared).caughtUp();
    expect(reads).toBe(4);
    expect(localStorage.getItem(STAMP_KEY)).toBe('1');
  });

  it('does not wait for ever when the number never appears', async () => {
    const shared = ledger();
    await queueBarrier(shared).publish();
    localStorage.clear();
    await queueBarrier(shared).caughtUp();
  });

  it('does nothing without IndexedDB or with a broken one', async () => {
    await queueBarrier(null).caughtUp();
    const broken: Ledger = { read: () => Promise.reject(new Error('no')), write: () => Promise.reject(new Error('no')) };
    await queueBarrier(broken).publish();
    await queueBarrier(broken).caughtUp();
  });
});
