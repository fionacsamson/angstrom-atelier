'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDownToLine, ChevronRight, FlaskConical, LoaderCircle, Square, X } from 'lucide-react';
import { api, downloadArtifact } from '@/lib/api';
import { DESIGN_ACTIVE, observationKey, siteRelation, type CandidateOverlay, type DesignCandidate, type DesignJob, type DesignWorkflow } from '@/lib/design';
import CandidateGallery from '@/components/candidate-gallery';
import type { Frame, Pocket } from '@/lib/molecular';

type Props = { targetId: string; runId?: string; topologyHash?: string; frame?: Frame; pocket?: Pocket; online: boolean; overlay: CandidateOverlay | null; onPreview: (job: DesignJob, candidate: DesignCandidate) => Promise<void>; onHide: () => void; onBudgetChange: () => void; onExport: () => void; exportBusy: boolean };

export default function DesignWorkbench(p: Props) {
  const [workflow, setWorkflow] = useState<DesignWorkflow>('small-molecule');
  const [count, setCount] = useState(12), [length, setLength] = useState(60), [surface, setSurface] = useState(false), [seed, setSeed] = useState(42);
  const [jobs, setJobs] = useState<DesignJob[]>([]), [job, setJob] = useState<DesignJob | null>(null);
  const [busy, setBusy] = useState(''), [error, setError] = useState('');
  const [estimate, setEstimate] = useState<number | null>(null);
  const measured = !!p.pocket && p.frame?.analysisStatus === 'complete' && !p.runId?.startsWith('fixture-');
  const request = () => ({ sourceRunId: p.runId, frameSeq: p.frame?.seq, pocketId: p.pocket?.id, workflow, options: { seed, candidateCount: count, binderLength: length, surfaceAcknowledged: surface, wallSeconds: workflow === 'small-molecule' ? 600 : 1800 } });
  const site = useMemo(() => ({ runId: p.runId, segmentId: p.frame?.segmentId, frameSeq: p.frame?.seq, pocketId: p.pocket?.id, topologyHash: p.topologyHash }), [p.runId, p.frame?.segmentId, p.frame?.seq, p.pocket?.id, p.topologyHash]);
  const scope = p.targetId + observationKey(site), scopeRef = useRef(scope), chosen = useRef('');
  scopeRef.current = scope;
  const refresh = useCallback(async () => {
    if (!p.online) return;
    const captured = scope;
    const query = new URLSearchParams({ targetId: p.targetId });
    if (site.runId && site.pocketId !== undefined) { query.set('sourceRunId', site.runId); query.set('pocketId', String(site.pocketId)); }
    try {
      const all = await api<DesignJob[]>('/api/designs?' + query);
      if (captured !== scopeRef.current) return;
      const matching = p.pocket ? all.filter(j => siteRelation(j.source, site)) : all;
      matching.sort((a, b) => Number(siteRelation(b.source, site) === 'exact') - Number(siteRelation(a.source, site) === 'exact'));
      setJobs(matching);
      if (p.pocket && !chosen.current) {
        // Empty/failed trials must not hide an older candidate-bearing result.
        const ordered = matching.filter(j => !DESIGN_ACTIVE.has(j.status));
        let best: DesignJob | undefined;
        chosen.current = 'loading';
        for (const item of ordered) {
          const full = await api<DesignJob>('/api/designs/' + item.runId);
          if (captured !== scopeRef.current || chosen.current !== 'loading') return;
          if (full.result?.candidates?.length) { best = full; break; }
        }
        if (!best && matching[0]) best = await api<DesignJob>('/api/designs/' + matching[0].runId);
        if (captured === scopeRef.current && chosen.current === 'loading') { chosen.current = best?.runId || ''; setJob(best || null); }
      }
    } catch (e) { if (captured === scopeRef.current) { chosen.current = ''; setError((e as Error).message); } }
  }, [p.online, p.targetId, scope, site, !!p.pocket]);
  useEffect(() => { chosen.current = ''; setJobs([]); setJob(null); setError(''); setBusy(''); }, [scope]);
  useEffect(() => { void refresh(); const id = setInterval(() => void refresh(), 5000); return () => clearInterval(id); }, [refresh]);
  useEffect(() => { setSurface(false); }, [scope]);
  useEffect(() => {
    if (!job || !DESIGN_ACTIVE.has(job.status)) return;
    let cancelled = false;
    const update = async () => { try { const next = await api<DesignJob>(`/api/designs/${job.runId}`); if (!cancelled) { setJob(next); if (!DESIGN_ACTIVE.has(next.status)) { void refresh(); p.onBudgetChange(); } } } catch (e) { if (!cancelled) setError((e as Error).message); } };
    const id = setInterval(() => void update(), 3000); return () => { cancelled = true; clearInterval(id); };
  }, [job?.runId, job?.status, refresh, p.onBudgetChange]);
  useEffect(() => {
    setEstimate(null);
    if (!measured || !p.online) return;
    let cancelled = false;
    api<{ maximumCostUsd?: number; reservationUsd?: number }>('/api/designs/estimate', { method: 'POST', body: JSON.stringify(request()) }).then(r => { if (!cancelled) setEstimate(r.maximumCostUsd ?? r.reservationUsd ?? null); }).catch(() => { /* The launch returns an actionable configuration error. */ });
    return () => { cancelled = true; };
  }, [p.runId, p.frame?.seq, p.pocket?.id, workflow, count, length, p.online, measured]);
  async function launch() {
    const captured = scope; setBusy('launch'); setError('');
    try { const next = await api<DesignJob>('/api/designs', { method: 'POST', body: JSON.stringify(request()), signal: AbortSignal.timeout(90000) }); if (captured === scopeRef.current) { chosen.current = next.runId; setJob(next); void refresh(); } p.onBudgetChange(); }
    catch (e) { if (captured === scopeRef.current) setError((e as Error).message); } finally { if (captured === scopeRef.current) setBusy(''); }
  }
  async function open(id: string) { const captured = scope; chosen.current = id; setBusy('open'); setError(''); try { const next = await api<DesignJob>(`/api/designs/${id}`); if (captured !== scopeRef.current || chosen.current !== id) return; setJob(next); setWorkflow(next.workflow); setCount(Number(next.options.candidateCount)); setLength(Number(next.options.binderLength || 60)); setSeed(Number(next.options.seed || 42)); } catch (e) { setError((e as Error).message); } finally { setBusy(''); } }
  async function cancel(force = false) {
    if (!job) return;
    const captured = scope; setBusy('cancel');
    try { const next = await api<DesignJob>('/api/designs/' + job.runId + '/cancel' + (force ? '?force=true' : ''), { method: 'POST' }); if (captured === scopeRef.current) { setJob(next); void refresh(); } }
    catch (e) { if (captured === scopeRef.current) setError((e as Error).message); }
    finally { if (captured === scopeRef.current) setBusy(''); }
  }
  async function download(candidateId?: string) { if (!job) return; setBusy('download'); try { await downloadArtifact(`/api/designs/${job.runId}/exports`, { candidateId }); } catch (e) { setError((e as Error).message); } finally { setBusy(''); } }
  async function preview(candidate: DesignCandidate) { if (!job) return; setBusy(candidate.id); setError(''); try { await p.onPreview(job, candidate); } catch (e) { setError((e as Error).message); } finally { setBusy(''); } }
  const candidates = useMemo(() => (job?.result?.candidates || []).filter(c => c.poses?.[0]?.xyz?.length), [job?.result?.candidates]);
  const relation = job ? siteRelation(job.source, site) : null;

  return <section className="design-section" aria-label="Binder design">
    <div className="design-title"><span className="eyebrow">Candidate binders</span><FlaskConical size={16} /></div>

    {job && <div className="design-job" aria-live="polite">
      <div className="design-job-title"><strong>{candidates.length ? candidates.length + (candidates.length === 1 ? ' candidate' : ' candidates') : job.workflow === 'small-molecule' ? 'Fragment design' : 'Protein design'}</strong><span className="design-status">{job.status.replaceAll('_', ' ')}</span></div>
      <p className="method-caption">P{job.source.pocketId} · {job.source.timePs.toFixed(2)} ps · frame {job.source.frameSeq}{relation === 'related' && <><br /><strong>Another conformation of this site.</strong> Selecting a candidate opens its original frame.</>}</p>
      {DESIGN_ACTIVE.has(job.status) && <><p className="design-progress"><LoaderCircle size={14} className="spin" />{job.metadata?.designProgress?.message || job.metadata?.designProgress?.stage || 'Waiting for cloud results…'}</p><button className="text-button" onClick={() => void cancel()} disabled={!!busy}><Square size={12} /> Stop design</button>{['cancelling', 'stopping'].includes(job.status) && <button className="text-button" onClick={() => void cancel(true)} disabled={!!busy}>Force stop</button>}</>}
      {job.error && <p className="import-error">{job.error}</p>}
      {job.result?.warnings?.map(w => <p className="method-caption" key={w}>{w}</p>)}
      {candidates.length > 0 ? <>
        <p className="prediction-note">Select a 3D preview to inspect its pose. Binding is not experimentally established.</p>
        <CandidateGallery jobId={job.runId} workflow={job.workflow} candidates={candidates} selectedKey={p.overlay?.key} busy={!!busy} onSelect={c => void preview(c)} onDownload={c => void download(c.id)} />
        <button className="focus-button" onClick={() => void download()} disabled={!!busy}><ArrowDownToLine size={14} /> Download all results</button>
      </> : !DESIGN_ACTIVE.has(job.status) && <p className="method-caption">No candidate structures were returned. Check the job details and try another site or a new bounded job.</p>}
      {p.overlay && <button className="text-button" onClick={p.onHide}><X size={13} /> Hide predicted candidate</button>}
    </div>}
    {!job && p.pocket && <p className="gallery-empty">No saved candidates for this pocket yet. Generate candidates for this exact conformation below.</p>}
    <details className="design-config" key={scope + (candidates.length ? ':results' : ':empty')} open={!candidates.length}><summary>{candidates.length ? 'Design more candidates' : 'Design candidates'}</summary>
    {p.pocket ? <>
      <h4>Design for this site.</h4>
      <label>Candidate type<select value={workflow} onChange={e => { const next = e.target.value as DesignWorkflow; setWorkflow(next); setCount(next === 'small-molecule' ? 12 : 1); }}><option value="small-molecule">Small molecule / fragment</option><option value="protein-binder">Protein binder</option></select></label>
      <p className="method-caption">{workflow === 'small-molecule' ? 'Generate fragment combinations and dock them into this measured cavity.' : 'Generate and refold protein sequences around the selected surface residues with BoltzGen.'}</p>
      <div className="design-options"><label>Candidates<select aria-label="Number of design candidates" value={count} onChange={e => setCount(Number(e.target.value))}>{(workflow === 'small-molecule' ? [8, 12, 24] : [1, 2, 4]).map(n => <option key={n} value={n}>{n}</option>)}</select></label>{workflow === 'protein-binder' && <label>Binder length<select aria-label="Binder length in residues" value={length} onChange={e => setLength(Number(e.target.value))}>{[40, 60, 80, 100].map(n => <option key={n} value={n}>{n} aa</option>)}</select></label>}</div>
      {workflow === 'protein-binder' && <label className="surface-confirm"><input type="checkbox" checked={surface} onChange={e => setSurface(e.target.checked)} /><span>Use these residues as a surface site. A protein binder may not reach a buried cavity.</span></label>}
      <details className="design-seed"><summary>Reproducibility</summary><label>Random seed<input type="number" min="1" max="2000000000" step="1" value={seed} onChange={e => setSeed(Number(e.target.value))} /></label><p className="method-caption">Keep a seed to reproduce a trial. Change it to explore another candidate set.</p></details>
      <button className="export-button design-launch" onClick={() => void launch()} disabled={!measured || !p.online || !!busy || !Number.isInteger(seed) || seed < 1 || seed > 2000000000 || (workflow === 'protein-binder' && !surface)}>{busy === 'launch' ? <LoaderCircle size={16} className="spin" /> : <FlaskConical size={16} />} Design candidates</button>
      <p className="package-note">{estimate !== null ? `Reserves up to $${estimate.toFixed(2)} · ` : ''}{workflow === 'small-molecule' ? '10-minute limit · CPU' : '30-minute limit · GPU'}<br />Frame {p.frame?.seq} · P{p.pocket.id} · seed {seed}</p>
      {!measured && <p className="caution">Choose a measured fpocket site from a starter replay or a fresh simulation to design candidates.</p>}
      <button className="text-button" onClick={p.onExport} disabled={p.exportBusy}><ArrowDownToLine size={14} /> Export site and exact conformation</button>
    </> : <p className="method-caption">Select a measured cavity to begin a design job.</p>}
    </details>
    {error && <p className="import-error" role="alert">{error}</p>}
    {jobs.length > 0 && <details className="design-history" open={!job}><summary>Saved designs <span>{jobs.length}</span></summary>{jobs.slice(0, 20).map(j => <button key={j.runId} onClick={() => void open(j.runId)} disabled={!!busy}><span>{j.workflow === 'small-molecule' ? 'Fragments' : 'Protein'} · P{j.source.pocketId}<small>Frame {j.source.frameSeq} · {j.status.replaceAll('_', ' ')}</small></span><ChevronRight size={14} /></button>)}</details>}
  </section>;
}
