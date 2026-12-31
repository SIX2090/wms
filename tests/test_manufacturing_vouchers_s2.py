"""从合成档案与期初单开始。经业务路由办理，查询新会话中的凭证和流水。"""
from datetime import date, timedelta
from io import BytesIO
import json

from bs4 import BeautifulSoup
from openpyxl import load_workbook

import app as w
from models.inventory import LocationInventory
from tests.test_project_equipment_http import engineering_case, receipt_case, _post


def _masters(keys):
    with w.app.app_context():
        unit = w.db.session.get(w.Material, keys[-1]).unit_id
        vendor = w.Supplier(code='S2-V', name='合成供应商')
        stores = [w.Warehouse(code='S2-' + x, name=x + '仓', status='active') for x in '乙丙丁']
        second = w.User(username='s2-warehouse', role='warehouse', password_hash='unused', must_change_password=False)
        materials = {x: w.Material(code='S2-' + x, name='合成' + x, unit_id=unit, price=1)
                     for x in ('A', 'B', 'C', 'FG', 'FG2')}
        w.db.session.add_all([vendor, second, *stores, *materials.values()])
        w.db.session.flush()
        boms = {}
        for code in ('FG', 'FG2'):
            product = materials[code]
            bom = w.BOM(bom_no='S2-BOM-' + code, product_code=product.code,
                        product_name=product.name, version='1', status='active')
            w.db.session.add(bom)
            w.db.session.flush()
            boms[code] = bom.id
            for part, qty in zip('ABC', (2, 4, 1)):
                w.db.session.add(w.BOMItem(bom_id=bom.id, material_id=materials[part].id,
                                           quantity=qty, unit_id=unit))
        w.db.session.commit()
        assert w.Warehouse.query.count() == 4 and w.User.query.count() == 2
        return vendor.id, {x: m.id for x, m in materials.items()}, boms, second.id, stores[0].id


def _snapshot():
    with w.app.app_context():
        inventory = {m.id: m.stock for m in w.Material.query.all()}
        totals = {k: 0 for k in inventory}
        stores = {wh.id: dict(totals) for wh in w.Warehouse.query.all()}
        transactions = []
        for t in w.StockTransaction.query.order_by(w.StockTransaction.id):
            before = stores[t.warehouse_id][t.material_id]
            totals[t.material_id] += t.quantity
            stores[t.warehouse_id][t.material_id] += t.quantity
            transactions.append([t.id, t.reference_type, t.reference_id, t.operator_id, t.warehouse_id,
                                 t.material_id, before, t.quantity, before + t.quantity])
        assert totals == inventory
        for wh in w.Warehouse.query.all():
            stock = w.get_warehouse_stock_quantities(wh)
            assert {k: stock.get(k, 0) for k in inventory} == stores[wh.id]
        locations = [(r.warehouse_id, r.material_id, r.location, r.quantity)
                     for r in LocationInventory.query.all()]
        return dict(warehouses=stores, ledger=totals, transactions=transactions, locations=locations)


def _trace(client, record_property):
    def post(path, body, key, reject=None):
        before = _snapshot()
        response = client.post(path, json=body, headers={'X-Idempotency-Key': 's2-' + key})
        after = _snapshot()
        with w.app.app_context():
            docs = []
            for model, number in [(w.SalesOrder, 'order_no'), (w.WorkOrder, 'work_order_no'),
                                  (w.PurchaseRequest, 'request_no'), (w.PurchaseOrder, 'order_no'),
                                  (w.InOrder, 'order_no'), (w.ProductionRequisition, 'req_no'),
                                  (w.OutOrder, 'order_no')]:
                for doc in model.query.order_by(model.id):
                    lines = [{k: getattr(line, k) for k in ('id', 'material_id', 'quantity', 'received_quantity',
                             'shipped_quantity', 'source_sales_order_item_id', 'source_purchase_order_item_id',
                             'purchase_request_item_id') if hasattr(line, k)} for line in getattr(doc, 'items', [])]
                    docs.append([model.__name__, doc.id, getattr(doc, number), doc.status,
                                 getattr(doc, 'operator_id', None), lines])
        record_property('event', json.dumps(dict(step=key, path=path, body=body, status=response.status_code,
                        reply=response.get_json(silent=True), docs=docs, before=before['ledger'], **after),
                        ensure_ascii=False, default=str))
        if reject:
            assert response.status_code in (400, 409) and reject in response.json['msg'], response.json
            assert before == after
            return
        assert response.status_code == 200 and response.json['status'] == 'success', (path, response.json)
        return response.json
    return post


