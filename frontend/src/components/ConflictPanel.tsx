import { useMemo, useState } from 'react';
import { AlertTriangle, Copy, GitMerge, RefreshCw } from 'lucide-react';
import { formatDateAlmaty, type Dict, type Locale } from '../i18n';
import { diffSnapshots, mergeSnapshots, type DiffRow, type Side, type Snapshot } from '../lib/conflictMerge';
import type { ConflictItem, OutboxEntry, ProjectItem } from '../lib/types';
import { damagedRecords } from '../lib/outbox';
import { explainStored } from '../lib/serverText';

interface ConflictPanelProps {
  dict: Dict;
  locale: Locale;
  projects: ProjectItem[];
  /** Open conflicts of the signed-in user */
  conflicts: ConflictItem[];
  /** Preserved edits of the signed-in user that have no open conflict on the server */
  entries: OutboxEntry[];
  /** false: the queue is not confirmed on disk, so no entry may be called saved */
  stored: boolean;
  onMerge: (conflict: ConflictItem, merged: Snapshot) => Promise<void>;
  onSaveCopy: (conflict: ConflictItem) => Promise<void>;
  onRefresh: (conflict: ConflictItem) => Promise<void>;
  onCompare: (entry: OutboxEntry) => Promise<void>;
  onResend: (entry: OutboxEntry) => Promise<void>;
  onDiscard: (entry: OutboxEntry) => void;
}

/** Why a waiting edit has not been sent yet */
export function nextAttemptText(entry: OutboxEntry, dict: Dict, locale: Locale): string {
  if (entry.status === 'paused_auth') return dict.retry.session;
  if (entry.attempts === 0) return dict.retry.inOrder;
  const at = formatDateAlmaty(new Date(entry.nextRetryAt).toISOString(), locale);
  return `${entry.notBefore ? dict.retry.serverPause : dict.retry.next}: ${at}`;
}

function useBusy(): [boolean, (job: () => Promise<void>) => void] {
  const [busy, setBusy] = useState(false);
  return [
    busy,
    (job) => {
      if (busy) return;
      setBusy(true);
      void job().finally(() => setBusy(false));
    },
  ];
}

function saveFile(records: string[]) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([JSON.stringify(records, null, 2)], { type: 'application/json' }));
  link.download = 'opensolid-unreadable-queue.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
}

export function ConflictPanel(props: ConflictPanelProps) {
  const { dict, conflicts, entries } = props;
  const damaged = damagedRecords();
  return (
    <div className="os-section" data-testid="conflict-panel">
      <div className="os-section-title">{dict.conflictTitle}</div>
      <p className="os-conflict-note">{dict.lwwForbiddenNote}</p>
      {damaged.length > 0 && (
        <div className="os-conflict" role="alert" data-testid="damaged-records">
          <span className="os-conflict-note">{dict.conflict.damaged}: {damaged.length}</span>
          <button className="btn btn-sm" data-testid="damaged-save" onClick={() => saveFile(damaged)}>{dict.conflict.damagedSave}</button>
        </div>
      )}
      {conflicts.length === 0 && entries.length === 0 && (
        <span className="os-conflict-note">{dict.conflict.none}</span>
      )}
      {conflicts.map((c) => (
        // A new comparison is a new form: choices made against an older server state are not reused
        <ConflictReview key={`${c.conflictId}:${c.serverRev}:${c.serverSnapshotVersion}`} {...props} conflict={c} />
      ))}
      {entries.map((e) => (
        <PreservedEdit key={e.id} {...props} entry={e} />
      ))}
    </div>
  );
}

