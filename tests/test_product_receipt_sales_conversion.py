"""Finished goods convert to a linked sales draft without changing stock."""
from datetime import date

import pytest
import app as w

from tests.test_document_edit_conflicts import revision
from tests.test_web_document_idempotency import receipt_case


@pytest.fixture
def product_sale_case(receipt_case):
    return _make_product_sale(receipt_case, grouped=False)


def _make_product_sale(receipt_case, *, grouped):
    """Keep the 3-unit workflow distinct from two individually identified cabinets."""
    client, payload = receipt_case
    with w.app.app_context():
        # This fixture asserts monetary amounts and price-column layout.
        w.set_system_setting('price_dimension_enabled', '1')
        customer = w.Customer(code='FG-C', name='成品客户')
        second = w.Warehouse(code='FG-B', name='成品二仓', status='active')
        other = w.User(username='second-product-operator', role='admin', password_hash='unused', must_change_password=False)
        w.db.session.add_all([customer, second, other]); w.db.session.commit()
        customer_id, second_id, other_id = customer.id, second.id, other.id
    payload.update(customer_id=customer_id, warehouse_id=second_id, contract_no='FG-HT', project_name='成品工程')
    payload['items'] = [dict(code='RETRY', quantity=1, price=5, box_no='001-A', remark='箱一'),
                        dict(code='RETRY', quantity=2 if grouped else 1, price=8 if grouped else 16,
                             box_no='' if grouped else '002-B', remark='箱二', contract_no='行合同', project_name='行工程')]
    saved = client.post('/in_order/add', json=payload)
    assert saved.status_code == 200, saved.json
    source_id = saved.json['id']
    with w.app.app_context():
        source = w.db.session.get(w.InOrder, source_id)
        source.location = '成品区'
        material = w.Material.query.one()
        material.stock = 8
        first = w.Warehouse.query.filter_by(code='RETRY').one()
        w.db.session.add_all([w.LocationInventory(material_id=material.id, warehouse_id=first.id, location='', quantity=8),
                             w.StockTransaction(material_id=material.id, warehouse_id=first.id,
                                                transaction_type='in', quantity=8, location='', reference_type='opening_stock')])
        w.db.session.commit()
    completed = client.post(f'/in_order/{source_id}/complete',
                            headers={'X-WMS-Document-Revision':revision(client,f'/in_order/{source_id}')})
    assert completed.status_code == 200, completed.json
    return client, source_id, other_id


def convert(client, source_id):
    return client.post(f'/in_order/{source_id}/convert_to_out_order',
                       headers={'X-WMS-Document-Revision': revision(client, f'/in_order/{source_id}')})


def stocks():
    return (w.Material.query.one().stock,
            sorted((row.warehouse_id, row.location, row.quantity) for row in w.LocationInventory.query.all()),
            w.StockTransaction.query.count())


def test_sales_draft_keeps_customer_contract_rows_and_both_warehouse_balances(product_sale_case):
    client, source_id, _ = product_sale_case
    with w.app.app_context(): before = stocks()
    response = convert(client, source_id)
    assert response.status_code == 200, response.json
    with w.app.app_context():
        target = w.db.session.get(w.OutOrder, response.json['out_order_id'])
        assert target.business_type == '销售出库' and target.order_no.startswith('SO')
        assert target.status == 'pending' and target.customer == '成品客户'
        assert target.warehouse == '成品二仓' and target.location == '成品区'
        assert (target.contract_no, target.project_name, target.total_amount) == ('FG-HT', '成品工程', 21)
        assert [(i.quantity, i.price, i.amount, i.remark) for i in target.items] == [(1, 5, 5, '箱一'), (1, 16, 16, '箱二')]
        assert [(i.contract_no, i.project_name) for i in target.items] == [('FG-HT', '成品工程'), ('行合同', '行工程')]
        assert all(i.source_in_order_item_id is None for i in target.items), 'do not misuse purchase-return source fields'
        links = w.DocumentPushLine.query.filter_by(source_document_type='product_in_order', source_document_id=source_id).all()
        assert len(links) == 2 and {x.target_document_type for x in links} == {'sales_out'}
        source_boxes = {i.id:i.box_no for i in w.db.session.get(w.InOrder,source_id).items}
        assert [source_boxes[x.source_item_id] for x in links] == ['001-A','002-B']
        assert {x.target_item_id for x in links} == {i.id for i in target.items}
        assert stocks() == before
        with w.app.test_request_context():
            history = w._in_order_push_history(w.db.session.get(w.InOrder,source_id))
        assert len(history) == 1 and history[0]['target_label'] == '销售出库单'
        assert history[0]['url'] == f'/out_order/{target.id}'


