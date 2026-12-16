# -*- coding: utf-8 -*-
"""库存预警一键转采购申请 + 定时缺货汇总提醒回归测试（2026-12-08）。"""
from __future__ import annotations

from datetime import date
import os
from pathlib import Path
import sys
from unittest.mock import MagicMock

import pytest
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
os.chdir(APP_DIR)

os.environ.setdefault('WMS_BOOTSTRAP_PASSWORD', 'admin')
os.environ['DATABASE_URL'] = 'sqlite:///:memory:'
os.environ['WMS_DATABASE_URI'] = 'sqlite:///:memory:'
os.environ.setdefault('WMS_DEBUG', '0')
os.environ.setdefault('WMS_SKIP_AUTO_UPDATE', '1')

import app as app_module  # noqa: E402
from app import (  # noqa: E402
    InOrder,
    InOrderItem,
    Material,
    Notification,
    OperationLog,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseRequest,
    PurchaseRequestItem,
    StockTransaction,
    Supplier,
    Unit,
    User,
    Warehouse,
    db,
)
import notifications as notifications_module  # noqa: E402
from services import inventory_replenishment as repl_svc  # noqa: E402

app_module.app.config['TESTING'] = True
app_module.app.config['WTF_CSRF_ENABLED'] = False


def _reset_fixture(alert_enabled='1'):
    with app_module.app.app_context():
        db.drop_all()
        db.create_all()
        users = {
            'admin': User(username='admin', password_hash=generate_password_hash('admin'), role='admin', status='normal', must_change_password=False),
            'purchase': User(username='buyer', password_hash=generate_password_hash('pass123'), role='purchase', status='normal', must_change_password=False),
            'warehouse': User(username='keeper', password_hash=generate_password_hash('pass123'), role='warehouse', status='normal', must_change_password=False),
            'viewer': User(username='viewer1', password_hash=generate_password_hash('pass123'), role='viewer', status='normal', must_change_password=False),
        }
        db.session.add_all(users.values())
        unit = Unit(code='PCS', name='个')
        supplier = Supplier(code='SUP-01', name='鑫达五金')
        wh_a = Warehouse(code='WH-A', name='主材料仓', status='active')
        wh_b = Warehouse(code='WH-B', name='成品仓', status='active')
        db.session.add_all([unit, supplier, wh_a, wh_b])
        db.session.flush()

        # M-LOW: 现存 10, 最低 20, 安全 50 → 未扣在途缺口 40
        m_low = Material(
            code='M-LOW', name='6204轴承', spec='20x47', unit_id=unit.id,
            supplier_id=supplier.id, price=12.5, stock=10, min_stock=20, reorder_point=50,
            status='active',
        )
        # M-DANGER: 现存 25, 最低 10, 安全 40 → 黄警，未扣在途缺口 15
        m_danger = Material(
            code='M-DANGER', name='M8螺母', spec='304', unit_id=unit.id,
            supplier_id=supplier.id, price=0.5, stock=25, min_stock=10, reorder_point=40,
            status='active',
        )
        # M-INACTIVE: 停用低库存物料，必须排除在补货与转请购之外
        m_inactive = Material(
            code='M-STOP', name='停用旧件', spec='OLD', unit_id=unit.id,
            supplier_id=supplier.id, price=8.0, stock=0, min_stock=10, reorder_point=20,
            status='inactive',
        )
        db.session.add_all([m_low, m_danger, m_inactive])
        db.session.flush()

        db.session.add_all([
            StockTransaction(material_id=m_low.id, transaction_type='in', quantity=10, warehouse_id=wh_a.id),
            StockTransaction(material_id=m_danger.id, transaction_type='in', quantity=25, warehouse_id=wh_a.id),
        ])
        app_module.set_system_setting('inventory_alert_enabled', alert_enabled)
        db.session.commit()
        return {
            'users': {k: u.id for k, u in users.items()},
            'm_low': m_low.id,
            'm_danger': m_danger.id,
            'm_inactive': m_inactive.id,
            'supplier': supplier.id,
            'wh_a': wh_a.id,
            'wh_b': wh_b.id,
        }


def _login_client(user_id):
    client = app_module.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user_id)
        sess['_fresh'] = True
    return client


def test_parse_digest_time():
    assert repl_svc.parse_digest_time('08:30') == (8, 30)
    assert repl_svc.parse_digest_time('00:00') == (0, 0)
    assert repl_svc.parse_digest_time('23:59') == (23, 59)
    assert repl_svc.parse_digest_time('') == (9, 0)
    for bad in ('24:00', '9:00', '12:60', 'abc'):
        with pytest.raises(ValueError):
            repl_svc.parse_digest_time(bad)


