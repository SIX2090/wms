"""N1. Synthetic role, warehouse, report, actor and mobile boundaries."""
from datetime import date
from io import BytesIO

from openpyxl import load_workbook
import pytest

from tests.test_audit_batch1_auth_price_export_20261222 import batch1_env, _login_session
from tests.test_purchase_import_integrity_20261213 import _make_xlsx
from tests.test_toolbar_role_visibility import ROLES

XHR = {'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'}


def _four(w):
    more = [w.Warehouse(code=f'N1-{i}', name=f'合成仓{i}', status='active') for i in (2, 3, 4)]
    w.db.session.add_all(more)
    w.db.session.flush()
    return [w.Warehouse.query.filter_by(code='WH-B1').one(), *more]


def _actor(env, role):
    client = env['wms'].app.test_client()
    _login_session(client, env['users'][role])
    return client


def test_four_warehouse_detail_and_navigation(batch1_env):
    """D09-06. A warehouse filter narrows navigation, never the user's grants."""
    w = batch1_env['wms']
    with w.app.app_context():
        orders = []
        for wh in _four(w):
            row = w.InOrder(order_no='N1-NAV-'+wh.code, date=date.today(), warehouse=wh.name,
                            business_type='采购入库', status='completed', operator_id=batch1_env['users']['warehouse'])
            w.db.session.add(row)
            w.db.session.flush()
            orders.append((wh.id, row.id, row.order_no))
        w.db.session.commit()
    for role in ROLES:
        c = _actor(batch1_env, role)
        allowed = role not in ('viewer', 'user')
        for wh, oid, number in orders:
            view = c.get(f'/in_order/{oid}', headers=XHR)
            assert view.status_code == (200 if allowed else 403), (role, view.status_code)
            assert (number.encode() in view.data) == allowed
            for scope in (dict(nav_scope=1), dict(warehouse_id=wh)):
                reply = c.get('/api/document_navigation/in_order', query_string=dict(current_id=oid, **scope))
                if not allowed:
                    assert reply.status_code == 403 and number.encode() not in reply.data
                    continue
                assert reply.status_code == 200, role
                wanted = {oid}
                if wh == batch1_env['wh_id']:
                    wanted.add(batch1_env['in_order_id'])
                assert {r['id'] for r in reply.json['list']} == wanted
                assert reply.json['total'] == len(wanted)


def test_reconciliation_pagination_export_across_roles(batch1_env):
    """D09-17. Compare every filtered identity with Excel and the aggregate."""
    w = batch1_env['wms']
    with w.app.app_context():
        whs = _four(w)
        sup = w.Supplier(code='N1-SUP', name='合成对账方')
        w.db.session.add(sup)
        w.db.session.flush()
        sid, wid = sup.id, whs[1].id
        mat = w.Material.query.filter_by(code='MAT-B1').one()
        for i in range(34):
            order = w.InOrder(order_no=f'N1-REC-{i:02d}', date=date.today(), status='completed',
                              business_type='采购入库', supplier_id=sid,
                              warehouse=whs[1 if i < 31 else (0, 2, 3)[i-31]].name)
            w.db.session.add(order)
            w.db.session.flush()
            w.db.session.add(w.InOrderItem(in_order_id=order.id, material_id=mat.id,
                                           quantity=i + 1, price=3, amount=3*(i+1)))
        w.db.session.commit()
    for role in ROLES:
        client = _actor(batch1_env, role)
        for scope, count in [(wid, 31), (0, 34)]:
            params = dict(warehouse_id=scope, supplier_id=sid, page_size=10)
            path = '/report/api/supplier_reconciliation'
            page = client.get(path, query_string=params, headers=XHR)
            excel = client.get(path, query_string=dict(params, export='excel'), headers=XHR)
            if role not in ('admin', 'warehouse', 'finance', 'purchase'):
                for response in (page, excel):
                    assert response.status_code == 403 and b'N1-REC-' not in response.data, role
                continue
            assert page.status_code == excel.status_code == 200, role
            ids = []
            assert page.json['total_pages'] == 4
            for index in range(1, 5):
                response = client.get(path, query_string=dict(params, page=index), headers=XHR)
                body = response.get_json()
                assert body['total'] == count and body['summary']['quantity'] == count*(count+1)//2
                ids.extend(r['order_no'] for r in body['data'])
            book = load_workbook(BytesIO(excel.data), read_only=True, data_only=True)
            numbers = [cell for row in book.active.values for cell in row if str(cell).startswith('N1-REC-')]
            assert sorted(numbers) == sorted(ids) == [f'N1-REC-{i:02d}' for i in range(count)]


