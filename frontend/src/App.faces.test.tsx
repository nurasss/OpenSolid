import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from './App';
import { mapStorage } from './lib/testStorage';

vi.mock('./components/Viewport3D', () => ({
  Viewport3D: (p: { selectedFaceRef: string | null; hintFaceRef: string | null }) => (
    <output data-testid="view">{`${p.selectedFaceRef}|${p.hintFaceRef}`}</output>
  ),
}));

const POCKET = 'a_pocket:face:top';
const TOP = 'z_base:face:top';
const face = (featureId: string, z: number) => ({
  topoRef: { featureId, localKey: 'top', entityType: 'face', canonical: `${featureId}:face:top` },
  isPlanar: true, loopCount: 1, normal: [0, 0, 1], centroid: [20, 25, z], areaMm2: 600,
});
type Part = Record<string, unknown> & { artifactId: string };
const part = (artifactId: string): Part => ({
  artifactId, projectId: 'proj', kind: 'part', title: artifactId, currentRev: 1, rev: 1, snapshotVersion: 1, status: 'draft',
  geometryHash: `h-${artifactId}`, isStale: false,
  snapshot: { features: [{ featureId: 'z_base', kind: 'extrude', parentIds: [], parameters: { distance: 10 }, state: 'VALID' }] },
  metrics: { volumeMm3: 1, faces: [face('a_pocket', 4), face('z_base', 10)] },
});

let sent: { method: string; path: string; body: Record<string, unknown> | null }[];
let parts: Record<string, Part>;
let gate: Promise<void> | null;
let onExport: () => void;
let saved: string[];
let root: Root;
let host: HTMLElement;

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('localStorage', mapStorage(() => new Map()));
  URL.createObjectURL = () => 'blob:x';
  URL.revokeObjectURL = () => undefined;
  saved = [];
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    saved.push(this.download);
  });
  sent = [];
  gate = null;
  onExport = () => undefined;
  parts = { p1: part('p1'), p2: part('p2') };
  vi.stubGlobal('fetch', async (path: string, init: RequestInit = {}) => {
    const method = init.method ?? 'GET';
    const body = typeof init.body === 'string' ? JSON.parse(init.body) : null;
    if (method !== 'GET' || path.includes('face-loops')) sent.push({ method, path, body });
    const id = path.split('/')[3];
    if (path.includes('/export/dxf')) {
      onExport();
      return new Response('dxf', { headers: { 'Content-Disposition': `attachment; filename="${id}.dxf"`, 'X-Face-Ref': decodeURIComponent(path.split('face_ref=')[1] ?? '') } });
    }
    let answer: unknown = [];
    if (path === '/v1/projects') answer = [{ projectId: 'proj', name: 'P' }];
    else if (path.endsWith('/artifacts')) answer = Object.values(parts);
    else if (path.endsWith('/confirm-contour')) {
      const ref = (body.faceRef as { canonical: string }).canonical;
      Object.assign(parts[id], { confirmedContourHash: parts[id].geometryHash, confirmedContourFaceRef: ref });
      answer = { confirmedFaceRef: ref, loops: { loopCount: 1, thicknessMm: 10 } };
    } else if (path.startsWith('/v1/artifacts/') && !path.endsWith('/revisions')) {
      if (id === 'p2' && gate) await gate;
      answer = parts[id];
    }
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
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const settle = () => act(async () => new Promise((r) => setTimeout(r, 40)));
const view = () => host.querySelector('[data-testid="view"]')!.textContent;
const alertText = () => host.querySelector('[role="alert"]')?.textContent ?? '';
const run = async (command: string) => {
  const input = host.querySelector<HTMLInputElement>('[data-testid="cmd-input"]')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, command);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await act(async () => input.form!.requestSubmit());
  await settle();
};
const pick = (ref: string) => act(async () => host.querySelector<HTMLElement>(`[data-face="${ref}"]`)!.click());
const open = async (id: string, wait = true) => {
  const item = [...host.querySelectorAll<HTMLElement>('[data-testid="project-parts"] li')].find((li) => li.textContent!.includes(id))!;
  await act(async () => item.click());
  if (wait) await settle();
};

it('sends nothing for a face that is only highlighted', async () => {
  expect(view()).toBe(`null|${TOP}`);
  expect(host.querySelector('[data-face][aria-selected="true"]')).toBeNull();
  for (const command of ['dxf', 'confirm']) {
    await run(command);
    expect(alertText()).toContain('Грань не выбрана');
  }
  const x32 = [...host.querySelectorAll<HTMLElement>('[role="tab"]')].find((t) => t.id === 'tab-routes')!;
  await act(async () => x32.click());
  await act(async () => [...host.querySelectorAll('button')].find((b) => b.textContent!.includes('X32'))!.click());
  await settle();
  expect(alertText()).toContain('не подтверждён');
  expect(sent).toEqual([]);
  expect(saved).toEqual([]);
});

it('sends the picked face, by mouse and by keyboard', async () => {
  await pick(TOP);
  expect(view()).toBe(`${TOP}|null`);
  await run('dxf');
  const item = host.querySelector<HTMLElement>(`[data-face="${POCKET}"]`)!;
  await act(async () => void item.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
  await run('confirm');
  expect(sent.map((c) => c.path)).toEqual([`/v1/parts/p1/export/dxf?face_ref=${encodeURIComponent(TOP)}`, '/v1/parts/p1/confirm-contour']);
  expect(sent[1].body).toMatchObject({ faceRef: { canonical: POCKET } });
  expect(saved).toEqual(['p1.dxf']);
});

it('clears the pick on Escape, so no DXF of it is made', async () => {
  await pick(TOP);
  await act(async () => void document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  expect(view()).toBe(`null|${TOP}`);
  await run('dxf');
  expect(sent).toEqual([]);
  expect(saved).toEqual([]);
});

it('forgets the pick on another part with the same names, and after coming back', async () => {
  await pick(TOP);
  await open('p2');
  expect(view()).toBe(`null|${TOP}`);
  await run('dxf');
  await open('p1');
  await run('confirm');
  expect(sent).toEqual([]);
});

it('forgets the pick when the geometry changes and uses a current confirmation only', async () => {
  await pick(TOP);
  await run('confirm');
  sent = [];
  await open('p2');
  await open('p1');
  await run('dxf'); // no pick, but the contour is confirmed
  expect(sent.map((c) => c.path)).toEqual([`/v1/parts/p1/export/dxf?face_ref=${encodeURIComponent(TOP)}`]);
  sent = [];
  await pick(POCKET);
  Object.assign(parts.p1, { snapshotVersion: 2, geometryHash: 'new', isStale: true });
  await open('p1');
  expect(view()).toBe(`null|${TOP}`);
  await run('dxf');
  await run('confirm');
  expect(sent).toEqual([]);
});

it('does not act on the previous part while the next one is loading', async () => {
  await pick(POCKET);
  let release = () => undefined as void;
  gate = new Promise((r) => (release = r));
  await open('p2', false);
  await settle();
  await pick(POCKET); // still the picture of p1
  await run('dxf');
  await run('confirm');
  expect(sent).toEqual([]);
  release();
  await settle();
  expect(view()).toBe(`null|${TOP}`);
});

it('drops a file if the part was edited while it was made', async () => {
  await pick(TOP);
  onExport = () => Object.assign(parts.p1, { snapshotVersion: 2, geometryHash: 'other' });
  await run('dxf');
  expect(saved).toEqual([]);
  expect(alertText()).toContain('изменилась');
  expect(view()).toBe(`null|${TOP}`);
});
