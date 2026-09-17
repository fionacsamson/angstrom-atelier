"""Local, budgeted command line workflow. Importing this module starts no cloud work."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
import uuid

import numpy as np

from .bridge import ModalBridge
from .store import BudgetExceeded, Store, TERMINAL


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def data_directory():
    return Path(os.environ.get("ANGSTROM_DATA_DIR", Path(__file__).resolve().parents[1]/".atelier")).expanduser().resolve()


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    temporary.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")
    temporary.chmod(0o600)
    temporary.replace(path)


def update_config(root: Path, changes: dict):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root/"config.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        path = root/"config.json"
        current = json.loads(path.read_text()) if path.exists() else {}
        current.update(changes)
        write_json(path, current)
    return current


def read_config(root):
    path = root/"config.json"
    return json.loads(path.read_text()) if path.exists() else {}


def persisted_runs(store):
    """Internal campaign/report iteration is independent of the UI's recent list."""
    with store.connect() as db:
        identifiers = [row["id"] for row in db.execute("SELECT id FROM runs ORDER BY created DESC")]
    for run_id in identifiers:
        yield store.get_run(run_id)


def require_cloud(bridge, production=False, target_id=None):
    health = bridge.health()
    for key, message in [("modalConfigured", "Authenticate with: python -m modal setup"),
                         ("deployed", "Deploy the private workers with: python -m backend.cli deploy"),
                         ("budgetConfirmed", "Set the Modal workspace cap to at most $50, then record the actual cap with the budget command")]:
        if not health[key]:
            raise ValueError(message)
    rate = bridge.config().get("hourlyRateUsd", 0)
    if not isinstance(rate, (int, float)) or not math.isfinite(rate) or not 0 < rate <= 100:
        raise ValueError("Record a confirmed combined GPU/CPU hourly cost ceiling with the budget command")
    if production and target_id not in health.get("approvedTargetIds", []):
        raise ValueError(f"{target_id} needs a completed preparation and passing protocol review")


def invocation_config(target_id, seed, phase, wall_seconds, duration_ns, rate, **extras):
    if not 10 <= wall_seconds <= 1800:
        raise ValueError("Each invocation must be bounded to 10–1800 seconds")
    if not 1 <= seed <= 2147483646 or not 0 < duration_ns <= 50:
        raise ValueError("Invalid seed or duration")
    start = datetime.now(timezone.utc)
    return {"targetId": target_id, "seed": seed, "phase": phase, "wallSeconds": wall_seconds,
            "durationNs": duration_ns, "segmentId": str(uuid.uuid4()), "requestedAt": start.isoformat(),
            "deadlineUtc": (start+timedelta(seconds=wall_seconds)).isoformat(), "hourlyRateUsd": rate,
            "reservationUsd": rate*wall_seconds/3600, **extras}


def _relative_remote(path):
    value = str(path)
    if value.startswith("/runs/"):
        value = value[len("/runs/"):]
    value = value.lstrip("/")
    if ".." in Path(value).parts:
        raise ValueError("Remote path escapes the artifact volume")
    return value


def download_preparation(store: Store, result: dict):
    import modal

    remote = _relative_remote(result["preparationPath"])
    if remote.endswith("/preparation.json"):
        remote = remote.rsplit("/", 1)[0]
    volume = modal.Volume.from_name("angstrom-runs")
    manifest = json.loads(ModalBridge._read(volume, remote+"/preparation.json"))
    destination = store.root/remote
    destination.mkdir(parents=True, exist_ok=True)
    needed = ["preparation.json", "topology.json", "initial-positions.npy", "solvated.pdb", "system.xml"]
    if manifest.get("targetDefinition", {}).get("builtin") is False:
        needed.append("source.pdb")
    if manifest.get("complete"):
        needed.append("reference.npy")
    for name in needed:
        (destination/name).write_bytes(ModalBridge._read(volume, remote+"/"+name))
    # Portable final state and binary checkpoint stay durable in the private Volume.
    write_json(destination/"download.json", {"remotePreparationPath": remote, "downloadedAt": now_iso(),
                                             "preparationHash": manifest["preparationHash"]})
    return destination/"preparation.json"


def await_run(store: Store, bridge, run_id: str):
    """Wait with progress while reconciling measured chunks; never silently retry."""
    import modal

    run = store.get_run(run_id)
    if not run.get("callId"):
        recovered = recover_run(store, bridge, run_id)
        if recovered["status"] in TERMINAL - {"needs_attention"}:
            return recovered
        raise ValueError("The cloud call ID is unknown. Reconcile durable artifacts; do not blindly relaunch")
    call = modal.FunctionCall.from_id(run["callId"])
    deadline = datetime.fromisoformat(run["config"]["deadlineUtc"]).timestamp()
    next_progress = 0
    try:
        while time.time() < deadline+120:
            if run["config"].get("workerPhase") != "prepare":
                try:
                    bridge.reconcile(store.get_run(run_id))
                except (modal.exception.ConnectionError, modal.exception.TimeoutError, modal.exception.ServiceError,
                        modal.exception.InternalError):
                    pass
            try:
                result = call.get(timeout=2)
                if not isinstance(result, dict):
                    raise ValueError("Unexpected cloud worker response")
                current = store.get_run(run_id)
                store.update_run(run_id, status=result.get("status", "completed"), metadata={**current["metadata"], "worker": result})
                store.settle(run_id)
                if result.get("preparationPath"):
                    path = download_preparation(store, result)
                    current = store.get_run(run_id)
                    store.update_run(run_id, metadata={**current["metadata"], "localPreparationPath": str(path)})
                    print(f"Preparation diagnostics saved to {path}")
                else:
                    result_run = run["config"].get("parentRunId", run_id)
                    bridge.reconcile(store.get_run(result_run))
                return store.get_run(run_id)
            except (TimeoutError, modal.exception.TimeoutError):
                if time.monotonic() >= next_progress:
                    current = store.get_run(run_id)
                    print(f"{run_id}: {current['status']}, {current['frameCount']} durable frames", flush=True)
                    next_progress = time.monotonic()+15
            except (modal.exception.ConnectionError, modal.exception.ServiceError, modal.exception.InternalError):
                time.sleep(2)  # Retry observation of the same call, never its dispatch.
        recovered = recover_run(store, bridge, run_id)
        if recovered["status"] in TERMINAL - {"needs_attention"}:
            return recovered
        raise ValueError("Cloud completion is unresolved; reservation retained. Use recover with this run ID")
    except KeyboardInterrupt:
        try:
            bridge.cancel(store.get_run(run_id))
        finally:
            print(f"Stop requested for {run_id}; original cloud deadline remains active", file=sys.stderr)
        raise
    except Exception:
        current = store.get_run(run_id)
        if current["status"] not in TERMINAL:
            store.update_run(run_id, status="needs_attention", error="Cloud response unresolved; reservation retained")
        raise


