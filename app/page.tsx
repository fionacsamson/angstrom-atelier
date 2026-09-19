'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import dynamic from 'next/dynamic';
import { ArrowDownToLine, ArrowUpRight, BookOpen, Box, ChevronLeft, ChevronRight, CircleHelp, Crosshair, FlaskConical, Layers3, LoaderCircle, Maximize2, Pause, Play, Plus, RotateCcw, Search, Settings2, Square, Waves, X } from 'lucide-react';
import { displayResidue, exactSiteSelection, installStreamTopology, latestAnalysisFrame, mergeFrames, structureFromPdb, type Frame, type Pocket, type Trajectory } from '@/lib/molecular';
import { api, eventUrl, eventProtocols, exportFrame, session, trajectory, type Budget, type Health, type Run } from '@/lib/api';

import ProteinImport from '@/components/protein-import';
import DesignWorkbench from '@/components/design-workbench';
import { overlayMatches, candidateName, type CandidateOverlay, type DesignJob, type DesignCandidate } from '@/lib/design';
import { BUILTIN_TARGETS, displayTarget, type ProteinTarget } from '@/lib/targets';

const ProteinViewer = dynamic(() => import('@/components/protein-viewer'), { ssr: false, loading: () => <div className="canvas-loading"><LoaderCircle className="spin" /> Preparing the molecular viewer</div> });
const activeStates = new Set(['queued', 'starting', 'running', 'preparing', 'dispatching', 'cancelling', 'stopping', 'reconciling']);