def test_project_issue_gap_through_last_lot(engineering_case, record_property):
    client, keys = engineering_case
    cid, customer, wh, _ = keys
    supplier, mid, bom, _, _ = _masters(keys)
    post = _trace(client, record_property)
    opening = dict(date=date.today().isoformat(), warehouse_id=wh, items=[
        dict(material_id=mid[p], warehouse_id=wh, quantity=q, price=1)
        for p, q in zip('ABC', (150, 300, 120))])
    post('/opening_stock/save', opening, 'opening')
    sale = post('/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=wh,
                items=[dict(code='S2-FG', quantity=100, price=100)]), 'sales')['id']
    post(f'/sales/{sale}/confirm', {}, 'confirm')
    with w.app.app_context():
        line = w.SalesOrderItem.query.filter_by(sales_order_id=sale).one().id
    wo = post(f'/sales/{sale}/create_work_order', dict(issue_warehouse_id=wh, receipt_warehouse_id=wh,
              items=[dict(sales_order_item_id=line, quantity=100, bom_id=bom['FG'])]), 'wo')['work_orders'][0]['id']
    root = f'/contract/{cid}/project-bom'
    rev = post(root + f'/save?work_order={wo}', dict(mode='replace', items=[
        dict(code='S2-' + p, quantity=q) for p, q in zip('ABC', (200, 400, 100))]), 'bom')['id']
    post(f'/work_order/{wo}/release', {}, 'release')
    source = dict(revision_id=rev, work_order_id=wo, warehouse_id=wh)

    def balances(key):
        data = client.get(root + f'/shortage?work_order={wo}&warehouse_id={wh}').json
        record_property(key, json.dumps(data, ensure_ascii=False))
        return {row['material_id']: row for row in data['rows']}

    initial = balances('need')
    assert [initial[mid[p]]['shortage'] for p in 'ABC'] == [50, 100, 0]
    pr = post(root + '/purchase-request', dict(source, expected_date=str(date.today() + timedelta(days=3)),
              items=[dict(material_id=mid[p], quantity=q) for p, q in zip('AB', (50, 100))]), 'pr')['id']
    post(f'/purchase_request/{pr}/approve', {}, 'approve')
    po = post(f'/purchase_request/{pr}/create_purchase_order', dict(supplier_id=supplier), 'po')['id']
    with w.app.app_context():
        purchase = {x.material_id: x.id for x in w.db.session.get(w.PurchaseOrder, po).items}
    for i, amounts in enumerate(((10, 20), (15, 30), (25, 50))):
        receipt = post(f'/purchase_order/{po}/create_in_order', dict(warehouse_id=wh, items=[
            dict(item_id=purchase[mid[p]], quantity=q) for p, q in zip('AB', amounts)]), f'arrival{i}')['id']
        balances(f'reserved{i}')
        post(f'/in_order/{receipt}/complete', {}, f'received{i}')
        balances(f'posted{i}')

    def draft(parts, amounts, key):
        return post(root + '/requisition', dict(source, items=[
            dict(material_id=mid[p], quantity=q) for p, q in zip(parts, amounts)]), key)['id']

    finish = f'/work_order/{wo}/create_finished_in'
    issued = draft('ABC', (200, 400, 100), 'issue')
    post(f'/requisition/{issued}/complete', {}, 'issued')
    ret = post(f'/requisition/{issued}/create_return_draft',
               dict(items=[dict(material_id=mid['C'], quantity=5)]), 'return')['id']
    post(f'/in_order/{ret}/complete', {}, 'returned')
    first = post(finish, dict(quantity=60), 'first')['id']
    post(f'/in_order/{first}/complete', {}, 'first-in')
    post(finish, dict(quantity=40), 'blocked', 'S2-C')
    three = draft('C', (3,), 'hold3')
    row = balances('gap')[mid['C']]
    assert [row[k] for k in ('net', 'still_needed', 'pending_issue', 'available_to_issue')] == [95, 5, 3, 2]
    query = f'/contract/progress?warehouse_id={wh}'
    page = BeautifulSoup(client.get(query).data, 'html.parser').get_text(' ', strip=True)
    sheet = load_workbook(BytesIO(client.get(query + '&format=xlsx').data)).active
    cell, = [r[7] for r in sheet.values if r[5] == '物料' and 'S2-C' in r[7]]
    record_property('progress', cell)
    guide = BeautifulSoup(client.get(f'/work_order/{wo}').data, 'html.parser').select_one('#woFinishGuide')
    guide_text = guide.get_text(' ', strip=True)
    record_property('guide', guide_text)
    two = draft('C', (2,), 'hold2')
    post(finish, dict(quantity=40), 'held-only', 'S2-C')
    post(f'/requisition/{three}/complete', {}, 'issued3')
    post(finish, dict(quantity=40), 'short2', 'S2-C')
    post(f'/requisition/{two}/complete', {}, 'issued2')
    last = post(finish, dict(quantity=40), 'last')['id']
    post(f'/in_order/{last}/complete', {}, 'last-in')
    for n in (45, 55):
        dispatch = post('/sales/create_outbound_from_selection', dict(items=[
            dict(sales_order_item_id=line, quantity=n)]), f'ship{n}')['id']
        post(f'/out_order/{dispatch}/complete', {}, f'shipped{n}')
        with w.app.app_context():
            assert w.db.session.get(w.OutOrder, dispatch).items[0].source_sales_order_item_id == line
    final = _snapshot()
    assert [final['ledger'][mid[p]] for p in ('A', 'B', 'C', 'FG')] == [0, 0, 20, 0]
    with w.app.app_context():
        work = w.db.session.get(w.WorkOrder, wo)
        assert (work.completed_quantity, work.source_sales_order_item_id, work.bom_id) == (100, line, bom['FG'])
        assert w.db.session.get(w.SalesOrderItem, line).shipped_quantity == 100
        for rid in (three, two):
            req = w.db.session.get(w.ProductionRequisition, rid)
            assert (req.work_order_id, req.requisition_kind, req.status) == (wo, 'standard', 'completed')
    assert all(s in guide_text for s in ('实际净领 95', '尚需领料 5', '领料草稿 3', '可新增领料 2')), guide_text
    assert cell in page
    assert all(s in cell for s in ('净领 95', '待领 5', '草稿占用 3', '可新增 2')), cell
    _related_reports(client, wh, ('requisition', 'requisition_variance'), record_property)
    _related_reports(client, 0, ('purchase_order_execution', 'material_purchase_summary',
                     'supplier_purchase_summary', 'purchase_price_analysis'), record_property)