def recover_run(store: Store, bridge, run_id: str):
    """Inspect existing cloud work without dispatching, extending or refunding it.

    Unlike an active waiter, recovery has no deadline gate: immutable artifacts
    and completed function results remain useful after the original allowance.
    """
    import modal

    completed_states = {"completed", "cancelled", "failed", "paused_deadline", "pending_review", "preparation_incomplete", "wall_limit"}
    with store.run_lock(run_id):
        run = store.get_run(run_id)
        if run["phase"] == "fixture":
            return run
        inspected = store.get_run(run["config"]["parentRunId"]) if run["config"].get("parentRunId") else run
        artifact_run_id = inspected["runId"]
        runs_volume = modal.Volume.from_name("angstrom-runs")
        analysis_volume = modal.Volume.from_name("angstrom-analysis")
        issues, marker, result = [], None, None
        artifacts_verified = 0
        try:
            for path in sorted(bridge._paths(runs_volume, f"runs/{artifact_run_id}/chunks")):
                if path.endswith(".json"):
                    bridge._ingest_chunk(inspected, runs_volume, path)
                    artifacts_verified += 1
            for path in sorted(bridge._paths(analysis_volume, f"runs/{artifact_run_id}/analysis")):
                if not path.endswith(".json"):
                    continue
                raw = bridge._read(analysis_volume, path)
                analysis = json.loads(raw)
                if analysis.get("runId", artifact_run_id) != artifact_run_id:
                    raise ValueError("Analysis artifact belongs to another run")
                try:
                    store.set_analysis(artifact_run_id, analysis["frameSeq"], analysis)
                except KeyError:
                    issues.append("An analysis artifact's coordinate frame is still unavailable")
                    continue
                store.save_artifact(artifact_run_id, path, raw, kind="analysis")
                artifacts_verified += 1
        except Exception as exc:
            issues.append(f"Artifact reconciliation unavailable ({type(exc).__name__})")
        try:
            observed = json.loads(bridge._read(runs_volume, f"runs/{run_id}/status.json"))
            if observed.get("runId") == run_id and observed.get("segmentId") == run["config"]["segmentId"]:
                marker = observed
            else:
                issues.append("Ignored a status marker for another run or segment")
        except FileNotFoundError:
            pass
        except Exception as exc:
            issues.append(f"Status marker unavailable ({type(exc).__name__})")
        call_checked = False
        if run.get("callId"):
            call_checked = True
            try:
                observed = modal.FunctionCall.from_id(run["callId"]).get(timeout=0)
                if not isinstance(observed, dict):
                    issues.append("The existing call returned an unexpected result")
                elif observed.get("runId", run_id) != run_id or observed.get("segmentId", run["config"]["segmentId"]) != run["config"]["segmentId"]:
                    issues.append("Ignored a call result for another run or segment")
                else:
                    result = observed
            except (TimeoutError, modal.exception.TimeoutError):
                issues.append("The existing cloud call has not returned a result")
            except Exception as exc:
                issues.append(f"Existing call result unavailable ({type(exc).__name__})")
        confirmed = result if result and result.get("status") in completed_states else marker if marker and marker.get("status") in completed_states else None
        current = store.get_run(run_id)
        recovery = {"checkedAt": now_iso(), "callChecked": call_checked, "matchingStatusMarker": marker is not None,
                    "artifactManifestsVerified": artifacts_verified, "issues": issues,
                    "freshDispatch": False, "deadlineExtended": False, "newReservation": False}
        metadata = {**current["metadata"], "recovery": recovery}
        if confirmed:
            metadata["worker"] = confirmed
            store.update_run(run_id, status=confirmed["status"], error="", metadata=metadata)
            # Unknown combined billing remains conservatively charged in full.
            # The original deadline and reservation are never replaced.
            store.settle(run_id)
            if confirmed.get("preparationPath"):
                try:
                    local_path = download_preparation(store, confirmed)
                    metadata["localPreparationPath"] = str(local_path)
                    store.update_run(run_id, metadata=metadata)
                except Exception as exc:
                    recovery["issues"].append(f"Preparation download unavailable ({type(exc).__name__})")
                    store.update_run(run_id, metadata=metadata)
        elif current["status"] in completed_states:
            # Previously confirmed completion is not undone by expired deadlines
            # or a later network outage during this additional inspection.
            store.update_run(run_id, metadata=metadata)
        else:
            store.update_run(run_id, status="needs_attention", metadata=metadata,
                             error="Original invocation completion remains unverified; reservation retained; no new work dispatched")
        return store.get_run(run_id)


def submit_preparation(store, bridge, target_id, seed=42, wall_seconds=1800, prior=None, wait=True):
    import modal
    from .targets import target_by_id

    target = target_by_id(target_id)
    require_cloud(bridge)
    context = {"workerPhase": "prepare"}
    if prior:
        result = prior["metadata"].get("worker", {})
        if not result.get("preparationPath"):
            raise ValueError("Prior invocation has no durable preparation path")
        context.update(preparationPath=result["preparationPath"], preparationHash=result["preparationHash"])
        seed = prior["config"]["seed"]
    config = invocation_config(target["id"], seed, "calibration", wall_seconds, 5, bridge.config()["hourlyRateUsd"], **context)
    run = store.reserve_continuation(prior["runId"], config, config["reservationUsd"]) if prior else store.create_run(config, config["reservationUsd"])
    job = {**config, "runId": run["runId"], "phase": "prepare"}
    try:
        call = modal.Function.from_name("angstrom-atelier", "simulate").spawn(job)
        store.update_run(run["runId"], call_id=call.object_id, status="running")
    except Exception:
        store.update_run(run["runId"], status="needs_attention", error="Preparation launch uncertain; reservation retained")
        raise
    print(f"Preparation {run['runId']}; reserved ${config['reservationUsd']:.4f}", flush=True)
    return await_run(store, bridge, run["runId"]) if wait else store.get_run(run["runId"])


