"""Keep the inventory pages, embedded action bar and server permissions aligned."""

import app as w
import pytest

from tests.test_menu_document_regressions import menu_documents, soup


ROLES = ('admin', 'warehouse', 'purchase', 'sales', 'finance', 'viewer', 'production', 'manager', 'user')
XHR = {'X-Requested-With': 'XMLHttpRequest'}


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
    can_write = role in ('admin', 'production')

    requisitions = soup(client.get('/requisition?embedded=1'))
    assert ('wms-read-only-actionbar' in requisitions.body['class']) == (not can_write)
    assert bool(requisitions.select_one('a[href="/requisition/add"]')) == can_write
    assert bool(requisitions.select_one('#openBomRequisition')) == can_write

    subcontract = soup(client.get('/subcontract?embedded=1'))
    assert ('wms-read-only-actionbar' in subcontract.body['class']) == (not can_write)
    assert bool(subcontract.select_one('button[data-bs-target="#addModal"]')) == can_write
    assert bool(subcontract.select_one('#subcontractImportFileButton')) == can_write
    assert subcontract.select_one('a[href^="/subcontract/export?"]')
    for path in ('/subcontract/issue', '/subcontract/receive'):
        page = soup(client.get(path + '?embedded=1'))
        assert ('wms-read-only-actionbar' in page.body['class']) == (not can_write)

    for path, model in (('/requisition/add', w.ProductionRequisition), ('/subcontract/add', w.SubcontractOrder)):
        response = client.post(path, data={'warehouse_id': ids['warehouses'][0]}, headers=XHR)
        assert response.status_code == (200 if can_write else 403)
        if can_write:
            assert response.json['status'] == 'success'
        with w.app.app_context():
            assert model.query.count() == int(can_write)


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
