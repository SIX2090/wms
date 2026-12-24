"""Synthetic database and private files only."""
from hashlib import sha256
from pathlib import Path
import runpy
import sqlite3

import pytest


def test_shipment_snapshot(tmp_path):
    snapshot = runpy.run_path(str(Path(__file__).parents[1]/'scripts'/'shipment_snapshot.py'))['shipment_snapshot']
    db = tmp_path/'sample.db'
    photos = tmp_path/'source'
    photos.mkdir()
    con = sqlite3.connect(db)
    con.execute('CREATE TABLE shipment_receipt(storage_key TEXT, size INTEGER, digest TEXT, active INTEGER)')
    for key, active in [('a'*32, 1), ('b'*32, None)]:
        data = key.encode()
        (photos/key).write_bytes(data)
        con.execute('INSERT INTO shipment_receipt VALUES (?,?,?,?)', (key, len(data), sha256(data).hexdigest(), active))
    con.commit()
    con.close()
    target, restored = tmp_path/'backup', tmp_path/'restored'
    assert snapshot(db, photos, target) == 2
    assert snapshot(target/'inventory.db', target/'receipts', restored) == 2
    for key in ('a'*32, 'b'*32):
        assert (restored/'receipts'/key).read_bytes() == key.encode()
    with pytest.raises(FileExistsError):
        snapshot(db, photos, target)
    (photos/('b'*32)).write_bytes(b'x'*32)
    with pytest.raises(ValueError):
        snapshot(db, photos, tmp_path/'damaged')
    assert not (tmp_path/'damaged').exists()
    (photos/('b'*32)).unlink()
    with pytest.raises(OSError):
        snapshot(db, photos, tmp_path/'missing')
    assert not (tmp_path/'missing').exists()
