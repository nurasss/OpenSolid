import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { faceText, formatLocaleNumber, type Dict, type Locale } from '../i18n';
import { api, ApiProblemError, type ApiAuth } from '../lib/api';
import {
  assemblyOf,
  AXES,
  fits,
  fromSceneName,
  MATE_KINDS,
  nextMateId,
  parameterNames,
  partKey,
  refName,
  refOfFace,
  sceneMesh,
  sceneName,
  stillApplies,
  type Assembly,
  type MateIssue,
  type MateItem,
  type MateKind,
  type MateRef,
  type Side,
  type SolveAnswer,
} from '../lib/assembly';
import type { LengthUnit } from '../lib/faceSelection';
import type { ArtifactData, FaceSummary, MeshPayload, OccurrenceItem } from '../lib/types';
import { Viewport3D } from './Viewport3D';

interface Props {
  auth: ApiAuth;
  dict: Dict;
  locale: Locale;
  units: LengthUnit;
  asm: ArtifactData | null;
  assemblies: ArtifactData[];
  parts: ArtifactData[];
  canEdit: boolean;
  /** Unsaved changes and the server state they were started from */
  draft: { base: ArtifactData; now: Assembly } | null;
  /** An edit of this assembly that waits to be sent */
  queued: Assembly | null;
  onDraft: (next: Assembly | null) => void;
  onSave: (next: Assembly) => void;
  onSelect: (assemblyId: string) => void;
  onCreate: () => void;
  onError: (err: unknown) => void;
}

interface FormSide {
  occ: string;
  ref: MateRef | null;
}
interface Form {
  mateId: string;
  isNew: boolean;
  kind: MateKind;
  A: FormSide;
  B: FormSide;
  params: Record<string, string>;
}

const EMPTY: FormSide = { occ: '', ref: null };
const ZERO = { tx: 0, ty: 0, tz: 0, rx: 0, ry: 0, rz: 0 };
/** An angle as a person reads it: from -180 to 180 degrees */
const degrees = (rad: number) => (Math.atan2(Math.sin(rad), Math.cos(rad)) * 180) / Math.PI;

