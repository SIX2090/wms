"""跨工单试算。只在受管测试运行时使用独立合成数据库。"""
from datetime import date, timedelta
from io import BytesIO

import pytest
from bs4 import BeautifulSoup
from openpyxl import load_workbook
from sqlalchemy import event

import app as w
from models import MrpRun, WorkOrder, WorkOrderMaterial
from models.documents import ProjectBOMItem, ProjectBOMRevision
from tests.test_accuracy_mrp import _child, _open, _post, _stock, assembly, receipt_case  # noqa: F401

API = '/api/mrp/work-demand'
PAGE = '/mrp/work-demand'


def _day(offset):
    return date.today() + timedelta(days=offset)


@pytest.fixture
def demand_case(assembly):
    client, ids = assembly
    _stock(assembly, 'R', 10)
    ids['a'] = _open(assembly, 'S', 4)
    with w.app.app_context():
        db = w.db.session
        wh = ids['warehouse']
        a = db.get(WorkOrder, ids['a'])
        a.planned_start_date = _day(1)
        ids['a_no'] = a.work_order_no
        project = w.Contract(contract_no='CONTRACT-B', project_name='工程乙')
        customer = w.Customer(code='CB', name='不外显的客户')
        vendor = w.Supplier(code='VENDOR-B', name='供应商乙')
        db.add_all([project, customer, vendor])
        db.flush()
        sale = w.SalesOrder(order_no='SO-B', customer_id=customer.id, contract_id=project.id,
                            warehouse_id=wh, warehouse=a.issue_warehouse.name, status='confirmed')
        line = w.SalesOrderItem(material_id=ids['P'], quantity=1, sales_order=sale)
        b = WorkOrder(work_order_no='DEMAND-B', source_sales_order=sale, source_sales_order_item=line,
                      status='released', material_id=ids['P'], planned_quantity=1, planned_start_date=_day(2),
                      issue_warehouse_id=wh, receipt_warehouse_id=wh)
        db.add_all([sale, line, b])
        db.flush()
        revision = ProjectBOMRevision(contract_id=project.id, work_order_id=b.id, number=1,
                                      operator_id=w.User.query.one().id)
        revision.items.append(ProjectBOMItem(material_id=ids['R'], quantity=8, unit_id=ids['unit'],
                                             code='R', name='R', unit_name='件'))
        db.add(revision)
        db.commit()
        ids.update(b=b.id, revision=revision.id, contract=project.id, vendor=vendor.id,
                   sale=sale.id, sales_line=line.id)
    return client, ids


def _get(case, **options):
    client, ids = case
    response = client.get(API, query_string={'warehouse_id': ids['warehouse'], **options})
    assert response.status_code == 200, (response.status_code, response.json)
    assert response.json['success']
    return response.json


def _b(case):
    row, = _get(case, work_order='DEMAND-B')['rows']
    return row


def _order(case, *, quantity=3, request_qty=None, confirmed=3, due=1, warehouse='warehouse',
           key='B', private=True):
    _, ids = case
    with w.app.app_context():
        db = w.db.session
        request = w.PurchaseRequest(request_no=f'PR-{key}', status='approved')
        line = w.PurchaseRequestItem(material_id=ids['R'], unit_id=ids['unit'],
                                     quantity=request_qty if request_qty is not None else quantity,
                                     project_warehouse_id=ids['warehouse'],
                                     project_bom_revision_id=ids['revision'] if private else None)
        request.items.append(line)
        db.add(request)
        db.flush()
        if not quantity:
            db.commit()
            return
        po = w.PurchaseOrder(order_no=f'PO-{key}', supplier_id=ids['vendor'], status='pending',
                             purchase_request_id=request.id, expected_date=_day(1))
        item = w.PurchaseOrderItem(material_id=ids['R'], quantity=quantity, price=12.35,
                                   purchase_request_item_id=line.id,
                                   confirmed_receipt_quantity=confirmed,
                                   confirmed_warehouse_id=ids[warehouse] if warehouse else None,
                                   confirmed_receipt_date=_day(due) if due is not None else None,
                                   confirmed_receipt_base_qty=0)
        po.items.append(item)
        db.add(po)
        db.commit()
        return po.id, item.id


