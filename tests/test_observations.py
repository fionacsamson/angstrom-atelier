from copy import deepcopy
import json

import pytest

from backend.observations import DETAILED_SITES_LIMIT, annotate_report, summarize_run_observations
from backend.store import Store


T4 = [f"A:{number}:" for number in (78, 84, 87, 88, 91, 99, 102, 103, 111, 118, 121, 153)]


def make_run(tmp_path, *, phase="production", worker_phase="production"):
    store = Store(tmp_path)
    run = store.create_run({"targetId": "3DMV", "phase": phase, "workerPhase": worker_phase,
                            "seed": 42, "segmentId": "segment-b"}, 0 if phase == "fixture" else 1, status="running")
    store.set_topology(run["runId"], {"atoms": [{"name": "CA", "residue": "A:1:", "modeled": True}],
                                    "metadata": {"coordinateUnit": "angstrom"}})
    store.update_run(run["runId"], metadata={"worker": {"durationPs": 5000}})
    return store, run["runId"]


def add_sample(store, run_id, seq, *, analysis=None, scheduled="pending", rmsd=1.0):
    store.add_frame(run_id, {"seq": seq, "segmentId": "segment-a" if seq < 100 else "segment-b",
                             "timePs": seq*0.5, "xyz": [[float(seq), 0, 0]], "rmsd": rmsd,
                             "analysisStatus": scheduled})
    if analysis is not None:
        store.set_analysis(run_id, seq, analysis)


def pocket(**changes):
    return {"id": 5, "volume": 120.0, "deltaVolume": 0.0, "residues": T4,
            "label": "baseline cavity", "persistent": False, "persistence": 0.5,
            "preparationSensitive": False, **changes}


def complete(pockets):
    return {"analysisStatus": "complete", "pockets": pockets, "detector": {"calibrated": True}}


def test_partial_replica_uses_actual_frames_and_separates_analysis_states(tmp_path):
    store, run_id = make_run(tmp_path)
    add_sample(store, run_id, 0, analysis=complete([]), rmsd=0.0)
    add_sample(store, run_id, 1, scheduled="not_sampled", rmsd=0.1)
    add_sample(store, run_id, 20, analysis=complete([pocket()]), rmsd=1.0)
    # Failed detector data must not become a successful empty sample or site.
    add_sample(store, run_id, 40, analysis={"analysisStatus": "failed", "errorType": "TimeoutExpired", "pockets": [pocket(id=999)]}, rmsd=2.0)
    add_sample(store, run_id, 60, rmsd=3.0)
    add_sample(store, run_id, 80, analysis={"analysisStatus": "unknown", "pockets": []}, rmsd=4.0)
    add_sample(store, run_id, 100, analysis=complete([pocket(volume=180.0, deltaVolume=None, residues=["A:1:"],
                                                          label="candidate opening", persistent=True, persistence=1.0, preparationSensitive=True)]), rmsd=5.0)
    result = summarize_run_observations(store, run_id)
    assert result["status"] == "running"
    assert result["coordinateFrames"] == 7
    assert result["reportedWorkerTimePs"] == 5000
    assert result["latestCoordinateTimePs"] == 50 and result["coordinateTimeRangePs"] == [0.0, 50.0]
    assert result["segmentIds"] == ["segment-a", "segment-b"]
    assert result["rmsdAngstrom"]["samples"] == 7
    assert result["rmsdAngstrom"]["mean"] == pytest.approx(15.1/7)
    analysis = result["analysis"]
    assert {key: analysis[key] for key in ("successfulFrames", "failedFrames", "pendingFrames", "unknownStatusFrames", "notScheduledFrames")} == {
        "successfulFrames": 3, "failedFrames": 1, "pendingFrames": 1, "unknownStatusFrames": 1, "notScheduledFrames": 1}
    assert analysis["expectedFrames"] == 6 and analysis["successfulSampleFraction"] == 0.5
    assert analysis["emptyFrames"] == 1 and analysis["framesWithPockets"] == 2
    assert analysis["successfulTimeRangePs"] == [0.0, 50.0]
    assert analysis["lastSuccessfulFrameSeq"] == 100
    assert analysis["failedSamples"] == [{"frameSeq": 40, "timePs": 20.0, "errorType": "TimeoutExpired"}]
    assert result["pocketObservations"] == 2 and len(result["sites"]) == 1
    assert result["persistentPocketObservations"] == result["preparationSensitivePocketObservations"] == 1
    assert result["referenceOverlapPocketObservations"] == 1
    site = result["sites"][0]
    assert site["observedSamples"] == 2 and site["observedFractionOfSuccessfulSamples"] == pytest.approx(2/3)
    assert site["volumeAngstrom3"] == {"samples": 2, "minimum": 120.0, "maximum": 180.0, "mean": 150.0, "last": 180.0}
    assert site["deltaVolumeAngstrom3"]["samples"] == 1  # Unknown delta is not zero.
    assert site["rollingSamplePersistence"]["mean"] == 0.75
    assert site["labels"] == {"baseline cavity": 1, "candidate opening": 1}
    assert site["preparationSensitiveResidues"] == ["A:1:"]
    assert site["maximumVolumeFrame"] == {"frameSeq": 100, "timePs": 50.0, "pocketId": 5}
    reference = site["referenceSites"][0]
    assert reference["sourcePdbId"] == "3DMX" and reference["ligand"]["name"] == "BNZ"
    assert reference["observedSamples"] == 1 and reference["referenceResidueRecall"]["mean"] == 1.0
    assert "not equilibrium populations" in result["interpretation"]
    json.dumps(result, allow_nan=False)