def test_get_low_stock_digest_config():
    _reset_fixture('1')
    with app_module.app.app_context():
        cfg = repl_svc.get_low_stock_digest_config()
        assert cfg['enabled'] is True
        assert cfg['time'] == '09:00'
        assert cfg['exclude_in_transit'] is True
        assert cfg['reuse_share_wecom'] is True
        assert cfg['effective_wecom_configured'] is False

        app_module.set_system_setting(
            'wechat_share_wecom_webhook',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=shared-key',
        )
        db.session.commit()
        cfg2 = repl_svc.get_low_stock_digest_config()
        assert cfg2['effective_wecom_configured'] is True
        assert cfg2['effective_wecom_source'] == 'shared'


def test_save_low_stock_digest_config():
    _reset_fixture('1')
    with app_module.app.app_context():
        changed = repl_svc.save_low_stock_digest_config({
            'low_stock_digest_enabled': '1',
            'low_stock_digest_time': '08:15',
            'low_stock_digest_exclude_in_transit': '0',
            'low_stock_reuse_share_wecom': '0',
            'low_stock_wecom_webhook': 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc123',
        })
        db.session.commit()
        assert changed
        cfg = repl_svc.get_low_stock_digest_config()
        assert cfg['time'] == '08:15'
        assert cfg['exclude_in_transit'] is False
        assert cfg['reuse_share_wecom'] is False
        assert cfg['effective_wecom_source'] == 'dedicated'

        # 非法外域 SSRF 地址必须被拒
        with pytest.raises(ValueError):
            repl_svc.save_low_stock_digest_config({
                'low_stock_digest_enabled': '1',
                'low_stock_digest_time': '09:00',
                'low_stock_wecom_webhook': 'https://evil.example.invalid/cgi-bin/webhook/send?key=x',
            })
        # 非法时间必须被拒
        with pytest.raises(ValueError):
            repl_svc.save_low_stock_digest_config({
                'low_stock_digest_enabled': '1',
                'low_stock_digest_time': '99:99',
            })


def test_get_low_stock_digest_status():
    _reset_fixture('1')
    with app_module.app.app_context():
        assert repl_svc.get_low_stock_digest_status() == {}
        repl_svc._save_digest_status({
            'run_at': '2026-12-08 09:00:00',
            'trigger': 'scheduler',
            'status': 'sent',
            'shortage_count': 2,
            'low_count': 1,
            'danger_count': 1,
            'wecom_status': 'not_configured',
            'msg': '测试摘要',
        })
        db.session.commit()
        status = repl_svc.get_low_stock_digest_status()
        assert status['shortage_count'] == 2
        assert status['status'] == 'sent'


def test_get_material_in_transit_quantities():
    fx = _reset_fixture('1')
    with app_module.app.app_context():
        # PO 采购 30，已完成入库 10 → 在途采购 20
        po = PurchaseOrder(order_no='PO26120001', date=date.today(), supplier_id=fx['supplier'], status='partial')
        db.session.add(po)
        db.session.flush()
        po_item = PurchaseOrderItem(purchase_order_id=po.id, material_id=fx['m_low'], quantity=30, price=12.5, amount=375)
        db.session.add(po_item)
        db.session.flush()
        in_order = InOrder(order_no='IN26120001', business_type='采购入库', status='completed', warehouse='主材料仓')
        db.session.add(in_order)
        db.session.flush()
        db.session.add(InOrderItem(
            in_order_id=in_order.id, material_id=fx['m_low'], quantity=10,
            price=12.5, amount=125.0,
            source_purchase_order_item_id=po_item.id,
        ))

        # PR 待审请购 15（未下推）→ 在途请购 15
        pr = PurchaseRequest(request_no='PR26120001', date=date.today(), status='pending', operator_id=fx['users']['admin'])
        db.session.add(pr)
        db.session.flush()
        db.session.add(PurchaseRequestItem(purchase_request_id=pr.id, material_id=fx['m_low'], quantity=15))
        db.session.commit()

        transit = repl_svc.get_material_in_transit_quantities([fx['m_low'], fx['m_danger']])
        assert transit[fx['m_low']]['po_qty'] == 20.0
        assert transit[fx['m_low']]['pr_qty'] == 15.0
        assert transit[fx['m_low']]['total'] == 35.0
        assert fx['m_danger'] not in transit


