"""Vetted experimental panel. Deposited constructs are preserved, never silently 'wild-typed'."""
from __future__ import annotations
import copy
import hashlib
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
    if len(sequence) != target["residueCount"]:
        raise ValueError("Deposited SEQRES does not match the vetted complete construct")
    return {"atomKeys": sorted(atoms), "residues": residues, "sequence": sequence,
            "removedHeterogensAndChains": [list(x) for x in sorted(removed)],
            "alternativeLocations": [list(x) for x in sorted(alternatives)],
            "altlocPolicy": "OpenMM PDBFile default first conformer; all alternatives recorded"}
