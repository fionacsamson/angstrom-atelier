import type { Frame, Trajectory } from './molecular';

export type DesignWorkflow = 'small-molecule' | 'protein-binder';
export type DesignPose = { atoms: { element: string; name?: string; residue?: string }[]; bonds: number[][]; xyz: number[][]; score?: number };
export type DesignCandidate = { id: string; name?: string; generation?: string; smiles?: string; sequence?: string; score?: number; scoreUnit?: string; poses: DesignPose[]; metrics?: Record<string, number | boolean | null>; passedFilters?: boolean; warnings?: string[] };
export type DesignSource = { runId: string; targetId: string; segmentId: string; frameSeq: number; timePs: number; pocketId: number; topologySha256?: string; topologyHash?: string; coordinateSha256?: string };
export type DesignJob = { runId: string; workflow: DesignWorkflow; status: string; error?: string; source: DesignSource; options: Record<string, unknown>; created?: string; reservationUsd?: number; maximumCostUsd?: number; metadata?: { designProgress?: { stage?: string; message?: string; completed?: number; total?: number } }; result?: { candidates: DesignCandidate[]; warnings?: string[]; failures?: unknown[]; engine?: string; status?: string } };
export type CandidateOverlay = { key: string; name: string; workflow: DesignWorkflow; source: DesignSource; pose: DesignPose; topologyHash: string };
export const DESIGN_ACTIVE = new Set(['queued', 'dispatching', 'starting', 'running', 'cancelling', 'stopping', 'reconciling', 'needs_attention']);

/** Predicted poses are attached to a single measured frame, never to interpolated motion. */
export function overlayMatches(overlay: CandidateOverlay | null | undefined, data: Pick<Trajectory, 'runId' | 'metadata'>, frame: Frame | undefined, fraction: number): boolean {
  return !!overlay && !!frame && fraction === 0 && overlay.source.runId === data.runId &&
    overlay.source.runId === frame.runId && overlay.source.segmentId === frame.segmentId &&
    overlay.source.frameSeq === frame.seq && overlay.topologyHash === data.metadata.topologyHash;
}

export function candidateName(c: DesignCandidate): string { return c.name === 'BRICS product' ? `Designed fragment ${c.id.split('-').at(-1)}` : c.name || c.id; }

export type SiteObservation = { runId?: string; segmentId?: string; frameSeq?: number; pocketId?: number; topologyHash?: string };
/** Pocket numbers are scoped to their trajectory and segment, not the protein. */
export function siteRelation(source: DesignSource, site: SiteObservation): 'exact' | 'related' | null {
  const hash = source.topologyHash;
  if (!site.runId || !site.segmentId || !site.topologyHash || site.frameSeq === undefined || site.pocketId === undefined ||
    source.runId !== site.runId || source.segmentId !== site.segmentId || source.pocketId !== site.pocketId || hash !== site.topologyHash) return null;
  return source.frameSeq === site.frameSeq ? 'exact' : 'related';
}

export function observationKey(site: SiteObservation): string {
  return JSON.stringify([site.runId, site.segmentId, site.frameSeq, site.pocketId, site.topologyHash]);
}
