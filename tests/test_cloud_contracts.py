from pathlib import Path

import pytest

from backend.modal_app import _chunk_manifest


def test_read_only_volume_symlink_retains_run_containment(tmp_path):
    volume = tmp_path / 'durable-volume'
    chunks = volume / 'runs' / 'replica-a' / 'chunks'
    chunks.mkdir(parents=True)
    mount = tmp_path / 'read-only-mount'
    mount.symlink_to(volume, target_is_directory=True)
    expected = chunks / '000001.json'
    expected.write_text('{}')
    assert _chunk_manifest(mount, 'replica-a', 'runs/replica-a/chunks/000001.json') == expected
    for invalid in ['runs/replica-b/chunks/000001.json', 'runs/replica-a/chunks-evil/000001.json',
                    'runs/replica-a/chunks/000001.bin', '../durable-volume/runs/replica-a/chunks/000001.json']:
        with pytest.raises(ValueError):
            _chunk_manifest(mount, 'replica-a', invalid)
