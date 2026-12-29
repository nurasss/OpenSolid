import { useState, type ReactNode } from 'react';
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
import { faceText, formatDateAlmaty, formatLocaleNumber } from '../i18n';
import { confirmedFace, contourIsCurrent, type LengthUnit } from '../lib/faceSelection';
import type {
  ArtifactData,
  AuditItem,
  BomLine,
  FaceSummary,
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
  units: LengthUnit;
  pickedFace: FaceSummary | null;
  hintFace: FaceSummary | null;
  occurrences: OccurrenceItem[];
  bomLines: BomLine[];
  transfers: TransferItem[];
  auditLogs: AuditItem[];
  revisions: { rev: number; status: string; decisionSignature: string | null; releaseBlocked: boolean; imported?: boolean }[];
  conflictPanel: ReactNode;
  onUpdateFeatureHeight: (featureId: string, heightMm: number) => void;
  onPreviewFeatureHeight: (featureId: string, heightMm: number) => void;
  onAddFeature: (feat: FeatureItem) => void;
  onDeleteFeature: (featureId: string) => void;
  onForkDraftRevision: () => void;
  onSplitFace: () => void;
  onConfirmContour: () => void;
  onOpenRebind: () => void;
  /** What can be done with the last rebind, if anything */
  rebindStep: 'undo' | 'redo' | null;
  onRebindStep: () => void;
  onExportFormat: (fmt: 'step' | 'stl' | 'dxf') => void;
  onToggleOccVisibility: (occId: string) => void;
  onAddOccurrence: (partId: string, partRev: number) => void;
  onTriggerRoute: (routeId: 'X26' | 'X27' | 'X32' | 'X33' | 'X34') => void;
  onAcceptTransfer: (transferId: string) => void;
  onTransitionStatus: (targetStatus: string, reason?: string) => void;
  onExportAudit: () => void;
  onRefreshAudit: () => void;
}

