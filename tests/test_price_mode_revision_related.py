"""A page loaded under another price mode cannot change a saved line on a remark-only edit."""
import re

import pytest

from tests import test_after_sale_history_20261113 as after_sale
from tests import test_purchase_edit_history_20261113 as purchase
from tests import test_sales_edit_history_20261113 as sales
from tests.template_config import read_config
from tests.test_money_route_synthetic_20261109 import money_case, unchanged_inventory


@pytest.mark.parametrize('kind,service,config,hidden,complete', [
    ('purchase_order', purchase, 'purchase-order-add-config', '', False),
    ('after_sale_out', after_sale, 'after-sale-out-add-config', 0, False),
    ('after_sale_out', after_sale, 'after-sale-out-add-config', 0, True),
    ('sales', sales, 'sales-order-edit-config', '', False),
])
@pytest.mark.parametrize('opened', [False, True])
def test_related_edit_rejects_changed_price_mode_and_accepts_fresh_page(
        money_case, kind, service, config, hidden, complete, opened):
    c = money_case
    w = c.w
    w.db.session.get(w.Material, c.ids['material']).price = 77.77
    oid, *_, payload = service.history(c, quantity=1)
    edit_url = f'/{kind}/{oid}/edit'
    post_url = {'purchase_order': '/purchase_order/save', 'after_sale_out': '/after_sale_out/add',
                'sales': edit_url}[kind]
    model = {'purchase_order': w.PurchaseOrder, 'after_sale_out': w.AfterSaleOutOrder, 'sales': w.SalesOrder}[kind]
    original, = payload['items']
    payload['remark'] = 'only header changed'
    if kind == 'after_sale_out':
        original['remark'] = 'original line'

    def mode(enabled):
        w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
        w.db.session.commit()
        w.db.session.remove()
        assert bool(w.price_dimension_enabled()) == enabled

    def state():
        w.db.session.remove()
        doc = w.db.session.get(model, oid)
        return service.snapshot(c, oid), doc.status, doc.remark

    def read_page(enabled):
        response = c.client.get(edit_url)
        assert response.status_code == 200
        token = re.search(r'<meta name="document-revision" content="([^"]+)"', response.text)
        assert token
        row, = read_config(response.text, config)['existingItems' if kind == 'sales' else 'initialItems']
        assert row['line_id'] == original['line_id'] and row['quantity'] == 1
        expected = float(original['price']) if enabled else None
        assert row.get('price') == expected
        # The editors submit a blank input for purchase/sales and numeric zero for after-sales.
        item = dict(original, price=original['price'] if enabled else hidden)
        return dict(json=dict(payload, items=[item]), headers={'X-WMS-Document-Revision': token.group(1)})

    mode(opened)
    before = state()
    stale = read_page(opened)
    if complete:
        # Also exercise the browser's save-and-complete button on a stale after-sales page.
        stale['json']['save_and_complete'] = True
    mode(not opened)
    rejected = c.client.post(post_url, **stale)
    assert rejected.status_code == 409 and rejected.json['code'] == 'DOCUMENT_EDIT_CONFLICT', rejected.json
    assert state() == before
    unchanged_inventory(c)

    saved = c.client.post(post_url, **read_page(not opened))
    assert saved.status_code == 200 and saved.json['status'] == 'success', saved.json
    assert state() == (before[0], before[1], 'only header changed')
    unchanged_inventory(c)
