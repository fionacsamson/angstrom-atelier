import json
from pathlib import Path

import pytest

from backend import cli
from backend.store import Store


class FakeBridge:
    def __init__(self, store):
        self.store = store
        self.started = []
        self.finished_ns = {}

    def health(self):
        return {"modalConfigured": True, "deployed": True, "budgetConfirmed": True,
                "approvedTargetIds": ["1UBQ", "3DMV", "1M47"]}

    def config(self):
        return {"hourlyRateUsd": 1.25}

    def launch_configuration(self, target_id):
        return {"hourlyRateUsd": 1.25}

    def launch(self, run):
        self.started.append((run["targetId"], run["config"]["seed"], run["runId"], run["config"]["segmentId"]))
        return "fc-"+run["runId"]

    def complete(self, store, bridge, run_id):
        run = store.get_run(run_id)
        total = self.finished_ns.get(run_id, 0)+run["config"]["durationNs"]
        self.finished_ns[run_id] = total
        metadata = {**run["metadata"], "worker": {"durationPs": total*1000, "checkpointPath": "checkpoint.bin",
                    "portableStatePath": "state.xml", "nextSeq": round(total*2000)+1}}
        store.update_run(run_id, status="completed", metadata=metadata)
        store.settle(run_id)
        return store.get_run(run_id)


def test_initial_nine_then_round_robin_extensions_preserve_replica_ids(tmp_path, monkeypatch):
    store = Store(tmp_path)
    bridge = FakeBridge(store)
    monkeypatch.setattr(cli, "await_run", bridge.complete)
    state = cli.campaign(store, bridge, max_ns=10)
    order = [(target, seed) for seed in [42, 43, 44] for target in ["1UBQ", "3DMV", "1M47"]]
    assert [(t, s) for t, s, _, _ in bridge.started] == order+order
    assert len(state["runs"]) == 9
    assert len(store.list_runs()) == 9
    for first, second in zip(bridge.started[:9], bridge.started[9:], strict=True):
        assert first[2] == second[2]
        assert first[3] != second[3]
        assert store.get_run(first[2])["metadata"]["worker"]["durationPs"] == 10000
    assert store.budget()["committedUsd"] == 18*.625
    assert state["stopReason"] == "Requested production allocation completed"


def test_campaign_restart_reattaches_running_replica_without_duplicate_spawn(tmp_path, monkeypatch):
    store = Store(tmp_path)
    cfg = cli.invocation_config("1UBQ", 42, "production", 1800, 5, 1.25, workerPhase="production", campaignId="campaign", campaignKey="1UBQ:42")
    existing = store.create_run(cfg, cfg["reservationUsd"], status="running")
    store.update_run(existing["runId"], call_id="fc-existing")
    cli.write_json(tmp_path/"campaign.json", {"campaignId": "campaign", "runs": {"1UBQ:42": existing["runId"]}})
    bridge = FakeBridge(store)
    awaited = []
    def finish(store, bridge, run_id):
        awaited.append(run_id)
        return bridge.complete(store, bridge, run_id)
    monkeypatch.setattr(cli, "await_run", finish)
    state = cli.campaign(store, bridge, initial_only=True)
    assert awaited[0] == existing["runId"]
    assert len(bridge.started) == 8
    assert state["runs"]["1UBQ:42"] == existing["runId"]
    assert len(state["runs"]) == 9


def test_campaign_drains_partial_analysis_while_progressing(tmp_path, monkeypatch):
    store = Store(tmp_path)
    bridge = FakeBridge(store)
    remaining, drains = {}, []
    def finish(store, bridge, run_id):
        run = bridge.complete(store, bridge, run_id)
        remaining[run_id] = 3 if run["targetId"] == "1UBQ" and run["config"]["seed"] == 42 else 0
        return run
    def drain(store, bridge, run_id):
        remaining[run_id] -= 1
        drains.append(run_id)
        return {"pendingFrames": remaining[run_id]}
    monkeypatch.setattr(cli, "await_run", finish)
    monkeypatch.setattr(cli, "pending_analysis_count", lambda store, run_id: remaining.get(run_id, 0))
    monkeypatch.setattr(cli, "analyze_catchup", drain)
    state = cli.campaign(store, bridge, initial_only=True)
    assert drains == [state["runs"]["1UBQ:42"]]*3
    assert state["stopReason"] == "Requested production allocation completed"


def test_campaign_stops_after_three_analysis_attempts_without_progress(tmp_path, monkeypatch):
    store = Store(tmp_path)
    bridge = FakeBridge(store)
    monkeypatch.setattr(cli, "await_run", bridge.complete)
    monkeypatch.setattr(cli, "pending_analysis_count", lambda store, run_id: 5)
    drains = []
    def drain(store, bridge, run_id):
        drains.append(run_id)
        return {"pendingFrames": 5}
    monkeypatch.setattr(cli, "analyze_catchup", drain)
    state = cli.campaign(store, bridge, initial_only=True)
    assert len(drains) == 3
    assert "without progress" in state["stopReason"]
    assert len(bridge.started) == 1


