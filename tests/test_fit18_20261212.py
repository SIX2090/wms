"""非标订单的来源、交期、打印和委外短收回归。"""
from datetime import date, timedelta
import json
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

import app as w
from routes.label import label_copy_rows
from services.mrp_engine import allocate_mrp_work_order_push, run_mrp_calculation
from tests.test_menu_document_regressions import menu_documents


def test_label_copy_rows():
    materials = [SimpleNamespace(id=n) for n in range(1, 11)]
    ids = list(range(10, 0, -1))
    counts = list(range(1, 20, 2))
    labels = label_copy_rows(materials, ids, ','.join(map(str, counts)))
    assert len(labels) == 100
    assert [row.id for row in labels] == [key for key, count in zip(ids, counts) for _ in range(count)]
    assert label_copy_rows(materials, ids, '0,0,0,0,0,0,0,3,0,0') == [materials[2]] * 3
    for invalid in ['-1', '1', '0,0,0,0,0,0,0,0,0,0', '500,1,0,0,0,0,0,0,0,0']:
        with pytest.raises(ValueError):
            label_copy_rows(materials, ids, invalid)


def test_mrp_splits_same_bom_by_order_line_and_rejects_ambiguous_snapshot():
    sources = [dict(bom_id=8, sales_line_id=i, source_type='sales_order', source_id=11,
                    required_date='2026-12-18', net_qty=5) for i in (51, 52)]
    assert allocate_mrp_work_order_push(json.dumps(sources), 3, 6, 8, by_sales_line=True) == [
        ((8, 11, 51), 2), ((8, 11, 52), 4)]
    del sources[0]['sales_line_id']
    with pytest.raises(ValueError, match='重新算料'):
        allocate_mrp_work_order_push(json.dumps(sources), 0, 3, 8, by_sales_line=True)


def test_mrp_allocation_does_not_add_another_orders_deficit_to_this_line():
    demand = dict(source_type='sales_order', source_id=11, sales_line_id=51, material_id=2,
                  required_date=date(2026, 12, 18), quantity=4)
    result = run_mrp_calculation([demand], {}, {2: dict(code='FG', name='成品')}, {},
                                 allocation_map={2: 10}, today=date(2026, 12, 12))
    assert result['items'][0]['net_requirement'] == 4
    assert result['items'][0]['source_breakdown'][0]['sales_line_id'] == 51


def test_partial_commitment_shows_unpromised_overdue_quantity(menu_documents):
    _, ids = menu_documents
    with w.app.app_context():
        line = w.PurchaseOrderItem(material_id=ids['material'], quantity=100, confirmed_receipt_quantity=8,
                                   confirmed_receipt_base_qty=80, confirmed_receipt_date=date(2026, 12, 13))
        order = w.PurchaseOrder(order_no='FIT-DUE', supplier_id=w.Supplier.query.first().id,
                                date=date(2026, 12, 3), expected_date=date(2026, 12, 10), status='partial')
        order.items.append(line)
        w.db.session.add(order)
        w.db.session.flush()
        row = w._purchase_execution_row(line, date(2026, 12, 12), 80)
        assert (row['remaining_quantity'], row['confirmed_remaining'], row['unconfirmed_remaining']) == (20, 8, 12)
        assert (row['overdue_quantity'], row['overdue_days']) == (12, 2)
        later = w._purchase_execution_row(line, date(2026, 12, 14), 84)
        assert (later['confirmed_remaining'], later['overdue_quantity']) == (4, 16)
        w.db.session.rollback()


def test_pending_arrival_scope_includes_first_delivery_before_receipt(menu_documents):
    client, ids = menu_documents
    with w.app.app_context():
        order = w.PurchaseOrder(order_no='FIT-PO', supplier_id=w.Supplier.query.first().id, date=date.today(),
                                status='pending', expected_date=date.today() + timedelta(days=2))
        order.items.append(w.PurchaseOrderItem(material_id=ids['material'], quantity=9, confirmed_receipt_quantity=5,
                                               confirmed_warehouse_id=ids['warehouses'][0],
                                               confirmed_receipt_date=date.today() + timedelta(days=1)))
        w.db.session.add(order)
        w.db.session.commit()
    page = client('purchase')
    uri = '/report/api/purchase_order_execution?warehouse_id='
    a, b = map(str, ids['warehouses'])
    assert page.get(uri + a).get_json()['total'] == 0
    assert page.get(uri + b + '&purchase_scope=expected').get_json()['total'] == 0
    items = page.get(uri + a + '&purchase_scope=expected').get_json()['data']
    assert [(row['order_no'], row['remaining_quantity']) for row in items] == [('FIT-PO', 9)]


