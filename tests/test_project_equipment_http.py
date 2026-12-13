"""Production and delivery acceptance on the isolated full WMS application."""
from datetime import date, timedelta
from io import BytesIO

from openpyxl import load_workbook
import pytest

import app as w
from models.documents import SalesEquipment
from tests.test_document_edit_conflicts import revision
from tests.test_web_document_idempotency import receipt_case


def _post(client, path, payload, key):
    result = client.post(path, json=payload, headers={'X-Idempotency-Key': key})
    assert result.status_code == 200 and result.json['status'] == 'success', (path, result.status_code, result.json)
    return result.json


@pytest.fixture
def engineering_case(receipt_case):
    client, _payload = receipt_case
    with w.app.app_context():
        project = w.Contract(contract_no='ENGINEERING-SYN', project_name='非标验收工程')
        customer = w.Customer(code='ENG-C', name='验收客户')
        w.db.session.add_all([project, customer])
        w.db.session.flush()
        warehouse = w.Warehouse.query.filter_by(code='RETRY').one()
        raw = w.Material.query.filter_by(code='RETRY').one()
        raw.unit = w.Unit(code='ENG-PCS', name='工程测试件')
        keys = (project.id, customer.id, warehouse.id, raw.id)
        w.db.session.commit()
    return client, keys


def test_project_bom_guidance_and_version_visibility(engineering_case):
    client, (contract_id, _, warehouse_id, _) = engineering_case
    root = f'/contract/{contract_id}/project-bom'
    page = client.get(root).get_data(as_text=True)
    assert '下载 Excel 空白模板' in page and '确认建立首版' in page
    assert '不含表头' in page and '保存清单不会自动采购或扣库存' in page
    assert 'id="bomManualMode" autocomplete="off" checked' in page
    assert 'id="bomRowTemplate"' in page and 'id="bomAdd"' in page
    assert 'form-control-sm bom-code' in page and 'form-control-sm bom-quantity' in page
    assert 'data-column-key="row_no">行号' in page and 'id="bomCount"' in page
    assert 'id="bomPreview" class="btn btn-primary" disabled' in page and 'id="projectOperations"' not in page
    assert '<th data-column-key="material_code">物料编码</th><th>物料名称</th><th>规格</th>' in page
    assert '<th>变更</th><th>物料编码</th><th>物料名称</th><th>规格</th>' in page
    with w.app.app_context():
        w.Material.query.filter_by(code='RETRY').one().spec = '3P 32A'
        w.db.session.commit()
    matched = client.get('/material/api/by_codes?quantity_only=1&code=RETRY').get_json()['data']
    assert len(matched) == 1 and matched[0]['spec'] == '3P 32A'
    assert matched[0]['name'] == '重试物料' and matched[0]['unit']['name'] == '工程测试件'
    assert 'price' not in matched[0]
    for keyword in ('重试物料', '3P 32A'):
        result = client.get('/api/material/search', query_string={'kw': keyword, 'quantity_only': 1}).get_json()
        assert [(item['code'], item['spec'], item['unit']) for item in result['data']] == [
            ('RETRY', '3P 32A', '工程测试件')]
        assert 'price' not in result['data'][0]
    book = load_workbook(BytesIO(client.get(root + '/export').data))
    assert list(book.active.values) == [('物料编码', '物料名称', '规格', '单位', '工程用量')]
    book.active.append(['RETRY', None, None, '工程测试件', 30])
    data = BytesIO()
    book.save(data)
    data.seek(0)
    preview = client.post(root + '/preview', data={'file': (data, '工程用料.xlsx')}).get_json()
    assert preview['payload']['mode'] == 'replace' and preview['changes'][0]['after'] == 30
    assert preview['changes'][0]['spec'] == '3P 32A'
    assert '确认建立首版' in client.get(root).get_data(as_text=True)
    first = _post(client, root + '/save', preview['payload'], 'first-version')
    _post(client, root + '/save', {'mode': 'patch', 'revision_id': first['id'],
                                   'items': [{'code': 'RETRY', 'quantity': 35}]}, 'update-total')
    current = client.get(root).get_data(as_text=True)
    assert '文件缺行默认保留' in current and '文件里缺少的原物料会被移除' not in current and '确认保存新版' in current
    shortage = client.get(root + f'/shortage?warehouse_id={warehouse_id}').get_json()['rows'][0]
    assert (shortage['code'], shortage['name'], shortage['spec']) == ('RETRY', '重试物料', '3P 32A')
    assert '未保存的修改不计入' in current and '生成工程领料草稿' in current
    history = client.get(root + f"?version={first['id']}").get_data(as_text=True)
    assert '历史版本 1' in history and '当前生效的是版本 2' in history and 'id="bomRestore"' in history
    assert 'form-control-sm bom-code' not in history and '3P 32A' in history
    assert 'id="bomPaste"' not in history and 'id="projectOperations"' not in history
    with w.app.app_context():
        w.User.query.filter_by(username='retry-test').one().role = 'warehouse'
        w.db.session.commit()
    readonly = client.get(root).get_data(as_text=True)
    assert '清单由生产人员或管理员维护' in readonly and 'id="bomSave"' not in readonly
    assert 'form-control-sm bom-code' not in readonly and 'id="bomAdd"' not in readonly
    assert 'id="bomFile"' not in readonly and 'id="projectOperations"' in readonly


