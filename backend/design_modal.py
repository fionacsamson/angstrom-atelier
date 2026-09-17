"""Private, bounded design workers; deploying this module never launches a design."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import time

import modal

APP_NAME = 'angstrom-atelier-design'
app = modal.App(APP_NAME)
volume = modal.Volume.from_name('angstrom-designs', create_if_missing=True)
models = modal.Volume.from_name('angstrom-design-models', create_if_missing=True)
events = modal.Queue.from_name('angstrom-events', create_if_missing=True)
CPU_BASE = 'debian:bookworm-slim@sha256:88200866dfff7ea7f5cbcb6ec7c8a701889efe6fe859fe64d6990e4b07ea4171'
GPU_BASE = 'nvidia/cuda:12.6.3-runtime-ubuntu24.04@sha256:92906d87596d638d35015c6353053121bd299d25943b875763321653884ba924'
small_image = (modal.Image.from_registry(CPU_BASE, add_python='3.12')
               .apt_install('libgomp1', 'libgl1', 'libglib2.0-0')
               .pip_install_from_requirements('requirements-design.lock.txt')
               .pip_install('modal==1.5.5')
               .add_local_python_source('backend'))
protein_image = (modal.Image.from_registry(GPU_BASE, add_python='3.12')
                 .apt_install('libgl1', 'libglib2.0-0', 'git')
                 .pip_install_from_requirements('requirements-protein-design.lock.txt')
                 .add_local_python_source('backend'))


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_bytes(_json(value)); temporary.replace(path)


def _run(job, workflow):
    started = time.time()
    run_id = job['runId']
    if not re.fullmatch(r'[a-f0-9-]{36}', run_id):
        raise ValueError('Invalid design identifier')
    if job.get('workflow') != workflow:
        raise ValueError('Design engine mismatch')
    wall = job['wallSeconds']
    maximum = 600 if workflow == 'small-molecule' else 1800
    if not isinstance(wall, int) or not 30 <= wall <= maximum:
        raise ValueError('Design wall limit is out of range')
    rate = .25 if workflow == 'small-molecule' else 3.
    reservation = job.get('reservationUsd', 0)
    if not math.isfinite(reservation) or reservation + 1e-6 < rate * (wall + 60) / 3600:
        raise ValueError('Design has no sufficient persisted cost reservation')
    stamp = datetime.fromisoformat(job['deadlineUtc'].replace('Z', '+00:00'))
    if stamp.tzinfo is None: raise ValueError('Deadline must have a timezone')
    deadline = min(stamp.timestamp(), started + wall) - 10
    source = job['source']
    if hashlib.sha256(_json(source)).hexdigest() != job['sourceSha256']:
        raise ValueError('Design input checksum mismatch')
    volume.reload()
    directory = Path('/designs/designs') / run_id
    directory.mkdir(parents=True, exist_ok=True)
    if (directory / 'invocation.json').exists():
        raise ValueError('Design invocation already exists; reconcile instead of dispatching again')
    _atomic(directory / 'invocation.json', {k: v for k, v in job.items() if k != 'source'})
    _atomic(directory / 'source.json', source)
    manifest = {'schemaVersion': 1, 'runId': run_id, 'sourceSha256': job['sourceSha256'],
                'workflow': workflow, 'status': 'running', 'artifacts': []}
    _atomic(directory / 'manifest.json', manifest); volume.commit()
    cancelled, last_check, last_progress = False, 0., 0.

    def stopped():
        nonlocal cancelled, last_check
        if not cancelled and time.monotonic() - last_check >= 1:
            last_check = time.monotonic()
            try:
                control = events.get(block=False, partition=run_id + '-control')
                cancelled = control.get('kind', control.get('action')) == 'stop'
            except Exception: pass
        return cancelled or time.time() >= deadline

    def progress(value=None, **kwargs):
        nonlocal last_progress
        content = value if isinstance(value, dict) else {'message': str(value)}
        manifest['progress'] = {**content, **kwargs}
        if time.monotonic() - last_progress >= 2:
            _atomic(directory / 'manifest.json', manifest); volume.commit()
            last_progress = time.monotonic()

    try:
        if stopped():
            result = {'status': 'wall_limit', 'candidates': [], 'warnings': ['The persisted deadline expired before design could start.']}
        else:
            options = {**job['options'], 'candidateLimit': job['options'].get('candidateCount', 1),
                       'deadline': deadline, 'wallSeconds': max(1, int(deadline - time.time())), 'modelCache': '/models'}
            if workflow == 'small-molecule':
                from .small_molecule_design import run_small_molecule_design
                result = run_small_molecule_design(source, directory / 'small-molecule', options, progress=progress, stopped=stopped)
            else:
                from .protein_design import run_protein_design
                result = run_protein_design(source, directory, options, progress=progress, cancelled=stopped)
                models.commit()
        if cancelled: result['status'] = 'cancelled'
        elif time.time() >= deadline and result.get('status') not in {'completed', 'partial'}: result['status'] = 'wall_limit'
    except Exception as exc:
        result = {'status': 'failed', 'candidates': [], 'error': str(exc), 'errorType': type(exc).__name__}
    result.update(schemaVersion=1, runId=run_id, sourceSha256=job['sourceSha256'], workflow=workflow,
                  computeSeconds=round(time.time() - started, 3),
                  reservationUsd=reservation, costBasis='Conservative full reservation retained; Modal billing is authoritative',
                  finishedAt=datetime.now(timezone.utc).isoformat())
    # Engine paths are relative to this immutable job directory, never arbitrary files.
    for candidate in result.get('candidates', []):
        for key in ('sdfPath', 'pdbPath', 'cifPath', 'complexPath', 'fastaPath', 'metricsPath'):
            value = candidate.get(key)
            if value:
                relative = Path(value)
                if relative.is_absolute(): relative = relative.relative_to(directory)
                elif workflow == 'small-molecule': relative = Path('small-molecule') / relative
                if '..' in relative.parts: raise ValueError('Invalid candidate artifact path')
                candidate[key] = f'designs/{run_id}/{relative.as_posix()}'
    _atomic(directory / 'result.json', result)
    artifacts = []
    for path in sorted(directory.rglob('*')):
        if not path.is_file() or path.name == 'manifest.json' or path.suffix == '.tmp': continue
        relative_parts = path.relative_to(directory).parts
        # Publish useful inputs, provenance, normalized candidates and final metrics.
        # Intermediate tensors and model caches are not client result artifacts.
        if relative_parts[0] == 'pipeline' and not (len(relative_parts) == 3 and relative_parts[1] == 'final_ranked_designs' and path.suffix == '.csv'):
            continue
        if path.suffix not in {'.json', '.pdb', '.pdbqt', '.sdf', '.cif', '.fasta', '.md', '.yaml', '.log', '.csv', '.f32'}:
            continue
        if path.stat().st_size > 40_000_000: continue
        relative = path.relative_to(Path('/designs')).as_posix()
        artifacts.append({'path': relative, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                          'kind': 'result' if path.name == 'result.json' else 'design'})
    if len(artifacts) > 100: raise ValueError('Design artifact limit exceeded')
    manifest.update(status=result['status'], artifacts=artifacts, resultPath=f'designs/{run_id}/result.json',
                    error=result.get('error'), computeSeconds=result['computeSeconds'])
    _atomic(directory / 'manifest.json', manifest); volume.commit()
    return manifest


@app.function(image=small_image, cpu=(2, 2), memory=4096, volumes={'/designs': volume},
              max_containers=1, min_containers=0, buffer_containers=0, scaledown_window=2,
              timeout=600, startup_timeout=60, retries=0)
def design_small_molecule(job: dict):
    return _run(job, 'small-molecule')


@app.function(image=protein_image, gpu='L40S', cpu=(4, 4), memory=16384,
              volumes={'/designs': volume, '/models': models},
              max_containers=1, min_containers=0, buffer_containers=0, scaledown_window=2,
              timeout=1800, startup_timeout=60, retries=0)
def design_protein(job: dict):
    return _run(job, 'protein-binder')
