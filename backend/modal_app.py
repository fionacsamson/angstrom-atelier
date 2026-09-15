"""Private Modal SDK functions. Importing does not deploy or start paid compute.

Deploy only after the local cumulative ledger and $50 workspace cap are recorded.
All GPU work uses the SAME max-one-container function, including preparation.
"""
from __future__ import annotations
from datetime import datetime, timezone
import json
import math
import os
import threading
import uuid
import re
import tempfile
import time
from pathlib import Path
import modal

APP_NAME = 'angstrom-atelier'
FPOCKET_SHA256 = '62b3da6490eeab0db488f0182150d340de2be0be23f4fd1def9d5846ce724ede'
# CUDA runtime tag and exact Python package releases; source archives are checked.
GPU_BASE = 'nvidia/cuda:12.6.3-runtime-ubuntu24.04@sha256:92906d87596d638d35015c6353053121bd299d25943b875763321653884ba924'
SCIENTIFIC_PACKAGES = ['openmm[cuda12]==8.6.0', 'numpy==2.5.3', 'scipy==1.18.1', 'modal==1.5.5',
                       'nvidia-cuda-cupti-cu12==12.9.79', 'nvidia-cuda-nvcc-cu12==12.9.86',
                       'nvidia-cuda-nvrtc-cu12==12.9.86', 'nvidia-cuda-runtime-cu12==12.9.79',
                       'nvidia-cufft-cu12==11.4.1.4', 'nvidia-nvjitlink-cu12==12.9.86',
                       'pdbfixer @ https://github.com/openmm/pdbfixer/archive/refs/tags/v1.12.tar.gz#sha256=a5c0b05dfaf2cdcad3b8ffc9ee1e6a955628aade0dda653da04d4a12ba4fe3ec']
app = modal.App(APP_NAME)
runs_volume = modal.Volume.from_name('angstrom-runs', create_if_missing=True)
analysis_volume = modal.Volume.from_name('angstrom-analysis', create_if_missing=True)
events = modal.Queue.from_name('angstrom-events', create_if_missing=True)
gpu_image = (modal.Image.from_registry(GPU_BASE, add_python='3.13')
             .pip_install(*SCIENTIFIC_PACKAGES)
             .add_local_python_source('backend'))
CPU_BASE = 'debian:bookworm-slim@sha256:88200866dfff7ea7f5cbcb6ec7c8a701889efe6fe859fe64d6990e4b07ea4171'
cpu_image = (modal.Image.from_registry(CPU_BASE, add_python='3.13')
             .apt_install('gcc', 'g++', 'make', 'libnetcdf-dev', 'curl', 'ca-certificates')
             .run_commands(
                 'curl --fail --location --retry 3 https://github.com/Discngine/fpocket/archive/refs/tags/4.2.3.tar.gz --output /tmp/fpocket.tar.gz',
                 f'echo "{FPOCKET_SHA256}  /tmp/fpocket.tar.gz" | sha256sum --check --strict',
                 'mkdir -p /opt/fpocket && tar -xzf /tmp/fpocket.tar.gz --strip-components=1 -C /opt/fpocket',
                 'cd /opt/fpocket && make && make install',
                 'rm /tmp/fpocket.tar.gz')
             .pip_install('numpy==2.5.3', 'modal==1.5.5')
             .add_local_python_source('backend'))

# Lazily created inside the worker on its first actual invocation; never derive
# worker identity from the local process importing this deployment module.
_WORKER_PROCESS_ID = None
_WORKER_SESSION_ID = None
_WORKER_INVOCATION_COUNT = 0
_WORKER_STARTUP_LOCK = threading.Lock()

