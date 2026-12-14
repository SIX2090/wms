"""Keep the inventory pages, embedded action bar and server permissions aligned."""

import app as w
import pytest

from tests.test_menu_document_regressions import menu_documents, soup


ROLES = ('admin', 'warehouse', 'purchase', 'sales', 'finance', 'viewer', 'production', 'manager', 'user')
XHR = {'X-Requested-With': 'XMLHttpRequest'}


@pytest.mark.parametrize('role', ROLES)
def test_transfer_list_actions_and_draft_titles_match_the_reader(menu_documents, role):
    clients, ids = menu_documents
    client = clients(role)
    maintains_stock = role in ('admin', 'warehouse')
    manages_execution = role in ('admin', 'production', 'warehouse')
    with w.app.app_context():
        source, destination = [w.db.session.get(w.Warehouse, i).name for i in ids['warehouses']]
        draft, completed = [
            w.TransferOrder(transfer_no='AUDIT-TF-' + status, status=status,
                            from_warehouse=source, to_warehouse=destination,
                            from_location='', to_location='')
            for status in ('pending', 'completed')
        ]
        check = w.InventoryCheck(check_no='AUDIT-CHECK', warehouse=source)
        issue = w.ProductionRequisition(req_no='AUDIT-REQ', warehouse=source)
        after_sale = w.AfterSaleOutOrder(order_no='AUDIT-ASO', warehouse=source)
        w.db.session.add_all([draft, completed, check, issue, after_sale])
        w.db.session.commit()
        draft_id, completed_id, check_id, issue_id = draft.id, completed.id, check.id, issue.id
        after_sale_id = after_sale.id

    listing = soup(client.get('/transfer?embedded=1'))
    assert ('wms-read-only-actionbar' in listing.body['class']) == (not maintains_stock)
    for record_id, pending in [(draft_id, True), (completed_id, False)]:
        link = listing.select_one(f'a.btn[href="/transfer/{record_id}"]')
        row = link.find_parent('tr')
        assert link['title'] == ('编辑' if pending and maintains_stock else '查看')
        assert bool(row.select_one('.copyBtn')) == maintains_stock
        assert bool(row.select_one('.revertBtn')) == (not pending and maintains_stock)
        assert bool(row.select_one('.delBtn')) == (pending and maintains_stock)
    for path, name, writer in [(f'/transfer/{draft_id}', '库存调拨单', maintains_stock),
                               (f'/check/{check_id}', '库存盘点单', maintains_stock),
                               (f'/requisition/{issue_id}', '工单领料单', manages_execution)]:
        detail = soup(client.get(path + '?embedded=1'))
        expected = ('编辑' if writer else '查看') + name
        assert expected in detail.title.get_text()
        assert expected in detail.select_one('.doc-header').get_text(strip=True)
    after_sale_form = soup(client.get(f'/after_sale_out/{after_sale_id}/edit?embedded=1'))
    assert ('编辑售后出库单' if maintains_stock else '查看售后出库单') in after_sale_form.title.get_text()
    assert after_sale_form.select_one('#afterSaleOutFields').has_attr('disabled') == (not maintains_stock)
    assert bool(after_sale_form.select_one('[data-wms-save-complete]')) == maintains_stock


