# -*- coding: utf-8 -*-
"""销售单与出入库新增页加载提速专项回归测试（BUG-2026-12-16-009）。

覆盖：
1. A9：`find_pending_sales_outbounds_for_orders` 与单条查询 100% 等价（表头/历史 purpose/行级来源/多草稿取最大 ID）；
2. 请求级 `get_system_setting` 一次批量预载（同请求读多个 key 仅 1 条 SQL，写后读一致，跨请求无脏读）；
3. `sales_dispatch_snapshot(warehouse, material_ids=...)` 与全量版在目标物料上数值完全等价；
4. `/sales/availability/selection`、`/out_order/add?type=sale`、`/in_order/add` 端到端正常返回且销售出库不拉取无用供应商。
"""
from __future__ import annotations

from tests.template_config import read_config
from datetime import date
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, event


def test_find_pending_sales_outbounds_for_orders():
    """A9：验证批量查询多张销售订单的待处理出库草稿，结果与单条查询逐一严格等价。"""
    import app as wms_app
    from services.document_detail import (
        find_pending_sales_outbound_by_source_line,
        find_pending_sales_outbounds_for_orders,
    )

    assert find_pending_sales_outbounds_for_orders([]) == {}

    with wms_app.app.app_context():
        wms_app.db.create_all()
        admin = wms_app.User.query.filter_by(role='admin').first()
        if not admin:
            admin = wms_app.User(username='perf_draft_admin', password_hash='x', role='admin')
            wms_app.db.session.add(admin)
            wms_app.db.session.flush()
        unit = wms_app.Unit.query.filter_by(name='套').first() or wms_app.Unit.query.filter_by(code='U-PRF').first()
        if not unit:
            unit = wms_app.Unit(code='U-PRF', name='套')
            wms_app.db.session.add(unit)
        wh = wms_app.Warehouse.query.filter_by(code='WH-PRF').first()
        if not wh:
            wh = wms_app.Warehouse(code='WH-PRF', name='性能仓PRF', status='active', is_default=True)
            wms_app.db.session.add(wh)
        cust = wms_app.Customer.query.filter_by(code='C-PRF').first()
        if not cust:
            cust = wms_app.Customer(code='C-PRF', name='性能客户PRF')
            wms_app.db.session.add(cust)
        wms_app.db.session.flush()
        mat = wms_app.Material.query.filter_by(code='M-PRF-01').first()
        if not mat:
            mat = wms_app.Material(code='M-PRF-01', name='性能配电箱', spec='XL-21', unit_id=unit.id)
            wms_app.db.session.add(mat)
            wms_app.db.session.flush()

        so1 = wms_app.SalesOrder(order_no='SO-PRF-01', customer_id=cust.id, operator_id=admin.id,
                                 warehouse=wh.name, warehouse_id=wh.id, status='confirmed', shipment_status='pending')
        so2 = wms_app.SalesOrder(order_no='SO-PRF-02', customer_id=cust.id, operator_id=admin.id,
                                 warehouse=wh.name, warehouse_id=wh.id, status='confirmed', shipment_status='pending')
        so3 = wms_app.SalesOrder(order_no='SO-PRF-03', customer_id=cust.id, operator_id=admin.id,
                                 warehouse=wh.name, warehouse_id=wh.id, status='confirmed', shipment_status='pending')
        so4 = wms_app.SalesOrder(order_no='SO-PRF-04', customer_id=cust.id, operator_id=admin.id,
                                 warehouse=wh.name, warehouse_id=wh.id, status='confirmed', shipment_status='pending')
        wms_app.db.session.add_all([so1, so2, so3, so4])
        wms_app.db.session.flush()
        soi3 = wms_app.SalesOrderItem(sales_order_id=so3.id, material_id=mat.id, quantity=5, price=10, amount=50)
        wms_app.db.session.add(soi3)
        wms_app.db.session.flush()

        # so1: 表头两张待处理草稿，应取 ID 较大的那张
        d1_old = wms_app.OutOrder(order_no='OUT-PRF-1A', business_type='销售出库', warehouse=wh.name,
                                  source_sales_order_id=so1.id, operator_id=admin.id, status='pending')
        d1_new = wms_app.OutOrder(order_no='OUT-PRF-1B', business_type='销售出库', warehouse=wh.name,
                                  source_sales_order_id=so1.id, operator_id=admin.id, status='pending')
        # so2: 历史 purpose 匹配
        d2 = wms_app.OutOrder(order_no='OUT-PRF-2', business_type='销售出库', warehouse=wh.name,
                              purpose=f'来源销售订单 {so2.order_no}', operator_id=admin.id, status='pending')
        # so3: 跨单行级 source_sales_order_item_id 匹配
        d3 = wms_app.OutOrder(order_no='OUT-PRF-3', business_type='销售出库', warehouse=wh.name,
                              operator_id=admin.id, status='pending')
        # so4: 仅已完成单（不算待处理草稿）
        d4_done = wms_app.OutOrder(order_no='OUT-PRF-4', business_type='销售出库', warehouse=wh.name,
                                   source_sales_order_id=so4.id, operator_id=admin.id, status='completed')
        wms_app.db.session.add_all([d1_old, d1_new, d2, d3, d4_done])
        wms_app.db.session.flush()
        wms_app.db.session.add(wms_app.OutOrderItem(
            out_order_id=d3.id, material_id=mat.id, source_sales_order_item_id=soi3.id,
            quantity=2, price=0, amount=0,
        ))
        wms_app.db.session.commit()

        orders = [so1, so2, so3, so4]
        batch_map = find_pending_sales_outbounds_for_orders(orders)
        for so in orders:
            single = find_pending_sales_outbound_by_source_line(so)
            got = batch_map.get(so.id)
            assert (got.id if got else None) == (single.id if single else None)
        assert batch_map[so1.id].order_no == 'OUT-PRF-1B'
        assert batch_map[so2.id].order_no == 'OUT-PRF-2'
        assert batch_map[so3.id].order_no == 'OUT-PRF-3'
        assert so4.id not in batch_map


