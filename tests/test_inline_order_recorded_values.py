"""Regression checks for stock document line edits. Only the owned in-memory money_case profile."""
from datetime import date

import pytest

from tests.document_revision_client import document_post
from tests.test_money_route_synthetic_20261109 import money_case, unchanged_inventory  # noqa: F401


def _draft(c, kind, qty, price, amount, *, enabled=True, total=None):
    w = c.w
    w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
    w.db.session.commit()
    assert bool(w.price_dimension_enabled()) == enabled
    mid = c.ids['material']
    common = dict(date=date.today(), operator_id=c.ids['user'])
    data = dict(common, order_no='IO-NOTE', warehouse=c.warehouse, status='pending',
                total_amount=amount if total is None else total)
    extra = {}
    if kind == 'sales':
        source = w.SalesOrder(**common, order_no='IO-SO', customer_id=c.customer,
                              warehouse_id=c.wh1, status='confirmed')
        w.db.session.add(source)
        w.db.session.flush()
        original = w.SalesOrderItem(sales_order_id=source.id, material_id=mid,
                                    quantity=4, shipped_quantity=0, price=2, amount=8)
        w.db.session.add(original)
        w.db.session.flush()
        data.update(customer='合成金额客户', source_sales_order_id=source.id)
        extra['source_sales_order_item_id'] = original.id
    if kind == 'purchase':
        supplier = w.Supplier(code='IO-S', name='合成测试供应商')
        w.db.session.add(supplier)
        w.db.session.flush()
        source = w.PurchaseOrder(**common, order_no='IO-PO', supplier_id=supplier.id,
                                 status='pending', total_amount=8)
        w.db.session.add(source)
        w.db.session.flush()
        original = w.PurchaseOrderItem(purchase_order_id=source.id, material_id=mid,
                                       quantity=4, received_quantity=qty, price=2, amount=8)
        w.db.session.add(original)
        w.db.session.flush()
        data.update(supplier_id=supplier.id, source_purchase_order_id=source.id)
        extra['source_purchase_order_item_id'] = original.id
    inbound = kind in ('purchase', 'in')
    parent = w.InOrder if inbound else w.OutOrder
    child = w.InOrderItem if inbound else w.OutOrderItem
    label = {'sales': '销售出库', 'purchase': '采购入库', 'in': '其他入库', 'out': '其他出库'}[kind]
    doc = parent(business_type=label, **data)
    w.db.session.add(doc)
    w.db.session.flush()
    extra['in_order_id' if inbound else 'out_order_id'] = doc.id
    line = child(material_id=mid, quantity=qty, price=price, amount=amount, remark='原备注', **extra)
    w.db.session.add(line)
    w.db.session.commit()
    pk, item_id = doc.id, line.id
    path = '/in_order/item/update' if inbound else '/out_order/item/update'

    def read(reserved=qty):
        w.db.session.remove()
        assert bool(w.price_dimension_enabled()) == enabled
        current = w.db.session.get(parent, pk)
        assert current.status == 'pending' and current.warehouse == c.warehouse
        assert current.business_type == label and parent.query.count() == 1
        row, = current.items
        assert row.id == item_id and row.material_id == mid and child.query.count() == 1
        assert all(getattr(row, field) == value for field, value in extra.items())
        if kind == 'sales':
            assert current.source_sales_order_id == data['source_sales_order_id']
            sale = w.db.session.get(w.SalesOrder, current.source_sales_order_id)
            detail, = sale.items
            assert sale.status == 'confirmed' and detail.id == row.source_sales_order_item_id
            assert (detail.quantity, detail.shipped_quantity, detail.price, detail.amount) == (4, 0, 2, 8)
        elif kind == 'purchase':
            assert current.source_purchase_order_id == data['source_purchase_order_id']
            po = w.db.session.get(w.PurchaseOrder, current.source_purchase_order_id)
            detail, = po.items
            assert po.status == 'pending' and detail.id == row.source_purchase_order_item_id
            assert (detail.quantity, detail.received_quantity, detail.price, detail.amount) == (4, reserved, 2, 8)
        unchanged_inventory(c)
        return (row.quantity, row.price, row.amount, current.total_amount, row.remark)

    def post(fields):
        return document_post(c.client, path, data={'id': str(item_id), **fields})

    assert read() == (qty, price, amount, data['total_amount'], '原备注')
    return read, post


@pytest.mark.parametrize('kind', ['in', 'out', 'purchase', 'sales'])
@pytest.mark.parametrize('mode', ['note-only', 'same-qty', 'same-qty-same-price',
                                   'hidden-omitted', 'hidden-grid-zero'])
