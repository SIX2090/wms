"""第三批实际单据回归。各例独立建账。"""
from datetime import date, timedelta

import pytest
import app as w

from tests.test_batch2_impact import _plan, _return
from tests.test_project_equipment_http import _post, _sales_fixture, engineering_case, receipt_case
from tests.test_saved_subcontract_service import workshop
from tests.test_flow_chain_20261214 import _masters
from tests.test_accuracy_mrp import assembly
from tests.document_revision_client import document_post


def _view(client, kind, key):
    result = client.get(f'/api/material-control/{kind}/{key}')
    assert result.status_code == 200, (result.status_code, result.json)
    return result.json


def _save(client, kind, key, action, tag, **fields):
    data = dict(token=_view(client, kind, key)['token'], action=action, **fields)
    return _post(client, f'/api/material-control/{kind}/{key}', data, tag)


def _pack(case, ratio='12'):
    client, keys = case
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1')
        unit = w.Unit(name='箱', code='CARTON')
        w.db.session.add(unit)
        w.db.session.commit()
        uid = unit.id
    _save(client, 'pack', keys[3], 'pack', 'new-pack', unit=uid, ratio=ratio, barcode='CASE-12')
    return _view(client, 'pack', keys[3])['rows'][0]


def test_pack_purchase_and_receipts(engineering_case):
    client, keys = engineering_case
    wh, mid = keys[2:]
    vendor, other = _masters(keys)
    pack = _pack(engineering_case)
    line = dict(code='RETRY', quantity=10, price=120, pack_id=pack['id'])
    po = _post(client, '/purchase_order/save', dict(supplier_id=vendor, items=[line]), 'pack-po')
    with w.app.app_context():
        row, = w.db.session.get(w.PurchaseOrder, po['id']).items
        assert (row.quantity, row.price, row.amount) == (120, 10, 1200)
        assert row.packing['quantity'] == 10
        lid = row.id
    for i, count in enumerate((4, 6)):
        draft = _post(client, f"/purchase_order/{po['id']}/create_in_order", dict(
            warehouse_id=wh, items=[dict(item_id=lid, quantity=count, pack_id=pack['id'])]), f'pack-in-{i}')
        assert document_post(client, f"/in_order/{draft['id']}/complete?force=1", json={}).json['status'] == 'success'
        with w.app.app_context():
            received, = w.db.session.get(w.InOrder, draft['id']).items
            assert received.quantity == count * 12 and received.packing['quantity'] == count
            assert received.amount == count * 120
    with w.app.app_context():
        assert w.db.session.get(w.Material, mid).stock == 120
        assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, other)).get(mid, 0) == 0


def test_pack_manual_amount_and_invalid_ratio(engineering_case):
    client, keys = engineering_case
    vendor, _ = _masters(keys)
    pack = _pack(engineering_case, '3')
    data = dict(save_and_complete=True, business_type='采购入库', warehouse_id=keys[2], supplier_id=vendor,
                items=[dict(code='RETRY', quantity=1, price=100, pack_id=pack['id'])])
    saved = _post(client, '/in_order/add', data, 'manual')
    with w.app.app_context():
        item, = w.db.session.get(w.InOrder, saved['id']).items
        assert item.quantity == 3 and item.amount == 100 and item.in_order.total_amount == 100
    data['items'][0]['pack_id'] = 999999
    fail = client.post('/in_order/add', json=data)
    assert fail.json['status'] == 'error'
    with w.app.app_context():
        assert w.db.session.get(w.Material, keys[3]).stock == 3


