/** Display mask of measured fpocket alpha spheres. All lengths are in Å. */
export type WallSite = { id: number; points: number[][]; radii?: number[] };
export function cavityWallMask(positions: Float32Array, sites: WallSite[], selected: number | null) {
  const cell = 4, reach = 1.4;
  const bins = new Map<string, { point: number[]; radius: number; selected: boolean }[]>();
  for (const site of sites) for (let i = 0; i < site.points.length; i++) {
    const point = site.points[i], radius = site.radii?.[i] ?? 1;
    const low = point.map(v => Math.floor((v - radius - reach) / cell));
    const high = point.map(v => Math.floor((v + radius + reach) / cell));
    const sphere = { point, radius, selected: site.id === selected };
    for (let x = low[0]; x <= high[0]; x++) for (let y = low[1]; y <= high[1]; y++) for (let z = low[2]; z <= high[2]; z++) {
      const key = [x, y, z].join(':'); const list = bins.get(key) || []; list.push(sphere); bins.set(key, list);
    }
  }
  const mask = new Float32Array(positions.length / 3), chosen = new Float32Array(mask.length);
  for (let i = 0; i < mask.length; i++) {
    const x = positions[i * 3], y = positions[i * 3 + 1], z = positions[i * 3 + 2];
    for (const sphere of bins.get([Math.floor(x / cell), Math.floor(y / cell), Math.floor(z / cell)].join(':')) || []) {
      const distance = Math.hypot(x - sphere.point[0], y - sphere.point[1], z - sphere.point[2]) - sphere.radius;
      const value = Math.max(0, Math.min(1, 1 - distance / reach));
      mask[i] = Math.max(mask[i], value);
      if (sphere.selected) chosen[i] = Math.max(chosen[i], value);
    }
  }
  return { mask, chosen };
}

/** Trace a scalar contour across triangle interiors, without exposing mesh edges. */
export function wallContours(positions: Float32Array, mask: Float32Array, threshold = .5) {
  const lines: number[] = [];
  for (let i = 0; i < mask.length; i += 3) {
    const points: number[][] = [];
    for (const [a, b] of [[i, i + 1], [i + 1, i + 2], [i + 2, i]]) {
      if ((mask[a] >= threshold) === (mask[b] >= threshold)) continue;
      const t = (threshold - mask[a]) / (mask[b] - mask[a]);
      points.push([0, 1, 2].map(k => positions[a * 3 + k] + t * (positions[b * 3 + k] - positions[a * 3 + k])));
    }
    if (points.length === 2) lines.push(...points[0], ...points[1]);
  }
  return new Float32Array(lines);
}
