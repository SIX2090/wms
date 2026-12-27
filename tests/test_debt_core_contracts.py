"""入口与服务拆分后的边界约束，使用项目隔离应用和显式的内存替身。"""
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import app as wms
from services import material_copy, order_numbering, sales_dispatch, template_actions
from services.route_inputs import QuickIssueInput, read_upload_input, validate_command_body


def test_backup_sqlite_on_startup(monkeypatch):
    monkeypatch.setitem(wms.app.config, 'TESTING', True)
    resolve = Mock(side_effect=AssertionError('不应探测真实库'))
    monkeypatch.setattr(wms, '_resolve_sqlite_db_path', resolve)
    wms.backup_sqlite_on_startup()
    resolve.assert_not_called()


def test_block_location_modules_when_disabled():
    with wms.app.test_request_context('/transfer'):
        assert wms.block_location_modules_when_disabled() is None
    with wms.app.test_request_context('/adjustment'):
        assert wms.block_location_modules_when_disabled() is None


def test_generate_order_no(monkeypatch):
    from services import native_request_idempotency

    events = []
    monkeypatch.setattr(native_request_idempotency, 'activate_native_business_transaction',
                        lambda: events.append('activate'))
    monkeypatch.setattr(order_numbering, '_generate_order_no_locked',
                        lambda prefix: events.append(prefix) or prefix + '001')
    assert wms.generate_order_no('OUT') == 'OU001'
    assert events == ['activate', 'OU']


def test_generate_sales_order_no(monkeypatch):
    number = Mock(return_value='SO001')
    monkeypatch.setattr(order_numbering, 'generate_order_no', number)
    assert wms.generate_sales_order_no() == 'SO001'
    number.assert_called_once_with('SO')


def test_ensure_default_warehouses(monkeypatch):
    from services import master_defaults
    warehouse, db = Mock(), Mock()
    monkeypatch.setattr(master_defaults, 'Warehouse', warehouse)
    monkeypatch.setattr(master_defaults, 'db', db)
    monkeypatch.setattr(wms, 'DEFAULT_WAREHOUSES',
                        [{'name': '样品仓', 'code': 'WH001', 'type': 'test'}])
    warehouse.query.filter_by.return_value.first.side_effect = [None, object(), None, object()]
    wms.ensure_default_warehouses()
    wms.ensure_default_warehouses()
    assert warehouse.call_args.kwargs['code'] == 'WH002'
    db.session.add.assert_called_once_with(warehouse.return_value)
    db.session.commit.assert_called_once()


def test_ensure_default_print_templates(monkeypatch):
    from services import print_template_defaults
    db, incoming, outgoing = Mock(), Mock(), Mock()
    monkeypatch.setattr(print_template_defaults, 'db', db)
    monkeypatch.setattr(print_template_defaults, 'InOrderPrintTemplate', incoming)
    monkeypatch.setattr(print_template_defaults, 'OutOrderPrintTemplate', outgoing)
    monkeypatch.setattr(wms, '_ensure_builtin_excel_template_file', lambda table: table + '.xlsx')
    incoming.query.filter_by.return_value.first.side_effect = [None, object()]
    outgoing.query.filter_by.return_value.first.side_effect = [None, None]
    wms.ensure_default_print_templates()
    assert incoming.call_args.kwargs['is_default'] is False  # 尊重已存在的自设默认
    assert outgoing.call_args.kwargs['is_default'] is True
    assert db.session.add.call_count == 2
    db.session.commit.assert_called_once()


def test_ensure_bootstrap_admin_user(monkeypatch):
    from services import admin_bootstrap
    user, db = Mock(), Mock()
    monkeypatch.setattr(admin_bootstrap, 'User', user)
    monkeypatch.setattr(admin_bootstrap, 'db', db)
    user.query.count.return_value = 1
    assert wms.ensure_bootstrap_admin_user() is None
    db.session.add.assert_not_called()
    db.session.commit.assert_not_called()


