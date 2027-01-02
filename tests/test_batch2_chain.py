"""同一套隔离凭证验证试算、改版、请购、到货、冲回，不能用报表夹具替代实际办理。"""
from datetime import date, timedelta

import app as w
from models import WorkOrder, WorkOrderMaterial
from models.documents import ProjectBOMRevision
from services.warehouse_stock_service import apply_stock_delta
from tests.accuracy_browser_replay import save_replay
from tests.document_revision_client import document_post
from tests.test_project_equipment_http import _post, _sales_fixture, engineering_case, receipt_case


def _start(case):
    client, keys = case
    cid, _, wh, mid = keys
    sale, lines = _sales_fixture(keys, [2])
    root = f'/contract/{cid}/project-bom'
    bid = _post(client, f'/sales/{sale}/create_work_order', dict(
        issue_warehouse_id=wh, receipt_warehouse_id=wh,
        items=[dict(sales_order_item_id=lines[0], quantity=2)]), 'b-order')['work_orders'][0]['id']
    version = _post(client, root + f'/save?work_order={bid}', dict(
        mode='replace', items=[dict(code='RETRY', quantity=8)]), 'b-v1')['id']
    _post(client, f'/work_order/{bid}/release', {}, 'release')
    with w.app.app_context():
        db = w.db.session
        b = db.get(WorkOrder, bid)
        b.planned_start_date = date.today() + timedelta(days=2)
        material = db.get(w.Material, mid)
        ok, msg = apply_stock_delta(material, 10, transaction_type='in', reference_type='opening_stock',
                                    warehouse=b.issue_warehouse, operator_id=w.User.query.one().id)
        assert ok, msg
        fg = w.Material(code='FG-A', name='普通工单成品', unit_id=material.unit_id, stock=0)
        vendor = w.Supplier(code='SUP-B', name='合成工程供方')
        db.add_all([fg, vendor])
        db.flush()
        a = WorkOrder(work_order_no='WO-A', status='released', material_id=fg.id, planned_quantity=1,
                      issue_warehouse_id=wh, receipt_warehouse_id=wh,
                      planned_start_date=date.today() + timedelta(days=1))
        a.materials.append(WorkOrderMaterial(material_id=mid, planned_qty=8, per_unit_qty=8, unit_id=material.unit_id))
        db.add(a)
        db.commit()
        return root, version, a.id, bid, vendor.id


def _buy(client, request_id, supplier_id, wh):
    def command(path, **payload):
        result = document_post(client, path, json=payload)
        assert result.status_code == 200 and result.json['status'] == 'success', (path, result.json)
        return result.json

    path = f'/purchase_request/{request_id}'
    command(path + '/approve')
    command(path + '/create_purchase_order', supplier_id=supplier_id)
    with w.app.app_context():
        po = w.PurchaseOrder.query.one()
        item, = po.items
        oid, line, number = po.id, item.id, po.order_no
    command(f'/purchase_order/{oid}/lines/{line}/change', revision=0, quantity=8, confirmed_quantity=3,
            receipt_date=str(date.today() + timedelta(days=1)), warehouse_id=wh, reason='首批承诺3件')
    return dict(oid=oid, line=line, number=number)


def _source_access(po_number, in_number, wh):
    from io import BytesIO
    from openpyxl import load_workbook
    params = dict(warehouse_id=wh, material_code='RETRY')
    for role in ('warehouse', 'purchase', 'production', 'finance', 'sales', 'viewer'):
        with w.app.app_context():
            user = w.User(username='chain-' + role, role=role, password_hash='unused', must_change_password=False)
            w.db.session.add(user)
            w.db.session.commit()
            key = user.id
        reader = w.app.test_client()
        with reader.session_transaction() as session:
            session['_user_id'] = str(key)
            session['_fresh'] = True
        for url in ('/report/api/ledger', '/report/api/in_detail',
                    '/api/mobile/report/stock_ledger', '/api/mobile/report/in_out_detail'):
            result = reader.get(url, query_string=params)
            if role == 'viewer':
                assert result.status_code == 403 and in_number not in result.text
                continue
            assert result.status_code == 200 and in_number in result.text, (url, role, result.json)
            can_view = role in ('warehouse', 'purchase')
            assert (po_number in result.text) == can_view, (role, url, result.json)
            if url.startswith('/report/'):
                excel = reader.get(url, query_string=dict(params, export='excel'))
                cells = list(load_workbook(BytesIO(excel.data), read_only=True).active.values)
                assert (po_number in str(cells)) == can_view, (role, url, cells)
            if role == 'production':
                assert 'purchase_order_detail' not in result.text and '/purchase_order/' not in result.text


