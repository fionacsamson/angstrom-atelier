"""Bounded BoltzGen 0.3.2 design against an immutable, measured MD conformation.

The supplied receptor is conditioning input. BoltzGen's subsequent complex
refolding can move it; returned binder coordinates are rigidly aligned to the
source and receptor RMSD is reported. No metric here is an affinity prediction.
"""
from __future__ import annotations

import csv
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

import numpy as np

BOLTZGEN_VERSION = "0.3.2"
BOLTZGEN_COMMIT = "31d9d9b9c72245b4ed6fe8742d6fbf4e1a3552a0"
MODEL_REVISION = "c1be29e1f82ffcc72264f64b993c43fb4e0d17f0"
MOLECULE_REVISION = "c3d36fd276e9caf098c75d4113c6d5eb320b1a4c"
AA = dict(zip("ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL".split(), "ARNDCQEGHILKMFPSTWYV"))
VDW = {"C": 1.7, "N": 1.55, "O": 1.52, "S": 1.8, "P": 1.8, "H": 1.2}


def _json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def _sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate(source):
    atoms = source["topology"]["atoms"]
    xyz = np.asarray(source["coordinates"], dtype=float)
    if not atoms or len(atoms) > 10000 or xyz.shape != (len(atoms), 3) or not np.isfinite(xyz).all():
        raise ValueError("Protein design requires finite, ordered heavy-atom coordinates (at most 10,000 atoms).")
    if not source.get("proteinPdb") or not source.get("provenance"):
        raise ValueError("The exact receptor PDB and source provenance are required.")
    if not source.get("pocket", {}).get("residues"):
        raise ValueError("Select a measured pocket with lining residues first.")
    return atoms, xyz


def assess_surface_accessibility(source, probe_radius=2.0):
    """Conservative straight-line opening screen; NOT proof a protein fits.

    A small 2 Å probe must exit a measured cavity without intersecting the
    receptor van der Waals envelope. A negative result blocks this automated
    surface workflow. A positive result still needs explicit surface-site
    intent and the designed complex's contact/clash checks.
    """
    atoms, xyz = _validate(source)
    pocket = source["pocket"]
    points = np.asarray(pocket.get("points") or [pocket["center"]], dtype=float)
    if points.ndim != 2 or points.shape[1] != 3 or not np.isfinite(points).all():
        raise ValueError("Pocket geometry must contain finite coordinates.")
    center = np.asarray(pocket["center"], dtype=float)
    radii = np.asarray([VDW.get(a["element"].upper(), 1.7) for a in atoms])
    # Prefer measured sphere centers that have room for this probe.
    sampled = points[np.linspace(0, len(points) - 1, min(64, len(points)), dtype=int)]
    clearances = np.min(np.linalg.norm(sampled[:, None] - xyz, axis=2) - radii, axis=1)
    origins = sampled[np.argsort(clearances)[-4:]]
    directions = []
    for i in range(64):
        z = 1 - 2 * (i + .5) / 64
        theta = i * math.pi * (3 - math.sqrt(5))
        directions.append([math.sqrt(1-z*z)*math.cos(theta), math.sqrt(1-z*z)*math.sin(theta), z])
    extent = float(np.max(np.linalg.norm(xyz - center, axis=1)) + 6)
    distances = np.arange(0, extent + .5, .5)
    open_rays, best = 0, -1e6
    for origin in origins:
        for direction in directions:
            ray = origin + distances[:, None] * direction
            # Only atoms in a bounding tube can obstruct this ray.
            d = np.min(np.linalg.norm(ray[:, None] - xyz, axis=2) - radii, axis=1)
            clearance = float(d.min())
            best = max(best, clearance)
            if clearance >= probe_radius:
                open_rays += 1
    return {"method": "straight-ray-probe-v1", "probeRadiusAngstrom": probe_radius,
            "openRays": open_rays, "testedRays": len(origins) * len(directions),
            "maximumRayClearanceAngstrom": round(best, 4), "eligible": open_rays > 0,
            "limitation": "An open 2 Å probe route does not establish that a folded protein binder fits. Protein design targets exposed lining residues; deeply buried cavities need a small molecule."}


