"""N2：从合法单据核对四仓直达、列表、试算和已办删除保护。"""
from datetime import date, timedelta
import json

import pytest

import app as w
from tests.document_revision_client import document_post
from tests.test_project_equipment_http import _post, engineering_case, receipt_case
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot


def _stores():
    with w.app.app_context():
        return {r.id: r.name for r in w.Warehouse.query.order_by(w.Warehouse.id)}


def _second(uid):
    client = w.app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(uid)
        session['_fresh'] = True
    return client


def _receive(client, vendor, wid, qty):
    return _post(client, '/in_order/add', dict(
        warehouse_id=wid, supplier_id=vendor, business_type='采购入库', save_and_complete=True,
        items=[dict(code='S2-A', quantity=qty, price=2)]), f'buy-{wid}-{qty}')['id']


def test_completed_receipt_delete_keeps_source_and_stock(engineering_case, record_property):
    client, keys = engineering_case
    vendor, _, _, uid, other = _masters(keys)
    oid = _receive(client, vendor, other, 20)
    initial = _snapshot()
    with w.app.app_context():
        receipt = w.db.session.get(w.InOrder, oid)
        number, line = receipt.order_no, receipt.items[0].id
    for who, actor in [('admin', client), ('warehouse', _second(uid))]:
        for path, payload, status in [(f'/in_order/{oid}/delete', {}, 409),
                                      ('/in_order/batch_delete', {'ids': [oid]}, 400)]:
            response = document_post(actor, path, json=payload)
            record_property('delete', json.dumps([who, number, line, path, response.status_code,
                                                 response.json], ensure_ascii=False))
            assert response.status_code == status and '不能' in response.json['msg'], response.json
            with w.app.app_context():
                doc = w.db.session.get(w.InOrder, oid)
                assert (doc.order_no, doc.status, doc.items[0].id) == (number, 'completed', line)
            assert _snapshot() == initial


@pytest.mark.parametrize('kind', ['in_order', 'sales', 'opening_stock', 'transfer'])
def test_direct_navigation_and_filtered_list(engineering_case, record_property, kind):
    client, keys = engineering_case
    vendor, mid, _, uid, _ = _masters(keys)
    stores = _stores()
    ids = {wid: [] for wid in stores}
    if kind == 'transfer':
        for wid in stores:
            _receive(client, vendor, wid, 20)
    for i in range(2):
        for wid, name in stores.items():
            tag = f'{kind}-{wid}-{i}'
            if kind == 'in_order':
                oid = _receive(client, vendor, wid, 20+i)
            elif kind == 'sales':
                oid = _post(client, '/sales/add', dict(customer_id=keys[1], warehouse_id=wid,
                            items=[dict(code='S2-A', quantity=2+i, price=3)]), tag)['id']
            elif kind == 'opening_stock':
                _post(client, '/opening_stock/save', dict(warehouse_id=wid, date=str(date.today()),
                      items=[dict(material_id=mid['AB'[i]], warehouse_id=wid, quantity=3, price=1)]), tag)
                with w.app.app_context():
                    oid = w.OpeningStockDoc.query.order_by(w.OpeningStockDoc.id.desc()).first().id
            else:
                target = next(n for n in stores.values() if n != name)
                oid = _post(client, '/transfer/save_table', dict(header=dict(from_warehouse=name,
                            to_warehouse=target), items=[dict(code='S2-A', quantity=1+i, price=1)]), tag)['id']
            ids[wid].append(oid)
    url = '/api/document_navigation/' + kind
    for wid, pair in ids.items():
        for pos, current in enumerate(pair):
            for scope in ({}, {'nav_scope': 1}):
                actor = _second(uid) if kind == 'in_order' and pos else client
                result = actor.get(url, query_string=dict(scope, current_id=current)).json
                record_property(kind, json.dumps([wid, pair, scope, current, result], ensure_ascii=False))
                assert result['status'] == 'success' and result['total'] == 2
                assert [d['id'] for d in result['list']] == pair
                assert (result['position'], result['first_id'], result['last_id']) == (pos+1, *pair)
                assert (result['prev_id'], result['next_id']) == (
                    pair[0] if pos else None, None if pos else pair[1])
            if kind != 'transfer':
                other = next(k for k in stores if k != wid)
                clash = client.get(url, query_string=dict(current_id=current, warehouse_id=other))
                assert clash.status_code == 400
            if kind in ('in_order', 'sales'):
                status = 'completed' if kind == 'in_order' else 'draft'
                args = dict(nav_list=1, current_id=current, status=status, sort='order_no', order='desc',
                            warehouse_id=wid, page=2-pos, per_page=1)
                result = client.get(url, query_string=args).json
                assert [d['id'] for d in result['list']] == pair[::-1]
                assert result['position'] == 2-pos
                if kind == 'sales':
                    result = client.get(url, query_string=dict(args, warehouse_id='')).json
                    assert [d['id'] for d in result['list']] == sorted(sum(ids.values(), []), reverse=True)
    assert _snapshot()


def test_warehouse_supply_by_arrival_and_source(engineering_case, record_property):
    client, keys = engineering_case
    vendor, mid, _, _, second = _masters(keys)
    for wid, qty in zip(_stores(), (5, 20, 30, 50)):
        _post(client, '/opening_stock/save', dict(warehouse_id=wid, date=str(date.today()), items=[
              dict(material_id=mid['A'], warehouse_id=wid, quantity=qty, price=1)]), f'open-{wid}')
    today = date.today()
    sale = _post(client, '/sales/add', dict(customer_id=keys[1], contract_id=keys[0], warehouse_id=keys[2],
                 delivery_date=str(today+timedelta(days=5)), items=[
                     dict(code='S2-A', quantity=150, price=3)]), 'demand')['id']
    _post(client, f'/sales/{sale}/confirm', {}, 'confirm')
    for days in [1, 8]:
        po = _post(client, '/purchase_order/save', dict(supplier_id=vendor, date=str(today), items=[
                   dict(code='S2-A', material_id=mid['A'], quantity=20+days, price=1)]), f'po-{days}')['id']
        with w.app.app_context():
            line = w.db.session.get(w.PurchaseOrder, po).items[0].id
        change = document_post(client, f'/purchase_order/{po}/lines/{line}/change', json=dict(
            revision=0, quantity=20+days, confirmed_quantity=20, warehouse_id=second,
            receipt_date=str(today+timedelta(days=days)), reason='合成到仓确认'))
        assert change.json['status'] == 'success', change.json
    before = _snapshot()
    for scope, stock, supply in [(keys[2], 5, 0), (None, 105, 20)]:
        run = _post(client, '/mrp/run', dict(scope_type='sales_order', sales_order_ids=[sale],
                     warehouse_id=scope, include_in_transit=True, include_allocations=False), f'scope-{scope}')
        with w.app.app_context():
            row = w.MrpRunItem.query.filter_by(mrp_run_id=run['id'], material_id=mid['A']).one()
            values = (row.on_hand_qty, row.in_transit_qty, row.net_requirement)
            record_property('supply', json.dumps([sale, scope, run['id'], row.id, values]))
            assert values == (stock, supply, 150-stock-supply)
    assert _snapshot() == before
