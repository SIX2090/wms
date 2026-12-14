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
