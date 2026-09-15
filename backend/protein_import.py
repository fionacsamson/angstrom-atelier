"""Bounded, provenance-preserving protein imports. Importing is free; MD is separate.

The soluble, single-chain force-field path is deliberately narrower than viewing.
No structure request accepts an arbitrary URL, and no inspection invents dynamics.
"""
from __future__ import annotations

from collections import defaultdict
import copy
import hashlib
import json
import math
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

MAX_SOURCE_BYTES = 4_000_000
MAX_VIEW_ATOMS = 50_000
MAX_MD_ATOMS = 10_000
MAX_MD_RESIDUES = 600
AMINO_ACIDS = frozenset("ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL".split())
WATER = frozenset({"HOH", "WAT", "DOD"})
UNIPROT = re.compile(r"(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})(?:-\d+)?$")
PDB_ID = re.compile(r"[1-9][A-Z0-9]{3}$")
NETWORK_HOSTS = frozenset({"files.rcsb.org", "alphafold.ebi.ac.uk"})


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _allowed_url(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    return parsed.scheme == "https" and parsed.hostname in NETWORK_HOSTS and parsed.port in (None, 443) and not parsed.username and not parsed.password


class _AllowlistedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed_url(newurl):
            raise ValueError("The structure provider redirected outside its allowed domain")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url: str, limit: int = MAX_SOURCE_BYTES) -> bytes:
    if not _allowed_url(url):
        raise ValueError("Unsupported structure provider")
    import certifi
    opener = urllib.request.build_opener(_AllowlistedRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=certifi.where())))
    request = urllib.request.Request(url, headers={"User-Agent": "AngstromAtelier/1.0 (protein structure import)", "Accept": "application/json,text/plain,*/*"})
    try:
        with opener.open(request, timeout=25) as response:
            if not _allowed_url(response.geturl()):
                raise ValueError("Unsupported structure provider")
            data = response.read(limit + 1)
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ValueError("The structure provider could not be reached or this accession was not found") from exc
    if len(data) > limit:
        raise ValueError("Structure exceeds the 4 MB import limit")
    return data


def _bounded_text(value: object) -> tuple[str, bytes]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Provide a PDB or mmCIF structure file")
    data = value.encode("utf-8")
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError("Structure exceeds the 4 MB import limit")
    if "\x00" in value:
        raise ValueError("Structure must be a text PDB or mmCIF file")
    return value, data


def _residue_key(atom: dict) -> str:
    return f"{atom['chain']}:{atom['resId']}:{atom['insertionCode']}"


def _point(values: list[str]) -> list[float]:
    try:
        xyz = [float(value) for value in values]
    except (ValueError, TypeError) as exc:
        raise ValueError("An atom has invalid coordinates") from exc
    if len(xyz) != 3 or not all(math.isfinite(x) and abs(x) <= 100_000 for x in xyz):
        raise ValueError("Atom coordinates must be finite Ångströms within the import range")
    return xyz


def _number(value: str, default: float = 0.) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except ValueError:
        return default


