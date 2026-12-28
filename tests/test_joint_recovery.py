"""Offline rehearsal on synthetic WMS data only. Never package an installation."""
from contextlib import closing
from datetime import date, datetime, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from openpyxl import Workbook, load_workbook
from PIL import Image
import pytest

from scripts.verify_db_guard import require_isolated_test_runtime


def _digest(file):
    if file.is_symlink() or not file.is_file() or file.stat().st_nlink != 1:
        raise ValueError('缺件或非独立文件')
    with file.open('rb') as stream:
        return [file.stat().st_size, hashlib.file_digest(stream, 'sha256').hexdigest()]


def _inventory(folder):
    files = {}
    for file in folder.rglob('*'):
        if file.is_symlink():
            raise ValueError('拒绝链接')
        if not file.is_dir() and file != folder / 'manifest.json':
            files[file.relative_to(folder).as_posix()] = _digest(file)
    return files


def _references(db):
    from scripts.restore_backup import _read_connection, _integrity_ok, _schema_error
    if not _integrity_ok(db) or _schema_error(db):
        raise ValueError('数据库结构或完整性错误')
    with closing(_read_connection(db)) as conn:
        if conn.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('存在断开的外键')
        refs = conn.execute("""
            SELECT image FROM material UNION SELECT image FROM material_image
            UNION SELECT excel_template_path FROM in_order_print_template
            UNION SELECT excel_template_path FROM out_order_print_template
            UNION SELECT excel_template_path FROM excel_print_template
        """).fetchall()
        schema = conn.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()
        return sorted(ref for ref, in refs if ref), hashlib.sha256(json.dumps(schema).encode()).hexdigest()


def _verify(folder, expected):
    from version import __version__
    manifest = folder / 'manifest.json'
    if _digest(manifest) != expected:
        raise ValueError('批次清单不匹配')
    data = json.loads(manifest.read_bytes())
    if data['version'] != __version__ or data['complete'] is not True:
        raise ValueError('版本或完成状态不符')
    files = _inventory(folder)
    if data['files'] != files:
        raise ValueError('文件清单不匹配')
    refs, schema = _references(folder / 'inventory.db')
    if schema != data['schema'] or refs != data['references'] or set(refs) - files.keys():
        raise ValueError('结构或历史引用不符')
    return data


def _capture(source, destination, config):
    from runtime_guard import acquire_database_lease
    from sqlite_snapshot import create_snapshot
    from version import __version__
    from scripts.restore_backup import _db_locked
    require_isolated_test_runtime()
    db = source / 'inventory.db'
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    with acquire_database_lease(db), TemporaryDirectory(dir=destination.parent) as temp:
        if _db_locked(db):
            raise RuntimeError('源库仍被占用')
        stage = Path(temp) / 'set'
        stage.mkdir()
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as check:
            version = check.execute('PRAGMA data_version').fetchone()
            uploads = source / 'uploads'
            before = _inventory(uploads)
            timestamp = datetime.now(timezone.utc).isoformat()
            create_snapshot(db, stage / 'inventory.db')
            refs, schema = _references(stage / 'inventory.db')
            if set(refs) != {'uploads/' + key for key in before}:
                raise ValueError('附件缺失或存在未登记文件')
            shutil.copytree(uploads, stage / 'uploads', symlinks=True)
            if (before != _inventory(uploads) or before != _inventory(stage / 'uploads')
                    or version != check.execute('PRAGMA data_version').fetchone()):
                raise RuntimeError('备份期间源数据变化')
        # No arbitrary environment, paths, service credentials or user secrets.
        if type(config['AUTO_BACKUP_ENABLED']) is not bool:
            raise ValueError('非密配置类型不符')
        (stage / 'settings.json').write_text(json.dumps({
            'AUTO_BACKUP_ENABLED': config['AUTO_BACKUP_ENABLED']}), encoding='utf-8')
        data = dict(batch=uuid4().hex, version=__version__, schema=schema, point=timestamp,
                    references=refs, files=_inventory(stage), complete=True)
        manifest = stage / 'manifest.json'
        manifest.write_text(json.dumps(data, sort_keys=True), encoding='utf-8')
        expected = _digest(manifest)
        _verify(stage, expected)
        stage.rename(destination)
        return expected


