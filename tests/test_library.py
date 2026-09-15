import gzip
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest

from backend.export import create_export
from backend.library import build_library, import_library, library_trajectory, list_library
from backend.store import Store


def digest(value):
    return hashlib.sha256(value).hexdigest()


@pytest.fixture
def measured(tmp_path):
    store = Store(tmp_path / "source")
    rid, sid = "9d73ec0b-c1a7-4cdc-8ea6-c84c0a69cfe8", "segment-one"
    store.create_run({"targetId": "1UBQ", "phase": "production", "segmentId": sid, "seed": 42}, 0, run_id=rid)
    topology = {"schemaVersion": 2, "runId": rid, "pdbId": "1UBQ", "title": "Human ubiquitin", "frames": [],
                "atoms": [{"name": "CA", "element": "C", "residue": "A:1:", "resId": "1", "resName": "MET", "chain": "A", "insertionCode": "", "modeled": False}],
                "bonds": [], "caIndices": [0], "secondary": ["C"],
                "metadata": {"coordinateUnit": "angstrom", "topologyHash": "topology-hash", "solvent": "explicit"}}
    store.set_topology(rid, topology)
    provenance = json.dumps({"runId": rid, "segmentId": sid, "software": {"OpenMM": "8.6.0"}}).encode()
    remote = f"runs/{rid}/segments/{sid}.json"
    store.save_artifact(rid, remote, provenance, kind="provenance")
    for seq in range(4):
        frame = {"runId": rid, "segmentId": sid, "frameId": f"{rid}:{sid}:{seq}", "seq": seq, "timePs": seq * .5,
                 "topologyHash": "topology-hash", "coordinateUnit": "angstrom", "provenanceId": digest(provenance),
                 "segmentProvenancePath": remote, "xyz": [[float(np.float32(seq + .123456789)), 1.2, -.33333333]], "rmsd": 0.1}
        store.add_frame(rid, frame)
        if seq in {0, 2}:
            analysis = {key: frame[key] for key in ("runId", "segmentId", "frameId", "timePs", "topologyHash", "coordinateUnit")}
            analysis.update(frameSeq=seq, analysisStatus="complete", detector={"name": "fpocket", "version": "4.2.3"},
                            analyzedAt="2026-09-11T00:00:00Z", pockets=[{"id": 17, "frameSeq": seq, "points": [[1., 2., 3.]], "radii": [3.8],
                            "residues": ["A:1:"], "detector": "fpocket 4.2.3", "persistent": True, "volume": 44.}])
            store.set_analysis(rid, seq, analysis)
    store.update_run(rid, status="completed")
    return store, rid


def test_replay_keeps_exact_coordinates_analysis_and_export(measured, tmp_path):
    source, rid = measured
    output = tmp_path / "library"
    entry = build_library(source, rid, "1UBQ", output, frame_count=4)
    fresh = Store(tmp_path / "fresh-installation")
    before = fresh.budget()["committedUsd"]
    trajectory = library_trajectory(fresh, "1UBQ", output)
    assert trajectory["runId"] == rid
    assert trajectory["status"] == "fixture"
    assert trajectory["metadata"]["starterLibrary"] is True
    assert trajectory["metadata"]["live"] is False
    assert fresh.budget()["committedUsd"] == before
    assert [frame["seq"] for frame in trajectory["frames"]] == [0, 1, 2, 3]
    assert entry["analyzedFrameCount"] == 2
    for copied in trajectory["frames"]:
        original = source.get_frame(rid, copied["seq"])
        assert np.asarray(copied["xyz"], dtype="<f4").tobytes() == np.asarray(original["xyz"], dtype="<f4").tobytes()
        assert copied.get("analysis") == original.get("analysis")
        assert copied["frameId"] == original["frameId"]
    package = create_export(fresh, rid, 2, 17, "small-molecule")
    with ZipFile(package["path"]) as archive:
        assert archive.read("coordinates.f32") == np.asarray(source.get_frame(rid, 2)["xyz"], dtype="<f4").tobytes()
        provenance = json.loads(archive.read("provenance.json"))
        assert provenance["selectedFrameSegmentProvenance"]["runId"] == rid
        assert provenance["developmentFixture"] is False
        assert json.loads(archive.read("pocket.json"))["radii"] == [3.8]
    # Repeat import is immutable and requires no new ledger entry.
    assert import_library(fresh, "1UBQ", output) == rid
    assert fresh.get_run(rid)["frameCount"] == 4
    assert len(fresh.list_runs()) == 1


