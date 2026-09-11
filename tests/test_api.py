import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient
import numpy as np
import pytest

from backend.api import create_app
from backend.bridge import ModalBridge


TARGETS = [{"id": "1UBQ", "name": "Ubiquitin"}]
ORIGIN = "http://127.0.0.1:5173"


class OfflineBridge:
    def health(self):
        return {"modalConfigured": False, "deployed": False, "budgetConfirmed": False,
                "canLaunch": False, "reason": "Authenticate Modal", "approvedTargetIds": []}


class FakeBridge:
    def __init__(self):
        self.launched = []
        self.cancellations = []

    def health(self):
        return {"modalConfigured": True, "deployed": True, "budgetConfirmed": True,
                "canLaunch": True, "reason": None, "approvedTargetIds": ["1UBQ"]}

    def estimate(self, wall_seconds):
        return 2.5

    def launch(self, run):
        self.launched.append(run)
        return "fc-fixture"

    def reconcile(self, run):
        pass

    def cancel(self, run, force=False):
        self.cancellations.append((run["runId"], force))


def tiny_fixture(path):
    source = {"schemaVersion": 1, "pdbId": "1UBQ", "title": "Ubiquitin",
              "atoms": [{"name": "CA", "element": "C", "residue": "GLY1", "resName": "GLY", "resId": "1", "chain": "A"}],
              "bonds": [], "caIndices": [0], "secondary": ["loop"],
              "frames": [{"seq": i, "timePs": i*0.5, "xyz": [[float(i), 2, 3]], "rmsd": 0,
                          "pockets": [{"id": 1, "center": [0, 0, 0], "points": [[0, 0, 0]], "residues": ["GLY1"], "volume": 8}]} for i in range(3)],
              "metadata": {"source": "OpenMM", "solvent": "implicit", "seed": 42, "detector": "Exploratory void grid"}}
    path.write_text(json.dumps(source))
    return path


def session_headers(client):
    response = client.get("/api/session", headers={"origin": ORIGIN})
    assert response.status_code == 200
    return {"X-Atelier-Token": response.json()["token"], "origin": ORIGIN}


def test_session_origin_host_and_spending_gates(tmp_path):
    app = create_app(tmp_path, bridge=OfflineBridge(), targets=TARGETS)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/session", headers={"origin": "https://evil.example"}).status_code == 403
        assert client.get("/api/session", headers={"host": "evil.example"}).status_code == 400
        assert client.get("/api/budget").status_code == 401
        headers = session_headers(client)
        assert client.get("/api/targets", headers=headers).json() == TARGETS
        assert client.post("/api/runs", headers=headers, json={"targetId": "1UBQ"}).status_code == 409
        assert client.get("/api/budget", headers=headers).json()["committedUsd"] == 0
        assert client.post("/api/runs", headers=headers, json={"targetId": "1UBQ", "wallSeconds": 1801}).status_code == 422


@pytest.mark.parametrize('use_header', [True, False])
def test_fixture_page_exact_export_and_websocket_binary(tmp_path, use_header):
    fixture = tiny_fixture(tmp_path/"fixture.json")
    app = create_app(tmp_path/"data", fixture, OfflineBridge(), TARGETS)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        headers = session_headers(client)
        result = client.get("/api/fixtures/1UBQ", headers=headers).json()
        run_id = result["runId"]
        assert result["schemaVersion"] == 2
        assert result["metadata"]["developmentFixture"] is True
        assert result["frames"][0]["pockets"][0]["detector"] == "legacy-void-grid-heuristic"
        assert result["atoms"][0]["residue"] == "A:1:"
        page = client.get(f"/api/runs/{run_id}/trajectory?after=0&limit=1", headers=headers).json()
        assert [f["seq"] for f in page["frames"]] == [1]
        assert client.get(f"/api/runs/{run_id}/trajectory?limit=401", headers=headers).status_code == 422
        assert client.get(f"/api/runs/{run_id}/frames/100", headers=headers).status_code == 404
        exported = client.post(f"/api/runs/{run_id}/exports", headers=headers,
                               json={"frameSeq": 1, "pocketId": 1, "modality": "fragment"})
        assert exported.status_code == 201
        download = client.get(exported.json()["url"], headers=headers)
        assert download.status_code == 200
        assert download.content[:2] == b"PK"
        token = headers["X-Atelier-Token"]
        url = f"ws://127.0.0.1:8765/api/runs/{run_id}/events?after=0"
        if not use_header:
            url += f'&token={token}'
        with client.websocket_connect(url, headers={"origin": ORIGIN}, subprotocols=['atelier', token] if use_header else None) as socket:
            assert socket.accepted_subprotocol == ('atelier' if use_header else None)
            assert socket.receive_json()["type"] == "topology"
            header = socket.receive_json()
            assert header["type"] == "frame" and header["frame"]["seq"] == 1
            coords = socket.receive_bytes()
            np.testing.assert_array_equal(np.frombuffer(coords, dtype="<f4"), [1, 2, 3])
            assert len(coords) == header["byteLength"]