def _alternate(case):
    client, keys = case
    cid, _, wh, mid = keys
    sale, lines = _sales_fixture(keys, [2])
    wid = _post(client, f'/sales/{sale}/create_work_order', dict(
        issue_warehouse_id=wh, receipt_warehouse_id=wh,
        planned_start_date=str(date.today() + timedelta(days=3)),
        items=[dict(sales_order_item_id=lines[0], quantity=2)]), 'sub-work')['work_orders'][0]['id']
    with w.app.app_context():
        mat = w.Material(code='ALT-B', name='替代料乙', stock=0, unit_id=w.db.session.get(w.Material, mid).unit_id)
        w.db.session.add(mat)
        w.db.session.commit()
        bid = mat.id
    _save(client, 'work', wid, 'rule', 'new-rule', material=mid, code='ALT-B', ratio='2')
    root = f'/contract/{cid}/project-bom'
    rev = _post(client, root + f'/save?work_order={wid}', dict(
        mode='replace', items=[dict(code='RETRY', quantity=3)]), 'sub-v1')['id']
    _post(client, f'/work_order/{wid}/release', {}, 'sub-release')
    return wid, bid, rev


def _issue(client, wid):
    option, = _view(client, 'work', wid)['options']
    draft = _save(client, 'work', wid, 'issue', 'issue-alt', rule=option['id'], quantity='6', reason='指定替代')
    rid = draft['id']
    _post(client, f'/requisition/{rid}/complete', {}, 'issue-complete')
    return rid


def test_substitute_issue_and_return(engineering_case):
    client, keys = engineering_case
    wh, mid = keys[2:]
    vendor, _ = _masters(keys)
    wid, bid, rev = _alternate(engineering_case)
    _post(client, '/in_order/add', dict(save_and_complete=True, business_type='采购入库', warehouse_id=wh,
          supplier_id=vendor, items=[dict(code='ALT-B', quantity=10, price=1)]), 'supply-b')

    def check(stock, remaining):
        row, = client.get('/api/mrp/work-demand', query_string=dict(warehouse_id=wh)).json['rows']
        assert row['remaining'] == row['shortage'] == remaining, row
        with w.app.app_context():
            assert w.db.session.get(w.Material, bid).stock == stock and w.db.session.get(w.Material, mid).stock == 0
            from models.documents import ProjectBOMRevision
            from services.project_bom_supply import project_issue_quantities
            assert project_issue_quantities(w.db.session.get(ProjectBOMRevision, rev))[mid]['still_needed'] == remaining
    check(10, 3)
    rid = _issue(client, wid)
    check(4, 0)
    _return(client, rid, bid, 2)
    check(6, 1)
    row, = _view(client, 'work', wid)['rows']
    assert row['net'] == 4 and row['code'] == 'ALT-B'
    _save(client, 'work', wid, 'usage', 'actual', line=row['line'], consumed='3', balance='1')
    check(6, 1)


def test_usage_snapshot_and_new_return(engineering_case):
    client, _, _, wid, rid = _plan(engineering_case, issued=10)
    row, = _view(client, 'work', wid)['rows']
    request = dict(line=row['line'], consumed='7', balance='1', recover='1', scrap='1', reason='边料')
    _save(client, 'work', wid, 'usage', 'usage-1', **request)
    row, = _view(client, 'work', wid)['rows']
    assert row['checked'] and row['gap'] == 0
    _return(client, rid, engineering_case[1][3], 1)
    row, = _view(client, 'work', wid)['rows']
    assert row['net'] == 9 and not row['checked'] and row['recover'] == 0
    with w.app.app_context():
        assert w.db.session.get(w.Material, engineering_case[1][3]).stock == 1


def test_vendor_balance_never_posts(workshop):
    client, form, _, _, mid = workshop
    key = form['subcontract_order_id']
    response = client.post('/subcontract/issue/add', data=form, headers={'X-Idempotency-Key': 'vendor-send'})
    assert response.status_code == 200, response.json
    _save(client, 'vendor', key, 'count', 'count-1', material=mid, balance='0', reason='待核')
    row, = _view(client, 'vendor', key)['rows']
    assert row['balance'] == 0 and row['gap'] is None and row['issued'] == 3
    with w.app.app_context():
        assert w.db.session.get(w.Material, mid).stock == 9