def _parse_pdb(text: str) -> dict:
    atoms, sequence, links, titles, keywords, secondary = [], defaultdict(list), [], [], [], []
    compound = []
    model_seen = False
    for line in text.splitlines():
        line = line.ljust(80)
        if line.startswith("MODEL "):
            if model_seen:
                break
            model_seen = True
        if line.startswith("ENDMDL"):
            break
        if line.startswith("TITLE "):
            titles.append(line[10:80].strip())
        if line.startswith("COMPND"):
            compound.append(line[10:80].strip())
        if line.startswith("KEYWDS"):
            keywords.append(line[10:80].strip())
        if line.startswith("SEQRES"):
            sequence[line[11]].extend(line[19:70].split())
        if line.startswith("HELIX ") and line[19] == line[31]:
            secondary.append({"kind": "helix", "chain": line[19], "start": line[21:25].strip(), "startInsertion": line[25].strip(), "end": line[33:37].strip(), "endInsertion": line[37].strip()})
        if line.startswith("SHEET ") and line[21] == line[32]:
            secondary.append({"kind": "sheet", "chain": line[21], "start": line[22:26].strip(), "startInsertion": line[26].strip(), "end": line[33:37].strip(), "endInsertion": line[37].strip()})
        if line.startswith("SSBOND"):
            links.append({"type": "disulfide", "chain1": line[15], "resId1": line[17:21].strip(), "insertionCode1": line[21].strip(), "chain2": line[29], "resId2": line[31:35].strip(), "insertionCode2": line[35].strip()})
        if line.startswith("LINK  "):
            links.append({"type": "covalent-link", "chain1": line[21], "resId1": line[22:26].strip(), "insertionCode1": line[26].strip(), "chain2": line[51], "resId2": line[52:56].strip(), "insertionCode2": line[56].strip()})
        if not line.startswith(("ATOM  ", "HETATM")):
            continue
        name, res_name, rid = line[12:16].strip(), line[17:20].strip(), line[22:26].strip()
        if not name or not rid or not res_name:
            raise ValueError("An atom is missing its name or residue identity")
        element = line[76:78].strip().upper()
        if not element:
            # A protein atom named CA is carbon, not calcium. Heterogens are kept
            # separately and never parameterized by this inference.
            element = next((c for c in name if c.isalpha()), "C").upper()
        atoms.append({"name": name, "element": element, "chain": line[21], "resId": rid, "insertionCode": line[26].strip(), "resName": res_name, "xyz": _point([line[30:38], line[38:46], line[46:54]]), "altloc": line[16].strip(), "occupancy": _number(line[54:60], 1.), "bFactor": _number(line[60:66]), "record": line[:6].strip()})
        if len(atoms) > MAX_VIEW_ATOMS:
            raise ValueError("Structure exceeds the 50,000-atom viewing limit")
    molecules, current = {}, "1"
    for field in " ".join(compound).split(";"):
        key, separator, value = field.strip().partition(":")
        if not separator:
            continue
        value = " ".join(value.split())
        if key == "MOL_ID":
            current = value
        elif key in ("MOLECULE", "CHAIN"):
            molecules.setdefault(current, {})[key] = value
    molecule_names = {chain.strip() if chain.strip() != "NULL" else " ": molecule["MOLECULE"] for molecule in molecules.values() if molecule.get("MOLECULE") for chain in molecule.get("CHAIN", "").split(",") if chain.strip()}
    molecular_title = next((molecule["MOLECULE"] for molecule in molecules.values() if molecule.get("MOLECULE")), "")
    return {"atoms": atoms, "sequence": dict(sequence), "links": links, "secondary": secondary, "title": " ".join(titles), "molecularTitle": molecular_title, "moleculeNames": molecule_names, "keywords": " ".join(keywords), "parser": "atelier-pdb-v1"}


