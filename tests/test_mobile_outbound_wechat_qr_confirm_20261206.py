#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""移动端扫码出库（生产领料 OU / 其他出库 OO）微信扫码确认全场景测试（2026-12-06）。"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta
import importlib.util
from pathlib import Path
import re
import sqlite3
import sys

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
APP_DIR = ROOT_DIR / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _load_migration_module():
    spec = importlib.util.spec_from_file_location(
        'migrate_outbound_qr_confirm',
        str(ROOT_DIR / 'scripts' / 'migrate_outbound_qr_confirm.py'),
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="confirm_csrf"\s+value="([^"]+)"', html)
    assert m, '确认页未找到 confirm_csrf 隐藏字段'
    return m.group(1)


def _extract_token_from_url(url: str) -> str:
    return url.rstrip('/').split('/')[-1]


def _login_web(client, username: str, password: str = 'TestPass123!'):
    from flask import g
    if hasattr(g, '_login_user'):
        delattr(g, '_login_user')
    resp = client.post('/login', data={'username': username, 'password': password}, follow_redirects=False)
    assert resp.status_code in (200, 302)


@pytest.fixture
def qr_scene(monkeypatch):
    import app as wms
    from flask import g
    from werkzeug.security import generate_password_hash
    from services.warehouse_stock_service import apply_stock_delta

    monkeypatch.setitem(wms.app.config, 'TESTING', True)
    monkeypatch.setitem(wms.app.config, 'WTF_CSRF_ENABLED', False)

    def _refresh_fixture_user():
        g.pop('_login_user', None)
        g.pop('_system_setting_cache', None)

    hooks = dict(wms.app.before_request_funcs)
    hooks[None] = [_refresh_fixture_user, *hooks.get(None, [])]
    monkeypatch.setattr(wms.app, 'before_request_funcs', hooks)

    with wms.app.app_context():
        wms.db.session.remove()
        wms.db.drop_all()
        wms.db.create_all()
        wms.set_system_setting('location_management_enabled', '0')
        wms.set_system_setting('mobile_outbound_qr_confirm_enabled', '1')
        wms.set_system_setting('mobile_outbound_allow_direct_fallback', '1')
        wms.set_system_setting('mobile_other_out_allow_direct', '1')
        wms.set_system_setting('mobile_outbound_qr_ttl_seconds', '300')
        wh_a = wms.Warehouse.query.filter_by(code='WH-A').first()
        if not wh_a:
            wh_a = wms.Warehouse(code='WH-A', name='A仓库', status='active', is_default=True)
            wms.db.session.add(wh_a)
        wh_b = wms.Warehouse.query.filter_by(code='WH-B').first()
        if not wh_b:
            wh_b = wms.Warehouse(code='WH-B', name='B仓库', status='active', is_default=False)
            wms.db.session.add(wh_b)

        dept_prod = wms.Department(code='DEPT-PROD', name='装配车间')
        dept_qc = wms.Department(code='DEPT-QC', name='品控部')
        wms.db.session.add_all([dept_prod, dept_qc])
        wms.db.session.flush()

        emp_zhang = wms.Employee(code='EMP-001', name='张三', phone='13800138001', department_id=dept_prod.id)
        emp_li = wms.Employee(code='EMP-002', name='李四', phone='13800138002', department_id=dept_qc.id)
        wms.db.session.add_all([emp_zhang, emp_li])

        unit = wms.Unit.query.filter_by(name='个').first()
        if not unit:
            unit = wms.Unit(code='PCS', name='个')
            wms.db.session.add(unit)
        cat = wms.MaterialCategory.query.filter_by(name='默认分类').first()
        if not cat:
            cat = wms.MaterialCategory(code='CAT-DEF', name='默认分类')
            wms.db.session.add(cat)
        wms.db.session.flush()

        mat1 = wms.Material(code='M-QR-001', name='6204轴承', spec='20x47x14', unit_id=unit.id, category_id=cat.id, price=15.0, stock=0)
        mat2 = wms.Material(code='M-QR-002', name='M8螺母', spec='304', unit_id=unit.id, category_id=cat.id, price=2.0, stock=0)
        wms.db.session.add_all([mat1, mat2])

        wh_user = wms.User.query.filter_by(username='qr_wh').first()
        if not wh_user:
            wh_user = wms.User(
                username='qr_wh',
                password_hash=generate_password_hash('TestPass123!'),
                role='warehouse',
                status='normal',
                must_change_password=False,
            )
            wms.db.session.add(wh_user)

        viewer = wms.User.query.filter_by(username='qr_viewer').first()
        if not viewer:
            viewer = wms.User(
                username='qr_viewer',
                password_hash=generate_password_hash('TestPass123!'),
                role='viewer',
                status='normal',
                must_change_password=False,
            )
            wms.db.session.add(viewer)

        wms.db.session.flush()
        ok1, _ = apply_stock_delta(mat1, 100.0, transaction_type='in', reference_type='opening_stock', warehouse=wh_a.name, operator_id=wh_user.id)
        ok2, _ = apply_stock_delta(mat1, 20.0, transaction_type='in', reference_type='opening_stock', warehouse=wh_b.name, operator_id=wh_user.id)
        ok3, _ = apply_stock_delta(mat2, 50.0, transaction_type='in', reference_type='opening_stock', warehouse=wh_a.name, operator_id=wh_user.id)
        assert ok1 and ok2 and ok3
        wms.db.session.commit()

        api_client = wms.app.test_client()
        login_resp = api_client.post('/api/login', json={'username': 'qr_wh', 'password': 'TestPass123!'})
        assert login_resp.status_code == 200
        login_data = login_resp.get_json()['data']
        token = login_data['token']
        assert 'outbound_qr_config' in login_data

        yield {
            'wms': wms,
            'api_client': api_client,
            'headers': {'Authorization': f'Bearer {token}'},
            'wh_a': wh_a,
            'wh_b': wh_b,
            'dept_prod': dept_prod,
            'dept_qc': dept_qc,
            'emp_zhang': emp_zhang,
            'emp_li': emp_li,
            'mat1': mat1,
            'mat2': mat2,
            'wh_user': wh_user,
        }