@pytest.fixture
def isolated_settings_engine():
    # 批次入库等用例可能已打开开关。本例验证缺省值与真实提交，不能共用它们的库。
    engine = create_engine('sqlite:///:memory:')
    try:
        yield engine
    finally:
        engine.dispose()


def test_request_scoped_system_settings_preload_uses_single_query(isolated_settings_engine):
    """同请求读取多个 SystemSetting 仅触发 1 次 SQL，写后读立即可见，跨请求互不污染。"""
    import app as wms_app
    from core.settings import get_system_setting, set_system_setting

    with wms_app.app.app_context(), patch.dict(wms_app.db.engines, {None: isolated_settings_engine}):
        wms_app.db.create_all()
        set_system_setting('price_dimension_enabled', '0')
        set_system_setting('location_management_enabled', '0')
        wms_app.db.session.commit()

        sql_count = []

        def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
            if 'system_setting' in (statement or '').lower():
                sql_count.append(statement)

        event.listen(wms_app.db.engine, 'before_cursor_execute', _before_cursor_execute)
        try:
            with wms_app.app.test_request_context('/'):
                assert get_system_setting('price_dimension_enabled', '0') == '0'
                assert get_system_setting('location_management_enabled', '0') == '0'
                assert get_system_setting('batch_management_enabled', '0') == '0'
                assert get_system_setting('inventory_alert_enabled', '0') == '0'
                assert get_system_setting('missing_setting_key_xyz', 'def') == 'def'
                assert len(sql_count) == 1, f'同请求读多个配置应仅查 1 次表，实际 {len(sql_count)} 次'

                set_system_setting('price_dimension_enabled', '1')
                assert get_system_setting('price_dimension_enabled', '0') == '1'

            # 回归校验：同一外层 app_context 下复用 flask.g 时，两次独立请求之间绝不读脏缓存
            set_system_setting('location_management_enabled', '0')
            wms_app.db.session.commit()
            with wms_app.app.test_request_context('/req-1'):
                assert get_system_setting('location_management_enabled', '0') == '0'
            # 模拟请求间数据库直接变更（绕过前一请求的缓存）
            row = wms_app.SystemSetting.query.filter_by(key='location_management_enabled').first()
            row.value = '1'
            wms_app.db.session.commit()
            with wms_app.app.test_request_context('/req-2'):
                assert get_system_setting('location_management_enabled', '0') == '1'
            # 清理测试改写，恢复默认 0
            row.value = '0'
            wms_app.db.session.commit()
        finally:
            event.remove(wms_app.db.engine, 'before_cursor_execute', _before_cursor_execute)
            wms_app.db.session.rollback()


@pytest.fixture(params=(False, True), ids=('warehouse-ledger', 'location-inventory'))
def sales_selection_location_mode(request):
    """每个案例设定实际使用的库存来源，不继承其他测试的全局配置。"""
    import app as wms_app

    key = 'location_management_enabled'
    with wms_app.app.app_context():
        wms_app.db.create_all()
        row = wms_app.SystemSetting.query.filter_by(key=key).first()
        previous = (row.value, row.updated_at) if row is not None else None
        wms_app.set_system_setting(key, '1' if request.param else '0')
        wms_app.db.session.commit()
        assert wms_app.location_management_enabled() is request.param
    try:
        yield request.param
    finally:
        with wms_app.app.app_context():
            row = wms_app.SystemSetting.query.filter_by(key=key).one()
            if previous is None:
                wms_app.db.session.delete(row)
            else:
                row.value, row.updated_at = previous
            wms_app.db.session.commit()


