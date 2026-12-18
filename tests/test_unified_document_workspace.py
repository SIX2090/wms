from datetime import date
from bs4 import BeautifulSoup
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
        assert workspace(c, path, 'view').select_one('#itemTable')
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
            assert doc.select_one('#itemTable')
    assert out.status == 'pending'
    user.role = 'sales'
    w.db.session.commit()
    denied = client.get(url + '?mode=edit', headers={**headers, 'Accept': 'application/json'})
    assert denied.status_code == 403
    assert b'id="wmsDocumentBody"' not in denied.data