def test_mrp_two_lines_persist_with_sales_sources(engineering_case, record_property):
    client, keys = engineering_case
    _, customer, wh, _ = keys
    _, mid, boms, _, _ = _masters(keys)
    sale = _post(client, '/sales/add', dict(customer_id=customer, warehouse_id=wh,
                 delivery_date=str(date.today() + timedelta(days=10)), items=[
                     dict(code='S2-FG', quantity=5, price=8), dict(code='S2-FG2', quantity=4, price=7)]),
                 'mrp-sale')['id']
    _post(client, f'/sales/{sale}/confirm', {}, 'mrp-confirm')
    run = _post(client, '/mrp/run', dict(scope_type='sales_order', sales_order_ids=[sale],
                warehouse_id=wh), 'mrp-run')['id']
    with w.app.app_context():
        lines = {x.material_id: x.id for x in w.db.session.get(w.SalesOrder, sale).items}
        items = {x.material_id: x.id for x in w.db.session.get(w.MrpRun, run).items}
    plan = [('FG', 5), ('FG2', 4)]
    payload = dict(issue_warehouse_id=wh, receipt_warehouse_id=wh, items=[
        dict(item_id=items[mid[p]], quantity=n) for p, n in plan])
    response = client.post(f'/mrp/{run}/push_work_order', json=payload,
                           headers={'X-Requested-With': 'XMLHttpRequest'})
    assert response.status_code == 200, response.json
    created = response.json['created']
    assert len(created) == 2
    with w.app.app_context():
        orders = w.WorkOrder.query.all()
        assert len(orders) == 2
        assert {(x.id, x.work_order_no) for x in orders} == {(x['id'], x['work_order_no']) for x in created}
        for p, n in plan:
            work, = [x for x in orders if x.material_id == mid[p]]
            source = w.db.session.get(w.MrpRunItem, items[mid[p]])
            assert (source.pushed_doc_id, source.pushed_qty) == (work.id, n)
            assert (work.source_type, work.source_sales_order_id, work.source_sales_order_item_id,
                    work.planned_quantity, work.bom_id, work.issue_warehouse_id, work.receipt_warehouse_id) == (
                        'mrp', sale, lines[mid[p]], n, boms[p], wh, wh)
            record_property('mrp', json.dumps([run, source.id, work.work_order_no, work.id,
                            work.status, sale, lines[mid[p]], work.material_id, work.bom_id, wh,
                            work.planned_quantity, work.operator_id]))
        assert w.StockTransaction.query.count() == 0


