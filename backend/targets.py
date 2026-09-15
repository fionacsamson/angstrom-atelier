"""Vetted experimental panel. Deposited constructs are preserved, never silently 'wild-typed'."""
from __future__ import annotations
import copy
import hashlib
import json
import re
import ssl
import urllib.request
from pathlib import Path

TARGETS = [
    {"id": "1UBQ", "pdbId": "1UBQ", "title": "Human ubiquitin", "chain": "A", "residueCount": 76,
     "role": "Compact streaming and stability control", "category": "control", "referencePdbId": None,
     "sourceSha256": "d4a6812d8951cf6594e6a0763f089e35f5a80b62acb3c117b2c5565228a7b161", "mutations": [], "disulfides": []},
    {"id": "3DMV", "pdbId": "3DMV", "title": "T4 lysozyme L99A", "chain": "A", "residueCount": 164,
     "role": "Known buried-cavity control", "category": "cavity-control", "referencePdbId": "3DMX",
     "sourceSha256": "2c4657ca069bdda66f2d06eedcd51e529e028deccd094d8c1d0f9238c62fd97f",
     "mutations": ["C54T", "C97A", "L99A"], "disulfides": [],
     "note": "Deposited cysteine-free C54T/C97A background is retained together with L99A."},
    {"id": "1M47", "pdbId": "1M47", "title": "Human interleukin-2", "chain": "A", "residueCount": 133,
     "role": "Immunology pocket-discovery challenge", "category": "immunology", "referencePdbId": "1PY2",
     "sourceSha256": "7e9fae5533e07aae7d320a524d39ac2cf9d12741666e7bbf575806809fe1bb27",
     "mutations": [], "disulfides": [[58, 105]],
     "note": "Reconstruct complete mature 1–133 sequence. Modeled termini/internal gaps and repaired side chains are preparation-sensitive."},
]
ALIASES = {"ubiquitin": "1UBQ", "t4-lysozyme": "3DMV", "il2": "1M47", "interleukin-2": "1M47"}
REFERENCE_CHECKSUMS = {"3DMX": "54a55df24a534122d0c80a99eb622c441648a5c02ee92559e9116e536474dcd2",
                       "1PY2": "e7cac936fc8a3d96055e3ad0a14c035f22cc9cb8fd4b24b9119645397ceab255"}

def get_targets() -> list[dict]:
    return copy.deepcopy(TARGETS)

def target_by_id(value: str) -> dict:
    canonical = ALIASES.get(value.lower(), value.upper())
    for target in TARGETS:
        if target["id"] == canonical:
            return copy.deepcopy(target)
    raise ValueError("Choose a vetted target: 1UBQ, 3DMV, or 1M47")

def residue_key(chain: str, residue_id: str | int, insertion: str = "") -> str:
    return f"{chain}:{str(residue_id).strip()}:{insertion.strip()}"

def resolve_target(value: str, definition: dict | None = None, source_pdb: str | None = None,
                   require_source: bool = False) -> dict:
    """Resolve the pinned panel or a validated, content-addressed imported chain.

    A custom target is passed explicitly by the local private target registry; the
    worker never resolves user-controlled URLs or reads user-supplied file paths.
    """
    if not isinstance(value, str):
        raise ValueError("Target identifier must be text")
    if not value.startswith("custom-"):
        target = target_by_id(value)
        if definition is not None:
            if any(definition.get(key) != target[key] for key in ["id", "chain", "residueCount", "sourceSha256", "mutations", "disulfides"]):
                raise ValueError("A built-in target definition cannot override its pinned construct")
        if source_pdb is not None and hashlib.sha256(source_pdb.encode()).hexdigest() != target["sourceSha256"]:
            raise ValueError("Built-in source checksum mismatch")
        return target
    if not isinstance(definition, dict) or definition.get("id") != value:
        raise ValueError("Imported targets require their exact registered target definition")
    target = copy.deepcopy(definition)
    digest = target.get("sourceSha256", "")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or value != "custom-" + digest[:16]:
        raise ValueError("Imported target identifier must match its normalized source checksum")
    if target.get("builtin") is not False or target.get("suitability", {}).get("canPrepare") is not True:
        raise ValueError("This imported structure has not passed preparation suitability checks")
    chain = target.get("chain")
    if not isinstance(chain, str) or len(chain) != 1 or not chain.isascii() or not chain.isprintable():
        raise ValueError("Automatic preparation requires one PDB-compatible chain identifier")
    count = target.get("residueCount")
    if type(count) is not int or not 3 <= count <= 1000:
        raise ValueError("Automatic preparation supports chains of 3–1000 residues")
    if not isinstance(target.get("pdbId"), str) or not isinstance(target.get("title"), str):
        raise ValueError("Imported target display metadata is missing")
    target.setdefault("mutations", [])
    target.setdefault("disulfides", None)  # Detect covalent cystine bonds from coordinates.
    if source_pdb is not None:
        if not isinstance(source_pdb, str) or not source_pdb.isascii() or len(source_pdb) > 4_000_000:
            raise ValueError("Imported preparation source must be bounded ASCII PDB text")
        if hashlib.sha256(source_pdb.encode()).hexdigest() != digest:
            raise ValueError("Imported source checksum mismatch")
    elif require_source:
        raise ValueError("Imported preparation requires immutable normalized PDB source bytes")
    return target

