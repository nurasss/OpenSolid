import { useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { faceText, type Dict, type Locale } from '../i18n';
import type { LengthUnit } from '../lib/faceSelection';
import type { FaceSummary, RebuildDiagnostic, TopoRef } from '../lib/types';

interface RebindModalProps {
  diagnostic: RebuildDiagnostic;
  availableFaces: FaceSummary[];
  units: LengthUnit;
  locale: Locale;
  dict: Dict;
  onClose: () => void;
  onConfirm: (featureId: string, faceRef: TopoRef) => void;
}

export function RebindModal({ diagnostic, availableFaces, units, locale, dict, onClose, onConfirm }: RebindModalProps) {
  const candidates = (diagnostic.candidateRefs && diagnostic.candidateRefs.length > 0)
    ? diagnostic.candidateRefs
    : availableFaces.map((f) => f.topoRef);
  // Nothing is chosen for the person
  const [chosen, setChosen] = useState<string>('');
  const place = (canonical: string) => {
    const face = availableFaces.find((f) => f.topoRef.canonical === canonical);
    return face ? faceText(face, units, locale, dict) : '';
  };

  const handleConfirm = () => {
    const target = candidates.find((c) => c.canonical === chosen);
    if (target) onConfirm(diagnostic.featureId, target);
  };

  return (
    <div className="os-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="rebind-title">
      <div className="os-modal">
        <h2 id="rebind-title" className="os-row">
          <AlertTriangle size={18} color="#a4161a" />
          {dict.rebindTitle}
        </h2>
        <p>{dict.rebindBody}</p>
        <p className="badge badge-warn">{dict.noCentroidWarning}</p>
        <div className="os-section" style={{ marginTop: 10 }}>
          <div className="os-section-title">{dict.ui.rebindFeature}: <span className="os-mono">{diagnostic.featureId}</span></div>
          {candidates.map((c) => (
            <label key={c.canonical} style={{ display: 'flex', gap: 8, padding: '6px 4px', cursor: 'pointer' }}>
              <input
                type="radio"
                name="rebind-face"
                checked={chosen === c.canonical}
                onChange={() => setChosen(c.canonical)}
              />
              <span className="os-mono">{c.canonical} <span className="os-face-place">{place(c.canonical)}</span></span>
            </label>
          ))}
        </div>
        <div className="os-row" style={{ justifyContent: 'flex-end', marginTop: 12 }}>
          <button className="btn" onClick={onClose}>{dict.btnCancel}</button>
          <button className="btn btn-primary" disabled={!chosen} onClick={handleConfirm}>
            {dict.btnRebind}
          </button>
        </div>
      </div>
    </div>
  );
}
