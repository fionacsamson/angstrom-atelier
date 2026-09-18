'use client';

import { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { ArrowDownToLine, Check, Expand } from 'lucide-react';
import { candidateModel, disposeCandidate } from '@/lib/candidate-model';
import { candidateName, type DesignCandidate, type DesignWorkflow } from '@/lib/design';

type Props = { jobId: string; workflow: DesignWorkflow; candidates: DesignCandidate[]; selectedKey?: string; busy: boolean; onSelect: (candidate: DesignCandidate) => void; onDownload: (candidate: DesignCandidate) => void };

/** One offscreen WebGL context copies actual pose renders into ordinary card canvases. */
export default function CandidateGallery(p: Props) {
  const host = useRef<HTMLDivElement>(null), active = useRef<string | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => {
    const el = host.current;
    if (!el) return;
    let renderer: THREE.WebGLRenderer;
    try { renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true }); }
    catch { setUnavailable(true); return; }
    setUnavailable(false);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5)); renderer.setClearColor(0, 0);
    renderer.outputColorSpace = THREE.SRGBColorSpace; renderer.toneMapping = THREE.ACESFilmicToneMapping;
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    const entries = p.candidates.map(candidate => {
      const canvas = Array.from(el.querySelectorAll<HTMLCanvasElement>('canvas')).find(c => c.dataset.candidate === candidate.id)!;
      const scene = new THREE.Scene(), pivot = new THREE.Group();
      const model = candidateModel(candidate.poses[0], p.workflow, true); pivot.add(model.group); scene.add(pivot);
      scene.add(new THREE.AmbientLight(0xe6ebff, 2));
      const key = new THREE.DirectionalLight(0xffffff, 3.2); key.position.set(10, 16, 22); scene.add(key);
      const rim = new THREE.DirectionalLight(0x9597ef, 2); rim.position.set(-12, -3, -10); scene.add(rim);
      const camera = new THREE.PerspectiveCamera(35, 1, .1, 1000); camera.position.set(0, 0, model.radius * 3.5);
      return { candidate, canvas, scene, pivot, model, camera, visible: false, dirty: true, angle: .35 };
    });
    const observer = new IntersectionObserver(changes => {
      changes.forEach(change => { const entry = entries.find(e => e.canvas === change.target); if (entry) { entry.visible = change.isIntersecting; entry.dirty = true; } });
    }, { root: el, rootMargin: '40px' });
    entries.forEach(entry => observer.observe(entry.canvas));
    const resize = new ResizeObserver(() => entries.forEach(entry => { entry.dirty = true; })); resize.observe(el);
    let raf = 0, last = 0;
    const draw = (now: number) => {
      if (!document.hidden && now - last > 50) {
        const dt = Math.min(.1, (now - last) / 1000); last = now;
        for (const entry of entries) {
          const rotating = active.current === entry.candidate.id && !reduced.matches;
          if (!entry.visible || (!entry.dirty && !rotating)) continue;
          const width = entry.canvas.clientWidth, height = entry.canvas.clientHeight;
          if (!width || !height) continue;
          if (rotating) entry.angle += dt * .55;
          entry.pivot.rotation.set(.2, entry.angle, -.1);
          entry.camera.aspect = width / height;
          entry.camera.position.z = entry.model.radius * 3.5 / Math.min(1, entry.camera.aspect);
          entry.camera.updateProjectionMatrix(); renderer.setSize(width, height, false); renderer.render(entry.scene, entry.camera);
          entry.canvas.width = renderer.domElement.width; entry.canvas.height = renderer.domElement.height;
          const context = entry.canvas.getContext('2d'); context?.clearRect(0, 0, entry.canvas.width, entry.canvas.height); context?.drawImage(renderer.domElement, 0, 0);
          entry.dirty = false;
        }
      }
      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => { cancelAnimationFrame(raf); observer.disconnect(); resize.disconnect(); entries.forEach(e => disposeCandidate(e.model.group)); renderer.dispose(); renderer.forceContextLoss(); };
  }, [p.jobId, p.workflow, p.candidates]);

  return <div className="candidate-gallery" ref={host} role="region" aria-label="3D candidate gallery" tabIndex={0}>
    {p.candidates.map(c => {
      const selected = p.selectedKey === p.jobId + ':' + c.id;
      const missed = Number(c.metrics?.minimumSourceSiteDistanceAngstrom || 0) > 5;
      return <article key={p.jobId + ':' + c.id} className={'molecule-card' + (selected ? ' selected' : '')}>
        <button className="molecule-preview" onClick={() => p.onSelect(c)} disabled={p.busy} aria-label={'View ' + candidateName(c) + ' on its exact target frame'} aria-pressed={selected} onMouseEnter={() => { active.current = c.id; }} onMouseLeave={() => { active.current = null; }} onFocus={() => { active.current = c.id; }} onBlur={() => { active.current = null; }}>
          <canvas data-candidate={c.id} aria-label={'3D ' + candidateName(c) + ' predicted structure'} role="img" />
          <span className="preview-tag">{p.workflow === 'small-molecule' ? 'Predicted pose' : 'Predicted protein'}</span>
          <span className="preview-action">{selected ? <Check size={16} /> : <Expand size={16} />}</span>
          {unavailable && <span className="preview-fallback">3D preview unavailable</span>}
        </button>
        <div className="molecule-card-body"><div className="molecule-card-title"><strong>{candidateName(c)}</strong>{selected && <span>In viewer</span>}</div>
          {typeof c.score === 'number' && <p className="molecule-score">{c.score.toFixed(2)} <span>kcal/mol · docking score</span></p>}
          {c.sequence && <p className="molecule-score">{c.sequence.length} <span>residues · predicted binder</span></p>}
          {(c.passedFilters === false || missed) && <p className="candidate-failed">{missed ? 'Missed this site · ' + Number(c.metrics?.minimumSourceSiteDistanceAngstrom).toFixed(1) + ' Å away' : 'Did not pass computational filters'}</p>}
          <details className="candidate-details"><summary>Details & validation</summary>
            {c.generation && <p>{c.generation === 'seed-fragment' ? 'Library fragment' : 'Generated fragment'}</p>}
            {c.smiles && <code>{c.smiles}</code>}{c.sequence && <code>{c.sequence}</code>}
            {c.passedFilters !== undefined && <p>{c.passedFilters ? 'Passed computational filters' : 'Did not pass all computational filters'}</p>}
            {c.warnings?.map(w => <p key={w}>{w}</p>)}
            {Object.entries(c.metrics || {}).filter(([key]) => ['minimumSourceSiteDistanceAngstrom', 'sourceReceptorHeavyAtomClashes', 'receptorRmsdAngstrom', 'iptm', 'plddt', 'complex_iptm'].includes(key)).map(([key, value]) => <p key={key}>{({ minimumSourceSiteDistanceAngstrom: 'Closest site contact (Å)', sourceReceptorHeavyAtomClashes: 'Clashes with exact source', receptorRmsdAngstrom: 'Target RMSD (Å)', iptm: 'ipTM', complex_iptm: 'Complex ipTM', plddt: 'pLDDT' } as Record<string, string>)[key]}: {typeof value === 'number' ? Number(value.toFixed(3)) : String(value)}</p>)}
          </details>
          <button className="candidate-download" onClick={() => p.onDownload(c)} disabled={p.busy}><ArrowDownToLine size={14} /> Download</button>
        </div>
      </article>;
    })}
  </div>;
}
