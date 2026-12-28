import { useEffect, useState } from 'react';
import { loadDraft, saveDraft } from '../lib/drafts';
import { diskTakes } from '../lib/queueMirror';
import { AlertTriangle, CheckCircle2, Plus, Trash2 } from 'lucide-react';
import { api, type ApiAuth } from '../lib/api';
import type { Dict, Locale } from '../i18n';
import { formatLocaleNumber } from '../i18n';
import type {
  SketchCircle,
  SketchConstraintItem,
  SketchDoc,
  SketchLine,
  SketchPoint,
  SketchProfile,
} from '../lib/types';

interface SketchEditor2DProps {
  auth: ApiAuth;
  dict: Dict;
  locale: Locale;
  initialSketch?: SketchDoc | null;
  /** What the unsent sketch belongs to: the part it was opened for */
  draftKey: string;
  onApplyProfileToPart: (
    kind: 'extrude' | 'cut',
    profile: SketchProfile,
    distanceMm: number,
    sketchDoc: SketchDoc,
  ) => void;
  onError: (err: unknown) => void;
}

const RECT_PRESET = (): SketchDoc => ({
  id: 'sk_custom',
  points: {
    p0: { id: 'p0', x: 0, y: 0, fixed: true },
    p1: { id: 'p1', x: 100, y: 0, fixed: false },
    p2: { id: 'p2', x: 100, y: 50, fixed: false },
    p3: { id: 'p3', x: 0, y: 50, fixed: false },
  },
  lines: {
    l0: { id: 'l0', p1: 'p0', p2: 'p1' },
    l1: { id: 'l1', p1: 'p1', p2: 'p2' },
    l2: { id: 'l2', p1: 'p2', p2: 'p3' },
    l3: { id: 'l3', p1: 'p3', p2: 'p0' },
  },
  circles: {},
  constraints: [
    { id: 'c_h0', kind: 'horizontal', entityIds: ['l0'], value: null, unit: 'mm' },
    { id: 'c_p1', kind: 'perpendicular', entityIds: ['l0', 'l1'], value: null, unit: 'mm' },
    { id: 'c_p2', kind: 'perpendicular', entityIds: ['l1', 'l2'], value: null, unit: 'mm' },
    { id: 'c_p3', kind: 'perpendicular', entityIds: ['l2', 'l3'], value: null, unit: 'mm' },
    { id: 'c_w', kind: 'length', entityIds: ['l0'], value: 100, unit: 'mm' },
    { id: 'c_h', kind: 'length', entityIds: ['l1'], value: 50, unit: 'mm' },
  ],
});

const L_PRESET = (): SketchDoc => ({
  id: 'sk_l_bracket',
  points: {
    p0: { id: 'p0', x: 0, y: 0, fixed: true },
    p1: { id: 'p1', x: 80, y: 0, fixed: false },
    p2: { id: 'p2', x: 80, y: 20, fixed: false },
    p3: { id: 'p3', x: 20, y: 20, fixed: false },
    p4: { id: 'p4', x: 20, y: 60, fixed: false },
    p5: { id: 'p5', x: 0, y: 60, fixed: false },
  },
  lines: {
    l0: { id: 'l0', p1: 'p0', p2: 'p1' },
    l1: { id: 'l1', p1: 'p1', p2: 'p2' },
    l2: { id: 'l2', p1: 'p2', p2: 'p3' },
    l3: { id: 'l3', p1: 'p3', p2: 'p4' },
    l4: { id: 'l4', p1: 'p4', p2: 'p5' },
    l5: { id: 'l5', p1: 'p5', p2: 'p0' },
  },
  circles: {},
  constraints: [
    { id: 'c_h0', kind: 'horizontal', entityIds: ['l0'], value: null, unit: 'mm' },
    { id: 'c_v1', kind: 'vertical', entityIds: ['l1'], value: null, unit: 'mm' },
    { id: 'c_h2', kind: 'horizontal', entityIds: ['l2'], value: null, unit: 'mm' },
    { id: 'c_v3', kind: 'vertical', entityIds: ['l3'], value: null, unit: 'mm' },
    { id: 'c_h4', kind: 'horizontal', entityIds: ['l4'], value: null, unit: 'mm' },
    { id: 'c_v5', kind: 'vertical', entityIds: ['l5'], value: null, unit: 'mm' },
    { id: 'c_l0', kind: 'length', entityIds: ['l0'], value: 80, unit: 'mm' },
    { id: 'c_l1', kind: 'length', entityIds: ['l1'], value: 20, unit: 'mm' },
    { id: 'c_l4', kind: 'length', entityIds: ['l4'], value: 20, unit: 'mm' },
    { id: 'c_l5', kind: 'length', entityIds: ['l5'], value: 60, unit: 'mm' },
  ],
});