def test_ensure_admin_user_exists(monkeypatch):
    from services import admin_bootstrap
    user, db = Mock(), Mock()
    monkeypatch.setattr(admin_bootstrap, 'User', user)
    monkeypatch.setattr(admin_bootstrap, 'db', db)
    monkeypatch.delenv('WMS_AUTO_UNLOCK_DISABLED_ADMIN', raising=False)
    saved = SimpleNamespace(status='disabled', must_change_password=True)
    user.query.filter_by.return_value.first.return_value = saved
    assert wms.ensure_admin_user_exists() is saved
    assert saved.status == 'disabled' and saved.must_change_password is True
    db.session.commit.assert_not_called()


def test_add_login_log(monkeypatch):
    db = Mock()
    monkeypatch.setattr(wms, 'db', db)
    monkeypatch.setattr(wms, 'get_request_ip', lambda: '127.0.0.1')
    with wms.app.test_request_context('/login', headers={'User-Agent': 'x' * 515}):
        wms.add_login_log('failed', 'unit', fail_reason='模拟失败')
    entry = db.session.add.call_args.args[0]
    assert entry.username == 'unit' and entry.user_id is None
    assert entry.user_agent == 'x' * 500 and entry.fail_reason == '模拟失败'
    db.session.commit.assert_not_called()  # 最外层控制事务


def test_generate_material_copy_code(monkeypatch):
    material = Mock()
    monkeypatch.setattr(material_copy, 'Material', material)
    rows = material.query.with_entities.return_value.filter.return_value
    rows.all.return_value = [('101009',), ('101-OLD',), ('101003',)]
    material.query.filter_by.return_value.first.side_effect = [object(), None]
    assert wms.generate_material_copy_code(SimpleNamespace(category=SimpleNamespace(code='101'))) == '101011'


def test_generate_material_copy_name():
    assert wms.generate_material_copy_name('  电缆 ', '红色') == '电缆'
    assert wms.generate_material_copy_name(None, '规格') == ''


def test_ensure_material_category_tree_defaults(monkeypatch):
    from services import master_defaults
    category, db = Mock(), Mock()
    monkeypatch.setattr(master_defaults, 'MaterialCategory', category)
    monkeypatch.setattr(master_defaults, 'db', db)
    monkeypatch.setattr(wms, 'startup_db_upgrade_disabled', lambda: True)
    wms.ensure_material_category_tree_defaults()
    category.query.filter_by.assert_not_called()
    db.session.commit.assert_not_called()


def test_run_wechat_share_for_today(monkeypatch):
    orders = Mock()
    monkeypatch.setattr(wms, '_wechat_share_master_enabled', lambda: False)
    monkeypatch.setattr(wms, '_wechat_share_today_in_orders', orders)
    result = wms.run_wechat_share_for_today(force=True)
    assert result['status'] == 'skipped' and result['created'] == 0
    orders.assert_not_called()


def test_run_due_wechat_share_jobs(monkeypatch):
    clean, config = Mock(), Mock()
    monkeypatch.setattr(wms, '_wechat_share_master_enabled', lambda: False)
    monkeypatch.setattr(wms, '_wechat_share_cleanup_old_images_daily', clean)
    monkeypatch.setattr(wms, 'WechatShareConfig', config)
    with wms.app.app_context():
        wms.run_due_wechat_share_jobs()
    clean.assert_called_once()
    config.query.filter_by.assert_not_called()


def test_create_print_template():
    model = Mock()
    with wms.app.test_request_context('/template', method='POST', data={'name': ' ' }):
        response = wms.app.make_response(wms.create_print_template(model, 'unit'))
    assert response.get_json()['status'] == 'error'
    model.assert_not_called()


def test_set_default_print_template(monkeypatch):
    model, db = Mock(), Mock()
    old, new = SimpleNamespace(is_default=True), SimpleNamespace(is_default=False)
    model.query.get_or_404.return_value = new
    model.query.filter_by.return_value.all.return_value = [old]
    monkeypatch.setattr(template_actions, 'db', db)
    with wms.app.app_context():
        response = wms.set_default_print_template(model, 2)
    assert response.get_json()['status'] == 'success'
    assert new.is_default and not old.is_default
    db.session.commit.assert_called_once()


