"""Only synthetic databases. Check startup, physical writer contention and cross-period reports."""
import ast
import logging
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from openpyxl import load_workbook
from sqlalchemy import event

import app as w
from models.inventory import LocationInventory
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot
from tests.test_native_request_concurrent import file_case, unseeded_file_case
from tests.test_project_equipment_http import _post, engineering_case, receipt_case


def _sample_initializer():
    # run_server has top-level process setup. Execute only its actual function, as in test_debt_application_edges.
    path = Path(__file__).resolve().parents[1] / 'app/run_server.py'
    tree = ast.parse(path.read_text(encoding='utf-8-sig'))
    func, = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == 'init_test_data']
    context = dict(vars(w), datetime=datetime, logging=logging)
    exec(compile(ast.Module([func], type_ignores=[]), str(path), 'exec'), context)
    return context['init_test_data']


@pytest.mark.parametrize('bins', [False, True])
@pytest.mark.parametrize('seed', ['complete', 'no-supplier', 'empty'])
def test_sample_starts_without_unposted_stock(unseeded_file_case, bins, seed):
    initialize = _sample_initializer()
    with w.app.app_context():
        w.set_system_setting('location_management_enabled', str(int(bins)))
        for code in 'ABCD':
            w.db.session.add(w.Warehouse(name=code + '仓', code=code, status='active'))
        if seed != 'empty':
            w.db.session.add_all([w.MaterialCategory(code='PRECAT', name='原分类'), w.Unit(code='PREUNIT', name='原件')])
        if seed == 'complete':
            w.db.session.add(w.Supplier(code='PRESUPPLIER', name='原供应商'))
        w.db.session.commit()
        initialize()
        w.db.session.remove()
        assert w.Material.query.count() == 7
        assert all(m.stock == 0 for m in w.Material.query.all())
        assert w.StockTransaction.query.count() == LocationInventory.query.count() == 0
        for model in [w.MaterialCategory, w.Supplier, w.Unit]:
            assert model.query.one().code
        initialize()
        assert w.Material.query.count() == 7
        assert w.StockTransaction.query.count() == 0
    assert all(not any(store.values()) for store in _snapshot()['warehouses'].values())


def test_sample_failure_rolls_back_all_masters(unseeded_file_case):
    from sqlalchemy.exc import IntegrityError

    def interrupt(*_):
        raise IntegrityError('synthetic write failure', {}, None)

    initialize = _sample_initializer()
    with w.app.app_context():
        event.listen(w.Material, 'before_insert', interrupt)
        try:
            with pytest.raises(IntegrityError, match='synthetic write failure'):
                initialize()
        finally:
            event.remove(w.Material, 'before_insert', interrupt)
        for model in (w.Material, w.MaterialCategory, w.Unit, w.Supplier, w.StockTransaction):
            assert model.query.count() == 0


@pytest.mark.parametrize('kind', ['in_order', 'out_order', 'transfer'])
def test_contended_completion_never_claims_success(file_case, kind):
    engine, db_path, uid, raw, _, _ = file_case
    with w.app.app_context():
        wh = w.Warehouse.query.one()
        wid, name = wh.id, wh.name
        w.db.session.get(w.Material, raw).unit = w.Unit(code='PC', name='件')
        w.db.session.commit()
    client = w.app.test_client()
    with client.session_transaction() as session:
        session['_user_id'], session['_fresh'] = str(uid), True
    supplier, mid, _, _, dest = _masters((raw,))
    _post(client, '/opening_stock/save', dict(date=str(date.today()), warehouse_id=wid,
          items=[dict(material_id=mid['A'], warehouse_id=wid, quantity=10, price=1)]), 'start')
    if kind == 'transfer':
        payload = dict(header=dict(from_warehouse=name, to_warehouse='乙仓'),
                       items=[dict(code='S2-A', quantity=2, price=1)])
        doc = _post(client, '/transfer/save_table', payload, 'move')['id']
        model = w.TransferOrder
    else:
        payload = dict(warehouse_id=wid, business_type='领料单', purpose='合成领料',
                       items=[dict(code='S2-A', quantity=2, price=1)])
        model = w.OutOrder
        if kind == 'in_order':
            model = w.InOrder
            payload.update(business_type='采购入库', supplier_id=supplier)
        doc = _post(client, '/' + kind + '/add', payload, 'add')['id']
    path = f'/{kind}/{doc}/complete'
    before = _snapshot()

    def short_busy_timeout(conn, _):
        conn.execute('PRAGMA busy_timeout=60')

    event.listen(engine, 'connect', short_busy_timeout)
    try:
        with closing(sqlite3.connect(db_path)) as other:
            other.execute('BEGIN IMMEDIATE')
            try:
                failure = client.post(path, json={})
            finally:
                other.rollback()
    finally:
        event.remove(engine, 'connect', short_busy_timeout)
    assert failure.status_code in (400, 409, 503) and failure.json['status'] == 'error', failure.json
    with w.app.app_context():
        assert w.db.session.get(model, doc).status == 'pending'
    assert _snapshot() == before
    message = failure.json['msg']
    assert '已提交' not in message and '重试' in message and '未办理' in message, message
    result = client.post(path, json={})
    assert result.status_code == 200 and result.json['status'] == 'success', result.json
    after = _snapshot()
    assert after['warehouses'][wid][mid['A']] == (12 if kind == 'in_order' else 8)
    assert after['warehouses'][dest][mid['A']] == (2 if kind == 'transfer' else 0)
    assert len(after['transactions']) - len(before['transactions']) == (2 if kind == 'transfer' else 1)
    assert client.post(path, json={}).json['status'] == 'error'
    assert _snapshot() == after


