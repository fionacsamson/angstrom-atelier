"""Auditable explicit-solvent OpenMM engine, independent of cloud and HTTP transports.

Only protein heavy atoms are streamed in angstroms. Checkpoints retain the entire
solvated system. Coordinate alignment is rigid display-frame bookkeeping, not MD.
"""
from __future__ import annotations
import copy
import csv
import hashlib
import io
import json
import math
import os
import random
import subprocess
import platform as hardware_platform
import time
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable
import numpy as np
from .targets import source_bytes, source_record, resolve_target, residue_key, target_definition_hash

PROTOCOL = {
    "version": "explicit-v1", "forcefields": ["amber14/protein.ff14SB.xml", "amber14/tip3p.xml"],
    "waterModel": "tip3p", "paddingNm": 1., "ionicStrengthM": .15, "pH": 7.4,
    "temperatureK": 300., "pressureBar": 1., "timestepFs": 2., "frictionPerPs": 1.,
    "nonbondedMethod": "PME", "cutoffNm": 1., "constraints": "HBonds",
    "stages": [
        {"name": "restrained-nvt", "durationPs": 100., "restraintK": 1000., "barostatInterval": 0},
        *[{"name": f"tapered-npt-{i+1}", "durationPs": 100., "restraintK": k, "barostatInterval": 25}
          for i, k in enumerate([1000., 750., 500., 250., 0.])],
        {"name": "unrestrained-npt", "durationPs": 1000., "restraintK": 0., "barostatInterval": 25},
    ], "frameIntervalPs": .5, "analysisIntervalPs": 10., "chunkWallSeconds": 5., "checkpointWallSeconds": 60.,
}

def json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()

def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".partial")
    temporary.write_bytes(json_bytes(value)); os.replace(temporary, path)