def test_engineering_project_revision_request_and_requisition(engineering_case):
    client, (contract_id, _, warehouse_id, raw_id) = engineering_case
    root = f'/contract/{contract_id}/project-bom'
    first = _post(client, root+'/save', {'mode': 'replace', 'items': [{'code': 'RETRY', 'quantity': 100}]}, 'first')
    assert _post(client, root+'/save', {'mode': 'replace', 'items': [{'code': 'RETRY', 'quantity': 100}]}, 'first') == first
    args = {'revision_id': first['id'], 'warehouse_id': warehouse_id,
            'expected_date': (date.today()+timedelta(days=5)).isoformat(),
            'items': [{'material_id': raw_id, 'quantity': 5}]}
    purchase = _post(client, root+'/purchase-request', args, 'purchase')
    assert _post(client, root+'/purchase-request', args, 'purchase') == purchase
    requisition = _post(client, root+'/requisition', args, 'issue')
    revised = _post(client, root+'/save', {'mode': 'patch', 'revision_id': first['id'],
                                           'items': [{'code': 'RETRY', 'quantity': 108}]}, 'second')
    with w.app.app_context():
        pr = w.PurchaseRequest.query.filter_by(id=purchase['id']).one()
        req = w.ProductionRequisition.query.filter_by(id=requisition['id']).one()
        assert pr.items[0].project_bom_revision_id == req.project_bom_revision_id == first['id']
    assert client.get(root).status_code == 200
    report = client.get(root+f'/shortage?warehouse_id={warehouse_id}')
    assert report.status_code == 200, report.json
    assert report.json['revision_id'] == revised['id']
    assert report.json['rows'][0]['unordered'] == 5
    review = _post(client, f"/requisition/{requisition['id']}/project-bom/review",
                   {'revision_id': revised['id']}, 'review')
    assert review['status'] == 'success'