@pytest.mark.parametrize('role', ROLES)
def test_inbound_list_and_details_show_only_authorized_actions(menu_documents, role):
    clients, ids = menu_documents
    client = clients(role)
    warehouse_id = ids['warehouses'][0]
    order_id = ids['in_order']['产品入库'][0]
    detail_url = f'/in_order/{order_id}'
    can_maintain = role in ('admin', 'warehouse')
    can_view_detail = can_maintain or role in ('finance', 'purchase', 'production', 'sales')
    can_export = can_maintain or role in ('finance', 'purchase')

    listing = soup(client.get('/in_order', query_string={
        'type': 'product_in', 'warehouse_id': warehouse_id, 'status': 'pending', 'embedded': '1',
    }))
    row = listing.select_one('#inOrderTable tbody tr')
    assert 'MENU-in_order-1-0' in row.select_one('[data-column-key="order_no"]').get_text(strip=True)
    assert bool(row.select_one(f'[data-column-key="order_no"] a[href^="{detail_url}"]')) == can_view_detail
    assert bool(row.select_one('[title="查看详情"]')) == can_view_detail
    assert bool(row.select_one('[data-wms-document-print]')) == can_view_detail
    assert bool(row.select_one('[title="编辑"]')) == can_maintain
    assert bool(listing.select_one('a[href^="/in_order/export?"]')) == can_export
    assert bool(listing.select_one('.page-header [title="新增产品入库单"]')) == can_maintain

    response = client.get(detail_url + '?embedded=1', headers=XHR)
    if can_view_detail:
        detail = soup(response)
        classes = detail.body['class']
        assert ('wms-read-only-actionbar' in classes) == (not can_maintain)
        assert ('wms-no-export-actionbar' in classes) == (not can_export)
        assert detail.select_one('[data-wms-document-print]')
    else:
        assert response.status_code == 403
        assert client.get(detail_url + '/print_options', headers=XHR).status_code == 403
    assert client.get('/in_order/export', query_string={'warehouse_id': warehouse_id}, headers=XHR).status_code == (200 if can_export else 403)

    if not can_maintain:
        with w.app.app_context():
            before = w.InOrder.query.count()
        assert client.post('/in_order/add', json={'business_type': '产品入库'}).status_code == 403
        assert client.post('/in_order/batch_delete', json={'ids': [order_id]}).status_code == 403
        with w.app.app_context():
            assert w.InOrder.query.count() == before
            assert w.db.session.get(w.InOrder, order_id).status == 'pending'


@pytest.mark.parametrize('role', ['admin', 'production', 'warehouse', 'finance'])
def test_work_order_and_subcontract_entry_actions_follow_production_write_access(menu_documents, role):
    clients, ids = menu_documents
    client = clients(role)
    can_manage_subcontract_header = role in ('admin', 'production')
    can_execute = role in ('admin', 'production', 'warehouse')

    requisitions = soup(client.get('/requisition?embedded=1'))
    assert ('wms-read-only-actionbar' in requisitions.body['class']) == (not can_execute)
    assert bool(requisitions.select_one('a[href="/requisition/add"]')) == can_execute
    assert bool(requisitions.select_one('#openBomRequisition')) == can_execute

    subcontract = soup(client.get('/subcontract?embedded=1'))
    assert ('wms-read-only-actionbar' in subcontract.body['class']) == (not can_manage_subcontract_header)
    assert bool(subcontract.select_one('button[data-bs-target="#addModal"]')) == can_manage_subcontract_header
    assert bool(subcontract.select_one('#subcontractImportFileButton')) == can_manage_subcontract_header
    assert subcontract.select_one('a[href^="/subcontract/export?"]')
    for path in ('/subcontract/issue', '/subcontract/receive'):
        page = soup(client.get(path + '?embedded=1'))
        assert ('wms-read-only-actionbar' in page.body['class']) == (not can_execute)

    for path, model, expected_write in (
        ('/requisition/add', w.ProductionRequisition, can_execute),
        ('/subcontract/add', w.SubcontractOrder, can_manage_subcontract_header),
    ):
        response = client.post(path, data={'warehouse_id': ids['warehouses'][0]}, headers=XHR)
        assert response.status_code == (200 if expected_write else 403)
        if expected_write:
            assert response.json['status'] == 'success'
        with w.app.app_context():
            assert model.query.count() == int(expected_write)


@pytest.mark.parametrize('role', ['admin', 'warehouse', 'production', 'finance', 'purchase', 'sales'])
def test_outbound_action_bar_preserves_production_draft_only(menu_documents, role):
    clients, ids = menu_documents
    client = clients(role)
    can_manage = role in ('admin', 'warehouse')
    for business in ('领料单', '其他出库'):
        detail = soup(client.get(f'/out_order/{ids["out_order"][business][0]}?embedded=1'))
        classes = detail.body['class']
        draft_only = role == 'production' and business == '领料单'
        assert ('wms-create-only-actionbar' in classes) == draft_only
        assert ('wms-read-only-actionbar' in classes) == (not can_manage and not draft_only)
        assert ('wms-no-export-actionbar' in classes) == (role == 'production')
        assert detail.select_one('[data-wms-document-print]')


def test_after_sale_embedded_form_keeps_the_list_return_button(menu_documents):
    clients, _ = menu_documents
    client = clients('warehouse')
    form = soup(client.get('/after_sale_out/add?embedded=1'))
    link = form.select_one('.page-header .wms-entry-secondary-actions a[data-wms-back]')
    assert link and '返回列表' in link.get_text(strip=True)
    listing = soup(client.get(link['href']))
    assert '售后出库管理' in listing.title.get_text()
