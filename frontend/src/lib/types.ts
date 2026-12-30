import type { Snapshot } from './conflictMerge';

export interface TopoRef {
  featureId: string;
  localKey: string;
  entityType: 'face' | 'edge';
  canonical: string;
}

export interface FaceSummary {
  topoRef: TopoRef;
  isPlanar: boolean;
  loopCount: number;
  normal: [number, number, number];
  centroid: [number, number, number];
  areaMm2: number;
}

export interface FeatureItem {
  featureId: string;
  kind: 'extrude' | 'cut' | 'revolve' | 'fillet' | 'chamfer' | 'face_split';
  parentIds: string[];
  sketchId: string | null;
  parameters: Record<string, unknown>;
  unit: string;
  resultBodyId: string | null;
  state: 'VALID' | 'NEEDS_REBIND' | 'CONFLICT' | 'ERROR' | 'STALE' | 'SUPPRESSED';
  diagnostics?: RebuildDiagnostic | null;
}

export interface RebuildDiagnostic {
  featureId: string;
  code: string;
  status: string;
  candidateRefs?: TopoRef[];
  cause: string;
  dataSafety: string;
  nextAction: string;
}

export interface MeshPayload {
  vertices: number[];
  normals: number[];
  indices: number[];
  faceGroups: {
    topoRef: string;
    localKey: string;
    isPlanar: boolean;
    loopCount: number;
    areaMm2: number;
    normal: [number, number, number];
    centroid: [number, number, number];
    startIndex: number;
    count: number;
  }[];
  edgeLines: number[];
}

export interface PartMetrics {
  bodyId: string;
  volumeMm3: number;
  surfaceAreaMm2: number;
  solidCount: number;
  faceCount: number;
  isClosed: boolean;
  openEdgeCount: number;
  faces: FaceSummary[];
}

export interface ProjectItem {
  projectId: string;
  orgId: string;
  name: string;
  defaultUnit: string;
  schemaVersion: string;
  ownerId: string;
  description: string;
}

export interface FaceLoopsData {
  artifactId?: string;
  rev?: number;
  faceRef: TopoRef;
  isPlanar: boolean;
  loopCount: number;
  outerLoop: { x: number; y: number }[];
  innerLoops: { x: number; y: number }[][];
  thicknessMm: number;
  units: string;
  geometryHash?: string | null;
}

export interface SketchPoint {
  id: string;
  x: number;
  y: number;
  fixed: boolean;
}

export interface SketchLine {
  id: string;
  p1: string;
  p2: string;
}

export interface SketchCircle {
  id: string;
  center: string;
  radius: number;
}

export interface SketchConstraintItem {
  id: string;
  kind:
    | 'fixed'
    | 'coincident'
    | 'horizontal'
    | 'vertical'
    | 'perpendicular'
    | 'parallel'
    | 'distance'
    | 'length'
    | 'radius'
    | 'diameter'
    | 'equal_length'
    | 'angle';
  entityIds: string[];
  value?: number | null;
  unit: string;
}

export interface SketchProfile {
  kind: 'polygon' | 'circle' | 'rect';
  id?: string;
  vertices?: [number, number][];
  center?: [number, number];
  radius?: number;
  x?: number;
  y?: number;
  width?: number;
  height?: number;
}

export interface SketchDoc {
  id: string;
  points: Record<string, SketchPoint>;
  lines: Record<string, SketchLine>;
  circles: Record<string, SketchCircle>;
  constraints: SketchConstraintItem[];
}

