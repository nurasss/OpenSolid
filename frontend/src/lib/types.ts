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

export interface ArtifactData {
  artifactId: string;
  projectId: string;
  kind: string;
  title: string;
  article: string;
  materialCode: string;
  currentRev: number;
  status: string;
  isStale: boolean;
  staleReason?: string | null;
  unpublishedReason?: string | null;
  derivedFrom?: string | null;
  confirmedContourHash?: string | null;
  confirmedContourFaceRef?: string | null;
  geometryHash?: string | null;
  releaseBlocked?: boolean;
  decisionSignature?: string | null;
  snapshot: {
    features?: FeatureItem[];
    occurrences?: OccurrenceItem[];
    mates?: Record<string, unknown>[];
    sketches?: Record<string, unknown>;
  };
  metrics: PartMetrics & { partVolumes?: Record<string, number> };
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
  method: string;
  path: string;
  body: unknown;
  idempotencyKey: string;
  attempts: number;
  nextRetryAt: number;
  status: 'pending' | 'stopped_403' | 'failed';
  lastError?: string;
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