def test_vendor_link_survives_purpose_change(workshop):
    from services.production_reconciliation import build_subcontract_reconciliation
    from services.subcontract_returns import _returns
    client, form, _, _, mid = workshop
    key = form['subcontract_order_id']
    assert client.post('/subcontract/issue/add', data=form, headers={'X-Idempotency-Key': 'vendor-bug'}).status_code == 200
    draft = _post(client, f'/subcontract/{key}/create_return_draft',
                  dict(items=[dict(material_id=mid, quantity=1)]), 'vendor-return')
    _post(client, f"/in_order/{draft['id']}/complete", {}, 'vendor-confirm')
    with w.app.app_context():
        source = w.db.session.get(w.SubcontractOrder, key)
        doc = w.db.session.get(w.InOrder, draft['id'])
        doc.purpose = '旧凭证用途已更名'
        w.db.session.commit()
        assert _returns(source).one().id == doc.id
        assert build_subcontract_reconciliation(source)['materials'][0]['returned_qty'] == 1


def test_register_material_control_routes(engineering_case):
    assert all(k in w.app.view_functions for k in ('lookup_material_packages', 'material_control_save', 'material_control_view'))


def test_lookup_material_packages(engineering_case):
    client, keys = engineering_case
    pack = _pack(engineering_case)
    url = '/api/material-control/packages'
    assert client.get(url, query_string=dict(barcode='CASE-12')).json['selected'] == pack['id']
    assert client.get(url, query_string=dict(barcode='CASE-12', code='X')).status_code == 400


@pytest.mark.parametrize('role,read,write', [('admin', True, True), ('warehouse', True, True), ('purchase', True, False),
    ('production', False, False), ('viewer', False, False), ('finance', False, False), ('sales', False, False)])
def test_material_control_view(engineering_case, role, read, write):
    client, keys = engineering_case
    with w.app.app_context():
        w.User.query.one().role = role
        w.db.session.commit()
    path = f'/api/material-control/pack/{keys[3]}'
    result = client.get(path)
    assert result.status_code == (200 if read else 403)
    if read:
        assert result.json['editable'] == write
    if not write:
        assert client.post(path, json={'action':'pack'}).status_code == 403


@pytest.mark.parametrize('ratio', ['0', '-3', 'NaN', '1.23456789', '99e109'])
def test_material_control_save(engineering_case, ratio):
    client, keys = engineering_case
    info = _pack(engineering_case)
    key = keys[3]
    before = _view(client, 'pack', key)
    fail = client.post(f'/api/material-control/pack/{key}', json=dict(
        action='pack', unit=info['unit_id'], rule=info['id'], ratio=ratio, token=before['token']))
    assert fail.status_code == 400
    assert _view(client, 'pack', key) == before


def _raw_in(client, wh, vendor, code, qty, tag, **extra):
    data = dict(save_and_complete=True, business_type='采购入库', supplier_id=vendor, warehouse_id=wh,
                items=[dict(code=code, quantity=qty, price=120, **extra)])
    return _post(client, '/in_order/add', data, tag)['id']


