import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from './App';
import { changeOutbox, loadOutbox, newRebuildEntry } from './lib/outbox';
import { authFor, type Session } from './lib/session';

vi.mock('./components/Viewport3D', () => ({ Viewport3D: () => null }));

interface Call { method: string; path: string; token?: string }

const as = (userId: string, role = 'editor', orgId = 'org_a'): Session => ({
  sessionToken: `token-${orgId}-${userId}`, orgId, userId, role, canExport: true,
});
const part = (owner: string) => ({
  artifactId: `part_${owner}`, projectId: `proj_${owner}`, kind: 'part', title: owner, currentRev: 1, snapshotVersion: 1,
  status: 'draft', snapshot: { features: [{ featureId: 'f', kind: 'extrude', parentIds: [], parameters: { distance: 10 }, state: 'VALID' }] },
  metrics: { volumeMm3: 1, faces: [] },
});

let calls: Call[];
let root: Root;
let host: HTMLElement;
let rebuildStatus: number;

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const data = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
  });
  calls = [];
  rebuildStatus = 200;
  vi.stubGlobal('fetch', async (path: string, init: RequestInit = {}) => {
    const headers = init.headers as Record<string, string>;
    const token = headers['X-Session-Token'];
    const owner = token ? token.replace('token-', '') : 'local';
    calls.push({ method: init.method ?? 'GET', path, token });
    let body: unknown = [];
    let status = 200;
    if (path === '/v1/projects') body = [{ projectId: `proj_${owner}`, name: `Project of ${owner}` }];
    else if (path.endsWith('/artifacts')) body = [part(owner)];
    else if (path.startsWith('/v1/artifacts/') && !path.endsWith('/revisions')) body = part(owner);
    else if (path.endsWith('/rebuild')) status = rebuildStatus;
    return new Response(JSON.stringify(status === 200 ? body : { code: `E${status}`, detail: '' }), { status });
  });
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

const show = (session: Session | null) =>
  act(async () => {
    root.render(<App session={session} />);
    await new Promise((r) => setTimeout(r, 50));
  });
const settle = () => act(async () => new Promise((r) => setTimeout(r, 50)));
const count = () => host.querySelector('[data-testid="outbox-count"]')!.textContent!.split(': ')[1];
const commands = () => calls.filter((c) => c.method !== 'GET');
const queue = (session: Session | null, id: string) =>
  changeOutbox((all) => [
    ...all,
    newRebuildEntry(authFor(session, 'admin'), { projectId: 'p', artifactId: id, baseRev: 1, snapshotVersion: 1 }, { features: [] }, 'pending'),
  ]);

it('replaces everything on screen and sends only the queue of the signed-in user', async () => {
  const [alice, bob, beta] = [as('alice'), as('bob', 'reader'), as('alice', 'editor', 'org_b')];
  rebuildStatus = 401;
  queue(alice, 'part_of_alice');
  await show(alice);
  expect(count()).toBe('1');
  expect(host.querySelector('[data-testid="conflict-indicator"]')).not.toBeNull();
  rebuildStatus = 200;
  calls = [];

  await show(bob);
  expect(count()).toBe('0');
  expect(host.querySelector('[data-testid="conflict-indicator"]')).toBeNull();
  expect(host.querySelector('[role="alert"]')).toBeNull();
  expect(host.textContent).toContain('part_org_a-bob');
  expect(host.textContent).not.toContain('alice');
  await show(beta);
  expect(count()).toBe('0');
  expect(host.textContent).not.toContain('org_a');
  expect(commands()).toEqual([]);
  expect(loadOutbox()).toMatchObject([{ userId: 'alice', orgId: 'org_a', status: 'paused_auth' }]);

  // The rejected token does not continue the queue, a new session of the same user does
  await show(alice);
  expect(commands()).toEqual([]);
  await show({ ...alice, sessionToken: 'token-org_a-alice-2' });
  expect(commands()).toMatchObject([{ path: '/v1/parts/part_of_alice/rebuild', token: 'token-org_a-alice-2' }]);
  expect(loadOutbox()).toEqual([]);
});

it('takes the role from the server session and offers the choice only in local mode', async () => {
  await show(as('bob', 'reader'));
  const select = () => host.querySelector<HTMLSelectElement>('select[aria-label="Роль"]')!;
  expect([select().value, select().disabled]).toEqual(['reader', true]);
  await show(null);
  expect([select().value, select().disabled]).toEqual(['admin', false]);
});

it('sends no command while the reader role is chosen and continues with an editing role', async () => {
  await show(null);
  const choose = (role: string) =>
    act(async () => {
      const select = host.querySelector<HTMLSelectElement>('select[aria-label="Роль"]')!;
      select.value = role;
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });
  await choose('reader');
  calls = [];
  queue(null, 'part_local');
  await act(async () => void window.dispatchEvent(new Event('online')));
  for (const b of host.querySelectorAll<HTMLButtonElement>('.os-topbar button')) await act(async () => b.click());
  await settle();
  // Section reads a cut of the assembly; it is the only POST that changes nothing and none is loaded here
  expect(commands()).toEqual([]);
  expect(loadOutbox()).toMatchObject([{ status: 'pending', attempts: 0 }]);
  await choose('admin');
  await settle();
  expect(commands()).toMatchObject([{ path: '/v1/parts/part_local/rebuild' }]);
  expect(loadOutbox()).toEqual([]);
});
