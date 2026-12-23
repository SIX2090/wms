# -*- coding: utf-8 -*-
"""供应商往来对账与实际采购入库汇总服务（app/services/supplier_reconciliation_report.py）多仓、退货冲减与脱敏测试。"""
from __future__ import annotations

import io
from datetime import date

from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

import app as m
from services.supplier_reconciliation_report import (
    _build_actual_purchase_in_by_material_report,
    _build_actual_purchase_in_by_supplier_report,
    _build_actual_purchase_in_report,
    _build_supplier_reconciliation_report,
    _purchase_statement_lines,
)


def test_supplier_reconciliation_and_actual_purchase_in_multi_warehouse(monkeypatch):
    monkeypatch.setitem(m.app.config, 'TESTING', True)
    monkeypatch.setitem(m.app.config, 'WTF_CSRF_ENABLED', False)
    with m.app.app_context():
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()
        wh_a = m.Warehouse(code='WH-PA', name='原料A仓', status='active', is_default=True)
        wh_b = m.Warehouse(code='WH-PB', name='原料B仓', status='active')
        unit = m.Unit(code='PCS', name='个')
        sup = m.Supplier(code='SUP-01', name='鑫达轴承')
        user = m.User(
            username='sup_fin',
            password_hash=generate_password_hash('Pass1234!'),
            role='finance',
            must_change_password=False,
        )
        m.db.session.add_all([wh_a, wh_b, unit, sup, user])
        m.db.session.flush()
        mat = m.Material(code='P-M01', name='深沟球轴承', spec='6204', unit_id=unit.id, price=15.0, stock=0)
        po = m.PurchaseOrder(order_no='PO-S01', supplier_id=sup.id, date=date(2026, 12, 1), status='completed')
        m.db.session.add_all([mat, po])
        m.db.session.flush()
        po_item = m.PurchaseOrderItem(
            purchase_order_id=po.id,
            material_id=mat.id,
            quantity=10.0,
            price=15.0,
            amount=150.0,
        )
        m.db.session.add(po_item)
        m.db.session.flush()

        in_a = m.InOrder(
            order_no='IN-S01',
            warehouse='原料A仓',
            business_type='采购入库',
            status='completed',
            date=date(2026, 12, 3),
            supplier_id=sup.id,
            source_purchase_order_id=po.id,
        )
        in_gift = m.InOrder(
            order_no='IN-S02',
            warehouse='原料B仓',
            business_type='采购入库',
            status='completed',
            date=date(2026, 12, 4),
            supplier_id=sup.id,
        )
        m.db.session.add_all([in_a, in_gift])
        m.db.session.flush()
        in_a_item = m.InOrderItem(
            in_order_id=in_a.id,
            material_id=mat.id,
            quantity=10.0,
            price=15.0,
            amount=150.0,
            source_purchase_order_item_id=po_item.id,
        )
        in_gift_item = m.InOrderItem(
            in_order_id=in_gift.id,
            material_id=mat.id,
            quantity=2.0,
            price=0.0,
            amount=0.0,
        )
        m.db.session.add_all([in_a_item, in_gift_item])
        m.db.session.flush()

        ret_a = m.OutOrder(
            order_no='PRET-S01',
            warehouse='原料A仓',
            business_type='采购退货出库',
            status='completed',
            date=date(2026, 12, 6),
            supplier_id=sup.id,
            source_in_order_id=in_a.id,
        )
        m.db.session.add(ret_a)
        m.db.session.flush()
        m.db.session.add(
            m.OutOrderItem(
                out_order_id=ret_a.id,
                material_id=mat.id,
                quantity=2.0,
                price=15.0,
                amount=30.0,
                source_in_order_item_id=in_a_item.id,
            )
        )
        m.db.session.add(m.SystemSetting(key='price_dimension_enabled', value='1'))
        m.db.session.commit()
        wh_a_id, wh_b_id, sup_id = wh_a.id, wh_b.id, sup.id

        assert _purchase_statement_lines({}) == []
        a_lines = _purchase_statement_lines({'warehouse_id': wh_a_id, 'supplier_id': sup_id})
        assert [x['order_no'] for x in a_lines] == ['IN-S01', 'PRET-S01']
        b_lines = _purchase_statement_lines({'warehouse_id': wh_b_id, 'supplier_id': sup_id})
        assert [x['order_no'] for x in b_lines] == ['IN-S02']

        _, rec_rows, rec_sum = _build_supplier_reconciliation_report(
            {'warehouse_id': wh_a_id, 'supplier_id': sup_id, 'include_prices': True}
        )
        assert rec_sum['quantity'] == 8.0 and rec_sum['amount'] == 120.0
        assert rec_rows[1]['quantity'] == -2.0 and rec_rows[1]['amount'] == -30.0

        _, sup_rows, sup_sum = _build_actual_purchase_in_by_supplier_report(
            {'all_warehouses': True, 'supplier_id': sup_id, 'include_prices': True}
        )
        assert len(sup_rows) == 1
        assert sup_rows[0]['received_quantity'] == 12.0
        assert sup_rows[0]['returned_quantity'] == 2.0
        assert sup_rows[0]['net_quantity'] == 10.0
        assert sup_rows[0]['zero_price_quantity'] == 2.0
        assert sup_rows[0]['avg_price'] == 15.0
        assert sup_sum['amount'] == 120.0

        _, mat_rows, _ = _build_actual_purchase_in_by_material_report(
            {'all_warehouses': True, 'supplier_id': sup_id, 'include_prices': True}
        )
        assert len(mat_rows) == 1 and mat_rows[0]['net_quantity'] == 10.0

        cols_masked, rows_masked, sum_masked = _build_actual_purchase_in_report(
            {'all_warehouses': True, 'supplier_id': sup_id, 'include_prices': False}, 'supplier'
        )
        assert not any(c.get('type') == 'money' for c in cols_masked)
        assert 'net_amount' not in rows_masked[0] and 'amount' not in sum_masked

    client = m.app.test_client()
    assert client.post('/login', data={'username': 'sup_fin', 'password': 'Pass1234!'}).status_code == 302
    api_resp = client.get(f'/report/api/supplier_reconciliation?warehouse_id={wh_a_id}&supplier_id={sup_id}')
    assert api_resp.status_code == 200 and api_resp.get_json()['summary']['amount'] == 120.0

    xl_resp = client.get(
        f'/report/api/actual_purchase_in_by_supplier?warehouse_id=0&supplier_id={sup_id}&export=excel'
    )
    assert xl_resp.status_code == 200
    xl_rows = list(load_workbook(io.BytesIO(xl_resp.data)).active.iter_rows(values_only=True))
    assert len(xl_rows) == 2
