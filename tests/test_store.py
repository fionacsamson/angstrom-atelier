from concurrent.futures import ThreadPoolExecutor
import json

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