def test_register_work_order_demand_routes(demand_case):
    client, ids = demand_case
    page = client.get('/mrp')
    assert page.status_code == 200
    assert BeautifulSoup(page.text, 'html.parser').select_one(f'a[href="{PAGE}"]')
    assert client.get(PAGE).status_code == 200
    assert client.get(API).status_code == 400
    assert client.get(PAGE + '?format=xlsx').status_code == 400
    assert client.get(PAGE + '?format=print').status_code == 400
    with w.app.app_context():
        assert MrpRun.query.count() == 0


def test_work_order_demand(demand_case):
    _, ids = demand_case
    result = _get(demand_case)
    a, b = result['rows']
    assert [(r['work_order_id'], r['stock_used'], r['shortage']) for r in (a, b)] == [
        (ids['a'], 8, 0), (ids['b'], 2, 6)]
    assert result['totals']['shortage'] == 6
    assert result['earliest_shortage'] == _day(2).isoformat()
    assert result['stocks'][0]['available'] == result['stocks'][0]['allocated'] == 10
    assert _b(demand_case) == b
    assert _get(demand_case, contract='CONTRACT-B', material='R', state='short')['rows'] == [b]
    assert _get(demand_case, date_from=_day(2).isoformat())['rows'] == [b]
    assert _get(demand_case, page=1, page_size=1, sort='shortage')['rows'] == [b]
    assert _get(demand_case) == result


def test_project_demand_preview(demand_case):
    _, ids = demand_case
    assert _b(demand_case)['shortage'] == 6
    from services.work_order_demand import project_demand_preview
    with w.app.app_context():
        simulated = project_demand_preview(ids['b'], {ids['R']: 10})
        assert simulated[ids['R']]['shortage'] == 8
        assert ProjectBOMItem.query.one().quantity == 8
        assert not w.db.session.new and not w.db.session.dirty
    assert _b(demand_case)['shortage'] == 6


@pytest.mark.parametrize('options,expected,reason', [
    ({}, 3, ''), ({'warehouse': 'remote'}, 6, '其他仓'), ({'due': 3}, 6, '迟到'),
    ({'due': -1}, 6, '逾期'), ({'confirmed': None}, 6, '未确认'),
])
def test_only_confirmed_on_time_private_supply_counts(demand_case, options, expected, reason):
    _order(demand_case, **options)
    row = _b(demand_case)
    assert (row['stock_used'], row['physical_shortage'], row['shortage']) == (2, 6, expected)
    assert row['arrival_quantity'] == 6 - expected
    assert reason in row['reason']


def test_unplaced_requests_are_only_for_duplicate_prevention(demand_case):
    _order(demand_case, quantity=0, request_qty=6)
    b = _b(demand_case)
    assert (b['stock_used'], b['physical_shortage'], b['shortage'], b['requestable']) == (2, 6, 6, 0)
    assert '请购' in b['reason']


def test_receipt_draft_post_and_reversal_obey_supply_balance(demand_case):
    client, ids = demand_case
    order, line = _order(demand_case, quantity=8, confirmed=3)

    def check(stock, confirmation):
        b = _b(demand_case)
        assert (b['on_hand'], b['arrival_quantity'], b['shortage']) == (stock, confirmation, 3)
        assert b['requestable'] == 0
        assert b['on_hand'] + b['arrival_quantity'] == 13

    check(10, 3)
    draft = _post(client, f'/purchase_order/{order}/create_in_order',
                  dict(warehouse_id=ids['warehouse'], items=[dict(item_id=line, quantity=1)]), 'receipt')
    check(10, 3)
    _post(client, f"/in_order/{draft['id']}/complete?force=1", {}, 'receive')
    check(11, 2)
    _post(client, f"/in_order/{draft['id']}/revert", {}, 'reverse')
    check(10, 3)
    with w.app.app_context():
        mid = ids['R']
        assert sum(t.quantity for t in w.StockTransaction.query.filter_by(material_id=mid)) == 10
        assert w.db.session.get(w.Material, mid).stock == 10


