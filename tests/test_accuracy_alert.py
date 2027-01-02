"""警戒线请购、库存上限与按日追料是三种独立数量。"""
from datetime import date, timedelta

import pytest

from tests.test_inventory_alert_replenishment_20261208 import (
    _login_client, _reset_fixture, app_module as w, db, repl_svc,
)


@pytest.fixture
def alert_case():
    fx = _reset_fixture()
    with w.app.app_context():
        mat = db.session.get(w.Material, fx['m_low'])
        mat.min_stock, mat.reorder_point, mat.max_stock = 10, 15, 30
        w.StockTransaction.query.filter_by(material_id=mat.id).one().quantity = 5
        mat.stock = 5
        req = w.PurchaseRequest(request_no='PR-ALERT', date=date.today(), status='approved',
                                operator_id=fx['users']['purchase'])
        db.session.add(req)
        db.session.flush()
        db.session.add(w.PurchaseRequestItem(purchase_request_id=req.id, material_id=mat.id,
                                             project_warehouse_id=fx['wh_a'], quantity=10))
        db.session.commit()
    return fx


def test_request_alone_is_never_a_confirmed_receipt(alert_case):
    fx = alert_case
    client = _login_client(fx['users']['admin'])
    page = client.get('/alert', query_string={'warehouse_id': fx['wh_a']})
    assert page.status_code == 200
    assert '在途已覆盖' not in page.text
    assert '已请购待下单' in page.text
    with w.app.app_context():
        wh = db.session.get(w.Warehouse, fx['wh_a'])
        row = repl_svc.compute_replenishment_items(warehouse=wh, materials=[db.session.get(w.Material, fx['m_low'])])[0]
        assert (row['in_transit_po_qty'], row['pending_pr_qty'], row['suggested_qty']) == (0, 10, 0)
        assert not repl_svc.compute_replenishment_items(
            warehouse=wh, materials=[db.session.get(w.Material, fx['m_low'])], only_net_shortage=True)
        message = repl_svc.build_low_stock_wecom_markdown([row], {'shortage_count': 1})
        assert '未转请购 10' in message and '在途 10' not in message


def _add_late_purchase(fx):
    with w.app.app_context():
        mid = fx['m_low']
        wh = db.session.get(w.Warehouse, fx['wh_a'])
        w.PurchaseRequestItem.query.filter_by(material_id=mid).one().quantity = 4
        po = w.PurchaseOrder(order_no='PO-ALERT', date=date.today(), supplier_id=fx['supplier'], status='pending')
        wo = w.WorkOrder(work_order_no='WO-ALERT', material_id=fx['m_danger'], planned_quantity=1,
                         issue_warehouse_id=wh.id, receipt_warehouse_id=wh.id, status='released',
                         planned_start_date=date.today() + timedelta(days=1))
        db.session.add_all([po, wo])
        db.session.flush()
        db.session.add(w.PurchaseOrderItem(
            purchase_order_id=po.id, material_id=mid, quantity=6, confirmed_receipt_quantity=6,
            confirmed_warehouse_id=wh.id, confirmed_receipt_date=date.today() + timedelta(days=2)))
        db.session.add(w.WorkOrderMaterial(work_order_id=wo.id, material_id=mid, per_unit_qty=15, planned_qty=15))
        db.session.commit()


def test_replenishment_metrics(alert_case):
    from services.purchase_followup import work_order_purchase_followup

    fx = alert_case
    _add_late_purchase(fx)
    with w.app.app_context():
        mid = fx['m_low']
        wh = db.session.get(w.Warehouse, fx['wh_a'])
        need, = work_order_purchase_followup(wh)
        assert (need['stock_used'], need['arrival_quantity'], need['shortage']) == (5, 0, 10)
        assert [p['quantity'] for p in need['off_schedule']] == [6]
        row, = repl_svc.compute_replenishment_items(warehouse=wh, materials=[db.session.get(w.Material, mid)])
        assert (row['stock'], row['target_stock'], row['in_transit_po_qty'], row['pending_pr_qty']) == (5, 15, 6, 4)
        assert (row.get('top_up_qty'), row['suggested_qty'], need['shortage']) == (25, 0, 10)
        other = db.session.get(w.Warehouse, fx['wh_b'])
        assert repl_svc.get_material_in_transit_quantities([mid], warehouse=other) == {}
        assert work_order_purchase_followup(other) == []
    client = _login_client(fx['users']['purchase'])
    params = {'warehouse_id': fx['wh_a']}
    page = client.get('/alert', query_string=params)
    assert page.status_code == 200
    assert '补至上限' in page.text and '新增请购' in page.text
    assert 'data-column-key="top_up_qty">25<' in page.text
    assert '在途已覆盖' not in page.text
    followup = client.get('/purchase_order/followup', query_string=params)
    assert followup.status_code == 200
    assert '预计迟到' in followup.text and '按期承诺' in followup.text
    assert 'data-column-key="shortage" class="text-danger fw-semibold">10' in followup.text


def test_unplaced_reminders_and_due_dates_stay_separate(alert_case):
    from services.purchase_followup import work_order_purchase_followup

    fx = alert_case
    _add_late_purchase(fx)
    with w.app.app_context():
        wh = db.session.get(w.Warehouse, fx['wh_a'])
        line = w.PurchaseOrderItem.query.filter_by(material_id=fx['m_low']).one()
        line.confirmed_receipt_date = date.today() - timedelta(days=1)
        db.session.flush()
        need, = work_order_purchase_followup(wh)
        assert need['off_schedule'][0].get('reason') == '承诺已逾期'
        assert (need['arrival_quantity'], need['unplaced_quantity'], need['shortage']) == (0, 4, 10)
        line.confirmed_receipt_date = date.today() + timedelta(days=1)
        db.session.flush()
        need, = work_order_purchase_followup(wh)
        assert need['off_schedule'] == []
        assert (need['stock_used'], need['arrival_quantity'], need['shortage']) == (5, 6, 4)
        # 采购承诺不能增加实存，未转请购不能抵扣需料日缺口。
        assert w.get_warehouse_stock_quantities(wh)[fx['m_low']] == 5
        assert sum(t.quantity for t in w.StockTransaction.query.filter_by(material_id=fx['m_low'])) == 5
        assert db.session.get(w.Material, fx['m_low']).stock == 5


def test_alert_work_order_roles(alert_case):
    fx = alert_case
    _add_late_purchase(fx)
    with w.app.app_context():
        for role in ('sales', 'finance', 'production'):
            user = w.User(username=f'alert-{role}', role=role, password_hash='unused',
                          status='normal', must_change_password=False)
            db.session.add(user)
            db.session.flush()
            fx['users'][role] = user.id
        db.session.commit()
    params = {'warehouse_id': fx['wh_a']}
    for role, uid in fx['users'].items():
        client = _login_client(uid)
        # require_role 对财务开放业务只读页面，仍禁止下推。
        allowed = role in {'admin', 'warehouse', 'purchase', 'production', 'finance'}
        page = client.get('/alert', query_string=params)
        assert ('id="alertFollowup"' in page.text) == allowed, role
        assert ('id="openCreatePrModalBtn"' in page.text) == (role in {'admin', 'purchase'}), role
        result = client.get('/purchase_order/followup', query_string=params, headers={'Accept': 'application/json'})
        assert result.status_code == (200 if allowed else 403), role
        assert ('WO-ALERT' in result.text) == allowed, role