def _parse_cif(text: str) -> dict:
    try:
        import gemmi
    except ImportError as exc:
        raise ValueError("mmCIF import needs the pinned Gemmi dependency; rerun the application setup") from exc
    try:
        document = gemmi.cif.read_string(text)
        block = document.sole_block()
        table = block.get_mmcif_category("_atom_site.")
    except (ValueError, RuntimeError) as exc:
        raise ValueError("This is not a readable single-structure mmCIF file") from exc
    if not table:
        raise ValueError("The mmCIF file contains no atom coordinates")
    count = len(next(iter(table.values())))
    if count > MAX_VIEW_ATOMS:
        raise ValueError("Structure exceeds the 50,000-atom viewing limit")

    def cell(name, index, fallback=""):
        value = table.get(name, [fallback] * count)[index]
        return fallback if value in (None, False, "?", ".") else str(value)

    atoms, label_to_auth, entity_by_chain = [], {}, {}
    first_model = cell("pdbx_PDB_model_num", 0, "1")
    for i in range(count):
        if cell("pdbx_PDB_model_num", i, "1") != first_model:
            continue
        chain = cell("auth_asym_id", i, cell("label_asym_id", i, " "))
        label = cell("label_asym_id", i, chain)
        label_to_auth[label] = chain
        if cell("group_PDB", i, "ATOM") == "ATOM":
            entity_by_chain[chain] = cell("label_entity_id", i)
        atom = {"name": cell("auth_atom_id", i, cell("label_atom_id", i)), "resName": cell("auth_comp_id", i, cell("label_comp_id", i)), "resId": cell("auth_seq_id", i, cell("label_seq_id", i)), "chain": chain, "insertionCode": cell("pdbx_PDB_ins_code", i), "element": cell("type_symbol", i, "C").upper(), "xyz": _point([cell("Cartn_x", i), cell("Cartn_y", i), cell("Cartn_z", i)]), "altloc": cell("label_alt_id", i), "occupancy": _number(cell("occupancy", i, "1"), 1.), "bFactor": _number(cell("B_iso_or_equiv", i, "0")), "record": cell("group_PDB", i, "ATOM")}
        if not atom["name"] or not atom["resId"] or not atom["resName"]:
            raise ValueError("An mmCIF atom is missing its author residue identity")
        atoms.append(atom)
    sequence = defaultdict(list)
    entities = block.get_mmcif_category("_entity_poly_seq.")
    for i, entity in enumerate(entities.get("entity_id", [])):
        for chain, match in entity_by_chain.items():
            if entity == match:
                sequence[chain].append(str(entities["mon_id"][i]))
    entity_category = block.get_mmcif_category("_entity.")
    descriptions = {str(entity): str(entity_category["pdbx_description"][i]) for i, entity in enumerate(entity_category.get("id", [])) if entity_category.get("pdbx_description") and entity_category["pdbx_description"][i] not in (None, False)}
    molecule_names = {chain: descriptions[entity] for chain, entity in entity_by_chain.items() if entity in descriptions}
    links = []
    connections = block.get_mmcif_category("_struct_conn.")
    for i, kind in enumerate(connections.get("conn_type_id", [])):
        if not str(kind).startswith(("disulf", "covale")):
            continue
        link = {"type": "disulfide" if str(kind).startswith("disulf") else "covalent-link"}
        for partner in (1, 2):
            def cvalue(field, fallback=""):
                values = connections.get(f"ptnr{partner}_{field}")
                return str(values[i]) if values and values[i] not in (None, False) else fallback
            link[f"chain{partner}"] = cvalue("auth_asym_id", label_to_auth.get(cvalue("label_asym_id"), cvalue("label_asym_id")))
            link[f"resId{partner}"] = cvalue("auth_seq_id", cvalue("label_seq_id"))
            insertion_values = connections.get(f"pdbx_ptnr{partner}_PDB_ins_code")
            link[f"insertionCode{partner}"] = str(insertion_values[i]) if insertion_values and insertion_values[i] not in (None, False) else ""
        links.append(link)
    secondary = []
    for category_name, kind in (("_struct_conf.", "helix"), ("_struct_sheet_range.", "sheet")):
        category = block.get_mmcif_category(category_name)
        for i in range(len(category.get("id", []))):
            def annotation_cell(name, fallback=""):
                values = category.get(name)
                return str(values[i]) if values and values[i] not in (None, False) else fallback
            if kind == "helix" and not annotation_cell("conf_type_id").startswith("HELX"):
                continue
            start_chain = annotation_cell("beg_auth_asym_id", label_to_auth.get(annotation_cell("beg_label_asym_id"), annotation_cell("beg_label_asym_id")))
            end_chain = annotation_cell("end_auth_asym_id", label_to_auth.get(annotation_cell("end_label_asym_id"), annotation_cell("end_label_asym_id")))
            if start_chain != end_chain:
                continue
            secondary.append({"kind": kind, "chain": start_chain, "start": annotation_cell("beg_auth_seq_id", annotation_cell("beg_label_seq_id")), "startInsertion": annotation_cell("pdbx_beg_PDB_ins_code"), "end": annotation_cell("end_auth_seq_id", annotation_cell("end_label_seq_id")), "endInsertion": annotation_cell("pdbx_end_PDB_ins_code")})
    return {"atoms": atoms, "sequence": dict(sequence), "links": links, "secondary": secondary, "title": str(block.find_value("_struct.title") or "").strip("'\""), "molecularTitle": next(iter(molecule_names.values()), ""), "moleculeNames": molecule_names, "keywords": str(block.find_value("_struct_keywords.pdbx_keywords") or ""), "parser": f"gemmi-{gemmi.__version__}"}


