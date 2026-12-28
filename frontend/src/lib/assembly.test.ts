import { describe, expect, it } from 'vitest';
import { fits, fromSceneName, nextMateId, refOfFace, rotation, sceneMesh, stillApplies, type MateItem } from './assembly';
import type { FaceSummary, MeshPayload, OccurrenceItem } from './types';

const occ = (id: string, t: Partial<OccurrenceItem['transform']> = {}): OccurrenceItem => ({
  occurrenceId: id, partId: 'p', partRev: 1, article: 'A', materialCode: 'S', visible: true, grounded: false, name: id,
  transform: { tx: 0, ty: 0, tz: 0, rx: 0, ry: 0, rz: 0, ...t },
});
const mesh: MeshPayload = {
  vertices: [1, 0, 0, 0, 1, 0, 0, 0, 1], normals: [0, 0, 1, 0, 0, 1, 0, 0, 1], indices: [0, 1, 2], edgeLines: [1, 0, 0, 0, 1, 0],
  faceGroups: [{ topoRef: 'f:face:top', localKey: 'top', isPlanar: true, loopCount: 1, areaMm2: 1, normal: [0, 0, 1], centroid: [0, 0, 0], startIndex: 0, count: 3 }],
};

describe('poses', () => {
  it('turns like the server: Rz·Ry·Rx', () => {
    // RigidTransform(rx=0.3, ry=-0.4, rz=1.1).to_matrix() of the backend
    const expected = [
      [0.41779, -0.903603, 0.09462],
      [0.820856, 0.330776, -0.465599],
      [0.389418, 0.272192, 0.879923],
    ];
    rotation({ tx: 0, ty: 0, tz: 0, rx: 0.3, ry: -0.4, rz: 1.1 }).forEach((row, i) =>
      row.forEach((v, k) => expect(v).toBeCloseTo(expected[i][k], 5)));
  });

  it('puts every occurrence in its place and keeps whose face is whose', () => {
    const scene = sceneMesh([occ('a'), occ('b', { tx: 10, rz: Math.PI / 2 })], { 'p@1': mesh });
    expect(scene.vertices.slice(9, 12).map((v) => Number(v.toFixed(6)))).toEqual([10, 1, 0]);
    expect(scene.indices).toEqual([0, 1, 2, 3, 4, 5]);
    expect(scene.faceGroups.map((g) => [g.topoRef, g.startIndex])).toEqual([['a|f:face:top', 0], ['b|f:face:top', 3]]);
    expect(fromSceneName('b|f:face:top')).toEqual({ occurrenceId: 'b', canonical: 'f:face:top' });
  });
});

describe('mates', () => {
  const face = { topoRef: { featureId: 'f', localKey: 'top', entityType: 'face', canonical: 'f:face:top', evidence: { v: 2 } }, isPlanar: true } as unknown as FaceSummary;

  it('offers planes to plane mates and curved faces to coaxial ones', () => {
    expect([fits('coincident_plane', face), fits('coaxial', face)]).toEqual([true, false]);
  });

  it('sends the whole reference with its evidence', () => {
    expect(refOfFace(face)).toMatchObject({ canonical: 'f:face:top', evidence: { v: 2 } });
  });

  it('never repeats a mate id', () => {
    expect(nextMateId([{ mateId: 'mate_2' } as MateItem])).toBe('mate_3');
  });

  it('forgets a refusal once the face or the part revision is another one', () => {
    const mate: MateItem = { mateId: 'm', kind: 'coincident_plane', occA: 'a', refA: { localKey: 'top' }, occB: 'b', refB: {} };
    const judged = { occurrences: [occ('a'), occ('b')], mates: [mate] };
    const issue = { mateId: 'm', side: 'A', occurrenceId: 'a' } as never;
    expect(stillApplies(issue, judged, judged)).toBe(true);
    expect(stillApplies(issue, { ...judged, mates: [{ ...mate, refA: { localKey: 'top_1' } }] }, judged)).toBe(false);
    expect(stillApplies(issue, { ...judged, occurrences: [{ ...occ('a'), partRev: 2 }, occ('b')] }, judged)).toBe(false);
  });
});