def test_compute_replenishment_items():
    fx = _reset_fixture('1')
    with app_module.app.app_context():
        # 给 M-LOW 加 25 在途采购（原缺口 50 - 10 = 40，扣 25 后净缺口 15）
        # 给 M-DANGER 加 20 待审请购（原缺口 40 - 25 = 15，扣 20 后净缺口 0，已被覆盖）
        po = PurchaseOrder(order_no='PO26120002', date=date.today(), supplier_id=fx['supplier'], status='pending')
        pr = PurchaseRequest(request_no='PR26120002', date=date.today(), status='approved', operator_id=fx['users']['admin'])
        db.session.add_all([po, pr])
        db.session.flush()
        db.session.add(PurchaseOrderItem(purchase_order_id=po.id, material_id=fx['m_low'], quantity=25))
        db.session.add(PurchaseRequestItem(purchase_request_id=pr.id, material_id=fx['m_danger'], quantity=20))
        db.session.commit()

        all_alerts = repl_svc.compute_replenishment_items(only_alert=True, only_net_shortage=False)
        by_code = {row['code']: row for row in all_alerts}
        assert 'M-STOP' not in by_code  # 停用物料自动排除
        assert by_code['M-LOW']['suggested_qty'] == 15.0
        assert by_code['M-LOW']['covered_by_in_transit'] is False
        assert by_code['M-DANGER']['suggested_qty'] == 0.0
        assert by_code['M-DANGER']['covered_by_in_transit'] is True

        net_only = repl_svc.compute_replenishment_items(only_alert=True, only_net_shortage=True)
        assert [row['code'] for row in net_only] == ['M-LOW']

        # 仓库级（WH-B 无业务记录，不应误报 WH-A 物料）
        wh_b = db.session.get(Warehouse, fx['wh_b'])
        wh_b_items = repl_svc.compute_replenishment_items(warehouse=wh_b, only_alert=True)
        assert wh_b_items == []


def test_create_purchase_request_from_alert():
    fx = _reset_fixture('1')
    with app_module.app.test_request_context('/alert/create_purchase_request', method='POST'):
        from flask_login import login_user
        login_user(db.session.get(User, fx['users']['purchase']))
        order = repl_svc.create_purchase_request_from_alert(
                generate_order_no=app_module.generate_order_no, log_operation=app_module.log_operation,
            items_payload=[{'material_id': fx['m_low'], 'quantity': 30, 'remark': '紧急补货'}],
            operator_id=fx['users']['purchase'],
            applicant='采购员',
            urgency='urgent',
            expected_date_raw='2026-12-20',
            reason='轴承低于最低库存',
            warehouse_name='主材料仓',
        )
        assert order.status == 'pending'
        assert order.request_no.startswith('PR')
        assert order.urgency == 'urgent'
        assert len(order.items) == 1
        assert order.items[0].quantity == 30
        assert order.items[0].estimated_price == 12.5
        assert order.items[0].estimated_amount == 375.0
        assert order.items[0].supplier_id == fx['supplier']
        assert order.total_amount == 375.0
        assert OperationLog.query.filter_by(operation_type='库存预警一键转采购申请', target_id=order.id).count() == 1

        # 停用物料必须被拒
        with pytest.raises(ValueError, match='停用'):
            repl_svc.create_purchase_request_from_alert(
                generate_order_no=app_module.generate_order_no, log_operation=app_module.log_operation,
                items_payload=[{'material_id': fx['m_inactive'], 'quantity': 5}],
                operator_id=fx['users']['purchase'],
            )
        # 数量 <= 0 必须被拒
        with pytest.raises(ValueError, match='大于 0'):
            repl_svc.create_purchase_request_from_alert(
                generate_order_no=app_module.generate_order_no, log_operation=app_module.log_operation,
                items_payload=[{'material_id': fx['m_low'], 'quantity': 0}],
                operator_id=fx['users']['purchase'],
            )


