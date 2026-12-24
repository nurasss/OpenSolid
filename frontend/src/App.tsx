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
  TopoRef,
  TransferItem,
} from './lib/types';
import { InspectorPanel, type InspectorTab } from './components/InspectorPanel';
import { RebindModal } from './components/RebindModal';
import { SketchEditor2D } from './components/SketchEditor2D';
import { Viewport3D } from './components/Viewport3D';

type Mode = 'solid' | 'sketch' | 'assembly' | 'section';

const OUTBOX_KEY = 'opensolid_offline_outbox_v1';

function loadOutbox(): OutboxEntry[] {
  try {
    return JSON.parse(localStorage.getItem(OUTBOX_KEY) || '[]') as OutboxEntry[];
  } catch {
    return [];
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

  const [projectId, setProjectId] = useState<string>('proj_opensolid_demo');
  const [emptyMode, setEmptyMode] = useState<boolean>(false);
  const [part, setPart] = useState<ArtifactData | null>(null);
  const [asm, setAsm] = useState<ArtifactData | null>(null);
  const [selectedFeatureId, setSelectedFeatureId] = useState<string | null>('f_base');
  const [selectedFaceRef, setSelectedFaceRef] = useState<string | null>(null);
  const [occurrences, setOccurrences] = useState<OccurrenceItem[]>([]);
  const [bomLines, setBomLines] = useState<BomLine[]>([]);
  const [transfers, setTransfers] = useState<TransferItem[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditItem[]>([]);
  const [revisions, setRevisions] = useState<{ rev: number; status: string; decisionSignature: string | null; releaseBlocked: boolean }[]>([]);
  const [conflicts, setConflicts] = useState<{ conflictId: string; artifactId: string; baseRev: number; serverRev: number; status: string }[]>([]);
  const [sectionSummary, setSectionSummary] = useState<{ cutOccurrenceCount: number; elapsedMs: number; totalAreaMm2: number } | null>(null);
  const [sectionZ, setSectionZ] = useState<number>(5);

  const [cmdInput, setCmdInput] = useState<string>('');
  const [lastMsg, setLastMsg] = useState<string>('');
  const [errorBanner, setErrorBanner] = useState<{ cause: string; safety: string; next: string } | null>(null);
  const [rebindOpen, setRebindOpen] = useState<boolean>(false);

  const [offline, setOffline] = useState<boolean>(false);
  const [outbox, setOutbox] = useState<OutboxEntry[]>(loadOutbox);
  const [saveLabel, setSaveLabel] = useState<string>('');
  const [nowIso, setNowIso] = useState<string>(new Date().toISOString());

  const dict = DICTS[locale];
  const auth: ApiAuth = useMemo(
    () => ({ orgId: 'org_local', userId: 'usr_local_admin', role, canExport: role !== 'reader' }),
    [role],
  );

  // Persist offline outbox across restarts (TZ p. 9)
  useEffect(() => {
    try {
      localStorage.setItem(OUTBOX_KEY, JSON.stringify(outbox));
    } catch {
      // ignore storage quota in private mode
    }
  }, [outbox]);

  // Live Asia/Almaty clock tick
  useEffect(() => {
    const t = setInterval(() => setNowIso(new Date().toISOString()), 15000);
    return () => clearInterval(t);
  }, []);

  // Autosave indicator interval (<= 30s per OPS-11)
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

  const refreshAll = useCallback(async (pid = projectId) => {
    try {
      setErrorBanner(null);
      await api.seedDemo(auth, false, pid);
      const [pData, aData, bData, tData, rData, cData] = await Promise.all([
        api.getArtifact(auth, 'part_plate_01'),
        api.getArtifact(auth, 'asm_plates_01'),
        api.getBom(auth, 'asm_plates_01'),
        api.listTransfers(auth),
        api.listRevisions(auth, 'part_plate_01'),
        api.listConflicts(auth),
      ]);
      setPart(pData);
      setAsm(aData);
      setOccurrences(aData.snapshot.occurrences || []);
      setBomLines(bData.lines);
      setTransfers(tData);
      setRevisions(rData);
      setConflicts(cData);
      setEmptyMode(false);
      if (pData.metrics?.faces?.length) {
        const top = pData.metrics.faces.find((f) => f.isPlanar && f.normal[2] > 0.99);
        setSelectedFaceRef((prev) => prev ?? (top ? top.topoRef.canonical : pData.metrics.faces[0].topoRef.canonical));
      }
      if (role === 'admin' || role === 'auditor') {
        const logs = await api.listAudit(auth);
        setAuditLogs(logs);
      }
      setSaveLabel(dict.labelSaved);
    } catch (err) {
      handleProblem(err);
    }
  }, [auth, projectId, role, dict.labelSaved, handleProblem]);

  useEffect(() => {
    void refreshAll('proj_opensolid_demo');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const queueOrRun = useCallback(
    async (path: string, body: unknown, fn: () => Promise<void>) => {
      if (offline) {
        const entry: OutboxEntry = {
          id: `obx-${Date.now()}`,
          method: 'POST',
          path,
          body,
          idempotencyKey: `idem-${Date.now()}`,
          attempts: 0,
          nextRetryAt: Date.now() + 5000,
          status: 'pending',
        };
        setOutbox((prev) => [...prev, entry]);
        setLastMsg(`${dict.labelOfflineQueue}: +1 (${path})`);
        return;
      }
      await fn();
    },
    [offline, dict.labelOfflineQueue],
  );

  // Flush outbox with exponential backoff capped at 5 minutes; stop on 403!
  const flushOutbox = useCallback(async () => {
    if (offline || outbox.length === 0) return;
    const remaining: OutboxEntry[] = [];
    for (const item of outbox) {
      if (item.status === 'stopped_403') {
        remaining.push(item);
        continue;
      }
      try {
        await api.rebuildPart(auth, 'part_plate_01', (item.body as { features?: unknown[] }).features || []);
      } catch (err) {
        if (err instanceof ApiProblemError && err.problem.status === 403) {
          remaining.push({ ...item, status: 'stopped_403', lastError: '403 Forbidden — stopped' });
        } else {
          const backoffMs = Math.min(300000, 5000 * 2 ** item.attempts);
          remaining.push({
            ...item,
            attempts: item.attempts + 1,
            nextRetryAt: Date.now() + backoffMs,
            lastError: err instanceof Error ? err.message : 'Network error',
          });
        }
      }
    }
    setOutbox(remaining);
    if (remaining.length === 0) await refreshAll();
  }, [offline, outbox, auth, refreshAll]);

  useEffect(() => {
    if (!offline && outbox.some((i) => i.status === 'pending')) {
      void flushOutbox();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [offline]);

  const updateFeatureHeight = useCallback(
    async (featureId: string, heightMm: number) => {
      if (!part?.snapshot.features) return;
      const updated = part.snapshot.features.map((f) =>
        f.featureId === featureId ? { ...f, parameters: { ...f.parameters, distance: heightMm } } : f,
      );
      await queueOrRun('/v1/parts/part_plate_01/rebuild', { features: updated }, async () => {
        try {
          await api.rebuildPart(auth, part.artifactId, updated);
          await refreshAll();
          setLastMsg(`Rebuilt ${featureId} -> ${heightMm} mm`);
        } catch (err) {
          handleProblem(err);
        }
      });
    },
    [part, auth, queueOrRun, refreshAll, handleProblem],
  );

  const handleSplitFace = useCallback(async () => {
    if (!part?.snapshot.features) return;
    const feats = [...part.snapshot.features];
    const hasSplit = feats.some((f) => f.featureId === 'f_split_n01');
    if (hasSplit) return;
    const lastId = feats[feats.length - 1].featureId;
    const topRef = { featureId: 'f_base', localKey: 'top', entityType: 'face' };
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
      await api.rebuildPart(auth, part.artifactId, feats);
      await refreshAll();
      setRebindOpen(true);
    } catch (err) {
      handleProblem(err);
    }
  }, [part, auth, refreshAll, handleProblem]);

  const handleRebindConfirm = async (featureId: string, faceRef: TopoRef) => {
    if (!part) return;
    try {
      await api.rebindPart(auth, part.artifactId, featureId, faceRef);
      setRebindOpen(false);
      await refreshAll();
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
      await refreshAll();
      setLastMsg(`${dict.contourConfirmed}: ${res.loops.loopCount} loops`);
    } catch (err) {
      handleProblem(err);
    }
  }, [part, selectedFaceRef, auth, refreshAll, dict.contourConfirmed, handleProblem]);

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
    // Notice: BOM is intentionally NOT filtered by visibility (SLD-F06 / SLD-S02)!
    setLastMsg(`Visibility toggled for ${occId} (BOM unchanged)`);
  };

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
    const envelopes: Record<string, unknown> = {
      X26: { ...baseEnv, source: { app: 'OpenMath', artifactId: 'math_01', rev: 1 }, target: 'OpenSolid', kind: 'ParameterSet', payload: { parameter: 'length', value: 0.12, unit: 'm' } },
      X27: { ...baseEnv, source: { app: 'OpenSolid', artifactId: part.artifactId, rev: part.currentRev }, target: 'OpenMath', kind: 'BodyMetrics', payload: { surfaceAreaMm2: part.metrics.surfaceAreaMm2, volumeMm3: part.metrics.volumeMm3, materialCode: part.materialCode, bodyVersion: part.currentRev } },
      X32: { ...baseEnv, source: { app: 'OpenSolid', artifactId: part.artifactId, rev: part.currentRev }, target: 'OpenLaser', kind: 'FaceLoops', payload: { outerLoop: [[0, 0], [100, 0], [100, 50], [0, 50]], innerLoops: [[[20, 20], [30, 20], [30, 30], [20, 30]], [[70, 20], [80, 20], [80, 30], [70, 30]]], thicknessMm: 10, isPlanar: true, contourHash: part.confirmedContourHash } },
      X33: { ...baseEnv, source: { app: 'OpenSolid', artifactId: part.artifactId, rev: part.currentRev }, target: 'OpenCad', kind: 'PartViews', payload: { views: ['front', 'top', 'right'], scale: '1:1', edgeRefs: [{ ref: 'f_base:edge:e_0', status: part.releaseBlocked ? 'SPLIT' : 'ACTIVE' }] } },
      X34: { ...baseEnv, source: { app: 'OpenSolid', artifactId: asm?.artifactId || 'asm_plates_01', rev: 1 }, target: 'OpenERP', kind: 'AssemblyBOM', payload: { lines: bomLines } },
    };
    try {
      await api.proposeTransfer(auth, envelopes[routeId]);
      await refreshAll();
      setLastMsg(`Proposed route ${routeId}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  // Keyboard command bar supporting full SLD-S01 / S03 / N01 workflow via keyboard (UI-04)
  const executeCommand = async (raw: string) => {
    const cmd = raw.trim().toLowerCase();
    setCmdInput('');
    if (!cmd) return;
    if (cmd.startsWith('height ') || cmd.startsWith('extrude ')) {
      const val = Number(cmd.split(/\s+/)[1].replace(',', '.'));
      if (Number.isFinite(val) && val > 0) {
        await updateFeatureHeight('f_base', val);
      }
    } else if (cmd === 'split' || cmd === 'split-face') {
      await handleSplitFace();
    } else if (cmd === 'confirm') {
      await handleConfirmContour();
    } else if (cmd === 'dxf' || cmd === 'step' || cmd === 'stl') {
      await handleExportFormat(cmd);
    } else if (cmd === 'demo' || cmd === 's01' || cmd.startsWith('rect')) {
      await refreshAll('proj_opensolid_demo');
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
            <span className="os-brand-sub">{dict.appSubtitle}</span>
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
          <button className="btn btn-sm" onClick={() => { setProjectId('proj_opensolid_demo'); void refreshAll('proj_opensolid_demo'); }}>
            {dict.btnNewDemo}
          </button>
          <button className="btn btn-sm" onClick={() => setEmptyMode(true)}>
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
                await refreshAll();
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
            {!emptyMode && part && (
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
                  {(part.metrics.faces || []).slice(0, 8).map((f) => (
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

        {/* Center: Viewport / Sketch / Empty State + Keyboard Command Bar */}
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

          {emptyMode ? (
            <div className="os-empty">
              <Box size={40} color="#1456b8" />
              <h2>{dict.emptyTitle}</h2>
              <p style={{ maxWidth: 420, color: 'var(--ink-secondary)' }}>{dict.emptyBody}</p>
              <button
                className="btn btn-primary"
                onClick={() => {
                  setProjectId('proj_opensolid_demo');
                  void refreshAll('proj_opensolid_demo');
                }}
              >
                {dict.emptyCta}
              </button>
            </div>
          ) : mode === 'sketch' ? (
            <SketchEditor2D auth={auth} dict={dict} locale={locale} />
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
                      max={12}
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
          selectedFeature={selectedFeature}
          selectedFaceRef={selectedFaceRef}
          occurrences={occurrences}
          bomLines={bomLines}
          transfers={transfers}
          auditLogs={auditLogs}
          revisions={revisions}
          conflicts={conflicts}
          onUpdateFeatureHeight={(fid, h) => void updateFeatureHeight(fid, h)}
          onSplitFace={() => void handleSplitFace()}
          onConfirmContour={() => void handleConfirmContour()}
          onOpenRebind={() => setRebindOpen(true)}
          onExportFormat={(fmt) => void handleExportFormat(fmt)}
          onToggleOccVisibility={handleToggleOccVisibility}
          onTriggerRoute={(r) => void handleTriggerRoute(r)}
          onAcceptTransfer={async (tid) => {
            try {
              await api.acceptTransfer(auth, tid);
              await refreshAll();
            } catch (err) {
              handleProblem(err);
            }
          }}
          onTransitionStatus={async (st, reason) => {
            if (!part) return;
            try {
              await api.transitionStatus(auth, part.artifactId, st, reason);
              await refreshAll();
            } catch (err) {
              handleProblem(err);
            }
          }}
          onResolveConflict={async (cid, action) => {
            try {
              await api.resolveConflict(auth, cid, action);
              await refreshAll();
            } catch (err) {
              handleProblem(err);
            }
          }}
          onExportAudit={async () => {
            try {
              const { blob, filename } = await api.downloadBinary(auth, '/v1/audit/export?fmt=json', 'GET');
              downloadBlob(blob, filename);
              await refreshAll();
            } catch (err) {
              handleProblem(err);
            }
          }}
          onRefreshAudit={() => void refreshAll()}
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
