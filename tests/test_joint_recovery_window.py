"""Only synthetic snapshots. A writer bypassing the maintenance lease invalidates the set."""
from contextlib import closing
import sqlite3

import pytest

from tests.test_joint_recovery import source, _capture, _recover, _verify, _digest


@pytest.mark.parametrize('writer', ['database', 'upload'])
def test_joint_recovery_consistency_window(source, tmp_path, monkeypatch, writer):
    import sqlite_snapshot
    config = {'AUTO_BACKUP_ENABLED': False}
    good, failed, restored = (tmp_path / name for name in ('good', 'interrupted', 'restored'))
    previous = _capture(source, good, config)
    image = 'uploads/material_images/sample.png'
    original = _digest(source / image)
    snapshot = sqlite_snapshot.create_snapshot
    writes = []

    def interleave(db, destination):
        result = snapshot(db, destination)
        if writer == 'database':
            with closing(sqlite3.connect(db, timeout=0)) as other, other:
                assert other.execute("UPDATE material SET name = 'changed'").rowcount == 1
        else:
            file = source / image
            content = file.read_bytes()
            file.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
            assert _digest(file) != original
        writes.append(writer)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(sqlite_snapshot, 'create_snapshot', interleave)
        with pytest.raises(RuntimeError, match='备份期间源数据变化'):
            _capture(source, failed, config)
    assert writes == [writer] and not failed.exists()
    manifest = _verify(good, previous)
    assert _recover(good, previous, restored, credentials_ready=True) == manifest
    assert _digest(restored / image) == original
    with closing(sqlite3.connect(restored / 'inventory.db')) as db:
        assert db.execute('SELECT name, stock FROM material').fetchone()[0] != 'changed'
        assert db.execute('SELECT warehouse_id, SUM(quantity) FROM stock_transaction '
                          'GROUP BY warehouse_id ORDER BY warehouse_id').fetchall() == [(i, i) for i in range(1, 5)]
