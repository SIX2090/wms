"""分仓、退回、采购来源及测试库保护的行为回归。"""
from types import SimpleNamespace as Record

import pytest

import app as w
from services.warehouse_scope import document_warehouse_filter
from tests.test_web_document_idempotency import receipt_case


def test_document_warehouse_filter(receipt_case):
    with w.app.app_context():
        model = w.ProductionRequisition
        for i, name in enumerate(['重试仓', 'RETRY', '异仓', '']):
            w.db.session.add(model(req_no=f'R{i}', warehouse=name, status='pending'))
        w.db.session.flush()
        match = document_warehouse_filter(model, ' 重试仓 ', 'RETRY')
        assert [row.req_no for row in model.query.filter(match).order_by(model.id)] == ['R0', 'R1']
        assert model.query.filter(document_warehouse_filter(model, 'RETRY', 'RETRY')).count() == 1
        assert document_warehouse_filter(model, '', None) is None


def test_validate_sales_warehouse(receipt_case):
    with w.app.app_context():
        wh = w.Warehouse.query.one()
        for text in (wh.name, wh.code):
            assert w.validate_sales_warehouse(text) == (wh, None)
        assert w.validate_sales_warehouse(warehouse_id=str(wh.id)) == (wh, None)
        assert w.validate_sales_warehouse()[0] is None
        wh.status = 'inactive'
        w.db.session.flush()
        assert w.validate_sales_warehouse(warehouse_id=wh.id)[0] is None


def test_validate_sales_outbound_warehouse(receipt_case):
    with w.app.app_context():
        first = w.Warehouse.query.one()
        second = w.Warehouse(name='二仓', code='SECOND', status='active')
        w.db.session.add(second)
        w.db.session.flush()
        source = Record(warehouse_id=second.id)
        item = Record(source_sales_order_item=Record(sales_order=source))
        order = Record(warehouse=first.code, source_sales_order_id=None, items=[item])
        warehouse, error = w.validate_sales_outbound_warehouse(order)
        assert warehouse is None and '跨仓库' in error
        assert order.warehouse == first.code
        source.warehouse_id = first.id
        assert w.validate_sales_outbound_warehouse(order) == (first, None)
        assert order.warehouse == first.name
        assert w.StockTransaction.query.count() == 0


def test_validate_purchase_in_order_source(receipt_case):
    with w.app.app_context():
        w.set_system_setting('purchase_in_order_requires_order', '1')
        source_free = Record(source_purchase_order_item_id=None)
        order = Record(business_type='采购入库', items=[source_free])
        assert w.validate_purchase_in_order_source(order) == (True, None)
        assert w.validate_purchase_receive_quantity(None, 4) == (True, None)


def test_is_purchase_in_order():
    assert w.is_purchase_in_order(Record(business_type=None))
    assert w.is_purchase_in_order(Record(business_type='采购入库'))
    assert not w.is_purchase_in_order(Record(business_type='产品入库'))


def test_validate_purchase_receive_quantity(receipt_case):
    with w.app.app_context():
        mat = w.Material.query.one()
        line = Record(quantity=10, received_quantity=4, material=mat, material_id=mat.id)
        w.set_system_setting('purchase_receipt_strict_order', '1')
        w.set_system_setting('purchase_over_receive_control_mode', 'forbid')
        w.db.session.commit()
        assert w.should_block_purchase_over_receive()
        assert w.validate_purchase_receive_quantity(line, 6) == (True, None)
        allowed, message = w.validate_purchase_receive_quantity(line, 6.01)
        assert not allowed and mat.code in message
        mat.status = 'inactive'
        allowed, message = w.validate_purchase_receive_quantity(line, 1)
        assert not allowed and '停用' in message
        assert line.received_quantity == 4 and w.StockTransaction.query.count() == 0


def test_guarded_drop_all(receipt_case, monkeypatch):
    def unexpected_drop():
        raise AssertionError('不允许向非测试库发出删除指令')

    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        monkeypatch.setitem(w.app.config, 'TESTING', False)
        with pytest.raises(RuntimeError, match='Refusing'):
            w.guarded_drop_all(_orig=unexpected_drop)
        assert w.Warehouse.query.count() == 1