def test_packed_return_keeps_original_snapshot(engineering_case):
    from tests.test_flow_chain_20261214 import _balances
    client, keys = engineering_case
    wh, mid = keys[2:]
    vendor, _ = _masters(keys)
    info = _pack(engineering_case)
    ino = _raw_in(client, wh, vendor, 'RETRY', 10, 'full', pack_id=info['id'])
    with w.app.app_context():
        row = w.db.session.get(w.InOrder, ino).items[0]
        lid = row.id
    issue = _post(client, '/out_order/add', dict(business_type='领料单', warehouse_id=wh,
                  items=[dict(code='RETRY', quantity=5, price=1)]), 'split')
    _post(client, f"/out_order/{issue['id']}/complete", {}, 'split-post')
    assert _balances(mid) == {wh: 115}
    _save(client, 'pack', mid, 'pack', 'change', rule=info['id'], unit=info['unit_id'], ratio=10)
    data = dict(business_type='采购退货出库', supplier_id=vendor, warehouse_id=wh, customer='隔离供应商',
                source_in_order_id=ino, items=[dict(code='RETRY', quantity=1, price=120,
                pack_id=info['id'], source_in_order_item_id=lid)])
    ret = _post(client, '/out_order/add', data, 'out-pack')
    path = f"/out_order/{ret['id']}"
    _post(client, path + '/complete', {}, 'out-pack-done')
    assert _balances(mid) == {wh: 103}
    with w.app.app_context():
        row = w.db.session.get(w.OutOrder, ret['id']).items[0]
        assert row.amount == 120 and row.packing['source_line'] == lid
    _post(client, path + '/revert', {}, 'out-pack-undo')
    duplicate = client.post(path + '/revert', json={}, headers={'X-Idempotency-Key':'out-pack-undo'})
    assert duplicate.status_code == 400 and '反提交' in duplicate.json['msg']
    assert _balances(mid) == {wh: 115}
    pack = _view(client, 'pack', mid)['rows'][0]
    _raw_in(client, wh, vendor, 'RETRY', 1, 'next', pack_id=pack['id'])
    assert _balances(mid) == {wh: 125}


def _vendor(client, vendor, product, raw, per, issued, qty, scrap=0):
    with w.app.app_context():
        mat = w.db.session.get(w.Material, product)
        basis = {str(product): dict(bom_id=1, bom_no='FROZEN', lines=[dict(
            material_id=raw, per_unit_qty=per, unit_id=mat.unit_id)])}
        order = w.SubcontractOrder(order_no='SC-1', warehouse='重试仓', supplier_id=vendor, bom_snapshot=basis)
        w.db.session.add(order)
        w.db.session.flush()
        w.db.session.add(w.SubcontractItem(subcontract_order_id=order.id, material_id=product, quantity=12))
        w.db.session.commit()
        key = order.id
        code = w.db.session.get(w.Material, raw).code
    for action, mid, text, count in [('issue', raw, code, issued), ('receive', product, 'RETRY', qty)]:
        form = dict(subcontract_order_id=key, material_id=mid, material_code=text, quantity=count,
                    warehouse='重试仓', save_and_complete='1', scrap_quantity=scrap if action == 'receive' else 0, price=2)
        result = client.post(f'/subcontract/{action}/add', data=form, headers={'X-Idempotency-Key': 'sc-' + action})
        assert result.status_code == 200 and result.json['completed'], result.json
    return key


def _arrive(client, key, mid, tag):
    draft = _post(client, f'/subcontract/{key}/create_return_draft', dict(
        items=[dict(material_id=mid, quantity=1)]), tag + '-draft')
    url = f"/in_order/{draft['id']}/complete"
    if tag == 'again':
        warning = client.post(url, json={})
        assert warning.json['status'] == 'warning' and warning.json['anomalies']
        url += '?force=1'
    _post(client, url, {}, tag + '-posted')
    duplicate = client.post(url, json={}, headers={'X-Idempotency-Key':tag + '-posted'})
    assert duplicate.status_code == 400 and duplicate.json['code'] == 'DOCUMENT_STATE_CHANGED'
    return draft['id']