def test_batch_print_in_order_retains_each_unique_doc_and_forbids_missing(menu_documents):
    clients, ids = menu_documents
    page = clients('warehouse')
    one, two = ids['in_order']['采购入库']
    uri = '/in_order/batch_print'
    payload = page.post(uri, json={'ids': [two, one, two]}).get_json()
    assert payload['count'] == 2 and payload['redirect'] is None
    assert [doc['id'] for doc in payload['documents']] == [two, one]
    assert all(page.get(doc['url']).status_code == 200 for doc in payload['documents'])
    assert page.post(uri, json={'ids': [one, 999999]}).status_code == 400
    assert clients('viewer').post(uri, json={'ids': [one]}).status_code == 403


def test_order_search_by_spec_and_export_with_warehouse(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        w.db.session.get(w.Material, ids['material']).spec = '精密型-02'
        w.db.session.commit()
    page = clients('sales')
    url = '/sales?search=精密型-02&customer_id=' + str(ids['customer']) + '&warehouse_id='
    a, b = map(str, ids['warehouses'])
    doc = BeautifulSoup(page.get(url + a).data, 'html.parser')
    assert 'MENU-SALES' in doc.select_one('#salesOrderTable').get_text()
    assert 'MENU-SALES' not in page.get(url + b).get_data(as_text=True)
    export = doc.select_one('#salesListExport')['href']
    assert 'warehouse_id=' + a in export and page.get(export).data.startswith(b'PK')
    assert page.get('/sales/export?warehouse_id=999999').status_code == 400


def test_short_close_is_per_product_and_records_actor(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        order = w.SubcontractOrder(order_no='FIT-SC', supplier_id=w.Supplier.query.first().id,
                                   warehouse='菜单甲仓', status='processing')
        order.items.append(w.SubcontractItem(material_id=ids['material'], quantity=2))
        w.db.session.add(order)
        w.db.session.flush()
        key = order.id
        w.db.session.commit()
    page = clients('production')
    uri = f'/subcontract/{key}/complete'
    assert page.post(uri, json={}).status_code == 400
    assert page.post(uri, json={f"short_{ids['material']}": '取消尾数'}).status_code == 200
    with w.app.app_context():
        note = w.SubcontractProgress.query.filter_by(subcontract_order_id=key, process_type='short_close').one()
        assert note.quantity == 2 and note.operator_id == ids['users']['production']
        assert '取消尾数' in note.remark


def test_purchase_commitment_posted(menu_documents):
    clients, ids = menu_documents
    a, b = ids['warehouses']
    with w.app.app_context():
        supplier = w.Supplier.query.first().id
        order = w.PurchaseOrder(order_no='SPLIT-100', supplier_id=supplier, date=date.today(), status='partial',
                                expected_date=date.today() - timedelta(days=2))
        line = w.PurchaseOrderItem(material_id=ids['material'], quantity=100, confirmed_warehouse_id=a,
                                   confirmed_receipt_date=date.today() + timedelta(days=1),
                                   confirmed_receipt_quantity=8, confirmed_receipt_base_qty=30)
        order.items.append(line)
        w.db.session.add(order)
        w.db.session.flush()
        for wh, qty in [('MENU-A', 30), ('菜单乙仓', 50)]:
            doc = w.InOrder(order_no='R-' + str(qty), supplier_id=supplier, date=date.today(),
                            status='completed', warehouse=wh, source_purchase_order_id=order.id)
            doc.items.append(w.InOrderItem(material_id=ids['material'], quantity=qty, price=5, amount=qty * 5,
                                            source_purchase_order_item_id=line.id))
            w.db.session.add(doc)
        w.db.session.commit()
    page = clients('purchase')
    for param in ('0', f'{a}&purchase_scope=expected'):
        data = page.get('/report/api/purchase_order_execution?warehouse_id=' + param).get_json()['data']
        row = next(x for x in data if x['order_no'] == 'SPLIT-100')
        assert (row['received_quantity'], row['confirmed_remaining'], row['overdue_quantity']) == (80, 8, 12)
    data = page.get(f'/report/api/purchase_order_execution?warehouse_id={b}').get_json()['data']
    assert next(x for x in data if x['order_no'] == 'SPLIT-100')['confirmed_remaining'] == 0


def test_sales_delivery_identity():
    from services.sales_fulfillment import sales_delivery_identity
    order = SimpleNamespace(business_type='销售出库', contract_no='B', project_name='乙')
    line = SimpleNamespace(contract_no='A', project_name='', contract=None)
    assert sales_delivery_identity(line, order) == {'contract_no': 'A', 'project_name': ''}
    line.contract = SimpleNamespace(contract_no='A', project_name='甲')
    assert sales_delivery_identity(line, order)['project_name'] == '甲'
    line.project_name = '甲旧名'
    assert sales_delivery_identity(line, order)['project_name'] == '甲旧名'


def test_mrp_purchase_proof_is_per_demand_and_json_safe():
    today = date(2026, 12, 13)
    demands = [dict(material_id=1, quantity=20, source_no=n, required_date=today) for n in ('S1', 'S2')]
    plans = [dict(material_id=1, quantity=q, item_id=i, order_no=str(i), receipt_date=today + timedelta(days=i))
             for i, q in [(0, 5), (1, 3)]]
    item = run_mrp_calculation(demands, {}, {1: dict(code='R')}, {1: 6}, today=today,
                               include_in_transit=True, confirmed_purchase_plans=plans)['items'][0]
    first, second = json.loads(json.dumps(item['source_breakdown']))
    assert first['arrivals'][0]['quantity'] == 5 and not second['arrivals']
    assert first['late'][0]['quantity'] == 3
    assert first['net_qty'] + second['net_qty'] == item['net_requirement'] == 29


def test_sales_excel_project_and_label_reprint(menu_documents):
    clients, ids = menu_documents
    client = clients('warehouse')
    mid = ids['material']
    response = client.get(f'/label/batch_print?ids={mid}&copies=3')
    doc = BeautifulSoup(response.data, 'html.parser')
    assert doc.select_one('.label-copies')['value'] == '3'
    assert doc.select_one('#labelTotal').get_text(strip=True) == '3'
    assert client.get(f'/label/batch_print?ids={mid}&copies=-1').status_code == 400
    with w.app.app_context():
        from routes.out_order import _build_out_order_excel
        from openpyxl import load_workbook
        order = w.OutOrder(order_no='FIT-EX', business_type='销售出库', warehouse='甲仓',
                           contract_no='H2', project_name='乙')
        order.items.append(w.OutOrderItem(material_id=mid, quantity=1, contract_no='H1', project_name='甲'))
        sheet = load_workbook(_build_out_order_excel(order, show_price=False)).active
        columns = [c.value for c in sheet[3]]
        assert sheet.cell(2, columns.index('工程名称') + 1).value == '仓库：甲仓'
        assert 'E2:H2' in {str(region) for region in sheet.merged_cells.ranges}
        assert sheet.cell(4, columns.index('工程名称') + 1).value == '甲'
        assert sheet.cell(4, columns.index('合同编号') + 1).value == 'H1'


def test_sales_work_reservations():
    from services.work_order_service import sales_work_reservations
    items = [SimpleNamespace(id=key, shipped_quantity=qty) for key, qty in [(1, 6), (2, 0), (3, 3)]]

    def work(key, plan, done, status):
        return SimpleNamespace(source_sales_order_item_id=key, planned_quantity=plan,
                               completed_quantity=done, status=status)

    jobs = [work(1, 10, 6, 'closed'), work(2, 6, 6, 'completed'), work(3, 6, 2, 'in_progress')]
    assert sales_work_reservations(items, jobs) == {1: 0, 2: 6, 3: 4}
    jobs.extend([work(1, 4, 0, 'draft'), work(3, 2, 2, 'completed')])
    assert sales_work_reservations(items, jobs) == {1: 4, 2: 6, 3: 5}
    items[0].shipped_quantity = 0
    assert sales_work_reservations(items, jobs)[1] == 10