# ==================== 受控迁移脚本单元测试（A9 精确同名） ====================

def test_inspect_outbound_qr_schema(tmp_path):
    mod = _load_migration_module()
    db_file = tmp_path / 'sample.db'
    conn = sqlite3.connect(str(db_file))
    conn.execute('CREATE TABLE out_order (id INTEGER PRIMARY KEY)')
    conn.commit()
    conn.close()

    info = mod.inspect_outbound_qr_schema(db_file)
    assert info['ready'] is False
    assert set(info['missing_tables']) == {'picker_device_binding', 'outbound_confirm_token'}


def test_apply_outbound_qr_migration(tmp_path):
    mod = _load_migration_module()
    db_file = tmp_path / 'sample_migrate.db'
    conn = sqlite3.connect(str(db_file))
    conn.execute('CREATE TABLE user (id INTEGER PRIMARY KEY)')
    conn.execute('CREATE TABLE department (id INTEGER PRIMARY KEY)')
    conn.execute('CREATE TABLE employee (id INTEGER PRIMARY KEY)')
    conn.execute('CREATE TABLE out_order (id INTEGER PRIMARY KEY)')
    conn.commit()
    conn.close()

    dry = mod.apply_outbound_qr_migration(db_file, dry_run=True)
    assert dry['applied'] is False
    assert dry['after']['ready'] is False

    first = mod.apply_outbound_qr_migration(db_file, dry_run=False)
    assert first['applied'] is True
    assert first['after']['ready'] is True

    # 幂等重复执行
    second = mod.apply_outbound_qr_migration(db_file, dry_run=False)
    assert second['applied'] is True
    assert second['before']['ready'] is True
    assert second['after']['ready'] is True


# ==================== 核心服务纯函数 / 域逻辑单元测试（A9 精确同名） ====================

def test_register_outbound_qr_system_settings(qr_scene):
    wms = qr_scene['wms']
    from services.outbound_qr_confirm import register_outbound_qr_system_settings

    keys = register_outbound_qr_system_settings()
    assert len(keys) == 4
    for key in keys:
        assert key in wms.SYSTEM_SETTING_DEFINITIONS
    # 幂等再次调用不重复新增分组
    register_outbound_qr_system_settings()
    groups = [g for g in wms.SYSTEM_SETTING_GROUPS if g.get('key') == 'mobile_outbound_qr']
    assert len(groups) == 1


def test_get_outbound_qr_config(qr_scene):
    wms = qr_scene['wms']
    from services.outbound_qr_confirm import get_outbound_qr_config

    cfg = get_outbound_qr_config()
    assert cfg['outbound_qr_confirm_enabled'] is True
    assert cfg['outbound_allow_direct_fallback'] is True
    assert cfg['other_out_allow_direct'] is True
    assert cfg['outbound_qr_ttl_seconds'] == 300

    wms.set_system_setting('mobile_outbound_qr_ttl_seconds', '99999')
    assert get_outbound_qr_config()['outbound_qr_ttl_seconds'] == 1800
    wms.set_system_setting('mobile_outbound_qr_ttl_seconds', '10')
    assert get_outbound_qr_config()['outbound_qr_ttl_seconds'] == 60