def test_note_preserves_historical_line_and_header(money_case, kind, mode):
    # The source-linked sales line retains four-place quantities. Other stock uses two places.
    qty = 3.125 if kind == 'sales' else 1.15
    amount = 6.24 if kind == 'sales' else 2.29
    read, post = _draft(money_case, kind, qty, 2, amount, enabled=not mode.startswith('hidden'))
    fields = {'remark': '仅改备注'}
    if mode != 'note-only':
        fields['quantity'] = str(qty)
    if mode == 'same-qty-same-price':
        fields['price'] = '2.00'
    elif mode == 'hidden-grid-zero':
        # excel-table.js saveCell submits the placeholder when the price cell has no data-value.
        fields['price'] = '0'
    response = post(fields)
    assert response.status_code == 200 and response.json['status'] == 'success', response.json
    assert read() == (qty, 2, amount, amount, '仅改备注')


@pytest.mark.parametrize('kind', ['in', 'out'])
@pytest.mark.parametrize('qty,price,amount,total', [
    (1, 1.005, 1.01, 1.01),       # Historical unit price has additional precision.
    (1.2345, 2, 2.47, 2.47),       # Stored legacy quantity, not a new precision allowance.
    (1, 2, 2, 1.99),               # Only the historical header has a difference.
    (1, 0, 0, 0),                  # Legitimate zero. In/out detail columns are NOT NULL.
])
def test_same_quantity_without_price_never_rewrites_history(money_case, kind, qty, price, amount, total):
    read, post = _draft(money_case, kind, qty, price, amount, total=total)
    result = post({'quantity': str(qty), 'remark': '保留旧值'})
    assert result.status_code == 200 and result.json['status'] == 'success', result.json
    assert read() == (qty, price, amount, total, '保留旧值')


@pytest.mark.parametrize('kind', ['in', 'out', 'purchase', 'sales'])
@pytest.mark.parametrize('fields,expected', [
    ({'quantity': '1.15'}, (1.15, 3.5, 4.03)),            # Actual quantity change, omitted price.
    ({'quantity': '1', 'price': '1.23'}, (1, 1.23, 1.23)),
    ({'quantity': '1', 'price': '0'}, (1, 0, 0)),         # Explicit zero while prices are enabled.
])
def test_changed_quantity_or_price_recalculates(money_case, kind, fields, expected):
    read, post = _draft(money_case, kind, 1, 3.5, 3.49)
    result = post(dict(fields, remark='真实变动'))
    assert result.status_code == 200 and result.json['status'] == 'success', result.json
    qty, price, amount = expected
    assert read(reserved=qty) == (qty, price, amount, amount, '真实变动')


@pytest.mark.parametrize('kind,fields', [
    ('sales', {'quantity': '4.0001'}), ('sales', {'quantity': '3.12501'}),
    ('in', {'price': '-1'}), ('out', {'price': '-1'}),
    ('in', {'quantity': '0'}), ('out', {'quantity': '0'}),
])
def test_invalid_change_keeps_draft_and_source(money_case, kind, fields):
    read, post = _draft(money_case, kind, 1, 2, 1.99)
    before = read()
    rejected = post(dict(fields, remark='不得写入'))
    assert rejected.status_code == 400 and rejected.json['status'] == 'error', rejected.json
    assert read() == before


@pytest.mark.parametrize('device', [False, True])
@pytest.mark.parametrize('entered', [None, '1.2345', '2'])
def test_outbound_replacement_checks_new_material_quantity(money_case, device, entered):
    c = money_case
    w = c.w
    read, post = _draft(c, 'out', 1.2345, 2, 2.47)
    unit = w.Unit(code='REPL-UNIT', name='台') if device else w.db.session.get(w.Unit, c.ids['unit'])
    target = w.Material(code='REPL-MAT', name='新物料', unit=unit, price=2, stock=0, status='active')
    w.db.session.add(target)
    w.db.session.commit()
    target_id = target.id
    before = read()
    fields = dict(code='REPL-MAT', remark='换料')
    if entered is not None:
        fields['quantity'] = entered
    result = post(fields)
    if device and entered != '2':
        assert result.status_code == 400 and '整台' in result.json['msg'], result.json
        assert read() == before
    else:
        assert result.status_code == 200 and result.json['status'] == 'success', result.json
        w.db.session.remove()
        saved = w.OutOrder.query.one()
        row, = saved.items
        expected = 2 if entered == '2' else 1.23
        assert saved.status == 'pending' and row.material_id == target_id
        assert (row.quantity, row.price, row.amount, saved.total_amount) == (expected, 2, expected * 2, expected * 2)
        unchanged_inventory(c)


def test_inline_sales_checks_reviewed_quantity_and_source(money_case):
    read, post = _draft(money_case, 'sales', 1, 2, 1.99)
    before = read()
    for raw, shown in [('3.12501', '3.12'), ('4.0001', '4.00'), ('3.125', '')]:
        reply = post({'quantity': raw, 'quantity_preview': shown, 'remark': '不得写入'})
        assert reply.status_code == 400 and reply.json['status'] == 'error', reply.json
        assert read() == before
    result = post({'quantity': '3.12501', 'quantity_preview': '3.13', 'remark': '已预览'})
    assert result.status_code == 200 and result.json['quantity'] == 3.13, result.json
    assert read() == (3.13, 2, 6.26, 6.26, '已预览')