def test_same_product_second_line_ships_first(engineering_case, record_property):
    client, keys = engineering_case
    cid, customer, wh, _ = keys
    _, mid, _, _, _ = _masters(keys)
    post = _trace(client, record_property)
    today = date.today()
    post('/opening_stock/save', dict(warehouse_id=wh, date=str(today), items=[
        dict(material_id=mid['FG'], warehouse_id=wh, quantity=10, price=1)]), 'opening')
    sale = post('/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=wh,
                delivery_date=str(today + timedelta(days=3)), items=[
                    dict(code='S2-FG', quantity=4, price=8, delivery_date=str(today + timedelta(days=1))),
                    dict(code='S2-FG', quantity=6, price=9, delivery_date=str(today + timedelta(days=7)))]), 'same')['id']
    post(f'/sales/{sale}/confirm', {}, 'confirm')
    with w.app.app_context():
        first, second = w.SalesOrderItem.query.filter_by(sales_order_id=sale).order_by(w.SalesOrderItem.id)
        second_id = second.id
        record_property('dates', json.dumps([str(w.db.session.get(w.SalesOrder, sale).delivery_date),
                        *[getattr(r, 'delivery_date', None) for r in (first, second)]], default=str))
    out = post('/sales/create_outbound_from_selection', dict(items=[
        dict(sales_order_item_id=second_id, quantity=6)]), 'second')['id']
    post(f'/out_order/{out}/complete', {}, 'shipped')
    with w.app.app_context():
        assert w.db.session.get(w.OutOrder, out).items[0].source_sales_order_item_id == second_id
        assert [r.shipped_quantity for r in w.SalesOrderItem.query.order_by(w.SalesOrderItem.id)] == [0, 6]