def test_existing_real_run_reused_without_changing_status_or_metadata(measured, tmp_path):
    source, rid = measured
    before = source.get_run(rid)
    output = tmp_path / "library"
    build_library(source, rid, "1UBQ", output, frame_count=3)
    trajectory = library_trajectory(source, "1UBQ", output)
    assert [frame["seq"] for frame in trajectory["frames"]] == [1, 2, 3]
    after = source.get_run(rid)
    assert after["status"] == before["status"] == "completed"
    assert after["metadata"] == before["metadata"]
    assert after["phase"] == "production"
    assert after["frameCount"] == 4


def test_tampering_rejected_before_catalog_mutation(measured, tmp_path):
    source, rid = measured
    output = tmp_path / "library"
    entry = build_library(source, rid, "1UBQ", output, frame_count=4)
    (output / entry["file"]).write_bytes(b"corrupted")
    fresh = Store(tmp_path / "fresh")
    with pytest.raises(ValueError, match="checksum"):
        import_library(fresh, "1UBQ", output)
    assert fresh.list_runs() == []


def test_stitched_segments_and_mismatched_measurements_rejected(measured, tmp_path):
    source, rid = measured
    output = tmp_path / "library"
    entry = build_library(source, rid, "1UBQ", output, frame_count=4)
    path = output / entry["file"]
    pristine = json.loads(gzip.decompress(path.read_bytes()))
    for corruption, message in [("segment", "identity|continuous"), ("analysis", "analysis identity"), ("coordinate", "coordinate checksum")]:
        package = json.loads(json.dumps(pristine))
        if corruption == "segment":
            package["frames"][1]["segmentId"] = "another-run"
        elif corruption == "analysis":
            package["frames"][2]["analysis"]["frameSeq"] = 3
        else:
            package["coordinatesSha256"] = "wrong"
        raw = gzip.compress(json.dumps(package).encode(), mtime=0)
        path.write_bytes(raw)
        manifest = json.loads((output / "manifest.json").read_text())
        manifest["entries"][0]["sha256"] = digest(raw)
        (output / "manifest.json").write_text(json.dumps(manifest))
        fresh = Store(tmp_path / corruption)
        with pytest.raises(ValueError, match=message):
            import_library(fresh, "1UBQ", output)
        assert fresh.list_runs() == []


def test_packaging_is_deterministic_and_private_targets_are_excluded(measured, tmp_path):
    source, rid = measured
    output = tmp_path / "library"
    entry = build_library(source, rid, "1UBQ", output, frame_count=4)
    assert build_library(source, rid, "1UBQ", output, frame_count=4) == entry
    assert list_library(output) == [entry]
    with pytest.raises(ValueError, match="public pilot"):
        build_library(source, rid, "custom-sensitive-target", output, frame_count=4)


def test_coordinate_encoding_is_bit_exact_including_signed_zero():
    from backend.library import _decode_coordinates, _encode_coordinates

    values = np.array([[[0., -0., 1.23456789], [3.4e10, 1.e-30, -1.2e-20]],
                       [[-0., 0., -1.23456789], [3.5e10, 2.e-30, -1.3e-20]]], dtype="<f4")
    encoded = _encode_coordinates({"topology": {"atoms": [{}, {}]}, "frames": [{"xyz": xyz.tolist()} for xyz in values]})
    decoded = _decode_coordinates(encoded)
    assert np.asarray([frame["xyz"] for frame in decoded["frames"]], dtype="<f4").tobytes() == values.tobytes()


def test_interrupted_import_recovers_missing_analyses(measured, tmp_path, monkeypatch):
    source, rid = measured
    output = tmp_path / "library"
    build_library(source, rid, "1UBQ", output, frame_count=4)
    fresh = Store(tmp_path / "interrupted")
    real_set_analysis = fresh.set_analysis
    def interrupt(*args, **kwargs):
        raise RuntimeError("simulated process interruption")
    monkeypatch.setattr(fresh, "set_analysis", interrupt)
    with pytest.raises(RuntimeError, match="interruption"):
        import_library(fresh, "1UBQ", output)
    assert fresh.get_run(rid)["status"] == "importing"
    assert fresh.get_run(rid)["frameCount"] == 4
    monkeypatch.setattr(fresh, "set_analysis", real_set_analysis)
    assert import_library(fresh, "1UBQ", output) == rid
    assert fresh.get_run(rid)["status"] == "fixture"
    assert fresh.get_frame(rid, 2)["analysis"] == source.get_frame(rid, 2)["analysis"]
