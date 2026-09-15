"""Preparation recovery isolates failed jobs and binds review to its reservation."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import threading

from fastapi.testclient import TestClient
import pytest

from backend.api import create_app
from backend.bridge import ModalBridge
from backend.simulation import preparation_identity
from backend.store import Store
from backend.targets import target_definition_hash


def config(target="1UBQ", *, prepare=False):
    now = datetime.now(timezone.utc)
    return {"targetId": target, "phase": "production", "workerPhase": "prepare" if prepare else "production",
            "segmentId": "segment", "seed": 42, "durationNs": 5, "wallSeconds": 1800,
            "requestedAt": now.isoformat(), "deadlineUtc": (now + timedelta(seconds=1800)).isoformat()}


def test_malformed_preparation_does_not_starve_other_run_recovery(tmp_path):
    store = Store(tmp_path)
    healthy = store.create_run(config(), .1, run_id="healthy", status="running")
    store.create_run(config(prepare=True), .1, run_id="broken-preparation", status="pending_review")
    synchronized = threading.Event()

    class Bridge:
        def finalize_preparation(self, run):
            raise ValueError("Malformed scientific audit")

        def reconcile(self, run):
            if run["runId"] == healthy["runId"]:
                synchronized.set()

    with TestClient(create_app(data_dir=tmp_path, bridge=Bridge()), base_url="http://127.0.0.1"):
        assert synchronized.wait(3), "A malformed preparation blocked independent live-run recovery"


def custom_definition():
    digest = hashlib.sha256(b"immutable selected-chain source").hexdigest()
    return {"id": "custom-" + digest[:16], "pdbId": "Imported", "title": "Reserved construct",
            "chain": "B", "residueCount": 3, "sourceSha256": digest, "builtin": False,
            "mutations": [], "disulfides": None, "suitability": {"canPrepare": True}}


def prep_result(tmp_path, definition):
    manifest = {"targetId": definition["id"], "targetDefinition": definition,
                "targetDefinitionHash": target_definition_hash(definition), "sourceSha256": definition["sourceSha256"],
                "protocol": {}, "seed": 42, "software": {}, "proteinSystemIndices": [0, 1, 2],
                "initialPositionsSha256": "coordinate-digest", "complete": True}
    manifest["preparationHash"] = preparation_identity(manifest)
    path = tmp_path / "audit" / "preparation.json"
    path.parent.mkdir(); path.write_text(json.dumps(manifest))
    result = {"preparationPath": "preparations/imported/exact", "preparationHash": manifest["preparationHash"]}
    return path, result


def test_finalizer_rejects_audited_definition_that_differs_from_reserved_definition(tmp_path, monkeypatch):
    definition = custom_definition()
    path, result = prep_result(tmp_path, {**definition, "title": "Different definition with a valid own hash"})
    store = Store(tmp_path)
    run = store.create_run({**config(definition["id"], prepare=True), "targetDefinition": definition}, .1, status="pending_review")
    store.update_run(run["runId"], metadata={"worker": result})
    monkeypatch.setattr("backend.cli.download_preparation", lambda *args: path)
    calls = []
    def checks(_):
        calls.append(True)
        return {"decision": "approved", "hash": result["preparationHash"], "reviewer": "test", "reviewedAt": "now"}
    monkeypatch.setattr("backend.cli.preparation_checks", checks)
    with pytest.raises(ValueError, match="definition"):
        ModalBridge(store).finalize_preparation(store.get_run(run["runId"]))
    assert not calls, "Scientific approval ran before reserved identity verification"
    assert not (tmp_path / "config.json").exists()
    assert not store.get_run(run["runId"])["metadata"].get("preparationReview")


def test_completed_preparation_can_be_finalized_once_after_gateway_restart(tmp_path, monkeypatch):
    definition = custom_definition()
    path, result = prep_result(tmp_path, definition)
    store = Store(tmp_path)
    run = store.create_run({**config(definition["id"], prepare=True), "targetDefinition": definition}, .1, status="pending_review")
    store.update_run(run["runId"], metadata={"worker": result})
    monkeypatch.setattr("backend.cli.download_preparation", lambda *args: path)
    review = {"decision": "approved", "hash": result["preparationHash"], "reviewer": "protocol-checks", "reviewedAt": "now"}
    calls = []
    monkeypatch.setattr("backend.cli.preparation_checks", lambda _: calls.append(True) or review)
    bridge = ModalBridge(Store(tmp_path))  # New gateway object reads only durable state.
    bridge.finalize_preparation(store.get_run(run["runId"]))
    bridge.finalize_preparation(store.get_run(run["runId"]))
    saved = json.loads((tmp_path / "config.json").read_text())
    assert saved["approvedPreparations"][definition["id"]]["approvedPreparation"] == review
    assert store.get_run(run["runId"])["metadata"]["preparationReview"] == review
    assert calls == [True]