def _recover(bundle, expected, target, *, credentials_ready):
    from scripts.restore_backup import main
    from runtime_guard import acquire_database_lease
    require_isolated_test_runtime()
    if not credentials_ready:
        raise RuntimeError('需在隔离目标重新配置凭据')
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    with acquire_database_lease(target), TemporaryDirectory(dir=target.parent) as temp:
        local = Path(temp) / 'copy'
        shutil.copytree(bundle, local, symlinks=True)
        data = _verify(local, expected)
        ready = Path(temp) / 'validated'
        ready.mkdir()
        db = ready / 'inventory.db'
        if main([str(local / 'inventory.db'), '--db', str(db), '--yes']) != 0:
            raise RuntimeError('离线恢复失败')
        if _references(db) != (data['references'], data['schema']):
            raise ValueError('恢复后引用或结构不一致')
        for item in ('uploads', 'settings.json'):
            (local / item).rename(ready / item)
        for name, digest in data['files'].items():
            if name != 'inventory.db' and _digest(ready / name) != digest:
                raise ValueError('切换前附件不匹配')
        ready.rename(target)
        return data


@pytest.fixture
def source(tmp_path):
    from app import app, db, Material, Warehouse, InOrder, InOrderItem, User
    from document_evidence import DocumentEvidence
    from models import ExcelPrintTemplate
    from services.warehouse_stock_service import apply_stock_delta
    from sqlite_snapshot import snapshot_connection

    root = tmp_path / 'source'
    photo = 'uploads/material_images/sample.png'
    template = 'uploads/print_templates/sample.xlsx'
    for rel in (photo, template):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (4, 3), 'blue').save(root / photo)
    book = Workbook()
    book.active['A1'] = '合成入库'
    book.active.append(['{order.order_no}', '{order.warehouse}'])
    book.active.append(['{item.material.code}', '{item.quantity}'])
    book.save(root / template)
    book.close()
    require_isolated_test_runtime()
    with app.app_context():
        assert app.testing and app.config['SQLALCHEMY_DATABASE_URI'] == 'sqlite:///:memory:'
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        db.drop_all()
        db.create_all()
        material = Material(code='REHEARSE', name='合成物料', stock=0, image=photo)
        actor = User(username='synthetic-disabled', password_hash='', role='viewer')
        reviewer = User(username='synthetic-reviewer', password_hash='', role='warehouse')
        db.session.add_all([reviewer, material, actor, ExcelPrintTemplate(name='演练', target_type='document',
                            target_code='in_order', excel_template_path=template)])
        db.session.flush()
        for i in range(1, 5):
            wh = Warehouse(code=f'R{i}', name=f'仓{i}', is_default=i == 1)
            order = InOrder(order_no=f'R-{i}', business_type='其他入库', warehouse=wh.name,
                            date=date.today(), operator_id=actor.id, status='completed')
            db.session.add_all([wh, order])
            db.session.flush()
            db.session.add(InOrderItem(in_order_id=order.id, material_id=material.id,
                                       quantity=i, price=0, amount=0))
            ok, error = apply_stock_delta(material, i, warehouse=wh, transaction_type='in',
                                          reference_type='in_order', reference_id=order.id, operator_id=actor.id)
            assert ok, error
        db.session.add(DocumentEvidence(in_order_id=order.id, operator_id=actor.id,
                                        image=(root / photo).read_bytes()))
        db.session.commit()
        db.session.remove()
        with db.engine.connect() as connection:
            snapshot_connection(connection.connection.driver_connection, root / 'inventory.db')
    return root


def test_joint_recovery(source, tmp_path, record_property):
    bundle, target = tmp_path / 'bundle', tmp_path / 'fresh'
    config = {'AUTO_BACKUP_ENABLED': False, 'SECRET_KEY': 'excluded-sentinel'}
    digest = _capture(source, bundle, config)
    shutil.rmtree(source)
    with pytest.raises(RuntimeError, match='凭据'):
        _recover(bundle, digest, target, credentials_ready=False)
    assert not target.exists()
    start = monotonic()
    manifest = _recover(bundle, digest, target, credentials_ready=True)
    record_property('elapsed_seconds', monotonic() - start)
    record_property('recovery_manifest', json.dumps(manifest))
    assert json.loads((target / 'settings.json').read_bytes()) == {'AUTO_BACKUP_ENABLED': False}
    with closing(sqlite3.connect(target / 'inventory.db')) as conn:
        assert conn.execute('SELECT stock FROM material').fetchall() == [(10,)]
        assert conn.execute('SELECT warehouse_id,sum(quantity) FROM stock_transaction '
                            'GROUP BY warehouse_id ORDER BY warehouse_id').fetchall() == [(i, i) for i in range(1, 5)]
        photo = target / conn.execute('SELECT image FROM material').fetchone()[0]
        assert conn.execute('SELECT image FROM document_evidence').fetchone()[0] == photo.read_bytes()
        with Image.open(photo) as image:
            image.verify()
        book = load_workbook(target / conn.execute('SELECT excel_template_path FROM excel_print_template').fetchone()[0])
        assert book.active['A1'].value == '合成入库'
        book.close()
    with pytest.raises(FileExistsError):
        _recover(bundle, digest, target, credentials_ready=True)


