import hashlib
import json
from zipfile import ZipFile

import numpy as np
import pytest

from backend.export import create_export
from backend.store import Store


def test_export_preserves_exact_stored_coordinates_and_residue_mapping(tmp_path):
    store = Store(tmp_path)
    run_id = store.create_run({"targetId": "1UBQ", "phase": "fixture"}, 0)["runId"]
    atom = {"name": "CA", "element": "C", "residue": "A:24:B", "resName": "GLY", "resId": "24", "chain": "A", "insertionCode": "B"}
    topology = {"title": "Example", "atoms": [atom], "metadata": {"developmentFixture": True, "detector": "legacy-void-grid-heuristic"}}
    store.set_topology(run_id, topology)
    frame = {"seq": 2, "segmentId": "seg", "timePs": 1, "xyz": [[1.23456789, 2, 3]], "rmsd": 0,
             "pockets": [{"id": 7, "detector": "legacy-void-grid-heuristic", "residues": ["A:24:B"], "points": [[1, 2, 3]], "radii": [1], "volume": 12}],
             "analysisStatus": "heuristic"}
    store.add_frame(run_id, frame)
    result = create_export(store, run_id, 2, 7, "fragment")
    with ZipFile(result["path"]) as archive:
        coordinates = archive.read("coordinates.f32")
        exact = json.loads(archive.read("frame.json"))
        np.testing.assert_array_equal(np.frombuffer(coordinates, dtype="<f4").reshape(1, 3), exact["xyz"])
        assert coordinates == np.asarray(frame["xyz"], dtype="<f4").tobytes()
        assert "A:24:B" in archive.read("residue-mapping.csv").decode()
        provenance = json.loads(archive.read("provenance.json"))
        assert provenance["coordinateSha256"] == hashlib.sha256(coordinates).hexdigest()
        assert provenance["developmentFixture"] is True
        assert "NOT fpocket" in archive.read("design-brief.md").decode()
        assert "24B" in archive.read("protein.pdb").decode()
    with pytest.raises(KeyError):
        create_export(store, run_id, 2, 99, "fragment")
    with pytest.raises(KeyError):
        create_export(store, run_id, 200, 7, "fragment")


def test_export_uses_selected_segment_runtime_and_verifies_its_checksum(tmp_path):
    store = Store(tmp_path)
    run_id = store.create_run({"targetId": "1UBQ", "phase": "production", "segmentId": "new", "seed": 43}, 1)["runId"]
    atom = {"name": "CA", "element": "C", "residue": "A:1:", "resName": "GLY", "resId": "1", "chain": "A", "insertionCode": ""}
    store.set_topology(run_id, {"title": "Example", "atoms": [atom], "metadata": {}})
    provenance_path = f"runs/{run_id}/segments/old.json"
    segment = {"runId": run_id, "segmentId": "old", "gpu": "L4", "software": {"OpenMM": "8.6.0"}}
    raw = json.dumps(segment, sort_keys=True).encode()
    digest = hashlib.sha256(raw).hexdigest()
    artifact = store.save_artifact(run_id, provenance_path, raw, digest, kind="segment-provenance")
    store.update_run(run_id, metadata={"worker": {"runtime": {"gpu": "different-later-device"}},
                                      "segmentHistory": [{"config": {"segmentId": "old", "seed": 42}}]})
    store.add_frame(run_id, {"seq": 0, "segmentId": "old", "timePs": 0, "xyz": [[1, 2, 3]], "pockets": [],
                             "segmentProvenancePath": provenance_path, "provenanceId": digest})
    result = create_export(store, run_id, 0, None, "fragment")
    with ZipFile(result["path"]) as archive:
        exported = json.loads(archive.read("provenance.json"))
        assert exported["selectedFrameSegmentProvenance"] == segment
        assert exported["segmentProvenanceSha256"] == digest
        assert exported["runConfiguration"]["seed"] == 42
        assert archive.read("segment-provenance.json") == raw
    artifact.write_bytes(b"changed after ingestion")
    with pytest.raises(ValueError, match="provenance checksum"):
        create_export(store, run_id, 0, None, "fragment")