def test_direct_and_explicit_warehouse_navigation(engineering_case, record_property):
    client, keys = engineering_case
    supplier, _, _, _, other = _masters(keys)
    a = keys[2]
    docs = []
    for i, wh in enumerate((a, other, a, other)):
        doc = _post(client, '/in_order/add', dict(warehouse_id=wh, supplier_id=supplier,
                    business_type='采购入库', items=[dict(code='S2-A', quantity=i+1, price=1)]), f'nav-{i}')
        docs.append(doc['id'])
    url = '/api/document_navigation/in_order'
    for i, wh in enumerate((a, other)):
        pair = docs[i::2]
        for order, expected in [('asc', pair), ('desc', pair[::-1])]:
            for position, current in enumerate(expected):
                args = dict(current_id=current, nav_list=1, warehouse_id=wh, sort='order_no', order=order,
                            page=position+1, per_page=1, status='pending')
                nav = client.get(url, query_string=args).json
                record_property('list', json.dumps([args, nav], ensure_ascii=False))
                assert (nav['total'], nav['position'], nav['first_id'], nav['last_id']) == (
                    2, position+1, expected[0], expected[1])
        for current in pair:
            nav = client.get(url, query_string=dict(current_id=current, nav_scope=1)).json
            assert nav['total'] == 2 and {nav['first_id'], nav['last_id']} == set(pair)
            legacy = client.get(url, query_string=dict(current_id=current)).json
            record_property('direct', json.dumps([current, nav, legacy], ensure_ascii=False))
    assert client.get(url, query_string=dict(warehouse_id=-1)).status_code == 400
    default = client.get(url, query_string=dict(nav_list=1, status='pending')).json
    assert default['total'] == 2 and {row['id'] for row in default['list']} == set(docs[::2])
    # 全仓是销售列表提供的选项。入库列表省略仓库时沿用默认仓。
    sales = []
    for i, wh in enumerate((a, other, a, other)):
        sale = _post(client, '/sales/add', dict(customer_id=keys[1], warehouse_id=wh,
                     items=[dict(code='S2-A', quantity=1, price=1)]), f'sales-nav-{i}')
        sales.append(sale['id'])
    url = '/api/document_navigation/sales'
    all_rows = client.get(url, query_string=dict(nav_list=1, status='draft', sort='order_no', order='asc')).json
    assert all_rows['total'] == 4 and [r['id'] for r in all_rows['list']] == sales
    for i, wh in enumerate((a, other)):
        for current in sales[i::2]:
            for args in (dict(nav_scope=1), dict(nav_list=1, warehouse_id=wh, status='draft')):
                nav = client.get(url, query_string=dict(args, current_id=current)).json
                record_property('sales-nav', json.dumps([current, args, nav], ensure_ascii=False))
                assert nav['total'] == 2 and {nav['first_id'], nav['last_id']} == set(sales[i::2])


def _capture_report(client, key, price, filters, record_property, group):
    suffix = '?summary_view=daily' if key == 'summary' else ''
    page = client.get('/report/view/' + key + suffix)
    detail = BeautifulSoup(page.data, 'html.parser').select_one('details.report-explanation')
    if key == 'summary':
        assert page.status_code == 200 and detail
        assert all(word in detail.get_text() for word in ('入库', '领料', '销售出库', '其他出库'))
        assert not BeautifulSoup(page.data, 'html.parser').select_one('select#business_type')
    url = '/report/api/' + key
    resp = client.get(url, query_string=filters)
    book = client.get(url, query_string=dict(filters, export='excel'))
    preview = client.get(f'/report/{key}/print_preview', query_string=filters)
    html = BeautifulSoup(preview.data, 'html.parser')
    printed = [[cell.get_text(' ', strip=True) for cell in tr.select('td, th')]
               for tr in html.select('table tr')]
    cells = []
    if book.data.startswith(b'PK'):
        cells = list(load_workbook(BytesIO(book.data), read_only=True, data_only=True).active.values)
    capture = dict(
        report=key, price=price, page=page.status_code, filters=filters,
        scope=detail.get_text(' ', strip=True) if detail else '', status=resp.status_code,
        result=resp.get_json(silent=True), excel=book.status_code, cells=cells,
        excel_error=book.get_json(silent=True) if not cells else None, preview=preview.status_code,
        printed=printed, message=html.get_text(' ', strip=True)[:250] if not printed else '',
    )
    if key == 'customer_reconciliation':
        sheet = client.get('/report/customer_reconciliation/print_excel', query_string=filters)
        assert sheet.status_code == 200, sheet.get_json(silent=True)
        capture['print_book'] = list(load_workbook(BytesIO(sheet.data), data_only=True).active.values)
    record_property(group, json.dumps(capture, ensure_ascii=False, default=str))
    return capture


