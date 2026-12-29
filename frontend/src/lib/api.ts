import type { Assembly, SolveAnswer } from './assembly';
import { can, type Permission } from './permissions';
import { parseRetryAfter } from './retryAfter';
import type {
  ArtifactData,
  AuditItem,
  BomLine,
  ConflictItem,
  FaceLoopsData,
  OccurrenceItem,
  ProblemJson,
  ProjectItem,
  SketchCircle,
  SketchDoc,
  SketchLine,
  SketchPoint,
  SketchProfile,
  TransferItem,
  TopoRef,
} from './types';

export interface ApiAuth {
  orgId: string;
  userId: string;
  role: string;
  canExport?: boolean;
  sessionToken?: string;
}

export class ApiProblemError extends Error {
  problem: ProblemJson;
  retryAfterMs?: number;
  constructor(problem: ProblemJson, retryAfterMs?: number) {
    super(problem.detail);
    this.problem = problem;
    this.retryAfterMs = retryAfterMs;
  }
}

/** A connection that never answers must not hold the queue forever */
const REQUEST_TIMEOUT_MS = 120_000;

// The desktop shell names the address of its own server before the page runs; a browser asks its own origin
const API_BASE = (typeof window !== 'undefined' && (window as { __OPENSOLID_API__?: string }).__OPENSOLID_API__) || '';

function authHeaders(auth: ApiAuth, extra?: Record<string, string>): Record<string, string> {
  if (auth.sessionToken) {
    return {
      'X-Session-Token': auth.sessionToken,
      ...extra,
    };
  }
  return {
    'X-Org-Id': auth.orgId,
    'X-User-Id': auth.userId,
    'X-User-Role': auth.role,
    ...(auth.canExport !== undefined ? { 'X-Can-Export': String(auth.canExport) } : {}),
    ...extra,
  };
}

/** Commands the current role may not give are not sent at all */
function requireAny(auth: ApiAuth, need: Permission[]): void {
  if (need.some((p) => can(auth, p))) return;
  throw new ApiProblemError({
    status: 403,
    code: 'ROLE_NOT_ALLOWED',
    title: 'Not allowed for this role',
    detail: `Role '${auth.role}' cannot do this (${need.join(' / ')}). Nothing was sent.`,
    traceId: '',
    allowedAction: 'Switch to a role with this right or ask an administrator.',
  });
}

async function problemFrom(res: Response): Promise<ApiProblemError> {
  const body = (await res.json().catch(() => null)) as Partial<ProblemJson> | null;
  return new ApiProblemError(
    {
      code: `HTTP_${res.status}`,
      title: res.statusText,
      detail: `Request failed with HTTP ${res.status}`,
      traceId: res.headers.get('X-Trace-Id') ?? '',
      allowedAction: 'Retry the operation or check API server health.',
      ...body,
      status: res.status,
    },
    parseRetryAfter(res.headers.get('Retry-After'), res.headers.get('Date'), Date.now()),
  );
}

/** `need`: the request is a command and requires one of these rights */
async function reqJson<T>(path: string, auth: ApiAuth, init?: RequestInit & { need?: Permission[] }): Promise<T> {
  const { need, ...rest } = init ?? {};
  if (need) requireAny(auth, need);
  const res = await fetch(`${API_BASE}${path}`, {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    ...rest,
    headers: {
      'Content-Type': 'application/json',
      ...authHeaders(auth),
      ...(rest.headers as Record<string, string> | undefined),
    },
  });
  if (!res.ok) throw await problemFrom(res);
  return (await res.json()) as T;
}

export interface ImportedProject {
  projectId: string;
  name: string;
  revisions: number;
  missingLinks: number;
  releasesNotRestored: number;
}