def test_normalize_mobile_outbound_type():
    from services.outbound_qr_confirm import normalize_mobile_outbound_type

    assert normalize_mobile_outbound_type('') == ('领料单', None)
    assert normalize_mobile_outbound_type('requisition') == ('领料单', None)
    assert normalize_mobile_outbound_type('生产领料') == ('领料单', None)
    assert normalize_mobile_outbound_type('other_out') == ('其他出库', None)
    assert normalize_mobile_outbound_type('其他出库') == ('其他出库', None)
    bt_sale, err_sale = normalize_mobile_outbound_type('销售出库')
    assert bt_sale is None and '不支持' in err_sale
    bt_pr, err_pr = normalize_mobile_outbound_type('采购退货出库')
    assert bt_pr is None and '不支持' in err_pr


def test_validate_direct_fallback_reason():
    from services.outbound_qr_confirm import validate_direct_fallback_reason

    assert validate_direct_fallback_reason('领料单', '拒绝扫码') == ('拒绝扫码', None)
    assert validate_direct_fallback_reason('其他出库', '破损报损', '搬运摔碎') == ('破损报损（搬运摔碎）', None)
    assert validate_direct_fallback_reason('领料单', '其他原因', '')[0] is None
    assert validate_direct_fallback_reason('领料单', '其他原因', '临时借调') == ('其他原因：临时借调', None)
    assert validate_direct_fallback_reason('领料单', '破损报损')[0] is None
    assert validate_direct_fallback_reason('其他出库', '')[0] is None


def test_render_qr_png_base64():
    from services.outbound_qr_confirm import render_qr_png_base64

    b64 = render_qr_png_base64('http://127.0.0.1:8080/m/pick-confirm/testtoken123', size=240)
    raw = base64.b64decode(b64)
    assert raw[:8] == b'\x89PNG\r\n\x1a\n'


def test_resolve_public_confirm_base_url(qr_scene, monkeypatch):
    from services.outbound_qr_confirm import resolve_public_confirm_base_url

    monkeypatch.delenv('WMS_PUBLIC_URL', raising=False)
    assert resolve_public_confirm_base_url('http://192.168.1.50:8080/') == 'http://192.168.1.50:8080'
    monkeypatch.setenv('WMS_PUBLIC_URL', 'https://wms.example.com/')
    assert resolve_public_confirm_base_url('http://192.168.1.50:8080/') == 'https://wms.example.com'


def test_create_qr_token_for_order(qr_scene):
    wms = qr_scene['wms']
    from services.outbound_qr_confirm import create_qr_token_for_order, _sha256_hex

    order = wms.OutOrder(
        order_no='OU-UNIT-001',
        warehouse=qr_scene['wh_a'].name,
        business_type='领料单',
        status='pending',
        operator_id=qr_scene['wh_user'].id,
    )
    wms.db.session.add(order)
    wms.db.session.flush()
    rec, plain = create_qr_token_for_order(order, user_id=qr_scene['wh_user'].id, ttl_seconds=300)
    wms.db.session.flush()
    assert rec.token_hash == _sha256_hex(plain)
    assert rec.token_hash != plain
    assert rec.status == 'pending'


def test_bind_picker_device_for_employee(qr_scene):
    wms = qr_scene['wms']
    from services.outbound_qr_confirm import bind_picker_device_for_employee, resolve_picker_device_binding

    order = wms.OutOrder(
        order_no='OU-BIND-001',
        warehouse=qr_scene['wh_a'].name,
        business_type='领料单',
        status='completed',
        operator_id=qr_scene['wh_user'].id,
    )
    wms.db.session.add(order)
    wms.db.session.flush()
    binding, plain_cookie = bind_picker_device_for_employee(
        qr_scene['emp_zhang'],
        bound_by_user_id=qr_scene['wh_user'].id,
        first_bound_order_id=order.id,
        user_agent='Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) MicroMessenger/8.0.50',
    )
    wms.db.session.commit()
    assert binding.device_label == 'iPhone / 微信'
    found = resolve_picker_device_binding(plain_cookie)
    assert found is not None and found.id == binding.id


def test_resolve_picker_device_binding(qr_scene):
    from services.outbound_qr_confirm import resolve_picker_device_binding

    assert resolve_picker_device_binding('') is None
    assert resolve_picker_device_binding('not-a-valid-token') is None


