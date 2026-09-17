import hashlib
import importlib.util
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest

# During staging this imports a module under the real backend package without
# editing that package. Once integrated, ordinary import is used.
try:
    from backend.design_service import DesignService, DesignUnavailable, DesignDispatchError, DesignExecutionFailed
except ModuleNotFoundError:
    spec = importlib.util.spec_from_file_location('backend.design_service', Path(__file__).parents[1] / 'backend/design_service.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    DesignService, DesignUnavailable = module.DesignService, module.DesignUnavailable
    DesignDispatchError, DesignExecutionFailed = module.DesignDispatchError, module.DesignExecutionFailed
from backend.store import Store, BudgetExceeded


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Bridge:
    def health(self):
        # A starter frame needs no new MD preparation approval.
        return {'modalConfigured': True, 'deployed': True, 'budgetConfirmed': True, 'canLaunch': False}


class Transport:
    def __init__(self, store):
        self.store, self.launches, self.cancellations = store, [], []
        self.files, self.poll_result = {}, None
        self.fail_dispatch = False
        self.fail_poll = False

    def spawn(self, function, job):
        assert self.store.get_run(job['runId'])['status'] == 'dispatching'
        assert self.store.budget()['committedUsd'] > 0
        assert (self.store.root/'designs'/job['runId']/'source.json').is_file()
        self.launches.append((function, job))
        if self.fail_dispatch:
            raise TimeoutError('response lost')
        return 'fc-test'

    def read(self, path, max_bytes=100_000_000):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def poll(self, call_id):
        if self.fail_poll:
            raise DesignExecutionFailed('confirmed execution failure')
        return self.poll_result

    def cancel(self, run_id, call_id, force=False):
        if force and not call_id:
            raise DesignUnavailable('no call identity')
        self.cancellations.append((run_id, call_id, force))

    def finish(self, run, *, status='completed'):
        prefix = f"designs/{run['runId']}"
        sdf_path = prefix + '/ligand.sdf'
        self.files[sdf_path] = b'real structure placeholder for contract test\n'
        result = {'schemaVersion': 1, 'runId': run['runId'], 'sourceSha256': run['sourceSha256'],
                  'workflow': run['workflow'], 'candidates': [{'id': 'fragment-1', 'name': 'Benzene', 'smiles': 'c1ccccc1',
                    'sdfPath': sdf_path, 'score': -3.4, 'scoreUnit': 'kcal/mol',
                    'poses': [{'atoms': [{'element': 'C'}], 'bonds': [], 'xyz': [[1.5, 2.5, 3.5]], 'coordinateUnit': 'angstrom'}]}]}
        result_path = prefix + '/result.json'
        self.files[result_path] = json.dumps(result).encode()
        manifest = {'schemaVersion': 1, 'runId': run['runId'], 'sourceSha256': run['sourceSha256'], 'status': status,
                    'resultPath': result_path, 'artifacts': [{'path': p, 'sha256': digest(self.files[p]), 'kind': 'result'} for p in [sdf_path, result_path]]}
        self.files[prefix + '/manifest.json'] = json.dumps(manifest).encode()
        return result, manifest


@pytest.fixture
def setup(tmp_path):
    store = Store(tmp_path)
    source = store.create_run({'targetId': '3DMV', 'phase': 'production', 'segmentId': 'segment-a'}, 0, status='completed')
    source_id = source['runId']
    atoms = [{'name': 'CA', 'element': 'C', 'residue': 'A:99:', 'resName': 'ALA', 'chain': 'A', 'resId': '99', 'insertionCode': ''}]
    topology = {'atoms': atoms, 'bonds': [], 'caIndices': [0], 'title': 'T4 Lysozyme', 'pdbId': '3DMV', 'metadata': {'topologyHash': 'topology-a', 'coordinateUnit': 'angstrom'}}
    store.set_topology(source_id, topology)
    provenance_path = f'runs/{source_id}/segments/segment-a.json'
    raw = json.dumps({'runId': source_id, 'segmentId': 'segment-a', 'software': {'OpenMM': '8.6'}}).encode()
    store.save_artifact(source_id, provenance_path, raw, digest(raw), kind='segment-provenance')
    store.add_frame(source_id, {'seq': 20, 'segmentId': 'segment-a', 'timePs': 10.0, 'topologyHash': 'topology-a',
                               'segmentProvenancePath': provenance_path, 'provenanceId': digest(raw), 'xyz': [[1.23456789, 2, 3]]})
    store.set_analysis(source_id, 20, {'analysisStatus': 'complete', 'runId': source_id, 'segmentId': 'segment-a', 'frameSeq': 20,
        'frameId': f'{source_id}:segment-a:20', 'detector': {'name': 'fpocket', 'version': '4.2.3'}, 'pockets': [{
            'id': 4, 'frameSeq': 20, 'detector': 'fpocket', 'center': [1,2,10], 'points': [[1,2,10]], 'radii': [2], 'residues': ['A:99:'], 'volume': 100}]})
    transport = Transport(store)
    service = DesignService(store, Bridge(), transport=transport, clock=lambda: 2_000_000_000)
    request = {'sourceRunId': source_id, 'frameSeq': 20, 'pocketId': 4, 'workflow': 'small-molecule', 'options': {'wallSeconds': 60, 'candidateCount': 2}}
    return store, service, transport, request


def test_snapshot_reservation_and_source_trajectory(setup):
    store, service, transport, request = setup
    run = service.create(request)
    assert run['maximumCostUsd'] == 0.008334
    assert run['config']['workerPhase'] == 'design'
    function, job = transport.launches[0]
    assert function == 'design_small_molecule'
    assert job['options']['candidateLimit'] == 2
    assert job['source']['coordinates'] == job['source']['xyz']
    expected = np.asarray([[1.23456789,2,3]], dtype='<f4').tobytes()
    assert run['source']['coordinateSha256'] == digest(expected)
    assert digest((store.root/'designs'/run['runId']/'source.json').read_bytes()) == run['sourceSha256']
    trajectory = service.source_trajectory(run['runId'])
    assert trajectory['runId'] == request['sourceRunId']
    assert trajectory['frames'][0]['seq'] == 20
    assert trajectory['frames'][0]['analysis']['detector']['name'] == 'fpocket'
    assert np.asarray(trajectory['frames'][0]['xyz'], dtype='<f4').tobytes() == expected
    assert service.list()[0]['runId'] == run['runId']


def test_protein_requires_surface_ack_and_serializes_gpu_admission(setup):
    store, service, transport, request = setup
    request = {**request, 'workflow': 'protein-binder', 'options': {'surfaceAcknowledged': True, 'binderLength': 65, 'wallSeconds': 60}}
    with pytest.raises(ValueError, match='accessible surface'):
        service.create({**request, 'options': {}})
    md = store.create_run({'targetId': '1UBQ', 'phase': 'production', 'workerPhase': 'production'}, 0.01)
    with pytest.raises(DesignUnavailable, match='active GPU'):
        service.create(request)
    assert transport.launches == []
    store.update_run(md['runId'], status='completed')
    run = service.create(request)
    assert run['options']['binderLength'] == 65
    assert service.has_active_gpu()
    assert transport.launches[0][0] == 'design_protein'
    with pytest.raises(DesignUnavailable):
        service.create(request)
    service.cancel(run['runId'], force=True)
    assert not service.has_active_gpu()


def test_budget_and_private_deployment_gates(setup):
    store, service, transport, request = setup
    store.create_run({'targetId': '1UBQ', 'phase': 'production'}, 40)
    with pytest.raises(BudgetExceeded):
        service.create(request)
    assert not transport.launches
    service.bridge.config = lambda: {'designDeployed': False}
    with pytest.raises(DesignUnavailable, match='Deploy the private design'):
        service.create(request)


def test_ambiguous_dispatch_retains_allowance_and_recovers_without_respawn(setup):
    store, service, transport, request = setup
    transport.fail_dispatch = True
    with pytest.raises(DesignDispatchError) as caught:
        service.create(request)
    run = service.get(caught.value.run_id)
    assert run['status'] == 'needs_attention'
    assert store.budget()['committedUsd'] == run['reservationUsd']
    service.reconcile(run['runId'])
    assert len(transport.launches) == 1
    result, _ = transport.finish(run)
    recovered = service.reconcile(run['runId'])
    assert recovered['result'] == result
    assert recovered['status'] == 'completed'
    assert len(transport.launches) == 1
    assert store.budget()['settledUsd'] == run['reservationUsd']


def test_poll_return_cannot_publish_unverified_candidates(setup):
    store, service, transport, request = setup
    run = service.create(request)
    transport.poll_result = {'status': 'completed', 'candidates': [{'id': 'unverified'}]}
    recovered = service.reconcile(run['runId'])
    assert recovered['status'] == 'needs_attention'
    assert recovered['result'] is None
    transport.finish(run)
    assert service.reconcile(run['runId'])['status'] == 'completed'


@pytest.mark.parametrize('tamper', ['source', 'hash', 'traversal', 'candidate', 'nan'])
def test_results_verify_identity_hashes_paths_and_coordinates(setup, tamper):
    store, service, transport, request = setup
    run = service.create(request)
    result, manifest = transport.finish(run)
    if tamper == 'source':
        manifest['sourceSha256'] = 'b' * 64
    elif tamper == 'hash':
        transport.files[manifest['artifacts'][0]['path']] = b'changed'
    elif tamper == 'traversal':
        manifest['artifacts'][0]['path'] = f"designs/{run['runId']}/../../private.json"
    elif tamper == 'candidate':
        result['candidates'][0]['sdfPath'] = 'other-run/private.sdf'
    elif tamper == 'nan':
        result['candidates'][0]['poses'][0]['xyz'][0][0] = float('nan')
    if tamper in {'candidate', 'nan'}:
        raw = json.dumps(result).encode()
        transport.files[manifest['resultPath']] = raw
        manifest['artifacts'][1]['sha256'] = digest(raw)
    transport.files[f"designs/{run['runId']}/manifest.json"] = json.dumps(manifest).encode()
    with pytest.raises(ValueError):
        service.reconcile(run['runId'])
    assert service.get(run['runId'])['result'] is None
    assert service.get(run['runId'])['status'] == 'running'


def test_progress_is_mutable_final_artifacts_are_immutable(setup):
    store, service, transport, request = setup
    run = service.create(request)
    path = f"designs/{run['runId']}/manifest.json"
    transport.files[path] = json.dumps({'schemaVersion': 1, 'runId': run['runId'], 'sourceSha256': run['sourceSha256'], 'status': 'running', 'progress': {'stage': 'docking'}}).encode()
    assert service.reconcile(run['runId'])['metadata']['designProgress']['stage'] == 'docking'
    assert not store.has_artifact(run['runId'], path)
    transport.finish(run, status='partial')
    finished = service.reconcile(run['runId'])
    assert finished['status'] == 'partial'
    assert store.has_artifact(run['runId'], path)
    with store.connect() as db:
        artifact = db.execute('SELECT local_path FROM artifacts WHERE run_id=? AND remote_path=?', (run['runId'], path)).fetchone()
    (store.root/artifact['local_path']).write_bytes(b'tampered')
    with pytest.raises(ValueError, match='checksum'):
        service.reconcile(run['runId'])


def test_cancellation_and_failure_retain_complete_reservation(setup):
    store, service, transport, request = setup
    run = service.create(request)
    assert service.cancel(run['runId'])['status'] == 'stopping'
    assert service.cancel(run['runId'], force=True)['status'] == 'cancelled'
    assert transport.cancellations == [(run['runId'], 'fc-test', False), (run['runId'], 'fc-test', True)]
    assert store.budget()['settledUsd'] == run['reservationUsd']
    another = service.create(request)
    transport.fail_poll = True
    assert service.reconcile(another['runId'])['status'] == 'failed'
    assert store.budget()['settledUsd'] == 2 * run['reservationUsd']


def test_exact_export_and_tamper_detection(setup):
    store, service, transport, request = setup
    run = service.create(request)
    transport.finish(run)
    service.reconcile(run['runId'])
    exported = service.export(run['runId'], 'fragment-1')
    with ZipFile(exported['path']) as archive:
        assert 'source.zip' in archive.namelist()
        source = json.loads(archive.read('source.json'))
        assert source['summary']['coordinateSha256'] == run['source']['coordinateSha256']
        assert archive.read('results/ligand.sdf') == transport.files[f"designs/{run['runId']}/ligand.sdf"]
        candidates = json.loads(archive.read('design-results.json'))['candidates']
        assert [c['id'] for c in candidates] == ['fragment-1']
        assert candidates[0]['sdfPath'] == 'results/ligand.sdf'
        assert candidates[0]['sdfPath'] in archive.namelist()
        assert service.get(run['runId'])['result']['candidates'][0]['sdfPath'].startswith('designs/')
    with pytest.raises(KeyError):
        service.export(run['runId'], 'missing')
    (store.root/'designs'/run['runId']/'source.json').write_text('{}')
    with pytest.raises(ValueError, match='source checksum'):
        service.source_trajectory(run['runId'])


def test_source_requires_measured_site_and_segment_provenance(setup):
    store, service, transport, request = setup
    with pytest.raises(ValueError, match='not measured'):
        service.create({**request, 'pocketId': 100})
    source_id = request['sourceRunId']
    with store.connect() as db:
        row = db.execute('SELECT analysis FROM frames WHERE run_id=?', (source_id,)).fetchone()
        analysis = json.loads(row['analysis'])
        analysis['detector']['name'] = 'legacy-void-grid-heuristic'
        db.execute('UPDATE frames SET analysis=? WHERE run_id=?', (json.dumps(analysis), source_id))
    with pytest.raises(ValueError, match='measured fpocket'):
        service.create(request)
    assert not transport.launches