export const api = {
  /** Opens a transferred project as a new copy; the server checks the whole package before it writes */
  importPackage: async (auth: ApiAuth, file: File): Promise<ImportedProject> => {
    requireAny(auth, ['edit']);
    const form = new FormData();
    form.append('file', file);
    const res = await fetch(`${API_BASE}/v1/projects/import-package`, {
      method: 'POST',
      headers: authHeaders(auth),
      body: form,
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
    if (!res.ok) throw await problemFrom(res);
    return (await res.json()) as ImportedProject;
  },

  listProjects: (auth: ApiAuth) => reqJson<ProjectItem[]>('/v1/projects', auth),

  createProject: (auth: ApiAuth, payload: { name: string; defaultUnit?: string; projectId?: string }) =>
    reqJson<ProjectItem>('/v1/projects', auth, {
      need: ['edit'],
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  createArtifact: (
    auth: ApiAuth,
    projectId: string,
    payload: {
      kind: 'part' | 'assembly';
      title: string;
      article?: string;
      materialCode?: string;
      snapshot?: unknown;
    },
  ) =>
    reqJson<ArtifactData>(`/v1/projects/${projectId}/artifacts`, auth, {
      need: ['edit'],
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  seedDemo: (auth: ApiAuth, empty = false, projectId?: string) =>
    reqJson<{ projectId: string; empty: boolean; artifacts: string[] }>(
      '/v1/projects/seed-demo',
      auth,
      { need: ['edit'], method: 'POST', body: JSON.stringify({ empty, projectId }) },
    ),

  listArtifacts: (auth: ApiAuth, projectId: string) =>
    reqJson<ArtifactData[]>(`/v1/projects/${projectId}/artifacts`, auth),

  getArtifact: (auth: ApiAuth, artifactId: string, rev?: number) =>
    reqJson<ArtifactData>(
      `/v1/artifacts/${artifactId}${rev ? `?rev=${rev}` : ''}`,
      auth,
    ),

  rebuildPart: (
    auth: ApiAuth,
    artifactId: string,
    features: unknown[],
    preview = false,
    sketches?: Record<string, SketchDoc>,
    opts?: {
      expectedRev?: number | null;
      expectedSnapshotVersion?: number | null;
      idempotencyKey?: string;
    },
  ) => {
    const extraHeaders: Record<string, string> = {};
    if (opts?.expectedRev !== undefined && opts?.expectedRev !== null) {
      extraHeaders['If-Match'] = `"${opts.expectedRev}"`;
    }
    if (opts?.expectedSnapshotVersion !== undefined && opts?.expectedSnapshotVersion !== null) {
      extraHeaders['X-Snapshot-Version'] = String(opts.expectedSnapshotVersion);
    }
    if (opts?.idempotencyKey) {
      extraHeaders['Idempotency-Key'] = opts.idempotencyKey;
    }
    return reqJson<Record<string, unknown>>(`/v1/parts/${artifactId}/rebuild`, auth, {
      need: ['edit'],
      method: 'POST',
      headers: extraHeaders,
      body: JSON.stringify({
        features,
        preview,
        ...(sketches ? { sketches } : {}),
        ...(opts?.expectedRev !== undefined && opts?.expectedRev !== null
          ? { expectedRev: opts.expectedRev }
          : {}),
        ...(opts?.expectedSnapshotVersion !== undefined && opts?.expectedSnapshotVersion !== null
          ? { expectedSnapshotVersion: opts.expectedSnapshotVersion }
          : {}),
      }),
    });
  },

  rebindPart: (auth: ApiAuth, artifactId: string, featureId: string, newFaceRef: unknown) =>
    reqJson<Record<string, unknown>>(`/v1/parts/${artifactId}/rebind`, auth, {
      need: ['edit'],
      method: 'POST',
      body: JSON.stringify({ featureId, newFaceRef }),
    }),

  getFaceLoops: (auth: ApiAuth, artifactId: string, faceRef?: string | null, rev?: number) => {
    const qs = new URLSearchParams();
    if (faceRef) qs.set('face_ref', faceRef);
    if (rev) qs.set('rev', String(rev));
    const q = qs.toString();
    return reqJson<FaceLoopsData>(`/v1/parts/${artifactId}/face-loops${q ? `?${q}` : ''}`, auth);
  },

  // The server would choose a face for an empty request, so the face is not optional here
  confirmContour: (auth: ApiAuth, artifactId: string, faceRef: TopoRef) =>
    reqJson<{
      artifactId: string;
      rev: number;
      geometryHash: string;
      confirmedFaceRef: string;
      loops: FaceLoopsData;
    }>(`/v1/parts/${artifactId}/confirm-contour`, auth, {
      need: ['review'],
      method: 'POST',
      body: JSON.stringify({ faceRef }),
    }),

  createRevision: (
    auth: ApiAuth,
    artifactId: string,
    snapshot: unknown,
    ifMatchRev: number,
    snapshotVersion: number,
    idempotencyKey: string,
  ) =>
    reqJson<Record<string, unknown>>(`/v1/artifacts/${artifactId}/revisions`, auth, {
      need: ['edit'],
      method: 'POST',
      headers: {
        'If-Match': `"${ifMatchRev}"`,
        'X-Snapshot-Version': String(snapshotVersion),
        'Idempotency-Key': idempotencyKey,
      },
      body: JSON.stringify({ snapshot }),
    }),

  getBom: (auth: ApiAuth, asmId: string) =>
    reqJson<{ lines: BomLine[]; totalInstances: number; visibilityAffectsBom: boolean; volumesVerifiedFromBodies?: boolean }>(
      `/v1/assemblies/${asmId}/bom`,
      auth,
    ),

  addOccurrence: (auth: ApiAuth, asmId: string, payload: { partId: string; partRev: number; transform?: unknown }) =>
    reqJson<OccurrenceItem>(`/v1/assemblies/${asmId}/occurrences`, auth, {
      need: ['edit'],
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  updateOccurrence: (auth: ApiAuth, asmId: string, occId: string, payload: Record<string, unknown>) =>
    reqJson<OccurrenceItem>(`/v1/assemblies/${asmId}/occurrences/${occId}`, auth, {
      need: ['edit'],
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  /** Calculates only: nothing is saved */
  solveAssembly: (auth: ApiAuth, asmId: string, assembly: Assembly) =>
    reqJson<SolveAnswer>(`/v1/assemblies/${asmId}/solve`, auth, {
      method: 'POST',
      body: JSON.stringify({ occurrences: assembly.occurrences, mates: assembly.mates }),
    }),

  getSection: (auth: ApiAuth, asmId: string, planeOrigin: number[], planeNormal: number[]) =>
    reqJson<{
      occurrenceCount: number;
      cutOccurrenceCount: number;
      totalSegments: number;
      totalAreaMm2: number;
      elapsedMs: number;
      sections: { occurrenceId: string; partId: string; segmentCount: number }[];
    }>(`/v1/assemblies/${asmId}/section`, auth, {
      method: 'POST',
      body: JSON.stringify({ planeOrigin, planeNormal }),
    }),

  solveSketch: (auth: ApiAuth, payload: unknown) =>
    reqJson<{
      status: string;
      dof: number;
      maxResidual: number;
      conflictingConstraintIds: string[];
      redundantConstraintIds: string[];
      message: string;
      points: Record<string, SketchPoint>;
      lines: Record<string, SketchLine>;
      circles: Record<string, SketchCircle>;
      profiles: SketchProfile[];
    }>('/v1/sketches/solve', auth, {
      need: ['read_draft'],
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  listTransfers: (auth: ApiAuth) => reqJson<TransferItem[]>('/v1/transfers', auth),

  proposeTransfer: (auth: ApiAuth, envelope: unknown) =>
    reqJson<TransferItem>('/v1/transfers', auth, {
      need: ['transfer_propose'],
      method: 'POST',
      body: JSON.stringify(envelope),
    }),

  acceptTransfer: (auth: ApiAuth, transferId: string) =>
    reqJson<TransferItem>(`/v1/transfers/${transferId}/accept`, auth, { need: ['transfer_decide'], method: 'POST' }),

  transitionStatus: (auth: ApiAuth, artifactId: string, targetStatus: string, reason?: string) =>
    reqJson<Record<string, unknown>>(`/v1/artifacts/${artifactId}/status`, auth, {
      need: ['edit', 'submit_review', 'review', 'publish'],
      method: 'POST',
      body: JSON.stringify({ targetStatus, reason }),
    }),

  listRevisions: (auth: ApiAuth, artifactId: string) =>
    reqJson<
      {
        rev: number;
        status: string;
        geometryHash: string | null;
        decisionSignature: string | null;
        decisionReason: string | null;
        releaseBlocked: boolean;
        metrics: Record<string, unknown>;
      }[]
    >(`/v1/artifacts/${artifactId}/revisions`, auth),

  impactPreview: (auth: ApiAuth, artifactId: string, baseRev: number, newRev: number) =>
    reqJson<{
      baseRev: number;
      newRev: number;
      oldVolumeMm3: number;
      newVolumeMm3: number;
      volumeDeltaMm3: number;
      changes: { featureId: string; changeType: string; oldValue: unknown; newValue: unknown; reason: string; consequence: string }[];
    }>(`/v1/artifacts/${artifactId}/impact?base_rev=${baseRev}&new_rev=${newRev}`, auth),

  impactDecide: (auth: ApiAuth, artifactId: string, decision: string, reason?: string) =>
    reqJson<Record<string, unknown>>(`/v1/artifacts/${artifactId}/impact/decide`, auth, {
      need: ['edit'],
      method: 'POST',
      body: JSON.stringify({ decision, reason }),
    }),

  listConflicts: (auth: ApiAuth) => reqJson<ConflictItem[]>('/v1/conflicts', auth),

  /** Compare a preserved edit with the server without trying to apply it */
  openConflict: (
    auth: ApiAuth,
    artifactId: string,
    edit: { features?: unknown[]; sketches?: unknown; snapshot?: unknown; baseRev?: number | null; baseSnapshotVersion?: number | null },
  ) =>
    reqJson<ConflictItem>(`/v1/artifacts/${artifactId}/conflicts`, auth, {
      need: ['edit'],
      method: 'POST',
      body: JSON.stringify(edit),
    }),

  refreshConflict: (auth: ApiAuth, conflictId: string) =>
    reqJson<ConflictItem>(`/v1/conflicts/${conflictId}/refresh`, auth, { need: ['edit'], method: 'POST' }),

  /** Always sends the server state the user actually compared with */
  resolveConflict: (
    auth: ApiAuth,
    conflict: ConflictItem,
    action: 'save_copy' | 'manual_merge',
    idempotencyKey: string,
    mergedSnapshot?: unknown,
  ) =>
    reqJson<{ status: string; newArtifactId?: string; artifactId?: string; rev?: number }>(
      `/v1/conflicts/${conflict.conflictId}/resolve`,
      auth,
      {
        need: ['edit'],
        method: 'POST',
        headers: {
          'If-Match': `"${conflict.serverRev}"`,
          'X-Snapshot-Version': String(conflict.serverSnapshotVersion ?? 0),
          'Idempotency-Key': idempotencyKey,
        },
        body: JSON.stringify({ action, mergedSnapshot }),
      },
    ),

  listAudit: (auth: ApiAuth) => reqJson<AuditItem[]>('/v1/audit?limit=100', auth),

  downloadBinary: async (auth: ApiAuth, path: string, method: 'GET' | 'POST' = 'POST') => {
    requireAny(auth, ['export']);
    const res = await fetch(`${API_BASE}${path}`, {
      method,
      headers: authHeaders(auth),
    });
    if (!res.ok) throw await problemFrom(res);
    const blob = await res.blob();
    const disp = res.headers.get('Content-Disposition') || '';
    const m = disp.match(/filename="([^"]+)"/);
    const face = res.headers.get('X-Face-Ref');
    return { blob, filename: m ? m[1] : 'export.bin', faceRef: face ? decodeURIComponent(face) : null };
  },
};
