"""fpocket measurements on real frames; temporal labels never imply binding affinity."""
from __future__ import annotations
import copy
import hashlib
import json
import math
import re
import subprocess
import time
from pathlib import Path
import numpy as np
from .targets import residue_key

FPOCKET_VERSION = "4.2.3"
DEFAULT_SETTINGS = {"minRadius": 3.4, "maxRadius": 6.2, "minSpheres": 15}

def pdb_for_frame(atoms: list[dict], xyz: np.ndarray) -> str:
    xyz = np.asarray(xyz, dtype=float)
    if xyz.shape != (len(atoms), 3) or not np.isfinite(xyz).all():
        raise ValueError("Coordinate count/shape or finite-value mismatch")
    lines, last_chain = [], None
    for i, (atom, (x, y, z)) in enumerate(zip(atoms, xyz), 1):
        if last_chain is not None and atom["chain"] != last_chain:
            lines.append("TER")
        last_chain = atom["chain"]
        rid = int(atom["resId"])
        if not -999 <= rid <= 9999 or len(atom["chain"]) != 1 or len(atom.get("insertionCode", "")) > 1:
            raise ValueError("Vetted PDB export identifiers are out of range")
        # Fixed atom-name fields preserve exact ordering; no fake solvent atoms.
        name = atom["name"].rjust(4) if len(atom["element"]) == 2 else (" " + atom["name"]).ljust(4)[:4]
        lines.append(f"ATOM  {i:5d} {name} {atom['resName']:>3} {atom['chain']}{rid:4d}{atom.get('insertionCode', ''):1}   "
                     f"{x:8.3f}{y:8.3f}{z:8.3f}{1.:6.2f}{0.:6.2f}          {atom['element']:>2}  ")
    return "\n".join(lines + ["TER", "END", ""])

def parse_fpocket(output_dir: Path, stem: str, modeled_residues: set[str] | None = None) -> list[dict]:
    """Read real volume from info; sphere radii from PQR (not a decorative constant)."""
    info = output_dir / f"{stem}_info.txt"
    if not info.exists():
        raise ValueError("fpocket did not produce its summary; this is a detector failure, not zero pockets")
    metrics, current = {}, None
    for line in info.read_text().splitlines():
        match = re.match(r"\s*Pocket\s+(\d+)\s*:", line)
        if match:
            current = int(match[1]); metrics[current] = {}
        elif current is not None and ":" in line:
            key, value = line.split(":", 1)
            try: metrics[current][key.strip()] = float(value.strip())
            except ValueError: continue
    result = []
    for number in sorted(metrics):
        vertices = output_dir / "pockets" / f"pocket{number}_vert.pqr"
        lining = output_dir / "pockets" / f"pocket{number}_atm.pdb"
        if not vertices.exists() or not lining.exists():
            raise ValueError(f"Incomplete fpocket geometry for pocket {number}")
        points, radii = [], []
        for line in vertices.read_text().splitlines():
            if line.startswith(("ATOM  ", "HETATM")):
                # fpocket PQR writes last five fields x, y, z, charge, radius.
                fields = line.split()
                point = [float(x) for x in fields[-5:-2]]
                radius = float(fields[-1])
                if len(point) != 3 or not all(math.isfinite(x) for x in point + [radius]) or radius <= 0:
                    raise ValueError("Nonphysical alpha-sphere geometry")
                points.append(point); radii.append(radius)
        if not points:
            raise ValueError(f"Pocket {number} has no alpha spheres")
        residues = sorted({residue_key(line[21], line[22:26], line[26]) for line in lining.read_text().splitlines()
                           if line.startswith(("ATOM  ", "HETATM"))})
        volume = metrics[number].get("Volume")
        if volume is None or not math.isfinite(volume) or volume < 0:
            raise ValueError("Missing or invalid measured pocket volume")
        result.append({"rawId": number, "center": np.mean(points, axis=0).tolist(), "volume": volume,
                       "residues": residues, "points": points, "radii": radii,
                       "label": "measured cavity", "detector": f"fpocket {FPOCKET_VERSION}",
                       "preparationSensitive": bool(set(residues) & (modeled_residues or set())),
                       "scores": metrics[number], "volumeUnit": "angstrom^3", "coordinateUnit": "angstrom"})
    return result

