"""A transfer line note edit must not change historical amounts or unknown prices."""
from datetime import date

import pytest

import app as w
from tests.document_revision_client import document_post
from tests.test_money_route_synthetic_20261109 import money_case, unchanged_inventory


@pytest.mark.parametrize('role', ['admin', 'warehouse'])
@pytest.mark.parametrize('enabled', [True, False])
@pytest.mark.parametrize('price,amount,entered,quantity', [
    (None, None, None, 1), (None, 29.42, None, 1), (29.42, None, None, 1),
    (29.42, 29.41, None, 1), (0, 0, None, 1), (3.56789, 3.57, None, 1),
    (29.42, 29.42, 35.5, 1), (29.42, 29.42, 0, 1), (29.42, 29.41, None, 2),
])
def test_update_transfer_item_keeps_recorded_values(money_case, role, enabled, price, amount, entered, quantity):
    c = money_case
    w.db.session.get(w.User, c.ids['user']).role = role
    order = w.TransferOrder(transfer_no='TR-NOTE', date=date.today(), from_warehouse=c.warehouse,
                            to_warehouse='合成金额乙仓', from_location=c.warehouse,
                            to_location='合成金额乙仓', status='pending')
    line = w.TransferOrderItem(material_id=c.ids['material'], unit_id=c.ids['unit'],
                               price=0, amount=0, quantity=1, remark='before')
    order.items.append(line)
    w.db.session.add(order)
    w.db.session.flush()
    line.price, line.amount = price, amount
    oid, lid = order.id, line.id
    w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
    w.db.session.commit()
    w.db.session.remove()
    old = w.db.session.get(w.TransferOrderItem, lid)
    assert (old.price, old.amount) == (price, amount)
    assert bool(w.price_dimension_enabled()) == enabled
    assert w.db.session.get(w.User, c.ids['user']).role == role

    data = dict(quantity=quantity, remark='after')
    if entered is not None:
        data['price'] = entered
    result = document_post(c.client, f'/transfer/{oid}/item/{lid}/update', data=data)
    assert result.status_code == 200 and result.json['status'] == 'success', result.json
    w.db.session.remove()
    saved = w.db.session.get(w.TransferOrder, oid)
    item, = saved.items
    assert saved.status == 'pending' and item.id == lid and item.material_id == c.ids['material']
    assert item.remark == 'after' and item.quantity == quantity
    unchanged_inventory(c)
    if quantity == 2:
        assert (item.price, item.amount) == (29.42, 58.84)
    elif enabled and entered is not None:
        assert (item.price, item.amount) == (entered, entered)
    else:
        assert (item.price, item.amount) == (price, amount)


@pytest.mark.parametrize('fields', [{}, {'quantity': '1.2345'}, {'quantity': '1.2345', 'price': '2'}])
@pytest.mark.parametrize('enabled', [True, False])
def test_transfer_note_preserves_actual_quantity_and_tail(money_case, fields, enabled):
    c = money_case
    doc = w.TransferOrder(transfer_no='TR-OLD', date=date.today(), from_warehouse=c.warehouse,
                          to_warehouse='合成金额乙仓', from_location=c.warehouse,
                          to_location='合成金额乙仓', status='pending')
    doc.items.append(w.TransferOrderItem(material_id=c.ids['material'], unit_id=c.ids['unit'],
                                         quantity=1.2345, price=2, amount=2.46))
    w.db.session.add(doc)
    w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
    w.db.session.commit()
    oid, lid = doc.id, doc.items[0].id
    response = document_post(c.client, f'/transfer/{oid}/item/{lid}/update', data=dict(fields, remark='note'))
    assert response.status_code == 200 and response.json['status'] == 'success'
    w.db.session.remove()
    row = w.db.session.get(w.TransferOrderItem, lid)
    unchanged_inventory(c)
    assert (row.quantity, row.price, row.amount, row.remark) == (1.2345, 2, 2.46, 'note')


def test_transfer_same_price_keeps_original_amount(money_case):
    c = money_case
    doc = w.TransferOrder(transfer_no='TR-TAIL', date=date.today(), from_warehouse=c.warehouse,
                          to_warehouse='合成金额乙仓', from_location=c.warehouse,
                          to_location='合成金额乙仓', status='pending')
    doc.items.append(w.TransferOrderItem(material_id=c.ids['material'], unit_id=c.ids['unit'],
                                         quantity=1, price=2, amount=1.99))
    w.db.session.add(doc)
    w.db.session.commit()
    oid, lid = doc.id, doc.items[0].id
    response = document_post(c.client, f'/transfer/{oid}/item/{lid}/update',
                             data=dict(quantity=1, price=2, remark='same'))
    assert response.status_code == 200 and response.json['status'] == 'success'
    w.db.session.remove()
    row = w.db.session.get(w.TransferOrderItem, lid)
    unchanged_inventory(c)
    assert (row.quantity, row.price, row.amount, row.remark) == (1, 2, 1.99, 'same')
