"""Synthetic snapshot checks. No WMS application or database access."""
from unittest.mock import patch
from pathlib import Path
import stat
import pytest

from scripts.audit_test_capacity import _check_entry, audit_test_capacity


def test_audit_test_capacity(tmp_path):
    roots = [tmp_path / s for s in ('old', 'new', 'different')]
    for root in roots:
        for part in ('runtime', 'node-runtime', 'logs', 'source', 'uploads', 'backups', 'instance'):
            (root / part).mkdir(parents=True)
            (root / part / 'file').write_bytes(b'abc')
    (roots[-1] / 'runtime' / 'file').write_bytes(b'abd')
    (roots[-1] / 'node-runtime' / 'file').rename(roots[-1] / 'node-runtime' / 'renamed')
    first, second, other = audit_test_capacity(roots, 0)
    assert set(first['parts']) == {'runtime', 'node-runtime', 'logs', 'source'}
    assert first['parts']['runtime']['bytes'] == 3
    for part in ('runtime', 'node-runtime'):
        assert second['parts'][part]['identical_to'] == str(roots[0].absolute() / part)
        assert Path(second['parts'][part]['identical_to']).samefile(roots[0] / part)
        assert 'identical_to' not in other['parts'][part]
    assert second['parts']['source']['sha256'] is None
    assert second['parts']['logs']['sha256'] is None
    assert (roots[1] / 'runtime' / 'file').read_bytes() == b'abc'


def test_snapshot_reserve_boundaries(tmp_path):
    with patch('scripts.audit_test_capacity.shutil.disk_usage') as usage:
        usage.return_value.free = 100
        assert audit_test_capacity([tmp_path], 51, 50)[0]['low_space']
        assert not audit_test_capacity([tmp_path], 50, 50)[0]['low_space']
    with pytest.raises(ValueError):
        audit_test_capacity([tmp_path, tmp_path], 0)
    with pytest.raises(ValueError):
        audit_test_capacity([tmp_path], 0, -1)


def test_snapshot_rejects_links():
    from types import SimpleNamespace
    for mode, attributes in [(stat.S_IFLNK, 0), (stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT)]:
        with pytest.raises(ValueError):
            _check_entry(SimpleNamespace(st_mode=mode, st_file_attributes=attributes))


def test_snapshot_restricted_ancestors(tmp_path):
    # A restricted account can enumerate its own directory but cannot open
    # arbitrary ancestors to get a canonical path from a Windows handle.
    child = tmp_path / 'child'
    child.mkdir()
    with patch.object(Path, 'resolve', side_effect=PermissionError('parent')):
        row, = audit_test_capacity([tmp_path], 0)
        assert Path(row['path']).samefile(tmp_path)
        with pytest.raises(ValueError, match='目录重复'):
            audit_test_capacity([tmp_path, child / '..'], 0)