def test_private_first_and_no_double_use_of_public_supply(demand_case):
    _, ids = demand_case
    _order(demand_case, key='one')
    _order(demand_case, key='two', quantity=2, confirmed=2)
    _order(demand_case, key='shared', quantity=1, confirmed=1, private=False)
    with w.app.app_context():
        w.db.session.get(WorkOrder, ids['b']).planned_start_date = _day(1)
        w.db.session.get(WorkOrder, ids['a']).planned_start_date = _day(2)
        w.db.session.commit()
    report = _get(demand_case)
    b, a = report['rows']
    assert (b['stock_used'], b['arrival_quantity']) == (3, 5)
    assert (a['stock_used'], a['arrival_quantity']) == (7, 1)
    assert report['totals']['shortage'] == 0
    assert all(s['allocated'] <= s['quantity'] for s in report['supplies'])
    assert sum(s['allocated'] for s in report['supplies']) == 6


def test_sales_hold_and_linked_schedule_only_once(demand_case):
    _, ids = demand_case
    with w.app.app_context():
        # 额外销售行尚待发 4，已明确排产 2，余下 2 仅占一次。
        demand = w.SalesOrderItem(sales_order_id=ids['sale'], material_id=ids['R'],
                                  quantity=5, shipped_quantity=1)
        w.db.session.add(demand)
        w.db.session.flush()
        linked = WorkOrder(work_order_no='LINKED', material_id=ids['R'], status='released',
                           source_sales_order_item_id=demand.id, source_sales_order_id=ids['sale'],
                           planned_quantity=2, issue_warehouse_id=ids['warehouse'],
                           receipt_warehouse_id=ids['warehouse'])
        w.db.session.add(linked)
        w.db.session.commit()
        wid = linked.id
    result = _get(demand_case)
    a, b = result['rows']
    assert a['committed'] == 2 and a['stock_used'] == 8 and b['shortage'] == 8
    with w.app.app_context():
        w.db.session.get(WorkOrder, wid).status = 'closed'
        w.db.session.commit()
    assert _get(demand_case)['stocks'][0]['available'] == 6


def test_due_priority_and_undated_requirements(demand_case):
    _, ids = demand_case
    with w.app.app_context():
        w.db.session.get(WorkOrder, ids['b']).planned_start_date = _day(0)
        w.db.session.commit()
    b, a = _get(demand_case)['rows']
    assert b['stock_used'] == 8 and a['shortage'] == 6
    _order(demand_case)
    with w.app.app_context():
        w.db.session.get(WorkOrder, ids['b']).planned_start_date = None
        w.db.session.commit()
    report = _get(demand_case, state='undated')
    b, = report['rows']
    assert not report['earliest_shortage']
    assert b['shortage'] == 6 and b['arrival_quantity'] == 0 and '需料日' in b['reason']


def test_warehouses_do_not_net_each_other(demand_case):
    _, ids = demand_case
    with w.app.app_context():
        w.db.session.get(WorkOrder, ids['b']).issue_warehouse_id = ids['remote']
        w.db.session.commit()
    result = _get(demand_case, warehouse_id='all')
    assert result['totals']['shortage'] == 8
    assert sorted((s['on_hand'], s['allocated']) for s in result['stocks']) == [(0, 0), (10, 8)]
    assert _get(demand_case)['totals']['shortage'] == 0
    assert _get(demand_case, warehouse_id=ids['remote'])['totals']['shortage'] == 8


def test_ambiguous_and_negative_stock_are_never_allocated(demand_case):
    _, ids = demand_case
    with w.app.app_context():
        # 模拟既有负库存及无法归仓的旧流水。不得把历史空值带到默认仓。
        w.db.session.add_all([
            w.StockTransaction(material_id=ids['R'], warehouse_id=ids['warehouse'],
                               transaction_type='out', quantity=-11),
            w.StockTransaction(material_id=ids['R'], warehouse_id=None, location='',
                               transaction_type='in', quantity=20)])
        w.db.session.commit()
    result = _get(demand_case)
    stock, = result['stocks']
    assert (stock['on_hand'], stock['available'], stock['allocated']) == (-1, 0, 0)
    assert result['totals']['shortage'] == 16


