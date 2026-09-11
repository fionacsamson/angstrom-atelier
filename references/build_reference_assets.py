#!/usr/bin/env python3
"""Derive auditable metadata and ligand-neighborhood references; no fpocket inference.

Run using Python standard library: python3 build_reference_assets.py [asset_directory]
Inputs are unmodified, checksum-pinned PDB downloads beside this script.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import re

PINNED = {
    "3DMV": "2c4657ca069bdda66f2d06eedcd51e529e028deccd094d8c1d0f9238c62fd97f",
    "3DMX": "54a55df24a534122d0c80a99eb622c441648a5c02ee92559e9116e536474dcd2",
    "1PY2": "e7cac936fc8a3d96055e3ad0a14c035f22cc9cb8fd4b24b9119645397ceab255",
    "1UBQ": "d4a6812d8951cf6594e6a0763f089e35f5a80b62acb3c117b2c5565228a7b161",
    "1M47": "7e9fae5533e07aae7d320a524d39ac2cf9d12741666e7bbf575806809fe1bb27",
}
AA = dict(zip(
    "ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL".split(),
    "ARNDCQEGHILKMFPSTWYV"))
ALT_POLICY = "Per residue, select nonblank altloc with highest mean occupancy; ties prefer A then lexical order. Retain shared blank atoms."


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def atoms(lines):
    result = []
    for line in lines:
        if line.startswith("ENDMDL"):
            break
        if line[:6] not in ("ATOM  ", "HETATM"):
            continue
        atom = {
            "record": line[:6].strip(), "serial": int(line[6:11]),
            "name": line[12:16].strip(), "altloc": line[16].strip(),
            "resname": line[17:20].strip(), "chain": line[21].strip(),
            "resseq": int(line[22:26]), "icode": line[26].strip(),
            "xyz": tuple(float(line[i:i+8]) for i in (30, 38, 46)),
            "occupancy": float(line[54:60]), "element": line[76:78].strip(),
            "line": line,
        }
        if not atom["element"]:
            atom["element"] = re.sub(r"[^A-Za-z]", "", atom["name"])[0].upper()
        result.append(atom)
    return result


def key(atom):
    return atom["record"], atom["chain"], atom["resseq"], atom["icode"], atom["resname"]


def choose_altlocs(raw):
    by_residue = defaultdict(list)
    for atom in raw:
        by_residue[key(atom)].append(atom)
    selected, choices = [], []
    for residue, group in by_residue.items():
        labels = sorted({a["altloc"] for a in group if a["altloc"]})
        chosen = ""
        if labels:
            def rank(label):
                values = [a["occupancy"] for a in group if a["altloc"] == label]
                return (-sum(values)/len(values), label != "A", label)
            chosen = min(labels, key=rank)
            choices.append({"chain": residue[1], "resseq": residue[2], "icode": residue[3], "resname": residue[4], "selected_altloc": chosen})
        kept = [a for a in group if a["altloc"] in ("", chosen)]
        names = [a["name"] for a in kept]
        if len(names) != len(set(names)):
            raise ValueError(f"Duplicate atoms after altloc selection: {residue}")
        selected.extend(kept)
    return selected, choices


def metadata(code, lines, raw, selected, choices):
    seqres = defaultdict(list)
    residues = defaultdict(dict)
    for line in lines:
        if line.startswith("SEQRES"):
            seqres[line[11].strip()].extend(line[19:70].split())
    for atom in selected:
        if atom["record"] == "ATOM":
            residues[atom["chain"]][(atom["resseq"], atom["icode"])] = atom["resname"]
    missing = []
    for line in lines:
        if line.startswith("REMARK 465") and re.match(r"[A-Z]{3}$", line[15:18].strip()) and line[21:26].strip().lstrip("-").isdigit():
            missing.append({"chain": line[19].strip(), "resseq": int(line[21:26]), "icode": line[26].strip(), "resname": line[15:18].strip()})
    chains = []
    for chain, names in seqres.items():
        observed = residues[chain]
        numbered = sorted(k[0] for k in observed if not k[1])
        gaps = sorted(set(range(min(numbered), max(numbered)+1)) - set(numbered)) if numbered else []
        chains.append({
            "author_chain_id": chain, "deposited_residue_count": len(names),
            "observed_residue_count": len(observed),
            "deposited_sequence": "".join(AA.get(n, "X") for n in names),
            "observed_residue_ids": [f"{chain}:{n}{i}" for n,i in sorted(observed)],
            "internal_missing_residue_numbers": gaps,
            "missing_residues": [r for r in missing if r["chain"] == chain],
        })
    ligands = defaultdict(int)
    for a in selected:
        if a["record"] == "HETATM":
            ligands[(a["resname"],a["chain"],a["resseq"],a["icode"])] += 1
    return {
        "pdb_id": code,
        "title": " ".join(s[10:].strip() for s in lines if s.startswith("TITLE ")),
        "selected_model": 1,
        "chains": chains,
        "sequence_difference_records": [s.rstrip() for s in lines if s.startswith("SEQADV")],
        "disulfide_records": [s.rstrip() for s in lines if s.startswith("SSBOND")],
        "missing_atom_records": [s.rstrip() for s in lines if s.startswith("REMARK 470") and re.match(r"[A-Z]{3}$", s[15:18].strip()) and s[20:24].strip().lstrip("-").isdigit()],
        "biological_assembly_records": [s.rstrip() for s in lines if s.startswith("REMARK 350") and any(x in s for x in ("BIOMOLECULE:", "BIOLOGICAL UNIT:", "APPLY THE FOLLOWING", "BIOMT"))],
        "dbref_records": [s.rstrip() for s in lines if s.startswith("DBREF")],
        "alternate_location_policy": ALT_POLICY,
        "alternate_location_selections": choices,
        "hetero_residues_excluding_water": [{"resname":r,"author_chain_id":c,"resseq":n,"icode":i,"atom_count":count} for (r,c,n,i),count in ligands.items() if r != "HOH"],
        "raw_atom_record_count":len(raw), "selected_atom_record_count":len(selected),
    }


def reference(code, raw_path, lines, selected, ligand_name, ligand_number, output_dir):
    chain = "A"
    ligand = [a for a in selected if a["record"] == "HETATM" and a["chain"] == chain and a["resseq"] == ligand_number and a["resname"] == ligand_name and a["element"] not in ("H","D")]
    protein = [a for a in selected if a["record"] == "ATOM" and a["chain"] == chain and a["element"] not in ("H","D")]
    assert ligand and protein
    contacts = defaultdict(list)
    for atom in protein:
        distance = min(math.dist(atom["xyz"], other["xyz"]) for other in ligand)
        if distance <= 5.0:
            contacts[(atom["resseq"],atom["icode"],atom["resname"])].append({"atom_name":atom["name"],"source_atom_serial":atom["serial"],"minimum_ligand_distance_angstrom":round(distance,6)})
    output = output_dir / f"{code}_A-protein.pdb"
    records = [f"REMARK 900 DERIVED FROM {code}; PROTEIN CHAIN A ONLY; NOT SIMULATION PREPARED", "REMARK 900 LIGAND REMOVED FOR STATIC POCKET CALIBRATION; ORIGINAL COORDINATES"]
    records.extend(s for s in lines if s.startswith("SSBOND") and s[15] == chain and s[29] == chain)
    records.extend(a["line"][:16] + " " + a["line"][17:] for a in protein)
    output.write_text("\n".join(records + ["TER", "END"]) + "\n")
    return {
        "id": "t4-benzene-reference" if code == "3DMX" else "il2-frh-reference",
        "source_pdb_id":code, "source_file":raw_path.name, "source_sha256":digest(raw_path),
        "protein_author_chain_id":chain,
        "ligand":{"resname":ligand_name,"author_chain_id":chain,"resseq":ligand_number,"icode":"","heavy_atom_count":len(ligand),"centroid_angstrom":[round(sum(a["xyz"][i] for a in ligand)/len(ligand),6) for i in range(3)],"heavy_atom_coordinates_angstrom":[{"name":a["name"],"xyz":a["xyz"]} for a in ligand]},
        "protein_only_calibration_input":{"file":output.name,"sha256":digest(output),"heavy_atom_count":len(protein)},
        "contact_definition":"Protein chain A residues with at least one deposited protein heavy atom at Euclidean distance <= 5.0 angstrom from a deposited ligand heavy atom, in the same coordinate frame. No symmetry mates, other protein chains, waters, modeled missing atoms, or hydrogens.",
        "cutoff_angstrom":5.0,
        "residue_ids":[f"{chain}:{n}{i}" for n,i,r in sorted(contacts)],
        "residues":[{"author_chain_id":chain,"resseq":n,"icode":i,"resname":r,"contact_atoms":contacts[(n,i,r)]} for n,i,r in sorted(contacts)],
        "calibration_status":"reference_geometry_only_fpocket_not_run",
        "intended_gate":"Run pinned fpocket on the ligand-removed chain-A structure. Compare actual pocket-lining residue identities and alpha-sphere coordinates with this reference. Record measured overlap and ligand proximity. Threshold selection and pass/fail require scientific review; this JSON is not an fpocket output or evidence of detection success.",
        "limitations":(["Engineered C54T/C97A/L99A T4 lysozyme. Deposited residues complete; alternate locations selected deterministically."] if code == "3DMX" else ["117 of132 deposited residues are modeled in chain A; internal gaps and partial ARG81 side chain remain.","Only deposited atoms are counted, so absent side-chain atoms can omit possible contacts. Chain-A holo geometry is a static reference, not simulation-ready input."]),
    }


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=Path(__file__).resolve().parent)
    root=parser.parse_args().directory
    sources=[]; manifest=[]; sites=[]
    for code, sha in PINNED.items():
        path=root/f"{code}.pdb"
        if digest(path) != sha:
            raise ValueError(f"Checksum mismatch for {path}; do not silently replace pinned references")
        lines=path.read_text().splitlines(); raw=atoms(lines); selected,choices=choose_altlocs(raw)
        sources.append({"id":code,"kind":"experimental_structure","file":path.name,"format":"pdb","url":f"https://files.rcsb.org/download/{code}.pdb","landing_page":f"https://www.rcsb.org/structure/{code}","doi":f"https://doi.org/10.2210/pdb{code}/pdb","sha256":sha,"bytes":path.stat().st_size,"retrieved_date_utc":"2026-09-11","original_bytes_unmodified":True})
        manifest.append(metadata(code,lines,raw,selected,choices))
        if code in ("3DMX","1PY2"):
            sites.append(reference(code,path,lines,selected,"BNZ" if code=="3DMX" else "FRH",900 if code=="3DMX" else 201,root))
    write_json(root/"sources.json",{"schema_version":1,"sources":sources})
    write_json(root/"reference-manifest.json",{"schema_version":1,"method":"Parsed from pinned deposited PDB text using Python standard library. Counts distinguish SEQRES sequence from observed ATOM residues.","structures":manifest})
    write_json(root/"reference-sites.json",{"schema_version":1,"units":"angstrom","method":"Measured reference ligand neighborhoods; not pocket predictions","alternate_location_policy":ALT_POLICY,"sites":sites})
    for item in manifest:
        print(item["pdb_id"],[(c["author_chain_id"],c["observed_residue_count"],c["deposited_residue_count"],c["internal_missing_residue_numbers"]) for c in item["chains"]])
    for site in sites:
        print(site["id"],site["residue_ids"])


if __name__ == "__main__":
    main()
