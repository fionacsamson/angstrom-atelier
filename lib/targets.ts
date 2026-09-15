import { TARGETS } from './molecular';
export type ProteinTarget = {
  id: string; pdbId: string; name: string; short: string; species: string; tag: string;
  description: string; caution: string; residues: number; chain: string; builtin: boolean;
  sourceUrl?: string; suitability?: { canPrepare: boolean; reasons: string[]; warnings: string[] };
  preparation?: { status: string; runId?: string; error?: string; review?: { decision: string; failures: string[] } };
};
export const BUILTIN_TARGETS: ProteinTarget[] = TARGETS.map(t => ({ ...t, pdbId: t.id, builtin: true, chain: 'A', sourceUrl: `https://www.rcsb.org/structure/${t.id}` }));
export function displayTarget(raw: Record<string, unknown>): ProteinTarget {
  const known = BUILTIN_TARGETS.find(t => t.id === raw.id);
  if (known) return { ...known, preparation: raw.preparation as ProteinTarget['preparation'] };
  const name = String(raw.title || raw.pdbId || raw.id);
  return { id: String(raw.id), pdbId: String(raw.pdbId || raw.id), name, short: name, species: raw.sourceKind === 'uniprot' ? 'AlphaFold predicted structure' : 'Imported structure', tag: 'YOUR PROTEIN',
    description: 'Explore this structure, prepare it for dynamics, and follow measured cavity changes.', caution: 'Geometric cavities are hypotheses for further study; simulation does not establish binding.',
    residues: Number(raw.residueCount), chain: String(raw.chain), builtin: false,
    sourceUrl: typeof raw.sourceUrl === 'string' && /^https:\/\//.test(raw.sourceUrl) ? raw.sourceUrl : undefined,
    suitability: raw.suitability as ProteinTarget['suitability'], preparation: raw.preparation as ProteinTarget['preparation'] };
}
