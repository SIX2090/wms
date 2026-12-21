"""Purchase requests must keep optional historical estimates on a signed, note-only edit."""
import re

import pytest

from tests.template_config import read_config
from tests.test_money_route_synthetic_20261109 import money_case, unchanged_inventory
from tests.test_purchase_request_history_20261113 import history, snapshot


@pytest.mark.parametrize('price,amount', [(3.56789, 4.02), (0, 0)])
@pytest.mark.parametrize('opened,current', [(False, True), (True, False), (False, False), (True, True)])
def test_request_preserves_estimates_and_rejects_stale_price_mode(money_case, price, amount, opened, current):
    c = money_case
    w = c.w
    oid, iid, original = history(c, amount=amount, quantity=1.2345, price=price)
    page_url = f'/purchase_request/{oid}/edit'

    def mode(enabled):
        w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
        w.db.session.commit()
        w.db.session.remove()
        assert bool(w.price_dimension_enabled()) == enabled

    def state():
        w.db.session.remove()
        order = w.db.session.get(w.PurchaseRequest, oid)
        line, = order.items
        return (snapshot(c, oid), order.status, order.request_no, order.applicant, order.operator_id,
                line.material_code, line.remark, order.remark)

    def form(enabled):
        page = c.client.get(page_url)
        assert page.status_code == 200
        signature = re.search(r'<meta name="document-revision" content="([^"]+)"', page.text)
        assert signature
        cfg = read_config(page.text, 'purchase-request-add-config')
        assert cfg['priceDimensionEnabled'] is enabled
        assert cfg['initialTotalAmount'] == (9.99 if enabled else None)
        row, = cfg['initialItems']
        assert row['line_id'] == iid and row['material_id'] == c.ids['material']
        assert row['material_code'] == 'B-M' and row['quantity'] == 1.2345
        assert row.get('estimated_price') == (price if enabled else None)
        assert row.get('estimated_amount') == (amount if enabled else None)
        # collectItems sends the value of the hidden number input, including the empty string.
        estimate = row.get('estimated_price', row.get('price'))
        item = {k: row[k] for k in ('line_id', 'material_code', 'material_name', 'spec', 'unit_id',
                                    'supplier_id', 'supplier_name', 'project_name', 'contract_no', 'remark')}
        item.update(material_id=str(row['material_id']), quantity=str(row['quantity']),
                    estimated_price='' if estimate is None else str(estimate))
        data = dict(request_id=str(oid), request_no='PR-SYN-HISTORY', date=original['date'],
                    applicant='合成申请人', department='', urgency='normal', expected_date='', reason='',
                    remark='header note', items=[item])
        return dict(json=data, headers={'X-WMS-Document-Revision': signature.group(1)})

    mode(opened)
    before = state()
    # A legacy header total and line estimate need not equal a recalculation at today's precision.
    assert before == ((9.99, ((iid, c.ids['material'], 1.2345, price, amount),)),
                      'pending', 'PR-SYN-HISTORY', '合成申请人', c.ids['user'], 'B-M', 'original line', 'original')
    request = form(opened)
    mode(current)
    if opened != current:
        denied = c.client.post('/purchase_request/add', **request)
        after = state()
        unchanged_inventory(c)
        assert denied.status_code == 409 and denied.json['code'] == 'DOCUMENT_EDIT_CONFLICT', (
            denied.json, request['json']['items'][0]['estimated_price'], before, after)
        assert after == before
        request = form(current)

    saved = c.client.post('/purchase_request/add', **request)
    assert saved.status_code == 200 and saved.json['status'] == 'success' and saved.json['id'] == oid, saved.json
    assert state() == (*before[:-1], 'header note')
    unchanged_inventory(c)
    form(current)
