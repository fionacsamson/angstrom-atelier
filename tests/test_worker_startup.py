"""Worker entry/reuse measurements require no Modal deployment or SDK hydration."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import pytest
from backend import modal_app

@pytest.fixture(autouse=True)
def isolated_worker(monkeypatch):
    monkeypatch.setattr(modal_app, '_WORKER_PROCESS_ID', None)
    monkeypatch.setattr(modal_app, '_WORKER_SESSION_ID', None)
    monkeypatch.setattr(modal_app, '_WORKER_INVOCATION_COUNT', 0)
    monkeypatch.setattr(modal_app.os, 'getpid', lambda: 1234)


def test_entry_time_and_worker_reuse_are_independent_of_latency():
    request = '2026-09-11T03:00:00Z'
    start = datetime(2026, 9, 11, 3, 0, 20, tzinfo=timezone.utc).timestamp()
    first = modal_app._worker_startup(request, start)
    second = modal_app._worker_startup(request, start + 120)
    assert first['classification'] == 'first_invocation_in_worker_process'
    assert second['classification'] == 'reused_worker_process'
    assert first['workerSessionId'] == second['workerSessionId']
    assert [first['invocationNumber'], second['invocationNumber']] == [1, 2]
    assert first['requestToWorkerStartSeconds'] == 20
    assert second['requestToWorkerStartSeconds'] == 140
    assert first['workerStartedAt'] == '2026-09-11T03:00:20+00:00'


def test_process_replacement_resets_identity_and_counter(monkeypatch):
    old = modal_app._worker_startup(None, 1000)
    monkeypatch.setattr(modal_app.os, 'getpid', lambda: 5678)
    new = modal_app._worker_startup(None, 1100)
    assert new['workerSessionId'] != old['workerSessionId']
    assert new['invocationNumber'] == 1
    assert new['classification'] == 'first_invocation_in_worker_process'


@pytest.mark.parametrize(('request_stamp', 'status'), [
    (None, 'missing_request_timestamp'),
    ('not a date', 'invalid_request_timestamp'),
    ('2026-09-11T03:00:00', 'request_timestamp_missing_timezone'),
    ('2026-09-11T03:00:10Z', 'negative_cross_host_interval'),
])
def test_invalid_cross_host_time_is_not_clamped_into_success(request_stamp, status):
    start = datetime(2026, 9, 11, 3, 0, 0, tzinfo=timezone.utc).timestamp()
    result = modal_app._worker_startup(request_stamp, start)
    assert result['clockStatus'] == status
    assert result['requestToWorkerStartSeconds'] is None


def test_concurrent_entry_preserves_single_identity_and_unique_counter():
    with ThreadPoolExecutor(max_workers=4) as executor:
        measurements = list(executor.map(lambda _: modal_app._worker_startup(None, 1000), range(20)))
    assert len({result['workerSessionId'] for result in measurements}) == 1
    assert sorted(result['invocationNumber'] for result in measurements) == list(range(1, 21))
    assert sum(result['classification'] == 'first_invocation_in_worker_process' for result in measurements) == 1
