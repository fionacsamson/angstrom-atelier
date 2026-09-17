"""Bounded fragment enumeration and docking to an immutable measured cavity.

Scientific dependencies load only inside worker functions. The receptor remains
rigid. Scores are empirical docking scores, not affinity measurements.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import time
from typing import Callable

ENGINE_VERSION = "fragment-vina-v1"
PINS = {"rdkit": "2026.3.6", "meeko": "0.8.0", "vina": "1.2.7"}
LIBRARY_VERSION = "atelier-fragments-v1"
# Small, explicit neutral fragments; these are chemical structures, not hits.
SEEDS = (
    ("benzene", "c1ccccc1"), ("pyridine", "c1ccncc1"),
    ("phenol", "Oc1ccccc1"), ("toluene", "Cc1ccccc1"),
    ("aniline", "Nc1ccccc1"), ("pyrimidine", "c1cncnc1"),
    ("thiophene", "c1ccsc1"), ("furan", "c1ccoc1"),
    ("cyclohexane", "C1CCCCC1"), ("acetamide", "CC(N)=O"),
    ("benzonitrile", "N#Cc1ccccc1"), ("benzamide", "NC(=O)c1ccccc1"),
    ("anisole", "COc1ccccc1"), ("indole", "c1ccc2[nH]ccc2c1"),
    ("pyrrole", "c1cc[nH]c1"), ("naphthalene", "c1ccc2ccccc2c1"),
)
BRICS_FRAGMENTS = (
    "[16*]c1ccccc1", "[14*]c1ccncc1", "[3*]OC", "[5*]NC",
    "[4*]CC", "[1*]C(C)=O", "[3*]OCC", "[5*]N(C)C",
)


def _json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def _finite_xyz(value: object, label: str) -> list[list[float]]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{label} must contain coordinates")
    if any(not isinstance(p, (list, tuple)) or len(p) != 3 or
           any(not isinstance(n, (int, float)) or isinstance(n, bool) or not math.isfinite(n) for n in p)
           for p in value):
        raise ValueError(f"{label} must contain finite three-dimensional coordinates")
    return value


def _identity(atom: dict) -> tuple[str, str, str, str]:
    return (str(atom.get("chain", "")), str(int(atom["resId"])),
            atom.get("insertionCode", ""), atom["name"])


def validate_source(source: dict) -> tuple[list[dict], list[list[float]]]:
    atoms = source.get("topology", {}).get("atoms", [])
    xyz = _finite_xyz(source.get("coordinates"), "Source")
    if not atoms or len(atoms) != len(xyz) or len(atoms) > 30000:
        raise ValueError("Source atom ordering or size is invalid")
    keys = [_identity(a) for a in atoms]
    if len(keys) != len(set(keys)):
        raise ValueError("Source contains duplicate atom identities")
    if any(len(key[0]) > 1 or len(key[2]) > 1 for key in keys):
        raise ValueError("Docking requires a lossless single-character PDB chain mapping")
    if not isinstance(source.get("proteinPdb"), str) or not source["proteinPdb"].strip():
        raise ValueError("Exact receptor PDB is required")
    pocket = source.get("pocket", {})
    _finite_xyz(pocket.get("points"), "Measured pocket")
    radii = pocket.get("radii", [])
    if len(radii) != len(pocket["points"]) or any(
        not isinstance(r, (int, float)) or not math.isfinite(r) or not 0 < r <= 15 for r in radii
    ):
        raise ValueError("Measured pocket alpha-sphere radii are invalid")
    if len(pocket["points"]) > 10000:
        raise ValueError("Measured pocket exceeds the bounded design size")
    return atoms, xyz


def docking_box(pocket: dict, padding: float = 4.0) -> dict:
    points = _finite_xyz(pocket.get("points"), "Measured pocket")
    radii = pocket["radii"]
    lows = [min(point[d] - r for point, r in zip(points, radii, strict=True)) for d in range(3)]
    highs = [max(point[d] + r for point, r in zip(points, radii, strict=True)) for d in range(3)]
    sizes = [max(12.0, hi - lo + 2 * padding) for lo, hi in zip(lows, highs)]
    if any(size > 32.0 for size in sizes):
        raise ValueError("This site exceeds the 32 Å bounded fragment-docking box; select a smaller cavity")
    return {"center": [(hi + lo) / 2 for lo, hi in zip(lows, highs)],
            "size": sizes, "unit": "angstrom", "padding": padding}


def validate_receptor_coordinates(atoms: list[dict], xyz: list[list[float]], pdbqt: str) -> dict:
    """Reject missing, added, or displaced heavy atoms including insertion codes."""
    expected = {_identity(a): point for a, point in zip(atoms, xyz, strict=True)
                if a.get("element", "").upper() not in {"H", "D"}}
    observed = {}
    for line in pdbqt.splitlines():
        if not line.startswith(("ATOM  ", "HETATM")):
            continue
        atom_type = line[77:].strip().split()[0]
        if atom_type in {"H", "HD", "HS"}:
            continue
        key = (line[21:22].strip(), str(int(line[22:26])), line[26:27].strip(), line[12:16].strip())
        if key in observed:
            raise ValueError(f"Prepared receptor has duplicate atom {key}")
        observed[key] = [float(line[30:38]), float(line[38:46]), float(line[46:54])]
    if expected.keys() != observed.keys():
        raise ValueError("Receptor preparation changed heavy-atom identities: "
                         f"{len(expected.keys() - observed.keys())} missing, "
                         f"{len(observed.keys() - expected.keys())} added")
    max_error = max(abs(float(expected[k][d]) - observed[k][d]) for k in expected for d in range(3))
    if max_error > 0.000501:
        raise ValueError(f"Receptor preparation moved measured heavy atoms ({max_error:.6f} Å)")
    return {"heavyAtomCount": len(expected), "maxCoordinateRoundingErrorAngstrom": max_error,
            "rigidReceptor": True, "receptorMinimized": False}


def restore_terminal_oxygen_names(atoms: list[dict], xyz: list[list[float]], pdbqt: str) -> tuple[str, list[dict]]:
    """Meeko can permute equivalent terminal O/OXT names during template matching.

    Restore only a complete reciprocal permutation of oxygen acceptors. No
    coordinate, charge, or atom type changes are permitted. All other changes
    must still fail the coordinate audit.
    """
    expected = {_identity(a): p for a, p in zip(atoms, xyz, strict=True)}
    lines = pdbqt.splitlines()
    terminal = {}
    for index, line in enumerate(lines):
        if not line.startswith(("ATOM  ", "HETATM")) or line[77:].strip() != "OA":
            continue
        name = line[12:16].strip()
        if name not in {"O", "OXT"}:
            continue
        residue = (line[21:22].strip(), str(int(line[22:26])), line[26:27].strip())
        terminal.setdefault(residue, {})[name] = (index, [float(line[30:38]), float(line[38:46]), float(line[46:54])])
    renamed = []
    for residue, pair in terminal.items():
        if set(pair) != {"O", "OXT"} or any((*residue, n) not in expected for n in pair):
            continue
        if all(max(abs(a-b) for a, b in zip(pair[name][1], expected[(*residue, other)])) <= 0.000501
               for name, other in (("O", "OXT"), ("OXT", "O"))):
            for name, other in (("O", "OXT"), ("OXT", "O")):
                index = pair[name][0]
                lines[index] = lines[index][:12] + f" {other:<3}" + lines[index][16:]
            renamed.append({"chain": residue[0], "resId": residue[1], "insertionCode": residue[2],
                            "permutation": "O <-> OXT", "coordinatesChanged": False})
    return "\n".join(lines) + "\n", renamed


def prepare_receptor(source: dict):
    """Use simulation connectivity instead of guessing inter-residue MD bonds.

    Name-indexed template graphs avoid Meeko's ambiguous MCS match for serines
    whose modeled side chains precede backbone C/O in PDB atom order. Every
    template heavy atom and bond must match the authoritative MD topology.
    """
    from meeko import Polymer, ResidueChemTemplates, MoleculePreparation, PDBQTWriterLegacy
    from rdkit import Chem
    atoms, xyz = validate_source(source)
    source_bonds = source.get("topology", {}).get("bonds")
    if not isinstance(source_bonds, list) or not source_bonds:
        raise ValueError("Authoritative simulation topology bonds are required for receptor preparation")
    raw, atom_lookup, groups = {}, {}, {}
    templates = ResidueChemTemplates.create_from_defaults()

    def residue_id(atom):
        return f"{atom.get('chain', '')}:{int(atom['resId'])}{atom.get('insertionCode', '')}"

    bonds, intra = {}, {}
    seen, external = set(), set()
    for bond in source_bonds:
        if not isinstance(bond, (list, tuple)) or len(bond) < 2:
            raise ValueError("Invalid source topology bond")
        i, j = bond[:2]
        if type(i) is not int or type(j) is not int or not 0 <= i < len(atoms) or not 0 <= j < len(atoms) or i == j:
            raise ValueError("Invalid source topology bond indices")
        key = tuple(sorted((i, j)))
        if key in seen:
            raise ValueError("Duplicate source topology bond")
        seen.add(key)
        a, b = atoms[i], atoms[j]
        r1, r2 = residue_id(a), residue_id(b)
        if r1 == r2:
            intra.setdefault(r1, set()).add(tuple(sorted((a["name"], b["name"]))))
            continue
        external.update((i, j))
    for index, atom in enumerate(atoms):
        if atom.get("element", "").upper() in {"H", "D"}:
            raise ValueError("Design receptor input must use the stored protein heavy-atom selection")
        groups.setdefault(residue_id(atom), {})[atom["name"]] = (index, atom)
    chosen = {}
    for rid, group in groups.items():
        name = next(iter(group.values()))[1]["resName"]
        template_key = "HIE" if name == "HIS" else name
        if "N" not in group:
            raise ValueError(f"Unsupported protein residue {rid}")
        if template_key == "CYS" and group.get("SG", (-1,))[0] in external:
            template_key = "CYX"
        if "OXT" in group:
            template_key = "C" + template_key
        elif group["N"][0] not in external:
            template_key = "N" + template_key
        template = templates.residue_templates.get(template_key)
        if template is None:
            raise ValueError(f"Unsupported receptor residue template {template_key}")
        heavy_indices = [a.GetIdx() for a in template.mol.GetAtoms() if a.GetAtomicNum() != 1]
        names = [template.atom_names[i] for i in heavy_indices]
        if set(names) != set(group):
            raise ValueError(f"Receptor template {template_key} does not preserve all atoms for {rid}")
        template_bonds = {tuple(sorted((template.atom_names[b.GetBeginAtomIdx()], template.atom_names[b.GetEndAtomIdx()])))
                          for b in template.mol.GetBonds()
                          if b.GetBeginAtomIdx() in heavy_indices and b.GetEndAtomIdx() in heavy_indices}
        if template_bonds != intra.get(rid, set()):
            raise ValueError(f"Receptor template disagrees with simulation connectivity for {rid}")
        editable = Chem.RWMol(template.mol)
        for i in reversed(range(editable.GetNumAtoms())):
            if i not in heavy_indices:
                editable.RemoveAtom(i)
        mol = editable.GetMol()
        conformer = Chem.Conformer(mol.GetNumAtoms())
        for atom, atom_name in zip(mol.GetAtoms(), names, strict=True):
            original_index, original = group[atom_name]
            info = Chem.AtomPDBResidueInfo()
            info.SetName(atom_name)
            info.SetResidueName(name)
            info.SetResidueNumber(int(original["resId"]))
            info.SetChainId(original.get("chain", ""))
            info.SetInsertionCode(original.get("insertionCode", ""))
            atom.SetMonomerInfo(info)
            conformer.SetAtomPosition(atom.GetIdx(), xyz[original_index])
            atom_lookup[(rid, atom_name)] = atom.GetIdx()
        mol.AddConformer(conformer)
        raw[rid], chosen[rid] = (mol, name), template_key
    for i, j, *_ in source_bonds:
        a, b = atoms[i], atoms[j]
        r1, r2 = residue_id(a), residue_id(b)
        if r1 == r2:
            continue
        bonds.setdefault((r1, r2), []).append((atom_lookup[(r1, a["name"])], atom_lookup[(r2, b["name"])]))
    polymer = Polymer(raw, bonds, templates, MoleculePreparation(), set_template=chosen)
    if polymer.get_ignored_monomers():
        raise ValueError("Receptor preparation could not parameterize all residues")
    receptor, flexible = PDBQTWriterLegacy.write_string_from_polymer(polymer)
    if flexible:
        raise ValueError("This exact-frame workflow requires a rigid receptor")
    receptor, restored_names = restore_terminal_oxygen_names(atoms, xyz, receptor)
    validation = validate_receptor_coordinates(atoms, xyz, receptor)
    validation["restoredTerminalOxygenNames"] = restored_names
    validation["connectivitySource"] = "simulation-topology"
    validation["interResidueBondCount"] = sum(len(v) for v in bonds.values())
    validation["residueTemplates"] = {rid: m.residue_template_key for rid, m in polymer.monomers.items()}
    return receptor, validation


def generate_candidates(limit: int) -> list[dict]:
    from rdkit import Chem
    from rdkit.Chem import BRICS, Descriptors, Lipinski
    if not 1 <= limit <= 24:
        raise ValueError("Candidate limit must be between 1 and 24")
    known: dict[str, dict] = {}

    def add(mol, name, method):
        if mol is None:
            return
        try:
            Chem.SanitizeMol(mol)
        except Exception:
            return
        if not 4 <= mol.GetNumHeavyAtoms() <= 24 or any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
            return
        if Chem.GetFormalCharge(mol) != 0 or Descriptors.MolWt(mol) > 330 or Lipinski.NumRotatableBonds(mol) > 5:
            return
        smiles = Chem.MolToSmiles(mol, isomericSmiles=True)
        if smiles not in known:
            known[smiles] = {"name": name, "smiles": smiles, "generation": method, "mol": mol,
                             "molecularWeight": round(Descriptors.MolWt(mol), 3)}

    # Half the batch supplies compact seed fragments; the rest explores products
    # made by explicit BRICS recombination. Enumeration order is deterministic.
    initial_count = max(1, limit // 2)
    for name, smiles in SEEDS[:initial_count]:
        add(Chem.MolFromSmiles(smiles), name, "seed-fragment")
    fragments = [Chem.MolFromSmiles(s) for s in BRICS_FRAGMENTS]
    for index, mol in enumerate(BRICS.BRICSBuild(fragments, scrambleReagents=False, maxDepth=1)):
        add(mol, "BRICS product", "brics-enumeration")
        if len(known) >= limit or index >= 255:
            break
    for name, smiles in SEEDS:
        if len(known) >= limit:
            break
        add(Chem.MolFromSmiles(smiles), name, "seed-fragment")
    return list(known.values())[:limit]


def prepare_ligand(candidate: dict, seed: int):
    from rdkit import Chem
    from rdkit.Chem import AllChem
    from meeko import MoleculePreparation, PDBQTWriterLegacy
    mol = Chem.AddHs(candidate["mol"])
    params = AllChem.ETKDGv3()
    params.randomSeed = seed
    params.numThreads = 1
    if AllChem.EmbedMolecule(mol, params) < 0:
        raise ValueError("Could not embed a three-dimensional ligand conformer")
    if AllChem.MMFFHasAllMoleculeParams(mol):
        convergence = AllChem.MMFFOptimizeMolecule(mol, maxIters=500)
        minimizer = "MMFF94"
    else:
        convergence = AllChem.UFFOptimizeMolecule(mol, maxIters=500)
        minimizer = "UFF"
    if convergence != 0:
        raise ValueError("Ligand geometry minimization did not converge")
    mol.SetProp("_Name", candidate["name"])
    setup = MoleculePreparation()(mol)[0]
    pdbqt, ok, error = PDBQTWriterLegacy.write_string(setup)
    if not ok:
        raise ValueError(error)
    return mol, pdbqt, {"embedding": "ETKDGv3", "minimizer": minimizer,
                        "formalCharge": 0, "protonation": "Explicit neutral library form; no pH microstate prediction"}


def pocket_fit(xyz: list[list[float]], pocket: dict, receptor_atoms: list[dict], receptor_xyz: list[list[float]]) -> dict:
    import numpy as np
    from scipy.spatial import cKDTree
    ligand = np.asarray(xyz)
    points = np.asarray(pocket["points"])
    radii = np.asarray(pocket["radii"])
    # Quantify atom centers inside the detector's alpha spheres plus 1 Å.
    within = ((np.linalg.norm(ligand[:, None, :] - points[None, :, :], axis=2) - radii) <= 1.0).any(axis=1)
    fraction = float(within.mean())
    heavy_indices = [i for i, a in enumerate(receptor_atoms) if a.get("element", "").upper() not in {"H", "D"}]
    receptor = np.asarray(receptor_xyz)[heavy_indices]
    distances, _ = cKDTree(receptor).query(ligand)
    contacts = cKDTree(receptor).query_ball_point(ligand, 4.0)
    residues = sorted({receptor_atoms[heavy_indices[i]]["residue"] for indices in contacts for i in indices})
    minimum = float(distances.min())
    # This is a transparent geometric screen, not a binding prediction.
    accepted = fraction >= 0.25 and minimum >= 1.5
    return {"accepted": accepted, "fractionAtomsInPocket": fraction,
            "minimumProteinDistanceAngstrom": minimum, "contactResidues": residues,
            "criteria": {"minimumPocketAtomFraction": 0.25, "spherePaddingAngstrom": 1.0,
                         "minimumProteinDistanceAngstrom": 1.5, "contactDistanceAngstrom": 4.0}}


def run_small_molecule_design(source: dict, output_dir: Path, options: dict,
                              progress: Callable[[dict], None] | None = None,
                              stopped: Callable[[], bool] | None = None) -> dict:
    import numpy as np
    from rdkit import Chem
    from meeko import PDBQTMolecule, RDKitMolCreate
    from vina import Vina

    started = time.time()
    atoms, xyz = validate_source(source)
    limit = int(options.get("candidateLimit", 12))
    seed = int(options.get("seed", 42))
    exhaustiveness = int(options.get("exhaustiveness", 8))
    max_evals = int(options.get("maxEvals", 100000))
    if not 1 <= limit <= 24 or not 1 <= seed <= 2147483500:
        raise ValueError("Invalid bounded candidate count or random seed")
    if not 1 <= exhaustiveness <= 16 or not 1000 <= max_evals <= 500000:
        raise ValueError("Invalid bounded docking search settings")
    deadline = min(float(options.get("deadline", started + 600)), started + 600)
    if not math.isfinite(deadline) or deadline <= started:
        raise ValueError("Design deadline has expired")
    versions = {name: importlib.metadata.version(name) for name in PINS}
    if versions != PINS:
        raise RuntimeError(f"Scientific dependency pins do not match: {versions}")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if any(output_dir.iterdir()):
        raise ValueError("Design output directory must be empty")
    box = docking_box(source["pocket"])
    receptor_path = output_dir / "receptor.pdbqt"
    (output_dir / "protein.pdb").write_text(source["proteinPdb"])
    coordinate_bytes = np.asarray(xyz, dtype="<f4").tobytes()
    (output_dir / "coordinates.f32").write_bytes(coordinate_bytes)
    _json(output_dir / "source.json", {k: v for k, v in source.items() if k != "proteinPdb"})
    if progress:
        progress({"stage": "preparing", "completed": 0, "total": limit})
    receptor, receptor_check = prepare_receptor(source)
    receptor_path.write_text(receptor)
    candidates = generate_candidates(limit)
    results, failures = [], []
    status = "completed"
    # Two CPU cores are a fixed worker resource, not a caller-controlled knob.
    docking = Vina(sf_name="vina", cpu=2, seed=seed, verbosity=0)
    docking.set_receptor(str(receptor_path))
    docking.compute_vina_maps(center=box["center"], box_size=box["size"])
    for index, candidate in enumerate(candidates):
        if stopped is not None and stopped():
            status = "cancelled"
            break
        if time.time() >= deadline:
            status = "partial"
            break
        candidate_id = f"candidate-{index + 1:03d}"
        try:
            mol, ligand_pdbqt, preparation = prepare_ligand(candidate, seed + index)
            docking.set_ligand_from_string(ligand_pdbqt)
            docking.dock(exhaustiveness=exhaustiveness, n_poses=5, max_evals=max_evals)
            pose_text = docking.poses(n_poses=5, energy_range=5.0)
            scores = docking.energies(n_poses=5, energy_range=5.0)
            parsed = RDKitMolCreate.from_pdbqt_mol(PDBQTMolecule(pose_text, skip_typing=True))
            if len(parsed) != 1 or parsed[0] is None or not len(scores):
                raise ValueError("Docking returned no chemically reconstructable poses")
            posed_mol = parsed[0]
            if posed_mol.GetNumConformers() != len(scores):
                raise ValueError("Docking pose and score counts disagree")
            heavy = Chem.RemoveHs(posed_mol)
            if Chem.MolToSmiles(heavy, isomericSmiles=True) != candidate["smiles"]:
                raise ValueError("Docking output changed ligand chemical identity")
            poses = []
            sdf_path = output_dir / f"{candidate_id}.sdf"
            with Chem.SDWriter(str(sdf_path)) as writer:
                for pose_index, conformer in enumerate(heavy.GetConformers()):
                    positions = conformer.GetPositions().tolist()
                    fit = pocket_fit(positions, source["pocket"], atoms, xyz)
                    if not fit["accepted"]:
                        continue
                    score = float(scores[pose_index][0])
                    if not math.isfinite(score):
                        raise ValueError("Docking score is not finite")
                    pose_id = f"{candidate_id}-pose-{pose_index + 1}"
                    heavy.SetProp("_Name", pose_id)
                    heavy.SetProp("docking_score_kcal_mol", str(score))
                    heavy.SetProp("canonical_smiles", candidate["smiles"])
                    writer.write(heavy, confId=conformer.GetId())
                    poses.append({"id": pose_id, "score": score, "scoreUnit": "kcal/mol", "fit": fit,
                                  "atoms": [{"name": f"{a.GetSymbol()}{a.GetIdx()+1}", "element": a.GetSymbol()}
                                            for a in heavy.GetAtoms()],
                                  "bonds": [[b.GetBeginAtomIdx(), b.GetEndAtomIdx(), b.GetBondTypeAsDouble()]
                                            for b in heavy.GetBonds()],
                                  "xyz": positions, "coordinateUnit": "angstrom"})
            if not poses:
                sdf_path.unlink(missing_ok=True)
                raise ValueError("No pose passed the measured-pocket proximity and clash screens")
            (output_dir / f"{candidate_id}.pdbqt").write_text(pose_text)
            poses.sort(key=lambda p: (p["score"], p["id"]))
            results.append({"id": candidate_id, "name": candidate["name"], "smiles": candidate["smiles"],
                            "generation": candidate["generation"], "molecularWeight": candidate["molecularWeight"],
                            "score": min(p["score"] for p in poses), "scoreUnit": "kcal/mol", "poses": poses,
                            "sdfPath": sdf_path.name, "preparation": preparation})
        except Exception as exc:
            failures.append({"id": candidate_id, "smiles": candidate["smiles"], "error": str(exc)[:1000]})
        if progress:
            progress({"stage": "docking", "completed": index + 1, "total": len(candidates),
                      "retained": len(results), "failed": len(failures)})
    results.sort(key=lambda r: (r["score"], r["smiles"]))
    provenance = {"engine": ENGINE_VERSION, "versions": versions, "libraryVersion": LIBRARY_VERSION,
                  "seed": seed, "exhaustiveness": exhaustiveness, "maxEvals": max_evals, "cpu": 2,
                  "requestedCandidates": limit, "enumeratedCandidates": len(candidates), "box": box,
                  "coordinateSha256": hashlib.sha256(coordinate_bytes).hexdigest(),
                  "receptorPdbqtSha256": hashlib.sha256(receptor.encode()).hexdigest(),
                  "source": source.get("provenance", {}), "receptorValidation": receptor_check,
                  "durationSeconds": round(time.time() - started, 3),
                  "protonation": "Meeko residue templates and explicit neutral fragment forms; no ligand pH microstate enumeration",
                  "limitations": ["Rigid docking to one measured conformation", "No affinity or selectivity validation",
                                  "No binding-entry pathway or solvent displacement simulation", "BRICS enumeration does not establish synthesizability"]}
    result = {"schemaVersion": 1, "modality": "small-molecule", "status": status,
              "candidates": results, "failures": failures, "provenance": provenance,
              "scoreLabel": "Vina docking score", "artifactManifest": "small-molecule-manifest.json"}
    _json(output_dir / "small-molecule-result.json", result)
    artifacts = [{"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "bytes": path.stat().st_size}
                 for path in sorted(output_dir.iterdir()) if path.is_file() and path.name != "small-molecule-manifest.json"]
    _json(output_dir / "small-molecule-manifest.json", {"schemaVersion": 1, "artifacts": artifacts})
    result["artifacts"] = artifacts
    return result
