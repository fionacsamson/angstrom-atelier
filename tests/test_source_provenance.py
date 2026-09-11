import hashlib
from backend.simulation import source_provenance

NAMES=('simulation.py','targets.py','pockets.py','reference_sites.py','modal_app.py')

def test_exact_packaged_source_change_changes_only_matching_hash(tmp_path):
    for name in NAMES:
        (tmp_path/name).write_bytes(b'#\xc3\x85 source bytes\r\n')
    before=source_provenance(tmp_path)
    assert before['complete'] and before['unavailable']==[]
    assert set(before['files'])=={'backend/'+name for name in NAMES}
    assert set(before['files'].values())=={hashlib.sha256(b'#\xc3\x85 source bytes\r\n').hexdigest()}
    (tmp_path/'pockets.py').write_bytes(b'#\xc3\x85 source bytes\n')
    after=source_provenance(tmp_path)
    assert after['files']['backend/pockets.py']!=before['files']['backend/pockets.py']
    assert all(after['files']['backend/'+name]==before['files']['backend/'+name] for name in NAMES if name!='pockets.py')


def test_missing_source_is_explicit_instead_of_invented_version(tmp_path):
    result=source_provenance(tmp_path)
    assert not result['complete']
    assert len(result['unavailable'])==5
    assert all(value is None for value in result['files'].values())
    assert all(missing['errorType']=='FileNotFoundError' for missing in result['unavailable'])
