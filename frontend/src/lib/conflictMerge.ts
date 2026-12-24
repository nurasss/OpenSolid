/**
 * Two-version comparison for conflict review. Every difference is a separate explicit choice;
 * nothing is merged automatically and nothing is preselected.
 */
import type { FeatureItem } from './types';

export type Side = 'local' | 'server';
export type Snapshot = Record<string, unknown> & { features?: FeatureItem[] };

export interface DiffRow {
  id: string;
  /** Feature ID or snapshot section the difference belongs to */
  owner: string;
  /** Parameter or field name; empty when the whole feature or section differs */
  field: string;
  unit: string;
  /** undefined = absent in that version */
  base: unknown;
  local: unknown;
  server: unknown;
}

const FEATURE_FIELDS = ['kind', 'parentIds', 'sketchId'] as const;
const LENGTHS = new Set(['distance', 'radius', 'depth', 'width', 'height']);

function canonical(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonical).join(',')}]`;
  if (v && typeof v === 'object') {
    const o = v as Record<string, unknown>;
    return `{${Object.keys(o).filter((k) => o[k] !== undefined).sort().map((k) => `${JSON.stringify(k)}:${canonical(o[k])}`).join(',')}}`;
  }
  return JSON.stringify(v ?? null);
}

/** The unit applies to every number of a feature, so mixing parameters of both versions would rescale them */
function sameUnit(a: FeatureItem, b: FeatureItem): boolean {
  return (a.unit || 'mm') === (b.unit || 'mm');
}

/** Suppression is the only state that is user input; the others are results of a rebuild */
function suppressed(f: FeatureItem | undefined): boolean | undefined {
  return f && f.state === 'SUPPRESSED';
}

export function sameValue(a: unknown, b: unknown): boolean {
  if (a === undefined || b === undefined) return a === b;
  return canonical(a) === canonical(b);
}

function features(s: Snapshot): FeatureItem[] {
  return Array.isArray(s.features) ? s.features : [];
}

function union(a: Iterable<string>, b: Iterable<string>): string[] {
  return [...new Set([...a, ...b])];
}

function record(v: unknown): Record<string, unknown> {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}

function commonOrder(s: Snapshot, other: Snapshot): string[] {
  const ids = new Set(features(other).map((f) => f.featureId));
  return features(s).map((f) => f.featureId).filter((id) => ids.has(id));
}

export function diffSnapshots(base: Snapshot, local: Snapshot, server: Snapshot): DiffRow[] {
  const rows: DiffRow[] = [];
  const push = (row: DiffRow) => {
    if (!sameValue(row.local, row.server)) rows.push(row);
  };
  const byId = (s: Snapshot) => new Map(features(s).map((f) => [f.featureId, f]));
  const [b, l, s] = [byId(base), byId(local), byId(server)];

  for (const id of union(s.keys(), l.keys())) {
    const [fb, fl, fs] = [b.get(id), l.get(id), s.get(id)];
    if (!fl || !fs || !sameUnit(fl, fs)) {
      rows.push({ id: `feature:${id}`, owner: id, field: '', unit: '', base: fb, local: fl, server: fs });
      continue;
    }
    for (const field of FEATURE_FIELDS) {
      push({ id: `field:${id}:${field}`, owner: id, field, unit: '', base: fb?.[field], local: fl[field], server: fs[field] });
    }
    push({ id: `field:${id}:suppressed`, owner: id, field: 'suppressed', unit: '', base: suppressed(fb), local: suppressed(fl), server: suppressed(fs) });
    for (const p of union(Object.keys(fs.parameters ?? {}), Object.keys(fl.parameters ?? {}))) {
      push({
        id: `param:${id}:${p}`,
        owner: id,
        field: p,
        unit: LENGTHS.has(p) ? fs.unit || 'mm' : '',
        base: fb && sameUnit(fb, fs) ? fb.parameters?.[p] : undefined,
        local: fl.parameters?.[p],
        server: fs.parameters?.[p],
      });
    }
  }
  push({
    id: 'order',
    owner: 'features',
    field: 'order',
    unit: '',
    base: undefined,
    local: commonOrder(local, server),
    server: commonOrder(server, local),
  });

  for (const key of union(Object.keys(server), Object.keys(local))) {
    if (key === 'features') continue;
    if (key === 'sketches') {
      const [kb, kl, ks] = [record(base[key]), record(local[key]), record(server[key])];
      for (const id of union(Object.keys(ks), Object.keys(kl))) {
        push({ id: `sketch:${id}`, owner: id, field: '', unit: '', base: kb[id], local: kl[id], server: ks[id] });
      }
    } else {
      push({ id: `section:${key}`, owner: key, field: '', unit: '', base: base[key], local: local[key], server: server[key] });
    }
  }
  return rows;
}

/** Build the merged snapshot. Throws if any difference has no explicit choice. */
export function mergeSnapshots(local: Snapshot, server: Snapshot, choices: Record<string, Side | undefined>): Snapshot {
  const rows = diffSnapshots({}, local, server);
  const open = rows.filter((r) => !choices[r.id]);
  if (open.length > 0) throw new Error(`Unresolved differences: ${open.map((r) => r.id).join(', ')}`);
  const mine = (id: string) => choices[id] === 'local';

  const merged = structuredClone(server);
  const lf = new Map(features(local).map((f) => [f.featureId, f]));
  const sf = new Map(features(server).map((f) => [f.featureId, f]));

  if (local.features || server.features) {
    const out = new Map<string, FeatureItem>();
    for (const [id, fs] of sf) {
      const fl = lf.get(id);
      if (!fl) {
        if (!mine(`feature:${id}`)) out.set(id, structuredClone(fs));
        continue;
      }
      if (!sameUnit(fl, fs)) {
        out.set(id, structuredClone(mine(`feature:${id}`) ? fl : fs));
        continue;
      }
      const f = structuredClone(fs);
      for (const field of FEATURE_FIELDS) {
        if (mine(`field:${id}:${field}`)) Object.assign(f, { [field]: structuredClone(fl[field]) });
      }
      if (mine(`field:${id}:suppressed`)) f.state = suppressed(fl) ? 'SUPPRESSED' : 'VALID';
      f.parameters = { ...f.parameters };
      for (const p of union(Object.keys(fs.parameters ?? {}), Object.keys(fl.parameters ?? {}))) {
        if (!mine(`param:${id}:${p}`)) continue;
        if (fl.parameters?.[p] === undefined) delete f.parameters[p];
        else f.parameters[p] = structuredClone(fl.parameters[p]);
      }
      out.set(id, f);
    }
    for (const [id, fl] of lf) {
      if (!sf.has(id) && mine(`feature:${id}`)) out.set(id, structuredClone(fl));
    }

    // Features present in one version only go right after their predecessor from that version
    const [first, second] = mine('order') ? [local, server] : [server, local];
    const order = features(first).map((f) => f.featureId).filter((id) => out.has(id));
    const rest = features(second).map((f) => f.featureId);
    rest.forEach((id, i) => {
      if (!out.has(id) || order.includes(id)) return;
      const prev = rest.slice(0, i).reverse().find((p) => order.includes(p));
      order.splice(prev ? order.indexOf(prev) + 1 : 0, 0, id);
    });
    merged.features = order.map((id) => out.get(id)!);
  }

  for (const r of rows) {
    if (!mine(r.id)) continue;
    if (r.id.startsWith('section:')) {
      if (r.local === undefined) delete merged[r.owner];
      else merged[r.owner] = structuredClone(r.local);
    } else if (r.id.startsWith('sketch:')) {
      const sketches = { ...record(merged.sketches) };
      if (r.local === undefined) delete sketches[r.owner];
      else sketches[r.owner] = structuredClone(r.local);
      merged.sketches = sketches;
    }
  }
  return merged;
}
