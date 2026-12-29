"""BUG-2026-12-29-202：退料必须按原领料和工单两条关联回查。"""
from datetime import date
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

import app as w
from tests.test_project_equipment_http import _post, engineering_case, receipt_case
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot
from tests.test_n2_warehouse import _second


def _return_draft(case):
    client, keys = case
    _, customer, wh, _ = keys
    vendor, mid, bom, uid, other = _masters(keys)
    _post(client, '/opening_stock/save', dict(date=str(date.today()), warehouse_id=wh,
          items=[dict(material_id=mid[p], warehouse_id=wh, quantity=5, price=1) for p in 'ABC']), 'open')
    sale = _post(client, '/sales/add', dict(customer_id=customer, warehouse_id=wh,
                 items=[dict(code='S2-FG', quantity=1, price=10)]), 'sale')['id']
    _post(client, f'/sales/{sale}/confirm', {}, 'confirm')
    with w.app.app_context():
        line = w.SalesOrderItem.query.one().id
    wo = _post(client, f'/sales/{sale}/create_work_order', dict(issue_warehouse_id=wh,
               receipt_warehouse_id=other, items=[dict(sales_order_item_id=line, quantity=1,
               bom_id=bom['FG'])]), 'wo')['work_orders'][0]['id']
    _post(client, f'/work_order/{wo}/release', {}, 'release')
    req = _post(client, f'/work_order/{wo}/create_requisition', dict(requisition_kind='standard',
                items=[dict(material_id=mid[p], quantity=q) for p, q in zip('ABC', (2, 4, 1))]), 'issue')['id']
    _post(client, f'/requisition/{req}/complete', {}, 'posted')
    rid = _post(client, f'/requisition/{req}/create_return_draft',
                dict(items=[dict(material_id=mid['C'], quantity=1)]), 'return')['id']
    with w.app.app_context():
        doc = w.db.session.get(w.InOrder, rid)
        assert (doc.source_project_requisition_id, doc.source_work_order_id) == (req, wo)
        assert doc.warehouse == w.db.session.get(w.Warehouse, wh).name
        return rid, wo, doc.source_work_order.work_order_no, uid, vendor, mid, wh, other


@pytest.mark.parametrize('role', ['warehouse', 'purchase', 'finance'])
def test_return_source_work_order(engineering_case, role, record_property):
    client, _ = engineering_case
    rid, wo, number, uid, _, mid, wh, other = _return_draft(engineering_case)
    with w.app.app_context():
        w.db.session.get(w.User, uid).role = role
        w.db.session.commit()
        w.set_system_setting('price_dimension_enabled', '0')
    actor = _second(uid)
    target = f'/work_order/{wo}'
    access = actor.get(target, headers={'Accept': 'application/json'})
    allowed = role != 'purchase'
    assert access.status_code == (200 if allowed else 403)
    before = _snapshot()
    for stage in ('pending', 'completed'):
        if stage == 'completed':
            _post(client, f'/in_order/{rid}/complete', {}, 'returned')
            assert _snapshot()['warehouses'][wh][mid['C']] == before['warehouses'][wh][mid['C']] + 1
        stable = _snapshot()
        paths = [f'/in_order/{rid}']
        if stage == 'pending' and role == 'warehouse':
            paths += [paths[0]+'?mode=edit', f'/other_in_order/add?order_id={rid}', f'/in_order/add?order_id={rid}']
        for path in paths:
            page = actor.get(path)
            assert page.status_code == 200
            html = BeautifulSoup(page.data, 'html.parser')
            links = [(a['href'], a.get_text(strip=True)) for a in html.select('a[href^="/work_order/"]')]
            record_property('source', str((role, stage, rid, wo, wh, other, path, links)))
            if allowed:
                assert len(links) == 1 and links[0][1] == number
                href = links[0][0]
                assert href.startswith(target+'?from_result=') and 'unverified' not in href
                assert actor.get(href).status_code == 200
                assert actor.get(href+'0').status_code == 409
            else:
                assert links == []
            assert not html.select('#detailHeaderTotalAmount')
            assert stable == _snapshot()


def test_uncertain_return_stays_unlinked(engineering_case):
    client, _ = engineering_case
    rid, wo, number, _, _, _, _, other = _return_draft(engineering_case)
    with client:
        page = BeautifulSoup(client.get(f'/in_order/{rid}').data, 'html.parser')
        assert page.select_one(f'a[href^="/work_order/{wo}?from_result="]')
        from routes.in_order import _return_source_work_order
        doc = w.db.session.get(w.InOrder, rid)
        fields = {key: getattr(doc, key) for key in ('business_type', 'work_order_in_kind',
                  'source_project_requisition_id', 'source_work_order_id', 'source_work_order',
                  'warehouse', 'source_purchase_order_id', 'source_sales_order_id', 'items')}
        fields['purpose'] = '生产退料 / 工单 ' + number
        assert _return_source_work_order(SimpleNamespace(**fields)).id == wo
        for key, value in [('source_project_requisition_id', None), ('source_project_requisition_id', -1),
                           ('source_work_order_id', wo + 1), ('source_work_order', None),
                           ('source_purchase_order_id', 3), ('source_sales_order_id', 1),
                           ('warehouse', w.db.session.get(w.Warehouse, other).name), ('warehouse', ''),
                           ('business_type', '采购入库'), ('work_order_in_kind', None), ('items', [])]:
            assert _return_source_work_order(SimpleNamespace(**{**fields, key: value})) is None, key
