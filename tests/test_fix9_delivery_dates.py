"""多交期销售单经排产进入 MRP，保留来源行、仓库与手工改期意图。"""
from datetime import date, timedelta

from bs4 import BeautifulSoup
import pytest

import app as w
from tests.test_manufacturing_vouchers_s2 import _masters
from tests.test_project_equipment_http import _post, engineering_case, receipt_case


def _day(n):
    return date.today() + timedelta(days=n)


def _create_sale(client, keys, offsets=(3, 4, 5), header=8):
    _, customer, wh, _ = keys
    vendor, mid, boms, _, _ = _masters(keys)
    order = _post(client, '/sales/add', dict(
        customer_id=customer, warehouse_id=wh, delivery_date=str(_day(header)) if header else None,
        items=[dict(code='S2-FG', quantity=q, delivery_date=str(_day(n)) if n else None, price=7)
               for q, n in zip((30, 20, 50), offsets)]), 'sale')['id']
    _post(client, f'/sales/{order}/confirm', {}, 'confirm')
    with w.app.app_context():
        rows = sorted(w.db.session.get(w.SalesOrder, order).items, key=lambda x: x.id)
        payload = dict(issue_warehouse_id=wh, receipt_warehouse_id=wh, items=[
            dict(sales_order_item_id=row.id, quantity=row.quantity, bom_id=boms['FG']) for row in rows])
    return order, payload, mid['A'], vendor


@pytest.mark.parametrize('mode', ['omitted', 'clear', 'override'])
def test_sales_work_orders_keep_due_dates_in_mrp(engineering_case, mode):
    client, keys = engineering_case
    order, payload, part, vendor = _create_sale(client, keys)
    wh = keys[2]
    _post(client, '/opening_stock/save', dict(date=str(date.today()), warehouse_id=wh, items=[
        dict(material_id=part, warehouse_id=wh, quantity=150, price=1)]), 'stock')
    with w.app.app_context():
        po = w.PurchaseOrder(order_no='PO-BETWEEN', supplier_id=vendor, status='pending')
        w.db.session.add(po)
        w.db.session.flush()
        w.db.session.add(w.PurchaseOrderItem(
            purchase_order_id=po.id, material_id=part, quantity=50, price=1,
            confirmed_warehouse_id=wh, confirmed_receipt_date=_day(6),
            confirmed_receipt_quantity=50, confirmed_receipt_base_qty=0, received_quantity=0))
        w.db.session.commit()

    def shortage(scope, **source):
        run = _post(client, '/mrp/run', dict(
            scope_type=scope, warehouse_id=wh, include_in_transit=True, include_allocations=False,
            **source), f'mrp-{scope}')
        with w.app.app_context():
            row = w.MrpRunItem.query.filter_by(mrp_run_id=run['id'], material_id=part).one()
            assert row.gross_requirement == 200
            return row.net_requirement

    assert shortage('sales_order', sales_order_ids=[order]) == 50
    if mode != 'omitted':
        payload['planned_end_date'] = str(_day(8)) if mode == 'override' else None
    created = _post(client, f'/sales/{order}/create_work_order', payload, 'wo')['work_orders']
    assert len(created) == 3
    for work in created:
        _post(client, f"/work_order/{work['id']}/release", {}, f"release-{work['id']}")
    gap = shortage('work_order', work_order_ids=[wo['id'] for wo in created])
    with w.app.app_context():
        actual = {x.source_sales_order_item_id: (x.planned_quantity, x.planned_end_date)
                  for x in w.WorkOrder.query.filter_by(source_sales_order_id=order)}
        expected = {x['sales_order_item_id']: (x['quantity'], _day(8 if mode == 'override' else i))
                    for i, x in enumerate(payload['items'], 3)}
        assert (gap, actual) == (0 if mode == 'override' else 50, expected)
        assert w.db.session.get(w.Material, part).stock == 150


@pytest.mark.parametrize('header', [None, 8])
def test_missing_line_due_uses_header_only_for_that_line(engineering_case, header):
    client, keys = engineering_case
    order, payload, _, _ = _create_sale(client, keys, offsets=(3, None), header=header)
    payload.pop('items')
    _post(client, f'/sales/{order}/create_work_order', payload, 'all')
    with w.app.app_context():
        rows = w.WorkOrder.query.order_by(w.WorkOrder.source_sales_order_item_id).all()
        assert [wo.planned_end_date for wo in rows] == [_day(3), _day(header) if header else None]


def test_later_row_before_start_rejects_whole_batch(engineering_case):
    client, keys = engineering_case
    order, payload, _, _ = _create_sale(client, keys, offsets=(5, 3))
    payload['planned_start_date'] = str(_day(4))
    res = client.post(f'/sales/{order}/create_work_order', json=payload,
                      headers={'X-Idempotency-Key': 'fail-on-second'})
    assert res.status_code == 400 and '计划完工日期不能早于计划开工日期' in res.json['msg']
    with w.app.app_context():
        assert not w.WorkOrder.query.count()
        assert not w.StockTransaction.query.count()
    payload['planned_start_date'] = str(_day(3))
    assert len(_post(client, f'/sales/{order}/create_work_order', payload, 'retry')['work_orders']) == 2


def test_sales_work_plan_shows_each_due_and_leaves_override_blank(engineering_case):
    client, keys = engineering_case
    order, payload, _, _ = _create_sale(client, keys, offsets=(3, 4, None))
    page = client.get(f'/sales/{order}')
    assert page.status_code == 200
    modal = BeautifulSoup(page.data, 'html.parser').select_one('#woPlanModal')
    assert not modal.select_one('#woEnd').get('value')
    for line, offset in zip(payload['items'], (3, 4, 8)):
        field = modal.select_one(f"[data-wo-line='{line['sales_order_item_id']}']")
        assert str(_day(offset)) in field.find_parent('label').get_text(' ', strip=True)
