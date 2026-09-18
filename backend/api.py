"""Loopback research gateway. Run with uvicorn backend.api:app --host 127.0.0.1 --port 8765."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import secrets
import time
from typing import Any
import uuid

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .bridge import ModalBridge, import_fixture
from .contracts import ExportRequest, RunRequest, ProteinImportRequest, TargetImportRequest, PreparationRequest
from .contracts import DesignRequest, DesignExportRequest
from .design_service import DesignService, DesignDispatchError, DesignUnavailable
from .target_registry import TargetRegistry
from .export import create_export
from .store import BudgetExceeded, Store, TERMINAL

logger = logging.getLogger("angstrom.api")
DEFAULT_ORIGINS = ("http://127.0.0.1:5173", "http://localhost:5173", "http://127.0.0.1:8765", "http://localhost:8765")


def create_app(data_dir: Path | str | None = None, fixture_path: Path | str | None = None,
               bridge: Any = None, targets: list[dict] | None = None, origins=None, design_transport=None):
    data_root = Path(data_dir or os.environ.get("ANGSTROM_DATA_DIR", Path(__file__).resolve().parents[1]/".atelier"))
    fixture = Path(fixture_path or Path(__file__).resolve().parents[1]/"public/data/1UBQ.json")
    allowed_origins = tuple(origins or DEFAULT_ORIGINS)
    token = secrets.token_urlsafe(32)
    fixture_lock = asyncio.Lock()
    stop_tasks: set[asyncio.Task] = set()

    async def coordinate():
        while True:
            try:
                for run in app.state.store.operational_runs():
                    if run["phase"] == "fixture" or run["config"].get("workerPhase") == "design":
                        continue
                    deadline = datetime.fromisoformat(run["config"]["deadlineUtc"].replace("Z", "+00:00")).timestamp()
                    try:
                        if run["config"].get("workerPhase") == "prepare" and run["status"] == "pending_review" and not run["metadata"].get("preparationReview"):
                            await asyncio.to_thread(app.state.bridge.finalize_preparation, run)
                        if run["status"] in TERMINAL and time.time() > deadline + 120:
                            continue
                        await asyncio.to_thread(app.state.bridge.reconcile, run)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        # Transient network failure must not erase frames, refund a
                        # reservation, or launch a replacement invocation.
                        logger.warning("Run %s reconciliation failed: %s", run["runId"], type(exc).__name__)
                        app.state.store.update_run(run["runId"], error=f"Cloud synchronization unavailable ({type(exc).__name__}); retrying")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Coordinator iteration failed")
            await asyncio.sleep(2)

    async def coordinate_designs():
        while True:
            try:
                for run in app.state.store.operational_runs():
                    if run["config"].get("workerPhase") != "design": continue
                    if run["metadata"].get("designResultPath"): continue
                    try:
                        await asyncio.to_thread(app.state.designs.reconcile, run)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning("Design %s synchronization unavailable: %s", run["runId"], type(exc).__name__)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Design coordinator iteration failed")
            await asyncio.sleep(3)

    @asynccontextmanager
    async def lifespan(application):
        application.state.store = Store(data_root)
        application.state.bridge = bridge or ModalBridge(application.state.store)
        application.state.designs = DesignService(application.state.store, application.state.bridge, transport=design_transport)
        application.state.registry = TargetRegistry(application.state.store)
        if targets is None:
            from .targets import get_targets
            application.state.targets = get_targets()
        else:
            application.state.targets = targets
        worker = asyncio.create_task(coordinate())
        design_worker = asyncio.create_task(coordinate_designs())
        try:
            yield
        finally:
            worker.cancel()
            design_worker.cancel()
            for task in stop_tasks:
                task.cancel()
            with suppress(asyncio.CancelledError):
                await worker
            with suppress(asyncio.CancelledError):
                await design_worker
            if stop_tasks:
                await asyncio.gather(*stop_tasks, return_exceptions=True)

    app = FastAPI(title="Ångström Atelier local API", version="0.1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(CORSMiddleware, allow_origins=list(allowed_origins),
                       allow_methods=["GET", "POST", "OPTIONS"],
                       allow_headers=["Content-Type", "X-Atelier-Token"], allow_credentials=False)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])

    @app.middleware("http")
    async def local_session(request: Request, call_next):
        # Token bootstrap is only usable from allowed local origins. TrustedHost
        # rejects DNS rebinding; foreign/no-cors form posts still need the token.
        origin = request.headers.get("origin")
        if origin and origin not in allowed_origins:
            return JSONResponse({"detail": "Only the local Atelier interface is allowed"}, status_code=403)
        if request.method != "OPTIONS" and request.url.path.startswith("/api/") and request.url.path not in ("/api/session", "/api/health"):
            provided = request.headers.get("X-Atelier-Token", "")
            if re.fullmatch(r"/api/exports/[a-f0-9]{32}/download", request.url.path):
                provided = provided or request.query_params.get("token", "")
            if not secrets.compare_digest(provided, token):
                return JSONResponse({"detail": "A local session token is required"}, status_code=401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def store():
        return app.state.store

    def run_or_404(run_id):
        try:
            return store().get_run(run_id)
        except KeyError:
            raise HTTPException(404, "Run not found") from None

    @app.get("/api/session")
    async def session():
        return {"token": token}

    @app.get("/api/health")
    async def health():
        try:
            return app.state.bridge.health()
        except Exception as exc:
            return {"modalConfigured": False, "deployed": False, "budgetConfirmed": False,
                    "canLaunch": False, "approvedTargetIds": [],
                    "reason": f"Cloud configuration unavailable ({type(exc).__name__}); fixture playback remains available"}

    def target_or_404(identifier):
        for target in app.state.targets:
            if target.get("id") == identifier:
                return target
        try:
            return app.state.registry.get(identifier)
        except KeyError:
            raise HTTPException(404, "Protein not found") from None

    @app.get("/api/targets")
    async def list_targets():
        result = [*app.state.targets, *app.state.registry.list()]
        # Keep injected catalogs stable for API adapters. Normal clients receive readiness.
        if targets is not None:
            return result
        approved = app.state.bridge.health().get("approvedTargetIds", [])
        for item in result:
            preparation = store().latest_preparation(item["id"])
            item["builtin"] = not item["id"].startswith("custom-")
            item["preparation"] = {"status": "ready" if item["id"] in approved else preparation["status"] if preparation else "not_prepared",
                                   "runId": preparation["runId"] if preparation else None,
                                   "error": preparation.get("error") if preparation else None,
                                   "review": preparation["metadata"].get("preparationReview") if preparation else None}
        return result

    @app.post("/api/proteins/inspect")
    async def inspect_protein(request: ProteinImportRequest):
        try:
            return await asyncio.to_thread(app.state.registry.inspect, request.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except (OSError, TimeoutError) as exc:
            raise HTTPException(502, "The structure provider could not be reached. Try again or upload the structure file.") from None

    @app.post("/api/targets", status_code=201)
    async def import_target(request: TargetImportRequest):
        try:
            return await asyncio.to_thread(app.state.registry.add, request.inspectionId, request.chain, request.title)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/targets/{target_id}/structure")
    async def target_structure(target_id: str):
        target_or_404(target_id)
        try:
            return await asyncio.to_thread(app.state.registry.preview, target_id)
        except KeyError:
            raise HTTPException(404, "Built-in structures are bundled with the viewer") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/library")
    async def list_starters():
        from .library import list_library
        return list_library()

    @app.get("/api/library/{target_id}/trajectory")
    async def starter_trajectory(target_id: str):
        from .library import library_trajectory
        try:
            async with fixture_lock:
                return await asyncio.to_thread(library_trajectory, store(), target_id)
        except (KeyError, FileNotFoundError):
            raise HTTPException(404, "This starter replay is not installed") from None

    @app.post("/api/targets/{target_id}/prepare", status_code=201)
    async def prepare_target(target_id: str, request: PreparationRequest):
        definition = target_or_404(target_id)
        if not definition.get("suitability", {}).get("canPrepare", definition.get("builtin", not target_id.startswith("custom-"))):
            raise HTTPException(409, "This structure needs a specialized preparation: " + "; ".join(definition.get("suitability", {}).get("reasons", [])))
        state = app.state.bridge.health()
        if not state.get("canPrepare", state.get("canLaunch")):
            raise HTTPException(409, state.get("reason") or "Cloud preparation is unavailable")
        # One durable reservation per target; repeated clicks return the existing job.
        with store().run_lock("prepare-" + target_id):
            previous = store().latest_preparation(target_id)
            if previous and (previous["status"] not in TERMINAL or previous["status"] in {"needs_attention", "pending_review"}):
                return {k: v for k, v in previous.items() if k != "topology"}
            if target_id in state.get("approvedTargetIds", []):
                raise HTTPException(409, "This protein is already prepared. Start a live simulation.")
            now = datetime.now(timezone.utc)
            config = {"targetId": target_id, "seed": request.seed, "durationNs": 5, "phase": "production", "workerPhase": "prepare",
                      "wallSeconds": request.wallSeconds, "segmentId": str(uuid.uuid4()), "requestedAt": now.isoformat(),
                      "deadlineUtc": (now + timedelta(seconds=request.wallSeconds)).isoformat(),
                      "hourlyRateUsd": app.state.bridge.config()["hourlyRateUsd"]}
            if target_id.startswith("custom-"):
                config["targetDefinition"] = definition
            result = (previous["metadata"].get("worker") or previous["metadata"].get("workerResult", {})) if previous else {}
            resume = bool(previous and previous["status"] == "preparation_incomplete" and result.get("preparationPath") and result.get("preparationHash"))
            if resume:
                config.update(preparationPath=result["preparationPath"], preparationHash=result["preparationHash"], seed=previous["config"]["seed"])
            estimate = app.state.bridge.estimate(request.wallSeconds)
            config["reservationUsd"] = estimate
            try:
                with store().run_lock("compute-admission"):
                    if app.state.designs.has_active_gpu():
                        raise HTTPException(409, "Finish or stop protein-binder design before starting an MD preparation.")
                    run = store().reserve_continuation(previous["runId"], config, estimate) if resume else store().create_run(config, estimate)
            except BudgetExceeded as exc:
                raise HTTPException(409, str(exc)) from None
        try:
            call_id = await asyncio.to_thread(app.state.bridge.launch, run)
            store().update_run(run["runId"], call_id=call_id, status="running")
        except Exception as exc:
            store().update_run(run["runId"], status="needs_attention", error=f"Preparation launch uncertain ({type(exc).__name__}); reservation retained")
            raise HTTPException(502, {"message": "Preparation launch could not be confirmed", "runId": run["runId"]}) from None
        return {k: v for k, v in store().get_run(run["runId"]).items() if k != "topology"}

    @app.get("/api/budget")
    async def budget():
        return store().budget()

    async def design_call(method, *args, **kwargs):
        try:
            return await asyncio.to_thread(method, *args, **kwargs)
        except KeyError:
            raise HTTPException(404, "Design, source frame, or selected candidate was not found") from None
        except BudgetExceeded as exc:
            raise HTTPException(409, str(exc)) from None
        except DesignDispatchError as exc:
            raise HTTPException(502, f"{exc} Job {exc.run_id} is saved in design history.") from None
        except DesignUnavailable as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except (OSError, TimeoutError) as exc:
            raise HTTPException(502, f"Design service unavailable ({type(exc).__name__}); its original deadline and reservation remain in force") from None

    @app.get("/api/designs")
    async def list_designs(targetId: str | None = None, sourceRunId: str | None = None, pocketId: int | None = None):
        jobs = await design_call(app.state.designs.list, target_id=targetId, source_run_id=sourceRunId, pocket_id=pocketId)
        return [{k: v for k, v in job.items() if k not in {"topology", "result"}} for job in jobs]

    @app.get("/api/designs/health")
    async def design_health():
        return await design_call(app.state.designs.health)

    @app.post("/api/designs/estimate")
    async def estimate_design(request: DesignRequest):
        return await design_call(app.state.designs.estimate, request.model_dump(exclude_unset=True))

    @app.post("/api/designs", status_code=201)
    async def create_design(request: DesignRequest):
        return await design_call(app.state.designs.create, request.model_dump(exclude_unset=True))

    @app.get("/api/designs/{design_id}")
    async def get_design(design_id: str):
        return await design_call(app.state.designs.get, design_id)

    @app.get("/api/designs/{design_id}/source")
    async def design_source(design_id: str):
        return await design_call(app.state.designs.source_trajectory, design_id)

    @app.post("/api/designs/{design_id}/cancel")
    async def cancel_design(design_id: str, force: bool = False):
        return await design_call(app.state.designs.cancel, design_id, force)

    @app.post("/api/designs/{design_id}/exports", status_code=201)
    async def export_design(design_id: str, request: DesignExportRequest):
        result = await design_call(app.state.designs.export, design_id, request.candidateId)
        return {k: v for k, v in result.items() if k != "path"}

    @app.get("/api/runs")
    async def list_runs():
        return [{k: v for k, v in run.items() if k != "topology"} for run in store().list_runs() if run["config"].get("workerPhase") != "design"]

    @app.post("/api/runs", status_code=201)
    async def launch_run(request: RunRequest):
        definition = target_or_404(request.targetId)
        state = app.state.bridge.health()
        if not state["canLaunch"]:
            raise HTTPException(409, state["reason"])
        if request.targetId not in state["approvedTargetIds"]:
            raise HTTPException(409, "This target's preparation has not been reviewed and approved")
        now = datetime.now(timezone.utc)
        config = {**request.model_dump(), "segmentId": str(uuid.uuid4()),
                  "deadlineUtc": (now + timedelta(seconds=request.wallSeconds)).isoformat(),
                  "requestedAt": now.isoformat()}
        if hasattr(app.state.bridge, "launch_configuration"):
            config.update(app.state.bridge.launch_configuration(request.targetId))
        if request.targetId.startswith("custom-"):
            config["targetDefinition"] = definition
        estimate = app.state.bridge.estimate(request.wallSeconds)
        config["reservationUsd"] = estimate
        try:
            with store().run_lock("compute-admission"):
                if app.state.designs.has_active_gpu():
                    raise HTTPException(409, "Finish or stop protein-binder design before starting live MD.")
                run = store().create_run(config, estimate)
        except BudgetExceeded as exc:
            raise HTTPException(409, str(exc)) from None
        try:
            call_id = await asyncio.to_thread(app.state.bridge.launch, run)
            # Also persist for injected/custom adapters.
            store().update_run(run["runId"], call_id=call_id, status="running")
        except Exception as exc:
            # A network error may follow accepted spawn: no automatic retry/refund.
            store().update_run(run["runId"], status="needs_attention", error=f"Launch response uncertain ({type(exc).__name__}); reservation retained")
            raise HTTPException(502, {"message": "Cloud launch could not be confirmed; no retry was sent", "runId": run["runId"]}) from None
        return {k: v for k, v in store().get_run(run["runId"]).items() if k != "topology"}

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str):
        return {k: v for k, v in run_or_404(run_id).items() if k != "topology"}

    @app.get("/api/runs/{run_id}/trajectory")
    async def trajectory(run_id: str, after: int = Query(-1, ge=-1), limit: int = Query(400, ge=1, le=400)):
        run_or_404(run_id)
        return await asyncio.to_thread(store().trajectory, run_id, after, limit)

    @app.get("/api/runs/{run_id}/frames/{seq}")
    async def exact_frame(run_id: str, seq: int):
        run_or_404(run_id)
        try:
            return await asyncio.to_thread(store().get_frame, run_id, seq)
        except KeyError:
            raise HTTPException(404, "Exact frame has not been received") from None

    async def force_after_grace(run_id):
        await asyncio.sleep(10)
        run = store().get_run(run_id)
        if run["status"] == "stopping":
            try:
                await asyncio.to_thread(app.state.bridge.cancel, run, True)
                store().update_run(run_id, status="cancelled")
                store().settle(run_id)
            except Exception as exc:
                store().update_run(run_id, status="needs_attention", error=f"Stop confirmation unavailable ({type(exc).__name__}); fixed cloud deadline remains active")

    @app.post("/api/runs/{run_id}/cancel")
    async def cancel_run(run_id: str, force: bool = False):
        run = run_or_404(run_id)
        if run["config"].get("workerPhase") == "design":
            return await design_call(app.state.designs.cancel, run_id, force)
        if run["status"] in TERMINAL and run["status"] != "needs_attention":
            return {"runId": run_id, "status": run["status"]}
        try:
            await asyncio.to_thread(app.state.bridge.cancel, run, force)
        except Exception as exc:
            raise HTTPException(502, f"Stop request unavailable ({type(exc).__name__}); original cloud deadline remains in force") from None
        store().update_run(run_id, status="cancelled" if force else "stopping")
        if force:
            store().settle(run_id)
        else:
            task = asyncio.create_task(force_after_grace(run_id))
            stop_tasks.add(task)
            task.add_done_callback(stop_tasks.discard)
        return {"runId": run_id, "status": "cancelled" if force else "stopping", "graceSeconds": 10}

    @app.get("/api/fixtures/1UBQ")
    async def fixture_replay():
        if not fixture.is_file():
            raise HTTPException(404, "Development fixture is not installed")
        async with fixture_lock:
            run_id = await asyncio.to_thread(import_fixture, store(), fixture)
        return await asyncio.to_thread(store().trajectory, run_id)

    @app.post("/api/runs/{run_id}/exports", status_code=201)
    async def export_frame(run_id: str, request: ExportRequest):
        run_or_404(run_id)
        try:
            result = await asyncio.to_thread(create_export, store(), run_id, request.frameSeq, request.pocketId, request.modality)
        except KeyError:
            raise HTTPException(404, "Frame or selected pocket is unavailable on this exact frame") from None
        return {k: v for k, v in result.items() if k != "path"}

    @app.get("/api/exports/{export_id}/download")
    async def download_export(export_id: str):
        if not re.fullmatch(r"[a-f0-9]{32}", export_id):
            raise HTTPException(404, "Export not found")
        path = store().root / "exports" / f"{export_id}.zip"
        if not path.is_file():
            raise HTTPException(404, "Export not found")
        return FileResponse(path, media_type="application/zip", filename=f"angstrom-design-{export_id[:8]}.zip")

    @app.websocket("/api/runs/{run_id}/events")
    async def events(websocket: WebSocket, run_id: str, after: int = -1, token: str = ""):
        protocols = [value.strip() for value in websocket.headers.get('sec-websocket-protocol', '').split(',')]
        header_token = protocols[1] if len(protocols) == 2 and protocols[0] == 'atelier' else ''
        if websocket.headers.get("origin") not in allowed_origins or not secrets.compare_digest(header_token or token, session_token):
            await websocket.close(code=1008)
            return
        try:
            store().get_run(run_id)
        except KeyError:
            await websocket.close(code=1008)
            return
        await websocket.accept(subprotocol='atelier' if header_token else None)
        cursor = max(-1, after)
        topology_sent = False
        status_sent = None
        analysis_sent: dict[int, str] = {}
        last_heartbeat = time.monotonic()
        try:
            while True:
                run = store().get_run(run_id)
                if run["topology"] and not topology_sent:
                    await websocket.send_json({"type": "topology", "runId": run_id,
                                               "topology": {**run["topology"], "schemaVersion": 2, "runId": run_id}})
                    topology_sent = True
                frames = await asyncio.to_thread(store().frames_after, run_id, cursor, 64)
                for frame in frames:
                    import numpy as np
                    coordinates = np.asarray(frame["xyz"], dtype="<f4").tobytes()
                    metadata = {k: v for k, v in frame.items() if k != "xyz"}
                    await websocket.send_json({"type": "frame", "runId": run_id, "frame": metadata,
                                               "atomCount": len(frame["xyz"]), "encoding": "float32-le", "byteLength": len(coordinates)})
                    await websocket.send_bytes(coordinates)
                    cursor = frame["seq"]
                # Retain only a bounded tail of fingerprints; clients recover older
                # analyzed frames through exact-frame retrieval or trajectory paging.
                with store().connect() as db:
                    analyses = db.execute("SELECT seq,analysis FROM frames WHERE run_id=? AND seq<=? AND analysis IS NOT NULL ORDER BY seq DESC LIMIT 400",
                                          (run_id, cursor)).fetchall()
                current_fingerprints = {}
                for row in analyses:
                    fingerprint = row["analysis"]
                    current_fingerprints[row["seq"]] = fingerprint
                    if analysis_sent.get(row["seq"]) != fingerprint:
                        await websocket.send_json({**json.loads(fingerprint), "type": "analysis", "runId": run_id, "frameSeq": row["seq"]})
                analysis_sent = current_fingerprints
                status = {"type": "status", "runId": run_id, **{k: run[k] for k in ("status", "frameCount", "lastSeq", "error")}}
                if status != status_sent:
                    await websocket.send_json(status)
                    status_sent = status
                if time.monotonic()-last_heartbeat >= 15:
                    await websocket.send_json({"type": "heartbeat"})
                    last_heartbeat = time.monotonic()
                await asyncio.sleep(0.5)
        except (WebSocketDisconnect, RuntimeError):
            return

    session_token = token
    return app


app = create_app()
