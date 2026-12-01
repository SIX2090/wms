"""Inventory audit regressions for outbound messages and other receipt purpose."""
from bs4 import BeautifulSoup
import pytest

from tests.test_browser_audit_workflows_20261027 import _warehouses
from tests.test_web_document_idempotency import receipt_case


@pytest.mark.parametrize(('types', 'expected'), [
    (('领料单',), '领料单'),
    (('其他出库',), '其他出库单'),
    (('销售出库',), '销售出库单'),
    (('采购退货出库',), '采购退货出库单'),
    (('其他出库', '领料单'), '出库单'),
])
def test_batch_delete_names_the_selected_documents(bom_case, types, expected):
    from app import OutOrder, StockTransaction, db

    client, _ = bom_case
    warehouse, _ = _warehouses()
    orders = [OutOrder(order_no=f'AUD-DELETE-{index}', status='pending', business_type=kind,
                       warehouse=warehouse.name) for index, kind in enumerate(types)]
    remaining = OutOrder(order_no='AUD-KEEP', status='pending', business_type='其他出库', warehouse=warehouse.name)
    db.session.add_all([*orders, remaining])
    db.session.commit()
    response = client.post('/out_order/batch_delete', json={'ids': [order.id for order in orders]})
    assert response.status_code == 200, response.json
    assert response.json['deleted'] == len(orders)
    assert f'{len(orders)} 张{expected}' in response.json['msg']
    assert OutOrder.query.one().id == remaining.id
    assert StockTransaction.query.count() == 0


@pytest.mark.parametrize(('kind', 'expected'), [('其他出库', '其他出库单'), ('领料单', '领料单')])
def test_batch_complete_names_the_selected_document_and_posts_once(bom_case, kind, expected):
    from app import Material, OutOrder, OutOrderItem, StockTransaction, db

    client, ids = bom_case
    warehouse, _ = _warehouses()
    orders = [OutOrder(order_no=f'AUD-COMPLETE-{index}', status='pending', business_type=kind,
                       warehouse=warehouse.name) for index in range(2)]
    db.session.add_all([*orders, StockTransaction(material_id=ids['material'], warehouse_id=warehouse.id,
                                                location=warehouse.name, transaction_type='in', quantity=10)])
    db.session.flush()
    selected_id = orders[1].id
    db.session.add(OutOrderItem(out_order_id=selected_id, material_id=ids['material'],
                                quantity=1, price=5, amount=5))
    db.session.commit()
    response = client.post('/out_order/batch_complete', json={'ids': [selected_id], 'force': True})
    assert response.status_code == 200, response.json
    assert response.json['completed'] == 1
    assert f'1 张{expected}' in response.json['msg']
    assert [order.status for order in orders] == ['pending', 'completed']
    assert db.session.get(Material, ids['material']).stock == 9
    movement = StockTransaction.query.filter_by(reference_type='out_order', reference_id=selected_id).one()
    assert (movement.warehouse_id, movement.quantity) == (warehouse.id, -1)

    blocked = client.post('/out_order/batch_delete', json={'ids': [selected_id]})
    assert blocked.status_code == 400
    assert expected in blocked.json['msg'] and orders[1].order_no in blocked.json['msg']
    repeat = client.post('/out_order/batch_complete', json={'ids': [selected_id]})
    assert repeat.status_code == 400 and repeat.json['completed'] == 0
    assert expected in repeat.json['msg']
    assert db.session.get(Material, ids['material']).stock == 9


@pytest.mark.parametrize(('ownership', 'expected'), [
    ((False,), '其他入库'),
    ((True,), '客供料入库'),
    ((False, True), '含客供料的其他入库'),
])
def test_other_receipt_form_persists_purpose_from_actual_lines(receipt_case, ownership, expected):
    from app import Customer, InOrder, Material, StockTransaction, app, db

    client, payload = receipt_case
    page = client.get('/other_in_order/add')
    assert page.status_code == 200
    purpose = BeautifulSoup(page.data, 'html.parser').select_one('input[name="purpose"]')['value']
    with app.app_context():
        if any(ownership):
            customer = Customer(code='OWNERSHIP-AUDIT', name='审计客供方')
            db.session.add(customer)
            db.session.commit()
            payload['customer_id'] = customer.id
    payload.update(business_type='其他入库', purpose=purpose,
                   items=[{'code': 'RETRY', 'quantity': 1, 'price': 0, 'is_customer_supplied': supplied}
                          for supplied in ownership])
    response = client.post('/in_order/add', json=payload)
    assert response.status_code == 200, response.json
    order_id = response.json['id']
    complete = client.post(f'/in_order/{order_id}/complete?force=1')
    assert complete.status_code == 200, complete.json
    with app.app_context():
        order = db.session.get(InOrder, order_id)
        assert (order.status, order.customer_id) == ('completed', payload.get('customer_id'))
        assert [item.is_customer_supplied for item in order.items] == list(ownership)
        assert db.session.get(Material, order.items[0].material_id).stock == len(ownership)
        movements = StockTransaction.query.filter_by(reference_type='in_order', reference_id=order_id).all()
        assert sum(movement.quantity for movement in movements) == len(ownership)
        assert order.purpose == expected
    detail = client.get(f'/in_order/{order_id}')
    assert expected in BeautifulSoup(detail.data, 'html.parser').get_text()
