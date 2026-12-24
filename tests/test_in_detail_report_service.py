# -*- coding: utf-8 -*-
"""入库明细报表服务（app/services/in_detail_report.py）与单位汇总（_detail_unit_summary）多仓隔离及脱敏测试。"""
from __future__ import annotations

from datetime import date

import app as m
from services.in_detail_report import (
    _IN_DETAIL_SORT_MAP,
    _build_in_detail_report,
    _collect_in_detail_rows,
    _filtered_in_detail_query,
    _sql_paged_in_detail_report,
)
from services.report_detail_summary import _detail_unit_summary


def _filters(**overrides):
    base = {
        'start_date': None,
        'end_date': None,
        'warehouse_id': 0,
        'warehouse': '',
        'warehouse_code': '',
        'business_type': '',
        'material_code': '',
        'supplier_id': 0,
        'supplier': '',
        'customer': '',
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


def test_in_detail_report_service_multi_warehouse_mixed_units_and_price_mask():
    assert m._IN_DETAIL_SORT_MAP is _IN_DETAIL_SORT_MAP
    assert m._detail_unit_summary is _detail_unit_summary
    with m.app.app_context():
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()

        wh_a = m.Warehouse(code='WH-IDA', name='入库A仓', status='active', is_default=True)
        wh_b = m.Warehouse(code='WH-IDB', name='入库B仓', status='active')
        u_pcs = m.Unit(code='PCS', name='个')
        u_box = m.Unit(code='BOX', name='箱')
        m.db.session.add_all([wh_a, wh_b, u_pcs, u_box])
        m.db.session.flush()

        mat1 = m.Material(code='ID-M01', name='螺栓', spec='M10', unit_id=u_pcs.id, price=2.0, stock=0)
        mat2 = m.Material(code='ID-M02', name='焊条', spec='J422', unit_id=u_box.id, price=80.0, stock=0)
        m.db.session.add_all([mat1, mat2])
        m.db.session.flush()

        o_a1 = m.InOrder(
            order_no='IN-IDA-01',
            warehouse='入库A仓',
            business_type='采购入库',
            status='completed',
            date=date(2026, 12, 1),
        )
        o_b1 = m.InOrder(
            order_no='IN-IDB-01',
            warehouse='入库B仓',
            business_type='其他入库',
            status='completed',
            date=date(2026, 12, 2),
        )
        m.db.session.add_all([o_a1, o_b1])
        m.db.session.flush()
        m.db.session.add_all([
            m.InOrderItem(in_order_id=o_a1.id, material_id=mat1.id, quantity=10.0, price=2.0, amount=20.0),
            m.InOrderItem(in_order_id=o_a1.id, material_id=mat2.id, quantity=3.0, price=80.0, amount=240.0),
            m.InOrderItem(in_order_id=o_b1.id, material_id=mat1.id, quantity=5.0, price=2.0, amount=10.0),
        ])
        m.db.session.commit()
        wh_a_id, wh_b_id = wh_a.id, wh_b.id

        # 未选仓库 -> 空
        assert _collect_in_detail_rows(_filters()) == []
        _, empty_rows, _, empty_total = _sql_paged_in_detail_report(_filters())
        assert empty_rows == [] and empty_total == 0

        # A 仓跨单位汇总（quantity 为 None，unit_totals 分列）
        base_q = _filtered_in_detail_query(_filters(warehouse_id=wh_a_id))
        unit_sum = _detail_unit_summary(base_q, m.InOrderItem)
        assert unit_sum['count'] == 2
        assert unit_sum['quantity'] is None
        assert unit_sum['amount'] == 260.0

        mem_rows = _collect_in_detail_rows(_filters(warehouse_id=wh_a_id))
        assert len(mem_rows) == 2

        cols, rows_b, sum_b, total_b = _sql_paged_in_detail_report(_filters(warehouse_id=wh_b_id))
        assert total_b == 1 and rows_b[0]['order_no'] == 'IN-IDB-01'
        assert sum_b['quantity'] == 5.0 and sum_b['amount'] == 10.0

        cols_masked, rows_masked, sum_masked = _build_in_detail_report(
            _filters(warehouse_id=wh_a_id, include_prices=False)
        )
        assert not any(c.get('type') == 'money' for c in cols_masked)
        assert 'price' not in rows_masked[0] and 'amount' not in rows_masked[0]
        assert 'amount' not in sum_masked and 'net_amount' not in sum_masked