def test_launch_reserves_before_dispatch_and_force_cancel(tmp_path):
    bridge = FakeBridge()
    app = create_app(tmp_path, bridge=bridge, targets=TARGETS)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        headers = session_headers(client)
        response = client.post("/api/runs", headers=headers, json={"targetId": "1UBQ", "phase": "calibration"})
        assert response.status_code == 201
        run = response.json()
        assert bridge.launched[0]["config"]["deadlineUtc"]
        assert bridge.launched[0]["config"]["reservationUsd"] == 2.5
        assert run["callId"] == "fc-fixture"
        assert client.get("/api/budget", headers=headers).json()["committedUsd"] == 2.5
        assert client.post(f"/api/runs/{run['runId']}/cancel?force=true", headers=headers).json()["status"] == "cancelled"
        assert bridge.cancellations == [(run["runId"], True)]
        assert client.get("/api/budget", headers=headers).json()["committedUsd"] == 2.5


def test_ambiguous_cloud_launch_does_not_retry_or_refund(tmp_path):
    bridge = FakeBridge()
    def fail(run):
        bridge.launched.append(run)
        raise TimeoutError("response lost")
    bridge.launch = fail
    app = create_app(tmp_path, bridge=bridge, targets=TARGETS)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        headers = session_headers(client)
        response = client.post("/api/runs", headers=headers, json={"targetId": "1UBQ"})
        assert response.status_code == 502
        assert len(bridge.launched) == 1
        assert client.get("/api/budget", headers=headers).json()["committedUsd"] == 2.5
        assert client.get("/api/runs", headers=headers).json()[0]["status"] == "needs_attention"


def test_manifest_recovery_verifies_hash_and_preserves_atom_order(tmp_path):
    from backend.store import Store
    store = Store(tmp_path)
    run = store.create_run({"targetId": "1UBQ", "phase": "production"}, 1)
    run_id = run["runId"]
    topology = {"atoms": [{"name": "CA", "residue": "A:1:"}], "metadata": {"coordinateUnit": "angstrom"}}
    topology_raw = json.dumps(topology).encode()
    coordinates = np.asarray([[[1, 2, 3]], [[4, 5, 6]]], dtype="<f4").tobytes()
    manifest = {"runId": run_id, "segmentId": "s", "topologyPath": "topology.json",
                "topologyHash": hashlib.sha256(topology_raw).hexdigest(), "coordinatesPath": "coordinates.bin",
                "sha256": hashlib.sha256(coordinates).hexdigest(), "atomCount": 1,
                "frames": [{"seq": 0, "timePs": 0}, {"seq": 1, "timePs": 0.5}]}
    files = {"topology.json": topology_raw, "coordinates.bin": coordinates, "manifest.json": json.dumps(manifest).encode()}
    class Volume:
        def read_file(self, path):
            yield files[path]
    bridge = ModalBridge(store)
    bridge._ingest_chunk(run, Volume(), "manifest.json")
    bridge._ingest_chunk(run, Volume(), "manifest.json")
    assert store.get_run(run_id)["frameCount"] == 2
    assert store.get_frame(run_id, 1)["xyz"] == [[4, 5, 6]]
    files["manifest-bad.json"] = json.dumps({**manifest, "sha256": "0"*64}).encode()
    with pytest.raises(ValueError, match="checksum"):
        bridge._ingest_chunk(run, Volume(), "manifest-bad.json")


def test_segment_provenance_is_verified_and_backfilled_for_cached_chunks(tmp_path):
    from backend.store import Store
    store = Store(tmp_path)
    run = store.create_run({"targetId": "1UBQ", "phase": "production"}, 1)
    run_id = run["runId"]
    segment_path = f"runs/{run_id}/segments/s.json"
    segment = json.dumps({"runId": run_id, "segmentId": "s", "preparationHash": "prep", "gpu": "L4"}).encode()
    digest = hashlib.sha256(segment).hexdigest()
    topology = json.dumps({"atoms": [{"name": "CA", "residue": "A:1:"}], "metadata": {"coordinateUnit": "angstrom"}}).encode()
    coordinates = np.asarray([[[1, 2, 3]]], dtype="<f4").tobytes()
    manifest = {"runId": run_id, "segmentId": "s", "topologyPath": "topology.json", "coordinatesPath": "coordinates.bin",
                "sha256": hashlib.sha256(coordinates).hexdigest(), "atomCount": 1,
                "frames": [{"seq": 0, "timePs": 0, "preparationHash": "prep", "segmentProvenancePath": segment_path, "provenanceId": digest}]}
    files = {"topology.json": topology, "coordinates.bin": coordinates,
             "manifest.json": json.dumps(manifest).encode(), segment_path: b"tampered"}
    class Volume:
        def read_file(self, path):
            yield files[path]
    bridge = ModalBridge(store)
    with pytest.raises(ValueError, match="provenance checksum"):
        bridge._ingest_chunk(run, Volume(), "manifest.json")
    assert store.get_run(run_id)["frameCount"] == 0
    files[segment_path] = segment
    bridge._ingest_chunk(run, Volume(), "manifest.json")
    assert store.has_artifact(run_id, segment_path)
    assert store.get_frame(run_id, 0)["provenanceId"] == digest
    # Simulate a gateway version that already cached a chunk but not its segment.
    with store.connect() as db:
        db.execute("DELETE FROM artifacts WHERE run_id=? AND remote_path=?", (run_id, segment_path))
    bridge._ingest_chunk(run, Volume(), "manifest.json")
    assert store.has_artifact(run_id, segment_path)
