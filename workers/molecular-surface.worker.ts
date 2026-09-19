import { cavityWallMask } from '../lib/cavity-walls';
import { MeshBasicMaterial } from 'three';
import { MarchingCubes } from 'three/addons/objects/MarchingCubes.js';
import { boundedSurface, surfaceShading, toAngstroms, SURFACE_MAX_TRIANGLES, SURFACE_RESOLUTION, type SurfaceRequest, type SurfaceResult } from '../lib/surface-field';

// One reusable bounded field/mesh. No browser rendering or network in this worker.
const cubes = new MarchingCubes(SURFACE_RESOLUTION, new MeshBasicMaterial(), false, false, SURFACE_MAX_TRIANGLES);
cubes.isolation = 1;
self.onmessage = (event: MessageEvent<SurfaceRequest>) => {
  const request = event.data, start = performance.now();
  try {
    const grid = boundedSurface(cubes, request.xyz, request.radii);
    const positions = cubes.positionArray.slice(0, cubes.count * 3), normals = cubes.normalArray.slice(0, cubes.count * 3);
    const colors = surfaceShading(positions, normals, cubes.field, grid.spacing, grid.resolution);
    toAngstroms(positions, grid.origin, grid.side);
    const { mask, chosen } = cavityWallMask(positions, request.sites || [], request.selected ?? null);
    const result: SurfaceResult = { id: request.id, stamp: request.stamp, positions, normals, colors, mask, chosen, elapsedMs: performance.now() - start, spacing: grid.spacing };
    self.postMessage(result, { transfer: [positions.buffer, normals.buffer, colors.buffer, mask.buffer, chosen.buffer] });
  } catch (error) {
    self.postMessage({ id: request.id, stamp: request.stamp, error: error instanceof Error ? error.message : 'Surface computation failed.' });
  }
};