def test_two_operators_and_retry_open_the_same_active_sales_draft(product_sale_case):
    client, source_id, other_id = product_sale_case
    first = convert(client, source_id)
    assert first.status_code == 200, first.json
    second_client = w.app.test_client()
    with second_client.session_transaction() as session:
        session['_user_id'] = str(other_id); session['_fresh'] = True
    second = convert(second_client, source_id)
    retry = convert(client, source_id)
    assert second.status_code == retry.status_code == 200
    assert second.json['out_order_id'] == retry.json['out_order_id'] == first.json['out_order_id']
    with w.app.app_context():
        assert w.OutOrder.query.count() == 1 and w.DocumentPushLine.query.count() == 2
        assert w.OutOrder.query.one().operator_id != other_id


def test_legacy_product_copy_entry_uses_the_same_sales_target(product_sale_case):
    client,source_id,_ = product_sale_case
    copied = client.post(f'/in_order/{source_id}/copy_to_out',
                         headers={'X-WMS-Document-Revision':revision(client,f'/in_order/{source_id}')})
    assert copied.status_code == 200, copied.json
    replay = convert(client,source_id)
    assert replay.status_code == 200 and replay.json['out_order_id'] == copied.json['out_order_id']
    with w.app.app_context():
        assert w.OutOrder.query.one().business_type == '销售出库'
        assert w.DocumentPushLine.query.count() == 2


def test_conversion_failure_rolls_back_target_links_and_all_stock(product_sale_case, monkeypatch):
    client,source_id,_ = product_sale_case
    real_flush = w.db.session.flush
    def fail_after_line_allocation(*args, **kwargs):
        if any(isinstance(value,w.DocumentPushLine) for value in w.db.session.new):
            raise RuntimeError('synthetic allocation flush failure')
        return real_flush(*args, **kwargs)
    with w.app.app_context(): before = stocks()
    monkeypatch.setattr(w.db.session,'flush',fail_after_line_allocation)
    result = convert(client,source_id)
    assert result.status_code == 400 and result.json['status'] == 'error'
    with w.app.app_context():
        assert w.OutOrder.query.count() == 0 and w.DocumentPushLine.query.count() == 0
        assert stocks() == before


def test_active_sales_draft_blocks_source_revert_and_delete_releases_links(product_sale_case):
    client, source_id, _ = product_sale_case
    created = convert(client, source_id)
    assert created.status_code == 200, created.json
    result = client.post(f'/in_order/{source_id}/revert',
                         headers={'X-WMS-Document-Revision':revision(client,f'/in_order/{source_id}')})
    assert result.status_code == 409 and '下推' in result.json['msg']
    target_id = created.json['out_order_id']
    deleted = client.post(f'/out_order/{target_id}/delete',
                          headers={'X-WMS-Document-Revision':revision(client,f'/out_order/{target_id}')})
    assert deleted.status_code == 200, deleted.json
    with w.app.app_context():
        assert not w._source_has_active_push(source_id)
        assert {x.status for x in w.DocumentPushLine.query.all()} == {'released'}
    repeated = convert(client, source_id)
    assert repeated.status_code == 200, repeated.json
    with w.app.app_context():
        assert w.OutOrder.query.count() == 1
        assert w.DocumentPushLine.query.filter_by(status='active').count() == 2


@pytest.mark.parametrize('change,expected', [('customer','客户'),('status','已完成'),('business','产品入库'),('empty','明细'),('warehouse','仓库')])
def test_invalid_source_does_not_create_a_draft_or_change_stock(product_sale_case, change, expected):
    client, source_id, _ = product_sale_case
    with w.app.app_context():
        source = w.db.session.get(w.InOrder,source_id)
        if change == 'customer': source.customer_id = None
        elif change == 'status': source.status = 'pending'
        elif change == 'business': source.business_type = '采购入库'
        elif change == 'warehouse': source.warehouse = '不存在的历史仓'
        else:
            for item in list(source.items): w.db.session.delete(item)
        w.db.session.commit(); before = stocks()
    result = convert(client,source_id)
    assert result.status_code == 400, result.json
    assert expected in result.json['msg']
    with w.app.app_context():
        assert w.OutOrder.query.count() == 0 and w.DocumentPushLine.query.count() == 0
        assert stocks() == before


def test_legacy_blank_warehouse_uses_existing_default_without_changing_stock(product_sale_case):
    client,source_id,_ = product_sale_case
    with w.app.app_context():
        w.db.session.get(w.InOrder,source_id).warehouse = ''
        w.db.session.commit(); before = stocks()
    result = convert(client,source_id)
    assert result.status_code == 200, result.json
    with w.app.app_context():
        assert w.OutOrder.query.one().warehouse == '重试仓'
        assert stocks() == before


