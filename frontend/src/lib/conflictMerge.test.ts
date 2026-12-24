import { describe, expect, it } from 'vitest';
import { diffSnapshots, mergeSnapshots, type Side, type Snapshot } from './conflictMerge';
import type { FeatureItem } from './types';

const feat = (featureId: string, parameters: Record<string, unknown>, parentIds: string[] = []): FeatureItem => ({
  featureId, kind: 'extrude', parentIds, sketchId: null, parameters, unit: 'mm', resultBodyId: null, state: 'VALID',
});
const plate = (h: number, extra: FeatureItem[] = []): Snapshot => ({ features: [feat('f_base', { distance: h, w: 100 }), ...extra], sketches: {} });
const all = (l: Snapshot, s: Snapshot, side: Side) =>
  Object.fromEntries(diffSnapshots({}, l, s).map((r) => [r.id, side]));

describe('conflict comparison', () => {
  it('shows 14 mm against 13 mm as the only difference', () => {
    expect(diffSnapshots(plate(10), plate(14), plate(13))).toEqual([
      { id: 'param:f_base:distance', owner: 'f_base', field: 'distance', unit: 'mm', base: 10, local: 14, server: 13 },
    ]);
  });

  it('ignores key order and derived state', () => {
    const a: Snapshot = { features: [{ ...feat('f', { profile: { x: 1, y: 2 } }), state: 'STALE' }] };
    const b: Snapshot = { features: [feat('f', { profile: { y: 2, x: 1 } })] };
    expect(diffSnapshots({}, a, b)).toEqual([]);
  });

  it('refuses to merge until every difference is decided', () => {
    expect(() => mergeSnapshots(plate(14), plate(13), {})).toThrow('param:f_base:distance');
  });

  it('keeps the chosen local edit together with an unrelated server edit', () => {
    const local = plate(14, [feat('f_mine', { distance: 1 }, ['f_base'])]);
    const server = plate(13, [feat('f_theirs', { distance: 2 }, ['f_base'])]);
    const merged = mergeSnapshots(local, server, {
      'param:f_base:distance': 'local', 'feature:f_mine': 'local', 'feature:f_theirs': 'server',
    });
    expect(merged.features?.map((f) => f.featureId).sort()).toEqual(['f_base', 'f_mine', 'f_theirs']);
    expect(merged.features?.[0].parameters.distance).toBe(14);
  });

  it('gives exactly one version when that side is chosen everywhere', () => {
    const local: Snapshot = {
      features: [feat('a', { d: 1, only: 1 }), feat('c', { d: 3 }), feat('b', { d: 2 }), feat('mine', { d: 9 })],
      sketches: { s1: { id: 's1', v: 1 }, mine: { id: 'mine' } },
      note: 'local',
    };
    const server: Snapshot = {
      features: [feat('a', { d: 5 }), feat('b', { d: 2 }), feat('theirs', { d: 8 }), feat('c', { d: 3 }, ['b'])],
      sketches: { s1: { id: 's1', v: 2 }, theirs: { id: 'theirs' } },
      occurrences: [1],
    };
    expect(mergeSnapshots(local, server, all(local, server, 'local'))).toEqual(local);
    expect(mergeSnapshots(local, server, all(local, server, 'server'))).toEqual(server);
  });

  it('offers a feature with another unit only as a whole, never a number without its unit', () => {
    const local: Snapshot = { features: [{ ...feat('f', { distance: 1.4 }), unit: 'cm' }] };
    const server: Snapshot = { features: [feat('f', { distance: 13 })] };
    expect(diffSnapshots({}, local, server).map((r) => r.id)).toEqual(['feature:f']);
    expect(mergeSnapshots(local, server, { 'feature:f': 'local' })).toEqual(local);
    expect(mergeSnapshots(local, server, { 'feature:f': 'server' })).toEqual(server);
  });

  it('asks about suppression because it changes the body', () => {
    const local: Snapshot = { features: [{ ...feat('f', { distance: 1 }), state: 'SUPPRESSED' }] };
    const server: Snapshot = { features: [feat('f', { distance: 1 })] };
    expect(diffSnapshots({}, local, server).map((r) => r.id)).toEqual(['field:f:suppressed']);
    expect(mergeSnapshots(local, server, { 'field:f:suppressed': 'local' })).toEqual(local);
    expect(mergeSnapshots(server, local, { 'field:f:suppressed': 'local' })).toEqual(server);
  });

  it('does not change its inputs', () => {
    const [l, s] = [plate(14), plate(13)];
    mergeSnapshots(l, s, { 'param:f_base:distance': 'local' });
    expect([l, s]).toEqual([plate(14), plate(13)]);
  });
});
