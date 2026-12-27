"""C 组旧入口行为契约。仅运行在 conftest 核验的隔离合成环境。"""
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import g
from sqlalchemy import inspect

import app as w
from tests.test_bug_2026_10_31_dashboard_history import dashboard_rows
from tests.test_native_request_atomicity import native_case


def test_run_due_wechat_share_jobs(dashboard_rows, monkeypatch):
    cfg = w.WechatShareConfig(enabled=True, receiver_name='合成', share_in_order=True,
                              share_time=datetime.now().strftime('%H:%M'))
    w.db.session.add(cfg)
    w.db.session.commit()
    clean = Mock()
    send = Mock(side_effect=[RuntimeError('synthetic failure'), {'created': 1}])
    monkeypatch.setattr(w, '_wechat_share_cleanup_old_images_daily', clean)
    monkeypatch.setattr(w, '_wechat_share_master_enabled', lambda: True)
    monkeypatch.setattr(w, 'run_wechat_share_for_today', send)
    for attempt in range(3):
        if cfg.share_time != datetime.now().strftime('%H:%M'):
            cfg.share_time = datetime.now().strftime('%H:%M')
            w.db.session.commit()
        w.run_due_wechat_share_jobs()
        assert w.WechatShareLog.query.count() == min(attempt, 1)
    assert clean.call_count == 3 and send.call_count == 2
    send.assert_called_with(trigger_type='scheduled', force=False, config=cfg)
    marker = w.WechatShareLog.query.one()
    assert (marker.share_date, marker.config_id, marker.status) == (date.today(), cfg.id, 'sent')


def test_share_on_complete_reloads_order_inside_worker(dashboard_rows, monkeypatch):
    import threading
    cfg = w.WechatShareConfig(enabled=True, receiver_name='合成')
    w.db.session.add(cfg)
    w.db.session.commit()
    order = w.InOrder.query.filter_by(status='completed').first()
    worker, send = Mock(), Mock()
    monkeypatch.setattr(threading, 'Thread', worker)
    monkeypatch.setattr(w, '_wechat_share_master_enabled', lambda: True)
    monkeypatch.setattr(w, '_wechat_share_order', send)
    w._async_wechat_share_on_complete(w.app, cfg.id, order.id)
    worker.return_value.start.assert_called_once()
    assert worker.call_args.kwargs['daemon'] is True
    send.assert_not_called()
    worker.call_args.kwargs['target']()
    args, kwargs = send.call_args
    # 工作线程已经提交并关闭独立会话，用持久化主键检查已过期对象。
    assert args[0] is not cfg and args[1] is not order
    assert inspect(args[0]).identity == (cfg.id,)
    assert inspect(args[1]).identity == (order.id,)
    assert kwargs == {'trigger_type': 'completed', 'force': False}


def test_image_redirect_stops_before_private_target(monkeypatch):
    redirect = Mock(is_redirect=True, headers={'Location': 'http://127.0.0.1/fixture'})
    get = Mock(return_value=redirect)
    monkeypatch.setattr(w.requests, 'get', get)
    monkeypatch.setattr(w, '_is_private_or_loopback_host', lambda host: host == '127.0.0.1')
    assert w._save_material_image_from_url(SimpleNamespace(id=1), 'https://fixture.invalid/a') == (
        None, '不允许访问内网地址')
    assert get.call_count == 1 and get.call_args.kwargs['allow_redirects'] is False
    redirect.close.assert_called_once()


def test_helper_auth_and_channel_selection(monkeypatch):
    monkeypatch.setitem(w.app.config, 'WECHAT_HELPER_TOKEN', 'synthetic-c')
    with w.app.test_request_context('/?token=synthetic-c'):
        assert not w._wechat_helper_authorized()
    with w.app.test_request_context('/', headers={'X-Wechat-Helper-Token': 'synthetic-c'}):
        assert w._wechat_helper_authorized()
    helper, wecom = Mock(), Mock()
    monkeypatch.setattr(w, '_wechat_share_send_image', helper)
    monkeypatch.setattr(w, '_wechat_share_send_wecom', wecom)
    monkeypatch.setattr(w, '_wechat_share_wecom_webhook', Mock(side_effect=['', 'fixture']))
    cfg = object()
    assert w._wechat_share_deliver(cfg, 'local') is helper.return_value
    assert w._wechat_share_deliver(cfg, 'local', 'caption') is wecom.return_value
    helper.assert_called_once_with(cfg, 'local')
    wecom.assert_called_once_with('fixture', 'local', caption='caption')