def test_evaluate_wechat_confirm_identity(qr_scene):
    wms = qr_scene['wms']
    from services.outbound_qr_confirm import (
        bind_picker_device_for_employee,
        create_qr_token_for_order,
        evaluate_wechat_confirm_identity,
    )

    order = wms.OutOrder(
        order_no='OU-ID-001',
        warehouse=qr_scene['wh_a'].name,
        business_type='领料单',
        status='pending',
        operator_id=qr_scene['wh_user'].id,
    )
    wms.db.session.add(order)
    wms.db.session.flush()

    # ⑤ 未绑定 + 未选领料人 -> 阻断
    tok_empty, _ = create_qr_token_for_order(order, user_id=qr_scene['wh_user'].id, ttl_seconds=300)
    res_block = evaluate_wechat_confirm_identity(tok_empty, None)
    assert res_block['allowed'] is False and res_block['mode'] == 'blocked_unbound'

    # ① 未绑定 + 仓管选张三 -> 首次绑定
    tok_zhang, _ = create_qr_token_for_order(
        order,
        user_id=qr_scene['wh_user'].id,
        ttl_seconds=300,
        preset_employee_id=qr_scene['emp_zhang'].id,
        preset_picker_name='张三',
    )
    res_first = evaluate_wechat_confirm_identity(tok_zhang, None)
    assert res_first['allowed'] is True and res_first['will_bind'] is True and res_first['mode'] == 'first_bind'

    binding_li, _ = bind_picker_device_for_employee(
        qr_scene['emp_li'],
        bound_by_user_id=qr_scene['wh_user'].id,
        first_bound_order_id=order.id,
    )

    # ② 已绑定李四 + 未选领料人 -> 自动识别
    res_auto = evaluate_wechat_confirm_identity(tok_empty, binding_li)
    assert res_auto['allowed'] is True and res_auto['mode'] == 'auto_recognized' and res_auto['employee_name'] == '李四'

    # ③ 已绑定李四 + 仓管选李四 -> 一致
    tok_li, _ = create_qr_token_for_order(
        order,
        user_id=qr_scene['wh_user'].id,
        ttl_seconds=300,
        preset_employee_id=qr_scene['emp_li'].id,
        preset_picker_name='李四',
    )
    res_match = evaluate_wechat_confirm_identity(tok_li, binding_li)
    assert res_match['allowed'] is True and res_match['mode'] == 'matched'

    # ④ 已绑定李四 + 仓管选张三 -> 未勾选拒绝，勾选后放行
    res_mis_deny = evaluate_wechat_confirm_identity(tok_zhang, binding_li, accept_mismatch=False)
    assert res_mis_deny['allowed'] is False and res_mis_deny['needs_mismatch_ack'] is True
    res_mis_ok = evaluate_wechat_confirm_identity(tok_zhang, binding_li, accept_mismatch=True)
    assert res_mis_ok['allowed'] is True and res_mis_ok['employee_name'] == '李四'


def test_create_direct_fallback_record(qr_scene):
    wms = qr_scene['wms']
    from services.outbound_qr_confirm import create_direct_fallback_record, load_out_order_confirm_map

    order = wms.OutOrder(
        order_no='OO-FB-001',
        warehouse=qr_scene['wh_a'].name,
        business_type='其他出库',
        purpose='破损报损',
        status='completed',
        operator_id=qr_scene['wh_user'].id,
    )
    wms.db.session.add(order)
    wms.db.session.flush()
    create_direct_fallback_record(
        order,
        user_id=qr_scene['wh_user'].id,
        fallback_reason='破损报损',
    )
    wms.db.session.commit()
    cmap = load_out_order_confirm_map([order.id])
    assert cmap[order.id]['category'] == 'direct_fallback'
    assert cmap[order.id]['fallback_reason'] == '破损报损'


def test_load_out_order_confirm_map(qr_scene):
    from services.outbound_qr_confirm import load_out_order_confirm_map

    assert load_out_order_confirm_map([]) == {}


# ==================== 端到端全场景集成测试 ====================

