import { useState } from 'react';
import {
  AlertTriangle,
  ArrowRightLeft,
  CheckCircle2,
  Clock,
  Download,
  FileCode2,
  GitBranch,
  History,
  Layers,
  Lock,
  Plus,
  ShieldAlert,
  Trash2,
} from 'lucide-react';
import type { Dict, Locale } from '../i18n';
import { formatDateAlmaty, formatLocaleNumber } from '../i18n';
import type {
  ArtifactData,
  AuditItem,
  BomLine,
  FeatureItem,
  OccurrenceItem,
  TransferItem,
} from '../lib/types';

export type InspectorTab = 'props' | 'bom' | 'routes' | 'revs' | 'audit';

const IMMUTABLE_STATUSES = new Set(['in_review', 'approved', 'published', 'archived']);

interface InspectorPanelProps {
  tab: InspectorTab;
  onTabChange: (t: InspectorTab) => void;
  dict: Dict;
  locale: Locale;
  artifact: ArtifactData | null;
  allParts: ArtifactData[];
  selectedFeature: FeatureItem | null;
  selectedFaceRef: string | null;
  occurrences: OccurrenceItem[];
  bomLines: BomLine[];
  transfers: TransferItem[];
  auditLogs: AuditItem[];
  revisions: { rev: number; status: string; decisionSignature: string | null; releaseBlocked: boolean }[];
  conflicts: { conflictId: string; artifactId: string; baseRev: number; serverRev: number; status: string }[];
  onUpdateFeatureHeight: (featureId: string, heightMm: number) => void;
  onPreviewFeatureHeight: (featureId: string, heightMm: number) => void;
  onAddFeature: (feat: FeatureItem) => void;
  onDeleteFeature: (featureId: string) => void;
  onForkDraftRevision: () => void;
  onSplitFace: () => void;
  onConfirmContour: () => void;
  onOpenRebind: () => void;
  onExportFormat: (fmt: 'step' | 'stl' | 'dxf') => void;
  onToggleOccVisibility: (occId: string) => void;
  onAddOccurrence: (partId: string, partRev: number) => void;
  onTriggerRoute: (routeId: 'X26' | 'X27' | 'X32' | 'X33' | 'X34') => void;
  onAcceptTransfer: (transferId: string) => void;
  onTransitionStatus: (targetStatus: string, reason?: string) => void;
  onResolveConflict: (
    conflictId: string,
    action: 'save_copy' | 'manual_merge' | 'lww',
    mergedSnapshot?: unknown,
    expectedRev?: number,
  ) => void;
  onExportAudit: () => void;
  onRefreshAudit: () => void;
}

