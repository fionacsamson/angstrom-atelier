from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import sqlite3

import numpy as np
import pytest

from backend.store import BudgetExceeded, Store


def make_store(path):
    store = Store(path)
    run = store.create_run({"targetId": "1UBQ", "phase": "production"}, 1)
    topology = {"pdbId": "1UBQ", "title": "Test", "atoms": [
        {"name": "CA", "element": "C", "residue": "A:1:", "resId": "1", "resName": "GLY", "chain": "A", "insertionCode": ""},
        {"name": "CA", "element": "C", "residue": "B:2:A", "resId": "2", "resName": "ALA", "chain": "B", "insertionCode": "A"},
    ], "bonds": [], "caIndices": [0, 1], "secondary": ["loop", "loop"], "metadata": {"coordinateUnit": "angstrom"}}
    store.set_topology(run["runId"], topology)
    return store, run["runId"]


def frame(seq=0, segment="segment-a"):
    return {"seq": seq, "segmentId": segment, "timePs": seq * 0.5,
            "xyz": [[1.23456789, 2, 3], [9, 8, 7]], "rmsd": 0, "pockets": [], "analysisStatus": "complete"}


def test_budget_reservation_is_atomic_across_connections(tmp_path):
    Store(tmp_path)
    def reserve(_):
        try:
            Store(tmp_path).create_run({"targetId": "1UBQ", "phase": "production"}, 25)
            return True
        except BudgetExceeded:
            return False
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(reserve, range(2))) == [False, True]
    assert Store(tmp_path).budget()["committedUsd"] == 25


def test_calibration_cap_and_uncertain_launch_do_not_refund(tmp_path):
    store = Store(tmp_path)
    run = store.create_run({"targetId": "1UBQ", "phase": "calibration"}, 5)
    store.settle(run["runId"])
    with pytest.raises(BudgetExceeded):
        store.create_run({"targetId": "1UBQ", "phase": "calibration"}, 0.01)
    store.settle(run["runId"], 0)  # A later retry cannot erase an earlier charge.
    assert store.budget()["calibrationCommittedUsd"] == 5
    assert store.budget()["availableUsd"] == 35


def test_exact_frames_survive_restart_and_arrive_out_of_order(tmp_path):
    store, run_id = make_store(tmp_path)
    for seq in [2, 0, 1]:
        store.add_frame(run_id, frame(seq))
    resumed = Store(tmp_path)
    assert [f["seq"] for f in resumed.frames_after(run_id, -1, 2)] == [0, 1]
    np.testing.assert_array_equal(resumed.get_frame(run_id, 0)["xyz"], np.asarray(frame()["xyz"], dtype="<f4"))
    assert resumed.trajectory(run_id, after=1)["nextAfter"] == 2
    assert len(resumed.frames_after(run_id, 100)) == 0


def test_reject_truncation_nonfinite_and_frame_segment_collision(tmp_path):
    store, run_id = make_store(tmp_path)
    store.add_frame(run_id, frame())
    with pytest.raises(ValueError, match="collision"):
        store.add_frame(run_id, frame(segment="unrelated-run"))
    bad = frame(1)
    bad["xyz"][0][0] = float("nan")
    with pytest.raises(ValueError, match="finite"):
        store.add_frame(run_id, bad)
    artifact = store.save_artifact(run_id, "bad.bin", b"1234")
    with pytest.raises(ValueError, match="byte count"):
        store.index_frames(run_id, artifact, [frame(1)], 2)


def test_topology_units_order_and_hash_integrity(tmp_path):
    store, run_id = make_store(tmp_path)
    changed = store.get_run(run_id)["topology"]
    changed["atoms"].reverse()
    with pytest.raises(ValueError, match="immutable"):
        store.set_topology(run_id, changed)
    changed["metadata"]["coordinateUnit"] = "nanometer"
    with pytest.raises(ValueError, match="units"):
        store.set_topology(run_id, changed)
    with pytest.raises(ValueError, match="checksum"):
        store.save_artifact(run_id, "chunk.bin", b"correct", "0"*64)
    store.save_artifact(run_id, "chunk.bin", b"correct")
    with pytest.raises(ValueError, match="changed"):
        store.save_artifact(run_id, "chunk.bin", b"different")


def test_delayed_analysis_requires_exact_frame_and_is_immutable(tmp_path):
    store, run_id = make_store(tmp_path)
    with pytest.raises(KeyError):
        store.set_analysis(run_id, 0, {"pockets": []})
    value = frame()
    value.pop("pockets")
    store.add_frame(run_id, value)
    store.set_analysis(run_id, 0, {"pockets": [{"id": 4}]})
    assert store.get_frame(run_id, 0)["pockets"] == [{"id": 4}]
    with pytest.raises(ValueError, match="immutable"):
        store.set_analysis(run_id, 0, {"pockets": [{"id": 99}]})


def test_artifact_arrival_migration_preserves_unknown_history(tmp_path, monkeypatch):
    data = b"old artifact"
    with sqlite3.connect(tmp_path / "atelier.sqlite3") as db:
        db.execute("CREATE TABLE artifacts (run_id TEXT NOT NULL,remote_path TEXT NOT NULL,local_path TEXT NOT NULL,sha256 TEXT NOT NULL,kind TEXT NOT NULL,PRIMARY KEY(run_id,remote_path))")
        db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?)", ("old-run", "old.bin", "artifacts/old", hashlib.sha256(data).hexdigest(), "chunk"))
    store = Store(tmp_path)
    monkeypatch.setattr("backend.store.time.time", lambda: 1234.0)
    store.save_artifact("old-run", "old.bin", data)
    store.save_artifact("old-run", "new.bin", b"new artifact")
    # Repeated initialization is safe and never invents historical arrivals.
    store = Store(tmp_path)
    with store.connect() as db:
        arrivals = {row["remote_path"]: row["received_at"] for row in db.execute("SELECT remote_path,received_at FROM artifacts")}
    assert arrivals == {"old.bin": None, "new.bin": 1234.0}


