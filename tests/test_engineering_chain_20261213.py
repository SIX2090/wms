"""Contract issue, order ownership and quantity boundaries in a synthetic two-warehouse case."""
import pytest
import app as w
from tests.test_project_equipment_http import _post, _sales_fixture, engineering_case, receipt_case


def _case(case, count=1):
    client, keys = case
    cid, _, wh, mid = keys
    sale, lines = _sales_fixture(keys, [2] * count)
    root = f'/contract/{cid}/project-bom'
    works = _post(client, f'/sales/{sale}/create_work_order', {
        'issue_warehouse_id': wh, 'receipt_warehouse_id': wh,
        'items': [dict(sales_order_item_id=i, quantity=2) for i in lines]}, 'orders')['work_orders']
    ids = [row['id'] for row in works]
    version = _post(client, root + f'/save?work_order={ids[0]}', {'mode': 'replace', 'items': [
        {'code': 'RETRY', 'quantity': 6}]}, 'plan')
    body = dict(work_order_id=ids[0], revision_id=version['id'], warehouse_id=wh, items=[dict(material_id=mid, quantity=6)])
    return client, root, body, ids


def _release(client, ids):
    for wid in ids:
        _post(client, f'/work_order/{wid}/release', {}, f'release-{wid}')


def _reject(client, path, body, key, message):
    result = client.post(path, json=body, headers={'X-Idempotency-Key': key})
    assert result.status_code in (400, 409) and message in result.json['msg'], result.json


def _stock(keys):
    with w.app.app_context():
        mat = w.db.session.get(w.Material, keys[3])
        from services.warehouse_stock_service import apply_stock_delta
        ok, error = apply_stock_delta(mat, 6, transaction_type='in', reference_type='opening_stock',
                                      warehouse=w.db.session.get(w.Warehouse, keys[2]), operator_id=w.User.query.one().id)
        assert ok, error
        w.db.session.commit()


@pytest.mark.parametrize('surface', ['sheet', 'workbench', 'requisition'])
def test_project_tabs_identify_order_and_revision(engineering_case, surface):
    from bs4 import BeautifulSoup
    from models.documents import WorkOrder

    client, root, body, ids = _case(engineering_case, 2)
    with w.app.app_context():
        orders = [w.db.session.get(WorkOrder, wid).work_order_no for wid in ids]

    def page(path):
        response = client.get(path)
        assert response.status_code == 200
        return BeautifulSoup(response.data, 'html.parser', from_encoding='utf-8')

    first = root + f'?work_order={ids[0]}'
    if surface == 'requisition':
        _release(client, ids)
        doc = _post(client, root + '/requisition', body, 'tabs-req')
        _post(client, root + f'/save?work_order={ids[0]}', {
            'revision_id': body['revision_id'], 'mode': 'patch',
            'items': [{'code': 'RETRY', 'quantity': 8}]}, 'tabs-revised')
        req = page(f"/requisition/{doc['id']}")
        links = [a['href'] for a in req.select('a[href]') if '工程 BOM 版本' in a.get_text()]
        assert links == [first + f"&version={body['revision_id']}", first]
        for version, href in enumerate(links, 1):
            sheet = page(href)
            assert orders[0] in sheet.title.text and f'V{version}' in sheet.title.text
            assert sheet.select_one('#projectBom p strong').text == orders[0]
        return

    _post(client, root + f'/save?work_order={ids[1]}', {'mode': 'replace', 'items': [
        {'code': 'RETRY', 'quantity': 2}]}, 'tabs-second')
    for version, (wid, number) in enumerate(zip(ids, orders), 1):
        url = root + ('/workbench' if surface == 'workbench' else '') + f'?work_order={wid}'
        doc = page(url)
        assert number in doc.title.text and '工程 BOM' in doc.title.text
        if surface == 'sheet':
            assert f'V{version}' in doc.title.text
            assert doc.select_one('[aria-label="工程 BOM 版本"] a.btn-primary')['href'] == url


