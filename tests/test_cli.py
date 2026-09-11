import hashlib
import io
import json
from pathlib import Path
import subprocess

import numpy as np
import pytest

from backend.cli import (campaign_lock, calibration_input, invocation_config, main, preparation_checks, read_config, recover_run, report_data,
                         review_preparation, update_config, write_json, write_report)
from backend.store import Store, BudgetExceeded


def preparation_bundle(root):
    from backend.simulation import PROTOCOL, json_bytes
    from backend.targets import target_by_id
    target = target_by_id("1UBQ")
    root.mkdir(parents=True, exist_ok=True)
    xyz = np.column_stack([np.arange(76)*1.45, np.zeros(76), np.zeros(76)])
    initial = io.BytesIO()
    np.save(initial, xyz, allow_pickle=False)
    (root/"initial-positions.npy").write_bytes(initial.getvalue())
    np.save(root/"reference.npy", xyz, allow_pickle=False)
    topology = {"atoms": [{"name": "CA", "resId": str(i+1)} for i in range(76)], "caIndices": list(range(76)),
                "bonds": [[i, i+1] for i in range(75)]}
    write_json(root/"topology.json", topology)
    diagnostics = []
    time_ps = 0
    for stage in PROTOCOL["stages"]:
        count = 100 if stage["name"] == "unrestrained-npt" else 1
        for _ in range(count):
            time_ps += stage["durationPs"]/count
            diagnostics.append({"stage": stage["name"], "timePs": time_ps, "potentialEnergyKjMol": -100,
                                "temperatureK": 300, "volumeNm3": 200, "minProteinBondAngstrom": 1.2, "maxProteinBondAngstrom": 2.1})
    manifest = {"targetId": "1UBQ", "protocol": PROTOCOL, "seed": 42, "sourceSha256": target["sourceSha256"],
                "software": {"test": True}, "proteinSystemIndices": list(range(76)),
                "initialPositionsSha256": hashlib.sha256(initial.getvalue()).hexdigest(),
                "complete": True, "minimizationComplete": True, "stageIndex": 7, "stageSteps": 0,
                "diagnostics": diagnostics, "modeledResidues": []}
    keys = ["targetId", "protocol", "seed", "sourceSha256", "software", "proteinSystemIndices", "initialPositionsSha256"]
    manifest["preparationHash"] = hashlib.sha256(json_bytes({key: manifest[key] for key in keys})).hexdigest()
    path = root/"preparation.json"
    write_json(path, manifest)
    return path


def test_budget_attestation_is_explicit_atomic_and_preserves_prior_config(tmp_path):
    update_config(tmp_path, {"modalDeployed": True})
    assert main(["--data-dir", str(tmp_path), "budget", "--hourly-rate", "1.25"]) == 2
    assert "budgetConfirmedAt" not in read_config(tmp_path)
    assert main(["--data-dir", str(tmp_path), "budget", "--confirm-workspace-cap", "50", "--hourly-rate", "1.25"]) == 0
    config = read_config(tmp_path)
    assert config["modalDeployed"] is True
    assert config["workspaceBudgetUsd"] == 50 and config["hourlyRateUsd"] == 1.25
    assert config["budgetConfirmedAt"]


def test_failed_deployment_never_records_success(tmp_path, monkeypatch):
    from backend.bridge import ModalBridge
    monkeypatch.setattr(ModalBridge, "health", lambda self: {"modalConfigured": True, "budgetConfirmed": True})
    def fail(*args, **kwargs):
        assert args[0][-3:] == ["deploy", "-m", "backend.modal_app"]
        raise subprocess.CalledProcessError(1, "modal deploy")
    monkeypatch.setattr(subprocess, "run", fail)
    assert main(["--data-dir", str(tmp_path), "deploy"]) == 2
    assert not read_config(tmp_path).get("modalDeployed")


def test_preparation_review_checks_hash_schedule_geometry_and_records_scope(tmp_path):
    path = preparation_bundle(tmp_path/"prep")
    review = review_preparation(tmp_path, path)
    assert review["decision"] == "approved"
    assert review["reviewer"] == "protocol-checks"
    assert "do not prove" in review["limitation"]
    assert read_config(tmp_path)["approvedPreparations"]["1UBQ"]["preparationHash"] == review["hash"]
    data = json.loads(path.read_text())
    data["diagnostics"][-1]["maxProteinBondAngstrom"] = 4.0
    write_json(path, data)
    assert preparation_checks(path)["decision"] == "rejected"
    with pytest.raises(ValueError):
        review_preparation(tmp_path, path)
    assert "1UBQ" not in read_config(tmp_path)["approvedPreparations"]
    data["complete"] = False
    write_json(path, data)
    assert any("incomplete" in f for f in preparation_checks(path)["failures"])


def test_preparation_review_rejects_changed_initial_coordinates(tmp_path):
    path = preparation_bundle(tmp_path/"prep")
    (path.parent/"initial-positions.npy").write_bytes(b"wrong")
    assert any("checksum" in reason for reason in preparation_checks(path)["failures"])


