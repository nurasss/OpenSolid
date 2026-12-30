import { mapStorage } from './lib/testStorage';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from './App';

vi.mock('./components/Viewport3D', () => ({
  Viewport3D: (p: { onSelectFace: (name: string) => void }) => (
    <button data-testid="scene-pick" data-name="" onClick={(e) => p.onSelectFace(e.currentTarget.dataset.name ?? '')} />
  ),
}));

const face = (featureId: string, localKey: string, isPlanar = true) => ({
  topoRef: { featureId, localKey, entityType: 'face', canonical: `${featureId}:face:${localKey}`, evidence: { v: 2, of: localKey } },
  isPlanar, loopCount: 1, normal: [0, 0, 1], centroid: [1, 2, 3], areaMm2: 10,
});
const part = {
  artifactId: 'p1', projectId: 'proj', kind: 'part', title: 'Pin', article: 'A1', materialCode: 'S', currentRev: 1, rev: 1,
  snapshotVersion: 1, status: 'draft', snapshot: { features: [{ featureId: 'f', kind: 'extrude', parentIds: [], parameters: {}, state: 'VALID' }] },
  metrics: { volumeMm3: 1, faces: [face('f', 'top'), face('f', 'bottom'), face('f', 'curved', false)] },
  rebuild: { ok: true, diagnostics: [] },
};
const occ = (id: string) => ({
  occurrenceId: id, partId: 'p1', partRev: 1, article: 'A1', materialCode: 'S', visible: true, grounded: id === 'o1', name: id,
  transform: { tx: 0, ty: 0, tz: 0, rx: 0, ry: 0, rz: 0 },
});
const bare = { featureId: 'f', localKey: 'top', entityType: 'face', canonical: 'f:face:top' };
const issue = {
  mateId: 'old', side: 'B', occurrenceId: 'o2', partId: 'p1', partRev: 1, faceRef: 'f:face:top', reason: 'NO_EVIDENCE',
  detail: 'no record', candidates: [face('f', 'bottom')],
};
const assembly = () => ({
  artifactId: 'asm', projectId: 'proj', kind: 'assembly', title: 'Asm', currentRev: 3, snapshotVersion: 7, status: 'draft',
  snapshot: {
    occurrences: [occ('o1'), occ('o2')],
    mates: [{ mateId: 'old', kind: 'coincident_plane', occA: 'o1', refA: { ...bare, evidence: { v: 2 } }, occB: 'o2', refB: bare }],
  },
  mateIssues: [issue],
  metrics: {},
});

let sent: { method: string; path: string; headers: Record<string, string>; body: Record<string, any> }[];
let refuseSave: number | null;
let root: Root;
let host: HTMLElement;
let stored: Map<string, string>;

const settle = async () => {
  for (let i = 0; i < 8; i++) await act(async () => new Promise((r) => setTimeout(r, 0)));
};
const $ = <T extends Element = HTMLButtonElement>(sel: string) => host.querySelector<T>(sel)!;
const click = async (sel: string) => {
  await act(async () => $(sel).dispatchEvent(new MouseEvent('click', { bubbles: true })));
  await settle();
};
const choose = async (sel: string, value: string) => {
  const el = $<HTMLSelectElement>(sel);
  Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(el, value);
  await act(async () => el.dispatchEvent(new Event('change', { bubbles: true })));
  await settle();
};
const saves = () => sent.filter((s) => s.path === '/v1/artifacts/asm/revisions');

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  stored = new Map();
  vi.stubGlobal('localStorage', mapStorage(() => stored));
  sent = [];
  refuseSave = null;
  const asm = assembly();
  vi.stubGlobal('fetch', async (path: string, init: RequestInit = {}) => {
    const method = init.method ?? 'GET';
    const body = typeof init.body === 'string' ? JSON.parse(init.body) : null;
    if (method !== 'GET') sent.push({ method, path, body, headers: (init.headers ?? {}) as Record<string, string> });
    let answer: unknown = [];
    if (path === '/v1/projects') answer = [{ projectId: 'proj', name: 'P' }];
    else if (path === '/v1/projects/proj/artifacts') answer = [part, asm];
    else if (path.endsWith('/bom')) answer = { lines: [] };
    else if (path.endsWith('/solve')) {
      answer = {
        solve: {
          status: 'CONFLICT', conflictingMateIds: ['old'], dofPerOccurrence: { o1: 0 }, message: 'Mutually exclusive mates detected',
          transforms: { o1: occ('o1').transform, o2: occ('o2').transform },
        },
        clashes: { hasClash: false, clashes: [] },
      };
    } else if (path === '/v1/artifacts/asm/revisions' && method === 'POST') {
      if (refuseSave) return new Response(JSON.stringify({ code: 'CONFLICT', detail: 'moved', diagnostics: { conflictId: 'c1' } }), { status: refuseSave });
      answer = { rev: 4 };
    } else if (path.endsWith('/revisions')) answer = [{ rev: 1 }];
    else if (path.startsWith('/v1/artifacts/asm')) answer = asm;
    else if (path.startsWith('/v1/artifacts/p1')) answer = part;
    return new Response(JSON.stringify(answer));
  });
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  await act(async () => root.render(<App />));
  await settle();
  await click('[data-testid="mode-assembly"]');
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

