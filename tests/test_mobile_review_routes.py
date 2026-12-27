"""Exercise the remaining mobile review call sites via their actual HTTP routes."""
import pytest

from tests.test_document_create_number_conflicts import case, rows
from tests.test_mobile_decimal_binding import _preview
from tests.test_mobile_outbound_wechat_qr_confirm_20261206 import qr_scene
from tests.test_mobile_requisition_scan_20261210 import _setup_mobile_req_env, _teardown_mobile_req_env
from tests.test_money_route_synthetic_20261109 import money_case
from tests.test_native_atomic_receipts_20261109 import snapshot, target


def _review_and_replay(client, path, headers, body, changed, read_state):
    """Two previews must not write. Only the approved body may obtain a receipt."""
    before = read_state()
    token = _preview(client.post(path, headers=headers, json=body))
    assert read_state() == before
    approved = {**headers, 'X-WMS-Decimal-Confirmation': token}
    replacement = _preview(client.post(path, headers=approved, json=changed))
    assert replacement != token
    assert read_state() == before
    saved = client.post(path, headers=approved, json=body)
    assert saved.status_code == 200 and saved.json['success'], saved.json
    after = read_state()
    assert after != before
    replay = client.post(path, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json == saved.json, replay.json
    assert read_state() == after
    return saved.json


@pytest.mark.parametrize('kind', ['opening_stock', 'opening_stock_edit', 'inbound_draft', 'voice_out_draft'])
def test_native_review_outside_stock_scan(money_case, kind):
    c = money_case
    w = c.w
    path, body, headers = target(c, kind)
    if kind == 'voice_out_draft':
        # No provider in this synthetic database. Use the real local parser and user-selected code.
        assert not w._ai_llm_configured()
        path = '/api/mobile/voice_out_draft'
        body = dict(text='领螺丝', warehouse_code='S-MONEY-W1', material_code='B-M',
                    quantity=1.235, dry_run=False)
    elif kind == 'opening_stock_edit':
        body['quantity'] = 1.235
    else:
        body['lines'][0]['quantity'] = 1.235
    movements = rows(w.StockTransaction)
    _review_and_replay(c.client, path, headers, body, dict(body, remark='changed'), lambda: snapshot(c))
    assert w.MobileApiRequest.query.count() == 1
    if kind.startswith('opening_stock'):
        expected = [(c.wh1, 1.24)]
        if kind == 'opening_stock_edit':
            expected.append((c.wh2, 2))
        actual = w.OpeningStock.query.order_by(w.OpeningStock.warehouse_id).all()
        assert [(line.warehouse_id, line.quantity) for line in actual] == expected
        assert w.OpeningStock.query.filter_by(warehouse_id=c.wh1).one().quantity == 1.24
    else:
        model = w.InOrder if kind == 'inbound_draft' else w.OutOrder
        order = model.query.one()
        assert order.status == 'pending'
        assert [line.quantity for line in order.items] == [1.24]
        assert rows(w.StockTransaction) == movements


@pytest.mark.parametrize('mode', ['out', 'check', 'batch-in', 'batch-out'])
def test_h5_review_warehouse_and_content(case, mode):
    import app as w
    clients, ids = case
    path = '/mobile/api/scan_submit'
    body = dict(mode=mode, warehouse_id=ids['a'], code='DC-M1', quantity='1.235')
    with w.app.app_context():
        if mode == 'check':
            check = w.InventoryCheck(check_no='REVIEW', warehouse=ids['names'][0], status='pending')
            w.db.session.add(check)
            w.db.session.flush()
            body['check_id'] = check.id
            w.db.session.add(w.InventoryCheckItem(inventory_check_id=check.id, material_id=ids['mats'][0],
                                                 system_stock=20, actual_stock=20, difference=0))
            w.db.session.commit()
        elif mode.startswith('batch'):
            path = '/mobile/api/scan_batch_draft'
            body = dict(mode=mode.split('-')[1], warehouse=ids['names'][0],
                        lines=[dict(material_code='DC-M1', quantity=1.235)])
        movements = rows(w.StockTransaction)

    def state():
        with w.app.app_context():
            return tuple(rows(model) for model in (w.InOrder, w.OutOrder, w.InventoryCheckScan,
                                                    w.InventoryCheckItem, w.Material, w.StockTransaction,
                                                    w.MobileApiRequest))

    changed = dict(body, warehouse=ids['names'][1]) if mode.startswith('batch') else dict(body, code='DC-M2')
    _review_and_replay(clients[0], path, {'X-Idempotency-Key': 'h5-' + mode}, body, changed, state)
    with w.app.app_context():
        delta = -1.24 if mode == 'out' else 0
        assert w.db.session.get(w.Material, ids['mats'][0]).stock == pytest.approx(30 + delta)
        for wh, expected in [(ids['a'], 20 + delta), (ids['b'], 10)]:
            assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, wh))[ids['mats'][0]] == pytest.approx(expected)
        if mode != 'out':
            assert rows(w.StockTransaction) == movements
        if mode.startswith('batch'):
            order = (w.InOrder if mode == 'batch-in' else w.OutOrder).query.one()
            assert order.status == 'pending'
            assert [item.quantity for item in order.items] == [1.24]
        elif mode == 'check':
            assert w.InventoryCheckItem.query.one().actual_stock == 1.24
        else:
            assert w.OutOrder.query.one().status == 'completed'
            assert len(rows(w.StockTransaction)) == len(movements) + 1