def test_continuation_preserves_trajectory_and_charges_new_bounded_invocation(tmp_path):
    store = Store(tmp_path)
    first = invocation_config("1UBQ", 42, "production", 1800, 5, 1.25)
    run = store.create_run(first, first["reservationUsd"])
    store.update_run(run["runId"], status="paused_deadline", call_id="fc-first", metadata={"worker": {"durationPs": 1000}, "firstFrameLatencySeconds": 12})
    store.settle(run["runId"])
    second = invocation_config("1UBQ", 42, "production", 1800, 4, 1.25, nextSeq=2001)
    continued = store.reserve_continuation(run["runId"], second, second["reservationUsd"])
    assert continued["runId"] == run["runId"]
    assert continued["config"]["segmentId"] != first["segmentId"]
    assert continued["metadata"]["segmentHistory"][0]["callId"] == "fc-first"
    assert continued["metadata"]["segmentHistory"][0]["metrics"]["firstFrameLatencySeconds"] == 12
    assert store.budget()["committedUsd"] == 1.25
    with pytest.raises(ValueError, match="confirmed"):
        store.reserve_continuation(run["runId"], first, 1)


def test_reports_never_count_fixture_or_invent_gpu_measurements(tmp_path):
    store = Store(tmp_path)
    fixture = store.create_run({"targetId": "1UBQ", "phase": "fixture"}, 0)
    store.update_run(fixture["runId"], status="fixture", metadata={"worker": {"durationPs": 100000, "nsPerDay": 999}})
    report = report_data(store)
    assert report["totalProductionNs"] == 0 and report["runs"] == []
    assert report["startupMedianSeconds"] is None
    assert report["throughputMedianNsPerDay"] is None
    output = tmp_path/"report.md"
    write_report(store, output)
    assert "No paid jobs recorded" in output.read_text()
    assert output.with_suffix(".json").is_file()


def test_deadline_and_budget_input_bounds():
    with pytest.raises(ValueError):
        invocation_config("1UBQ", 42, "production", 1801, 5, 1.25)
    with pytest.raises(ValueError):
        invocation_config("1UBQ", 42, "production", 1800, 51, 1.25)


def test_campaign_coordinator_lock_rejects_second_owner_and_releases(tmp_path):
    with campaign_lock(tmp_path):
        with pytest.raises(ValueError, match="Another campaign"):
            with campaign_lock(tmp_path):
                raise AssertionError("must not acquire twice")
    with campaign_lock(tmp_path):
        pass


def test_calibration_uses_vetted_ligand_instead_of_larger_additive(tmp_path, monkeypatch):
    from backend import targets
    def atom(serial, residue, resid, x, element="C", name="C1", record="HETATM"):
        return f"{record:<6}{serial:5d} {name:<4} {residue:>3} A{resid:4d}    {x:8.3f}{0:8.3f}{0:8.3f}  1.00  0.00          {element:>2}  "
    lines = [atom(1, "ALA", 99, 4.8, name="CA", record="ATOM")]
    lines += [atom(i+10, "BNZ", 900, float(i)/10) for i in range(6)]
    lines += [atom(i+20, "HED", 901, 100+float(i)) for i in range(8)]
    lines += [atom(i+30, "HED", 902, 200+float(i)) for i in range(8)]
    monkeypatch.setattr(targets, "source_bytes", lambda *args: ("\n".join(lines)+"\n").encode())
    spec = calibration_input("3DMX", tmp_path)
    assert spec["ligandIdentity"] == ["BNZ", "A", "900"]
    assert len(spec["ligandXyz"]) == 6
    assert spec["referenceResidues"] == ["A:99:"]
    assert spec["referenceResidueCutoffAngstrom"] == 5


def test_auxiliary_analysis_allocations_are_not_production_replicas(tmp_path):
    store = Store(tmp_path)
    run = store.create_run(invocation_config("1UBQ", 42, "production", 120, 5, 1.25,
                                            workerPhase="analysis", parentRunId="parent"), 1.25/30)
    store.update_run(run["runId"], status="completed", metadata={"worker": {"analyzedFrames": 100, "status": "completed"}})
    data = report_data(store)
    assert data["productionRuns"] == 0
    assert data["completedInitialReplicas"] == 0
    assert data["totalProductionNs"] == 0


def test_stricter_provider_budget_is_accepted_but_not_above_authorized_cap(tmp_path):
    from backend.bridge import ModalBridge
    assert main(["--data-dir", str(tmp_path), "budget", "--confirm-workspace-cap", "40", "--hourly-rate", "1.25"]) == 0
    assert read_config(tmp_path)["workspaceBudgetUsd"] == 40
    assert ModalBridge(Store(tmp_path)).health()["budgetConfirmed"] is True
    assert main(["--data-dir", str(tmp_path), "budget", "--confirm-workspace-cap", "51", "--hourly-rate", "1.25"]) == 2
    assert read_config(tmp_path)["workspaceBudgetUsd"] == 40