def test_full_physical_chain(engineering_case):
    from tests.test_flow_chain_20261214 import _balances
    client, keys = engineering_case
    wh, aid = keys[2:]
    vendor, _ = _masters(keys)
    wid, bid, rev = _alternate(engineering_case)
    pack = _pack((client, (*keys[:3], bid)))
    po = _post(client, '/purchase_order/save', dict(supplier_id=vendor, items=[dict(
        code='ALT-B', quantity=2, price=120, pack_id=pack['id'])]), 'b-po')
    draft = _post(client, f"/purchase_order/{po['id']}/create_in_order", dict(warehouse_id=wh), 'b-receipt')
    _post(client, f"/in_order/{draft['id']}/complete", {}, 'b-receipt-posted')
    assert _balances(bid) == {wh: 24}
    rid = _issue(client, wid)
    assert _balances(bid) == {wh: 18}
    _return(client, rid, bid, 2)
    row, = _view(client, 'work', wid)['rows']
    assert row['net'] == 4 and row['equivalent'] == 2 and row['revision'] == rev
    _save(client, 'work', wid, 'usage', 'done', line=row['line'], consumed=3, balance=1)
    assert _balances(bid) == {wh: 20}
    key = _vendor(client, vendor, aid, bid, 2, 12, 5)
    assert _balances(bid) == {wh: 8} and _balances(aid) == {wh: 5}
    _save(client, 'vendor', key, 'count', 'count-2', material=bid, balance=2)
    _save(client, 'vendor', key, 'count', 'count-3', material=bid, balance=1, transit=1, proof='回单 01', reason='发回')
    assert _balances(bid) == {wh: 8}
    _arrive(client, key, bid, 'receive-return')
    vendor_row, = _view(client, 'vendor', key)['rows']
    assert vendor_row['theoretical'] == 10 and vendor_row['balance'] == 1
    assert vendor_row['gap'] == vendor_row['transit'] == 0 and vendor_row['stale']
    actual, = _view(client, 'work', wid)['rows']
    assert _balances(bid) == {wh: 9}
    assert 24 == 9 + actual['consumed'] + actual['balance'] + vendor_row['theoretical'] + vendor_row['balance']


def test_vendor_count_and_transit(engineering_case):
    client, keys = engineering_case
    wh, aid = keys[2:]
    vendor, _ = _masters(keys)
    _, bid, _ = _alternate(engineering_case)
    _raw_in(client, wh, vendor, 'ALT-B', 30, 'initial')
    key = _vendor(client, vendor, aid, bid, 3, 30, 8, 1)
    _arrive(client, key, bid, 'received')
    _save(client, 'vendor', key, 'count', 'v1', material=bid, balance=1, reason='待查')
    row, = _view(client, 'vendor', key)['rows']
    assert row['gap'] == 1 and row['net'] == 2 and row['theoretical'] == 27
    _save(client, 'vendor', key, 'count', 'v2', material=bid, balance=1, transit=1, proof='单号1', reason='已寄')
    assert _view(client, 'vendor', key)['rows'][0]['checked']
    _arrive(client, key, bid, 'again')
    row, = _view(client, 'vendor', key)['rows']
    assert row['net'] == 1 and row['transit'] == row['gap'] == 0 and row['returned'] == 2
    _save(client, 'vendor', key, 'count', 'v3', material=bid, balance=1, proof='报告', reason='已复核',
          vendor_used=25, vendor_loss=1, vendor_wip=1)
    row, = _view(client, 'vendor', key)['rows']
    assert row['actual_gap'] == row['gap'] == 0 and row['checked']
    with w.app.app_context():
        receipt = w.SubcontractReceive.query.one().id
    _post(client, f'/subcontract/receive/{receipt}/revert', {}, 'v-undo')
    row, = _view(client, 'vendor', key)['rows']
    assert row['theoretical'] == 0 and row['gap'] == 27 and row['stale']