def preparation_checks(path: Path):
    """Engineering suitability gates; passing does not establish thermodynamic convergence."""
    from .simulation import PROTOCOL, preparation_identity
    from .targets import resolve_target, target_definition_hash, residue_key

    manifest = json.loads(path.read_text())
    target = resolve_target(manifest["targetId"], manifest.get("targetDefinition"))
    failures, observations = [], {}
    def check(ok, message):
        if not ok:
            failures.append(message)
    check(manifest.get("complete") is True, "The full equilibration protocol is incomplete")
    check(manifest.get("minimizationComplete") is True, "Energy minimization has not completed")
    check(manifest.get("protocol") == PROTOCOL, "The preparation protocol differs from explicit-v1")
    check(manifest.get("sourceSha256") == target["sourceSha256"], "The pinned source checksum does not match")
    check(manifest.get("stageIndex") == len(PROTOCOL["stages"]) and manifest.get("stageSteps") == 0,
          "The final equilibration stage was not completed")
    if target.get("builtin") is False:
        check(manifest.get("targetDefinitionHash") == target_definition_hash(target), "Imported target definition checksum does not match")
        source_path = path.parent/"source.pdb"
        check(source_path.is_file() and hashlib.sha256(source_path.read_bytes()).hexdigest() == target["sourceSha256"],
              "The imported source coordinate artifact checksum does not verify")
        check(not manifest.get("missingResidues"), "Unreviewed sequence gaps were modeled in the imported target")
    calculated = preparation_identity(manifest)
    check(calculated == manifest.get("preparationHash"), "Preparation identity hash does not verify")
    initial = path.parent/"initial-positions.npy"
    check(initial.is_file() and hashlib.sha256(initial.read_bytes()).hexdigest() == manifest["initialPositionsSha256"],
          "The initial coordinate artifact checksum does not verify")
    samples = manifest.get("diagnostics", [])
    keys = ["timePs", "potentialEnergyKjMol", "temperatureK", "volumeNm3", "maxProteinBondAngstrom", "minProteinBondAngstrom"]
    finite = bool(samples) and all(all(isinstance(s.get(key), (int, float)) and math.isfinite(s[key]) for key in keys) for s in samples)
    check(finite, "Missing or nonfinite simulation diagnostics")
    check({s.get("stage") for s in samples} >= {s["name"] for s in PROTOCOL["stages"]}, "Diagnostics do not cover every protocol stage")
    unrestrained = [s for s in samples if s.get("stage") == "unrestrained-npt"]
    check(len(unrestrained) >= 100, "Need at least 100 unrestrained NPT diagnostic samples")
    if finite:
        check(min(s["minProteinBondAngstrom"] for s in samples) > .8 and max(s["maxProteinBondAngstrom"] for s in samples) < 3,
              "Covalent geometry lies outside the engineering acceptance limits")
        check(all(s["volumeNm3"] > 0 for s in samples), "Nonpositive box volume")
    if finite and len(unrestrained) >= 100:
        tail = unrestrained[-50:]
        mean_t = statistics.mean(s["temperatureK"] for s in tail)
        first_v = statistics.mean(s["volumeNm3"] for s in unrestrained[:50])
        last_v = statistics.mean(s["volumeNm3"] for s in tail)
        drift = abs(last_v-first_v)/first_v if first_v > 0 else math.inf
        observations.update(final500psMeanTemperatureK=mean_t, unrestrainedVolumeDriftFraction=drift)
        check(abs(mean_t-300) <= 15, "Final 500 ps mean temperature is outside 285–315 K")
        check(drift < .05, "Unrestrained mean volume changed by at least 5%")
        check(unrestrained[-1]["timePs"] >= 1600-0.01, "Less than 1.6 ns of equilibration was recorded")
    topology_path, reference_path = path.parent/"topology.json", path.parent/"reference.npy"
    check(topology_path.is_file() and reference_path.is_file(), "Final topology and reference coordinates are required")
    if topology_path.is_file() and reference_path.is_file():
        topology = json.loads(topology_path.read_text())
        xyz = np.load(reference_path, allow_pickle=False)
        valid = xyz.shape == (len(topology["atoms"]), 3) and np.isfinite(xyz).all()
        check(valid, "Final heavy-atom coordinate array is invalid")
        check(len(topology["caIndices"]) == target["residueCount"], "The complete selected residue sequence is not present")
        if target.get("builtin") is False:
            ca_atoms = [topology["atoms"][index] for index in topology["caIndices"]]
            prepared_keys = [residue_key(a["chain"], a["resId"], a.get("insertionCode", "")) for a in ca_atoms]
            check(prepared_keys == manifest.get("sourceRecord", {}).get("residueOrder"),
                  "Imported residue identity/order changed during preparation")
            check([a["resName"] for a in ca_atoms] == manifest.get("sourceRecord", {}).get("sequence"),
                  "Imported sequence changed during preparation")
        if valid:
            bonds = topology["bonds"]
            distances = np.asarray([np.linalg.norm(xyz[a]-xyz[b]) for a, b in bonds])
            check(len(distances) > 0 and distances.min() > .8 and distances.max() < 3, "Final modeled-region covalent geometry failed")
            if target.get("disulfides") and target.get("builtin") is not False:
                sg = {int(a["resId"]): i for i, a in enumerate(topology["atoms"]) if a["name"] == "SG"}
                edges = {tuple(sorted(pair)) for pair in bonds}
                for a, b in target["disulfides"]:
                    check(a in sg and b in sg and tuple(sorted([sg[a], sg[b]])) in edges, "Required IL-2 disulfide is absent")
            if target.get("builtin") is False:
                sg = {a["residue"]: i for i, a in enumerate(topology["atoms"]) if a["name"] == "SG"}
                edges = {tuple(sorted(pair)) for pair in bonds}
                for a, b in manifest.get("disulfideResidueKeys", []):
                    check(a in sg and b in sg and tuple(sorted([sg[a], sg[b]])) in edges,
                          "A detected imported disulfide is absent from the final topology")
    observations["modeledResidues"] = manifest.get("modeledResidues", [])
    return {"decision": "rejected" if failures else "approved", "hash": calculated, "reviewer": "protocol-checks",
            "reviewedAt": now_iso(), "failures": failures, "observations": observations,
            "limitation": "Engineering preparation and geometry checks passed only where reported. These checks do not prove ensemble convergence or cryptic-pocket accessibility."}


