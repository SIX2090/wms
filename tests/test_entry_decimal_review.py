"""Actual input, server-side preview, cancellation and confirmed import in the synthetic profile."""
from datetime import date
from decimal import Decimal

import pytest

from tests.test_money_route_synthetic_20261109 import money_case, unchanged_inventory
from tests.test_sales_contract_identity_20261213 import _post_excel


def test_review_import_decimals(money_case):
    c = money_case
    w = c.w
    row = ['SO-TRACE', '合成金额客户', c.warehouse, 'B-M', 3.125, 1.005, 'CNY', date.today().isoformat()]
    first = _post_excel(c, [row])
    assert first.status_code == 409 and first.json['code'] == 'DECIMAL_REVIEW', first.json
    assert first.headers['X-WMS-Decimal-Review'] == '1'
    assert '3.125 → 3.13' in first.json['msg'] and '1.005 → 1.01' in first.json['msg']
    assert w.SalesOrder.query.count() == 0
    token = first.json['confirmation']
    different = _post_excel(c, [row[:4] + [2.555] + row[5:]], decimal_confirmation=token)
    assert different.status_code == 409 and '2.555 → 2.56' in different.json['msg']
    assert w.SalesOrder.query.count() == 0
    result = _post_excel(c, [row], decimal_confirmation=token)
    assert result.status_code == 200 and result.json['item_count'] == 1, result.json
    w.db.session.remove()
    order = w.SalesOrder.query.one()
    line, = order.items
    assert (line.quantity, line.price, line.amount) == (3.13, 1.01, Decimal('3.16'))
    assert line.untaxed_price == .89
    assert order.total_amount == line.amount and order.status == 'draft'
    unchanged_inventory(c)


@pytest.mark.parametrize('quantity,price,expected', [
    ('1.15', '2', (1.15, 2, '2.30')), ('3.125', '2', (3.13, 2, '6.26')),
    ('1.2345', '1.005', (1.23, 1.01, '1.24')), ('3', '1.005', (3, 1.01, '3.03')),
])
def test_new_sales_quantity_and_price(money_case, quantity, price, expected):
    c = money_case
    payload = dict(customer_id=c.customer, warehouse_id=c.wh1, date=date.today().isoformat(),
                   items=[dict(code='B-M', quantity=quantity, price=price, tax_rate='.13')])
    response = c.client.post('/sales/add', json=payload)
    assert response.status_code == 200, response.json
    c.w.db.session.remove()
    order = c.w.SalesOrder.query.one()
    row, = order.items
    assert (row.quantity, row.price, row.amount) == (expected[0], expected[1], Decimal(expected[2]))
    assert row.untaxed_price == (1.77 if expected[1] == 2 else .89)
    assert row.amount == order.total_amount
    unchanged_inventory(c)


def test_new_quote_rounding(money_case):
    c = money_case
    today = date.today().isoformat()
    r = c.client.post('/sales/quotes/save', json=dict(customer_id=c.customer, date=today, valid_until=today,
        currency='CNY', items=[dict(code='B-M', quantity=1.235, price=1.005, tax_rate=.13)]))
    assert r.status_code == 200, r.json
    from models import SalesQuotation
    c.w.db.session.remove()
    line, = SalesQuotation.query.one().items
    assert (line['quantity'], line['price'], line['amount']) == (1.24, 1.01, 1.25)
    unchanged_inventory(c)


def test_sales_entry_quantity():
    from services.sales_report_analytics import sales_entry_quantity
    assert sales_entry_quantity(1.005, 5, 1) == 1.01
    assert sales_entry_quantity(1.005, 5.001, 1) == 1.005
    assert sales_entry_quantity(.0005, 5, 4.9995) == .0005
    with pytest.raises(ValueError):
        sales_entry_quantity(.004, 5, 1)
    with pytest.raises(ValueError):
        sales_entry_quantity(.00015, 5, 4.9995)


def test_native_new_lines_keep_original_device_check(money_case):
    c = money_case
    from services.mobile_payloads import parse_api_lines
    for raw, expected in [('1.005', 1.01), ('1.23456', 1.23), (3.125, 3.13)]:
        lines, error = parse_api_lines({'lines': [{'code': 'B-M', 'quantity': raw}]})
        assert not error and lines[0][1] == expected
    lines, error = parse_api_lines({'lines': [{'code': 'B-M', 'quantity': '.004'}]})
    assert not lines and error
    unchanged_inventory(c)


