export type Atom = { name: string; element: string; residue: string; resName: string; resId: string; chain: string; insertionCode?: string; modeled?: boolean };
export type Pocket = { id: number; center: number[]; volume: number; residues: string[]; points: number[][]; radii?: number[]; label?: string; detector?: string; frameSeq?: number; persistence?: number; persistent?: boolean; deltaVolume?: number | null; preparationSensitive?: boolean; events?: unknown[]; referenceSite?: { description: string; sourcePdbId: string; referenceResidueRecall: number; notice?: string } };
export type Frame = { seq: number; frameId?: string; runId?: string; segmentId?: string; timePs: number; xyz: number[][]; rmsd: number; pockets: Pocket[]; analysisStatus?: string; alignment?: unknown; analysis?: { analyzedAt?: string; [key: string]: unknown } };
export type Trajectory = { schemaVersion: number; pdbId: string; title: string; runId?: string; atoms: Atom[]; bonds: number[][]; caIndices: number[]; secondary: string[]; frames: Frame[]; metadata: { source: string; version?: string; platform?: string; solvent?: string; forcefield?: string; temperatureK?: number; timestepFs?: number; seed?: number; detector?: string; topologyHash: string; durationPs?: number; nsPerDay?: number; [key: string]: unknown } };
export const TARGETS = [
  { id: '1M47', name: 'Interleukin-2', short: 'IL-2', species: 'Homo sapiens', role: 'Immunology challenge', residues: 133, tag: 'IMMUNOLOGY', description: 'A T-cell signaling protein with a documented adaptive binding groove. The pilot will test whether short simulations expose it.', reference: '1PY2', caution: 'Deposited structure has missing residues. Live MD requires a validated, repaired preparation.' },
  { id: '1UBQ', name: 'Ubiquitin', short: 'Ub', species: 'Homo sapiens', role: 'Stability & streaming control', residues: 76, tag: 'CONTROL', description: 'A compact, complete protein for measuring fresh motion, throughput, and the stability of cavity tracking.', reference: null, caution: 'The included 20 ps recording is a development fixture, with an exploratory geometric detector.' },
  { id: '3DMV', name: 'T4 lysozyme L99A', short: 'T4L', species: 'Bacteriophage T4', role: 'Buried-cavity control', residues: 164, tag: 'CAVITY CONTROL', description: 'An engineered protein with a known buried cavity. Follow cavity breathing and access to the binding site.', reference: '3DMX', caution: 'The C54T/C97A/L99A construct already contains its cavity; breathing is not a new discovery.' },
] as const;