def detect_pockets(atoms: list[dict], xyz: np.ndarray, workdir: Path, settings: dict | None = None,
                   timeout_seconds: float = 60) -> tuple[list[dict], dict]:
    cfg = {**DEFAULT_SETTINGS, **(settings or {})}
    if set(cfg) != set(DEFAULT_SETTINGS) or not 2 <= cfg['minRadius'] < cfg['maxRadius'] <= 10 or not isinstance(cfg['minSpheres'], int) or not 3 <= cfg['minSpheres'] <= 100:
        raise ValueError("Unapproved fpocket settings")
    workdir.mkdir(parents=True, exist_ok=True)
    source = workdir / "frame.pdb"
    source.write_text(pdb_for_frame(atoms, xyz))
    command = ["fpocket", "-f", str(source), "-m", str(cfg["minRadius"]), "-M", str(cfg["maxRadius"]), "-i", str(cfg["minSpheres"])]
    started = time.perf_counter()
    run = subprocess.run(command, capture_output=True, text=True, timeout=timeout_seconds, check=False)
    if run.returncode:
        raise RuntimeError(f"fpocket failed ({run.returncode}): {run.stderr[-2000:]}")
    no_pockets = any(line.strip() == 'no pockets found' for line in run.stdout.splitlines())
    pockets = [] if no_pockets else parse_fpocket(workdir / "frame_out", "frame", {a["residue"] for a in atoms if a.get("modeled")})
    return pockets, {"name": "fpocket", "version": FPOCKET_VERSION, "settings": cfg,
                     "settingsHash": hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest(),
                     "analysisSeconds": time.perf_counter() - started,
                     "inputPdbSha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                     "inputPrecisionAngstrom": .001, "alphaSphereRadiusPrecisionAngstrom": .01, "calibrated": False,
                     "volumeMethod": "fpocket Monte Carlo estimate", "noPocketsReported": no_pockets}

class PocketTracker:
    """Deterministic overlap graph with explicit split/merge events and 2-of-3 persistence.

    One tracker belongs to one continuous trajectory. Store snapshots for recovery.
    Unobserved tracks survive two samples only; no claims about equilibrium populations.
    """
    def __init__(self, state: dict | None = None):
        state = state or {}
        self.next_id = state.get("nextId", 1)
        self.index = state.get("index", -1)
        self.tracks = copy.deepcopy(state.get("tracks", {}))
        self.baseline = copy.deepcopy(state.get("baseline", []))
        self.baseline_available = bool(state.get("baselineAvailable", False))
        self.last_frame_seq = state.get("lastFrameSeq", -1)

    def snapshot(self) -> dict:
        return {"nextId": self.next_id, "index": self.index, "tracks": self.tracks,
                "baseline": self.baseline, "baselineAvailable": self.baseline_available, "lastFrameSeq": self.last_frame_seq}

    @staticmethod
    def similarity(a: dict, b: dict) -> float | None:
        distance = float(np.linalg.norm(np.asarray(a["center"]) - b["center"]))
        ra, rb = set(a["residues"]), set(b["residues"])
        overlap = len(ra & rb) / max(1, len(ra | rb))
        return overlap - distance / 30 if distance <= 6 and overlap >= .2 else None

    def update(self, pockets: list[dict], frame_seq: int, time_ps: float) -> tuple[list[dict], list[dict]]:
        if frame_seq <= self.last_frame_seq:
            raise ValueError("Track analysis in increasing real-frame order; replay persisted results for duplicates")
        self.index += 1; self.last_frame_seq = frame_seq
        if frame_seq == 0 and abs(time_ps) < 1e-6:
            self.baseline = copy.deepcopy(pockets); self.baseline_available = True
        candidates = {key: value for key, value in self.tracks.items() if self.index - value["lastSeen"] <= 3}
        edges = []
        for i, pocket in enumerate(pockets):
            for key, track in candidates.items():
                score = self.similarity(pocket, track["pocket"])
                if score is not None: edges.append((score, i, key))
        assignments, used = {}, set()
        for _, i, key in sorted(edges, key=lambda e: (-e[0], e[1], e[2])):
            if i not in assignments and key not in used: assignments[i] = key; used.add(key)
        events, output = [], []
        children = {key: [i for _, i, k in edges if k == key] for key in candidates}
        for key, child_indices in children.items():
            if len(child_indices) > 1:
                events.append({"kind": "split", "from": [int(key)], "rawChildren": [pockets[i].get("rawId", i) for i in child_indices]})
        for i, observation in enumerate(pockets):
            parent_ids = sorted({key for _, j, key in edges if i == j})
            key = assignments.get(i)
            if key is None:
                key = str(self.next_id); self.next_id += 1
            if len(parent_ids) > 1: events.append({"kind": "merge", "from": [int(p) for p in parent_ids], "to": [int(key)]})
            previous = candidates.get(key)
            history = ([] if previous is None else previous["seenAt"]) + [self.index]
            history = [x for x in history if self.index - x < 3]
            baseline_matches = [(self.similarity(observation, b), b) for b in self.baseline]
            baseline_matches = [(s, b) for s, b in baseline_matches if s is not None]
            baseline_match = max(baseline_matches, key=lambda pair: pair[0])[1] if baseline_matches else None
            p = copy.deepcopy(observation)
            p.update({"id": int(key), "frameSeq": frame_seq, "timePs": time_ps, "persistence": len(history) / min(3, self.index + 1),
                      "persistent": len(history) >= 2, "observationsInLastThree": len(history),
                      "label": ("baseline cavity" if baseline_match is not None else "candidate opening") if self.baseline_available else "measured cavity (baseline unavailable)",
                      "persistenceBasis": "successful analyzed samples, not an equilibrium population",
                      "deltaVolume": p["volume"] - baseline_match["volume"] if baseline_match is not None else None,
                      "baselineMatch": baseline_match.get("rawId") if baseline_match else None})
            self.tracks[key] = {"pocket": p, "lastSeen": self.index, "seenAt": history}
            output.append(p)
        present = {str(p["id"]) for p in output}
        for key, track in candidates.items():
            if key not in present and track["lastSeen"] == self.index - 1:
                events.append({"kind": "disappearance", "from": [int(key)], "frameSeq": frame_seq})
        self.tracks = {k: v for k, v in self.tracks.items() if self.index - v["lastSeen"] < 3}
        for event in events: event.setdefault("frameSeq", frame_seq)
        for pocket in output: pocket["events"] = [e for e in events if pocket["id"] in e.get("from", []) + e.get("to", [])]
        return output, events

