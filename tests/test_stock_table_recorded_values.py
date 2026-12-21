"""整单重建明细须区分历史值、显式改价和当前档案价。"""
import pytest

from tests.document_revision_client import document_post
from tests.template_config import read_config
from tests.test_money_route_synthetic_20261109 import money_case, unchanged_inventory
from tests.test_quantity_mode_document_prices import price_docs, _set_prices
from tests.test_receipt_price_mode_transition import _entry, _mode, _snapshot


@pytest.mark.parametrize('role', ['admin', 'warehouse'])
@pytest.mark.parametrize('enabled', [True, False])
@pytest.mark.parametrize('qty,price,amount', [
    (1.2345, 1.005, 1.23), (1.15, 2, 2.29), (1, None, None), (1, 0, 0),
    (1, None, 2.29), (1, 2, None),
])
def test_transfer_keep_history(price_docs, role, enabled, qty, price, amount):
    c = price_docs
    w = c.w
    w.db.session.get(w.User, c.ids['user']).role = role
    order = w.db.session.get(w.TransferOrder, c.ids['transfer'])
    row = next(x for x in order.items if x.price)
    row.quantity, row.price, row.amount = qty, price, amount
    _set_prices(enabled)
    payload = dict(order_id=order.id, header=dict(from_warehouse=order.from_warehouse,
                   to_warehouse=order.to_warehouse, remark='note'),
                   items=[dict(transfer_line_id=r.id, material_id=r.material_id, code='B-M',
                               unit_id=r.unit_id, quantity=r.quantity,
                               **(dict(price=r.price) if enabled else {}))
                          for r in sorted(order.items, key=lambda r: r.id)])
    response = document_post(c.client, '/transfer/save_table', json=payload)
    assert response.status_code == 200, response.json
    w.db.session.remove()
    saved = w.db.session.get(w.TransferOrder, c.ids['transfer'])
    assert saved.status == 'pending' and saved.remark == 'note'
    lines = [(r.quantity, r.price, r.amount) for r in sorted(saved.items, key=lambda r: r.id)]
    unchanged_inventory(c)
    assert lines == [(qty, price, amount), (1, 0, 0)]


@pytest.mark.parametrize('kind', ['other_in', 'other_out', 'purchase', 'sale', 'issue', 'product_in', 'purchase_return'])
@pytest.mark.parametrize('enabled', [True, False])
@pytest.mark.parametrize('qty,price,amount', [(1.2345, 1.005, 1.23), (1.15, 2, 2.29), (1, 0, 0)])
def test_whole_keep_history(money_case, kind, enabled, qty, price, amount):
    c = money_case
    w = c.w
    path, model, header, item = _entry(c, kind)
    created = c.client.post(path, json=dict(header, items=[dict(item, quantity=1.15, price=2)]))
    assert created.status_code == 200, created.json
    oid = header['order_id'] = created.json['id']
    doc = w.db.session.get(model, oid)
    line, = doc.items
    line.quantity, line.price, line.amount = qty, price, amount
    doc.total_amount = 9.99
    if kind == 'purchase':
        w.db.session.get(w.PurchaseOrderItem, item['source_purchase_order_item_id']).received_quantity = qty
    _mode(c, enabled)
    before = _snapshot(c, model)
    page = c.client.get(f'{path}?type={kind}&order_id={oid}')
    assert page.status_code == 200
    inbound = model is w.InOrder
    cfg = read_config(page.text, 'in-order-add-data' if inbound else 'outAddConfigData')
    row, = cfg['editItems']
    if inbound or 'line_id' in row:
        item['line_id'] = row['line_id']
    elif not enabled:
        item['out_order_item_id'] = row['out_order_item_id']
    if enabled:
        item['price'] = row['price']
    item['quantity'] = row['quantity']
    result = document_post(c.client, path, json=dict(header, items=[item], remark='note', prices_visible=enabled))
    after = _snapshot(c, model)
    if kind == 'purchase' and qty == 1.2345:
        assert result.status_code == 400 and '预留数量超过两位' in result.json['msg']
        assert after == before
        return
    assert result.status_code == 200, result.json
    new = next(x for x in after[0] if x[0] == oid)
    old = next(x for x in before[0] if x[0] == oid)
    assert (new[1], new[3]) == ('pending', 'note')
    assert (new[2], new[4][0][1:], after[1]) == (old[2], old[4][0][1:], before[1])


@pytest.mark.parametrize('kind', ['other_in', 'other_out'])
@pytest.mark.parametrize('change,expected', [
    ({'price': 0}, (1.2345, 0, 0)), ({'quantity': 2}, (2, 1.005, 2.01)),
])
def test_whole_change_recalculates(money_case, kind, change, expected):
    c = money_case
    path, model, header, item = _entry(c, kind)
    result = c.client.post(path, json=dict(header, items=[dict(item, price=2)]))
    oid = header['order_id'] = result.json['id']
    doc = c.w.db.session.get(model, oid)
    row, = doc.items
    row.quantity, row.price, row.amount, doc.total_amount = 1.2345, 1.005, 1.23, 9.99
    item.update(line_id=row.id, quantity=row.quantity, price=row.price)
    item.update(change)
    _mode(c, True)
    saved = document_post(c.client, path, json=dict(header, items=[item], prices_visible=True))
    assert saved.status_code == 200, saved.json
    docs, _ = _snapshot(c, model)
    assert docs[0][4][0][2:5] == expected
    assert docs[0][2] == expected[-1]


def test_stock_edit_quantity():
    from types import SimpleNamespace
    from services.document_line_values import stock_edit_quantity
    original = SimpleNamespace(quantity=1.2345)
    assert stock_edit_quantity(original, 1.2345, 1.23) == 1.2345
    assert stock_edit_quantity(None, 1.2345, 1.23) == 1.23
    assert stock_edit_quantity(original, 1.235, 1.24) == 1.24


def test_stock_edit_amounts():
    from types import SimpleNamespace
    from services.document_line_values import stock_edit_amounts
    original = SimpleNamespace(quantity=3.125, price=2, amount=6.24)
    assert stock_edit_amounts(original, 3.125, None, 77.77) == (2, 6.24, False)
    assert stock_edit_amounts(original, 3.125, 2, 2) == (2, 6.24, False)
    assert stock_edit_amounts(original, 3.125, 0, 0) == (0, 0, True)
    assert stock_edit_amounts(original, 3, None, 77.77) == (2, 6, True)
    assert stock_edit_amounts(None, 3, None, 77.77) == (77.77, 233.31, True)


@pytest.mark.parametrize('direction', ['transfer', 'other_in', 'other_out'])
def test_device_pre_rounding_input_cannot_bypass_whole_unit(price_docs, direction):
    c = price_docs
    w = c.w
    mat = w.db.session.get(w.Material, c.ids['material'])
    mat.unit.name = '台'
    w.db.session.commit()
    if direction == 'transfer':
        order = w.db.session.get(w.TransferOrder, c.ids['transfer'])
        path = '/transfer/save_table'
        item = dict(material_id=mat.id, code=mat.code, unit_id=mat.unit_id)
        data = dict(header=dict(from_warehouse=order.from_warehouse, to_warehouse=order.to_warehouse))
    else:
        path, _, data, item = _entry(c, direction)
    data.update(items=[dict(item, quantity=1, original_quantity='1.004', price=2)])
    before = w.StockTransaction.query.count()
    response = document_post(c.client, path, json=data)
    assert response.status_code == 400 and '整台' in response.json['msg'], response.json
    assert w.StockTransaction.query.count() == before
