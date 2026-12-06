#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""手机端入库（采购入库 IN / 其他入库含生产退料 OI）后端服务与接口测试（2026-12-06）。"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
APP_DIR = ROOT_DIR / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def test_normalize_mobile_inbound_business_type():
    from services.mobile_inbound_service import normalize_mobile_inbound_business_type

    assert normalize_mobile_inbound_business_type('') == ('采购入库', 'IN', None)
    assert normalize_mobile_inbound_business_type('purchase') == ('采购入库', 'IN', None)
    assert normalize_mobile_inbound_business_type('采购入库') == ('采购入库', 'IN', None)

    assert normalize_mobile_inbound_business_type('other_in') == ('其他入库', 'OI', None)
    assert normalize_mobile_inbound_business_type('其他入库') == ('其他入库', 'OI', None)
    assert normalize_mobile_inbound_business_type('生产退料') == ('其他入库', 'OI', None)
    assert normalize_mobile_inbound_business_type('production_return') == ('其他入库', 'OI', None)

    assert normalize_mobile_inbound_business_type('产品入库') == ('产品入库', 'PI', None)

    bt, prefix, err = normalize_mobile_inbound_business_type('销售退货入库')
    assert bt is None and prefix is None and '销售退货' in (err or '')
    bt2, prefix2, err2 = normalize_mobile_inbound_business_type('sales_return')
    assert bt2 is None and prefix2 is None and '销售退货' in (err2 or '')

    bt3, prefix3, err3 = normalize_mobile_inbound_business_type('非法类型')
    assert bt3 is None and prefix3 is None and '不支持' in (err3 or '')


def test_resolve_mobile_inbound_purpose():
    from services.mobile_inbound_service import resolve_mobile_inbound_purpose

    assert resolve_mobile_inbound_purpose('其他入库', '') == '生产退料'
    assert resolve_mobile_inbound_purpose('其他入库', None) == '生产退料'
    assert resolve_mobile_inbound_purpose('其他入库', '样品归还') == '样品归还'
    assert resolve_mobile_inbound_purpose('采购入库', '') == 'Android扫码入库'
    assert resolve_mobile_inbound_purpose('采购入库', '急件补货') == '急件补货'


def test_compose_other_in_remark():
    from services.mobile_inbound_service import compose_other_in_remark

    assert compose_other_in_remark(
        '工单余料退仓',
        department_name='装配车间',
        returner_name='张三',
    ) == '退料部门：装配车间；退料人：张三｜工单余料退仓'

    assert compose_other_in_remark(
        '',
        department_name='装配车间',
        returner_name='张三',
    ) == '退料部门：装配车间；退料人：张三'

    # 幂等去重：用户手工备注已含相同片段时不再重复拼接
    assert compose_other_in_remark(
        '退料部门：装配车间；退料人：张三｜剩余',
        department_name='装配车间',
        returner_name='张三',
    ) == '退料部门：装配车间；退料人：张三｜剩余'

    assert compose_other_in_remark('') == 'Android原生端提交'