def test_confirmed_engineering_supply_keeps_other_warehouse_receipts_separate(engineering_case):
    client, (contract_id, _, warehouse_id, raw_id) = engineering_case
    root = f'/contract/{contract_id}/project-bom'
    version = _post(client, root+'/save', {'mode': 'replace', 'items': [{'code': 'RETRY', 'quantity': 20}]}, 'bom')
    deadline = date.today()+timedelta(days=2)
    purchase = _post(client, root+'/purchase-request', {
        'revision_id': version['id'], 'warehouse_id': warehouse_id, 'expected_date': deadline.isoformat(),
        'items': [{'material_id': raw_id, 'quantity': 10}],
    }, 'req')
    with w.app.app_context():
        supplier = w.Supplier(code='ENG-OTHER-SUP', name='工程跨仓供应商')
        other = w.Warehouse(code='ENG-OTHER', name='工程异仓', status='active')
        w.db.session.add_all([supplier, other])
        w.db.session.flush()
        origin = w.db.session.get(w.PurchaseRequest, purchase['id']).items[0]
        order = w.PurchaseOrder(order_no='ENG-OTHER-PO', status='partial', supplier_id=supplier.id)
        w.db.session.add(order)
        w.db.session.flush()
        line = w.PurchaseOrderItem(purchase_order_id=order.id, purchase_request_item_id=origin.id,
                                   material_id=raw_id, quantity=10, price=1, amount=10,
                                   received_quantity=4, confirmed_warehouse_id=warehouse_id,
                                   confirmed_receipt_date=deadline, confirmed_receipt_quantity=6)
        receipt = w.InOrder(order_no='ENG-OTHER-IN', business_type='采购入库', status='completed',
                            warehouse=other.name, supplier_id=supplier.id)
        w.db.session.add_all([line, receipt])
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(in_order_id=receipt.id, material_id=raw_id, quantity=4, price=1,
                                        amount=4, source_purchase_order_item_id=line.id))
        w.db.session.commit()
    result = client.get(root+f'/shortage?warehouse_id={warehouse_id}&expected_date={deadline}')
    assert result.status_code == 200, result.json
    row = result.json['rows'][0]
    assert (row['received'], row['inbound'], row['other_supply'], row['stock']) == (4, 6, 0, 0)


def _sales_fixture(keys, quantities):
    contract_id, customer_id, warehouse_id, material_id = keys
    with w.app.app_context():
        warehouse = w.db.session.get(w.Warehouse, warehouse_id)
        raw = w.db.session.get(w.Material, material_id)
        order = w.SalesOrder(order_no='CABINET-SO', customer_id=customer_id, contract_id=contract_id,
                             warehouse=warehouse.name, warehouse_id=warehouse.id, status='confirmed',
                             shipment_status='pending', date=date.today())
        w.db.session.add(order)
        w.db.session.flush()
        line_ids = []
        movements = []
        for number, quantity in enumerate(quantities, 1):
            box = w.Material(code=f'CAB-{number}', name='设备', unit_id=raw.unit_id, stock=quantity)
            w.db.session.add(box)
            w.db.session.flush()
            line = w.SalesOrderItem(sales_order_id=order.id, material_id=box.id, quantity=quantity, price=10)
            w.db.session.add(line)
            w.db.session.flush()
            line_ids.append(line.id)
            movements.append(w.StockTransaction(material_id=box.id, warehouse_id=warehouse.id,
                                                quantity=quantity, transaction_type='in', reference_type='opening_stock'))
        w.db.session.add_all(movements)
        order_id = order.id
        w.db.session.commit()
        return order_id, line_ids


def _equipment_lines(line_ids, quantities):
    devices = []
    for line_id, quantity in zip(line_ids, quantities):
        for _ in range(quantity):
            n = len(devices) + 1
            devices.append({'line_id': line_id, 'box_no': f'{n:03}-A', 'name': f'设备 {n}', 'spec': f'型号 {n}'})
    return devices


