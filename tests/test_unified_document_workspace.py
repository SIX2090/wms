from datetime import date
from bs4 import BeautifulSoup, Comment
from tests.test_document_scope_20261218 import outbound, query_case, w


def workspace(c, path, expected):
    result = c.get(path)
    assert result.status_code == 200, (path, result.status_code)
    doc = BeautifulSoup(result.data, 'html.parser')
    container = doc.select_one('#wmsDocumentPage')
    assert container and container['data-layout'] == expected, path
    assert len(doc.select('#wmsDocumentBody')) == 1
    return doc


def test_edit_current_document_without_posting(query_case):
    c = query_case[0]
    out = outbound(query_case, 'SHELL-DRAFT', '领料单', state='pending')
    material = query_case[4]
    stock = material.stock
    for key, order in [('in_order', w.db.session.get(w.InOrder, 3)), ('out_order', out)]:
        path = '/' + key + '/' + str(order.id)
        detail = workspace(c, path, 'view')
        assert detail.select_one('#wmsDocumentPage')['data-number'] == order.order_no
        form = workspace(c, path+'?mode=edit&order_id=1', 'form')
        assert form.select_one('[name=order_id]')['value'] == str(order.id)
        assert form.select_one('[name=order_no]')['value'] == order.order_no
        view = workspace(c, path, 'view')
        assert view.select_one('#addForm fieldset[disabled] [name=date]')
        assert view.select_one('#addForm #materialTable #materialTableBody')
        assert not view.select_one('#itemTable')
        for section in ('[data-sheet-fields] [name]', '#materialTable thead [data-column-key]'):
            attr = 'name' if 'fields' in section else 'data-column-key'
            keys = [el[attr] for el in form.select(section)]
            assert keys
            assert [el[attr] for el in view.select('#addForm ' + section) if el[attr] in keys] == keys
        assert order.status == 'pending'
    w.db.session.refresh(material)
    assert material.stock == stock
    assert c.get('/in_order/1?mode=edit').status_code == 409
    query_case[1].role = 'sales'
    w.db.session.commit()
    assert c.get('/out_order/'+str(out.id)+'?mode=edit', headers={'Accept':'application/json'}).status_code == 403


def test_purchase_order_mode_and_common_forms(query_case):
    c = query_case[0]
    po = w.PurchaseOrder(order_no='SHELL-PO', date=date.today(), supplier_id=query_case[7].supplier_id,
                         status='pending')
    w.db.session.add(po)
    w.db.session.commit()
    url = '/purchase_order/' + str(po.id)
    assert workspace(c, url, 'view').select_one('#wmsDocumentPage')['data-number'] == po.order_no
    assert workspace(c, url + '?mode=edit', 'form').select_one('[name=order_id]')['value'] == str(po.id)
    for path in ['transfer/add', 'check/add', 'requisition/add', 'adjustment/add', 'bom/add',
                 'sales/quotes/new', 'sales/shipments/new', 'opening_stock/add']:
        workspace(c, '/' + path, 'shared')
    for path in ['after_sale_out/add', 'purchase_request/add', 'sales/add', 'work_order/add',
                 'sales/returns/new', 'other_out_order/add', 'other_in_order/add']:
        workspace(c, '/' + path, 'form')


def test_edit_draft_keeps_id_stock_and_version_guard(query_case):
    client, _, warehouse, _, material = query_case[:5]
    draft = outbound(query_case, 'NAV-SAVE', '领料单', state='pending')
    count, stock = w.OutOrder.query.count(), material.stock
    url = f'/out_order/{draft.id}?mode=edit'
    form = workspace(client, url, 'form')
    revision = form.select_one('meta[name=document-revision]')['content']
    assert revision
    payload = dict(order_id=draft.id, order_no=draft.order_no, warehouse=warehouse.name,
                   warehouse_id=warehouse.id, date=date.today().isoformat(), business_type='领料单',
                   picker='合成领料人', remark='原单编辑测试',
                   items=[dict(code=material.code, material_id=material.id, quantity=2, price=1)])
    headers = {'X-WMS-Document-Revision':revision}
    saved = client.post('/out_order/add', json=payload, headers=headers)
    assert saved.status_code == 200 and saved.json['status'] == 'success', saved.json
    assert saved.json['id'] == draft.id
    w.db.session.expire_all()
    assert w.OutOrder.query.count() == count and draft.status == 'pending'
    assert draft.remark == '原单编辑测试' and draft.items[0].quantity == 2
    assert material.stock == stock
    payload['remark'] = '过期页面修改'
    stale = client.post('/out_order/add', json=payload, headers=headers)
    assert stale.status_code == 409 and stale.json['code'] == 'DOCUMENT_EDIT_CONFLICT', stale.json
    w.db.session.expire_all()
    assert draft.remark == '原单编辑测试' and material.stock == stock