def review_preparation(root: Path, path: Path, reason=None):
    if path.is_dir():
        path = path/"preparation.json"
    review = preparation_checks(path)
    if reason:
        review["reviewReason"] = reason
    write_json(path.parent/"review.json", review)
    print(json.dumps(review, indent=2))
    if review["decision"] != "approved":
        manifest = json.loads(path.read_text())
        approved = read_config(root).get("approvedPreparations", {})
        if approved.get(manifest["targetId"], {}).get("preparationHash") == manifest["preparationHash"]:
            approved.pop(manifest["targetId"])
            update_config(root, {"approvedPreparations": approved})
        raise ValueError("Preparation failed protocol checks; no approval was recorded")
    manifest = json.loads(path.read_text())
    provenance = path.parent/"download.json"
    remote = json.loads(provenance.read_text())["remotePreparationPath"] if provenance.exists() else f"preparations/{manifest['targetId']}/{manifest['preparationHash']}"
    config = read_config(root)
    approved = config.get("approvedPreparations", {})
    approved[manifest["targetId"]] = {"preparationPath": remote, "preparationHash": manifest["preparationHash"], "approvedPreparation": review}
    update_config(root, {"approvedPreparations": approved})
    return review


def submit_production(store, bridge, target_id, seed=42, duration_ns=5, wall_seconds=1800, prior=None, wait=True, profile=None, calibration=False,
                      campaign_context=None, on_reserved=None):
    from .targets import target_by_id

    target_id = target_by_id(target_id)["id"]
    require_cloud(bridge, production=True, target_id=target_id)
    settings = bridge.launch_configuration(target_id)
    settings["workerPhase"] = "production"
    if campaign_context:
        settings.update(campaign_context)
    if profile:
        settings["profile"] = profile
    if prior:
        worker = prior["metadata"].get("worker", prior["metadata"].get("workerResult", {}))
        if not worker.get("checkpointPath") or not worker.get("portableStatePath"):
            raise ValueError("Continuation requires a confirmed checkpoint and portable state")
        settings.update(checkpointPath=worker["checkpointPath"], portableStatePath=worker["portableStatePath"],
                        nextSeq=worker["nextSeq"])
        if worker.get("durationPs", 0)/1000 + duration_ns > 50+1e-6:
            raise ValueError("The pilot limits each replica to 50 ns of production")
        seed = prior["config"]["seed"]
    ledger_phase = prior["phase"] if prior else ("calibration" if calibration or profile == "baseline" else "production")
    config = invocation_config(target_id, seed, ledger_phase, wall_seconds, duration_ns, settings.pop("hourlyRateUsd"), **settings)
    run = store.reserve_continuation(prior["runId"], config, config["reservationUsd"]) if prior else store.create_run(config, config["reservationUsd"])
    if on_reserved:
        on_reserved(run)  # Persist campaign ownership before a cloud spawn can occur.
    try:
        call_id = bridge.launch(run)
        store.update_run(run["runId"], call_id=call_id, status="running")
    except Exception:
        store.update_run(run["runId"], status="needs_attention", error="Launch uncertain; no automatic retry or refund")
        raise
    print(f"Run {run['runId']}, segment {config['segmentId']}; reserved ${config['reservationUsd']:.4f}", flush=True)
    return await_run(store, bridge, run["runId"]) if wait else store.get_run(run["runId"])


def calibration_input(reference_id, root):
    from .targets import REFERENCE_CHECKSUMS, source_bytes

    if reference_id not in {"3DMX", "1PY2"}:
        raise ValueError("Calibration references are 3DMX and 1PY2")
    raw = source_bytes({"pdbId": reference_id, "sourceSha256": REFERENCE_CHECKSUMS[reference_id]}, root/"sources")
    lines = raw.decode().splitlines()
    protein, ligands = [], {}
    for line in lines:
        if line.startswith("ATOM  ") and line[21] == "A" and line[16] in (" ", "A"):
            protein.append(line)
        elif line.startswith("HETATM") and line[17:20].strip() not in {"HOH", "SO4", "CL", "NA"} and line[16] in (" ", "A"):
            element = line[76:78].strip()
            if element in {"H", "D"}:
                continue
            key = (line[17:20].strip(), line[21], line[22:27].strip())
            ligands.setdefault(key, []).append([float(line[30:38]), float(line[38:46]), float(line[46:54])])
    # These exact ligand identities were inspected in the pinned depositions.
    # Larger heterogens can be crystallization additives (3DMX contains HED).
    ligand_id = {"3DMX": ("BNZ", "A", "900"), "1PY2": ("FRH", "A", "201")}[reference_id]
    if ligand_id not in ligands:
        raise ValueError(f"The vetted ligand {ligand_id} is absent from {reference_id}")
    ligand = ligands[ligand_id]
    ligand_array = np.asarray(ligand)
    residues = set()
    for line in protein:
        point = np.asarray([float(line[30:38]), float(line[38:46]), float(line[46:54])])
        if np.min(np.linalg.norm(ligand_array-point, axis=1)) <= 5.0:
            residues.add(f"A:{line[22:26].strip()}:{line[26].strip()}")
    text = "\n".join(protein)+"\nEND\n"
    return {"referenceId": reference_id, "proteinPdb": text, "expectedSha256": hashlib.sha256(text.encode()).hexdigest(),
            "ligandXyz": ligand, "referenceResidues": sorted(residues), "sourceDepositionSha256": hashlib.sha256(raw).hexdigest(),
            "ligandIdentity": list(ligand_id), "referenceResidueCutoffAngstrom": 5.0}


