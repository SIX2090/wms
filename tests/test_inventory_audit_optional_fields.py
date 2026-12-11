"""Regression for empty optional values in inventory documents."""

import re
from datetime import date

import pytest

import app as w
from tests.document_revision_client import document_post
from tests.test_browser_audit_20261029_repairs import Elements, audit_case  # noqa: F401


@pytest.mark.parametrize('business_type', ['其他出库', '领料单', '销售出库'])
@pytest.mark.parametrize('picker', [None, '陈 & 刘'])
def test_quantity_edit_preserves_picker(audit_case, business_type, picker):
    client, ids = audit_case
    customer = '合成销售客户' if business_type == '销售出库' else None
    with w.app.app_context():
        order = w.OutOrder(order_no='AUD-OPTIONAL-PICKER', business_type=business_type,
                           warehouse='验收甲仓', picker=picker, customer=customer, status='pending')
        order.items.append(w.OutOrderItem(material_id=ids['material'], quantity=1, price=3, amount=3))
        w.db.session.add(order)
        w.set_system_setting('sales_outbound_requires_order', '0')
        w.db.session.commit()
        order_id = order.id

    edit_url = f'/out_order/add?order_id={order_id}'
    rendered = client.get(edit_url)
    assert rendered.status_code == 200
    actual_picker = next(attrs['value'] for tag, attrs in Elements(rendered.text).elements
                         if tag == 'input' and attrs.get('name') == 'picker')
    assert actual_picker == (picker or '')

    saved = document_post(client, '/out_order/add', json={
        'order_id': order_id,
        'date': date.today().isoformat(),
        'business_type': business_type,
        'customer': customer,
        'warehouse_id': ids['first'],
        'picker': actual_picker,
        'items': [{'code': 'M29', 'quantity': 2, 'price': 3}],
    })
    assert saved.status_code == 200, saved.json
    with w.app.app_context():
        order = w.db.session.get(w.OutOrder, order_id)
        assert order.picker == picker
        assert order.items[0].quantity == 2


def test_requisition_optional_header_fields_render_empty(audit_case):
    client, ids = audit_case
    with w.app.app_context():
        order = w.ProductionRequisition(req_no='AUD-OPTIONAL-REQ', warehouse='验收甲仓',
                                        status='pending', operator_id=ids['user'])
        w.db.session.add(order)
        w.db.session.commit()
        order_id = order.id

    rendered = client.get(f'/requisition/{order_id}')
    assert rendered.status_code == 200
    actual = {attrs.get('name'): attrs.get('value') for tag, attrs in Elements(rendered.text).elements
              if tag == 'input' and attrs.get('name') in ('production_order', 'picker', 'purpose')}
    assert actual == {'production_order': '', 'picker': '', 'purpose': ''}


@pytest.mark.parametrize('path, business_type, order_model, item_model', [
    ('/in_order', '其他入库', w.InOrder, w.InOrderItem),
    ('/out_order', '领料单', w.OutOrder, w.OutOrderItem),
])
def test_order_list_shows_empty_and_filled_specs(audit_case, path, business_type, order_model, item_model):
    client, ids = audit_case
    with w.app.app_context():
        material = w.Material(code='AUD-SPEC', name='规格对照', spec='R&D+1', unit_id=ids['unit'])
        order = order_model(order_no='AUD-OPTIONAL-SPEC', warehouse='验收甲仓', business_type=business_type)
        order.items.extend([item_model(material_id=ids['material'], quantity=1, price=3, amount=3),
                            item_model(material=material, quantity=1, price=3, amount=3)])
        w.db.session.add_all([material, order])
        w.db.session.commit()

    rendered = client.get(path, query_string={'warehouse_id': ids['first'], 'business_type': business_type})
    assert rendered.status_code == 200
    specs = re.findall(r'<td data-column-key="spec">([^<]*)</td>', rendered.text)
    assert sorted(specs) == ['-', 'R&amp;D+1']