def _choose_atoms(atoms: list[dict]) -> tuple[list[dict], list[dict]]:
    """Keep common atoms and one consistent residue conformer; preserve source order."""
    alternatives, selected = [], {}
    by_residue = defaultdict(list)
    for atom in atoms:
        by_residue[_residue_key(atom)].append(atom)
    for residue, entries in by_residue.items():
        weights = defaultdict(float)
        for atom in entries:
            if atom["altloc"]:
                weights[atom["altloc"]] += atom["occupancy"]
        conformer = "A" if "A" in weights else max(weights, key=lambda key: (weights[key], key)) if weights else ""
        for atom in entries:
            if atom["altloc"] not in ("", conformer):
                continue
            key = (residue, atom["name"])
            previous = selected.get(key)
            if previous is None or (not atom["altloc"] and previous["altloc"]):
                selected[key] = atom
        if weights:
            alternatives.append({"residue": residue, "selected": conformer, "available": sorted(weights)})
    ids = {id(atom) for atom in selected.values()}
    return [atom for atom in atoms if id(atom) in ids], alternatives


def _chain_summary(chain: str, atoms: list[dict], parsed: dict, source: dict, chain_count: int) -> dict:
    residues = list(dict.fromkeys((_residue_key(atom), atom["resName"]) for atom in atoms))
    observed = [name for _, name in residues]
    sequence = parsed["sequence"].get(chain) or observed
    reasons, warnings = [], []
    unsupported = sorted(set(sequence + observed) - AMINO_ACIDS)
    if unsupported:
        reasons.append("Unsupported protein residues require a custom force field or reviewed substitution: " + ", ".join(unsupported))
    if len(chain) != 1:
        reasons.append("This author chain ID cannot be represented losslessly in the current PDB simulation format")
    if any(len(atom["resId"]) > 4 or not re.fullmatch(r"-?\d+", atom["resId"]) or len(atom["insertionCode"]) > 1 for atom in atoms):
        reasons.append("Residue numbering cannot be represented losslessly in the current PDB simulation format")
    if any(len(atom["name"]) > 4 or len(atom["resName"]) > 3 or len(atom["element"]) > 2 for atom in atoms):
        reasons.append("Atom or residue names cannot be represented losslessly in the current PDB simulation format")
    if len(sequence) > MAX_MD_RESIDUES or len(atoms) > MAX_MD_ATOMS:
        reasons.append("This chain exceeds the current automatic MD limit of 600 residues or 10,000 atoms")
    if len(observed) < 3:
        reasons.append("At least three connected amino-acid residues are required for protein MD")
    if sequence != observed:
        reasons.append("The deposited sequence contains missing or mismatched residues; loop/terminus reconstruction requires review")
    residue_ids = [(atom["resId"], atom["insertionCode"]) for atom in atoms if atom["name"] == "CA"]
    if len(residue_ids) != len(observed):
        reasons.append("One or more residues lack a C-alpha atom; backbone repair requires review")
    if not parsed["sequence"].get(chain):
        warnings.append("No complete polymer sequence was supplied; terminal completeness cannot be verified")
        numeric = [int(rid) for rid, _ in residue_ids if re.fullmatch(r"-?\d+", rid)]
        if any(b - a > 1 or b < a for a, b in zip(numeric, numeric[1:])):
            reasons.append("Residue numbering has a gap or reordering without a complete sequence; review the missing region")
    # A complete sequence alone does not make an experimentally disconnected
    # backbone ready. Short missing side chains can be repaired; chain breaks cannot.
    by_residue = defaultdict(dict)
    for atom in atoms:
        by_residue[_residue_key(atom)][atom["name"]] = atom["xyz"]
    ordered = list(by_residue.values())
    if any(not {"N", "CA", "C"}.issubset(residue) for residue in ordered):
        reasons.append("One or more residues lack backbone atoms; backbone reconstruction requires review")
    if any("C" in a and "N" in b and math.dist(a["C"], b["N"]) > 2.2 for a, b in zip(ordered, ordered[1:])):
        reasons.append("The observed backbone contains a chain break; geometry or missing residues require review")
    heterogens = sorted({atom["resName"] for atom in parsed["atoms"] if atom["record"] == "HETATM" and atom["resName"] not in WATER and atom["resName"] not in AMINO_ACIDS})
    if heterogens:
        reasons.append("Non-water ligands, ions, or cofactors are present and need an explicit preparation decision: " + ", ".join(heterogens[:12]))
    for link in parsed["links"]:
        if chain not in (link["chain1"], link["chain2"]):
            continue
        if link["chain1"] != link["chain2"] or link["type"] != "disulfide":
            reasons.append("A covalent crosslink involves this chain and requires a reviewed preparation")
            break
    if "MEMBRANE" in parsed["keywords"].upper():
        reasons.append("This structure is annotated as membrane-associated; the soluble-protein protocol needs review")
    if chain_count > 1:
        warnings.append("Only this chain will be simulated; biological assembly contacts are omitted")
    if source["kind"] == "uniprot":
        warnings.append("This is an AlphaFold predicted structure; confidence scores do not establish pocket stability")
    warnings.append("Automatic preparation uses a soluble single-chain model at assumed pH 7.4; equilibration must pass before production")
    return {"id": chain, "title": parsed.get("moleculeNames", {}).get(chain, ""), "residueCount": len(sequence), "observedResidueCount": len(observed), "atomCount": len(atoms), "sequence": sequence, "sequenceSource": "deposited-polymer" if parsed["sequence"].get(chain) else "observed-residues", "suitability": {"canPrepare": not reasons, "reasons": list(dict.fromkeys(reasons)), "warnings": warnings}}


