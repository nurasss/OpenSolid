import { ApiProblemError, type ApiAuth } from './api';
import { loadOutbox } from './outbox';
import { queueBarrier } from './queueBarrier';
import { isGone, queueCopied } from './queueMirror';
import { afterFailure, isWaiting, nextToSend, untilNext, type Trigger } from './retryPolicy';
import type { OutboxEntry } from './types';

/** Timers stop while a computer sleeps, so a long wait is re-checked against the clock */
const MAX_TIMER_MS = 30_000;
const MIN_TIMER_MS = 1_000;

export type Outcome = 'saved' | 'waiting' | 'refused';

export interface SenderPort {
  /** Who is sending; null while queueing is on or the chosen role may not edit */
  auth: () => ApiAuth | null;
  change: (change: (entries: OutboxEntry[]) => OutboxEntry[]) => void;
  deliver: (auth: ApiAuth, entry: OutboxEntry) => Promise<unknown>;
  /** `direct`: the user is still waiting for this edit. `next` is the entry after a failure. */
  settled: (outcome: Outcome, next: OutboxEntry, direct: boolean, err?: unknown) => void;
}

/**
 * The only place that sends stored edits: oldest first, one at a time, one window at a time.
 * Everything is decided from storage right before each request, so what another window, the user or
 * a change of role did in the meantime counts. A repeated edit keeps its idempotency key.
 */
export class OutboxSender {
  private running = false;
  private draining: Promise<void> | null = null;
  private again: Trigger | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private lockWait = new AbortController();
  private readonly direct = new Map<string, (outcome: Outcome) => void>();

  constructor(private readonly port: SenderPort, private readonly barrier = queueBarrier(), private readonly gone = isGone) {}

  start(): void {
    this.running = true;
    this.lockWait = new AbortController();
    void this.wake('schedule');
  }

  /** A request already sent is finished and recorded; nothing else is sent */
  stop(): void {
    this.running = false;
    clearTimeout(this.timer);
    this.lockWait.abort();
  }

  submit(entry: OutboxEntry): Promise<Outcome> {
    const outcome = new Promise<Outcome>((resolve) => this.direct.set(entry.id, resolve));
    this.port.change((all) => [...all, entry]);
    void this.wake('now');
    return outcome;
  }

  /** Resolves when the queue has nothing more to send for now */
  wake(trigger: Trigger): Promise<void> {
    if (this.draining) {
      if (this.again !== 'now') this.again = trigger;
      return this.draining;
    }
    clearTimeout(this.timer);
    this.draining = this.drainAll(trigger).finally(() => {
      this.draining = null;
      // Asked for between the last look at the queue and this moment
      if (this.again && this.running) return this.wake(this.again);
      this.releaseDirect();
      this.schedule();
    });
    return this.draining;
  }

  private async drainAll(trigger: Trigger): Promise<void> {
    let next: Trigger | null = trigger;
    while (next && this.running) {
      this.again = null;
      await this.drain(next);
      next = this.again;
    }
  }

  private schedule(): void {
    clearTimeout(this.timer);
    const auth = this.port.auth();
    if (!this.running || !auth) return;
    const wait = untilNext(loadOutbox(), auth, Date.now());
    if (wait === Infinity) return;
    this.timer = setTimeout(() => void this.wake('schedule'), Math.min(MAX_TIMER_MS, Math.max(MIN_TIMER_MS, wait)));
  }

  private async drain(trigger: Trigger): Promise<void> {
    const owner = this.port.auth();
    if (!owner || !nextToSend(loadOutbox(), owner, Date.now(), trigger)) return;
    const sendAll = async () => {
      // What the window that sent before has written may not be visible here yet (SLD-OUTBOX-TWICE)
      await this.barrier.caughtUp();
      while (this.running) {
        const auth = this.port.auth();
        const entry = auth && nextToSend(loadOutbox(), auth, Date.now(), trigger);
        if (!auth || !entry) return;
        if (await this.gone(entry.id)) {
          this.port.change((all) => all.filter((e) => e.id !== entry.id));
          continue;
        }
        // One failure ends the round: the rest of the queue has to wait behind this edit
        const outcome = await this.send(auth, entry);
        await queueCopied(); // what became of the edit is known to every window before the lock is passed on
        await this.barrier.publish();
        if (outcome === 'waiting') return;
      }
    };
    // Web Locks need a secure context. Without them two windows may repeat a request at the same
    // moment, which the server recognizes by the idempotency key.
    if (!navigator.locks) return sendAll();
    const name = `opensolid-outbox:${JSON.stringify([owner.orgId, owner.userId])}`;
    const { signal } = this.lockWait;
    try {
      await navigator.locks.request(name, { signal }, sendAll);
    } catch (err) {
      if (!signal.aborted) throw err;
    }
  }

  private async send(auth: ApiAuth, entry: OutboxEntry): Promise<Outcome> {
    const patch = (p: Partial<OutboxEntry>) =>
      this.port.change((all) => all.map((e) => (e.id === entry.id ? { ...e, ...p } : e)));
    const drop = () => this.port.change((all) => all.filter((e) => e.id !== entry.id));
    patch({ status: 'sending' });
    let error: unknown;
    try {
      await queueCopied(); // on disk before it leaves
      await this.port.deliver(auth, entry);
    } catch (err) {
      error = err ?? new Error('Unknown failure');
    }
    const direct = this.direct.has(entry.id);
    if (error === undefined) {
      drop();
      return this.settle(entry, 'saved', direct);
    }
    const failure = afterFailure(entry, error, auth, Date.now());
    // Invalid input is still in front of the user; every other refused edit is kept
    if (direct && error instanceof ApiProblemError && [400, 422].includes(error.problem.status)) drop();
    else patch(failure);
    const next = { ...entry, ...failure };
    return this.settle(next, isWaiting(next) ? 'waiting' : 'refused', direct, error);
  }

  private settle(next: OutboxEntry, outcome: Outcome, direct: boolean, err?: unknown): Outcome {
    this.port.settled(outcome, next, direct, err);
    this.direct.get(next.id)?.(outcome);
    this.direct.delete(next.id);
    return outcome;
  }

  /** Edits that could not go yet, or that another window has sent meanwhile */
  private releaseDirect(): void {
    if (this.direct.size === 0) return;
    const stored = loadOutbox();
    for (const [id, resolve] of this.direct) {
      const entry = stored.find((e) => e.id === id);
      resolve(!entry ? 'saved' : isWaiting(entry) ? 'waiting' : 'refused');
    }
    this.direct.clear();
  }
}