@pytest.fixture
def inbound_scene(monkeypatch):
    import app as wms
    from flask import g
    from werkzeug.security import generate_password_hash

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

        wh_a = wms.Warehouse(code='WH-A', name='A仓库', status='active', is_default=True)
        wh_b = wms.Warehouse(code='WH-B', name='B仓库', status='active', is_default=False)
        wms.db.session.add_all([wh_a, wh_b])

        dept_prod = wms.Department(code='DEPT-PROD', name='装配车间')
        wms.db.session.add(dept_prod)
        wms.db.session.flush()

        emp_zhang = wms.Employee(code='EMP-001', name='张三', phone='13800138001', department_id=dept_prod.id)
        wms.db.session.add(emp_zhang)

        supplier = wms.Supplier(code='SUP-001', name='鑫达五金')
        wms.db.session.add(supplier)

        unit = wms.Unit(code='PCS', name='个')
        cat = wms.MaterialCategory(code='CAT-DEF', name='默认分类')
        wms.db.session.add_all([unit, cat])
        wms.db.session.flush()

        mat = wms.Material(
            code='M-RET-001',
            name='6204轴承',
            spec='标准',
            unit_id=unit.id,
            category_id=cat.id,
            stock=0,
            price=12.5,
            status='active',
        )
        wms.db.session.add(mat)

        user = wms.User(
            username='wh_ret_tester',
            password_hash=generate_password_hash('TestPass123!'),
            role='warehouse',
            status='normal',
            must_change_password=False,
        )
        wms.db.session.add(user)
        wms.db.session.flush()

        from services.warehouse_stock_service import apply_stock_delta
        ok, msg = apply_stock_delta(
            mat, 10.0,
            transaction_type='in',
            reference_type='opening_stock',
            reference_id=0,
            remark='测试期初',
            warehouse='A仓库',
            operator_id=user.id,
        )
        assert ok, msg
        wms.db.session.commit()

        api_client = wms.app.test_client()
        login_resp = api_client.post('/api/login', json={'username': user.username, 'password': 'TestPass123!'})
        assert login_resp.status_code == 200, login_resp.get_data(as_text=True)
        token_str = login_resp.get_json()['data']['token']

        yield {
            'wms': wms,
            'headers': {'Authorization': f'Bearer {token_str}'},
            'warehouse_a': 'WH-A',
            'warehouse_b': 'WH-B',
            'wh_a_obj': wh_a,
            'wh_b_obj': wh_b,
            'dept_id': dept_prod.id,
            'emp_id': emp_zhang.id,
            'supplier_id': supplier.id,
            'material_id': mat.id,
            'username': user.username,
        }


