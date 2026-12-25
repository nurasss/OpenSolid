import { describe, expect, it } from 'vitest';
import { DICTS, faceText } from '../i18n';
import { confirmedFace, faceForDxf, facePlace, facesToChoose, hintFace, pickedFace, pickFace } from './faceSelection';
import type { ArtifactData, FaceSummary } from './types';

const face = (name: string, z: number, normal: [number, number, number] = [0, 0, 1], isPlanar = true): FaceSummary => {
  const [featureId, localKey] = name.split(':');
  return {
    topoRef: { featureId, localKey, entityType: 'face', canonical: `${featureId}:face:${localKey}` },
    isPlanar, loopCount: 1, normal, centroid: [20, 25, z], areaMm2: 600,
  };
};
const POCKET = 'a_pocket:face:top';
const TOP = 'z_base:face:top';
const part = (over: Partial<ArtifactData> = {}): ArtifactData =>
  ({
    artifactId: 'p1', projectId: 'proj', currentRev: 1, rev: 1, snapshotVersion: 1, geometryHash: 'h1', isStale: false,
    // The pocket sorts before the plate, as in the acceptance case
    metrics: { faces: [face('a_pocket:top', 4), face('a_pocket:left', 7, [-1, 0, 0]), face('z_base:bottom', 0, [0, 0, -1]), face('z_base:top', 10), face('h:curved', 5, [0, 0, 1], false)] },
    ...over,
  }) as ArtifactData;
const name = (f: FaceSummary | null) => f?.topoRef.canonical ?? null;

describe('selection of a face', () => {
  it('points at the highest face, not at the first name, and never sends it', () => {
    expect(name(hintFace(part()))).toBe(TOP);
    expect(faceForDxf(part(), null)).toBeNull();
    expect(faceForDxf(null, null)).toBeNull();
  });

  it('keeps a pick only for the geometry it was made on', () => {
    const pick = pickFace(part(), POCKET);
    expect(name(pickedFace(part(), pick))).toBe(POCKET);
    for (const other of [
      { artifactId: 'p2' }, { projectId: 'other' }, { rev: 2, currentRev: 2 }, { snapshotVersion: 2 }, { geometryHash: 'h2' },
    ]) {
      expect(pickedFace(part(other), pick)).toBeNull();
      expect(faceForDxf(part(other), pick)).toBeNull();
    }
    expect(pickFace(part(), 'z_base:face:nope')).toBeNull();
    expect(pickFace(null, TOP)).toBeNull();
  });

  it('takes a confirmed contour only while it is current', () => {
    const confirmed = { confirmedContourHash: 'h1', confirmedContourFaceRef: TOP };
    expect(name(faceForDxf(part(confirmed), null))).toBe(TOP);
    expect(name(faceForDxf(part(confirmed), pickFace(part(), POCKET)))).toBe(POCKET);
    for (const old of [{ isStale: true }, { geometryHash: 'h2' }, { releaseBlocked: true }, { confirmedContourFaceRef: 'gone:face:top' }, { confirmedContourHash: null }]) {
      expect(confirmedFace(part({ ...confirmed, ...old }))).toBeNull();
      expect(faceForDxf(part({ ...confirmed, ...old }), null)).toBeNull();
    }
  });

  it('lists every face and tells faces with the same key apart', () => {
    const list = facesToChoose(part());
    expect(list.map(name)).toEqual([TOP, POCKET, 'a_pocket:face:left', 'z_base:face:bottom', 'h:face:curved']);
    const many = part({ metrics: { faces: Array.from({ length: 30 }, (_, i) => face(`f${i}:top`, i)) } as ArtifactData['metrics'] });
    expect(facesToChoose(many)).toHaveLength(30);
    expect(faceText(list[0], 'mm', 'ru', DICTS.ru)).toBe('z = 10 mm ↑ вверх');
    expect(faceText(list[1], 'cm', 'ru', DICTS.ru)).toBe('z = 0,4 cm ↑ вверх');
    expect(faceText(list[3], 'mm', 'en', DICTS.en)).toBe('z = 0 mm ↓ down');
    expect(faceText(list[2], 'm', 'en', DICTS.en)).toBe('x = 0.02 m → -x');
    expect(facePlace(face('t:face', 3, [0.6, 0, 0.8]), 'mm')).toEqual({ side: null, at: [20, 25, 3], unit: 'mm' });
    expect(faceText(list[4], 'mm', 'kk', DICTS.kk)).toContain('қисық бет');
  });
});