@pytest.mark.parametrize('quantities,prepared,split', [
    ((24, 97), False, True), ((24, 97), True, True),
    ((1,) * 121, False, True), ((1,) * 121, True, True),
    ((24, 97), False, False),
])
def test_delivery_keeps_121_cabinet_rows_and_reverts(engineering_case, quantities, prepared, split):
    client, keys = engineering_case
    order_id, line_ids = _sales_fixture(keys, quantities)
    route = f'/sales/{order_id}/equipment'
    devices = _equipment_lines(line_ids, quantities)
    if prepared:
        _post(client, route+'/save', {'devices': devices}, 'preload')
        with w.app.app_context():
            devices = [{'id': item.id, 'line_id': item.sales_order_item_id}
                       for item in SalesEquipment.query.order_by(SalesEquipment.id)]
    batch_a = devices[:8] + devices[24:54]
    batch_b = devices[8:24] + devices[54:]
    batches = (batch_a, batch_b) if split else (devices,)
    for index, batch in enumerate(batches, 1):
        shipment = _post(client, route+'/draft', {'devices': batch}, f'ship-{index}')
        path = f"/out_order/{shipment['id']}"
        sheet_response = client.get(path+'/print_excel')
        assert sheet_response.status_code == 200
        workbook = load_workbook(BytesIO(sheet_response.data), read_only=True)
        found = [values for values in workbook.active.values if values[0] and str(values[0]).endswith('-A')]
        assert len(found) == len(batch) and all(isinstance(row[0], str) for row in found)
        assert len({row[0] for row in found}) == len(batch)
        assert '箱体编号' in client.get(path+'/print?format=html').text
        result = client.post(path+'/complete?force=1', headers={'X-WMS-Document-Revision': revision(client, path)})
        assert result.status_code == 200 and result.json['status'] == 'success', result.json
    with w.app.app_context():
        sale = w.db.session.get(w.SalesOrder, order_id)
        assert sum(item.shipped_quantity for item in sale.items) == 121
    reverted = client.post(path+'/revert', headers={'X-WMS-Document-Revision': revision(client, path)})
    assert reverted.status_code == 200 and reverted.json['status'] == 'success', reverted.json
    with w.app.app_context():
        sale = w.db.session.get(w.SalesOrder, order_id)
        assert sum(item.shipped_quantity for item in sale.items) == (38 if split else 0)
        assert w.OutOrder.query.filter_by(status='pending').one().items[0].box_no



def test_finished_product_receipts_never_exceed_work_order(engineering_case):
    client, (_, _, warehouse_id, material_id) = engineering_case
    with w.app.app_context():
        work_order = w.WorkOrder(work_order_no='FINISHED-CAP-WO', status='released', planned_quantity=10,
                                 material_id=material_id, issue_warehouse_id=warehouse_id,
                                 receipt_warehouse_id=warehouse_id)
        w.db.session.add(work_order)
        w.db.session.flush()
        work_id = work_order.id
        w.db.session.commit()
    path = f'/work_order/{work_id}/create_finished_in'
    blocked = client.post(path, json={'quantity': 8}, headers={'X-Idempotency-Key': 'zero-materials'})
    assert blocked.status_code == 400 and '领料' in blocked.json['msg']
    with w.app.app_context():
        assert w.InOrder.query.filter_by(source_work_order_id=work_id).count() == 0
        material = w.Material(code='FINISHED-RAW', name='配料')
        store = w.db.session.get(w.Warehouse, warehouse_id)
        issue = w.ProductionRequisition(req_no='CAP-ISSUE', work_order_id=work_id,
                                        warehouse=store.name, status='completed')
        w.db.session.add_all([material, issue])
        w.db.session.flush()
        issue.items.append(w.ProductionRequisitionItem(material_id=material.id, quantity=1, issued_quantity=1))
        from services.warehouse_stock_service import apply_stock_delta
        actor = w.User.query.filter_by(username='retry-test').one().id
        assert apply_stock_delta(material, 1, transaction_type='in', reference_type='opening_stock',
                                 warehouse=store, operator_id=actor)[0]
        assert apply_stock_delta(material, -1, transaction_type='out', reference_type='requisition',
                                 reference_id=issue.id, warehouse=store, operator_id=actor)[0]
        w.db.session.commit()
    first = _post(client, path, {'quantity': 8}, 'cap-first')
    assert client.post(f"/in_order/{first['id']}/complete", json={'force': True}).status_code == 200
    rejected = client.post(path, json={'quantity': 5}, headers={'X-Idempotency-Key': 'cap-exceed'})
    assert rejected.status_code == 400 and '剩余可入库量 2' in rejected.json['msg']
    final = _post(client, path, {'quantity': 2}, 'cap-final')
    blocked = client.post(path, json={'quantity': 1}, headers={'X-Idempotency-Key': 'cap-pending'})
    assert blocked.status_code == 400 and '剩余可入库量 0' in blocked.json['msg']
    with w.app.app_context():
        item = w.InOrderItem.query.filter_by(in_order_id=final['id']).one()
        item.quantity = 5
        w.db.session.commit()
    rejected = client.post(f"/in_order/{final['id']}/complete", json={'force': True})
    assert rejected.status_code == 400 and '剩余可入库量 2' in rejected.json['msg']
    with w.app.app_context():
        assert w.db.session.get(w.WorkOrder, work_id).completed_quantity == 8
        assert w.db.session.get(w.InOrder, final['id']).status == 'pending'
        assert w.StockTransaction.query.filter_by(reference_type='in_order', reference_id=final['id']).count() == 0
        w.InOrderItem.query.filter_by(in_order_id=final['id']).one().quantity = 2
        w.db.session.commit()
    assert client.post(f"/in_order/{final['id']}/complete", json={'force': True}).status_code == 200
    with w.app.app_context():
        assert w.db.session.get(w.WorkOrder, work_id).completed_quantity == 10


