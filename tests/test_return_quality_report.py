# -*- coding: utf-8 -*-
"""退货质量分析报表服务（app/services/return_quality_report.py）多仓隔离、采销方向过滤与价格脱敏测试。"""
from __future__ import annotations

import io
from datetime import date

from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

import app as m
from services.return_quality_report import _build_return_quality_analysis_report


def test_return_quality_purchase_sales_multi_warehouse_and_price_mask(monkeypatch):
    monkeypatch.setitem(m.app.config, 'TESTING', True)
    monkeypatch.setitem(m.app.config, 'WTF_CSRF_ENABLED', False)
    with m.app.app_context():
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()

        wh_a = m.Warehouse(code='WH-RQA', name='质检A仓', status='active', is_default=True)
        wh_b = m.Warehouse(code='WH-RQB', name='质检B仓', status='active')
        unit = m.Unit(code='PCS', name='件')
        sup = m.Supplier(code='SUP-RQ1', name='宏泰铸造')
        cust = m.Customer(code='CUS-RQ1', name='振华机械')
        user = m.User(
            username='rq_fin',
            password_hash=generate_password_hash('Pass1234!'),
            role='finance',
            must_change_password=False,
        )
        m.db.session.add_all([wh_a, wh_b, unit, sup, cust, user])
        m.db.session.flush()

        mat = m.Material(code='RQ-M01', name='法兰盘', spec='DN80', unit_id=unit.id, price=50.0, stock=0)
        m.db.session.add(mat)
        m.db.session.flush()

        # 1. A 仓采购入库 100 件 + 采购退货出库 10 件（退货率 10%）
        pin = m.InOrder(
            order_no='PIN-RQ-A1',
            warehouse='质检A仓',
            business_type='采购入库',
            supplier_id=sup.id,
            status='completed',
            date=date(2026, 12, 1),
        )
        m.db.session.add(pin)
        m.db.session.flush()
        m.db.session.add(
            m.InOrderItem(in_order_id=pin.id, material_id=mat.id, quantity=100.0, price=50.0, amount=5000.0)
        )

        pret = m.OutOrder(
            order_no='PRET-RQ-A1',
            warehouse='质检A仓',
            business_type='采购退货出库',
            supplier_id=sup.id,
            status='completed',
            date=date(2026, 12, 3),
        )
        m.db.session.add(pret)
        m.db.session.flush()
        m.db.session.add(
            m.OutOrderItem(
                out_order_id=pret.id,
                material_id=mat.id,
                quantity=10.0,
                price=50.0,
                amount=500.0,
                remark='砂眼缺陷',
            )
        )

        # 2. A 仓销售订单 + 销售出库 40 件 + 已关联原出库明细的销售退货入库 4 件（退货率 10%）
        so = m.SalesOrder(
            order_no='SO-RQ-A1',
            warehouse='质检A仓',
            warehouse_id=wh_a.id,
            customer_id=cust.id,
            contract_no='HT-RQ-01',
            currency='CNY',
            status='confirmed',
            date=date(2026, 12, 2),
        )
        m.db.session.add(so)
        m.db.session.flush()
        soi = m.SalesOrderItem(
            sales_order_id=so.id,
            material_id=mat.id,
            quantity=40.0,
            shipped_quantity=40.0,
            price=80.0,
            contract_no='HT-RQ-01',
        )
        m.db.session.add(soi)
        m.db.session.flush()

        sout = m.OutOrder(
            order_no='SOUT-RQ-A1',
            warehouse='质检A仓',
            business_type='销售出库',
            customer=cust.name,
            source_sales_order_id=so.id,
            status='completed',
            date=date(2026, 12, 4),
        )
        m.db.session.add(sout)
        m.db.session.flush()
        souti = m.OutOrderItem(
            out_order_id=sout.id,
            material_id=mat.id,
            quantity=40.0,
            price=80.0,
            amount=3200.0,
            source_sales_order_item_id=soi.id,
            contract_no='HT-RQ-01',
        )
        m.db.session.add(souti)
        m.db.session.flush()

        sret = m.InOrder(
            order_no='SRET-RQ-A1',
            warehouse='质检A仓',
            business_type='销售退货入库',
            customer_id=cust.id,
            source_sales_order_id=so.id,
            status='completed',
            date=date(2026, 12, 6),
        )
        m.db.session.add(sret)
        m.db.session.flush()
        sreti = m.InOrderItem(
            in_order_id=sret.id,
            material_id=mat.id,
            quantity=4.0,
            price=80.0,
            amount=320.0,
            source_sales_order_item_id=soi.id,
            contract_no='HT-RQ-01',
            remark='包装磕碰',
        )
        m.db.session.add(sreti)
        m.db.session.flush()
        m.db.session.add(
            m.DocumentPushLine(
                source_document_type='sales_out',
                source_document_id=sout.id,
                source_document_no=sout.order_no,
                source_item_id=souti.id,
                target_document_type='sales_return',
                target_document_id=sret.id,
                target_document_no=sret.order_no,
                target_item_id=sreti.id,
                pushed_quantity=4.0,
                created_by=user.id,
                request_id='rq-push-1',
                status='active',
            )
        )

        # 3. B 仓采购退货（用于验证多仓隔离）
        pret_b = m.OutOrder(
            order_no='PRET-RQ-B1',
            warehouse='质检B仓',
            business_type='采购退货出库',
            supplier_id=sup.id,
            status='completed',
            date=date(2026, 12, 5),
        )
        m.db.session.add(pret_b)
        m.db.session.flush()
        m.db.session.add(
            m.OutOrderItem(
                out_order_id=pret_b.id,
                material_id=mat.id,
                quantity=6.0,
                price=50.0,
                amount=300.0,
                remark='B仓退货',
            )
        )
        m.db.session.add(m.SystemSetting(key='price_dimension_enabled', value='1'))
        m.db.session.commit()
        wh_a_id, wh_b_id = wh_a.id, wh_b.id

        # 未选仓库且未显式全仓 -> 空结果
        _, empty_rows, empty_sum = _build_return_quality_analysis_report({})
        assert empty_rows == [] and empty_sum['count'] == 0

        # A 仓全方向：1 行采购退货 + 1 行销售退货
        cols, a_rows, a_sum = _build_return_quality_analysis_report({'warehouse_id': wh_a_id})
        assert len(a_rows) == 2
        by_dir = {r['direction']: r for r in a_rows}
        assert by_dir['purchase']['party'] == '宏泰铸造'
        assert by_dir['purchase']['return_quantity'] == 10.0
        assert by_dir['purchase']['return_rate_pct'] == 10.0
        assert '砂眼缺陷' in by_dir['purchase']['reason_summary']
        assert by_dir['sales']['party'] == '振华机械'
        assert by_dir['sales']['return_quantity'] == 4.0
        assert by_dir['sales']['return_rate_pct'] == 10.0
        assert '包装磕碰' in by_dir['sales']['reason_summary']
        assert a_sum['amount'] == 820.0

        # B 仓只看到 B 仓采购退货
        _, b_rows, _ = _build_return_quality_analysis_report({'warehouse_id': wh_b_id})
        assert len(b_rows) == 1 and b_rows[0]['return_quantity'] == 6.0

        # 方向过滤与价格脱敏
        cols_masked, p_rows, p_sum = _build_return_quality_analysis_report(
            {'warehouse_id': wh_a_id, 'return_direction': 'purchase', 'include_prices': False}
        )
        assert len(p_rows) == 1 and p_rows[0]['direction'] == 'purchase'
        assert all(c['field'] != 'return_amount' for c in cols_masked)
        assert 'amount' not in p_sum

    client = m.app.test_client()
    login_resp = client.post('/login', data={'username': 'rq_fin', 'password': 'Pass1234!'})
    assert login_resp.status_code in (200, 302)

    api_resp = client.get(f'/report/api/return_quality_analysis?warehouse_id={wh_a_id}')
    assert api_resp.status_code == 200
    payload = api_resp.get_json()
    assert payload['total'] == 2

    xlsx_resp = client.get(
        f'/report/api/return_quality_analysis?warehouse_id={wh_a_id}&export=excel'
    )
    assert xlsx_resp.status_code == 200
    ws = load_workbook(io.BytesIO(xlsx_resp.data)).active
    values = list(ws.iter_rows(values_only=True))
    assert len(values) == 3
    assert '退货金额' in values[0]