def test_wechat_qr_first_bind_and_second_auto_recognize_end_to_end(qr_scene):
    wms = qr_scene['wms']
    api = qr_scene['api_client']
    headers = qr_scene['headers']
    wx_client = wms.app.test_client()

    # 1. 首次领料：仓管选张三生成确认码（不扣库存）
    r1 = api.post(
        '/api/outbound/qr_draft',
        headers={**headers, 'X-Idempotency-Key': 'qr-draft-e2e-1'},
        json={
            'business_type': '领料单',
            'warehouse_id': qr_scene['wh_a'].id,
            'department_id': qr_scene['dept_prod'].id,
            'employee_id': qr_scene['emp_zhang'].id,
            'lines': [{'material_code': 'M-QR-001', 'quantity': 10}],
            'remark': '首次绑定领料',
        },
    )
    assert r1.status_code == 200
    d1 = r1.get_json()['data']
    assert d1['order_no'].startswith('OU')
    assert d1['qr_png_base64']
    # 未确认前库存不变（A仓 100 + B仓 20 = 120）
    wms.db.session.expire_all()
    assert wms.db.session.get(wms.Material, qr_scene['mat1'].id).stock == 120.0

    # 轮询为 pending
    st1 = api.get(f"/api/outbound/qr_status/{d1['order_id']}", headers=headers)
    assert st1.status_code == 200
    assert st1.get_json()['data']['status'] == 'pending'

    # 张三微信打开确认页
    tok1 = _extract_token_from_url(d1['confirm_url'])
    get_page = wx_client.get(
        f'/m/pick-confirm/{tok1}',
        headers={'User-Agent': 'Mozilla/5.0 (Linux; Android 14) MicroMessenger/8.0.48'},
    )
    assert get_page.status_code == 200
    assert 'no-store' in get_page.headers.get('Cache-Control', '')
    assert get_page.headers.get('Referrer-Policy') == 'no-referrer'
    html1 = get_page.get_data(as_text=True)
    assert '张三' in html1 and '6204轴承' in html1
    csrf1 = _extract_csrf(html1)

    # 张三点确认领料 -> 完成出库、下发持久化绑定 Cookie
    post1 = wx_client.post(
        f'/m/pick-confirm/{tok1}',
        data={'confirm_csrf': csrf1},
        headers={'User-Agent': 'Mozilla/5.0 (Linux; Android 14) MicroMessenger/8.0.48'},
    )
    assert post1.status_code == 200
    assert '已完成出库确认' in post1.get_data(as_text=True)
    set_cookie_hdr = post1.headers.get('Set-Cookie', '')
    assert 'wms_picker_device=' in set_cookie_hdr
    assert 'HttpOnly' in set_cookie_hdr

    # 验证库存扣减与多仓隔离（仅扣 A仓 10，总库存变为 110）
    wms.db.session.expire_all()
    assert wms.db.session.get(wms.Material, qr_scene['mat1'].id).stock == 110.0
    order1 = wms.db.session.get(wms.OutOrder, d1['order_id'])
    assert order1.status == 'completed'
    assert order1.picker == '张三'

    # 重复点击 POST -> 幂等回执，绝不二次扣库
    post1_dup = wx_client.post(f'/m/pick-confirm/{tok1}', data={'confirm_csrf': csrf1})
    assert post1_dup.status_code == 200
    wms.db.session.expire_all()
    assert wms.db.session.get(wms.Material, qr_scene['mat1'].id).stock == 110.0

    # App 轮询立即拿到 confirmed
    st1_done = api.get(f"/api/outbound/qr_status/{d1['order_id']}", headers=headers)
    assert st1_done.get_json()['data']['status'] == 'confirmed'
    assert st1_done.get_json()['data']['confirmed_by'] == '张三'

    # 2. 第二次领料：仓管不选部门/不选领料人 -> 张三微信自动认人 2 秒完成
    r2 = api.post(
        '/api/outbound/qr_draft',
        headers={**headers, 'X-Idempotency-Key': 'qr-draft-e2e-2'},
        json={
            'business_type': '领料单',
            'warehouse_id': qr_scene['wh_a'].id,
            'lines': [{'material_code': 'M-QR-001', 'quantity': 5}],
        },
    )
    assert r2.status_code == 200
    d2 = r2.get_json()['data']
    tok2 = _extract_token_from_url(d2['confirm_url'])

    # 同一微信客户端自带 wms_picker_device Cookie -> 自动识别张三
    g2 = wx_client.get(f'/m/pick-confirm/{tok2}')
    assert g2.status_code == 200
    html2 = g2.get_data(as_text=True)
    assert '已自动识别本机绑定人员：张三' in html2
    p2 = wx_client.post(f'/m/pick-confirm/{tok2}', data={'confirm_csrf': _extract_csrf(html2)})
    assert p2.status_code == 200
    assert '已完成出库确认' in p2.get_data(as_text=True)

    wms.db.session.expire_all()
    order2 = wms.db.session.get(wms.OutOrder, d2['order_id'])
    assert order2.status == 'completed'
    assert order2.picker == '张三'
    assert order2.department_id == qr_scene['dept_prod'].id
    assert wms.db.session.get(wms.Material, qr_scene['mat1'].id).stock == 105.0

    # 3. 场景 ④：张三已绑定手机扫到仓管预设「李四」的单 -> 未勾选阻断 400，勾选后按张三确认
    r3 = api.post(
        '/api/outbound/qr_draft',
        headers={**headers, 'X-Idempotency-Key': 'qr-draft-e2e-3'},
        json={
            'business_type': '领料单',
            'warehouse_id': qr_scene['wh_a'].id,
            'employee_id': qr_scene['emp_li'].id,
            'lines': [{'material_code': 'M-QR-002', 'quantity': 3}],
        },
    )
    d3 = r3.get_json()['data']
    tok3 = _extract_token_from_url(d3['confirm_url'])
    g3 = wx_client.get(f'/m/pick-confirm/{tok3}')
    html3 = g3.get_data(as_text=True)
    assert '李四' in html3 and '张三' in html3
    csrf3 = _extract_csrf(html3)
    p3_deny = wx_client.post(f'/m/pick-confirm/{tok3}', data={'confirm_csrf': csrf3})
    assert p3_deny.status_code == 400
    p3_ok = wx_client.post(f'/m/pick-confirm/{tok3}', data={'confirm_csrf': csrf3, 'accept_mismatch': '1'})
    assert p3_ok.status_code == 200
    wms.db.session.expire_all()
    order3 = wms.db.session.get(wms.OutOrder, d3['order_id'])
    assert order3.status == 'completed' and order3.picker == '张三'


