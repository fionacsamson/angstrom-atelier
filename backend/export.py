"""Export immutable measured frames, never renderer/interpolation buffers."""
from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

from .store import Store


def pdb_text(atoms: list[dict], xyz: list[list[float]], title: str) -> str:
    lines = ["REMARK   1 ANGSTROM ATELIER EXACT MEASURED CONFORMATION",
             "REMARK   2 COORDINATES IN ANGSTROMS; PDB ROUNDED TO 0.001 A",
             "REMARK   3 frame.json AND coordinates.f32 ARE THE EXACT FLOAT32 SOURCE",
             "TITLE     " + title[:70]]
    previous_chain = None
    for index, (atom, point) in enumerate(zip(atoms, xyz, strict=True), 1):
        chain = (atom.get("chain") or " ")[:1]
        if previous_chain is not None and chain != previous_chain:
            lines.append("TER")
        previous_chain = chain
        try:
            residue = int(atom["resId"])
        except ValueError as exc:
            raise ValueError("PDB export requires numeric residue IDs; canonical IDs remain in frame.json") from exc
        name = atom["name"][:4]
        atom_name = f" {name:<3}" if len(atom.get("element", "")) == 1 and len(name) < 4 else f"{name:<4}"
        lines.append(f"ATOM  {index:5d} {atom_name} {atom['resName'][:3]:>3} {chain}{residue:4d}"
                     f"{atom.get('insertionCode', '')[:1]:1}   {point[0]:8.3f}{point[1]:8.3f}{point[2]:8.3f}"
                     f"  1.00  0.00          {atom['element'][:2]:>2}  ")
    lines.extend(["TER", "END", ""])
    return "\n".join(lines)


def create_export(store: Store, run_id: str, frame_seq: int, pocket_id: int | None, modality: str):
    import numpy as np

    run = store.get_run(run_id)
    frame = store.get_frame(run_id, frame_seq)
    topology = run["topology"]
    selected = None
    if pocket_id is not None:
        selected = next((p for p in frame["pockets"] if p["id"] == pocket_id), None)
        if selected is None:
            raise KeyError("Selected pocket is not measured on this exact frame")
    fixture = topology.get("metadata", {}).get("developmentFixture", False)
    detector = selected.get("detector") if selected else topology.get("metadata", {}).get("detector")
    warning = ("DEVELOPMENT FIXTURE: recorded implicit-solvent OpenMM motion. Its void-grid overlays are "
               "heuristics, NOT fpocket, validated binding sites, pocket-discovery evidence, or live MD.") if fixture else (
               "Measured MD conformation and computational cavity analysis; binding and affinity are unvalidated.")
    coordinate_bytes = np.asarray(frame["xyz"], dtype="<f4").tobytes()
    segment_provenance, segment_bytes = None, None
    segment_path = frame.get("segmentProvenancePath", frame.get("provenancePath"))
    if segment_path:
        with store.connect() as db:
            artifact = db.execute("SELECT local_path,sha256 FROM artifacts WHERE run_id=? AND remote_path=?", (run_id, segment_path)).fetchone()
        if artifact is None:
            raise KeyError("Exact frame segment provenance has not been downloaded")
        segment_bytes = (store.root / artifact["local_path"]).read_bytes()
        digest = hashlib.sha256(segment_bytes).hexdigest()
        if digest != frame.get("provenanceId") or digest != artifact["sha256"]:
            raise ValueError("Exact frame segment provenance checksum mismatch")
        segment_provenance = json.loads(segment_bytes)
        if segment_provenance.get("runId") != run_id or segment_provenance.get("segmentId") != frame["segmentId"]:
            raise ValueError("Exact frame segment provenance identity mismatch")
    selected_configuration = run["config"] if run["config"].get("segmentId") == frame["segmentId"] else next(
        (segment["config"] for segment in run["metadata"].get("segmentHistory", [])
         if segment.get("config", {}).get("segmentId") == frame["segmentId"]), None)
    if fixture and selected_configuration is None:
        selected_configuration = run["config"]
    provenance = {
        "schemaVersion": 2, "runId": run_id, "segmentId": frame["segmentId"],
        "frameId": frame["frameId"], "frameSeq": frame_seq, "timePs": frame["timePs"],
        "coordinateUnit": "angstrom", "coordinateEncoding": "float32-le",
        "coordinateSha256": hashlib.sha256(coordinate_bytes).hexdigest(),
        "atomCount": len(topology["atoms"]), "source": topology.get("metadata", {}),
        "runConfiguration": selected_configuration, "runMetadata": run["metadata"],
        "runMetadataScope": "Whole-run catalog; may contain later segments. Selected-frame segment provenance is authoritative for this frame.",
        "selectedFrameSegmentProvenance": segment_provenance,
        "segmentProvenanceSha256": frame.get("provenanceId") if segment_provenance else None,
        "segmentProvenancePath": segment_path,
        "frameAnalysis": frame.get("analysis"), "detector": detector,
        "developmentFixture": fixture, "warning": warning,
    }
    mapping_io = io.StringIO()
    writer = csv.writer(mapping_io)
    writer.writerow(["atomIndex", "name", "element", "residue", "resName", "chain", "resId", "insertionCode", "modeled"])
    for index, atom in enumerate(topology["atoms"]):
        writer.writerow([index, *[atom.get(k, "") for k in ("name", "element", "residue", "resName", "chain", "resId", "insertionCode", "modeled")]])
    residues = ", ".join(selected["residues"]) if selected else "No site selected"
    brief = (f"# Design brief — {topology.get('title', run['targetId'])}\n\n{warning}\n\n"
             f"Requested modality: **{modality}**.\n\n"
             f"Exact source: run `{run_id}`, segment `{frame['segmentId']}`, frame {frame_seq}, {frame['timePs']} ps.\n\n"
             f"Selected site: {pocket_id if pocket_id is not None else 'none'}; lining residues: {residues}.\n\n"
             "Use coordinates.f32 or frame.json for exact stored coordinates. protein.pdb is rounded to PDB precision. "
             "pocket.json contains measured geometry and its detector provenance; glow/interpolated display geometry is excluded.\n\n"
             "This package starts downstream design exploration. It contains no generated binders, docking results, or affinity claims.\n")
    export_id = uuid.uuid4().hex
    directory = store.root / "exports"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{export_id}.zip"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("protein.pdb", pdb_text(topology["atoms"], frame["xyz"], topology.get("title", "Protein")))
        archive.writestr("coordinates.f32", coordinate_bytes)
        archive.writestr("frame.json", json.dumps(frame, indent=2, allow_nan=False))
        archive.writestr("topology.json", json.dumps(topology, indent=2, allow_nan=False))
        archive.writestr("pocket.json", json.dumps(selected, indent=2, allow_nan=False))
        archive.writestr("residue-mapping.csv", mapping_io.getvalue())
        archive.writestr("provenance.json", json.dumps(provenance, indent=2, allow_nan=False))
        if segment_bytes is not None:
            archive.writestr("segment-provenance.json", segment_bytes)
        archive.writestr("design-brief.md", brief)
    return {"exportId": export_id, "filename": f"{run['targetId']}-frame-{frame_seq}-{export_id[:8]}.zip",
            "url": f"/api/exports/{export_id}/download", "path": path}