def prepare_protein_input(source, output_dir, binder_length=60):
    """Canonicalize IDs only, never minimize/relax the supplied receptor.

    BoltzGen ranges are 1-based POSITIONAL indices, not author residue numbers.
    Canonical sequential numbering and this explicit map prevent insertion-code
    and numbering-gap hotspots from silently pointing at another residue.
    """
    atoms, xyz = _validate(source)
    if not 40 <= int(binder_length) <= 100:
        raise ValueError("Binder length must be between 40 and 100 residues.")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "source-receptor.pdb").write_text(source["proteinPdb"])
    (output_dir / "source-coordinates.f32").write_bytes(np.asarray(xyz, dtype="<f4").tobytes())
    _json(output_dir / "source-provenance.json", source["provenance"])
    chain_ids, residues, key_map, atom_map = {}, [], {}, []
    per_chain = {}
    lines = ["REMARK   Canonical IDs only; measured receptor heavy-atom coordinates retained."]
    last_chain = None
    for index, (atom, point) in enumerate(zip(atoms, xyz)):
        chain = str(atom["chain"])
        if chain not in chain_ids:
            if len(chain_ids) >= 25:
                raise ValueError("At most 25 target chains are supported.")
            chain_ids[chain] = chr(65 + len(chain_ids))
            per_chain[chain] = []
        identity = (chain, str(atom["resId"]), str(atom.get("insertionCode", "")))
        if atom["resName"] not in AA:
            raise ValueError("The automated protein workflow supports standard amino acids only.")
        if identity not in key_map:
            key_map[identity] = len(residues)
            per_chain[chain].append(identity)
            residues.append({"sourceChain": chain, "sourceResId": identity[1], "sourceInsertionCode": identity[2],
                             "sourceResidue": atom["residue"], "resName": atom["resName"],
                             "targetChain": chain_ids[chain], "targetIndex": len(per_chain[chain])})
        residue = residues[key_map[identity]]
        if atom["resName"] != residue["resName"] or atom["residue"] != residue["sourceResidue"]:
            raise ValueError("Conflicting residue identities in the source topology.")
        if last_chain is not None and chain != last_chain:
            lines.append("TER")
        last_chain = chain
        name = str(atom["name"])
        if len(name) > 4 or not re.fullmatch(r"[A-Za-z0-9']+", name):
            raise ValueError("Invalid PDB atom name.")
        atom_name = f" {name:<3}" if len(name) < 4 else name
        lines.append(f"ATOM  {index+1:5d} {atom_name} {atom['resName']:>3} {residue['targetChain']}{residue['targetIndex']:4d}    "
                     f"{point[0]:8.3f}{point[1]:8.3f}{point[2]:8.3f}  1.00  0.00          {atom['element']:>2}")
        atom_map.append({"sourceAtomIndex": index, "targetChain": residue["targetChain"],
                         "targetIndex": residue["targetIndex"], "name": name})
    if len(residues) + binder_length > 700:
        raise ValueError("This bounded workflow supports at most 700 target and binder residues combined.")
    hotspots = set(source["pocket"]["residues"])
    missing = hotspots - {r["sourceResidue"] for r in residues}
    if missing:
        raise ValueError("Pocket lining residues are absent from the exact source topology: " + ", ".join(sorted(missing)))
    targets = list(chain_ids.values())
    binder_chain = chr(65 + len(targets))
    binding = []
    for chain in targets:
        indices = [r["targetIndex"] for r in residues if r["targetChain"] == chain and r["sourceResidue"] in hotspots]
        if indices:
            binding.append({"chain": {"id": chain, "binding": ",".join(map(str, indices))}})
    # JSON is valid YAML, avoiding a second serialization dependency.
    spec = {"entities": [
        {"file": {"path": str((output_dir / "target-canonical.pdb").resolve()),
                  "include": [{"chain": {"id": chain}} for chain in targets], "binding_types": binding,
                  "msa": -1}},
        {"protein": {"id": binder_chain, "sequence": str(binder_length)}}]}
    (output_dir / "target-canonical.pdb").write_text("\n".join(lines + ["TER", "END", ""]))
    _json(output_dir / "design.yaml", spec)
    mapping = {"residues": residues, "atoms": atom_map, "targetChains": targets, "binderChain": binder_chain,
               "targetSequences": {c: "".join(AA[r["resName"]] for r in residues if r["targetChain"] == c) for c in targets},
               "hotspotResidues": sorted(hotspots), "sourceCoordinateSha256": _sha(output_dir / "source-coordinates.f32"),
               "canonicalReceptorSha256": _sha(output_dir / "target-canonical.pdb"),
               "maximumPdbRoundingAngstrom": float(np.max(np.abs(xyz - np.round(xyz, 3))))}
    _json(output_dir / "residue-map.json", mapping)
    return spec, mapping


