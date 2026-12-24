# -*- coding: utf-8 -*-
"""盘点明细服务（stocktake_report_rows.py）与分仓库存报表服务（inventory_report_rows.py）多仓隔离与价格脱敏测试。"""
from __future__ import annotations

from datetime import date

import app as m
from services.inventory_report_rows import (
    _build_inventory_report,
    _inventory_columns,
)
from services.stocktake_report_rows import (
    _CHECK_SORT_MAP,
    _build_check_report,
    _collect_check_rows,
    _sql_paged_check_report,
)
from services.warehouse_stock_service import apply_opening_balance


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
        'category_id': None,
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


def test_stocktake_report_pc_and_scan_merge_multi_warehouse_and_price_mask():
    assert m._CHECK_SORT_MAP is _CHECK_SORT_MAP
    with m.app.app_context():
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()

        wh_a = m.Warehouse(code='WH-CKA', name='盘点A仓', status='active', is_default=True)
        wh_b = m.Warehouse(code='WH-CKB', name='盘点B仓', status='active')
        unit = m.Unit(code='PCS', name='件')
        m.db.session.add_all([wh_a, wh_b, unit])
        m.db.session.flush()

        mat = m.Material(code='CK-M01', name='密封圈', spec='O-25', unit_id=unit.id, price=10.0, stock=0)
        m.db.session.add(mat)
        m.db.session.flush()

        # 1. A 仓电脑盘点单（盘盈 +2）+ 关联已过账调整单
        ck_a = m.InventoryCheck(
            check_no='CK-A01',
            warehouse='盘点A仓',
            status='completed',
            date=date(2026, 12, 1),
        )
        # 2. B 仓电脑盘点单（验证多仓隔离）
        ck_b = m.InventoryCheck(
            check_no='CK-B01',
            warehouse='盘点B仓',
            status='completed',
            date=date(2026, 12, 2),
        )
        m.db.session.add_all([ck_a, ck_b])
        m.db.session.flush()
        m.db.session.add_all([
            m.InventoryCheckItem(
                inventory_check_id=ck_a.id,
                material_id=mat.id,
                system_stock=10.0,
                actual_stock=12.0,
                difference=2.0,
            ),
            m.InventoryCheckItem(
                inventory_check_id=ck_b.id,
                material_id=mat.id,
                system_stock=5.0,
                actual_stock=5.0,
                difference=0.0,
            ),
        ])
        adj = m.AdjustmentOrder(
            adjustment_no='ADJ-CK-A01',
            adjustment_type='surplus',
            warehouse='盘点A仓',
            source_type='check',
            source_id=ck_a.id,
            status='completed',
            date=date(2026, 12, 1),
        )
        # 3. A 仓独立手机扫码盘点单（check_id=None，盘亏 -1）+ 作废扫码单（应排除）
        scan_ok = m.InventoryCheckScan(
            check_no='SCAN-A01',
            warehouse='盘点A仓',
            check_id=None,
            status='completed',
            date=date(2026, 12, 3),
        )
        scan_void = m.InventoryCheckScan(
            check_no='SCAN-VOID',
            warehouse='盘点A仓',
            check_id=None,
            status='void',
            date=date(2026, 12, 3),
        )
        m.db.session.add_all([adj, scan_ok, scan_void])
        m.db.session.flush()
        m.db.session.add_all([
            m.InventoryCheckScanItem(
                check_scan_id=scan_ok.id,
                material_id=mat.id,
                system_stock=12.0,
                actual_stock=11.0,
                difference=-1.0,
            ),
            m.InventoryCheckScanItem(
                check_scan_id=scan_void.id,
                material_id=mat.id,
                system_stock=12.0,
                actual_stock=0.0,
                difference=-12.0,
            ),
        ])
        m.db.session.commit()
        wh_a_id, wh_b_id = wh_a.id, wh_b.id

        # 未选仓库 -> 空
        assert _collect_check_rows(_filters()) == []
        _, empty_rows, _, empty_total = _sql_paged_check_report(_filters())
        assert empty_rows == [] and empty_total == 0

        # A 仓：归并电脑盘点与独立扫码盘点（排除 void）
        cols, a_rows, a_sum, a_total = _sql_paged_check_report(_filters(warehouse_id=wh_a_id))
        assert a_total == 2
        assert [r['check_no'] for r in a_rows] == ['SCAN-A01', 'CK-A01']
        pc_row = next(r for r in a_rows if r['check_no'] == 'CK-A01')
        assert pc_row['adjustment_no'] == 'ADJ-CK-A01' and pc_row['adjustment_status'] == '已过账'
        assert a_sum['surplus_amount'] == 20.0 and a_sum['loss_amount'] == 10.0

        # B 仓：仅电脑盘点 1 条（走无独立扫码 SQL 分页分支）
        _, b_rows, _, b_total = _sql_paged_check_report(_filters(warehouse_id=wh_b_id))
        assert b_total == 1 and [r['check_no'] for r in b_rows] == ['CK-B01']

        # 价格脱敏
        cols_masked, rows_masked, sum_masked = _build_check_report(
            _filters(warehouse_id=wh_a_id, include_prices=False)
        )
        assert not any(c.get('type') == 'money' for c in cols_masked)
        assert 'diff_amount' not in rows_masked[0]
        assert 'surplus_amount' not in sum_masked


