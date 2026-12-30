import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Box,
  CheckCircle2,
  CloudOff,
  Download,
  FolderPlus,
  Layers,
  Play,
  Plus,
  Save,
  Scissors,
  Wifi,
  Upload
} from 'lucide-react';
import { DICTS, faceText, formatDateAlmaty, formatLocaleNumber, type Locale } from './i18n';
import { api, ApiProblemError, type ApiAuth } from './lib/api';
import type { Snapshot } from './lib/conflictMerge';
import { assemblyOf, type Assembly } from './lib/assembly';
import {
  confirmedFace,
  faceForDxf,
  facesToChoose,
  hintFace,
  pickedFace,
  pickFace,
  shownGeometry,
  type FacePick,
} from './lib/faceSelection';
import { loadDrafts, saveDraft } from './lib/drafts';
import { explainNetwork, explainProblem } from './lib/serverText';
import { changeOutbox, damagedRecords, fnv1aHex, isOutboxKey, isOwnEntry, loadOutbox, newRebuildEntry, newRevisionEntry } from './lib/outbox';
import { OutboxSender, type Outcome } from './lib/outboxSender';
import { queueCopied } from './lib/queueMirror';
import { can } from './lib/permissions';
import { isWaiting } from './lib/retryPolicy';
import { authFor, type Session } from './lib/session';
import type {
  ArtifactData,
  AuditItem,
  BomLine,
  ConflictItem,
  FeatureItem,
  OccurrenceItem,
  OutboxEntry,
  ProjectItem,
  SketchDoc,
  SketchProfile,
  TopoRef,
  TransferItem,
} from './lib/types';
import { AssemblyEditor } from './components/AssemblyEditor';
import { ConflictPanel, nextAttemptText } from './components/ConflictPanel';
import { InspectorPanel, type InspectorTab } from './components/InspectorPanel';
import { RebindModal } from './components/RebindModal';
import { SketchEditor2D } from './components/SketchEditor2D';
import { Viewport3D } from './components/Viewport3D';

type Mode = 'solid' | 'sketch' | 'assembly' | 'section';

const OFFLINE_KEY = 'opensolid_offline_mode_v1';