@pytest.mark.parametrize('view', ['versions', 'edit'])
def test_workbench_displays_contract_revision_numbers(engineering_case, view):
    """Contract numbering can skip values within each work order."""
    import json
    import subprocess
    from pathlib import Path
    from bs4 import BeautifulSoup

    client, root, body, ids = _case(engineering_case, 2)

    def sheet(wid, expected):
        response = client.get(root + f'/workbench?work_order={wid}')
        assert response.status_code == 200
        html = BeautifulSoup(response.get_data(as_text=True), 'html.parser')
        data = json.loads(html.select_one('#sheetData').string)
        assert data['workId'] == wid
        assert [v['number'] for v in data['versions']] == expected
        return data

    empty = sheet(ids[1], [])
    _post(client, root + f'/save?work_order={ids[1]}', {
        'mode': 'replace', 'items': [{'code': 'RETRY', 'quantity': 2}]}, 'second-order')
    _post(client, root + f'/save?work_order={ids[0]}', {
        'mode': 'patch', 'revision_id': body['revision_id'],
        'items': [{'code': 'RETRY', 'quantity': 8}]}, 'first-revised')
    cases = [sheet(ids[1], [2]), sheet(ids[0], [1, 3]), empty]
    script = Path(__file__).with_name('frontend_project_bom_versions.cjs')
    result = subprocess.run(['node', str(script), view], input=json.dumps(cases), capture_output=True,
                            encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stderr


def test_two_work_orders_use_separate_boms_and_issue_balances(engineering_case):
    from services.work_order_sync import work_order_net_materials

    client, root, body, ids = _case(engineering_case, 2)
    _stock(engineering_case[1])
    _release(client, ids)
    second = _post(client, root + f'/save?work_order={ids[1]}', {'mode': 'replace', 'items': [
        {'code': 'RETRY', 'quantity': 2}]}, 'plan-2')
    picker = client.get(root).get_data(as_text=True)
    assert all(f'work_order={wid}' in picker for wid in ids)
    from bs4 import BeautifulSoup
    links = BeautifulSoup(picker, 'html.parser').select('tbody tr a[href]')
    assert len(links) == 2 * len(ids)
    assert all(a.get('target') == '_blank' and 'noopener' in a.get('rel', []) for a in links)
    assert client.get(root + f"/shortage?warehouse_id={body['warehouse_id']}").status_code == 409
    for wid, qty in zip(ids, (6, 2)):
        res = client.get(root + f"/shortage?work_order={wid}&warehouse_id={body['warehouse_id']}")
        assert res.json['rows'][0]['total'] == qty
    _reject(client, root + '/requisition', dict(body, work_order_id=None), 'missing', '工单')
    _reject(client, root + '/requisition', dict(body, work_order_id=ids[1]), 'wrong', '工单')
    doc = _post(client, root + '/requisition', body, 'contract')
    path = f"/requisition/{doc['id']}"
    _reject(client, f'/work_order/{ids[0]}/create_finished_in', {'quantity': 1}, 'early', '领料')
    _post(client, path + '/complete', {}, 'post')
    with w.app.app_context():
        assert w.db.session.get(w.ProductionRequisition, doc['id']).work_order_id == ids[0]
        assert work_order_net_materials(ids[0])[engineering_case[1][3]] == 6
        assert work_order_net_materials(ids[1]).get(engineering_case[1][3], 0) == 0
        assert w.StockTransaction.query.filter_by(reference_type='requisition').count() == 1
    _reject(client, f'/work_order/{ids[1]}/create_finished_in', {'quantity': 1}, 'cross', '领料')
    receipt = _post(client, f'/work_order/{ids[0]}/create_finished_in', {'quantity': 2}, 'fg')
    _post(client, f"/in_order/{receipt['id']}/complete?force=1", {}, 'receive')
    other = client.get(root + f"/shortage?work_order={ids[1]}&warehouse_id={body['warehouse_id']}").json
    assert other['revision_id'] == second['id'] and other['rows'][0]['net'] == 0
    _reject(client, path + '/revert', {}, 'reverse', '完工')
    with w.app.app_context():
        assert w.db.session.get(w.Material, engineering_case[1][3]).stock == 0


def test_engineering_save_uses_revision_balance(engineering_case):
    from services.work_order_sync import check_work_order_requisition_over_issue

    client, root, body, ids = _case(engineering_case)
    _release(client, ids)
    doc = _post(client, root + '/requisition', dict(body, work_order_id=ids[0]), 'save')
    with w.app.app_context():
        req = w.db.session.get(w.ProductionRequisition, doc['id'])
        assert check_work_order_requisition_over_issue(req) == (True, False, '')
        req.items[0].quantity = 7
        ok, _, error = check_work_order_requisition_over_issue(req)
        assert not ok and '可办理量' in error
        w.db.session.rollback()


def test_issue_coverage_counts_materials_without_mixing_units():
    from services.work_order_service import compute_work_order_progress

    lines = [dict(material_id=1, unit_id=1, planned_qty=100, issued_qty=150),
             dict(material_id=2, unit_id=2, planned_qty=1, issued_qty=0)]
    result = compute_work_order_progress(1, 0, lines)
    assert result['kit_rate'] == 50 and result['missing_count'] == 1
    assert result['over_issue_count'] == 1
    assert compute_work_order_progress(1, 0, [dict(planned_qty=0, issued_qty=1)])['kit_rate'] is None


def test_order_exposes_independent_warehouses(engineering_case):
    client, keys = engineering_case
    order, _ = _sales_fixture(keys, [2])
    page = client.get(f'/sales/{order}').get_data(as_text=True)
    assert 'woIssueWarehouse' in page and 'woReceiptWarehouse' in page


def test_engineering_operating_controls(engineering_case):
    client, root, body, ids = _case(engineering_case)
    _release(client, ids)
    page = client.get(root).get_data(as_text=True)
    assert '按可请购量填入' in page and '按本仓可领量填入' in page


def test_reconciliation_keeps_physical_columns(engineering_case):
    from io import BytesIO
    from openpyxl import load_workbook

    client, keys = engineering_case
    order, _ = _sales_fixture(keys, [2])
    result = client.get(f'/sales/reconciliation/export?warehouse_id={keys[2]}')
    assert result.status_code == 200
    sheet = load_workbook(BytesIO(result.data)).active
    assert {'库存流水数量', '数量差异', '流水差异', '关联出库单号'} <= set(next(sheet.values))


def test_combined_receipt_traces_each_device(engineering_case):
    from datetime import date
    from models.documents import SalesEquipment

    client, keys = engineering_case
    sale, lines = _sales_fixture(keys, [3])
    with w.app.app_context():
        line = w.db.session.get(w.SalesOrderItem, lines[0])
        wo = w.WorkOrder(work_order_no='WO-PACK', status='completed', planned_quantity=2,
                         completed_quantity=2, material_id=line.material_id, source_sales_order_id=sale,
                         source_sales_order_item_id=line.id, issue_warehouse_id=keys[2], receipt_warehouse_id=keys[2])
        w.db.session.add(wo)
        w.db.session.flush()
        doc = w.InOrder(order_no='PI-PACK', date=date.today(), warehouse=line.sales_order.warehouse,
                        business_type='产品入库', status='completed', source_work_order_id=wo.id)
        doc.items.append(w.InOrderItem(material_id=line.material_id, quantity=2, price=0, amount=0))
        w.db.session.add(doc)
        w.db.session.flush()
        item_id = doc.items[0].id
        w.db.session.commit()
    path = f'/sales/{sale}/equipment'
    devices = [dict(line_id=lines[0], receipt_item_id=item_id, box_no=f'CAB-{i}') for i in range(3)]
    _reject(client, path + '/draft', {'devices': devices}, 'excess', '数量')
    from tests.test_document_edit_conflicts import revision
    draft = _post(client, path + '/draft', {'devices': devices[:2]}, 'combined')
    path = f"/out_order/{draft['id']}"
    result = client.post(path+'/complete?force=1', headers={'X-WMS-Document-Revision': revision(client, path)})
    assert result.status_code == 200 and result.json['status'] == 'success', result.json
    with w.app.app_context():
        assert SalesEquipment.query.filter_by(receipt_item_id=item_id).count() == 2
        assert w.db.session.get(w.SalesOrderItem, lines[0]).shipped_quantity == 2


def test_default_excel_delivery_has_reference():
    from types import SimpleNamespace
    from io import BytesIO
    from openpyxl import load_workbook
    from routes.out_order import _build_out_order_excel

    doc = SimpleNamespace(order_no='OU-TRACK', business_type='销售出库', items=[])
    content = _build_out_order_excel(doc, show_price=False)
    ws = load_workbook(content if hasattr(content, 'read') else BytesIO(content)).active
    assert 'OU-TRACK' in str(list(ws.values))
    assert '单价' not in list(ws.values)[2] and '金额' not in list(ws.values)[2]


def test_contract_finish_error(engineering_case):
    client, root, body, ids = _case(engineering_case)
    _stock(engineering_case[1])
    _release(client, ids)
    path = f'/work_order/{ids[0]}/create_finished_in'
    body['items'][0]['quantity'] = 3
    for i in range(2):
        req = _post(client, root + '/requisition', dict(body, work_order_id=ids[0]), f'issue-{i}')
        _post(client, f"/requisition/{req['id']}/complete", {}, f'complete-{i}')
        if not i:
            _reject(client, path, {'quantity': 2}, 'not-ready', '领齐')
        receipt = _post(client, path, {'quantity': 1}, f'partial-{i}')
        if not i:
            _reject(client, path, {'quantity': 1}, 'pending-last', '领齐')
        _post(client, f"/in_order/{receipt['id']}/complete?force=1", {}, f'posted-{i}')
    _reject(client, f"/requisition/{req['id']}/revert", {}, 'unissue', '领齐')


def test_last_receipt_is_checked_before_other_work_is_done(engineering_case):
    client, root, body, ids = _case(engineering_case, 2)
    _stock(engineering_case[1])
    _release(client, ids)
    body['items'][0]['quantity'] = 2
    req = _post(client, root + '/requisition', body, 'part')
    _post(client, f"/requisition/{req['id']}/complete", {}, 'issue')
    path = f'/work_order/{ids[0]}/create_finished_in'
    _reject(client, path, {'quantity': 2}, 'early', '领齐')
    first = _post(client, path, {'quantity': 1}, 'first')
    _post(client, f"/in_order/{first['id']}/complete?force=1", {}, 'done')
    _reject(client, path, {'quantity': 1}, 'last', '领齐')


def test_bom_export_and_upload_are_work_order_scoped(engineering_case):
    from io import BytesIO
    from openpyxl import load_workbook

    client, root, body, ids = _case(engineering_case, 2)
    with w.app.app_context():
        number = w.db.session.get(w.WorkOrder, ids[0]).work_order_no
    exported = client.get(root + f'/export?work_order={ids[0]}')
    assert number in exported.headers['Content-Disposition']
    table = load_workbook(BytesIO(exported.data)).active
    assert table.cell(2, 6).value == number
    result = client.post(root + f'/preview?work_order={ids[1]}',
                         data={'file': (BytesIO(exported.data), 'wrong.xlsx')})
    assert result.status_code == 400 and '工单' in result.json['msg']
    result = client.post(root + f'/preview?work_order={ids[0]}', data={
        'file': (BytesIO(exported.data), 'correct.xlsx'), 'revision_id': str(body['revision_id'])})
    assert result.status_code == 200 and result.json['changes'] == []


def test_project_sheet_separate_personal_drafts(engineering_case):
    client, root, body, ids = _case(engineering_case, 2)
    drafts = []
    for index, wid in enumerate(ids):
        content = dict(revision_id=body['revision_id'] if not index else None, token='', scope='工程',
                       note='按本工单图纸核对总量', rows=[dict(id='same', code='RETRY', qty=str(3+index), unit='工程测试件',
                                           mode='无需预留', ack=True)])
        data = _post(client, root + f'/draft?work_order={wid}', content, f'draft-{wid}')
        drafts.append(dict(content, token=data['token']))
    for index, wid in enumerate(ids):
        _post(client, root + f'/publish?work_order={wid}', drafts[index], f'publish-{wid}')
    for index, wid in enumerate(ids):
        page = client.get(root + f'/workbench?work_order={wid}')
        assert page.status_code == 200
        balance = client.get(root + f"/shortage?work_order={wid}&warehouse_id={body['warehouse_id']}")
        assert balance.json['rows'][0]['total'] == 3+index
