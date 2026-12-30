import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiProblemError, type ApiAuth } from './api';
import { changeOutbox, loadOutbox, newRebuildEntry } from './outbox';
import { OutboxSender } from './outboxSender';
import { MAX_SERVER_ERRORS } from './retryPolicy';
import { parseRetryAfter } from './retryAfter';
import { authFor, type Session } from './session';
import type { OutboxEntry } from './types';
import { mapStorage } from './testStorage';

const local = authFor(null, 'admin');
const session = (sessionToken: string, userId = 'usr_a'): Session => ({
  sessionToken, orgId: 'org_a', userId, role: 'editor', canExport: true,
});
const entry = (h: number, auth: ApiAuth = local, artifactId = 'part_1'): OutboxEntry =>
  newRebuildEntry(auth, { projectId: 'p', artifactId, baseRev: 1, snapshotVersion: 1 }, { features: [h] }, 'pending');
const refusal = (status: number, retryAfterMs?: number, code = `E${status}`) =>
  new ApiProblemError({ status, code, title: '', detail: '', traceId: '', allowedAction: '' }, retryAfterMs);
const heights = () => loadOutbox().map((e) => e.body.features?.[0]);
const tick = (ms: number) => vi.advanceTimersByTimeAsync(ms);

let data: Map<string, string>;
let storageFull: boolean;
let senders: OutboxSender[];

/** A window of the browser: its own sender on the shared storage and an answer for every request */
function openWindow(answers: (unknown | Promise<unknown>)[] = [], auth: ApiAuth | null = local) {
  const w = {
    auth,
    answers,
    sent: [] as { h: unknown; key: string; user: string; at: number }[],
    sender: null as unknown as OutboxSender,
  };
  w.sender = new OutboxSender({
    auth: () => w.auth,
    change: (c) => void changeOutbox(c),
    deliver: async (who, e) => {
      w.sent.push({ h: e.body.features?.[0], key: e.idempotencyKey, user: who.userId, at: Date.now() });
      const answer = await w.answers.shift();
      if (answer) throw answer;
    },
    settled: () => undefined,
  });
  senders.push(w.sender);
  return w;
}

