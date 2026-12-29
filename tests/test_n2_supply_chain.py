"""合成合同下的两张销售订单、独立工单、缺料占用和删除审计。"""
from datetime import date, timedelta
import json

from bs4 import BeautifulSoup

import app as w
from tests.document_revision_client import document_post
from tests.test_project_equipment_http import _post, engineering_case, receipt_case
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot


def test_work_order_supply_and_draft_audit(engineering_case, record_property):
    client, keys = engineering_case
    cid, customer, wid, _ = keys
    vendor, mid, bom, _, _ = _masters(keys)
    today = date.today()
    due = str(today+timedelta(days=4))
    root = f'/contract/{cid}/project-bom'
    sources = []

    def post(url, tag, **payload):
        result = _post(client, url, payload, tag)
        record_property('pair', json.dumps([url, tag, payload, result], ensure_ascii=False))
        return result['id'] if 'id' in result else result

    for size in (10, 12):
        sale = post('/sales/add', f'so-{size}', contract_id=cid, customer_id=customer,
                    warehouse_id=wid, delivery_date=due,
                    items=[dict(code='S2-FG', quantity=size, price=10)])
        post(f'/sales/{sale}/confirm', f'confirm-{size}')
        with w.app.app_context():
            line = w.db.session.get(w.SalesOrder, sale).items[0].id
        wo = _post(client, f'/sales/{sale}/create_work_order', dict(
            issue_warehouse_id=wid, receipt_warehouse_id=wid, planned_start_date=due,
            items=[dict(sales_order_item_id=line, quantity=size, bom_id=bom['FG'])]),
            f'wo-{size}')['work_orders'][0]['id']
        rev = post(root+f'/save?work_order={wo}', f'version-{size}', mode='replace',
                   items=[dict(code='S2-'+k, quantity=size*q) for k, q in zip('ABC', (2, 4, 1))])
        post(f'/work_order/{wo}/release', f'release-{size}')
        sources.append(dict(revision_id=rev, work_order_id=wo, warehouse_id=wid))
        with w.app.app_context():
            work = w.db.session.get(w.WorkOrder, wo)
            assert work.source_sales_order_item_id == line
            record_property('origin', json.dumps([sale, line, wo, work.work_order_no, rev, size]))

    def balance(src, label, material='A'):
        data = client.get(root+'/shortage', query_string=dict(
            work_order=src['work_order_id'], warehouse_id=wid)).json
        row, = [r for r in data['rows'] if r['material_id'] == mid[material]]
        record_property('supply-chain', json.dumps([label, src, row], ensure_ascii=False))
        return row

    src = sources[0]
    assert balance(src, 'need')['shortage'] == 20
    rid = post(root+'/purchase-request', 'request', **src, expected_date=due,
               items=[dict(material_id=mid['A'], quantity=15)])
    post(f'/purchase_request/{rid}/approve', 'approve')
    with w.app.app_context():
        req_line = w.db.session.get(w.PurchaseRequest, rid).items[0].id
    assert balance(src, 'approved')['unordered'] == 15
    po = post(f'/purchase_request/{rid}/create_purchase_order', 'partial', supplier_id=vendor,
              items=[dict(item_id=req_line, quantity=9)])
    with w.app.app_context():
        order = w.db.session.get(w.PurchaseOrder, po)
        item, = order.items
        number, pid = order.order_no, item.id
        assert item.purchase_request_item_id == req_line and item.quantity == 9
    assert balance(src, 'partial')['unordered'] == 6
    for version, days, expected in [(0, 6, 0), (1, 2, 9)]:
        arrival = str(today+timedelta(days=days))
        change = document_post(client, f'/purchase_order/{po}/lines/{pid}/change', json=dict(
            revision=version, quantity=9, confirmed_quantity=9, warehouse_id=wid,
            receipt_date=arrival, reason='合成改期'))
        assert change.json['status'] == 'success', change.json
        row = balance(src, arrival)
        assert (row['unordered'], row['inbound'], row['shortage']) == (6, expected, 14-expected)
        assert row['open_orders'][0]['due'] == arrival
        follow = client.get(f'/purchase_order/followup?warehouse_id={wid}')
        text = BeautifulSoup(follow.data, 'html.parser').get_text(' ', strip=True)
        assert number in text and arrival in text, text
        record_property('follow', text)
    receipt = post(f'/purchase_order/{po}/create_in_order', 'receive', warehouse_id=wid,
                   items=[dict(item_id=pid, quantity=4)])
    post(f'/in_order/{receipt}/complete', 'post')
    row = balance(src, 'posted')
    assert (row['unordered'], row['received'], row['inbound'], row['shortage']) == (6, 4, 5, 5)
    assert row['open_orders'][0]['remaining'] == 5
    follow = client.get(f'/purchase_order/followup?warehouse_id={wid}')
    text = BeautifulSoup(follow.data, 'html.parser').get_text(' ', strip=True)
    assert number in text and arrival+' 到 5' in text, text
    record_property('follow', text)
    before = _snapshot()
    draft_ids = []
    for i, source in enumerate(sources, 1):
        draft = post(root+'/requisition', f'hold-{i}', **source, items=[dict(material_id=mid['A'], quantity=i)])
        draft_ids.append(draft)
        assert balance(source, f'held-{i}')['pending_issue'] == i
    with w.app.app_context():
        number = w.db.session.get(w.ProductionRequisition, draft_ids[0]).req_no
    result = document_post(client, f'/requisition/{draft_ids[0]}/delete', json={})
    assert result.json['status'] == 'success', result.json
    assert [balance(s, 'deleted')['pending_issue'] for s in sources] == [0, 2]
    audit = client.get('/operation_audit', query_string=dict(search=number, source='operation_audit'))
    rows = [r.get_text(' ', strip=True) for r in BeautifulSoup(audit.data, 'html.parser').select('tbody tr')]
    record_property('audit', json.dumps(rows, ensure_ascii=False))
    assert any(number in r and '删除' in r and 'retry-test' in r and str(today) in r for r in rows), rows
    assert before == _snapshot()
