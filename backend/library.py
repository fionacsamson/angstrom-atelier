"""Verified, measured starter replays shared by every installation.

Library frames retain their original run, segment and frame identifiers. The
packaged window is a subset of an actual trajectory, never a stitched animation.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
from pathlib import Path
from typing import Any

import numpy as np

from .contracts import validate_coordinates
from .store import Store, json_text

LIBRARY_ROOT = Path(__file__).resolve().parents[1] / "references" / "library"
MAX_PACKAGE_BYTES = 20_000_000
MAX_JSON_BYTES = 100_000_000
MAX_FRAMES = 400
PILOT_TARGETS = {"1UBQ", "3DMV", "1M47"}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def list_library(root: Path | None = None) -> list[dict]:
    path = (root or LIBRARY_ROOT) / "manifest.json"
    if not path.exists():
        return []
    manifest = json.loads(path.read_text())
    if manifest.get("schemaVersion") != 1:
        raise ValueError("Unsupported starter library manifest")
    entries = manifest.get("entries", [])
    if len({entry["targetId"] for entry in entries}) != len(entries):
        raise ValueError("Duplicate starter target")
    return entries


def _package(target_id: str, root: Path | None = None) -> tuple[dict, dict]:
    root = root or LIBRARY_ROOT
    entry = next((row for row in list_library(root) if row["targetId"] == target_id), None)
    if entry is None:
        raise KeyError(target_id)
    filename = entry.get("file", "")
    if not filename or Path(filename).name != filename:
        raise ValueError("Starter filename must be a basename")
    path = root / filename
    if path.stat().st_size > MAX_PACKAGE_BYTES:
        raise ValueError("Starter package exceeds size limit")
    compressed = path.read_bytes()
    if _digest(compressed) != entry.get("sha256"):
        raise ValueError("Starter package checksum mismatch")
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as archive:
        raw = archive.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("Starter JSON exceeds size limit")
    package = _decode_coordinates(json.loads(raw))
    _validate(package, entry)
    return package, entry



def _encode_coordinates(package: dict) -> dict:
    """Lossless temporal XOR + byte planes; no floating-point arithmetic/rounding."""
    frames, atoms = package["frames"], package["topology"]["atoms"]
    coordinates = np.asarray([frame["xyz"] for frame in frames], dtype="<f4")
    bits = coordinates.view("<u4").reshape(len(frames), len(atoms) * 3)
    deltas = bits.copy()
    deltas[1:] = bits[1:] ^ bits[:-1]
    planes = deltas.view(np.uint8).reshape(len(frames), len(atoms) * 3, 4).transpose(2, 0, 1).copy()
    return {**package, "frames": [{key: value for key, value in frame.items() if key != "xyz"} for frame in frames],
            "coordinateEncoding": "float32-le-xor-byteplanes-base64", "coordinatesSha256": _digest(coordinates.tobytes()),
            "coordinatesBase64": base64.b64encode(planes.tobytes()).decode("ascii")}


def _decode_coordinates(package: dict) -> dict:
    if package.get("coordinateEncoding") != "float32-le-xor-byteplanes-base64":
        raise ValueError("Unsupported starter coordinate encoding")
    frames, atoms = package["frames"], package["topology"]["atoms"]
    if not 2 <= len(frames) <= MAX_FRAMES or not 1 <= len(atoms) <= 20_000:
        raise ValueError("Starter coordinate dimensions exceed limits")
    packed = base64.b64decode(package["coordinatesBase64"], validate=True)
    if len(packed) != len(frames) * len(atoms) * 3 * 4:
        raise ValueError("Starter coordinate byte count mismatch")
    planes = np.frombuffer(packed, dtype=np.uint8).reshape(4, len(frames), len(atoms) * 3)
    deltas = planes.transpose(1, 2, 0).copy().view("<u4").reshape(len(frames), len(atoms) * 3)
    bits = np.bitwise_xor.accumulate(deltas, axis=0).astype("<u4", copy=False)
    if _digest(bits.tobytes()) != package.get("coordinatesSha256"):
        raise ValueError("Starter coordinate checksum mismatch")
    coordinates = bits.view("<f4").reshape(len(frames), len(atoms), 3)
    decoded = {key: value for key, value in package.items() if key not in {"coordinatesBase64", "coordinateEncoding"}}
    decoded["frames"] = [{**frame, "xyz": xyz.tolist()} for frame, xyz in zip(frames, coordinates, strict=True)]
    return decoded


def _validate(package: dict, entry: dict) -> None:
    target_id, run_id = package.get("targetId"), package.get("runId")
    if package.get("schemaVersion") != 1 or target_id not in PILOT_TARGETS or target_id != entry.get("targetId"):
        raise ValueError("Invalid measured starter target")
    if not isinstance(run_id, str) or run_id != entry.get("runId") or not run_id or "/" in run_id or "\\" in run_id or run_id in {".", ".."}:
        raise ValueError("Invalid starter run identity")
    topology = package["topology"]
    if topology.get("runId") != run_id or topology.get("pdbId") != target_id:
        raise ValueError("Starter topology identity mismatch")
    if topology.get("metadata", {}).get("coordinateUnit") != "angstrom":
        raise ValueError("Starter coordinates must be Angstroms")
    if topology.get("metadata", {}).get("developmentFixture") or topology.get("metadata", {}).get("solvent") != "explicit":
        raise ValueError("Only measured explicit-solvent trajectories belong in the starter library")
    if package.get("sourceRunConfiguration", {}).get("targetId") != target_id:
        raise ValueError("Starter source configuration target mismatch")
    atom_count = len(topology.get("atoms", []))
    topology_hash = topology.get("metadata", {}).get("topologyHash")
    if atom_count < 1 or not topology_hash:
        raise ValueError("Starter topology is missing atom ordering provenance")
    frames = package.get("frames", [])
    if not 2 <= len(frames) <= MAX_FRAMES or len(frames) != entry.get("frameCount"):
        raise ValueError("Starter replay requires 2 to 400 contiguous frames")
    artifacts = package.get("segmentProvenance", {})
    prior = None
    for frame in frames:
        seq, segment = frame["seq"], frame["segmentId"]
        if frame.get("runId") != run_id or frame.get("frameId") != f"{run_id}:{segment}:{seq}":
            raise ValueError("Starter frame identity mismatch")
        if frame.get("topologyHash") != topology_hash or frame.get("coordinateUnit") != "angstrom":
            raise ValueError("Starter frame topology/unit mismatch")
        if prior and (seq != prior["seq"] + 1 or segment != prior["segmentId"] or frame["timePs"] <= prior["timePs"]):
            raise ValueError("Starter replay must be one continuous, increasing segment")
        validate_coordinates(frame["xyz"], atom_count)
        raw_coords = np.asarray(frame["xyz"], dtype="<f4").tobytes()
        if _digest(raw_coords) != frame.get("libraryCoordinateSha256"):
            raise ValueError("Starter frame coordinate checksum mismatch")
        provenance_path = frame.get("segmentProvenancePath", frame.get("provenancePath"))
        provenance = artifacts.get(provenance_path)
        if not isinstance(provenance, str) or _digest(provenance.encode()) != frame.get("provenanceId"):
            raise ValueError("Starter segment provenance checksum mismatch")
        provenance_json = json.loads(provenance)
        if provenance_json.get("runId") != run_id or provenance_json.get("segmentId") != segment:
            raise ValueError("Starter segment provenance identity mismatch")
        analysis = frame.get("analysis")
        if analysis:
            for key, value in {"runId": run_id, "segmentId": segment, "frameId": frame["frameId"], "frameSeq": seq,
                               "timePs": frame["timePs"], "topologyHash": topology_hash, "coordinateUnit": "angstrom"}.items():
                if analysis.get(key) != value:
                    raise ValueError("Starter measured analysis identity mismatch")
            if analysis.get("analysisStatus") == "complete" and analysis.get("detector", {}).get("name") != "fpocket":
                raise ValueError("Starter measured overlays require fpocket provenance")
        prior = frame
    if frames[0]["seq"] != entry.get("startSeq") or frames[-1]["seq"] != entry.get("endSeq"):
        raise ValueError("Starter frame window differs from manifest")


def _same_existing_frame(existing: dict, packaged: dict) -> bool:
    # Arrival metadata may differ by installation; measured identity may not.
    keys = ("runId", "segmentId", "frameId", "seq", "timePs", "topologyHash", "provenanceId")
    return all(existing.get(key) == packaged.get(key) for key in keys) and (
        np.asarray(existing["xyz"], dtype="<f4").tobytes() == np.asarray(packaged["xyz"], dtype="<f4").tobytes()
    ) and existing.get("analysis") == packaged.get("analysis")


def _import_package(store: Store, package: dict, entry: dict) -> str:
    run_id = package["runId"]
    with store.run_lock(run_id):
        try:
            existing = store.get_run(run_id)
        except KeyError:
            existing = None
        missing, pending_analysis = [], []
        recovering = bool(existing and existing["status"] == "importing" and existing["phase"] == "fixture"
                          and existing["config"].get("starterLibrary"))
        if existing and existing["topology"] != package["topology"] and not (recovering and existing["topology"] is None):
            raise ValueError("Existing run topology differs from immutable starter source")
        for frame in package["frames"]:
            try:
                cached = store.get_frame(run_id, frame["seq"])
            except KeyError:
                missing.append(frame)
                continue
            comparison = cached
            if recovering and cached.get("analysis") is None and frame.get("analysis"):
                comparison = {**cached, "analysis": frame["analysis"]}
                pending_analysis.append(frame)
            if not _same_existing_frame(comparison, frame):
                raise ValueError("Existing measured frame differs from immutable starter source")
        if existing is None:
            source_config = package["sourceRunConfiguration"]
            config = {**source_config, "phase": "fixture", "sourcePhase": source_config.get("phase"), "starterLibrary": True}
            store.create_run(config, 0, run_id=run_id, status="importing")
        if existing is None or (recovering and existing["topology"] is None):
            store.set_topology(run_id, package["topology"])
        for remote_path, raw in package["segmentProvenance"].items():
            store.save_artifact(run_id, remote_path, raw.encode(), _digest(raw.encode()), kind="provenance")
        if missing:
            raw = np.asarray([frame["xyz"] for frame in missing], dtype="<f4").tobytes()
            checksum = _digest(raw)
            path = store.save_artifact(run_id, f"starter/{entry['sha256']}/{checksum}.f32", raw, checksum)
            metadata = [{key: value for key, value in frame.items() if key not in {"xyz", "pockets", "analysis", "libraryCoordinateSha256"}}
                        for frame in missing]
            store.index_frames(run_id, path, metadata, len(package["topology"]["atoms"]))
            for frame in missing:
                if frame.get("analysis"):
                    store.set_analysis(run_id, frame["seq"], frame["analysis"])
        for frame in pending_analysis:
            store.set_analysis(run_id, frame["seq"], frame["analysis"])
        if existing is None or recovering:
            store.update_run(run_id, status="fixture", metadata={**package.get("sourceRunMetadata", {}),
                "starterLibrary": True, "recorded": True, "live": False, "libraryWindow": _window(entry),
                "originalRunId": run_id, "sourceRunStatus": package["sourceRunStatus"],
                "sourceFrameCount": package["sourceFrameCount"]})
            store.settle(run_id, 0)
    return run_id


def _window(entry: dict) -> dict:
    return {key: entry[key] for key in ("frameCount", "startSeq", "endSeq", "startTimePs", "endTimePs", "analyzedFrameCount")}


def import_library(store: Store, target_id: str, root: Path | None = None) -> str:
    package, entry = _package(target_id, root)
    return _import_package(store, package, entry)


def library_trajectory(store: Store, target_id: str, root: Path | None = None) -> dict:
    package, entry = _package(target_id, root)
    run_id = _import_package(store, package, entry)
    return {**package["topology"], "runId": run_id, "schemaVersion": 2, "status": "fixture",
            "frames": [store.get_frame(run_id, frame["seq"]) for frame in package["frames"]],
            "frameCount": len(package["frames"]), "nextAfter": package["frames"][-1]["seq"],
            "metadata": {**package["topology"]["metadata"], "starterLibrary": True, "recorded": True, "live": False,
                         "source": "Recorded explicit-solvent OpenMM MD", "libraryWindow": _window(entry),
                         "originalRunId": run_id, "sourceFrameCount": package["sourceFrameCount"],
                         "sourceDurationPs": entry["sourceDurationPs"], "sourceRunStatus": package["sourceRunStatus"],
                         "replayNotice": "Measured trajectory excerpt. Pocket persistence is inherited from the original analysis history; this replay does not establish binding or affinity."}}


def build_library(store: Store, run_id: str, target_id: str, output: Path, frame_count: int = 400,
                  end_seq: int | None = None) -> dict:
    """Curate measured local results. This function starts no simulations."""
    run = store.get_run(run_id)
    if target_id not in PILOT_TARGETS or run["targetId"] != target_id:
        raise ValueError("Only the three public pilot structures belong in the shared starter library")
    if run["status"] != "completed" or run["phase"] not in {"production", "calibration"}:
        raise ValueError("Starter source must be a confirmed completed measured run")
    if not 2 <= frame_count <= MAX_FRAMES:
        raise ValueError("Choose 2 to 400 contiguous replay frames")
    end_seq = run["lastSeq"] if end_seq is None else end_seq
    start_seq = end_seq - frame_count + 1
    frames, provenance = [], {}
    for seq in range(start_seq, end_seq + 1):
        frame = store.get_frame(run_id, seq)
        source_path = frame.get("segmentProvenancePath", frame.get("provenancePath"))
        if not source_path:
            raise ValueError("Measured source lacks immutable segment provenance")
        if source_path not in provenance:
            with store.connect() as db:
                row = db.execute("SELECT local_path,sha256 FROM artifacts WHERE run_id=? AND remote_path=?", (run_id, source_path)).fetchone()
            if row is None:
                raise ValueError("Download the source segment provenance before packaging")
            raw = (store.root / row["local_path"]).read_bytes()
            if _digest(raw) != row["sha256"]:
                raise ValueError("Stored segment artifact checksum mismatch")
            provenance[source_path] = raw.decode()
        # Pockets are already in the complete immutable analysis; avoid duplicate geometry.
        frame.pop("pockets", None)
        frame["libraryCoordinateSha256"] = _digest(np.asarray(frame["xyz"], dtype="<f4").tobytes())
        frames.append(frame)
    analyzed = sum(frame.get("analysis", {}).get("analysisStatus") == "complete" for frame in frames)
    if not analyzed:
        raise ValueError("Wait for at least one measured fpocket analysis before packaging")
    package = {"schemaVersion": 1, "targetId": target_id, "runId": run_id, "topology": run["topology"], "frames": frames,
               "segmentProvenance": provenance, "sourceFrameCount": run["frameCount"], "sourceRunStatus": run["status"],
               "sourceRunConfiguration": run["config"],
               "sourceRunMetadata": {"segmentHistory": run["metadata"].get("segmentHistory", [])}}
    entry: dict[str, Any] = {"targetId": target_id, "title": run["topology"].get("title", target_id), "runId": run_id,
                            "file": f"{target_id}.json.gz", "frameCount": len(frames), "startSeq": start_seq, "endSeq": end_seq,
                            "startTimePs": frames[0]["timePs"], "endTimePs": frames[-1]["timePs"],
                            "sourceDurationPs": store.get_frame(run_id, run["lastSeq"])["timePs"], "analyzedFrameCount": analyzed,
                            "coordinateUnit": "angstrom", "detector": "fpocket", "solvent": "explicit",
                            "sourceUrl": run["topology"]["metadata"].get("preparedSource"),
                            "sourceSha256": run["topology"]["metadata"].get("sourceSha256"),
                            "preparationHash": run["topology"]["metadata"].get("preparationHash"),
                            "topologyHash": run["topology"]["metadata"].get("topologyHash"), "seed": run["config"].get("seed")}
    _validate(package, entry)
    compressed = gzip.compress(json_text(_encode_coordinates(package)).encode(), compresslevel=9, mtime=0)
    if len(compressed) > MAX_PACKAGE_BYTES:
        raise ValueError("Curated replay exceeds maximum package size")
    entry.update(sha256=_digest(compressed), bytes=len(compressed))
    output.mkdir(parents=True, exist_ok=True)
    entries = [row for row in list_library(output) if row["targetId"] != target_id]
    entries.append(entry)
    (output / entry["file"]).write_bytes(compressed)
    (output / "manifest.json").write_text(json.dumps({"schemaVersion": 1, "entries": sorted(entries, key=lambda row: row["targetId"])}, indent=2) + "\n")
    return entry
