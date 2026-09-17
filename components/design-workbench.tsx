'use client';

import { useCallback, useEffect, useState } from 'react';
import { ArrowDownToLine, ChevronRight, FlaskConical, LoaderCircle, Square, X } from 'lucide-react';
import { api, downloadArtifact } from '@/lib/api';
import { DESIGN_ACTIVE, candidateName, type CandidateOverlay, type DesignCandidate, type DesignJob, type DesignWorkflow } from '@/lib/design';
import type { Frame, Pocket } from '@/lib/molecular';

type Props = { targetId: string; runId?: string; frame?: Frame; pocket?: Pocket; online: boolean; overlay: CandidateOverlay | null; onPreview: (job: DesignJob, candidate: DesignCandidate) => Promise<void>; onHide: () => void; onBudgetChange: () => void; onExport: () => void; exportBusy: boolean };

export default function DesignWorkbench(p: Props) {
  const [workflow, setWorkflow] = useState<DesignWorkflow>('small-molecule');
  const [count, setCount] = useState(12), [length, setLength] = useState(60), [surface, setSurface] = useState(false), [seed, setSeed] = useState(42);
  const [jobs, setJobs] = useState<DesignJob[]>([]), [job, setJob] = useState<DesignJob | null>(null);
  const [busy, setBusy] = useState(''), [error, setError] = useState('');
  const [estimate, setEstimate] = useState<number | null>(null);
  const measured = !!p.pocket && p.frame?.analysisStatus === 'complete' && !p.runId?.startsWith('fixture-');
  const request = () => ({ sourceRunId: p.runId, frameSeq: p.frame?.seq, pocketId: p.pocket?.id, workflow, options: { seed, candidateCount: count, binderLength: length, surfaceAcknowledged: surface, wallSeconds: workflow === 'small-molecule' ? 600 : 1800 } });
  const refresh = useCallback(async () => {
    if (!p.online) return;
    try {
      const all = await api<DesignJob[]>('/api/designs');
      setJobs(all.filter(j => j.source.targetId === p.targetId));
    } catch (e) { setError((e as Error).message); }
  }, [p.online, p.targetId]);
  useEffect(() => { void refresh(); const id = setInterval(() => void refresh(), 5000); return () => clearInterval(id); }, [refresh]);
  useEffect(() => { setJob(null); setError(''); }, [p.targetId]);
  useEffect(() => { setSurface(false); }, [p.runId, p.frame?.seq, p.pocket?.id]);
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
    setBusy('launch'); setError('');
    try { const next = await api<DesignJob>('/api/designs', { method: 'POST', body: JSON.stringify(request()), signal: AbortSignal.timeout(90000) }); setJob(next); void refresh(); p.onBudgetChange(); }
    catch (e) { setError((e as Error).message); } finally { setBusy(''); }
  }
  async function open(id: string) { setBusy('open'); setError(''); try { const next = await api<DesignJob>(`/api/designs/${id}`); setJob(next); setWorkflow(next.workflow); setCount(Number(next.options.candidateCount)); setLength(Number(next.options.binderLength || 60)); setSeed(Number(next.options.seed || 42)); } catch (e) { setError((e as Error).message); } finally { setBusy(''); } }
  async function cancel(force = false) { if (!job) return; setBusy('cancel'); try { setJob(await api<DesignJob>(`/api/designs/${job.runId}/cancel${force ? '?force=true' : ''}`, { method: 'POST' })); void refresh(); } catch (e) { setError((e as Error).message); } finally { setBusy(''); } }
  async function download(candidateId?: string) { if (!job) return; setBusy('download'); try { await downloadArtifact(`/api/designs/${job.runId}/exports`, { candidateId }); } catch (e) { setError((e as Error).message); } finally { setBusy(''); } }
  async function preview(candidate: DesignCandidate) { if (!job) return; setBusy(candidate.id); setError(''); try { await p.onPreview(job, candidate); } catch (e) { setError((e as Error).message); } finally { setBusy(''); } }
  const candidates = job?.result?.candidates || [];

  return <section className="design-section" aria-label="Binder design">
    <div className="design-title"><span className="eyebrow">Binder design</span><FlaskConical size={16} /></div>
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

    {job && <div className="design-job" aria-live="polite">
      <div className="design-job-title"><strong>{job.workflow === 'small-molecule' ? 'Fragment candidates' : 'Protein candidates'}</strong><span className="design-status">{job.status.replaceAll('_', ' ')}</span></div>
      <p className="method-caption">P{job.source.pocketId} · {job.source.timePs.toFixed(2)} ps · frame {job.source.frameSeq}</p>
      {DESIGN_ACTIVE.has(job.status) && <><p className="design-progress"><LoaderCircle size={14} className="spin" />{job.metadata?.designProgress?.message || job.metadata?.designProgress?.stage || 'Waiting for cloud results…'}</p><button className="text-button" onClick={() => void cancel()} disabled={!!busy}><Square size={12} /> Stop design</button>{['cancelling', 'stopping'].includes(job.status) && <button className="text-button" onClick={() => void cancel(true)} disabled={!!busy}>Force stop</button>}</>}
      {job.error && <p className="import-error">{job.error}</p>}
      {job.result?.warnings?.map(w => <p className="method-caption" key={w}>{w}</p>)}
      {candidates.length > 0 ? <>
        <p className="prediction-note">Predicted candidates · experimental binding has not been established.</p>
        <div className="candidate-list">{candidates.map(c => <div key={c.id} className={`candidate-card ${p.overlay?.key === `${job.runId}:${c.id}` ? 'selected' : ''}`}><button className="candidate-preview" onClick={() => void preview(c)} disabled={!!busy} aria-label={`View ${candidateName(c)} on its exact target frame`}><strong>{candidateName(c)}</strong><ChevronRight size={14} /></button>{typeof c.score === 'number' && <span className="candidate-score">{c.score.toFixed(2)} kcal/mol <small>Vina docking score</small></span>}{c.metrics && typeof c.metrics.minimumSourceSiteDistanceAngstrom === 'number' && c.metrics.minimumSourceSiteDistanceAngstrom > 5 && <p className="caution">Missed the selected site · closest contact {c.metrics.minimumSourceSiteDistanceAngstrom.toFixed(1)} Å away.</p>}{c.metrics && typeof c.metrics.receptorRmsdAngstrom === 'number' && <span className="candidate-score">{c.metrics.receptorRmsdAngstrom.toFixed(2)} Å <small>predicted target RMSD</small></span>}{c.passedFilters !== undefined && <p className="method-caption">{c.passedFilters ? 'Passed computational filters' : 'Did not pass all computational filters'}</p>}{c.warnings?.map(warning => <p className="method-caption" key={warning}>{warning}</p>)}{c.metrics && <details className="candidate-sequence"><summary>Structural checks</summary>{Object.entries(c.metrics).filter(([key]) => ['minimumSourceSiteDistanceAngstrom', 'sourceReceptorHeavyAtomClashes', 'iptm', 'plddt', 'complex_iptm'].includes(key)).map(([key, value]) => <p key={key}>{({ minimumSourceSiteDistanceAngstrom: 'Closest site contact (Å)', sourceReceptorHeavyAtomClashes: 'Clashes with exact source', iptm: 'ipTM', complex_iptm: 'Complex ipTM', plddt: 'pLDDT' } as Record<string, string>)[key]}: {typeof value === 'number' ? Number(value.toFixed(3)) : String(value)}</p>)}</details>}{c.generation && <span className="candidate-origin">{c.generation === 'seed-fragment' ? 'Library fragment' : 'Generated fragment'}</span>}{c.smiles && <code className="candidate-sequence" title="Canonical SMILES">{c.smiles}</code>}{c.sequence && <details className="candidate-sequence"><summary>{c.sequence.length} amino acids · sequence</summary><code>{c.sequence}</code></details>}<button className="text-button" onClick={() => void download(c.id)} disabled={!!busy}><ArrowDownToLine size={13} /> Download candidate</button></div>)}</div>
        <button className="focus-button" onClick={() => void download()} disabled={!!busy}><ArrowDownToLine size={14} /> Download all results</button>
      </> : !DESIGN_ACTIVE.has(job.status) && <p className="method-caption">No candidate structures were returned. Check the job details and try another site or a new bounded job.</p>}
      {p.overlay && <button className="text-button" onClick={p.onHide}><X size={13} /> Hide predicted candidate</button>}
    </div>}
    {error && <p className="import-error" role="alert">{error}</p>}
    {jobs.length > 0 && <details className="design-history" open={!job}><summary>Saved design jobs <span>{jobs.length}</span></summary>{jobs.slice(0, 20).map(j => <button key={j.runId} onClick={() => void open(j.runId)} disabled={!!busy}><span>{j.workflow === 'small-molecule' ? 'Fragments' : 'Protein'} · P{j.source.pocketId}<small>Frame {j.source.frameSeq} · {j.status.replaceAll('_', ' ')}</small></span><ChevronRight size={14} /></button>)}</details>}
  </section>;
}