def test_inventory_report_service_warehouse_scope_alert_columns_and_price_mask(monkeypatch):
    with m.app.app_context():
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()

        wh_a = m.Warehouse(code='WH-IVA', name='库存A仓', status='active', is_default=True)
        wh_b = m.Warehouse(code='WH-IVB', name='库存B仓', status='active')
        u_pcs = m.Unit(code='PCS', name='个')
        u_kg = m.Unit(code='KG', name='千克')
        m.db.session.add_all([wh_a, wh_b, u_pcs, u_kg])
        m.db.session.flush()

        mat1 = m.Material(
            code='IV-M01', name='角钢', unit_id=u_pcs.id, price=15.0, stock=0, min_stock=5.0, max_stock=100.0
        )
        mat2 = m.Material(
            code='IV-M02', name='焊丝', unit_id=u_kg.id, price=20.0, stock=0, min_stock=2.0, max_stock=50.0
        )
        m.db.session.add_all([mat1, mat2])
        m.db.session.flush()

        # 通过受控写库存原语建立 A 仓与 B 仓分仓库存（mat2 在 A 仓建账后调减为 0，保留本仓流水记录）
        assert apply_opening_balance(mat1, 10.0, warehouse=wh_a.name, reference_id=1, remark='期初A1')[0]
        assert apply_opening_balance(mat2, 3.0, warehouse=wh_a.name, reference_id=2, remark='期初A2')[0]
        assert apply_opening_balance(mat2, -3.0, warehouse=wh_a.name, reference_id=2, remark='期初A2归零')[0]
        assert apply_opening_balance(mat2, 8.0, warehouse=wh_b.name, reference_id=3, remark='期初B2')[0]
        m.db.session.commit()
        wh_a_id, wh_b_id = wh_a.id, wh_b.id

        # 预警开关开/关列变化，且兼容 app 层 monkeypatch
        assert 'min_stock' not in [c['field'] for c in _inventory_columns(alert_enabled_fn=lambda: False)]
        assert 'min_stock' in [c['field'] for c in _inventory_columns(alert_enabled_fn=lambda: True)]
        monkeypatch.setattr(m, 'inventory_alert_enabled', lambda: True)
        cols_alert, a_rows, a_sum = m._build_inventory_report(_filters(warehouse_id=wh_a_id))
        assert any(c['field'] == 'min_stock' for c in cols_alert)
        assert len(a_rows) == 2
        assert a_sum['quantity'] is None  # 跨单位不可直接相加
        assert a_sum['amount'] == 150.0

        # hide_zero 隐藏本仓 0 库存行
        _, a_nonzero, a_nz_sum = _build_inventory_report(_filters(warehouse_id=wh_a_id, hide_zero=True))
        assert [r['code'] for r in a_nonzero] == ['IV-M01']
        assert a_nz_sum['quantity'] == 10.0

        # B 仓只看到 B 仓有流水的物料
        _, b_rows, b_sum = _build_inventory_report(_filters(warehouse_id=wh_b_id))
        assert [r['code'] for r in b_rows] == ['IV-M02']
        assert b_sum['quantity'] == 8.0 and b_sum['amount'] == 160.0

        # 价格脱敏
        cols_masked, rows_masked, sum_masked = _build_inventory_report(
            _filters(warehouse_id=wh_b_id, include_prices=False)
        )
        assert not any(c.get('type') == 'money' for c in cols_masked)
        assert 'price' not in rows_masked[0] and 'stock_value' not in rows_masked[0]
        assert 'amount' not in sum_masked