def test_review_paste_decimals(money_case):
    from services.entry_precision import review_paste_decimals
    content = 'B-M,3.125,1.005\nB-M\t2.345\t2'
    with money_case.w.app.test_request_context('/transfer/1', method='POST', json={'content': content}):
        response, status = review_paste_decimals(content)
        assert status == 409 and response.json['code'] == 'DECIMAL_REVIEW'
        assert '第 1 行数量 3.125 → 3.13' in response.json['msg']
        assert '第 1 行单价 1.005 → 1.01' in response.json['msg']
        assert '第 2 行数量 2.345 → 2.35' in response.json['msg']
        token = response.json['confirmation']
    with money_case.w.app.test_request_context('/transfer/1', method='POST', json={'content': content},
                                               headers={'X-WMS-Decimal-Confirmation': token}):
        assert review_paste_decimals(content) is None
        assert review_paste_decimals(content.replace('B-M', 'B-T'))[1] == 409
    unchanged_inventory(money_case)


def test_sheet_rounding_after_piece_validation():
    from services.project_bom_sheet import _amount
    assert _amount('1.005', False, 1) == Decimal('1.01')
    assert _amount('1.23456', False, 1) == Decimal('1.23')
    for raw, whole in [('1.004', True), ('0.004', False)]:
        with pytest.raises(ValueError):
            _amount(raw, whole, 1)


def test_existing_quote_with_repeated_materials(money_case):
    from models import SalesQuotation
    from routes.sales_quote import quote_revision
    c = money_case
    today = date.today().isoformat()
    data = dict(customer_id=c.customer, date=today, valid_until=today, currency='CNY',
                items=[dict(code='B-M', quantity=q, price=2, tax_rate=.13) for q in [1, 2]])
    saved = c.client.post('/sales/quotes/save', json=data)
    assert saved.status_code == 200, saved.json
    c.w.db.session.remove()
    quote = SalesQuotation.query.one()
    originals = [(1.2345, 2.47), (2.3456, 4.69)]
    quote.items = [dict(line, quantity=q, amount=a) for line, (q, a) in zip(quote.items, originals)]
    c.w.db.session.commit()
    data.update(revision=quote_revision(quote, quote.operator_id), notes='合成备注')
    for line, (q, a) in zip(data['items'], originals):
        line['quantity'] = q
    updated = c.client.post(f'/sales/quotes/{quote.id}/save', json=data)
    assert updated.status_code == 200, updated.json
    c.w.db.session.remove()
    assert [(row['quantity'], row['amount']) for row in SalesQuotation.query.one().items] == originals
    quote = SalesQuotation.query.one()
    data.update(revision=quote_revision(quote, quote.operator_id))
    data['items'][0]['price'] = 3
    updated = c.client.post(f'/sales/quotes/{quote.id}/save', json=data)
    assert updated.status_code == 200, updated.json
    c.w.db.session.remove()
    assert [(row['quantity'], row['amount']) for row in SalesQuotation.query.one().items] == [
        (1.2345, 3.70), (2.3456, 4.69)]
    unchanged_inventory(c)


def test_device_precedes_paste_review(money_case):
    c = money_case
    m = c.w.db.session.get(c.w.Material, c.ids['material'])
    m.unit.name = '台'
    c.w.db.session.commit()
    from services.entry_precision import review_paste_decimals
    with c.w.app.test_request_context('/transfer/1', method='POST', json={'content': 'B-M,1.004,2'}):
        response, status = review_paste_decimals('B-M,1.004,2')
        assert status == 400 and '整台' in response.json['msg']
    unchanged_inventory(c)


def test_requisition_same_quantity_preserves_source():
    from services.mobile_requisition_service import validate_mobile_requisition_overrides
    for qty in (1.2345, .0045):
        ok, data, error = validate_mobile_requisition_overrides(
            [dict(item_id=1, quantity=qty)], {1: dict(quantity=qty)})
        assert ok and not error and data['updates'][1] == qty and not data['changed']
    ok, data, _ = validate_mobile_requisition_overrides(
        [dict(item_id=1, quantity=1.235)], {1: dict(quantity=1.2345)})
    assert ok and data['updates'][1] == 1.24 and data['changed']


