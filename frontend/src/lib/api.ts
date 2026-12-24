import type { ArtifactData, AuditItem, BomLine, ProblemJson, TransferItem } from './types';

export interface ApiAuth {
  orgId: string;
  userId: string;
  role: string;
  canExport?: boolean;
}

export class ApiProblemError extends Error {
  problem: ProblemJson;
  constructor(problem: ProblemJson) {
    super(problem.detail);
    this.problem = problem;
  }
}

const API_BASE = '';

function authHeaders(auth: ApiAuth, extra?: Record<string, string>): Record<string, string> {
  return {
    'X-Org-Id': auth.orgId,
    'X-User-Id': auth.userId,
    'X-User-Role': auth.role,
    ...(auth.canExport !== undefined ? { 'X-Can-Export': String(auth.canExport) } : {}),
    ...extra,
  };
}

async function reqJson<T>(path: string, auth: ApiAuth, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...authHeaders(auth),
      ...(init?.headers as Record<string, string> | undefined),
    },
  });
  if (!res.ok) {
    let prob: ProblemJson;
    try {
      prob = (await res.json()) as ProblemJson;
    } catch {
      prob = {
        status: res.status,
        code: `HTTP_${res.status}`,
        title: res.statusText,
        detail: `Request failed with HTTP ${res.status}`,
        traceId: res.headers.get('X-Trace-Id') ?? '',
        allowedAction: 'Retry the operation or check API server health.',
      };
    }
    throw new ApiProblemError(prob);
  }
  return (await res.json()) as T;
}

export const api = {
  seedDemo: (auth: ApiAuth, empty = false, projectId?: string) =>
    reqJson<{ projectId: string; empty: boolean; artifacts: string[] }>(
      '/v1/projects/seed-demo',
      auth,
      { method: 'POST', body: JSON.stringify({ empty, projectId }) },
    ),

  listArtifacts: (auth: ApiAuth, projectId: string) =>
    reqJson<ArtifactData[]>(`/v1/projects/${projectId}/artifacts`, auth),

  getArtifact: (auth: ApiAuth, artifactId: string, rev?: number) =>
    reqJson<ArtifactData>(
      `/v1/artifacts/${artifactId}${rev ? `?rev=${rev}` : ''}`,
      auth,
    ),

  rebuildPart: (auth: ApiAuth, artifactId: string, features: unknown[], preview = false) =>
    reqJson<Record<string, unknown>>(`/v1/parts/${artifactId}/rebuild`, auth, {
      method: 'POST',
      body: JSON.stringify({ features, preview }),
    }),

  rebindPart: (auth: ApiAuth, artifactId: string, featureId: string, newFaceRef: unknown) =>
    reqJson<Record<string, unknown>>(`/v1/parts/${artifactId}/rebind`, auth, {
      method: 'POST',
      body: JSON.stringify({ featureId, newFaceRef }),
    }),

  confirmContour: (auth: ApiAuth, artifactId: string, faceRef?: unknown) =>
    reqJson<{
      artifactId: string;
      rev: number;
      geometryHash: string;
      confirmedFaceRef: string;
      loops: { loopCount: number; thicknessMm: number };
    }>(`/v1/parts/${artifactId}/confirm-contour`, auth, {
      method: 'POST',
      body: JSON.stringify(faceRef ? { faceRef } : {}),
    }),

  createRevision: (
    auth: ApiAuth,
    artifactId: string,
    snapshot: unknown,
    ifMatchRev: number,
    idempotencyKey: string,
  ) =>
    reqJson<Record<string, unknown>>(`/v1/artifacts/${artifactId}/revisions`, auth, {
      method: 'POST',
      headers: {
        'If-Match': `"${ifMatchRev}"`,
        'Idempotency-Key': idempotencyKey,
      },
      body: JSON.stringify({ snapshot }),
    }),

  getBom: (auth: ApiAuth, asmId: string) =>
    reqJson<{ lines: BomLine[]; totalInstances: number; visibilityAffectsBom: boolean }>(
      `/v1/assemblies/${asmId}/bom`,
      auth,
    ),

  getSection: (auth: ApiAuth, asmId: string, planeOrigin: number[], planeNormal: number[]) =>
    reqJson<{
      occurrenceCount: number;
      cutOccurrenceCount: number;
      totalSegments: number;
      totalAreaMm2: number;
      elapsedMs: number;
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
      points: Record<string, { id: string; x: number; y: number; fixed: boolean }>;
      lines: Record<string, { id: string; p1: string; p2: string }>;
    }>('/v1/sketches/solve', auth, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  listTransfers: (auth: ApiAuth) => reqJson<TransferItem[]>('/v1/transfers', auth),

  proposeTransfer: (auth: ApiAuth, envelope: unknown) =>
    reqJson<TransferItem>('/v1/transfers', auth, {
      method: 'POST',
      body: JSON.stringify(envelope),
    }),

  acceptTransfer: (auth: ApiAuth, transferId: string) =>
    reqJson<TransferItem>(`/v1/transfers/${transferId}/accept`, auth, { method: 'POST' }),

  transitionStatus: (auth: ApiAuth, artifactId: string, targetStatus: string, reason?: string) =>
    reqJson<Record<string, unknown>>(`/v1/artifacts/${artifactId}/status`, auth, {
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
      method: 'POST',
      body: JSON.stringify({ decision, reason }),
    }),

  listConflicts: (auth: ApiAuth) =>
    reqJson<
      {
        conflictId: string;
        artifactId: string;
        baseRev: number;
        serverRev: number;
        status: string;
        baseSnapshot: unknown;
        localSnapshot: unknown;
        serverSnapshot: unknown;
      }[]
    >('/v1/conflicts', auth),

  resolveConflict: (auth: ApiAuth, conflictId: string, action: string, mergedSnapshot?: unknown, note?: string) =>
    reqJson<Record<string, unknown>>(`/v1/conflicts/${conflictId}/resolve`, auth, {
      method: 'POST',
      body: JSON.stringify({ action, mergedSnapshot, note }),
    }),

  listAudit: (auth: ApiAuth) => reqJson<AuditItem[]>('/v1/audit?limit=100', auth),

  downloadBinary: async (auth: ApiAuth, path: string, method: 'GET' | 'POST' = 'POST') => {
    const res = await fetch(`${API_BASE}${path}`, {
      method,
      headers: authHeaders(auth),
    });
    if (!res.ok) {
      const prob = (await res.json()) as ProblemJson;
      throw new ApiProblemError(prob);
    }
    const blob = await res.blob();
    const disp = res.headers.get('Content-Disposition') || '';
    const m = disp.match(/filename="([^"]+)"/);
    return { blob, filename: m ? m[1] : 'export.bin' };
  },
};
