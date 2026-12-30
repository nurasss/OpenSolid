// @vitest-environment jsdom
import { expect, it, vi } from 'vitest';

/** The disk was full: the browser has closed the connection, and every later transaction on it throws. */
it('opens the storage again after a disk error', async () => {
  const kept = new Map<string, unknown>();
  let opened = 0;
  const connection = (dead: boolean) => ({
    close: () => undefined,
    transaction: () => {
      if (dead) throw new DOMException('The database connection is closing.', 'InvalidStateError');
      const transaction: { oncomplete?: () => void; objectStore: () => unknown } = {
        objectStore: () => ({
          put: (value: unknown, key: string) => {
            kept.set(key, value);
            return { result: key };
          },
        }),
      };
      setTimeout(() => transaction.oncomplete?.());
      return transaction;
    },
  });
  vi.stubGlobal('indexedDB', {
    open: () => {
      const request: { result: unknown; onsuccess?: () => void } = { result: connection(++opened === 1) };
      setTimeout(() => request.onsuccess?.());
      return request;
    },
  });
  vi.resetModules();
  const { copyQueue, queueCopied } = await import('./queueMirror');
  copyQueue([]);
  expect(await queueCopied()).toBe(false);
  copyQueue([]);
  expect(await queueCopied()).toBe(true);
  expect(opened).toBe(2);
  expect(kept.has('outbox')).toBe(true);
  vi.unstubAllGlobals();
});