@pytest.mark.parametrize('project', [False, True])
def test_return_only_excludes_other_material_plans(engineering_case, project):
    client, keys = engineering_case
    cid, customer, wh, _ = keys
    _, mid, bom, _, _ = _masters(keys)
    today = date.today()
    yesterday = today - timedelta(days=1)
    _post(client, '/opening_stock/save', dict(date=str(yesterday), warehouse_id=wh,
          items=[dict(material_id=mid[k], warehouse_id=wh, quantity=5, price=1) for k in 'ABC']), 'open')
    sale = _post(client, '/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=wh,
                 items=[dict(code='S2-FG', quantity=1, price=10)]), 'sale')['id']
    _post(client, f'/sales/{sale}/confirm', {}, 'confirm')
    with w.app.app_context():
        line = w.SalesOrderItem.query.one().id
    wo = _post(client, f'/sales/{sale}/create_work_order', dict(issue_warehouse_id=wh, receipt_warehouse_id=wh,
               items=[dict(sales_order_item_id=line, quantity=1, bom_id=bom['FG'])]), 'wo')['work_orders'][0]['id']
    parts = list(zip('ABC', (2, 4, 1)))
    root = f'/contract/{cid}/project-bom'
    body = dict(items=[dict(material_id=mid[k], quantity=q) for k, q in parts])
    if project:
        rev = _post(client, root + f'/save?work_order={wo}', dict(mode='replace', items=[
            dict(code='S2-' + k, quantity=q) for k, q in parts]), 'rev')['id']
        body.update(revision_id=rev, warehouse_id=wh, work_order_id=wo)
    _post(client, f'/work_order/{wo}/release', {}, 'release')
    path = root + '/requisition' if project else f'/work_order/{wo}/create_requisition'
    rid = _post(client, path, body, 'issue')['id']
    # Backdate only a synthetic pending draft, before posting. All stock passes through real endpoints.
    with w.app.app_context():
        w.db.session.get(w.ProductionRequisition, rid).date = yesterday
        w.db.session.commit()
    _post(client, f'/requisition/{rid}/complete', {}, 'issue-complete')
    ret = _post(client, f'/requisition/{rid}/create_return_draft', dict(items=[
        dict(material_id=mid['A'], quantity=1)]), 'return')['id']
    _post(client, f'/in_order/{ret}/complete', {}, 'return-complete')
    params = dict(start_date=str(today), end_date=str(today), warehouse_id=wh)
    url = '/report/api/requisition_variance'
    result = client.get(url, query_string=params).json
    rows = result['data']
    assert [r['material_code'] for r in rows] == ['S2-A'], rows
    assert rows[0]['returned_qty'] == 1 and rows[0]['variance_qty'] is None
    assert rows[0]['variance_status'] == '本期仅退料'
    assert result['summary']['saving_count'] == 0
    sheet = client.get(url, query_string=dict(params, export='excel'))
    cells = [str(x) for row in load_workbook(BytesIO(sheet.data), read_only=True).active.values for x in row]
    preview = client.get('/report/requisition_variance/print_preview', query_string=params)
    labels = [c.get_text(strip=True) for c in BeautifulSoup(preview.data, 'html.parser').select('td')]
    for values in (cells, labels):
        assert 'S2-A' in values and 'S2-B' not in values and 'S2-C' not in values
    both = client.get(url, query_string=dict(params, start_date=str(yesterday))).json['data']
    assert {r['material_code']: r['variance_qty'] for r in both} == {'S2-A': -1, 'S2-B': 0, 'S2-C': 0}
    _post(client, f'/in_order/{ret}/revert', {}, 'reverse')
    assert not client.get(url, query_string=params).json['data']
    _post(client, f'/in_order/{ret}/complete', {}, 'repeat')
    assert [r['material_code'] for r in client.get(url, query_string=params).json['data']] == ['S2-A']