def test_campaign_admission_stops_before_exceeding_atomic_budget(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.create_run({"targetId": "1UBQ", "phase": "production"}, 39)
    bridge = FakeBridge(store)
    monkeypatch.setattr(cli, "await_run", bridge.complete)
    state = cli.campaign(store, bridge, initial_only=True)
    assert len(bridge.started) == 1
    assert store.budget()["committedUsd"] == 39.625
    assert "$40" in state["stopReason"]


def test_internal_campaign_iteration_does_not_drop_old_runs_after_ui_window(tmp_path):
    store = Store(tmp_path)
    first = store.create_run({"targetId": "1UBQ", "phase": "production"}, 0)
    for _ in range(101):
        store.create_run({"targetId": "1UBQ", "phase": "production", "workerPhase": "analysis"}, 0)
    assert len(store.list_runs()) == 100
    assert first["runId"] in {r["runId"] for r in cli.persisted_runs(store)}


def test_expired_active_waiter_performs_final_recovery_instead_of_demoting_completion(tmp_path, monkeypatch):
    import modal
    store = Store(tmp_path)
    cfg = cli.invocation_config("1UBQ", 42, "production", 120, 5, 1.25)
    cfg["deadlineUtc"] = "2000-01-01T00:00:00+00:00"
    run = store.create_run(cfg, cfg["reservationUsd"])
    store.update_run(run["runId"], call_id="fc-existing", status="running")
    monkeypatch.setattr(modal.FunctionCall, "from_id", lambda call_id: object())
    checked = []
    def recover(store, bridge, run_id):
        checked.append(run_id)
        store.update_run(run_id, status="completed")
        return store.get_run(run_id)
    monkeypatch.setattr(cli, "recover_run", recover)
    recovered = cli.await_run(store, object(), run["runId"])
    assert recovered["status"] == "completed"
    assert checked == [run["runId"]]
    assert len(store.list_runs()) == 1


def test_calibration_catchup_inherits_subbudget_and_rejects_exhaustion_before_spawn(tmp_path, monkeypatch):
    import modal
    from backend.store import BudgetExceeded
    store = Store(tmp_path)
    cfg = cli.invocation_config("1UBQ", 42, "calibration", 120, .1, 1.25, workerPhase="production")
    parent = store.create_run(cfg, 4.99)
    bridge = FakeBridge(store)
    bridge._paths = lambda volume, path: [f"runs/{parent['runId']}/chunks/000000.json"]
    monkeypatch.setattr(modal.Volume, "from_name", lambda name: object())
    def forbidden(*args):
        raise AssertionError("No cloud dispatch is allowed after the calibration allowance is exhausted")
    monkeypatch.setattr(modal.Function, "from_name", forbidden)
    with pytest.raises(BudgetExceeded, match="calibration"):
        cli.analyze_catchup(store, bridge, parent["runId"])
    assert len(store.list_runs()) == 1
    assert store.budget()["calibrationCommittedUsd"] == 4.99


def test_historical_calibration_catchup_misclassification_is_disclosed_not_rewritten(tmp_path):
    store = Store(tmp_path)
    parent = store.create_run(cli.invocation_config("1UBQ", 42, "calibration", 120, .1, 1.25, workerPhase="production"), .1)
    historical = store.create_run(cli.invocation_config("1UBQ", 42, "production", 120, .1, 1.25,
                                 workerPhase="analysis", parentRunId=parent["runId"]), .04)
    before = store.budget()
    report = cli.report_data(store)
    assert report["historicalCalibrationCatchupAllocations"] == [historical["runId"]]
    assert "retained unchanged" in report["historicalCalibrationCatchupNote"]
    assert store.budget() == before
    assert store.get_run(historical["runId"])["phase"] == "production"


def test_campaign_always_snapshots_stopped_state_without_masking_original_error(tmp_path, monkeypatch):
    store = Store(tmp_path)
    snapshots = []
    def fail(*args, **kwargs):
        raise ValueError("Original campaign problem")
    def snapshot(store, output):
        snapshots.append(output)
        raise OSError("Snapshot unavailable")
    monkeypatch.setattr(cli, "_campaign", fail)
    monkeypatch.setattr(cli, "write_report", snapshot)
    with pytest.raises(ValueError, match="Original campaign"):
        cli.campaign(store, object())
    assert snapshots == [tmp_path/"reports/campaign.md"]


def test_campaign_snapshots_every_completed_segment_and_final_state(tmp_path, monkeypatch):
    store = Store(tmp_path)
    bridge = FakeBridge(store)
    monkeypatch.setattr(cli, "await_run", bridge.complete)
    counts = []
    monkeypatch.setattr(cli, "write_report", lambda store, path: counts.append(len(bridge.started)))
    cli.campaign(store, bridge, initial_only=True)
    assert counts == list(range(1, 10))+[9]
