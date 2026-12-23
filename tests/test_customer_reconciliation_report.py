# -*- coding: utf-8 -*-
"""客户往来对账报表服务（app/services/customer_reconciliation_report.py）多仓、红字冲减与脱敏契约测试。"""
from __future__ import annotations

import io
from datetime import date

from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

import app as m
from services.customer_reconciliation_report import (
    _append_customer_statement_row,
    _build_customer_reconciliation_report,
    _customer_statement_rows,
)


def test_customer_reconciliation_multi_warehouse_return_and_price_mask(monkeypatch):
    assert m._append_customer_statement_row is _append_customer_statement_row
    monkeypatch.setitem(m.app.config, 'TESTING', True)
    monkeypatch.setitem(m.app.config, 'WTF_CSRF_ENABLED', False)
    with m.app.app_context():
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()
        wh_a = m.Warehouse(code='WH-A', name='成品A仓', status='active', is_default=True)
        wh_b = m.Warehouse(code='WH-B', name='退货B仓', status='active')
        unit = m.Unit(code='SET', name='套')
        cust = m.Customer(code='CUS-01', name='宏达机电')
        user = m.User(
            username='cust_fin',
            password_hash=generate_password_hash('Pass1234!'),
            role='finance',
            must_change_password=False,
        )
        m.db.session.add_all([wh_a, wh_b, unit, cust, user])
        m.db.session.flush()
        mat = m.Material(code='C-M01', name='控制柜', spec='标准型', unit_id=unit.id, price=100.0, stock=0)
        so = m.SalesOrder(
            order_no='SO-C01',
            date=date(2026, 12, 1),
            status='confirmed',
            warehouse='成品A仓',
            warehouse_id=wh_a.id,
            customer_id=cust.id,
            contract_no='HT-C01',
            currency='CNY',
        )
        m.db.session.add_all([mat, so])
        m.db.session.flush()
        so_item = m.SalesOrderItem(
            sales_order_id=so.id,
            material_id=mat.id,
            quantity=5.0,
            shipped_quantity=5.0,
            price=113.0,
            tax_rate=0.13,
            contract_no='HT-C01',
        )
        m.db.session.add(so_item)
        m.db.session.flush()

        out_order = m.OutOrder(
            order_no='OUT-C01',
            date=date(2026, 12, 5),
            warehouse='成品A仓',
            status='completed',
            business_type='销售出库',
            source_sales_order_id=so.id,
            customer='宏达机电',
            contract_no='HT-C01',
        )
        m.db.session.add(out_order)
        m.db.session.flush()
        out_item = m.OutOrderItem(
            out_order_id=out_order.id,
            material_id=mat.id,
            quantity=5.0,
            price=113.0,
            amount=565.0,
            source_sales_order_item_id=so_item.id,
            contract_no='HT-C01',
        )
        m.db.session.add(out_item)
        m.db.session.flush()

        ret_order = m.InOrder(
            order_no='RET-C01',
            date=date(2026, 12, 8),
            warehouse='退货B仓',
            business_type='销售退货入库',
            status='completed',
            customer_id=cust.id,
            source_sales_order_id=so.id,
            contract_no='HT-C01',
        )
        m.db.session.add(ret_order)
        m.db.session.flush()
        ret_item = m.InOrderItem(
            in_order_id=ret_order.id,
            material_id=mat.id,
            quantity=1.0,
            price=113.0,
            amount=113.0,
            source_sales_order_item_id=so_item.id,
            contract_no='HT-C01',
        )
        m.db.session.add(ret_item)
        m.db.session.flush()
        m.db.session.add(
            m.DocumentPushLine(
                source_document_type='sales_out',
                source_document_id=out_order.id,
                source_document_no=out_order.order_no,
                source_item_id=out_item.id,
                target_document_type='sales_return',
                target_document_id=ret_order.id,
                target_document_no=ret_order.order_no,
                target_item_id=ret_item.id,
                pushed_quantity=1.0,
                created_by=user.id,
                request_id='cust-rec-1',
                status='active',
            )
        )
        m.db.session.add(m.SystemSetting(key='price_dimension_enabled', value='1'))
        m.db.session.commit()
        wh_a_id, wh_b_id, cust_id = wh_a.id, wh_b.id, cust.id

        assert _customer_statement_rows({}) == []
        a_rows = _customer_statement_rows({'warehouse_id': wh_a_id, 'customer_id': cust_id})
        assert [r['order_no'] for r in a_rows] == ['OUT-C01']
        assert a_rows[0]['untaxed_amount'] == 500.0 and a_rows[0]['tax_amount'] == 65.0

        b_rows = _customer_statement_rows({'warehouse_id': wh_b_id, 'customer_id': cust_id})
        assert [r['order_no'] for r in b_rows] == ['RET-C01']
        assert b_rows[0]['quantity'] == -1.0 and b_rows[0]['amount'] == -113.0

        _, all_rows, summary = _build_customer_reconciliation_report(
            {'all_warehouses': True, 'customer_id': cust_id, 'include_prices': True}
        )
        assert len(all_rows) == 2
        assert summary['quantity'] == 4.0 and summary['amount'] == 452.0

        cols_masked, rows_masked, sum_masked = _build_customer_reconciliation_report(
            {'all_warehouses': True, 'customer_id': cust_id, 'include_prices': False}
        )
        assert not any(c.get('type') == 'money' for c in cols_masked)
        assert 'amount' not in rows_masked[0] and 'amount' not in sum_masked

    client = m.app.test_client()
    assert client.post('/login', data={'username': 'cust_fin', 'password': 'Pass1234!'}).status_code == 302
    api_resp = client.get(f'/report/api/customer_reconciliation?warehouse_id=0&customer_id={cust_id}')
    assert api_resp.status_code == 200
    payload = api_resp.get_json()
    assert payload['total'] == 2 and payload['summary']['amount'] == 452.0

    xl_resp = client.get(f'/report/api/customer_reconciliation?warehouse_id=0&customer_id={cust_id}&export=excel')
    assert xl_resp.status_code == 200
    xl_rows = list(load_workbook(io.BytesIO(xl_resp.data)).active.iter_rows(values_only=True))
    assert len(xl_rows) == 3  # 1 表头 + 2 明细