def test_other_out_qr_and_direct_and_whitelist_guards(qr_scene):
    wms = qr_scene['wms']
    api = qr_scene['api_client']
    headers = qr_scene['headers']
    wx_client = wms.app.test_client()

    # 1. 白名单拦截：禁止手机提交销售出库与采购退货出库
    for bad_type in ('销售出库', '采购退货出库'):
        r_bad_qr = api.post(
            '/api/outbound/qr_draft',
            headers={**headers, 'X-Idempotency-Key': f'bad-qr-{bad_type}'},
            json={
                'business_type': bad_type,
                'warehouse_id': qr_scene['wh_a'].id,
                'lines': [{'material_code': 'M-QR-001', 'quantity': 1}],
            },
        )
        assert r_bad_qr.status_code == 400
        r_bad_dir = api.post(
            '/api/outbound',
            headers={**headers, 'X-Idempotency-Key': f'bad-dir-{bad_type}'},
            json={
                'business_type': bad_type,
                'warehouse_id': qr_scene['wh_a'].id,
                'lines': [{'material_code': 'M-QR-001', 'quantity': 1}],
            },
        )
        assert r_bad_dir.status_code == 400

    # 2. 其他出库走微信扫码确认（OO 前缀 + 样品/外借用途）
    r_oo = api.post(
        '/api/outbound/qr_draft',
        headers={**headers, 'X-Idempotency-Key': 'oo-qr-1'},
        json={
            'business_type': '其他出库',
            'purpose': '样品/外借',
            'receiver': '研发测试组',
            'employee_id': qr_scene['emp_li'].id,
            'warehouse_id': qr_scene['wh_a'].id,
            'lines': [{'material_code': 'M-QR-001', 'quantity': 4}],
        },
    )
    assert r_oo.status_code == 200
    d_oo = r_oo.get_json()['data']
    assert d_oo['order_no'].startswith('OO')
    assert d_oo['business_type'] == '其他出库'
    tok_oo = _extract_token_from_url(d_oo['confirm_url'])
    g_oo = wx_client.get(f'/m/pick-confirm/{tok_oo}')
    html_oo = g_oo.get_data(as_text=True)
    assert '其他出库确认' in html_oo and '样品/外借' in html_oo
    p_oo = wx_client.post(f'/m/pick-confirm/{tok_oo}', data={'confirm_csrf': _extract_csrf(html_oo)})
    assert p_oo.status_code == 200
    wms.db.session.expire_all()
    oo_order = wms.db.session.get(wms.OutOrder, d_oo['order_id'])
    assert oo_order.status == 'completed' and oo_order.order_no.startswith('OO')
    assert oo_order.purpose == '样品/外借' and oo_order.customer == '研发测试组'

    # 3. 其他出库无外部领用人直接出库（破损报损 + 留痕）
    r_oo_dir = api.post(
        '/api/outbound',
        headers={**headers, 'X-Idempotency-Key': 'oo-dir-1'},
        json={
            'business_type': '其他出库',
            'purpose': '破损报损',
            'fallback_reason': '破损报损',
            'fallback_detail': '叉车撞损',
            'warehouse_id': qr_scene['wh_a'].id,
            'lines': [{'material_code': 'M-QR-002', 'quantity': 2}],
        },
    )
    assert r_oo_dir.status_code == 200
    oo_dir_data = r_oo_dir.get_json()['data']
    assert oo_dir_data['order_no'].startswith('OO')

    # 4. 开关独立控制：关停生产领料直出 -> 领料直出 403，其他出库直出仍允许
    wms.set_system_setting('mobile_outbound_allow_direct_fallback', '0')
    wms.db.session.commit()
    r_req_blocked = api.post(
        '/api/outbound',
        headers={**headers, 'X-Idempotency-Key': 'req-dir-blocked'},
        json={
            'business_type': '领料单',
            'fallback_reason': '拒绝扫码',
            'warehouse_id': qr_scene['wh_a'].id,
            'lines': [{'material_code': 'M-QR-002', 'quantity': 1}],
        },
    )
    assert r_req_blocked.status_code == 403
    r_oo_still_ok = api.post(
        '/api/outbound',
        headers={**headers, 'X-Idempotency-Key': 'oo-dir-still-ok'},
        json={
            'business_type': '其他出库',
            'fallback_reason': '遗失核销',
            'warehouse_id': qr_scene['wh_a'].id,
            'lines': [{'material_code': 'M-QR-002', 'quantity': 1}],
        },
    )
    assert r_oo_still_ok.status_code == 200

    # 关停其他出库直出 -> 其他出库直出 403
    wms.set_system_setting('mobile_other_out_allow_direct', '0')
    wms.db.session.commit()
    r_oo_blocked = api.post(
        '/api/outbound',
        headers={**headers, 'X-Idempotency-Key': 'oo-dir-blocked'},
        json={
            'business_type': '其他出库',
            'fallback_reason': '破损报损',
            'warehouse_id': qr_scene['wh_a'].id,
            'lines': [{'material_code': 'M-QR-002', 'quantity': 1}],
        },
    )
    assert r_oo_blocked.status_code == 403