def test_document_lookup_turns_use_the_existing_workspace(query_case):
    from models import Contract
    client, user = query_case[:2]
    contract = Contract(contract_no='ONE-CONTRACT', project_name='合成单页验证')
    w.db.session.add(contract)
    w.db.session.commit()
    headers = {'X-WMS-Sheet': 'a7be9322d551', 'Accept': 'text/html'}
    for path in (
        '/transfer', '/check', '/adjustment', '/opening_stock/list', '/requisition', '/bom',
        '/in_order?type=purchase_in', '/in_order?type=product', '/sales/returns/new?review=1',
        '/out_order?type=requisition', '/out_order?type=purchase_return', '/out_order?type=sale',
        '/other_in_order', '/other_out_order', '/after_sale_out', '/purchase_order', '/purchase_request',
        '/sales', '/sales/quotes', '/sales/shipments', '/sales/outbound', '/sales/outbound_selection',
        '/sales/shipments/kye/booking', '/sales/shipments/kye/track', '/work_order', '/mrp',
        '/subcontract', '/subcontract_issue', '/subcontract_receive', '/subcontract/issue', '/subcontract/receive',
        f'/contract/{contract.id}/project-bom', f'/contract/{contract.id}/project-bom/workbench',
    ):
        response = client.get(path, headers=headers)
        assert response.status_code == 200, path
        doc = BeautifulSoup(response.data, 'html.parser')
        assert not doc.select('#tabWorkspace, #wmsDocumentPage, #wmsDocumentBody, iframe'), path
        assert len(doc.select('#wmsLookupBody')) == 1, path
        assert doc.select_one('#wmsLookupPage')['data-sheet-owner'] == str(user.id)
        assert doc.select_one('#wmsLookupPage')['data-sheet-token'] == headers['X-WMS-Sheet']
        if path.startswith('/in_order'):
            assert doc.select_one('#wmsLookupBody #receiptPreview #receiptSheets')
        for script in doc.select('script'):
            marker = script.previous_sibling
            if script.get('type') == 'application/json':
                assert marker != 'controller:' + headers['X-WMS-Sheet'], path
            if script.find_parent(id='wmsLookupBody') or script.find_previous(id='sheetModules') and not script.find_previous(id='sheetModulesEnd'):
                if script.get('type') != 'application/json':
                    assert isinstance(marker, Comment) and marker == 'controller:' + headers['X-WMS-Sheet'], path


def test_sheet_turn_returns_only_current_authorized_controls(query_case):
    client, user = query_case[:2]
    out = outbound(query_case, 'SHEET-DRAFT', '领料单', state='pending')
    url = f'/out_order/{out.id}'
    headers = {'X-WMS-Sheet': 'b71cd4129320', 'Accept': 'text/html'}
    for mode in ('', '?mode=edit'):
        response = client.get(url + mode, headers=headers)
        assert response.status_code == 200
        doc = BeautifulSoup(response.data, 'html.parser')
        assert doc.select_one('#tabWorkspace, #cbToastStack, script[src*="js/app.js"]') is None
        page = doc.select_one('#wmsDocumentPage')
        assert page['data-sheet-owner'] == str(user.id)
        assert page['data-sheet-token'] == headers['X-WMS-Sheet']
        assert page['data-number'] == out.order_no
        assert doc.select_one('meta[name=document-revision]')['content']
        assert len(doc.select('#wmsDocumentBody')) == 1
        assert doc.select_one('#sheetModulesEnd')
        assert b'<!--controller:b71cd4129320--><script' in response.data
        if mode:
            assert doc.select_one('#addForm [name=order_id]')['value'] == str(out.id)
        else:
            assert doc.select_one('#addForm #materialTable')
    assert out.status == 'pending'
    user.role = 'sales'
    w.db.session.commit()
    denied = client.get(url + '?mode=edit', headers={**headers, 'Accept': 'application/json'})
    assert denied.status_code == 403
    assert b'id="wmsDocumentBody"' not in denied.data