def target_definition_hash(target: dict) -> str:
    return hashlib.sha256(json.dumps(target, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

def source_bytes(target: dict, cache: Path) -> bytes:
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{target['pdbId']}.pdb"
    if path.exists():
        data = path.read_bytes()
    else:
        deposited = Path(__file__).resolve().parents[1] / 'references' / path.name
        if deposited.exists():
            data = deposited.read_bytes()
        else:
            import certifi
            context = ssl.create_default_context(cafile=certifi.where())
            with urllib.request.urlopen(f"https://files.rcsb.org/download/{target['pdbId']}.pdb", timeout=45, context=context) as response:
                data = response.read(4_000_001)
        if len(data) > 4_000_000:
            raise ValueError("Unexpected source size")
    digest = hashlib.sha256(data).hexdigest()
    if digest != target["sourceSha256"]:
        raise ValueError(f"Source checksum changed for {target['pdbId']}; inspect the new deposition before updating the pin")
    if not path.exists():
        path.write_bytes(data)
    return data

def source_record(text: str, target: dict) -> dict:
    """Source atom keys include insertion codes; altloc choice is recorded separately."""
    atoms, residues, removed, alternatives, sequence = set(), {}, set(), set(), []
    for line in text.splitlines():
        if line.startswith("ENDMDL"):
            break  # All preparation and preview coordinates use the first model.
        if line.startswith("SEQRES") and line[11:12] == target["chain"]:
            sequence.extend(line[19:70].split())
        if line.startswith(("ATOM  ", "HETATM")):
            chain, rid, ins, name = line[21:22], line[22:26].strip(), line[26:27].strip(), line[12:16].strip()
            if chain != target["chain"] or line.startswith("HETATM"):
                removed.add((chain, rid, ins, line[17:20].strip()))
                continue
            key = residue_key(chain, rid, ins)
            atoms.add(f"{key}/{name}")
            residues[key] = line[17:20].strip()
            if line[16:17].strip():
                alternatives.add((key, name, line[16:17]))
    sequence_source = "SEQRES"
    if not sequence and target.get("builtin") is False:
        sequence = list(residues.values())
        sequence_source = "observed ATOM residues; full biological sequence is not asserted"
    if len(sequence) != target["residueCount"]:
        raise ValueError("Deposited SEQRES does not match the vetted complete construct")
    if target.get("builtin") is False:
        if len(residues) != target["residueCount"] or list(residues.values()) != sequence:
            raise ValueError("Imported structures with missing sequence residues need preparation review")
        expected = target.get("sequence")
        if isinstance(expected, list) and expected != sequence:
            raise ValueError("Imported sequence differs from its registered definition")
    return {"atomKeys": sorted(atoms), "residues": residues, "residueOrder": list(residues), "sequence": sequence,
            "sequenceSource": sequence_source,
            "removedHeterogensAndChains": [list(x) for x in sorted(removed)],
            "alternativeLocations": [list(x) for x in sorted(alternatives)],
            "altlocPolicy": "OpenMM PDBFile default first conformer; all alternatives recorded"}