def test_posted_trace_and_shared_shortage_at_every_step(engineering_case, tmp_path):
    client, (_, _, wh, mid) = engineering_case
    root, v1, aid, bid, supplier_id = _start(engineering_case)
    proof = dict(warehouse=wh, material=mid, a=aid, b=bid, steps=[])

    def check(stage, revision, gap, stock=10, arriving=0, requestable=None):
        result = client.get('/api/mrp/work-demand', query_string={'warehouse_id': wh})
        assert result.status_code == 200, (stage, result.json)
        a, b = result.json['rows']
        assert (a['work_order_id'], a['stock_used'], a['shortage']) == (aid, 8, 0), a
        assert (b['work_order_id'], b['shortage'], b['arrival_quantity']) == (bid, gap, arriving), b
        if requestable is not None:
            assert b['requestable'] == requestable, b
        with w.app.app_context():
            db = w.db.session
            source = db.get(WorkOrder, aid)
            line, = source.materials
            assert (line.planned_qty, line.issued_qty, line.returned_qty) == (8, 0, 0)
            assert not ProjectBOMRevision.query.filter_by(work_order_id=aid).count()
            assert ProjectBOMRevision.query.filter_by(work_order_id=bid).order_by(
                ProjectBOMRevision.id.desc()).first().id == revision
            assert db.get(w.Material, mid).stock == stock
            assert w.get_warehouse_stock_quantities(db.get(w.Warehouse, wh))[mid] == stock
            assert sum(t.quantity for t in w.StockTransaction.query.filter_by(material_id=mid)) == stock
            proof['a_line'] = line.id
        proof['steps'].append(dict(stage=stage, version=revision, b=b['work_order_no'], stock=stock,
                                   a_used=a['stock_used'], b_used=b['stock_used'], gap=b['shortage'],
                                   arriving=b['arrival_quantity'], requestable=b['requestable']))

    check('原版', v1, 6)
    preview = client.post(root + f'/preview?work_order={bid}', json=dict(
        mode='patch', revision_id=v1, items=[dict(code='RETRY', quantity=10)])).json
    impact, = preview['impact']['rows']
    assert (impact['change'], impact['shortage']) == (2, 8), impact
    proof['preview'] = [impact['change'], impact['shortage']]
    check('试算后', v1, 6)
    v2 = _post(client, root + f'/save?work_order={bid}', preview['payload'], 'v2')['id']
    check('发布', v2, 8, requestable=8)
    pr = _post(client, root + '/purchase-request', dict(
        work_order_id=bid, revision_id=v2, warehouse_id=wh, expected_date=str(date.today() + timedelta(days=2)),
        items=[dict(material_id=mid, quantity=8)]), 'request')
    proof['request'] = pr['order_no']
    check('请购', v2, 8, requestable=0)
    po = proof['order'] = _buy(client, pr['id'], supplier_id, wh)
    check('采购确认', v2, 5, arriving=3)
    receipt = _post(client, f"/purchase_order/{po['oid']}/create_in_order", dict(
        warehouse_id=wh, items=[dict(item_id=po['line'], quantity=1)]), 'receipt')
    path = f"/in_order/{receipt['id']}"
    assert document_post(client, path + '/complete?force=1', json={}).json['status'] == 'success'
    check('实收', v2, 5, 11, 2)
    with w.app.app_context():
        doc = w.db.session.get(w.InOrder, receipt['id'])
        order_no, in_line = doc.order_no, doc.items[0].id

    def ledger():
        rows = client.get('/report/api/ledger', query_string=dict(warehouse_id=wh, material_code='RETRY')).json['data']
        return [r for r in rows if r['reference_no'] == order_no]

    booked, = ledger()
    trace, = booked['trace_lines']
    assert trace['line_id'] == in_line
    assert any(s['type'] == 'purchase_order' and s['line_id'] == po['line'] for s in trace['sources'])
    assert any(s['type'] == 'work_order' and s['id'] == bid for s in trace['sources']), trace
    assert client.get(booked['trace_link']).status_code == 200
    _source_access(po['number'], order_no, wh)
    assert document_post(client, path + '/revert', json={}).json['status'] == 'success'
    document_post(client, path + '/revert', json={})
    check('冲回及重复', v2, 5, 10, 3)
    original, reverse = ledger()
    assert reverse['trace_lines'][0]['original_transaction_id'] == original['transaction_id']
    assert original['related_transaction_ids'] == [reverse['transaction_id']]
    proof.update(receipt=order_no, line=in_line, booked=original['trace_text'], reversal=reverse['trace_text'])
    save_replay(tmp_path, 'chain', proof)
