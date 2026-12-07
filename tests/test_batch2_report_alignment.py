# -*- coding: utf-8 -*-
"""批次二报表口径收口回归测试：
1. G02：物料收发存汇总、仓库月报与库存台账对期间内期初建账/差额统一归入「期初」，三表期初/入库/出库/期末严格一致；
2. G01：工单领料反提交（revert_requisition）在三表及库存周转率中按原出库方向抵销，不虚增入库与发出量；
3. G03：入/出库明细报表导出 Excel 在非默认已过账状态下，文件名自动带 `_含草稿` / `_仅草稿` 标识。
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from services.stock_report_flow import is_opening_transaction, stock_report_flow


def test_is_opening_transaction():
    assert is_opening_transaction(SimpleNamespace(transaction_type='opening')) is True
    assert is_opening_transaction(SimpleNamespace(transaction_type='OPENING_STOCK')) is True
    assert is_opening_transaction(SimpleNamespace(transaction_type='in')) is False
    assert is_opening_transaction(SimpleNamespace(transaction_type=None)) is False


def test_stock_report_flow_requisition_reversal():
    # 可追溯工单领料反提交（+5）应抵减出库（incoming=0, outgoing=-5），且 incoming - outgoing == +5
    txn = SimpleNamespace(reference_type='requisition', transaction_type='revert_requisition', quantity=5)
    inc, out = stock_report_flow(txn, original_document_known=True)
    assert (inc, out) == (Decimal(0), Decimal(-5))
    assert inc - out == Decimal(5)

    # 无法追溯原单时按正负落账
    inc2, out2 = stock_report_flow(txn, original_document_known=False)
    assert (inc2, out2) == (Decimal(5), Decimal(0))


def test_three_reports_and_turnover_align_opening_and_requisition_reversal(bom_case):
    """期间内期初建账/负差额统一归期初；工单领料反提交按原出库方向抵销，四表数值完全一致。"""
    client, ids = bom_case
    from app import (InOrder, InOrderItem, Material, OpeningStock, OpeningStockDoc,
                     OutOrder, OutOrderItem, ProductionRequisition, StockTransaction,
                     Warehouse, db)

    wh = Warehouse(code='W-B2', name='批次二对账仓', status='active', is_default=True)
    db.session.add(wh)
    db.session.flush()
    mat = db.session.get(Material, ids['material'])
    user_id = ids['user']

    # 9 月底期初前普通入库 50
    pre_in = InOrder(order_no='IN-B2-PRE', date=date(2026, 9, 25), business_type='采购入库',
                     warehouse=wh.name, status='completed', operator_id=user_id, total_amount=250.0)
    db.session.add(pre_in)
    db.session.flush()
    db.session.add(InOrderItem(in_order_id=pre_in.id, material_id=mat.id, quantity=50.0, price=5.0, amount=250.0))
    db.session.add(StockTransaction(
        material_id=mat.id, warehouse_id=wh.id, location=wh.name,
        transaction_type='in', quantity=50.0, reference_type='in_order', reference_id=pre_in.id,
        operator_id=user_id, created_at=datetime(2026, 9, 25, 10),
    ))

    # 10 月期间内期初建账 +12 与期初修改负差额 -2（净期内期初 = +10，应统一归入期初，合计期初 = 60）
    os_doc = OpeningStockDoc(doc_no='QS-B2-001', date=date(2026, 10, 5), warehouse_id=wh.id, operator_id=user_id)
    db.session.add(os_doc)
    db.session.flush()
    os_line = OpeningStock(doc_id=os_doc.id, material_id=mat.id, warehouse_id=wh.id,
                           date=date(2026, 10, 5), quantity=10.0, price=5.0, amount=50.0, operator_id=user_id)
    db.session.add(os_line)
    db.session.flush()
    for qty, day in [(12.0, 5), (-2.0, 6)]:
        db.session.add(StockTransaction(
            material_id=mat.id, warehouse_id=wh.id, location=wh.name,
            transaction_type='opening', quantity=qty, reference_type='opening_stock', reference_id=os_line.id,
            operator_id=user_id, created_at=datetime(2026, 10, day, 9),
        ))

    # 10 月普通入库 +20、普通出库 -6
    cur_in = InOrder(order_no='IN-B2-CUR', date=date(2026, 10, 10), business_type='采购入库',
                     warehouse=wh.name, status='completed', operator_id=user_id, total_amount=100.0)
    cur_out = OutOrder(order_no='OUT-B2-CUR', date=date(2026, 10, 12), business_type='领料单',
                       warehouse=wh.name, status='completed', operator_id=user_id, total_amount=30.0)
    req = ProductionRequisition(req_no='REQ-B2-001', date=date(2026, 10, 15),
                                warehouse=wh.name, status='pending', operator_id=user_id)
    db.session.add_all([cur_in, cur_out, req])
    db.session.flush()
    db.session.add(InOrderItem(in_order_id=cur_in.id, material_id=mat.id, quantity=20.0, price=5.0, amount=100.0))
    db.session.add(OutOrderItem(out_order_id=cur_out.id, material_id=mat.id, quantity=6.0, price=5.0, amount=30.0))
    db.session.add_all([
        StockTransaction(material_id=mat.id, warehouse_id=wh.id, location=wh.name,
                         transaction_type='in', quantity=20.0, reference_type='in_order', reference_id=cur_in.id,
                         operator_id=user_id, created_at=datetime(2026, 10, 10, 10)),
        StockTransaction(material_id=mat.id, warehouse_id=wh.id, location=wh.name,
                         transaction_type='out', quantity=-6.0, reference_type='out_order', reference_id=cur_out.id,
                         operator_id=user_id, created_at=datetime(2026, 10, 12, 10)),
        # 工单领料 -5 后反提交 +5，应按原出库方向净抵销为 0
        StockTransaction(material_id=mat.id, warehouse_id=wh.id, location=wh.name,
                         transaction_type='requisition', quantity=-5.0, reference_type='requisition', reference_id=req.id,
                         operator_id=user_id, created_at=datetime(2026, 10, 15, 10)),
        StockTransaction(material_id=mat.id, warehouse_id=wh.id, location=wh.name,
                         transaction_type='revert_requisition', quantity=5.0, reference_type='requisition', reference_id=req.id,
                         operator_id=user_id, created_at=datetime(2026, 10, 16, 10)),
    ])
    db.session.commit()

    # 期望四项核心数值：期初 60、本期入库 20、本期出库 6、期末结存 74
    expected = (60.0, 20.0, 6.0, 74.0)
    common = {'warehouse_id': wh.id, 'material_code': mat.code, 'start_date': '2026-10-01', 'end_date': '2026-10-31'}

    mm_resp = client.get('/report/api/material_movement', query_string=common)
    assert mm_resp.status_code == 200
    mm_row = mm_resp.get_json()['data'][0]
    assert (mm_row['opening_quantity'], mm_row['in_quantity'], mm_row['out_quantity'], mm_row['balance_quantity']) == expected

    wm_resp = client.get('/report/api/warehouse_monthly', query_string={
        'warehouse_id': wh.id, 'material_code': mat.code, 'start_month': '2026-10', 'end_month': '2026-10',
    })
    assert wm_resp.status_code == 200
    wm_row = wm_resp.get_json()['data'][0]
    assert (wm_row['beginning_quantity'], wm_row['in_quantity'], wm_row['out_quantity'], wm_row['ending_quantity']) == expected

    lg_resp = client.get('/report/api/ledger', query_string=common)
    assert lg_resp.status_code == 200
    lg_total = next(r for r in lg_resp.get_json()['data'] if r['reference_type'] == '本期合计')
    assert (lg_total['opening_quantity'], lg_total['in_quantity'], lg_total['out_quantity'], lg_total['balance_quantity']) == expected

    # 周转率同步使用统一期初和净发出量（期初 60，期末 74，本期发出 6，不因反提交领料虚增为 11）
    tv_resp = client.get('/report/api/inventory_turnover', query_string={
        'warehouse_id': wh.id, 'material_code': mat.code, 'start_month': '2026-10', 'end_month': '2026-10',
    })
    assert tv_resp.status_code == 200
    tv_row = tv_resp.get_json()['data'][0]
    assert (tv_row['opening_quantity'], tv_row['closing_quantity'], tv_row['out_quantity']) == (60.0, 74.0, 6.0)

    # 三表页面顶部均包含统一后的期初建账口径说明
    for rt in ('ledger', 'material_movement', 'warehouse_monthly'):
        html = client.get(f'/report/view/{rt}').get_data(as_text=True)
        assert 'id="openingScopeComparisonNotice"' in html
        assert '统一归入“期初”列' in html


@pytest.mark.parametrize('report_type', ['in_detail', 'out_detail'])
def test_detail_export_filename_carries_draft_status_marker(bom_case, report_type):
    """G03：明细导出在显式包含草稿或仅草稿时，下载文件名清晰携带状态后缀，默认已完成无草稿后缀。"""
    client, ids = bom_case
    from app import InOrder, InOrderItem, Material, OutOrder, OutOrderItem, Warehouse, db

    wh = Warehouse(code='W-EXP', name='导出状态仓', status='active', is_default=True)
    db.session.add(wh)
    db.session.flush()
    mat = db.session.get(Material, ids['material'])
    if report_type == 'in_detail':
        doc = InOrder(order_no='IN-EXP-1', date=date.today(), business_type='采购入库',
                      warehouse=wh.name, status='pending', operator_id=ids['user'])
        db.session.add(doc)
        db.session.flush()
        db.session.add(InOrderItem(in_order_id=doc.id, material_id=mat.id, quantity=1.0, price=5.0, amount=5.0))
    else:
        doc = OutOrder(order_no='OUT-EXP-1', date=date.today(), business_type='领料单',
                       warehouse=wh.name, status='pending', operator_id=ids['user'])
        db.session.add(doc)
        db.session.flush()
        db.session.add(OutOrderItem(out_order_id=doc.id, material_id=mat.id, quantity=1.0, price=5.0, amount=5.0))
    db.session.commit()

    def _download_name(status_param=None):
        qs = {'warehouse_id': wh.id, 'export': 'excel'}
        if status_param is not None:
            qs['status'] = status_param
        resp = client.get(f'/report/api/{report_type}', query_string=qs)
        assert resp.status_code == 200
        return unquote(resp.headers.get('Content-Disposition', ''))

    default_cd = _download_name()
    assert '_含草稿' not in default_cd and '_仅草稿' not in default_cd
    assert '_含草稿' in _download_name('all')
    assert '_仅草稿' in _download_name('pending')