def calibrate_reference(protein_pdb: str, expected_sha256: str, ligand_xyz: list[list[float]],
                        reference_residues: list[str], workdir: Path, settings: dict | None = None,
                        timeout_seconds: float = 60) -> dict:
    """Measure detector coverage against a real holo reference with its ligand removed.

    Metrics are evidence for review; neither an overlap threshold nor fpocket's score
    is proof of affinity or proof that unbiased MD will expose this geometry.
    """
    if hashlib.sha256(protein_pdb.encode()).hexdigest() != expected_sha256:
        raise ValueError('Calibration source checksum mismatch')
    atoms, xyz = [], []
    for line in protein_pdb.splitlines():
        if not line.startswith('ATOM  '): continue
        element = line[76:78].strip()
        if not element: element = re.sub(r'[^A-Za-z]', '', line[12:16].strip())[0]
        if element.upper() == 'H': continue
        key = residue_key(line[21], line[22:26], line[26])
        atoms.append({'name':line[12:16].strip(),'element':element,'residue':key,'resName':line[17:20].strip(),
                      'chain':line[21],'resId':line[22:26].strip(),'insertionCode':line[26].strip()})
        xyz.append([float(line[30:38]),float(line[38:46]),float(line[46:54])])
    ligand = np.asarray(ligand_xyz, dtype=float)
    if not atoms or ligand.ndim != 2 or ligand.shape[1] != 3 or not len(ligand) or not np.isfinite(ligand).all():
        raise ValueError('Calibration requires measured protein and ligand heavy-atom coordinates')
    pockets, detector = detect_pockets(atoms,np.asarray(xyz),workdir,settings,timeout_seconds)
    comparisons = []
    for p in pockets:
        distances = np.linalg.norm(ligand[:,None,:]-np.asarray(p['points'])[None,:,:],axis=2)
        sphere_distance = distances-np.asarray(p['radii'])[None,:]
        expected, detected = set(reference_residues),set(p['residues'])
        comparisons.append({'rawId':p['rawId'], 'ligandAtomCoverage':float(np.mean(np.any(sphere_distance <= 0,axis=1))),
                            'minimumLigandToSphereSurfaceAngstrom':float(np.min(sphere_distance)),
                            'liningResidueJaccard':len(expected&detected)/max(1,len(expected|detected)),
                            'referenceResidueRecall':len(expected&detected)/max(1,len(expected)),
                            'volumeAngstrom3':p['volume'], 'overlappingResidues':sorted(expected&detected)})
    comparisons.sort(key=lambda x:(-x['ligandAtomCoverage'],-x['liningResidueJaccard']))
    return {'schemaVersion':2, 'sourceSha256':expected_sha256,'detector':detector,'referenceResidues':reference_residues,
            'comparisons':comparisons,'pockets':pockets,'reviewStatus':'pending',
            'limitation':'Failure to detect a compact buried reference cavity is a detector limitation. Reference ligand coverage is not affinity validation.'}