def test_usage_revert_history_and_stale(engineering_case):
    from tests.test_flow_chain_20261214 import _balances
    from services.warehouse_stock_service import apply_stock_delta
    client, root, rev, wid, _ = _plan(engineering_case)
    wh, mid = engineering_case[1][2:]
    with w.app.app_context():
        ok, msg = apply_stock_delta(w.db.session.get(w.Material, mid), 100, transaction_type='in',
            reference_type='opening_stock', warehouse=w.db.session.get(w.Warehouse, wh), operator_id=w.User.query.one().id)
        assert ok, msg
        w.db.session.commit()
    from tests.test_batch2_impact import _preview
    preview = _preview(client, root, rev, 100)
    saved = _post(client, root + f'/save?work_order={wid}', preview['payload'], '100-plan')
    rid = _post(client, root + '/requisition', dict(revision_id=saved['id'], work_order_id=wid, warehouse_id=wh,
        items=[dict(material_id=mid, quantity=100)]), '100-issue')['id']
    _post(client, f'/requisition/{rid}/complete', {}, '100-issued')
    _return(client, rid, mid, 10)
    state = _view(client, 'work', wid)
    row, = state['rows']
    assert row['net'] == 90
    url = f'/api/material-control/work/{wid}'
    cmd = dict(token=state['token'], action='usage', line=row['line'], consumed=75, balance=8, recover=2, scrap=5, reason='已确认')
    assert client.post(url, json=dict(cmd, consumed=76)).status_code == 400
    for _ in range(2):
        _post(client, url, cmd, '100-check')
    assert client.post(url, json=cmd).status_code == 409
    data = _view(client, 'work', wid)
    assert len(data['history']) == 1 and data['rows'][0]['gap'] == 0
    assert _balances(mid) == {wh: 10}
    _post(client, f"/in_order/{row['links'][0][0]}/revert", {}, 'undo-10')
    data = _view(client, 'work', wid)
    assert data['rows'][0]['gap'] == 10 and data['rows'][0]['stale']
    assert data['history'][0]['facts']['net'] == 90 and _balances(mid) == {wh: 0}


def test_original_and_equivalent_cannot_double_issue(engineering_case):
    client, keys = engineering_case
    wh, mid = keys[2:]
    vendor, _ = _masters(keys)
    wid, bid, rev = _alternate(engineering_case)
    _raw_in(client, wh, vendor, 'ALT-B', 10, 'b')
    _raw_in(client, wh, vendor, 'RETRY', 1, 'a')
    root = f'/contract/{keys[0]}/project-bom'
    rid = _post(client, root + '/requisition', dict(revision_id=rev, work_order_id=wid, warehouse_id=wh,
        items=[dict(material_id=mid, quantity=1)]), 'a1')['id']
    _post(client, f'/requisition/{rid}/complete', {}, 'a1-done')
    before = _view(client, 'work', wid)
    option, = before['options']
    assert option['remaining'] == 2
    url = f'/api/material-control/work/{wid}'
    cmd = dict(token=before['token'], action='issue', rule=option['id'], quantity=4, reason='混领')
    assert client.post(url, json=dict(cmd, quantity=6)).status_code == 400
    draft = _post(client, url, cmd, 'mix')
    assert _view(client, 'work', wid)['options'][0]['remaining'] == 0
    assert client.post(url, json=cmd).status_code == 409
    _post(client, f"/requisition/{draft['id']}/complete", {}, 'b4-complete')
    assert _view(client, 'work', wid)['options'][0]['remaining'] == 0
    error = client.post(f"/requisition/{rid}/create_return_draft", json=dict(items=[dict(material_id=bid, quantity=2)]))
    assert error.json['status'] == 'error'


def test_optional_packages_per_material(engineering_case):
    from tests.test_flow_chain_20261214 import _balances
    client, keys = engineering_case
    wh, mid = keys[2:]
    vendor, _ = _masters(keys)
    info = _pack(engineering_case)
    _, bid, _ = _alternate(engineering_case)
    _save(client, 'pack', bid, 'pack', 'n', unit=info['unit_id'], ratio=24)
    other = _view(client, 'pack', bid)['rows'][0]
    _raw_in(client, wh, vendor, 'RETRY', 1, 'a', pack_id=info['id'], pack_barcode='CASE-12')
    _raw_in(client, wh, vendor, 'ALT-B', 1, 'b', pack_id=other['id'])
    assert _balances(mid) == {wh:12} and _balances(bid) == {wh:24}
    for key, extra in enumerate([dict(pack_id=info['id'], pack_ratio='1'), dict(pack_id=other['id']),
                                 dict(pack_id=info['id'], pack_barcode='99'), dict(pack_id=0)]):
        data = dict(save_and_complete=True, business_type='采购入库', supplier_id=vendor, warehouse_id=wh,
                    items=[dict(code='ALT-B', quantity=1), dict(code='RETRY', quantity=1, **extra)])
        result = client.post('/in_order/add', json=data, headers={'X-Idempotency-Key': f'wrong-{key}'})
        assert result.json['status'] == 'error'
    assert _balances(mid) == {wh:12} and _balances(bid) == {wh:24}