def calibrate(store, bridge, references, wall_seconds=120):
    import modal

    require_cloud(bridge)
    results = []
    settings = bridge.config().get("calibrationSettings")
    for reference in references:
        spec = calibration_input(reference, store.root)
        cfg = invocation_config(reference, 42, "calibration", wall_seconds, 5, bridge.config()["hourlyRateUsd"], workerPhase="calibrate")
        run = store.create_run(cfg, cfg["reservationUsd"])
        try:
            call = modal.Function.from_name("angstrom-atelier", "analyze").spawn({**cfg, **spec, "runId": run["runId"], "phase": "calibrate", "calibrationSettings": settings})
            store.update_run(run["runId"], status="running", call_id=call.object_id)
            result = call.get(timeout=wall_seconds+30)
            result["referenceInputProvenance"] = {k: v for k, v in spec.items() if k not in {"proteinPdb", "ligandXyz"}}
            store.update_run(run["runId"], status=result["status"], metadata={"worker": result})
            store.settle(run["runId"])
            path = store.root/"calibrations"/f"{reference}-{run['runId']}.json"
            write_json(path, result)
            print(f"Reference calibration saved: {path}")
            results.append(result)
        except Exception:
            store.update_run(run["runId"], status="needs_attention", error="Calibration response uncertain; reservation retained")
            raise
    # Approve the documented comparison procedure, including detector misses.
    # No arbitrary overlap cutoff converts measured coverage into binding evidence.
    completed = [r["result"] for r in results if r.get("status") == "pending_review" and r.get("result")]
    hashes = {r["detector"]["settingsHash"] for r in completed}
    if len(completed) == 2 and {r["referenceId"] for r in completed} == {"3DMX", "1PY2"} and len(hashes) == 1:
        approval = {"settingsHash": hashes.pop(), "decision": "approved", "reviewer": "reference-procedure-checks", "reviewedAt": now_iso(),
                    "referenceResults": [{"referenceId": r["referenceId"], "sourceSha256": r["sourceSha256"],
                                          "bestComparison": r["comparisons"][0] if r["comparisons"] else None,
                                          "detectorLimitation": "No matching detected cavity" if not r["comparisons"] or r["comparisons"][0]["ligandAtomCoverage"] == 0 else None} for r in completed],
                    "meaning": "Reference comparisons were executed and recorded. This is not validation of affinity or short-MD pocket discovery."}
        update_config(store.root, {"approvedCalibration": approval, "calibrationSettings": settings})
    return results


def pending_analysis_count(store, run_id):
    with store.connect() as db:
        row = db.execute("SELECT COUNT(*) AS n FROM frames WHERE run_id=? AND analysis IS NULL AND json_extract(metadata,'$.analysisStatus')='pending'", (run_id,)).fetchone()
    return row["n"]


def analyze_catchup(store, bridge, run_id, wall_seconds=120):
    """Reserve a separate CPU allowance to finish analysis after an MD deadline."""
    import modal

    require_cloud(bridge)
    parent = store.get_run(run_id)
    if parent["phase"] == "fixture":
        raise ValueError("The historical heuristic fixture cannot become fpocket campaign evidence")
    volume = modal.Volume.from_name("angstrom-runs")
    manifests = sorted(path for path in bridge._paths(volume, f"runs/{run_id}/chunks") if path.endswith(".json"))
    if not manifests:
        raise ValueError("No committed trajectory chunks are available for analysis")
    cfg = invocation_config(parent["targetId"], parent["config"]["seed"], parent["phase"], wall_seconds, 5,
                            bridge.config()["hourlyRateUsd"], workerPhase="analysis", parentRunId=run_id)
    allocation = store.create_run(cfg, cfg["reservationUsd"])
    job = {**cfg, "runId": run_id, "segmentId": parent["config"]["segmentId"], "manifestPath": manifests[-1],
           "calibrationSettings": parent["config"].get("calibrationSettings"),
           "approvedCalibration": parent["config"].get("approvedCalibration")}
    print(f"Analysis catch-up {allocation['runId']} for {run_id}; reserved ${cfg['reservationUsd']:.4f}", flush=True)
    call = None
    try:
        call = modal.Function.from_name("angstrom-atelier", "analyze").spawn(job)
        store.update_run(allocation["runId"], status="running", call_id=call.object_id)
        deadline = datetime.fromisoformat(cfg["deadlineUtc"]).timestamp()
        while time.time() <= deadline+30:
            try:
                result = call.get(timeout=2)
                store.update_run(allocation["runId"], status=result.get("status", "completed"), metadata={"worker": result})
                store.settle(allocation["runId"])
                bridge.reconcile(store.get_run(run_id))
                return {"allocationRunId": allocation["runId"], "parentRunId": run_id,
                        "status": result.get("status"), "pendingFrames": pending_analysis_count(store, run_id)}
            except (TimeoutError, modal.exception.TimeoutError):
                pass
            except (modal.exception.ConnectionError, modal.exception.ServiceError, modal.exception.InternalError):
                time.sleep(2)
        recovered = recover_run(store, bridge, allocation["runId"])
        if recovered["status"] in {"completed", "paused_deadline"}:
            return {"allocationRunId": allocation["runId"], "parentRunId": run_id,
                    "status": recovered["status"], "pendingFrames": pending_analysis_count(store, run_id)}
        raise ValueError("Analysis catch-up completion is unresolved; allocation retained")
    except KeyboardInterrupt:
        if call:
            call.cancel()
        store.update_run(allocation["runId"], status="cancelled")
        store.settle(allocation["runId"])
        raise
    except Exception:
        store.update_run(allocation["runId"], status="needs_attention", error="Analysis response unresolved; reservation retained")
        raise


@contextmanager
def campaign_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root/"campaign.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another campaign coordinator is active for this local data directory") from None
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def campaign(store, bridge, wall_seconds=1800, max_ns=50, initial_only=False, max_invocations=100):
    with campaign_lock(store.root):
        try:
            return _campaign(store, bridge, wall_seconds, max_ns, initial_only, max_invocations)
        finally:
            campaign_snapshot(store)


def campaign_snapshot(store):
    """Keep local measured results current without publishing or blocking cleanup."""
    try:
        write_report(store, store.root/"reports/campaign.md")
    except Exception as exc:
        print(f"Campaign report snapshot unavailable ({type(exc).__name__}); durable jobs and artifacts remain intact", file=sys.stderr)


