"""Paid design routes use injected private transport; no cloud/network execution."""
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from zipfile import ZipFile

from fastapi.testclient import TestClient
import numpy as np
import pytest

from backend.api import create_app

ORIGIN = 'http://127.0.0.1:5173'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class DesignBridge:
    def __init__(self):
        self.launches = []

    def health(self):
        return {'modalConfigured': True, 'deployed': True, 'budgetConfirmed': True, 'canPrepare': True,
                'canLaunch': True, 'reason': None, 'approvedTargetIds': ['1UBQ']}

    def config(self):
        return {'designDeployed': True, 'hourlyRateUsd': 1.25}

    def estimate(self, wall_seconds):
        return 0.5

    def launch(self, run):
        self.launches.append(run)
        return 'fc-md-test'

    def reconcile(self, run):
        return None


class DesignTransport:
    def __init__(self):
        self.launches, self.files = [], {}
        self.fail = False

    def spawn(self, function, job):
        self.launches.append((function, job))
        if self.fail:
            raise TimeoutError('lost response')
        return 'fc-design-test'

    def read(self, path, max_bytes=100_000_000):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def poll(self, call_id):
        return None

    def cancel(self, run_id, call_id, force=False):
        return None

    def publish(self, job):
        prefix = 'designs/' + job['runId']
        self.files[prefix + '/candidate.sdf'] = b'test SDF contract artifact\n'
        result = {'schemaVersion': 1, 'runId': job['runId'], 'sourceSha256': job['sourceSha256'], 'workflow': job['workflow'],
                  'candidates': [{'id': 'fragment-1', 'smiles': 'c1ccccc1', 'name': 'Benzene', 'score': -3,
                     'sdfPath': prefix + '/candidate.sdf', 'poses': [{'atoms': [{'element': 'C'}], 'bonds': [], 'xyz': [[1,2,3]]}]}]}
        self.files[prefix + '/result.json'] = json.dumps(result).encode()
        artifacts = [{'path': key, 'sha256': sha(raw), 'kind': 'design'} for key, raw in self.files.items()]
        self.files[prefix + '/manifest.json'] = json.dumps({'schemaVersion': 1, 'runId': job['runId'], 'sourceSha256': job['sourceSha256'],
            'status': 'completed', 'resultPath': prefix + '/result.json', 'artifacts': artifacts}).encode()


def measured_source(store):
    # Packaged starter trajectories use fixture phase while retaining measured
    # explicit MD provenance. They are not the development heuristic fixture.
    run = store.create_run({'targetId': '3DMV', 'phase': 'fixture', 'segmentId': 'original-segment'}, 0, status='fixture')
    run_id = run['runId']
    atom = {'name': 'CA', 'element': 'C', 'resName': 'ALA', 'chain': 'A', 'resId': '99', 'insertionCode': 'B', 'residue': 'A:99:B'}
    store.set_topology(run_id, {'pdbId': '3DMV', 'atoms': [atom], 'bonds': [], 'caIndices': [0], 'title': 'Measured starter',
                               'metadata': {'coordinateUnit': 'angstrom', 'topologyHash': 'ordered-topology', 'solvent': 'explicit'}})
    path = f'runs/{run_id}/segments/original-segment.json'
    raw = json.dumps({'runId': run_id, 'segmentId': 'original-segment', 'software': {'OpenMM': '8.6.0'}}).encode()
    store.save_artifact(run_id, path, raw, sha(raw), kind='segment-provenance')
    store.add_frame(run_id, {'seq': 40, 'segmentId': 'original-segment', 'timePs': 20, 'xyz': [[1.23456789, 2, 3]],
        'topologyHash': 'ordered-topology', 'provenanceId': sha(raw), 'segmentProvenancePath': path})
    store.set_analysis(run_id, 40, {'analysisStatus': 'complete', 'detector': {'name': 'fpocket', 'version': '4.2.3'},
        'runId': run_id, 'segmentId': 'original-segment', 'frameSeq': 40, 'frameId': f'{run_id}:original-segment:40',
        'pockets': [{'id': 7, 'detector': 'fpocket', 'frameSeq': 40, 'center': [12,2,3], 'points': [[12,2,3]], 'radii': [2],
                     'residues': ['A:99:B'], 'volume': 100}]})
    return {'sourceRunId': run_id, 'frameSeq': 40, 'pocketId': 7, 'workflow': 'small-molecule',
            'options': {'wallSeconds': 60, 'candidateCount': 2}}


