/**
 * What the window that held the sending lock wrote to `localStorage` may reach the next holder later than the lock
 * does: Firefox runs windows in separate processes (SLD-OUTBOX-TWICE). The next holder would then send a delivered
 * edit again and write the queue back from its old copy. So the holder numbers its last write in `localStorage` and
 * records the number in IndexedDB, whose committed transactions every window sees. Before reading the queue the next
 * holder waits until `localStorage` shows that number.
 */
export const STAMP_KEY = 'opensolid_outbox_stamp';

/** Every look at the ledger is a turn of the event loop; no timers, the wait must not depend on them */
const MAX_LOOKS = 300;

export interface Ledger {
  read: () => Promise<number>;
  write: (stamp: number) => Promise<void>;
}

export interface QueueBarrier {
  /** Under the lock, before the queue is read */
  caughtUp: () => Promise<void>;
  /** Under the lock, after the queue has been written */
  publish: () => Promise<void>;
}

const shown = (): number => Number(localStorage.getItem(STAMP_KEY)) || 0;

export function queueBarrier(ledger: Ledger | null = indexedDbLedger()): QueueBarrier {
  if (!ledger) return { caughtUp: async () => {}, publish: async () => {} };
  return {
    async caughtUp() {
      const wanted = await ledger.read().catch(() => 0);
      // If the number never appears (storage cleared or refused), the edit still goes: its key makes it safe
      for (let look = 0; shown() < wanted && look < MAX_LOOKS; look++) await ledger.read().catch(() => 0);
    },
    async publish() {
      const stamp = shown() + 1;
      try {
        localStorage.setItem(STAMP_KEY, String(stamp));
      } catch {
        return; // nothing to wait for: a number that was not stored must not be announced
      }
      await ledger.write(stamp).catch(() => {});
    },
  };
}

export function indexedDbLedger(): Ledger | null {
  if (typeof indexedDB === 'undefined') return null;
  let opening: Promise<IDBDatabase> | null = null;
  const open = () => {
    opening ??= new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open('opensolid', 1);
      request.onupgradeneeded = () => request.result.createObjectStore('ledger');
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    }).catch((err) => {
      opening = null;
      throw err;
    });
    return opening;
  };
  const run = async <T,>(mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> => {
    const db = await open();
    return new Promise<T>((resolve, reject) => {
      const transaction = db.transaction('ledger', mode);
      const request = work(transaction.objectStore('ledger'));
      transaction.oncomplete = () => resolve(request.result);
      transaction.onerror = transaction.onabort = () => reject(transaction.error);
    });
  };
  return {
    read: async () => Number(await run('readonly', (store) => store.get('outbox'))) || 0,
    write: async (stamp) => {
      await run('readwrite', (store) => store.put(stamp, 'outbox'));
    },
  };
}