def test_additive_schema_roundtrip():
    import sqlite3
    from sqlalchemy import MetaData
    from schema_upgrade import apply_schema_upgrade, load_schema_models
    db = sqlite3.connect(':memory:')
    try:
        tables = load_schema_models()
        old = MetaData()
        new = ('material_pack', 'work_alternative', 'material_check')
        for table in tables.tables.values():
            if table.name not in new:
                table.to_metadata(old)
        for table in old.tables.values():
            for name in ('packing', 'substitution'):
                if name in table.c:
                    table._columns.remove(table.c[name])
        apply_schema_upgrade(db, old)
        db.execute("INSERT INTO material (id,code,name) VALUES (5,'OLD','历史')")
        db.commit()
        assert apply_schema_upgrade(db, tables) > 0
        assert apply_schema_upgrade(db, tables) == 0
        assert db.execute('SELECT code FROM material WHERE id=5').fetchone() == ('OLD',)
        assert db.execute("PRAGMA index_list('material_check')").fetchall()
        assert db.execute('SELECT COUNT(*) FROM material_pack').fetchone() == (0,)
    finally:
        db.close()


def test_ordinary_rule_freezes_on_release(assembly):
    from tests.test_flow_chain_20261214 import _balances
    client, ids = assembly
    wh = ids['warehouse']
    vendor, _ = _masters(ids)
    _raw_in(client, wh, vendor, 'T', 6, 't')
    wid = _post(client, '/work_order/add', dict(material_id=ids['S'], bom_id=ids['bom_S'], planned_quantity=1.5,
        issue_warehouse_id=wh, receipt_warehouse_id=wh), 'ord')['id']
    _save(client, 'work', wid, 'rule', 'ordinary-rule', material=ids['R'], code='T', ratio=2)
    _post(client, f'/work_order/{wid}/release', {}, 'ord-release')
    rid = _issue(client, wid)
    assert _balances(ids['T']) == {wh: 0}
    _return(client, rid, ids['T'], 2)
    data = _view(client, 'work', wid)
    assert data['options'][0]['remaining'] == 1
    assert _balances(ids['T']) == {wh: 2}
    _post(client, f"/in_order/{data['rows'][0]['links'][0][0]}/revert", {}, 'ord-revert')
    assert _view(client, 'work', wid)['options'][0]['remaining'] == 0


def test_pack_disable_edit_and_trace(engineering_case):
    from services.packing import _unit_locked
    from models import StockTransactionTrace
    client, keys = engineering_case
    wh, mid = keys[2:]
    vendor, _ = _masters(keys)
    info = _pack(engineering_case)
    in_id = _raw_in(client, wh, vendor, 'RETRY', 2, 'packed', pack_id=info['id'])
    with w.app.app_context():
        assert _unit_locked(w.db.session.get(w.Material, mid), info['unit_id'])
        assert StockTransactionTrace.query.one().packing['quantity'] == 2
        assert 'price' not in StockTransactionTrace.query.one().packing
    _save(client, 'pack', mid, 'disable', 'off', rule=info['id'], unit=info['unit_id'])
    assert _view(client, 'pack', mid)['rows'] == []
    doc = client.get(f'/in_order/{in_id}')
    assert doc.status_code == 200 and info['label'] in doc.get_data(as_text=True)
    _post(client, f'/in_order/{in_id}/revert', {}, 'undo')
    with w.app.app_context():
        old, offset = StockTransactionTrace.query.order_by(StockTransactionTrace.id).all()
        assert offset.original_trace_id == old.id and old.packing == offset.packing
        assert offset.quantity == -24
    # 客户端未回传包装字段，原行不能被覆盖
    response = document_post(client, '/in_order/add', json=dict(order_id=in_id, business_type='采购入库',
        warehouse_id=wh, supplier_id=vendor, items=[dict(code='RETRY', quantity=1, price=10)]))
    assert response.json['status'] == 'error'
    with w.app.app_context():
        assert w.db.session.get(w.InOrder, in_id).items[0].quantity == 24