def _campaign(store, bridge, wall_seconds=1800, max_ns=50, initial_only=False, max_invocations=100):
    from .targets import get_targets

    targets = [t["id"] for t in get_targets()]
    for target in targets:
        require_cloud(bridge, production=True, target_id=target)
    path = store.root/"campaign.json"
    state = json.loads(path.read_text()) if path.exists() else {"schemaVersion": 1, "createdAt": now_iso(), "runs": {}}
    state.setdefault("campaignId", str(uuid.uuid4()))
    write_json(path, state)
    invocations = 0
    goals = [5] if initial_only else list(range(5, int(max_ns)+1, 5))
    for goal in goals:
        for seed in [42, 43, 44]:
            for target in targets:
                key = f"{target}:{seed}"
                if key not in state["runs"]:
                    orphans = [r for r in persisted_runs(store) if r["config"].get("campaignId") == state["campaignId"] and r["config"].get("campaignKey") == key]
                    if len(orphans) > 1:
                        raise ValueError(f"Multiple durable campaign runs exist for {key}; inspect before further spending")
                    if orphans:
                        state["runs"][key] = orphans[0]["runId"]
                        write_json(path, state)
                previous = store.get_run(state["runs"][key]) if key in state["runs"] else None
                while True:
                    # A restarted coordinator reattaches to the existing invocation
                    # before requesting analysis or deciding on a continuation.
                    if previous and previous["status"] not in {"completed", "paused_deadline"}:
                        if previous["status"] in {"queued", "running", "stopping", "needs_attention"}:
                            previous = await_run(store, bridge, previous["runId"])
                        if previous["status"] not in {"completed", "paused_deadline"}:
                            state["stopReason"] = f"Run {previous['runId']} needs inspection ({previous['status']}); no automatic replacement"
                            write_json(path, state)
                            return state
                    worker = previous["metadata"].get("worker", {}) if previous else {}
                    achieved = worker.get("durationPs", 0)/1000
                    no_progress = 0
                    while previous and (pending := pending_analysis_count(store, previous["runId"])) > 0:
                        try:
                            drained = analyze_catchup(store, bridge, previous["runId"])
                            campaign_snapshot(store)
                        except BudgetExceeded as exc:
                            state["stopReason"] = str(exc)+"; measured-frame analysis remains pending"
                            write_json(path, state)
                            return state
                        no_progress = no_progress+1 if drained["pendingFrames"] >= pending else 0
                        if no_progress >= 3:
                            state["stopReason"] = f"Run {previous['runId']} still has {drained['pendingFrames']} sampled frames awaiting analysis after three bounded attempts without progress"
                            write_json(path, state)
                            return state
                    if achieved >= goal-1e-6:
                        break
                    if invocations >= max_invocations:
                        state["stopReason"] = "Invocation limit reached; rerun campaign to continue the durable schedule"
                        write_json(path, state)
                        return state
                    if previous and previous["status"] not in {"completed", "paused_deadline"}:
                        state["stopReason"] = f"Run {previous['runId']} needs inspection ({previous['status']}); no automatic replacement"
                        write_json(path, state)
                        return state
                    try:
                        def remember(reserved):
                            state["runs"][key] = reserved["runId"]
                            state["updatedAt"] = now_iso()
                            write_json(path, state)
                        run = submit_production(store, bridge, target, seed, min(5, goal-achieved), wall_seconds, prior=previous, wait=False,
                                                campaign_context={"campaignId": state["campaignId"], "campaignKey": key}, on_reserved=remember)
                    except BudgetExceeded as exc:
                        state["stopReason"] = str(exc)
                        write_json(path, state)
                        return state
                    state["runs"][key] = run["runId"]
                    state["updatedAt"] = now_iso()
                    write_json(path, state)  # Persist selection before waiting for cloud work.
                    previous = await_run(store, bridge, run["runId"])
                    invocations += 1
                    campaign_snapshot(store)
    state["stopReason"] = "Requested production allocation completed"
    write_json(path, state)
    return state


