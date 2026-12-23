# -*- coding: utf-8 -*-
"""全口径出库明细报表服务（app/services/all_outbound_report.py）四套单据聚合、多仓隔离与价格脱敏测试。"""
from __future__ import annotations

import io
from datetime import date

from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

import app as m
from services.all_outbound_report import (
    _all_outbound_rows,
    _append_all_outbound_row,
    _build_all_outbound_detail_report,
)


def test_all_outbound_four_sources_multi_warehouse_and_price_mask(monkeypatch):
    assert m._append_all_outbound_row is _append_all_outbound_row
    monkeypatch.setitem(m.app.config, 'TESTING', True)
    monkeypatch.setitem(m.app.config, 'WTF_CSRF_ENABLED', False)
    with m.app.app_context():
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()
        wh_a = m.Warehouse(code='WH-OA', name='出库A仓', status='active', is_default=True)
        wh_b = m.Warehouse(code='WH-OB', name='出库B仓', status='active')
        unit = m.Unit(code='PCS', name='件')
        dept = m.Department(code='D01', name='装配车间')
        sup = m.Supplier(code='SUP-OB', name='精工外协')
        user = m.User(
            username='out_fin',
            password_hash=generate_password_hash('Pass1234!'),
            role='finance',
            must_change_password=False,
        )
        m.db.session.add_all([wh_a, wh_b, unit, dept, sup, user])
        m.db.session.flush()
        mat = m.Material(code='O-M01', name='联轴器', spec='D40', unit_id=unit.id, price=20.0, stock=0)
        m.db.session.add(mat)
        m.db.session.flush()

        # 1. 普通领料出库（A仓 completed + 草稿 pending 不计入）
        out_ok = m.OutOrder(
            order_no='OUT-A01',
            warehouse='出库A仓',
            business_type='领料单',
            department_id=dept.id,
            status='completed',
            date=date(2026, 12, 1),
        )
        out_draft = m.OutOrder(
            order_no='OUT-DRAFT',
            warehouse='出库A仓',
            business_type='领料单',
            status='pending',
            date=date(2026, 12, 1),
        )
        m.db.session.add_all([out_ok, out_draft])
        m.db.session.flush()
        m.db.session.add_all([
            m.OutOrderItem(out_order_id=out_ok.id, material_id=mat.id, quantity=3.0, price=20.0, amount=60.0),
            m.OutOrderItem(out_order_id=out_draft.id, material_id=mat.id, quantity=9.0, price=20.0, amount=180.0),
        ])

        # 2. 工单领料（A仓）
        req = m.ProductionRequisition(
            req_no='REQ-A01',
            warehouse='出库A仓',
            picker='张工',
            status='completed',
            date=date(2026, 12, 2),
        )
        m.db.session.add(req)
        m.db.session.flush()
        m.db.session.add(
            m.ProductionRequisitionItem(requisition_id=req.id, material_id=mat.id, unit_id=unit.id, quantity=4.0)
        )

        # 3. 售后出库（A仓）
        aft = m.AfterSaleOutOrder(
            order_no='AFT-A01',
            warehouse='出库A仓',
            customer='华东客户',
            status='completed',
            date=date(2026, 12, 3),
        )
        m.db.session.add(aft)
        m.db.session.flush()
        m.db.session.add(
            m.AfterSaleOutOrderItem(
                after_sale_out_order_id=aft.id, material_id=mat.id, quantity=2.0, price=20.0, amount=40.0
            )
        )

        # 4. 委外发料（B仓，验证多仓隔离）
        sub = m.SubcontractIssue(
            issue_no='SUBI-B01',
            warehouse='出库B仓',
            supplier_id=sup.id,
            status='completed',
            date=date(2026, 12, 4),
        )
        m.db.session.add(sub)
        m.db.session.flush()
        m.db.session.add(
            m.SubcontractIssueItem(issue_id=sub.id, material_id=mat.id, unit_id=unit.id, quantity=5.0)
        )
        m.db.session.add(m.SystemSetting(key='price_dimension_enabled', value='1'))
        m.db.session.commit()
        wh_a_id, wh_b_id = wh_a.id, wh_b.id

        assert _all_outbound_rows({}) == []
        a_rows = _all_outbound_rows({'warehouse_id': wh_a_id})
        assert [r['order_no'] for r in a_rows] == ['AFT-A01', 'REQ-A01', 'OUT-A01']
        b_rows = _all_outbound_rows({'warehouse_id': wh_b_id})
        assert [r['order_no'] for r in b_rows] == ['SUBI-B01']

        only_req = _all_outbound_rows({'warehouse_id': wh_a_id, 'out_category': '工单领料'})
        assert [r['order_no'] for r in only_req] == ['REQ-A01']

        _, all_rows, summary = _build_all_outbound_detail_report({'all_warehouses': True, 'include_prices': True})
        assert len(all_rows) == 4
        assert summary['quantity'] == 14.0
        assert summary['amount'] == 100.0
        assert summary['unpriced_rows'] == 2

        cols_masked, rows_masked, sum_masked = _build_all_outbound_detail_report(
            {'all_warehouses': True, 'include_prices': False}
        )
        assert not any(c.get('type') == 'money' for c in cols_masked)
        assert 'amount' not in rows_masked[0] and 'amount' not in sum_masked

    client = m.app.test_client()
    assert client.post('/login', data={'username': 'out_fin', 'password': 'Pass1234!'}).status_code == 302
    api_resp = client.get(f'/report/api/all_outbound_detail?warehouse_id={wh_a_id}')
    assert api_resp.status_code == 200
    assert api_resp.get_json()['total'] == 3

    xl_resp = client.get('/report/api/all_outbound_detail?warehouse_id=0&export=excel')
    assert xl_resp.status_code == 200
    xl_rows = list(load_workbook(io.BytesIO(xl_resp.data)).active.iter_rows(values_only=True))
    assert len(xl_rows) == 5  # 1 表头 + 4 明细
