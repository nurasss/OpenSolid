import type { ArtifactData, FaceSummary } from './types';

/**
 * Which face a contour or a DXF is about. The screen may point at a face to help (`hintFace`), but only a face that
 * a person has picked with the mouse or the keyboard, or a confirmed contour that is still current, may be sent.
 */
export interface FacePick {
  shown: string;
  canonical: string;
}

/** The exact geometry on the screen. A pick is bound to it: the same name on another part or revision is another face. */
export function shownGeometry(part: ArtifactData): string {
  return JSON.stringify([
    part.projectId, part.artifactId, part.rev ?? part.currentRev, part.snapshotVersion ?? null, part.geometryHash ?? null,
  ]);
}

const faces = (part: ArtifactData | null): FaceSummary[] => part?.metrics?.faces ?? [];
const named = (part: ArtifactData, canonical: string | null | undefined) =>
  faces(part).find((f) => f.topoRef.canonical === canonical) ?? null;

export function pickFace(part: ArtifactData | null, canonical: string): FacePick | null {
  return part && named(part, canonical) ? { shown: shownGeometry(part), canonical } : null;
}

export function pickedFace(part: ArtifactData | null, pick: FacePick | null): FaceSummary | null {
  return part && pick && pick.shown === shownGeometry(part) ? named(part, pick.canonical) : null;
}

/** A face to draw attention to: the highest one that looks up. Never by name, and never sent anywhere. */
export function hintFace(part: ArtifactData | null): FaceSummary | null {
  const up = faces(part).filter((f) => f.isPlanar && f.normal[2] > 0.99);
  return up.reduce<FaceSummary | null>((best, f) => (!best || f.centroid[2] > best.centroid[2] ? f : best), null);
}

export function contourIsCurrent(part: ArtifactData | null): boolean {
  return Boolean(
    part && !part.isStale && !part.releaseBlocked && part.confirmedContourHash && part.confirmedContourHash === part.geometryHash,
  );
}

export function confirmedFace(part: ArtifactData | null): FaceSummary | null {
  return part && contourIsCurrent(part) ? named(part, part.confirmedContourFaceRef) : null;
}

/** The face of a DXF, or null: then the person has to choose first and nothing is requested. */
export function faceForDxf(part: ArtifactData | null, pick: FacePick | null): FaceSummary | null {
  return pickedFace(part, pick) ?? confirmedFace(part);
}

export type LengthUnit = 'mm' | 'cm' | 'm';
const PER_MM: Record<LengthUnit, number> = { mm: 1, cm: 0.1, m: 0.001 };

export interface FacePlace {
  /** Side the face looks to, as an axis with a sign; null for inclined and curved faces. */
  side: '+x' | '-x' | '+y' | '-y' | '+z' | '-z' | null;
  /** Coordinate along that axis, or all three. */
  at: number[];
  unit: LengthUnit;
}

export function facePlace(face: FaceSummary, unit: LengthUnit): FacePlace {
  const axis = face.isPlanar ? face.normal.findIndex((v) => Math.abs(v) > 0.9999) : -1;
  // -0 and rounding noise of the unit conversion are not shown
  const shown = face.centroid.map((v) => Number((v * PER_MM[unit]).toFixed(6)) + 0);
  if (axis < 0) return { side: null, at: shown, unit };
  const sign = face.normal[axis] > 0 ? '+' : '-';
  return { side: `${sign}${'xyz'[axis]}` as FacePlace['side'], at: [shown[axis]], unit };
}

/** All faces, the likely ones first: those that look up from the highest down, then the other planar ones, then curved. */
export function facesToChoose(part: ArtifactData | null): FaceSummary[] {
  const group = (f: FaceSummary) => (!f.isPlanar ? 2 : f.normal[2] > 0.99 ? 0 : 1);
  return [...faces(part)].sort(
    (a, b) =>
      group(a) - group(b) ||
      (group(a) === 0 ? b.centroid[2] - a.centroid[2] : 0) ||
      a.topoRef.canonical.localeCompare(b.topoRef.canonical),
  );
}