def report_data(store):
    rows, starts, throughput = [], [], []
    historical_calibration_catchups = []
    campaign_path = store.root/"campaign.json"
    cohort = set(json.loads(campaign_path.read_text()).get("runs", {}).values()) if campaign_path.exists() else None
    for run in persisted_runs(store):
        if run["phase"] == "fixture":
            continue
        if run["config"].get("workerPhase") == "analysis" and run["config"].get("parentRunId") and run["phase"] == "production":
            try:
                if store.get_run(run["config"]["parentRunId"])["phase"] == "calibration":
                    historical_calibration_catchups.append(run["runId"])
            except KeyError:
                pass
        worker = run["metadata"].get("worker", run["metadata"].get("workerResult", {}))
        history = run["metadata"].get("segmentHistory", [])
        startup = (history[0].get("worker", {}) if history else worker).get("workerStartup")
        latency = (history[0].get("metrics", {}) if history else run["metadata"]).get("firstFrameLatencySeconds")
        is_production = run["phase"] == "production" and run["config"].get("workerPhase", "production") == "production"
        in_cohort = is_production and (cohort is None or run["runId"] in cohort)
        if latency is not None and in_cohort:
            starts.append(latency)
        if isinstance(worker.get("nsPerDay"), (int, float)) and in_cohort:
            throughput.append(worker["nsPerDay"])
        analyzed, failed, sites, lags = 0, 0, set(), []
        with store.connect() as db:
            for item in db.execute("SELECT metadata,analysis FROM frames WHERE run_id=? AND analysis IS NOT NULL", (run["runId"],)):
                analysis = json.loads(item["analysis"])
                if analysis.get("analysisStatus") == "failed":
                    failed += 1
                    continue
                analyzed += 1
                sites.update(p["id"] for p in analysis.get("pockets", []))
                frame = json.loads(item["metadata"])
                if analysis.get("analyzedAt") and frame.get("chunkCommittedAt"):
                    lags.append((datetime.fromisoformat(analysis["analyzedAt"])-datetime.fromisoformat(frame["chunkCommittedAt"])).total_seconds())
        sim_s, stream_s = worker.get("simulationSeconds"), worker.get("streamingSeconds")
        overhead = stream_s/sim_s*100 if sim_s and stream_s is not None else None
        local_lags = store.local_analysis_lags(run["runId"])
        rows.append({"runId": run["runId"], "targetId": run["targetId"], "seed": run["config"].get("seed"),
                     "phase": "baseline" if run["config"].get("profile") == "baseline" else (
                         "calibration" if run["phase"] == "calibration" and run["config"].get("workerPhase", "production") == "production"
                         else run["config"].get("workerPhase", run["phase"])), "status": run["status"],
                     "simulatedNs": worker.get("durationPs", 0)/1000, "frameCount": run["frameCount"],
                     "nsPerDay": worker.get("nsPerDay"), "firstFrameLatencySeconds": latency,
                     "firstInvocationStartup": startup,
                     "captureOverheadPercent": overhead, "analyzedFrames": analyzed, "failedAnalysisFrames": failed,
                     "pendingAnalysisFrames": pending_analysis_count(store, run["runId"]),
                     "trackedSiteCount": len(sites),
                     "scheduledCommitToAnalysisStartMedianSeconds": statistics.median(lags) if lags else None,
                     "localAnalysisAvailabilityLagMedianSeconds": statistics.median(local_lags) if local_lags else None,
                     "localAnalysisLagSamples": len(local_lags),
                     "diagnostics": worker.get("diagnostics"), "segmentHistory": run["metadata"].get("segmentHistory", []),
                     "error": run["error"]})
    production = [r for r in rows if r["phase"] == "production" and (cohort is None or r["runId"] in cohort)]
    data = {"schemaVersion": 1, "generatedAt": now_iso(), "budget": store.budget(), "runs": rows,
            "productionRuns": len(production), "completedInitialReplicas": sum(r["simulatedNs"] >= 5 for r in production) if cohort is not None else 0,
            "totalProductionNs": sum(r["simulatedNs"] for r in production),
            "productionCohort": "campaign.json run IDs" if cohort is not None else "Exploratory runs; no nine-replica campaign has been initialized",
            "excludedExploratoryRunIds": [r["runId"] for r in rows if r["phase"] == "production" and cohort is not None and r["runId"] not in cohort],
            "historicalCalibrationCatchupAllocations": historical_calibration_catchups,
            "historicalCalibrationCatchupNote": "These historical calibration analysis jobs were charged to the production ledger. Audit records are retained unchanged; new catch-up allocations inherit their parent's ledger phase." if historical_calibration_catchups else None,
            "startupMedianSeconds": statistics.median(starts) if starts else None,
            "startupRangeSeconds": [min(starts), max(starts)] if starts else None,
            "throughputMedianNsPerDay": statistics.median(throughput) if throughput else None,
            "rendering": "Not measured; requires browser benchmark on a documented reference laptop",
            "coldWarmClassification": "Worker-process first-use/reuse is recorded where available; physical CUDA cold/warm state remains unmeasured",
            "discoveryConclusion": "Pending scientific inspection of repeated runs and reference comparisons",
            "fixturesExcluded": True, "billingNote": "Ledger commitments are conservative reservations, not authoritative Modal billing. Capture overhead is not the paired baseline experiment."}
    from .observations import annotate_report
    return annotate_report(store, data)


def write_report(store, output: Path):
    data = report_data(store)
    def value(number, suffix=""):
        return "Not measured" if number is None else f"{number:.3f}{suffix}"
    lines = ["# Ångström Atelier feasibility report", "", f"Generated {data['generatedAt']}", "",
             f"Fresh production recorded: **{data['totalProductionNs']:.3f} ns**, with **{data['completedInitialReplicas']}/9** initial 5 ns replicas complete.", "",
             f"Production cohort: {data['productionCohort']}.", "",
             "Historical implicit-solvent fixture playback is excluded from all experimental results.", "",
             f"Startup median: {value(data['startupMedianSeconds'], ' s')}. Throughput median: {value(data['throughputMedianNsPerDay'], ' ns/day')}.", "",
             f"Compute commitment: ${data['budget']['committedUsd']:.4f} of $40; calibration commitment: ${data['budget']['calibrationCommittedUsd']:.4f} of $5.", "",
             "| Target | Run | Status | ns | Analyzed frames | Tracked sites |", "| --- | --- | --- | ---: | ---: | ---: |"]
    for row in data["runs"]:
        lines.append(f"| {row['targetId']} | {row['runId']} | {row['status']} | {row['simulatedNs']:.3f} | {row['analyzedFrames']} | {row['trackedSiteCount']} |")
    if not data["runs"]:
        lines.append("| — | No paid jobs recorded | Pending | — | — | — |")
    if data["historicalCalibrationCatchupNote"]:
        lines += ["", data["historicalCalibrationCatchupNote"]+" Identifiers: "+", ".join(data["historicalCalibrationCatchupAllocations"])+"."]
    excluded_exploratory = set(data["excludedExploratoryRunIds"])
    observed = [row for row in data["runs"] if row.get("observations", {}).get("eligibleForReplicaSummary")
                and row["runId"] not in excluded_exploratory]
    if observed:
        lines += ["", "## Measured cavity observations", "",
                  "Counts describe sampled cavity geometry. Detailed per-site measurements and reference overlap are retained in the accompanying JSON.", "",
                  "| Target | Seed | Coordinate frames | Analysis: successful / failed / pending | Persistent pocket observations | Preparation-sensitive observations |",
                  "| --- | ---: | ---: | ---: | ---: | ---: |"]
        for row in observed:
            observation = row["observations"]
            analysis = observation["analysis"]
            counts = f"{analysis['successfulFrames']} / {analysis['failedFrames']} / {analysis['pendingFrames']}"
            lines.append(f"| {row['targetId']} | {row['seed']} | {observation['coordinateFrames']} | {counts} | {observation['persistentPocketObservations']} | {observation['preparationSensitivePocketObservations']} |")
    lines += ["", "## Unresolved measurements", "", f"- {data['rendering']}.", f"- {data['coldWarmClassification']}.",
              "- Paired MD-only versus reporting benchmark, verified cost/ns, and structural/pocket interpretation remain pending unless separately recorded.",
              "- Infrastructure success and pocket-discovery success require separate assessments. No opening observed is an informative result.", "", data["billingNote"], ""]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines))
    write_json(output.with_suffix(".json"), data)
    return data