function ConflictReview({ conflict: c, dict, locale, projects, onMerge, onSaveCopy, onRefresh }: ConflictPanelProps & { conflict: ConflictItem }) {
  const t = dict.conflict;
  const [choices, setChoices] = useState<Record<string, Side>>({});
  const [dropLocal, setDropLocal] = useState(false);
  const [busy, run] = useBusy();
  const rows = useMemo(
    () => diffSnapshots(c.baseSnapshot ?? {}, c.localSnapshot, c.serverSnapshot),
    [c.baseSnapshot, c.localSnapshot, c.serverSnapshot],
  );
  const undecided = rows.filter((r) => !choices[r.id]).length;
  const keepsNothing = rows.length > 0 && undecided === 0 && !rows.some((r) => choices[r.id] === 'local');
  const canMerge = !busy && !c.comparisonStale && undecided === 0 && (!keepsNothing || dropLocal);
  const project = projects.find((p) => p.projectId === c.projectId)?.name ?? c.projectId;

  return (
    <div className="os-conflict" data-testid="conflict-item" data-conflict-id={c.conflictId}>
      <strong>{c.artifactTitle}</strong>
      <div className="os-conflict-note">
        <span className="os-mono">{c.artifactId}</span> · {project}
        <br />
        {t.author}: {c.authorId ?? t.unknownAuthor} · <span className="os-mono">{c.conflictId}</span>
        <br />
        {t.editedFrom} rev {c.baseRev}
        {c.baseSnapshotVersion != null && `/${c.baseSnapshotVersion}`} · {t.comparedWith} rev {c.serverRev}
        {c.serverSnapshotVersion != null && `/${c.serverSnapshotVersion}`}
      </div>

      {c.comparisonStale && (
        <div className="os-conflict-stale" role="alert" data-testid="conflict-stale">
          <AlertTriangle size={12} /> {t.stale}
          <button className="btn btn-primary btn-sm" data-testid="conflict-refresh" disabled={busy} onClick={() => run(() => onRefresh(c))}>
            <RefreshCw size={11} /> {t.refresh}
          </button>
        </div>
      )}

      {rows.length === 0 && <p className="os-conflict-note">{t.identical}</p>}
      {rows.map((r) => (
        <fieldset key={r.id} className="os-conflict-row" data-testid="conflict-row" data-row-id={r.id} disabled={busy || c.comparisonStale}>
          <legend>
            <span className="os-mono">{r.owner}</span>
            {r.field && ` · ${t.fields[r.field] ?? r.field}`}
          </legend>
          {r.base !== undefined && (
            <div className="os-conflict-note">
              {t.base}: <Value row={r} value={r.base} dict={dict} locale={locale} />
            </div>
          )}
          {(['local', 'server'] as const).map((side) => (
            <label key={side} className="os-conflict-choice" data-testid={`conflict-${side}`}>
              <input
                type="radio"
                name={`${c.conflictId}:${r.id}`}
                checked={choices[r.id] === side}
                onChange={() => {
                  setChoices((prev) => ({ ...prev, [r.id]: side }));
                  setDropLocal(false);
                }}
              />
              <span>
                {side === 'local' ? t.mine : t.server}: <Value row={r} value={r[side]} dict={dict} locale={locale} />
              </span>
            </label>
          ))}
        </fieldset>
      ))}

      {keepsNothing && !c.comparisonStale && (
        <label className="os-conflict-choice">
          <input type="checkbox" data-testid="conflict-drop-local" checked={dropLocal} onChange={(e) => setDropLocal(e.target.checked)} />
          <span>{t.dropLocal}</span>
        </label>
      )}
      <div className="os-row">
        <button
          className="btn btn-primary btn-sm"
          data-testid="conflict-merge"
          disabled={!canMerge}
          onClick={() => run(() => onMerge(c, mergeSnapshots(c.localSnapshot, c.serverSnapshot, choices)))}
        >
          <GitMerge size={11} /> {t.merge}
        </button>
        <button className="btn btn-sm" data-testid="conflict-copy" disabled={busy} onClick={() => run(() => onSaveCopy(c))}>
          <Copy size={11} /> {t.saveCopy}
        </button>
      </div>
      <p className="os-conflict-note">{undecided > 0 ? `${t.undecided}: ${undecided}. ${t.copyHint}` : t.copyHint}</p>
    </div>
  );
}

function PreservedEdit({ entry: e, dict, locale, projects, stored, onCompare, onResend, onDiscard }: ConflictPanelProps & { entry: OutboxEntry }) {
  const t = dict.conflict;
  const [confirming, setConfirming] = useState(false);
  const [busy, run] = useBusy();
  const waiting = e.status === 'pending' || e.status === 'paused_auth';
  const paused = e.status === 'paused_auth';
  return (
    <div className="os-conflict" data-testid="preserved-edit">
      <strong>{waiting ? t.waiting : stored ? t.preserved : t.notStored}</strong>
      <div className="os-conflict-note">
        <span className="os-mono">{e.artifactId || '—'}</span> · {projects.find((p) => p.projectId === e.projectId)?.name ?? e.projectId}
        <br />
        rev {e.baseRev ?? '—'}/{e.snapshotVersion ?? '—'}
        {e.createdAtUtc && ` · ${formatDateAlmaty(e.createdAtUtc, locale)}`}
        {e.lastError && <><br />{explainStored(locale, e.lastError)}</>}
        {waiting && <><br /><span data-testid="edit-next">{nextAttemptText(e, dict, locale)}</span></>}
        {e.status === 'failed' && <><br />{dict.retry.gaveUp}</>}
      </div>
      <div className="os-row">
        {(waiting || e.status === 'failed') && (
          <button
            className="btn btn-primary btn-sm"
            data-testid="edit-resend"
            disabled={busy || paused}
            onClick={() => run(() => onResend(e))}
          >
            {t.resend}
          </button>
        )}
        {(!waiting || paused) && (
          <button className="btn btn-primary btn-sm" data-testid="edit-compare" disabled={busy || !e.artifactId} onClick={() => run(() => onCompare(e))}>
            {t.compare}
          </button>
        )}
        {confirming ? (
          <>
            <button className="btn btn-danger btn-sm" data-testid="edit-discard-confirm" onClick={() => onDiscard(e)}>{t.discardConfirm}</button>
            <button className="btn btn-sm" onClick={() => setConfirming(false)}>{dict.btnCancel}</button>
          </>
        ) : (
          <button className="btn btn-sm" data-testid="edit-discard" disabled={busy} onClick={() => setConfirming(true)}>{t.discard}</button>
        )}
      </div>
    </div>
  );
}

function Value({ row, value, dict, locale }: { row: DiffRow; value: unknown; dict: Dict; locale: Locale }) {
  if (value === undefined || value === null) return <em>{dict.conflict.absent}</em>;
  if (typeof value === 'number') {
    const text = new Intl.NumberFormat(locale === 'en' ? 'en-US' : 'ru-RU', { maximumFractionDigits: 6 }).format(value);
    const unit = row.unit === 'mm' ? dict.conflict.mm : row.unit;
    return <strong>{unit ? `${text} ${unit}` : text}</strong>;
  }
  if (typeof value === 'object') return <code className="os-conflict-json">{JSON.stringify(value)}</code>;
  return <strong>{String(value)}</strong>;
}