def _worker_startup(requested_at, started: float) -> dict:
    """Measure function entry and process reuse without guessing physical warmth.

    A module-global UUID/counter survives invocations in this worker process.
    Modal may replace a process/container; neither a first invocation nor reuse
    establishes CUDA/context readiness. Cross-host wall-clock latency can be
    unavailable or clock-skewed and is never silently clamped to zero.
    """
    global _WORKER_PROCESS_ID, _WORKER_SESSION_ID, _WORKER_INVOCATION_COUNT
    with _WORKER_STARTUP_LOCK:
        process_id = os.getpid()
        if _WORKER_PROCESS_ID != process_id or _WORKER_SESSION_ID is None:
            _WORKER_PROCESS_ID = process_id
            _WORKER_SESSION_ID = str(uuid.uuid4())
            _WORKER_INVOCATION_COUNT = 0
        _WORKER_INVOCATION_COUNT += 1
        result = {
            'workerSessionId': _WORKER_SESSION_ID,
            'invocationNumber': _WORKER_INVOCATION_COUNT,
            'classification': ('first_invocation_in_worker_process' if _WORKER_INVOCATION_COUNT == 1
                               else 'reused_worker_process'),
            'classificationBasis': 'Process-local UUID and invocation counter; not a claim of CUDA or physical cold/warm state',
            'workerStartedAt': datetime.fromtimestamp(started, timezone.utc).isoformat(),
            'requestedAt': requested_at if isinstance(requested_at, str) else None,
            'requestToWorkerStartSeconds': None,
            'latencyBasis': 'Caller wall-clock request timestamp to worker function entry; includes dispatch, queue and startup',
        }
    if not isinstance(requested_at, str) or not requested_at:
        result['clockStatus'] = 'missing_request_timestamp'
        return result
    try:
        request_time = datetime.fromisoformat(requested_at.replace('Z', '+00:00'))
        if request_time.tzinfo is None:
            result['clockStatus'] = 'request_timestamp_missing_timezone'
            return result
        latency = started - request_time.timestamp()
        if latency < 0:
            result['clockStatus'] = 'negative_cross_host_interval'
            return result
        result.update(requestToWorkerStartSeconds=latency, clockStatus='wall_clock_interval_observed')
    except (ValueError, TypeError, OverflowError):
        result['clockStatus'] = 'invalid_request_timestamp'
    return result

def _identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', value):
        raise ValueError('Invalid durable run/segment identifier')
    return value

def _path(root: Path, value: str) -> Path:
    relative = Path(value)
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Artifact paths must be volume-relative')
    result = (root / relative).resolve()
    if not result.is_relative_to(root.resolve()): raise ValueError('Artifact path escapes volume')
    return result

def _deadline(job: dict, now: float) -> float:
    wall = float(job.get('wallSeconds', 1800))
    if not math.isfinite(wall) or not 1 <= wall <= 1800: raise ValueError('Invocation wall time must be 1–1800 seconds')
    stamp = datetime.fromisoformat(job['deadlineUtc'].replace('Z', '+00:00'))
    if stamp.tzinfo is None: raise ValueError('Deadline must carry a timezone')
    # Leave ten seconds for committed cancellation/checkpoint cleanup.
    return min(now + wall, stamp.timestamp()) - 10

def _chunk_manifest(root: Path, run_id: str, value: str) -> Path:
    requested = _path(root, value)
    # Read-only Modal Volume mounts can be symlinks. Compare canonical paths
    # on both sides without weakening the run-specific containment check.
    expected = (root / 'runs' / _identifier(run_id) / 'chunks').resolve()
    if not requested.is_relative_to(expected) or requested.suffix != '.json':
        raise ValueError("Expected this run's chunk manifest")
    return requested

def _notice(value: dict, run_id: str):
    try: events.put(value, block=False, partition=run_id)
    except Exception: pass  # The committed Volume manifest remains the recovery authority.

def _stopped(run_id: str) -> bool:
    try:
        value = events.get(block=False, partition=run_id + '-control')
        return isinstance(value, dict) and (value.get('kind') == 'stop' or value.get('action') == 'stop')
    except Exception: return False

@app.function(image=gpu_image, gpu='L4', cpu=2, memory=8192, volumes={'/runs': runs_volume},
              max_containers=1, min_containers=0, buffer_containers=0, scaledown_window=2,
              timeout=1800, startup_timeout=300, retries=0)
