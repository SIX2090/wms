# -*- coding: utf-8 -*-
"""出库/领料/其他出库明细报表服务（app/services/out_detail_report.py）类型隔离、多仓过滤与价格脱敏测试。"""
from __future__ import annotations

import io
from datetime import date

from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

import app as m
from services.out_detail_report import (
    _OUT_DETAIL_SORT_MAP,
    _build_other_out_detail_report,
    _build_out_detail_report,
    _build_requisition_detail_report,
    _collect_out_detail_rows,
    _sql_paged_other_out_detail_report,
    _sql_paged_out_detail_report,
    _sql_paged_requisition_detail_report,
)


def _filters(**overrides):
    base = {
        'start_date': None,
        'end_date': None,
        'warehouse_id': 0,
        'warehouse': '',
        'warehouse_code': '',
        'all_warehouses': False,
        'business_type': '',
        'material_code': '',
        'supplier_id': 0,
        'supplier': '',
        'customer': '',
        'department_id': 0,
        'picker': '',
        'status': '',
        'sort_field': '',
        'sort_order': 'asc',
        'page': 1,
        'page_size': 20,
        'hide_zero': False,
        'export': '',
        'include_prices': True,
    }
    base.update(overrides)
    return base


def test_out_detail_report_service_three_views_multi_warehouse_and_price_mask(monkeypatch):
    assert m._OUT_DETAIL_SORT_MAP is _OUT_DETAIL_SORT_MAP
    monkeypatch.setitem(m.app.config, 'TESTING', True)
    monkeypatch.setitem(m.app.config, 'WTF_CSRF_ENABLED', False)
    with m.app.app_context():
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()

        wh_a = m.Warehouse(code='WH-ODA', name='出库明细A仓', status='active', is_default=True)
        wh_b = m.Warehouse(code='WH-ODB', name='出库明细B仓', status='active')
        unit = m.Unit(code='PCS', name='个')
        dept = m.Department(code='D-OD1', name='机加车间')
        user = m.User(
            username='od_fin',
            password_hash=generate_password_hash('Pass1234!'),
            role='finance',
            must_change_password=False,
        )
        m.db.session.add_all([wh_a, wh_b, unit, dept, user])
        m.db.session.flush()

        mat = m.Material(code='OD-M01', name='定位销', spec='M6*20', unit_id=unit.id, price=5.0, stock=0)
        m.db.session.add(mat)
        m.db.session.flush()

        # 1. A 仓普通领料单
        req_a = m.OutOrder(
            order_no='OUT-REQ-A1',
            warehouse='出库明细A仓',
            business_type='领料单',
            department_id=dept.id,
            picker='李工',
            status='completed',
            date=date(2026, 12, 1),
        )
        # 2. A 仓其他出库单
        oth_a = m.OutOrder(
            order_no='OUT-OTH-A1',
            warehouse='出库明细A仓',
            business_type='其他出库',
            customer='研发样品组',
            status='completed',
            date=date(2026, 12, 2),
        )
        # 3. A 仓采购退货出库单（不应混入默认领料明细，仅显式 business_type='all' 或 '采购退货出库' 可见）
        pret_a = m.OutOrder(
            order_no='OUT-PRET-A1',
            warehouse='出库明细A仓',
            business_type='采购退货出库',
            status='completed',
            date=date(2026, 12, 3),
        )
        # 4. B 仓普通领料单（验证多仓隔离与显式全仓）
        req_b = m.OutOrder(
            order_no='OUT-REQ-B1',
            warehouse='出库明细B仓',
            business_type='领料单',
            department_id=dept.id,
            status='completed',
            date=date(2026, 12, 4),
        )
        m.db.session.add_all([req_a, oth_a, pret_a, req_b])
        m.db.session.flush()

        m.db.session.add_all([
            m.OutOrderItem(out_order_id=req_a.id, material_id=mat.id, quantity=10.0, price=5.0, amount=50.0),
            m.OutOrderItem(out_order_id=oth_a.id, material_id=mat.id, quantity=4.0, price=5.0, amount=20.0),
            m.OutOrderItem(out_order_id=pret_a.id, material_id=mat.id, quantity=2.0, price=5.0, amount=10.0),
            m.OutOrderItem(out_order_id=req_b.id, material_id=mat.id, quantity=6.0, price=5.0, amount=30.0),
        ])
        m.db.session.add(m.SystemSetting(key='price_dimension_enabled', value='1'))
        m.db.session.commit()
        wh_a_id, wh_b_id = wh_a.id, wh_b.id

        # 未指定仓库且未显式 all_warehouses -> 空
        assert _collect_out_detail_rows(_filters()) == []
        _, empty_rows, _, empty_total = _sql_paged_out_detail_report(_filters())
        assert empty_rows == [] and empty_total == 0

        # 领料明细（requisition_detail）：A 仓仅含 OUT-REQ-A1，B 仓仅含 OUT-REQ-B1，全仓含 2 条
        _, req_a_rows, req_a_sum, req_a_total = _sql_paged_requisition_detail_report(
            _filters(warehouse_id=wh_a_id, business_type='其他出库')
        )
        assert req_a_total == 1 and [r['order_no'] for r in req_a_rows] == ['OUT-REQ-A1']
        assert req_a_sum['quantity'] == 10.0 and req_a_sum['amount'] == 50.0

        _, req_b_rows, _, _ = _sql_paged_requisition_detail_report(_filters(warehouse_id=wh_b_id))
        assert [r['order_no'] for r in req_b_rows] == ['OUT-REQ-B1']

        _, req_all_rows, req_all_sum = _build_requisition_detail_report(_filters(all_warehouses=True))
        assert len(req_all_rows) == 2 and req_all_sum['quantity'] == 16.0

        # 其他出库明细（other_out_detail）：A 仓仅含 OUT-OTH-A1
        _, oth_rows, oth_sum, oth_total = _sql_paged_other_out_detail_report(_filters(warehouse_id=wh_a_id))
        assert oth_total == 1 and [r['order_no'] for r in oth_rows] == ['OUT-OTH-A1']
        assert oth_sum['amount'] == 20.0
        assert len(_build_other_out_detail_report(_filters(warehouse_id=wh_a_id))[1]) == 1

        # 全部类型出库明细（business_type='all'）：A 仓 3 条，含退货净额冲减
        _, all_a_rows, all_a_sum = _build_out_detail_report(
            _filters(warehouse_id=wh_a_id, business_type='all')
        )
        assert len(all_a_rows) == 3
        assert all_a_sum['has_returns'] is True
        assert all_a_sum['net_quantity'] == 12.0  # 10 + 4 - 2

        # 价格脱敏
        cols_masked, rows_masked, sum_masked = _build_out_detail_report(
            _filters(warehouse_id=wh_a_id, business_type='all', include_prices=False)
        )
        assert not any(c.get('type') == 'money' for c in cols_masked)
        assert 'price' not in rows_masked[0] and 'amount' not in rows_masked[0]
        assert 'amount' not in sum_masked and 'net_amount' not in sum_masked
        assert all('amount' not in bt for bt in sum_masked.get('by_business_type', ()))

    client = m.app.test_client()
    assert client.post('/login', data={'username': 'od_fin', 'password': 'Pass1234!'}).status_code == 302
    api_resp = client.get(f'/report/api/requisition_detail?warehouse_id={wh_a_id}')
    assert api_resp.status_code == 200
    assert api_resp.get_json()['total'] == 1

    xl_resp = client.get('/report/api/requisition_detail?warehouse_id=0&export=excel')
    assert xl_resp.status_code == 200
    xl_rows = list(load_workbook(io.BytesIO(xl_resp.data)).active.iter_rows(values_only=True))
    assert len(xl_rows) == 3
