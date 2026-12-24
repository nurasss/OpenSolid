import { useState } from 'react';
import { AlertTriangle, CheckCircle2 } from 'lucide-react';
import { api, type ApiAuth } from '../lib/api';
import type { Dict, Locale } from '../i18n';
import { formatLocaleNumber } from '../i18n';

interface SketchEditor2DProps {
  auth: ApiAuth;
  dict: Dict;
  locale: Locale;
}

interface Pt {
  id: string;
  x: number;
  y: number;
  fixed: boolean;
}

export function SketchEditor2D({ auth, dict, locale }: SketchEditor2DProps) {
  const [width, setWidth] = useState('100');
  const [height, setHeight] = useState('50');
  const [conflictWidth, setConflictWidth] = useState('');
  const [points, setPoints] = useState<Record<string, Pt>>({
    p0: { id: 'p0', x: 0, y: 0, fixed: true },
    p1: { id: 'p1', x: 100, y: 0, fixed: false },
    p2: { id: 'p2', x: 100, y: 50, fixed: false },
    p3: { id: 'p3', x: 0, y: 50, fixed: false },
  });
  const [status, setStatus] = useState('FULLY_CONSTRAINED');
  const [dof, setDof] = useState(0);
  const [conflicts, setConflicts] = useState<string[]>([]);
  const [message, setMessage] = useState('');

  const runSolve = async () => {
    const w = Number(width.replace(',', '.')) || 100;
    const h = Number(height.replace(',', '.')) || 50;
    const constraints: {
      id: string;
      kind: string;
      entityIds: string[];
      value?: number;
      unit: string;
    }[] = [
      { id: 'c_h0', kind: 'horizontal', entityIds: ['l0'], unit: 'mm' },
      { id: 'c_p1', kind: 'perpendicular', entityIds: ['l0', 'l1'], unit: 'mm' },
      { id: 'c_p2', kind: 'perpendicular', entityIds: ['l1', 'l2'], unit: 'mm' },
      { id: 'c_p3', kind: 'perpendicular', entityIds: ['l2', 'l3'], unit: 'mm' },
      { id: 'c_w', kind: 'length', entityIds: ['l0'], value: w, unit: 'mm' },
      { id: 'c_h', kind: 'length', entityIds: ['l1'], value: h, unit: 'mm' },
    ];
    if (conflictWidth.trim()) {
      constraints.push({
        id: 'c_w_conflict',
        kind: 'length',
        entityIds: ['l0'],
        value: Number(conflictWidth.replace(',', '.')),
        unit: 'mm',
      });
    }
    const res = await api.solveSketch(auth, {
      id: 'sk_live',
      points,
      lines: {
        l0: { id: 'l0', p1: 'p0', p2: 'p1' },
        l1: { id: 'l1', p1: 'p1', p2: 'p2' },
        l2: { id: 'l2', p1: 'p2', p2: 'p3' },
        l3: { id: 'l3', p1: 'p3', p2: 'p0' },
      },
      constraints,
      lastValidSnapshot: {
        points,
        lines: {
          l0: { id: 'l0', p1: 'p0', p2: 'p1' },
          l1: { id: 'l1', p1: 'p1', p2: 'p2' },
          l2: { id: 'l2', p1: 'p2', p2: 'p3' },
          l3: { id: 'l3', p1: 'p3', p2: 'p0' },
        },
        circles: {},
      },
    });
    setStatus(res.status);
    setDof(res.dof);
    setConflicts(res.conflictingConstraintIds);
    setMessage(res.message);
    if (res.status !== 'CONFLICT') {
      setPoints(res.points);
    }
  };

  const p0 = points.p0;
  const p1 = points.p1;
  const p2 = points.p2;
  const p3 = points.p3;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', padding: 12, gap: 10 }}>
      <div className="os-row" style={{ background: '#fff', padding: 8, borderRadius: 6, border: '1px solid var(--border)' }}>
        <label className="os-row">
          <span className="os-kv-key">W (mm)</span>
          <input
            className="input input-mono"
            style={{ width: 70 }}
            value={width}
            onChange={(e) => setWidth(e.target.value)}
            aria-label="Sketch width"
          />
        </label>
        <label className="os-row">
          <span className="os-kv-key">H (mm)</span>
          <input
            className="input input-mono"
            style={{ width: 70 }}
            value={height}
            onChange={(e) => setHeight(e.target.value)}
            aria-label="Sketch height"
          />
        </label>
        <label className="os-row">
          <span className="os-kv-key">W2 conflict (mm)</span>
          <input
            className="input input-mono"
            style={{ width: 70 }}
            placeholder="opt."
            value={conflictWidth}
            onChange={(e) => setConflictWidth(e.target.value)}
            aria-label="Conflicting width dimension"
          />
        </label>
        <button className="btn btn-primary btn-sm" onClick={runSolve}>
          {dict.btnRebuild}
        </button>
        <span className={`badge ${status === 'CONFLICT' ? 'badge-err' : dof === 0 ? 'badge-ok' : 'badge-warn'}`}>
          {status === 'CONFLICT' ? <AlertTriangle size={12} /> : <CheckCircle2 size={12} />}
          {dict.labelDof}: {dof} ({status})
        </span>
      </div>

      {conflicts.length > 0 && (
        <div className="os-error-banner" role="alert">
          <div>
            <strong>MUS Conflict Group: {conflicts.join(', ')}</strong>
            <div>{message}</div>
          </div>
        </div>
      )}

      <div style={{ flex: 1, background: '#fff', border: '1px solid var(--border)', borderRadius: 6, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <svg viewBox="-20 10 180 95" style={{ width: '92%', maxHeight: 360 }} role="img" aria-label="2D parametric sketch">
          <polygon
            points={`${p0.x},${80 - p0.y} ${p1.x},${80 - p1.y} ${p2.x},${80 - p2.y} ${p3.x},${80 - p3.y}`}
            fill={status === 'CONFLICT' ? '#fde8e8' : '#e6effd'}
            stroke={status === 'CONFLICT' ? '#a4161a' : '#1456b8'}
            strokeWidth={1.6}
          />
          {Object.values(points).map((pt) => (
            <circle
              key={pt.id}
              cx={pt.x}
              cy={80 - pt.y}
              r={2.5}
              fill={pt.fixed ? '#0b6b5f' : '#1456b8'}
            />
          ))}
          <text x={(p0.x + p1.x) / 2} y={80 - p0.y + 13} textAnchor="middle" fontSize={7} fill="#141c28">
            {formatLocaleNumber(Math.hypot(p1.x - p0.x, p1.y - p0.y), locale, 1)} mm
          </text>
          <text x={p1.x + 8} y={80 - (p1.y + p2.y) / 2} textAnchor="start" fontSize={7} fill="#141c28">
            {formatLocaleNumber(Math.hypot(p2.x - p1.x, p2.y - p1.y), locale, 1)} mm
          </text>
        </svg>
      </div>
    </div>
  );
}