@pytest.mark.parametrize('extra,prefer,total', [(0, False, 20), (3, False, 26), (0, True, 12)])
def test_frozen_parent_and_child_plans(assembly, extra, prefer, total):
    client, ids = assembly

    def checked_rows(result):
        # 每轮核实真实执行行。撤销承接会删除未领的半成品执行行，重开时重新建行。
        with w.app.app_context():
            actual = {(line.work_order_id, line.material_id): line.id for line in WorkOrderMaterial.query.all()}
        verified = []
        for row in result['rows']:
            state = dict(row)
            assert state.pop('execution_line_id') == actual[row['work_order_id'], row['material_id']]
            verified.append(state)
        return verified

    if prefer:
        _stock(assembly, 'S', 4)
    parent = _open(assembly, prefer_stock=prefer)
    child = _child(assembly, parent, 6)
    if extra:
        _open(assembly, 'S', extra, key='separate')
    report = _get(assembly)
    original = checked_rows(report)
    raw = {row['work_order_id']: row['planned'] for row in report['rows'] if row['material_id'] == ids['R']}
    assert sum(raw.values()) == total
    assert raw.get(parent, 0) == (0 if prefer else 8) and raw[child] == 12
    part, = [row for row in report['rows'] if row['material_id'] == ids['S']]
    assert part['shortage'] == 6 and part['requestable'] == 0
    with w.app.app_context():
        source = w.db.session.get(WorkOrder, child).bom_snapshot['source']
        assert part['source'] == '普通工单·冻结BOM' and part['line_id'] == source['bom_item_id']
    if not prefer:
        _post(client, f'/work_order/{child}/close', dict(reason='取消子单'), 'close')
        changed = _get(assembly, material='R')
        assert changed['totals']['planned'] == total
        assert all(row['work_order_id'] != child for row in changed['rows'])
        _post(client, f'/work_order/{child}/reopen', {}, 'reopen')
        assert checked_rows(_get(assembly)) == original


def test_draft_deleted_returns_branch_without_recounting(assembly):
    client, _ = assembly
    parent = _open(assembly)
    child = _child(assembly, parent, 6, release=False)
    assert _get(assembly, material='R')['totals']['planned'] == 20
    _post(client, f'/work_order/{child}/delete', {}, 'release')
    raw, = _get(assembly, material='R')['rows']
    assert raw['work_order_id'] == parent and raw['planned'] == 20


def test_issue_return_repeated_and_pending(assembly):
    client, ids = assembly
    _stock(assembly, 'R', 20)
    parent = _open(assembly)
    payload = dict(items=[dict(material_id=ids['R'], quantity=3)])
    for i in range(2):
        issue = _post(client, f'/work_order/{parent}/create_requisition', payload, f'req-{i}')
        assert _get(assembly)['rows'][0]['remaining'] == 20 - 2*i
        _post(client, f"/requisition/{issue['id']}/complete", {}, f'issue-{i}')
        returned = _post(client, f'/work_order/{parent}/create_return_in',
                         dict(items=[dict(material_id=ids['R'], quantity=1)]), f'ret-{i}')
        _post(client, f"/in_order/{returned['id']}/complete", {}, f'return-{i}')
    row, = _get(assembly)['rows']
    assert row['net'] == 4 and row['remaining'] == row['on_hand'] == 16


def test_unconfirmed_production_and_subcontract_require_explicit_dates(assembly):
    from models import SubcontractItem, SubcontractOrder
    _, ids = assembly
    parent = _open(assembly)
    child = _child(assembly, parent, 6)
    with w.app.app_context():
        w.db.session.get(WorkOrder, parent).planned_start_date = _day(2)
        wh = w.db.session.get(w.Warehouse, ids['warehouse'])
        order = SubcontractOrder(order_no='SC-R', warehouse=wh.name, status='processing')
        order.items.append(SubcontractItem(material_id=ids['R'], quantity=3))
        w.db.session.add(order)
        w.db.session.commit()
        oid = order.id
    baseline = _get(assembly)
    assert baseline['totals']['shortage'] == 26
    dated = _get(assembly, **{f'wo:{child}': _day(1).isoformat(), f'sc:{oid}': _day(1).isoformat()})
    assert dated['totals']['shortage'] == 17
    assert _get(assembly) == baseline