def test_inbound_edit_grid_stays_outside_fields_and_other_toolbar_is_a_sheet_controller(query_case):
    client, _, warehouse, _, material = query_case[:5]
    other_in = w.InOrder(order_no='SHEET-OTHER-IN', status='pending', date=date.today(),
                         business_type='其他入库', warehouse=warehouse.name)
    w.db.session.add(other_in)
    w.db.session.flush()
    w.db.session.add(w.InOrderItem(in_order_id=other_in.id, material_id=material.id,
                                   quantity=1, price=1, amount=1))
    w.db.session.commit()
    other_out = outbound(query_case, 'SHEET-OTHER-OUT', '其他出库', state='pending')
    headers = {'X-WMS-Sheet': 'b71cd4129320', 'Accept': 'text/html'}
    for path, other in [('/in_order/3', False), (f'/in_order/{other_in.id}', True),
                        (f'/out_order/{other_out.id}', True)]:
        response = client.get(path + '?mode=edit', headers=headers)
        assert response.status_code == 200
        page = BeautifulSoup(response.data, 'html.parser')
        fields = page.select_one('#wmsDocumentBody [data-sheet-fields]')
        grid = page.select_one('#wmsDocumentBody #materialTable[data-sheet-lines]')
        assert fields and grid and fields not in grid.parents
        assert grid.find_parent('form')['id'] == 'addForm'
        if other:
            controller, = page.select('script[src^="/static/js/pages/other-order-toolbar.js?"]')
            script = client.get(controller['src'])
            assert script.status_code == 200
            assert "querySelectorAll('.other-order-toolbar [data-action]')" in script.get_data(as_text=True)
            assert isinstance(controller.previous_sibling, Comment)
            assert str(controller.previous_sibling) == 'controller:' + headers['X-WMS-Sheet']


def test_all_movement_types_keep_entry_fields_on_original_url(query_case):
    """Exercise real subtypes including return documents, not only default receipt/issue."""
    client, _, warehouse, _, material = query_case[:5]
    for kind in ('采购入库', '产品入库', '销售退货入库', '其他入库', '领料单', '销售出库', '采购退货出库', '其他出库'):
        if kind.endswith('入库'):
            order = w.InOrder(order_no='SHEET-' + kind, status='completed', date=date.today(),
                              business_type=kind, warehouse=warehouse.name)
            w.db.session.add(order)
            w.db.session.flush()
            w.db.session.add(w.InOrderItem(in_order_id=order.id, material_id=material.id,
                                           quantity=1, price=1, amount=1))
            w.db.session.commit()
            path = '/in_order/'
        else:
            order = outbound(query_case, 'SHEET-' + kind, kind)
            path = '/out_order/'
        view = workspace(client, path + str(order.id), 'view')
        assert view.select_one('#addForm [data-sheet-fields] [name=date]')['value'] == str(order.date)
        assert view.select_one('#addForm [name=business_type]')['value'] == kind
        grid = view.select_one('#addForm #materialTable')
        keys = [th['data-column-key'] for th in grid.select('thead th')]
        assert len(keys) == len(set(keys)) and 'quantity' in keys
        assert grid.select_one('tbody [data-column-key=material_code]').get_text(strip=True) == material.code
        for row in grid.select('tbody tr, tfoot tr'):
            assert [td['data-column-key'] for td in row.select('td')] == keys, kind