def _related_reports(client, warehouse, keys, record_property):
    params = dict(start_date=str(date.today()), end_date=str(date.today()), warehouse_id=warehouse,
                  include_prices=1)
    with w.app.app_context():
        initial = w.get_system_setting('price_dimension_enabled', '0')
    try:
        for price in ('0', '1'):
            with w.app.app_context():
                w.set_system_setting('price_dimension_enabled', price)
                w.db.session.commit()
            for key in keys:
                _capture_report(client, key, price, params, record_property, 'related')
    finally:
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', initial)
            w.db.session.commit()


def test_daily_from_posted_vouchers(engineering_case, record_property):
    from services.report_catalog import REPORT_DEFINITIONS
    client, keys = engineering_case
    cid, customer, wh, _ = keys
    vendor, mids, _, _, other = _masters(keys)
    post = _trace(client, record_property)
    for wid, n in [(wh, 82), (other, 31)]:
        post('/in_order/add', dict(warehouse_id=wid, supplier_id=vendor, business_type='采购入库',
             items=[dict(code='S2-A', quantity=n, price=2)], save_and_complete=True), f'in-{n}')
    for kind, n in [('领料单', 5), ('其他出库', 3)]:
        post('/out_order/add', dict(warehouse_id=wh, business_type=kind, purpose='合成测试',
             items=[dict(code='S2-A', quantity=n, price=2)], save_and_complete=True), f'out-{n}')
    sale = post('/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=wh,
                items=[dict(code='S2-A', quantity=16, price=2)]), 'daily-sale')['id']
    post(f'/sales/{sale}/confirm', {}, 'daily-confirm')
    with w.app.app_context():
        line = w.SalesOrderItem.query.one().id
    out = post('/sales/create_outbound_from_selection', dict(items=[
        dict(sales_order_item_id=line, quantity=16)]), 'daily-sale-out')['id']
    post(f'/out_order/{out}/complete', {}, 'daily-ship')
    assert _snapshot()['warehouses'][wh][mids['A']] == 58
    assert _snapshot()['warehouses'][other][mids['A']] == 31
    params = dict(start_date=str(date.today()), end_date=str(date.today()), warehouse_id=wh, include_prices=1)
    statements = []
    for price in ('0', '1'):
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', price)
            w.db.session.commit()
        assert len(REPORT_DEFINITIONS) == 28
        for key in REPORT_DEFINITIONS:
            filters = dict(params, material_id=mids['A']) if key == 'ledger' else params
            data = _capture_report(client, key, price, filters, record_property, 'scope')
            if key == 'customer_reconciliation':
                statements.append(data)
        row, = client.get('/report/api/summary', query_string=params).json['data']
        assert [row[k] for k in ('in_quantity', 'out_quantity', 'net_quantity')] == [82, 5, 77]
        all_out = client.get('/report/api/out_detail', query_string=dict(params, business_type='all')).json
        assert sum(r['quantity'] for r in all_out['data']) == 24
        result = client.get('/report/api/summary', query_string=dict(params, export='excel'))
        labels, values = list(load_workbook(BytesIO(result.data)).active.values)
        assert values[labels.index('领料数量')] == 5 and values[labels.index('净变动数量')] == 77
        assert ('领料金额' in labels) == (price == '1')

    for data in statements:
        response = data['result']
        row, = response['data']
        assert row['quantity'] == 16
        enabled = data['price'] == '1'
        fields = {col['field'] for col in response['columns']}
        if enabled:
            assert row['tax_rate'] == 13 and row['amount'] == 32
        else:
            assert not {'tax_rate', 'price', 'tax_amount', 'untaxed_amount', 'amount'} & row.keys()
        assert ('tax_rate' in fields) == enabled
        for sheet in (data['cells'], data['printed'], data['print_book']):
            titles, = [r for r in sheet if '出库/退货单号' in r]
            detail, = [r for r in sheet if row['order_no'] in r]
            assert float(detail[titles.index('数量')]) == 16
            assert ('税率(%)' in titles) == enabled
            if enabled:
                assert float(detail[titles.index('税率(%)')]) == 13