def parser():
    p = argparse.ArgumentParser(description="Ångström Atelier private MD feasibility workflow")
    p.add_argument("--data-dir", type=Path, default=data_directory())
    commands = p.add_subparsers(dest="command", required=True)
    commands.add_parser("setup")
    budget = commands.add_parser("budget")
    budget.add_argument("--confirm-workspace-cap", type=float)
    budget.add_argument("--hourly-rate", type=float)
    commands.add_parser("deploy")
    commands.add_parser("deploy-design")
    for name, positional in [("prepare", "target"), ("continue-preparation", "preparation"), ("run", "target"), ("continue-run", "run_id")]:
        sub = commands.add_parser(name)
        sub.add_argument(positional)
        sub.add_argument("--wall-seconds", type=int, default=1800)
        sub.add_argument("--seed", type=int, default=42)
        sub.add_argument("--no-wait", action="store_true")
        if name in {"run", "continue-run"}:
            sub.add_argument("--duration-ns", type=float, default=5)
            sub.add_argument("--profile", choices=["baseline", "streaming"], default="streaming")
            sub.add_argument("--calibration", action="store_true", help="Charge this benchmark to the $5 calibration sublimit; exclude it from scientific replicas")
    review = commands.add_parser("review-preparation")
    review.add_argument("path", type=Path)
    review.add_argument("--reason")
    calibration = commands.add_parser("calibrate")
    calibration.add_argument("references", nargs="*", default=["3DMX", "1PY2"], choices=["3DMX", "1PY2"])
    calibration.add_argument("--wall-seconds", type=int, default=120)
    recover = commands.add_parser("recover")
    recover.add_argument("run_id")
    analyze = commands.add_parser("analyze-run")
    analyze.add_argument("run_id")
    analyze.add_argument("--wall-seconds", type=int, default=120)
    campaign_parser = commands.add_parser("campaign")
    campaign_parser.add_argument("--wall-seconds", type=int, default=1800)
    campaign_parser.add_argument("--max-ns", type=int, choices=list(range(5, 51, 5)), default=50)
    campaign_parser.add_argument("--initial-only", action="store_true")
    campaign_parser.add_argument("--max-invocations", type=int, default=100)
    report = commands.add_parser("report")
    report.add_argument("--output", type=Path)
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    store = Store(args.data_dir)
    bridge = ModalBridge(store)
    try:
        if args.command == "setup":
            print(f"Local data: {store.root}\n"+json.dumps(bridge.health(), indent=2))
            print("Setup: python -m modal setup; set the workspace cap to at most $50 in Modal; record the actual cap; deploy; prepare each target; review-preparation; calibrate; campaign.")
        elif args.command == "budget":
            if args.confirm_workspace_cap is not None:
                if not math.isfinite(args.confirm_workspace_cap) or not 0 < args.confirm_workspace_cap <= 50:
                    raise ValueError("The confirmed workspace cap must be positive and no greater than $50")
                if args.hourly_rate is None or not math.isfinite(args.hourly_rate) or not 0 < args.hourly_rate <= 100:
                    raise ValueError("Provide a positive confirmed --hourly-rate for the combined GPU/CPU cost ceiling")
                update_config(store.root, {"workspaceBudgetUsd": args.confirm_workspace_cap, "budgetConfirmedAt": now_iso(), "hourlyRateUsd": args.hourly_rate})
            elif args.hourly_rate is not None:
                raise ValueError("Updating the rate also requires --confirm-workspace-cap with the actual positive cap, at most 50")
            print(json.dumps(store.budget(), indent=2))
        elif args.command in {"deploy", "deploy-design"}:
            status = bridge.health()
            if not status["modalConfigured"] or not status["budgetConfirmed"]:
                raise ValueError("Authenticate Modal and record the actual workspace cap, at most $50, before deployment")
            design = args.command == "deploy-design"
            subprocess.run([sys.executable, "-m", "modal", "deploy", "-m", "backend.design_modal" if design else "backend.modal_app"],
                           cwd=Path(__file__).resolve().parents[1], check=True)
            update_config(store.root, {"designDeployed": True, "designDeployedAt": now_iso()} if design else {"modalDeployed": True, "deployedAt": now_iso()})
        elif args.command == "prepare":
            submit_preparation(store, bridge, args.target, args.seed, args.wall_seconds, wait=not args.no_wait)
        elif args.command == "continue-preparation":
            try:
                prior = store.get_run(args.preparation)
            except KeyError:
                path = Path(args.preparation)
                if path.is_dir(): path = path/"preparation.json"
                manifest = json.loads(path.read_text())
                matches = [r for r in store.list_runs() if r["config"].get("workerPhase") == "prepare" and
                           r["metadata"].get("worker", {}).get("preparationHash") == manifest["preparationHash"]]
                if len(matches) != 1:
                    raise ValueError("Find the original local preparation run before continuation")
                prior = matches[0]
            submit_preparation(store, bridge, prior["targetId"], prior["config"]["seed"], args.wall_seconds, prior, not args.no_wait)
        elif args.command == "review-preparation":
            review_preparation(store.root, args.path, args.reason)
        elif args.command == "calibrate":
            calibrate(store, bridge, args.references, args.wall_seconds)
        elif args.command == "run":
            submit_production(store, bridge, args.target, args.seed, args.duration_ns, args.wall_seconds,
                              wait=not args.no_wait, profile=args.profile, calibration=args.calibration)
        elif args.command == "continue-run":
            previous = store.get_run(args.run_id)
            submit_production(store, bridge, previous["targetId"], previous["config"]["seed"], args.duration_ns,
                              args.wall_seconds, prior=previous, wait=not args.no_wait, profile=args.profile)
        elif args.command == "recover":
            recovered = recover_run(store, bridge, args.run_id)
            print(json.dumps({key: recovered[key] for key in ["runId", "status", "frameCount", "error"]}, indent=2))
        elif args.command == "analyze-run":
            print(json.dumps(analyze_catchup(store, bridge, args.run_id, args.wall_seconds), indent=2))
        elif args.command == "campaign":
            result = campaign(store, bridge, args.wall_seconds, args.max_ns, args.initial_only, args.max_invocations)
            print(json.dumps(result, indent=2))
        elif args.command == "report":
            output = args.output or store.root/"reports/feasibility-report.md"
            write_report(store, output)
            print(f"Report: {output}; machine-readable results: {output.with_suffix('.json')}")
        return 0
    except (ValueError, KeyError, BudgetExceeded, subprocess.CalledProcessError) as exc:
        print(f"Atelier: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Atelier cloud operation could not be completed ({type(exc).__name__}); inspect the durable run status before retrying", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