def test_create_purchase_request_from_alert_route():
    fx = _reset_fixture('1')
    # 仓管 / viewer 无权发起（严格沿用 purchase 权限矩阵）
    for role in ('warehouse', 'viewer'):
        client = _login_client(fx['users'][role])
        resp = client.post(
            '/alert/create_purchase_request',
            json={'items': [{'material_id': fx['m_low'], 'quantity': 20}]},
        )
        assert resp.status_code == 403

    # 采购角色正常创建 + 幂等键防重
    buyer_client = _login_client(fx['users']['purchase'])
    idem_headers = {'X-Idempotency-Key': 'alert-pr-idem-test-001'}
    r1 = buyer_client.post(
        '/alert/create_purchase_request',
        json={'items': [{'material_id': fx['m_low'], 'quantity': 20}], 'urgency': 'urgent'},
        headers=idem_headers,
    )
    assert r1.status_code == 200
    body1 = r1.get_json()
    assert body1['status'] == 'success'
    assert body1['request_no'].startswith('PR')

    r2 = buyer_client.post(
        '/alert/create_purchase_request',
        json={'items': [{'material_id': fx['m_low'], 'quantity': 20}], 'urgency': 'urgent'},
        headers=idem_headers,
    )
    assert r2.status_code == 200
    assert r2.get_json()['id'] == body1['id']
    with app_module.app.app_context():
        assert PurchaseRequest.query.count() == 1
        assert PurchaseRequest.query.first().status == 'pending'


def test_build_low_stock_wecom_markdown():
    items = [{
        'code': f'MAT-{i:03d}',
        'name': f'测试物料{i}',
        'status': 'low' if i % 2 == 0 else 'danger',
        'stock': 2,
        'target_stock': 50,
        'in_transit_total': 10,
        'suggested_qty': 38,
    } for i in range(1, 20)]
    md = repl_svc.build_low_stock_wecom_markdown(
        items,
        {'shortage_count': 19, 'low_count': 9, 'danger_count': 10, 'exclude_in_transit': True},
        public_url='https://wms.example.invalid',
    )
    assert 'WMS 每日缺货补货提醒' in md
    assert 'MAT-001' in md
    assert 'MAT-015' in md
    assert 'MAT-016' not in md
    assert 'https://wms.example.invalid/alert?only_net_shortage=1' in md
    assert len(md.encode('utf-8')) <= 4096


def test_send_low_stock_wecom_markdown(monkeypatch):
    # 未配置
    st, code, _ = repl_svc.send_low_stock_wecom_markdown('', 'hello')
    assert st == 'not_configured' and code == 'wecom_not_configured'

    # 非官方域名被拒
    st, code, _ = repl_svc.send_low_stock_wecom_markdown('https://evil.invalid/send', 'hello')
    assert st == 'failed' and code == 'invalid_wecom_webhook'

    # 外部操作暂停门禁生效：严禁发出网络请求
    calls = []
    monkeypatch.setattr(repl_svc, 'external_operations_paused', lambda: True)
    monkeypatch.setattr(repl_svc.requests, 'post', lambda *a, **kw: calls.append((a, kw)))
    st, code, _ = repl_svc.send_low_stock_wecom_markdown(
        'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=ok', 'hello'
    )
    assert st == 'paused' and code == 'external_operations_paused' and calls == []

    # 正常直连发送成功
    monkeypatch.setattr(repl_svc, 'external_operations_paused', lambda: False)
    fake_resp = MagicMock(status_code=200, content=b'{"errcode":0,"errmsg":"ok"}')
    fake_resp.json.return_value = {'errcode': 0, 'errmsg': 'ok'}
    monkeypatch.setattr(repl_svc.requests, 'post', lambda *a, **kw: (calls.append((a, kw)), fake_resp)[1])
    st, code, _ = repl_svc.send_low_stock_wecom_markdown(
        'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=ok', 'hello'
    )
    assert st == 'sent' and code == 'ok' and len(calls) == 1
    assert calls[0][1]['allow_redirects'] is False