def immutable_bytes(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = sha256(data)
    if path.exists():
        if sha256(path.read_bytes()) != digest:
            raise ValueError(f"Immutable artifact conflict: {path.name}")
    else:
        with path.open("xb") as handle: handle.write(data)
    return digest

class BondedUnwrapper:
    """Precompute an Euler walk so making molecules whole uses vector operations."""
    def __init__(self, atom_count: int, bonds: list[list[int]]):
        self.atom_count = atom_count
        graph = [[] for _ in range(atom_count)]
        for a, b in bonds:
            if not 0 <= a < atom_count or not 0 <= b < atom_count:
                raise ValueError('Bond index outside coordinate array')
            graph[a].append(b); graph[b].append(a)
        parents, children, visited, self.components = [], [], set(), []
        for root in range(atom_count):
            if root in visited: continue
            visited.add(root)
            atoms, first_visits, walk_edges, signs = [root], [0], [], []
            stack = [(root, iter(graph[root]), None)]
            while stack:
                node, neighbors, incoming = stack[-1]
                child = next(neighbors, None)
                if child is None:
                    stack.pop()
                    if incoming is not None: walk_edges.append(incoming); signs.append(-1.)
                elif child not in visited:
                    visited.add(child)
                    edge = len(parents); parents.append(node); children.append(child)
                    walk_edges.append(edge); signs.append(1.)
                    atoms.append(child); first_visits.append(len(walk_edges))
                    stack.append((child, iter(graph[child]), edge))
            self.components.append((root, np.asarray(atoms, dtype=int), np.asarray(first_visits, dtype=int),
                                    np.asarray(walk_edges, dtype=int), np.asarray(signs)[:, None]))
        self.parents, self.children = np.asarray(parents, dtype=int), np.asarray(children, dtype=int)

    def unwrap(self, xyz: np.ndarray, box: np.ndarray) -> np.ndarray:
        points, box = np.asarray(xyz, dtype=float), np.asarray(box, dtype=float)
        if points.shape != (self.atom_count, 3) or box.shape != (3, 3) or not np.isfinite(points).all() or not np.isfinite(box).all() or abs(np.linalg.det(box)) < 1e-8:
            raise ValueError('Invalid periodic geometry')
        inverse = np.linalg.inv(box)
        fractional = (points[self.children] - points[self.parents]) @ inverse
        edges = (fractional - np.rint(fractional)) @ box
        result, first_center = points.copy(), None
        for root, atoms, visits, walk, signs in self.components:
            contour = np.vstack((np.zeros((1, 3)), np.cumsum(edges[walk] * signs, axis=0)))
            result[atoms] = points[root] + contour[visits]
            center = result[atoms].mean(axis=0)
            if first_center is None: first_center = center
            else: result[atoms] -= np.rint((center - first_center) @ inverse) @ box
        return result

def unwrap_bonded(xyz: np.ndarray, bonds: list[list[int]], box: np.ndarray) -> np.ndarray:
    """One-off convenience API; trajectory loops reuse a BondedUnwrapper."""
    return BondedUnwrapper(len(xyz), bonds).unwrap(xyz, box)

def align_coordinates(xyz: np.ndarray, reference: np.ndarray, ca_indices: list[int]) -> tuple[np.ndarray, float, dict]:
    points, reference = np.asarray(xyz, dtype=float), np.asarray(reference, dtype=float)
    ca = np.asarray(ca_indices, dtype=int)
    if points.shape != reference.shape or len(ca) < 3 or not np.isfinite(points).all() or not np.isfinite(reference).all():
        raise ValueError("Invalid alignment coordinates")
    moving_center, reference_center = points[ca].mean(axis=0), reference[ca].mean(axis=0)
    u, _, vt = np.linalg.svd((points[ca] - moving_center).T @ (reference[ca] - reference_center))
    correction = np.eye(3); correction[2, 2] = np.linalg.det(u @ vt)
    rotation = u @ correction @ vt
    translation = reference_center - moving_center @ rotation
    aligned = points @ rotation + translation
    rmsd = float(np.sqrt(np.mean(np.sum((aligned[ca] - reference[ca]) ** 2, axis=1))))
    return aligned, rmsd, {"rotation": rotation.tolist(), "translationAngstrom": translation.tolist(), "convention": "row_xyz @ rotation + translation"}

def checked_coordinates(data: bytes, atom_count: int, frame_count: int) -> np.ndarray:
    if atom_count <= 0 or frame_count <= 0 or len(data) != atom_count * frame_count * 3 * 4:
        raise ValueError("Binary frame byte count does not match topology")
    result = np.frombuffer(data, dtype='<f4').reshape(frame_count, atom_count, 3)
    if not np.isfinite(result).all(): raise ValueError("Non-finite streamed coordinates")
    return result

def _imports():
    from openmm import app, unit, Platform, LangevinMiddleIntegrator, MonteCarloBarostat, CustomExternalForce, XmlSerializer, version
    from pdbfixer import PDBFixer
    return app, unit, Platform, LangevinMiddleIntegrator, MonteCarloBarostat, CustomExternalForce, XmlSerializer, version, PDBFixer

def _properties(platform_name: str) -> dict:
    return {"Precision": "mixed", "DeterministicForces": "true"} if platform_name == "CUDA" else ({"Threads": "2"} if platform_name == "CPU" else {})

def _versions() -> dict:
    from importlib.metadata import version, distributions, PackageNotFoundError
    result = {"python": hardware_platform.python_version(), "machine": hardware_platform.machine()}
    for name in ["OpenMM", "pdbfixer", "numpy", "scipy", "modal"]:
        try: result[name] = version(name)
        except PackageNotFoundError: result[name] = "unavailable"
    # Capture resolved CUDA wheel versions, including transitive dependencies.
    result["cudaPackages"] = dict(sorted((distribution.metadata["Name"], distribution.version)
        for distribution in distributions()
        if distribution.metadata.get("Name", "").lower().startswith(("nvidia-", "openmm-cuda"))))
    return result

def source_provenance(source_directory: Path | None = None) -> dict:
    """Hash packaged source bytes on this worker, separately from preparation identity.

    This is evaluated per production segment so deployments changing between
    preparation and production or continuation remain distinguishable. Missing
    files are explicit; a dependency version is never substituted for source.
    """
    directory = Path(source_directory) if source_directory is not None else Path(__file__).resolve().parent
    sources, unavailable = {}, []
    for filename in ('simulation.py', 'targets.py', 'pockets.py', 'reference_sites.py', 'modal_app.py'):
        key = 'backend/' + filename
        try:
            sources[key] = sha256((directory / filename).read_bytes())
        except OSError as error:
            sources[key] = None
            unavailable.append({'path': key, 'errorType': type(error).__name__})
    return {'algorithm': 'sha256', 'files': sources, 'complete': not unavailable,
            'unavailable': unavailable, 'basis': 'Exact source bytes packaged in this worker invocation'}

def runtime_provenance(platform_name: str, simulation=None) -> dict:
    """Record observed hardware per segment, without changing immutable run topology."""
    hardware = {"openmmPlatform": platform_name, "machine": hardware_platform.machine(),
                "operatingSystem": hardware_platform.system(), "processor": hardware_platform.processor() or None}
    if simulation is not None:
        platform = simulation.context.getPlatform()
        hardware['openmmPlatform'] = platform.getName()
        hardware['platformProperties'] = {}
        for name in platform.getPropertyNames():
            hardware['platformProperties'][name] = platform.getPropertyValue(simulation.context, name)
    if hardware['openmmPlatform'] == 'CUDA':
        try:
            query = subprocess.run(['nvidia-smi', '--query-gpu=index,name,driver_version,uuid',
                                    '--format=csv,noheader,nounits'], capture_output=True, text=True,
                                   check=True, timeout=5)
            rows = list(csv.reader(query.stdout.splitlines()))
            if not rows or any(len(row) != 4 for row in rows):
                raise ValueError('Unexpected NVIDIA hardware query format')
            hardware['gpus'] = [{'index': row[0].strip(), 'model': row[1].strip(),
                                 'driverVersion': row[2].strip(), 'uuid': row[3].strip()} for row in rows]
            hardware['gpuQueryStatus'] = 'observed'
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            hardware['gpus'] = []
            hardware['gpuQueryStatus'] = 'unavailable'
            hardware['gpuQueryErrorType'] = type(error).__name__
    return {'software': _versions(), 'hardware': hardware, 'source': source_provenance()}

def analysis_status_for_time(time_ps: float) -> str:
    sample = time_ps / PROTOCOL['analysisIntervalPs']
    return 'pending' if math.isfinite(sample) and time_ps >= 0 and abs(sample-round(sample)) <= 1e-6 else 'not_sampled'

def throughput_metrics(duration_ps: float, wall_seconds: float, integration_seconds: float) -> dict:
    if not all(math.isfinite(x) and x >= 0 for x in [duration_ps, wall_seconds, integration_seconds]):
        raise ValueError('Invalid throughput timing measurement')
    ns = duration_ps / 1000.
    return {'productionWallSeconds': wall_seconds,
            'nsPerDay': ns / wall_seconds * 86400 if wall_seconds > 0 else None,
            'integrationNsPerDay': ns / integration_seconds * 86400 if integration_seconds > 0 else None,
            'throughputWindow': 'Production frames through final coordinate/checkpoint commit and diagnostics; excludes system setup and final status write'}

def reuse_run_topology(current: dict, existing_path: Path) -> dict:
    """A restart may change hardware/software; its atom identity and protocol may not."""
    if not existing_path.exists(): return current
    previous = json.loads(existing_path.read_text())
    for key in ['runId', 'atoms', 'bonds', 'caIndices', 'secondary']:
        if previous.get(key) != current.get(key):
            raise ValueError(f'Continuation topology mismatch: {key}')
    for key in ['seed', 'preparationHash', 'topologyHash', 'protocol']:
        if previous.get('metadata', {}).get(key) != current.get('metadata', {}).get(key):
            raise ValueError(f'Continuation identity mismatch: {key}')
    # Preserve byte-equivalent content including any legacy first-segment metadata.
    return previous

def preparation_identity(manifest: dict) -> str:
    """Keep existing built-in identities valid and bind custom definitions to new preparations."""
    keys = ["targetId", "protocol", "seed", "sourceSha256", "software", "proteinSystemIndices", "initialPositionsSha256"]
    if "targetDefinitionHash" in manifest:
        keys.append("targetDefinitionHash")
    return sha256(json_bytes({key: manifest[key] for key in keys}))

def verify_preparation_target(manifest: dict, target: dict) -> None:
    if manifest.get("targetId") != target["id"] or manifest.get("sourceSha256") != target["sourceSha256"]:
        raise ValueError("Preparation target/source identity mismatch")
    if target.get("builtin") is False:
        definition = manifest.get("targetDefinition")
        digest = target_definition_hash(target)
        if definition != target or manifest.get("targetDefinitionHash") != digest:
            raise ValueError("Preparation target definition identity mismatch")
    if preparation_identity(manifest) != manifest.get("preparationHash"):
        raise ValueError("Preparation identity hash mismatch")

def prepare_structure(target_id: str, destination: Path, seed: int = 42, platform_name: str = "CUDA",
                      target_definition: dict | None = None, source_pdb: str | None = None) -> dict:
    """Model all SEQRES gaps, verify the deposited construct, and solvate; does not equilibrate."""
    app, unit, Platform, Integrator, Barostat, Restraint, Serializer, version, PDBFixer = _imports()
    target = resolve_target(target_id, target_definition, source_pdb, require_source=True)
    imported = target.get("builtin") is False
    random.seed(seed)  # PDBFixer/Modeller hydrogen placement and ion placement use Python random.
    raw = source_pdb.encode() if imported else source_bytes(target, destination / "sources")
    source = source_record(raw.decode(), target)
    fixer = PDBFixer(pdbfile=io.StringIO(raw.decode()))
    fixer.removeChains([c.index for c in fixer.topology.chains() if c.id != target["chain"]])
    fixer.findMissingResidues()  # Includes terminal residues; do not discard the 1M47 N terminus.
    missing_residues = [{"chainIndex": k[0], "insertionIndex": k[1], "residues": list(v)} for k, v in fixer.missingResidues.items()]
    if imported and missing_residues:
        raise ValueError("Imported targets with missing sequence residues require a reviewed model before simulation")
    fixer.findNonstandardResidues()
    nonstandard = [{"residue": residue_key(r.chain.id, r.id, r.insertionCode), "from": r.name, "to": name} for r, name in fixer.nonstandardResidues]
    if nonstandard:
        raise ValueError(f"Unexpected nonstandard residues require protocol review: {nonstandard}")
    fixer.removeHeterogens(False)
    fixer.findMissingAtoms()
    repaired = [{"residue": residue_key(r.chain.id, r.id, r.insertionCode), "atoms": [a.name for a in atoms]} for r, atoms in fixer.missingAtoms.items()]
    repaired += [{"residue": residue_key(r.chain.id, r.id, r.insertionCode), "atoms": list(names)} for r, names in fixer.missingTerminals.items()]
    fixer.addMissingAtoms(seed=seed)
    residues = list(fixer.topology.residues())
    if len(residues) != target["residueCount"] or [r.name for r in residues] != source["sequence"]:
        raise ValueError("Repair failed to reconstruct the complete deposited sequence")
    if imported:
        if [residue_key(r.chain.id, r.id, r.insertionCode) for r in residues] != source["residueOrder"]:
            raise ValueError("Repair changed imported chain/residue/insertion-code identity")
    else:
        # Vetted chains are numbered 1..N without insertions. Never silently renumber.
        if [(int(r.id), r.insertionCode.strip()) for r in residues] != [(i, "") for i in range(1, target["residueCount"] + 1)]:
            raise ValueError("Unexpected repaired residue numbering")
    fixer.topology.createDisulfideBonds(fixer.positions)
    ss = ({tuple(sorted([int(a.residue.id), int(b.residue.id)])) for a, b in fixer.topology.bonds() if a.name == b.name == "SG"}
          if not imported else set())
    ss_keys = sorted({tuple(sorted([residue_key(a.residue.chain.id, a.residue.id, a.residue.insertionCode),
                                   residue_key(b.residue.chain.id, b.residue.id, b.residue.insertionCode)]))
                      for a, b in fixer.topology.bonds() if a.name == b.name == "SG"})
    if not imported and ss != {tuple(pair) for pair in target["disulfides"]}:
        raise ValueError(f"Disulfide topology differs from vetted source: {ss}")
    if imported and target.get("disulfideResidueKeys") is not None and {tuple(sorted(pair)) for pair in target["disulfideResidueKeys"]} != set(ss_keys):
        raise ValueError("Disulfide topology differs from the imported source annotations")
    ff = app.ForceField(*PROTOCOL["forcefields"])
    modeller = app.Modeller(fixer.topology, fixer.positions)
    variants = modeller.addHydrogens(ff, pH=PROTOCOL["pH"], platform=Platform.getPlatformByName(platform_name))
    protonation = [{"residue": residue_key(r.chain.id, r.id, r.insertionCode), "variant": variants[i]} for i, r in enumerate(modeller.topology.residues())]
    # Solvation may reuse residue numbers for waters/ions. Atom indices before
    # solvation identify the protein exactly, regardless of author numbering.
    protein_indices = {a.index for a in modeller.topology.atoms() if a.element is not None and a.element.symbol != "H"}
    modeller.addSolvent(ff, model="tip3p", padding=1 * unit.nanometer, ionicStrength=.15 * unit.molar, positiveIon="Na+", negativeIon="Cl-", neutralize=True)
    system = ff.createSystem(modeller.topology, nonbondedMethod=app.PME, nonbondedCutoff=1 * unit.nanometer,
                             constraints=app.HBonds, rigidWater=True, removeCMMotion=True)
    barostat = Barostat(1 * unit.bar, 300 * unit.kelvin, 0); barostat.setRandomNumberSeed(seed + 1); system.addForce(barostat)
    restraint = Restraint("0.5*restraint_k*periodicdistance(x,y,z,x0,y0,z0)^2")
    restraint.addGlobalParameter("restraint_k", 1000.)
    for coordinate in ["x0", "y0", "z0"]: restraint.addPerParticleParameter(coordinate)
    protein = [a for a in modeller.topology.atoms() if a.index in protein_indices]
    if not protein: raise ValueError("No protein heavy atoms after solvation")
    source_keys = set(source["atomKeys"])
    atoms = []
    for atom in protein:
        residue = atom.residue; key = residue_key(residue.chain.id, residue.id, residue.insertionCode)
        modeled = f"{key}/{atom.name}" not in source_keys
        atoms.append({"name": atom.name, "element": atom.element.symbol, "residue": key, "resName": residue.name,
                      "resId": residue.id, "chain": residue.chain.id, "insertionCode": residue.insertionCode.strip(), "modeled": modeled,
                      "systemIndex": atom.index})
        restraint.addParticle(atom.index, modeller.positions[atom.index].value_in_unit(unit.nanometer))
    system.addForce(restraint)
    lookup = {atom.index: i for i, atom in enumerate(protein)}
    bonds = [[lookup[a.index], lookup[b.index]] for a, b in modeller.topology.bonds() if a.index in lookup and b.index in lookup]
    ca = [i for i, atom in enumerate(protein) if atom.name == "CA"]
    secondary = ["loop"] * len(ca)
    for index, atom_index in enumerate(ca):
        residue = protein[atom_index].residue
        for line in raw.decode().splitlines():
            if line.startswith("HELIX ") and line[19] == residue.chain.id and int(line[21:25]) <= int(residue.id) <= int(line[33:37]): secondary[index] = "helix"
            if line.startswith("SHEET ") and line[21] == residue.chain.id and int(line[22:26]) <= int(residue.id) <= int(line[33:37]): secondary[index] = "sheet"
    keys = [f"{a['residue']}/{a['name']}" for a in atoms]
    if len(set(keys)) != len(keys): raise ValueError("Duplicate prepared atom identity")
    modeled_keys = sorted({a["residue"] for a in atoms if a["modeled"]})
    # Flag the whole residue when any sidechain/terminal atom was modeled.
    for atom in atoms: atom["modeled"] = atom["residue"] in modeled_keys
    manifest = {"schemaVersion": 2, "targetId": target["id"], "pdbId": target["pdbId"], "title": target["title"],
                "protocol": copy.deepcopy(PROTOCOL), "seed": seed, "software": _versions(),
                "sourceSha256": sha256(raw), "sourceUrl": target.get("sourceUrl") if imported else f"https://files.rcsb.org/download/{target['pdbId']}.pdb",
                "mutations": target["mutations"], "disulfides": target["disulfides"], "sourceRecord": source,
                "disulfideResidueKeys": [list(pair) for pair in ss_keys],
                "missingResidues": missing_residues, "repairedAtoms": repaired, "modeledResidues": modeled_keys,
                "protonation": protonation, "proteinSystemIndices": [a.index for a in protein], "totalAtoms": system.getNumParticles(),
                "reviewStatus": "pending", "complete": False, "diagnostics": []}
    manifest["initialPositionsSha256"] = sha256(_npy_bytes(modeller.positions.value_in_unit(unit.nanometer)))
    if imported:
        manifest.update(targetDefinition=target, targetDefinitionHash=target_definition_hash(target))
    prep_hash = preparation_identity(manifest)
    manifest["preparationHash"] = prep_hash
    path = destination / "preparations" / target["id"] / prep_hash
    path.mkdir(parents=True, exist_ok=True)
    topology = {"schemaVersion": 2, "pdbId": target["pdbId"], "title": target["title"], "atoms": atoms, "bonds": bonds,
                "caIndices": ca, "secondary": secondary,
                "metadata": {"coordinateUnit": "angstrom", "source": "OpenMM", "solvent": "explicit", "forcefield": "ff14SB / TIP3P",
                             "preparationHash": prep_hash, "sourceSha256": sha256(raw), "modeledResidues": modeled_keys,
                             "atomSelection": "protein heavy atoms", "secondarySource": "deposited HELIX/SHEET annotations"}}
    topology["metadata"]["topologyHash"] = sha256(json_bytes({k: topology[k] for k in ["atoms", "bonds", "caIndices"]}))
    if imported:
        topology["targetId"] = target["id"]
        topology["metadata"].update(targetDefinitionHash=manifest["targetDefinitionHash"], targetDefinition=target)
    pdb = io.StringIO(); app.PDBFile.writeFile(modeller.topology, modeller.positions, pdb, keepIds=True)
    immutable_bytes(path / "system.xml", Serializer.serialize(system).encode())
    immutable_bytes(path / "source.pdb", raw)
    immutable_bytes(path / "solvated.pdb", pdb.getvalue().encode())
    immutable_bytes(path / "topology.json", json_bytes(topology))
    immutable_bytes(path / "initial-positions.npy", _npy_bytes(modeller.positions.value_in_unit(unit.nanometer)))
    atomic_json(path / "preparation.json", manifest)
    return {"path": path, "manifest": manifest, "modeller": modeller, "system": system}

def _npy_bytes(value: np.ndarray) -> bytes:
    buffer = io.BytesIO(); np.save(buffer, np.asarray(value), allow_pickle=False); return buffer.getvalue()

def diagnostics(simulation, heavy_indices: list[int], bonds: list[list[int]]) -> dict:
    _, unit, *_ = _imports()
    state = simulation.context.getState(getPositions=True, getEnergy=True)
    xyz = state.getPositions(asNumpy=True).value_in_unit(unit.angstrom)[heavy_indices]
    box = np.asarray(state.getPeriodicBoxVectors(asNumpy=True).value_in_unit(unit.angstrom))
    whole = unwrap_bonded(xyz, bonds, box)
    distances = [float(np.linalg.norm(whole[a] - whole[b])) for a, b in bonds]
    system = simulation.system
    mobile = sum(system.getParticleMass(i).value_in_unit(unit.dalton) > 0 for i in range(system.getNumParticles()))
    dof = 3 * mobile - system.getNumConstraints() - 3
    kinetic = state.getKineticEnergy().value_in_unit(unit.kilojoules_per_mole)
    temperature = 2 * kinetic / (dof * unit.MOLAR_GAS_CONSTANT_R.value_in_unit(unit.kilojoules_per_mole / unit.kelvin))
    value = {"timePs": state.getTime().value_in_unit(unit.picosecond), "potentialEnergyKjMol": state.getPotentialEnergy().value_in_unit(unit.kilojoules_per_mole),
             "temperatureK": temperature, "volumeNm3": float(abs(np.linalg.det(box))) / 1000.,
             "maxProteinBondAngstrom": max(distances), "minProteinBondAngstrom": min(distances)}
    if not all(math.isfinite(v) for v in value.values()): raise RuntimeError("Non-finite simulation diagnostics")
    if value['maxProteinBondAngstrom'] > 3.0: raise RuntimeError("Protein covalent geometry failed: bond longer than 3 angstrom")
    return value

def new_simulation(preparation_path: Path, platform_name: str, seed: int):
    app, unit, Platform, Integrator, Barostat, Restraint, Serializer, *_ = _imports()
    pdb = app.PDBFile(str(preparation_path / "solvated.pdb"))
    system = Serializer.deserialize((preparation_path / "system.xml").read_text())
    for force in system.getForces():
        if isinstance(force, Barostat): force.setRandomNumberSeed(seed + 1)
    integrator = Integrator(300 * unit.kelvin, 1 / unit.picosecond, .002 * unit.picosecond); integrator.setRandomNumberSeed(seed)
    simulation = app.Simulation(pdb.topology, system, integrator, Platform.getPlatformByName(platform_name), _properties(platform_name))
    simulation.context.setPositions(np.load(preparation_path / "initial-positions.npy", allow_pickle=False) * unit.nanometer)
    return simulation

def checkpoint(simulation, directory: Path, identifier: str) -> dict:
    *_, Serializer, version, PDBFixer = _imports()
    cp = simulation.context.createCheckpoint()
    state = simulation.context.getState(getPositions=True, getVelocities=True, getParameters=True, getIntegratorParameters=True)
    xml = Serializer.serialize(state).encode()
    checkpoint_name, state_name = f"checkpoint-{identifier}-{sha256(cp)[:16]}.chk", f"state-{identifier}-{sha256(xml)[:16]}.xml"
    return {"checkpointPath": str(directory / checkpoint_name), "checkpointSha256": immutable_bytes(directory / checkpoint_name, cp),
            "portableStatePath": str(directory / state_name), "portableStateSha256": immutable_bytes(directory / state_name, xml)}

def equilibrate(preparation_path: Path, deadline: float, stopped: Callable[[], bool] = lambda: False,
                commit: Callable[[], None] = lambda: None, platform_name: str = "CUDA") -> dict:
    """Run bounded preparation; save progress and permit continuation without dropping stages."""
    app, unit, Platform, Integrator, Barostat, Restraint, Serializer, *_ = _imports()
    manifest = json.loads((preparation_path / "preparation.json").read_text())
    if manifest["complete"]: return manifest
    topology = json.loads((preparation_path / "topology.json").read_text())
    simulation = new_simulation(preparation_path, platform_name, manifest["seed"])
    barostat = next(force for force in simulation.system.getForces() if isinstance(force, Barostat))
    stage_index, done = manifest.get("stageIndex", 0), manifest.get("stageSteps", 0)
    if manifest.get("checkpointPath"):
        barostat.setFrequency(PROTOCOL['stages'][min(stage_index, len(PROTOCOL['stages'])-1)]['barostatInterval'])
        simulation.context.reinitialize(preserveState=True)
        try: simulation.loadCheckpoint(manifest["checkpointPath"])
        except Exception: simulation.context.setState(Serializer.deserialize(Path(manifest['portableStatePath']).read_text()))
    if not manifest.get("minimizationComplete"):
        if time.time() >= deadline: return manifest
        from openmm import MinimizationReporter
        class BoundedMinimization(MinimizationReporter):
            def report(self, iteration, x, grad, args):
                return bool(stopped() or time.time() >= deadline)
        simulation.minimizeEnergy(maxIterations=2000, reporter=BoundedMinimization())
        manifest["minimizationComplete"] = not stopped() and time.time() < deadline
        simulation.context.setVelocitiesToTemperature(300 * unit.kelvin, manifest["seed"])
    last_checkpoint = time.monotonic()
    try:
        while stage_index < len(PROTOCOL["stages"]):
            stage = PROTOCOL["stages"][stage_index]
            if barostat.getFrequency() != stage["barostatInterval"]:
                barostat.setFrequency(stage["barostatInterval"]); simulation.context.reinitialize(preserveState=True)
            simulation.context.setParameter("restraint_k", stage["restraintK"])
            total_steps = round(stage["durationPs"] / .002)
            while done < total_steps:
                if stopped() or time.time() >= deadline: return manifest
                count = min(500, total_steps - done)  # Poll control at most every 1 ps.
                simulation.step(count); done += count
                if done % 5000 == 0 or done == total_steps:
                    manifest["diagnostics"].append({"stage": stage["name"], **diagnostics(simulation, manifest["proteinSystemIndices"], topology["bonds"])})
                if time.monotonic() - last_checkpoint >= 60:
                    manifest.update(checkpoint(simulation, preparation_path, f"eq-{simulation.currentStep:012d}"))
                    manifest.update({"stageIndex": stage_index, "stageSteps": done})
                    atomic_json(preparation_path / "preparation.json", manifest); commit(); last_checkpoint = time.monotonic()
            stage_index += 1; done = 0
        manifest['complete'] = True
        manifest['reviewStatus'] = 'pending'
        manifest['reviewInstruction'] = 'Inspect energy, temperature, volume, repaired regions and covalent geometry; completion of the schedule is not proof of equilibration.'
        state = simulation.context.getState(getPositions=True)
        raw = state.getPositions(asNumpy=True).value_in_unit(unit.angstrom)[manifest['proteinSystemIndices']]
        box = state.getPeriodicBoxVectors(asNumpy=True).value_in_unit(unit.angstrom)
        reference = unwrap_bonded(raw, topology['bonds'], box)
        reference -= reference[topology['caIndices']].mean(axis=0)
        immutable_bytes(preparation_path / 'reference.npy', _npy_bytes(reference))
        return manifest
    finally:
        manifest.update(checkpoint(simulation, preparation_path, f"eq-{simulation.currentStep:012d}"))
        manifest.update({"stageIndex": stage_index, "stageSteps": done})
        atomic_json(preparation_path / 'preparation.json', manifest); commit()

class ChunkWriter:
    """One in-flight commit, no queued payloads and no Volume writes during commit.

    The simulation may advance while the previous closed-file batch is committed.
    Every subsequent artifact write must first wait for the commit to finish.
    """
    def __init__(self, root: Path, run_id: str, segment_id: str, topology: dict, commit: Callable[[], None],
                 notify: Callable[[dict], None], asynchronous: bool = False):
        self.root, self.run_id, self.segment_id = root, run_id, segment_id
        self.topology, self.commit, self.notify = topology, commit, notify
        self.frames, self.xyz = [], []
        self.index = len(list((root / 'runs' / run_id / 'chunks').glob('*.json')))
        self.topology_path = f'runs/{run_id}/topology.json'
        immutable_bytes(root / self.topology_path, json_bytes(topology))
        self.last_flush = time.monotonic()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='angstrom-volume') if asynchronous else None
        self.pending = None
        self.failure = None
        self.commit_seconds = self.commit_wait_seconds = self.write_seconds = self.notification_seconds = 0.
        self.commit_count = 0

    def _commit_and_notify(self, event: dict | None = None):
        started = time.monotonic()
        try:
            self.commit()
        finally:
            self.commit_seconds += time.monotonic() - started
            self.commit_count += 1
        if event:
            started = time.monotonic()
            try: self.notify({**event, 'committedAt': datetime.now(timezone.utc).isoformat()})
            finally: self.notification_seconds += time.monotonic() - started

    def check(self):
        if self.failure is not None: raise self.failure
        if self.pending is not None and self.pending.done(): self.wait()

    def wait(self):
        if self.failure is not None: raise self.failure
        if self.pending is None: return
        started = time.monotonic()
        try:
            self.pending.result()
        except BaseException as error:
            self.failure = error
            raise
        finally:
            self.commit_wait_seconds += time.monotonic() - started
            self.pending = None

    def commit_now(self):
        self.wait()
        self._commit_and_notify()

    def commit_later(self, event: dict | None = None):
        self.wait()
        if self.executor is None: self._commit_and_notify(event)
        else: self.pending = self.executor.submit(self._commit_and_notify, event)

    def close(self):
        try: self.wait()
        finally:
            if self.executor is not None: self.executor.shutdown(wait=True)

    def add(self, frame: dict, xyz: np.ndarray):
        self.check()
        self.frames.append(frame); self.xyz.append(np.asarray(xyz, dtype='<f4'))
        if time.monotonic() - self.last_flush >= 5 or len(self.frames) >= 1000: self.flush()

    def flush(self):
        # Even an empty flush is a barrier for a caller about to write checkpoints.
        self.wait()
        if not self.frames: return
        started = time.monotonic()
        relative = f'runs/{self.run_id}/chunks/{self.index:06d}'
        data = np.stack(self.xyz).astype('<f4', copy=False).tobytes()
        manifest = {'schemaVersion': 2, 'runId': self.run_id, 'segmentId': self.segment_id,
                    'topologyPath': self.topology_path, 'topologyHash': self.topology['metadata']['topologyHash'],
                    'coordinatesPath': relative + '.bin', 'sha256': sha256(data), 'atomCount': len(self.topology['atoms']),
                    'coordinateUnit': 'angstrom', 'dtype': 'float32-le', 'frames': self.frames,
                    'committedAt': datetime.now(timezone.utc).isoformat(), 'commitTimestampBasis': 'commit scheduled; acknowledgment timestamp is sent in the notification'}
        checked_coordinates(data, manifest['atomCount'], len(self.frames))
        immutable_bytes(self.root / manifest['coordinatesPath'], data)
        immutable_bytes(self.root / (relative + '.json'), json_bytes(manifest))
        self.write_seconds += time.monotonic() - started
        self.frames, self.xyz = [], []; self.index += 1; self.last_flush = time.monotonic()
        self.commit_later({'kind': 'chunk_committed', 'path': relative + '.json', 'runId': self.run_id})

    def timings(self) -> dict:
        self.wait()
        return {'volumeCommitSeconds': self.commit_seconds, 'volumeCommitWaitSeconds': self.commit_wait_seconds,
                'volumeCommitCount': self.commit_count, 'chunkWriteSeconds': self.write_seconds,
                'notificationSeconds': self.notification_seconds,
                'commitTimingNote': 'Commit wall time can overlap MD; do not add it to integration or production wall time.'}