@pytest.mark.parametrize('role', ROLES)
def test_purchase_action_actor_matrix(batch1_env, role):
    """D09-18/20. The current operator survives a supplied different operator ID."""
    from models import OperationLog
    w = batch1_env['wms']
    client = _actor(batch1_env, role)
    actor = batch1_env['users'][role]
    other = batch1_env['users']['production' if role != 'production' else 'sales']
    allowed = role in ('admin', 'purchase')
    with w.app.app_context():
        _four(w)
        w.set_system_setting('approval_flow_enabled', '1')
        w.set_system_setting('ai_feature_global_enabled', '0')
        supplier = w.Supplier.query.filter_by(code='SUP-B1').one()
        reqs = [w.PurchaseRequest(request_no=f'N1-{i}', date=date.today(), operator_id=other,
                                  applicant='合成申请人', status='pending') for i in range(2)]
        po = w.PurchaseOrder(order_no='N1-OLD', supplier_id=supplier.id, status='pending', operator_id=other)
        w.db.session.add_all([*reqs, po])
        w.db.session.commit()
        first, second, oid = reqs[0].id, reqs[1].id, po.id
        before = OperationLog.query.count()
    for path, payload in [
        (f'/purchase_request/{first}/approve', {}),
        ('/purchase_request/batch_delete', {'ids': [second]}),
        ('/purchase_order/batch_delete', {'ids': [oid]}),
    ]:
        response = client.post(path, json=dict(payload, operator_id=other), headers=XHR)
        assert response.status_code == (200 if allowed else 403), (role, path, response.json)
    for kind, num in [('purchase_request', 'N1-PR'), ('purchase_order', 'N1-PO')]:
        sheet = _make_xlsx(['单据编号', '日期', '供应商', '物料编码', '数量', '单价'],
                           [[num, '2026-12-29', '审计供应商甲', 'MAT-B1', 2, 3]])
        result = client.post('/'+kind+'/import', data={'operator_id': str(other), 'file': (sheet, 'n1.xlsx')},
                             headers=XHR)
        assert result.status_code == (200 if allowed else 403), (role, kind, result.json)
    with w.app.app_context():
        assert w.db.session.get(w.PurchaseRequest, first).status == ('approved' if allowed else 'pending')
        assert (w.PurchaseRequest.query.filter_by(request_no='N1-1').count() == 0) == allowed
        assert (w.PurchaseOrder.query.filter_by(order_no='N1-OLD').count() == 0) == allowed
        for query in (w.PurchaseRequest.query.filter_by(request_no='N1-PR'),
                      w.PurchaseOrder.query.filter_by(order_no='N1-PO')):
            assert [row.operator_id for row in query] == ([actor] if allowed else [])
        logs = OperationLog.query.order_by(OperationLog.id).offset(before).all()
        if allowed:
            assert len(logs) == 5 and all(log.user_id == actor for log in logs)
            assert len({log.operation_type for log in logs}) == 5
        else:
            assert not [log for log in logs if log.target_type in ('purchase_order', 'purchase_request')]


def test_native_outbound_server_and_advertised_capabilities(batch1_env):
    """D09-10, D15-18. Recheck current grants on both routes with AI disabled."""
    w = batch1_env['wms']
    with w.app.app_context():
        _four(w)
        w.set_system_setting('ai_feature_global_enabled', '0')
        w.db.session.commit()
        initial = w.OutOrder.query.count(), w.StockTransaction.query.count()
    for role in sorted(ROLES, key=lambda key: key in ('warehouse', 'admin')):
        client = w.app.test_client()
        headers = batch1_env['bearers'][role]
        writer = role in ('admin', 'warehouse')
        profile = client.get('/api/mobile/profile', headers=headers)
        assert profile.status_code == 200 and profile.json['data']['role'] == role, role
        caps = profile.json['data']['capabilities']
        assert caps['direct_outbound'] is writer and not caps['assistant_chat']
        body = dict(warehouse_code='WH-B1', operator_id=batch1_env['users']['purchase'],
                    lines=[dict(material_code='MAT-B1', quantity=2)])
        for endpoint in ('/api/outbound/preflight', '/api/outbound'):
            result = client.post(endpoint, json=body, headers={**headers, 'X-Idempotency-Key': 'n1-'+role})
            assert result.status_code == (200 if writer else 403), (role, endpoint, result.json)
        with w.app.app_context():
            if writer:
                row = w.OutOrder.query.filter_by(order_no=result.json['data']['order_no']).one()
                assert row.operator_id == batch1_env['users'][role]
            else:
                assert (w.OutOrder.query.count(), w.StockTransaction.query.count()) == initial
                assert w.Material.query.filter_by(code='MAT-B1').one().stock == 20
    with w.app.app_context():
        assert (w.OutOrder.query.count(), w.StockTransaction.query.count()) == (initial[0]+2, initial[1]+2)
        assert w.Material.query.filter_by(code='MAT-B1').one().stock == 16