def test_movement_old_links_render_the_entry_controls_and_values(query_case):
    import models as m
    client, _, warehouse, _, material = query_case[:5]
    supplier = query_case[7].supplier_id
    order = m.SubcontractOrder(order_no='SHEET-SC', warehouse=warehouse.name, supplier_id=supplier)
    w.db.session.add(order)
    w.db.session.flush()
    for kind, model, line in [('issue', m.SubcontractIssue, m.SubcontractIssueItem),
                               ('receive', m.SubcontractReceive, m.SubcontractReceiveItem)]:
        movement = model(subcontract_order_id=order.id, warehouse=warehouse.name,
                         supplier_id=supplier, **{kind + '_no': 'SHEET-' + kind})
        w.db.session.add(movement)
        w.db.session.flush()
        attrs = {kind + '_id': movement.id}
        if kind == 'receive':
            attrs.update(price=12.34, amount=61.70, scrap_quantity=1)
        w.db.session.add(line(material_id=material.id, unit_id=material.unit_id, quantity=5,
                              remark='合成委外行', **attrs))
        w.db.session.commit()
        path = '/subcontract_' + kind
        new = workspace(client, path + '?mode=new', 'subcontract-new')
        view = workspace(client, f'{path}/{movement.id}?full=1', 'view')
        def names(doc):
            return [n['name'] for n in doc.select('#addForm [name]') if n['name'] != 'price']
        assert names(new) and names(new) == names(view)
        assert view.select_one('#addForm fieldset[disabled] #itemTableBody')
        assert float(view.select_one('#itemTableBody [name=quantity]')['value']) == 5
        assert view.select_one('#itemTableBody [name=item_remark]')['value'] == '合成委外行'
        if kind == 'receive':
            assert float(view.select_one('#itemTableBody [name=scrap_quantity]')['value']) == 1
            if not w.price_dimension_enabled():
                assert not view.select_one('#addForm [name=price]')
                assert '12.34' not in view.select_one('#addForm').get_text()


def test_purchase_sales_and_production_use_the_same_form(query_case):
    import models as m
    client, _, warehouse, receipt, material = query_case[:5]
    supplier = query_case[7].supplier_id
    customer = m.Customer(name='单据表单测试客户', code='SHEET-C')
    w.db.session.add(customer)
    w.db.session.flush()
    for key, order, form_id, item, attrs in (
        ('purchase_order', m.PurchaseOrder(order_no='SHEET-PO', supplier_id=supplier),
         'purchaseOrderForm', m.PurchaseOrderItem, {}),
        ('purchase_request', m.PurchaseRequest(request_no='SHEET-REQ'),
         'addForm', m.PurchaseRequestItem, dict(material_code=material.code, material_name=material.name)),
        ('after_sale_out', m.AfterSaleOutOrder(order_no='SHEET-AF', warehouse=warehouse.name, customer_id=customer.id),
         'addForm', m.AfterSaleOutOrderItem, dict(price=3, amount=6)),
        ('sales', m.SalesOrder(order_no='SHEET-SO', customer_id=customer.id, warehouse=warehouse.name,
                               warehouse_id=warehouse.id), 'addForm', m.SalesOrderItem, {}),
        ('work_order', m.WorkOrder(work_order_no='SHEET-WO', material_id=material.id, planned_quantity=3,
                                   issue_warehouse_id=warehouse.id, receipt_warehouse_id=receipt.id),
         'workOrderForm', None, {}),
        ('subcontract', m.SubcontractOrder(order_no='SHEET-SCO', supplier_id=supplier, warehouse=warehouse.name),
         'addForm', None, {}),
    ):
        w.db.session.add(order)
        w.db.session.flush()
        if item:
            field = {'sales':'sales_order', 'after_sale_out':'after_sale_out_order'}.get(key, key)
            attrs[field + '_id'] = order.id
            w.db.session.add(item(material_id=material.id, quantity=2, **attrs))
        w.db.session.commit()
        url = f'/{key}/{order.id}'
        layout = 'shared' if key == 'work_order' else 'view'
        new = workspace(client, '/' + key + ('?mode=new' if key == 'subcontract' else '/add'),
                        'subcontract-new' if key == 'subcontract' else 'form')
        read = workspace(client, url, layout)
        edit = workspace(client, url + '?mode=edit', layout if key in ('work_order', 'subcontract') else 'form')
        fields = []
        for doc in (new, read, edit):
            form = doc.select_one(f'#{form_id}[data-sheet-form]')
            assert form, key
            names = [n['name'] for n in form.select('[data-sheet-fields] [name]')]
            assert names, key
            fields.append(names)
            if item:
                assert form.select_one('#materialTable thead [data-column-key=quantity]')
        assert fields[0] == fields[1] == fields[2], key
        if item:
            grid = read.select_one('#materialTable')
            assert grid.select_one('tbody [data-column-key=quantity]'), key
            assert len(grid.select('thead th')) == len(grid.select('tbody tr:first-child td')), key