def inspect_protein(request: dict) -> dict:
    """Resolve a provider accession or inspect uploaded text, without paid compute."""
    kind = request.get("kind")
    source = {"kind": kind, "identifier": "", "url": None, "filename": ""}
    suggested_title = ""
    if kind == "pdb":
        identifier = str(request.get("identifier", "")).strip().upper()
        if not PDB_ID.fullmatch(identifier):
            raise ValueError("Enter a four-character PDB accession, such as 1UBQ")
        source.update(identifier=identifier, url=f"https://files.rcsb.org/download/{identifier}.cif", filename=f"{identifier}.cif")
        data = _fetch(source["url"])
        text = data.decode("utf-8")
    elif kind == "uniprot":
        identifier = str(request.get("identifier", "")).strip().upper()
        if not UNIPROT.fullmatch(identifier):
            raise ValueError("Enter a UniProt accession, such as P01308")
        try:
            records = json.loads(_fetch(f"https://alphafold.ebi.ac.uk/api/prediction/{identifier}", 250_000))
            if not isinstance(records, list) or not records:
                raise ValueError("No AlphaFold structure is available for this accession; upload an experimental or predicted structure")
            matches = [record for record in records if isinstance(record, dict) and record.get("uniprotAccession") == identifier]
            if len(matches) != 1:
                raise ValueError("This accession has multiple fragments or no exact AlphaFold model; upload the desired structure")
            record = matches[0]
            url = record.get("pdbUrl") or record.get("cifUrl")
            if not isinstance(url, str) or not _allowed_url(url) or urllib.parse.urlsplit(url).hostname != "alphafold.ebi.ac.uk":
                raise ValueError("The predicted structure provider returned an unsupported model URL")
            source.update(identifier=identifier, url=url, filename=url.rsplit("/", 1)[-1], prediction={key: record[key] for key in ("entryId", "latestVersion", "uniprotAccession", "uniprotStart", "uniprotEnd") if key in record})
            suggested_title = str(record.get("uniprotDescription") or identifier)
            data = _fetch(url)
            text = data.decode("utf-8")
        except (json.JSONDecodeError, UnicodeDecodeError, KeyError, TypeError) as exc:
            raise ValueError("The predicted structure provider returned an unreadable response") from exc
    elif kind == "upload":
        text, data = _bounded_text(request.get("content"))
        filename = str(request.get("filename") or "uploaded-protein.pdb").replace("\\", "/").rsplit("/", 1)[-1][:120]
        source.update(filename=filename, identifier=filename.rsplit(".", 1)[0])
    else:
        raise ValueError("Choose a PDB accession, UniProt accession, or PDB/mmCIF upload")
    text, data = _bounded_text(text)
    is_cif = text.lstrip().startswith("data_") or source["filename"].lower().endswith((".cif", ".mmcif"))
    parsed = _parse_cif(text) if is_cif else _parse_pdb(text)
    source.update(sha256=_sha(data), format="mmcif" if is_cif else "pdb")
    chosen, alternatives = _choose_atoms(parsed["atoms"])
    density = defaultdict(int)
    for atom in chosen:
        cell = tuple(math.floor(value / 3.) for value in atom["xyz"])
        density[cell] += 1
        if density[cell] > 128:
            raise ValueError("The structure has implausibly dense or overlapping atoms; inspect its coordinates before importing")
    # Modified amino acids remain visible and are flagged for reviewed MD. Pure
    # ligand/water chains do not appear in the protein chain chooser.
    protein_chains = {atom["chain"] for atom in chosen if atom["record"] == "ATOM" and atom["name"] == "CA"}
    if not protein_chains:
        raise ValueError("The first model contains no protein chain with C-alpha atoms")
    protein_atoms = [atom for atom in chosen if atom["chain"] in protein_chains and (atom["record"] == "ATOM" or atom["resName"] in AMINO_ACIDS or (atom["record"] == "HETATM" and atom["resName"] in parsed["sequence"].get(atom["chain"], [])))]
    chains = [_chain_summary(chain, [atom for atom in protein_atoms if atom["chain"] == chain], parsed, source, len(protein_chains)) for chain in sorted(protein_chains)]
    molecular_title = next((chain["title"] for chain in chains if chain["title"]), parsed.get("molecularTitle", ""))
    return {"schemaVersion": 1, "source": source, "title": (suggested_title or molecular_title or parsed["title"] or source["identifier"])[:200], "chains": chains, "provenance": {"parser": parsed["parser"], "depositionTitle": parsed["title"], "modelPolicy": "first model only", "altlocPolicy": "common atoms plus residue conformer A, otherwise highest summed occupancy", "alternativeLocations": alternatives, "coordinateUnit": "angstrom", "links": parsed["links"], "secondaryAnnotations": parsed["secondary"], "heterogens": sorted({atom["resName"] for atom in parsed["atoms"] if atom["record"] == "HETATM"})}, "_atoms": protein_atoms, "_sourceText": text}