def test_excel_missing_row_needs_explicit_confirmation(engineering_case):
    client, (key, *_) = engineering_case
    root = f'/contract/{key}/project-bom'
    first = _post(client, root + '/save', dict(mode='replace', items=[dict(code='RETRY', quantity=4)]), 'v1')
    with w.app.app_context():
        raw = w.Material.query.filter_by(code='RETRY').one()
        w.db.session.add(w.Material(code='ADDED', name='新料', unit_id=raw.unit_id, status='active'))
        w.db.session.commit()
    book = load_workbook(BytesIO(client.get(root + '/export').data))
    sheet = book.active
    sheet.delete_rows(2)
    sheet.append(['ADDED', None, None, '工程测试件', 2])

    def preview():
        buf = BytesIO()
        book.save(buf)
        buf.seek(0)
        return client.post(root + '/preview', data={'file': (buf, '变化.xlsx'), 'revision_id': str(first['id'])}).json

    result = preview()
    assert [x['code'] for x in result['changes']] == ['ADDED']
    assert result['missing'][0]['code'] == 'RETRY' and result['payload']['mode'] == 'patch'
    sheet.append([None])
    sheet.append(['UNKNOWN', None, None, None, 1])
    assert '第 4 行' in preview()['msg']
    _post(client, root + '/save', result['payload'], 'v2')
    result = load_workbook(BytesIO(client.get(root + '/export').data))
    assert {row[0]: row[-1] for row in list(result.active.values)[1:]} == {'RETRY': 4, 'ADDED': 2}


@pytest.mark.parametrize('path', ['/', '/?embedded=1', '/contract?embedded=1'])
def test_hide_project_progress_entries(engineering_case, path):
    client, _ = engineering_case
    response = client.get(path)
    assert response.status_code == 200
    assert '/contract/progress' not in response.text
    if path == '/':
        assert '业务流程' in response.text
        assert 'href="/in_order/add"' in response.text and 'href="/out_order/add"' in response.text
    elif path.startswith('/contract'):
        assert '合同/工程档案' in response.text
    else:
        assert '待办工单领料' in response.text


def test_register_project_progress(engineering_case):
    client, keys = engineering_case
    cid, _, wid, _ = keys
    _sales_fixture(keys, [2, 3])
    path = f'/contract/{cid}/progress'
    data = dict(version=0, stage='异常', state='受阻', owner='装配负责人', note='缺少接触器',
                due=(date.today() - timedelta(days=1)).isoformat())
    result = _post(client, path, data, 'log-first')
    assert _post(client, path, data, 'log-first') == result
    stale = client.post(path, json=data, headers={'X-Idempotency-Key': 'another-editor'})
    assert stale.status_code == 409 and '刷新' in stale.json['msg']
    query = f'/contract/progress?warehouse_id={wid}&q=CABINET-SO&view=overdue'
    assert client.get('/contract/progress?format=xlsx').status_code == 400
    response = client.get(query)
    assert '缺少接触器' in response.text and '装配负责人' in response.text
    book = load_workbook(BytesIO(client.get(query + '&format=xlsx').data))
    assert sum(row[5] == '接单与交付' for row in book.active.values) == 2
    _post(client, path, dict(data, state='完成', version=result['id']), 'log-done')
    assert '缺少接触器' not in client.get(query).text


