import type { Trajectory } from './molecular';
export const API_BASE = process.env.NEXT_PUBLIC_API_URL || 'http://127.0.0.1:8765';
let token = '';
export type Health = { modalConfigured: boolean; deployed: boolean; budgetConfirmed: boolean; canLaunch: boolean; canPrepare?: boolean; reason: string; approvedTargetIds?: string[] };
export type Budget = { committedUsd: number; availableUsd: number; computeCapUsd: number; settledUsd: number; calibrationAvailableUsd: number };
export type Run = { runId: string; targetId: string; status: string; phase: string; error?: string | null; frameCount?: number; lastSeq?: number; metadata?: Record<string, unknown>; created?: string; config?: Record<string, unknown> };
export async function session() {
  const response = await fetch(`${API_BASE}/api/session`, { signal: AbortSignal.timeout(5000) });
  if (!response.ok) throw new Error('The local service could not establish a session.');
  token = ((await response.json()) as { token: string }).token;
  return token;
}
export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  if (!token) await session();
  const response = await fetch(`${API_BASE}${path}`, { ...options, headers: { 'Content-Type': 'application/json', 'X-Atelier-Token': token, ...options.headers }, signal: options.signal || AbortSignal.timeout(15000) });
  if (!response.ok) {
    const body = await response.json().catch(() => ({})) as { detail?: unknown };
    throw new Error(typeof body.detail === 'string' ? body.detail : `The local service returned ${response.status}.`);
  }
  return response.json();
}
export function trajectory(runId: string, after = -1) { return api<Trajectory>(`/api/runs/${encodeURIComponent(runId)}/trajectory?after=${after}&limit=400`); }
export function eventUrl(runId: string, after: number) { return `${API_BASE.replace(/^http/, 'ws')}/api/runs/${encodeURIComponent(runId)}/events?after=${after}`; }
export function eventProtocols() { return ['atelier', token]; }
export async function exportFrame(runId: string, frameSeq: number, pocketId?: number, modality = 'small-molecule') {
  return downloadArtifact(`/api/runs/${encodeURIComponent(runId)}/exports`, { frameSeq, pocketId, modality });
}
export async function downloadArtifact(path: string, body: unknown) {
  const result = await api<{ url: string; filename: string }>(path, { method: 'POST', body: JSON.stringify(body) });
  const response = await fetch(`${API_BASE}${result.url}`, { headers: { 'X-Atelier-Token': token } });
  if (!response.ok) throw new Error('Could not download the saved design package.');
  const url = URL.createObjectURL(await response.blob());
  const a = document.createElement('a'); a.href = url; a.download = result.filename; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}
