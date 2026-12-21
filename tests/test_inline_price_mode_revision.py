"""Inline saves require the price mode shown on the original document."""
from datetime import date
from html.parser import HTMLParser

import pytest

from tests.document_revision_client import document_post
from tests.test_money_route_synthetic_20261109 import money_case, unchanged_inventory  # noqa: F401


class _Detail(HTMLParser):
    def __init__(self, item_id):
        super().__init__()
        self.item_id = str(item_id)
        self.token = None
        self.row = False
        self.values = {}

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == 'meta' and attr.get('name') == 'document-revision':
            self.token = attr['content']
        elif tag == 'tr':
            self.row = attr.get('data-id') == self.item_id and 'data-material-id' in attr
        elif tag == 'td' and self.row and attr.get('data-field') in ('quantity', 'price', 'remark'):
            if 'data-value' in attr:
                self.values[attr['data-field']] = attr['data-value']

    def handle_endtag(self, tag):
        if tag == 'tr':
            self.row = False


def _fixture(c, family):
    w = c.w
    inbound = family == 'in_order'
    model = w.InOrder if inbound else w.OutOrder
    line_model = w.InOrderItem if inbound else w.OutOrderItem
    draft = model(order_no='IO-SWITCH', business_type='其他入库' if inbound else '其他出库',
                  date=date.today(), status='pending', warehouse=c.warehouse,
                  total_amount=3.49, operator_id=c.ids['user'])
    w.db.session.add(draft)
    w.db.session.flush()
    row = line_model(**{family + '_id': draft.id}, material_id=c.ids['material'], quantity=1.25,
                     price=2.8, amount=3.49, remark='切换前')
    w.db.session.add(row)
    w.db.session.commit()
    pk, item_id = draft.id, row.id

    def toggle(enabled):
        w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
        w.db.session.commit()
        w.db.session.remove()
        assert bool(w.price_dimension_enabled()) == enabled

    def page(enabled):
        response = c.client.get(f'/{family}/{pk}')
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        parser = _Detail(item_id)
        parser.feed(html)
        parser.close()
        token = parser.token or response.headers.get('X-WMS-Document-Read-Revision')
        assert token, family
        assert f'/{family}/item/update' in html
        assert float(parser.values['quantity']) == 1.25 and parser.values['remark'] == '切换前'
        if enabled:
            assert float(parser.values['price']) == 2.8
        else:
            assert 'price' not in parser.values
        fields = dict(id=str(item_id), quantity=parser.values['quantity'],
                      price=parser.values.get('price') or '0', remark='待保存备注')
        return token, fields

    def submit(token, fields):
        # Supply the earlier page's token. document_post will not perform a fresh read.
        return document_post(c.client, f'/{family}/item/update', data=fields,
                             headers={'X-WMS-Document-Revision': token})

    def snapshot():
        w.db.session.remove()
        saved = w.db.session.get(model, pk)
        assert model.query.count() == line_model.query.count() == 1
        detail, = saved.items
        assert detail.id == item_id and detail.material_id == c.ids['material']
        assert saved.status == 'pending' and saved.warehouse == c.warehouse
        assert getattr(detail, family + '_id') == pk
        unchanged_inventory(c)
        return detail.quantity, detail.price, detail.amount, saved.total_amount, detail.remark

    return toggle, page, submit, snapshot


@pytest.mark.parametrize('family', ['in_order', 'out_order'])
@pytest.mark.parametrize('opened', [False, True], ids=['hidden-to-shown', 'shown-to-hidden'])
@pytest.mark.parametrize('transport', ['as-rendered', 'other-value'])
def test_reject_old_inline_revision_across_price_switch(money_case, family, opened, transport):
    toggle, page, submit, snapshot = _fixture(money_case, family)
    toggle(opened)
    old, fields = page(opened)
    original = snapshot()
    assert original == (1.25, 2.8, 3.49, 3.49, '切换前')
    # as-rendered mirrors the legacy saveCell fallback. The second variant checks that
    # the guard is bound to the signed page, independent of the submitted number.
    if transport == 'other-value':
        fields['price'] = '0' if opened else '2.8'
    toggle(not opened)
    fresh, _ = page(not opened)
    result = submit(old, fields)
    after = snapshot()
    assert result.status_code == 409 and result.json['status'] == 'error', (result.json, after)
    assert result.json['code'] == 'DOCUMENT_EDIT_CONFLICT' and '价格' in result.json['msg']
    assert after == original
    assert fresh != old


@pytest.mark.parametrize('family', ['in_order', 'out_order'])
def test_reopened_price_page_permits_intentional_zero(money_case, family):
    toggle, page, submit, snapshot = _fixture(money_case, family)
    toggle(False)
    page(False)
    toggle(True)
    token, fields = page(True)
    fields['price'] = '0'
    fields['remark'] = '主动设为零价'
    result = submit(token, fields)
    assert result.status_code == 200 and result.json['status'] == 'success', result.json
    assert snapshot() == (1.25, 0, 0, 0, '主动设为零价')


@pytest.mark.parametrize('opened', [False, True])
def test_transfer_line_rejects_changed_price_mode(money_case, opened):
    import re
    c = money_case
    w = c.w
    order = w.TransferOrder(transfer_no='TR-CROSS', date=date.today(), from_warehouse=c.warehouse,
                            to_warehouse='合成金额乙仓', from_location=c.warehouse,
                            to_location='合成金额乙仓', status='pending')
    line = w.TransferOrderItem(material_id=c.ids['material'], unit_id=c.ids['unit'],
                               quantity=1, price=2.8, amount=2.8, remark='old')
    order.items.append(line)
    w.db.session.add(order)
    w.db.session.flush()
    oid, lid = order.id, line.id
    w.set_system_setting('price_dimension_enabled', '1' if opened else '0')
    w.db.session.commit()
    page = c.client.get(f'/transfer/{oid}')
    assert page.status_code == 200
    token = re.search(r'<meta name="document-revision" content="([^"]+)"', page.get_data(as_text=True))
    assert token
    w.set_system_setting('price_dimension_enabled', '0' if opened else '1')
    w.db.session.commit()
    url = f'/transfer/{oid}/item/{lid}/update'
    result = c.client.post(url, data=dict(quantity=1, price=2.8 if opened else 0, remark='edit'),
                           headers={'X-WMS-Document-Revision': token.group(1)})
    assert result.status_code == 409 and result.json['code'] == 'DOCUMENT_EDIT_CONFLICT', result.json
    w.db.session.remove()
    doc = w.db.session.get(w.TransferOrder, oid)
    row, = doc.items
    assert (doc.status, row.id, row.quantity, row.price, row.amount, row.remark) == ('pending', lid, 1, 2.8, 2.8, 'old')
    fresh = document_post(c.client, url, data=dict(quantity=1, remark='fresh'))
    assert fresh.status_code == 200 and fresh.json['status'] == 'success'
    w.db.session.remove()
    updated = w.db.session.get(w.TransferOrderItem, lid)
    assert (updated.remark, updated.price, updated.amount) == ('fresh', 2.8, 2.8)
    unchanged_inventory(c)
