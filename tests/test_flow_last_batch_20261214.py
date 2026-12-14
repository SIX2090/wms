"""Quantities for final lot, draft reservations and off-plan consumption."""
from datetime import date, timedelta

import app as w
from tests.test_project_equipment_http import _post, engineering_case, receipt_case
from tests.test_engineering_chain_20261213 import _reject
from tests.test_flow_chain_20261214 import _balances, _masters


def test_two_projects_share_simulation_and_ten_units_close(engineering_case):
    from services.project_bom_supply import shared_project_balances
    client, keys = engineering_case
    cid, customer, wh, mid = keys
    supplier, _ = _masters(keys)
    with w.app.app_context():
        unit = w.db.session.get(w.Material, mid).unit_id
        cabinet = w.Material(code='VOL-FG', name='测试成品柜', unit_id=unit)
        second = w.Contract(contract_no='ZZ-SECOND', project_name='共享材料工程')
        w.db.session.add_all([second, cabinet])
        w.db.session.commit()
        fg, second_id = cabinet.id, second.id
    doc = _post(client, '/in_order/add', dict(business_type='采购入库', warehouse_id=wh,
                supplier_id=supplier, items=[dict(code='RETRY', quantity=100, price=1)]), 'stock')
    _post(client, f"/in_order/{doc['id']}/complete", {}, 'stock-post')
    with w.app.app_context():
        pool = w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, wh))[mid]
        demand = []
        for offset, (project, qty) in enumerate([(cid, 80), (second_id, 70)]):
            demand.append(dict(number=w.db.session.get(w.Contract, project).contract_no,
                         due=date.today()+timedelta(days=offset), delivery=None, rows={mid:dict(
                         total=qty, net=0, unordered=0, inbound=0, stock=pool, shortage=0, requestable=0)}))
        shared_project_balances(list(reversed(demand)))
        assert [p['rows'][mid]['allocated'] for p in demand] == [80, 20]
        assert demand[1]['rows'][mid]['shortage'] == 50
        assert w.StockTransaction.query.count() == 1
    assert _balances(mid) == {wh: 100}

    sale = _post(client, '/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=wh,
                 items=[dict(code='VOL-FG', quantity=10, price=100)]), 'sell')
    sid = sale['id']
    _post(client, f'/sales/{sid}/confirm', {}, 'confirmed')
    with w.app.app_context():
        line = w.SalesOrderItem.query.one().id
    wid = _post(client, f'/sales/{sid}/create_work_order', dict(issue_warehouse_id=wh,
                receipt_warehouse_id=wh, items=[dict(sales_order_item_id=line,quantity=10)]),
                'produce')['work_orders'][0]['id']
    root = f'/contract/{cid}/project-bom'
    sheet = _post(client, root + f'/save?work_order={wid}', dict(mode='replace',
                  items=[dict(code='RETRY', quantity=10)]), 'plan')
    _post(client, f'/work_order/{wid}/release', {}, 'release')
    issue = root + '/requisition'
    path = f'/work_order/{wid}/create_finished_in'
    def req(n, key):
        result = _post(client, issue, dict(work_order_id=wid, revision_id=sheet['id'],
                       warehouse_id=wh, items=[dict(material_id=mid, quantity=n)]), key)
        _post(client, f"/requisition/{result['id']}/complete", {}, key+'-done')
        return result['id']
    def receive(n, key):
        result = _post(client, path, dict(quantity=n), key)
        return f"/in_order/{result['id']}/complete"
    _reject(client, path, dict(quantity=1), 'empty', '领料')
    rid = req(10, 'ten')
    ret = _post(client, f'/requisition/{rid}/create_return_draft',
                dict(items=[dict(material_id=mid, quantity=1)]), 'bad')
    _post(client, f"/in_order/{ret['id']}/complete", {}, 'returned')
    _post(client, receive(6, 'six'), {}, 'six-in')
    pending = receive(3, 'three')
    _reject(client, path, dict(quantity=2), 'excess', '1')
    _post(client, pending, {}, 'three-in')
    _reject(client, path, dict(quantity=1), 'missing', 'RETRY')
    req(1, 'replace')
    loss = _post(client, '/out_order/add', dict(warehouse_id=wh, business_type='其他出库',
                 purpose='安装损耗', items=[dict(code='RETRY',quantity=1,price=1)]), 'loss')
    _post(client, f"/out_order/{loss['id']}/complete", {}, 'loss-done')
    _post(client, receive(1, 'last'), {}, 'last-in')
    assert _balances(mid) == {wh: 89} and _balances(fg) == {wh: 10}
    extra = client.post(path, json=dict(quantity=1), headers={'X-Idempotency-Key':'over-ten'})
    assert extra.status_code in (400,409) and _balances(fg) == {wh: 10}
