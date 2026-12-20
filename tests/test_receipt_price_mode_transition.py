"""Old pages must not submit receipt or issue rows under a different price mode."""
from datetime import date
import re

import pytest

from tests.template_config import read_config
from tests.test_money_route_synthetic_20261109 import money_case, unchanged_inventory
from tests.test_purchase_edit_history_20261113 import history


FORMS = {
    'purchase': '采购入库', 'other_in': '其他入库', 'product_in': '产品入库',
    'sale': '销售出库', 'other_out': '其他出库', 'issue': '领料单', 'purchase_return': '采购退货出库',
}


def _entry(c, kind):
    w = c.w
    w.db.session.get(w.Material, c.ids['material']).price = 77.77
    inbound = kind in ('purchase', 'other_in', 'product_in')
    header = dict(warehouse_id=c.wh1, date=date.today().isoformat(), business_type=FORMS[kind],
                  purpose='合成单据', remark='original')
    item = dict(code='B-M', quantity=1)
    if kind == 'purchase':
        _, line_id, _, source = history(c, price=29.42, quantity=4, amount=117.68)
        header['supplier_id'] = source['supplier_id']
        item['source_purchase_order_item_id'] = line_id
    elif kind == 'sale':
        header.update(customer='合成金额客户', customer_id=c.customer)
    elif kind == 'purchase_return':
        supplier = w.Supplier(code='V-RETURN', name='合成退货供应商')
        w.db.session.add(supplier)
        w.db.session.flush()
        receipt = w.InOrder(order_no='IN-RETURN', business_type='采购入库', supplier_id=supplier.id,
                            date=date.today(), status='completed', warehouse=c.warehouse, operator_id=c.ids['user'])
        line = w.InOrderItem(material_id=c.ids['material'], quantity=5, price=29.42, amount=147.10)
        receipt.items.append(line)
        w.db.session.add(receipt)
        w.db.session.flush()
        header.update(supplier_id=supplier.id, customer=supplier.name, source_in_order_id=receipt.id)
        item['source_in_order_item_id'] = line.id
    w.db.session.commit()
    return ('/in_order/add', w.InOrder, header, item) if inbound else ('/out_order/add', w.OutOrder, header, item)


def _mode(c, enabled):
    c.w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
    c.w.db.session.commit()
    c.w.db.session.remove()
    assert bool(c.w.price_dimension_enabled()) == enabled


def _snapshot(c, model):
    w = c.w
    w.db.session.remove()
    docs = [(o.id, o.status, o.total_amount, o.remark,
             [(i.id, i.material_id, i.quantity, i.price, i.amount, getattr(i, 'source_purchase_order_item_id', None),
               getattr(i, 'source_in_order_item_id', None))
              for i in o.items]) for o in model.query.all()]
    reserved = [(row.id, row.received_quantity) for row in w.PurchaseOrderItem.query.all()]
    unchanged_inventory(c)
    return docs, reserved


@pytest.mark.parametrize('kind', FORMS)
@pytest.mark.parametrize('opened', [False, True])
@pytest.mark.parametrize('editing', [True, False])
def test_receipt_or_issue_rejects_changed_price_mode(money_case, kind, opened, editing):
    c = money_case
    path, model, header, item = _entry(c, kind)
    inbound = model is c.w.InOrder
    page_url = f'{path}?type={kind}'
    if editing:
        created = c.client.post(path, json=dict(header, items=[dict(item, price=61.45)]))
        assert created.status_code == 200 and created.json['status'] == 'success', created.json
        oid = header['order_id'] = created.json['id']
        page_url += f'&order_id={oid}'
    _mode(c, opened)
    before = _snapshot(c, model)
    page = c.client.get(page_url)
    assert page.status_code == 200
    config = read_config(page.text, 'in-order-add-data' if inbound else 'outAddConfigData')
    assert config['pricesVisible' if inbound else 'priceDimensionEnabled'] is opened
    headers = {}
    if editing:
        # Previously served forms have a document revision but no explicit mode marker.
        token = re.search(r'<meta name="document-revision" content="([^"]+)"', page.text)
        assert token
        headers['X-WMS-Document-Revision'] = token.group(1)
        row, = config['editItems']
        assert row['material_code'] == 'B-M' and row['quantity'] == 1
        assert before[0][0][4][0][3:5] == (61.45, 61.45)
        if inbound:
            item['line_id'] = row['line_id']
        elif not opened:
            item['out_order_item_id'] = row['out_order_item_id']
        assert row.get('price') == (61.45 if opened else None)
    else:
        header['prices_visible'] = opened
        if not inbound and not opened:
            item['out_order_item_id'] = None
    if opened:
        item['price'] = 61.45
    _mode(c, not opened)
    response = c.client.post(path, json=dict(header, items=[item], remark='changed'), headers=headers)
    assert response.status_code == 409 and response.json['status'] == 'error', response.json
    assert _snapshot(c, model) == before


@pytest.mark.parametrize('kind', FORMS)
@pytest.mark.parametrize('enabled,marked,send_zero', [
    (False, True, False), (True, True, True), (True, False, False), (True, False, True),
])
def test_matching_page_and_legacy_requests_keep_zero_and_omitted_price_contract(
        money_case, kind, enabled, marked, send_zero):
    c = money_case
    path, model, header, item = _entry(c, kind)
    _mode(c, enabled)
    if marked:
        header['prices_visible'] = enabled
        if model is c.w.OutOrder and not enabled:
            item['out_order_item_id'] = None
    if send_zero:
        item['price'] = 0
    result = c.client.post(path, json=dict(header, items=[item]))
    assert result.status_code == 200 and result.json['status'] == 'success', result.json
    docs, reserved = _snapshot(c, model)
    order, = docs
    row, = order[-1]
    expected = 29.42 if kind == 'purchase' else 77.77
    if send_zero or (enabled and model is c.w.InOrder):
        expected = 0
    assert order[1:3] == ('pending', expected)
    assert row[2:5] == (1, expected, expected)
    if kind == 'purchase':
        assert row[5] == item['source_purchase_order_item_id']
        assert reserved == [(row[5], 1)]
    if kind == 'purchase_return':
        assert row[6] == item['source_in_order_item_id']


@pytest.mark.parametrize('direction,expression', [
    ('in_order', 'receiptPage.pricesVisible !== false'),
    ('out_order', '!salesQuantityOnly'),
])
def test_new_inventory_page_posts_its_price_mode(direction, expression):
    """Read the payload sent by submitForm, not unrelated price toggles or comments."""
    from pathlib import Path

    from tests.frontend_page_source import page_source

    template = Path(__file__).resolve().parents[1] / 'app' / 'templates' / f'{direction}_add.html'
    source = page_source(template)
    submit = re.search(r'^function submitForm\(.*?^\}', source, re.MULTILINE | re.DOTALL)
    assert submit
    body = submit.group()
    payload = re.search(r'^([ \t]*)const data = \{\n(.*?)^\1\};', body, re.MULTILINE | re.DOTALL)
    assert payload
    posting = body[payload.end():]
    assert f"WMS.api.postRaw('/{direction}/add', data," in posting
    fields = [line.rstrip(',') for line in payload.group(2).splitlines()]
    indent = next(line[:line.index('order_id:')] for line in fields if line.strip().startswith('order_id:'))
    assert indent + 'items: items' in fields
    prices = [line for line in fields if line.startswith(indent + 'prices_visible:')]
    assert prices == [indent + f'prices_visible: {expression}']
    assert not re.search(r'(\bdata\.prices_visible\s*=|delete\s+data\.prices_visible)', posting)
