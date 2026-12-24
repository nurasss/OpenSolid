import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Box,
  CheckCircle2,
  CloudOff,
  Download,
  FolderPlus,
  Layers,
  Play,
  Plus,
  Save,
  Scissors,
  Wifi,
} from 'lucide-react';
import { DICTS, formatDateAlmaty, formatLocaleNumber, type Locale } from './i18n';
import { api, ApiProblemError, type ApiAuth } from './lib/api';
import type {
  ArtifactData,
  AuditItem,
  BomLine,
  FeatureItem,
  OccurrenceItem,
  OutboxEntry,
  ProjectItem,
  SketchDoc,
  SketchProfile,
  TopoRef,
  TransferItem,
} from './lib/types';
import { InspectorPanel, type InspectorTab } from './components/InspectorPanel';
import { RebindModal } from './components/RebindModal';
import { SketchEditor2D } from './components/SketchEditor2D';
import { Viewport3D } from './components/Viewport3D';

type Mode = 'solid' | 'sketch' | 'assembly' | 'section';

const OUTBOX_KEY = 'opensolid_offline_outbox_v1';
const OFFLINE_KEY = 'opensolid_offline_mode_v1';

function parsePartIdFromPath(path: string): string {
  const m = path.match(/^\/v1\/(?:parts|artifacts)\/([^/?]+)/);
  return m ? decodeURIComponent(m[1]) : '';
}

