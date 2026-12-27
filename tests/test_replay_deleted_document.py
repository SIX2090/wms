"""Guard against redirecting to a different document after a physical draft deletion."""
import json
from datetime import date

import pytest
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


def run(c, path, body, key):
    with w.app.app_context():
        return c.post(path, json=body, headers={'X-Idempotency-Key': key})


def good(c, path, body, key):
    res = run(c, path, body, key)
    assert res.status_code == 200 and res.json['status'] == 'success', (path, res.status_code, res.json)
    return res.json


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