it('repairs an unconfirmed side with a candidate and saves a new revision on the state it started from', async () => {
  expect($('[data-testid="mate-issue"]').textContent).toContain('нет записи');
  expect(($('[data-testid="asm-save"]') as HTMLButtonElement).disabled).toBe(true);
  await click('[data-testid="issue-candidate"]');
  expect(host.querySelector('[data-testid="mate-issue"]')).toBeNull();
  await click('[data-testid="asm-save"]');
  expect(saves()).toHaveLength(1);
  expect(saves()[0].headers).toMatchObject({ 'If-Match': '"3"', 'X-Snapshot-Version': '7' });
  expect(saves()[0].body.snapshot.mates[0].refB).toMatchObject({ localKey: 'bottom', evidence: { v: 2 } });
  expect(saves()[0].body.snapshot.occurrences).toHaveLength(2);
});

it('takes faces from the model or from the list, never typed, and refuses a face of the wrong sort', async () => {
  await click('[data-testid="mate-new"]');
  $('[data-testid="scene-pick"]').setAttribute('data-name', 'o1|f:face:curved');
  await click('[data-testid="scene-pick"]');
  expect($('[data-testid="asm-hint"]').textContent).toContain('не подходит');
  $('[data-testid="scene-pick"]').setAttribute('data-name', 'o1|f:face:top');
  await click('[data-testid="scene-pick"]');
  // The other side with the keyboard: two native lists
  await choose('[data-testid="side-B-occurrence"]', 'o2');
  await choose('[data-testid="side-B-face"]', 'f:face:bottom');
  await click('[data-testid="mate-apply"]');
  expect(host.querySelectorAll('[data-testid="mate-row"]')).toHaveLength(2);
  await click('[data-testid="asm-save"]');
  expect(saves()[0].body.snapshot.mates[1]).toMatchObject({
    mateId: 'mate_2', occA: 'o1', occB: 'o2',
    refA: { canonical: 'f:face:top', evidence: { v: 2, of: 'top' } }, refB: { canonical: 'f:face:bottom' },
  });
});

it('shows which mates conflict and offers no positions then', async () => {
  await click('[data-testid="asm-solve"]');
  expect($('[data-testid="conflict-ids"]').textContent).toBe('old');
  // The server words its message in English only; the screen says the same in the language of the reader
  expect($('[data-testid="solve-result"]').textContent).not.toContain('Mutually exclusive');
  expect(host.querySelector('[data-testid="apply-positions"]')).toBeNull();
  expect([...host.querySelectorAll('[data-testid="solve-dof"]')].map((e) => e.textContent)).toEqual(['0', '—']);
  expect(saves()).toHaveLength(0);
});

it('keeps an offline edit in the queue, shows it and sends it once the network is back', async () => {
  await click('[data-testid="offline-toggle"]');
  await click('[data-testid="mate-delete"]');
  await click('[data-testid="asm-save"]');
  expect(saves()).toHaveLength(0);
  expect($('[data-testid="outbox-count"]').textContent).toContain('1');
  expect(host.querySelectorAll('[data-testid="mate-row"]')).toHaveLength(0);
  expect(($('[data-testid="mate-new"]') as HTMLButtonElement).disabled).toBe(true);
  await click('[data-testid="offline-toggle"]');
  expect(saves()).toHaveLength(1);
  expect(saves()[0].body.snapshot.mates).toEqual([]);
});

it('keeps a refused edit for a comparison of versions', async () => {
  refuseSave = 412;
  await click('[data-testid="mate-delete"]');
  await click('[data-testid="asm-save"]');
  const queue = [...stored].filter(([k]) => k.startsWith('opensolid_outbox_v2:')).map(([, v]) => JSON.parse(v));
  expect(queue).toMatchObject([{ status: 'needs_resolution', conflictId: 'c1', operationKind: 'create_revision' }]);
  expect(queue[0].body.snapshot.mates).toEqual([]);
});

it('lets a reviewer calculate but not change', async () => {
  await choose('select[aria-label="Роль"]', 'reviewer');
  for (const id of ['mate-new', 'mate-edit', 'mate-delete', 'asm-add', 'asm-new']) {
    expect(($(`[data-testid="${id}"]`) as HTMLButtonElement).disabled).toBe(true);
  }
  expect(host.querySelector('[data-testid="issue-candidate"]')).toBeNull();
  expect(($('[data-testid="asm-solve"]') as HTMLButtonElement).disabled).toBe(false);
});