def test_delete_print_template(monkeypatch):
    import print_template_files

    model, db, discard = Mock(), Mock(), Mock()
    monkeypatch.setattr(template_actions, 'db', db)
    monkeypatch.setattr(print_template_files, '_discard_unreferenced_template_file', discard)
    db.session.commit.side_effect = RuntimeError('模拟保存失败')
    with wms.app.app_context():
        response = wms.app.make_response(wms.delete_print_template(model, 7))
    assert response.get_json()['status'] == 'error'
    db.session.rollback.assert_called_once()
    discard.assert_not_called()


def test_get_database_file_path():
    assert wms.app.config['SQLALCHEMY_DATABASE_URI'] == 'sqlite:///:memory:'
    with pytest.raises(RuntimeError, match='SQLite'):
        wms.get_database_file_path()


def test_create_sqlite_online_backup(tmp_path, monkeypatch):
    import sqlite_snapshot

    snapshot = Mock(side_effect=OSError('模拟磁盘不可用'))
    monkeypatch.setattr(sqlite_snapshot, 'create_snapshot', snapshot)
    source, destination = tmp_path / 'source.db', tmp_path / 'target.db'
    with pytest.raises(OSError):
        wms.create_sqlite_online_backup(source, destination)
    snapshot.assert_called_once_with(source, destination)
    assert not destination.exists()


def test_sync_sales_order_shipment(monkeypatch):
    orders = Mock()
    monkeypatch.setattr(sales_dispatch, 'SalesOrder', orders)
    doc = SimpleNamespace(source_sales_order_id=None, purpose='普通领料', items=[])
    assert wms.sync_sales_order_shipment(doc) is None
    orders.query.get.assert_not_called()
    orders.query.filter_by.assert_not_called()


def test_build_sales_outbound_draft(monkeypatch):
    existing = object()
    monkeypatch.setattr(sales_dispatch, 'find_pending_sales_outbound_by_source_line',
                        lambda order: existing)
    assert wms.build_sales_outbound_draft(object()) == (existing, 'existing')


def test_validate_command_body():
    with wms.app.test_request_context('/', method='POST', data={'csrf_token': 'unit'}):
        assert validate_command_body().csrf_token == 'unit'
    for data in ({'json': ['错误结构']}, {'data': {'unknown': 'value'}},
                 {'data': b'not-form-data', 'content_type': 'text/plain'}):
        with wms.app.test_request_context('/', method='POST', **data), pytest.raises(ValueError):
            validate_command_body()


def test_read_upload_input():
    with wms.app.test_request_context('/?business_type=unit', method='POST',
                                      data={'file': (BytesIO(b'fake'), 'sample.xlsx')}):
        upload = read_upload_input()
        assert upload.business_type == 'unit' and upload.file.read() == b'fake'
    with wms.app.test_request_context('/', method='POST', data={'file': [
        (BytesIO(b'a'), '1.xlsx'), (BytesIO(b'b'), '2.xlsx'),
    ]}), pytest.raises(ValueError):
        read_upload_input()


@pytest.mark.parametrize('invalid', [True, -1, 1.5, '1e2', 2 ** 63])
def test_quick_issue_identifier_is_unambiguous(invalid):
    with pytest.raises(ValueError):
        QuickIssueInput.model_validate({'order_id': invalid})
    parsed = QuickIssueInput.model_validate({'order_id': '32', 'items': [
        {'material_id': '', 'quantity': '0.25'},
    ]})
    assert parsed.order_id == 32 and parsed.items[0].material_id is None
    assert parsed.items[0].quantity == '0.25'


def test_api_material_payload(monkeypatch):
    from services import mobile_payloads

    monkeypatch.setattr(mobile_payloads, 'location_management_enabled', lambda: False)
    monkeypatch.setattr(mobile_payloads, 'price_dimension_enabled', lambda: False)
    item = SimpleNamespace(id=8, code='M8', name='测试物料', status='active', unit=None,
                           brand='', spec='', stock=500, min_stock=3, reorder_point=7)
    warehouse = SimpleNamespace(id=1, name='样品仓')
    local = wms.api_material_payload(item, warehouse, {8: 2})
    assert local['stock'] == 2 and local['min_stock'] == 3 and local['reorder_point'] == 7
    assert 'price' not in local
    assert wms.api_material_payload(item, warehouse, {})['stock'] == 0
    assert wms.api_material_payload(item)['stock'] == 500