def test_project_progress_rows(engineering_case):
    client, (cid, _, wid, _) = engineering_case
    with w.app.app_context():
        sub = w.SubcontractOrder(order_no='SUB-TEST', warehouse='重试仓')
        w.db.session.add(sub)
        w.db.session.commit()
    path = f'/contract/{cid}/progress'
    link = dict(version=0, stage='委外', state='关联', number='SUB-TEST', note='喷涂', owner='技术')
    result = _post(client, path, link, 'sub-link')
    query = f'/contract/progress?warehouse_id={wid}'
    assert '/subcontract/' in client.get(query).text
    _post(client, path, dict(link, version=result['id'], state='解除'), 'sub-unlink')
    with w.app.app_context():
        assert not w.SubcontractOrder.query.one().project_links


def test_unconfirmed_po_requires_latest_review(engineering_case):
    client, (cid, _, wid, mid) = engineering_case
    base = f'/contract/{cid}/project-bom'
    revision = _post(client, base + '/save', dict(mode='replace', items=[dict(code='RETRY', quantity=6)]), 'bom')
    payload = dict(revision_id=revision['id'], warehouse_id=wid, items=[dict(material_id=mid, quantity=3)])
    request = _post(client, base + '/purchase-request', payload, 'first-req')
    with w.app.app_context():
        origin = w.db.session.get(w.PurchaseRequest, request['id']).items[0]
        vendor = w.Supplier(code='ACT', name='供应商甲')
        order = w.PurchaseOrder(order_no='PO-A', status='pending', supplier=vendor)
        w.db.session.add(order)
        w.db.session.flush()
        w.db.session.add(w.PurchaseOrderItem(purchase_order_id=order.id, purchase_request_item_id=origin.id,
                                             material_id=mid, quantity=3))
        w.db.session.commit()
    row = client.get(base + f'/shortage?warehouse_id={wid}').json['rows'][0]
    assert row['overlap'] == 3 and row['unconfirmed'] == 3 and row['inbound'] == 0
    assert 'PO-A' in row['warning'] and '供应商甲' in row['warning']
    denied = client.post(base + '/purchase-request', json=payload, headers={'X-Idempotency-Key': 'missing-review'})
    assert denied.status_code == 409 and '重复采购' in denied.json['msg']
    payload['reviewed_orders'] = {str(mid): row['review_key']}
    assert _post(client, base + '/purchase-request', payload, 'extra-req')['id'] != request['id']


def test_registered_need_dates_allocate_stock_once(engineering_case):
    client, (cid, customer, wid, mid) = engineering_case
    with w.app.app_context():
        second = w.Contract(contract_no='B-CABINET', project_name='乙')
        w.db.session.add(second)
        w.db.session.flush()
        other = second.id
        store = w.db.session.get(w.Warehouse, wid)
        from services.warehouse_stock_service import apply_stock_delta
        ok, error = apply_stock_delta(w.db.session.get(w.Material, mid), 2, warehouse=store,
                                      transaction_type='in', reference_type='in_order',
                                      operator_id=w.User.query.one().id, remark='试算用库存')
        assert ok, error
        w.db.session.commit()
    for project, days in ((cid, 1), (other, 2)):
        _post(client, f'/contract/{project}/project-bom/save',
              dict(mode='replace', items=[dict(code='RETRY', quantity=6)]), f'bom-{project}')
        _post(client, f'/contract/{project}/progress',
              dict(stage='备料', state='进行中', version=0, issue_warehouse_id=wid,
                   due=str(date.today() + timedelta(days=days)), owner='计划员', note='排程'), f'plan-{project}')
    def shortage(project):
        result = client.get(f'/contract/{project}/project-bom/shortage?warehouse_id={wid}')
        assert result.status_code == 200
        return result.json['rows'][0]
    first, last = shortage(cid), shortage(other)
    assert (first['shortage'], last['shortage']) == (4, 6)
    assert first['allocated'] + last['allocated'] == 2
    assert last['single_shortage'] == first['single_shortage'] == 4
    with w.app.app_context():
        assert w.StockTransaction.query.filter_by(material_id=mid).count() == 1