def test_project_requisition_keeps_other_work_stock_and_duplicate_guard(demand_case):
    client, ids = demand_case
    root = f"/contract/{ids['contract']}/project-bom"
    with w.app.app_context():
        revision = ProjectBOMRevision(contract_id=ids['contract'], work_order_id=ids['b'], number=2,
                                      operator_id=w.User.query.one().id)
        revision.items.append(ProjectBOMItem(material_id=ids['R'], quantity=10, unit_id=ids['unit'],
                                             code='R', name='R', unit_name='件'))
        w.db.session.add(revision)
        w.db.session.commit()
        version = revision.id
    params = dict(work_order=ids['b'], warehouse_id=ids['warehouse'], expected_date=_day(2).isoformat())
    report = client.get(root + '/shortage', query_string=params)
    assert report.status_code == 200
    row, = report.json['rows']
    assert (row['prior'], row['allocated'], row['requestable']) == (8, 2, 8)
    body = dict(revision_id=version, work_order_id=ids['b'], warehouse_id=ids['warehouse'],
                expected_date=params['expected_date'], items=[dict(material_id=ids['R'], quantity=8)])
    pr = _post(client, root + '/purchase-request', body, 'private-pr')
    assert _post(client, root + '/purchase-request', body, 'private-pr') == pr
    assert client.post(root + '/purchase-request', json=body).status_code == 409
    b = _b(demand_case)
    assert b['requestable'] == 0 and b['shortage'] == 8


def _workbook(response):
    assert response.status_code == 200
    return load_workbook(BytesIO(response.data), read_only=True, data_only=True)


@pytest.mark.parametrize('role', ['admin', 'warehouse', 'production', 'purchase', 'finance',
                                  'sales', 'viewer', 'user'])
def test_roles_apply_to_all_surfaces(demand_case, role):
    client, ids = demand_case
    _order(demand_case)
    with w.app.app_context():
        w.User.query.one().role = role
        w.db.session.commit()
    params = {'warehouse_id': ids['warehouse']}
    replies = [client.get(path, query_string=dict(params, format=output)) for path, output in
               [(API, ''), (PAGE, ''), (PAGE, 'print'), (PAGE, 'xlsx')]]
    if role in ('sales', 'viewer', 'user'):
        assert replies[0].status_code == 403
        assert all(response.status_code in (302, 403) for response in replies[1:])
        return
    assert all(response.status_code == 200 for response in replies)
    exports = _workbook(replies[-1])
    sheets = [str([tuple(values) for values in sheet.values]) for sheet in exports]
    for text in [str(replies[0].json), replies[1].text, replies[2].text, ''.join(sheets)]:
        assert ('PO-B' in text) == (role in ('admin', 'warehouse', 'purchase'))
        assert ('CONTRACT-B' in text) == (role != 'purchase')
        assert '不外显的客户' not in text and '12.35' not in text
    if role == 'purchase':
        assert not replies[0].json['rows'][0].get('work_order_id')
        assert client.get(API, query_string=dict(params, contract='CONTRACT-B')).status_code == 403