def _pdb_bytes(atoms: list[dict], sequence: list[str], chain: str, title: str, annotations: list[dict]) -> bytes:
    if len(chain) != 1 or any(len(atom["resId"]) > 4 or len(atom["insertionCode"]) > 1 or not re.fullmatch(r"-?\d+", atom["resId"]) or len(atom["name"]) > 4 or len(atom["resName"]) > 3 or len(atom["element"]) > 2 for atom in atoms):
        return b""  # The native-coordinate preview remains available.
    pdb_title = title.encode("ascii", errors="replace").decode()
    lines = [f"TITLE     {pdb_title[:69]}", "REMARK 900 NORMALIZED FIRST MODEL; SELECTED PROTEIN CHAIN; COORDINATES IN ANGSTROMS"]
    for start in range(0, len(sequence), 13):
        lines.append(f"SEQRES {start // 13 + 1:3d} {chain} {len(sequence):4d}  {' '.join(sequence[start:start + 13])}")
    residue_names = {(atom["resId"], atom["insertionCode"]): atom["resName"] for atom in atoms}
    for annotation in annotations:
        if annotation["chain"] != chain:
            continue
        start, end = annotation["start"], annotation["end"]
        if len(start) > 4 or len(end) > 4 or len(annotation["startInsertion"]) > 1 or len(annotation["endInsertion"]) > 1:
            continue
        line = list(" " * 80)
        first_name = residue_names.get((start, annotation["startInsertion"]), "UNK")
        last_name = residue_names.get((end, annotation["endInsertion"]), "UNK")
        if annotation["kind"] == "helix":
            line[:6], line[7:10], line[11:14], line[15:18], line[19], line[21:25], line[25], line[27:30], line[31], line[33:37], line[37], line[38:40] = "HELIX ", "  1", "  1", first_name, chain, start.rjust(4), annotation["startInsertion"] or " ", last_name, chain, end.rjust(4), annotation["endInsertion"] or " ", " 1"
        else:
            line[:6], line[7:10], line[11:14], line[14:16], line[17:20], line[21], line[22:26], line[26], line[28:31], line[32], line[33:37], line[37] = "SHEET ", "  1", "  1", " 1", first_name, chain, start.rjust(4), annotation["startInsertion"] or " ", last_name, chain, end.rjust(4), annotation["endInsertion"] or " "
        lines.append("".join(line))
    for serial, atom in enumerate(atoms, 1):
        name = atom["name"]
        field = f" {name:<3}" if len(name) < 4 and len(atom["element"]) == 1 else f"{name:<4}"
        x, y, z = atom["xyz"]
        if any(value < -999.999 or value > 9999.999 for value in (x, y, z)):
            return b""
        lines.append(f"ATOM  {serial:5d} {field} {atom['resName']:>3} {chain}{atom['resId']:>4}{atom['insertionCode']:1}   {x:8.3f}{y:8.3f}{z:8.3f}{atom['occupancy']:6.2f}{atom['bFactor']:6.2f}          {atom['element']:>2}  ")
    lines.extend(["TER", "END", ""])
    return "\n".join(lines).encode("utf-8")


