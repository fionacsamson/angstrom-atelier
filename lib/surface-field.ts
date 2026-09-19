import type { WallSite } from './cavity-walls';
/** Presentation-only Gaussian density. Distances, radii and origin are in Å. */
export const SURFACE_RESOLUTION = 96;
export const SURFACE_MAX_TRIANGLES = 100000;
export type SurfaceStamp = { topology: string; run?: string; segment?: string; seq: number; timePs: number; interpolated?: boolean };
export type SurfaceRequest = { id: number; stamp: SurfaceStamp; xyz: Float32Array; radii: Float32Array; sites?: WallSite[]; selected?: number | null };
export type SurfaceResult = { id: number; stamp: SurfaceStamp; positions: Float32Array; normals: Float32Array; colors: Float32Array; elapsedMs: number; spacing: number; mask?: Float32Array; chosen?: Float32Array; error?: string };

/** Retry dense conformations at a coarser display resolution within the same buffer cap. */
export function boundedSurface(cubes: { resolution: number; field: Float32Array; normal_cache: Float32Array; count: number; isolation: number; init: (n: number) => void; update: () => void }, xyz: Float32Array, radii: Float32Array) {
  for (;;) {
    const grid = fillSurfaceField(xyz, radii, cubes.field, cubes.resolution);
    cubes.isolation = 1; cubes.normal_cache.fill(0); cubes.update();
    if (cubes.count <= SURFACE_MAX_TRIANGLES * 3) return { ...grid, resolution: cubes.resolution };
    if (cubes.resolution <= 40) throw new Error('Surface exceeds the bounded display mesh.');
    cubes.init(Math.max(40, cubes.resolution - 16));
  }
}

/** Lag is permitted only during forward playback, never for exact-frame inspection. */
export function surfaceMatches(source: SurfaceStamp | undefined, current: SurfaceStamp, allowLag: boolean) {
  return !!source && source.topology === current.topology && source.run === current.run && source.segment === current.segment &&
    source.timePs <= current.timePs && (allowLag ? source.seq <= current.seq : source.seq === current.seq && source.timePs === current.timePs);
}

export function fillSurfaceField(xyz: Float32Array, radii: Float32Array, field: Float32Array, resolution = SURFACE_RESOLUTION) {
  if (!radii.length || xyz.length !== radii.length * 3 || field.length !== resolution ** 3 || resolution < 16) throw new Error('Invalid surface input dimensions.');
  if (!xyz.every(Number.isFinite) || !radii.every(r => Number.isFinite(r) && r > 0 && r <= 3)) throw new Error('Invalid surface coordinates or atom radii.');
  const lower = [Infinity, Infinity, Infinity], upper = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < radii.length; i++) for (let axis = 0; axis < 3; axis++) {
    lower[axis] = Math.min(lower[axis], xyz[i * 3 + axis] - radii[i] * 2.2);
    upper[axis] = Math.max(upper[axis], xyz[i * 3 + axis] + radii[i] * 2.2);
  }
  // MarchingCubes excludes boundary layers. Leave four extra voxels on each side.
  const span = Math.max(12, ...upper.map((v, i) => v - lower[i]));
  const spacing = span / (resolution - 8), side = spacing * resolution;
  const origin = lower.map((v, i) => (v + upper[i] - side) / 2);
  field.fill(0);
  const n2 = resolution * resolution;
  for (let i = 0; i < radii.length; i++) {
    const ax = xyz[3 * i], ay = xyz[3 * i + 1], az = xyz[3 * i + 2], r = radii[i], cutoff = r * 2.2;
    const lo = [ax, ay, az].map((v, k) => Math.max(1, Math.floor((v - cutoff - origin[k]) / spacing)));
    const hi = [ax, ay, az].map((v, k) => Math.min(resolution - 2, Math.ceil((v + cutoff - origin[k]) / spacing)));
    const factor = -2 / (r * r), cutoff2 = cutoff * cutoff;
    for (let z = lo[2]; z <= hi[2]; z++) {
      const dz2 = (origin[2] + z * spacing - az) ** 2;
      for (let y = lo[1]; y <= hi[1]; y++) {
        const yz2 = dz2 + (origin[1] + y * spacing - ay) ** 2;
        if (yz2 > cutoff2) continue;
        for (let x = lo[0]; x <= hi[0]; x++) {
          const d2 = yz2 + (origin[0] + x * spacing - ax) ** 2;
          if (d2 <= cutoff2) field[z * n2 + y * resolution + x] += Math.exp(2 + factor * d2);
        }
      }
    }
  }
  return { origin, side, spacing };
}

/** MarchingCubes uses 2*i/N - 1, not endpoint-inclusive 2*i/(N-1) - 1. */
export function toAngstroms(positions: Float32Array, origin: number[], side: number) {
  for (let i = 0; i < positions.length; i++) positions[i] = origin[i % 3] + (positions[i] + 1) * side / 2;
}

/** Local density occlusion for illustration only; never used as a pocket metric. */
export function surfaceShading(positions: Float32Array, normals: Float32Array, field: Float32Array, spacing: number, resolution = SURFACE_RESOLUTION) {
  const colors = new Float32Array(positions.length), distance = 3 / spacing, n2 = resolution * resolution;
  // Three outward, normal-weighted probes. No ray marching or per-vertex arrays.
  for (let i = 0; i < positions.length; i += 3) {
    const nx = normals[i], ny = normals[i + 1], nz = normals[i + 2];
    const px = (positions[i] + 1) * resolution / 2, py = (positions[i + 1] + 1) * resolution / 2, pz = (positions[i + 2] + 1) * resolution / 2;
    const bx = Math.round(px), by = Math.round(py), bz = Math.round(pz);
    let blocked = 0;
    const sx = Math.round(px + Math.sign(nx) * distance), sy = Math.round(py + Math.sign(ny) * distance), sz = Math.round(pz + Math.sign(nz) * distance);
    if (sx >= 0 && sx < resolution && field[bz * n2 + by * resolution + sx] >= 1) blocked += Math.abs(nx);
    if (sy >= 0 && sy < resolution && field[bz * n2 + sy * resolution + bx] >= 1) blocked += Math.abs(ny);
    if (sz >= 0 && sz < resolution && field[sz * n2 + by * resolution + bx] >= 1) blocked += Math.abs(nz);
    const shade = 1 - .45 * blocked / (Math.abs(nx) + Math.abs(ny) + Math.abs(nz) || 1);
    colors[i] = colors[i + 1] = colors[i + 2] = shade;
  }
  return colors;
}
