# -*- coding: utf-8 -*-
"""委外加工费对账报表服务（app/services/subcontract_fee_report.py）多仓隔离、取消单过滤与价格脱敏测试。"""
from __future__ import annotations

import io
from datetime import date

from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

import app as m
from services.subcontract_fee_report import (
    _build_subcontract_fee_reconciliation_report,
    _subcontract_fee_rows,
)


def test_subcontract_fee_report_multi_warehouse_cancelled_filter_and_price_mask(monkeypatch):
    monkeypatch.setitem(m.app.config, 'TESTING', True)
    monkeypatch.setitem(m.app.config, 'WTF_CSRF_ENABLED', False)
    with m.app.app_context():
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()

        wh_a = m.Warehouse(code='WH-SFA', name='委外A仓', status='active', is_default=True)
        wh_b = m.Warehouse(code='WH-SFB', name='委外B仓', status='active')
        unit = m.Unit(code='PCS', name='件')
        sup1 = m.Supplier(code='SUP-SF1', name='鼎鑫电镀厂')
        sup2 = m.Supplier(code='SUP-SF2', name='凯达热处理')
        user = m.User(
            username='sf_fin',
            password_hash=generate_password_hash('Pass1234!'),
            role='finance',
            must_change_password=False,
        )
        m.db.session.add_all([wh_a, wh_b, unit, sup1, sup2, user])
        m.db.session.flush()

        mat = m.Material(code='SF-M01', name='主轴套筒', spec='Φ60', unit_id=unit.id, price=100.0, stock=0)
        m.db.session.add(mat)
        m.db.session.flush()

        # 1. 有效委外单 + A仓已完成委外收货（计入）+ A仓草稿委外收货（不计入）
        sc_ok = m.SubcontractOrder(
            order_no='SC-SF-01',
            warehouse='委外A仓',
            supplier_id=sup1.id,
            status='in_progress',
            date=date(2026, 12, 1),
        )
        # 2. 已取消委外单下的历史收货记录（应被排除）
        sc_cancel = m.SubcontractOrder(
            order_no='SC-SF-CANCEL',
            warehouse='委外A仓',
            supplier_id=sup1.id,
            status='cancelled',
            date=date(2026, 12, 1),
        )
        # 3. B仓有效委外单（验证多仓隔离）
        sc_b = m.SubcontractOrder(
            order_no='SC-SF-B1',
            warehouse='委外B仓',
            supplier_id=sup2.id,
            status='completed',
            date=date(2026, 12, 2),
        )
        m.db.session.add_all([sc_ok, sc_cancel, sc_b])
        m.db.session.flush()

        rec_a_ok = m.SubcontractReceive(
            receive_no='SREC-A01',
            subcontract_order_id=sc_ok.id,
            supplier_id=sup1.id,
            warehouse='委外A仓',
            status='completed',
            date=date(2026, 12, 5),
        )
        rec_a_draft = m.SubcontractReceive(
            receive_no='SREC-A-DRAFT',
            subcontract_order_id=sc_ok.id,
            supplier_id=sup1.id,
            warehouse='委外A仓',
            status='pending',
            date=date(2026, 12, 5),
        )
        rec_a_cancelled_parent = m.SubcontractReceive(
            receive_no='SREC-A-CANCEL',
            subcontract_order_id=sc_cancel.id,
            supplier_id=sup1.id,
            warehouse='委外A仓',
            status='completed',
            date=date(2026, 12, 5),
        )
        rec_b_ok = m.SubcontractReceive(
            receive_no='SREC-B01',
            subcontract_order_id=sc_b.id,
            supplier_id=sup2.id,
            warehouse='委外B仓',
            status='completed',
            date=date(2026, 12, 6),
        )
        m.db.session.add_all([rec_a_ok, rec_a_draft, rec_a_cancelled_parent, rec_b_ok])
        m.db.session.flush()

        m.db.session.add_all([
            m.SubcontractReceiveItem(
                receive_id=rec_a_ok.id,
                material_id=mat.id,
                unit_id=unit.id,
                quantity=20.0,
                scrap_quantity=1.0,
                price=12.5,
                amount=250.0,
                remark='镀硬铬合格',
            ),
            m.SubcontractReceiveItem(
                receive_id=rec_a_draft.id,
                material_id=mat.id,
                unit_id=unit.id,
                quantity=10.0,
                price=12.5,
                amount=125.0,
            ),
            m.SubcontractReceiveItem(
                receive_id=rec_a_cancelled_parent.id,
                material_id=mat.id,
                unit_id=unit.id,
                quantity=8.0,
                price=12.5,
                amount=100.0,
            ),
            m.SubcontractReceiveItem(
                receive_id=rec_b_ok.id,
                material_id=mat.id,
                unit_id=unit.id,
                quantity=15.0,
                scrap_quantity=0.0,
                price=10.0,
                amount=150.0,
                remark='调质处理',
            ),
        ])
        m.db.session.add(m.SystemSetting(key='price_dimension_enabled', value='1'))
        m.db.session.commit()
        wh_a_id, wh_b_id = wh_a.id, wh_b.id

        # 未选仓库且未传 all_warehouses -> 空
        assert _subcontract_fee_rows({}) == []

        # A 仓仅返回 SREC-A01（排除草稿与 cancelled 父单）
        a_rows = _subcontract_fee_rows({'warehouse_id': wh_a_id})
        assert [r['receive_no'] for r in a_rows] == ['SREC-A01']
        assert a_rows[0]['supplier'] == '鼎鑫电镀厂'
        assert a_rows[0]['quantity'] == 20.0 and a_rows[0]['scrap_quantity'] == 1.0
        assert a_rows[0]['amount'] == 250.0

        # B 仓仅返回 SREC-B01
        b_rows = _subcontract_fee_rows({'warehouse_id': wh_b_id})
        assert [r['receive_no'] for r in b_rows] == ['SREC-B01']

        # 全仓汇总 = 明细之和
        cols, all_rows, summary = _build_subcontract_fee_reconciliation_report(
            {'all_warehouses': True, 'include_prices': True}
        )
        assert len(all_rows) == 2
        assert summary['quantity'] == 35.0
        assert summary['amount'] == 400.0

        # 价格脱敏
        cols_masked, rows_masked, sum_masked = _build_subcontract_fee_reconciliation_report(
            {'all_warehouses': True, 'include_prices': False}
        )
        assert not any(c.get('type') == 'money' for c in cols_masked)
        assert 'price' not in rows_masked[0] and 'amount' not in rows_masked[0]
        assert 'amount' not in sum_masked

    client = m.app.test_client()
    assert client.post('/login', data={'username': 'sf_fin', 'password': 'Pass1234!'}).status_code == 302
    api_resp = client.get(f'/report/api/subcontract_fee_reconciliation?warehouse_id={wh_a_id}')
    assert api_resp.status_code == 200
    assert api_resp.get_json()['total'] == 1

    xl_resp = client.get('/report/api/subcontract_fee_reconciliation?warehouse_id=0&export=excel')
    assert xl_resp.status_code == 200
    xl_rows = list(load_workbook(io.BytesIO(xl_resp.data)).active.iter_rows(values_only=True))
    assert len(xl_rows) == 3  # 1 表头 + 2 明细
