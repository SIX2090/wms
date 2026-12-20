"""Purchase selector keeps remaining quantities public to readers and prices mode-dependent."""
import pytest

from tests.test_purchase_selection_search_scope import selection_case


@pytest.mark.parametrize('role', ['admin', 'warehouse', 'purchase', 'finance'])
def test_purchase_selector_price_mode_in_both_item_collections(selection_case, role):
    w, client, ids = selection_case
    w.User.query.filter_by(username='selection-fixture').one().role = role
    line = w.db.session.get(w.PurchaseOrderItem, ids['items'][1])
    line.price, line.amount, line.received_quantity = 617.23, 6172.30, 3
    w.db.session.commit()
    for enabled in (True, False, True):
        w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
        w.db.session.commit()
        for query in (dict(page=2, limit=1), dict(search='M2'), dict(purchase_order_id=ids['orders'][1])):
            reply = client.get('/api/purchase_order/selectable', query_string=query)
            assert reply.status_code == 200 and reply.json['status'] == 'success'
            order, = reply.json['orders']
            flat, = reply.json['items']
            assert order['id'] == ids['orders'][1] and order['items'] == [flat]
            assert flat['purchase_order_item_id'] == ids['items'][1] and flat['material_code'] == 'M2'
            assert (flat['quantity'], flat['received_quantity'], flat['remaining_quantity']) == (10, 3, 7)
            if enabled:
                assert (flat['price'], flat['amount']) == (617.23, 4320.61)
            else:
                assert '617.23' not in reply.text and '4320.61' not in reply.text
                assert flat['price'] == 0 and flat['amount'] == 0
    w.db.session.expire_all()
    original = w.db.session.get(w.PurchaseOrderItem, ids['items'][1])
    assert (original.price, original.amount, original.received_quantity) == (617.23, 6172.30, 3)