def test_new_copy_reviews_source_precision(money_case):
    c = money_case
    payload = dict(customer_id=c.customer, warehouse_id=c.wh1, date=date.today().isoformat(),
                   items=[dict(code='B-M', quantity=1, price=2, tax_rate='.13')])
    assert c.client.post('/sales/add', json=payload).status_code == 200
    source = c.w.SalesOrder.query.one()
    source.items[0].quantity = 3.125
    c.w.db.session.commit()
    url = f'/sales/{source.id}/copy'
    review = c.client.post(url)
    assert review.status_code == 409 and '3.125 → 3.13' in review.json['msg'], review.json
    assert c.w.SalesOrder.query.count() == 1
    copied = c.client.post(url, headers={'X-WMS-Decimal-Confirmation': review.json['confirmation']})
    assert copied.status_code == 200, copied.json
    c.w.db.session.remove()
    original, duplicate = c.w.SalesOrder.query.order_by(c.w.SalesOrder.id).all()
    assert original.items[0].quantity == 3.125
    assert (duplicate.items[0].quantity, duplicate.items[0].amount) == (3.13, Decimal('6.26'))
    unchanged_inventory(c)


@pytest.mark.parametrize('mode', ['full', 'selected', 'partial'])
def test_purchase_source_receipt_settles_exactly(money_case, mode):
    from tests.test_purchase_edit_history_20261113 import history
    from tests.document_revision_client import document_post
    c = money_case
    w = c.w
    oid, item_id, _, _ = history(c, quantity=1.2345, price=2, amount=2.47)
    endpoint = f'/purchase_order/{oid}/create_in_order'
    def push(qty):
        if mode == 'selected':
            return c.client.post('/purchase_order/create_in_order_from_selection', json=dict(
                warehouse_id=c.wh1, items=[dict(purchase_order_item_id=item_id, quantity=qty)]))
        return c.client.post(endpoint, json=dict(warehouse_id=c.wh1, **(
            {} if qty is None else dict(items=[dict(item_id=item_id, quantity=qty)]))))
    def counter():
        w.db.session.remove()
        return w.db.session.get(w.PurchaseOrderItem, item_id).received_quantity
    def post(doc, action):
        result = document_post(c.client, f'/in_order/{doc}/{action}', json={})
        assert result.status_code == 200 and result.json['status'] == 'success', result.json
    docs = []
    amounts = [1.2345] if mode == 'full' else [1.23, .0045]
    for qty in amounts:
        receipt = push(None if mode == 'full' else qty)
        assert receipt.status_code == 200 and receipt.json['status'] == 'success', receipt.json
        doc = receipt.json['id']
        docs.append(doc)
        w.db.session.remove()
        row, = w.db.session.get(w.InOrder, doc).items
        assert row.source_purchase_order_item_id == item_id and row.quantity == qty
        post(doc, 'complete')
        w.db.session.remove()
        tx, = w.StockTransaction.query.filter_by(reference_type='in_order', reference_id=doc).all()
        assert tx.quantity == qty and tx.warehouse_id == c.wh1
    assert counter() == 1.2345
    assert w.db.session.get(w.PurchaseOrder, oid).status == 'completed'
    assert w.StockTransaction.query.filter_by(warehouse_id=c.wh2).count() == 1
    assert push(.01).json['status'] == 'error'
    for doc in reversed(docs):
        post(doc, 'revert')
        post(doc, 'delete')
    assert counter() == 0
    assert w.db.session.get(w.PurchaseOrder, oid).status == 'pending'
    assert sum(t.quantity for t in w.StockTransaction.query.filter_by(warehouse_id=c.wh1)) == pytest.approx(5)


def test_stock_review_follows_column_key_not_caption(money_case, monkeypatch):
    from services import entry_precision
    monkeypatch.setitem(entry_precision._FIELDS, 'safety_stock', '预警下限')
    with money_case.w.app.test_request_context('/material/import', method='POST'):
        result, status = entry_precision._review(
            '物料', [[1.025, 2.055]], 2, {'safety_stock': 0, 'min_stock': 1})
        assert status == 409
        assert '预警下限 1.025 → 2.06' in result.json['msg']
        assert '最低库存 2.055 → 2.06' in result.json['msg']