function fnv1aHex(str: string): string {
  let h1 = 0xdeadbeef ^ str.length;
  let h2 = 0x41c6ce57 ^ str.length;
  for (let i = 0; i < str.length; i++) {
    const ch = str.charCodeAt(i);
    h1 = Math.imul(h1 ^ ch, 2654435761);
    h2 = Math.imul(h2 ^ ch, 1597334677);
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
  return `${(h2 >>> 0).toString(16).padStart(8, '0')}${(h1 >>> 0).toString(16).padStart(8, '0')}`;
}

function normalizeLegacyOutboxEntry(raw: Partial<OutboxEntry>): OutboxEntry {
  const path = typeof raw.path === 'string' ? raw.path : '';
  const artifactId = (raw.artifactId && raw.artifactId.trim()) || parsePartIdFromPath(path);
  const status = raw.status || (artifactId ? 'pending' : 'needs_resolution');
  return {
    id: raw.id || `obx-legacy-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    schemaVersion: raw.schemaVersion || '1.2',
    orgId: raw.orgId || 'org_local',
    userId: raw.userId || 'usr_local_admin',
    projectId: raw.projectId || '',
    artifactId,
    baseRev: raw.baseRev ?? null,
    snapshotVersion: raw.snapshotVersion ?? null,
    operationKind: raw.operationKind || 'rebuild_part',
    method: raw.method || 'POST',
    path,
    body: raw.body ?? {},
    idempotencyKey: raw.idempotencyKey || `idem-legacy-${Date.now()}`,
    fingerprint: raw.fingerprint,
    createdAtUtc: raw.createdAtUtc || new Date().toISOString(),
    attempts: typeof raw.attempts === 'number' ? raw.attempts : 0,
    nextRetryAt: typeof raw.nextRetryAt === 'number' ? raw.nextRetryAt : Date.now(),
    status: artifactId ? status : 'needs_resolution',
    lastError: artifactId ? raw.lastError : 'Missing explicit target artifactId; manual resolution required.',
  };
}

function loadOutbox(): OutboxEntry[] {
  try {
    const parsed = JSON.parse(localStorage.getItem(OUTBOX_KEY) || '[]');
    if (!Array.isArray(parsed)) return [];
    const seen = new Set<string>();
    const out: OutboxEntry[] = [];
    for (const item of parsed) {
      if (item && typeof item === 'object') {
        const norm = normalizeLegacyOutboxEntry(item as Partial<OutboxEntry>);
        if (!seen.has(norm.idempotencyKey)) {
          seen.add(norm.idempotencyKey);
          out.push(norm);
        }
      }
    }
    return out;
  } catch {
    return [];
  }
}

function loadOffline(): boolean {
  try {
    return localStorage.getItem(OFFLINE_KEY) === 'true';
  } catch {
    return false;
  }
}

function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function App() {
  const [locale, setLocale] = useState<Locale>('ru');
  const [role, setRole] = useState<string>('admin');
  const [units, setUnits] = useState<'mm' | 'cm' | 'm'>('mm');
  const [mode, setMode] = useState<Mode>('solid');
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>('props');

  const [projects, setProjects] = useState<ProjectItem[]>([]);
  const [projectId, setProjectId] = useState<string>('');
  const [artifacts, setArtifacts] = useState<ArtifactData[]>([]);
  const [activePartId, setActivePartId] = useState<string>('');
  const [activeAsmId, setActiveAsmId] = useState<string>('');
  const [part, setPart] = useState<ArtifactData | null>(null);
  const [asm, setAsm] = useState<ArtifactData | null>(null);
  const [selectedFeatureId, setSelectedFeatureId] = useState<string | null>(null);
  const [selectedFaceRef, setSelectedFaceRef] = useState<string | null>(null);
  const [occurrences, setOccurrences] = useState<OccurrenceItem[]>([]);
  const [bomLines, setBomLines] = useState<BomLine[]>([]);
  const [transfers, setTransfers] = useState<TransferItem[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditItem[]>([]);
  const [revisions, setRevisions] = useState<{ rev: number; status: string; decisionSignature: string | null; releaseBlocked: boolean }[]>([]);
  const [conflicts, setConflicts] = useState<{ conflictId: string; artifactId: string; baseRev: number; serverRev: number; status: string }[]>([]);
  const [sectionSummary, setSectionSummary] = useState<{ cutOccurrenceCount: number; elapsedMs: number; totalAreaMm2: number; sections?: { occurrenceId: string }[] } | null>(null);
  const [sectionZ, setSectionZ] = useState<number>(5);

  const [newProjectName, setNewProjectName] = useState<string>('');
  const [newPartTitle, setNewPartTitle] = useState<string>('');
  const [cmdInput, setCmdInput] = useState<string>('');
  const [lastMsg, setLastMsg] = useState<string>('');
  const [errorBanner, setErrorBanner] = useState<{ cause: string; safety: string; next: string } | null>(null);
  const [rebindOpen, setRebindOpen] = useState<boolean>(false);

  const [offline, setOffline] = useState<boolean>(loadOffline);
  const [outbox, setOutbox] = useState<OutboxEntry[]>(loadOutbox);
  const [saveLabel, setSaveLabel] = useState<string>('');
  const [nowIso, setNowIso] = useState<string>(new Date().toISOString());

  const dict = DICTS[locale];
  const auth: ApiAuth = useMemo(
    () => ({ orgId: 'org_local', userId: 'usr_local_admin', role, canExport: role !== 'reader' }),
    [role],
  );

  // Persist offline outbox and offline toggle across restarts (TZ p. 9)
  useEffect(() => {
    try {
      localStorage.setItem(OUTBOX_KEY, JSON.stringify(outbox));
    } catch {
      // ignore storage quota
    }
  }, [outbox]);

  useEffect(() => {
    try {
      localStorage.setItem(OFFLINE_KEY, offline ? 'true' : 'false');
    } catch {
      // ignore storage quota
    }
  }, [offline]);

  // Live Asia/Almaty clock tick
  useEffect(() => {
    const t = setInterval(() => setNowIso(new Date().toISOString()), 15000);
    return () => clearInterval(t);
  }, []);

  // Autosave indicator (<= 30s per OPS-11)
  useEffect(() => {
    const t = setInterval(() => {
      if (part) {
        try {
          localStorage.setItem(`opensolid_autosave_${part.artifactId}`, JSON.stringify(part.snapshot));
          setSaveLabel(dict.labelAutosaved);
        } catch {
          // ignore
        }
      }
    }, 25000);
    return () => clearInterval(t);
  }, [part, dict.labelAutosaved]);

  const handleProblem = useCallback((err: unknown) => {
    if (err instanceof ApiProblemError) {
      setErrorBanner({
        cause: `${err.problem.code}: ${err.problem.detail}`,
        safety: 'Last valid revision preserved untouched.',
        next: err.problem.allowedAction,
      });
    } else if (err instanceof Error) {
      setErrorBanner({
        cause: err.message,
        safety: 'Local workspace preserved.',
        next: 'Verify inputs and retry.',
      });
    }
  }, []);

  const refreshProjectState = useCallback(
    async (targetProjectId?: string, preferPartId?: string, preferAsmId?: string) => {
      try {
        setErrorBanner(null);
        let projList = await api.listProjects(auth);
        if (projList.length === 0) {
          await api.seedDemo(auth, false);
          projList = await api.listProjects(auth);
        }
        setProjects(projList);

        const pid = targetProjectId && projList.some((p) => p.projectId === targetProjectId)
          ? targetProjectId
          : (projectId && projList.some((p) => p.projectId === projectId) ? projectId : projList[0].projectId);
        setProjectId(pid);

        const artList = await api.listArtifacts(auth, pid);
        setArtifacts(artList);

        const parts = artList.filter((a) => a.kind === 'part');
        const asms = artList.filter((a) => a.kind === 'assembly');

        const selPartId = preferPartId && parts.some((p) => p.artifactId === preferPartId)
          ? preferPartId
          : (activePartId && parts.some((p) => p.artifactId === activePartId) ? activePartId : (parts[0]?.artifactId || ''));
        const selAsmId = preferAsmId && asms.some((a) => a.artifactId === preferAsmId)
          ? preferAsmId
          : (activeAsmId && asms.some((a) => a.artifactId === activeAsmId) ? activeAsmId : (asms[0]?.artifactId || ''));

        setActivePartId(selPartId);
        setActiveAsmId(selAsmId);

        if (selPartId) {
          const [pData, rData] = await Promise.all([
            api.getArtifact(auth, selPartId),
            api.listRevisions(auth, selPartId),
          ]);
          setPart(pData);
          setRevisions(rData);
          const feats = pData.snapshot?.features || [];
          setSelectedFeatureId((prev) => (prev && feats.some((f) => f.featureId === prev) ? prev : feats[0]?.featureId || null));
          if (pData.metrics?.faces?.length) {
            const top = pData.metrics.faces.find((f) => f.isPlanar && f.normal[2] > 0.99);
            setSelectedFaceRef((prev) =>
              prev && pData.metrics.faces.some((f) => f.topoRef.canonical === prev)
                ? prev
                : (top ? top.topoRef.canonical : pData.metrics.faces[0].topoRef.canonical),
            );
          } else {
            setSelectedFaceRef(null);
          }
        } else {
          setPart(null);
          setRevisions([]);
          setSelectedFeatureId(null);
          setSelectedFaceRef(null);
        }

        if (selAsmId) {
          const [aData, bData] = await Promise.all([
            api.getArtifact(auth, selAsmId),
            api.getBom(auth, selAsmId),
          ]);
          setAsm(aData);
          setOccurrences(aData.snapshot.occurrences || []);
          setBomLines(bData.lines);
        } else {
          setAsm(null);
          setOccurrences([]);
          setBomLines([]);
        }

        const [tData, cData] = await Promise.all([
          api.listTransfers(auth),
          api.listConflicts(auth),
        ]);
        setTransfers(tData);
        setConflicts(cData);

        if (role === 'admin' || role === 'auditor') {
          const logs = await api.listAudit(auth);
          setAuditLogs(logs);
        }
        setSaveLabel(dict.labelSaved);
      } catch (err) {
        handleProblem(err);
      }
    },
    [auth, projectId, activePartId, activeAsmId, role, dict.labelSaved, handleProblem],
  );

  useEffect(() => {
    void refreshProjectState();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const queueOrRun = useCallback(
    async (
      path: string,
      body: unknown,
      fn: () => Promise<void>,
      target?: { artifactId: string; projectId?: string; baseRev?: number; snapshotVersion?: number },
    ) => {
      if (offline) {
        const resolvedArtifactId = target?.artifactId || parsePartIdFromPath(path);
        const resolvedProjectId = target?.projectId ?? projectId;
        const resolvedBaseRev = target?.baseRev ?? part?.currentRev ?? null;
        const resolvedSnapVer = target?.snapshotVersion ?? part?.snapshotVersion ?? null;
        const canonicalPayload = JSON.stringify({
          orgId: auth.orgId,
          userId: auth.userId,
          projectId: resolvedProjectId,
          artifactId: resolvedArtifactId,
          baseRev: resolvedBaseRev,
          snapshotVersion: resolvedSnapVer,
          body,
        });
        const entry: OutboxEntry = {
          id: `obx-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
          schemaVersion: '1.2',
          orgId: auth.orgId,
          userId: auth.userId,
          projectId: resolvedProjectId,
          artifactId: resolvedArtifactId,
          baseRev: resolvedBaseRev,
          snapshotVersion: resolvedSnapVer,
          operationKind: 'rebuild_part',
          method: 'POST',
          path,
          body,
          idempotencyKey: `idem-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
          fingerprint: fnv1aHex(canonicalPayload),
          createdAtUtc: new Date().toISOString(),
          attempts: 0,
          nextRetryAt: Date.now(),
          status: resolvedArtifactId ? 'pending' : 'needs_resolution',
        };
        setOutbox((prev) => [...prev, entry]);
        setLastMsg(`${dict.labelOfflineQueue}: +1 (${resolvedArtifactId || path})`);
        return;
      }
      await fn();
    },
    [offline, auth.orgId, auth.userId, projectId, part?.currentRev, part?.snapshotVersion, dict.labelOfflineQueue],
  );

  // Flush outbox strictly using each command's immutable stored target & version preconditions (OFF-01..04).
  // NEVER substitutes the currently selected part, project, or user!
  const flushOutbox = useCallback(async () => {
    if (offline || outbox.length === 0) return;
    const remaining: OutboxEntry[] = [];
    for (const item of outbox) {
      if (item.status === 'stopped_403' || item.status === 'needs_resolution' || item.status === 'paused_auth') {
        remaining.push(item);
        continue;
      }
      if (item.orgId && item.orgId !== auth.orgId) {
        remaining.push({ ...item, status: 'paused_auth', lastError: 'Queued for another organization.' });
        continue;
      }
      if (item.userId && item.userId !== auth.userId) {
        remaining.push({ ...item, status: 'paused_auth', lastError: 'Queued for another user.' });
        continue;
      }
      const targetId = item.artifactId || parsePartIdFromPath(item.path);
      if (!targetId) {
        remaining.push({
          ...item,
          status: 'needs_resolution',
          lastError: 'Missing explicit target artifactId — refusing to guess active document.',
        });
        continue;
      }
      try {
        await api.rebuildPart(
          auth,
          targetId,
          (item.body as { features?: unknown[] }).features || [],
          false,
          undefined,
          {
            expectedRev: item.baseRev ?? null,
            expectedSnapshotVersion: item.snapshotVersion ?? null,
            idempotencyKey: item.idempotencyKey,
          },
        );
      } catch (err) {
        if (err instanceof ApiProblemError) {
          const st = err.problem.status;
          if (st === 401) {
            remaining.push({ ...item, status: 'paused_auth', lastError: '401 Unauthorized — sign in to resume.' });
            continue;
          }
          if (st === 403) {
            remaining.push({ ...item, status: 'stopped_403', lastError: '403 Forbidden — stopped' });
            continue;
          }
          if (st === 404 || st === 409 || st === 412 || st === 422) {
            handleProblem(err);
            remaining.push({
              ...item,
              status: 'needs_resolution',
              lastError: `${st} ${err.problem.code}: ${err.problem.detail}`,
            });
            continue;
          }
        }
        const backoffMs = Math.min(300000, 5000 * 2 ** item.attempts);
        remaining.push({
          ...item,
          attempts: item.attempts + 1,
          nextRetryAt: Date.now() + backoffMs,
          lastError: err instanceof Error ? err.message : 'Network error',
        });
      }
    }
    setOutbox(remaining);
    if (remaining.length < outbox.length) {
      await refreshProjectState(projectId, activePartId, activeAsmId);
    }
  }, [offline, outbox, auth, projectId, activePartId, activeAsmId, refreshProjectState, handleProblem]);

  useEffect(() => {
    if (!offline && outbox.some((i) => i.status === 'pending')) {
      void flushOutbox();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [offline]);

  const handleCreateEmptyProject = async () => {
    const name = newProjectName.trim() || `Project ${projects.length + 1}`;
    try {
      const created = await api.createProject(auth, { name, defaultUnit: units });
      setNewProjectName('');
      await refreshProjectState(created.projectId);
      setLastMsg(`Created empty project: ${created.name}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const handleCreateNewPart = async (initialFeatures: FeatureItem[] = []) => {
    if (!projectId) return;
    const title = newPartTitle.trim() || `Part ${artifacts.length + 1}`;
    try {
      const created = await api.createArtifact(auth, projectId, {
        kind: 'part',
        title,
        article: `PRT-${Math.floor(Math.random() * 900 + 100)}`,
        materialCode: 'STEEL_S235',
        snapshot: { features: initialFeatures, sketches: {} },
      });
      setNewPartTitle('');
      await refreshProjectState(projectId, created.artifactId);
      setMode(initialFeatures.length > 0 ? 'solid' : 'sketch');
      setLastMsg(`Created part: ${created.title}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const updateFeatureHeight = useCallback(
    async (featureId: string, heightMm: number) => {
      if (!part?.snapshot.features) return;
      const baseRev = part.currentRev;
      const baseSnapVer = part.snapshotVersion ?? 1;
      const opKey = `online-${part.artifactId}-${baseRev}-${baseSnapVer}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      const updated = part.snapshot.features.map((f) =>
        f.featureId === featureId ? { ...f, parameters: { ...f.parameters, distance: heightMm } } : f,
      );
      await queueOrRun(
        `/v1/parts/${part.artifactId}/rebuild`,
        { features: updated },
        async () => {
          try {
            await api.rebuildPart(auth, part.artifactId, updated, false, undefined, {
              expectedRev: baseRev,
              expectedSnapshotVersion: baseSnapVer,
              idempotencyKey: opKey,
            });
            await refreshProjectState(projectId, part.artifactId);
            setLastMsg(`Rebuilt ${featureId} -> ${heightMm} mm`);
          } catch (err) {
            const pErr = err as { status?: number };
            if (pErr?.status === 412 || pErr?.status === 409) {
              const conflictEntry: OutboxEntry = {
                id: `obx-cfl-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
                schemaVersion: '1.2',
                orgId: auth.orgId,
                userId: auth.userId,
                projectId,
                artifactId: part.artifactId,
                baseRev,
                snapshotVersion: baseSnapVer,
                operationKind: 'rebuild_part',
                method: 'POST',
                path: `/v1/parts/${part.artifactId}/rebuild`,
                body: { features: updated },
                idempotencyKey: opKey,
                fingerprint: fnv1aHex(JSON.stringify({ artifactId: part.artifactId, baseRev, baseSnapVer, updated })),
                createdAtUtc: new Date().toISOString(),
                attempts: 1,
                nextRetryAt: Date.now(),
                status: 'needs_resolution',
              };
              setOutbox((prev) => [...prev, conflictEntry]);
              await refreshProjectState(projectId, part.artifactId);
            }
            handleProblem(err);
          }
        },
        { artifactId: part.artifactId, projectId, baseRev, snapshotVersion: baseSnapVer },
      );
    },
    [part, auth, projectId, queueOrRun, refreshProjectState, handleProblem],
  );

  const previewFeatureHeight = useCallback(
    async (featureId: string, heightMm: number) => {
      if (!part?.snapshot.features) return;
      const updated = part.snapshot.features.map((f) =>
        f.featureId === featureId ? { ...f, parameters: { ...f.parameters, distance: heightMm } } : f,
      );
      try {
        const res = await api.rebuildPart(auth, part.artifactId, updated, true);
        const m = res.metrics as { volumeMm3?: number } | undefined;
        setLastMsg(`Preview ${featureId}=${heightMm}mm → ${m?.volumeMm3 ?? '?'} mm³ (not saved)`);
      } catch (err) {
        handleProblem(err);
      }
    },
    [part, auth, handleProblem],
  );

  const handleApplySketchProfile = async (
    kind: 'extrude' | 'cut',
    profile: SketchProfile,
    distanceMm: number,
    sketchDoc: SketchDoc,
  ) => {
    try {
      let targetPart = part;
      if (!targetPart) {
        targetPart = await api.createArtifact(auth, projectId, {
          kind: 'part',
          title: newPartTitle.trim() || `Sketch Part ${artifacts.length + 1}`,
          snapshot: { features: [], sketches: { [sketchDoc.id]: sketchDoc } },
        });
      }
      const existing = targetPart.snapshot.features || [];
      const parentIds = existing.length > 0 ? [existing[existing.length - 1].featureId] : [];
      const newFeat: FeatureItem = {
        featureId: `f_${kind}_${existing.length + 1}`,
        kind,
        parentIds,
        sketchId: sketchDoc.id,
        parameters:
          kind === 'extrude'
            ? { profile, distance: distanceMm }
            : { profile, throughAll: true },
        unit: 'mm',
        resultBodyId: null,
        state: 'VALID',
      };
      const nextFeats = [...existing, newFeat];
      const nextSketches = { ...(targetPart.snapshot.sketches || {}), [sketchDoc.id]: sketchDoc };
      await api.rebuildPart(auth, targetPart.artifactId, nextFeats, false, nextSketches, {
        expectedRev: targetPart.currentRev,
        expectedSnapshotVersion: targetPart.snapshotVersion ?? 1,
        idempotencyKey: `sketch-${targetPart.artifactId}-${Date.now()}`,
      });
      await refreshProjectState(projectId, targetPart.artifactId);
      setMode('solid');
      setLastMsg(`Applied ${kind} from sketch ${sketchDoc.id}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const handleAddFeature = async (feat: FeatureItem) => {
    if (!part) return;
    const nextFeats = [...(part.snapshot.features || []), feat];
    try {
      await api.rebuildPart(auth, part.artifactId, nextFeats, false, undefined, {
        expectedRev: part.currentRev,
        expectedSnapshotVersion: part.snapshotVersion ?? 1,
        idempotencyKey: `add-${part.artifactId}-${Date.now()}`,
      });
      await refreshProjectState(projectId, part.artifactId);
      setLastMsg(`Added feature ${feat.featureId}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const handleDeleteFeature = async (featureId: string) => {
    if (!part) return;
    const remaining = (part.snapshot.features || []).filter((f) => f.featureId !== featureId);
    // Reparent downstream links cleanly when removing a feature from the stack
    const cleaned = remaining.map((f, idx) => ({
      ...f,
      parentIds: f.parentIds.includes(featureId)
        ? (idx > 0 ? [remaining[idx - 1].featureId] : [])
        : f.parentIds,
    }));
    try {
      await api.rebuildPart(auth, part.artifactId, cleaned, false, undefined, {
        expectedRev: part.currentRev,
        expectedSnapshotVersion: part.snapshotVersion ?? 1,
        idempotencyKey: `del-${part.artifactId}-${Date.now()}`,
      });
      await refreshProjectState(projectId, part.artifactId);
      setLastMsg(`Deleted feature ${featureId}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const handleForkDraftRevision = async () => {
    if (!part) return;
    try {
      await api.createRevision(auth, part.artifactId, part.snapshot, part.currentRev, `fork-${Date.now()}`);
      await refreshProjectState(projectId, part.artifactId);
      setLastMsg(`Created new draft revision for ${part.artifactId}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const handleSplitFace = useCallback(async () => {
    if (!part?.snapshot.features?.length) return;
    const feats = [...part.snapshot.features];
    if (feats.some((f) => f.featureId === 'f_split_n01')) return;
    const lastId = feats[feats.length - 1].featureId;
    const topRef = { featureId: feats[0].featureId, localKey: 'top', entityType: 'face' };
    feats.push({
      featureId: 'f_split_n01',
      kind: 'face_split',
      parentIds: [lastId],
      sketchId: null,
      parameters: { targetFaceRef: topRef, splitOrigin: [50, 25, 5], splitNormal: [1, 0, 0] },
      unit: 'mm',
      resultBodyId: null,
      state: 'VALID',
    });
    feats.push({
      featureId: 'f_chamfer_dep',
      kind: 'chamfer',
      parentIds: ['f_split_n01'],
      sketchId: null,
      parameters: { distance: 1.0, targetFaceRef: topRef },
      unit: 'mm',
      resultBodyId: null,
      state: 'VALID',
    });
    try {
      await api.rebuildPart(auth, part.artifactId, feats, false, undefined, {
        expectedRev: part.currentRev,
        expectedSnapshotVersion: part.snapshotVersion ?? 1,
        idempotencyKey: `split-${part.artifactId}-${Date.now()}`,
      });
      await refreshProjectState(projectId, part.artifactId);
      setRebindOpen(true);
    } catch (err) {
      handleProblem(err);
    }
  }, [part, auth, projectId, refreshProjectState, handleProblem]);

  const handleRebindConfirm = async (featureId: string, faceRef: TopoRef) => {
    if (!part) return;
    try {
      await api.rebindPart(auth, part.artifactId, featureId, faceRef);
      setRebindOpen(false);
      await refreshProjectState(projectId, part.artifactId);
      setLastMsg(`Rebound ${featureId} -> ${faceRef.canonical}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const handleConfirmContour = useCallback(async () => {
    if (!part) return;
    try {
      const f = part.metrics.faces.find((x) => x.topoRef.canonical === selectedFaceRef);
      const res = await api.confirmContour(auth, part.artifactId, f?.topoRef);
      await refreshProjectState(projectId, part.artifactId);
      setLastMsg(`${dict.contourConfirmed}: ${res.loops.loopCount} loops, ${res.loops.thicknessMm} mm`);
    } catch (err) {
      handleProblem(err);
    }
  }, [part, selectedFaceRef, auth, projectId, refreshProjectState, dict.contourConfirmed, handleProblem]);

  const handleExportFormat = async (fmt: 'step' | 'stl' | 'dxf') => {
    if (!part) return;
    try {
      const q = fmt === 'dxf' && selectedFaceRef ? `?face_ref=${encodeURIComponent(selectedFaceRef)}` : '';
      const { blob, filename } = await api.downloadBinary(auth, `/v1/parts/${part.artifactId}/export/${fmt}${q}`);
      downloadBlob(blob, filename);
      setLastMsg(`Exported ${filename}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const handleToggleOccVisibility = (occId: string) => {
    setOccurrences((prev) =>
      prev.map((o) => (o.occurrenceId === occId ? { ...o, visible: !o.visible } : o)),
    );
    setLastMsg(`Visibility toggled for ${occId} (BOM unchanged)`);
  };

  const handleAddOccurrence = async (partId: string, partRev: number) => {
    if (!asm) return;
    try {
      await api.addOccurrence(auth, asm.artifactId, { partId, partRev });
      await refreshProjectState(projectId, activePartId, asm.artifactId);
      setLastMsg(`Added occurrence ${partId}@r${partRev}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  // X32 ALWAYS pulls REAL outerLoop, innerLoops, thicknessMm, units directly from OCCT backend!
  const handleTriggerRoute = async (routeId: 'X26' | 'X27' | 'X32' | 'X33' | 'X34') => {
    if (!part) return;
    const baseEnv = {
      schemaVersion: '1.0',
      eventId: `evt-ui-${routeId}-${Date.now()}`,
      operationId: `op-ui-${Date.now()}`,
      projectId,
      occurredAt: new Date().toISOString(),
      testStub: true,
    };
    try {
      let env: unknown;
      if (routeId === 'X32') {
        const realLoops = await api.getFaceLoops(
          auth,
          part.artifactId,
          part.confirmedContourFaceRef || selectedFaceRef,
          part.rev || part.currentRev,
        );
        env = {
          ...baseEnv,
          source: { app: 'OpenSolid', artifactId: part.artifactId, rev: part.rev || part.currentRev },
          target: 'OpenLaser',
          kind: 'FaceLoops',
          payload: {
            outerLoop: realLoops.outerLoop,
            innerLoops: realLoops.innerLoops,
            thicknessMm: realLoops.thicknessMm,
            units: realLoops.units || 'mm',
            isPlanar: realLoops.isPlanar,
            contourHash: part.confirmedContourHash,
          },
        };
      } else if (routeId === 'X26') {
        env = { ...baseEnv, source: { app: 'OpenMath', artifactId: 'math_01', rev: 1 }, target: 'OpenSolid', kind: 'ParameterSet', payload: { parameter: 'length', value: 0.12, unit: 'm' } };
      } else if (routeId === 'X27') {
        env = { ...baseEnv, source: { app: 'OpenSolid', artifactId: part.artifactId, rev: part.currentRev }, target: 'OpenMath', kind: 'BodyMetrics', payload: { surfaceAreaMm2: part.metrics.surfaceAreaMm2, volumeMm3: part.metrics.volumeMm3, materialCode: part.materialCode, bodyVersion: part.currentRev } };
      } else if (routeId === 'X33') {
        env = { ...baseEnv, source: { app: 'OpenSolid', artifactId: part.artifactId, rev: part.currentRev }, target: 'OpenCad', kind: 'PartViews', payload: { views: ['front', 'top', 'right'], scale: '1:1', edgeRefs: [{ ref: 'f_base:edge:e_0', status: part.releaseBlocked ? 'SPLIT' : 'ACTIVE' }] } };
      } else {
        env = { ...baseEnv, source: { app: 'OpenSolid', artifactId: asm?.artifactId || part.artifactId, rev: asm?.currentRev || 1 }, target: 'OpenERP', kind: 'AssemblyBOM', payload: { lines: bomLines } };
      }
      await api.proposeTransfer(auth, env);
      await refreshProjectState(projectId, part.artifactId, activeAsmId);
      setLastMsg(`Proposed route ${routeId} (verified payload)`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const executeCommand = async (raw: string) => {
    const cmd = raw.trim().toLowerCase();
    setCmdInput('');
    if (!cmd) return;
    if (cmd.startsWith('height ') || cmd.startsWith('extrude ')) {
      const val = Number(cmd.split(/\s+/)[1].replace(',', '.'));
      const baseFeat = part?.snapshot?.features?.find((f) => f.kind === 'extrude');
      if (Number.isFinite(val) && val > 0 && baseFeat) {
        await updateFeatureHeight(baseFeat.featureId, val);
      }
    } else if (cmd === 'split' || cmd === 'split-face') {
      await handleSplitFace();
    } else if (cmd === 'confirm') {
      await handleConfirmContour();
    } else if (cmd === 'dxf' || cmd === 'step' || cmd === 'stl') {
      await handleExportFormat(cmd);
    } else if (cmd === 'demo' || cmd === 's01' || cmd.startsWith('rect')) {
      await api.seedDemo(auth, false, 'proj_opensolid_demo');
      await refreshProjectState('proj_opensolid_demo', 'part_plate_01', 'asm_plates_01');
      setLastMsg('Loaded SLD-S01 (48 000 mm³, 3 loops)');
    } else if (cmd === 'section') {
      setMode('section');
      if (asm) {
        const s = await api.getSection(auth, asm.artifactId, [0, 0, sectionZ], [0, 0, 1]);
        setSectionSummary(s);
      }
    } else if (cmd === 'sketch') {
      setMode('sketch');
    } else if (cmd === 'solid') {
      setMode('solid');
    } else if (cmd === 'bom') {
      setInspectorTab('bom');
    } else {
      setLastMsg(`Unknown command: ${cmd}`);
    }
  };

  const handleTreeKeyDown = (e: React.KeyboardEvent, idx: number, ids: string[]) => {
    if (e.key === 'ArrowDown' && idx < ids.length - 1) {
      e.preventDefault();
      setSelectedFeatureId(ids[idx + 1]);
    } else if (e.key === 'ArrowUp' && idx > 0) {
      e.preventDefault();
      setSelectedFeatureId(ids[idx - 1]);
    }
  };

  const allParts = artifacts.filter((a) => a.kind === 'part');
  const selectedFeature: FeatureItem | null =
    part?.snapshot?.features?.find((f) => f.featureId === selectedFeatureId) ||
    part?.snapshot?.features?.[0] ||
    null;

  const topFace = part?.metrics?.faces?.find((f) => f.isPlanar && f.normal[2] > 0.99);
  const volumeDisplay = useMemo(() => {
    const v = part?.metrics?.volumeMm3 ?? 0;
    const factor = units === 'cm' ? 0.001 : units === 'm' ? 1e-9 : 1;
    const dec = units === 'mm' ? 1 : 4;
    return `${formatLocaleNumber(v * factor, locale, dec)} ${units}³`;
  }, [part?.metrics?.volumeMm3, units, locale]);

  const featureIds = (part?.snapshot?.features || []).map((f) => f.featureId);

  return (
    <div className="os-shell" data-locale={locale}>
      {/* Top Bar */}
      <header className="os-topbar">
        <div className="os-brand">
          <div className="os-brand-mark" aria-hidden="true">OS</div>
          <div>
            <h1>OpenSolid</h1>
            <span className="os-brand-sub">{dict.appSubtitle} v1.1</span>
          </div>
        </div>

        <nav className="os-toolbar-group" aria-label="Workspace modes">
          <button className={`btn btn-sm ${mode === 'solid' ? 'btn-active' : ''}`} onClick={() => setMode('solid')}>
            <Box size={13} /> {dict.modeSolid}
          </button>
          <button className={`btn btn-sm ${mode === 'sketch' ? 'btn-active' : ''}`} onClick={() => setMode('sketch')}>
            <Layers size={13} /> {dict.modeSketch}
          </button>
          <button
            className={`btn btn-sm ${mode === 'section' ? 'btn-active' : ''}`}
            onClick={async () => {
              setMode('section');
              if (asm) {
                const s = await api.getSection(auth, asm.artifactId, [0, 0, sectionZ], [0, 0, 1]);
                setSectionSummary(s);
              }
            }}
          >
            <Scissors size={13} /> {dict.modeSection}
          </button>
        </nav>

        <div className="os-toolbar-group">
          <select
            className="select"
            aria-label="Active project"
            value={projectId}
            onChange={(e) => void refreshProjectState(e.target.value)}
          >
            {projects.map((p) => (
              <option key={p.projectId} value={p.projectId}>{p.name}</option>
            ))}
          </select>
          <button
            className="btn btn-sm"
            onClick={async () => {
              await api.seedDemo(auth, false, 'proj_opensolid_demo');
              await refreshProjectState('proj_opensolid_demo', 'part_plate_01', 'asm_plates_01');
            }}
          >
            {dict.btnNewDemo}
          </button>
          <button
            className="btn btn-sm"
            data-testid="new-empty-project-btn"
            onClick={() => void handleCreateEmptyProject()}
          >
            <FolderPlus size={12} /> {dict.btnEmptyProject}
          </button>
        </div>

        <div className="os-spacer" />

        <div className="os-toolbar-group">
          <select
            className="select"
            aria-label="Language"
            value={locale}
            onChange={(e) => setLocale(e.target.value as Locale)}
          >
            <option value="ru">RU — Русский</option>
            <option value="kk">KK — Қазақша</option>
            <option value="en">EN — English</option>
          </select>

          <select
            className="select"
            aria-label={dict.labelRole}
            value={role}
            onChange={(e) => setRole(e.target.value)}
          >
            <option value="admin">{dict.roleAdmin}</option>
            <option value="publisher">{dict.rolePublisher}</option>
            <option value="reviewer">{dict.roleReviewer}</option>
            <option value="editor">{dict.roleEditor}</option>
            <option value="commenter">{dict.roleCommenter}</option>
            <option value="reader">{dict.roleReader}</option>
            <option value="auditor">{dict.roleAuditor}</option>
          </select>

          <button
            className="btn btn-sm"
            onClick={async () => {
              if (!part) return;
              try {
                await api.createRevision(auth, part.artifactId, part.snapshot, part.currentRev, `ui-save-${Date.now()}`);
                await refreshProjectState(projectId, part.artifactId);
                setSaveLabel(dict.labelSaved);
              } catch (err) {
                handleProblem(err);
              }
            }}
          >
            <Save size={12} /> {dict.btnSave}
          </button>

          <button
            className="btn btn-sm"
            onClick={async () => {
              if (!projectId) return;
              try {
                const { blob, filename } = await api.downloadBinary(auth, `/v1/projects/${projectId}/export-package`);
                downloadBlob(blob, filename);
              } catch (err) {
                handleProblem(err);
              }
            }}
          >
            <Download size={12} /> {dict.btnExportPkg}
          </button>
        </div>
      </header>

      {/* Main 3-pane Workspace */}
      <main className="os-workspace">
        {/* Left: Accessible Object Tree */}
        <aside className="os-pane os-pane-left" aria-label={dict.treeTitle}>
          <div className="os-pane-header">
            <span>{dict.treeTitle}</span>
            <span className="os-mono">{part ? `r${part.currentRev}` : '—'}</span>
          </div>
          <div className="os-pane-scroll">
            {/* Project Parts Selector & Creator */}
            <div className="os-row" style={{ marginBottom: 6 }}>
              <input
                className="input"
                style={{ flex: 1, minWidth: 80 }}
                placeholder="New part name..."
                value={newPartTitle}
                onChange={(e) => setNewPartTitle(e.target.value)}
                aria-label="New part title"
              />
              <button className="btn btn-sm" data-testid="new-part-btn" onClick={() => void handleCreateNewPart([])}>
                <Plus size={11} /> Part
              </button>
            </div>
            {allParts.length > 0 && (
              <>
                <div className="os-tree-group-label">Parts ({allParts.length})</div>
                <ul className="os-tree" role="tree" aria-label="Project parts">
                  {allParts.map((ap) => (
                    <li
                      key={ap.artifactId}
                      role="treeitem"
                      tabIndex={0}
                      aria-selected={activePartId === ap.artifactId}
                      className="os-tree-item"
                      onClick={() => void refreshProjectState(projectId, ap.artifactId, activeAsmId)}
                    >
                      <span className="os-tree-label os-mono" style={{ fontSize: 11 }}>{ap.artifactId}</span>
                      <span className="badge badge-neutral">r{ap.currentRev}</span>
                    </li>
                  ))}
                </ul>
              </>
            )}

            {part && (
              <>
                <div className="os-tree-group-label">{dict.treeFeatures}</div>
                <ul className="os-tree" role="tree" aria-label={dict.treeFeatures}>
                  {(part.snapshot.features || []).map((feat, idx) => (
                    <li
                      key={feat.featureId}
                      role="treeitem"
                      tabIndex={0}
                      aria-selected={selectedFeatureId === feat.featureId}
                      className="os-tree-item"
                      onClick={() => setSelectedFeatureId(feat.featureId)}
                      onKeyDown={(e) => handleTreeKeyDown(e, idx, featureIds)}
                    >
                      <span className="os-tree-label os-mono">{feat.featureId}</span>
                      <span className={`badge ${feat.state === 'VALID' ? 'badge-ok' : 'badge-err'}`}>
                        {feat.state === 'VALID' ? <CheckCircle2 size={10} /> : <AlertTriangle size={10} />}
                        {feat.state}
                      </span>
                    </li>
                  ))}
                </ul>

                <div className="os-tree-group-label">{dict.treeFaces}</div>
                <ul className="os-tree" role="tree" aria-label={dict.treeFaces}>
                  {(part.metrics?.faces || []).slice(0, 8).map((f) => (
                    <li
                      key={f.topoRef.canonical}
                      role="treeitem"
                      tabIndex={0}
                      aria-selected={selectedFaceRef === f.topoRef.canonical}
                      className="os-tree-item"
                      onClick={() => setSelectedFaceRef(f.topoRef.canonical)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          setSelectedFaceRef(f.topoRef.canonical);
                        }
                      }}
                    >
                      <span className="os-tree-label os-mono" style={{ fontSize: 11 }}>{f.topoRef.localKey}</span>
                      <span className="badge badge-neutral">{f.loopCount} L</span>
                    </li>
                  ))}
                </ul>
              </>
            )}

            {occurrences.length > 0 && (
              <>
                <div className="os-tree-group-label">{dict.treeOccurrences}</div>
                <ul className="os-tree" role="tree" aria-label={dict.treeOccurrences}>
                  {occurrences.map((o) => (
                    <li key={o.occurrenceId} role="treeitem" aria-selected={false} className="os-tree-item">
                      <span className="os-tree-label os-mono" style={{ fontSize: 11, opacity: o.visible ? 1 : 0.5 }}>
                        {o.occurrenceId}
                      </span>
                      <span className={`badge ${o.partRev > 1 ? 'badge-warn' : 'badge-neutral'}`}>r{o.partRev}</span>
                    </li>
                  ))}
                </ul>
              </>
            )}

            <div style={{ marginTop: 14, padding: 8, fontSize: 10, color: 'var(--ink-muted)', borderTop: '1px solid var(--border)' }} data-testid="kk-glyphs">
              {dict.kkGlyphSample}
            </div>
          </div>
        </aside>

        {/* Center: Viewport / Arbitrary Sketch / Empty State + Keyboard Command Bar */}
        <section className="os-viewport-pane" aria-label="Primary CAD workspace">
          {errorBanner && (
            <div className="os-error-banner" role="alert">
              <div>
                <strong>{dict.errorCause}: {errorBanner.cause}</strong>
                <div>{dict.errorSafety}: {errorBanner.safety}</div>
                <div>{dict.errorNext}: {errorBanner.next}</div>
              </div>
              <button className="btn btn-sm" onClick={() => setErrorBanner(null)}>OK</button>
            </div>
          )}

          {mode === 'sketch' ? (
            <SketchEditor2D
              auth={auth}
              dict={dict}
              locale={locale}
              initialSketch={part?.snapshot?.sketches ? Object.values(part.snapshot.sketches)[0] : null}
              onApplyProfileToPart={(kind, prof, dist, sk) => void handleApplySketchProfile(kind, prof, dist, sk)}
              onError={handleProblem}
            />
          ) : !part ? (
            <div className="os-empty">
              <Box size={40} color="#1456b8" />
              <h2>{dict.emptyTitle}</h2>
              <p style={{ maxWidth: 420, color: 'var(--ink-secondary)' }}>{dict.emptyBody}</p>
              <div className="os-row">
                <button className="btn btn-primary" data-testid="empty-start-sketch-btn" onClick={() => setMode('sketch')}>
                  <Layers size={14} /> Open 2D Sketch Editor
                </button>
                <button
                  className="btn"
                  onClick={() => void handleCreateNewPart([])}
                >
                  {dict.emptyCta}
                </button>
              </div>
            </div>
          ) : (
            <div className="os-canvas-wrap">
              <div className="os-metrics-hud" data-testid="metrics-hud">
                <div className="os-metric">
                  <span className="os-metric-label">{dict.labelVolume}</span>
                  <span className="os-metric-val" data-testid="volume-value">{volumeDisplay}</span>
                </div>
                <div className="os-metric">
                  <span className="os-metric-label">{dict.labelLoops}</span>
                  <span className="os-metric-val" data-testid="loops-value">{topFace?.loopCount ?? 0}</span>
                </div>
                <div className="os-metric">
                  <span className="os-metric-label">{dict.labelSolids}</span>
                  <span className="os-metric-val">{part?.metrics?.solidCount ?? 0}</span>
                </div>
                {mode === 'section' && (
                  <label className="os-metric">
                    <span className="os-metric-label">Z = {sectionZ} mm</span>
                    <input
                      type="range"
                      min={0}
                      max={14}
                      step={0.5}
                      value={sectionZ}
                      onChange={async (e) => {
                        const z = Number(e.target.value);
                        setSectionZ(z);
                        if (asm) {
                          const s = await api.getSection(auth, asm.artifactId, [0, 0, z], [0, 0, 1]);
                          setSectionSummary(s);
                        }
                      }}
                    />
                  </label>
                )}
              </div>

              {mode === 'section' && sectionSummary && (
                <div
                  style={{
                    position: 'absolute',
                    bottom: 10,
                    left: 10,
                    background: 'rgba(255,255,255,0.95)',
                    border: '1px solid var(--border)',
                    borderRadius: 6,
                    padding: '6px 10px',
                    fontSize: 11,
                    zIndex: 5,
                  }}
                >
                  Section cuts: <strong>{sectionSummary.cutOccurrenceCount}</strong> • {formatLocaleNumber(sectionSummary.elapsedMs, locale, 1)} ms
                </div>
              )}

              <Viewport3D
                mesh={part?.mesh}
                selectedFaceRef={selectedFaceRef}
                onSelectFace={setSelectedFaceRef}
                sectionEnabled={mode === 'section'}
                sectionZ={sectionZ}
                highlightError={Boolean(part?.releaseBlocked)}
              />
            </div>
          )}

          {/* Keyboard-First Command Bar (UI-04) */}
          <form
            className="os-cmd-bar"
            onSubmit={(e) => {
              e.preventDefault();
              void executeCommand(cmdInput);
            }}
          >
            <label htmlFor="os-cmd" className="sr-only">{dict.cmdPlaceholder}</label>
            <input
              id="os-cmd"
              data-testid="cmd-input"
              className="os-cmd-input"
              placeholder={dict.cmdPlaceholder}
              value={cmdInput}
              onChange={(e) => setCmdInput(e.target.value)}
            />
            <button type="submit" className="btn btn-primary btn-sm">
              <Play size={12} /> {dict.btnRunCommand}
            </button>
          </form>
        </section>

        {/* Right: Tabbed Inspector */}
        <InspectorPanel
          tab={inspectorTab}
          onTabChange={setInspectorTab}
          dict={dict}
          locale={locale}
          artifact={part}
          allParts={allParts}
          selectedFeature={selectedFeature}
          selectedFaceRef={selectedFaceRef}
          occurrences={occurrences}
          bomLines={bomLines}
          transfers={transfers}
          auditLogs={auditLogs}
          revisions={revisions}
          conflicts={conflicts}
          onUpdateFeatureHeight={(fid, h) => void updateFeatureHeight(fid, h)}
          onPreviewFeatureHeight={(fid, h) => void previewFeatureHeight(fid, h)}
          onAddFeature={(feat) => void handleAddFeature(feat)}
          onDeleteFeature={(fid) => void handleDeleteFeature(fid)}
          onForkDraftRevision={() => void handleForkDraftRevision()}
          onSplitFace={() => void handleSplitFace()}
          onConfirmContour={() => void handleConfirmContour()}
          onOpenRebind={() => setRebindOpen(true)}
          onExportFormat={(fmt) => void handleExportFormat(fmt)}
          onToggleOccVisibility={handleToggleOccVisibility}
          onAddOccurrence={(pid, prev) => void handleAddOccurrence(pid, prev)}
          onTriggerRoute={(r) => void handleTriggerRoute(r)}
          onAcceptTransfer={async (tid) => {
            try {
              await api.acceptTransfer(auth, tid);
              await refreshProjectState(projectId, activePartId, activeAsmId);
            } catch (err) {
              handleProblem(err);
            }
          }}
          onTransitionStatus={async (st, reason) => {
            if (!part) return;
            try {
              await api.transitionStatus(auth, part.artifactId, st, reason);
              await refreshProjectState(projectId, part.artifactId, activeAsmId);
            } catch (err) {
              handleProblem(err);
            }
          }}
          onResolveConflict={async (cid, action, mergedSnapshot, expectedRev) => {
            try {
              await api.resolveConflict(
                auth,
                cid,
                action,
                mergedSnapshot,
                action === 'manual_merge' ? 'Manual merge confirmed from Inspector comparison' : undefined,
                expectedRev != null ? { expectedRev } : undefined,
              );
              await refreshProjectState(projectId, activePartId, activeAsmId);
            } catch (err) {
              handleProblem(err);
            }
          }}
          onExportAudit={async () => {
            try {
              const { blob, filename } = await api.downloadBinary(auth, '/v1/audit/export?fmt=json', 'GET');
              downloadBlob(blob, filename);
              await refreshProjectState(projectId, activePartId, activeAsmId);
            } catch (err) {
              handleProblem(err);
            }
          }}
          onRefreshAudit={() => void refreshProjectState(projectId, activePartId, activeAsmId)}
        />
      </main>

      {/* Bottom Status Bar */}
      <footer className="os-statusbar">
        <span><strong>{dict.labelSaveState}:</strong> {saveLabel || dict.labelAutosaved}</span>
        <span>
          <strong>{dict.labelUnits}:</strong>{' '}
          <select
            className="select"
            style={{ padding: '1px 4px', fontSize: 11 }}
            aria-label={dict.labelUnits}
            value={units}
            onChange={(e) => setUnits(e.target.value as 'mm' | 'cm' | 'm')}
          >
            <option value="mm">mm</option>
            <option value="cm">cm</option>
            <option value="m">m</option>
          </select>
        </span>
        <button
          className={`btn btn-sm ${offline ? 'btn-danger' : ''}`}
          data-testid="offline-toggle"
          onClick={() => setOffline((v) => !v)}
        >
          {offline ? <CloudOff size={11} /> : <Wifi size={11} />}
          {offline ? dict.syncStatusOffline : dict.syncStatusOnline}
        </button>
        <span className="os-mono" data-testid="outbox-count">
          {dict.labelOfflineQueue}: {outbox.length}
        </span>
        <span className="os-mono" data-testid="almaty-clock">
          {formatDateAlmaty(nowIso, locale)} (Asia/Almaty)
        </span>
        <span className="os-spacer" />
        <span style={{ color: 'var(--ink-muted)' }}>{lastMsg}</span>
      </footer>

      {rebindOpen && part?.rebuild?.diagnostics?.[0] && (
        <RebindModal
          diagnostic={part.rebuild.diagnostics[0]}
          availableFaces={part.metrics.faces.map((f) => f.topoRef)}
          dict={dict}
          onClose={() => setRebindOpen(false)}
          onConfirm={(fid, ref) => void handleRebindConfirm(fid, ref)}
        />
      )}
    </div>
  );
}
export default App;
