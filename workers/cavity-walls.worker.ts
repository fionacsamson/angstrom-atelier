import { Color, MeshBasicMaterial } from 'three';
import { MarchingCubes } from 'three/addons/objects/MarchingCubes.js';
import { fillSurfaceField, surfaceShading, toAngstroms, SURFACE_MAX_TRIANGLES, SURFACE_RESOLUTION, type SurfaceRequest } from '../lib/surface-field';
import { cavityWallMask, wallContours, type WallSite } from '../lib/cavity-walls';

const cubes = new MarchingCubes(SURFACE_RESOLUTION, new MeshBasicMaterial(), false, false, SURFACE_MAX_TRIANGLES);
cubes.isolation = 1;
self.onmessage = (event: MessageEvent<SurfaceRequest & { sites: WallSite[]; selected: number | null }>) => {
  const request = event.data;
  try {
    const grid = fillSurfaceField(request.xyz, request.radii, cubes.field);
    cubes.normal_cache.fill(0); cubes.update();
    if (cubes.count > SURFACE_MAX_TRIANGLES * 3) throw new Error('Cavity wall mesh exceeds display limit.');
    const positions = cubes.positionArray.slice(0, cubes.count * 3), normals = cubes.normalArray.slice(0, cubes.count * 3);
    const shades = surfaceShading(positions, normals, cubes.field, grid.spacing);
    toAngstroms(positions, grid.origin, grid.side);
    const { mask, chosen } = cavityWallMask(positions, request.sites, request.selected);
    const p: number[] = [], n: number[] = [], c: number[] = [];
    const amber = new Color(0xd5a970), blue = new Color(0xa6d4e4), base = new Color(0xb6c4df), color = new Color();
    for (let i = 0; i < mask.length; i += 3) {
      if (Math.max(mask[i], mask[i + 1], mask[i + 2]) < .2) continue;
      for (let j = i; j < i + 3; j++) {
        for (let k = 0; k < 3; k++) { p.push(positions[j * 3 + k] + normals[j * 3 + k] * .035); n.push(normals[j * 3 + k]); }
        color.copy(base).lerp(chosen[j] > .1 ? blue : amber, mask[j]);
        c.push(color.r * shades[j * 3], color.g * shades[j * 3], color.b * shades[j * 3]);
      }
    }
    const contourPositions = positions.map((v, i) => v + normals[i] * .06);
    const lines = wallContours(contourPositions, request.selected === null ? mask : chosen);
    const output = { id: request.id, stamp: request.stamp, selected: request.selected, positions: new Float32Array(p), normals: new Float32Array(n), colors: new Float32Array(c), lines };
    self.postMessage(output, { transfer: [output.positions.buffer, output.normals.buffer, output.colors.buffer, output.lines.buffer] });
  } catch (error) { self.postMessage({ id: request.id, stamp: request.stamp, error: error instanceof Error ? error.message : 'Cavity surface unavailable.' }); }
};