def test_product_detail_uses_sales_confirmation_and_destination(product_sale_case):
    client,source_id,_ = product_sale_case
    html = client.get(f'/in_order/{source_id}').text
    assert '转为销售出库单' in html and '销售出库草稿' in html
    assert '转为领料单' not in html and '领料单审核' not in html


def test_direct_sales_draft_can_be_manually_completed_in_its_source_warehouse(product_sale_case):
    client,source_id,_ = product_sale_case
    created = convert(client,source_id)
    assert created.status_code == 200, created.json
    target_id = created.json['out_order_id']
    completed = client.post(f'/out_order/{target_id}/complete',
                            headers={'X-WMS-Document-Revision':revision(client,f'/out_order/{target_id}')})
    assert completed.status_code == 200, completed.json
    with w.app.app_context():
        assert w.db.session.get(w.OutOrder,target_id).status == 'completed'
        assert w.Material.query.one().stock == 8
        first = w.Warehouse.query.filter_by(code='RETRY').one()
        second = w.Warehouse.query.filter_by(code='FG-B').one()
        assert sum(x.quantity for x in w.LocationInventory.query.filter_by(warehouse_id=first.id)) == 8
        assert sum(x.quantity for x in w.LocationInventory.query.filter_by(warehouse_id=second.id)) == 0
        assert sum(x.quantity for x in w.StockTransaction.query.all()) == 8


@pytest.fixture
def work_order_sales_receipt(receipt_case):
    client, receipt_id, _ = _make_product_sale(receipt_case, grouped=True)
    with w.app.app_context():
        receipt = w.db.session.get(w.InOrder, receipt_id)
        material = w.Material.query.one()
        warehouse = w.Warehouse.query.filter_by(code='FG-B').one()
        sale = w.SalesOrder(order_no='FG-ORDER', date=date.today(), customer_id=receipt.customer_id,
                            warehouse=warehouse.name, warehouse_id=warehouse.id,
                            status='confirmed', shipment_status='pending')
        w.db.session.add(sale)
        w.db.session.flush()
        # Same code for two projects. Only the explicitly linked line may be prefilled.
        first = w.SalesOrderItem(sales_order_id=sale.id, material_id=material.id, quantity=5, price=5,
                                 project_name='另一个工程')
        line = w.SalesOrderItem(sales_order_id=sale.id, material_id=material.id, quantity=5, price=8,
                                project_name='成品工程')
        w.db.session.add_all([first, line])
        w.db.session.flush()
        work = w.WorkOrder(work_order_no='FG-WO', source_type='sales_order', source_sales_order_id=sale.id,
                           source_sales_order_item_id=line.id, material_id=material.id, planned_quantity=5,
                           completed_quantity=3, status='in_progress',
                           issue_warehouse_id=warehouse.id, receipt_warehouse_id=warehouse.id)
        w.db.session.add(work)
        w.db.session.flush()
        receipt.source_work_order_id = work.id
        receipt.work_order_in_kind = 'finished_goods'
        receipt.customer_id = None
        order_id, line_id, first_id = sale.id, line.id, first.id
        w.db.session.commit()
    return client, receipt_id, order_id, line_id, first_id


def test_work_order_receipt_sales_url(work_order_sales_receipt):
    client, receipt_id, order_id, line_id, first_id = work_order_sales_receipt
    with w.app.app_context():
        before = stocks()

    result = convert(client, receipt_id)
    assert result.status_code == 200 and result.json.get('redirect_url'), result.json
    redirect_url = result.json['redirect_url']
    for route in ('copy_to_out', 'convert_to_out_order'):
        replay = client.post(f'/in_order/{receipt_id}/{route}', headers={
            'X-WMS-Document-Revision': revision(client, f'/in_order/{receipt_id}'),
        })
        assert replay.json.get('redirect_url') == redirect_url
    assert '到原销售订单发货' in client.get(f'/in_order/{receipt_id}').text
    from bs4 import BeautifulSoup
    response = client.get(redirect_url)
    page = BeautifulSoup(response.text, 'html.parser')
    assert page.select_one(f'[data-item-id="{line_id}"]').get('value') == '3.0'
    assert page.select_one(f'[data-item-id="{first_id}"]').get('value') is None
    from services.document_result_links import _result_marker
    with w.app.app_context():
        receipt = w.db.session.get(w.InOrder, receipt_id)
        marker = _result_marker(['InOrder', receipt_id, receipt.order_no, receipt.created_at.isoformat()])
    link = page.select_one(f'a[data-document-origin][href="/in_order/{receipt_id}?from_result={marker}"]')
    assert link is not None and client.get(link['href']).status_code == 200
    assert client.get(link['href'] + '0').status_code == 409
    with w.app.app_context():
        assert w.OutOrder.query.count() == 0 and stocks() == before
    draft = client.post(f'/sales/{order_id}/create_outbound', json={'items': [{'item_id': line_id, 'quantity': 3}]},
                        headers={'X-WMS-Document-Revision': revision(client, f'/sales/{order_id}')})
    assert draft.status_code == 200, draft.json
    target_id = draft.json['id']
    assert convert(client, receipt_id).json['redirect_url'] == f'/out_order/{target_id}'
    finished = client.post(f'/out_order/{target_id}/complete', headers={
        'X-WMS-Document-Revision': revision(client, f'/out_order/{target_id}'),
    })
    assert finished.status_code == 200, finished.json
    with w.app.app_context():
        assert w.db.session.get(w.OutOrder, target_id).items[0].project_name == '成品工程'
        assert w.db.session.get(w.SalesOrderItem, line_id).shipped_quantity == 3
        assert w.db.session.get(w.SalesOrderItem, first_id).shipped_quantity == 0
        assert w.Material.query.one().stock == 8


