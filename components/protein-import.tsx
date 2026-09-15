'use client';

import { useEffect, useRef, useState } from 'react';
import { ArrowRight, Check, FileUp, LoaderCircle, X } from 'lucide-react';
import { api } from '@/lib/api';

type Chain = { id: string; title?: string; residueCount: number; observedResidueCount: number; atomCount: number; suitability: { canPrepare: boolean; reasons: string[]; warnings: string[] } };
type Inspection = { inspectionId: string; title: string; chains: Chain[]; source: { kind: string; identifier?: string; filename?: string } };
export default function ProteinImport({ onClose, onImported }: { onClose: () => void; onImported: (target: { id: string }) => Promise<void> }) {
  const [kind, setKind] = useState<'pdb' | 'uniprot' | 'upload'>('pdb');
  const [identifier, setIdentifier] = useState('');
  const [file, setFile] = useState<{ filename: string; content: string } | null>(null);
  const [inspection, setInspection] = useState<Inspection | null>(null);
  const [chain, setChain] = useState('');
  const [title, setTitle] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const dialog = useRef<HTMLElement>(null);
  const current = inspection?.chains.find(c => c.id === chain);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement;
    const nodes = () => [...(dialog.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled)') || [])];
    nodes()[0]?.focus();
    const keydown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
      if (e.key === 'Tab') {
        const all = nodes();
        if (e.shiftKey && document.activeElement === all[0]) { e.preventDefault(); all.at(-1)?.focus(); }
        else if (!e.shiftKey && document.activeElement === all.at(-1)) { e.preventDefault(); all[0]?.focus(); }
      }
    };
    document.addEventListener('keydown', keydown);
    return () => { document.removeEventListener('keydown', keydown); if (previous?.isConnected) previous.focus(); };
  }, [onClose]);
  function resetInput(next: typeof kind) { setKind(next); setInspection(null); setError(''); }
  async function inspect() {
    setBusy(true); setError('');
    try {
      const result = await api<Inspection>('/api/proteins/inspect', { method: 'POST', body: JSON.stringify({ kind, ...(kind === 'upload' ? file : { identifier: identifier.trim() }) }), signal: AbortSignal.timeout(90000) });
      setInspection(result); setChain(result.chains[0]?.id || ''); setTitle(result.title.slice(0, 120));
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function save() {
    if (!inspection || !chain) return;
    setBusy(true); setError('');
    try {
      const target = await api<{ id: string }>('/api/targets', { method: 'POST', body: JSON.stringify({ inspectionId: inspection.inspectionId, chain, title }) });
      await onImported(target); onClose();
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  return <div className="modal-backdrop" onClick={onClose}><section ref={dialog} className="setup-modal import-modal" role="dialog" aria-modal="true" aria-label="Add a protein" onClick={e => e.stopPropagation()}>
    <button className="modal-close icon-button" onClick={onClose} aria-label="Close protein import"><X size={20} /></button>
    <span className="eyebrow">Your proteins</span><h2>Add a protein</h2><p>Bring a structure into your workspace, then explore its motion and measured cavities.</p>
    <div className="import-tabs" role="group" aria-label="Protein source">{(['pdb', 'uniprot', 'upload'] as const).map(k => <button key={k} aria-pressed={kind === k} className={kind === k ? 'active' : ''} onClick={() => resetInput(k)} disabled={busy}>{k === 'pdb' ? 'PDB ID' : k === 'uniprot' ? 'UniProt' : 'Upload file'}</button>)}</div>
    {!inspection ? <form onSubmit={e => { e.preventDefault(); void inspect(); }}>
      {kind === 'upload' ? <label className="file-input"><FileUp size={26} /><strong>{file?.filename || 'Choose a structure file'}</strong><span>PDB or mmCIF · up to 4 MB</span><input type="file" accept=".pdb,.cif,.mmcif" aria-label="Protein structure file" disabled={busy} onChange={async e => {
        const f = e.target.files?.[0]; setFile(null); setError(''); if (!f) return;
        if (f.size > 4_000_000) { setError('Choose a file smaller than 4 MB.'); return; }
        try { setFile({ filename: f.name, content: await f.text() }); } catch { setError('The file could not be read.'); }
      }} /></label> : <label className="import-label">{kind === 'pdb' ? 'PDB accession' : 'UniProt accession'}<input autoComplete="off" autoCapitalize="characters" value={identifier} onChange={e => setIdentifier(e.target.value)} placeholder={kind === 'pdb' ? 'e.g. 1CRN' : 'e.g. P01308'} maxLength={32} disabled={busy} /></label>}
      <p className="method-caption">{kind === 'uniprot' ? 'Loads the available AlphaFold model for this accession. Predictions need extra care around low-confidence regions.' : 'Choose one protein chain after inspection. Importing a structure does not start paid computation.'}</p>
      <button className="launch-button" type="submit" disabled={busy || (kind === 'upload' ? !file : !identifier.trim())}>{busy ? <LoaderCircle size={16} className="spin" /> : <ArrowRight size={16} />} {busy ? 'Inspecting structure…' : 'Inspect structure'}</button>
    </form> : <div className="import-result">
      <label className="import-label">Protein name<input value={title} onChange={e => setTitle(e.target.value)} maxLength={120} disabled={busy} /></label>
      <label className="import-label">Protein chain<select value={chain} onChange={e => { setChain(e.target.value); const title = inspection.chains.find(c => c.id === e.target.value)?.title; if (title) setTitle(title.slice(0, 120)); }} disabled={busy}>{inspection.chains.map(c => <option key={c.id} value={c.id}>Chain {c.id.trim() || '(blank)'} · {c.observedResidueCount} observed residues</option>)}</select></label>
      {current && <><div className={`import-readiness ${current.suitability.canPrepare ? 'ready' : ''}`}><Check size={16} /><strong>{current.suitability.canPrepare ? 'Eligible for standard preparation' : 'Ready to view · specialized preparation needed'}</strong></div><p className="method-caption">{current.atomCount.toLocaleString()} atoms · {current.residueCount} residues in the recorded sequence</p>{current.suitability.reasons.length > 0 && <ul className="import-findings">{current.suitability.reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>}{current.suitability.warnings.length > 0 && <details className="import-details"><summary>Preparation notes ({current.suitability.warnings.length})</summary><ul className="import-findings">{current.suitability.warnings.map(warning => <li key={warning}>{warning}</li>)}</ul></details>}</>}
      <button className="launch-button" onClick={() => void save()} disabled={busy || !chain}>{busy ? <LoaderCircle size={16} className="spin" /> : <ArrowRight size={16} />} Add to my proteins</button><button className="text-button" onClick={() => setInspection(null)} disabled={busy}>Choose another structure</button>
    </div>}
    {error && <p className="import-error" role="alert">{error}</p>}
    <p className="method-caption">Your imports stay in this workspace. The starter library is included for everyone. Fresh MD requires a connected compute account and available budget.</p>
  </section></div>;
}
