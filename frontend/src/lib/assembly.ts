/** Assembly editing: what is drawn, which faces a mate may use and what is sent. No face is ever chosen here. */
import type { ArtifactData, FaceSummary, MeshPayload, OccurrenceItem } from './types';

export const MATE_KINDS = ['coincident_plane', 'offset_plane', 'parallel_plane', 'coaxial', 'distance', 'limit_translation'] as const;
export type MateKind = (typeof MATE_KINDS)[number];
export type Side = 'A' | 'B';
export const AXES = ['axis_x', 'axis_z'] as const;

export type MateRef = Record<string, unknown>;
export interface MateItem {
  mateId: string;
  kind: MateKind;
  occA: string;
  refA: MateRef | null;
  occB: string;
  refB: MateRef | null;
  parameters?: Record<string, number>;
}

export interface MateIssue {
  mateId: string;
  side: Side;
  occurrenceId: string;
  partId: string;
  partRev: number;
  faceRef: string;
  reason: string;
  detail: string;
  candidates: FaceSummary[];
}

export interface SolveAnswer {
  solve: {
    status: 'SOLVED' | 'CONFLICT';
    transforms: Record<string, OccurrenceItem['transform']>;
    conflictingMateIds: string[];
    dofPerOccurrence: Record<string, number>;
    message: string;
  };
  clashes: {
    hasClash: boolean;
    clashes: { occA: string; occB: string; kind: string; intersectionVolumeMm3: number; penetrationDepthMm: number }[];
  };
}

export interface Assembly {
  occurrences: OccurrenceItem[];
  mates: MateItem[];
}

export function assemblyOf(snapshot: ArtifactData['snapshot'] | undefined): Assembly {
  return {
    occurrences: snapshot?.occurrences ?? [],
    mates: (snapshot?.mates ?? []) as unknown as MateItem[],
  };
}

export const partKey = (o: Pick<OccurrenceItem, 'partId' | 'partRev'>) => `${o.partId}@${o.partRev}`;

/** Parameters each kind reads (backend/app/cad/assembly_solver.py) */
export function parameterNames(kind: MateKind): string[] {
  if (kind === 'offset_plane') return ['offsetMm'];
  if (kind === 'distance') return ['distanceMm'];
  if (kind === 'limit_translation') return ['minMm', 'maxMm'];
  return [];
}

export function fits(kind: MateKind, face: FaceSummary): boolean {
  return kind === 'coaxial' ? !face.isPlanar : face.isPlanar;
}

/** The complete reference of a face, with the evidence the server issued for this part revision */
export function refOfFace(face: FaceSummary): MateRef {
  return { ...face.topoRef };
}

export function refName(ref: MateRef | null | undefined): string {
  if (!ref) return '';
  if (typeof ref.canonical === 'string') return ref.canonical;
  if ('point' in ref) return `point ${JSON.stringify(ref.point)} → ${JSON.stringify(ref.normal ?? ref.axis)}`;
  return `${String(ref.featureId)}:${String(ref.entityType ?? 'face')}:${String(ref.localKey)}`;
}

export function nextMateId(mates: MateItem[]): string {
  const used = new Set(mates.map((m) => m.mateId));
  let n = mates.length + 1;
  while (used.has(`mate_${n}`)) n += 1;
  return `mate_${n}`;
}

/** Rotation rows of a pose: Rz·Ry·Rx, as RigidTransform.to_matrix does on the server */
export function rotation(t: OccurrenceItem['transform']): [number, number, number][] {
  const [cx, cy, cz] = [t.rx, t.ry, t.rz].map(Math.cos);
  const [sx, sy, sz] = [t.rx, t.ry, t.rz].map(Math.sin);
  return [
    [cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx],
    [sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx],
    [-sy, cy * sx, cy * cx],
  ];
}

function moved(values: number[], r: number[][], shift: number[]): number[] {
  const out = new Array<number>(values.length);
  for (let i = 0; i < values.length; i += 3) {
    for (let k = 0; k < 3; k++) {
      out[i + k] = r[k][0] * values[i] + r[k][1] * values[i + 1] + r[k][2] * values[i + 2] + shift[k];
    }
  }
  return out;
}

export const sceneName = (occurrenceId: string, canonical: string) => `${occurrenceId}|${canonical}`;

export function fromSceneName(name: string): { occurrenceId: string; canonical: string } {
  const cut = name.indexOf('|');
  return { occurrenceId: name.slice(0, cut), canonical: name.slice(cut + 1) };
}

/** One mesh of all shown occurrences in their positions; a face keeps the name of its occurrence */
export function sceneMesh(occurrences: OccurrenceItem[], meshes: Record<string, MeshPayload | undefined>): MeshPayload {
  const out: MeshPayload = { vertices: [], normals: [], indices: [], faceGroups: [], edgeLines: [] };
  for (const o of occurrences) {
    const mesh = meshes[partKey(o)];
    if (!mesh) continue;
    const r = rotation(o.transform);
    const shift = [o.transform.tx, o.transform.ty, o.transform.tz];
    const firstVertex = out.vertices.length / 3;
    const firstIndex = out.indices.length;
    for (const v of moved(mesh.vertices, r, shift)) out.vertices.push(v);
    for (const v of moved(mesh.normals, r, [0, 0, 0])) out.normals.push(v);
    for (const v of moved(mesh.edgeLines, r, shift)) out.edgeLines.push(v);
    for (const i of mesh.indices) out.indices.push(i + firstVertex);
    for (const g of mesh.faceGroups) {
      out.faceGroups.push({ ...g, topoRef: sceneName(o.occurrenceId, g.topoRef), startIndex: g.startIndex + firstIndex });
    }
  }
  return out;
}

/** An answer of the server about a face still applies while the face and the part revision are the same */
export function stillApplies(issue: MateIssue, now: Assembly, judged: Assembly): boolean {
  const of = (a: Assembly) => {
    const mate = a.mates.find((m) => m.mateId === issue.mateId);
    const occ = a.occurrences.find((o) => o.occurrenceId === issue.occurrenceId);
    return mate && occ ? JSON.stringify([mate.kind, issue.side === 'A' ? [mate.occA, mate.refA] : [mate.occB, mate.refB], partKey(occ)]) : null;
  };
  const current = of(now);
  return current !== null && current === of(judged);
}
