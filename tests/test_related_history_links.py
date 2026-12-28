"""Reopening a link from an older source document must never display a replacement."""

from datetime import date
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
import pytest

import app as w
from tests.document_revision_client import document_post
from tests.test_bug_2026_08_16_001_subcontract_location_inventory import client  # noqa: F401
from tests.test_purchase_audit_batch3_20261203 import batch3_env  # noqa: F401


def _links(c, source, number):
    page = c.get(source)
    assert page.status_code == 200
    urls = {a['href'] for a in BeautifulSoup(page.data, 'html.parser').select('a[href]')
            if a.get_text(strip=True) == number}
    assert len(urls) == 1, (source, number, urls)
    link = urls.pop()
    opened = c.get(link, follow_redirects=True)
    assert opened.status_code == 200 and number in opened.text, (link, opened.status_code)
    return link


def _check_reuse(c, old_url, new_url):
    assert urlsplit(old_url).path == urlsplit(new_url).path
    stale = c.get(old_url, follow_redirects=True)
    assert stale.status_code == 409 and stale.cache_control.no_store and '来源单' in stale.text
    sheet = c.get(old_url, headers={'X-WMS-Sheet': 'ab123400'})
    assert sheet.status_code == 409 and sheet.cache_control.no_store
    assert sheet.json['status'] == 'error' and sheet.json['msg'] == stale.text


def _success(response):
    assert response.status_code == 200 and response.json['status'] == 'success', response.json
    return response.json


@pytest.mark.parametrize('kind', ['issue', 'receive'])
def test_related_subcontract_after_reversal(client, kind):
    model, code, start, sign = ((w.SubcontractIssue, 'M-RAW', 100, -1) if kind == 'issue'
                                else (w.SubcontractReceive, 'M-FG', 0, 1))
    with w.app.app_context():
        source = f'/subcontract/{w.SubcontractOrder.query.one().id}'

    def balances(qty, movements):
        with w.app.app_context():
            m = w.Material.query.filter_by(code=code).one()
            assert m.stock == start + qty * sign
            entries = w.StockTransaction.query.filter_by(
                material_id=m.id, reference_type='subcontract_' + kind).order_by(w.StockTransaction.id).all()
            assert [e.quantity for e in entries] == movements

    def process(qty):
        body = dict(material_code=code, quantity=qty, price=2)
        _success(client.post(source + '/' + kind, data=body))
        with w.app.app_context():
            doc = model.query.one()
            assert doc.status == 'completed' and doc.items[0].quantity == qty
            key, number = doc.id, getattr(doc, kind + '_no')
        balances(qty, [qty * sign])
        return key, _links(client, source, number)

    key, old = process(2)
    route = f'/subcontract_{kind}/{key}'
    _success(document_post(client, route + '/revert'))
    balances(0, [2 * sign, -2 * sign])
    _success(document_post(client, route + '/delete'))
    balances(0, [])
    again, new = process(3)
    assert again == key
    _check_reuse(client, old, new)
    balances(3, [3 * sign])


def test_reopen_original_purchase_request_after_replacement(batch3_env):
    client_as, ids = batch3_env
    pc = client_as('purchase')
    payload = dict(date=date.today().isoformat(), items=[dict(
        material_id=ids['m_ok'], quantity=10, estimated_price=10, supplier_id=ids['sup'])])
    source_id = _success(pc.post('/purchase_request/add', json=payload))['id']
    source = f'/purchase_request/{source_id}'
    _success(document_post(pc, source + '/approve'))
    with w.app.app_context():
        line = w.db.session.get(w.PurchaseRequest, source_id).items[0].id
        before = w.StockTransaction.query.count()

    def process(qty):
        body = dict(items=[dict(purchase_request_item_id=line, quantity=qty)])
        order = _success(pc.post(source + '/create_purchase_order', json=body))
        with w.app.app_context():
            doc = w.PurchaseOrder.query.filter_by(purchase_request_id=source_id).one()
            assert doc.id == order['id'] and doc.items[0].quantity == qty and doc.status == 'pending'
            key, number = doc.id, doc.order_no
        return key, _links(pc, source, number)

    key, old = process(4)
    _success(document_post(pc, f'/purchase_order/{key}/delete'))
    again, new = process(7)
    assert again == key
    _check_reuse(pc, old, new)
    with w.app.app_context():
        assert w.StockTransaction.query.count() == before
        assert w.PurchaseOrder.query.filter_by(purchase_request_id=source_id).one().items[0].quantity == 7