def test_qr_review_cannot_be_reused_for_changed_draft(qr_scene):
    w = qr_scene['wms']
    body = dict(business_type='领料单', warehouse_id=qr_scene['wh_a'].id,
                department_id=qr_scene['dept_prod'].id, employee_id=qr_scene['emp_zhang'].id,
                lines=[dict(material_code='M-QR-001', quantity=1.235)], remark='扫码')
    headers = {**qr_scene['headers'], 'X-Idempotency-Key': 'qr-review'}
    movements = rows(w.StockTransaction)

    def state():
        w.db.session.expire_all()
        return rows(w.OutOrder), rows(w.StockTransaction), rows(w.MobileApiRequest)

    saved = _review_and_replay(qr_scene['api_client'], '/api/outbound/qr_draft', headers,
                               body, dict(body, remark='未核对'), state)
    order = w.db.session.get(w.OutOrder, saved['data']['order_id'])
    assert order.status == 'pending' and saved['data']['qr_png_base64']
    assert [item.quantity for item in order.items] == [1.24]
    assert rows(w.StockTransaction) == movements


@pytest.fixture
def requisition_review(monkeypatch):
    import app as w
    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
    monkeypatch.setitem(w.app.config, 'TESTING', True)
    try:
        yield w, _setup_mobile_req_env(w)
    finally:
        _teardown_mobile_req_env(w)


@pytest.mark.parametrize('action', ['from_work_order', 'quick_pick', 'complete'])
def test_requisition_review_and_warehouse_balances(requisition_review, action):
    w, ids = requisition_review
    client = w.app.test_client()
    headers = {'Authorization': 'Bearer ' + ids['token'], 'X-Idempotency-Key': 'review-' + action}
    path = f"/mobile/api/requisition/from_work_order/{ids['wo']}"
    body = dict(picker='甲', items=[dict(material_id=ids['rm1'], quantity=1.235)])
    if action == 'quick_pick':
        path = '/mobile/api/requisition/quick_pick'
        body.update(work_order_id=ids['wo'], auto_complete=True)
    elif action == 'complete':
        created = client.post(path, json=dict(items=[dict(material_id=ids['rm1'], quantity=2)]),
                              headers={**headers, 'X-Idempotency-Key': 'setup'})
        assert created.status_code == 200, created.json
        path = f"/mobile/api/requisition/{created.json['data']['id']}"
        detail = client.get(path, headers=headers).json['data']
        path += '/complete'
        body = dict(revision=detail['revision'], confirm_unscanned=True, unscanned_count=1,
                    items=[dict(item_id=detail['items'][0]['id'], quantity=1.235)])

    def state():
        with w.app.app_context():
            return tuple(rows(model) for model in (w.ProductionRequisition, w.StockTransaction,
                                                    w.WorkOrder, w.Material, w.MobileApiRequest))

    changed = dict(body, confirm_unscanned=False) if action == 'complete' else dict(body, picker='乙')
    _review_and_replay(client, path, headers, body, changed, state)
    with w.app.app_context():
        posted = action != 'from_work_order'
        doc = w.ProductionRequisition.query.one()
        assert [item.quantity for item in doc.items] == [1.24]
        assert doc.status == ('completed' if posted else 'pending')
        delta = 1.24 if posted else 0
        assert w.db.session.get(w.Material, ids['rm1']).stock == pytest.approx(120 - delta)
        for wh, expected in [(ids['wh1'], 20 - delta), (ids['wh2'], 100)]:
            assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, wh))[ids['rm1']] == pytest.approx(expected)