def test_old_reconciliation_snapshot_cannot_overwrite_new_segment(tmp_path, monkeypatch):
    from backend.bridge import ModalBridge
    store = Store(tmp_path)
    first = invocation_config("1UBQ", 42, "production", 120, 5, 1.25)
    run = store.create_run(first, first["reservationUsd"])
    store.update_run(run["runId"], status="paused_deadline")
    previous = store.get_run(run["runId"])
    second = invocation_config("1UBQ", 42, "production", 120, 5, 1.25)
    store.reserve_continuation(run["runId"], second, second["reservationUsd"])
    bridge = ModalBridge(store)
    def stale(_):
        raise AssertionError("A stale segment must not reconcile")
    monkeypatch.setattr(bridge, "_reconcile_locked", stale)
    bridge.reconcile(previous)
    assert store.get_run(run["runId"])["status"] == "queued"


def test_campaign_membership_persisted_before_cloud_spawn(tmp_path):
    from backend.cli import submit_production
    store = Store(tmp_path)
    events = []
    class Bridge:
        def health(self):
            return {"modalConfigured": True, "deployed": True, "budgetConfirmed": True, "approvedTargetIds": ["1UBQ"]}
        def config(self):
            return {"hourlyRateUsd": 1.25}
        def launch_configuration(self, target):
            return {"hourlyRateUsd": 1.25}
        def launch(self, run):
            assert events == ["reserved"]
            assert read_config(tmp_path)["runId"] == run["runId"]
            events.append("spawn")
            raise TimeoutError("ambiguous response")
    def remember(run):
        assert store.get_run(run["runId"])["callId"] is None
        update_config(tmp_path, {"runId": run["runId"]})
        events.append("reserved")
    with pytest.raises(TimeoutError):
        submit_production(store, Bridge(), "1UBQ", wait=False, campaign_context={"campaignId": "campaign", "campaignKey": "1UBQ:42"}, on_reserved=remember)
    assert events == ["reserved", "spawn"]
    assert len(store.list_runs()) == 1
    assert store.list_runs()[0]["status"] == "needs_attention"


def recovery_fixture(tmp_path, monkeypatch, *, call_id=None, marker=None, result=None):
    import modal
    store = Store(tmp_path)
    cfg = invocation_config("1UBQ", 42, "production", 120, 5, 1.25)
    cfg["deadlineUtc"] = "2000-01-01T00:00:00+00:00"
    run = store.create_run(cfg, cfg["reservationUsd"], status="needs_attention")
    if call_id:
        store.update_run(run["runId"], call_id=call_id)
    calls = []
    monkeypatch.setattr(modal.Volume, "from_name", lambda name: name)
    class ExistingCall:
        def get(self, timeout):
            assert timeout == 0
            calls.append("get")
            return {"runId": run["runId"], "segmentId": cfg["segmentId"], **result}
    monkeypatch.setattr(modal.FunctionCall, "from_id", lambda value: ExistingCall())
    class ReadOnlyBridge:
        def _paths(self, volume, prefix):
            return []
        def _read(self, volume, path):
            if marker is None:
                raise FileNotFoundError(path)
            return json.dumps({"runId": run["runId"], "segmentId": cfg["segmentId"], **marker}).encode()
        def reconcile(self, run):
            raise AssertionError("Recovery must not use a dispatcher")
        def launch(self, run):
            raise AssertionError("Recovery must not launch")
    return store, ReadOnlyBridge(), run, calls


def test_recover_checks_completed_call_once_even_after_original_deadline(tmp_path, monkeypatch):
    store, bridge, run, calls = recovery_fixture(tmp_path, monkeypatch, call_id="fc-existing", result={"status": "completed", "durationPs": 5000})
    old_config = store.get_run(run["runId"])["config"]
    budget_before = store.budget()["committedUsd"]
    recovered = recover_run(store, bridge, run["runId"])
    assert calls == ["get"]
    assert recovered["status"] == "completed"
    assert recovered["config"] == old_config
    assert store.budget()["committedUsd"] == budget_before
    assert len(store.list_runs()) == 1
    assert recovered["metadata"]["recovery"]["freshDispatch"] is False


def test_recover_missing_call_id_uses_matching_completed_artifact(tmp_path, monkeypatch):
    store, bridge, run, calls = recovery_fixture(tmp_path, monkeypatch, marker={"status": "completed", "durationPs": 5000})
    budget_before = store.budget()["committedUsd"]
    recovered = recover_run(store, bridge, run["runId"])
    assert calls == []
    assert recovered["status"] == "completed"
    assert recovered["callId"] is None
    assert recovered["metadata"]["worker"]["durationPs"] == 5000
    assert store.budget()["committedUsd"] == budget_before


def test_unknown_launch_recovery_keeps_original_reservation_without_dispatch(tmp_path, monkeypatch):
    store, bridge, run, calls = recovery_fixture(tmp_path, monkeypatch)
    original = store.get_run(run["runId"])["config"]
    before = store.budget()["committedUsd"]
    recovered = recover_run(store, bridge, run["runId"])
    assert calls == []
    assert recovered["status"] == "needs_attention"
    assert recovered["config"] == original
    assert store.budget()["committedUsd"] == before
    assert len(store.list_runs()) == 1
    assert "no new work dispatched" in recovered["error"]