def _model_paths(cache):
    from huggingface_hub import hf_hub_download
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    paths = {}
    for key, filename in [("design", "boltzgen1_adherence.ckpt"), ("inverse", "boltzgen1_ifold.ckpt"), ("folding", "boltz2_conf_final.ckpt")]:
        paths[key] = hf_hub_download("boltzgen/boltzgen-1", filename, revision=MODEL_REVISION, cache_dir=str(cache))
    paths["moldir"] = hf_hub_download("boltzgen/inference-data", "mols.zip", repo_type="dataset", revision=MOLECULE_REVISION, cache_dir=str(cache))
    # 0.3.2 load_molecules/load_canonicals read the ZIP directly.
    paths["sha256"] = {name: _sha(path) for name, path in paths.items()}
    return paths


def build_command(output_dir, options, models):
    count = int(options.get("candidateLimit", options.get("count", 1)))
    if not 1 <= count <= 4:
        raise ValueError("Generate between one and four trial protein designs.")
    root = Path(output_dir).resolve()
    return [sys.executable, str(root / "seeded-launcher.py"), "run", str(root / "design.yaml"),
            "--output", str(root / "pipeline"), "--protocol", "protein-anything",
            "--num_designs", str(count), "--budget", str(count), "--devices", "1", "--use_kernels", "false",
            "--diffusion_batch_size", "1", "--inverse_fold_num_sequences", "1", "--num_workers", "2",
            "--cache", str(options.get("modelCache", "/models")),
            "--design_checkpoints", models["design"], "--inverse_fold_checkpoint", models["inverse"],
            "--folding_checkpoint", models["folding"], "--moldir", models["moldir"],
            "--config", "folding", "diffusion_samples=1",
            "--config", "design_folding", "diffusion_samples=1",
            "--config", "analysis", "num_processes=2",
            "--config", "filtering", "filter_bindingsite=true", f"top_budget={count}", f"random_state={int(options.get('seed', 42))}"]


def _chains_from_structure(structure):
    chains = {}
    for chain in structure[0]:
        residues = [r for r in chain if r.name in AA and any(a.element.name != "H" for a in r)]
        if residues:
            chains[chain.name] = {"residues": residues, "sequence": "".join(AA[r.name] for r in residues)}
    return chains


def _numeric_metrics(row):
    out = {}
    for key, value in row.items():
        if key.startswith("pass_") or key in {"pass_filters"}:
            out[key] = str(value).lower() in {"true", "1"}
        else:
            try:
                number = float(value)
                if math.isfinite(number):
                    out[key] = number
            except (TypeError, ValueError):
                pass
    return out