function DistanceRow({
  ui, feature, rebuildLabel, onPreview, onRebuild }: {
  ui: Dict['ui'];
  feature: FeatureItem;
  rebuildLabel: string;
  onPreview: (featureId: string, heightMm: number) => void;
  onRebuild: (featureId: string, heightMm: number) => void;
}) {
  const [value, setValue] = useState(String(feature.parameters.distance ?? ''));
  const send = (action: (featureId: string, heightMm: number) => void) => {
    const mm = Number(value.replace(',', '.'));
    if (Number.isFinite(mm) && mm > 0) action(feature.featureId, mm);
  };
  return (
    <div className="os-row" style={{ marginTop: 8 }}>
      <label className="os-kv-key" htmlFor="feat-height-inp">{ui.heightMm}</label>
      <input
        id="feat-height-inp"
        className="input input-mono"
        style={{ width: 64 }}
        value={value}
        onChange={(e) => setValue(e.target.value)}
      />
      <button className="btn btn-sm" onClick={() => send(onPreview)}>{ui.preview}</button>
      <button className="btn btn-primary btn-sm" onClick={() => send(onRebuild)}>{rebuildLabel}</button>
    </div>
  );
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
    units,
    pickedFace,
    hintFace,
    occurrences,
    bomLines,
    transfers,
    auditLogs,
    revisions,
  } = props;
  const ui = dict.ui;
  const kindName = (kind: string) => ui.kinds[kind] ?? kind;
  const stateName = (state: string | undefined) => (state ? (ui.states[state] ?? state) : '—');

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

  const faceInfo = pickedFace ?? hintFace;
  const contourValid = contourIsCurrent(artifact);
  const dxfFace = pickedFace ?? confirmedFace(artifact);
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
      if (!pickedFace) return; // the button is disabled then
      parameters = { distance: Math.max(0.5, dist), targetFaceRef: pickedFace.topoRef };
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
    <aside className="os-pane os-pane-right" aria-label={ui.inspector}>
      <div className="os-tabs" role="tablist" aria-label={ui.inspectorSections}>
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
                  <span className="os-row"><Lock size={13} /> {ui.immutable} {artifact?.rev ?? artifact?.currentRev} ({stateName(artifact?.status)})</span>
                </div>
                <button className="btn btn-primary btn-sm" onClick={props.onForkDraftRevision}>
                  {ui.newDraft}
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

            {props.rebindStep && (
              <div className="os-section">
                <button className="btn btn-sm" data-testid={`rebind-${props.rebindStep}`} onClick={props.onRebindStep}>
                  {props.rebindStep === 'undo' ? ui.rebindUndo : ui.rebindRedo}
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
                <span className="os-mono">rev {artifact?.rev ?? artifact?.currentRev ?? '—'} ({stateName(artifact?.status)})</span>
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
                  <span className="os-mono">{artifact.confirmedContourFaceRef}</span> • {artifact.confirmedContourData.thicknessMm} mm • {dict.labelLoops}: {artifact.confirmedContourData.loopCount}
                </div>
              )}
            </div>

            {selectedFeature && (
              <div className="os-section">
                <div className="os-section-title">
                  <span>{ui.featureTitle}</span>
                  <div className="os-row">
                    <span className={`badge ${selectedFeature.state === 'VALID' ? 'badge-ok' : 'badge-err'}`}>
                      {stateName(selectedFeature.state)}
                    </span>
                    <button
                      className="btn btn-sm"
                      style={{ padding: '1px 4px' }}
                      disabled={isImmutable}
                      aria-label={`${ui.deleteFeature} ${selectedFeature.featureId}`}
                      onClick={() => props.onDeleteFeature(selectedFeature.featureId)}
                    >
                      <Trash2 size={10} />
                    </button>
                  </div>
                </div>
                <div className="os-kv-grid">
                  <span className="os-kv-key">featureId</span>
                  <span className="os-mono">{selectedFeature.featureId}</span>
                  <span className="os-kv-key">{ui.kind}</span>
                  <span>{kindName(selectedFeature.kind)}</span>
                  <span className="os-kv-key">parentIds</span>
                  <span className="os-mono">{selectedFeature.parentIds.join(', ') || '[]'}</span>
                  <span className="os-kv-key">sketchId</span>
                  <span className="os-mono">{selectedFeature.sketchId ?? 'null'}</span>
                  <span className="os-kv-key">{ui.unit}</span>
                  <span className="os-mono">{selectedFeature.unit}</span>
                  <span className="os-kv-key">resultBodyId</span>
                  <span className="os-mono">{selectedFeature.resultBodyId ?? 'null'}</span>
                </div>

                {selectedFeature.kind === 'extrude' && (
                  <DistanceRow
                    ui={ui}
                    // A new field for every operation, part and revision: unfinished input never follows the selection
                    key={`${artifact?.artifactId}:${artifact?.currentRev}:${selectedFeature.featureId}:${selectedFeature.parameters.distance}`}
                    feature={selectedFeature}
                    rebuildLabel={dict.btnRebuild}
                    onPreview={props.onPreviewFeatureHeight}
                    onRebuild={props.onUpdateFeatureHeight}
                  />
                )}
              </div>
            )}

            {/* Arbitrary 3D Feature Builder */}
            {artifact?.kind === 'part' && (
              <div className="os-section">
                <div className="os-section-title"><span>{ui.addFeature}</span></div>
                <div className="os-row" style={{ marginBottom: 4 }}>
                  <select className="select" value={newKind} onChange={(e) => setNewKind(e.target.value as 'extrude' | 'cut' | 'fillet' | 'chamfer')} aria-label={ui.newKind}>
                    <option value="extrude">{kindName('extrude')}</option>
                    <option value="cut">{kindName('cut')}</option>
                    <option value="fillet">{kindName('fillet')}</option>
                    <option value="chamfer">{kindName('chamfer')}</option>
                  </select>
                  {(newKind === 'extrude' || newKind === 'cut') && (
                    <select className="select" value={newProfKind} onChange={(e) => setNewProfKind(e.target.value as 'rect' | 'circle')} aria-label={ui.profileShape}>
                      <option value="rect">{kindName('rect')}</option>
                      <option value="circle">{kindName('circle')}</option>
                    </select>
                  )}
                </div>
                {(newKind === 'extrude' || newKind === 'cut') && (
                  <div className="os-row" style={{ marginBottom: 4 }}>
                    <input className="input input-mono" style={{ width: 44 }} value={newX} onChange={(e) => setNewX(e.target.value)} placeholder="X" aria-label={ui.profileX} />
                    <input className="input input-mono" style={{ width: 44 }} value={newY} onChange={(e) => setNewY(e.target.value)} placeholder="Y" aria-label={ui.profileY} />
                    {newProfKind === 'rect' ? (
                      <>
                        <input className="input input-mono" style={{ width: 44 }} value={newW} onChange={(e) => setNewW(e.target.value)} placeholder="W" aria-label={ui.profileW} />
                        <input className="input input-mono" style={{ width: 44 }} value={newH} onChange={(e) => setNewH(e.target.value)} placeholder="H" aria-label={ui.profileH} />
                      </>
                    ) : (
                      <input className="input input-mono" style={{ width: 52 }} value={newR} onChange={(e) => setNewR(e.target.value)} placeholder="R" aria-label={ui.profileR} />
                    )}
                  </div>
                )}
                <div className="os-row">
                  {newKind === 'fillet' ? (
                    <input className="input input-mono" style={{ width: 54 }} value={newR} onChange={(e) => setNewR(e.target.value)} placeholder="R mm" aria-label={ui.filletRadius} />
                  ) : (
                    <input className="input input-mono" style={{ width: 54 }} value={newDist} onChange={(e) => setNewDist(e.target.value)} placeholder="mm" aria-label={ui.featureDistance} />
                  )}
                  {newKind === 'cut' && (
                    <label style={{ fontSize: 11 }}><input type="checkbox" checked={newThrough} onChange={(e) => setNewThrough(e.target.checked)} /> {ui.through}</label>
                  )}
                  <button className="btn btn-primary btn-sm" disabled={isImmutable || (newKind === 'chamfer' && !pickedFace)} title={newKind === 'chamfer' && !pickedFace ? dict.face.pickFirst : undefined} onClick={handleAddFeatureClick}>
                    <Plus size={12} /> {ui.add}
                  </button>
                </div>
              </div>
            )}

            <div className="os-section">
              <div className="os-section-title">
                <span>{dict.treeFaces}</span>
                {faceInfo && (
                  <span className={`badge ${faceInfo.isPlanar ? 'badge-ok' : 'badge-warn'}`}>
                    {faceInfo.isPlanar ? ui.planar : ui.curved}
                  </span>
                )}
              </div>
              <p data-testid="face-choice" style={{ margin: '0 0 6px', fontSize: 11, fontWeight: pickedFace ? 600 : 400, color: pickedFace ? 'var(--ok)' : 'var(--warn)' }}>
                {pickedFace ? dict.face.picked : `${dict.face.notPicked}. ${dict.face.pickFirst}`}
              </p>
              <div className="os-kv-grid" style={pickedFace ? undefined : { opacity: 0.6 }}>
                <span className="os-kv-key">TopoRef</span>
                <span className="os-mono" style={{ fontSize: 10 }}>{faceInfo?.topoRef.canonical ?? '—'}</span>
                <span className="os-kv-key">{dict.face.operation}</span>
                <span className="os-mono">
                  {faceInfo
                    ? `${faceInfo.topoRef.featureId} (${kindName(artifact?.snapshot.features?.find((f) => f.featureId === faceInfo.topoRef.featureId)?.kind ?? '?')})`
                    : '—'}
                </span>
                <span className="os-kv-key">{dict.face.position}</span>
                <span className="os-mono">{faceInfo ? faceText(faceInfo, units, locale, dict) : '—'}</span>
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
              <p data-testid="dxf-face" className="os-mono" style={{ margin: '6px 0 0', fontSize: 10 }}>
                DXF: {dxfFace ? `${dxfFace.topoRef.canonical}, ${faceText(dxfFace, units, locale, dict)} (${pickedFace ? dict.face.picked : dict.face.byContour})` : dict.face.notPicked}
              </p>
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
              <div className="os-section-title">{ui.addOccurrence}</div>
              <div className="os-row" style={{ marginBottom: 6 }}>
                <select className="select" value={occPartId || allParts[0]?.artifactId || ''} onChange={(e) => setOccPartId(e.target.value)} aria-label={ui.partToAdd}>
                  {allParts.map((p) => (
                    <option key={p.artifactId} value={p.artifactId}>{p.artifactId} (r{p.currentRev})</option>
                  ))}
                </select>
                <input className="input input-mono" style={{ width: 42 }} value={occPartRev} onChange={(e) => setOccPartRev(e.target.value)} aria-label={ui.partRevision} />
                <button
                  className="btn btn-primary btn-sm"
                  onClick={() => {
                    const pid = occPartId || allParts[0]?.artifactId;
                    if (pid) props.onAddOccurrence(pid, Math.max(1, Number(occPartRev) || 1));
                  }}
                >
                  <Plus size={11} /> {ui.add}
                </button>
              </div>
              <div className="os-section-title">{dict.treeOccurrences}</div>
              {occurrences.map((o) => (
                <div key={o.occurrenceId} className="os-row" style={{ justifyContent: 'space-between', padding: '3px 0' }}>
                  <span className="os-mono" style={{ fontSize: 11 }}>
                    {o.occurrenceId}: {o.partId}@r{o.partRev}
                  </span>
                  <button className="btn btn-sm" onClick={() => props.onToggleOccVisibility(o.occurrenceId)}>
                    {o.visible ? ui.hide : ui.show}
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
                    {stateName(tr.status)} {tr.testStub ? `• ${ui.stub}` : ''}
                  </span>
                </div>
                <div style={{ fontSize: 10, color: 'var(--ink-muted)' }}>
                  <Clock size={10} /> {formatDateAlmaty(tr.occurredAt, locale)} (UTC+5)
                </div>
                {tr.routeId === 'X26' && typeof tr.payload?.proposedValueMm === 'number' && (
                  <div style={{ fontSize: 11 }} data-testid="x26-proposal">
                    {String(tr.payload.parameter)} = {formatLocaleNumber(tr.payload.proposedValueMm, locale)} mm. {ui.enterByHand}
                  </div>
                )}
                {tr.status === 'proposed' && (
                  <button
                    className="btn btn-primary btn-sm"
                    style={{ marginTop: 6 }}
                    onClick={() => props.onAcceptTransfer(tr.transferId)}
                  >
                    {ui.accept}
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
                <button className="btn btn-sm" onClick={() => props.onTransitionStatus('in_review')}>{ui.toReview}</button>
                <button className="btn btn-sm" onClick={() => props.onTransitionStatus('approved')}>{ui.approve}</button>
                <button className="btn btn-primary btn-sm" onClick={() => props.onTransitionStatus('published')}>{ui.publish}</button>
                <button className="btn btn-sm" onClick={() => props.onTransitionStatus('archived')}>{ui.archive}</button>
              </div>
              <div className="os-row">
                <input
                  className="input"
                  style={{ flex: 1 }}
                  placeholder={ui.rejectPlaceholder}
                  value={rejectReason}
                  onChange={(e) => setRejectReason(e.target.value)}
                />
                <button
                  className="btn btn-danger btn-sm"
                  onClick={() => props.onTransitionStatus('draft', rejectReason || ui.returned)}
                >
                  {ui.reject}
                </button>
              </div>
            </div>
            <div className="os-section">
              <div className="os-section-title">
                <span>{ui.revisions}</span>
                <button className="btn btn-sm" onClick={props.onForkDraftRevision}>{ui.draftRev}</button>
              </div>
              {revisions.map((r) => (
                <div key={r.rev} className="os-row" style={{ justifyContent: 'space-between', padding: '3px 0' }}>
                  <span className="os-mono">rev {r.rev} — {stateName(r.status)}</span>
                  {r.imported && <span className="badge badge-warn" data-testid="rev-imported">{ui.imported}</span>}
                  {r.decisionSignature && (
                    <span className="badge badge-ok"><Lock size={10} /> {ui.signed}</span>
                  )}
                </div>
              ))}
            </div>
            {props.conflictPanel}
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
                  <span className={`badge ${a.outcome === 'ok' ? 'badge-ok' : 'badge-err'}`}>{stateName(a.outcome)}</span>
                </div>
                <div style={{ color: 'var(--ink-muted)', fontSize: 10 }}>
                  {a.actorId} ({a.actorRole}) • {formatDateAlmaty(a.occurredAt, locale)}
                </div>
                <div className="os-mono" style={{ fontSize: 9, color: 'var(--ink-muted)' }}>
                  <span className="os-mono">{a.traceId}</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </aside>
  );
}