def _bonds(atoms: list[dict]) -> list[list[int]]:
    radii = {"C": .76, "N": .71, "O": .66, "S": 1.05, "H": .31, "P": 1.07, "SE": 1.2}
    cells, bonds = defaultdict(list), []
    width = 3.
    for i, atom in enumerate(atoms):
        point = atom["xyz"]
        key = tuple(math.floor(value / width) for value in point)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for j in cells[(key[0] + dx, key[1] + dy, key[2] + dz)]:
                        other = atoms[j]
                        limit = radii.get(atom["element"], .76) + radii.get(other["element"], .76) + .4
                        distance = math.dist(point, other["xyz"])
                        if .4 < distance < limit:
                            bonds.append([j, i])
        cells[key].append(i)
    return bonds


def build_target(inspected: dict, chain_id: str, title: str | None = None) -> tuple[dict, bytes, dict]:
    """Select one inspected chain. Call only with trusted, server-stored inspection."""
    chain = next((item for item in inspected["chains"] if item["id"] == chain_id), None)
    if chain is None:
        raise ValueError("Choose a protein chain from this inspection")
    source, provenance = copy.deepcopy(inspected["source"]), copy.deepcopy(inspected["provenance"])
    atoms = [atom for atom in inspected["_atoms"] if atom["chain"] == chain_id]
    title = " ".join(str(title or chain.get("title") or inspected["title"]).split())[:200] or "Imported protein"
    annotations = provenance.get("secondaryAnnotations", [])
    data = _pdb_bytes(atoms, chain["sequence"], chain_id, title, annotations)
    digest = _sha(data) if data else _sha(json.dumps(atoms, sort_keys=True, separators=(",", ":")).encode())
    target_id = "custom-" + digest[:16]
    suitability = copy.deepcopy(chain["suitability"])
    if not data and not any("simulation format" in reason for reason in suitability["reasons"]):
        suitability["reasons"].append("Coordinates cannot be represented losslessly in the current PDB simulation format")
    suitability["canPrepare"] = not suitability["reasons"]
    mapping = [{"sourceResidue": _residue_key(atom), "chain": chain_id, "resId": atom["resId"], "insertionCode": atom["insertionCode"], "resName": atom["resName"]} for atom in atoms if atom["name"] == "CA"]
    provenance.update(source=source, selectedChain=chain_id, residueMapping=mapping, normalizedPdbSha256=_sha(data) if data else None, normalizedCoordinatePrecisionAngstrom=.001, missingResiduePolicy="No automatic loop or terminus reconstruction for imports", removedChains=[item["id"] for item in inspected["chains"] if item["id"] != chain_id])
    target = {"id": target_id, "pdbId": source["identifier"], "title": title, "name": title, "short": source["identifier"][:20], "species": "User supplied" if source["kind"] == "upload" else "Imported structure", "role": "Personal protein", "category": "imported", "tag": "YOUR PROTEIN", "builtin": False, "chain": chain_id, "residueCount": chain["residueCount"], "residues": chain["residueCount"], "observedResidueCount": chain["observedResidueCount"], "sequence": chain["sequence"], "sequenceSource": chain["sequenceSource"], "mutations": [], "disulfides": None, "referencePdbId": None, "sourceSha256": digest, "expectedSourceSha256": digest, "originalSourceSha256": source["sha256"], "sourceKind": source["kind"], "sourceUrl": source["url"], "source": source, "suitability": suitability, "provenance": provenance, "originalResidueMapping": mapping}
    disulfide_keys = [sorted([f"{link['chain1']}:{link['resId1']}:{link['insertionCode1']}", f"{link['chain2']}:{link['resId2']}:{link['insertionCode2']}"]) for link in provenance["links"] if link["type"] == "disulfide" and link["chain1"] == link["chain2"] == chain_id]
    if disulfide_keys:
        target["disulfideResidueKeys"] = sorted(disulfide_keys)
    public_atoms = [{"name": atom["name"], "element": atom["element"], "residue": _residue_key(atom), "resName": atom["resName"], "resId": atom["resId"], "chain": atom["chain"], "insertionCode": atom["insertionCode"], "modeled": False} for atom in atoms]
    ca_indices = [i for i, atom in enumerate(atoms) if atom["name"] == "CA"]
    secondary = ["loop"] * len(ca_indices)
    residue_order = {_residue_key(atoms[index]): i for i, index in enumerate(ca_indices)}
    for annotation in annotations:
        if annotation["chain"] != chain_id:
            continue
        start = residue_order.get(f"{chain_id}:{annotation['start']}:{annotation['startInsertion']}")
        end = residue_order.get(f"{chain_id}:{annotation['end']}:{annotation['endInsertion']}")
        if start is not None and end is not None and start <= end:
            secondary[start:end + 1] = [annotation["kind"]] * (end - start + 1)
    topology_hash = _sha(json.dumps(public_atoms, sort_keys=True, separators=(",", ":")).encode())
    frame = {"seq": 0, "frameId": f"{target_id}:imported:0", "segmentId": "imported", "timePs": 0, "xyz": [list(atom["xyz"]) for atom in atoms], "rmsd": 0, "pockets": [], "analysisStatus": "not_analyzed"}
    trajectory = {"schemaVersion": 2, "pdbId": target["pdbId"], "title": title, "atoms": public_atoms, "bonds": _bonds(atoms), "caIndices": ca_indices, "secondary": secondary, "frames": [frame], "metadata": {"source": "AlphaFold predicted structure" if source["kind"] == "uniprot" else "Imported structure", "topologyHash": topology_hash, "coordinateUnit": "angstrom", "preview": True, "detector": "Not analyzed", "secondarySource": "deposited annotations; unannotated regions shown as loops", "provenance": provenance}}
    return target, data, trajectory
