"""Guard against redirecting to a different document after a physical draft deletion."""
import json
from datetime import date, timedelta

import pytest
from bs4 import BeautifulSoup
from models import SalesQuotation, InventoryCheck
from models.core import MobileApiRequest
from routes.sales_quote import quote_revision
from flask_login import login_user
import app as w
from services.warehouse_stock_service import apply_stock_delta
from tests.test_project_equipment_http import _post
from tests.test_purchase_push_reservation_concurrency import purchase_race  # noqa: F401


def actor(uid):
    c = w.app.test_client()
    with c.session_transaction() as session:
        session['_user_id'] = str(uid)
        session['_fresh'] = True
    return c


def prepare(warehouse_id):
    admin = w.User(username='planner', role='admin', password_hash='synthetic', must_change_password=False)
    project = w.Contract(contract_no='SYN-C', project_name='合成工程')
    customer = w.Customer(code='SYN-C', name='合成客户')
    unit = w.Unit(code='SYN-U', name='件')
    raw = w.Material.query.one()
    raw.unit = unit
    fg = w.Material(code='FIN', name='成品', unit=unit, stock=0, price=1)
    other = w.Warehouse(code='OTHER', name='隔离乙仓', status='active')
    w.db.session.add_all([admin, project, customer, unit, fg, other])
    w.db.session.commit()
    ids = (admin.id, project.id, customer.id, raw.id, fg.id, other.id)
    with w.app.test_request_context('/synthetic-setup'):
        login_user(admin)
        for mat, qty, warehouse in ((raw, 20, warehouse_id), (fg, 12, warehouse_id), (fg, 7, other.id)):
            ok, error = apply_stock_delta(mat, qty, warehouse=w.db.session.get(w.Warehouse, warehouse), operator_id=admin.id, transaction_type='opening', reference_type='material_initial', reference_id=mat.id)
            assert ok, error
        w.db.session.commit()
    w.db.session.remove()
    return ids


def ledger(mid, a, b, qa, qb):
    w.db.session.remove()
    rows = w.StockTransaction.query.filter_by(material_id=mid).all()
    assert set((x.warehouse_id for x in rows)) <= set((a, b))
    for wh, expected in ((a, qa), (b, qb)):
        assert sum((t.quantity for t in rows if t.warehouse_id == wh)) == expected
        assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, wh)).get(mid, 0) == expected
    assert w.db.session.get(w.Material, mid).stock == qa + qb
    return [t.quantity for t in sorted(rows, key=lambda t: t.id) if t.warehouse_id == a]


@pytest.mark.parametrize('route', ['work', 'sale'])
def test_replay_after_delete(purchase_race, route):
    _replay_after_delete(purchase_race, route)


@pytest.mark.parametrize('origin', ['work', 'sale-work', 'sale', 'equipment'])
def test_history_from_linked_documents(purchase_race, origin):
    route = 'work' if origin in ('work', 'sale-work') else 'sale'
    _replay_after_delete(purchase_race, route, origin)


