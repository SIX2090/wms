"""Cross-warehouse coverage and alert-to-request transaction regressions."""
from datetime import date

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import event

import app as w
from services.inventory_replenishment import compute_replenishment_items, get_material_in_transit_quantities
from tests.test_document_import_warehouses import import_state, snapshot


@pytest.fixture
def buyer(import_state):
    client, ids = import_state
    with w.app.app_context():
        w.db.session.get(w.User, ids['user']).role = 'purchase'
        m = w.db.session.get(w.Material, ids['material'])
        m.min_stock = 35
        m.reorder_point = 50
        w.set_system_setting('inventory_alert_enabled', '1')
        w.set_system_setting('ai_feature_rollout_mode', 'all')
        w.db.session.commit()
    return client, ids


def _supply(ids, quantity=40):
    supplier = w.Supplier(code='TEST-S', name='合成供应商')
    w.db.session.add(supplier)
    w.db.session.flush()
    order = w.PurchaseOrder(order_no='PO-TEST', date=date.today(), supplier_id=supplier.id, status='pending')
    w.db.session.add(order)
    w.db.session.flush()
    line = w.PurchaseOrderItem(
        purchase_order_id=order.id, material_id=ids['material'], quantity=40,
        confirmed_warehouse_id=ids['warehouses'][1], confirmed_receipt_date=date.today(),
        confirmed_receipt_quantity=quantity, confirmed_receipt_base_qty=0)
    w.db.session.add(line)
    w.db.session.commit()
    return line


def test_get_material_in_transit_quantities(buyer):
    client, ids = buyer
    a, b = ids['warehouses'][:2]
    with w.app.app_context():
        _supply(ids)
    before = snapshot(ids)
    seen = []
    for wid in (a, b, 0):
        def row(net):
            page = client.get('/alert', query_string=dict(warehouse_id=wid, search='AI-M', only_net_shortage=net))
            assert page.status_code == 200
            return BeautifulSoup(page.data, 'html.parser').select_one('#alertTable tr[data-code="AI-M"]')
        item = row(0)
        seen.append((float(item['data-stock']), float(item['data-in-transit']),
                     float(item['data-suggested-qty']), row(1) is not None))
    assert before == snapshot(ids)
    assert seen == [(10, 0, 40, True), (20, 40, 0, False), (30, 40, 0, False)]


def test_smart_replenishment_destination(buyer, monkeypatch):
    client, ids = buyer
    a, b = ids['warehouses'][:2]
    with w.app.app_context():
        _supply(ids)
        w.db.session.get(w.User, ids['user']).role = 'admin'
        w.db.session.commit()
    monkeypatch.setattr(w, '_ai_call_llm_chat', lambda *args, **kwargs: None)
    response = client.post('/api/ai/replenishment_suggestions', json={'warehouse_id': a})
    assert response.status_code == 200
    assert [(r['material_code'], r['on_order'], r['suggested_qty'])
            for r in response.json['suggestions']] == [('AI-M', 0, 40)]
    assert client.post('/api/ai/replenishment_suggestions', json={'warehouse_id': b}).json['suggestions'] == []


def test_partial_and_unassigned_cover_once(buyer):
    _, ids = buyer
    mid = ids['material']
    with w.app.app_context(), w.app.test_request_context('/'):
        po = _supply(ids, 16)
        a, b = [w.db.session.get(w.Warehouse, i) for i in ids['warehouses'][:2]]
        receipt = w.InOrder(order_no='IN-TEST', warehouse=b.name, status='completed', business_type='采购入库')
        req = w.PurchaseRequest(request_no='PR-TEST', date=date.today(), status='approved', operator_id=ids['user'])
        w.db.session.add_all([receipt, req])
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(in_order_id=receipt.id, material_id=mid, quantity=6, price=3, amount=18,
                                       source_purchase_order_item_id=po.id))
        linked = w.PurchaseRequestItem(purchase_request_id=req.id, material_id=mid, quantity=43,
                                       project_warehouse_id=b.id)
        w.db.session.add_all([linked, w.PurchaseRequestItem(purchase_request_id=req.id, material_id=mid, quantity=2)])
        w.db.session.flush()
        po.purchase_request_item_id = linked.id
        w.db.session.commit()
        for wh, expected in ((a, (0, 0)), (b, (10, 3)), (None, (34, 5))):
            row = compute_replenishment_items(warehouse=wh)[0]
            assert (row['in_transit_po_qty'], row['pending_pr_qty']) == expected
            ai = w._ai_smart_replenishment_report(warehouse=wh)['rows'][0]
            assert (ai['on_order'], ai['pending_request_qty']) == expected
        po.confirmed_warehouse_id = None
        w.db.session.commit()
        assert compute_replenishment_items(warehouse=b)[0]['in_transit_po_qty'] == 0
        assert get_material_in_transit_quantities([mid])[mid]['po_qty'] == 34


def _request(client, ids, qty, key='alert-one', **headers):
    return client.post('/alert/create_purchase_request',
                       json={'items': [{'material_id': ids['material'], 'quantity': qty}],
                             'warehouse_name': '导入甲仓', 'warehouse_id': ids['warehouses'][0]},
                       headers={'X-Idempotency-Key': key, **headers})


