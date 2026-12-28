"""BUG-2026-12-27-023. Replay must still identify this exact allocation."""
from urllib.parse import urlsplit

import pytest
import app as w

from tests.document_revision_client import document_post
from tests.test_auto_push_requisition import _login, _reset_db, _seed
from tests.test_product_receipt_sales_conversion import convert, product_sale_case, receipt_case


@pytest.fixture
def receipt():
    with w.app.app_context():
        _reset_db()
        supplier = _seed()
        customer = w.Customer(code='REPLAY', name='重试客户')
        w.db.session.add(customer)
        w.db.session.commit()
        customer_id = customer.id
    client = w.app.test_client()
    _login(client)

    def create(quantity, key, target='requisition', kind='采购入库'):
        body = dict(business_type=kind, warehouse='自动领料仓', auto_push_requisition=False,
                    items=[dict(code='AUTO_MAT', quantity=quantity, price=12)])
        if kind == '采购入库':
            body['supplier_id'] = supplier
        order = client.post('/in_order/add', json=body).json
        assert order['status'] == 'success', order
        path = f"/in_order/{order['id']}"
        assert client.post(path + '/complete?force=1').json['status'] == 'success'
        with w.app.app_context():
            line = w.db.session.get(w.InOrder, order['id']).items[0].id
        return path + '/push', dict(target_type=target, request_id=key, purpose='合成出库',
                                    customer_id=customer_id, reason='售后', items=[
                                        dict(source_item_id=line, quantity=quantity - 3)])
    return client, create


def conflict(response):
    assert response.status_code == 409, response.json
    assert response.json['status'] == 'error' and not response.json.get('url')
    assert 'id' not in response.json and 'order_no' not in response.json


def test_released_request_never_follows_recycled_target(receipt):
    client, create = receipt
    path, body = create(5, 'first')
    first = client.post(path, json=body).json
    assert first['status'] == 'success'
    assert client.post(path, json=body).json['replayed']
    assert document_post(client, urlsplit(first['url']).path + '/delete').json['status'] == 'success'
    gone = client.post(path, json=body)
    path2, second = create(7, 'independent')
    new = client.post(path2, json=second).json
    assert new['id'] == first['id'] and new['order_no'] != first['order_no']
    recycled = client.post(path, json=body)
    with w.app.app_context():
        current = w.OutOrder.query.one()
        assert current.items[0].quantity == 4
        current.order_no = first['order_no']
        w.db.session.commit()
    same_number = client.post(path, json=body)
    for response in (recycled, same_number, gone):
        conflict(response)
    with w.app.app_context():
        assert w.OutOrder.query.one().items[0].quantity == 4
        assert w.DocumentPushLine.query.count() == 2
        assert w.Material.query.one().stock == 12
        assert [x.quantity for x in w.StockTransaction.query.order_by(w.StockTransaction.id)] == [5, 7]


@pytest.mark.parametrize('target,kind', [('requisition', '采购入库'), ('other_out', '其他入库'),
                                         ('after_sale_out', '采购入库')])
def test_verified_push_target(receipt, target, kind):
    client, create = receipt
    path, body = create(5, 'retry', target, kind)
    first = client.post(path, json=body).json
    assert first['status'] == 'success', first
    replay = client.post(path, json=body).json
    assert replay['replayed'] and replay['url'] == first['url']
    conflict(client.post(path, json=dict(body, target_type='other_out' if target == 'requisition' else 'requisition')))
    conflict(client.post(path, json=dict(body, items=[dict(body['items'][0], quantity=1)])))
    with w.app.app_context():
        w.DocumentPushLine.query.one().target_item_id = 99999
        w.db.session.commit()
    conflict(client.post(path, json=body))
    with w.app.app_context():
        assert w.DocumentPushLine.query.count() == w.StockTransaction.query.count() == 1
        order = w.db.session.get(w.InOrder, w.DocumentPushLine.query.one().source_document_id)
        with w.app.test_request_context():
            assert w._in_order_push_history(order)[0]['url'] is None


@pytest.mark.parametrize('field,value', [('source_document_no', 'OLD'), ('target_document_no', 'OLD'),
                                         ('target_document_id', 99999), ('pushed_quantity', 10),
                                         ('source_item_id', 99999), ('status', 'released')])
def test_stale_allocation_rejected_without_recreating(receipt, field, value):
    client, create = receipt
    path, body = create(5, 'retry')
    assert client.post(path, json=body).json['status'] == 'success'
    with w.app.app_context():
        setattr(w.DocumentPushLine.query.one(), field, value)
        w.db.session.commit()
    conflict(client.post(path, json=body))
    with w.app.app_context():
        assert w.OutOrder.query.count() == 1 and w.StockTransaction.query.count() == 1


def test_sales_conversion_checks_every_link(product_sale_case):
    client, source_id, _ = product_sale_case
    assert convert(client, source_id).status_code == 200
    with w.app.app_context():
        links = w.DocumentPushLine.query.order_by(w.DocumentPushLine.id).all()
        assert len(links) == 2
        links[-1].target_item_id = links[0].target_item_id
        w.db.session.commit()
    response = convert(client, source_id)
    assert response.status_code == 409 and 'out_order_id' not in response.json
    with w.app.app_context():
        assert w.OutOrder.query.count() == 1
