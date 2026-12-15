"""Read the actual XLSX headers and use the mobile task endpoint."""
from io import BytesIO

import pytest
from openpyxl import load_workbook
import app as w
from tests.test_web_document_idempotency import receipt_case
from tests.test_flow_guards_20261214 import _receive
from tests.test_project_equipment_http import _post


@pytest.mark.parametrize('index',[0,1,2])
def test_quantity_only_export(receipt_case,index):
    client, data = receipt_case
    doc = _receive(client,data,25)
    out = _post(client, '/out_order/add', dict(business_type='领料单',warehouse_id=data['warehouse_id'],
                 items=[dict(code='RETRY',quantity=5,price=72.35)]),'issue')
    path = [f"/out_order/export?warehouse_id={data['warehouse_id']}", f"/out_order/{out['id']}/export",
            f"/in_order/{doc['id']}/export"][index]
    for enabled in [True,False]:
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled','1' if enabled else '0')
            w.db.session.commit()
        response = client.get(path)
        assert response.status_code == 200
        rows = list(load_workbook(BytesIO(response.data)).active.values)
        assert len(rows) == 2
        header, row = rows
        assert row[header.index('物料编码')] == 'RETRY'
        assert row[header.index('数量')] == (25 if index==2 else 5)
        assert ('单价' in header) == ('金额' in header) == enabled
        if not enabled:
            assert 72.35 not in row and 361.75 not in row


def test_mobile_pending_task_legacy_code(receipt_case):
    client, data = receipt_case
    with w.app.app_context():
        w.db.session.add_all([w.ProductionRequisition(req_no=f'R-{n}',warehouse='RETRY',status='pending')
                              for n in range(103)])
        w.db.session.commit()
    for warehouse in ['重试仓','RETRY']:
        response = client.get('/mobile/api/requisition/tasks',query_string=dict(warehouse=warehouse))
        assert response.status_code == 200
        assert len(response.json['data']['pending_requisitions']) == 103


def test_mobile_task_actor_query_count_and_revisions(receipt_case):
    from datetime import datetime, timedelta
    from sqlalchemy import event

    web, _ = receipt_case
    mobile = w.app.test_client()
    endpoint = '/mobile/api/requisition/tasks'
    token = 'synthetic-task-reader'
    headers = {'Authorization': 'Bearer ' + token}
    with w.app.app_context():
        engine = w.db.engine
        actor = w.User(username='mobile-task-reader', role='warehouse',
                       password_hash='unused', must_change_password=False)
        w.db.session.add(actor)
        w.db.session.flush()
        w.db.session.add(w.ApiToken(user_id=actor.id, token=w.hash_access_token(token),
                                    expires_at=datetime.now() + timedelta(days=40),
                                    last_used_at=datetime.now(), revoked=False))
        w.db.session.add_all(w.ProductionRequisition(req_no=f'T-{n:03}', warehouse='RETRY',
                                                     status='pending') for n in range(103))
        w.db.session.commit()

    reads = []

    def count_reads(conn, cursor, statement, parameters, context, executemany):
        if 'from api_token' in statement.lower():
            reads.append(1)

    event.listen(engine, 'before_cursor_execute', count_reads)
    try:
        single = mobile.get(endpoint, headers=headers, query_string={'q': 'T-000'})
        assert single.status_code == 200
        one = single.json['data']['pending_requisitions']
        assert len(one) == 1 and one[0]['req_no'] == 'T-000'
        single_reads = len(reads)
        reads.clear()
        response = mobile.get(endpoint, headers=headers)
        assert response.status_code == 200
        rows = response.json['data']['pending_requisitions']
        assert len(rows) == 103 and rows[-1] == one[0]
        assert all(row['revision'] for row in rows)
        assert 0 < len(reads) == single_reads
    finally:
        event.remove(engine, 'before_cursor_execute', count_reads)
    other = web.get(endpoint).json['data']['pending_requisitions']
    assert [r['id'] for r in other] == [r['id'] for r in rows]
    assert all(a['revision'] != b['revision'] for a, b in zip(rows, other))
    with w.app.app_context():
        w.ApiToken.query.filter_by(token=w.hash_access_token(token)).one().revoked = True
        w.db.session.commit()
    assert mobile.get(endpoint, headers=headers).status_code == 401
    assert web.get(endpoint).status_code == 200