def _replay_after_delete(purchase_race, route, origin=None):
    _, a, _, _ = purchase_race
    admin, cid, customer, raw, fg, b = prepare(a)
    c = actor(admin)

    def post(path, body, key):
        with w.app.app_context():
            return _post(c, path, body, key)
    sid = post('/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=a, items=[dict(code='FIN', quantity=10, price=100)]), 'add')['id']
    post(f'/sales/{sid}/confirm', {}, 'confirm')
    w.db.session.remove()
    line = w.db.session.get(w.SalesOrder, sid).items[0].id
    if route == 'work':
        wo = post(f'/sales/{sid}/create_work_order', dict(issue_warehouse_id=a, receipt_warehouse_id=a, items=[dict(sales_order_item_id=line, quantity=10)]), 'create-wo')['work_orders'][0]['id']
        path = f'/contract/{cid}/project-bom'
        sheet = post(path + f'/save?work_order={wo}', dict(mode='replace', items=[dict(code='PUR', quantity=20)]), 'plan')['id']
        post(f'/work_order/{wo}/release', {}, 'release')
        req = post(path + '/requisition', dict(revision_id=sheet, work_order_id=wo, warehouse_id=a, items=[dict(material_id=raw, quantity=20)]), 'issue')['id']
        post(f'/requisition/{req}/complete', {}, 'issue-ok')
        assert ledger(raw, a, b, 0, 0) == [20, -20]
        url = f'/work_order/{wo}/create_finished_in'
        body = lambda qty: dict(quantity=qty)
        endpoint = 'in_order'
        model = w.InOrder
    else:
        url = '/sales/create_outbound_from_selection'
        body = lambda qty: dict(items=[dict(sales_order_item_id=line, quantity=qty)])
        endpoint = 'out_order'
        model = w.OutOrder
    w.db.session.remove()
    first = post(url, body(4), 'old')
    assert post(url, body(4), 'old') == first

    def open_link(result):
        if origin is None:
            return result.get('open_url') or result['redirect_url']
        path = f'/work_order/{wo}' if origin == 'work' else f'/sales/{sid}'
        if origin == 'equipment':
            path += '/equipment'
        page = c.get(path)
        assert page.status_code == 200, (origin, page.status_code)
        links = {a['href'] for a in BeautifulSoup(page.data, 'html.parser').select('a[href]')
                 if result['order_no'] in a.get_text(strip=True) and a['href'].startswith(f'/{endpoint}/')}
        assert len(links) == 1, (origin, result['order_no'], links)
        return links.pop()

    with w.app.app_context():
        delayed = open_link(first)
        original = c.get(delayed, follow_redirects=True)
    assert original.status_code == 200 and first['order_no'] in original.text
    if route == 'work':
        from services.work_order_sync import work_order_finished_receipt_remaining
        order = w.db.session.get(w.WorkOrder, wo)
        assert work_order_finished_receipt_remaining(order) == 6
        assert work_order_finished_receipt_remaining(order, include_pending=False) == 10
    post(f"/{endpoint}/{first['id']}/delete", {}, 'delete')
    w.db.session.remove()
    assert model.query.count() == 0
    with w.app.app_context():
        missing = c.post(url, json=body(4), headers={'X-Idempotency-Key': 'old'})
    second = post(url, body(7), 'new')
    w.db.session.remove()
    target = w.db.session.get(model, first['id'])
    assert target and target.id == second['id'] and (target.order_no == second['order_no']) and (target.items[0].quantity == 7)
    with w.app.app_context():
        retry = c.post(url, json=body(4), headers={'X-Idempotency-Key': 'old'})
    obs = dict(route=route, first=first, second=second, retry=retry.json, status=retry.status_code, actual=[target.order_no, target.items[0].quantity])
    assert ledger(fg, a, b, 12, 7) == [12]
    assert retry.status_code == 409 and (not retry.json.get('redirect_url')), obs
    assert '核对' in retry.json['msg'] and (not retry.json.get('id'))
    assert missing.status_code == 409 and (not missing.json.get('redirect_url'))
    assert post(url, body(7), 'new') == second
    assert model.query.count() == 1
    assert ledger(fg, a, b, 12, 7) == [12]
    with w.app.app_context():
        stale = c.get(delayed, follow_redirects=True)
        current = c.get(open_link(second), follow_redirects=True)
    assert current.status_code == 200 and second['order_no'] in current.text
    displayed_other = second['order_no'] in stale.text
    assert not displayed_other, (route, first['order_no'], second['order_no'], stale.status_code)
    assert stale.status_code == 409 and '来源单' in stale.text and stale.cache_control.no_store
    assert ledger(fg, a, b, 12, 7) == [12]


@pytest.mark.parametrize('selection', [False, True])
@pytest.mark.parametrize('keyed', [False, True])
def test_delayed_purchase_receipt_link(purchase_race, selection, keyed):
    _check_receipt(purchase_race, selection, keyed)


@pytest.mark.parametrize('origin', ['purchase-detail', 'selectable', 'after-posting'])
def test_receipt_history_links_still_identify_the_draft(purchase_race, origin):
    _check_receipt(purchase_race, selection=False, keyed=True, origin=origin)


def _check_receipt(purchase_race, selection, keyed, origin=None):
    from tests.document_revision_client import document_post

    users, warehouse, source, lines = purchase_race
    buyer, receiver = map(actor, users)
    path = '/purchase_order/create_in_order_from_selection' if selection else f'/purchase_order/{source}/create_in_order'

    def push(client, qty, key):
        field = 'purchase_order_item_id' if selection else 'item_id'
        body = {'warehouse_id': warehouse, 'items': [{field: lines[0], 'quantity': qty}]}
        with w.app.app_context():
            return client.post(path, json=body, headers={'X-Idempotency-Key': key} if keyed else {})

    def from_page(order, *, posted=False):
        if origin is None:
            return order['redirect_url']
        if origin in ('purchase-detail', 'after-posting'):
            detail = buyer.get(f'/purchase_order/{source}')
            assert detail.status_code == 200
            links = [a['href'] for a in BeautifulSoup(detail.data, 'html.parser').select('a[data-document-origin][href]')
                     if a.get_text(strip=True) == order['order_no']]
            assert len(links) == (2 if posted else 1)
            assert len(set(links)) == 1, links  # 已收货时单据和行明细各有一个入口
            return links[0]
        response = buyer.get('/api/purchase_order/selectable', query_string={'purchase_order_id': source})
        assert response.status_code == 200
        line = next(row for row in response.json['items'] if row['purchase_order_item_id'] == lines[0])
        draft, = line['drafts']
        assert draft['order_no'] == order['order_no']
        return line.get('draft_open_urls', {}).get(draft['url'], draft['url'])

    old = push(buyer, 2, 'first')
    assert old.status_code == 200 and old.json['status'] == 'success', old.json
    if origin == 'after-posting':
        with w.app.app_context():
            posted = document_post(receiver, f"/in_order/{old.json['id']}/complete?force=1")
            assert posted.status_code == 200 and posted.json['status'] == 'success', posted.json
        w.db.session.remove()
        assert w.Material.query.one().stock == 2 and w.StockTransaction.query.one().quantity == 2
    with w.app.app_context():
        delayed = from_page(old.json, posted=origin == 'after-posting')
    if keyed:
        assert push(buyer, 2, 'first').json == old.json
    with w.app.app_context():
        page = buyer.get(delayed, follow_redirects=True)
        assert page.status_code == 200 and old.json['order_no'] in page.text
    if origin == 'after-posting':
        with w.app.app_context():
            reverted = document_post(receiver, f"/in_order/{old.json['id']}/revert")
            assert reverted.status_code == 200 and reverted.json['status'] == 'success', reverted.json
        # 反提交先留正反两笔，删除时按既有入库单口径清除该单的成对流水。
        w.db.session.remove()
        rows = w.StockTransaction.query.order_by(w.StockTransaction.id).all()
        assert [(row.warehouse_id, row.quantity) for row in rows] == [(warehouse, 2), (warehouse, -2)]
        assert w.Material.query.one().stock == 0
        with w.app.app_context():
            reopened = buyer.get(delayed, follow_redirects=True)
            assert reopened.status_code == 200 and old.json['order_no'] in reopened.text
    with w.app.app_context():
        result = document_post(receiver, f"/in_order/{old.json['id']}/delete")
        assert result.status_code == 200 and result.json['status'] == 'success', result.json
    new = push(receiver, 3, 'next')
    assert new.status_code == 200 and new.json['id'] == old.json['id']
    assert old.json['order_no'] != new.json['order_no']
    if keyed:
        assert push(buyer, 2, 'first').status_code == 409
    with w.app.app_context():
        valid = from_page(new.json)
    with w.app.app_context():
        ok = receiver.get(valid, follow_redirects=True)
        assert ok.status_code == 200 and new.json['order_no'] in ok.text
    with w.app.app_context():
        stale = buyer.get(delayed, follow_redirects=True)
        conflict = buyer.get(delayed, headers={'X-WMS-Sheet': 'a' * 32}, follow_redirects=True)
    w.db.session.remove()
    assert w.db.session.get(w.PurchaseOrderItem, lines[0]).received_quantity == 3
    assert w.InOrder.query.one().items[0].quantity == 3 and w.StockTransaction.query.count() == 0
    assert w.Material.query.one().stock == 0 and w.get_warehouse_stock_quantities(
        w.db.session.get(w.Warehouse, warehouse)).get(w.Material.query.one().id, 0) == 0
    displayed_other = new.json['order_no'] in stale.text
    assert not displayed_other, (old.json['order_no'], new.json['order_no'], stale.status_code)
    assert stale.status_code == 409 and stale.cache_control.no_store and '来源单' in stale.text
    assert conflict.status_code == 409 and conflict.is_json and conflict.json['msg'] == stale.text


def test_delayed_manual_sale_push_uses_original_draft(purchase_race):
    from tests.test_document_edit_conflicts import revision

    _, warehouse, _, _ = purchase_race
    uid, contract, customer, _, finished, other = prepare(warehouse)
    client = actor(uid)
    with w.app.app_context():
        sid = _post(client, '/sales/add', dict(customer_id=customer, contract_id=contract,
                    warehouse_id=warehouse, items=[dict(code='FIN', quantity=10, price=100)]), 'add')['id']
        _post(client, f'/sales/{sid}/confirm', {}, 'confirm')
        line_id = w.db.session.get(w.SalesOrder, sid).items[0].id

    def push(qty):
        path = f'/sales/{sid}'
        with w.app.app_context():
            result = client.post(path + '/create_outbound', json={'items': [{'item_id': line_id, 'quantity': qty}]},
                                 headers={'X-WMS-Document-Revision': revision(client, path)})
        assert result.status_code == 200 and result.json['status'] == 'success', result.json
        return result.json

    first = push(4)
    with w.app.app_context():
        assert first['order_no'] in client.get(first['url']).text
        _post(client, f"/out_order/{first['id']}/delete", {}, 'delete')
    other_draft = push(7)
    assert first['id'] == other_draft['id'] and first['order_no'] != other_draft['order_no']
    with w.app.app_context():
        old_page = client.get(first['url'], follow_redirects=True)
        new_page = client.get(other_draft['url'], follow_redirects=True)
    assert new_page.status_code == 200 and other_draft['order_no'] in new_page.text
    assert old_page.status_code == 409 and other_draft['order_no'] not in old_page.text
    assert '来源单' in old_page.text and old_page.cache_control.no_store
    w.db.session.remove()
    assert w.OutOrder.query.one().items[0].quantity == 7
    assert ledger(finished, warehouse, other, 12, 7) == [12]


def run(c, path, body, key):
    with w.app.app_context():
        return c.post(path, json=body, headers={'X-Idempotency-Key': key})


def good(c, path, body, key):
    res = run(c, path, body, key)
    assert res.status_code == 200 and res.json['status'] == 'success', (path, res.status_code, res.json)
    return res.json


def test_unmarked_receipt_with_verified_identity_keeps_original_target(purchase_race):
    """A validated pre-upgrade receipt must not hand out a bare reusable id on retry."""
    users, warehouse, source, lines = purchase_race
    buyer, receiver = map(actor, users)
    url = f'/purchase_order/{source}/create_in_order'
    body = {'warehouse_id': warehouse, 'items': [{'item_id': lines[0], 'quantity': 2}]}
    first = good(buyer, url, body, 'before-upgrade')
    with w.app.app_context():
        rec = MobileApiRequest.query.filter_by(user_id=users[0], request_key='before-upgrade').one()
        raw = json.loads(rec.response_json)
        assert raw['targets'][0][1:3] == [first['id'], first['order_no']]
        bare = f"/in_order/{first['id']}"
        raw['response']['redirect_url'] = bare
        original = rec.response_json = json.dumps(raw)
        w.db.session.commit()
    after = good(buyer, url, body, 'before-upgrade')
    with w.app.app_context():
        assert MobileApiRequest.query.filter_by(request_key='before-upgrade').one().response_json == original
        assert first['order_no'] in receiver.get(after['redirect_url']).text
        order = w.db.session.get(w.InOrder, first['id'])
        # Same database id and printed number. Only the creation time can distinguish them.
        order.created_at += timedelta(microseconds=1)
        w.db.session.commit()
        reply = receiver.get(after['redirect_url'])
        assert reply.status_code == 409 and first['order_no'] not in reply.text
        assert '来源单' in reply.text and reply.cache_control.no_store
        assert receiver.get(bare).status_code == 200
        assert w.InOrder.query.count() == 1 and w.StockTransaction.query.count() == 0
    assert run(buyer, url, body, 'before-upgrade').status_code == 409


def test_quote_conversion_does_not_invalidate_original_quote(purchase_race):
    _, a, _, _ = purchase_race
    uid, _, cust, *_ = prepare(a)
    c = actor(uid)
    day = date.today().isoformat()
    body = dict(customer_id=cust, date=day, valid_until=day, currency='CNY', items=[dict(code='FIN', quantity=10, price=113, tax_rate=0.13)])
    url = '/sales/quotes/save'
    x = good(c, url, body, 'new-q')
    assert good(c, url, body, 'new-q') == x
    w.db.session.remove()
    quote = w.db.session.get(SalesQuotation, x['id'])
    revision = quote_revision(quote, uid)
    path = f'/sales/quotes/{quote.id}/action'
    confirm = dict(action='confirm', revision=revision)
    y = good(c, path, confirm, 'confirm')
    z = good(c, path, dict(action='convert', warehouse_id=a), 'convert')
    after = run(c, url, body, 'new-q')
    after_confirm = run(c, path, confirm, 'confirm')
    w.db.session.remove()
    assert SalesQuotation.query.count() == 1 and w.SalesOrder.query.count() == 1
    assert after.status_code == 200 and after.json == x
    assert after_confirm.status_code == 200 and after_confirm.json == y


@pytest.mark.parametrize('legacy', [False, True])
def test_replay_targets(purchase_race, legacy):
    _, a, _, _ = purchase_race
    uid, _, _, _, _, b = prepare(a)
    c = actor(uid)
    for n, wh in enumerate([a, b]):
        original = InventoryCheck(check_no=f'CHECK-{n}', warehouse=w.db.session.get(w.Warehouse, wh).name, operator_id=uid, remark=f'source-{n}')
        w.db.session.add(original)
        w.db.session.commit()
    url = '/check/1/copy'
    x = good(c, url, {}, 'old')
    assert good(c, url, {}, 'old') == x
    w.db.session.remove()
    old = w.db.session.get(InventoryCheck, x['id'])
    before = [old.id, old.check_no, old.warehouse, old.remark]
    if legacy:
        # Reconstruct a pre-upgrade receipt without changing the document.
        rec = MobileApiRequest.query.filter_by(user_id=uid, request_key='old').one()
        value = json.loads(rec.response_json)
        rec.response_json = json.dumps(dict(fingerprint=value['fingerprint'], response=value['response']))
        w.db.session.commit()
        reply = run(c, url, {}, 'old')
        assert reply.status_code == 409 and '核对' in reply.json['msg']
        assert not reply.json.get('id') and (not reply.json.get('redirect_url'))
        assert InventoryCheck.query.count() == 3
        return
    good(c, f"/check/{x['id']}/delete", {}, 'del')
    second = good(c, '/check/2/copy', {}, 'other')
    w.db.session.remove()
    new = w.db.session.get(InventoryCheck, x['id'])
    assert second['id'] == x['id'] and new.warehouse != before[2]
    replay = run(c, url, {}, 'old')
    assert replay.status_code == 409 and (not replay.json.get('id'))
    assert '核对' in replay.json['msg']
    assert good(c, '/check/2/copy', {}, 'other') == second