export default function Home() {
  const [targetId, setTargetId] = useState('1M47');
  const [targets, setTargets] = useState<ProteinTarget[]>(BUILTIN_TARGETS);
  const [importOpen, setImportOpen] = useState(false);
  const [starters, setStarters] = useState<{ targetId: string }[]>([]);
  const closeImport = useCallback(() => setImportOpen(false), []);
  const [query, setQuery] = useState('');
  const [data, setData] = useState<Trajectory | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [budget, setBudget] = useState<Budget | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [run, setRun] = useState<Run | null>(null);
  const [position, setPosition] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(8);
  const [selected, setSelected] = useState<number | null>(null);
  const [showPockets, setShowPockets] = useState(true);
  const [representation, setRepresentation] = useState('complex');
  const [surfaceMode, setSurfaceMode] = useState('solid');
  const [cutDepth, setCutDepth] = useState(50);
  const [rotate, setRotate] = useState(false);
  const [reset, setReset] = useState(0);
  const [focus, setFocus] = useState(0);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [online, setOnline] = useState(false);
  const [connected, setConnected] = useState(false);
  const [panel, setPanel] = useState<'setup' | 'method' | null>(null);
  const [overlay, setOverlay] = useState<CandidateOverlay | null>(null);
  const [fps, setFps] = useState(0);
  const dialogRef = useRef<HTMLElement>(null);
  const skipStatic = useRef(false);
  const selectionEpoch = useRef(0), targetRef = useRef(targetId), autoLoaded = useRef('');
  targetRef.current = targetId;
  const exploration = useRef<{ data: Trajectory; run: Run | null; position: number } | null>(null);
  const dataRef = useRef(data), playingRef = useRef(playing), positionRef = useRef(position);
  dataRef.current = data; playingRef.current = playing; positionRef.current = position;
  const target = targets.find(t => t.id === targetId) || BUILTIN_TARGETS[0];
  const currentIndex = Math.max(0, data?.frames.findLastIndex(f => f.seq <= position) ?? 0);
  const frame = data?.frames[currentIndex];
  const next = data?.frames[currentIndex + 1];
  const displayPosition = currentIndex + (next?.seq === (frame?.seq ?? 0) + 1 ? Math.max(0, Math.min(1, position - (frame?.seq ?? 0))) : 0);
  const measurementFrame = latestAnalysisFrame(data?.frames || [], frame);
  const selectedMeasurement = selected === null ? undefined : exactSiteSelection(measurementFrame, selected);
  const pocket = selectedMeasurement?.pocket;
  const inspectionFrame = selectedMeasurement?.frame;
  const firstSeq = data?.frames[0]?.seq ?? 0;
  const lastSeq = data?.frames.at(-1)?.seq ?? 0;
  const isFixture = !!data?.runId?.startsWith('fixture-');
  const isPreview = !!data?.metadata.preview;
  const isStarter = !!data?.metadata.starterLibrary;
  const preparing = run?.config?.workerPhase === 'prepare';
  const ready = !!health?.approvedTargetIds?.includes(targetId);
  const hasStarter = starters.some(s => s.targetId === targetId);
  const running = !!run && activeStates.has(run.status);
  const canLaunch = !!health?.canLaunch && ready && !running;
  const canPrepare = !!health?.canPrepare && !running && !ready && (target.builtin || !!target.suitability?.canPrepare);
  const buffering = playing && position >= lastSeq && running;
  const analysisSummary = useMemo(() => {
    const frames = data?.frames || [];
    const complete = frames.filter(f => f.analysisStatus === 'complete').length;
    const failed = frames.filter(f => f.analysisStatus === 'failed').length;
    const pending = frames.filter(f => f.analysisStatus === 'pending').length;
    return `${complete} analyzed · ${pending} pending${failed ? ` · ${failed} failed` : ''} in this window`;
  }, [data]);
  const activeJobs = runs.filter(item => activeStates.has(item.status) || item.status === 'needs_attention');
  const visibleTargets = targets.filter(t => `${t.name} ${t.id} ${t.short}`.toLowerCase().includes(query.toLowerCase()));
  const siteHistory = useMemo(() => {
    const map = new Map<number, { pocket: Pocket; frame: Frame; count: number }>();
    for (const f of data?.frames || []) for (const p of f.pockets) {
      if (p.persistent === false) continue;
      const old = map.get(p.id); map.set(p.id, { pocket: p, frame: f, count: (old?.count || 0) + 1 });
    }
    return [...map.values()].sort((a, b) => b.count - a.count);
  }, [data]);

  useEffect(() => {
    if (!panel) return;
    const previous = document.activeElement as HTMLElement | null;
    const dialog = dialogRef.current;
    const focusable = () => Array.from(dialog?.querySelectorAll<HTMLElement>('button:not(:disabled), a[href], input:not(:disabled), select:not(:disabled), [tabindex="0"]') || []);
    focusable()[0]?.focus();
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); setPanel(null); }
      if (event.key === 'Tab') {
        const items = focusable(), first = items[0], last = items.at(-1);
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
      }
    };
    document.addEventListener('keydown', handleKey);
    return () => { document.removeEventListener('keydown', handleKey); if (previous?.isConnected) previous.focus(); };
  }, [panel]);

  const refreshService = useCallback(async () => {
    try {
      await session();
      const [h, b, r, t, library] = await Promise.all([api<Health>('/api/health'), api<Budget>('/api/budget'), api<Run[]>('/api/runs'), api<Record<string, unknown>[]>('/api/targets'), api<{ targetId: string }[]>('/api/library')]);
      setHealth(h); setBudget(b); setRuns(r); setTargets(t.map(displayTarget)); setStarters(library); setOnline(true);
      setRun(old => old ? r.find(item => item.runId === old.runId) || old : old);
    } catch { setOnline(false); }
  }, []);
  useEffect(() => { void refreshService(); const id = setInterval(() => void refreshService(), 10000); return () => clearInterval(id); }, [refreshService]);

  useEffect(() => {
    if (skipStatic.current) { skipStatic.current = false; return; }
    let cancelled = false;
    selectionEpoch.current++; exploration.current = null; autoLoaded.current = ''; setOverlay(null); setData(null); setSelected(null); setPlaying(false); setPosition(0); setRun(null); setError('');
    const load = targetId.startsWith('custom-') ? api<Trajectory>(`/api/targets/${targetId}/structure`) : fetch(`/data/${targetId}.pdb`).then(r => { if (!r.ok) throw new Error('The deposited structure could not be loaded.'); return r.text(); }).then(text => structureFromPdb(text, targetId));
    load.then(result => { if (!cancelled) setData(result); }).catch(e => { if (!cancelled) setError(e.message); });
    return () => { cancelled = true; };
  }, [targetId]);

  // Open available measured motion automatically; importing a new protein never invents dynamics.
  useEffect(() => {
    if (!online || !data?.metadata.preview || data.pdbId !== target.pdbId || autoLoaded.current === targetId) return;
    const saved = runs.find(r => r.targetId === targetId && (r.frameCount || 0) > 1 && r.phase === 'production' && r.config?.workerPhase !== 'prepare' && r.config?.profile !== 'baseline');
    if (!hasStarter && !saved) return;
    autoLoaded.current = targetId;
    let cancelled = false, completed = false;
    const request = hasStarter ? api<Trajectory>('/api/library/' + targetId + '/trajectory', { signal: AbortSignal.timeout(30000) }) : trajectory(saved!.runId, Math.max(-1, (saved!.lastSeq || 0) - 399));
    request.then(d => { if (!cancelled && dataRef.current?.metadata.preview) { completed = true; setData(d); setRun(saved && !hasStarter ? saved : { runId: d.runId!, targetId, phase: 'fixture', status: 'fixture' }); setPosition(d.frames[0].seq); setPlaying(!window.matchMedia('(prefers-reduced-motion: reduce)').matches); } }).catch(() => { autoLoaded.current = ''; /* Explicit replay controls remain available. */ });
    return () => { cancelled = true; if (!completed && autoLoaded.current === targetId) autoLoaded.current = ''; };
  }, [targetId, online, hasStarter, data?.pdbId, !!data?.metadata.preview]);

  useEffect(() => {
    if (!run) {
      const preparation = runs.find(item => item.targetId === targetId && item.config?.workerPhase === 'prepare' && activeStates.has(item.status));
      if (preparation) setRun(preparation);
    }
  }, [runs, targetId, run]);

  useEffect(() => {
    if (!playing) return;
    let raf = 0, last = performance.now();
    const tick = (now: number) => {
      const dt = Math.min((now - last) / 1000, .1); last = now;
      const frames = dataRef.current?.frames || [];
      if (frames.length > 1) setPosition(p => Math.min(frames.at(-1)!.seq, Math.max(frames[0].seq, p) + speed * dt));
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick); return () => cancelAnimationFrame(raf);
  }, [playing, speed]);

  useEffect(() => {
    if (!run || run.runId.startsWith('fixture-') || run.config?.workerPhase === 'prepare' || (dataRef.current?.metadata.starterLibrary || dataRef.current?.metadata.designSnapshot)) return;
    let cancelled = false, socket: WebSocket | null = null, retry: ReturnType<typeof setTimeout> | undefined;
    let pending: { frame: Omit<Frame, 'xyz'>; atomCount: number; byteLength: number } | null = null;
    const id = run.runId;
    const applyFrame = (incoming: Frame) => {
      if (incoming.runId !== id) return;
      setData(old => {
        if (!old || old.runId !== id) return old;
        // Paused exploration remains fixed; all incoming frames are still durable in the API.
        if (!playingRef.current && old.frames.length) return old;
        const frames = mergeFrames(old.frames, [incoming]);
        return { ...old, frames };
      });
    };
    const connect = async () => {
      if (cancelled) return;
      try {
        const current = await api<Run>(`/api/runs/${id}`);
        if (cancelled) return;
        setRun(current);
        if (!dataRef.current || dataRef.current.runId !== id || !dataRef.current.frames.length) {
          try {
            const d = await trajectory(id, Math.max(-1, (current.lastSeq ?? 0) - 399));
            if (!cancelled && d.atoms.length) { setData(d); setPosition(d.frames[0]?.seq || 0); }
          } catch { /* A newly queued run has not produced topology yet. */ }
        }
        const after = dataRef.current?.runId === id ? dataRef.current.frames.at(-1)?.seq ?? -1 : -1;
        socket = new WebSocket(eventUrl(id, after), eventProtocols()); socket.binaryType = 'arraybuffer';
        socket.onopen = () => setConnected(true);
        socket.onmessage = e => {
          if (cancelled) return;
          if (e.data instanceof ArrayBuffer) {
            if (!pending || e.data.byteLength !== pending.byteLength || pending.byteLength !== pending.atomCount * 12) { pending = null; setError('A coordinate packet failed validation. Reconnecting to stored frames.'); socket?.close(); return; }
            const view = new DataView(e.data), xyz = Array.from({ length: pending.atomCount }, (_, i) => [0, 1, 2].map(k => view.getFloat32((i * 3 + k) * 4, true)));
            if (!xyz.every(p => p.every(Number.isFinite))) { pending = null; socket?.close(); return; }
            applyFrame({ ...pending.frame, xyz } as Frame); pending = null; return;
          }
          const event = JSON.parse(e.data);
          if (event.runId && event.runId !== id) return;
          if (event.type === 'topology') setData(old => installStreamTopology(old, event.topology));
          if (event.type === 'frame') pending = event;
          if (event.type === 'analysis') setData(old => old?.runId === id ? { ...old, frames: old.frames.map(f => f.seq === event.frameSeq ? { ...f, pockets: event.pockets, analysisStatus: event.analysisStatus, analysis: { analyzedAt: event.analyzedAt } } : f) } : old);
          if (event.type === 'status') setRun(old => old?.runId === id ? { ...old, ...event } : old);
        };
        socket.onclose = () => { setConnected(false); if (!cancelled) retry = setTimeout(() => void connect(), 3000); };
        socket.onerror = () => socket?.close();
      } catch { if (!cancelled) retry = setTimeout(() => void connect(), 3000); }
    };
    void connect();
    return () => { cancelled = true; clearTimeout(retry); socket?.close(); setConnected(false); };
  }, [run?.runId]);

  useEffect(() => {
    if (selected === null) setSurfaceMode(mode => mode === 'pocket' ? 'solid' : mode);
  }, [selected]);

  useEffect(() => { if (data?.frames.length && position < firstSeq) setPosition(firstSeq); }, [data?.frames.length, firstSeq, position]);

  useEffect(() => {
    if (playing && !running && data && data.frames.length > 1 && position >= lastSeq) setPlaying(false);
  }, [playing, running, data, position, lastSeq]);
  async function imported(item: { id: string }) {
    await refreshService(); setTargetId(item.id); setNotice('Protein saved. Review preparation notes, then prepare it for live dynamics.');
  }
  async function prepare() {
    setBusy('prepare'); setError('');
    try {
      const result = await api<Run>(`/api/targets/${targetId}/prepare`, { method: 'POST', body: JSON.stringify({ seed: 42, wallSeconds: 1800 }), signal: AbortSignal.timeout(90000) });
      setRun(result); setPlaying(false); setNotice('Preparation started: minimization, equilibration, and geometry checks. You can keep exploring while it runs.'); await refreshService();
    } catch (e) { setError((e as Error).message); } finally { setBusy(''); }
  }
  async function loadStarter() {
    selectionEpoch.current++; setOverlay(null);
    setBusy('starter'); setError('');
    try {
      const d = await api<Trajectory>(`/api/library/${targetId}/trajectory`, { signal: AbortSignal.timeout(30000) });
      setData(d); setRun({ runId: d.runId!, targetId, phase: 'fixture', status: 'fixture' }); setPosition(d.frames[0].seq); setSelected(null); setPlaying(true);
      setNotice('Starter replay · measured explicit-solvent MD and fpocket cavities. Select a site to inspect its exact frame.');
    } catch (e) { setError((e as Error).message); } finally { setBusy(''); }
  }
  async function loadRecording() {
    selectionEpoch.current++; setOverlay(null);
    setBusy('recording'); setError('');
    try {
      const d = await api<Trajectory>('/api/fixtures/1UBQ');
      if (targetId !== '1UBQ') { skipStatic.current = true; setTargetId('1UBQ'); }
      setData(d); setPosition(d.frames[0].seq); setSelected(null); setRun({ runId: d.runId!, targetId: '1UBQ', phase: 'fixture', status: 'complete' }); setPlaying(true);
      setNotice('Recorded OpenMM • 20 ps • implicit solvent • heuristic cavity detector. This is a development fixture.');
    } catch (e) { setError((e as Error).message); } finally { setBusy(''); }
  }
  async function launch() {
    selectionEpoch.current++; setOverlay(null);
    setBusy('launch'); setError('');
    try {
      const result = await api<Run>('/api/runs', { method: 'POST', body: JSON.stringify({ targetId, seed: 42, durationNs: 5, phase: 'production', wallSeconds: 1800 }) });
      setData(null); setRun(result); setSelected(null); setPosition(0); setPlaying(true); setNotice('Simulation requested. Fresh production frames appear after the prepared system starts.'); await refreshService();
    } catch (e) { setError((e as Error).message); } finally { setBusy(''); }
  }
  async function stop(item: Run | null = run) {
    if (!item) return; setBusy('stop');
    try { const status = await api<Run>(`/api/runs/${item.runId}/cancel`, { method: 'POST' }); setRun(old => old?.runId === item.runId ? { ...old, ...status } : old); setNotice('Stop requested. Saving completed work.'); await refreshService(); } catch (e) { setError((e as Error).message); } finally { setBusy(''); }
  }
  function selectSite(p: Pocket, f: Frame | undefined = measurementFrame) {
    const source = exactSiteSelection(f, p.id);
    if (!source) return;
    selectionEpoch.current++; setOverlay(null); setPlaying(false); setPosition(source.frameSeq); setSelected(source.pocketId); setSurfaceMode('solid'); setFocus(v => v + 1);
  }
  function hideCandidate() {
    selectionEpoch.current++; setOverlay(null); setSurfaceMode('solid');
  }
  async function save() {
    const source = selectedMeasurement?.frame ?? frame;
    if (!source || !data?.runId) return; setBusy('export'); setError('');
    try { await exportFrame(data.runId, source.seq, selectedMeasurement?.pocketId, 'small-molecule'); setNotice(`Design package saved from frame ${source.seq} at ${source.timePs.toFixed(2)} ps.`); } catch (e) { setError((e as Error).message); } finally { setBusy(''); }
  }
  async function previewCandidate(job: DesignJob, candidate: DesignCandidate) {
    const epoch = ++selectionEpoch.current, requestedTarget = targetId;
    const pose = candidate.poses?.[0];
    if (!pose?.xyz?.length || pose.atoms.length !== pose.xyz.length) throw new Error('This candidate has no complete display pose.');
    const d = await api<Trajectory>(`/api/designs/${job.runId}/source`);
    if (epoch !== selectionEpoch.current || targetRef.current !== requestedTarget) return;
    const exact = d.frames[0];
    if (!exact || exact.seq !== job.source.frameSeq || exact.segmentId !== job.source.segmentId || d.runId !== job.source.runId || d.metadata.topologyHash !== (job.source.topologyHash)) throw new Error('The candidate source frame did not pass identity checks.');
    if (targetId !== job.source.targetId) { skipStatic.current = true; setTargetId(job.source.targetId); }
    if (data && !data.metadata.designSnapshot && data.frames.length > 1) exploration.current = { data, run, position };
    setRepresentation('complex'); setSurfaceMode('pocket');
    setData(d); setPosition(exact.seq); setPlaying(false); setSelected(job.source.pocketId); setFocus(v => v + 1);
    setRun({ runId: d.runId!, targetId: job.source.targetId, status: 'fixture', phase: 'fixture' });
    setOverlay({ key: `${job.runId}:${candidate.id}`, name: candidateName(candidate), source: job.source, pose, workflow: job.workflow, topologyHash: d.metadata.topologyHash });
    setNotice(job.workflow === 'small-molecule' ? 'Predicted docked pose on its exact measured target frame.' : 'Predicted binder aligned to its source frame. Target RMSD and clashes record differences after refolding.');
    if (window.innerWidth <= 720) requestAnimationFrame(() => document.querySelector('.viewer-wrap')?.scrollIntoView({ behavior: 'smooth', block: 'center' }));
  }
  function resumeExploration() {
    selectionEpoch.current++; setOverlay(null); setSelected(null); setSurfaceMode('solid');
    const saved = exploration.current;
    if (saved && saved.data.pdbId === data?.pdbId) { setData(saved.data); setRun(saved.run); setPosition(saved.position >= (saved.data.frames.at(-1)?.seq ?? 0) ? saved.data.frames[0].seq : saved.position); setPlaying(true); exploration.current = null; }
    else if (hasStarter) void loadStarter();
    else if (data?.runId) void openRun(runs.find(r => r.runId === data.runId) || { runId: data.runId, targetId, status: 'completed', phase: 'production' });
  }
  async function openRun(item: Run) {
    selectionEpoch.current++; setOverlay(null);
    setBusy('history'); setError('');
    try {
      const d = await trajectory(item.runId, Math.max(-1, (item.lastSeq ?? 0) - 399));
      if (targetId !== item.targetId) { skipStatic.current = true; setTargetId(item.targetId); }
      setData(d); setRun(item); setPosition(d.frames[0]?.seq || 0); setSelected(null); setPlaying(false);
    } catch (e) { setError((e as Error).message); } finally { setBusy(''); }
  }
  async function pageFrames(direction: number) {
    selectionEpoch.current++; setOverlay(null);
    if (!data?.runId || isFixture || isStarter) return; setPlaying(false); setSelected(null);
    try { const d = await trajectory(data.runId, direction < 0 ? Math.max(-1, firstSeq - 400) : lastSeq); if (d.frames.length) { setData(d); setPosition(d.frames[0].seq); } else setNotice('No further stored frames yet.'); } catch (e) { setError((e as Error).message); }
  }
  const frameMode = data?.metadata.designSnapshot ? 'Design reference' : preparing && running ? 'Preparing simulation' : isStarter ? 'Starter replay' : isPreview ? 'Structure preview' : isFixture ? 'Recorded MD' : running ? buffering ? 'Buffering' : connected ? 'Live MD' : 'Reconnecting' : data?.runId ? 'Saved trajectory' : 'Preparing';

  return <main className="atelier">
    <header className="topbar">
      <a href="/" className="wordmark" aria-label="Ångström Atelier home"><span className="brand-symbol">Å</span><span>Ångström Atelier</span></a>
      <nav className="topnav" aria-label="Workspace navigation"><span className="nav-active">Explore</span><button onClick={() => setPanel('method')}>Protocol <ArrowUpRight size={13} /></button></nav>
      <div className="header-right">{activeJobs.length > 0 && <button className="running-jobs" onClick={() => setPanel('setup')}><span />{activeJobs.length} active {activeJobs.length === 1 ? 'job' : 'jobs'}</button>}<span className="local-label">Local workspace</span><button className="icon-button" onClick={() => setPanel('setup')} aria-label="Open connection settings"><Settings2 size={18} /></button><span className="avatar">Å</span></div>
    </header>
    <div className="workspace">
      <aside className="target-sidebar">
        <div className="sidebar-heading"><span className="eyebrow">Workspace</span><span className="version">Atelier</span></div>
        <h1>Protein library</h1>
        <p className="sidebar-intro">Start with a collection. Bring your own.</p>
        <label className="search"><Search size={16} /><input value={query} onChange={e => setQuery(e.target.value)} placeholder="Find a protein" aria-label="Search protein library" /></label>
        <button className="add-protein" onClick={() => setImportOpen(true)} disabled={!online}><Plus size={17} /> Add a protein</button>
        <div className="target-list" role="group" aria-label="Protein library">
          {['Starter collection', 'My proteins'].map((section, index) => <div className="library-group" key={section}><span className="eyebrow">{section}</span>{visibleTargets.filter(t => t.builtin === (index === 0)).map(t => <button key={t.id} className={`target-item ${targetId === t.id ? 'selected' : ''}`} onClick={() => setTargetId(t.id)} aria-pressed={targetId === t.id}><span className="target-copy"><strong>{t.name}</strong><span>{t.pdbId} <i /> {t.residues} residues</span></span><span className="target-glyph" aria-hidden="true"><Waves size={21} /></span></button>)}{index === 1 && !visibleTargets.some(t => !t.builtin) && <p className="empty-small">{query ? 'No imported proteins match.' : 'Add a PDB ID, UniProt accession, or structure file.'}</p>}</div>)}
          {!visibleTargets.length && <p className="empty-small">No matching proteins.</p>}
        </div>
        <div className="target-description"><span className="pill">{target.tag}</span><p>{target.description}</p>{target.sourceUrl && <a href={target.sourceUrl} target="_blank" rel="noreferrer">View source structure <ArrowUpRight size={13} /></a>}{target.suitability?.reasons.map(reason => <p className="caution" key={reason}>{reason}</p>)}{target.suitability?.warnings.length ? <details className="import-details"><summary>Preparation notes</summary>{target.suitability.warnings.map(warning => <p key={warning}>{warning}</p>)}</details> : null}</div>
        <div className="sidebar-bottom">
          <div className="compute-heading"><span>Cloud compute</span><button onClick={() => setPanel('setup')} aria-label="Cloud connection details"><CircleHelp size={14} /></button></div>
          <div className="compute-status"><span className={`connection-light ${ready ? 'ready' : ''}`} />{!online ? 'Local service offline' : !health?.modalConfigured ? 'Connect Modal to begin' : running && preparing ? 'Preparation in progress' : !ready ? 'Preparation required' : 'Ready for live MD'}</div>
          <div className="budget-line"><span>Compute budget</span><span>${(budget?.committedUsd || 0).toFixed(2)} <small>/ $40</small></span></div><div className="budget-track"><span style={{ width: `${Math.min(100, (budget?.committedUsd || 0) / 40 * 100)}%` }} /></div>
          <span className="budget-note">$50 workspace allowance · shared compute ledger</span>
          {ready ? <button className="launch-button" disabled={!canLaunch || !!busy} onClick={() => void launch()}>{busy === 'launch' ? <LoaderCircle size={16} className="spin" /> : <Play size={14} fill="currentColor" />} Start live simulation</button> : <button className="launch-button" disabled={!canPrepare || !!busy} onClick={() => void prepare()}>{busy === 'prepare' || (preparing && running) ? <LoaderCircle size={16} className="spin" /> : <FlaskConical size={16} />} {preparing && running ? 'Preparing protein…' : target.preparation?.status === 'preparation_incomplete' ? 'Continue preparation' : 'Prepare for simulation'}</button>}
          {!ready && target.preparation?.review?.failures.map(failure => <p className="caution" key={failure}>{failure}</p>)}
          {!ready && <span className="budget-note">Preparation checks a 1.6 ns equilibration before live MD. Each job reserves at most 30 minutes of compute.</span>}
          {!canLaunch && <button className="text-button" onClick={() => setPanel('setup')}>View setup steps <ArrowUpRight size={13} /></button>}
        </div>
      </aside>
      <section className="main-surface" aria-label="Protein exploration">
        <div className="viewer-heading"><div><div className="breadcrumb">{target.builtin ? 'Starter collection' : 'My proteins'} <span>/</span> {target.pdbId}</div><h2>{target.name}<span>{target.species}</span></h2></div><div className={`mode-badge ${running ? 'live' : ''}`}><span />{frameMode}</div></div>
        <div className={"viewer-wrap" + (representation === 'complex' ? ' studio-surface' : '')}>
          <div className="viewer-metadata"><span>Chain {target.chain.trim() || '(blank)'}</span><span>{data?.caIndices.length || '—'} residues</span><span>Ångström scale</span>{showPockets && measurementFrame && <span data-measurement-frame={measurementFrame.seq} title="Highlights follow nearby atoms between analysis frames; their movement is a display approximation. Select a site to inspect the exact measured conformation.">{isFixture ? 'Heuristic sites' : 'Cavity walls'} measured at {measurementFrame.timePs.toFixed(2)} ps{measurementFrame.seq !== frame?.seq || position % 1 !== 0 ? ' · motion-tracked highlight' : ''}</span>}</div>
          {data?.frames.length ? <ProteinViewer data={data} position={displayPosition} measurementFrame={measurementFrame} selected={selected} onSelect={id => { const source = exactSiteSelection(measurementFrame, id); if (source) selectSite(source.pocket, source.frame); }} showPockets={showPockets} representation={representation} surfaceMode={surfaceMode} cutDepth={cutDepth} playing={playing} rotate={rotate} reset={reset} focus={focus} onFps={setFps} overlay={overlay} /> : <div className="canvas-loading"><LoaderCircle className="spin" /><span>{run ? 'Waiting for fresh simulation frames' : 'Loading deposited coordinates'}</span></div>}
          {overlayMatches(overlay, data || { runId: undefined, metadata: { source: '', topologyHash: '' } }, frame, position % 1) && overlay && <div className="candidate-viewer-badge"><span /><strong>{overlay.name}</strong><span>Predicted {overlay.workflow === 'small-molecule' ? 'pose' : 'binder'} · frame held</span><button onClick={hideCandidate} aria-label="Hide predicted candidate"><X size={14} /></button></div>}
          <div className="viewer-tools" aria-label="Viewer controls"><button className={rotate ? 'active' : ''} onClick={() => setRotate(v => !v)} aria-label="Toggle camera rotation" aria-pressed={rotate}><RotateCcw size={18} /></button><button onClick={() => setReset(v => v + 1)} aria-label="Reset camera"><Maximize2 size={18} /></button><span /><button className={showPockets ? 'active' : ''} onClick={() => setShowPockets(v => !v)} aria-label="Toggle cavity overlays" aria-pressed={showPockets}><Layers3 size={18} /></button></div>
          {(representation === 'surface' || representation === 'complex') && <div className="surface-controls"><label>Surface view<select aria-label="Surface visibility" value={surfaceMode} onChange={e => setSurfaceMode(e.target.value)}><option value="solid">Solid</option><option value="pocket" disabled={selected === null}>Focused cutaway</option><option value="translucent">See-through</option><option value="cutaway">Cutaway</option></select></label>{surfaceMode === 'cutaway' && <label className="cut-depth">Depth<input type="range" min="15" max="85" value={cutDepth} onChange={e => setCutDepth(Number(e.target.value))} aria-label="Cutaway depth" /></label>}</div>}
          <div className={`viewer-bottom ${representation === 'surface' ? 'with-surface' : ''}`}><div className="representation-control" role="group" aria-label="Molecule representation">{['complex', 'ribbon', 'sticks', 'spacefill', 'surface'].map(r => <button key={r} className={representation === r ? 'active' : ''} onClick={() => setRepresentation(r)} aria-pressed={representation === r}>{r === 'complex' ? 'Studio' : r === 'surface' ? 'Molecular surface' : r === 'spacefill' ? 'Surface atoms' : r[0].toUpperCase() + r.slice(1)}</button>)}</div><span className="viewer-hint">Drag to rotate <i /> Scroll to zoom</span></div>
          {isPreview && representation !== 'surface' && representation !== 'complex' && <div className="preview-note"><span className="tiny-icon"><Box size={15} /></span><div><strong>Structure preview</strong><p>Source coordinates. Start MD to explore changes.</p></div></div>}
        </div>
        <div className="timeline">
          <div className="timeline-top"><div className="time-value">{(frame?.timePs || 0).toFixed(2)} <span>ps</span><small>simulated time</small></div><div className="timeline-actions">{running && <button className="stop-button" onClick={() => void stop()} disabled={busy === 'stop'}><Square size={12} /> Stop simulation</button>}<span className="frame-counter">{isPreview ? 'Static structure' : `Frame ${frame?.seq ?? '—'}`}</span><span className="fps">{fps ? `${fps} fps` : '— fps'}</span></div></div>
          <div className="scrubber"><button className="play-button" disabled={!data || data.frames.length < 2} onClick={() => { if (!playing && position >= lastSeq && !running) setPosition(firstSeq); selectionEpoch.current++; setOverlay(null); setPlaying(v => !v); setSelected(null); }} aria-label={playing ? 'Pause playback' : 'Play trajectory'}>{playing ? <Pause size={16} fill="currentColor" /> : <Play size={16} fill="currentColor" />}</button><input type="range" min={firstSeq} max={Math.max(firstSeq + .001, lastSeq)} step="0.01" value={Math.max(firstSeq, Math.min(lastSeq, position))} onChange={e => { selectionEpoch.current++; setOverlay(null); setPosition(Number(e.target.value)); setPlaying(false); setSelected(null); }} disabled={!data || data.frames.length < 2} aria-label="Trajectory frame" /><select value={speed} onChange={e => setSpeed(Number(e.target.value))} aria-label="Playback speed"><option value={2}>¼× speed</option><option value={4}>½× speed</option><option value={8}>1× speed</option><option value={16}>2× speed</option></select></div>
          <div className="timeline-footer">{data?.metadata.designSnapshot ? <button className="resume-exploration" onClick={resumeExploration}><Play size={13} /> Resume protein motion</button> : <span>{isPreview ? 'No dynamics have been computed for this view.' : isFixture ? 'Development replay · 20 ps · implicit solvent · heuristic cavities' : buffering ? 'Waiting for the next committed batch…' : 'Smooth playback interpolates saved coordinates; measurements use exact frames.'}</span>}{!isPreview && !isFixture && !isStarter && !data?.metadata.designSnapshot && <div><button onClick={() => void pageFrames(-1)} disabled={!firstSeq} aria-label="Earlier stored frames"><ChevronLeft size={15} /></button><button onClick={() => void pageFrames(1)} aria-label="Later stored frames"><ChevronRight size={15} /></button></div>}</div>
        </div>
        <div className="experiment-strip"><div><FlaskConical size={18} /><span><strong>{preparing && running ? 'Preparing your protein' : isStarter ? 'Starter trajectory' : isPreview ? 'Explore molecular motion' : 'Measured molecular dynamics'}</strong><span>{preparing && running ? 'Minimization → equilibration → validation' : isPreview ? hasStarter ? 'Recorded MD and measured cavities · ready to explore' : 'Prepare the structure, then start a fresh simulation' : analysisSummary}</span></span></div>{hasStarter && !isStarter ? <button onClick={() => void loadStarter()} disabled={!online || !!busy}>{busy === 'starter' ? <LoaderCircle size={15} className="spin" /> : <Play size={13} />} Explore starter</button> : <button onClick={() => setPanel('setup')}>Saved trajectories <ArrowUpRight size={14} /></button>}</div>
      </section>
      <aside className="inspector">
        <div className="inspector-heading"><span className="eyebrow">Site explorer</span><span className="count-badge">{measurementFrame?.pockets.filter(p => p.persistent !== false).length || 0}</span></div>
        {pocket && inspectionFrame ? <>
          <div className="selected-site"><span className="pocket-symbol" /><span className="eyebrow">Selected cavity</span><h3>P{String(pocket.id).padStart(2, '0')}<span>{pocket.label || 'Geometric candidate'}</span></h3><p>Observed at {inspectionFrame.timePs.toFixed(2)} ps · frame {inspectionFrame.seq}</p></div>
        <DesignWorkbench targetId={targetId} runId={data?.runId} topologyHash={data?.metadata.topologyHash} frame={inspectionFrame} pocket={pocket} online={online} overlay={overlay} onPreview={previewCandidate} onHide={hideCandidate} onBudgetChange={refreshService} onExport={() => void save()} exportBusy={busy === 'export'} />
          <details className="site-observation"><summary>Site measurements & residues</summary>
          <div className="site-metrics"><div><span>Volume</span><strong>{Math.round(pocket.volume)} <small>Å³</small></strong></div><div><span>Lining residues</span><strong>{pocket.residues.length}</strong></div><div><span>Observed persistence</span><strong>{pocket.persistence === undefined ? '—' : `${Math.round(pocket.persistence * 100)}%`}</strong></div><div><span>Volume change</span><strong>{pocket.deltaVolume == null ? '—' : `${pocket.deltaVolume > 0 ? '+' : ''}${Math.round(pocket.deltaVolume)} Å³`}</strong></div></div>
          <button className="focus-button" onClick={() => setFocus(v => v + 1)}><Crosshair size={15} /> Focus on this site</button>
          <div className="residue-section"><span className="eyebrow">Lining residues</span><div className="residue-list">{pocket.residues.map(r => <span key={r}>{displayResidue(r)}</span>)}</div></div>
          {pocket.preparationSensitive && <p className="caution">This site includes modeled residues. Its geometry may depend on preparation.</p>}
          {pocket.referenceSite && <p className="method-caption"><strong>{pocket.referenceSite.description}</strong><br />{Math.round(pocket.referenceSite.referenceResidueRecall * 100)}% of reference lining residues · {pocket.referenceSite.sourcePdbId}. Residue overlap does not establish the same geometry or affinity.</p>}
          {inspectionFrame.analysis?.analyzedAt && <p className="method-caption">Analysis started {new Date(inspectionFrame.analysis.analyzedAt).toLocaleTimeString()}. Shown after detection in at least two of three analyzed samples.</p>}
          <p className="method-caption">{isFixture ? 'Exploratory void-grid detector. These are development observations, not validated fpocket results.' : `${pocket.detector || 'fpocket'} geometry. A cavity observation does not establish binding affinity.`}</p>

          </details>
        </> : <>
          <div className="site-empty"><div className="empty-site-icon"><Crosshair size={30} strokeWidth={1} /><span /></div><h3>{isPreview ? 'Explore potential sites' : 'Explore an opening'}</h3><p>{isPreview ? 'Cavities will appear here as simulation frames are analyzed. Select one to look closer.' : 'Select a highlighted site in the viewer or choose an observation below.'}</p></div>
          {siteHistory.length > 0 ? <div className="site-list"><span className="eyebrow">Observed in this window</span>{siteHistory.slice(0, 10).map(({ pocket: p, frame: f }) => <button key={p.id} onClick={() => selectSite(p, f)}><span className="site-dot" /><span><strong>P{String(p.id).padStart(2, '0')}</strong><small>{f.timePs.toFixed(1)} ps · {p.residues.length} residues</small></span><span>{Math.round(p.volume)}<small> Å³</small></span><ChevronRight size={14} /></button>)}</div> : <div className="observation-note"><span className="eyebrow">What counts as a site?</span><p>A measured region of empty space. We track its shape and surrounding residues across actual simulation frames.</p><p>A pocket opening is an observation to investigate, not a promise of binding.</p></div>}
          {data?.runId && frame && <button className="export-snapshot" onClick={() => void save()} disabled={!!busy}><ArrowDownToLine size={15} /> Export this conformation</button>}
        </>}

        {!pocket && <DesignWorkbench targetId={targetId} runId={data?.runId} topologyHash={data?.metadata.topologyHash} frame={inspectionFrame} pocket={pocket} online={online} overlay={overlay} onPreview={previewCandidate} onHide={hideCandidate} onBudgetChange={refreshService} onExport={() => void save()} exportBusy={busy === 'export'} />}
        <div className="inspector-foot"><BookOpen size={14} /><button onClick={() => setPanel('method')}>Read the experimental protocol</button></div>
      </aside>
    </div>
    {(error || notice) && <div className={`toast ${error ? 'error' : ''}`} role={error ? 'alert' : 'status'}><span>{error || notice}</span><button onClick={() => { setError(''); setNotice(''); }} aria-label="Dismiss notification"><X size={16} /></button></div>}
    {importOpen && <ProteinImport onClose={closeImport} onImported={imported} />}
    {panel && <div className="modal-backdrop" onClick={() => setPanel(null)}><section ref={dialogRef} className="setup-modal" role="dialog" aria-modal="true" aria-label={panel === 'setup' ? 'Connection and run settings' : 'Experimental protocol'} onClick={e => e.stopPropagation()}><button className="modal-close icon-button" onClick={() => setPanel(null)} aria-label="Close dialog"><X size={20} /></button><span className="eyebrow">Ångström Atelier</span><h2>{panel === 'setup' ? 'Workspace settings' : 'The experiment'}</h2>
      {panel === 'setup' ? <><p>The interface runs on your Mac. Modal supplies the private GPU and pocket-analysis workers.</p><div className="setup-checks">{[['Local service', online], ['Modal account connected', health?.modalConfigured], ['Workspace usage cap recorded', health?.budgetConfirmed], ['Cloud workers deployed', health?.deployed], [`${target.short} preparation validated`, health?.approvedTargetIds?.includes(targetId)]].map(([label, ready]) => <div key={String(label)}><span>{label}</span><strong className={ready ? 'ready-text' : ''}>{ready ? 'Ready' : 'Pending'}</strong></div>)}</div><p className="caution">{!online ? 'Start both local processes with npm run atelier. The viewer can inspect deposited structures while the API is offline.' : health?.reason}</p><div className="command-note"><code>npm run atelier</code><code>python -m backend.cli setup</code></div><p className="method-caption">The setup command walks through account connection, budget recording, deployment, preparation, and scientific checks. No GPU run starts just by opening this page.</p><button className="focus-button" onClick={() => void refreshService()}><RotateCcw size={14} /> Refresh connections</button><button className="text-button" onClick={() => { void loadRecording(); setPanel(null); }}>Load legacy development fixture</button>{activeJobs.length > 0 && <div className="run-history"><span className="eyebrow">Active compute</span>{activeJobs.map(item => <div className="active-job-row" key={item.runId}><span>{targets.find(t => t.id === item.targetId)?.name || item.targetId}<small>{item.config?.workerPhase === 'prepare' ? 'Preparation' : 'Simulation'} · {item.status}</small></span><button onClick={() => void stop(item)} disabled={!!busy}><Square size={12} /> Stop</button></div>)}</div>}{runs.length > 0 && <div className="run-history"><span className="eyebrow">Saved trajectories</span>{runs.filter(r => r.config?.profile !== 'baseline' && (r.phase === 'fixture' || r.config?.workerPhase === 'production' || (r.phase === 'production' && !r.config?.workerPhase))).slice(0, 8).map(r => <button key={r.runId} onClick={() => { void openRun(r); setPanel(null); }}><span>{targets.find(t => t.id === r.targetId)?.name || r.targetId}<small>{r.phase === 'fixture' ? r.runId.startsWith('fixture-') ? 'Development fixture' : 'Starter replay' : `${r.phase === 'calibration' ? 'Calibration' : 'Replica'} · seed ${r.config?.seed ?? '—'}`}</small></span><span>{r.status}</span></button>)}</div>}</> : <><p>A bounded test of live molecular dynamics, geometric cavity tracking, and site-directed candidate design.</p><ol className="protocol-list"><li><strong>Three preloaded targets.</strong> Ubiquitin for stability, T4 lysozyme for a known buried cavity, and IL-2 for the immunology challenge.</li><li><strong>Explicit-solvent OpenMM.</strong> ff14SB/TIP3P, 300 K, 150 mM NaCl, 2 fs steps, and a validated equilibration protocol before production.</li><li><strong>Independent cavity analysis.</strong> fpocket examines sampled frames. Interpolation makes playback smooth; it never supplies measurements.</li><li><strong>Your own proteins.</strong> Import a PDB ID, UniProt AlphaFold model, or PDB/mmCIF file. Select a chain, review suitability, and complete preparation before production. Membrane systems, essential cofactors, unresolved gaps, and large assemblies need a specialized protocol.</li><li><strong>Molecular surface view.</strong> A smoothed atom-density envelope follows stored frames, using display interpolation during playback. See-through and cutaway modes reveal measured cavities. This display mesh is not a solvent-excluded surface or a source of cavity volumes; narrow openings depend on smoothing.</li><li><strong>Two design workflows.</strong> Bounded fragment generation and Vina docking for cavities; BoltzGen protein design for surface sites. Predictions, docking scores, and computational filters require experimental validation. Protein refolding can move the target; the original MD frame and target RMSD accompany each candidate.</li></ol><p className="caution">{target.caution}</p><p className="method-caption">The separate development recording uses implicit solvent and a heuristic detector. Its 20 ps duration supports interface development, not a cryptic-pocket discovery conclusion.</p><a className="source-link" href="https://docs.openmm.org/latest/userguide/application/02_running_sims.html" target="_blank" rel="noreferrer">OpenMM documentation <ArrowUpRight size={14} /></a></>}
    </section></div>}
  </main>;
}
