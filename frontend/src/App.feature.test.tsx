import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from './App';
import { mapStorage } from './lib/testStorage';

vi.mock('./components/Viewport3D', () => ({ Viewport3D: () => <output /> }));

const op = (featureId: string, distance: number) => ({
  featureId, kind: 'extrude', parentIds: [], parameters: { distance }, unit: 'mm', sketchId: null, resultBodyId: null, state: 'VALID',
});
const part = (artifactId: string, features: unknown[]) => ({
  artifactId, projectId: 'proj', kind: 'part', title: artifactId, currentRev: 1, rev: 1, snapshotVersion: 1, status: 'draft',
  geometryHash: artifactId, isStale: false, snapshot: { features }, metrics: { volumeMm3: 1, faces: [] },
});

let root: Root;
let host: HTMLElement;

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('localStorage', mapStorage(() => new Map()));
  const parts: Record<string, unknown> = {
    p1: part('p1', [op('base', 30), op('boss', 7)]),
    p2: part('p2', [op('base', 55)]),
  };
  vi.stubGlobal('fetch', async (path: string) => {
    let answer: unknown = [];
    if (path === '/v1/projects') answer = [{ projectId: 'proj', name: 'P' }];
    else if (path.endsWith('/artifacts')) answer = Object.values(parts);
    else if (path.startsWith('/v1/artifacts/') && !path.endsWith('/revisions')) answer = parts[path.split('/')[3]];
    return new Response(JSON.stringify(answer));
  });
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  await act(async () => root.render(<App />));
  await settle();
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

const settle = () => act(async () => new Promise((r) => setTimeout(r, 40)));
const field = () => host.querySelector<HTMLInputElement>('#feat-height-inp')!;
const click = async (text: string) => {
  const el = [...host.querySelectorAll<HTMLElement>('button, [role="treeitem"], .os-tree-item')].find((n) => n.textContent?.includes(text))!;
  await act(async () => el.click());
  await settle();
};
const type = (value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(field(), value);
  field().dispatchEvent(new Event('input', { bubbles: true }));
});

it('shows the size of the selected operation and drops unfinished input', async () => {
  expect(field().value).toBe('30');
  await type('999');
  await click('boss');
  expect(field().value).toBe('7');
  await click('base');
  expect(field().value).toBe('30');
  await type('999');
  await click('p2');
  expect(field().value).toBe('55');
});

it('keeps the save status in the chosen language', async () => {
  await click('Сохранить');
  const status = () => [...host.querySelectorAll('strong')].find((n) => /^(Запись|Save):/.test(n.textContent!))!.parentElement!.textContent!;
  const language = host.querySelector<HTMLSelectElement>('[data-testid="language"]')!;
  await act(async () => {
    language.value = 'en';
    language.dispatchEvent(new Event('change', { bubbles: true }));
  });
  expect(status()).toContain('Save:');
  expect(status()).not.toContain('Сохранено');
});
