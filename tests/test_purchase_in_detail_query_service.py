# -*- coding: utf-8 -*-
"""采购入库明细查询与分页服务（app/services/purchase_in_detail_query.py）多仓隔离、退货净额与价格脱敏测试。"""
from __future__ import annotations

import io
from datetime import date

from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

import app as m
from services.purchase_in_detail_query import (
    _build_purchase_in_detail_report,
    _purchase_in_detail_columns,
    _sql_paged_purchase_in_detail_report,
)


def test_purchase_in_detail_query_service_multi_warehouse_return_and_price_mask(monkeypatch):
    assert m._purchase_in_detail_columns is _purchase_in_detail_columns
    monkeypatch.setitem(m.app.config, 'TESTING', True)
    monkeypatch.setitem(m.app.config, 'WTF_CSRF_ENABLED', False)
    with m.app.app_context():
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()

        wh_a = m.Warehouse(code='WH-PIDA', name='采入A仓', status='active', is_default=True)
        wh_b = m.Warehouse(code='WH-PIDB', name='采入B仓', status='active')
        unit = m.Unit(code='PCS', name='件')
        sup = m.Supplier(code='SUP-PID1', name='恒信轴承')
        user = m.User(
            username='pid_fin',
            password_hash=generate_password_hash('Pass1234!'),
            role='finance',
            must_change_password=False,
        )
        m.db.session.add_all([wh_a, wh_b, unit, sup, user])
        m.db.session.flush()

        mat = m.Material(code='PID-M01', name='圆柱滚子轴承', spec='NU206', unit_id=unit.id, price=30.0, stock=0)
        m.db.session.add(mat)
        m.db.session.flush()

        po = m.PurchaseOrder(
            order_no='PO-PID-01',
            supplier_id=sup.id,
            status='confirmed',
            date=date(2026, 12, 1),
        )
        m.db.session.add(po)
        m.db.session.flush()
        poi = m.PurchaseOrderItem(
            purchase_order_id=po.id,
            material_id=mat.id,
            quantity=50.0,
            price=30.0,
            amount=1500.0,
        )
        m.db.session.add(poi)
        m.db.session.flush()

        # A 仓关联采购单入库 50 件 + 采购退货出库 5 件（净入库 45 件，净金额 1350）
        pin_a = m.InOrder(
            order_no='IN-PID-A1',
            warehouse='采入A仓',
            business_type='采购入库',
            supplier_id=sup.id,
            source_purchase_order_id=po.id,
            operator_id=user.id,
            status='completed',
            date=date(2026, 12, 3),
        )
        # A 仓其他入库（不应混入采购入库明细表）
        other_in = m.InOrder(
            order_no='IN-OTHER-A1',
            warehouse='采入A仓',
            business_type='其他入库',
            status='completed',
            date=date(2026, 12, 3),
        )
        # B 仓手工无源采购入库 20 件（验证多仓隔离与 source_mode 过滤）
        pin_b = m.InOrder(
            order_no='IN-PID-B1',
            warehouse='采入B仓',
            business_type='采购入库',
            supplier_id=sup.id,
            status='completed',
            date=date(2026, 12, 4),
        )
        m.db.session.add_all([pin_a, other_in, pin_b])
        m.db.session.flush()

        pini_a = m.InOrderItem(
            in_order_id=pin_a.id,
            material_id=mat.id,
            source_purchase_order_item_id=poi.id,
            quantity=50.0,
            price=30.0,
            amount=1500.0,
        )
        other_item = m.InOrderItem(
            in_order_id=other_in.id,
            material_id=mat.id,
            quantity=99.0,
            price=30.0,
            amount=2970.0,
        )
        pini_b = m.InOrderItem(
            in_order_id=pin_b.id,
            material_id=mat.id,
            quantity=20.0,
            price=30.0,
            amount=600.0,
        )
        m.db.session.add_all([pini_a, other_item, pini_b])
        m.db.session.flush()

        pret = m.OutOrder(
            order_no='PRET-PID-A1',
            warehouse='采入A仓',
            business_type='采购退货出库',
            supplier_id=sup.id,
            source_in_order_id=pin_a.id,
            status='completed',
            date=date(2026, 12, 5),
        )
        m.db.session.add(pret)
        m.db.session.flush()
        m.db.session.add(
            m.OutOrderItem(
                out_order_id=pret.id,
                material_id=mat.id,
                source_in_order_item_id=pini_a.id,
                quantity=5.0,
                price=30.0,
                amount=150.0,
            )
        )
        m.db.session.add(m.SystemSetting(key='price_dimension_enabled', value='1'))
        m.db.session.commit()
        wh_a_id, wh_b_id = wh_a.id, wh_b.id

        # 未指定仓库且未显式 all_warehouses -> 空
        _, empty_rows, _, empty_total = _sql_paged_purchase_in_detail_report({})
        assert empty_rows == [] and empty_total == 0

        # A 仓仅返回 IN-PID-A1（不含其他入库），含退货扣减
        cols, a_rows, a_sum, a_total = _sql_paged_purchase_in_detail_report({'warehouse_id': wh_a_id})
        assert a_total == 1 and len(a_rows) == 1
        assert a_rows[0]['order_no'] == 'IN-PID-A1'
        assert a_rows[0]['source_purchase_order_no'] == 'PO-PID-01'
        assert a_rows[0]['quantity'] == 50.0
        assert a_rows[0]['returned_quantity'] == 5.0
        assert a_rows[0]['net_quantity'] == 45.0
        assert a_rows[0]['net_amount'] == 1350.0
        assert a_sum['net_quantity'] == 45.0 and a_sum['net_amount'] == 1350.0

        # B 仓仅返回手工采购入库 IN-PID-B1
        _, b_rows, _, b_total = _sql_paged_purchase_in_detail_report({'warehouse_id': wh_b_id})
        assert b_total == 1 and b_rows[0]['order_no'] == 'IN-PID-B1'

        # 全仓构建器 + source_mode 过滤 + 价格脱敏
        _, manual_rows, _ = _build_purchase_in_detail_report({'all_warehouses': True, 'source_mode': 'manual'})
        assert [r['order_no'] for r in manual_rows] == ['IN-PID-B1']

        cols_masked, rows_masked, sum_masked = _build_purchase_in_detail_report(
            {'warehouse_id': wh_a_id, 'include_prices': False}
        )
        assert not any(c.get('type') == 'money' for c in cols_masked)
        assert 'price' not in rows_masked[0] and 'net_amount' not in rows_masked[0]
        assert 'amount' not in sum_masked and 'net_amount' not in sum_masked

    client = m.app.test_client()
    assert client.post('/login', data={'username': 'pid_fin', 'password': 'Pass1234!'}).status_code == 302
    api_resp = client.get(f'/report/api/purchase_in_detail?warehouse_id={wh_a_id}')
    assert api_resp.status_code == 200
    assert api_resp.get_json()['total'] == 1

    xl_resp = client.get('/report/api/purchase_in_detail?warehouse_id=0&export=excel')
    assert xl_resp.status_code == 200
    xl_rows = list(load_workbook(io.BytesIO(xl_resp.data)).active.iter_rows(values_only=True))
    assert len(xl_rows) == 3  # 1 表头 + 2 明细