def parse_protein_results(source, output_dir, mapping):
    """Read measured model outputs; never manufacture an absent candidate."""
    import gemmi
    root = Path(output_dir)
    ranked = root / "pipeline" / "final_ranked_designs"
    metrics_files = sorted(ranked.glob("final_designs_metrics_*.csv"))
    if not metrics_files:
        return [], ["No filtered, refolded protein designs were produced before the job ended."]
    with metrics_files[0].open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    xyz = np.asarray(source["coordinates"], dtype=float)
    atoms = source["topology"]["atoms"]
    ca_map = {(a["targetChain"], a["targetIndex"]): xyz[a["sourceAtomIndex"]]
              for a in mapping["atoms"] if a["name"] == "CA"}
    candidates, warnings = [], []
    for index, row in enumerate(rows):
        filename = row.get("file_name", "")
        if Path(filename).name != filename or not re.fullmatch(r"[\w.\-]+\.(?:cif|mmcif)", filename):
            raise ValueError("Invalid BoltzGen result filename.")
        paths = sorted(p for p in ranked.glob(f"final_*_designs/rank*_{filename}") if p.is_file())
        if len(paths) != 1:
            warnings.append(f"Skipped {filename}: expected exactly one ranked refolded complex.")
            continue
        structure = gemmi.read_structure(str(paths[0]))
        if len(structure) != 1:
            raise ValueError("Expected one predicted model per refolded candidate.")
        chains = _chains_from_structure(structure)
        used, target_ca, source_ca = set(), [], []
        # Upstream may renumber output chains. Match full target sequence first,
        # and prefer the canonical output ID for duplicate identical chains.
        for expected_chain, sequence in mapping["targetSequences"].items():
            matches = [c for c, data in chains.items() if data["sequence"] == sequence and c not in used]
            actual_chain = expected_chain if expected_chain in matches else matches[0] if len(matches) == 1 else None
            if actual_chain is None:
                raise ValueError("Cannot unambiguously map the predicted target to its exact source.")
            used.add(actual_chain)
            for ordinal, residue in enumerate(chains[actual_chain]["residues"], 1):
                key = (expected_chain, ordinal)
                if key in ca_map:
                    ca = next((a for a in residue if a.name == "CA"), None)
                    if ca is not None:
                        target_ca.append([ca.pos.x, ca.pos.y, ca.pos.z])
                        source_ca.append(ca_map[key])
        binder_chains = [c for c in chains if c not in used]
        sequence = row.get("designed_sequence", "")
        if len(binder_chains) != 1 or chains[binder_chains[0]]["sequence"] != sequence or not re.fullmatch(r"[ACDEFGHIKLMNPQRSTVWY]{40,100}", sequence):
            raise ValueError("Designed sequence does not match the predicted binder chain.")
        if len(source_ca) < 3:
            raise ValueError("At least three source target Cα atoms are required for alignment.")
        moving, reference = np.asarray(target_ca), np.asarray(source_ca)
        mc, rc = moving.mean(axis=0), reference.mean(axis=0)
        u, _, vt = np.linalg.svd((moving-mc).T @ (reference-rc))
        correction = np.eye(3)
        correction[-1, -1] = np.linalg.det(u @ vt)
        rotation = u @ correction @ vt
        aligned_target = (moving-mc) @ rotation + rc
        rmsd = float(np.sqrt(np.mean(np.sum((aligned_target-reference)**2, axis=1))))
        pose_atoms, pose_xyz, bond_pairs = [], [], []
        binder_chain = binder_chains[0]
        for ordinal, residue in enumerate(chains[binder_chain]["residues"], 1):
            for atom in residue:
                if atom.element.name == "H":
                    continue
                point = (np.array([atom.pos.x, atom.pos.y, atom.pos.z])-mc) @ rotation + rc
                pose_atoms.append({"name": atom.name, "element": atom.element.name, "chain": binder_chain,
                                   "residue": f"{binder_chain}:{ordinal}", "resId": str(ordinal), "resName": residue.name,
                                   "insertionCode": "", "modeled": True})
                pose_xyz.append(point.tolist())
        pose_array = np.asarray(pose_xyz)
        if not np.isfinite(pose_array).all():
            raise ValueError("Non-finite predicted binder coordinates.")
        # Display bonds are geometric, not inferred chemistry/affinity.
        covalent = {"C": .76, "N": .71, "O": .66, "S": 1.05}
        for i, atom in enumerate(pose_atoms):
            distances = np.linalg.norm(pose_array[i+1:] - pose_array[i], axis=1)
            for offset in np.flatnonzero((distances > .5) & (distances < 2.25)):
                j = i + 1 + int(offset)
                threshold = covalent.get(atom["element"], .77) + covalent.get(pose_atoms[j]["element"], .77) + .35
                if distances[offset] <= threshold:
                    bond_pairs.append([i, j])
        distances = np.linalg.norm(pose_array[:, None] - xyz, axis=2)
        lining_indices = [i for i, a in enumerate(atoms) if a["residue"] in source["pocket"]["residues"]]
        contact_min = float(distances[:, lining_indices].min())
        heavy_clashes = int(np.count_nonzero(distances < 1.8))
        metrics = _numeric_metrics(row)
        metrics.update({"receptorRmsdAngstrom": rmsd, "receptorAlignedCaCount": len(source_ca),
                        "minimumSourceSiteDistanceAngstrom": contact_min, "sourceReceptorHeavyAtomClashes": heavy_clashes})
        candidate_id = f"protein-{index+1}"
        candidate_dir = root / "candidates" / candidate_id
        candidate_dir.mkdir(parents=True, exist_ok=True)
        # Save complete refolded complex after the same rigid transformation.
        for model in structure:
            for chain in model:
                for residue in chain:
                    for atom in residue:
                        point = (np.array([atom.pos.x, atom.pos.y, atom.pos.z])-mc) @ rotation + rc
                        atom.pos = gemmi.Position(*point)
        structure.make_mmcif_document().write_file(str(candidate_dir / "predicted-complex.cif"))
        binder_structure = structure.clone()
        for chain in list(binder_structure[0]):
            if chain.name != binder_chain:
                del binder_structure[0][chain.name]
        binder_structure.make_mmcif_document().write_file(str(candidate_dir / "binder.cif"))
        binder_structure.write_pdb(str(candidate_dir / "binder.pdb"))
        (candidate_dir / "sequence.fasta").write_text(f">{candidate_id} predicted binder; experimental validation required\n{sequence}\n")
        _json(candidate_dir / "metrics.json", metrics)
        candidates.append({"id": candidate_id, "name": f"Protein design {index+1}", "sequence": sequence,
                           "metrics": metrics, "passedFilters": metrics.get("pass_filters", False),
                           "poses": [{"atoms": pose_atoms, "bonds": bond_pairs, "xyz": pose_xyz,
                                      "coordinateUnit": "angstrom", "receptorRmsdAngstrom": rmsd}],
                           "pdbPath": str((candidate_dir / "binder.pdb").relative_to(root)),
                           "cifPath": str((candidate_dir / "binder.cif").relative_to(root)),
                           "fastaPath": str((candidate_dir / "sequence.fasta").relative_to(root)),
                           "metricsPath": str((candidate_dir / "metrics.json").relative_to(root)),
                           "complexPath": str((candidate_dir / "predicted-complex.cif").relative_to(root)),
                           "warnings": ["Predicted binder; the target was allowed to move during complex refolding. Confidence metrics are not affinity measurements."] +
                                       (["This trial design did not pass all BoltzGen filters."] if not metrics.get("pass_filters", False) else []) +
                                       (["Aligned binder clashes with the exact source conformation; inspect the predicted complex before interpretation."] if heavy_clashes else []) +
                                       (["The predicted binder misses the selected source site (no heavy-atom contact within 5 Å)."] if contact_min > 5 else [])})
    return candidates, warnings


