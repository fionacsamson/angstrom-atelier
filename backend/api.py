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
from .contracts import ExportRequest, RunRequest
from .export import create_export
from .store import BudgetExceeded, Store, TERMINAL

logger = logging.getLogger("angstrom.api")
DEFAULT_ORIGINS = ("http://127.0.0.1:5173", "http://localhost:5173", "http://127.0.0.1:8765", "http://localhost:8765")


def create_app(data_dir: Path | str | None = None, fixture_path: Path | str | None = None,
               bridge: Any = None, targets: list[dict] | None = None, origins=None):
    data_root = Path(data_dir or os.environ.get("ANGSTROM_DATA_DIR", Path(__file__).resolve().parents[1]/".atelier"))
    fixture = Path(fixture_path or Path(__file__).resolve().parents[1]/"public/data/1UBQ.json")
    allowed_origins = tuple(origins or DEFAULT_ORIGINS)
    token = secrets.token_urlsafe(32)
    fixture_lock = asyncio.Lock()
    stop_tasks: set[asyncio.Task] = set()

    async def coordinate():
        while True:
            try:
                for run in app.state.store.list_runs():
                    if run["phase"] == "fixture":
                        continue
                    deadline = datetime.fromisoformat(run["config"]["deadlineUtc"].replace("Z", "+00:00")).timestamp()
                    if run["status"] in TERMINAL and time.time() > deadline + 120:
                        continue
                    try:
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

    @asynccontextmanager
    async def lifespan(application):
        application.state.store = Store(data_root)
        application.state.bridge = bridge or ModalBridge(application.state.store)
        if targets is None:
            from .targets import get_targets
            application.state.targets = get_targets()
        else:
            application.state.targets = targets
        worker = asyncio.create_task(coordinate())
        try:
            yield
        finally:
            worker.cancel()
            for task in stop_tasks:
                task.cancel()
            with suppress(asyncio.CancelledError):
                await worker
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

    @app.get("/api/targets")
    async def list_targets():
        return app.state.targets

    @app.get("/api/budget")
    async def budget():
        return store().budget()

    @app.get("/api/runs")
    async def list_runs():
        return [{k: v for k, v in run.items() if k != "topology"} for run in store().list_runs()]

    @app.post("/api/runs", status_code=201)
    async def launch_run(request: RunRequest):
        target_ids = {t.get("id", t.get("targetId", t.get("pdbId"))) for t in app.state.targets}
        if request.targetId not in target_ids:
            raise HTTPException(422, "Choose one of the vetted target IDs")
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
        estimate = app.state.bridge.estimate(request.wallSeconds)
        config["reservationUsd"] = estimate
        try:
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
