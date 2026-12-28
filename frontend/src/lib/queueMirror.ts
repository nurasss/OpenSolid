/**
 * The desktop web views write `localStorage` to disk some hundreds of milliseconds late: a crash in that time took
 * the edit with it (LOC-02 on the built package). A committed IndexedDB transaction survives a crash, so the queue
 * is copied there on every change and what `localStorage` lost comes back at the next start. Bringing back an edit
 * that had already been delivered is safe: it repeats its idempotency key.
 *
 * The copy is also the only honest answer to "is it saved": on a full disk `localStorage` accepts a write and loses it
 * later without a word, while the IndexedDB transaction is aborted (SLD-DISK-FULL).
 */
import { changeOutbox, loadOutbox } from './outbox';
import type { OutboxEntry } from './types';

export interface CopyStore {
  read: () => Promise<OutboxEntry[]>;
  write: (entries: OutboxEntry[]) => Promise<void>;
  /** Writes something of the same size as `value` aside, to learn whether the disk takes it */
  probe: (value: unknown) => Promise<void>;
}

/** A storage that does not answer must not stop the application or the queue */
const PATIENCE_MS = 3000;

const inTime = <T,>(job: Promise<T>, otherwise: T): Promise<T> =>
  new Promise((resolve) => {
    const timer = setTimeout(() => resolve(otherwise), PATIENCE_MS);
    void job.catch(() => otherwise).then((value) => {
      clearTimeout(timer);
      resolve(value);
    });
  });

function indexedDbCopy(): CopyStore | null {
  if (typeof indexedDB === 'undefined') return null;
  let opening: Promise<IDBDatabase> | null = null;
  const open = () => {
    opening ??= new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open('opensolid-queue', 1);
      request.onupgradeneeded = () => request.result.createObjectStore('copy');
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
      // "strict": complete means on disk, not only handed to the engine
      const transaction = db.transaction('copy', mode, { durability: 'strict' });
      const request = work(transaction.objectStore('copy'));
      transaction.oncomplete = () => resolve(request.result);
      transaction.onerror = transaction.onabort = () => reject(transaction.error);
    });
  };
  return {
    read: async () => {
      const kept: unknown = await run('readonly', (store) => store.get('outbox'));
      return Array.isArray(kept) ? (kept as OutboxEntry[]) : [];
    },
    write: async (entries) => {
      await run('readwrite', (store) => store.put(entries, 'outbox'));
    },
    probe: async (value) => {
      await run('readwrite', (store) => store.put(value, 'probe'));
    },
  };
}

const store = indexedDbCopy();
/** Without a copy store there is nothing better to ask than `localStorage` itself */
let written: Promise<boolean> = Promise.resolve(true);

const confirmed = (job: Promise<void>): Promise<boolean> => inTime(job.then(() => true), false);

export function copyQueue(entries: OutboxEntry[], to: CopyStore | null = store): void {
  if (to) written = confirmed(to.write(entries));
}

/** Waits for the latest copy, an edit is sent only after that. false: the disk did not take it, or did not answer */
export function queueCopied(): Promise<boolean> {
  return written;
}

/** For work kept only in `localStorage` (drafts): would the disk take that much now */
export function diskTakes(value: unknown, to: CopyStore | null = store): Promise<boolean> {
  return to ? confirmed(to.probe(value)) : Promise.resolve(true);
}

/** Before the first screen: edits `localStorage` no longer holds return to the queue */
export async function restoreQueue(from: CopyStore | null = store): Promise<void> {
  if (!from) return;
  const kept = await inTime(from.read(), []);
  const present = new Set(loadOutbox().map((e) => e.idempotencyKey));
  const lost = kept.filter((e) => e && e.idempotencyKey && !present.has(e.idempotencyKey));
  if (lost.length === 0) return;
  changeOutbox((all) =>
    [...all, ...lost.filter((e) => !all.some((x) => x.idempotencyKey === e.idempotencyKey))]
      .sort((a, b) => (a.createdAtUtc ?? '').localeCompare(b.createdAtUtc ?? '')),
  );
}