def run_protein_design(source, output_dir, options, progress=None, cancelled=None):
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    wall = int(options.get("wallSeconds", 1800))
    if not 10 <= wall <= 1800:
        raise ValueError("Protein design wall time must be between 10 and 1800 seconds.")
    if not 1 <= int(options.get("candidateLimit", options.get("count", 1))) <= 4:
        raise ValueError("Generate between one and four trial protein designs.")
    if not 1 <= int(options.get("seed", 42)) <= 2147483646:
        raise ValueError("Seed must be a positive 32-bit integer.")
    if importlib.metadata.version("boltzgen") != BOLTZGEN_VERSION:
        raise RuntimeError("The protein worker requires exactly boltzgen==0.3.2.")
    report = progress or (lambda value: None)
    check_cancel = cancelled or (lambda: False)
    report({"phase": "validating", "message": "Preparing exact receptor and surface-site hotspots."})
    accessibility = assess_surface_accessibility(source)
    _json(root / "site-accessibility.json", accessibility)
    if not accessibility["eligible"]:
        raise ValueError("No open route was found for the surface-site screen. Use small-molecule design for this buried cavity, or select an exposed site.")
    _, mapping = prepare_protein_input(source, root, int(options.get("binderLength", options.get("length", 60))))
    # Download subprocess is bounded and cancellable by the same process group.
    # Model downloads use pinned HF commits, not mutable main-branch artifacts.
    # Each pipeline stage starts a fresh seeded process. Analysis changes Torch's
    # thread pool and uses multiprocessing spawn, so all launchers need main guards.
    launcher = """import os, sys
from pathlib import Path
if __name__ == '__main__':
    from pytorch_lightning import seed_everything
    seed_everything(int(os.environ['ATELIER_DESIGN_SEED']), workers=True)
    import boltzgen.cli.boltzgen as cli
    cli.main_script = Path(__file__).with_name('seeded-step.py')
    sys.argv = ['boltzgen', *sys.argv[1:]]
    cli.main()
"""
    step_launcher = """import os, sys
if __name__ == '__main__':
    from pytorch_lightning import seed_everything
    seed_everything(int(os.environ['ATELIER_DESIGN_SEED']), workers=True)
    from boltzgen.resources.main import main
    main(sys.argv[1], sys.argv[2:])
"""
    (root / "seeded-launcher.py").write_text(launcher)
    (root / "seeded-step.py").write_text(step_launcher)
    # Resolve model artifacts in a child so deadline/cancellation includes cold downloads.
    downloader = "from pathlib import Path; import json, sys; from backend.protein_design import _model_paths; Path(sys.argv[2]).write_text(json.dumps(_model_paths(sys.argv[1])))"
    model_manifest = root / "model-paths.json"
    environment = {**os.environ, "ATELIER_DESIGN_SEED": str(int(options.get("seed", 42))),
                   "PYTHONHASHSEED": str(int(options.get("seed", 42))), "OMP_NUM_THREADS": "4", "MPLBACKEND": "Agg"}
    commands = [[sys.executable, "-c", downloader, str(options.get("modelCache", "/models")), str(model_manifest)]]
    status, error = "completed", None
    log = root / "boltzgen.log"
    for phase in ("models", "design"):
        if phase == "design":
            if status != "completed":
                break
            commands.append(build_command(root, options, json.loads(model_manifest.read_text())))
        command = commands[-1]
        report({"phase": phase, "message": "Loading pinned model weights." if phase == "models" else "Generating, sequencing, refolding and filtering trial binders."})
        _json(root / "commands.json", commands)
        with log.open("ab") as handle:
            process = subprocess.Popen(command, stdout=handle, stderr=subprocess.STDOUT,
                                       env=environment, start_new_session=True)
            try:
                while process.poll() is None:
                    if check_cancel() or time.monotonic() - started >= wall:
                        status = "cancelled" if check_cancel() else "partial"
                        error = "Cancelled by user." if status == "cancelled" else "Wall-time limit reached; incomplete trial designs are not shown as completed results."
                        os.killpg(process.pid, signal.SIGTERM)
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            os.killpg(process.pid, signal.SIGKILL)
                            process.wait(timeout=3)
                        break
                    time.sleep(.5)
                if status == "completed" and process.returncode:
                    status = "partial"
                    error = f"BoltzGen {phase} exited with code {process.returncode}. See boltzgen.log."
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=3)
    candidates, warnings = parse_protein_results(source, root, mapping)
    if not candidates and status == "completed":
        status = "partial"
    if error:
        warnings.append(error)
    versions = {d.metadata["Name"]: d.version for d in importlib.metadata.distributions() if d.metadata.get("Name")}
    _json(root / "software-versions.json", versions)
    result = {"schemaVersion": 1, "status": status, "modality": "protein-binder",
              "engine": {"name": "BoltzGen", "version": BOLTZGEN_VERSION, "commit": BOLTZGEN_COMMIT,
                         "modelRevision": MODEL_REVISION, "moleculeRevision": MOLECULE_REVISION,
                         "protocol": "protein-anything", "designCheckpoint": "adherence",
                         "refoldingSamples": 1, "useKernels": False, "seededStageProcesses": True, "seed": int(options.get("seed", 42))},
              "sourceProvenance": source["provenance"], "accessibility": accessibility,
              "elapsedSeconds": time.monotonic() - started, "candidates": candidates,
              "warnings": warnings + ["One to four designs are a bounded trial, not a validated binder discovery campaign. Experimental testing is required."],
              "artifacts": [str(p.relative_to(root)) for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink()]}
    _json(root / "protein-result.json", result)
    return result