def produce(preparation_path: Path, root: Path, job: dict, deadline: float, stopped: Callable[[], bool],
            commit: Callable[[], None], notify: Callable[[dict], None], platform_name: str = 'CUDA') -> dict:
    app, unit, Platform, Integrator, Barostat, Restraint, Serializer, *_ = _imports()
    preparation = json.loads((preparation_path / 'preparation.json').read_text())
    target = resolve_target(job["targetId"], job.get("targetDefinition"))
    verify_preparation_target(preparation, target)
    approval = job.get('approvedPreparation', {})
    if not preparation.get('complete') or approval.get('hash') != preparation['preparationHash'] or approval.get('decision') != 'approved' or not approval.get('reviewedAt') or not approval.get('reviewer'):
        raise ValueError('Production requires completed preparation and a recorded diagnostic review for its exact hash')
    topology = json.loads((preparation_path / 'topology.json').read_text())
    topology.update({'runId': job['runId'], 'frames': []})
    topology['metadata'].update({'preparationReview': approval, 'protocol': PROTOCOL,
                                 'seed': job['seed'], 'seeds': {'integrator': job['seed'], 'initialVelocities': job['seed'], 'barostat': job['seed'] + 1},
                                 'preparedSource': preparation['sourceUrl'],
                                 'source': 'OpenMM fresh MD'})
    existing_topology = root / 'runs' / job['runId'] / 'topology.json'
    topology = reuse_run_topology(topology, existing_topology)
    simulation = new_simulation(preparation_path, platform_name, job['seed'])
    barostat = next(force for force in simulation.system.getForces() if isinstance(force, Barostat))
    barostat.setFrequency(25); simulation.context.reinitialize(preserveState=True)
    state_path = job.get('portableStatePath') or preparation['portableStatePath']
    checkpoint_path = job.get('checkpointPath')
    continuation = bool(checkpoint_path or job.get('portableStatePath'))
    restart_kind = 'portable-state'
    if checkpoint_path:
        try: simulation.loadCheckpoint(str(root / checkpoint_path)); restart_kind = 'binary-checkpoint'
        except Exception:
            simulation.context.setState(Serializer.deserialize((root / state_path).read_text()))
    else:
        path = Path(state_path) if Path(state_path).is_absolute() else root / state_path
        simulation.context.setState(Serializer.deserialize(path.read_text()))
    simulation.context.setParameter('restraint_k', 0)
    if not continuation:
        simulation.context.setTime(0 * unit.picosecond); simulation.currentStep = 0
        simulation.context.setVelocitiesToTemperature(300 * unit.kelvin, job['seed'])
    reference = np.load(preparation_path / 'reference.npy', allow_pickle=False)
    prior_chunks = sorted((root / 'runs' / job['runId'] / 'chunks').glob('*.json'))
    if prior_chunks:
        latest = json.loads(prior_chunks[-1].read_text())['frames'][-1]
        checkpoint_time_ps = simulation.context.getState().getTime().value_in_unit(unit.picosecond)
        if not continuation:
            raise ValueError('Existing trajectory data require an explicit checkpoint continuation or a new run ID')
        if checkpoint_time_ps < latest['timePs'] - 1e-5:
            raise ValueError('Checkpoint predates committed frames. Preserve this trajectory and start an explicit new run from that checkpoint.')
        if int(job.get('nextSeq', 0)) != latest['seq'] + 1:
            raise ValueError('Continuation nextSeq must follow the last committed frame')
    runtime = runtime_provenance(platform_name, simulation)
    provenance_path = f"runs/{job['runId']}/segments/{job['segmentId']}.json"
    segment_provenance = {'schemaVersion': 2, 'runId': job['runId'], 'segmentId': job['segmentId'],
                          'preparationHash': preparation['preparationHash'], 'seed': job['seed'],
                          'restartKind': restart_kind, 'profile': job.get('profile', 'streaming'),
                          'createdAt': datetime.now(timezone.utc).isoformat(), **runtime}
    provenance_id = immutable_bytes(root / provenance_path, json_bytes(segment_provenance)); commit()
    start = time.monotonic(); last_checkpoint = start
    writer = ChunkWriter(root, job['runId'], job['segmentId'], topology, commit, notify, asynchronous=True)
    unwrapper = BondedUnwrapper(len(topology['atoms']), topology['bonds'])
    next_seq = int(job.get('nextSeq', 0))
    initial_ps = simulation.context.getState().getTime().value_in_unit(unit.picosecond)
    end_ps = initial_ps + float(job['durationNs']) * 1000
    metadata = {'runId': job['runId'], 'segmentId': job['segmentId'], 'status': 'running', 'restartKind': restart_kind,
                'preparationHash': preparation['preparationHash'], 'startedTimePs': initial_ps,
                'segments': [job['segmentId']], 'simulationSeconds': 0., 'streamingSeconds': 0., 'frames': 0,
                'runtime': runtime, 'segmentProvenancePath': provenance_path, 'provenanceId': provenance_id,
                'coordinateCaptureSeconds': 0., 'coordinateProcessingSeconds': 0., 'checkpointSeconds': 0.}
    def capture():
        nonlocal next_seq
        stamp = time.monotonic()
        state = simulation.context.getState(getPositions=True)
        raw = state.getPositions(asNumpy=True).value_in_unit(unit.angstrom)[preparation['proteinSystemIndices']]
        box = state.getPeriodicBoxVectors(asNumpy=True).value_in_unit(unit.angstrom)
        captured = time.monotonic()
        metadata['coordinateCaptureSeconds'] += captured - stamp
        aligned, rmsd, transform = align_coordinates(unwrapper.unwrap(raw, box), reference, topology['caIndices'])
        metadata['coordinateProcessingSeconds'] += time.monotonic() - captured
        time_ps = round(state.getTime().value_in_unit(unit.picosecond), 6)
        frame = {'seq': next_seq, 'frameId': f"{job['runId']}:{job['segmentId']}:{next_seq}", 'runId': job['runId'],
                 'segmentId': job['segmentId'], 'timePs': time_ps,
                 'rmsd': rmsd, 'alignment': transform, 'analysisStatus': analysis_status_for_time(time_ps),
                 'segmentProvenancePath': provenance_path, 'provenanceId': provenance_id,
                 'topologyHash': topology['metadata']['topologyHash'], 'coordinateUnit': 'angstrom', 'preparationHash': preparation['preparationHash']}
        writer.add(frame, aligned); next_seq += 1; metadata['frames'] += 1
        metadata['streamingSeconds'] += time.monotonic() - stamp
    try:
        if not continuation: capture()
        while simulation.context.getState().getTime().value_in_unit(unit.picosecond) < end_ps - 1e-6:
            writer.check()
            if stopped(): metadata['status'] = 'cancelled'; break
            if time.time() >= deadline: metadata['status'] = 'paused_deadline'; break
            stamp = time.monotonic()
            simulation.step(250)
            metadata['simulationSeconds'] += time.monotonic() - stamp
            if job.get('profile') != 'baseline': capture()
            if time.monotonic() - last_checkpoint >= 60:
                writer.flush(); writer.wait()
                checkpoint_started = time.monotonic()
                cp = checkpoint(simulation, root / 'runs' / job['runId'] / 'checkpoints', f"{job['segmentId']}-{simulation.currentStep:012d}")
                metadata.update({k: str(Path(v).relative_to(root)) if k.endswith('Path') else v for k, v in cp.items()})
                metadata['checkpointSeconds'] += time.monotonic() - checkpoint_started
                metadata['nextSeq'] = next_seq; atomic_json(root / 'runs' / job['runId'] / 'status.json', metadata)
                writer.commit_later()
                last_checkpoint = time.monotonic()
        else: metadata['status'] = 'completed'
    finally:
        try:
            writer.flush(); writer.wait()
            checkpoint_started = time.monotonic()
            cp = checkpoint(simulation, root / 'runs' / job['runId'] / 'checkpoints', f"{job['segmentId']}-{simulation.currentStep:012d}")
            metadata['checkpointSeconds'] += time.monotonic() - checkpoint_started
            metadata.update({k: str(Path(v).relative_to(root)) if k.endswith('Path') else v for k, v in cp.items()})
            diagnostics_started = time.monotonic()
            metadata.update({'nextSeq': next_seq, 'durationPs': simulation.context.getState().getTime().value_in_unit(unit.picosecond),
                             'diagnostics': diagnostics(simulation, preparation['proteinSystemIndices'], topology['bonds'])})
            metadata['diagnosticsSeconds'] = time.monotonic() - diagnostics_started
            writer.commit_now()  # All frames and full checkpoints must be durable before returning.
            production_wall_seconds = time.monotonic() - start
            metadata.update(throughput_metrics(metadata['durationPs'] - initial_ps, production_wall_seconds, metadata['simulationSeconds']))
            metadata.update(writer.timings())
            metadata['computeSeconds'] = production_wall_seconds  # Cloud wrapper separately records the complete invocation duration.
            atomic_json(root / 'runs' / job['runId'] / 'status.json', metadata); writer.commit_now()
        finally: writer.close()
    return metadata