def test_ineligible_and_expired_rules(engineering_case):
    client, keys = engineering_case
    wid, bid, rev = _alternate(engineering_case)
    option, = _view(client, 'work', wid)['options']
    with w.app.app_context():
        from models import WorkAlternative
        w.db.session.get(WorkAlternative, option['id']).end = date.today() - timedelta(days=1)
        w.db.session.commit()
    data = _view(client, 'work', wid)
    assert not data['options']
    path = f'/api/material-control/work/{wid}'
    for values in [dict(action='issue', rule=option['id'], reason='过期', quantity=2),
                   dict(action='rule', code='ALT-B', material=bid, ratio=1),
                   dict(action='rule', code='RETRY', material=bid, ratio=1)]:
        assert client.post(path, json=dict(token=data['token'], **values)).status_code == 400
    with w.app.app_context():
        assert w.ProductionRequisition.query.count() == 0


def test_hidden_pack_price_and_duplicate_barcode(engineering_case):
    client, keys = engineering_case
    wh, mid = keys[2:]
    vendor, _ = _masters(keys)
    pack = _pack(engineering_case, '3')
    with w.app.app_context():
        w.db.session.get(w.Material, mid).price = 5
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    ino = _raw_in(client, wh, vendor, 'RETRY', 1, 'hidden', pack_id=pack['id'])
    with w.app.app_context():
        row = w.db.session.get(w.InOrder, ino).items[0]
        assert row.amount == 15 and row.price == 5
        source = row.id
    result = client.get('/api/material-control/packages',
                        query_string=dict(purpose='return', source=source, code='RETRY'))
    assert result.json['rows'][0]['id'] == pack['id']
    assert not {'price', 'amount'}.intersection(result.json['rows'][0])
    _, bid, _ = _alternate(engineering_case)
    data = _view(client, 'pack', bid)
    cmd = dict(action='pack', unit=pack['unit_id'], token=data['token'], barcode='CASE-12', ratio=3)
    assert client.post(f'/api/material-control/pack/{bid}', json=cmd).status_code == 400


def test_one_pack_multiple_lines_and_multiple_stores(engineering_case):
    from tests.test_flow_chain_20261214 import _balances
    client, keys = engineering_case
    wh, mid = keys[2:]
    vendor, other = _masters(keys)
    p = _pack(engineering_case)
    with w.app.app_context():
        group = w.Unit(name='包', code='GROUP')
        stores = [w.Warehouse(name=n, code=n) for n in ('C','D')]
        w.db.session.add_all([group, *stores])
        w.db.session.commit()
        unit, ids = group.id, [wh, other, *(s.id for s in stores)]
    _save(client, 'pack', mid, 'pack', 'bag', unit=unit, ratio=6)
    q = _view(client, 'pack', mid)['rows'][1]
    for i, store in enumerate(ids):
        data = dict(save_and_complete=True, warehouse_id=store, business_type='采购入库', supplier_id=vendor,
                    items=[dict(code='RETRY', quantity=i+1, price=120, pack_id=p['id']),
                           dict(code='RETRY', quantity=1, price=60, pack_id=q['id'])])
        _post(client, '/in_order/add', data, f'store-{i}')
    assert _balances(mid) == {store:12*(i+1)+6 for i, store in enumerate(ids)}
