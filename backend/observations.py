"""Read-only summaries of measured frame/pocket observations, with bounded detail.

No coordinates or alpha-sphere arrays are loaded. A SQLite read transaction gives
each replica a coherent snapshot even while another process imports fresh data.
Reference comparisons use deposited lining-residue identities, never guessed
geometry; no summary establishes discovery, affinity or ensemble convergence.
"""
from __future__ import annotations

from copy import deepcopy
import json
import math

from .reference_sites import annotate_reference_sites


DETAILED_SITES_LIMIT = 50
DETAILED_SITES_RANKING = "observedSamples descending, persistentSamples descending, id ascending"


INTERPRETATION = (
    "Descriptive observations of stored simulation frames only. Sample fractions and rolling "
    "persistence are not equilibrium populations. Time-range endpoints do not imply continuous "
    "analysis coverage. Reference residue overlap does not establish matching geometry, affinity, "
    "novelty, pocket discovery or ensemble convergence."
)


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


class _Stats:
    def __init__(self):
        self.count, self.mean, self.minimum, self.maximum, self.last = 0, 0.0, None, None, None

    def add(self, value):
        value = _number(value)
        if value is None:
            return
        self.count += 1
        self.mean += (value-self.mean)/self.count
        self.minimum = value if self.minimum is None else min(self.minimum, value)
        self.maximum = value if self.maximum is None else max(self.maximum, value)
        self.last = value

    def result(self):
        return {"samples": self.count, "minimum": self.minimum, "maximum": self.maximum,
                "mean": self.mean if self.count else None, "last": self.last}


def _span(times):
    return [times.minimum, times.maximum] if times.count else None