def test_joint_recovery_rejects_invalid_sets(source, tmp_path, monkeypatch):
    from runtime_guard import acquire_database_lease
    config = {'AUTO_BACKUP_ENABLED': False}
    bundle, target = tmp_path / 'bundle', tmp_path / 'fresh'
    digest = _capture(source, bundle, config)
    with acquire_database_lease(source / 'inventory.db'), pytest.raises(RuntimeError):
        _capture(source, tmp_path / 'busy', config)
    for case in ('missing', 'corrupt', 'version', 'batch', 'truncated'):
        bad = tmp_path / case
        shutil.copytree(bundle, bad)
        manifest = bad / 'manifest.json'
        expected = digest
        if case == 'missing':
            (bad / 'uploads/material_images/sample.png').unlink()
        elif case == 'corrupt':
            (bad / 'inventory.db').write_bytes(b'corrupt')
        else:
            data = json.loads(manifest.read_bytes())
            data[{'version': 'version', 'batch': 'batch', 'truncated': 'complete'}[case]] = False
            manifest.write_text(json.dumps(data), encoding='utf-8')
            if case != 'batch':
                expected = _digest(manifest)
        with pytest.raises(ValueError):
            _recover(bad, expected, target, credentials_ready=True)
        assert not target.exists()
    original = Path.rename

    def interrupt(path, dest):
        if dest == target:
            raise OSError('interrupted switch')
        return original(path, dest)

    monkeypatch.setattr(Path, 'rename', interrupt)
    with pytest.raises(OSError, match='interrupted switch'):
        _recover(bundle, digest, target, credentials_ready=True)
    assert not target.exists()
    (source / 'uploads/material_images/sample.png').unlink()
    with pytest.raises(ValueError, match='附件缺失'):
        _capture(source, tmp_path / 'failed', config)
    assert not (tmp_path / 'failed').exists()
    _verify(bundle, digest)


def _read_restored_documents(w, target):
    """Keep the restored copy separate from the fixture and its SQLite temp schema."""
    from sqlalchemy import create_engine

    require_isolated_test_runtime()
    db = w.db
    assert w.app.testing and w.app.config['SQLALCHEMY_DATABASE_URI'] == 'sqlite:///:memory:'
    with w.app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        engines = db.engines

    reader = create_engine('sqlite:///:memory:')
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setitem(engines, None, reader)
            # Flask's test client can reuse an outer app context. Close its
            # scoped session while the temporary reader is still alive.
            with w.app.app_context():
                _read_and_check_documents(w, target)
    finally:
        reader.dispose()


def _read_and_check_documents(w, target):
    """Use the recovered files with an isolated in-memory DB. Never start a server or printer."""
    from document_evidence import DocumentEvidence
    from models import ExcelPrintTemplate
    from scripts.restore_backup import _read_connection

    require_isolated_test_runtime()
    db = w.db
    assert w.app.testing and w.app.config['SQLALCHEMY_DATABASE_URI'] == 'sqlite:///:memory:'
    with w.app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        with closing(_read_connection(target / 'inventory.db')) as src, db.engine.connect() as conn:
            dest = conn.connection.driver_connection
            assert dest.execute('PRAGMA database_list').fetchall() == [(0, 'main', '')]
            src.backup(dest)

        material = w.Material.query.one()
        assert material.stock == 10
        warehouses = w.Warehouse.query.order_by(w.Warehouse.code).all()
        assert [(wh.code, w.get_warehouse_stock_quantities(wh)[material.id]) for wh in warehouses] == [
            ('R1', 1), ('R2', 2), ('R3', 3), ('R4', 4)]
        actor_id = w.User.query.filter_by(username='synthetic-reviewer').one().id
        template_id = ExcelPrintTemplate.query.filter_by(name='演练').one().id
        orders = [(order.id, order.order_no) for order in w.InOrder.query.order_by(w.InOrder.id)]
        assert [number for _, number in orders] == ['R-1', 'R-2', 'R-3', 'R-4']
        evidence = DocumentEvidence.query.one()
        assert evidence.in_order_id == orders[-1][0]
        assert evidence.image == (target / material.image).read_bytes()
        assert w.PrintJob.query.count() == 0

    client = w.app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(actor_id)
        session['_fresh'] = True
    # The deployed static root maps uploads to persistent storage. Only bind our temporary copy.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(w.app, 'static_folder', str(target))
        patch.setitem(w.app.config, 'UPLOAD_FOLDER', str(target / 'uploads'))
        for qty, (order_id, number) in enumerate(orders, 1):
            path = f'/in_order/{order_id}/print'
            preview = client.get(path + '?format=html')
            assert preview.status_code == 200
            html = preview.get_data(as_text=True)
            assert all(value in html for value in (number, f'仓{qty}', 'REHEARSE', '合成物料'))
            response = client.get(path + '_excel', query_string={'template_id': f'center:{template_id}'})
            assert response.status_code == 200
            book = load_workbook(BytesIO(response.data), data_only=False)
            try:
                sheet = book.active
                assert sheet['A1'].value == '合成入库'  # A built-in fallback must not pass.
                assert (sheet['A2'].value, sheet['B2'].value) == (number, f'仓{qty}')
                assert sheet['A3'].value == 'REHEARSE' and float(sheet['B3'].value) == qty
            finally:
                book.close()
    with w.app.app_context():
        assert w.PrintJob.query.count() == 0
        assert w.StockTransaction.query.count() == 4
        assert w.Material.query.one().stock == 10


