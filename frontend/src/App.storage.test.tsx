import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from './App';
import { changeOutbox, loadOutbox, newRebuildEntry } from './lib/outbox';
import { authFor } from './lib/session';

vi.mock('./components/Viewport3D', () => ({ Viewport3D: () => null }));

/** What the copy on disk answers: false on a full disk */
const disk = vi.hoisted(() => ({ takes: true }));
vi.mock('./lib/queueMirror', () => ({
  copyQueue: () => {},
  queueCopied: () => Promise.resolve(disk.takes),
  diskTakes: () => Promise.resolve(disk.takes),
}));

let root: Root;
let host: HTMLElement;

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const data = new Map<string, string>();
  // Like a web view on a full disk: every write is accepted and nothing says it will be lost
  vi.stubGlobal('localStorage', {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
  });
  vi.stubGlobal('fetch', async (path: string) =>
    path.endsWith('/rebuild')
      ? new Response(JSON.stringify({ code: 'E503', detail: '' }), { status: 503 })
      : new Response('[]', { status: 200 }),
  );
  changeOutbox((all) => [
    ...all,
    newRebuildEntry(authFor(null, 'admin'), { projectId: 'p', artifactId: 'part_a', baseRev: 1, snapshotVersion: 1 }, { features: [] }, 'pending'),
  ]);
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

const open = () =>
  act(async () => {
    root.render(<App session={null} />);
    await new Promise((r) => setTimeout(r, 80));
  });

it('says the edit is kept in the queue when the disk has it', async () => {
  disk.takes = true;
  await open();
  expect(host.textContent).toContain('Правка сохранена в очереди');
  expect(host.textContent).toContain('записаны на этом устройстве');
  expect(host.querySelector('[data-testid="queue-not-stored"]')).toBeNull();
});

it('warns instead when the disk did not take it (SLD-DISK-FULL)', async () => {
  disk.takes = false;
  await open();
  expect(loadOutbox()).toHaveLength(1);
  expect(host.textContent).not.toContain('Правка сохранена в очереди');
  expect(host.textContent).not.toContain('записаны на этом устройстве');
  expect(host.querySelector('[data-testid="queue-not-stored"]')?.textContent).toContain('пропадёт при закрытии окна');
});