@pytest.fixture
def api_fixture(tmp_path, monkeypatch):
    # The algorithm's cavity/surface screen is tested separately. Here isolate
    # authorization, source fidelity, reservation and mutually exclusive jobs.
    import backend.protein_design as protein
    monkeypatch.setattr(protein, 'assess_surface_accessibility', lambda *a, **k: {'eligible': True, 'openRays': 1})
    bridge, transport = DesignBridge(), DesignTransport()
    app = create_app(tmp_path, bridge=bridge, design_transport=transport, targets=[{'id': '1UBQ', 'name': 'Ubiquitin'}, {'id': '3DMV', 'name': 'T4 lysozyme'}])
    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        token = client.get('/api/session', headers={'origin': ORIGIN}).json()['token']
        headers = {'X-Atelier-Token': token, 'origin': ORIGIN}
        request = measured_source(app.state.store)
        yield app, client, headers, request, bridge, transport


def test_design_routes_require_local_session_and_exact_measurement(api_fixture):
    app, client, headers, request, bridge, transport = api_fixture
    assert client.post('/api/designs', json=request).status_code == 401
    assert client.post('/api/designs/estimate', json=request).status_code == 401
    assert client.get('/api/designs/health').status_code == 401
    assert client.post('/api/designs', headers={**headers, 'origin': 'https://attacker.example'}, json=request).status_code == 403
    assert client.post('/api/designs', headers=headers, json={**request, 'frameSeq': 41}).status_code == 404
    assert client.post('/api/designs', headers=headers, json={**request, 'pocketId': 8}).status_code == 422
    assert transport.launches == []
    assert app.state.store.budget()['committedUsd'] == 0
    estimate = client.post('/api/designs/estimate', headers=headers, json={**request, 'workflow': 'protein-binder', 'options': {'candidateCount': 1}})
    assert estimate.status_code == 200
    assert estimate.json()['maximumCostUsd'] > 0
    assert client.post('/api/designs', headers=headers, json={**request, 'workflow': 'protein-binder', 'options': {'candidateCount': 1}}).status_code == 422


def test_design_api_recovery_exact_source_and_candidate_export(api_fixture):
    app, client, headers, request, bridge, transport = api_fixture
    response = client.post('/api/designs', headers=headers, json=request)
    assert response.status_code == 201, response.text
    job = response.json()
    assert job['source']['runId'] == request['sourceRunId']
    assert job['source']['frameSeq'] == 40
    assert app.state.store.budget()['committedUsd'] == job['reservationUsd']
    assert len(transport.launches) == 1
    assert not any(r['runId'] == job['runId'] for r in client.get('/api/runs', headers=headers).json())
    source = client.get(f"/api/designs/{job['runId']}/source", headers=headers)
    assert source.status_code == 200
    snapshot = source.json()
    expected = np.asarray([[1.23456789,2,3]], dtype='<f4').tobytes()
    assert np.asarray(snapshot['frames'][0]['xyz'], dtype='<f4').tobytes() == expected
    assert snapshot['atoms'][0]['insertionCode'] == 'B'
    transport.publish(job)
    app.state.designs.reconcile(job['runId'])
    result = client.get(f"/api/designs/{job['runId']}", headers=headers).json()
    assert result['status'] == 'completed'
    assert result['result']['candidates'][0]['id'] == 'fragment-1'
    history = client.get('/api/designs', headers=headers).json()
    assert 'result' not in history[0]
    exported = client.post(f"/api/designs/{job['runId']}/exports", headers=headers, json={'candidateId':'fragment-1'})
    assert exported.status_code == 201, exported.text
    assert 'path' not in exported.json()
    assert client.get(exported.json()['url']).status_code == 401
    download = client.get(exported.json()['url'], headers=headers)
    with ZipFile(io.BytesIO(download.content)) as archive:
        with ZipFile(io.BytesIO(archive.read('source.zip'))) as original:
            assert original.read('coordinates.f32') == expected
            assert json.loads(original.read('frame.json'))['seq'] == 40
        assert archive.read('results/candidate.sdf') == b'test SDF contract artifact\n'