def test_customer_statement_print_layout_sequence(engineering_case, record_property):
    client, keys = engineering_case
    _masters(keys)
    for price in ('0', '1', '0'):
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', price)
            w.db.session.commit()
        for view in ('1', '', 'period', '1'):
            filters = dict(warehouse_id=keys[2], statement_review=view,
                           start_date=str(date.today()), end_date=str(date.today()))
            result = client.get('/report/api/customer_reconciliation', query_string=filters)
            assert result.status_code == 200
            titles = [c['title'] for c in result.json['columns']]
            sheet = client.get('/report/customer_reconciliation/print_excel', query_string=filters)
            record_property('layout', json.dumps([price, view, titles, sheet.status_code,
                            sheet.get_json(silent=True)], ensure_ascii=False))
            assert sheet.status_code == 200, sheet.get_json(silent=True)
            book = load_workbook(BytesIO(sheet.data), data_only=True).active
            actual = [c.value for c in book[2] if c.value]
            assert actual == titles
            assert ('待核原因' in actual) == (view == '1')
            assert ('税率(%)' in actual) == (price == '1' and view != '1')


def test_sales_print_tax_follows_price_switch(engineering_case, record_property):
    client, keys = engineering_case
    _, customer, wh, _ = keys
    _masters(keys)
    with w.app.app_context():
        initial = w.get_system_setting('price_dimension_enabled', '0')
    views = []
    try:
        for index, price in enumerate(('1', '0', '1')):
            with w.app.app_context():
                w.set_system_setting('price_dimension_enabled', price)
                w.db.session.commit()
            if index == 0:
                sale = _post(client, '/sales/add', dict(customer_id=customer, warehouse_id=wh,
                             items=[dict(code='S2-FG', quantity=6, price=8, tax_rate=0.13)]), 'print-tax')
                root = f"/sales/{sale['id']}"
            page = client.get(root + '/print')
            excel = client.get(root + '/print_excel')
            assert page.status_code == excel.status_code == 200
            html = BeautifulSoup(page.data, 'html.parser')
            assert sale['order_no'] in html.get_text()
            table = [[cell.get_text(strip=True) for cell in row.select('th, td')]
                     for row in html.select('table tr')]
            sheet = list(load_workbook(BytesIO(excel.data), data_only=True).active.values)
            record_property('sales_print', json.dumps([sale['order_no'], price, table, sheet],
                            ensure_ascii=False, default=str))
            views.append((price, table, sheet))
    finally:
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', initial)
            w.db.session.commit()

    for price, table, sheet in views:
        for rows, qty, rate in ((table, '订单数量', '税率'), (sheet, '数量', '税率%')):
            titles, = [row for row in rows if '物料编码' in row]
            detail, = [row for row in rows if 'S2-FG' in row]
            assert float(detail[titles.index(qty)]) == 6
            if price == '1':
                assert detail[titles.index(rate)] == '13%'
            else:
                assert rate not in titles and '13%' not in detail
                assert not {'单价', '金额', '含税单价', '含税金额', '未税金额', '税额'} & set(titles)