def test_qr_expiry_refresh_cancel_race_and_stock_shortage(qr_scene):
    wms = qr_scene['wms']
    api = qr_scene['api_client']
    headers = qr_scene['headers']
    wx_client = wms.app.test_client()
    from models.documents import OutboundConfirmToken

    # 1. 未绑定手机 + 仓管未选领用人 -> 阻断
    r_unbound = api.post(
        '/api/outbound/qr_draft',
        headers={**headers, 'X-Idempotency-Key': 'unbound-1'},
        json={
            'business_type': '领料单',
            'warehouse_id': qr_scene['wh_a'].id,
            'lines': [{'material_code': 'M-QR-001', 'quantity': 2}],
        },
    )
    d_un = r_unbound.get_json()['data']
    tok_un = _extract_token_from_url(d_un['confirm_url'])
    g_un = wx_client.get(f'/m/pick-confirm/{tok_un}')
    assert '本机尚未绑定领料人身份' in g_un.get_data(as_text=True)

    # 取消未确认草稿 -> 删除成功，库存零变化
    r_cancel = api.post(f"/api/outbound/qr_cancel/{d_un['order_id']}", headers=headers)
    assert r_cancel.status_code == 200
    assert wms.db.session.get(wms.OutOrder, d_un['order_id']) is None

    # 2. 过期 + 刷新作废旧码
    r_exp = api.post(
        '/api/outbound/qr_draft',
        headers={**headers, 'X-Idempotency-Key': 'exp-1'},
        json={
            'business_type': '领料单',
            'warehouse_id': qr_scene['wh_b'].id,
            'employee_id': qr_scene['emp_zhang'].id,
            'lines': [{'material_code': 'M-QR-001', 'quantity': 15}],
        },
    )
    d_exp = r_exp.get_json()['data']
    old_tok = _extract_token_from_url(d_exp['confirm_url'])
    rec = OutboundConfirmToken.query.filter_by(out_order_id=d_exp['order_id']).first()
    rec.expires_at = datetime.now() - timedelta(seconds=10)
    wms.db.session.commit()

    st_exp = api.get(f"/api/outbound/qr_status/{d_exp['order_id']}", headers=headers)
    assert st_exp.get_json()['data']['status'] == 'expired'
    assert '二维码已过期' in wx_client.get(f'/m/pick-confirm/{old_tok}').get_data(as_text=True)

    # 刷新二维码 -> 旧码作废，新码可用
    r_ref = api.post(f"/api/outbound/qr_refresh/{d_exp['order_id']}", headers=headers)
    assert r_ref.status_code == 200
    new_tok = _extract_token_from_url(r_ref.get_json()['data']['confirm_url'])
    assert new_tok != old_tok
    assert '已过期或已取消' in wx_client.get(f'/m/pick-confirm/{old_tok}').get_data(as_text=True)

    # 3. 并发库存不足防负库存（B仓只有 20，期间先领走 10，剩余 10 < 15 -> 确认时返回 409）
    r_take = api.post(
        '/api/outbound',
        headers={**headers, 'X-Idempotency-Key': 'take-b-10'},
        json={
            'business_type': '领料单',
            'warehouse_id': qr_scene['wh_b'].id,
            'lines': [{'material_code': 'M-QR-001', 'quantity': 10}],
        },
    )
    assert r_take.status_code == 200

    g_new = wx_client.get(f'/m/pick-confirm/{new_tok}')
    p_short = wx_client.post(f'/m/pick-confirm/{new_tok}', data={'confirm_csrf': _extract_csrf(g_new.get_data(as_text=True))})
    assert p_short.status_code == 409
    assert '库存' in p_short.get_data(as_text=True)

    # 4. 已确认单不可再取消（返回 409）
    r_ok = api.post(
        '/api/outbound/qr_draft',
        headers={**headers, 'X-Idempotency-Key': 'race-cancel-1'},
        json={
            'business_type': '领料单',
            'warehouse_id': qr_scene['wh_b'].id,
            'employee_id': qr_scene['emp_zhang'].id,
            'lines': [{'material_code': 'M-QR-001', 'quantity': 5}],
        },
    )
    d_ok = r_ok.get_json()['data']
    t_ok = _extract_token_from_url(d_ok['confirm_url'])
    g_ok = wx_client.get(f'/m/pick-confirm/{t_ok}')
    p_ok = wx_client.post(f'/m/pick-confirm/{t_ok}', data={'confirm_csrf': _extract_csrf(g_ok.get_data(as_text=True))})
    assert p_ok.status_code == 200
    r_cancel_409 = api.post(f"/api/outbound/qr_cancel/{d_ok['order_id']}", headers=headers)
    assert r_cancel_409.status_code == 409