def simulate(job: dict) -> dict:
    started = time.time()
    startup = _worker_startup(job.get('requestedAt'), started)
    from .simulation import prepare_structure, equilibrate, produce, atomic_json, immutable_bytes, json_bytes, verify_preparation_target
    from .targets import resolve_target, target_definition_hash
    root = Path('/runs'); deadline = _deadline(job, started)
    run_id, segment_id = _identifier(job['runId']), _identifier(job['segmentId'])
    target = resolve_target(job['targetId'], job.get('targetDefinition'), job.get('sourcePdb'),
                            require_source=job.get('phase') == 'prepare' and not job.get('preparationPath'))
    last_control_check, cancelled = 0., False
    def stop_requested():
        nonlocal last_control_check, cancelled
        now = time.monotonic()
        if not cancelled and now-last_control_check >= 1.:
            cancelled = _stopped(run_id); last_control_check = now
        return cancelled
    if not 1 <= int(job['seed']) <= 2_147_483_646: raise ValueError('Seed is out of range')
    if not 0 < float(job.get('durationNs', 5)) <= 50: raise ValueError('Duration must be in (0, 50] ns')
    # The trusted local service persists reservations BEFORE .spawn(); remote checks bound this allocation.
    rate, reservation = float(job.get('hourlyRateUsd', 0)), float(job.get('reservationUsd', 0))
    if not 0 < rate <= 100 or reservation <= 0 or rate * float(job.get('wallSeconds', 1800)) / 3600 > reservation + 1e-6:
        raise ValueError('Missing/insufficient confirmed compute reservation')
    runs_volume.reload()
    invocation_path = root / 'runs' / run_id / 'invocations' / f'{segment_id}.json'
    if invocation_path.exists():
        raise ValueError('This run/segment was already dispatched. Reconcile its saved status; a retry needs an explicit new segment and checkpoint.')
    immutable_bytes(invocation_path, json_bytes({'runId':run_id,'segmentId':segment_id,'startedAt':startup['workerStartedAt'],'workerStartup':startup,
                                               'deadlineUtc':job['deadlineUtc'],'reservationUsd':reservation,'phase':job.get('phase','production'),
                                               'targetId':target['id'],'sourceSha256':target['sourceSha256'],
                                               'targetDefinitionHash': target_definition_hash(target) if target.get('builtin') is False else None}))
    runs_volume.commit()
    status_path = root / 'runs' / run_id / 'status.json'
    result = {'runId': run_id, 'segmentId': segment_id, 'status': 'running', 'phase': job.get('phase', 'production'), 'workerStartup': startup}
    atomic_json(status_path, result); runs_volume.commit()
    try:
        if deadline <= time.time():
            result['status'] = 'paused_deadline'
        elif job.get('phase') == 'prepare':
            if job.get('preparationPath'):
                prep_path = _path(root, job['preparationPath'])
                if prep_path.name == 'preparation.json': prep_path = prep_path.parent
            else:
                prepared = prepare_structure(target['id'], root, int(job['seed']), 'CUDA',
                                              job.get('targetDefinition'), job.get('sourcePdb')); prep_path = prepared['path']
                runs_volume.commit()
            source_manifest = json.loads((prep_path / 'preparation.json').read_text())
            verify_preparation_target(source_manifest, target)
            if source_manifest['targetId'] != target['id'] or source_manifest['seed'] != int(job['seed']):
                raise ValueError('Preparation continuation must retain its exact target and seed')
            if job.get('preparationHash') and job['preparationHash'] != source_manifest['preparationHash']:
                raise ValueError('Preparation continuation hash mismatch')
            manifest = equilibrate(prep_path, deadline, stop_requested, runs_volume.commit)
            result.update({'status': 'pending_review' if manifest['complete'] else 'preparation_incomplete',
                           'preparationPath': str(prep_path.relative_to(root)), 'preparationHash': manifest['preparationHash'],
                           'preparation': manifest})
        elif job.get('phase', 'production') == 'production':
            prep_path = _path(root, job['preparationPath'])
            if prep_path.name == 'preparation.json': prep_path = prep_path.parent
            result = produce(prep_path, root, {**job, 'targetId': target['id']}, deadline,
                             stop_requested, runs_volume.commit, lambda value: _notice(value, run_id))
        else: raise ValueError('phase must be prepare or production')
    except Exception as error:
        if status_path.exists(): result.update(json.loads(status_path.read_text()))
        result.update({'status': 'failed', 'error': str(error), 'errorType': type(error).__name__})
        raise
    finally:
        result.update({'workerStartup': startup, 'computeSeconds': time.time() - started,
                       'costUsd': (time.time() - started) / 3600 * rate,
                       'costBasis': 'Estimate using caller confirmed combined ceiling, not authoritative Modal billing',
                       'finishedAt': datetime.now(timezone.utc).isoformat()})
        atomic_json(status_path, result); runs_volume.commit(); _notice({'kind': 'status_committed', 'path': f'runs/{run_id}/status.json'}, run_id)
    return result