const CIRCLE_PRESET = (): SketchDoc => ({
  id: 'sk_circle',
  points: { c0: { id: 'c0', x: 50, y: 25, fixed: true } },
  lines: {},
  circles: { circ0: { id: 'circ0', center: 'c0', radius: 15 } },
  constraints: [{ id: 'c_d0', kind: 'diameter', entityIds: ['circ0'], value: 30, unit: 'mm' }],
});

export function SketchEditor2D({
  auth,
  dict,
  locale,
  initialSketch,
  draftKey,
  onApplyProfileToPart,
  onError,
}: SketchEditor2DProps) {
  // The unsent sketch comes back after the editor, or the window, was closed; not over a newer saved sketch
  const [start] = useState(() => {
    const saved = initialSketch ?? RECT_PRESET();
    const base = JSON.stringify(initialSketch ?? null);
    const draft = loadDraft<{ base: string; doc: SketchDoc }>(auth, 'sketch', draftKey);
    return { base, doc: draft?.base === base ? draft.doc : saved };
  });
  const [doc, setDoc] = useState<SketchDoc>(start.doc);
  const [unstored, setUnstored] = useState(false);
  useEffect(() => {
    if (doc === start.doc) return;
    let outdated = false;
    const draft = { base: start.base, doc };
    if (!saveDraft(auth, 'sketch', draftKey, draft)) setUnstored(true);
    else void diskTakes(draft).then((taken) => outdated || setUnstored(!taken));
    return () => {
      outdated = true;
    };
  }, [doc]); // eslint-disable-line react-hooks/exhaustive-deps
  const [status, setStatus] = useState<string>('READY');
  const [dof, setDof] = useState<number>(0);
  const [conflicts, setConflicts] = useState<string[]>([]);
  const [profiles, setProfiles] = useState<SketchProfile[]>([]);
  const [message, setMessage] = useState<string>('');
  const [extrudeDist, setExtrudeDist] = useState<string>('10');

  // Add entity controls
  const [ptX, setPtX] = useState<string>('100');
  const [ptY, setPtY] = useState<string>('40');
  const [ptFixed, setPtFixed] = useState<boolean>(false);
  const [lnP1, setLnP1] = useState<string>('');
  const [lnP2, setLnP2] = useState<string>('');
  const [circCenter, setCircCenter] = useState<string>('');
  const [circR, setCircR] = useState<string>('10');

  // Add constraint controls
  const [conKind, setConKind] = useState<SketchConstraintItem['kind']>('length');
  const [conE1, setConE1] = useState<string>('');
  const [conE2, setConE2] = useState<string>('');
  const [conVal, setConVal] = useState<string>('100');
  const [conUnit, setConUnit] = useState<string>('mm');

  const ptIds = Object.keys(doc.points);
  const lnIds = Object.keys(doc.lines);
  const circIds = Object.keys(doc.circles);
  const allEntityIds = [...lnIds, ...circIds, ...ptIds];

  const solveNow = async (targetDoc: SketchDoc = doc) => {
    try {
      const res = await api.solveSketch(auth, {
        ...targetDoc,
        lastValidSnapshot: {
          points: doc.points,
          lines: doc.lines,
          circles: doc.circles,
        },
      });
      setStatus(res.status);
      setDof(res.dof);
      setConflicts(res.conflictingConstraintIds);
      setMessage(res.message);
      setProfiles(res.profiles || []);
      if (res.status !== 'CONFLICT') {
        setDoc({ ...targetDoc, points: res.points, lines: res.lines, circles: res.circles });
      }
    } catch (err) {
      onError(err);
    }
  };

  const addPoint = () => {
    const x = Number(ptX.replace(',', '.'));
    const y = Number(ptY.replace(',', '.'));
    if (!Number.isFinite(x) || !Number.isFinite(y)) return;
    const id = `p${Object.keys(doc.points).length}_${Math.floor(Math.random() * 90 + 10)}`;
    const nextPt: SketchPoint = { id, x, y, fixed: ptFixed };
    setDoc((d) => ({ ...d, points: { ...d.points, [id]: nextPt } }));
  };

  const addLine = () => {
    const p1 = lnP1 || ptIds[0];
    const p2 = lnP2 || ptIds[1];
    if (!p1 || !p2 || p1 === p2) return;
    const id = `l${Object.keys(doc.lines).length}_${Math.floor(Math.random() * 90 + 10)}`;
    const nextLn: SketchLine = { id, p1, p2 };
    setDoc((d) => ({ ...d, lines: { ...d.lines, [id]: nextLn } }));
  };

  const addCircle = () => {
    const center = circCenter || ptIds[0];
    const radius = Number(circR.replace(',', '.'));
    if (!center || !Number.isFinite(radius) || radius <= 0) return;
    const id = `circ${Object.keys(doc.circles).length}_${Math.floor(Math.random() * 90 + 10)}`;
    const nextC: SketchCircle = { id, center, radius };
    setDoc((d) => ({ ...d, circles: { ...d.circles, [id]: nextC } }));
  };

  const addConstraint = () => {
    const e1 = conE1 || allEntityIds[0];
    if (!e1) return;
    const needsTwo = ['coincident', 'perpendicular', 'parallel', 'equal_length', 'angle'].includes(conKind);
    const entityIds = needsTwo && conE2 ? [e1, conE2] : [e1];
    const needsValue = ['length', 'distance', 'radius', 'diameter', 'angle'].includes(conKind);
    const value = needsValue ? Number(conVal.replace(',', '.')) : null;
    const id = `c_${conKind}_${doc.constraints.length + 1}`;
    const nextC: SketchConstraintItem = { id, kind: conKind, entityIds, value, unit: conUnit };
    setDoc((d) => ({ ...d, constraints: [...d.constraints, nextC] }));
  };

  const handleSvgClick = (ev: React.MouseEvent<SVGSVGElement>) => {
    const svg = ev.currentTarget;
    const rect = svg.getBoundingClientRect();
    const vb = svg.viewBox.baseVal;
    const x = vb.x + ((ev.clientX - rect.left) / rect.width) * vb.width;
    const ySvg = vb.y + ((ev.clientY - rect.top) / rect.height) * vb.height;
    const y = Math.round((80 - ySvg) * 10) / 10;
    const xr = Math.round(x * 10) / 10;
    setPtX(String(xr));
    setPtY(String(y));
  };

  // Compute dynamic SVG viewBox bounding all points & circles cleanly
  const xs: number[] = [0, 100];
  const ys: number[] = [0, 60];
  Object.values(doc.points).forEach((p) => {
    xs.push(p.x);
    ys.push(p.y);
  });
  Object.values(doc.circles).forEach((c) => {
    const cp = doc.points[c.center];
    if (cp) {
      xs.push(cp.x - c.radius, cp.x + c.radius);
      ys.push(cp.y - c.radius, cp.y + c.radius);
    }
  });
  const minX = Math.min(...xs) - 25;
  const maxX = Math.max(...xs) + 30;
  const minY = Math.min(...ys) - 25;
  const maxY = Math.max(...ys) + 25;
  const vbY = 80 - maxY;
  const vbW = Math.max(80, maxX - minX);
  const vbH = Math.max(60, maxY - minY);

  const conflictEntitySet = new Set<string>();
  doc.constraints.forEach((c) => {
    if (conflicts.includes(c.id)) {
      c.entityIds.forEach((id) => conflictEntitySet.add(id));
    }
  });

  const applyFirstProfile = (kind: 'extrude' | 'cut') => {
    const dist = Number(extrudeDist.replace(',', '.')) || 10;
    const prof = profiles[0];
    if (!prof) {
      void solveNow(doc);
      return;
    }
    onApplyProfileToPart(kind, prof, dist, doc);
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', padding: 10, gap: 8, overflow: 'auto' }}>
      {/* Toolbar */}
      <div className="os-row" style={{ background: '#fff', padding: 8, borderRadius: 6, border: '1px solid var(--border)' }}>
        <button className="btn btn-sm" onClick={() => { const d = { id: 'sk_empty', points: {}, lines: {}, circles: {}, constraints: [] }; setDoc(d); setProfiles([]); setConflicts([]); setStatus('EMPTY'); }}>
          {dict.ui.empty}
        </button>
        <button className="btn btn-sm" onClick={() => { const d = RECT_PRESET(); setDoc(d); void solveNow(d); }}>
          {dict.ui.rect}
        </button>
        <button className="btn btn-sm" data-testid="sketch-preset-l" onClick={() => { const d = L_PRESET(); setDoc(d); void solveNow(d); }}>
          {dict.ui.lShape}
        </button>
        <button className="btn btn-sm" onClick={() => { const d = CIRCLE_PRESET(); setDoc(d); void solveNow(d); }}>
          {dict.ui.circle}
        </button>
        <button className="btn btn-primary btn-sm" data-testid="sketch-solve-btn" onClick={() => void solveNow(doc)}>
          {dict.btnRebuild} / {dict.ui.solve}
        </button>
        <span className={`badge ${status === 'CONFLICT' ? 'badge-err' : dof === 0 && status === 'FULLY_CONSTRAINED' ? 'badge-ok' : 'badge-warn'}`} data-testid="sketch-dof-badge">
          {status === 'CONFLICT' ? <AlertTriangle size={12} /> : <CheckCircle2 size={12} />}
          {dict.labelDof}: {dof} ({dict.ui.states[status] ?? status})
        </span>
      </div>

      {unstored && <div className="os-error-banner" role="alert" data-testid="draft-not-stored">{dict.conflict.notStored} {dict.conflict.notStoredNext}</div>}

      {conflicts.length > 0 && (
        <div className="os-error-banner" role="alert" data-testid="sketch-conflict-banner">
          <div>
            <strong>{dict.ui.conflictGroup}: <span className="os-mono">{conflicts.join(', ')}</span></strong>
            <div>{dict.ui.sketchConflict || message}</div>
          </div>
        </div>
      )}

      {/* Interactive SVG Canvas */}
      <div style={{ flex: 1, minHeight: 200, background: '#fff', border: '1px solid var(--border)', borderRadius: 6, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <svg
          viewBox={`${minX} ${vbY} ${vbW} ${vbH}`}
          style={{ width: '96%', height: '100%', maxHeight: 290, cursor: 'crosshair' }}
          role="img"
          aria-label={dict.ui.canvas}
          onClick={handleSvgClick}
        >
          {/* Filled preview for closed polygon profiles */}
          {profiles.filter((p) => p.kind === 'polygon' && p.vertices).map((p, idx) => (
            <polygon
              key={`pf-${idx}`}
              points={p.vertices!.map((v) => `${v[0]},${80 - v[1]}`).join(' ')}
              fill={status === 'CONFLICT' ? '#fde8e8' : '#e6effd'}
              stroke="none"
            />
          ))}

          {/* Lines */}
          {Object.values(doc.lines).map((ln) => {
            const p1 = doc.points[ln.p1];
            const p2 = doc.points[ln.p2];
            if (!p1 || !p2) return null;
            const len = Math.hypot(p2.x - p1.x, p2.y - p1.y);
            const isBad = conflictEntitySet.has(ln.id);
            return (
              <g key={ln.id}>
                <line
                  x1={p1.x}
                  y1={80 - p1.y}
                  x2={p2.x}
                  y2={80 - p2.y}
                  stroke={isBad ? '#a4161a' : '#1456b8'}
                  strokeWidth={1.6}
                />
                <text
                  x={(p1.x + p2.x) / 2}
                  y={(80 - p1.y + 80 - p2.y) / 2 - 2}
                  fontSize={4.5}
                  textAnchor="middle"
                  fill="#141c28"
                >
                  {ln.id}: {formatLocaleNumber(len, locale, 1)}
                </text>
              </g>
            );
          })}

          {/* Circles */}
          {Object.values(doc.circles).map((c) => {
            const cp = doc.points[c.center];
            if (!cp) return null;
            const isBad = conflictEntitySet.has(c.id);
            return (
              <g key={c.id}>
                <circle
                  cx={cp.x}
                  cy={80 - cp.y}
                  r={c.radius}
                  fill={isBad ? 'rgba(164,22,26,0.12)' : 'rgba(20,86,184,0.12)'}
                  stroke={isBad ? '#a4161a' : '#1456b8'}
                  strokeWidth={1.6}
                />
                <text x={cp.x} y={80 - cp.y - c.radius - 2} fontSize={4.5} textAnchor="middle" fill="#141c28">
                  {c.id}: R{formatLocaleNumber(c.radius, locale, 1)}
                </text>
              </g>
            );
          })}

          {/* Points */}
          {Object.values(doc.points).map((pt) => (
            <g key={pt.id}>
              <circle cx={pt.x} cy={80 - pt.y} r={2.2} fill={pt.fixed ? '#0b6b5f' : '#1456b8'} />
              <text x={pt.x + 2.8} y={80 - pt.y - 2} fontSize={4} fill="#414e62">{pt.id}</text>
            </g>
          ))}
        </svg>
      </div>

      {/* Arbitrary Entity & Constraint Builders */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 8 }}>
        <div className="os-section" style={{ marginBottom: 0 }}>
          <div className="os-section-title">{dict.ui.primitives}</div>
          <div className="os-row" style={{ marginBottom: 4 }}>
            <input className="input input-mono" style={{ width: 52 }} value={ptX} onChange={(e) => setPtX(e.target.value)} aria-label={dict.ui.pointX} placeholder="X" />
            <input className="input input-mono" style={{ width: 52 }} value={ptY} onChange={(e) => setPtY(e.target.value)} aria-label={dict.ui.pointY} placeholder="Y" />
            <label style={{ fontSize: 11 }}><input type="checkbox" checked={ptFixed} onChange={(e) => setPtFixed(e.target.checked)} /> {dict.ui.fix}</label>
            <button className="btn btn-sm" onClick={addPoint}><Plus size={11} /> {dict.ui.point}</button>
          </div>
          <div className="os-row" style={{ marginBottom: 4 }}>
            <select className="select" value={lnP1 || ptIds[0] || ''} onChange={(e) => setLnP1(e.target.value)} aria-label={dict.ui.lineStart}>
              {ptIds.map((id) => <option key={id} value={id}>{id}</option>)}
            </select>
            <select className="select" value={lnP2 || ptIds[1] || ''} onChange={(e) => setLnP2(e.target.value)} aria-label={dict.ui.lineEnd}>
              {ptIds.map((id) => <option key={id} value={id}>{id}</option>)}
            </select>
            <button className="btn btn-sm" onClick={addLine}><Plus size={11} /> {dict.ui.line}</button>
          </div>
          <div className="os-row">
            <select className="select" value={circCenter || ptIds[0] || ''} onChange={(e) => setCircCenter(e.target.value)} aria-label={dict.ui.circleCenter}>
              {ptIds.map((id) => <option key={id} value={id}>{id}</option>)}
            </select>
            <input className="input input-mono" style={{ width: 48 }} value={circR} onChange={(e) => setCircR(e.target.value)} aria-label={dict.ui.circleRadius} placeholder="R" />
            <button className="btn btn-sm" onClick={addCircle}><Plus size={11} /> {dict.ui.circle}</button>
          </div>
        </div>

        <div className="os-section" style={{ marginBottom: 0 }}>
          <div className="os-section-title">{dict.ui.constraints} ({doc.constraints.length})</div>
          <div className="os-row" style={{ marginBottom: 4 }}>
            <select className="select" value={conKind} onChange={(e) => setConKind(e.target.value as SketchConstraintItem['kind'])} aria-label={dict.ui.constraintKind}>
              {(['horizontal', 'vertical', 'perpendicular', 'parallel', 'length', 'distance', 'radius', 'diameter', 'equal_length', 'angle'] as const).map((k) => (
                <option key={k} value={k}>{dict.ui.kinds[k] ?? k}</option>
              ))}
            </select>
            <select className="select" value={conE1 || allEntityIds[0] || ''} onChange={(e) => setConE1(e.target.value)} aria-label={dict.ui.entity1}>
              {allEntityIds.map((id) => <option key={id} value={id}>{id}</option>)}
            </select>
            {['coincident', 'perpendicular', 'parallel', 'equal_length', 'angle'].includes(conKind) && (
              <select className="select" value={conE2 || allEntityIds[1] || ''} onChange={(e) => setConE2(e.target.value)} aria-label={dict.ui.entity2}>
                {allEntityIds.map((id) => <option key={id} value={id}>{id}</option>)}
              </select>
            )}
            <input className="input input-mono" style={{ width: 52 }} value={conVal} onChange={(e) => setConVal(e.target.value)} aria-label={dict.ui.value} />
            <select className="select" value={conUnit} onChange={(e) => setConUnit(e.target.value)} aria-label={dict.ui.constraintUnit}>
              <option value="mm">mm</option>
              <option value="cm">cm</option>
              <option value="m">m</option>
              <option value="deg">{dict.ui.deg}</option>
            </select>
            <button className="btn btn-sm" onClick={addConstraint}><Plus size={11} /> {dict.ui.add}</button>
          </div>
          <div style={{ maxHeight: 72, overflowY: 'auto', fontSize: 10 }}>
            {doc.constraints.map((c) => (
              <div key={c.id} className="os-row" style={{ justifyContent: 'space-between', color: conflicts.includes(c.id) ? 'var(--err)' : undefined }}>
                <span className="os-mono">{c.id}: {dict.ui.kinds[c.kind] ?? c.kind} ({c.entityIds.join(',')}) {c.value ?? ''} {c.value != null ? c.unit : ''}</span>
                <button className="btn btn-sm" style={{ padding: '1px 4px' }} onClick={() => setDoc((d) => ({ ...d, constraints: d.constraints.filter((x) => x.id !== c.id) }))} aria-label={`${dict.ui.deleteConstraint} ${c.id}`}>
                  <Trash2 size={10} />
                </button>
              </div>
            ))}
          </div>
        </div>

        <div className="os-section" style={{ marginBottom: 0 }}>
          <div className="os-section-title">{dict.ui.fromSketch} ({dict.ui.profiles}: {profiles.length})</div>
          <div className="os-row" style={{ marginBottom: 6 }}>
            <label className="os-kv-key" htmlFor="sk-ext-dist">{dict.ui.dist}</label>
            <input id="sk-ext-dist" className="input input-mono" style={{ width: 64 }} value={extrudeDist} onChange={(e) => setExtrudeDist(e.target.value)} />
          </div>
          <div className="os-row">
            <button className="btn btn-primary btn-sm" data-testid="sketch-extrude-btn" disabled={profiles.length === 0 || status === 'CONFLICT'} onClick={() => applyFirstProfile('extrude')}>
              {dict.ui.extrudeToPart}
            </button>
            <button className="btn btn-sm" disabled={profiles.length === 0 || status === 'CONFLICT'} onClick={() => applyFirstProfile('cut')}>
              {dict.ui.cutToPart}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