export interface ArtifactData {
  artifactId: string;
  projectId: string;
  kind: string;
  title: string;
  article: string;
  materialCode: string;
  currentRev: number;
  rev?: number;
  snapshotVersion?: number;
  status: string;
  isStale: boolean;
  staleReason?: string | null;
  unpublishedReason?: string | null;
  derivedFrom?: string | null;
  confirmedContourHash?: string | null;
  confirmedContourFaceRef?: string | null;
  confirmedContourData?: FaceLoopsData | null;
  geometryHash?: string | null;
  releaseBlocked?: boolean;
  decisionSignature?: string | null;
  /** Mate faces the server cannot prove, assemblies only */
  mateIssues?: import('./assembly').MateIssue[];
  snapshot: {
    features?: FeatureItem[];
    occurrences?: OccurrenceItem[];
    mates?: Record<string, unknown>[];
    sketches?: Record<string, SketchDoc>;
  };
  metrics: PartMetrics;
  mesh?: MeshPayload;
  rebuild?: {
    ok: boolean;
    recomputedFeatureIds: string[];
    cachedFeatureIds: string[];
    brokenFeatureIds: string[];
    releaseBlocked: boolean;
    usedLastValidBody: boolean;
    diagnostics: RebuildDiagnostic[];
  };
}

export interface OccurrenceItem {
  occurrenceId: string;
  partId: string;
  partRev: number;
  article: string;
  materialCode: string;
  visible: boolean;
  grounded: boolean;
  transform: { tx: number; ty: number; tz: number; rx: number; ry: number; rz: number };
  name: string;
  pinReason?: string | null;
}

export interface BomLine {
  article: string;
  materialCode: string;
  partRev: number;
  partId: string;
  quantity: number;
  unitVolumeMm3: number;
  unitMassKg: number;
  totalMassKg: number;
  occurrenceIds: string[];
  hiddenCount: number;
}

export interface TransferItem {
  transferId: string;
  routeId: string;
  source: { app: string; artifactId: string; rev: number };
  target: string;
  kind: string;
  status: string;
  isStale: boolean;
  testStub: boolean;
  occurredAt: string;
  payload: Record<string, unknown>;
  resultRef?: Record<string, unknown> | null;
}

export interface AuditItem {
  id: number;
  occurredAt: string;
  actorId: string;
  actorRole: string;
  action: string;
  targetType: string;
  targetId: string;
  prevRev: number | null;
  newRev: number | null;
  traceId: string;
  outcome: string;
  meta: Record<string, unknown>;
}

export interface OutboxEntry {
  id: string;
  schemaVersion?: string;
  orgId: string;
  userId: string;
  projectId: string;
  artifactId: string;
  baseRev?: number | null;
  snapshotVersion?: number | null;
  operationKind?: 'rebuild_part' | 'create_revision' | 'generic';
  method: string;
  path: string;
  body: { features?: unknown[]; sketches?: Record<string, SketchDoc>; snapshot?: unknown };
  idempotencyKey: string;
  /** Place in the queue; given when the edit is first stored */
  seq?: number;
  fingerprint?: string;
  createdAtUtc?: string;
  attempts: number;
  nextRetryAt: number;
  /** Set by an answer of the server (Retry-After, 429, 5xx): nothing may be sent earlier, even by hand */
  notBefore?: number;
  /** Answers like 500, after which repeating is unlikely to help */
  serverErrors?: number;
  /** What the server refused with 401; only another sign-in continues the queue */
  rejectedCredential?: string;
  status: 'pending' | 'sending' | 'paused_auth' | 'stopped_403' | 'needs_resolution' | 'failed';
  lastError?: string;
  /** Server record holding both versions of this edit */
  conflictId?: string;
}

export interface ConflictItem {
  conflictId: string;
  artifactId: string;
  artifactTitle: string;
  projectId: string;
  /** null for conflicts recorded by rc3 and earlier */
  authorId: string | null;
  baseRev: number;
  baseSnapshotVersion: number | null;
  serverRev: number;
  serverSnapshotVersion: number | null;
  currentRev: number;
  currentSnapshotVersion: number;
  /** The document changed after this comparison; merging needs a new one */
  comparisonStale: boolean;
  status: 'open' | 'resolved_copy' | 'resolved_merge';
  baseSnapshot: Snapshot;
  localSnapshot: Snapshot;
  serverSnapshot: Snapshot;
}

export interface ProblemJson {
  status: number;
  code: string;
  title: string;
  detail: string;
  traceId: string;
  allowedAction: string;
  diagnostics?: Record<string, unknown>;
}