/** Deposited chain inspection only. This never creates synthetic motion. */
export function structureFromPdb(text: string, pdbId: string): Trajectory {
  const atoms: Atom[] = [], xyz: number[][] = [], seen = new Set<string>();
  const lines = text.split(/\r?\n/);
  for (const line of lines) {
    if (line.startsWith('ENDMDL')) break;
    if (!line.startsWith('ATOM  ') || line[21] !== 'A' || ![' ', 'A'].includes(line[16])) continue;
    const name = line.slice(12, 16).trim(), resId = line.slice(22, 26).trim(), insertionCode = line[26].trim();
    const key = `A:${resId}:${insertionCode}`, unique = `${key}:${name}`;
    const point = [Number(line.slice(30, 38)), Number(line.slice(38, 46)), Number(line.slice(46, 54))];
    if (seen.has(unique) || !point.every(Number.isFinite)) continue;
    seen.add(unique);
    atoms.push({ name, element: line.slice(76, 78).trim() || name[0], residue: key, resName: line.slice(17, 20).trim(), resId, chain: 'A', insertionCode });
    xyz.push(point);
  }
  if (!atoms.length) throw new Error('This structure has no readable atoms in chain A.');
  const caIndices = atoms.flatMap((a, i) => a.name === 'CA' ? [i] : []);
  const center = [0, 0, 0];
  caIndices.forEach(i => xyz[i].forEach((v, axis) => center[axis] += v / caIndices.length));
  xyz.forEach(p => p.forEach((v, axis) => p[axis] = v - center[axis]));
  const secondary = caIndices.map(i => {
    const n = Number(atoms[i].resId);
    if (lines.some(l => l.startsWith('HELIX ') && l[19] === 'A' && n >= Number(l.slice(21, 25)) && n <= Number(l.slice(33, 37)))) return 'helix';
    if (lines.some(l => l.startsWith('SHEET ') && l[21] === 'A' && n >= Number(l.slice(22, 26)) && n <= Number(l.slice(33, 37)))) return 'sheet';
    return 'loop';
  });
  const bonds: number[][] = [], covalent: Record<string, number> = { C: .76, N: .71, O: .66, S: 1.05, H: .31 };
  for (let i = 0; i < atoms.length; i++) for (let j = i + 1; j < atoms.length; j++) {
    if (Math.abs(Number(atoms[i].resId) - Number(atoms[j].resId)) > 1 && !(atoms[i].element === 'S' && atoms[j].element === 'S')) continue;
    const d2 = xyz[i].reduce((s, v, k) => s + (v - xyz[j][k]) ** 2, 0);
    const limit = (covalent[atoms[i].element] || .76) + (covalent[atoms[j].element] || .76) + .4;
    if (d2 > .16 && d2 < limit ** 2) bonds.push([i, j]);
  }
  return { schemaVersion: 2, pdbId, title: TARGETS.find(t => t.id === pdbId)?.name || pdbId, atoms, bonds, caIndices, secondary, frames: [{ seq: 0, timePs: 0, xyz, rmsd: 0, pockets: [], analysisStatus: 'not_analyzed', segmentId: 'deposited' }], metadata: { source: 'Deposited structure', topologyHash: `${pdbId}-deposited`, detector: 'Not analyzed', preview: true } };
}
export function canInterpolate(a: Frame, b: Frame): boolean {
  return a.xyz.length === b.xyz.length && a.runId === b.runId && a.segmentId === b.segmentId && b.seq === a.seq + 1 && b.timePs > a.timePs;
}
function hasCompletedMeasurement(frame: Frame): boolean {
  return frame.analysisStatus === 'complete' || (frame.analysisStatus === 'heuristic' && !!frame.runId?.startsWith('fixture-'));
}
/** Hold stored geometry only within its own trajectory segment and never from the future. */
export function latestAnalysisFrame(frames: Frame[], current?: Frame): Frame | undefined {
  if (!current?.runId || !current.segmentId) return undefined;
  let latest: Frame | undefined;
  for (const candidate of frames) {
    if (candidate.runId !== current.runId || candidate.segmentId !== current.segmentId ||
        candidate.seq > current.seq || candidate.timePs > current.timePs || !hasCompletedMeasurement(candidate)) continue;
    if (!latest || candidate.seq > latest.seq) latest = candidate;
  }
  // A successful zero-pocket sample deliberately replaces older pocket geometry.
  return latest;
}
/** A site click and its export share this exact measured source, not the playback position. */
export function exactSiteSelection(measurementFrame: Frame | undefined, pocketId: number) {
  if (!measurementFrame || !hasCompletedMeasurement(measurementFrame)) return undefined;
  const pocket = measurementFrame.pockets.find(candidate => candidate.id === pocketId);
  return pocket ? { frame: measurementFrame, pocket, frameSeq: measurementFrame.seq, pocketId: pocket.id } : undefined;
}
export function mergeFrames(current: Frame[], incoming: Frame[], maxFrames = 600): Frame[] {
  const map = new Map(current.map(f => [f.seq, f]));
  for (const f of incoming) map.set(f.seq, f);
  return [...map.values()].sort((a, b) => a.seq - b.seq).slice(-maxFrames);
}
/** A queued run may have an empty HTTP placeholder before its topology arrives. */
export function installStreamTopology(current: Trajectory | null, topology: Omit<Trajectory, 'frames'>): Trajectory {
  const sameRun = current?.runId === topology.runId;
  const compatible = sameRun && (!current?.atoms.length || current.metadata.topologyHash === topology.metadata.topologyHash);
  const frames = compatible ? current!.frames.filter(f => f.runId === topology.runId && f.xyz.length === topology.atoms.length) : [];
  return { ...topology, frames };
}
export function displayResidue(key: string) { const [chain, id, insertion] = key.split(':'); return id ? `${chain}${id}${insertion || ''}` : key; }
