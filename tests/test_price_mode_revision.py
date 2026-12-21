"""An operator editing a saved document must see the price mode used to save it."""
import re
from datetime import date

import pytest

import app as w
from tests.template_config import read_config
from tests.test_bom_history_orm_20261113 import seed
from tests.test_money_route_synthetic_20261109 import money_case, unchanged_inventory


@pytest.mark.parametrize('kind,price', [('transfer', 29.42), ('transfer', 0), ('bom', 61.45), ('bom', 0)])
@pytest.mark.parametrize('opened', [False, True])
def test_existing_page_rejects_price_mode_change_until_reloaded(money_case, kind, price, opened):
    c = money_case
    material = w.db.session.get(w.Material, c.ids['material'])
    material.price = 77.77
    if kind == 'transfer':
        order = w.TransferOrder(transfer_no='TR-SWITCH', date=date.today(), from_warehouse=c.warehouse,
                                to_warehouse='合成金额乙仓', from_location=c.warehouse,
                                to_location='合成金额乙仓', status='pending', remark='old')
        order.items.append(w.TransferOrderItem(material_id=material.id, unit_id=c.ids['unit'],
                                              price=price, amount=price, quantity=1, remark='line'))
        w.db.session.add(order)
        w.db.session.flush()
        oid, number = order.id, order.transfer_no
        header = dict(from_warehouse=c.warehouse, to_warehouse=order.to_warehouse,
                      from_location=c.warehouse, to_location=order.to_warehouse, remark='changed')
    else:
        seed(c, 1, price, price, price)
        oid, number = c.ids['bom'], 'BOM-AUDIT'
        header = dict(product_code='B-P', product_name='审计产品', version='V1', status='active', remark='changed')

    def set_mode(enabled):
        w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
        w.db.session.commit()
        w.db.session.remove()
        assert bool(w.price_dimension_enabled()) == enabled

    def state():
        w.db.session.remove()
        if kind == 'transfer':
            doc = w.db.session.get(w.TransferOrder, oid)
            row, = doc.items
            return row.price, row.amount, doc.remark, doc.status
        doc = w.db.session.get(w.BOM, oid)
        row, = doc.items
        return row.unit_cost, row.total_cost, doc.remark, doc.status

    def read_page(enabled):
        page = c.client.get(f'/{kind}/{oid}')
        assert page.status_code == 200
        token = re.search(r'<meta name="document-revision" content="([^"]+)"', page.text)
        assert token
        row, = read_config(page.text, 'docFormConfigData')['existingItems']
        item = {k: row[k] for k in ('material_id', 'code', 'unit_id', 'quantity', 'remark')}
        if kind == 'bom':
            item.update(line_id=row['line_id'], scrap_rate=row.get('scrap_rate') or 0, usage=row.get('usage') or '')
        else:
            item['transfer_line_id'] = str(row['id'])
        price_key = 'recorded_unit_cost' if kind == 'bom' else 'price'
        assert (price_key in row) == enabled
        if enabled:
            item['price'] = row[price_key]
            assert item['price'] == price
        return dict(json=dict(order_id=oid, order_no=number, header=header, items=[item]),
                    headers={'X-WMS-Document-Revision': token.group(1)})

    set_mode(opened)
    before = state()
    assert before[:2] == (price, price)
    stale = read_page(opened)
    set_mode(not opened)
    rejected = c.client.post(f'/{kind}/save_table', **stale)
    assert rejected.status_code == 409 and rejected.json['code'] == 'DOCUMENT_EDIT_CONFLICT', rejected.json
    assert state() == before
    unchanged_inventory(c)
    saved = c.client.post(f'/{kind}/save_table', **read_page(not opened))
    assert saved.status_code == 200 and saved.json['status'] == 'success', saved.json
    assert state() == (price, price, 'changed', before[3])
    unchanged_inventory(c)