@pytest.mark.parametrize('qty', ['1.004', 1.5, '0.999'])
def test_alert_device_before_rounding(buyer, qty):
    client, ids = buyer
    with w.app.app_context():
        w.db.session.get(w.Material, ids['material']).unit.name = '台'
        w.db.session.commit()
    response = _request(client, ids, qty)
    assert response.status_code == 400 and '整台' in response.json['msg']
    with w.app.app_context():
        assert w.PurchaseRequest.query.count() == 0


def test_review_alert_quantities(buyer):
    client, ids = buyer
    before = snapshot(ids)
    preview = _request(client, ids, '3.125')
    assert preview.status_code == 409 and preview.headers['X-WMS-Decimal-Review'] == '1'
    assert '3.125 → 3.13' in preview.json['msg']
    headers = {'X-WMS-Decimal-Confirmation': preview.json['confirmation']}
    assert _request(client, ids, '4.125', **headers).status_code == 409
    with w.app.app_context():
        assert w.PurchaseRequest.query.count() == 0
    saved = _request(client, ids, '3.125', **headers)
    assert saved.status_code == 200
    assert _request(client, ids, '3.125').json == saved.json
    assert _request(client, ids, '5').status_code == 409
    with w.app.app_context():
        req = w.PurchaseRequest.query.one()
        item = req.items[0]
        assert (req.status, item.quantity, item.estimated_amount) == ('pending', 3.13, 9.39)
        assert item.project_warehouse_id == ids['warehouses'][0]
        assert w.OperationLog.query.filter_by(target_type='purchase_request', target_id=req.id).count() == 1
    assert _request(client, ids, 1, 'explicit-new').json['id'] != saved.json['id']
    assert snapshot(ids) == before


def test_alert_operation_failure_releases_receipt(buyer):
    client, ids = buyer
    def fail(mapper, connection, target):
        if target.operation_type == '库存预警一键转采购申请':
            raise RuntimeError('synthetic log failure')
    event.listen(w.OperationLog, 'before_insert', fail)
    try:
        failed = _request(client, ids, 2)
    finally:
        event.remove(w.OperationLog, 'before_insert', fail)
    with w.app.app_context():
        assert w.PurchaseRequest.query.count() == 0
    assert failed.status_code == 500
    assert _request(client, ids, 2).status_code == 200
    with w.app.app_context():
        assert w.PurchaseRequest.query.count() == 1


def test_unplaced_request_quantities(buyer):
    from services.purchase_followup import work_order_purchase_followup
    client, ids = buyer
    assert _request(client, ids, 5).status_code == 200
    with w.app.app_context(), w.app.test_request_context('/'):
        for wid, expected in zip(ids['warehouses'][:2], [5, 0]):
            order = w.WorkOrder(work_order_no=f'WO-{wid}', material_id=ids['material'], planned_quantity=1,
                                issue_warehouse_id=wid, receipt_warehouse_id=wid, status='released',
                                planned_start_date=date.today())
            w.db.session.add(order)
            w.db.session.flush()
            w.db.session.add(w.WorkOrderMaterial(work_order_id=order.id, material_id=ids['material'],
                                                 per_unit_qty=50, planned_qty=50))
            w.db.session.commit()
            row, = work_order_purchase_followup(w.db.session.get(w.Warehouse, wid))
            assert row['unplaced_quantity'] == expected
            assert row['shortage'] == 50 - row['stock_used']


def test_ai_fully_converted_request_is_not_counted_twice(buyer):
    client, ids = buyer
    assert _request(client, ids, 2).status_code == 200
    with w.app.app_context(), w.app.test_request_context('/'):
        mid = ids['material']
        line = _supply(ids, 2)
        line.quantity = 2
        req = w.PurchaseRequest.query.one()
        req.status = 'approved'
        line.purchase_request_item_id = req.items[0].id
        w.db.session.commit()
        candidates, skipped = w._ai_purchase_replenishment_candidates()
        assert [(row['material'].id, row['suggested_qty']) for row in candidates] == [(mid, 3)], skipped
        assert w._ai_replenishment_open_qty([mid]) == ({mid: 2}, set())


def test_review_alert_thresholds(import_state):
    client, ids = import_state
    with w.app.app_context():
        w.set_system_setting('inventory_alert_enabled', '1')
        w.db.session.get(w.Material, ids['material']).min_stock = 1
        w.db.session.commit()
    url = '/alert/batch_update_thresholds'
    payload = {'ids': [ids['material']], 'min_stock': '3.125', 'safety_stock': ''}
    preview = client.post(url, json=payload)
    assert preview.status_code == 409 and '3.125 → 3.13' in preview.json['msg']
    with w.app.app_context():
        assert w.db.session.get(w.Material, ids['material']).min_stock == 1
    headers = {'X-WMS-Decimal-Confirmation': preview.json['confirmation']}
    assert client.post(url, json=payload, headers=headers).json['status'] == 'success'
    with w.app.app_context():
        m = w.db.session.get(w.Material, ids['material'])
        assert m.min_stock == 3.13
        m.unit.name = '台'
        w.db.session.commit()
    assert client.post(url, json=payload, headers=headers).status_code == 400
    assert client.post(url, json={**payload, 'min_stock': 'NaN'}).status_code == 400
    assert client.post(url, json={'ids': payload['ids'], 'action': 'disable'}).status_code == 200
