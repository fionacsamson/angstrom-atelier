"""Exact-frame design jobs using the shared, durable compute allowance.

Only private SDK calls leave this service. A lost dispatch response never causes
an automatic retry: its reservation and immutable input remain available for
reconciliation. Docking scores and model confidence are not affinity evidence.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import time
from typing import Any
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np

from .export import create_export
from .store import Store, json_text

DESIGN_TERMINAL = {"completed", "partial", "cancelled", "failed", "wall_limit"}
ACTIVE = {"queued", "dispatching", "running", "stopping", "needs_attention"}
WORKFLOWS = {
    "small-molecule": {"function": "design_small_molecule", "engine": "vina-fragments", "hourlyRateUsd": 0.25,
                       "defaultWallSeconds": 300, "maxWallSeconds": 600, "defaultCandidates": 12, "maxCandidates": 24},
    "protein-binder": {"function": "design_protein", "engine": "boltzgen", "hourlyRateUsd": 3.0,
                       "defaultWallSeconds": 1800, "maxWallSeconds": 1800, "defaultCandidates": 2, "maxCandidates": 4},
}
MAX_MANIFEST_BYTES = 2_000_000
MAX_ARTIFACT_BYTES = 100_000_000
MAX_ARTIFACTS = 100
MAX_TOTAL_BYTES = 300_000_000


class DesignUnavailable(ValueError):
    pass


class DesignDispatchError(RuntimeError):
    """Dispatch may have succeeded: inspect job history; never repeat it blindly."""

    def __init__(self, run_id: str, message: str):
        super().__init__(message)
        self.run_id = run_id


class DesignExecutionFailed(RuntimeError):
    pass


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _valid_id(identifier: Any, name: str = "identifier") -> str:
    if not isinstance(identifier, str) or not identifier or len(identifier) > 160 or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_." for c in identifier) or identifier in {".", ".."}:
        raise ValueError(f"Invalid {name}")
    return identifier


def _integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


class ModalDesignTransport:
    """Small injectable SDK surface; all network I/O belongs in a worker thread."""

    def spawn(self, function: str, job: dict) -> str:
        import modal
        return modal.Function.from_name("angstrom-atelier-design", function).spawn(job).object_id

    def read(self, path: str, max_bytes: int = MAX_ARTIFACT_BYTES) -> bytes:
        import modal
        chunks, count = [], 0
        try:
            for chunk in modal.Volume.from_name("angstrom-designs").read_file(path):
                count += len(chunk)
                if count > max_bytes:
                    raise ValueError("Design artifact exceeds its size limit")
                chunks.append(chunk)
        except modal.exception.NotFoundError as exc:
            raise FileNotFoundError(path) from exc
        return b"".join(chunks)

    def poll(self, call_id: str) -> dict | None:
        import modal
        try:
            result = modal.FunctionCall.from_id(call_id).get(timeout=0)
        except (TimeoutError, modal.exception.TimeoutError):
            return None
        except (modal.exception.ConnectionError, modal.exception.AuthError,
                modal.exception.ServiceError, modal.exception.InternalError):
            raise  # Connectivity does not establish execution failure.
        except Exception as exc:
            raise DesignExecutionFailed(f"Design invocation ended ({type(exc).__name__})") from exc
        return result if isinstance(result, dict) else {"status": "completed"}

    def cancel(self, run_id: str, call_id: str | None, force: bool = False):
        import modal
        if force:
            if not call_id:
                raise DesignUnavailable("Force cancellation requires a known cloud invocation; its original deadline remains enforced.")
            modal.FunctionCall.from_id(call_id).cancel()
        else:
            modal.Queue.from_name("angstrom-events").put({"action": "stop", "kind": "stop"}, block=False,
                                                         partition=run_id + "-control")


class DesignService:
    def __init__(self, store: Store, bridge, transport=None, clock=None):
        self.store = store
        self.bridge = bridge
        self.transport = transport or ModalDesignTransport()
        self.injected_transport = transport is not None
        self.clock = clock or time.time

    @staticmethod
    def _request(request: dict) -> dict:
        workflow = request.get("workflow", "small-molecule")
        if workflow not in WORKFLOWS:
            raise ValueError("Choose small-molecule or protein-binder design")
        policy = WORKFLOWS[workflow]
        supplied = request.get("options") or {}
        if not isinstance(supplied, dict):
            raise ValueError("Design options must be an object")
        unknown = set(supplied) - {"seed", "candidateCount", "wallSeconds", "binderLength", "surfaceAcknowledged"}
        if unknown:
            raise ValueError("Unsupported design options: " + ", ".join(sorted(unknown)))
        options = {
            "seed": _integer(supplied.get("seed", 42), "seed", 1, 2_000_000_000),
            "candidateCount": _integer(supplied.get("candidateCount", policy["defaultCandidates"]), "candidateCount", 1, policy["maxCandidates"]),
            "wallSeconds": _integer(supplied.get("wallSeconds", policy["defaultWallSeconds"]), "wallSeconds", 30, policy["maxWallSeconds"]),
        }
        if workflow == "protein-binder":
            options["binderLength"] = _integer(supplied.get("binderLength", 80), "binderLength", 40, 100)
            options["surfaceAcknowledged"] = supplied.get("surfaceAcknowledged") is True
        return {"sourceRunId": _valid_id(request.get("sourceRunId"), "source run"),
                "frameSeq": _integer(request.get("frameSeq"), "frameSeq", 0, 2_000_000_000),
                "pocketId": _integer(request.get("pocketId"), "pocketId", 0, 2_000_000_000),
                "workflow": workflow, "options": options}

    def estimate(self, request: dict) -> dict:
        request = self._request(request)
        policy, options = WORKFLOWS[request["workflow"]], request["options"]
        billed_seconds = options["wallSeconds"] + 60
        maximum = math.ceil(policy["hourlyRateUsd"] * billed_seconds / 3600 * 1_000_000) / 1_000_000
        return {**request, "engine": policy["engine"], "hourlyRateUsd": policy["hourlyRateUsd"],
                "startupAllowanceSeconds": 60, "reservedSeconds": billed_seconds,
                "reservationUsd": maximum, "maximumCostUsd": maximum,
                "availableUsd": self.store.budget()["availableUsd"]}

    def _is_active(self, run: dict) -> bool:
        # An ambiguous dispatch may be active until its original deadline. A known
        # running call remains active until its final state is reconciled.
        if run["status"] == "needs_attention":
            try:
                return self.clock() < datetime.fromisoformat(run["config"]["deadlineUtc"]).timestamp() + 60
            except (KeyError, ValueError):
                return True
        return run["status"] in ACTIVE

    def has_active_gpu(self) -> bool:
        return any(run["config"].get("workerPhase") == "design" and run["config"].get("workflow") == "protein-binder" and self._is_active(run)
                   for run in self.store.operational_runs())

    def _check_gpu(self):
        if any(self._is_active(run) and (run["config"].get("workerPhase") != "design" or run["config"].get("workflow") == "protein-binder")
               for run in self.store.operational_runs()):
            raise DesignUnavailable("Stop or finish the active GPU job before starting protein-binder design.")

    def _snapshot(self, request: dict) -> tuple[dict, bytes]:
        run = self.store.get_run(request["sourceRunId"])
        frame = self.store.get_frame(run["runId"], request["frameSeq"])
        topology = run.get("topology") or {}
        if topology.get("metadata", {}).get("developmentFixture") or frame.get("analysisStatus") != "complete":
            raise ValueError("Design requires a completed fpocket measurement on an exact MD frame")
        pocket = next((p for p in frame.get("pockets", []) if p.get("id") == request["pocketId"]), None)
        if pocket is None:
            raise ValueError("The selected pocket was not measured on this exact frame")
        analysis = frame.get("analysis", {})
        detector = analysis.get("detector", pocket.get("detector"))
        detector_name = detector.get("name", "") if isinstance(detector, dict) else str(detector or "")
        if not detector_name.lower().startswith("fpocket"):
            raise ValueError("Design requires measured fpocket geometry; heuristic fixture overlays are excluded")
        if pocket.get("frameSeq", frame["seq"]) != frame["seq"]:
            raise ValueError("Pocket frame identity mismatch")
        for key, expected in {"runId": run["runId"], "segmentId": frame["segmentId"], "frameSeq": frame["seq"], "frameId": frame["frameId"]}.items():
            if key in analysis and analysis[key] != expected:
                raise ValueError("Pocket analysis provenance mismatch")
        points = np.asarray(pocket.get("points", []), dtype=float)
        if points.ndim != 2 or points.shape[1] != 3 or len(points) < 1 or not np.isfinite(points).all():
            raise ValueError("Selected site has no finite measured geometry")
        topology_hash = topology.get("metadata", {}).get("topologyHash") or frame.get("topologyHash")
        if topology_hash and frame.get("topologyHash", topology_hash) != topology_hash:
            raise ValueError("Frame topology identity mismatch")
        if not frame.get("provenanceId") or not (frame.get("segmentProvenancePath") or frame.get("provenancePath")):
            raise ValueError("Selected frame is missing its immutable segment provenance")
        package = create_export(self.store, run["runId"], frame["seq"], request["pocketId"], request["workflow"])
        try:
            raw_zip = package["path"].read_bytes()
            with ZipFile(package["path"]) as archive:
                provenance = json.loads(archive.read("provenance.json"))
                protein_pdb = archive.read("protein.pdb").decode()
                exact_frame = json.loads(archive.read("frame.json"))
            summary = {"runId": run["runId"], "targetId": run["targetId"], "segmentId": frame["segmentId"],
                       "frameSeq": frame["seq"], "frameId": frame["frameId"], "timePs": frame["timePs"], "pocketId": request["pocketId"],
                       "coordinateUnit": "angstrom", "coordinateSha256": provenance["coordinateSha256"],
                       "topologyHash": topology_hash, "topologySha256": _sha(_json_bytes(topology)),
                       "pocketSha256": _sha(_json_bytes(pocket)), "provenanceSha256": _sha(_json_bytes(provenance))}
            source = {"schemaVersion": 1, **summary, "atoms": topology["atoms"], "xyz": exact_frame["xyz"],
                      "coordinates": exact_frame["xyz"], "proteinPdb": protein_pdb, "pocket": pocket, "provenance": provenance,
                      "topology": topology, "frame": exact_frame, "summary": summary, "sourcePackageSha256": _sha(raw_zip)}
            return source, raw_zip
        finally:
            package["path"].unlink(missing_ok=True)

    def health(self) -> dict:
        health = self.bridge.health()
        config = self.bridge.config() if hasattr(self.bridge, "config") else {}
        deployed = config.get("designDeployed") is True or (self.injected_transport and not hasattr(self.bridge, "config"))
        ready = bool(deployed and all(health.get(k) for k in ("modalConfigured", "deployed", "budgetConfirmed")))
        return {"canDesign": ready and self.store.budget()["availableUsd"] > 0, "deployed": deployed,
                "reason": None if ready else ("Deploy the private design workers before launching candidates." if not deployed else health.get("reason")),
                "workflows": {key: {"engine": value["engine"], "hourlyRateUsd": value["hourlyRateUsd"], "maxWallSeconds": value["maxWallSeconds"]} for key, value in WORKFLOWS.items()}}

    def create(self, request: dict) -> dict:
        estimate = self.estimate(request)
        if estimate["workflow"] == "protein-binder" and not estimate["options"]["surfaceAcknowledged"]:
            raise ValueError("Protein binders need an accessible surface site. Confirm the selected site's surface accessibility before launching.")
        health = self.bridge.health()
        if not self.health()["deployed"]:
            raise DesignUnavailable("Deploy the private design workers before launching candidates.")
        if not all(health.get(k) for k in ("modalConfigured", "deployed", "budgetConfirmed")):
            raise DesignUnavailable(health.get("reason") or "Configure private Modal workers and the workspace budget before launching design.")
        source, source_zip = self._snapshot(estimate)
        if estimate["workflow"] == "protein-binder":
            from .protein_design import assess_surface_accessibility
            accessibility = assess_surface_accessibility(source)
            if not accessibility["eligible"]:
                raise DesignUnavailable("No open route was found for this surface-site screen. Choose small-molecule design for this cavity, or select an exposed site. No compute was reserved.")
        else:
            from .small_molecule_design import docking_box, validate_source
            validate_source(source)
            docking_box(source["pocket"])
        source_raw = _json_bytes(source)
        source_sha = _sha(source_raw)
        design_id = str(uuid.uuid4())
        now = self.clock()
        config = {"targetId": source["targetId"], "phase": "production", "workerPhase": "design",
                  "segmentId": str(uuid.uuid4()), "workflow": estimate["workflow"], "engine": estimate["engine"],
                  "sourceRunId": estimate["sourceRunId"], "frameSeq": estimate["frameSeq"], "pocketId": estimate["pocketId"],
                  "source": source["summary"], "sourceSha256": source_sha, "options": estimate["options"],
                  "wallSeconds": estimate["options"]["wallSeconds"], "startupAllowanceSeconds": 60,
                  "hourlyRateUsd": estimate["hourlyRateUsd"], "reservationUsd": estimate["reservationUsd"],
                  "deadlineUtc": datetime.fromtimestamp(now + estimate["options"]["wallSeconds"], timezone.utc).isoformat()}
        with self.store.run_lock("compute-admission"):
            if estimate["workflow"] == "protein-binder":
                self._check_gpu()
            self.store.create_run(config, estimate["reservationUsd"], run_id=design_id, status="dispatching")
        try:
            directory = self.store.root / "designs" / design_id
            directory.mkdir(parents=True, exist_ok=False, mode=0o700)
            (directory / "source.json").write_bytes(source_raw)
            (directory / "source.zip").write_bytes(source_zip)
            self.store.save_artifact(design_id, f"designs/{design_id}/source.json", source_raw, source_sha, "design-source")
            self.store.save_artifact(design_id, f"designs/{design_id}/source.zip", source_zip, _sha(source_zip), "design-source-package")
        except Exception:
            self.store.update_run(design_id, status="failed", error="Could not persist exact design input; no cloud dispatch attempted.")
            self.store.settle(design_id, 0)
            raise
        job = {**config, "runId": design_id, "source": source,
               "options": {**config["options"], "candidateLimit": config["options"]["candidateCount"]}}
        try:
            call_id = self.transport.spawn(WORKFLOWS[estimate["workflow"]]["function"], job)
            if not isinstance(call_id, str) or not call_id:
                raise ValueError("Design dispatch did not return its invocation identity")
            self.store.update_run(design_id, status="running", call_id=call_id)
        except Exception as exc:
            self.store.update_run(design_id, status="needs_attention", error="Cloud dispatch was not confirmed. Its reservation is retained; reconciliation will recover committed results. Do not retry this job blindly.")
            raise DesignDispatchError(design_id, f"Design dispatch was not confirmed ({type(exc).__name__}); inspect this job before trying again.") from exc
        return self.get(design_id)

    def _run(self, design_id: str) -> dict:
        run = self.store.get_run(_valid_id(design_id, "design identifier"))
        if run["config"].get("workerPhase") != "design":
            raise KeyError(design_id)
        return run

    def list(self, include_results: bool = False, target_id: str | None = None,
             source_run_id: str | None = None, pocket_id: int | None = None) -> list[dict]:
        clauses = ["json_extract(config,'$.workerPhase')='design'"]
        params = []
        for field, value in (("targetId", target_id), ("sourceRunId", source_run_id), ("pocketId", pocket_id)):
            if value is not None:
                clauses.append(f"json_extract(config,'$.{field}')=?")
                params.append(value)
        with self.store.connect() as db:
            ids = [row["id"] for row in db.execute("SELECT id FROM runs WHERE " + " AND ".join(clauses) + " ORDER BY created DESC LIMIT 100", params)]
        return [self.get(design_id, include_result=include_results) for design_id in ids]

    def _cached(self, run_id: str, path: str) -> bytes | None:
        with self.store.connect() as db:
            artifact = db.execute("SELECT local_path,sha256 FROM artifacts WHERE run_id=? AND remote_path=?", (run_id, path)).fetchone()
        if artifact is None:
            return None
        raw = (self.store.root / artifact["local_path"]).read_bytes()
        if _sha(raw) != artifact["sha256"]:
            raise ValueError("Cached design artifact checksum mismatch")
        return raw

    def get(self, design_id: str, include_result: bool = True) -> dict:
        run = self._run(design_id)
        result = None
        result_path = run["metadata"].get("designResultPath")
        if result_path and include_result:
            raw = self._cached(design_id, result_path)
            if raw is not None:
                result = json.loads(raw)
        return {**run, "designId": design_id, "workflow": run["config"]["workflow"], "source": run["config"]["source"],
                "sourceSha256": run["config"]["sourceSha256"], "options": run["config"]["options"],
                "reservationUsd": run["config"]["reservationUsd"], "maximumCostUsd": run["config"]["reservationUsd"], "result": result}

    def source(self, design_id: str) -> dict:
        run = self._run(design_id)
        raw = (self.store.root / "designs" / design_id / "source.json").read_bytes()
        if _sha(raw) != run["config"]["sourceSha256"]:
            raise ValueError("Immutable design source checksum mismatch")
        return json.loads(raw)

    def source_trajectory(self, design_id: str) -> dict:
        source = self.source(design_id)
        return {**source["topology"], "schemaVersion": 2, "runId": source["runId"], "frames": [source["frame"]],
                "frameCount": 1, "status": "design-snapshot", "nextAfter": source["frameSeq"],
                "metadata": {**source["topology"].get("metadata", {}), "coordinateUnit": "angstrom", "designSnapshot": True}}

    def cancel(self, design_id: str, force: bool = False) -> dict:
        with self.store.run_lock(design_id):
            run = self._run(design_id)
            if run["status"] in DESIGN_TERMINAL:
                return self.get(design_id)
            self.transport.cancel(design_id, run.get("callId"), force=force)
            self.store.update_run(design_id, status="cancelled" if force else "stopping",
                                  metadata={**run["metadata"], "cancelRequestedAt": self.clock(), "forced": force})
            if force:
                self.store.settle(design_id)
        return self.get(design_id)

    @staticmethod
    def _remote_path(run_id: str, path: Any) -> str:
        if not isinstance(path, str) or not path or len(path) > 500 or "\\" in path:
            raise ValueError("Invalid design artifact path")
        parsed = PurePosixPath(path)
        if parsed.is_absolute() or any(part in {".", ".."} for part in path.split("/")) or "//" in path or not path.startswith(f"designs/{run_id}/"):
            raise ValueError("Design artifact path must stay inside its own run")
        return path

    def _manifest(self, run: dict, raw: bytes) -> None:
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ValueError("Design manifest exceeds size limit")
        manifest = json.loads(raw)
        config, run_id = run["config"], run["runId"]
        if manifest.get("schemaVersion") != 1 or manifest.get("runId") != run_id or manifest.get("sourceSha256") != config["sourceSha256"]:
            raise ValueError("Design manifest source identity mismatch")
        status = manifest.get("status")
        if status not in DESIGN_TERMINAL | {"running", "stopping", "queued"}:
            raise ValueError("Unknown design manifest status")
        if run["status"] in DESIGN_TERMINAL and status not in DESIGN_TERMINAL:
            return
        metadata = {**run["metadata"], "designProgress": manifest.get("progress", {}), "worker": manifest}
        if status not in DESIGN_TERMINAL:
            self.store.update_run(run_id, status="stopping" if run["status"] == "stopping" else status, metadata=metadata)
            return
        artifacts = manifest.get("artifacts", [])
        if not isinstance(artifacts, list) or len(artifacts) > MAX_ARTIFACTS:
            raise ValueError("Invalid design artifact list")
        verified, total = {}, 0
        for artifact in artifacts:
            path = self._remote_path(run_id, artifact.get("path"))
            if path in verified:
                raise ValueError("Duplicate design artifact path")
            digest = artifact.get("sha256", "")
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise ValueError("Invalid design artifact checksum")
            data = self._cached(run_id, path)
            if data is None:
                data = self.transport.read(path, max_bytes=MAX_ARTIFACT_BYTES)
            total += len(data)
            if len(data) > MAX_ARTIFACT_BYTES or total > MAX_TOTAL_BYTES:
                raise ValueError("Design artifacts exceed size limit")
            if _sha(data) != digest:
                raise ValueError("Design artifact checksum mismatch")
            verified[path] = (artifact, data)
        result_path = manifest.get("resultPath")
        if result_path:
            result_path = self._remote_path(run_id, result_path)
            if result_path not in verified:
                raise ValueError("Design result must be a checksummed artifact")
            result = json.loads(verified[result_path][1])
            if (result.get("schemaVersion") != 1 or result.get("runId") != run_id or result.get("sourceSha256") != config["sourceSha256"]
                    or result.get("workflow") != config["workflow"]):
                raise ValueError("Design result source identity mismatch")
            candidates = result.get("candidates")
            if not isinstance(candidates, list) or len(candidates) > 100:
                raise ValueError("Invalid design candidate list")
            seen = set()
            for candidate in candidates:
                identifier = _valid_id(candidate.get("id"), "candidate identifier")
                if identifier in seen:
                    raise ValueError("Duplicate design candidate identity")
                seen.add(identifier)
                for path_key in ("sdfPath", "pdbPath", "complexPath", "cifPath", "fastaPath", "metricsPath"):
                    if candidate.get(path_key) and candidate[path_key] not in verified:
                        raise ValueError("Candidate structure must be a checksummed artifact")
                score = candidate.get("score")
                if score is not None and (isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score)):
                    raise ValueError("Candidate scores must be finite numbers")
                poses = candidate.get("poses", [])
                if not isinstance(poses, list) or len(poses) > 20:
                    raise ValueError("Invalid design pose list")
                for pose in poses:
                    atom_count = len(pose.get("atoms", []))
                    if not 1 <= atom_count <= 20_000:
                        raise ValueError("Design pose atom count exceeds limits")
                    for bond in pose.get("bonds", []):
                        # Viewer bonds are index pairs; an optional bond order
                        # may follow. Never permit an index outside atom order.
                        if not isinstance(bond, (list, tuple)) or len(bond) < 2 or any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < atom_count for i in bond[:2]):
                            raise ValueError("Design bond index does not match pose atom order")
                    pose_score = pose.get("score")
                    if pose_score is not None and (isinstance(pose_score, bool) or not isinstance(pose_score, (int, float)) or not math.isfinite(pose_score)):
                        raise ValueError("Pose scores must be finite numbers")
                    xyz = np.asarray(pose.get("xyz", []), dtype=float)
                    if xyz.shape != (len(pose.get("atoms", [])), 3) or not np.isfinite(xyz).all():
                        raise ValueError("Candidate coordinates must be finite Angstrom triples in atom order")
                    if pose.get("coordinateUnit", "angstrom") != "angstrom":
                        raise ValueError("Candidate coordinates must use Angstroms")
            metadata["designResultPath"] = result_path
        elif status in {"completed", "partial"}:
            raise ValueError("A completed design must provide its checksummed result")
        # Validate everything before publishing any result to the UI.
        for path, (artifact, data) in verified.items():
            self.store.save_artifact(run_id, path, data, artifact["sha256"], "design-" + str(artifact.get("kind", "artifact")))
        self.store.save_artifact(run_id, f"designs/{run_id}/manifest.json", raw, _sha(raw), "design-manifest")
        self.store.update_run(run_id, status=status, metadata=metadata, error=manifest.get("error") or "")
        self.store.settle(run_id)  # CPU startup/idle and GPU loading are included conservatively.

    def reconcile(self, design_id: str | dict) -> dict:
        design_id = design_id["runId"] if isinstance(design_id, dict) else design_id
        with self.store.run_lock(design_id):
            run = self._run(design_id)
            manifest_path = f"designs/{design_id}/manifest.json"
            cached = self._cached(design_id, manifest_path)
            if cached is not None:
                return self.get(design_id)
            try:
                raw = self.transport.read(manifest_path, max_bytes=MAX_MANIFEST_BYTES)
            except FileNotFoundError:
                raw = None
            if raw is not None:
                self._manifest(run, raw)
                run = self._run(design_id)
                if run["status"] in DESIGN_TERMINAL:
                    return self.get(design_id)
            if not run.get("callId") and run["status"] == "dispatching" and self.clock() > datetime.fromisoformat(run["config"]["deadlineUtc"]).timestamp() + 60:
                self.store.update_run(design_id, status="needs_attention", error="Design dispatch has no confirmed invocation and its deadline elapsed. Reservation retained; no automatic retry.")
                self.store.settle(design_id)
            if run.get("callId") and run["status"] not in DESIGN_TERMINAL:
                try:
                    result = self.transport.poll(run["callId"])
                except DesignExecutionFailed as exc:
                    self.store.update_run(design_id, status="failed", error=str(exc))
                    self.store.settle(design_id)
                else:
                    if result is not None:
                        # A return value is only a notification. The committed,
                        # verified manifest remains authoritative for structures.
                        self.store.update_run(design_id, status="needs_attention", metadata={**run["metadata"], "workerResult": result},
                                              error="Cloud invocation returned; awaiting its committed design manifest.")
                        self.store.settle(design_id)
        return self.get(design_id)

    def export(self, design_id: str, candidate_id: str | None = None) -> dict:
        run = self.get(design_id)
        result = run.get("result")
        if result is None:
            raise DesignUnavailable("Design results are not available yet")
        source = self.source(design_id)
        candidate = None
        if candidate_id is not None:
            candidate_id = _valid_id(candidate_id, "candidate identifier")
            candidate = next((row for row in result["candidates"] if row["id"] == candidate_id), None)
            if candidate is None:
                raise KeyError(candidate_id)
        export_id = uuid.uuid4().hex
        directory = self.store.root / "exports"
        directory.mkdir(exist_ok=True)
        path = directory / (export_id + ".zip")
        raw_zip = (self.store.root / "designs" / design_id / "source.zip").read_bytes()
        if _sha(raw_zip) != source["sourcePackageSha256"]:
            raise ValueError("Immutable source package checksum mismatch")
        # API paths address private Volume artifacts. Exported JSON must instead
        # resolve to actual ZIP members while leaving the immutable API result intact.
        selected_result = json.loads(json.dumps({**result, "candidates": [candidate]} if candidate else result))
        exported_paths = {}
        for row in selected_result["candidates"]:
            for key in ("sdfPath", "pdbPath", "complexPath", "cifPath", "fastaPath", "metricsPath"):
                if row.get(key):
                    remote = self._remote_path(design_id, row[key])
                    member = "results/" + remote.removeprefix(f"designs/{design_id}/")
                    exported_paths[remote] = member
                    row[key] = member
        selected_result["artifactPathMap"] = exported_paths
        with ZipFile(path, "w", ZIP_DEFLATED) as archive:
            archive.writestr("source.zip", raw_zip)
            archive.writestr("source.json", _json_bytes(source))
            archive.writestr("design-results.json", _json_bytes(selected_result))
            archive.writestr("job-provenance.json", _json_bytes({key: run[key] for key in ("runId", "status", "config", "metadata")}))
            manifest = run["metadata"].get("worker", {})
            selected_paths = {candidate.get(key) for key in ("sdfPath", "pdbPath", "complexPath", "cifPath", "fastaPath", "metricsPath")} if candidate else None
            for artifact in manifest.get("artifacts", []):
                remote = self._remote_path(design_id, artifact["path"])
                if selected_paths is not None and remote not in selected_paths:
                    continue
                data = self._cached(design_id, remote)
                if data is None or _sha(data) != artifact["sha256"]:
                    raise ValueError("Design export artifact checksum mismatch")
                archive.writestr("results/" + remote.removeprefix(f"designs/{design_id}/"), data)
            archive.writestr("README.md", "# Predicted design candidates\n\nThese candidates were computed against the exact source frame in source.zip. The original float32 coordinates, detector geometry and provenance are included.\n\nDocking scores rank poses within this calculation; model confidence describes a prediction. Neither establishes binding, selectivity, safety or experimental affinity. Protein-binder target conformations may relax during prediction; retain the source and reported alignments when interpreting poses.\n")
        return {"exportId": export_id, "filename": f"{run['targetId']}-{run['workflow']}-{design_id[:8]}.zip", "url": f"/api/exports/{export_id}/download", "path": path}