beforeEach(() => {
  vi.useFakeTimers({ now: 1_800_000_000_000 });
  data = new Map();
  storageFull = false;
  senders = [];
  vi.stubGlobal('localStorage', mapStorage(() => data, () => storageFull));
  // Same rule as Web Locks: one holder, the others wait in order
  let tail: Promise<unknown> = Promise.resolve();
  vi.stubGlobal('navigator', {
    locks: {
      request: (_name: string, _opts: unknown, job: () => Promise<void>) => {
        const run = tail.then(job);
        tail = run.catch(() => undefined);
        return run;
      },
    },
  });
});
afterEach(() => {
  senders.forEach((s) => s.stop());
  storageFull = false;
  changeOutbox(() => []);
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('automatic retries', () => {
  it('repeats after a lost connection on time, with the same key and growing pauses', async () => {
    const w = openWindow([new TypeError('x'), new TypeError('x'), new TypeError('x')]);
    w.sender.start();
    const start = Date.now();
    expect(await w.sender.submit(entry(14))).toBe('waiting');
    await tick(4_900);
    expect(w.sent).toHaveLength(1);
    await tick(60_000);
    expect(w.sent.map((s) => s.at - start)).toEqual([0, 5_000, 15_000, 35_000]);
    expect(new Set(w.sent.map((s) => s.key)).size).toBe(1);
    expect(loadOutbox()).toEqual([]);
    await tick(3_600_000);
    expect(w.sent).toHaveLength(4);
  });

  it.each([429, 503])('waits for Retry-After of %i, also by hand and when the network returns', async (status) => {
    const w = openWindow([refusal(status, 60_000)]);
    w.sender.start();
    await w.sender.submit(entry(14));
    await tick(59_000);
    await w.sender.wake('now');
    expect(w.sent).toHaveLength(1);
    await tick(1_000);
    expect(w.sent).toHaveLength(2);
    expect(heights()).toEqual([]);
  });

  it('lets the user and the online event skip only our own back-off', async () => {
    const w = openWindow([new TypeError('x')]);
    w.sender.start();
    await w.sender.submit(entry(14));
    await w.sender.wake('now');
    expect(w.sent).toHaveLength(2);
  });

  it('keeps the schedule after a restart', async () => {
    const first = openWindow([refusal(503, 40_000)]);
    first.sender.start();
    await first.sender.submit(entry(14));
    first.sender.stop();
    await tick(10_000);
    const second = openWindow();
    second.sender.start();
    await tick(29_000);
    expect([first.sent.length, second.sent.length]).toEqual([1, 0]);
    await tick(1_000);
    expect(second.sent.map((s) => s.key)).toEqual([first.sent[0].key]);
  });

  it('gives up on repeated server errors, keeps the edit and goes on with the next one', async () => {
    const w = openWindow(Array.from({ length: MAX_SERVER_ERRORS }, () => refusal(500)));
    w.sender.start();
    await w.sender.submit(entry(14));
    void w.sender.submit(entry(15, local, 'part_2'));
    await tick(3_600_000);
    expect(w.sent.map((s) => s.h)).toEqual([14, 14, 14, 14, 14, 15]);
    expect(loadOutbox()).toMatchObject([{ status: 'failed' }]);
  });

  it('is not held back forever by a clock that was moved', async () => {
    changeOutbox((all) => [...all, { ...entry(14), attempts: 1, nextRetryAt: Date.now() + 10 * 365 * 86_400_000 }]);
    const w = openWindow();
    w.sender.start();
    await tick(0);
    expect(w.sent).toHaveLength(1);
  });
});

describe('order and later edits', () => {
  it('does not let a later edit overtake a waiting one', async () => {
    const w = openWindow([refusal(429, 30_000)]);
    w.sender.start();
    await w.sender.submit(entry(14));
    expect(await w.sender.submit(entry(15))).toBe('waiting');
    expect(w.sent.map((s) => s.h)).toEqual([14]);
    await tick(30_000);
    expect(w.sent.map((s) => s.h)).toEqual([14, 14, 15]);
  });

  it('keeps an edit made while the previous one is on its way', async () => {
    let answer!: (v: unknown) => void;
    const w = openWindow([new Promise((r) => (answer = r)), refusal(412)]);
    w.sender.start();
    const first = w.sender.submit(entry(15));
    const second = w.sender.submit(entry(16));
    await tick(1_000);
    expect(w.sent.map((s) => s.h)).toEqual([15]);
    answer(undefined);
    expect([await first, await second]).toEqual(['saved', 'refused']);
    expect(loadOutbox()).toMatchObject([{ status: 'needs_resolution', body: { features: [16] } }]);
  });

  it('sends each edit once when two windows share the queue', async () => {
    const [a, b] = [openWindow([new TypeError('x')]), openWindow()];
    a.sender.start();
    b.sender.start();
    await a.sender.submit(entry(14));
    void b.sender.wake('schedule');
    await tick(60_000);
    expect(a.sent.length + b.sent.length).toBe(2);
  });

  it('sends an edit once even if storage takes no writes', async () => {
    storageFull = true;
    const w = openWindow([new TypeError('x')]);
    w.sender.start();
    await w.sender.submit(entry(14));
    expect(heights()).toEqual([14]);
    await tick(600_000);
    expect(w.sent).toHaveLength(2);
    expect(data.size).toBe(0);
  });
});

describe('an edit another window has delivered (SLD-OUTBOX-TWICE)', () => {
  it('is not sent, however long localStorage goes on showing it', async () => {
    const sent: string[] = [];
    const [done, mine] = [entry(14), entry(15)];
    changeOutbox((all) => [...all, done, mine]);
    const nothing = { caughtUp: async () => {}, publish: async () => {} };
    const sender = new OutboxSender(
      { auth: () => local, change: (c) => void changeOutbox(c), deliver: async (_auth, e) => sent.push(e.id), settled: () => {} },
      nothing,
      async (id) => id === done.id,
    );
    senders.push(sender);
    sender.start();
    await tick(1000);
    expect(sent).toEqual([mine.id]);
    expect(loadOutbox()).toEqual([]);
  });
});

describe('session, rights and users', () => {
  it.each([refusal(401), refusal(403, undefined, 'INVALID_SESSION'), refusal(403, undefined, 'SESSION_REVOKED')])(
    'waits for a new session of the same user after %#',
    async (lost) => {
      // The random part of a key can spell anything; the token must not be something it can spell
      vi.spyOn(Math, 'random').mockReturnValue(parseInt('t1aaaa', 36) / 36 ** 6);
      const old = authFor(session('tok_old'), '');
      const w = openWindow([lost], old);
      w.sender.start();
      await w.sender.submit(entry(14, old));
      await tick(3_600_000);
      await w.sender.wake('now');
      expect(w.sent).toHaveLength(1);
      expect(data.size).toBeGreaterThan(0);
      expect([...data.values()].join()).not.toContain('tok_old');

      w.auth = authFor(session('t2', 'usr_b'), '');
      await w.sender.wake('now');
      expect(w.sent).toHaveLength(1);

      w.auth = authFor(session('t3'), '');
      await w.sender.wake('schedule');
      expect(w.sent.map((s) => s.user)).toEqual(['usr_a', 'usr_a']);
      expect(loadOutbox()).toEqual([]);
    },
  );

  it('stops on 403 and keeps the edit', async () => {
    const w = openWindow([refusal(403)]);
    w.sender.start();
    expect(await w.sender.submit(entry(14))).toBe('refused');
    await tick(3_600_000);
    await w.sender.wake('now');
    expect(w.sent).toHaveLength(1);
    expect(loadOutbox()).toMatchObject([{ status: 'stopped_403', body: { features: [14] } }]);
  });

  it('stops between two edits when the role or the user changes', async () => {
    let answer!: (v: unknown) => void;
    const w = openWindow([new Promise((r) => (answer = r))]);
    w.sender.start();
    void w.sender.submit(entry(14));
    void w.sender.submit(entry(15));
    await tick(0);
    w.auth = null;
    answer(undefined);
    await tick(3_600_000);
    expect(w.sent.map((s) => s.h)).toEqual([14]);
    expect(heights()).toEqual([15]);
  });
});

describe('Retry-After', () => {
  it('reads seconds and dates by the clock of the server, and ignores garbage', () => {
    const date = 'Fri, 25 Dec 2026 10:00:00 GMT';
    expect(parseRetryAfter('7', null, 0)).toBe(7_000);
    expect(parseRetryAfter('Fri, 25 Dec 2026 10:01:00 GMT', date, 0)).toBe(60_000);
    expect(parseRetryAfter('soon', date, 0)).toBeUndefined();
    expect(parseRetryAfter(null, date, 0)).toBeUndefined();
    expect(parseRetryAfter('999999999', null, 0)).toBe(86_400_000);
  });
});
