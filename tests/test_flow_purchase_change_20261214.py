"""Changing a PO after the supplier's first promise is exhausted."""
from datetime import date, timedelta
from bs4 import BeautifulSoup

import app as w
from tests.test_project_equipment_http import _post, engineering_case, receipt_case
from tests.test_flow_chain_20261214 import _masters


def test_change_remainder_after_promised_batch(engineering_case):
    client, keys = engineering_case
    wh = keys[2]
    vendor, _ = _masters(keys)
    _post(client, '/purchase_order/save', dict(supplier_id=vendor,
          items=[dict(code='RETRY', quantity=100, price=1)]), 'new-po')
    with w.app.app_context():
        order = w.PurchaseOrder.query.one()
        oid, line = order.id, order.items[0].id
    path = f'/purchase_order/{oid}'
    endpoint = path + f'/lines/{line}/change'

    def form_data():
        page = client.get(path)
        assert page.status_code == 200
        doc = BeautifulSoup(page.data, 'html.parser')
        form = doc.find('form', action=endpoint)
        assert form, [f.get('action') for f in doc.find_all('form')]
        fields = {x['name']: x.get('value', '') for x in form.select('input[name]')}
        selected = form.select_one('select[name=warehouse_id] option[selected]')
        fields.update(warehouse_id=selected['value'] if selected else '', reason='供应商变更', action='save')
        return fields
    first = form_data()
    day = (date.today()+timedelta(days=1)).isoformat()
    first.update(warehouse_id=wh, receipt_date=day, confirmed_quantity=60)
    assert client.post(endpoint, data=first).status_code in (200,302,303)
    current = form_data()
    assert current['receipt_date'] == day and float(current['confirmed_quantity']) == 60
    receipt = _post(client, path+'/create_in_order', dict(warehouse_id=wh, items=[
                    dict(item_id=line, quantity=60)]), 'receive')
    _post(client, f"/in_order/{receipt['id']}/complete", {}, 'posted')
    change = form_data()
    assert (change['receipt_date'], change['warehouse_id'], change['confirmed_quantity']) == ('', '', '')
    partial = dict(change, warehouse_id=wh, receipt_date=day)
    response = client.post(endpoint, json=partial)
    assert response.status_code in (400, 409)
    with w.app.app_context():
        assert w.db.session.get(w.PurchaseOrderItem, line).quantity == 100
    change['quantity'] = 90
    response = client.post(endpoint, data=change)
    assert response.status_code in (200,302,303)
    with w.app.app_context():
        item = w.db.session.get(w.PurchaseOrderItem, line)
        assert item.quantity == 90 and item.received_quantity == 60
        assert item.confirmed_receipt_date is None and item.confirmed_warehouse_id is None
        assert w.Material.query.one().stock == 60
