"""Authenticated local Modal SDK adapter; no public cloud endpoint or browser secret.

Immutable manifests are the recovery source. Queue messages only reduce latency.
All synchronous SDK methods run in a background thread from the API coordinator.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import time

from .store import Store, TERMINAL


class ModalBridge:
    def __init__(self, store: Store):
        self.store = store

    def config(self):
        path = self.store.root / "config.json"
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return {}

    def health(self):
        config = self.config()
        credentials = bool(os.environ.get("MODAL_TOKEN_ID") and os.environ.get("MODAL_TOKEN_SECRET")) or Path(os.environ.get("MODAL_CONFIG_PATH", "~/.modal.toml")).expanduser().is_file()
        deployed = config.get("modalDeployed") is True
        cap = config.get("workspaceBudgetUsd")
        budget = isinstance(cap, (int, float)) and 0 < cap <= 50 and bool(config.get("budgetConfirmedAt"))
        hourly = config.get("hourlyRateUsd", 0)
        rate_valid = isinstance(hourly, (int, float)) and math.isfinite(hourly) and 0 < hourly <= 100
        approved = []
        for target_id, preparation in config.get("approvedPreparations", {}).items():
            review = preparation.get("approvedPreparation", {})
            if (preparation.get("preparationPath") and preparation.get("preparationHash") and
                    review.get("hash") == preparation["preparationHash"] and review.get("decision") == "approved" and
                    review.get("reviewer") and review.get("reviewedAt")):
                approved.append(target_id)
        reason = None
        if not credentials:
            reason = "Authenticate the local Modal SDK to enable fresh cloud MD. Recorded fixture playback is available."
        elif not deployed:
            reason = "Deploy the private Modal workers and record deployment with the setup command."
        elif not budget:
            reason = "Set the Modal workspace usage cap to $50 and record the budget attestation before paid execution."
        elif not rate_valid:
            reason = "Record a confirmed combined GPU/CPU hourly cost ceiling for budget reservations."
        elif not approved:
            reason = "Prepare a target and approve its structural and equilibration diagnostics before production."
        elif self.store.budget()["availableUsd"] <= 0:
            reason = "The cumulative pilot compute allowance is exhausted."
        return {"modalConfigured": credentials, "deployed": deployed, "budgetConfirmed": budget,
                "canPrepare": bool(credentials and deployed and budget and rate_valid and self.store.budget()["availableUsd"] > 0),
                "canLaunch": reason is None, "reason": reason, "approvedTargetIds": approved}

    def estimate(self, wall_seconds):
        """Reserve the whole deadline at the confirmed combined resource ceiling."""
        return self.config()["hourlyRateUsd"] * wall_seconds / 3600

    def launch_configuration(self, target_id):
        config = self.config()
        return {**config["approvedPreparations"][target_id], "hourlyRateUsd": config["hourlyRateUsd"],
                "calibrationSettings": config.get("calibrationSettings"), "approvedCalibration": config.get("approvedCalibration")}

    def job_spec(self, run):
        phase = run["config"].get("workerPhase", "production")
        job = {**run["config"], "runId": run["runId"], "segmentId": run["config"]["segmentId"],
               "phase": phase, "budgetPhase": run["phase"],
               "preparationApproved": phase == "production", "nextSeq": run["config"].get("nextSeq", 0)}
        if run["targetId"].startswith("custom-"):
            from .target_registry import TargetRegistry
            registry = TargetRegistry(self.store)
            definition = registry.get(run["targetId"])
            if job.get("targetDefinition") != definition:
                raise ValueError("The imported structure definition changed after reservation")
            if phase == "prepare":
                job["sourcePdb"] = registry.source(run["targetId"])
        return job

    def finalize_preparation(self, run):
        """Recover and check every completed preparation, including after a gateway restart."""
        from .cli import download_preparation, preparation_checks, write_json
        import fcntl
        with self.store.run_lock(run["runId"]):
            run = self.store.get_run(run["runId"])
            if run["metadata"].get("preparationReview"):
                return
            result = run["metadata"].get("worker") or run["metadata"].get("workerResult", {})
            if not result.get("preparationPath"):
                raise ValueError("Preparation has no committed artifacts")
            path = download_preparation(self.store, result)
            manifest = json.loads(path.read_text())
            if manifest["targetId"] != run["targetId"] or manifest["preparationHash"] != result["preparationHash"]:
                raise ValueError("Preparation artifact identity mismatch")
            from .simulation import verify_preparation_target
            from .targets import resolve_target
            verify_preparation_target(manifest, resolve_target(run["targetId"], run["config"].get("targetDefinition")))
            review = preparation_checks(path)
            write_json(path.parent / "review.json", review)
            if review["decision"] == "approved":
                with (self.store.root / "config.lock").open("a") as lock:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                    config = self.config()
                    config.setdefault("approvedPreparations", {})[run["targetId"]] = {
                        "preparationPath": result["preparationPath"], "preparationHash": manifest["preparationHash"], "approvedPreparation": review}
                    write_json(self.store.root / "config.json", config)
            self.store.update_run(run["runId"], metadata={**run["metadata"], "preparationReview": review},
                                  error=None if review["decision"] == "approved" else "; ".join(review["failures"]))

    def launch(self, run):
        import modal

        call = modal.Function.from_name("angstrom-atelier", "simulate").spawn(self.job_spec(run))
        self.store.update_run(run["runId"], call_id=call.object_id, status="running")
        return call.object_id

    def cancel(self, run, force=False):
        import modal

        if force:
            if not run.get("callId"):
                raise RuntimeError("Cannot confirm force cancellation without a cloud call ID")
            modal.FunctionCall.from_id(run["callId"]).cancel()
            self.store.update_run(run["runId"], status="cancelled", error="Force stopped; last committed checkpoint retained")
            self.store.settle(run["runId"])
        else:
            modal.Queue.from_name("angstrom-events").put({"action": "stop", "kind": "stop"}, block=False,
                                                          partition=run["runId"] + "-control")
            self.store.update_run(run["runId"], status="stopping")

    @staticmethod
    def _read(volume, path):
        return b"".join(volume.read_file(path.lstrip("/")))

    @staticmethod
    def _paths(volume, path):
        import modal
        try:
            return [entry.path.lstrip("/") for entry in volume.listdir(path, recursive=True)]
        except (FileNotFoundError, modal.exception.NotFoundError):
            return []

    def _ingest_chunk(self, run, volume, path):
        run_id = run["runId"]
        with self.store.connect() as db:
            cached = db.execute("SELECT local_path,sha256 FROM artifacts WHERE run_id=? AND remote_path=?", (run_id, path)).fetchone()
        raw = (self.store.root / cached["local_path"]).read_bytes() if cached else self._read(volume, path)
        if cached and hashlib.sha256(raw).hexdigest() != cached["sha256"]:
            raise ValueError("Cached manifest checksum mismatch")
        manifest = json.loads(raw)
        if manifest["runId"] != run_id:
            raise ValueError("Remote manifest run identity mismatch")
        # Backfill segment provenance even when a chunk was indexed by an older
        # gateway. Runtime identity belongs to each exact segment, not run status.
        references = {(frame.get("segmentProvenancePath", frame.get("provenancePath")), frame.get("provenanceId"))
                      for frame in manifest["frames"] if frame.get("segmentProvenancePath") or frame.get("provenancePath")}
        for provenance_path, provenance_id in references:
            expected_path = f"runs/{run_id}/segments/{manifest['segmentId']}.json"
            if provenance_path != expected_path or not provenance_id:
                raise ValueError("Segment provenance reference mismatch")
            with self.store.connect() as db:
                segment = db.execute("SELECT local_path,sha256 FROM artifacts WHERE run_id=? AND remote_path=?", (run_id, provenance_path)).fetchone()
            segment_raw = (self.store.root / segment["local_path"]).read_bytes() if segment else self._read(volume, provenance_path)
            if hashlib.sha256(segment_raw).hexdigest() != provenance_id:
                raise ValueError("Segment provenance checksum mismatch")
            provenance = json.loads(segment_raw)
            if provenance.get("runId") != run_id or provenance.get("segmentId") != manifest["segmentId"]:
                raise ValueError("Segment provenance identity mismatch")
            for frame in manifest["frames"]:
                if frame.get("preparationHash") and frame["preparationHash"] != provenance.get("preparationHash"):
                    raise ValueError("Segment preparation provenance mismatch")
            self.store.save_artifact(run_id, provenance_path, segment_raw, provenance_id, kind="segment-provenance")
        if cached:
            return
        topology_raw = self._read(volume, manifest["topologyPath"])
        topology = json.loads(topology_raw)
        expected_topology = manifest.get("topologyHash")
        if expected_topology and expected_topology not in (hashlib.sha256(topology_raw).hexdigest(), topology.get("metadata", {}).get("topologyHash")):
            raise ValueError("Topology checksum mismatch")
        self.store.set_topology(run_id, topology)
        payload = self._read(volume, manifest["coordinatesPath"])
        local_path = self.store.save_artifact(run_id, manifest["coordinatesPath"], payload, manifest["sha256"])
        frames = [{**frame, "runId": run_id, "segmentId": manifest["segmentId"]} for frame in manifest["frames"]]
        if manifest.get("committedAt"):
            for frame in frames:
                frame["chunkCommittedAt"] = manifest["committedAt"]
        self.store.index_frames(run_id, local_path, frames, manifest["atomCount"])
        current = self.store.get_run(run_id)
        if not current["metadata"].get("firstFrameReceivedAt"):
            received = datetime.now(timezone.utc)
            metrics = {**current["metadata"], "firstFrameReceivedAt": received.isoformat()}
            requested = current["config"].get("requestedAt")
            if requested:
                metrics["firstFrameLatencySeconds"] = max(0, (received-datetime.fromisoformat(requested.replace("Z", "+00:00"))).total_seconds())
            self.store.update_run(run_id, metadata=metrics)
        # The manifest is marked consumed only after all exact frames are durable.
        self.store.save_artifact(run_id, path, raw, kind="manifest")
        with self.store.connect() as db:
            db.execute("INSERT OR IGNORE INTO analysis_calls(run_id,manifest_path) VALUES(?,?)", (run_id, path))

    def _dispatch_analysis(self, run):
        import modal

        expired = time.time() >= datetime.fromisoformat(run["config"]["deadlineUtc"].replace("Z", "+00:00")).timestamp()
        with self.store.connect() as db:
            active = [dict(r) for r in db.execute("SELECT * FROM analysis_calls WHERE run_id=? AND status='spawned'", (run["runId"],))]
        for item in active:
            call = modal.FunctionCall.from_id(item["call_id"])
            state = "completed"
            try:
                if expired:
                    call.cancel()
                    state = "cancelled_deadline"
                else:
                    call.get(timeout=0)
            except (TimeoutError, modal.exception.TimeoutError):
                return  # At most one outstanding CPU invocation per run.
            except (modal.exception.ConnectionError, modal.exception.AuthError, modal.exception.ServiceError,
                    modal.exception.InternalError):
                raise  # Uncertain connectivity is not a confirmed execution failure.
            except Exception:
                state = "failed"  # Retain the allocation and keep ingesting durable artifacts.
            with self.store.connect() as db:
                db.execute("UPDATE analysis_calls SET status=? WHERE run_id=? AND manifest_path=?",
                           (state, run["runId"], item["manifest_path"]))
        if expired:
            return
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            uncertain = db.execute("SELECT 1 FROM analysis_calls WHERE run_id=? AND status IN ('dispatching','uncertain','spawned') LIMIT 1", (run["runId"],)).fetchone()
            if uncertain:
                return
            item = db.execute("SELECT * FROM analysis_calls WHERE run_id=? AND status='pending' ORDER BY manifest_path DESC LIMIT 1", (run["runId"],)).fetchone()
            if not item:
                return
            item = dict(item)
            # The CPU worker catches up in frame order through this latest chunk.
            # Coalescing avoids paying startup costs for hundreds of queued calls.
            db.execute("UPDATE analysis_calls SET status='superseded' WHERE run_id=? AND status='pending' AND manifest_path<?", (run["runId"], item["manifest_path"]))
            db.execute("UPDATE analysis_calls SET status='dispatching' WHERE run_id=? AND manifest_path=?", (run["runId"], item["manifest_path"]))
        try:
            call = modal.Function.from_name("angstrom-atelier", "analyze").spawn({
                "runId": run["runId"], "segmentId": run["config"]["segmentId"], "manifestPath": item["manifest_path"],
                "deadlineUtc": run["config"]["deadlineUtc"], "hourlyRateUsd": run["config"].get("hourlyRateUsd"),
                "calibrationSettings": run["config"].get("calibrationSettings"),
                "approvedCalibration": run["config"].get("approvedCalibration")})
            with self.store.connect() as db:
                db.execute("UPDATE analysis_calls SET status='spawned',call_id=? WHERE run_id=? AND manifest_path=?",
                           (call.object_id, run["runId"], item["manifest_path"]))
        except Exception:
            with self.store.connect() as db:
                db.execute("UPDATE analysis_calls SET status='uncertain' WHERE run_id=? AND manifest_path=?",
                           (run["runId"], item["manifest_path"]))
            raise

    def reconcile(self, run):
        with self.store.run_lock(run["runId"]):
            current = self.store.get_run(run["runId"])
            if current["config"]["segmentId"] != run["config"]["segmentId"]:
                return
            return self._reconcile_locked(current)

    def _reconcile_locked(self, run):
        import modal

        run_id = run["runId"]
        runs = modal.Volume.from_name("angstrom-runs")
        analysis = modal.Volume.from_name("angstrom-analysis")
        # Drain notifications, then scan immutable manifests. Either alone is insufficient.
        try:
            modal.Queue.from_name("angstrom-events").get_many(64, block=False, partition=run_id)
        except Exception:
            pass  # Queue delivery never determines durability.
        for path in sorted(self._paths(runs, f"runs/{run_id}/chunks")):
            if path.endswith(".json"):
                self._ingest_chunk(run, runs, path)
        self._dispatch_analysis(run)
        for path in sorted(self._paths(analysis, f"runs/{run_id}/analysis")):
            if not path.endswith(".json") or self.store.has_artifact(run_id, path):
                continue
            raw = self._read(analysis, path)
            data = json.loads(raw)
            if data.get("runId", run_id) != run_id:
                raise ValueError("Analysis run identity mismatch")
            try:
                self.store.set_analysis(run_id, data["frameSeq"], data)
            except KeyError:
                continue  # Analysis can arrive before its coordinate chunk; retry later.
            self.store.save_artifact(run_id, path, raw, kind="analysis")
        try:
            status = json.loads(self._read(runs, f"runs/{run_id}/status.json"))
        except FileNotFoundError:
            status = None
        if status and status.get("segmentId") != run["config"]["segmentId"]:
            status = None  # A previous invocation's final marker is not this segment's completion.
        if status:
            current = self.store.get_run(run_id)
            new_status = status.get("status", current["status"])
            if new_status != current["status"] or status != current["metadata"].get("worker"):
                self.store.update_run(run_id, status=new_status, metadata={**current["metadata"], "worker": status})
            if new_status in TERMINAL:
                # GPU-only cost omits CPU analysis and queue idle. Keep the conservative
                # reservation until an authoritative total is available.
                self.store.settle(run_id, status.get("totalMeteredCostUsd"))
        if run.get("callId") and (not status or status.get("status") not in TERMINAL):
            try:
                result = modal.FunctionCall.from_id(run["callId"]).get(timeout=0)
                resolved = result.get("status", "completed") if isinstance(result, dict) else "completed"
                current = self.store.get_run(run_id)
                self.store.update_run(run_id, status=resolved, metadata={**current["metadata"], "workerResult": result})
                self.store.settle(run_id)
            except (TimeoutError, modal.exception.TimeoutError):
                pass
            except (modal.exception.ConnectionError, modal.exception.AuthError, modal.exception.ServiceError,
                    modal.exception.InternalError):
                raise  # Connectivity is not evidence that execution failed.
            except Exception as exc:
                self.store.update_run(run_id, status="failed", error=f"Cloud invocation ended ({type(exc).__name__}); committed artifacts retained")
                self.store.settle(run_id)


def import_fixture(store: Store, path: Path):
    run_id = "fixture-1UBQ-v2"
    try:
        existing = store.get_run(run_id)
        if existing["status"] == "fixture":
            return run_id
    except KeyError:
        existing = None
    source = json.loads(path.read_text())
    if existing is None:
        store.create_run({"targetId": "1UBQ", "phase": "fixture", "seed": source["metadata"].get("seed"),
                          "sourceSha256": hashlib.sha256(path.read_bytes()).hexdigest()}, 0, run_id=run_id, status="importing")
    residue_lookup = {}
    atoms = []
    for original in source["atoms"]:
        atom = {**original, "resId": str(original["resId"]), "insertionCode": original.get("insertionCode", "")}
        atom["residue"] = f"{atom['chain']}:{atom['resId']}:{atom['insertionCode']}"
        residue_lookup[original["residue"]] = atom["residue"]
        atoms.append(atom)
    detector = "legacy-void-grid-heuristic"
    topology = {k: v for k, v in source.items() if k not in ("frames", "atoms", "metadata")}
    topology.update(schemaVersion=2, runId=run_id, atoms=atoms, metadata={
        **source["metadata"], "originalDetector": source["metadata"].get("detector"),
        "detector": detector, "developmentFixture": True, "live": False,
        "coordinateUnit": "angstrom", "includesHydrogens": True,
        "fixtureNotice": "Recorded implicit-solvent OpenMM. Heuristic void grid, not fpocket; no pocket-discovery evidence.",
        "provenanceId": hashlib.sha256(path.read_bytes()).hexdigest(),
    })
    store.set_topology(run_id, topology)
    for original in source["frames"]:
        seq = original["seq"]
        pockets = []
        for pocket in original["pockets"]:
            pockets.append({**pocket, "residues": [residue_lookup[r] for r in pocket["residues"] if r in residue_lookup],
                            "radii": [1.0] * len(pocket["points"]), "label": "Heuristic void (fixture)",
                            "detector": detector, "frameSeq": seq, "preparationSensitive": False,
                            "geometryNotice": "2 Å void-grid sample points; radii are display markers, not measured alpha-sphere radii"})
        frame = {**original, "runId": run_id, "segmentId": "recorded-implicit-v1",
                 "frameId": f"{run_id}:recorded-implicit-v1:{seq}", "pockets": pockets,
                 "analysisStatus": "heuristic", "provenanceId": topology["metadata"]["provenanceId"]}
        store.add_frame(run_id, frame)
    store.update_run(run_id, status="fixture")
    store.settle(run_id, 0)
    return run_id