def test_compatibility_views_render_the_same_business_form_block():
    # An inherited file name or shared DOM id alone is not a unified form.
    from pathlib import Path
    from jinja2 import Environment, nodes

    templates = Path(__file__).resolve().parents[1] / 'app/templates'
    env = Environment(extensions=['jinja2.ext.do', 'jinja2.ext.loopcontrols'])
    subjects = [
        ('in_order_detail', 'in_order_add', 'document_form'),
        ('out_order_detail', 'out_order_add', 'document_form'),
        ('purchase_order_detail', 'purchase_order_add', 'document_form'),
        ('purchase_request_detail', 'purchase_request_add', 'document_form'),
        ('sales_order_detail', 'sales_order_add', 'document_form'),
        ('sales_order_edit', 'sales_order_add', 'document_form'),
        ('after_sale_out_detail', 'after_sale_out_add', 'document_form'),
        ('sales_return_entry', 'in_order_add', 'document_form'),
        ('work_order_detail', 'work_order_add', 'work_order_form'),
        ('opening_stock_read', 'opening_stock', 'opening_form'),
    ]
    for wrapper, source, form in subjects:
        derived = env.parse((templates/f'{wrapper}.html').read_text(encoding='utf-8'))
        ancestor = env.parse((templates/f'{source}.html').read_text(encoding='utf-8'))
        assert any(isinstance(n.template, nodes.Const) and n.template.value == f'{source}.html'
                   for n in derived.find_all(nodes.Extends)), wrapper
        assert any(n.name == form for n in ancestor.find_all(nodes.Block)), source
        assert not any(n.name == form for n in derived.find_all(nodes.Block)), wrapper
        content = next(n for n in derived.find_all(nodes.Block) if n.name == 'content')
        assert any(isinstance(n.node, nodes.Getattr) and n.node.attr == form and
                   isinstance(n.node.node, nodes.Name) and n.node.node.name == 'self'
                   for n in content.find_all(nodes.Call)), wrapper


def test_legacy_and_conditional_toolbar_ownership(query_case):
    client = query_case[0]
    for url in ['/inventory_check', '/inventory_check/add',
                '/production_requisition', '/production_requisition/add']:
        workspace(client, url + '?embedded=1', 'shared')
    for url in ['/subcontract', '/subcontract_issue', '/subcontract/issue',
                '/subcontract_receive', '/subcontract/receive']:
        workspace(client, url + '?mode=new&embedded=1', 'subcontract-new')
    workspace(client, '/sales/returns/new?embedded=1', 'form')
    review = client.get('/sales/returns/new?review=1&embedded=1')
    assert review.status_code == 200
    doc = BeautifulSoup(review.data, 'html.parser')
    assert '待核对的历史退货' in doc.h2.get_text()
    assert not doc.select('#wmsDocumentPage, #wmsDocumentBody, [data-doc-submit]')

    reader = w.User(username='toolbar_reader', role='finance', password_hash='unused', must_change_password=False)
    w.db.session.add(reader)
    w.db.session.flush()
    finance = w.app.test_client()
    with finance.session_transaction() as session:
        session['_user_id'] = str(reader.id)
        session['_fresh'] = True
    for url in ['/opening_stock', '/opening_stock/list']:
        response = finance.get(url + '?embedded=1')
        assert response.status_code == 200
        page = BeautifulSoup(response.data, 'html.parser')
        assert page.select_one('form [name=warehouse_id]')
        assert not page.select('#wmsDocumentPage, #wmsDocumentBody')
