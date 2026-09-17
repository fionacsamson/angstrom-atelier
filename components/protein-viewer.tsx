'use client';

import { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import MolecularSurfaceWorker from '../workers/molecular-surface.worker?worker';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { SURFACE_MAX_TRIANGLES, surfaceMatches, type SurfaceResult, type SurfaceStamp } from '@/lib/surface-field';
import { canInterpolate, latestAnalysisFrame, type Frame, type Trajectory } from '@/lib/molecular';
import { overlayMatches, type CandidateOverlay } from '@/lib/design';

type Props = { data: Trajectory; position: number; measurementFrame?: Frame; selected: number | null; onSelect: (id: number) => void; showPockets: boolean; representation: string; surfaceMode: string; cutDepth: number; playing: boolean; rotate: boolean; reset: number; focus: number; onFps?: (fps: number) => void; overlay?: CandidateOverlay | null };

export default function ProteinViewer(props: Props) {
  const host = useRef<HTMLDivElement>(null), labels = useRef<HTMLDivElement>(null), latest = useRef(props);
  latest.current = props;
  const [error, setError] = useState('');
  const [surfaceStatus, setSurfaceStatus] = useState<{ stamp?: SurfaceStamp; error?: string }>({});
  useEffect(() => {
    const el = host.current, initial = props.data.frames[0];
    if (!el || !initial) return;
    let renderer: THREE.WebGLRenderer;
    try { renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'high-performance' }); }
    catch { setError('WebGL is unavailable. Enable hardware acceleration to explore the 3D structure.'); return; }
    setError(''); renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.75)); renderer.setClearColor(0x111418, 0);
    renderer.localClippingEnabled = true;
    renderer.outputColorSpace = THREE.SRGBColorSpace; renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = 1.1;
    renderer.domElement.setAttribute('aria-label', 'Interactive protein. Drag to rotate; scroll to zoom.');
    renderer.domElement.setAttribute('role', 'img'); el.appendChild(renderer.domElement);
    const data = props.data, coords = initial.xyz.map(v => new THREE.Vector3(v[0], v[1], v[2]));
    const scene = new THREE.Scene(), camera = new THREE.PerspectiveCamera(32, 1, .1, 1000);
    const box = new THREE.Box3().setFromPoints(data.caIndices.map(i => coords[i])), center = box.getCenter(new THREE.Vector3());
    const size = Math.max(20, box.getSize(new THREE.Vector3()).length());
    const defaultPosition = new THREE.Vector3(size * .6, size * .15, size * 1.7).add(center);
    camera.position.copy(defaultPosition);
    const controls = new OrbitControls(camera, renderer.domElement); controls.target.copy(center); controls.enableDamping = true; controls.dampingFactor = .075; controls.autoRotateSpeed = .55; controls.minDistance = 5; controls.maxDistance = size * 5;
    scene.add(new THREE.AmbientLight(0xdce9ff, 1.45));
    const key = new THREE.DirectionalLight(0xf3f7ff, 3); key.position.set(20, 30, 45); scene.add(key);
    const rim = new THREE.DirectionalLight(0x93b8eb, 3); rim.position.set(-30, -5, 5); scene.add(rim);
    const fill = new THREE.DirectionalLight(0x91abc2, 1.4); fill.position.set(8, -25, -20); scene.add(fill);
    const molecule = new THREE.Group(); scene.add(molecule);
    const designGroup = new THREE.Group(); scene.add(designGroup);
    let designKey = '';
    const clearDesign = () => { for (const child of [...designGroup.children]) { designGroup.remove(child); if (child instanceof THREE.Mesh || child instanceof THREE.LineSegments) { child.geometry.dispose(); const materials = Array.isArray(child.material) ? child.material : [child.material]; materials.forEach(m => m.dispose()); if (child instanceof THREE.InstancedMesh) child.dispose(); } } };
    const dummy = new THREE.Object3D();
    const atomGeo = new THREE.SphereGeometry(1, 12, 8), atomMat = new THREE.MeshPhongMaterial({ shininess: 70 });
    const heavy = data.atoms.flatMap((a, i) => a.element !== 'H' ? [i] : []);
    const atoms = new THREE.InstancedMesh(atomGeo, atomMat, heavy.length); atoms.instanceMatrix.setUsage(THREE.DynamicDrawUsage); atoms.frustumCulled = false; molecule.add(atoms);
    const colors: Record<string, number> = { C: 0xc3cfdf, N: 0x7190c1, O: 0xcb8076, S: 0xd5b86f };
    const vdw: Record<string, number> = { C: 1.7, N: 1.55, O: 1.52, S: 1.8 };
    heavy.forEach((index, i) => atoms.setColorAt(i, new THREE.Color(colors[data.atoms[index].element] || 0xc3cfdf)));
    const ribbonMat = new THREE.MeshPhysicalMaterial({ color: 0xe1ebfa, metalness: .12, roughness: .36, clearcoat: .35, side: THREE.DoubleSide, vertexColors: true });
    const surfaceGeometry = new THREE.BufferGeometry();
    const surfacePositions = new Float32Array(SURFACE_MAX_TRIANGLES * 9), surfaceNormals = new Float32Array(surfacePositions.length), surfaceColors = new Float32Array(surfacePositions.length);
    surfaceGeometry.setAttribute('position', new THREE.BufferAttribute(surfacePositions, 3).setUsage(THREE.DynamicDrawUsage));
    surfaceGeometry.setAttribute('normal', new THREE.BufferAttribute(surfaceNormals, 3).setUsage(THREE.DynamicDrawUsage));
    surfaceGeometry.setAttribute('color', new THREE.BufferAttribute(surfaceColors, 3).setUsage(THREE.DynamicDrawUsage));
    surfaceGeometry.setDrawRange(0, 0);
    const cutPlane = new THREE.Plane(), cutNormal = new THREE.Vector3(), cutPoint = new THREE.Vector3();
    const surfaceMaterial = new THREE.MeshPhysicalMaterial({ color: 0xbfc5ca, vertexColors: true, roughness: .65, metalness: 0, side: THREE.DoubleSide, transparent: true, opacity: .48, depthWrite: false });
    const surfaceMesh = new THREE.Mesh(surfaceGeometry, surfaceMaterial); surfaceMesh.frustumCulled = false; surfaceMesh.visible = false; surfaceMesh.renderOrder = 2; scene.add(surfaceMesh);
    let surfaceWorker: Worker | undefined, workerBusy = false, workerFailed = false, requestId = 0, requestedKey = '', requestedAt = -Infinity;
    let surfaceStamp: SurfaceStamp | undefined, surfaceBuildMs = 0, surfaceUpdates = 0;
    const stampFor = (frame: Frame): SurfaceStamp => {
      const p = latest.current, index = Math.floor(p.position), following = p.data.frames[index + 1];
      const fraction = p.playing && p.selected === null && following && canInterpolate(frame, following) ? p.position - index : 0;
      return { topology: data.metadata.topologyHash, run: data.runId, segment: frame.segmentId, seq: frame.seq, timePs: frame.timePs + (fraction ? fraction * (following.timePs - frame.timePs) : 0), interpolated: fraction > 0 };
    };
    const frameFor = () => { const p = latest.current; return p.data.frames[Math.max(0, Math.min(p.data.frames.length - 1, Math.floor(p.position)))]; };
    const startSurfaceWorker = () => {
      if (surfaceWorker || workerFailed) return;
      try {
        surfaceWorker = new MolecularSurfaceWorker();
        surfaceWorker.onmessage = (event: MessageEvent<SurfaceResult>) => {
          workerBusy = false;
          const result = event.data, current = frameFor(), p = latest.current;
          if (!current || result.id !== requestId || p.data.metadata.topologyHash !== data.metadata.topologyHash || p.data.runId !== data.runId) return;
          if (!surfaceMatches(result.stamp, stampFor(current), p.playing && p.selected === null)) { requestedKey = ''; return; }
          if (result.error) { workerFailed = true; surfaceStamp = undefined; setSurfaceStatus({ error: result.error }); return; }
          surfacePositions.set(result.positions); surfaceNormals.set(result.normals); surfaceColors.set(result.colors);
          surfaceGeometry.attributes.position.needsUpdate = true; surfaceGeometry.attributes.normal.needsUpdate = true; surfaceGeometry.attributes.color.needsUpdate = true;
          surfaceGeometry.setDrawRange(0, result.positions.length / 3);
          surfaceStamp = result.stamp; surfaceBuildMs = result.elapsedMs; surfaceUpdates++;
          setSurfaceStatus({ stamp: result.stamp });
        };
        surfaceWorker.onerror = event => { console.error('Molecular surface worker:', event.message); workerBusy = false; workerFailed = true; surfaceStamp = undefined; setSurfaceStatus({ error: 'Surface worker unavailable. Other representations remain available.' }); };
      } catch (error) { console.error('Molecular surface worker:', error); workerFailed = true; setSurfaceStatus({ error: 'Surface worker unavailable. Other representations remain available.' }); }
    };
    setSurfaceStatus({});
    const chains: number[][] = []; let segment: number[] = [];
    for (let j = 0; j < data.caIndices.length; j++) {
      const index = data.caIndices[j], previous = segment.at(-1), atom = data.atoms[index];
      if (previous !== undefined) {
        const a = data.atoms[previous];
        const broken = atom.chain !== a.chain || Number(atom.resId) > Number(a.resId) + 1 || coords[index].distanceTo(coords[previous]) > 4.8;
        if (broken) { if (segment.length > 1) chains.push(segment); segment = []; }
      }
      segment.push(index);
    }
    if (segment.length > 1) chains.push(segment);
    const caLookup = new Map(data.caIndices.map((index, j) => [index, j]));
    const ribbons = chains.map(indices => {
      const steps = Math.max(8, (indices.length - 1) * 5), sides = 8;
      const geometry = new THREE.BufferGeometry(), positions = new Float32Array((steps + 1) * sides * 3), normals = new Float32Array(positions.length), color = new Float32Array(positions.length), triangles: number[] = [];
      const widths = new Float32Array(steps + 1), heights = new Float32Array(steps + 1);
      const tint = new THREE.Color();
      for (let i = 0; i <= steps; i++) {
        const residue = indices[Math.min(indices.length - 1, Math.floor(i / steps * (indices.length - 1)))];
        const ss = data.secondary[caLookup.get(residue)!];
        widths[i] = ss === 'loop' ? .25 : ss === 'sheet' ? 1.45 : 1.03; heights[i] = ss === 'loop' ? .25 : .16;
        tint.setHex(ss === 'loop' ? 0x9fb1ce : 0xe0e8f4);
        for (let j = 0; j < sides; j++) { const offset = (i * sides + j) * 3; color.set([tint.r, tint.g, tint.b], offset); if (i < steps) { const a = i * sides + j, b = i * sides + (j + 1) % sides; triangles.push(a, b, a + sides, b, b + sides, a + sides); } }
      }
      geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3).setUsage(THREE.DynamicDrawUsage));
      geometry.setAttribute('normal', new THREE.BufferAttribute(normals, 3).setUsage(THREE.DynamicDrawUsage));
      geometry.setAttribute('color', new THREE.BufferAttribute(color, 3)); geometry.setIndex(triangles);
      const mesh = new THREE.Mesh(geometry, ribbonMat); mesh.frustumCulled = false; molecule.add(mesh);
      return { mesh, steps, sides, positions, normals, widths, heights, curve: new THREE.CatmullRomCurve3(indices.map(i => coords[i])) };
    });
    const lineGeo = new THREE.BufferGeometry(), linePositions = new Float32Array(data.bonds.length * 6);
    lineGeo.setAttribute('position', new THREE.BufferAttribute(linePositions, 3).setUsage(THREE.DynamicDrawUsage));
    const lineMat = new THREE.LineBasicMaterial({ color: 0xc5d5ec, transparent: true, opacity: .6 });
    const bonds = new THREE.LineSegments(lineGeo, lineMat); bonds.frustumCulled = false; molecule.add(bonds);
    const pocketGroup = new THREE.Group(); scene.add(pocketGroup);
    const pocketGeo = new THREE.IcosahedronGeometry(1, 2);
    const pocketMat = new THREE.MeshPhongMaterial({ color: 0xedaa69, emissive: 0xb65a1e, emissiveIntensity: .55, transparent: true, opacity: .21, depthWrite: false });
    const chosenMat = new THREE.MeshPhongMaterial({ color: 0xafd8e2, emissive: 0x377b93, emissiveIntensity: .6, transparent: true, opacity: .3, depthWrite: false });
    const glowCanvas = document.createElement('canvas'); glowCanvas.width = glowCanvas.height = 64;
    const context = glowCanvas.getContext('2d')!;
    const gradient = context.createRadialGradient(32, 32, 0, 32, 32, 32); gradient.addColorStop(0, '#ffb868aa'); gradient.addColorStop(.25, '#e18b3544'); gradient.addColorStop(1, '#e18b3500'); context.fillStyle = gradient; context.fillRect(0, 0, 64, 64);
    const glowTexture = new THREE.CanvasTexture(glowCanvas);
    const clearPockets = () => { for (const child of [...pocketGroup.children]) { pocketGroup.remove(child); if (child instanceof THREE.InstancedMesh) child.dispose(); if (child instanceof THREE.Sprite) child.material.dispose(); } };
    const resize = () => { const w = Math.max(1, el.clientWidth), h = Math.max(1, el.clientHeight); renderer.setSize(w, h); camera.aspect = w / h; camera.updateProjectionMatrix(); };
    const observer = new ResizeObserver(resize); observer.observe(el); resize();
    const point = new THREE.Vector3(), tangent = new THREE.Vector3(), normal = new THREE.Vector3(), binormal = new THREE.Vector3(), projected = new THREE.Vector3();
    const up = new THREE.Vector3(0, 1, 0), alternative = new THREE.Vector3(1, 0, 0);
    let raf = 0, lastGeometry = '', lastPocketKey = '', previousPockets: unknown = null, lastFocus = props.focus, lastReset = props.reset;
    let fpsStart = performance.now(), fpsFrames = 0, molecularUpdates = 0;
    const draw = (now: number) => {
      const p = latest.current;
      // A target switch can update props before React disposes this renderer.
      // Its atom and ribbon buffers belong exclusively to the original topology.
      if (p.data.runId !== data.runId || p.data.pdbId !== data.pdbId || p.data.metadata.topologyHash !== data.metadata.topologyHash) { raf = requestAnimationFrame(draw); return; }
      const frameIndex = Math.max(0, Math.min(p.data.frames.length - 1, Math.floor(p.position))), f = p.data.frames[frameIndex];
      if (!f || f.xyz.length !== coords.length) { raf = requestAnimationFrame(draw); return; }
      const measurement = latestAnalysisFrame(p.measurementFrame ? [p.measurementFrame] : [], f);
      const candidate = p.data.frames[Math.min(frameIndex + 1, p.data.frames.length - 1)];
      const next = canInterpolate(f, candidate) ? candidate : f;
      const fraction = next !== f ? p.position - frameIndex : 0;
      designGroup.visible = overlayMatches(p.overlay, p.data, f, p.position % 1);
      renderer.domElement.dataset.designCandidate = designGroup.visible ? p.overlay!.key : '';
      if (designGroup.visible && p.overlay && designKey !== p.overlay.key) {
        clearDesign(); designKey = p.overlay.key;
        const pose = p.overlay.pose, heavyAtoms = pose.atoms.flatMap((a, i) => a.element !== 'H' ? [i] : []);
        const geometry = new THREE.SphereGeometry(1, 12, 8), material = new THREE.MeshPhongMaterial({ shininess: 90 });
        const mesh = new THREE.InstancedMesh(geometry, material, heavyAtoms.length); mesh.frustumCulled = false;
        heavyAtoms.forEach((index, i) => { const xyz = pose.xyz[index]; dummy.position.set(xyz[0], xyz[1], xyz[2]); dummy.scale.setScalar(p.overlay!.workflow === 'small-molecule' ? .4 : .3); dummy.updateMatrix(); mesh.setMatrixAt(i, dummy.matrix); mesh.setColorAt(i, new THREE.Color(({ C: 0x56d7bb, O: 0xf48b8b, N: 0x86a9ff, S: 0xf8d786 } as Record<string, number>)[pose.atoms[index].element] || 0x56d7bb)); });
        designGroup.add(mesh);
        const vertices: number[] = [];
        for (const [a, b] of pose.bonds) { if (!pose.xyz[a] || !pose.xyz[b] || pose.atoms[a].element === 'H' || pose.atoms[b].element === 'H') continue; vertices.push(...pose.xyz[a], ...pose.xyz[b]); }
        const bondGeometry = new THREE.BufferGeometry(); bondGeometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
        designGroup.add(new THREE.LineSegments(bondGeometry, new THREE.LineBasicMaterial({ color: 0x75e0c7 })));
      }
      const geomKey = `${f.segmentId}:${f.seq}:${fraction.toFixed(5)}:${p.representation}:${p.selected}:${p.showPockets}:${measurement?.seq}`;
      if (geomKey !== lastGeometry) {
        lastGeometry = geomKey; molecularUpdates++;
        for (let i = 0; i < coords.length; i++) { const a = f.xyz[i], b = next.xyz[i]; coords[i].set(a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction, a[2] + (b[2] - a[2]) * fraction); }
        for (const r of ribbons) {
          r.mesh.visible = p.representation === 'ribbon'; if (!r.mesh.visible) continue;
          normal.copy(up);
          for (let i = 0; i <= r.steps; i++) {
            r.curve.getPoint(i / r.steps, point); r.curve.getTangent(i / r.steps, tangent);
            normal.addScaledVector(tangent, -normal.dot(tangent));
            if (normal.lengthSq() < .001) normal.copy(Math.abs(tangent.y) < .9 ? up : alternative).addScaledVector(tangent, -normal.dot(tangent));
            normal.normalize(); binormal.crossVectors(tangent, normal).normalize();
            for (let j = 0; j < r.sides; j++) {
              const angle = j / r.sides * Math.PI * 2, c = Math.cos(angle), s = Math.sin(angle), offset = (i * r.sides + j) * 3;
              r.positions[offset] = point.x + normal.x * c * r.widths[i] + binormal.x * s * r.heights[i];
              r.positions[offset + 1] = point.y + normal.y * c * r.widths[i] + binormal.y * s * r.heights[i];
              r.positions[offset + 2] = point.z + normal.z * c * r.widths[i] + binormal.z * s * r.heights[i];
              projected.copy(normal).multiplyScalar(c / r.widths[i]).addScaledVector(binormal, s / r.heights[i]).normalize(); r.normals.set([projected.x, projected.y, projected.z], offset);
            }
          }
          r.mesh.geometry.attributes.position.needsUpdate = true; r.mesh.geometry.attributes.normal.needsUpdate = true;
        }
        atoms.visible = p.representation === 'sticks' || p.representation === 'spacefill';
        if (atoms.visible) {
          heavy.forEach((index, i) => { dummy.position.copy(coords[index]); dummy.scale.setScalar(p.representation === 'spacefill' ? vdw[data.atoms[index].element] || 1.7 : .34); dummy.updateMatrix(); atoms.setMatrixAt(i, dummy.matrix); }); atoms.instanceMatrix.needsUpdate = true;
        }
        const selected = measurement?.pockets.find(pk => pk.id === p.selected), residues = new Set(selected?.residues || []);
        let offset = 0;
        for (const [a, b] of data.bonds) {
          if (data.atoms[a].element === 'H' || data.atoms[b].element === 'H') continue;
          if (p.representation === 'sticks' || (p.showPockets && (residues.has(data.atoms[a].residue) || residues.has(data.atoms[b].residue)))) {
            coords[a].toArray(linePositions, offset); coords[b].toArray(linePositions, offset + 3); offset += 6;
          }
        }
        lineGeo.setDrawRange(0, offset / 3); lineGeo.attributes.position.needsUpdate = true;
      }
      const wantsSurface = p.representation === 'surface', currentStamp = stampFor(f);
      const matches = surfaceMatches(surfaceStamp, currentStamp, p.playing && p.selected === null);
      surfaceMesh.visible = wantsSurface && matches;
      if (wantsSurface) {
        startSurfaceWorker();
        const key = `${f.segmentId}:${f.seq}:${currentStamp.interpolated ? 'display' : 'exact'}:${currentStamp.timePs}`;
        if (surfaceWorker && !workerBusy && !workerFailed && key !== requestedKey && now - requestedAt >= 50) {
          workerBusy = true; requestedKey = key; requestedAt = now;
          const xyz = new Float32Array(heavy.length * 3), radii = new Float32Array(heavy.length);
          heavy.forEach((index, i) => { xyz.set(currentStamp.interpolated ? [coords[index].x, coords[index].y, coords[index].z] : f.xyz[index], i * 3); radii[i] = vdw[data.atoms[index].element] || 1.7; });
          surfaceWorker.postMessage({ id: ++requestId, stamp: currentStamp, xyz, radii }, [xyz.buffer, radii.buffer]);
        }
        const translucent = p.surfaceMode === 'translucent';
        if (surfaceMaterial.transparent !== translucent) { surfaceMaterial.transparent = translucent; surfaceMaterial.needsUpdate = true; }
        surfaceMaterial.opacity = translucent ? .42 : 1; surfaceMaterial.depthWrite = !translucent; surfaceMaterial.side = translucent ? THREE.FrontSide : THREE.DoubleSide;
        const clipped = p.surfaceMode === 'cutaway';
        if (!!surfaceMaterial.clippingPlanes?.length !== clipped) { surfaceMaterial.clippingPlanes = clipped ? [cutPlane] : []; surfaceMaterial.needsUpdate = true; }
        if (clipped) {
          // Remove the camera-facing portion of the envelope only; cavity data stays intact.
          cutNormal.copy(controls.target).sub(camera.position).normalize();
          cutPoint.copy(controls.target).addScaledVector(cutNormal, (p.cutDepth - 50) / 100 * size);
          cutPlane.setFromNormalAndCoplanarPoint(cutNormal, cutPoint);
        }
      }
      renderer.domElement.dataset.surfaceFrameSeq = surfaceMesh.visible ? String(surfaceStamp?.seq) : '';
      renderer.domElement.dataset.surfaceTimePs = surfaceMesh.visible ? String(surfaceStamp?.timePs) : '';
      renderer.domElement.dataset.surfacePending = String(wantsSurface && !matches && !workerFailed);
      const pkKey = `${measurement?.segmentId}:${measurement?.seq}:${p.selected}:${p.showPockets}`;
      if (pkKey !== lastPocketKey || previousPockets !== measurement?.pockets) {
        lastPocketKey = pkKey; previousPockets = measurement?.pockets; clearPockets();
        if (p.showPockets) for (const pk of measurement?.pockets || []) {
          if (pk.persistent === false) continue;
          const cloud = new THREE.InstancedMesh(pocketGeo, pk.id === p.selected ? chosenMat : pocketMat, pk.points.length); cloud.frustumCulled = false;
          pk.points.forEach((v, i) => { dummy.position.set(v[0], v[1], v[2]); dummy.scale.setScalar(pk.radii?.[i] ?? 1); dummy.updateMatrix(); cloud.setMatrixAt(i, dummy.matrix); }); pocketGroup.add(cloud);
          const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, opacity: pk.id === p.selected ? .65 : .4 })); sprite.position.set(pk.center[0], pk.center[1], pk.center[2]); sprite.scale.setScalar(12); pocketGroup.add(sprite);
        }
      }
      // Keep the most recent measured alpha spheres fixed, not interpolated with
      // the moving protein. Their source time is displayed by the parent view.
      // Alpha spheres overlap heavily; low opacity keeps their measured extent
      // visible without obscuring the protein behind accumulated layers.
      pocketGroup.visible = p.showPockets && !!measurement;
      // Opaque alpha spheres depth-test as a union in surface mode, eliminating
      // the stacked transparent-shell effect while retaining measured radii.
      const opaquePockets = wantsSurface && !designGroup.visible;
      for (const material of [pocketMat, chosenMat]) {
        if (material.transparent === opaquePockets) { material.transparent = !opaquePockets; material.needsUpdate = true; }
        material.depthWrite = opaquePockets;
      }
      pocketMat.opacity = opaquePockets ? 1 : .025; chosenMat.opacity = opaquePockets ? 1 : .035;
      chosenMat.color.setHex(wantsSurface ? 0x3692de : 0xafd8e2);
      chosenMat.emissiveIntensity = wantsSurface ? .25 : .6; pocketMat.emissiveIntensity = wantsSurface ? .25 : .55;
      if (p.reset !== lastReset) { lastReset = p.reset; controls.target.copy(center); camera.position.copy(defaultPosition); }
      if (p.focus !== lastFocus) { lastFocus = p.focus; const pk = measurement?.pockets.find(x => x.id === p.selected); if (pk) { projected.copy(camera.position).sub(controls.target).normalize(); controls.target.set(pk.center[0], pk.center[1], pk.center[2]); camera.position.copy(controls.target).addScaledVector(projected, 28); } }
      // A protein trial can miss its intended site; show its actual location in
      // context instead of leaving an off-site candidate outside a cavity zoom.
      if (designGroup.visible && p.overlay?.workflow === 'protein-binder' && renderer.domElement.dataset.designFramed !== p.overlay.key) {
        renderer.domElement.dataset.designFramed = p.overlay.key;
        const bounds = new THREE.Box3().setFromPoints([...data.caIndices.map(i => coords[i]), ...p.overlay.pose.xyz.map(v => new THREE.Vector3(...v as [number, number, number]))]);
        bounds.getCenter(controls.target); projected.copy(camera.position).sub(controls.target).normalize();
        camera.position.copy(controls.target).addScaledVector(projected, Math.max(35, bounds.getSize(new THREE.Vector3()).length() * 1.6));
      }
      controls.autoRotate = p.rotate; controls.update(); renderer.render(scene, camera);
      labels.current?.querySelectorAll<HTMLButtonElement>('button').forEach(button => { const pk = measurement?.pockets.find(x => String(x.id) === button.dataset.id); if (!pk) { button.style.visibility = 'hidden'; return; } projected.set(pk.center[0], pk.center[1], pk.center[2]).project(camera); button.style.left = `${(projected.x * .5 + .5) * el.clientWidth}px`; button.style.top = `${(-projected.y * .5 + .5) * el.clientHeight}px`; button.style.visibility = projected.z > 1 || Math.abs(projected.x) > 1 || Math.abs(projected.y) > 1 ? 'hidden' : 'visible'; });
      fpsFrames++;
      if (now - fpsStart >= 1000) {
        const fps = Math.round(fpsFrames * 1000 / (now - fpsStart)); p.onFps?.(fps);
        renderer.domElement.dataset.renderFps = String(fps); renderer.domElement.dataset.molecularUpdatesPerSecond = String(molecularUpdates * 1000 / (now - fpsStart)); renderer.domElement.dataset.geometries = String(renderer.info.memory.geometries); renderer.domElement.dataset.textures = String(renderer.info.memory.textures);
        renderer.domElement.dataset.measuredPocketFrameSeq = measurement ? String(measurement.seq) : '';
        renderer.domElement.dataset.measuredPocketTimePs = measurement ? String(measurement.timePs) : '';
        (window as Window & { atelierDiagnostics?: unknown }).atelierDiagnostics = { fps, molecularUpdatesPerSecond: molecularUpdates * 1000 / (now - fpsStart), geometries: renderer.info.memory.geometries, textures: renderer.info.memory.textures, atomCount: coords.length, topologyHash: p.data.metadata.topologyHash, frameSeq: f.seq, measuredPocketFrameSeq: measurement?.seq ?? null, measuredPocketTimePs: measurement?.timePs ?? null, interpolationFraction: fraction };
        renderer.domElement.dataset.surfaceUpdatesPerSecond = String(surfaceUpdates * 1000 / (now - fpsStart));
        renderer.domElement.dataset.surfaceBuildMs = surfaceBuildMs.toFixed(1);
        fpsStart = now; fpsFrames = 0; molecularUpdates = 0; surfaceUpdates = 0;
      }
      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => { cancelAnimationFrame(raf); clearDesign(); surfaceWorker?.terminate(); surfaceGeometry.dispose(); surfaceMaterial.dispose(); observer.disconnect(); controls.dispose(); clearPockets(); for (const r of ribbons) r.mesh.geometry.dispose(); ribbonMat.dispose(); atoms.dispose(); atomGeo.dispose(); atomMat.dispose(); lineGeo.dispose(); lineMat.dispose(); pocketGeo.dispose(); pocketMat.dispose(); chosenMat.dispose(); glowTexture.dispose(); renderer.dispose(); renderer.domElement.remove(); };
  }, [props.data.metadata.topologyHash, props.data.runId, props.data.pdbId]);
  const frame = props.data.frames[Math.max(0, Math.min(props.data.frames.length - 1, Math.floor(props.position)))];
  const measurement = latestAnalysisFrame(props.measurementFrame ? [props.measurementFrame] : [], frame);
  const following = props.data.frames[Math.floor(props.position) + 1];
  const displayFraction = frame && following && props.playing && props.selected === null && canInterpolate(frame, following) ? props.position % 1 : 0;
  const currentStamp = frame ? { topology: props.data.metadata.topologyHash, run: props.data.runId, segment: frame.segmentId, seq: frame.seq, timePs: frame.timePs + (displayFraction ? displayFraction * (following.timePs - frame.timePs) : 0) } : undefined;
  const surfaceReady = !!currentStamp && surfaceMatches(surfaceStatus.stamp, currentStamp, props.playing && props.selected === null);
  const surfaceExact = surfaceReady && surfaceStatus.stamp?.seq === frame?.seq;
  return <>{props.representation === 'surface' && <div className="surface-caption" role="status">{surfaceStatus.error || (!surfaceReady ? 'Building molecular surface…' : `Surface at ${surfaceStatus.stamp!.timePs.toFixed(2)} ps${surfaceStatus.stamp?.interpolated ? ' · interpolated' : !surfaceExact ? ' · updating' : ''}`)}<span>Smoothed envelope · display only</span></div>}<div ref={host} className="protein-canvas" /><div ref={labels} className="pocket-labels">{props.showPockets && measurement?.pockets.filter(p => p.persistent !== false).map(p => <button key={p.id} className={`pocket-pin ${props.selected === p.id ? 'selected' : ''}`} data-id={p.id} onClick={() => props.onSelect(p.id)} aria-label={`Select cavity ${p.id} measured at ${measurement.timePs} picoseconds`}><span />P{String(p.id).padStart(2, '0')}</button>)}</div>{error && <div role="alert" className="viewer-error">{error}</div>}</>;
}