def test_paging_filters_and_complete_export(demand_case, record_property):
    from time import perf_counter
    client, ids = demand_case
    with w.app.app_context():
        engine = w.db.engine
        for i in range(106):
            work = WorkOrder(work_order_no=f'EXTRA-{i:03}', material_id=ids['S'], planned_quantity=1,
                             issue_warehouse_id=ids['warehouse'], receipt_warehouse_id=ids['warehouse'],
                             planned_start_date=_day(3), status='released')
            work.materials.append(WorkOrderMaterial(material_id=ids['R'], planned_qty=1, per_unit_qty=1))
            w.db.session.add(work)
        w.db.session.commit()
    params = dict(page_size=10, page=11, work_order='EXTRA-')
    statements = []

    def record(conn, cursor, sql, *args):
        statements.append(sql)

    event.listen(engine, 'before_cursor_execute', record)
    try:
        started = perf_counter()
        report = _get(demand_case, **params)
        record_property('demand_108_elapsed_ms', round((perf_counter() - started)*1000, 2))
        record_property('demand_108_queries', len(statements))
    finally:
        event.remove(engine, 'before_cursor_execute', record)
    assert len(statements) < 65
    assert not any(sql.lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE')) for sql in statements)
    assert (report['total'], report['total_pages'], report['page'], report['page_size']) == (106, 11, 11, 10)
    assert len(report['rows']) == 6 and report['totals']['shortage'] == 106
    assert report['rows'][0]['work_order_no'] == 'EXTRA-100'
    assert report['earliest_shortage'] == _day(3).isoformat()
    params['warehouse_id'] = ids['warehouse']
    page = client.get(PAGE, query_string=dict(params, format='print'))
    assert page.status_code == 200
    assert len(BeautifulSoup(page.text, 'html.parser').select('#demandRows tbody tr')) == 106
    workbook = _workbook(client.get(PAGE, query_string=dict(params, format='xlsx')))
    records = list(workbook.active.values)
    col = records[0].index('按期缺口')
    assert len(records) == 107 and sum(r[col] for r in records[1:]) == 106
    assert len(list(workbook['分仓现货'].values)) == 2


def test_concurrent_warehouse_and_production_do_not_reserve(demand_case, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import create_engine

    _, ids = demand_case
    _order(demand_case)
    engine = create_engine('sqlite:///' + str(tmp_path / 'read.db'), connect_args={'timeout': 15})
    with w.app.app_context():
        staff = [w.User(username=f'demand-{role}', role=role, password_hash='unused', must_change_password=False)
                 for role in ('production', 'warehouse')]
        w.db.session.add_all(staff)
        w.db.session.commit()
        users = [staffer.id for staffer in staff]
        w.db.session.remove()
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        with w.db.engine.connect() as source, engine.connect() as target:
            source.connection.driver_connection.backup(target.connection.driver_connection)
        monkeypatch.setitem(w.db.engines, None, engine)
    try:
        guard = Barrier(2)

        def read(index):
            client = w.app.test_client()
            with client.session_transaction() as session:
                session['_user_id'], session['_fresh'] = str(users[index]), True
            guard.wait(timeout=15)
            return _get((client, ids))

        with ThreadPoolExecutor(max_workers=2) as pool:
            production, warehouse = pool.map(read, (0, 1))
        assert production['totals'] == warehouse['totals']
        assert production['totals']['shortage'] == 3
        assert 'PO-B' not in str(production) and 'PO-B' in str(warehouse)
        with w.app.app_context():
            assert MrpRun.query.count() == 0
            assert w.db.session.get(w.Material, ids['R']).stock == 10
            assert w.StockTransaction.query.filter_by(material_id=ids['R']).count() == 1
    finally:
        with w.app.app_context():
            w.db.session.remove()
        engine.dispose()


def test_project_dates_and_ties_keep_stable_order(demand_case):
    from models.documents import ProjectFollowUp
    _, ids = demand_case
    with w.app.app_context():
        follow = ProjectFollowUp(contract_id=ids['contract'], stage='备料', owner='试算员', note='提前备料',
                                 due=_day(0), state='进行中', operator_id=w.User.query.one().id,
                                 issue_warehouse_id=ids['warehouse'])
        w.db.session.add(follow)
        w.db.session.commit()
    assert _get(demand_case)['rows'][0]['work_order_id'] == ids['b']
    with w.app.app_context():
        w.db.session.add(ProjectFollowUp(contract_id=ids['contract'], stage='备料', owner='试算员', note='备料结束',
                                         state='完成', operator_id=w.User.query.one().id,
                                         issue_warehouse_id=ids['warehouse']))
        same = WorkOrder(work_order_no='TIE', material_id=ids['P'], planned_quantity=1, status='released',
                         issue_warehouse_id=ids['warehouse'], receipt_warehouse_id=ids['warehouse'],
                         planned_start_date=_day(1))
        same.materials.append(WorkOrderMaterial(material_id=ids['R'], planned_qty=1, per_unit_qty=1))
        w.db.session.add(same)
        w.db.session.commit()
    for _ in range(2):
        report = _get(demand_case)
        assert [r['work_order_no'] for r in report['rows']] == [ids['a_no'], 'TIE', 'DEMAND-B']
        assert report['totals']['shortage'] == 7


def test_request_converted_once_and_reopened_on_purchase_close(demand_case):
    _, ids = demand_case
    oid, _ = _order(demand_case, quantity=3, request_qty=6)
    report = _get(demand_case)
    assert {s['kind']: s['quantity'] for s in report['supplies']} == {'采购': 3, '请购': 3}
    assert report['totals']['shortage'] == 3 and report['totals']['requestable'] == 0
    with w.app.app_context():
        w.db.session.get(w.PurchaseOrder, oid).status = 'closed'
        w.db.session.commit()
    report = _get(demand_case)
    plan, = report['supplies']
    assert (plan['kind'], plan['quantity']) == ('请购', 6)
    assert report['totals']['shortage'] == 6 and report['totals']['requestable'] == 0
    assert _b(demand_case)['remaining'] == 8


def test_mrp_request_from_another_work_cannot_cancel_a_suggestion(assembly):
    from tests.test_accuracy_mrp import _run
    client, ids = assembly
    first = _open(assembly, 'S', 3, key='other')
    parent = _open(assembly, 'S', 5, key='origin')
    run, result = _run(assembly, [parent], include_allocations=False)
    _post(client, f'/mrp/{run}/push_purchase_request',
          dict(items=[dict(item_id=result[ids['R']]['id'], quantity=8)]), 'assigned-pr')
    report = _get(assembly)
    assert {r['work_order_id']: r['requestable'] for r in report['rows']} == {first: 6, parent: 2}
    assert report['totals']['shortage'] == 16


@pytest.mark.parametrize('disposition,expected', [('replace', 1), ('terminate', 0)])
def test_return_does_not_revive_fulfilled_promise(demand_case, disposition, expected):
    client, ids = demand_case
    order, item = _order(demand_case)
    saved = _post(client, f'/purchase_order/{order}/create_in_order', dict(
        warehouse_id=ids['warehouse'], items=[dict(item_id=item, quantity=3)]), 'receive-all')
    _post(client, f"/in_order/{saved['id']}/complete?force=1", {}, 'received')
    assert _b(demand_case)['on_hand'] == 13
    with w.app.app_context():
        receipt = w.db.session.get(w.InOrder, saved['id'])
        outgoing = w.OutOrder(order_no='BACK-R', business_type='采购退货出库', status='pending',
                              supplier_id=ids['vendor'], customer='供应商乙', warehouse=receipt.warehouse,
                              source_in_order_id=receipt.id, purchase_return_disposition=disposition)
        outgoing.items.append(w.OutOrderItem(material_id=ids['R'], quantity=1, price=12.35, amount=12.35,
                                              source_in_order_item_id=receipt.items[0].id))
        w.db.session.add(outgoing)
        w.db.session.commit()
        oid = outgoing.id
    _post(client, f'/out_order/{oid}/complete?force=1', {}, 'back')
    report = _get(demand_case)
    b = _b(demand_case)
    assert (b['on_hand'], b['arrival_quantity'], b['shortage']) == (12, 0, 4)
    assert sum(s['replacement'] for s in report['supplies']) == expected
    assert b['requestable'] == 4 - expected


def test_different_units_require_manual_review(demand_case):
    with w.app.app_context():
        alternate = w.Unit(code='BOX', name='箱')
        w.db.session.add(alternate)
        w.db.session.flush()
        line = ProjectBOMItem.query.one()
        line.unit_id, line.unit_name = alternate.id, alternate.name
        w.db.session.commit()
    b = _b(demand_case)
    assert '单位待核' in b['reason'] and b['unit'] == '箱'
    assert b['stock_used'] == b['arrival_quantity'] == b['requestable'] == 0
    report = _get(demand_case)
    assert {r['unit']: r['planned'] for r in report['by_unit']} == {'件': 8, '箱': 8}
