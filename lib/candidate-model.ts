import * as THREE from 'three';
import type { DesignPose, DesignWorkflow } from './design';

/** Display geometry only. Never normalize or modify the stored Å coordinates. */
export function candidateModel(pose: DesignPose, workflow: DesignWorkflow, centered = false) {
  const group = new THREE.Group(), dummy = new THREE.Object3D();
  const heavy = pose.atoms.flatMap((a, i) => a.element !== 'H' ? [i] : []);
  const bounds = new THREE.Box3().setFromPoints(heavy.map(i => new THREE.Vector3(...pose.xyz[i] as [number, number, number])));
  const center = bounds.getCenter(new THREE.Vector3());
  const colors: Record<string, number> = { C: workflow === 'protein-binder' ? 0xa89bec : 0xf4bf77, O: 0xef7d7d, N: 0x839bdf, S: 0xe9ce70, F: 0x86b69c, Cl: 0x86b69c };
  const material = new THREE.MeshPhysicalMaterial({ roughness: .35, metalness: 0, clearcoat: .25 });
  const atoms = new THREE.InstancedMesh(new THREE.SphereGeometry(1, 16, 12), material, heavy.length);
  atoms.frustumCulled = false;
  heavy.forEach((index, i) => {
    dummy.position.fromArray(pose.xyz[index]); dummy.scale.setScalar(workflow === 'protein-binder' ? .43 : .53); dummy.updateMatrix();
    atoms.setMatrixAt(i, dummy.matrix); atoms.setColorAt(i, new THREE.Color(colors[pose.atoms[index].element] || 0xe4c499));
  });
  group.add(atoms);
  const links = pose.bonds.filter(([a, b]) => pose.xyz[a] && pose.xyz[b] && pose.atoms[a].element !== 'H' && pose.atoms[b].element !== 'H');
  const bonds = new THREE.InstancedMesh(new THREE.CylinderGeometry(1, 1, 1, 8), new THREE.MeshPhysicalMaterial({ color: workflow === 'protein-binder' ? 0xb4a9ed : 0xe5b875, roughness: .42 }), links.length);
  const a = new THREE.Vector3(), b = new THREE.Vector3(), delta = new THREE.Vector3(), up = new THREE.Vector3(0, 1, 0);
  links.forEach(([ia, ib], i) => {
    a.fromArray(pose.xyz[ia]); b.fromArray(pose.xyz[ib]); delta.subVectors(b, a);
    dummy.position.copy(a).add(b).multiplyScalar(.5); dummy.quaternion.setFromUnitVectors(up, delta.clone().normalize()); dummy.scale.set(.19, delta.length(), .19); dummy.updateMatrix(); bonds.setMatrixAt(i, dummy.matrix);
  });
  bonds.frustumCulled = false; group.add(bonds);
  if (centered) group.position.copy(center).negate();
  return { group, center, radius: Math.max(2, bounds.getSize(new THREE.Vector3()).length() / 2) };
}

export function disposeCandidate(group: THREE.Group) {
  group.traverse(child => {
    if (child instanceof THREE.Mesh || child instanceof THREE.LineSegments) {
      child.geometry.dispose(); (Array.isArray(child.material) ? child.material : [child.material]).forEach(m => m.dispose());
      if (child instanceof THREE.InstancedMesh) child.dispose();
    }
  });
  group.clear();
}