export function AssemblyEditor(props: Props) {
  const { auth, dict, locale, units, asm, parts, draft, queued, onError } = props;
  const t = dict.mates;
  const saved = useMemo(() => assemblyOf(asm?.snapshot), [asm]);
  const now = queued ?? draft?.now ?? saved;
  const editable = props.canEdit && !queued;

  const [data, setData] = useState<Record<string, ArtifactData>>({});
  const [revisions, setRevisions] = useState<Record<string, number[]>>({});
  const [hidden, setHidden] = useState<string[]>([]);
  const [form, setForm] = useState<Form | null>(null);
  const [picking, setPicking] = useState<Side | null>(null);
  const [hint, setHint] = useState('');
  const [refused, setRefused] = useState<{ list: MateIssue[]; judged: Assembly } | null>(null);
  const [result, setResult] = useState<{ answer: SolveAnswer; of: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [addPartId, setAddPartId] = useState('');

  const partKeys = [...new Set(now.occurrences.map(partKey))].sort().join(' ');
  useEffect(() => {
    let live = true;
    const load = async (key: string) => {
      const [partId, rev] = key.split('@');
      try {
        const [part, revs] = await Promise.all([api.getArtifact(auth, partId, Number(rev)), api.listRevisions(auth, partId)]);
        return { key, partId, part, revs: revs.map((r) => r.rev) };
      } catch (err) {
        if (live) onError(err);
        return null;
      }
    };
    void Promise.all(partKeys.split(' ').filter(Boolean).map(load)).then((list) => {
      if (!live) return;
      const found = list.filter((x) => x !== null);
      setData(Object.fromEntries(found.map((x) => [x.key, x.part])));
      setRevisions(Object.fromEntries(found.map((x) => [x.partId, x.revs])));
    });
    return () => {
      live = false;
    };
    // `asm` as well: a part may have been edited in place since the faces were read
  }, [partKeys, asm, auth, onError]);

  // What the server said about another state of this assembly is not shown for this one
  useEffect(() => {
    setRefused(asm?.mateIssues?.length ? { list: asm.mateIssues, judged: assemblyOf(asm.snapshot) } : null);
    setResult(null);
    setForm(null);
    setPicking(null);
  }, [asm]);

  useEffect(() => {
    const cancel = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setPicking(null);
    };
    window.addEventListener('keydown', cancel);
    return () => window.removeEventListener('keydown', cancel);
  }, []);

  const facesOf = useCallback(
    (occurrenceId: string): FaceSummary[] => {
      const occ = now.occurrences.find((o) => o.occurrenceId === occurrenceId);
      const part = occ && data[partKey(occ)];
      // The faces of a broken rebuild belong to an earlier body, and they carry no evidence
      return part && part.rebuild?.ok !== false ? part.metrics?.faces ?? [] : [];
    },
    [now.occurrences, data],
  );

  const meshes = useMemo(() => {
    const out: Record<string, MeshPayload | undefined> = {};
    for (const [key, part] of Object.entries(data)) out[key] = part.mesh;
    return out;
  }, [data]);
  const scene = useMemo(
    () => sceneMesh(now.occurrences.filter((o) => !hidden.includes(o.occurrenceId)), meshes),
    [now.occurrences, hidden, meshes],
  );

  const nameOfSide = (side: FormSide | undefined) =>
    side?.ref && typeof side.ref.canonical === 'string' ? sceneName(side.occ, side.ref.canonical) : null;

  const chooseFace = (side: Side, occurrenceId: string, face: FaceSummary) => {
    if (!form) return;
    if (!fits(form.kind, face)) {
      setHint(t.wrongFace);
      return;
    }
    setHint('');
    setForm({ ...form, [side]: { occ: occurrenceId, ref: refOfFace(face) } });
    setPicking(side === 'A' && !form.B.ref ? 'B' : null);
  };

  // The viewport keeps the callback it was created with
  const pickRef = useRef<(name: string) => void>(() => undefined);
  pickRef.current = (name) => {
    const { occurrenceId, canonical } = fromSceneName(name);
    const face = facesOf(occurrenceId).find((f) => f.topoRef.canonical === canonical);
    if (picking && face) chooseFace(picking, occurrenceId, face);
  };
  const onSceneFace = useCallback((name: string) => pickRef.current(name), []);

  const change = (next: Assembly) => {
    if (!editable) return;
    setResult(null);
    props.onDraft(next);
  };
  const setOccurrence = (id: string, patch: Partial<OccurrenceItem>) =>
    change({ ...now, occurrences: now.occurrences.map((o) => (o.occurrenceId === id ? { ...o, ...patch } : o)) });

  const addOccurrence = () => {
    const part = parts.find((p) => p.artifactId === (addPartId || parts[0]?.artifactId));
    if (!part) return;
    const id = `occ_${now.occurrences.length + 1}_${Math.random().toString(36).slice(2, 6)}`;
    change({
      ...now,
      occurrences: [...now.occurrences, {
        occurrenceId: id, partId: part.artifactId, partRev: part.currentRev, article: part.article,
        materialCode: part.materialCode, visible: true, grounded: false, transform: { ...ZERO },
        name: `${part.title} (r${part.currentRev})`,
      }],
    });
  };

  const openForm = (mate?: MateItem, pick?: Side) => {
    setHint('');
    setPicking(pick ?? (mate ? null : 'A'));
    const side = (s: Side): FormSide =>
      mate ? { occ: s === 'A' ? mate.occA : mate.occB, ref: pick === s ? null : s === 'A' ? mate.refA : mate.refB } : EMPTY;
    setForm({
      mateId: mate?.mateId ?? nextMateId(now.mates),
      isNew: !mate,
      kind: mate?.kind ?? 'coincident_plane',
      A: side('A'),
      B: side('B'),
      params: Object.fromEntries(Object.entries(mate?.parameters ?? {}).map(([k, v]) => [k, String(v)])),
    });
  };

  const formProblem = (f: Form): string => {
    if (!f.A.occ || !f.A.ref || !f.B.occ || !f.B.ref) return t.incomplete;
    if (f.A.occ === f.B.occ) return t.sameOccurrence;
    const bad = parameterNames(f.kind).some((n) => !Number.isFinite(Number((f.params[n] ?? '0').replace(',', '.'))));
    return bad ? t.badNumber : '';
  };

  const acceptForm = () => {
    if (!form || formProblem(form)) return;
    const mate: MateItem = {
      mateId: form.mateId,
      kind: form.kind,
      occA: form.A.occ,
      refA: form.A.ref,
      occB: form.B.occ,
      refB: form.B.ref,
      parameters: Object.fromEntries(parameterNames(form.kind).map((n) => [n, Number((form.params[n] || '0').replace(',', '.'))])),
    };
    change({
      ...now,
      mates: form.isNew ? [...now.mates, mate] : now.mates.map((m) => (m.mateId === mate.mateId ? mate : m)),
    });
    setForm(null);
    setPicking(null);
  };

  const useCandidate = (issue: MateIssue, face: FaceSummary) =>
    change({
      ...now,
      mates: now.mates.map((m) => (m.mateId === issue.mateId ? { ...m, [`ref${issue.side}`]: refOfFace(face) } : m)),
    });

  const solve = async () => {
    if (!asm || busy) return;
    const judged = now;
    setBusy(true);
    setResult(null);
    try {
      const answer = await api.solveAssembly(auth, asm.artifactId, judged);
      setRefused(null);
      setResult({ answer, of: JSON.stringify(judged) });
    } catch (err) {
      const issues = err instanceof ApiProblemError ? err.problem.diagnostics?.issues : undefined;
      if (Array.isArray(issues)) setRefused({ list: issues as MateIssue[], judged });
      else onError(err);
    } finally {
      setBusy(false);
    }
  };

  const applyPositions = () => {
    if (!result || !editable) return;
    const { transforms } = result.answer.solve;
    const next = { ...now, occurrences: now.occurrences.map((o) => ({ ...o, transform: transforms[o.occurrenceId] ?? o.transform })) };
    props.onDraft(next);
    setResult({ ...result, of: JSON.stringify(next) });
  };

  const shown = result && result.of === JSON.stringify(now) ? result.answer : null;
  const issues = refused ? refused.list.filter((i) => stillApplies(i, now, refused.judged)) : [];
  const conflicting = shown?.solve.conflictingMateIds ?? [];
  const num = (v: number, digits = 3) => formatLocaleNumber(v, locale, digits);

  const sideFields = (side: Side) => {
    if (!form) return null;
    const value = form[side];
    const faces = facesOf(value.occ).filter((f) => fits(form.kind, f));
    const occ = now.occurrences.find((o) => o.occurrenceId === value.occ);
    const broken = occ && data[partKey(occ)]?.rebuild?.ok === false;
    const name = refName(value.ref);
    const isAxis = (AXES as readonly string[]).includes(String(value.ref?.localKey));
    const selected = isAxis ? `axis:${String(value.ref?.localKey)}` : name;
    const listed = faces.some((f) => f.topoRef.canonical === name) || isAxis;
    return (
      <fieldset className="os-asm-side" data-testid={`mate-side-${side}`}>
        <legend>{t.side} {side}</legend>
        <label>
          {t.occurrence}
          <select
            className="select"
            data-testid={`side-${side}-occurrence`}
            value={value.occ}
            onChange={(e) => setForm({ ...form, [side]: { occ: e.target.value, ref: null } })}
          >
            <option value="">—</option>
            {now.occurrences.map((o) => <option key={o.occurrenceId} value={o.occurrenceId}>{o.occurrenceId} · {o.name}</option>)}
          </select>
        </label>
        <label>
          {t.face}
          <select
            className="select"
            data-testid={`side-${side}-face`}
            value={value.ref ? selected : ''}
            disabled={!value.occ}
            onChange={(e) => {
              const v = e.target.value;
              const face = faces.find((f) => f.topoRef.canonical === v);
              if (face) chooseFace(side, value.occ, face);
              else if (v.startsWith('axis:')) {
                const featureId = data[partKey(occ!)]?.snapshot.features?.[0]?.featureId;
                setForm({ ...form, [side]: { occ: value.occ, ref: { featureId, localKey: v.slice(5), entityType: 'face' } } });
              }
            }}
          >
            <option value="">{t.chooseFace}</option>
            {value.ref && !listed && <option value={selected}>{name}</option>}
            {faces.map((f) => (
              <option key={f.topoRef.canonical} value={f.topoRef.canonical}>
                {f.topoRef.featureId} · {f.topoRef.localKey} · {faceText(f, units, locale, dict)}
              </option>
            ))}
            {form.kind === 'coaxial' && AXES.map((a) => <option key={a} value={`axis:${a}`}>{t.axis} {a.slice(-1).toUpperCase()}</option>)}
          </select>
        </label>
        <button type="button" className={`btn btn-sm ${picking === side ? 'btn-active' : ''}`} data-testid={`side-${side}-pick`} aria-pressed={picking === side} onClick={() => setPicking(picking === side ? null : side)}>
          {t.pick}
        </button>
        {broken && <p className="os-asm-warn">{t.brokenPart}</p>}
      </fieldset>
    );
  };

  return (
    <div className="os-asm" data-testid="assembly-editor">
      <div className="os-row os-asm-bar">
        <label>
          {t.assembly}{' '}
          <select className="select" data-testid="asm-select" value={asm?.artifactId ?? ''} onChange={(e) => props.onSelect(e.target.value)}>
            {props.assemblies.map((a) => <option key={a.artifactId} value={a.artifactId}>{a.title} ({a.artifactId})</option>)}
          </select>
        </label>
        {asm && <span className="os-mono">r{asm.currentRev}</span>}
        <button type="button" className="btn btn-sm" data-testid="asm-new" disabled={!props.canEdit} onClick={props.onCreate}>{t.newAssembly}</button>
        <span className="os-spacer" />
        {draft && !queued && <span className="badge badge-warn" data-testid="asm-unsaved">{t.unsaved}</span>}
        <button type="button" className="btn btn-sm" data-testid="asm-discard" disabled={!draft || Boolean(queued)} onClick={() => props.onDraft(null)}>{t.discard}</button>
        <button type="button" className="btn btn-primary btn-sm" data-testid="asm-save" disabled={!draft || !editable} onClick={() => props.onSave(now)}>{t.save}</button>
      </div>
      {queued && <p className="os-asm-warn" data-testid="asm-queued">{t.queued}</p>}
      {!props.canEdit && <p className="os-asm-warn">{t.readOnly}</p>}
      {draft && asm && (draft.base.currentRev !== asm.currentRev || draft.base.snapshotVersion !== asm.snapshotVersion) && (
        <p className="os-asm-warn" role="alert">{t.serverChanged}</p>
      )}

      {!asm ? (
        <p className="os-asm-warn">{t.noAssembly}</p>
      ) : (
        <>
          <div className="os-canvas-wrap os-asm-view">
            <Viewport3D
              label={dict.ui.viewport}
              mesh={scene}
              selectedFaceRef={nameOfSide(form?.[picking ?? 'A'])}
              hintFaceRef={nameOfSide(form?.[picking === 'B' ? 'A' : 'B'])}
              onSelectFace={onSceneFace}
              sectionEnabled={false}
              sectionZ={0}
              highlightError={false}
            />
          </div>

          <div className="os-asm-panel">
            {(picking || hint) && <p className="os-asm-warn" role="status" data-testid="asm-hint">{hint || t.picking}</p>}

            <section>
              <h3>{t.occurrences}</h3>
              <table className="os-table">
                <tbody>
                  {now.occurrences.map((o) => (
                    <tr key={o.occurrenceId} data-testid="asm-occurrence" data-occurrence={o.occurrenceId}>
                      <td className="os-mono" title={o.name}>{o.occurrenceId} · {o.partId}</td>
                      <td>
                        <label>
                          <input type="checkbox" data-testid="occ-grounded" checked={o.grounded} disabled={!editable} onChange={(e) => setOccurrence(o.occurrenceId, { grounded: e.target.checked })} /> {t.grounded}
                        </label>
                      </td>
                      <td>
                        <label>
                          {t.partRev}{' '}
                          <select className="select" data-testid="occ-rev" value={o.partRev} disabled={!editable} onChange={(e) => setOccurrence(o.occurrenceId, { partRev: Number(e.target.value) })}>
                            {[...new Set([...(revisions[o.partId] ?? []), o.partRev])].sort((a, b) => a - b).map((r) => <option key={r} value={r}>r{r}</option>)}
                          </select>
                        </label>
                      </td>
                      <td>
                        <label>
                          <input type="checkbox" checked={!hidden.includes(o.occurrenceId)} onChange={(e) => setHidden(e.target.checked ? hidden.filter((h) => h !== o.occurrenceId) : [...hidden, o.occurrenceId])} /> {t.visible}
                        </label>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="os-row">
                <select className="select" data-testid="asm-add-part" aria-label={t.addPart} value={addPartId || parts[0]?.artifactId || ''} onChange={(e) => setAddPartId(e.target.value)}>
                  {parts.map((p) => <option key={p.artifactId} value={p.artifactId}>{p.title} ({p.artifactId})</option>)}
                </select>
                <button type="button" className="btn btn-sm" data-testid="asm-add" disabled={!editable || parts.length === 0} onClick={addOccurrence}>{t.add}</button>
              </div>
            </section>

            {issues.length > 0 && (
              <section data-testid="mate-issues">
                <h3>{t.unconfirmed}</h3>
                {issues.map((i) => (
                  <div key={`${i.mateId}:${i.side}`} className="os-asm-issue" data-testid="mate-issue" data-mate={i.mateId} data-side={i.side}>
                    <strong className="os-mono">{i.mateId}</strong> · {t.side} {i.side} · <span className="os-mono">{i.occurrenceId} · {i.faceRef}</span>
                    <div>{t.reasons[i.reason] ?? i.reason}</div>
                    <details><summary className="os-mono">{i.reason}</summary>{locale === 'en' && i.detail}</details>
                    {editable && (
                      <div className="os-row">
                        {i.candidates.map((c) => (
                          <button key={c.topoRef.canonical} type="button" className="btn btn-sm" data-testid="issue-candidate" data-face={c.topoRef.canonical} onClick={() => useCandidate(i, c)}>
                            {t.use}: {c.topoRef.localKey} · {faceText(c, units, locale, dict)}
                          </button>
                        ))}
                        <button type="button" className="btn btn-sm btn-primary" data-testid="issue-pick" onClick={() => openForm(now.mates.find((m) => m.mateId === i.mateId), i.side)}>
                          {t.pick}
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </section>
            )}

            <section>
              <h3>{t.list}</h3>
              {now.mates.length === 0 && <p>{t.none}</p>}
              {now.mates.map((m) => (
                <div key={m.mateId} className="os-asm-mate" data-testid="mate-row" data-mate={m.mateId}>
                  <span>
                    <strong className="os-mono">{m.mateId}</strong> · {t.kinds[m.kind] ?? m.kind}
                    {parameterNames(m.kind).map((n) => ` · ${t.params[n]}: ${num(m.parameters?.[n] ?? 0)}`)}
                    <br />
                    <span className="os-mono">{m.occA} · {refName(m.refA)} ↔ {m.occB} · {refName(m.refB)}</span>
                  </span>
                  {issues.some((i) => i.mateId === m.mateId) && <span className="badge badge-warn">{t.unconfirmed}</span>}
                  {conflicting.includes(m.mateId) && <span className="badge badge-err" data-testid="mate-conflicting">{t.status.CONFLICT}</span>}
                  <span className="os-spacer" />
                  <button type="button" className="btn btn-sm" data-testid="mate-edit" disabled={!editable} onClick={() => openForm(m)}>{t.edit}</button>
                  <button type="button" className="btn btn-sm" data-testid="mate-delete" disabled={!editable} onClick={() => change({ ...now, mates: now.mates.filter((x) => x.mateId !== m.mateId) })}>{t.remove}</button>
                </div>
              ))}
              {!form && <button type="button" className="btn btn-sm" data-testid="mate-new" disabled={!editable || now.occurrences.length < 2} onClick={() => openForm()}>{t.newMate}</button>}
            </section>

            {form && (
              <section data-testid="mate-form">
                <h3>{form.isNew ? t.newMate : t.editMate} <span className="os-mono">{form.mateId}</span></h3>
                <label>
                  {t.kind}{' '}
                  <select
                    className="select"
                    data-testid="mate-kind"
                    value={form.kind}
                    onChange={(e) => {
                      const kind = e.target.value as MateKind;
                      // Plane and axis references are not interchangeable
                      const keep = (kind === 'coaxial') === (form.kind === 'coaxial');
                      setForm({ ...form, kind, A: keep ? form.A : { ...form.A, ref: null }, B: keep ? form.B : { ...form.B, ref: null } });
                    }}
                  >
                    {MATE_KINDS.map((k) => <option key={k} value={k}>{t.kinds[k]}</option>)}
                  </select>
                </label>
                {sideFields('A')}
                {sideFields('B')}
                {parameterNames(form.kind).map((n) => (
                  <label key={n}>
                    {t.params[n]}{' '}
                    <input className="input input-mono" data-testid={`param-${n}`} inputMode="decimal" value={form.params[n] ?? '0'} onChange={(e) => setForm({ ...form, params: { ...form.params, [n]: e.target.value } })} />
                  </label>
                ))}
                <div className="os-row">
                  <button type="button" className="btn btn-primary btn-sm" data-testid="mate-apply" disabled={Boolean(formProblem(form))} onClick={acceptForm}>{t.apply}</button>
                  <button type="button" className="btn btn-sm" onClick={() => { setForm(null); setPicking(null); setHint(''); }}>{dict.btnCancel}</button>
                  <span>{formProblem(form)}</span>
                </div>
              </section>
            )}

            <section>
              <button type="button" className="btn btn-primary btn-sm" data-testid="asm-solve" disabled={busy || now.occurrences.length === 0} onClick={() => void solve()}>{t.solve}</button>
              {shown && (
                <div data-testid="solve-result" data-status={shown.solve.status}>
                  <p><strong>{t.status[shown.solve.status]}</strong></p>
                  {shown.solve.status === 'CONFLICT' && (
                    <p role="alert">{t.conflicting}: <span className="os-mono" data-testid="conflict-ids">{conflicting.join(', ')}</span>. {t.conflictKept}</p>
                  )}
                  <table className="os-table" aria-label={t.positions}>
                    <thead>
                      <tr><th>{t.occurrence}</th><th>X, Y, Z (mm)</th><th>RX, RY, RZ (°)</th><th>{t.dof}</th></tr>
                    </thead>
                    <tbody>
                      {now.occurrences.map((o) => {
                        const p = shown.solve.transforms[o.occurrenceId] ?? o.transform;
                        return (
                          <tr key={o.occurrenceId} data-testid="solve-position" data-occurrence={o.occurrenceId}>
                            <td className="os-mono">{o.occurrenceId}</td>
                            <td className="os-mono">{[p.tx, p.ty, p.tz].map((v) => num(v)).join('; ')}</td>
                            <td className="os-mono">{[p.rx, p.ry, p.rz].map((v) => num(degrees(v), 2)).join('; ')}</td>
                            <td data-testid="solve-dof">{shown.solve.dofPerOccurrence[o.occurrenceId] ?? '—'}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                  <p data-testid="solve-clashes">
                    {shown.clashes.clashes.length === 0 ? t.noClashes : `${t.clashes}: `}
                    {shown.clashes.clashes.map((c) => `${c.occA} ↔ ${c.occB} (${t.volume} ${num(c.intersectionVolumeMm3)}, ${t.depth} ${num(c.penetrationDepthMm)})`).join('; ')}
                  </p>
                  {shown.solve.status === 'SOLVED' && (
                    <button type="button" className="btn btn-sm" data-testid="apply-positions" disabled={!editable} onClick={applyPositions}>{t.applyPositions}</button>
                  )}
                </div>
              )}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