def test_sales_selection_availability_and_add_pages_scoped_queries(sales_selection_location_mode):
    """验证选单快照按物料过滤与全量口径等价，且新增销售出库页与入库页正常渲染不拉取无关供应商。"""
    import app as wms_app
    from services.sales_fulfillment import sales_dispatch_snapshot

    with wms_app.app.app_context():
        wms_app.db.create_all()
        admin = wms_app.User.query.filter_by(role='admin').first()
        if not admin:
            admin = wms_app.User(username='perf_page_admin', password_hash='x', role='admin')
            wms_app.db.session.add(admin)
            wms_app.db.session.flush()
        unit = wms_app.Unit.query.first() or wms_app.Unit(code='U-PG', name='个')
        if unit.id is None:
            wms_app.db.session.add(unit)
            wms_app.db.session.flush()
        mode = 'BIN' if sales_selection_location_mode else 'LEDGER'
        warehouse_code = f'WH-PG-{mode}'
        wh = wms_app.Warehouse.query.filter_by(code=warehouse_code).first()
        if not wh:
            wh = wms_app.Warehouse(code=warehouse_code, name=f'性能成品仓-{mode}', status='active', is_default=True)
            wms_app.db.session.add(wh)
            wms_app.db.session.flush()
        cust = wms_app.Customer.query.filter_by(code='C-PG').first()
        if not cust:
            cust = wms_app.Customer(code='C-PG', name='性能销售客户')
            wms_app.db.session.add(cust)
        sup = wms_app.Supplier.query.filter_by(code='S-PG').first()
        if not sup:
            sup = wms_app.Supplier(code='S-PG', name='不应出现在销售出库页的供应商')
            wms_app.db.session.add(sup)
        m1 = wms_app.Material.query.filter_by(code='M-PG-1').first()
        if not m1:
            m1 = wms_app.Material(code='M-PG-1', name='成品柜A', spec='S1', unit_id=unit.id, stock=20)
            wms_app.db.session.add(m1)
        m2 = wms_app.Material.query.filter_by(code='M-PG-2').first()
        if not m2:
            m2 = wms_app.Material(code='M-PG-2', name='无关原料B', spec='S2', unit_id=unit.id, stock=99)
            wms_app.db.session.add(m2)
        wms_app.db.session.flush()
        wms_app.db.session.add_all([
            wms_app.StockTransaction(material_id=m1.id, transaction_type='in', quantity=20,
                                     warehouse_id=wh.id, location=wh.name, operator_id=admin.id),
            wms_app.StockTransaction(material_id=m2.id, transaction_type='in', quantity=99,
                                     warehouse_id=wh.id, location=wh.name, operator_id=admin.id),
        ])
        if sales_selection_location_mode:
            wms_app.db.session.add_all([
                wms_app.LocationInventory(material_id=m1.id, warehouse_id=wh.id, location='PG-01', quantity=20),
                wms_app.LocationInventory(material_id=m2.id, warehouse_id=wh.id, location='PG-02', quantity=99),
            ])
        so = wms_app.SalesOrder(
            order_no=f'SO-PG-{mode}', customer_id=cust.id, operator_id=admin.id,
            date=date(2026, 12, 16), warehouse=wh.name, warehouse_id=wh.id,
            status='confirmed', shipment_status='pending',
        )
        wms_app.db.session.add(so)
        wms_app.db.session.flush()
        soi = wms_app.SalesOrderItem(sales_order_id=so.id, material_id=m1.id, quantity=8, price=10, amount=80)
        wms_app.db.session.add(soi)
        wms_app.db.session.commit()

        # 按物料过滤的快照与全量快照在目标物料上 100% 等价
        full_stock, full_avail, full_ahead = sales_dispatch_snapshot(wh)
        scoped_stock, scoped_avail, scoped_ahead = sales_dispatch_snapshot(wh, material_ids=[m1.id])
        assert scoped_stock.get(m1.id) == full_stock.get(m1.id) == 20.0
        assert m2.id not in scoped_stock
        assert scoped_avail.get((so.id, m1.id)) == full_avail.get((so.id, m1.id))
        assert scoped_ahead.get((so.id, m1.id)) == full_ahead.get((so.id, m1.id))

        admin_id, so_id, soi_id = admin.id, so.id, soi.id

    client = wms_app.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(admin_id)
        sess['_fresh'] = True

    avail_resp = client.get(f'/sales/availability/selection?order_id={so_id}')
    assert avail_resp.status_code == 200
    data = avail_resp.get_json()
    assert data['status'] == 'success'
    assert data['items'][str(soi_id)]['pushable'] == 8.0

    sale_add = client.get('/out_order/add?type=sale')
    assert sale_add.status_code == 200
    sale_html = sale_add.get_data(as_text=True)
    assert 'C-PG' in sale_html
    assert read_config(sale_html, 'outAddConfigData')['suppliers'] == []
    from tests.frontend_page_source import page_html_source
    assert 'const suppliers = outAddConfig.suppliers;' in page_html_source(sale_html)
    assert 'S-PG' not in sale_html

    in_add = client.get('/in_order/add')
    assert in_add.status_code == 200
