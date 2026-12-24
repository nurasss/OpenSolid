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
  ShieldAlert,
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

interface InspectorPanelProps {
  tab: InspectorTab;
  onTabChange: (t: InspectorTab) => void;
  dict: Dict;
  locale: Locale;
  artifact: ArtifactData | null;
  selectedFeature: FeatureItem | null;
  selectedFaceRef: string | null;
  occurrences: OccurrenceItem[];
  bomLines: BomLine[];
  transfers: TransferItem[];
  auditLogs: AuditItem[];
  revisions: { rev: number; status: string; decisionSignature: string | null; releaseBlocked: boolean }[];
  conflicts: { conflictId: string; artifactId: string; baseRev: number; serverRev: number; status: string }[];
  onUpdateFeatureHeight: (featureId: string, heightMm: number) => void;
  onSplitFace: () => void;
  onConfirmContour: () => void;
  onOpenRebind: () => void;
  onExportFormat: (fmt: 'step' | 'stl' | 'dxf') => void;
  onToggleOccVisibility: (occId: string) => void;
  onTriggerRoute: (routeId: 'X26' | 'X27' | 'X32' | 'X33' | 'X34') => void;
  onAcceptTransfer: (transferId: string) => void;
  onTransitionStatus: (targetStatus: string, reason?: string) => void;
  onResolveConflict: (conflictId: string, action: 'save_copy' | 'lww') => void;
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

  const faceInfo = artifact?.metrics?.faces?.find((f) => f.topoRef.canonical === selectedFaceRef);
  const contourValid =
    !!artifact?.confirmedContourHash &&
    artifact.confirmedContourHash === artifact.geometryHash &&
    !artifact.releaseBlocked;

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
                <span className="os-mono">rev {artifact?.currentRev ?? '—'} ({artifact?.status ?? '—'})</span>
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
            </div>

            {selectedFeature && (
              <div className="os-section">
                <div className="os-section-title">
                  <span>Feature (TZ Schema)</span>
                  <span className={`badge ${selectedFeature.state === 'VALID' ? 'badge-ok' : 'badge-err'}`}>
                    {selectedFeature.state}
                  </span>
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
                      style={{ width: 68 }}
                      value={heightInput}
                      onChange={(e) => setHeightInput(e.target.value)}
                    />
                    <button
                      className="btn btn-primary btn-sm"
                      onClick={() => {
                        const val = Number(heightInput.replace(',', '.'));
                        if (Number.isFinite(val) && val > 0) {
                          props.onUpdateFeatureHeight(selectedFeature.featureId, val);
                        }
                      }}
                    >
                      {dict.btnRebuild}
                    </button>
                  </div>
                )}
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
                <button className="btn btn-sm" onClick={props.onSplitFace}>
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
              <div className="os-section-title">{dict.treeOccurrences}</div>
              {occurrences.map((o) => (
                <div key={o.occurrenceId} className="os-row" style={{ justifyContent: 'space-between', padding: '3px 0' }}>
                  <span className="os-mono" style={{ fontSize: 11 }}>
                    {o.occurrenceId} (r{o.partRev})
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
              <div className="os-section-title">Revisions</div>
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
                    {c.status === 'open' && (
                      <div className="os-row" style={{ marginTop: 4 }}>
                        <button className="btn btn-sm" onClick={() => props.onResolveConflict(c.conflictId, 'save_copy')}>
                          Save Copy
                        </button>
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