def test_mobile_inbound_other_in_production_return_end_to_end(inbound_scene):
    """手机端选择「其他入库（生产退料）」：OI单号、忽略供应商、部门/员工自动拼入备注并正确入账目标仓。"""
    wms = inbound_scene['wms']
    client = wms.app.test_client()
    resp = client.post(
        '/api/inbound',
        headers={**inbound_scene['headers'], 'X-Idempotency-Key': 'ret-other-001'},
        json={
            'business_type': '其他入库',
            'warehouse_code': inbound_scene['warehouse_b'],
            'purpose': '生产退料',
            # 即使客户端误传 supplier_id，其他入库也不应落入 supplier_id
            'supplier_id': inbound_scene['supplier_id'],
            'department_id': inbound_scene['dept_id'],
            'employee_id': inbound_scene['emp_id'],
            'remark': '产线多余料退回',
            'lines': [{'material_code': 'M-RET-001', 'quantity': 4}],
        },
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body['status'] == 'success'
    data = body['data']
    assert data['order_no'].startswith('OI')
    assert data['business_type'] == '其他入库'
    assert data['purpose'] == '生产退料'

    order = wms.db.session.get(wms.InOrder, data['id'])
    assert order is not None
    assert order.business_type == '其他入库'
    assert order.warehouse == 'B仓库'
    assert order.supplier_id is None
    assert order.customer_id is None
    assert order.purpose == '生产退料'
    assert '退料部门：装配车间' in (order.remark or '')
    assert '退料人：张三' in (order.remark or '')
    assert '产线多余料退回' in (order.remark or '')

    # R2 多仓校验：只增加 B 仓库，不影响 A 仓库
    wh_b_obj = wms.Warehouse.query.filter_by(code='WH-B').first()
    wh_a_obj = wms.Warehouse.query.filter_by(code='WH-A').first()
    wh_b_stock = wms.get_warehouse_stock_quantities(wh_b_obj).get(inbound_scene['material_id'], 0)
    wh_a_stock = wms.get_warehouse_stock_quantities(wh_a_obj).get(inbound_scene['material_id'], 0)
    assert float(wh_b_stock) == 4.0
    assert float(wh_a_stock) == 10.0

    # 电脑端 /other_in_order（按单据所在仓库筛选）列表与详情页均可见该单据与退料信息
    web_client = wms.app.test_client()
    login_resp = web_client.post(
        '/login',
        data={'username': inbound_scene['username'], 'password': 'TestPass123!'},
        follow_redirects=False,
    )
    assert login_resp.status_code in (200, 302)
    pc_list = web_client.get('/other_in_order?warehouse=WH-B')
    assert pc_list.status_code == 200
    list_html = pc_list.get_data(as_text=True)
    assert data['order_no'] in list_html
    assert '生产退料' in list_html

    pc_detail = web_client.get(f"/in_order/{data['id']}")
    assert pc_detail.status_code == 200
    detail_html = pc_detail.get_data(as_text=True)
    assert '退料部门：装配车间' in detail_html
    assert '退料人：张三' in detail_html
    assert '产线多余料退回' in detail_html


def test_mobile_inbound_other_in_auto_fills_employee_department_and_validates_ids(inbound_scene):
    """仅传 employee_id 自动补齐其所属部门；无效 department_id / employee_id 硬拒 400。"""
    wms = inbound_scene['wms']
    client = wms.app.test_client()

    ok_resp = client.post(
        '/api/inbound',
        headers={**inbound_scene['headers'], 'X-Idempotency-Key': 'ret-other-emp-only'},
        json={
            'business_type': '生产退料',
            'warehouse_code': inbound_scene['warehouse_a'],
            'employee_id': inbound_scene['emp_id'],
            'lines': [{'material_code': 'M-RET-001', 'quantity': 2}],
        },
    )
    assert ok_resp.status_code == 200, ok_resp.get_data(as_text=True)
    order = wms.db.session.get(wms.InOrder, ok_resp.get_json()['data']['id'])
    assert order.order_no.startswith('OI')
    assert order.business_type == '其他入库'
    assert order.purpose == '生产退料'
    assert '退料部门：装配车间' in (order.remark or '')
    assert '退料人：张三' in (order.remark or '')

    bad_dept = client.post(
        '/api/inbound',
        headers={**inbound_scene['headers'], 'X-Idempotency-Key': 'ret-bad-dept'},
        json={
            'business_type': '其他入库',
            'warehouse_code': inbound_scene['warehouse_a'],
            'department_id': 999999,
            'lines': [{'material_code': 'M-RET-001', 'quantity': 1}],
        },
    )
    assert bad_dept.status_code == 400
    assert '退料部门' in bad_dept.get_json().get('msg', '')

    bad_emp = client.post(
        '/api/inbound',
        headers={**inbound_scene['headers'], 'X-Idempotency-Key': 'ret-bad-emp'},
        json={
            'business_type': '其他入库',
            'warehouse_code': inbound_scene['warehouse_a'],
            'employee_id': 999999,
            'lines': [{'material_code': 'M-RET-001', 'quantity': 1}],
        },
    )
    assert bad_emp.status_code == 400
    assert '退料人' in bad_emp.get_json().get('msg', '')


def test_mobile_inbound_purchase_keeps_in_prefix_and_blocks_sales_return(inbound_scene):
    """采购入库保持 IN 前缀与供应商关联；销售退货入库被严格拒绝。"""
    wms = inbound_scene['wms']
    client = wms.app.test_client()

    po_resp = client.post(
        '/api/inbound',
        headers={**inbound_scene['headers'], 'X-Idempotency-Key': 'po-in-001'},
        json={
            'business_type': '采购入库',
            'warehouse_code': inbound_scene['warehouse_a'],
            'supplier_id': inbound_scene['supplier_id'],
            'remark': '送货单 SH-001',
            'lines': [{'material_code': 'M-RET-001', 'quantity': 3}],
        },
    )
    assert po_resp.status_code == 200, po_resp.get_data(as_text=True)
    po_data = po_resp.get_json()['data']
    assert po_data['order_no'].startswith('IN')
    po_order = wms.db.session.get(wms.InOrder, po_data['id'])
    assert po_order.supplier_id == inbound_scene['supplier_id']
    assert po_order.purpose == 'Android扫码入库'
    assert po_order.remark == '送货单 SH-001'

    sr_resp = client.post(
        '/api/inbound',
        headers={**inbound_scene['headers'], 'X-Idempotency-Key': 'sr-block-001'},
        json={
            'business_type': '销售退货入库',
            'warehouse_code': inbound_scene['warehouse_a'],
            'lines': [{'material_code': 'M-RET-001', 'quantity': 1}],
        },
    )
    assert sr_resp.status_code == 400
    assert '销售退货' in sr_resp.get_json().get('msg', '')