@app.function(image=cpu_image, cpu=2, memory=4096,
              volumes={'/runs': runs_volume.with_mount_options(read_only=True), '/analysis': analysis_volume},
              max_containers=1, min_containers=0, buffer_containers=0, scaledown_window=2,
              timeout=1800, startup_timeout=300, retries=0)
def analyze(job: dict) -> dict:
    """Catch up in durable frame order to the requested chunk, without idle CPU polling."""
    from .simulation import checked_coordinates, immutable_bytes, json_bytes, sha256, atomic_json
    from .pockets import detect_pockets, PocketTracker
    from .reference_sites import annotate_reference_sites
    root, analysis_root = Path('/runs'), Path('/analysis')
    run_id = _identifier(job['runId']); started = time.time(); deadline = _deadline(job, started)
    if deadline <= time.time(): return {'status': 'paused_deadline', 'analyzedFrames': 0}
    if job.get('phase') == 'calibrate':
        from .pockets import calibrate_reference, DEFAULT_SETTINGS
        reference_id = _identifier(job['referenceId'])
        if deadline <= time.time(): return {'status': 'paused_deadline', 'analyzedFrames': 0}
        if sha256(job['proteinPdb'].encode()) != job['expectedSha256']: raise ValueError('Calibration source checksum mismatch')
        settings_hash = sha256(json.dumps({**DEFAULT_SETTINGS, **(job.get('calibrationSettings') or {})}, sort_keys=True).encode())
        relative = f"calibrations/{settings_hash}/{reference_id}-{job['expectedSha256']}.json"
        analysis_volume.reload()
        if (analysis_root / relative).exists():
            return {'status': 'pending_review', 'path': relative, 'result': json.loads((analysis_root / relative).read_text()), 'cached': True}
        with tempfile.TemporaryDirectory(prefix='angstrom-calibration-') as temporary:
            result = calibrate_reference(job['proteinPdb'], job['expectedSha256'], job['ligandXyz'],
                                         job['referenceResidues'], Path(temporary), job.get('calibrationSettings'),
                                         timeout_seconds=max(1, min(60, deadline-time.time())))
        result.update({'referenceId': reference_id, 'runId': run_id, 'analyzedAt': datetime.now(timezone.utc).isoformat()})
        relative = f"calibrations/{result['detector']['settingsHash']}/{reference_id}-{result['sourceSha256']}.json"
        immutable_bytes(analysis_root / relative, json_bytes(result)); analysis_volume.commit()
        return {'status': 'pending_review', 'path': relative, 'result': result}
    requested = _chunk_manifest(root, run_id, job['manifestPath'])
    runs_volume.reload(); analysis_volume.reload()
    tracking_path = analysis_root / 'runs' / run_id / 'tracking' / 'state.json'
    tracker = PocketTracker(json.loads(tracking_path.read_text()) if tracking_path.exists() else None)
    analyzed, failures = 0, []
    for manifest_path in sorted((root / 'runs' / run_id / 'chunks').glob('*.json')):
        if manifest_path.name > requested.name: break
        manifest = json.loads(manifest_path.read_text())
        if manifest['runId'] != run_id: raise ValueError('Chunk run identity mismatch')
        topology = json.loads(_path(root, manifest['topologyPath']).read_text())
        if topology['metadata']['topologyHash'] != manifest['topologyHash']: raise ValueError('Topology hash mismatch')
        payload = _path(root, manifest['coordinatesPath']).read_bytes()
        if sha256(payload) != manifest['sha256']: raise ValueError('Coordinate checksum mismatch')
        coordinates = checked_coordinates(payload, manifest['atomCount'], len(manifest['frames']))
        for i, frame in enumerate(manifest['frames']):
            if frame['seq'] <= tracker.last_frame_seq: continue
            # Measured physical time, independent of chunk boundaries and segment IDs.
            if abs(frame['timePs'] / 10 - round(frame['timePs'] / 10)) > 1e-6: continue
            if time.time() >= deadline:
                return {'status': 'paused_deadline', 'analyzedFrames': analyzed, 'failures': failures}
            relative = f"runs/{run_id}/analysis/{frame['seq']:09d}.json"
            output = analysis_root / relative
            if output.exists():
                saved = json.loads(output.read_text())
                state = analysis_root / 'runs' / run_id / 'tracking' / f"{frame['seq']:09d}.json"
                if state.exists(): tracker = PocketTracker(json.loads(state.read_text()))
                continue
            common = {'schemaVersion': 2, 'runId': run_id, 'segmentId': manifest['segmentId'], 'frameSeq': frame['seq'],
                      'frameId': frame['frameId'], 'timePs': frame['timePs'], 'topologyHash': manifest['topologyHash'],
                      'preparationHash': topology['metadata']['preparationHash'], 'coordinateUnit': 'angstrom',
                      'coordinatesSha256': manifest['sha256'], 'analyzedAt': datetime.now(timezone.utc).isoformat()}
            try:
                with tempfile.TemporaryDirectory(prefix='angstrom-fpocket-') as temporary:
                    pockets, detector = detect_pockets(topology['atoms'], coordinates[i], Path(temporary), job.get('calibrationSettings'),
                                                       timeout_seconds=max(1, min(60, deadline-time.time())))
                approval = job.get('approvedCalibration') or {}
                calibrated = (approval.get('settingsHash') == detector['settingsHash'] and approval.get('decision') == 'approved'
                              and approval.get('reviewer') and approval.get('reviewedAt') and approval.get('referenceResults'))
                detector['calibrated'] = bool(calibrated)
                if calibrated: detector['calibrationReview'] = approval
                tracked, track_events = tracker.update(pockets, frame['seq'], frame['timePs'])
                tracked = annotate_reference_sites(tracked, topology.get('targetId', topology['pdbId']))
                result = {**common, 'analysisStatus': 'complete', 'pockets': tracked, 'events': track_events, 'detector': detector,
                          'calibrationNotice': ('Reference detector comparison reviewed; openings remain hypotheses.' if calibrated else 'Uncalibrated detector settings; reference comparison is required before interpreting openings.')}
                immutable_bytes(analysis_root / 'runs' / run_id / 'tracking' / f"{frame['seq']:09d}.json", json_bytes(tracker.snapshot()))
                atomic_json(tracking_path, tracker.snapshot())
            except Exception as error:
                # Failure is not an empty detector sample and does not advance the tracker.
                result = {**common, 'analysisStatus': 'failed', 'pockets': [], 'detector': {'name': 'fpocket', 'version': '4.2.3'},
                          'error': str(error), 'errorType': type(error).__name__}
                failures.append(frame['seq'])
            immutable_bytes(output, json_bytes(result)); analysis_volume.commit()
            _notice({'kind': 'analysis_committed', 'path': relative, 'runId': run_id}, run_id); analyzed += 1
    return {'status': 'completed', 'analyzedFrames': analyzed, 'failedFrameSeqs': failures, 'computeSeconds': time.time()-started}