function loadOffline(): boolean {
  try {
    return localStorage.getItem(OFFLINE_KEY) === 'true';
  } catch {
    return false;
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

/**
 * `session` is the seam for a sign-in screen, which this client does not have yet. Another user or
 * organization gets a new workspace, so nothing loaded or queued for the previous one stays on screen.
 */
export function App({ session = null }: { session?: Session | null }) {
  const { orgId, userId } = authFor(session, 'reader');
  return <Workspace key={JSON.stringify([orgId, userId])} session={session} />;
}

function Workspace({ session }: { session: Session | null }) {
  const [locale, setLocale] = useState<Locale>('ru');
  const [chosenRole, setRole] = useState<string>('admin');
  const [units, setUnits] = useState<'mm' | 'cm' | 'm'>('mm');
  const [mode, setMode] = useState<Mode>('solid');
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>('props');

  const [projects, setProjects] = useState<ProjectItem[]>([]);
  const [projectId, setProjectId] = useState<string>('');
  const [artifacts, setArtifacts] = useState<ArtifactData[]>([]);
  const [activePartId, setActivePartId] = useState<string>('');
  const [activeAsmId, setActiveAsmId] = useState<string>('');
  const [part, setPart] = useState<ArtifactData | null>(null);
  const [asm, setAsm] = useState<ArtifactData | null>(null);
  const [selectedFeatureId, setSelectedFeatureId] = useState<string | null>(null);
  // What a person has picked. A highlighted face without a pick is a hint and is never sent
  const [facePick, setFacePick] = useState<FacePick | null>(null);
  const [occurrences, setOccurrences] = useState<OccurrenceItem[]>([]);
  // Unsaved assembly changes, one per assembly, with the state each was started from
  const [asmDrafts, setAsmDrafts] = useState<Record<string, { base: ArtifactData; now: Assembly }>>({});
  const [bomLines, setBomLines] = useState<BomLine[]>([]);
  const [transfers, setTransfers] = useState<TransferItem[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditItem[]>([]);
  const [revisions, setRevisions] = useState<{ rev: number; status: string; decisionSignature: string | null; releaseBlocked: boolean; imported?: boolean }[]>([]);
  const [conflicts, setConflicts] = useState<ConflictItem[]>([]);
  const [sectionSummary, setSectionSummary] = useState<{ cutOccurrenceCount: number; elapsedMs: number; totalAreaMm2: number; sections?: { occurrenceId: string }[] } | null>(null);
  const [sectionZ, setSectionZ] = useState<number>(5);

  const [newProjectName, setNewProjectName] = useState<string>('');
  const [newPartTitle, setNewPartTitle] = useState<string>('');
  const [cmdInput, setCmdInput] = useState<string>('');
  const [lastMsg, setLastMsg] = useState<string>('');
  const [errorBanner, setErrorBanner] = useState<{ cause: string; safety: string; next: string } | null>(null);
  const [rebindOpen, setRebindOpen] = useState<boolean>(false);
  // The last rebind of this window (CAD-05): `before` and `after` are the features of the part around it
  const [lastRebind, setLastRebind] = useState<{ partId: string; before: FeatureItem[]; after: FeatureItem[] } | null>(null);

  const [offline, setOffline] = useState<boolean>(loadOffline);
  const [outbox, setOutbox] = useState<OutboxEntry[]>(() => changeOutbox((all) => all).entries);
  const [nowIso, setNowIso] = useState<string>(new Date().toISOString());
  // Is the queue on disk? Nothing may say "saved" before the answer is yes (SLD-DISK-FULL)
  const [storage, setStorage] = useState<'ok' | 'checking' | 'failed'>('ok');
  const lastWrite = useRef<Promise<boolean> | null>(null);
  const [draftRefused, setDraftRefused] = useState(false);

  const dict = DICTS[locale];
  const auth: ApiAuth = useMemo(() => authFor(session, chosenRole), [session, chosenRole]);
  const { role } = auth;

  // Edits are written to storage before anything else happens to them (TZ p. 9)
  const editOutbox = useCallback(
    (change: (entries: OutboxEntry[]) => OutboxEntry[]) => {
      const { entries, saved } = changeOutbox(change);
      setOutbox(entries);
      const latest = queueCopied().then((copied) => saved && copied);
      lastWrite.current = latest;
      setStorage((was) => (was === 'failed' ? was : 'checking'));
      void latest.then((stored) => {
        if (lastWrite.current === latest) setStorage(stored || entries.length === 0 ? 'ok' : 'failed');
      });
    },
    [],
  );

  // What the window was opened with is confirmed too, and a full disk is asked again until it takes the queue
  useEffect(() => {
    editOutbox((all) => all);
  }, [editOutbox]);
  useEffect(() => {
    if (storage !== 'failed') return;
    const t = setInterval(() => editOutbox((all) => all), 5000);
    return () => clearInterval(t);
  }, [storage, editOutbox]);

  /** A sentence that claims the edit is kept is shown only when it is true */
  const claim = (safety: string) =>
    storage === 'ok' || ![dict.retry.kept, dict.conflict.kept, dict.ui.safetyLocal].includes(safety)
      ? safety
      : storage === 'failed' ? dict.conflict.notStored : '…';

  useEffect(() => {
    try {
      localStorage.setItem(OFFLINE_KEY, offline ? 'true' : 'false');
    } catch {
      // ignore storage quota
    }
  }, [offline]);

  // Live Asia/Almaty clock tick
  useEffect(() => {
    const t = setInterval(() => setNowIso(new Date().toISOString()), 15000);
    return () => clearInterval(t);
  }, []);

  const handleProblem = useCallback((err: unknown) => {
    if (err instanceof ApiProblemError) {
      setErrorBanner({
        cause: `${err.problem.code}: ${explainProblem(locale, err.problem.code, err.problem.detail)}`,
        safety: dict.ui.safetyKept,
        next: locale === 'en' ? err.problem.allowedAction : dict.ui.checkAndRetry,
      });
    } else if (err instanceof Error) {
      setErrorBanner({
        cause: err instanceof TypeError ? explainNetwork(locale) : err.message,
        safety: dict.ui.safetyLocal,
        next: dict.ui.checkAndRetry,
      });
    }
  }, [dict, locale]);

  const conflictRequest = useRef(0);
  const refreshConflicts = useCallback(async () => {
    const request = ++conflictRequest.current;
    let mine: ConflictItem[] = [];
    try {
      mine = await api.listConflicts(auth);
    } catch (err) {
      handleProblem(err);
    }
    if (request === conflictRequest.current) setConflicts(mine);
  }, [auth, handleProblem]);

  // Rights changed: what the previous role could see must not stay on the screen
  useEffect(() => {
    setConflicts([]);
    void refreshConflicts();
  }, [refreshConflicts]);

  const partRef = useRef<ArtifactData | null>(null);
  partRef.current = part;
  const geometryKey = part ? shownGeometry(part) : '';
  // Another part, project, revision or geometry on the screen: the person has not seen its faces yet
  useEffect(() => setFacePick(null), [geometryKey]);
  useEffect(() => {
    const unselect = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setFacePick(null);
    };
    window.addEventListener('keydown', unselect);
    return () => window.removeEventListener('keydown', unselect);
  }, []);
  const handlePickFace = useCallback((canonical: string) => setFacePick(pickFace(partRef.current, canonical)), []);
  const picked = pickedFace(part, facePick);
  const hint = picked ? null : hintFace(part);

  // The latest choice of the user. A background refresh repeats it and never brings back an older one.
  // After a restart the project of last time opens again, not the first one
  const lastProjectKey = `opensolid_last_project:${JSON.stringify([auth.orgId, auth.userId])}`;
  const wanted = useRef({ project: localStorage.getItem(lastProjectKey) ?? '', part: '', asm: '' });
  const stateRequest = useRef(0);
  const refreshProjectState = useCallback(
    async (targetProjectId?: string, preferPartId?: string, preferAsmId?: string) => {
      const request = ++stateRequest.current;
      const outdated = () => request !== stateRequest.current;
      if ((preferPartId && preferPartId !== partRef.current?.artifactId) || (targetProjectId && targetProjectId !== partRef.current?.projectId)) {
        setFacePick(null);
      }
      wanted.current = {
        project: targetProjectId ?? wanted.current.project,
        part: preferPartId ?? wanted.current.part,
        asm: preferAsmId ?? wanted.current.asm,
      };
      try {
        setErrorBanner(null);
        await refreshConflicts();
        let projList = await api.listProjects(auth);
        // Demo data belongs to the local workspace only, never to an organization on a server
        if (projList.length === 0 && !auth.sessionToken && can(auth, 'edit')) {
          await api.seedDemo(auth, false);
          projList = await api.listProjects(auth);
        }
        const pid = (projList.find((p) => p.projectId === wanted.current.project) ?? projList[0])?.projectId ?? '';
        const artList = pid ? await api.listArtifacts(auth, pid) : [];
        if (outdated()) return;
        setProjects(projList);
        setProjectId(pid);
        setArtifacts(artList);
        try {
          if (pid) localStorage.setItem(lastProjectKey, pid);
        } catch {
          /* only the choice of the next start is lost */
        }

        const parts = artList.filter((a) => a.kind === 'part');
        const asms = artList.filter((a) => a.kind === 'assembly');

        const selPartId = (parts.find((p) => p.artifactId === wanted.current.part) ?? parts[0])?.artifactId ?? '';
        const selAsmId = (asms.find((a) => a.artifactId === wanted.current.asm) ?? asms[0])?.artifactId ?? '';
        wanted.current = { project: pid, part: selPartId, asm: selAsmId };

        setActivePartId(selPartId);
        setActiveAsmId(selAsmId);

        if (selPartId) {
          const [pData, rData] = await Promise.all([
            api.getArtifact(auth, selPartId),
            api.listRevisions(auth, selPartId),
          ]);
          if (outdated()) return;
          setPart(pData);
          setRevisions(rData);
          const feats = pData.snapshot?.features || [];
          setSelectedFeatureId((prev) => (prev && feats.some((f) => f.featureId === prev) ? prev : feats[0]?.featureId || null));
        } else {
          setPart(null);
          setRevisions([]);
          setSelectedFeatureId(null);
        }

        if (selAsmId) {
          const [aData, bData] = await Promise.all([
            api.getArtifact(auth, selAsmId),
            api.getBom(auth, selAsmId),
          ]);
          if (outdated()) return;
          setAsm(aData);
          setOccurrences(aData.snapshot.occurrences || []);
          setBomLines(bData.lines);
        } else {
          setAsm(null);
          setOccurrences([]);
          setBomLines([]);
        }

        const transferList = await api.listTransfers(auth);
        if (outdated()) return;
        setTransfers(transferList);

        if (role === 'admin' || role === 'auditor') {
          const logs = await api.listAudit(auth);
          if (outdated()) return;
          setAuditLogs(logs);
        }
      } catch (err) {
        if (!outdated()) handleProblem(err);
      }
    },
    [auth, role, dict.labelSaved, handleProblem, refreshConflicts],
  );

  useEffect(() => {
    void refreshProjectState();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session]);

  /** What the queue does after each request; the queue itself lives in lib/outboxSender */
  const handleSettled = async (outcome: Outcome, entry: OutboxEntry, direct: boolean, err?: unknown) => {
    if (outcome === 'saved') {
      // A direct edit is refreshed by submitRebuild, which also reports it as done
      if (!direct) await refreshProjectState();
      return;
    }
    const cause = err instanceof ApiProblemError
      ? `${err.problem.code}: ${explainProblem(locale, err.problem.code, err.problem.detail)}`
      : explainNetwork(locale);
    if (outcome === 'waiting') {
      // Later attempts are visible in the queue and must not cover the workspace again
      if (entry.status === 'paused_auth') {
        setErrorBanner({ cause, safety: dict.retry.kept, next: dict.retry.session });
      } else if (direct || entry.attempts === 1) {
        setErrorBanner({ cause, safety: dict.retry.kept, next: nextAttemptText(entry, dict, locale) });
      }
      return;
    }
    if (entry.status === 'needs_resolution' && err instanceof ApiProblemError && [409, 412].includes(err.problem.status)) {
      setInspectorTab('revs');
      await refreshProjectState();
      setErrorBanner({ cause, safety: dict.conflict.kept, next: dict.conflict.keptNext });
      return;
    }
    handleProblem(err);
  };

  // The queue outlives renders, so it always asks for the current user, role and handlers
  const live = useRef({ auth, offline, editOutbox, handleSettled });
  live.current = { auth, offline, editOutbox, handleSettled };
  const [sender] = useState(
    () =>
      new OutboxSender({
        auth: () => (!live.current.offline && can(live.current.auth, 'edit') ? live.current.auth : null),
        change: (change) => live.current.editOutbox(change),
        deliver: (who, entry) =>
          entry.operationKind === 'create_revision'
            ? api.createRevision(who, entry.artifactId, entry.body.snapshot, entry.baseRev ?? 0, entry.snapshotVersion ?? 0, entry.idempotencyKey)
            : api.rebuildPart(who, entry.artifactId, entry.body.features || [], false, entry.body.sketches, {
                expectedRev: entry.baseRev ?? null,
                expectedSnapshotVersion: entry.snapshotVersion ?? null,
                idempotencyKey: entry.idempotencyKey,
              }),
        settled: (...result) => void live.current.handleSettled(...result),
      }),
  );

  useEffect(() => {
    sender.start();
    const onOnline = () => void sender.wake('now');
    window.addEventListener('online', onOnline);
    return () => {
      window.removeEventListener('online', onOnline);
      sender.stop();
    };
  }, [sender]);

  // Another role or a renewed session
  useEffect(() => void sender.wake('schedule'), [sender, auth]);

  const wasOffline = useRef(offline);
  useEffect(() => {
    if (wasOffline.current && !offline) void sender.wake('now');
    wasOffline.current = offline;
  }, [sender, offline]);

  // Another window of the same profile changed the shared outbox
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (!isOutboxKey(e.key)) return;
      setOutbox(loadOutbox());
      void sender.wake('schedule');
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, [sender]);

  /** Every edit of a part goes through here: stored first, then sent, never lost on refusal. */
  const submitRebuild = async (
    target: ArtifactData,
    features: FeatureItem[],
    doneMsg: string,
    sketches?: Record<string, SketchDoc>,
  ): Promise<boolean> => {
    if (!can(auth, 'edit')) {
      setErrorBanner({ cause: `${dict.labelRole}: ${role}`, safety: dict.retry.notStarted, next: dict.retry.role });
      return false;
    }
    const entry = newRebuildEntry(
      auth,
      {
        projectId: target.projectId,
        artifactId: target.artifactId,
        baseRev: target.currentRev,
        snapshotVersion: target.snapshotVersion ?? 1,
      },
      sketches ? { features, sketches } : { features },
      'pending',
    );
    if (offline) {
      editOutbox((all) => [...all, entry]);
      setLastMsg(`${dict.labelOfflineQueue}: +1 (${target.artifactId})`);
      return false;
    }
    const outcome = await sender.submit(entry);
    if (outcome === 'waiting') setLastMsg(`${dict.labelOfflineQueue}: +1 (${target.artifactId})`);
    if (outcome !== 'saved') return false;
    await refreshProjectState();
    setLastMsg(doneMsg);
    return true;
  };

  // A draft is in storage from the first change and comes back after the window is closed or lost (LOC-03)
  useEffect(() => {
    setAsmDrafts(loadDrafts<{ base: ArtifactData; now: Assembly }>(auth, 'asm'));
  }, [auth.orgId, auth.userId]); // eslint-disable-line react-hooks/exhaustive-deps

  const dropDraft = (asmId: string) => {
    void saveDraft(auth, 'asm', asmId, null);
    setAsmDrafts((all) => Object.fromEntries(Object.entries(all).filter(([id]) => id !== asmId)));
  };

  const setAsmDraft = (next: Assembly | null) => {
    if (!asm) return;
    if (!next) dropDraft(asm.artifactId);
    else {
      const draft = { base: asmDrafts[asm.artifactId]?.base ?? asm, now: next };
      const warn = () => setErrorBanner({ cause: dict.conflict.notStored, safety: '—', next: dict.conflict.notStoredNext });
      void saveDraft(auth, 'asm', asm.artifactId, draft).then((taken) => {
        setDraftRefused(!taken);
        if (!taken) warn();
      });
      setAsmDrafts((all) => ({ ...all, [asm.artifactId]: draft }));
    }
  };

  /** A new assembly revision goes the way of every edit: stored first, then sent, never lost on refusal */
  const submitAssembly = async (next: Assembly) => {
    if (!asm) return;
    if (!can(auth, 'edit')) {
      setErrorBanner({ cause: `${dict.labelRole}: ${role}`, safety: dict.retry.notStarted, next: dict.retry.role });
      return;
    }
    const base = asmDrafts[asm.artifactId]?.base ?? asm;
    const entry = newRevisionEntry(
      auth,
      { projectId: asm.projectId, artifactId: asm.artifactId, baseRev: base.currentRev, snapshotVersion: base.snapshotVersion ?? 1 },
      { ...base.snapshot, occurrences: next.occurrences, mates: next.mates },
      'pending',
    );
    if (offline) {
      editOutbox((all) => [...all, entry]);
      dropDraft(asm.artifactId);
      setLastMsg(`${dict.labelOfflineQueue}: +1 (${asm.artifactId})`);
      return;
    }
    const outcome = await sender.submit(entry);
    // A refusal that leaves nothing in the queue keeps the draft in front of the user
    if (outcome !== 'refused' || loadOutbox().some((e) => e.id === entry.id)) dropDraft(asm.artifactId);
    if (outcome === 'waiting') setLastMsg(`${dict.labelOfflineQueue}: +1 (${asm.artifactId})`);
    if (outcome !== 'saved') return;
    await refreshProjectState();
    setLastMsg(`${dict.mates.saved}: ${asm.artifactId}`);
  };

  // Until the new assembly is on the screen, the controls still belong to the previous one and stay off
  const [creatingAssembly, setCreatingAssembly] = useState(false);
  const handleCreateAssembly = async () => {
    if (!projectId || creatingAssembly) return;
    setCreatingAssembly(true);
    const title = `${dict.mates.assembly} ${artifacts.filter((a) => a.kind === 'assembly').length + 1}`;
    try {
      const created = await api.createArtifact(auth, projectId, { kind: 'assembly', title, snapshot: { occurrences: [], mates: [] } });
      await refreshProjectState(projectId, activePartId, created.artifactId);
    } catch (err) {
      handleProblem(err);
    } finally {
      setCreatingAssembly(false);
    }
  };

  /** Asks for an attempt now. A pause set by the server and a lost session still apply. */
  const handleResend = async (entry: OutboxEntry) => {
    if (entry.status === 'failed') {
      editOutbox((all) => all.map((e) => (e.id === entry.id ? { ...e, status: 'pending', serverErrors: 0 } : e)));
    }
    await sender.wake('now');
    const left = loadOutbox().find((e) => e.id === entry.id);
    if (!left || !isWaiting(left)) return;
    setLastMsg(offline ? dict.syncStatusOffline : can(auth, 'edit') ? nextAttemptText(left, dict, locale) : dict.retry.role);
  };

  const handleDiscard = (entry: OutboxEntry) => {
    editOutbox((all) => all.filter((e) => e.id !== entry.id));
    void sender.wake('schedule');
  };

  const handleResolveConflict = async (c: ConflictItem, action: 'save_copy' | 'manual_merge', merged?: Snapshot) => {
    // The key depends only on the decision, so repeating it after a lost response cannot apply it twice
    const key = `${action}-${c.conflictId}-${fnv1aHex(JSON.stringify([c.serverRev, c.serverSnapshotVersion, merged ?? null]))}`;
    try {
      const res = await api.resolveConflict(auth, c, action, key, merged);
      editOutbox((all) => all.filter((e) => e.conflictId !== c.conflictId));
      const target = res.newArtifactId ?? c.artifactId;
      // The new or merged document may be an assembly, which has its own selection
      const isAsm = artifacts.some((a) => a.artifactId === c.artifactId && a.kind === 'assembly');
      await refreshProjectState(c.projectId, isAsm ? undefined : target, isAsm ? target : undefined);
      setLastMsg(
        res.newArtifactId
          ? `${dict.conflict.copied}: ${res.newArtifactId}`
          : `${dict.conflict.merged}: ${c.artifactId} rev ${res.rev}`,
      );
    } catch (err) {
      await refreshConflicts();
      handleProblem(err);
    }
  };

  const handleRefreshConflict = async (c: ConflictItem) => {
    try {
      await api.refreshConflict(auth, c.conflictId);
    } catch (err) {
      handleProblem(err);
    }
    await refreshConflicts();
  };

  const handleCompareEntry = async (entry: OutboxEntry) => {
    try {
      const opened = await api.openConflict(auth, entry.artifactId, {
        ...entry.body,
        baseRev: entry.baseRev,
        baseSnapshotVersion: entry.snapshotVersion,
      });
      editOutbox((all) =>
        all.map((e) =>
          e.id === entry.id ? { ...e, status: 'needs_resolution', conflictId: opened.conflictId } : e,
        ),
      );
      void sender.wake('schedule');
      await refreshConflicts();
    } catch (err) {
      handleProblem(err);
    }
  };

  const openConflicts = conflicts.filter((c) => c.status === 'open');
  const ownEntries = outbox.filter((e) => isOwnEntry(e, auth));
  const preservedEntries = ownEntries
    .filter((e) => e.status !== 'sending' && !openConflicts.some((c) => c.conflictId === e.conflictId))
    .map((e) =>
      e.conflictId && conflicts.some((c) => c.conflictId === e.conflictId)
        ? { ...e, lastError: dict.conflict.closed }
        : e,
    );
  // "Saved" is said only when nothing waits on this device (SLD-UI-REST)
  const unsent = Object.keys(asmDrafts).length > 0 || ownEntries.length > 0;
  const attentionCount = openConflicts.length + preservedEntries.length + damagedRecords().length;
  const queuedAsm = ownEntries.find((e) => e.artifactId === asm?.artifactId && e.operationKind === 'create_revision' && isWaiting(e));
  const queuedSnapshot = useMemo(
    () => (queuedAsm ? assemblyOf(queuedAsm.body.snapshot as ArtifactData['snapshot']) : null),
    [queuedAsm?.id], // eslint-disable-line react-hooks/exhaustive-deps
  );

  const handleLoadDemo = async (): Promise<boolean> => {
    try {
      await api.seedDemo(auth, false, 'proj_opensolid_demo');
    } catch (err) {
      handleProblem(err);
      return false;
    }
    await refreshProjectState('proj_opensolid_demo', 'part_plate_01', 'asm_plates_01');
    return true;
  };

  const handleCreateEmptyProject = async () => {
    const name = newProjectName.trim() || `Project ${projects.length + 1}`;
    try {
      const created = await api.createProject(auth, { name, defaultUnit: units });
      setNewProjectName('');
      await refreshProjectState(created.projectId);
      setLastMsg(`${dict.ui.createdProject}: ${created.name}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const packageInput = useRef<HTMLInputElement>(null);
  const [importing, setImporting] = useState(false);
  const handleImportPackage = async (file: File | undefined) => {
    if (!file || importing) return;
    setImporting(true);
    try {
      const opened = await api.importPackage(auth, file);
      await refreshProjectState(opened.projectId);
      const lost = [
        opened.missingLinks ? `${dict.ui.importMissingLinks}: ${opened.missingLinks}` : '',
        opened.releasesNotRestored ? `${dict.ui.importReleases}: ${opened.releasesNotRestored}` : '',
      ].filter(Boolean);
      setLastMsg([`${dict.ui.importedProject}: ${opened.name}`, ...lost].join(' · '));
    } catch (err) {
      handleProblem(err);
    } finally {
      setImporting(false);
    }
  };

  const handleCreateNewPart = async (initialFeatures: FeatureItem[] = []) => {
    if (!projectId) return;
    const title = newPartTitle.trim() || `Part ${artifacts.length + 1}`;
    try {
      const created = await api.createArtifact(auth, projectId, {
        kind: 'part',
        title,
        article: `PRT-${Math.floor(Math.random() * 900 + 100)}`,
        materialCode: 'STEEL_S235',
        snapshot: { features: initialFeatures, sketches: {} },
      });
      setNewPartTitle('');
      await refreshProjectState(projectId, created.artifactId);
      setMode(initialFeatures.length > 0 ? 'solid' : 'sketch');
      setLastMsg(`${dict.ui.createdPart}: ${created.title}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const updateFeatureHeight = useCallback(
    async (featureId: string, heightMm: number) => {
      if (!part?.snapshot.features) return;
      const updated = part.snapshot.features.map((f) =>
        f.featureId === featureId ? { ...f, parameters: { ...f.parameters, distance: heightMm } } : f,
      );
      await submitRebuild(part, updated, `Rebuilt ${featureId} -> ${heightMm} mm`);
    },
    [part, submitRebuild],
  );

  const previewFeatureHeight = useCallback(
    async (featureId: string, heightMm: number) => {
      if (!part?.snapshot.features) return;
      const updated = part.snapshot.features.map((f) =>
        f.featureId === featureId ? { ...f, parameters: { ...f.parameters, distance: heightMm } } : f,
      );
      try {
        const res = await api.rebuildPart(auth, part.artifactId, updated, true);
        const m = res.metrics as { volumeMm3?: number } | undefined;
        setLastMsg(`${dict.ui.previewed}: ${featureId}=${heightMm} mm → ${m?.volumeMm3 ?? '?'} mm³`);
      } catch (err) {
        handleProblem(err);
      }
    },
    [part, auth, handleProblem],
  );

  const handleApplySketchProfile = async (
    kind: 'extrude' | 'cut',
    profile: SketchProfile,
    distanceMm: number,
    sketchDoc: SketchDoc,
  ) => {
    try {
      const existing = part?.snapshot.features || [];
      const parentIds = existing.length > 0 ? [existing[existing.length - 1].featureId] : [];
      const newFeat: FeatureItem = {
        featureId: `f_${kind}_${existing.length + 1}`,
        kind,
        parentIds,
        sketchId: sketchDoc.id,
        parameters:
          kind === 'extrude'
            ? { profile, distance: distanceMm }
            : { profile, throughAll: true },
        unit: 'mm',
        resultBodyId: null,
        state: 'VALID',
      };
      const nextFeats = [...existing, newFeat];
      const nextSketches = { ...(part?.snapshot.sketches || {}), [sketchDoc.id]: sketchDoc };
      const doneMsg = `Applied ${kind} from sketch ${sketchDoc.id}`;
      if (!part) {
        // One request: a refused or queued second step would leave an empty part behind
        const created = await api.createArtifact(auth, projectId, {
          kind: 'part',
          title: newPartTitle.trim() || `Sketch Part ${artifacts.length + 1}`,
          snapshot: { features: nextFeats, sketches: nextSketches },
        });
        await refreshProjectState(projectId, created.artifactId);
        setLastMsg(doneMsg);
        setMode('solid');
      } else if (await submitRebuild(part, nextFeats, doneMsg, nextSketches)) {
        setMode('solid');
      }
    } catch (err) {
      handleProblem(err);
    }
  };

  const handleAddFeature = async (feat: FeatureItem) => {
    if (!part) return;
    const nextFeats = [...(part.snapshot.features || []), feat];
    await submitRebuild(part, nextFeats, `Added feature ${feat.featureId}`);
  };

  const handleDeleteFeature = async (featureId: string) => {
    if (!part) return;
    const remaining = (part.snapshot.features || []).filter((f) => f.featureId !== featureId);
    // Reparent downstream links cleanly when removing a feature from the stack
    const cleaned = remaining.map((f, idx) => ({
      ...f,
      parentIds: f.parentIds.includes(featureId)
        ? (idx > 0 ? [remaining[idx - 1].featureId] : [])
        : f.parentIds,
    }));
    await submitRebuild(part, cleaned, `Deleted feature ${featureId}`);
  };

  const handleSaveRevision = async (doneMsg: string) => {
    if (!part) return;
    const key = `save-${part.artifactId}-${Date.now()}`;
    try {
      await api.createRevision(auth, part.artifactId, part.snapshot, part.currentRev, part.snapshotVersion ?? 1, key);
      await refreshProjectState(projectId, part.artifactId);
      setLastMsg(doneMsg);
    } catch (err) {
      if (err instanceof ApiProblemError && err.problem.status === 412) {
        await refreshProjectState(projectId, part.artifactId);
        setInspectorTab('revs');
      }
      handleProblem(err);
    }
  };

  const handleSplitFace = useCallback(async () => {
    if (!part?.snapshot.features?.length) return;
    const feats = [...part.snapshot.features];
    if (feats.some((f) => f.featureId === 'f_split_n01')) return;
    const lastId = feats[feats.length - 1].featureId;
    const topRef = { featureId: feats[0].featureId, localKey: 'top', entityType: 'face' };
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
    if (await submitRebuild(part, feats, 'Split face')) setRebindOpen(true);
  }, [part, submitRebuild]);

  const handleRebindConfirm = async (featureId: string, faceRef: TopoRef) => {
    if (!part) return;
    try {
      const before = part.snapshot.features ?? [];
      await api.rebindPart(auth, part.artifactId, featureId, faceRef);
      setRebindOpen(false);
      const after = (await api.getArtifact(auth, part.artifactId)).snapshot.features ?? [];
      setLastRebind({ partId: part.artifactId, before, after });
      await refreshProjectState(projectId, part.artifactId);
      setLastMsg(`${dict.ui.rebound}: ${featureId} → ${faceRef.canonical}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const definitionOf = ({ state: _state, diagnostics: _diagnostics, ...definition }: FeatureItem) => definition;
  // Only over exactly what the rebind wrote or the undo restored: a later edit is never thrown away by it
  const rebindStep = (() => {
    if (!part || lastRebind?.partId !== part.artifactId || part.status !== 'draft') return null;
    const now = JSON.stringify((part.snapshot.features ?? []).map(definitionOf));
    if (now === JSON.stringify(lastRebind.after.map(definitionOf))) return 'undo' as const;
    return now === JSON.stringify(lastRebind.before.map(definitionOf)) ? ('redo' as const) : null;
  })();
  const handleRebindStep = async () => {
    if (!part || !lastRebind || !rebindStep) return;
    const undo = rebindStep === 'undo';
    await submitRebuild(part, undo ? lastRebind.before : lastRebind.after, undo ? dict.ui.rebindUndone : dict.ui.rebindRedone);
  };

  // The part on the screen may already be the previous one while the next is loading
  const askForFace = () => setErrorBanner({ cause: dict.face.notPicked, safety: '—', next: dict.face.pickFirst });
  const shownIsWanted = () =>
    part !== null && wanted.current.part === part.artifactId && wanted.current.project === part.projectId;

  const handleConfirmContour = async () => {
    if (!part) return;
    if (!picked || !shownIsWanted()) {
      askForFace();
      return;
    }
    try {
      const res = await api.confirmContour(auth, part.artifactId, picked.topoRef);
      // Somebody may have moved on to another part meanwhile: a late answer must not bring this one back
      if (shownIsWanted()) await refreshProjectState(projectId, part.artifactId);
      setLastMsg(`${dict.contourConfirmed}: ${part.artifactId}, ${res.confirmedFaceRef}, ${res.loops.loopCount} loops, ${res.loops.thicknessMm} mm`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const handleExportFormat = async (fmt: 'step' | 'stl' | 'dxf') => {
    if (!part) return;
    const face = fmt === 'dxf' ? faceForDxf(part, facePick) : null;
    if (fmt === 'dxf' && (!face || !shownIsWanted())) {
      askForFace();
      return;
    }
    try {
      const q = face ? `?face_ref=${encodeURIComponent(face.topoRef.canonical)}` : '';
      const { blob, filename, faceRef } = await api.downloadBinary(auth, `/v1/parts/${part.artifactId}/export/${fmt}${q}`);
      if (face) {
        // The request names the face only. If the part was edited meanwhile, the name may be another face
        const now = await api.getArtifact(auth, part.artifactId);
        if (shownGeometry(now) !== shownGeometry(part) || (faceRef !== null && faceRef !== face.topoRef.canonical)) {
          if (shownIsWanted()) await refreshProjectState(projectId, part.artifactId);
          setErrorBanner({ cause: dict.face.changed, safety: '—', next: dict.face.changedNext });
          return;
        }
      }
      downloadBlob(blob, filename);
      setLastMsg(`${dict.ui.exported}: ${filename}${face ? ` (${face.topoRef.canonical})` : ''}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const handleToggleOccVisibility = (occId: string) => {
    setOccurrences((prev) =>
      prev.map((o) => (o.occurrenceId === occId ? { ...o, visible: !o.visible } : o)),
    );
    setLastMsg(`${dict.ui.visibility}: ${occId}`);
  };

  const handleAddOccurrence = async (partId: string, partRev: number) => {
    if (!asm) return;
    try {
      await api.addOccurrence(auth, asm.artifactId, { partId, partRev });
      await refreshProjectState(projectId, activePartId, asm.artifactId);
      setLastMsg(`${dict.ui.addedOccurrence}: ${partId}@r${partRev}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  // X32 ALWAYS pulls REAL outerLoop, innerLoops, thicknessMm, units directly from OCCT backend!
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
    try {
      let env: unknown;
      if (routeId === 'X32') {
        const contourFace = confirmedFace(part);
        if (!contourFace || !shownIsWanted()) {
          setErrorBanner({ cause: dict.face.noContour, safety: '—', next: dict.face.noContourNext });
          return;
        }
        const realLoops = await api.getFaceLoops(
          auth,
          part.artifactId,
          contourFace.topoRef.canonical,
          part.rev || part.currentRev,
        );
        env = {
          ...baseEnv,
          source: { app: 'OpenSolid', artifactId: part.artifactId, rev: part.rev || part.currentRev },
          target: 'OpenLaser',
          kind: 'FaceLoops',
          payload: {
            outerLoop: realLoops.outerLoop,
            innerLoops: realLoops.innerLoops,
            thicknessMm: realLoops.thicknessMm,
            units: realLoops.units || 'mm',
            isPlanar: realLoops.isPlanar,
            contourHash: part.confirmedContourHash,
          },
        };
      } else if (routeId === 'X26') {
        env = { ...baseEnv, source: { app: 'OpenMath', artifactId: 'math_01', rev: 1 }, target: 'OpenSolid', kind: 'ParameterSet', payload: { parameter: 'length', value: 0.12, unit: 'm' } };
      } else if (routeId === 'X27') {
        env = { ...baseEnv, source: { app: 'OpenSolid', artifactId: part.artifactId, rev: part.currentRev }, target: 'OpenMath', kind: 'BodyMetrics', payload: { surfaceAreaMm2: part.metrics.surfaceAreaMm2, volumeMm3: part.metrics.volumeMm3, materialCode: part.materialCode, bodyVersion: part.currentRev } };
      } else if (routeId === 'X33') {
        env = { ...baseEnv, source: { app: 'OpenSolid', artifactId: part.artifactId, rev: part.currentRev }, target: 'OpenCad', kind: 'PartViews', payload: { views: ['front', 'top', 'right'], scale: '1:1', edgeRefs: [{ ref: 'f_base:edge:e_0', status: part.releaseBlocked ? 'SPLIT' : 'ACTIVE' }] } };
      } else {
        env = { ...baseEnv, source: { app: 'OpenSolid', artifactId: asm?.artifactId || part.artifactId, rev: asm?.currentRev || 1 }, target: 'OpenERP', kind: 'AssemblyBOM', payload: { lines: bomLines } };
      }
      await api.proposeTransfer(auth, env);
      await refreshProjectState(projectId, part.artifactId, activeAsmId);
      setLastMsg(`${dict.ui.proposedRoute}: ${routeId}`);
    } catch (err) {
      handleProblem(err);
    }
  };

  const executeCommand = async (raw: string) => {
    const cmd = raw.trim().toLowerCase();
    setCmdInput('');
    if (!cmd) return;
    if (cmd.startsWith('height ') || cmd.startsWith('extrude ')) {
      const val = Number(cmd.split(/\s+/)[1].replace(',', '.'));
      const baseFeat = part?.snapshot?.features?.find((f) => f.kind === 'extrude');
      if (Number.isFinite(val) && val > 0 && baseFeat) {
        await updateFeatureHeight(baseFeat.featureId, val);
      }
    } else if (cmd === 'split' || cmd === 'split-face') {
      await handleSplitFace();
    } else if (cmd === 'confirm') {
      await handleConfirmContour();
    } else if (cmd === 'dxf' || cmd === 'step' || cmd === 'stl') {
      await handleExportFormat(cmd);
    } else if (cmd === 'demo' || cmd === 's01' || cmd.startsWith('rect')) {
      if (!(await handleLoadDemo())) return;
      setLastMsg(`${dict.ui.loadedSample}: SLD-S01`);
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
      setLastMsg(`${dict.ui.unknownCommand}: ${cmd}`);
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

  const allParts = artifacts.filter((a) => a.kind === 'part');
  const selectedFeature: FeatureItem | null =
    part?.snapshot?.features?.find((f) => f.featureId === selectedFeatureId) ||
    part?.snapshot?.features?.[0] ||
    null;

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
            <span className="os-brand-sub">{dict.appSubtitle} • v1.2.0</span>
          </div>
        </div>

        <nav className="os-toolbar-group" aria-label={dict.ui.modes}>
          <button className={`btn btn-sm ${mode === 'solid' ? 'btn-active' : ''}`} data-testid="mode-solid" onClick={() => setMode('solid')}>
            <Box size={13} /> {dict.modeSolid}
          </button>
          <button className={`btn btn-sm ${mode === 'sketch' ? 'btn-active' : ''}`} data-testid="mode-sketch" onClick={() => setMode('sketch')}>
            <Layers size={13} /> {dict.modeSketch}
          </button>
          <button
            data-testid="mode-section"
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
          <button className={`btn btn-sm ${mode === 'assembly' ? 'btn-active' : ''}`} data-testid="mode-assembly" onClick={() => setMode('assembly')}>
            <Layers size={13} /> {dict.mates.mode}
          </button>
        </nav>

        <div className="os-toolbar-group">
          <select
            className="select"
            aria-label={dict.ui.project}
            value={projectId}
            onChange={(e) => void refreshProjectState(e.target.value)}
          >
            {projects.map((p) => (
              <option key={p.projectId} value={p.projectId}>{p.name}</option>
            ))}
          </select>
          <button
            className="btn btn-sm"
            onClick={() => void handleLoadDemo()}
          >
            {dict.btnNewDemo}
          </button>
          <button
            className="btn btn-sm"
            data-testid="new-empty-project-btn"
            onClick={() => void handleCreateEmptyProject()}
          >
            <FolderPlus size={12} /> {dict.btnEmptyProject}
          </button>
        </div>

        <div className="os-spacer" />

        <div className="os-toolbar-group">
          <select
            className="select"
            data-testid="language" aria-label={dict.ui.language}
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
            // On a server the role comes with the session and is not a matter of choice
            disabled={session !== null}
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
            onClick={() => void handleSaveRevision(dict.labelSaved)}
          >
            <Save size={12} /> {dict.btnSave}
          </button>

          <button
            className="btn btn-sm"
            onClick={async () => {
              if (!projectId) return;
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
          <button
            className="btn btn-sm"
            data-testid="import-package"
            disabled={importing || !can(auth, 'edit')}
            onClick={() => packageInput.current?.click()}
          >
            <Upload size={12} /> {dict.ui.openPackage}
          </button>
          <input
            ref={packageInput}
            type="file"
            accept=".zip,application/zip"
            aria-label={dict.ui.openPackage}
            data-testid="import-package-file"
            hidden
            onChange={(e) => {
              void handleImportPackage(e.target.files?.[0]);
              e.target.value = '';
            }}
          />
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
            {/* Project Parts Selector & Creator */}
            <div className="os-row" style={{ marginBottom: 6 }}>
              <input
                className="input"
                style={{ flex: 1, minWidth: 80 }}
                placeholder={dict.ui.newPartPlaceholder}
                value={newPartTitle}
                onChange={(e) => setNewPartTitle(e.target.value)}
                aria-label={dict.ui.newPartTitle}
              />
              <button className="btn btn-sm" data-testid="new-part-btn" onClick={() => void handleCreateNewPart([])}>
                <Plus size={11} /> Part
              </button>
            </div>
            {allParts.length > 0 && (
              <>
                <div className="os-tree-group-label">{dict.ui.parts} ({allParts.length})</div>
                <ul className="os-tree" role="tree" data-testid="project-parts" aria-label={dict.ui.projectParts}>
                  {allParts.map((ap) => (
                    <li
                      key={ap.artifactId}
                      role="treeitem"
                      tabIndex={0}
                      aria-selected={activePartId === ap.artifactId}
                      className="os-tree-item"
                      onClick={() => void refreshProjectState(projectId, ap.artifactId, activeAsmId)}
                    >
                      <span className="os-tree-label os-mono" style={{ fontSize: 11 }}>{ap.artifactId}</span>
                      <span className="badge badge-neutral">r{ap.currentRev}</span>
                    </li>
                  ))}
                </ul>
              </>
            )}

            {part && (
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
                        {dict.ui.states[feat.state] ?? feat.state}
                      </span>
                    </li>
                  ))}
                </ul>

                <div className="os-tree-group-label">{dict.treeFaces}</div>
                <ul className="os-tree" role="tree" aria-label={dict.treeFaces}>
                  {facesToChoose(part).map((f) => {
                    const isPicked = picked?.topoRef.canonical === f.topoRef.canonical;
                    const isHint = hint?.topoRef.canonical === f.topoRef.canonical;
                    return (
                      <li
                        key={f.topoRef.canonical}
                        role="treeitem"
                        tabIndex={0}
                        aria-selected={isPicked}
                        className={`os-tree-item${isHint ? ' os-tree-item-hint' : ''}`}
                        title={f.topoRef.canonical}
                        data-face={f.topoRef.canonical}
                        onClick={() => handlePickFace(f.topoRef.canonical)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            handlePickFace(f.topoRef.canonical);
                          }
                        }}
                      >
                        <span className="os-tree-label os-mono" style={{ fontSize: 11 }}>
                          {f.topoRef.featureId} · {f.topoRef.localKey}
                          <span className="os-face-place">{faceText(f, units, locale, dict)}</span>
                        </span>
                        {isHint && <span className="badge badge-neutral">{dict.face.hint}</span>}
                        <span className="badge badge-neutral">{f.loopCount} L</span>
                      </li>
                    );
                  })}
                </ul>
              </>
            )}

            {occurrences.length > 0 && (
              <>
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

        {/* Center: Viewport / Arbitrary Sketch / Empty State + Keyboard Command Bar */}
        <section className="os-viewport-pane" aria-label={dict.ui.workspace}>
          {storage === 'failed' && (
            <div className="os-error-banner" role="alert" data-testid="queue-not-stored">
              {dict.conflict.notStored} {dict.conflict.notStoredNext}
            </div>
          )}

          {errorBanner && (
            <div className="os-error-banner" role="alert">
              <div>
                <strong>{dict.errorCause}: {errorBanner.cause}</strong>
                <div>{dict.errorSafety}: {claim(errorBanner.safety)}</div>
                <div>{dict.errorNext}: {errorBanner.next}</div>
              </div>
              <button className="btn btn-sm" onClick={() => setErrorBanner(null)}>OK</button>
            </div>
          )}

          {mode === 'sketch' ? (
            <SketchEditor2D
              key={`${auth.userId}:${part?.artifactId ?? 'new'}`}
              auth={auth}
              dict={dict}
              locale={locale}
              draftKey={part?.artifactId ?? 'new'}
              initialSketch={part?.snapshot?.sketches ? Object.values(part.snapshot.sketches)[0] : null}
              onApplyProfileToPart={(kind, prof, dist, sk) => void handleApplySketchProfile(kind, prof, dist, sk)}
              onError={handleProblem}
            />
          ) : mode === 'assembly' ? (
            <AssemblyEditor
              key={asm?.artifactId ?? 'none'}
              auth={auth}
              dict={dict}
              locale={locale}
              units={units}
              asm={asm}
              assemblies={artifacts.filter((a) => a.kind === 'assembly')}
              parts={allParts}
              canEdit={can(auth, 'edit') && !creatingAssembly}
              draft={(asm && asmDrafts[asm.artifactId]) || null}
              queued={queuedSnapshot}
              onDraft={setAsmDraft}
              onSave={(next) => void submitAssembly(next)}
              onSelect={(id) => void refreshProjectState(projectId, activePartId, id)}
              onCreate={() => void handleCreateAssembly()}
              onError={handleProblem}
            />
          ) : !part ? (
            <div className="os-empty">
              <Box size={40} color="#1456b8" />
              <h2>{dict.emptyTitle}</h2>
              <p style={{ maxWidth: 420, color: 'var(--ink-secondary)' }}>{dict.emptyBody}</p>
              <div className="os-row">
                <button className="btn btn-primary" data-testid="empty-start-sketch-btn" onClick={() => setMode('sketch')}>
                  <Layers size={14} /> {dict.ui.openSketch}
                </button>
                <button
                  className="btn"
                  onClick={() => void handleCreateNewPart([])}
                >
                  {dict.emptyCta}
                </button>
              </div>
            </div>
          ) : (
            <div className="os-canvas-wrap">
              <div className="os-metrics-hud" data-testid="metrics-hud">
                <div className="os-metric">
                  <span className="os-metric-label">{dict.labelVolume}</span>
                  <span className="os-metric-val" data-testid="volume-value">{volumeDisplay}</span>
                </div>
                <div className="os-metric">
                  <span className="os-metric-label">{dict.labelLoops}</span>
                  <span className="os-metric-val" data-testid="loops-value">{(picked ?? hint)?.loopCount ?? 0}</span>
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
                      max={14}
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
                  {dict.ui.sectionCuts}: <strong>{sectionSummary.cutOccurrenceCount}</strong> • {formatLocaleNumber(sectionSummary.elapsedMs, locale, 1)} {dict.ui.milliseconds}
                </div>
              )}

              <Viewport3D
                label={dict.ui.viewport}
                mesh={part?.mesh}
                selectedFaceRef={picked?.topoRef.canonical ?? null}
                hintFaceRef={hint?.topoRef.canonical ?? null}
                onSelectFace={handlePickFace}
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
          allParts={allParts}
          selectedFeature={selectedFeature}
          units={units}
          pickedFace={picked}
          hintFace={hint}
          occurrences={occurrences}
          bomLines={bomLines}
          transfers={transfers}
          auditLogs={auditLogs}
          revisions={revisions}
          conflictPanel={
            <ConflictPanel
              dict={dict}
              locale={locale}
              projects={projects}
              conflicts={openConflicts}
              entries={preservedEntries}
              stored={storage === 'ok'}
              onMerge={(c, merged) => handleResolveConflict(c, 'manual_merge', merged)}
              onSaveCopy={(c) => handleResolveConflict(c, 'save_copy')}
              onRefresh={handleRefreshConflict}
              onCompare={handleCompareEntry}
              onResend={handleResend}
              onDiscard={handleDiscard}
            />
          }
          onUpdateFeatureHeight={(fid, h) => void updateFeatureHeight(fid, h)}
          onPreviewFeatureHeight={(fid, h) => void previewFeatureHeight(fid, h)}
          onAddFeature={(feat) => void handleAddFeature(feat)}
          onDeleteFeature={(fid) => void handleDeleteFeature(fid)}
          onForkDraftRevision={() => void handleSaveRevision(`Created new draft revision for ${part?.artifactId}`)}
          onSplitFace={() => void handleSplitFace()}
          onConfirmContour={() => void handleConfirmContour()}
          onOpenRebind={() => setRebindOpen(true)}
          rebindStep={rebindStep}
          onRebindStep={() => void handleRebindStep()}
          onExportFormat={(fmt) => void handleExportFormat(fmt)}
          onToggleOccVisibility={handleToggleOccVisibility}
          onAddOccurrence={(pid, prev) => void handleAddOccurrence(pid, prev)}
          onTriggerRoute={(r) => void handleTriggerRoute(r)}
          onAcceptTransfer={async (tid) => {
            try {
              await api.acceptTransfer(auth, tid);
              await refreshProjectState(projectId, activePartId, activeAsmId);
            } catch (err) {
              handleProblem(err);
            }
          }}
          onTransitionStatus={async (st, reason) => {
            if (!part) return;
            try {
              await api.transitionStatus(auth, part.artifactId, st, reason);
              await refreshProjectState(projectId, part.artifactId, activeAsmId);
            } catch (err) {
              handleProblem(err);
            }
          }}
          onExportAudit={async () => {
            try {
              const { blob, filename } = await api.downloadBinary(auth, '/v1/audit/export?fmt=json', 'GET');
              downloadBlob(blob, filename);
              await refreshProjectState(projectId, activePartId, activeAsmId);
            } catch (err) {
              handleProblem(err);
            }
          }}
          onRefreshAudit={() => void refreshProjectState(projectId, activePartId, activeAsmId)}
        />
      </main>

      {/* Bottom Status Bar */}
      <footer className="os-statusbar">
        <span data-testid="save-state" data-unsent={unsent}><strong>{dict.labelSaveState}:</strong> {!unsent ? dict.labelSaved : storage === 'failed' || draftRefused ? dict.conflict.notStored : storage === 'checking' ? '…' : dict.ui.notSent}</span>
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
          data-testid="offline-toggle"
          onClick={() => setOffline((v) => !v)}
        >
          {offline ? <CloudOff size={11} /> : <Wifi size={11} />}
          {offline ? dict.syncStatusOffline : dict.syncStatusOnline}
        </button>
        <span className="os-mono" data-testid="outbox-count">
          {dict.labelOfflineQueue}: {ownEntries.length}
        </span>
        {attentionCount > 0 && (
          <button className="btn btn-danger btn-sm" data-testid="conflict-indicator" onClick={() => setInspectorTab('revs')}>
            <AlertTriangle size={11} /> {dict.conflict.indicator}: {attentionCount}
          </button>
        )}
        <span className="os-mono" data-testid="almaty-clock">
          {formatDateAlmaty(nowIso, locale)} (Asia/Almaty)
        </span>
        <span className="os-spacer" />
        <span style={{ color: 'var(--ink-muted)' }}>{lastMsg}</span>
      </footer>

      {rebindOpen && part?.rebuild?.diagnostics?.[0] && (
        <RebindModal
          diagnostic={part.rebuild.diagnostics[0]}
          availableFaces={part.metrics.faces}
          units={units}
          locale={locale}
          dict={dict}
          onClose={() => setRebindOpen(false)}
          onConfirm={(fid, ref) => void handleRebindConfirm(fid, ref)}
        />
      )}
    </div>
  );
}
export default App;