def test_run_low_stock_digest(monkeypatch):
    _reset_fixture('0')
    with app_module.app.app_context():
        # 总开关关闭时一律跳过
        res_off = repl_svc.run_low_stock_digest(force=True)
        assert res_off['status'] == 'skipped' and res_off['reason'] == 'inventory_alert_disabled'
        assert Notification.query.filter_by(type='low_stock_digest').count() == 0

    _reset_fixture('1')
    sent_payloads = []
    monkeypatch.setattr(repl_svc, 'external_operations_paused', lambda: False)

    def _fake_post(url, **kwargs):
        sent_payloads.append((url, kwargs))
        resp = MagicMock(status_code=200, content=b'{"errcode":0,"errmsg":"ok"}')
        resp.json.return_value = {'errcode': 0, 'errmsg': 'ok'}
        return resp

    monkeypatch.setattr(repl_svc.requests, 'post', _fake_post)
    with app_module.app.app_context():
        app_module.set_system_setting(
            repl_svc.DIGEST_WECOM_WEBHOOK_KEY,
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=digest-key',
        )
        db.session.commit()

        r1 = repl_svc.run_low_stock_digest(force=False, trigger_source='scheduler')
        assert r1['status'] == 'sent'
        assert r1['shortage_count'] == 2  # M-LOW + M-DANGER（排除 M-STOP）
        assert r1['wecom_status'] == 'sent'
        assert len(sent_payloads) == 1
        assert Notification.query.filter_by(type='low_stock_digest').count() == 1

        # 当日再次定时执行应去重跳过
        r2 = repl_svc.run_low_stock_digest(force=False, trigger_source='scheduler')
        assert r2['status'] == 'skipped' and r2['reason'] == 'already_sent_today'
        assert len(sent_payloads) == 1

        # 强制手动试发可以执行
        r3 = repl_svc.run_low_stock_digest(force=True, trigger_source='manual')
        assert r3['status'] == 'sent' and len(sent_payloads) == 2


def test_check_low_stock_digest():
    _reset_fixture('1')
    with app_module.app.app_context():
        res = notifications_module.NotificationManager().check_low_stock_digest(force=True, trigger_source='manual')
        assert res['status'] == 'sent'
        assert res['shortage_count'] == 2


def test_reschedule_low_stock_digest_job(monkeypatch):
    fake_scheduler = MagicMock()
    fake_scheduler.get_job.return_value = object()
    monkeypatch.setattr(notifications_module, '_active_scheduler', fake_scheduler)
    assert notifications_module.reschedule_low_stock_digest_job(8, 45) is True
    fake_scheduler.reschedule_job.assert_called_once_with(
        'daily_low_stock_digest', trigger='cron', hour=8, minute=45
    )


def test_send_low_stock_digest_now_and_system_settings_save(monkeypatch):
    fx = _reset_fixture('1')
    # viewer 无权触发（AJAX 场景返回 403）
    viewer_client = _login_client(fx['users']['viewer'])
    assert viewer_client.post(
        '/alert/send_low_stock_digest',
        json={},
        headers={'X-Requested-With': 'XMLHttpRequest'},
    ).status_code == 403

    # warehouse 有权触发
    keeper_client = _login_client(fx['users']['warehouse'])
    resp = keeper_client.post('/alert/send_low_stock_digest')
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['status'] == 'success'
    assert body['data']['shortage_count'] == 2

    # 预警页渲染包含新列与在途数据
    page = _login_client(fx['users']['admin']).get('/alert')
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert '一键转采购申请' in html
    assert '在途/已请购' in html
    assert '建议补货量' in html

    # 系统设置保存提醒时间并触发动态 reschedule
    rescheduled = []
    monkeypatch.setattr(notifications_module, 'reschedule_low_stock_digest_job', lambda *a, **kw: rescheduled.append(True) or True)
    admin_client = _login_client(fx['users']['admin'])
    settings_page = admin_client.get('/system_settings')
    assert settings_page.status_code == 200
    assert '定时缺货提醒与企业微信推送' in settings_page.get_data(as_text=True)

    save_resp = admin_client.post('/system_settings/save', data={
        'low_stock_digest_form_present': '1',
        'low_stock_digest_enabled': '1',
        'low_stock_digest_time': '08:30',
        'low_stock_digest_exclude_in_transit': '1',
        'low_stock_reuse_share_wecom': '1',
        'low_stock_wecom_webhook': '',
    })
    assert save_resp.status_code == 200
    assert save_resp.get_json()['status'] == 'success'
    assert rescheduled == [True]


def test_send_low_stock_digest_now():
    fx = _reset_fixture('1')
    admin_client = _login_client(fx['users']['admin'])
    resp = admin_client.post('/alert/send_low_stock_digest')
    assert resp.status_code == 200
    assert resp.get_json()['status'] == 'success'


def test_alert_replenish_frontend_assets_no_raw_fetch_or_native_dialogs():
    for rel in (
        'app/static/js/pages/alert-replenish.js',
        'app/static/js/pages/system-settings-alert.js',
    ):
        src = (ROOT / rel).read_text(encoding='utf-8')
        assert 'fetch(' not in src
        assert 'alert(' not in src
        assert 'confirm(' not in src
        assert 'prompt(' not in src
        assert 'WMS.api.postRaw' in src