def test_joint_recovery_document_readback(source, tmp_path, record_property):
    """Read back without access to either source files or the transport copy."""
    require_isolated_test_runtime()
    bundle, target = tmp_path / 'transport', tmp_path / 'restored'
    digest = _capture(source, bundle, {'AUTO_BACKUP_ENABLED': False})
    shutil.rmtree(source)
    manifest = _recover(bundle, digest, target, credentials_ready=True)
    shutil.rmtree(bundle)
    before = _inventory(target)
    start = monotonic()
    if sys.platform.startswith('linux'):
        # Re-check inherited kernel isolation before importing WMS in a fresh interpreter.
        subprocess.run([sys.executable, '-m', 'tests.test_joint_recovery'], cwd=Path(__file__).resolve().parents[1],
                       input=str(target), text=True, check=True, timeout=60)
        record_property('reader', 'fresh Linux process / in-memory copy')
    else:
        # LPAC capabilities belong to the test process. Do not pass handles to children.
        import app as w
        _read_restored_documents(w, target)
        record_property('reader', 'same process / in-memory copy')
    assert _inventory(target) == before
    record_property('readback_seconds', monotonic() - start)
    record_property('batch', manifest['batch'])


def test_readback_preserves_existing_memory_connection(source, tmp_path):
    """A preceding test can initialize SQLite temp. The recovered DB must start clean."""
    from sqlalchemy import create_engine
    import app as w

    require_isolated_test_runtime()
    db = w.db
    with w.app.app_context():
        assert w.app.testing and str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        original = db.engine
        prior = create_engine('sqlite:///:memory:')
        try:
            with pytest.MonkeyPatch.context() as patch:
                patch.setitem(db.engines, None, prior)
                with prior.begin() as handle:
                    handle.exec_driver_sql('CREATE TABLE readback_guard (value INTEGER)')
                    handle.exec_driver_sql('INSERT INTO readback_guard VALUES (42)')
                    handle.exec_driver_sql('CREATE TEMP TABLE prior_work (value INTEGER)')
                    handle.exec_driver_sql('INSERT INTO prior_work VALUES (17)')
                bundle, target = tmp_path / 'transport', tmp_path / 'restored'
                checksum = _capture(source, bundle, {'AUTO_BACKUP_ENABLED': False})
                _recover(bundle, checksum, target, credentials_ready=True)
                before = _inventory(target)
                _read_restored_documents(w, target)
                assert _inventory(target) == before
                assert db.engine is prior
                with prior.connect() as handle:
                    assert handle.exec_driver_sql('SELECT value FROM readback_guard').scalar_one() == 42
                    assert handle.exec_driver_sql('SELECT value FROM prior_work').scalar_one() == 17
            assert db.engine is original
        finally:
            db.session.remove()
            prior.dispose()


if __name__ == '__main__':
    from tempfile import gettempdir
    from scripts.verify_db_guard import load_synthetic_test_app

    require_isolated_test_runtime()
    folder = Path(sys.stdin.read()).resolve(strict=True)
    if folder.name != 'restored' or not folder.is_relative_to(Path(gettempdir()).resolve()):
        raise SystemExit('仅限隔离临时目录中的恢复副本')
    _read_restored_documents(load_synthetic_test_app(), folder)