def test_active_protein_design_blocks_md_and_preparation_until_forced_stop(api_fixture):
    app, client, headers, request, bridge, transport = api_fixture
    protein = {**request, 'workflow':'protein-binder', 'options': {'candidateCount':1, 'binderLength':60, 'wallSeconds':60, 'surfaceAcknowledged':True}}
    created = client.post('/api/designs', headers=headers, json=protein)
    assert created.status_code == 201, created.text
    run_id = created.json()['runId']
    production = client.post('/api/runs', headers=headers, json={'targetId':'1UBQ','wallSeconds':60})
    assert production.status_code == 409
    assert 'protein-binder design' in production.text
    preparation = client.post('/api/targets/3DMV/prepare', headers=headers, json={'wallSeconds':60})
    assert preparation.status_code == 409
    assert 'protein-binder design' in preparation.text
    assert bridge.launches == []
    stopped = client.post(f'/api/designs/{run_id}/cancel?force=true', headers=headers)
    assert stopped.status_code == 200
    assert stopped.json()['status'] == 'cancelled'
    admitted = client.post('/api/runs', headers=headers, json={'targetId':'1UBQ','wallSeconds':60})
    assert admitted.status_code == 201
    assert len(bridge.launches) == 1
    denied = client.post('/api/designs', headers=headers, json=protein)
    assert denied.status_code == 409
    assert 'active GPU' in denied.text
    # CPU design remains available while the sole GPU runs MD.
    assert client.post('/api/designs', headers=headers, json=request).status_code == 201


def test_exhausted_budget_never_dispatches_design(api_fixture):
    app, client, headers, request, bridge, transport = api_fixture
    app.state.store.create_run({'targetId':'1UBQ','phase':'fixture'}, 40, status='fixture')
    rejected = client.post('/api/designs', headers=headers, json=request)
    assert rejected.status_code == 409
    assert 'allowance exhausted' in rejected.text
    assert not transport.launches
    assert client.get('/api/designs', headers=headers).json() == []


def test_uncertain_design_launch_is_listed_and_can_recover_without_second_dispatch(api_fixture):
    app, client, headers, request, bridge, transport = api_fixture
    transport.fail = True
    response = client.post('/api/designs', headers=headers, json=request)
    assert response.status_code == 502
    jobs = client.get('/api/designs', headers=headers).json()
    assert len(jobs) == 1
    job = jobs[0]
    assert job['status'] == 'needs_attention'
    assert app.state.store.budget()['committedUsd'] == job['reservationUsd']
    transport.publish(job)
    app.state.designs.reconcile(job['runId'])
    recovered = client.get(f"/api/designs/{job['runId']}", headers=headers).json()
    assert recovered['status'] == 'completed'
    assert len(transport.launches) == 1

def test_design_history_filters_before_limit_and_keeps_sources_separate(api_fixture):
    app, client, headers, request, bridge, transport = api_fixture
    response = client.post('/api/designs', json=request, headers=headers)
    assert response.status_code == 201
    identifier = response.json()['runId']
    def listed(**query):
        response = client.get('/api/designs', params=query, headers=headers)
        assert response.status_code == 200
        return [job['runId'] for job in response.json()]
    assert listed(targetId='3DMV', sourceRunId=request['sourceRunId'], pocketId=7) == [identifier]
    assert listed(targetId='1M47') == []
    assert listed(sourceRunId='different-run') == []
    assert listed(pocketId=8) == []
    assert listed(targetId="' OR 1=1 --") == []