def test_duplicate_artifact_arrival_keeps_first_timestamp(tmp_path, monkeypatch):
    store, run_id = make_store(tmp_path)
    monkeypatch.setattr("backend.store.time.time", lambda: 100.25)
    original = store.save_artifact(run_id, "chunk.bin", b"coordinates")
    monkeypatch.setattr("backend.store.time.time", lambda: 999.0)
    assert Store(tmp_path).save_artifact(run_id, "chunk.bin", b"coordinates") == original
    with store.connect() as db:
        assert db.execute("SELECT received_at FROM artifacts WHERE run_id=? AND remote_path=?", (run_id, "chunk.bin")).fetchone()["received_at"] == 100.25


def _chunk_with_arrival(store, run_id, sequences, arrival, monkeypatch):
    metadata = []
    coordinates = []
    for seq in sequences:
        item = frame(seq)
        xyz = item.pop("xyz")
        xyz[0][0] += seq  # Distinct chunks have distinct content-addressed paths.
        item.pop("pockets")
        metadata.append(item)
        coordinates.append(xyz)
    monkeypatch.setattr("backend.store.time.time", lambda: arrival)
    path = store.save_artifact(run_id, f"runs/{run_id}/chunks/{sequences[0]:06d}.bin", np.asarray(coordinates, dtype="<f4").tobytes())
    store.index_frames(run_id, path, metadata, 2)
    return path


def _analysis_with_arrival(store, run_id, seq, arrival, monkeypatch, canonical=True):
    result = {"frameSeq": seq, "pockets": [], "analysisStatus": "complete"}
    store.set_analysis(run_id, seq, result)
    monkeypatch.setattr("backend.store.time.time", lambda: arrival)
    path = f"runs/{run_id}/analysis/{seq:09d}.json" if canonical else f"unrelated/{seq}.json"
    store.save_artifact(run_id, path, json.dumps(result).encode(), kind="analysis")


def test_local_analysis_lags_use_each_frames_chunk_and_sequence_order(tmp_path, monkeypatch):
    store, run_id = make_store(tmp_path)
    _chunk_with_arrival(store, run_id, [20, 21], 100.0, monkeypatch)
    _chunk_with_arrival(store, run_id, [0, 1], 110.0, monkeypatch)
    _analysis_with_arrival(store, run_id, 20, 104.0, monkeypatch)
    _analysis_with_arrival(store, run_id, 1, 112.0, monkeypatch)
    _analysis_with_arrival(store, run_id, 0, 115.0, monkeypatch)
    assert store.local_analysis_lags(run_id) == [5.0, 2.0, 4.0]
    assert store.local_analysis_lags("different-run") == []
    # A replayed artifact cannot replace the first measured arrival.
    _analysis_with_arrival(store, run_id, 20, 500.0, monkeypatch)
    assert Store(tmp_path).local_analysis_lags(run_id) == [5.0, 2.0, 4.0]


def test_local_lags_exclude_unknown_noncanonical_and_reversed_clocks(tmp_path, monkeypatch):
    store, run_id = make_store(tmp_path)
    for seq in range(5):
        _chunk_with_arrival(store, run_id, [seq], 100.0, monkeypatch)
    _analysis_with_arrival(store, run_id, 0, 101.0, monkeypatch)
    _analysis_with_arrival(store, run_id, 1, 102.0, monkeypatch)
    _analysis_with_arrival(store, run_id, 2, 103.0, monkeypatch, canonical=False)
    _analysis_with_arrival(store, run_id, 3, 99.0, monkeypatch)
    _analysis_with_arrival(store, run_id, 4, 100.0, monkeypatch)
    with store.connect() as db:
        db.execute("UPDATE artifacts SET received_at=NULL WHERE remote_path=?", (f"runs/{run_id}/chunks/000000.bin",))
        db.execute("UPDATE artifacts SET received_at=NULL WHERE remote_path=?", (f"runs/{run_id}/analysis/000000001.json",))
    assert store.local_analysis_lags(run_id) == [0.0]


def test_reused_coordinate_content_does_not_duplicate_lag_observations(tmp_path, monkeypatch):
    store, run_id = make_store(tmp_path)
    coordinates = _chunk_with_arrival(store, run_id, [0, 1], 100.0, monkeypatch)
    monkeypatch.setattr("backend.store.time.time", lambda: 102.0)
    duplicate_path = f"runs/{run_id}/chunks/duplicate.bin"
    assert store.save_artifact(run_id, duplicate_path, coordinates.read_bytes()) == coordinates
    _analysis_with_arrival(store, run_id, 0, 105.0, monkeypatch)
    _analysis_with_arrival(store, run_id, 1, 107.0, monkeypatch)
    assert store.local_analysis_lags(run_id) == [5.0, 7.0]
    with store.connect() as db:
        db.execute("UPDATE artifacts SET received_at=NULL WHERE run_id=? AND remote_path=?", (run_id, duplicate_path))
    assert store.local_analysis_lags(run_id) == []
