"""Local durable run catalog and atomic pilot admission ledger.

Money is integer microdollars, including reservations for ambiguous launches.
Coordinates live on disk; SQLite indexes individual frames without loading a run.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import fcntl
import json
from pathlib import Path
import sqlite3
import time
from typing import Any
import uuid

import numpy as np

from .contracts import validate_coordinates

MICRO = 1_000_000
COMPUTE_CAP = 40 * MICRO
CALIBRATION_CAP = 5 * MICRO
TERMINAL = {"completed", "cancelled", "failed", "fixture", "needs_attention", "wall_limit", "pending_review", "paused_deadline", "preparation_incomplete"}


class BudgetExceeded(ValueError):
    pass


def json_text(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


class Store:
    def __init__(self, root: Path | str):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.root / "atelier.sqlite3"
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, target_id TEXT NOT NULL, status TEXT NOT NULL,
                    phase TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
                    config TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}',
                    topology TEXT, call_id TEXT, error TEXT);
                CREATE INDEX IF NOT EXISTS idx_runs_target_created ON runs(target_id,created DESC);
                CREATE TABLE IF NOT EXISTS ledger (
                    run_id TEXT PRIMARY KEY REFERENCES runs(id), phase TEXT NOT NULL,
                    reserved INTEGER NOT NULL, actual INTEGER, settled REAL);
                CREATE TABLE IF NOT EXISTS artifacts (
                    run_id TEXT NOT NULL, remote_path TEXT NOT NULL, local_path TEXT NOT NULL,
                    sha256 TEXT NOT NULL, kind TEXT NOT NULL, received_at REAL,
                    PRIMARY KEY(run_id,remote_path));
                CREATE TABLE IF NOT EXISTS frames (
                    run_id TEXT NOT NULL, seq INTEGER NOT NULL, segment_id TEXT NOT NULL,
                    path TEXT NOT NULL, offset INTEGER NOT NULL, atom_count INTEGER NOT NULL,
                    metadata TEXT NOT NULL, analysis TEXT,
                    PRIMARY KEY(run_id,seq));
                CREATE TABLE IF NOT EXISTS analysis_calls (
                    run_id TEXT NOT NULL, manifest_path TEXT NOT NULL, call_id TEXT,
                    status TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY(run_id,manifest_path));
            """)
            # Serialize schema upgrades across the API and CLI. Historical
            # arrival times cannot be reconstructed from a file's modification time.
            db.execute("BEGIN IMMEDIATE")
            if "received_at" not in {row["name"] for row in db.execute("PRAGMA table_info(artifacts)")}:
                db.execute("ALTER TABLE artifacts ADD COLUMN received_at REAL")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _spent(db, phase=None):
        where = " WHERE phase=?" if phase else ""
        row = db.execute("SELECT COALESCE(SUM(COALESCE(actual,reserved)),0) AS total FROM ledger" + where,
                         (phase,) if phase else ()).fetchone()
        return row["total"]

    def budget(self):
        with self.connect() as db:
            total, calibration = self._spent(db), self._spent(db, "calibration")
            settled = db.execute("SELECT COALESCE(SUM(actual),0) AS total FROM ledger").fetchone()["total"]
        return {"pilotCapUsd": 50, "computeCapUsd": 40, "calibrationCapUsd": 5,
                "otherServicesReserveUsd": 5, "marginUsd": 5,
                "committedUsd": total / MICRO, "settledUsd": settled / MICRO,
                "availableUsd": max(0, COMPUTE_CAP-total) / MICRO,
                "calibrationCommittedUsd": calibration / MICRO,
                "calibrationAvailableUsd": max(0, CALIBRATION_CAP-calibration) / MICRO}

    def create_run(self, config: dict, reservation_usd: float, *, run_id=None, status="queued"):
        run_id = run_id or str(uuid.uuid4())
        cost = int(np.ceil(reservation_usd * MICRO))
        if cost < 0:
            raise ValueError("Negative reservation")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if self._spent(db) + cost > COMPUTE_CAP:
                raise BudgetExceeded("$40 cumulative compute allowance exhausted")
            if config["phase"] == "calibration" and self._spent(db, "calibration") + cost > CALIBRATION_CAP:
                raise BudgetExceeded("$5 calibration allowance exhausted")
            db.execute("INSERT INTO runs(id,target_id,status,phase,created,updated,config) VALUES(?,?,?,?,?,?,?)",
                       (run_id, config["targetId"], status, config["phase"], now, now, json_text(config)))
            db.execute("INSERT INTO ledger(run_id,phase,reserved) VALUES(?,?,?)", (run_id, config["phase"], cost))
        return self.get_run(run_id)

    def get_run(self, run_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            count = db.execute("SELECT COUNT(*) AS n,MAX(seq) AS last FROM frames WHERE run_id=?", (run_id,)).fetchone()
        result = dict(row)
        result.update({"runId": result.pop("id"), "targetId": result.pop("target_id"),
                       "callId": result.pop("call_id"), "frameCount": count["n"], "lastSeq": count["last"]})
        for key in ("config", "metadata", "topology"):
            result[key] = json.loads(result[key]) if result[key] else None
        return result

    def reserve_continuation(self, run_id: str, config: dict, reservation_usd: float):
        """Admit one additional invocation without changing trajectory identity.

        Completed invocation configurations remain in segmentHistory. Each new
        invocation receives its own bounded reservation; no retry refunds one.
        """
        with self.run_lock(run_id):
            return self._reserve_continuation(run_id, config, reservation_usd)

    @contextmanager
    def run_lock(self, run_id):
        directory = self.root / "locks"
        directory.mkdir(exist_ok=True)
        key = hashlib.sha256(run_id.encode()).hexdigest()
        with (directory / key).open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _reserve_continuation(self, run_id, config, reservation_usd):
        cost = int(np.ceil(reservation_usd * MICRO))
        if cost <= 0:
            raise ValueError("Continuation needs a positive reservation")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            if row["status"] not in {"completed", "paused_deadline", "preparation_incomplete", "wall_limit"}:
                raise ValueError("Only a confirmed completed or checkpointed invocation can continue")
            if config["targetId"] != row["target_id"] or config["phase"] != row["phase"]:
                raise ValueError("Continuation cannot change target or ledger phase")
            if self._spent(db) + cost > COMPUTE_CAP:
                raise BudgetExceeded("$40 cumulative compute allowance exhausted")
            if row["phase"] == "calibration" and self._spent(db, "calibration") + cost > CALIBRATION_CAP:
                raise BudgetExceeded("$5 calibration allowance exhausted")
            prior = json.loads(row["config"])
            if prior["segmentId"] == config["segmentId"]:
                raise ValueError("Continuation must have an explicit new segment identity")
            metadata = json.loads(row["metadata"])
            history = metadata.get("segmentHistory", [])
            history.append({"config": prior, "callId": row["call_id"], "status": row["status"],
                            "worker": metadata.get("worker", metadata.get("workerResult", {})),
                            "metrics": {k: v for k, v in metadata.items() if k not in {"segmentHistory", "worker", "workerResult"}}})
            next_metadata = {"segmentHistory": history}
            db.execute("UPDATE ledger SET reserved=COALESCE(actual,reserved)+?,actual=NULL,settled=NULL WHERE run_id=?", (cost, run_id))
            db.execute("UPDATE runs SET status='queued',config=?,metadata=?,call_id=NULL,error=NULL,updated=? WHERE id=?",
                       (json_text(config), json_text(next_metadata), time.time(), run_id))
        return self.get_run(run_id)

    def list_runs(self):
        with self.connect() as db:
            ids = [r["id"] for r in db.execute("SELECT id FROM runs ORDER BY created DESC LIMIT 100")]
        return [self.get_run(run_id) for run_id in ids]

    def operational_runs(self):
        """Recovery must not depend on the UI's last-100 history window."""
        with self.connect() as db:
            ids = [r["id"] for r in db.execute("SELECT id FROM runs WHERE phase != 'fixture' ORDER BY created DESC")]
        return [self.get_run(identifier) for identifier in ids]

    def latest_preparation(self, target_id):
        with self.connect() as db:
            row = db.execute("SELECT id FROM runs WHERE target_id=? AND json_extract(config,'$.workerPhase')='prepare' ORDER BY created DESC LIMIT 1", (target_id,)).fetchone()
        return self.get_run(row["id"]) if row else None

    def update_run(self, run_id, *, status=None, call_id=None, error=None, metadata=None):
        updates: dict[str, Any] = {"updated": time.time()}
        for key, value in (("status", status), ("call_id", call_id), ("error", error)):
            if value is not None:
                updates[key] = value
        if metadata is not None:
            updates["metadata"] = json_text(metadata)
        with self.connect() as db:
            db.execute("UPDATE runs SET " + ",".join(k+"=?" for k in updates) + " WHERE id=?", (*updates.values(), run_id))

    def settle(self, run_id, actual_usd=None):
        """Unknown or ambiguous spend retains its complete reservation permanently."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM ledger WHERE run_id=?", (run_id,)).fetchone()
            if not row:
                raise KeyError(run_id)
            actual = row["reserved"] if actual_usd is None else int(np.ceil(max(0, actual_usd) * MICRO))
            if row["actual"] is not None:
                actual = max(actual, row["actual"])
            db.execute("UPDATE ledger SET actual=?,settled=? WHERE run_id=?", (actual, time.time(), run_id))

    def set_topology(self, run_id, topology):
        if topology.get("metadata", {}).get("coordinateUnit", "angstrom") not in ("angstrom", "Å"):
            raise ValueError("Topology units must be Ångströms")
        if not topology.get("atoms"):
            raise ValueError("Empty topology")
        serialized = json_text(topology)
        with self.connect() as db:
            previous = db.execute("SELECT topology FROM runs WHERE id=?", (run_id,)).fetchone()
            if previous and previous["topology"] and previous["topology"] != serialized:
                raise ValueError("A run's topology is immutable")
            db.execute("UPDATE runs SET topology=?,updated=? WHERE id=?", (serialized, time.time(), run_id))

    def save_artifact(self, run_id, remote_path, data: bytes, sha256=None, kind="chunk"):
        digest = hashlib.sha256(data).hexdigest()
        if sha256 and digest != sha256:
            raise ValueError("Artifact checksum mismatch")
        with self.connect() as db:
            previous = db.execute("SELECT * FROM artifacts WHERE run_id=? AND remote_path=?", (run_id, remote_path)).fetchone()
            if previous:
                if previous["sha256"] != digest:
                    raise ValueError("Immutable artifact changed")
                return self.root / previous["local_path"]
        directory = self.root / "artifacts" / run_id
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / digest
        temp = path.with_suffix(".tmp-"+uuid.uuid4().hex)
        temp.write_bytes(data)
        temp.replace(path)
        relative = str(path.relative_to(self.root))
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO artifacts(run_id,remote_path,local_path,sha256,kind,received_at) VALUES(?,?,?,?,?,?)",
                       (run_id, remote_path, relative, digest, kind, time.time()))
        return path

    def has_artifact(self, run_id, remote_path):
        with self.connect() as db:
            return db.execute("SELECT 1 FROM artifacts WHERE run_id=? AND remote_path=?", (run_id, remote_path)).fetchone() is not None

    def local_analysis_lags(self, run_id: str) -> list[float]:
        """Measured analysis availability minus coordinate availability, in seconds.

        Both timestamps are first local artifact arrivals; neither is a provider
        commit acknowledgment or the start of fpocket execution. Results follow
        frame sequence, with one observation per accepted analysis. An identical
        coordinate file can have multiple remote paths; use its earliest known
        arrival without multiplying frame observations. If any such path predates
        timestamp collection, its first arrival is unknown. Exclude those cases,
        absent analyses, and negative wall-clock differences rather than inventing
        a zero latency. The historical fixture has no canonical analysis artifacts.
        """
        with self.connect() as db:
            rows = db.execute("""
                SELECT frame.seq, analysis.received_at - coordinates.received_at AS lag_seconds
                FROM frames AS frame
                JOIN (
                    SELECT run_id, local_path,
                           CASE WHEN COUNT(*) = COUNT(received_at) THEN MIN(received_at) END AS received_at
                    FROM artifacts
                    WHERE run_id=? AND kind='chunk'
                    GROUP BY run_id, local_path
                ) AS coordinates ON coordinates.run_id=frame.run_id AND coordinates.local_path=frame.path
                JOIN artifacts AS analysis ON analysis.run_id=frame.run_id
                    AND analysis.remote_path=printf('runs/%s/analysis/%09d.json', frame.run_id, frame.seq)
                    AND analysis.kind='analysis'
                WHERE frame.run_id=? AND frame.analysis IS NOT NULL
                    AND coordinates.received_at IS NOT NULL AND analysis.received_at IS NOT NULL
                    AND analysis.received_at >= coordinates.received_at
                ORDER BY frame.seq
            """, (run_id, run_id)).fetchall()
        return [float(row["lag_seconds"]) for row in rows]

    def index_frames(self, run_id: str, path: Path, frame_metadata: list[dict], atom_count: int):
        run = self.get_run(run_id)
        if not run["topology"] or len(run["topology"]["atoms"]) != atom_count:
            raise ValueError("Chunk atom ordering/count must match immutable topology")
        expected = len(frame_metadata) * atom_count * 3 * 4
        if path.stat().st_size != expected:
            raise ValueError("Coordinate chunk byte count mismatch")
        coords = np.memmap(path, dtype="<f4", mode="r", shape=(len(frame_metadata), atom_count, 3))
        if not np.isfinite(coords).all():
            raise ValueError("Nonfinite coordinate chunk")
        del coords
        with self.connect() as db:
            for index, item in enumerate(frame_metadata):
                meta = dict(item)
                seq, segment = int(meta["seq"]), str(meta["segmentId"])
                if seq < 0 or float(meta["timePs"]) < 0 or meta.get("runId", run_id) != run_id:
                    raise ValueError("Frame provenance mismatch")
                meta.update(runId=run_id, frameId=meta.get("frameId", f"{run_id}:{segment}:{seq}"),
                            coordinateUnit="angstrom", analysisStatus=meta.get("analysisStatus", "pending"))
                previous = db.execute("SELECT * FROM frames WHERE run_id=? AND seq=?", (run_id, seq)).fetchone()
                values = (str(path.relative_to(self.root)), index * atom_count * 3 * 4, json_text(meta))
                if previous:
                    if (previous["path"], previous["offset"], previous["metadata"]) != values:
                        raise ValueError("Immutable frame sequence collision")
                    continue
                db.execute("INSERT INTO frames(run_id,seq,segment_id,path,offset,atom_count,metadata) VALUES(?,?,?,?,?,?,?)",
                           (run_id, seq, segment, values[0], values[1], atom_count, values[2]))

    def add_frame(self, run_id, frame):
        xyz = frame["xyz"]
        atom_count = len(self.get_run(run_id)["topology"]["atoms"])
        validate_coordinates(xyz, atom_count)
        data = np.asarray(xyz, dtype="<f4").tobytes()
        path = self.save_artifact(run_id, f"frames/{frame['seq']}.bin", data)
        metadata = {k: v for k, v in frame.items() if k not in ("xyz", "pockets")}
        self.index_frames(run_id, path, [metadata], atom_count)
        if "pockets" in frame:
            self.set_analysis(run_id, frame["seq"], {"pockets": frame["pockets"], "analysisStatus": frame.get("analysisStatus", "complete")})

    def set_analysis(self, run_id, seq, analysis):
        with self.connect() as db:
            row = db.execute("SELECT analysis FROM frames WHERE run_id=? AND seq=?", (run_id, seq)).fetchone()
            if row is None:
                raise KeyError("Analysis frame has not arrived yet")
            serialized = json_text(analysis)
            if row["analysis"] is not None and row["analysis"] != serialized:
                raise ValueError("Measured pocket analysis is immutable")
            db.execute("UPDATE frames SET analysis=? WHERE run_id=? AND seq=?", (serialized, run_id, seq))

    def get_frame(self, run_id, seq):
        with self.connect() as db:
            row = db.execute("SELECT * FROM frames WHERE run_id=? AND seq=?", (run_id, seq)).fetchone()
        if row is None:
            raise KeyError(seq)
        with (self.root / row["path"]).open("rb") as handle:
            handle.seek(row["offset"])
            raw = handle.read(row["atom_count"] * 3 * 4)
        xyz = np.frombuffer(raw, dtype="<f4").reshape(row["atom_count"], 3)
        result = json.loads(row["metadata"])
        result.update(xyz=xyz.tolist(), pockets=[])
        if row["analysis"]:
            analysis = json.loads(row["analysis"])
            result.update(pockets=analysis.get("pockets", []), analysisStatus=analysis.get("analysisStatus", "complete"), analysis=analysis)
        return result

    def frames_after(self, run_id, after=-1, limit=400):
        with self.connect() as db:
            seqs = [r["seq"] for r in db.execute("SELECT seq FROM frames WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                                                (run_id, after, min(400, max(1, limit))))]
        return [self.get_frame(run_id, seq) for seq in seqs]

    def trajectory(self, run_id, after=-1, limit=400):
        run = self.get_run(run_id)
        topology = run["topology"] or {"atoms": [], "bonds": [], "caIndices": [], "secondary": [], "pdbId": run["targetId"], "title": run["targetId"]}
        frames = self.frames_after(run_id, after, limit)
        return {**topology, "schemaVersion": 2, "runId": run_id, "frames": frames,
                "status": run["status"], "frameCount": run["frameCount"],
                "nextAfter": frames[-1]["seq"] if frames else after,
                "metadata": {**topology.get("metadata", {}), **run.get("metadata", {}), "coordinateUnit": "angstrom"}}
