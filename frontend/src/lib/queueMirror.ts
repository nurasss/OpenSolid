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
  /** `put` is asked when the disk is ready to write, so it is what the queue holds then */
  write: (put: () => OutboxEntry[], removed: string[]) => Promise<void>;
  /** Was this edit delivered or discarded, by any window? */
  gone: (id: string) => Promise<boolean>;
}

/** An unsent draft as it lies on disk; `value` null: sent or discarded at that time */
export interface DraftRecord {
  draftAt: number;
  value: unknown;
}

export interface DraftCopy {
  /** false: the disk did not take it, or did not answer */
  writeDraft: (key: string, record: DraftRecord) => Promise<boolean>;
  readDrafts: (prefix: string) => Promise<[string, DraftRecord][]>;
}

const EDIT = 'outbox:';
/** An edit that has left the queue leaves its id and the time here: committed at once for every window */
const GONE = 'gone:';
const GONE_FOR_MS = 30 * 86_400_000;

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

function indexedDbCopy(): (CopyStore & DraftCopy) | null {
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
  const run = async <T,>(mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest<T> | (() => T)): Promise<T> => {
    const db = await open();
    try {
      return await inTransaction(db, mode, work);
    } catch (err) {
      // After a disk error the browser closes the connection and it never works again: the next try opens a new one
      opening = null;
      db.close();
      throw err;
    }
  };
  const inTransaction = <T,>(db: IDBDatabase, mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest<T> | (() => T)) =>
    new Promise<T>((resolve, reject) => {
      // "strict": complete means on disk, not only handed to the engine
      const transaction = db.transaction('copy', mode, { durability: 'strict' });
      const request = work(transaction.objectStore('copy'));
      transaction.oncomplete = () => resolve(typeof request === 'function' ? request() : request.result);
      transaction.onerror = transaction.onabort = () => reject(transaction.error);
    });
  return {
    read: () =>
      run('readwrite', (store) => {
        // Earlier releases kept one list: every edit moves to a key of its own, in the same transaction
        const list = store.get('outbox');
        const kept = store.getAll(IDBKeyRange.bound(EDIT, `${EDIT}\uffff`)) as IDBRequest<OutboxEntry[]>;
        const range = IDBKeyRange.bound(GONE, `${GONE}\uffff`);
        const left = store.getAllKeys(range);
        const times = store.getAll(range) as IDBRequest<number[]>;
        times.onsuccess = () =>
          times.result.forEach((at, i) => {
            if (at < Date.now() - GONE_FOR_MS) store.delete(left.result[i]);
          });
        list.onsuccess = () => {
          if (!Array.isArray(list.result)) return;
          for (const e of list.result as OutboxEntry[]) if (e?.id) store.put(e, EDIT + e.id);
          store.delete('outbox');
        };
        return () => {
          const gone = new Set(left.result.map(String));
          return [...(Array.isArray(list.result) ? (list.result as OutboxEntry[]) : []), ...kept.result].filter(
            (e) => !gone.has(GONE + e?.id),
          );
        };
      }),
    write: (put, removed) =>
      run('readwrite', (store) => {
        for (const e of put()) store.put(e, EDIT + e.id);
        for (const id of removed) {
          store.delete(EDIT + id);
          store.put(Date.now(), GONE + id);
        }
        return () => undefined;
      }),
    gone: async (id) => (await run('readonly', (store) => store.count(GONE + id))) > 0,
    writeDraft: (key, record) =>
      confirmed(
        run('readwrite', (store) => {
          // Another window may have written a later version of the same draft meanwhile
          const held = store.get(key);
          held.onsuccess = () => {
            if (!(held.result?.draftAt > record.draftAt)) store.put(record, key);
          };
          return () => undefined;
        }),
      ),
    readDrafts: (prefix) =>
      inTime(
        run('readonly', (store) => {
          const range = IDBKeyRange.bound(prefix, `${prefix}\uffff`);
          const keys = store.getAllKeys(range);
          const values = store.getAll(range);
          return () => keys.result.map((key, i): [string, DraftRecord] => [String(key), values.result[i] as DraftRecord]);
        }),
        [],
      ),
  };
}

const store = indexedDbCopy();
export const draftCopy: DraftCopy | null = store;
/** Without a copy store there is nothing better to ask than `localStorage` itself */
let written: Promise<boolean> = Promise.resolve(true);

const confirmed = (job: Promise<unknown>): Promise<boolean> => inTime(job.then(() => true), false);

/** False until a copy has succeeded: what the window was opened with, or what a full disk refused, is not known to be there */
let complete = false;

/** `altered` and `removed` by the latest change; `all` gives the whole queue when the copy may lack more than that */
export function copyQueue(
  altered: OutboxEntry[],
  removed: string[],
  all: () => OutboxEntry[],
  to: CopyStore | null = store,
): void {
  if (!to) return;
  const whole = !complete;
  const job = confirmed(to.write(whole ? all : () => altered, removed));
  written = job;
  void job.then((taken) => {
    if (!taken) complete = false;
    else if (whole && written === job) complete = true;
  });
}

/** Waits for the latest copy, an edit is sent only after that. false: the disk did not take it, or did not answer */
export function queueCopied(): Promise<boolean> {
  return written;
}

/** Asked under the sending lock. `localStorage` may still show an edit that another window has delivered */
export function isGone(id: string, from: CopyStore | null = store): Promise<boolean> {
  return from ? inTime(from.gone(id), false) : Promise.resolve(false);
}

/** Before the first screen: edits `localStorage` no longer holds return to the queue */
export async function restoreQueue(from: CopyStore | null = store): Promise<void> {
  if (!from) return;
  const kept = await inTime(from.read(), []);
  const present = new Set(loadOutbox().map((e) => e.idempotencyKey));
  const lost = kept.filter((e) => e && e.idempotencyKey && !present.has(e.idempotencyKey));
  if (lost.length === 0) return;
  changeOutbox((all) => [...all, ...lost.filter((e) => !all.some((x) => x.idempotencyKey === e.idempotencyKey))]);
}