def test_report_payload_and_export_share_scope(dashboard_rows):
    material = w.Material.query.one()
    for warehouse, expected in zip(dashboard_rows, (10, 20)):
        with w.app.test_request_context(f'/?warehouse_id={warehouse.id}&web_print=1'):
            filters = w._build_report_filters(report_type='ledger')
            filters.update(material_id=material.id, include_prices=False, start_date=date.today())
            payload = w._build_report_payload('ledger', filters)
            batches = list(w._iter_report_export_batches('ledger', filters))
            assert len(batches) == 1
            assert batches[0] == (payload['columns'], payload['rows'])
            assert payload['rows'][-1]['balance_quantity'] == expected
            assert all('amount' not in row for row in payload['rows'])


def test_loader_silent_token_and_audit_rollback(native_case):
    _, uid = native_case
    user = w.db.session.get(w.User, uid)
    assert w.login_manager._user_callback is w.load_user
    assert w.load_user(user.get_id()) is user
    invalid = f'{uid}:{user.session_version + 1}'
    assert w.load_user(invalid) is None
    token = w.ApiToken(token=w.hash_access_token('fixture-c'), user_id=uid,
                       expires_at=datetime.now() + timedelta(hours=1))
    w.db.session.add(token)
    w.db.session.commit()
    with w.app.app_context(), w.app.test_request_context('/api/', headers={'Authorization': 'Bearer fixture-c'}):
        actor = w._resolve_bearer_user_silent()
        assert actor.id == uid and g._wms_bearer_user is actor
        assert w.ApiToken.query.one().last_used_at is None
        w.add_login_log('failed', actor.username, actor, 'fixture')
        assert w.LoginLog.query.one().user_id == uid
        w._db_safe_rollback()
        assert not w.LoginLog.query.count()
    with w.app.app_context(), w.app.test_request_context('/api/'):
        assert w._resolve_bearer_user_silent() is None


def test_backup_cleanup_limits_to_selected_snapshot(tmp_path):
    snapshot = tmp_path / 'sample.db'
    for suffix in ('', '-wal', '-journal', '-shm', '.other'):
        (tmp_path / (snapshot.name + suffix)).write_bytes(b'synthetic')
    w._remove_backup_with_sidecars(snapshot)
    assert list(tmp_path.iterdir()) == [tmp_path / 'sample.db.other']


def test_deduct_stock(dashboard_rows):
    first, second = dashboard_rows
    material = w.Material.query.one()
    ok, error = w.deduct_stock(material, 11, 'out', warehouse=first.name)
    assert not ok and '库存不足' in error
    w.db.session.rollback()
    ok, error = w.deduct_stock(material, 4, 'out', 'synthetic', warehouse=first.name)
    assert ok, error
    w.db.session.flush()
    assert [w.get_warehouse_stock_quantities(wh)[material.id] for wh in (first, second)] == [6, 20]
    assert material.stock == sum(row.quantity for row in w.StockTransaction.query.all()) == 26
    w.db.session.rollback()
    assert material.stock == sum(row.quantity for row in w.StockTransaction.query.all()) == 30


def test_backfill_stock_txn_warehouse_id(dashboard_rows):
    first, _ = dashboard_rows
    material = w.Material.query.one()
    for location in (first.code, first.name, '无法解析', None):
        w.db.session.add(w.StockTransaction(material_id=material.id, transaction_type='in',
                                            quantity=1, reference_type='legacy-c', location=location))
    w.db.session.commit()
    assert w._stock_txn_backfill_ready()
    assert w.backfill_stock_txn_warehouse_id(batch_size=1) == 2
    assert w.backfill_stock_txn_warehouse_id(batch_size=1) == 0
    rows = w.StockTransaction.query.filter_by(reference_type='legacy-c').order_by(w.StockTransaction.id).all()
    assert [r.warehouse_id for r in rows] == [first.id, first.id, None, None]


def test_initialization_abort_before_stock_reset(monkeypatch):
    revert = Mock(return_value=2)
    clear = Mock(side_effect=RuntimeError('fixture delete failed'))
    zero = Mock()
    monkeypatch.setattr(w, '_revert_completed_to_pending', revert)
    monkeypatch.setattr(w, '_bulk_delete_model_required', clear)
    monkeypatch.setattr(w, '_zero_all_material_stock', zero)
    with w.app.app_context(), pytest.raises(RuntimeError, match='fixture delete failed'):
        w._init_business_data_keep_users_and_settings()
    revert.assert_called_once()
    assert clear.call_count == 1
    zero.assert_not_called()