def test_resolve_work_order_receipt_sales_line(work_order_sales_receipt):
    client, receipt_id, _, _, _ = work_order_sales_receipt
    with w.app.app_context():
        receipt = w.db.session.get(w.InOrder, receipt_id)
        receipt.source_work_order.source_type = 'mrp'
        receipt.source_work_order.source_sales_order_id = None
        receipt.source_work_order.source_sales_order_item_id = None
        w.db.session.commit()
        before = stocks()
    response = convert(client, receipt_id)
    assert response.status_code == 409 and '来源待核对' in response.json['msg']
    with w.app.app_context():
        assert w.OutOrder.query.count() == 0 and stocks() == before


@pytest.fixture
def legacy_work_order_shipment(work_order_sales_receipt):
    client, receipt_id, order_id, line_id, _ = work_order_sales_receipt
    with w.app.app_context():
        receipt = w.db.session.get(w.InOrder, receipt_id)
        item = receipt.items[0]
        legacy = w.OutOrder(order_no='FG-LEGACY', business_type='销售出库', status='pending',
                            date=date.today(), warehouse=receipt.warehouse, location=receipt.location)
        w.db.session.add(legacy)
        w.db.session.flush()
        legacy_row = w.OutOrderItem(out_order_id=legacy.id, material_id=item.material_id, quantity=item.quantity,
                                    price=0, amount=0)
        w.db.session.add(legacy_row)
        w.db.session.flush()
        w.db.session.add(w.DocumentPushLine(source_document_type='product_in_order', source_document_id=receipt_id,
            source_document_no=receipt.order_no, source_item_id=item.id, target_document_type='sales_out',
            target_document_id=legacy.id, target_document_no=legacy.order_no, target_item_id=legacy_row.id,
            pushed_quantity=item.quantity, request_id='legacy-work-order', created_by=w.User.query.first().id))
        legacy_id = legacy.id
        w.db.session.commit()
        before = stocks()
    return client, legacy_id, order_id, line_id, before


def test_check_work_order_receipt_outbound(legacy_work_order_shipment):
    client, legacy_id, _, _, before = legacy_work_order_shipment
    blocked = client.post(f'/out_order/{legacy_id}/complete', headers={
        'X-WMS-Document-Revision': revision(client, f'/out_order/{legacy_id}'),
    })
    assert blocked.status_code == 400 and '销售来源行' in blocked.json['msg'], blocked.json
    with w.app.app_context():
        assert stocks() == before and w.db.session.get(w.OutOrder, legacy_id).status == 'pending'


def test_find_unreconciled_work_order_shipment(legacy_work_order_shipment):
    client, legacy_id, order_id, line_id, before = legacy_work_order_shipment
    with w.app.app_context():
        w.db.session.get(w.OutOrder, legacy_id).status = 'completed'
        w.db.session.commit()
    draft = client.post(f'/sales/{order_id}/create_outbound', json={'items': [{'item_id': line_id, 'quantity': 1}]},
                        headers={'X-WMS-Document-Revision': revision(client, f'/sales/{order_id}')})
    assert draft.status_code == 200, draft.json
    draft_id = draft.json['id']
    blocked = client.post(f'/out_order/{draft_id}/complete', headers={
        'X-WMS-Document-Revision': revision(client, f'/out_order/{draft_id}'),
    })
    assert blocked.status_code == 400 and 'FG-LEGACY' in blocked.json['msg'], blocked.json
    with w.app.app_context():
        assert stocks() == before and w.db.session.get(w.SalesOrderItem, line_id).shipped_quantity == 0