def summarize_run_observations(store, run_id: str) -> dict:
    """Summarize one stored trajectory without dispatching work or changing data."""
    with store.connect() as db:
        db.execute("BEGIN")
        run = db.execute("SELECT target_id,status,phase,config,metadata,topology FROM runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise KeyError(run_id)
        config, metadata = json.loads(run["config"]), json.loads(run["metadata"])
        trajectory = run["phase"] != "fixture" and config.get("workerPhase", "production") == "production"
        result = {"schemaVersion": 1, "runId": run_id, "targetId": run["target_id"], "seed": config.get("seed"),
                  "status": run["status"], "phase": run["phase"], "eligibleForReplicaSummary": trajectory and run["phase"] == "production",
                  "trajectoryObservationsIncluded": trajectory,
                  "exclusionReason": None if trajectory else "Fixture or auxiliary preparation/calibration/analysis allocation; not a fresh trajectory.",
                  "coordinateFrames": 0, "coordinateTimeRangePs": None, "latestCoordinateTimePs": None,
                  "rmsdAngstrom": _Stats().result(), "segmentIds": [],
                  "analysis": {"expectedFrames": 0, "successfulFrames": 0, "failedFrames": 0, "pendingFrames": 0,
                               "unknownStatusFrames": 0, "notScheduledFrames": 0, "successfulSampleFraction": None,
                               "successfulTimeRangePs": None, "lastSuccessfulTimePs": None, "lastSuccessfulFrameSeq": None,
                               "emptyFrames": 0, "framesWithPockets": 0, "calibratedFrames": 0,
                               "uncalibratedOrUnknownFrames": 0, "failedSamples": []},
                  "pocketObservations": 0, "persistentPocketObservations": 0, "preparationSensitivePocketObservations": 0,
                  "preparationSensitivityUnknownObservations": 0, "referenceOverlapPocketObservations": 0,
                  "pocketVolumeAngstrom3": _Stats().result(), "sites": [], "totalTrackedSites": 0,
                  "detailedSitesLimit": DETAILED_SITES_LIMIT, "omittedDetailedSites": 0,
                  "detailedSitesRanking": DETAILED_SITES_RANKING,
                  "detailLimitNotice": "Only detailed site records are limited. Aggregate statistics include all stored observations; full per-frame measurements remain in SQLite.",
                  "referenceComparisonBasis": "Report-time residue comparison against the pinned static ligand neighborhoods; no geometry is generated.",
                  "interpretation": INTERPRETATION}
        if not trajectory:
            return result
        worker = metadata.get("worker", metadata.get("workerResult", {}))
        result["reportedWorkerTimePs"] = _number(worker.get("durationPs")) if isinstance(worker, dict) else None
        topology = json.loads(run["topology"]) if run["topology"] else {}
        modeled = {atom["residue"] for atom in topology.get("atoms", []) if atom.get("modeled") is True}
        times, assessed, rmsd, volumes = _Stats(), _Stats(), _Stats(), _Stats()
        analysis = result["analysis"]
        for frame in db.execute("""
            SELECT seq,segment_id,json_extract(metadata,'$.timePs') AS time_ps,
                   json_extract(metadata,'$.rmsd') AS rmsd,json_extract(metadata,'$.analysisStatus') AS scheduled,
                   analysis IS NOT NULL AS has_analysis,json_extract(analysis,'$.analysisStatus') AS state,
                   json_array_length(analysis,'$.pockets') AS pockets,json_extract(analysis,'$.detector.calibrated') AS calibrated,
                   json_extract(analysis,'$.errorType') AS error_type
            FROM frames WHERE run_id=? ORDER BY seq
        """, (run_id,)):
            result["coordinateFrames"] += 1
            times.add(frame["time_ps"]); rmsd.add(frame["rmsd"])
            if frame["segment_id"] not in result["segmentIds"]:
                result["segmentIds"].append(frame["segment_id"])
            if not frame["has_analysis"]:
                analysis["pendingFrames" if frame["scheduled"] == "pending" else "notScheduledFrames"] += 1
                continue
            if frame["state"] == "failed":
                analysis["failedFrames"] += 1
                analysis["failedSamples"].append({"frameSeq": frame["seq"], "timePs": frame["time_ps"], "errorType": frame["error_type"]})
            elif frame["state"] == "complete":
                analysis["successfulFrames"] += 1
                analysis["framesWithPockets" if frame["pockets"] else "emptyFrames"] += 1
                analysis["calibratedFrames" if frame["calibrated"] == 1 else "uncalibratedOrUnknownFrames"] += 1
                assessed.add(frame["time_ps"])
                analysis["lastSuccessfulFrameSeq"] = frame["seq"]
            else:
                analysis["unknownStatusFrames"] += 1
        result.update(coordinateTimeRangePs=_span(times), latestCoordinateTimePs=times.last, rmsdAngstrom=rmsd.result())
        analysis.update(successfulTimeRangePs=_span(assessed), lastSuccessfulTimePs=assessed.last)
        analysis["expectedFrames"] = sum(analysis[key] for key in ("successfulFrames", "failedFrames", "pendingFrames", "unknownStatusFrames"))
        if analysis["expectedFrames"]:
            analysis["successfulSampleFraction"] = analysis["successfulFrames"] / analysis["expectedFrames"]
        tracks = {}
        last_frame, seen = None, set()
        for row in db.execute("""
            SELECT frame.seq,json_extract(frame.metadata,'$.timePs') AS time_ps,
                   json_object('id',json_extract(pocket.value,'$.id'),
                               'volume',json_extract(pocket.value,'$.volume'),
                               'deltaVolume',json_extract(pocket.value,'$.deltaVolume'),
                               'residues',json_extract(pocket.value,'$.residues'),
                               'label',json_extract(pocket.value,'$.label'),
                               'persistence',json_extract(pocket.value,'$.persistence'),
                               'persistent',json_extract(pocket.value,'$.persistent'),
                               'preparationSensitive',json_extract(pocket.value,'$.preparationSensitive')) AS pocket
            FROM frames AS frame JOIN json_each(frame.analysis,'$.pockets') AS pocket
            WHERE frame.run_id=? AND json_extract(frame.analysis,'$.analysisStatus')='complete'
            ORDER BY frame.seq,pocket.key
        """, (run_id,)):
            pocket = json.loads(row["pocket"])
            if row["seq"] != last_frame:
                last_frame, seen = row["seq"], set()
            identifier = pocket["id"]
            if not isinstance(identifier, int) or identifier in seen:
                continue
            seen.add(identifier)
            pocket["residues"] = pocket.get("residues") or []
            pocket = annotate_reference_sites([pocket], run["target_id"])[0]
            if identifier not in tracks:
                tracks[identifier] = {"id": identifier, "observedSamples": 0, "persistentSamples": 0,
                                      "preparationSensitiveSamples": 0, "preparationSensitivityUnknownSamples": 0,
                                      "firstFrameSeq": row["seq"], "firstTimePs": row["time_ps"], "labels": {},
                                      "_volume": _Stats(), "_delta": _Stats(), "_persistence": _Stats(),
                                      "_references": {}, "_modeled": set(), "maximumVolumeFrame": None}
            track = tracks[identifier]
            track["observedSamples"] += 1
            track.update(lastFrameSeq=row["seq"], lastTimePs=row["time_ps"])
            label = pocket["label"] or "unclassified"
            track["labels"][label] = track["labels"].get(label, 0) + 1
            result["pocketObservations"] += 1
            if pocket["persistent"] == 1:
                track["persistentSamples"] += 1; result["persistentPocketObservations"] += 1
            if pocket["preparationSensitive"] == 1:
                track["preparationSensitiveSamples"] += 1; result["preparationSensitivePocketObservations"] += 1
                track["_modeled"].update(modeled & set(pocket["residues"]))
            elif pocket["preparationSensitive"] is None:
                track["preparationSensitivityUnknownSamples"] += 1; result["preparationSensitivityUnknownObservations"] += 1
            volume = _number(pocket["volume"])
            if volume is not None and volume >= 0:
                if track["_volume"].maximum is None or volume > track["_volume"].maximum:
                    track["maximumVolumeFrame"] = {"frameSeq": row["seq"], "timePs": row["time_ps"], "pocketId": identifier}
                track["_volume"].add(volume); volumes.add(volume)
            track["_delta"].add(pocket["deltaVolume"])
            persistence = _number(pocket["persistence"])
            if persistence is not None and 0 <= persistence <= 1:
                track["_persistence"].add(persistence)
            reference = pocket.get("referenceSite")
            if reference:
                result["referenceOverlapPocketObservations"] += 1
                if reference["id"] not in track["_references"]:
                    track["_references"][reference["id"]] = {"id": reference["id"], "description": reference["description"],
                        "sourcePdbId": reference["sourcePdbId"], "sourceSha256": reference["sourceSha256"],
                        "ligand": reference["ligand"], "referenceCutoffAngstrom": reference["referenceCutoffAngstrom"],
                        "referenceResidues": reference["referenceResidues"], "thresholds": reference["thresholds"],
                        "observedSamples": 0, "_recall": _Stats(), "_jaccard": _Stats()}
                ref = track["_references"][reference["id"]]
                ref["observedSamples"] += 1
                ref["_recall"].add(reference["referenceResidueRecall"]); ref["_jaccard"].add(reference["residueJaccard"])
        result["totalTrackedSites"] = len(tracks)
        result["omittedDetailedSites"] = max(0, len(tracks) - DETAILED_SITES_LIMIT)
        ranked = sorted(tracks, key=lambda identifier: (-tracks[identifier]["observedSamples"],
                                                        -tracks[identifier]["persistentSamples"], identifier))
        for identifier in ranked[:DETAILED_SITES_LIMIT]:
            track = tracks[identifier]
            track["observedFractionOfSuccessfulSamples"] = track["observedSamples"] / analysis["successfulFrames"]
            track["volumeAngstrom3"] = track.pop("_volume").result()
            track["deltaVolumeAngstrom3"] = track.pop("_delta").result()
            track["rollingSamplePersistence"] = track.pop("_persistence").result()
            track["preparationSensitiveResidues"] = sorted(track.pop("_modeled"))
            refs = track.pop("_references")
            track["referenceSites"] = []
            for ref_id in sorted(refs):
                reference = refs[ref_id]
                reference["referenceResidueRecall"] = reference.pop("_recall").result()
                reference["residueJaccard"] = reference.pop("_jaccard").result()
                track["referenceSites"].append(reference)
            result["sites"].append(track)
        result["pocketVolumeAngstrom3"] = volumes.result()
        return result


def annotate_report(store, data: dict) -> dict:
    """Add per-run measured summaries to an independent report-data copy."""
    result = deepcopy(data)
    trajectory_count = eligible_count = 0
    for row in result.get("runs", []):
        observation = summarize_run_observations(store, row["runId"])
        row["observations"] = observation
        trajectory_count += int(observation["trajectoryObservationsIncluded"])
        eligible_count += int(observation["eligibleForReplicaSummary"])
    result["observationSummary"] = {"schemaVersion": 1, "trajectoryRowsSummarized": trajectory_count,
                                    "productionRowsSummarized": eligible_count,
                                    "cohortNotice": "Production eligibility is not campaign membership; the report's explicit campaign cohort determines nine-replica completion.",
                                    "interpretation": INTERPRETATION}
    return result