export function InspectorPanel(props: InspectorPanelProps) {
  const {
    tab,
    onTabChange,
    dict,
    locale,
    artifact,
    allParts,
    selectedFeature,
    selectedFaceRef,
    occurrences,
    bomLines,
    transfers,
    auditLogs,
    revisions,
    conflicts,
  } = props;

  const [heightInput, setHeightInput] = useState('12');
  const [rejectReason, setRejectReason] = useState('');

  // Arbitrary feature builder state
  const [newKind, setNewKind] = useState<'extrude' | 'cut' | 'fillet' | 'chamfer'>('cut');
  const [newProfKind, setNewProfKind] = useState<'rect' | 'circle'>('rect');
  const [newX, setNewX] = useState('40');
  const [newY, setNewY] = useState('20');
  const [newW, setNewW] = useState('10');
  const [newH, setNewH] = useState('10');
  const [newR, setNewR] = useState('5');
  const [newDist, setNewDist] = useState('10');
  const [newThrough, setNewThrough] = useState(true);

  // Add occurrence state
  const [occPartId, setOccPartId] = useState('');
  const [occPartRev, setOccPartRev] = useState('1');

  const faceInfo = artifact?.metrics?.faces?.find((f) => f.topoRef.canonical === selectedFaceRef);
  const contourValid =
    !artifact?.isStale &&
    !!artifact?.confirmedContourHash &&
    artifact.confirmedContourHash === artifact.geometryHash &&
    !artifact.releaseBlocked;
  const isImmutable = !!artifact && IMMUTABLE_STATUSES.has(artifact.status);

  const handleAddFeatureClick = () => {
    const feats = artifact?.snapshot?.features || [];
    const parentIds = feats.length > 0 ? [feats[feats.length - 1].featureId] : [];
    const fid = `f_${newKind}_${feats.length + 1}`;
    const dist = Number(newDist.replace(',', '.')) || 10;
    let parameters: Record<string, unknown> = {};
    if (newKind === 'extrude' || newKind === 'cut') {
      const profile =
        newProfKind === 'circle'
          ? { kind: 'circle', center: [Number(newX) || 0, Number(newY) || 0], radius: Number(newR) || 5 }
          : {
              kind: 'rect',
              x: Number(newX) || 0,
              y: Number(newY) || 0,
              width: Number(newW) || 10,
              height: Number(newH) || 10,
            };
      parameters =
        newKind === 'extrude'
          ? { profile, distance: dist }
          : { profile, throughAll: newThrough, ...(newThrough ? {} : { depth: dist }) };
    } else if (newKind === 'fillet') {
      parameters = { radius: Math.max(0.5, Number(newR) || 1) };
    } else if (newKind === 'chamfer') {
      const f = artifact?.metrics?.faces?.find((x) => x.topoRef.canonical === selectedFaceRef);
      parameters = {
        distance: Math.max(0.5, dist),
        targetFaceRef: f?.topoRef ?? { featureId: 'f_base', localKey: 'top', entityType: 'face' },
      };
    }
    props.onAddFeature({
      featureId: fid,
      kind: newKind,
      parentIds,
      sketchId: null,
      parameters,
      unit: 'mm',
      resultBodyId: null,
      state: 'VALID',
    });
  };

  return (
    <aside className="os-pane os-pane-right" aria-label="Properties and diagnostics inspector">
      <div className="os-tabs" role="tablist" aria-label="Inspector sections">
        {(
          [
            ['props', dict.tabProps],
            ['bom', dict.tabBom],
            ['routes', dict.tabRoutes],
            ['revs', dict.tabRevs],
            ['audit', dict.tabAudit],
          ] as [InspectorTab, string][]
        ).map(([id, label]) => (
          <button
            key={id}
            role="tab"
            id={`tab-${id}`}
            aria-selected={tab === id}
            className="os-tab"
            onClick={() => onTabChange(id)}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="os-pane-scroll" role="tabpanel" aria-labelledby={`tab-${tab}`}>
        {tab === 'props' && (
          <>
            {isImmutable && (
              <div className="os-section" style={{ borderColor: 'var(--warn)', background: 'var(--warn-bg)' }}>
                <div className="os-section-title" style={{ color: 'var(--warn)' }}>
                  <span className="os-row"><Lock size={13} /> Immutable rev {artifact?.rev ?? artifact?.currentRev} ({artifact?.status})</span>
                </div>
                <button className="btn btn-primary btn-sm" onClick={props.onForkDraftRevision}>
                  + New Draft Revision
                </button>
              </div>
            )}

            {artifact?.releaseBlocked && (
              <div className="os-section" style={{ borderColor: 'var(--err)', background: 'var(--err-bg)' }}>
                <div className="os-section-title" style={{ color: 'var(--err)' }}>
                  <span className="os-row"><ShieldAlert size={14} /> {dict.releaseBlocked}</span>
                </div>
                <p style={{ margin: '0 0 8px', fontSize: 11 }}>{dict.rebindBody}</p>
                <button className="btn btn-danger btn-sm" onClick={props.onOpenRebind}>
                  {dict.btnRebind}
                </button>
              </div>
            )}

            <div className="os-section">
              <div className="os-section-title">
                <span className="os-row"><Layers size={13} /> {dict.labelStatus}</span>
                <span className={`badge ${contourValid ? 'badge-ok' : 'badge-warn'}`}>
                  {contourValid ? <CheckCircle2 size={11} /> : <AlertTriangle size={11} />}
                  {contourValid ? dict.contourConfirmed : dict.contourUnconfirmed}
                </span>
              </div>
              <div className="os-kv-grid">
                <span className="os-kv-key">artifactId</span>
                <span className="os-mono">{artifact?.artifactId ?? '—'}</span>
                <span className="os-kv-key">{dict.bomRev}</span>
                <span className="os-mono">rev {artifact?.rev ?? artifact?.currentRev ?? '—'} ({artifact?.status ?? '—'})</span>
                <span className="os-kv-key">{dict.labelVolume}</span>
                <span className="os-mono">
                  {formatLocaleNumber(artifact?.metrics?.volumeMm3 ?? 0, locale, 1)} mm³
                </span>
                <span className="os-kv-key">{dict.labelSurface}</span>
                <span className="os-mono">
                  {formatLocaleNumber(artifact?.metrics?.surfaceAreaMm2 ?? 0, locale, 1)} mm²
                </span>
                <span className="os-kv-key">{dict.labelSolids}</span>
                <span className="os-mono">{artifact?.metrics?.solidCount ?? 0}</span>
              </div>
              {artifact?.confirmedContourData && (
                <div style={{ marginTop: 6, fontSize: 10, color: 'var(--ok)' }}>
                  Verified: {artifact.confirmedContourData.thicknessMm} mm • {artifact.confirmedContourData.loopCount} loops ({artifact.confirmedContourData.units})
                </div>
              )}
            </div>

            {selectedFeature && (
              <div className="os-section">
                <div className="os-section-title">
                  <span>Feature (TZ Schema)</span>
                  <div className="os-row">
                    <span className={`badge ${selectedFeature.state === 'VALID' ? 'badge-ok' : 'badge-err'}`}>
                      {selectedFeature.state}
                    </span>
                    <button
                      className="btn btn-sm"
                      style={{ padding: '1px 4px' }}
                      disabled={isImmutable}
                      aria-label={`Delete feature ${selectedFeature.featureId}`}
                      onClick={() => props.onDeleteFeature(selectedFeature.featureId)}
                    >
                      <Trash2 size={10} />
                    </button>
                  </div>
                </div>
                <div className="os-kv-grid">
                  <span className="os-kv-key">featureId</span>
                  <span className="os-mono">{selectedFeature.featureId}</span>
                  <span className="os-kv-key">kind</span>
                  <span className="os-mono">{selectedFeature.kind}</span>
                  <span className="os-kv-key">parentIds</span>
                  <span className="os-mono">{selectedFeature.parentIds.join(', ') || '[]'}</span>
                  <span className="os-kv-key">sketchId</span>
                  <span className="os-mono">{selectedFeature.sketchId ?? 'null'}</span>
                  <span className="os-kv-key">unit</span>
                  <span className="os-mono">{selectedFeature.unit}</span>
                  <span className="os-kv-key">resultBodyId</span>
                  <span className="os-mono">{selectedFeature.resultBodyId ?? 'null'}</span>
                </div>

                {selectedFeature.kind === 'extrude' && (
                  <div className="os-row" style={{ marginTop: 8 }}>
                    <label className="os-kv-key" htmlFor="feat-height-inp">distance (mm)</label>
                    <input
                      id="feat-height-inp"
                      className="input input-mono"
                      style={{ width: 64 }}
                      value={heightInput}
                      onChange={(e) => setHeightInput(e.target.value)}
                    />
                    <button
                      className="btn btn-sm"
                      onClick={() => {
                        const val = Number(heightInput.replace(',', '.'));
                        if (Number.isFinite(val) && val > 0) props.onPreviewFeatureHeight(selectedFeature.featureId, val);
                      }}
                    >
                      Preview
                    </button>
                    <button
                      className="btn btn-primary btn-sm"
                      onClick={() => {
                        const val = Number(heightInput.replace(',', '.'));
                        if (Number.isFinite(val) && val > 0) props.onUpdateFeatureHeight(selectedFeature.featureId, val);
                      }}
                    >
                      {dict.btnRebuild}
                    </button>
                  </div>
                )}
              </div>
            )}

            {/* Arbitrary 3D Feature Builder */}
            {artifact?.kind === 'part' && (
              <div className="os-section">
                <div className="os-section-title"><span>+ Add 3D Feature</span></div>
                <div className="os-row" style={{ marginBottom: 4 }}>
                  <select className="select" value={newKind} onChange={(e) => setNewKind(e.target.value as 'extrude' | 'cut' | 'fillet' | 'chamfer')} aria-label="New feature kind">
                    <option value="extrude">extrude</option>
                    <option value="cut">cut</option>
                    <option value="fillet">fillet</option>
                    <option value="chamfer">chamfer</option>
                  </select>
                  {(newKind === 'extrude' || newKind === 'cut') && (
                    <select className="select" value={newProfKind} onChange={(e) => setNewProfKind(e.target.value as 'rect' | 'circle')} aria-label="Profile shape">
                      <option value="rect">rect</option>
                      <option value="circle">circle</option>
                    </select>
                  )}
                </div>
                {(newKind === 'extrude' || newKind === 'cut') && (
                  <div className="os-row" style={{ marginBottom: 4 }}>
                    <input className="input input-mono" style={{ width: 44 }} value={newX} onChange={(e) => setNewX(e.target.value)} placeholder="X" aria-label="Profile X" />
                    <input className="input input-mono" style={{ width: 44 }} value={newY} onChange={(e) => setNewY(e.target.value)} placeholder="Y" aria-label="Profile Y" />
                    {newProfKind === 'rect' ? (
                      <>
                        <input className="input input-mono" style={{ width: 44 }} value={newW} onChange={(e) => setNewW(e.target.value)} placeholder="W" aria-label="Profile W" />
                        <input className="input input-mono" style={{ width: 44 }} value={newH} onChange={(e) => setNewH(e.target.value)} placeholder="H" aria-label="Profile H" />
                      </>
                    ) : (
                      <input className="input input-mono" style={{ width: 52 }} value={newR} onChange={(e) => setNewR(e.target.value)} placeholder="R" aria-label="Profile radius" />
                    )}
                  </div>
                )}
                <div className="os-row">
                  {newKind === 'fillet' ? (
                    <input className="input input-mono" style={{ width: 54 }} value={newR} onChange={(e) => setNewR(e.target.value)} placeholder="R mm" aria-label="Fillet radius" />
                  ) : (
                    <input className="input input-mono" style={{ width: 54 }} value={newDist} onChange={(e) => setNewDist(e.target.value)} placeholder="mm" aria-label="Feature distance" />
                  )}
                  {newKind === 'cut' && (
                    <label style={{ fontSize: 11 }}><input type="checkbox" checked={newThrough} onChange={(e) => setNewThrough(e.target.checked)} /> Through</label>
                  )}
                  <button className="btn btn-primary btn-sm" disabled={isImmutable} onClick={handleAddFeatureClick}>
                    <Plus size={12} /> Add
                  </button>
                </div>
              </div>
            )}

            <div className="os-section">
              <div className="os-section-title">
                <span>{dict.treeFaces}</span>
                {faceInfo && (
                  <span className={`badge ${faceInfo.isPlanar ? 'badge-ok' : 'badge-warn'}`}>
                    {faceInfo.isPlanar ? 'PLANAR' : 'CURVED'}
                  </span>
                )}
              </div>
              <div className="os-kv-grid">
                <span className="os-kv-key">TopoRef</span>
                <span className="os-mono" style={{ fontSize: 10 }}>{selectedFaceRef ?? '—'}</span>
                <span className="os-kv-key">{dict.labelLoops}</span>
                <span className="os-mono">{faceInfo?.loopCount ?? '—'}</span>
                <span className="os-kv-key">{dict.labelSurface}</span>
                <span className="os-mono">
                  {faceInfo ? `${formatLocaleNumber(faceInfo.areaMm2, locale, 1)} mm²` : '—'}
                </span>
              </div>
              <div className="os-row" style={{ marginTop: 8 }}>
                <button className="btn btn-primary btn-sm" onClick={props.onConfirmContour}>
                  <CheckCircle2 size={12} /> {dict.btnConfirmContour}
                </button>
                <button className="btn btn-sm" disabled={isImmutable} onClick={props.onSplitFace}>
                  {dict.btnSplitFace}
                </button>
              </div>
            </div>

            <div className="os-section">
              <div className="os-section-title"><span className="os-row"><FileCode2 size={13} /> STEP / STL / DXF</span></div>
              <div className="os-row">
                <button className="btn btn-sm" onClick={() => props.onExportFormat('step')}>
                  <Download size={12} /> {dict.btnExportStep}
                </button>
                <button className="btn btn-sm" onClick={() => props.onExportFormat('stl')}>
                  <Download size={12} /> {dict.btnExportStl}
                </button>
                <button className="btn btn-sm" onClick={() => props.onExportFormat('dxf')}>
                  <Download size={12} /> {dict.btnExportDxf}
                </button>
              </div>
            </div>
          </>
        )}

        {tab === 'bom' && (
          <div className="os-section">
            <div className="os-section-title"><span>SLD-F06 / SLD-S02</span></div>
            <p style={{ margin: '0 0 8px', fontSize: 11, color: 'var(--ink-muted)' }}>{dict.bomNote}</p>
            <table className="os-table">
              <thead>
                <tr>
                  <th>{dict.bomArticle}</th>
                  <th>{dict.bomMaterial}</th>
                  <th>{dict.bomRev}</th>
                  <th>{dict.bomQty}</th>
                  <th>{dict.bomMass}</th>
                  <th>{dict.bomHidden}</th>
                </tr>
              </thead>
              <tbody>
                {bomLines.map((ln) => (
                  <tr key={`${ln.article}-${ln.materialCode}-${ln.partRev}`}>
                    <td className="os-mono">{ln.article}</td>
                    <td>{ln.materialCode}</td>
                    <td className="os-mono">r{ln.partRev}</td>
                    <td className="os-mono"><strong>{ln.quantity}</strong></td>
                    <td className="os-mono">{formatLocaleNumber(ln.totalMassKg, locale, 3)}</td>
                    <td className="os-mono">{ln.hiddenCount}</td>
                  </tr>
                ))}
              </tbody>
            </table>

            <div style={{ marginTop: 10 }}>
              <div className="os-section-title">+ Add Occurrence</div>
              <div className="os-row" style={{ marginBottom: 6 }}>
                <select className="select" value={occPartId || allParts[0]?.artifactId || ''} onChange={(e) => setOccPartId(e.target.value)} aria-label="Part to add">
                  {allParts.map((p) => (
                    <option key={p.artifactId} value={p.artifactId}>{p.artifactId} (r{p.currentRev})</option>
                  ))}
                </select>
                <input className="input input-mono" style={{ width: 42 }} value={occPartRev} onChange={(e) => setOccPartRev(e.target.value)} aria-label="Part revision" />
                <button
                  className="btn btn-primary btn-sm"
                  onClick={() => {
                    const pid = occPartId || allParts[0]?.artifactId;
                    if (pid) props.onAddOccurrence(pid, Math.max(1, Number(occPartRev) || 1));
                  }}
                >
                  <Plus size={11} /> Add
                </button>
              </div>
              <div className="os-section-title">{dict.treeOccurrences}</div>
              {occurrences.map((o) => (
                <div key={o.occurrenceId} className="os-row" style={{ justifyContent: 'space-between', padding: '3px 0' }}>
                  <span className="os-mono" style={{ fontSize: 11 }}>
                    {o.occurrenceId}: {o.partId}@r{o.partRev}
                  </span>
                  <button className="btn btn-sm" onClick={() => props.onToggleOccVisibility(o.occurrenceId)}>
                    {o.visible ? 'Hide' : 'Show'}
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}

        {tab === 'routes' && (
          <>
            <div className="os-section">
              <div className="os-section-title"><span className="os-row"><ArrowRightLeft size={13} /> X26 — X34 (PKG-02)</span></div>
              <div className="os-row">
                {(['X26', 'X27', 'X32', 'X33', 'X34'] as const).map((rid) => (
                  <button key={rid} className="btn btn-sm" onClick={() => props.onTriggerRoute(rid)}>
                    {rid}
                  </button>
                ))}
              </div>
            </div>
            {transfers.map((tr) => (
              <div key={tr.transferId} className="os-section">
                <div className="os-section-title">
                  <span className="os-mono">{tr.routeId}: {tr.source.app} → {tr.target}</span>
                  <span className={`badge ${tr.status === 'accepted' ? 'badge-ok' : 'badge-warn'}`}>
                    {tr.status} {tr.testStub ? '• STUB' : ''}
                  </span>
                </div>
                <div style={{ fontSize: 10, color: 'var(--ink-muted)' }}>
                  <Clock size={10} /> {formatDateAlmaty(tr.occurredAt, locale)} (Asia/Almaty)
                </div>
                {tr.status === 'proposed' && (
                  <button
                    className="btn btn-primary btn-sm"
                    style={{ marginTop: 6 }}
                    onClick={() => props.onAcceptTransfer(tr.transferId)}
                  >
                    Accept
                  </button>
                )}
              </div>
            ))}
          </>
        )}

        {tab === 'revs' && (
          <>
            <div className="os-section">
              <div className="os-section-title"><span className="os-row"><GitBranch size={13} /> REV-01</span></div>
              <div className="os-row" style={{ marginBottom: 6 }}>
                <button className="btn btn-sm" onClick={() => props.onTransitionStatus('in_review')}>→ In Review</button>
                <button className="btn btn-sm" onClick={() => props.onTransitionStatus('approved')}>→ Approve</button>
                <button className="btn btn-primary btn-sm" onClick={() => props.onTransitionStatus('published')}>→ Publish</button>
                <button className="btn btn-sm" onClick={() => props.onTransitionStatus('archived')}>→ Archive</button>
              </div>
              <div className="os-row">
                <input
                  className="input"
                  style={{ flex: 1 }}
                  placeholder="Rejection reason..."
                  value={rejectReason}
                  onChange={(e) => setRejectReason(e.target.value)}
                />
                <button
                  className="btn btn-danger btn-sm"
                  onClick={() => props.onTransitionStatus('draft', rejectReason || 'Returned for changes')}
                >
                  Reject
                </button>
              </div>
            </div>
            <div className="os-section">
              <div className="os-section-title">
                <span>Revisions</span>
                <button className="btn btn-sm" onClick={props.onForkDraftRevision}>+ Draft Rev</button>
              </div>
              {revisions.map((r) => (
                <div key={r.rev} className="os-row" style={{ justifyContent: 'space-between', padding: '3px 0' }}>
                  <span className="os-mono">rev {r.rev} — {r.status}</span>
                  {r.decisionSignature && (
                    <span className="badge badge-ok"><Lock size={10} /> signed</span>
                  )}
                </div>
              ))}
            </div>
            <div className="os-section">
              <div className="os-section-title">{dict.conflictTitle}</div>
              <p style={{ margin: '0 0 6px', fontSize: 10, color: 'var(--ink-muted)' }}>{dict.lwwForbiddenNote}</p>
              {conflicts.length === 0 ? (
                <span style={{ fontSize: 11, color: 'var(--ink-muted)' }}>No open conflicts</span>
              ) : (
                conflicts.map((c) => (
                  <div key={c.conflictId} style={{ padding: '4px 0', borderTop: '1px solid var(--border)' }}>
                    <div className="os-mono" style={{ fontSize: 11 }}>{c.conflictId} ({c.status})</div>
                    <div className="os-mono" style={{ fontSize: 10, color: 'var(--ink-muted)' }}>
                      base rev {c.baseRev} vs server rev {c.serverRev}
                    </div>
                    {c.status === 'open' && (
                      <div className="os-row" style={{ marginTop: 4, flexWrap: 'wrap', gap: 4 }}>
                        <button className="btn btn-sm" onClick={() => props.onResolveConflict(c.conflictId, 'save_copy')}>
                          Save Copy
                        </button>
                        {props.artifact && (
                          <button
                            className="btn btn-primary btn-sm"
                            onClick={() => props.onResolveConflict(c.conflictId, 'manual_merge', props.artifact?.snapshot, c.serverRev)}
                          >
                            Manual Merge (rev {c.serverRev})
                          </button>
                        )}
                        <button className="btn btn-danger btn-sm" onClick={() => props.onResolveConflict(c.conflictId, 'lww')}>
                          Test LWW Guard
                        </button>
                      </div>
                    )}
                  </div>
                ))
              )}
            </div>
          </>
        )}

        {tab === 'audit' && (
          <div className="os-section">
            <div className="os-section-title">
              <span className="os-row"><History size={13} /> SEC-04</span>
              <div className="os-row">
                <button className="btn btn-sm" onClick={props.onRefreshAudit}>↻</button>
                <button className="btn btn-sm" onClick={props.onExportAudit}>
                  <Download size={11} /> {dict.btnExportAudit}
                </button>
              </div>
            </div>
            {auditLogs.slice(0, 25).map((a) => (
              <div key={a.id} style={{ borderBottom: '1px solid var(--border)', padding: '5px 0', fontSize: 11 }}>
                <div className="os-row" style={{ justifyContent: 'space-between' }}>
                  <strong className="os-mono">{a.action}</strong>
                  <span className={`badge ${a.outcome === 'ok' ? 'badge-ok' : 'badge-err'}`}>{a.outcome}</span>
                </div>
                <div style={{ color: 'var(--ink-muted)', fontSize: 10 }}>
                  {a.actorId} ({a.actorRole}) • {formatDateAlmaty(a.occurredAt, locale)}
                </div>
                <div className="os-mono" style={{ fontSize: 9, color: 'var(--ink-muted)' }}>
                  trace: {a.traceId}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </aside>
  );
}