def test_report_is_read_only_and_excludes_auxiliary_counts(tmp_path, monkeypatch):
    store, run_id = make_run(tmp_path)
    add_sample(store, run_id, 20, analysis=complete([pocket()]))
    auxiliary = store.create_run({"targetId": "3DMV", "phase": "production", "workerPhase": "analysis"}, 0.1)
    data = {"runs": [{"runId": run_id}, {"runId": auxiliary["runId"]}], "productionRuns": 1}
    before = deepcopy(data)
    with store.connect() as db:
        stored = [tuple(row) for row in db.execute("SELECT * FROM frames")]
    monkeypatch.setattr(store, "get_frame", lambda *args: pytest.fail("Summary must not load coordinates"))
    result = annotate_report(store, data)
    assert data == before
    assert result["productionRuns"] == 1
    assert result["observationSummary"]["productionRowsSummarized"] == 1
    assert result["runs"][0]["observations"]["coordinateFrames"] == 1
    assert not result["runs"][1]["observations"]["eligibleForReplicaSummary"]
    assert result["runs"][1]["observations"]["coordinateTimeRangePs"] is None
    with store.connect() as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM frames")] == stored


@pytest.mark.parametrize("phase,worker_phase", [("fixture", "production"), ("calibration", "prepare"), ("calibration", "calibrate")])
def test_fixture_and_nontrajectory_allocations_cannot_supply_pocket_evidence(tmp_path, phase, worker_phase):
    store, run_id = make_run(tmp_path, phase=phase, worker_phase=worker_phase)
    add_sample(store, run_id, 0, analysis=complete([pocket()]))
    result = summarize_run_observations(store, run_id)
    assert not result["trajectoryObservationsIncluded"] and not result["eligibleForReplicaSummary"]
    assert result["coordinateFrames"] == result["pocketObservations"] == 0
    assert result["analysis"]["successfulSampleFraction"] is None
    assert result["rmsdAngstrom"]["mean"] is None


def test_measured_benchmark_remains_outside_replica_eligibility(tmp_path):
    store, run_id = make_run(tmp_path, phase="calibration")
    add_sample(store, run_id, 0, analysis=complete([]))
    result = summarize_run_observations(store, run_id)
    assert result["trajectoryObservationsIncluded"] and not result["eligibleForReplicaSummary"]
    assert result["coordinateFrames"] == result["analysis"]["emptyFrames"] == 1


def test_unknown_values_and_duplicate_site_ids_do_not_inflate_samples(tmp_path):
    store, run_id = make_run(tmp_path)
    sample = pocket(volume=None, deltaVolume=None, preparationSensitive=None, persistence=None)
    add_sample(store, run_id, 0, analysis=complete([sample, deepcopy(sample)]), rmsd=None)
    result = summarize_run_observations(store, run_id)
    assert result["pocketObservations"] == 1
    assert result["preparationSensitivityUnknownObservations"] == 1
    assert result["pocketVolumeAngstrom3"]["mean"] is None
    assert result["rmsdAngstrom"]["mean"] is None
    assert result["sites"][0]["observedFractionOfSuccessfulSamples"] == 1
    assert result["sites"][0]["rollingSamplePersistence"]["mean"] is None


def test_no_measured_frames_remain_unknown_despite_worker_duration(tmp_path):
    store, run_id = make_run(tmp_path)
    result = summarize_run_observations(store, run_id)
    assert result["reportedWorkerTimePs"] == 5000
    assert result["latestCoordinateTimePs"] is None
    assert result["analysis"]["successfulSampleFraction"] is None
    assert result["sites"] == []


def test_detailed_sites_are_bounded_and_ranked_without_truncating_aggregates(tmp_path):
    store, run_id = make_run(tmp_path)
    # Sixty tracks, deliberately inserted out of ID order, all with reference overlap.
    samples = [pocket(id=identifier, volume=float(identifier)) for identifier in range(60, 0, -1)]
    add_sample(store, run_id, 0, analysis=complete(samples))
    second = [pocket(id=identifier, volume=float(identifier), persistent=identifier >= 40,
                     preparationSensitive=identifier == 60) for identifier in range(1, 61)]
    add_sample(store, run_id, 20, analysis=complete(second))
    add_sample(store, run_id, 40, analysis=complete([pocket(id=60, volume=60.0)]))
    with store.connect() as db:
        original = [tuple(row) for row in db.execute("SELECT seq,analysis FROM frames WHERE run_id=? ORDER BY seq", (run_id,))]
    result = summarize_run_observations(store, run_id)
    assert result["totalTrackedSites"] == 60
    assert result["detailedSitesLimit"] == DETAILED_SITES_LIMIT == 50
    assert result["omittedDetailedSites"] == 10
    assert result["detailedSitesRanking"] == "observedSamples descending, persistentSamples descending, id ascending"
    # Track 60 wins on count, then persistent tracks 40–59, then ID breaks ties.
    assert [site["id"] for site in result["sites"]] == [60, *range(40, 60), *range(1, 30)]
    assert result["pocketObservations"] == result["referenceOverlapPocketObservations"] == 121
    assert result["persistentPocketObservations"] == 21
    assert result["preparationSensitivePocketObservations"] == 1
    assert result["pocketVolumeAngstrom3"]["samples"] == 121
    assert result["pocketVolumeAngstrom3"]["mean"] == pytest.approx((2*sum(range(1, 61))+60)/121)
    assert summarize_run_observations(store, run_id) == result
    with store.connect() as db:
        assert [tuple(row) for row in db.execute("SELECT seq,analysis FROM frames WHERE run_id=? ORDER BY seq", (run_id,))] == original
