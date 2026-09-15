import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.api import create_app
from backend.bridge import ModalBridge
from backend.store import Store
from backend.target_registry import TargetRegistry
from test_api import FakeBridge, OfflineBridge, session_headers, ORIGIN

SOURCE = Path(__file__).resolve().parents[1] / 'references/1UBQ.pdb'

class ProductBridge(FakeBridge):
    def __init__(self):
        super().__init__()
        self.approved = []
    def config(self):
        return {'hourlyRateUsd': 1.25}
    def health(self):
        return {**super().health(), 'canPrepare': True, 'approvedTargetIds': self.approved}
    def launch_configuration(self, target_id):
        return {'preparationPath': 'preparations/test', 'preparationHash': 'approved', 'hourlyRateUsd': 1.25}


def import_ubiquitin(client, headers):
    inspection = client.post('/api/proteins/inspect', headers=headers, json={'kind':'upload', 'filename':'protein.pdb', 'content':SOURCE.read_text()})
    assert inspection.status_code == 200, inspection.text
    assert not any(key.startswith('_') for key in inspection.json())
    result = client.post('/api/targets', headers=headers, json={'inspectionId':inspection.json()['inspectionId'], 'chain':'A', 'title':'My ubiquitin'})
    assert result.status_code == 201, result.text
    return result.json(), inspection.json()


def test_import_persists_beside_starters_without_compute_and_is_private(tmp_path):
    app = create_app(tmp_path, bridge=OfflineBridge())
    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        assert client.post('/api/proteins/inspect', json={'kind':'pdb','identifier':'1UBQ'}).status_code == 401
        headers = session_headers(client)
        target, inspection = import_ubiquitin(client, headers)
        assert target['suitability']['canPrepare']
        assert client.get('/api/budget', headers=headers).json()['committedUsd'] == 0
        assert {t['id'] for t in client.get('/api/targets', headers=headers).json()} == {'1UBQ','3DMV','1M47',target['id']}
        preview = client.get(f"/api/targets/{target['id']}/structure", headers=headers).json()
        assert len(preview['atoms']) == 602
        assert preview['metadata']['preview'] is True
        assert len(preview['frames']) == 1 and preview['frames'][0]['pockets'] == []
        original = tmp_path / 'targets' / target['id'] / 'original.pdb'
        assert hashlib.sha256(original.read_bytes()).hexdigest() == target['originalSourceSha256']
        again = client.post('/api/targets', headers=headers, json={'inspectionId':inspection['inspectionId'], 'chain':'A', 'title':'My ubiquitin'})
        assert again.json()['id'] == target['id']
        assert client.post(f"/api/targets/{target['id']}/prepare", headers=headers, json={}).status_code == 409
    with TestClient(create_app(tmp_path, bridge=OfflineBridge()), base_url='http://127.0.0.1:8765') as client:
        headers = session_headers(client)
        assert len(client.get('/api/targets', headers=headers).json()) == 4
        assert client.get(f"/api/targets/{target['id']}/structure", headers=headers).status_code == 200
        source = tmp_path / 'targets' / target['id'] / 'source.pdb'
        source.write_text('tampered')
        assert client.get(f"/api/targets/{target['id']}/structure", headers=headers).status_code == 409


def test_custom_preparation_duplicate_continuation_and_production_guards(tmp_path):
    bridge = ProductBridge()
    app = create_app(tmp_path, bridge=bridge)
    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        headers = session_headers(client)
        target, _ = import_ubiquitin(client, headers)
        endpoint = f"/api/targets/{target['id']}/prepare"
        assert client.post('/api/runs', headers=headers, json={'targetId':target['id']}).status_code == 409
        start = client.post(endpoint, headers=headers, json={'seed':19,'wallSeconds':300}).json()
        assert start['config']['targetDefinition'] == target
        assert start['config']['workerPhase'] == 'prepare'
        duplicate = client.post(endpoint, headers=headers, json={}).json()
        assert duplicate['runId'] == start['runId'] and len(bridge.launched) == 1
        app.state.store.update_run(start['runId'], status='pending_review')
        assert client.post(endpoint, headers=headers, json={}).json()['runId'] == start['runId']
        assert len(bridge.launched) == 1
        app.state.store.update_run(start['runId'], status='preparation_incomplete', metadata={'worker':{'preparationPath':'preparations/exact','preparationHash':'hash'}})
        app.state.store.settle(start['runId'])
        resumed = client.post(endpoint, headers=headers, json={'seed':42,'wallSeconds':300}).json()
        assert resumed['runId'] == start['runId']
        assert resumed['config']['seed'] == 19
        assert resumed['config']['preparationPath'] == 'preparations/exact'
        assert resumed['config']['segmentId'] != start['config']['segmentId']
        assert len(bridge.launched) == 2
        assert client.get('/api/budget', headers=headers).json()['committedUsd'] == 5
        bridge.approved.append(target['id'])
        production = client.post('/api/runs', headers=headers, json={'targetId':target['id']}).json()
        assert production['config']['targetDefinition'] == target
        spec = ModalBridge(app.state.store).job_spec(bridge.launched[0])
        assert spec['phase'] == 'prepare' and spec['preparationApproved'] is False
        assert hashlib.sha256(spec['sourcePdb'].encode()).hexdigest() == target['sourceSha256']


def test_import_rejects_untrusted_definition_and_foreign_origin(tmp_path):
    with TestClient(create_app(tmp_path, bridge=OfflineBridge()), base_url='http://127.0.0.1:8765') as client:
        headers = session_headers(client)
        assert client.post('/api/targets', headers=headers, json={'inspectionId':'../fake','chain':'A'}).status_code == 422
        assert client.post('/api/proteins/inspect', headers=headers, json={'kind':'pdb','identifier':'https://localhost/secret'}).status_code == 422
        assert client.post('/api/proteins/inspect', headers={**headers,'origin':'https://elsewhere.example'},json={'kind':'pdb','identifier':'1UBQ'}).status_code == 403


def test_operational_recovery_and_preparation_lookup_outlive_ui_history(tmp_path):
    store = Store(tmp_path)
    older = store.create_run({'targetId':'custom-a','phase':'production','workerPhase':'prepare'},0)
    for _ in range(101):
        store.create_run({'targetId':'1UBQ','phase':'fixture'},0)
    assert len(store.list_runs()) == 100
    assert store.latest_preparation('custom-a')['runId'] == older['runId']
    assert [r['runId'] for r in store.operational_runs()] == [older['runId']]


def test_native_mmcif_preview_survives_pdb_incompatible_author_chain(tmp_path):
    from test_protein_import import CIF
    content = CIF.replace('ALA B CA', 'ALA LONG CA').replace('GLY B CA', 'GLY LONG CA')
    with TestClient(create_app(tmp_path, bridge=OfflineBridge()), base_url='http://127.0.0.1:8765') as client:
        headers = session_headers(client)
        draft = client.post('/api/proteins/inspect', headers=headers, json={'kind':'upload','filename':'native.cif','content':content}).json()
        added = client.post('/api/targets', headers=headers, json={'inspectionId':draft['inspectionId'],'chain':'LONG'})
        assert added.status_code == 201
        target = added.json()
        assert not target['suitability']['canPrepare']
        preview = client.get(f"/api/targets/{target['id']}/structure", headers=headers)
        assert preview.status_code == 200
        assert preview.json()['atoms'][0]['residue'] == 'LONG:52:'
        assert preview.json()['frames'][0]['xyz'][0][0] == 1.23456
        assert client.post(f"/api/targets/{target['id']}/prepare", headers=headers,json={}).status_code == 409