def test_pc_filter_revert_audit_retention_and_employee_unbind(qr_scene):
    wms = qr_scene['wms']
    api = qr_scene['api_client']
    headers = qr_scene['headers']
    wx_client = wms.app.test_client()
    web = wms.app.test_client()
    from models.documents import OutboundConfirmToken, PickerDeviceBinding

    # 生成并微信确认一张领料单
    r1 = api.post(
        '/api/outbound/qr_draft',
        headers={**headers, 'X-Idempotency-Key': 'pc-check-1'},
        json={
            'business_type': '领料单',
            'warehouse_id': qr_scene['wh_a'].id,
            'employee_id': qr_scene['emp_zhang'].id,
            'lines': [{'material_code': 'M-QR-001', 'quantity': 6}],
        },
    )
    d1 = r1.get_json()['data']
    t1 = _extract_token_from_url(d1['confirm_url'])
    g1 = wx_client.get(f'/m/pick-confirm/{t1}')
    p1 = wx_client.post(f'/m/pick-confirm/{t1}', data={'confirm_csrf': _extract_csrf(g1.get_data(as_text=True))})
    assert p1.status_code == 200

    # 生成一张应急直出的其他出库单
    r2 = api.post(
        '/api/outbound',
        headers={**headers, 'X-Idempotency-Key': 'pc-check-2'},
        json={
            'business_type': '其他出库',
            'purpose': '破损报损',
            'fallback_reason': '破损报损',
            'warehouse_id': qr_scene['wh_a'].id,
            'lines': [{'material_code': 'M-QR-002', 'quantity': 2}],
        },
    )
    d2 = r2.get_json()['data']

    _login_web(web, 'qr_wh')
    # 电脑端领料单按 confirm_status=wechat_confirmed 筛选
    page_req = web.get(f"/out_order?warehouse_id={qr_scene['wh_a'].id}&confirm_status=wechat_confirmed")
    assert page_req.status_code == 200
    body_req = page_req.get_data(as_text=True)
    assert d1['order_no'] in body_req and '微信已确认' in body_req

    # 电脑端其他出库单按 confirm_status=direct_fallback 筛选
    page_oo = web.get(f"/other_out_order?warehouse_id={qr_scene['wh_a'].id}&confirm_status=direct_fallback")
    assert page_oo.status_code == 200
    body_oo = page_oo.get_data(as_text=True)
    assert d2['order_no'] in body_oo and '未扫码直出' in body_oo and '破损报损' in body_oo

    # 详情页与打印页展示确认信息
    detail_html = web.get(f"/out_order/{d1['order_id']}").get_data(as_text=True)
    assert '微信已确认' in detail_html and '张三' in detail_html
    print_html = web.get(f"/out_order/{d1['order_id']}/print?format=html").get_data(as_text=True)
    assert '微信已确认' in print_html and '张三' in print_html

    # 反提交领料单：恢复库存且保留历史确认记录不删除
    stock_before_revert = wms.db.session.get(wms.Material, qr_scene['mat1'].id).stock
    rv = web.post(f"/out_order/{d1['order_id']}/revert")
    assert rv.status_code == 200
    wms.db.session.expire_all()
    assert wms.db.session.get(wms.Material, qr_scene['mat1'].id).stock == stock_before_revert + 6.0
    assert OutboundConfirmToken.query.filter_by(out_order_id=d1['order_id'], status='confirmed').count() == 1

    # 员工页展示绑定并解绑；解绑后旧微信 Cookie 失效
    emp_html = web.get('/employee').get_data(as_text=True)
    assert '已绑微信' in emp_html and '解绑设备' in emp_html
    ub = web.post(f"/employee/{qr_scene['emp_zhang'].id}/unbind_picker_device")
    assert ub.status_code == 200
    assert ub.get_json()['unbound_count'] >= 1
    assert PickerDeviceBinding.query.filter_by(employee_id=qr_scene['emp_zhang'].id, is_active=True).count() == 0

    # viewer 无权解绑（403）
    viewer_web = wms.app.test_client()
    _login_web(viewer_web, 'qr_viewer')
    ub_403 = viewer_web.post(
        f"/employee/{qr_scene['emp_zhang'].id}/unbind_picker_device",
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert ub_403.status_code == 403
