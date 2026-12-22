"""Operation log failures must roll back the purchase transition, on both entry points."""
import pytest
from sqlalchemy import event

import app as w
from tests.test_document_import_warehouses import import_state


@pytest.mark.parametrize('prefix,action,before,after', [
    ('approval', 'approve', 'pending', 'approved'),
    ('approval', 'reject', 'pending', 'rejected'),
    ('purchase_request', 'approve', 'pending', 'approved'),
    ('purchase_request', 'reject', 'pending', 'rejected'),
    ('purchase_request', 'revert', 'approved', 'pending'),
    ('purchase_request', 'complete', 'approved', 'completed'),
    ('purchase_request', 'delete', 'pending', None),
    ('purchase_request', 'batch_delete', 'pending', None),
    ('purchase_order', 'delete', 'pending', None),
    ('purchase_order', 'batch_delete', 'pending', None),
])
def test_purchase_log_atomic(import_state, prefix, action, before, after):
    client, ids = import_state
    order = prefix == 'purchase_order'
    model = w.PurchaseOrder if order else w.PurchaseRequest
    with w.app.app_context():
        w.db.session.get(w.User, ids['user']).role = 'purchase'
        creator = w.User(username='synthetic-other', role='purchase', password_hash='unused', must_change_password=False)
        supplier = w.Supplier(code='S', name='合成供应商')
        w.db.session.add_all([creator, supplier])
        w.db.session.flush()
        record = (model(order_no='PO-LOG', status=before, supplier_id=supplier.id) if order else
                  model(request_no='PR-LOG', status=before, operator_id=creator.id))
        w.db.session.add(record)
        w.db.session.flush()
        ident = record.id
        line = (w.PurchaseOrderItem(purchase_order_id=ident, material_id=ids['material'], quantity=2)
                if order else w.PurchaseRequestItem(purchase_request_id=ident, material_id=ids['material'], quantity=2))
        w.db.session.add(line)
        w.set_system_setting('approval_flow_enabled', '1')
        w.db.session.commit()
    url = f'/{prefix}/batch_delete' if action == 'batch_delete' else f'/{prefix}/{ident}/{action}'
    calls = []

    def fail(mapper, connection, target):
        if target.target_type == ('purchase_order' if order else 'purchase_request'):
            calls.append(target.operation_type)
            raise RuntimeError('synthetic operation failure')

    body = {'ids': [ident]} if action == 'batch_delete' else {}
    event.listen(w.OperationLog, 'before_insert', fail)
    try:
        failed = client.post(url, json=body)
    finally:
        event.remove(w.OperationLog, 'before_insert', fail)
    assert len(calls) == 1, failed.get_data(as_text=True)[:200]
    with w.app.app_context():
        assert w.db.session.get(model, ident) is not None
        assert w.db.session.get(model, ident).status == before
        assert type(line).query.count() == 1
    assert failed.json['status'] == 'error'
    result = client.post(url, json=body)
    assert result.json['status'] == 'success', result.json
    with w.app.app_context():
        record = w.db.session.get(model, ident)
        assert (record.status if record else None) == after
        log = w.OperationLog.query.filter_by(operation_type=calls[0]).one()
        assert (log.target_id, log.user_id) == (ident, ids['user'])


@pytest.mark.parametrize('route,model,title', [
    ('purchase_request', w.PurchaseRequest, '申请人'),
    ('purchase_order', w.PurchaseOrder, '供应商'),
])
def test_purchase_import_log(import_state, route, model, title):
    from datetime import date
    from tests.test_purchase_import_integrity_20261213 import _make_xlsx
    client, ids = import_state
    with w.app.app_context():
        w.db.session.get(w.User, ids['user']).role = 'admin'
        w.db.session.commit()

    def submit():
        sheet = _make_xlsx(['单据编号', '日期', title, '物料编码', '数量', '单价'],
                           [['IMP-LOG', date.today(), '合成往来方', 'AI-M', 2, 3]])
        return client.post('/' + route + '/import', data={'file': (sheet, 'test.xlsx')})

    def fail(mapper, connection, target):
        if target.target_type == route:
            raise RuntimeError('synthetic import log failure')

    event.listen(w.OperationLog, 'before_insert', fail)
    try:
        result = submit()
    finally:
        event.remove(w.OperationLog, 'before_insert', fail)
    with w.app.app_context():
        assert model.query.count() == 0
    assert result.status_code == 400 and '导入失败' in result.json['msg'], result.json
    assert submit().status_code == 200
    with w.app.app_context():
        assert w.OperationLog.query.filter_by(target_type=route, target_id=model.query.one().id).count() == 1


def test_alert_threshold_log(import_state):
    client, ids = import_state
    with w.app.app_context():
        w.set_system_setting('inventory_alert_enabled', '1')
        w.db.session.get(w.Material, ids['material']).min_stock = 1
        w.db.session.commit()

    def fail(mapper, connection, target):
        raise RuntimeError('synthetic threshold log failure')

    event.listen(w.OperationLog, 'before_insert', fail)
    try:
        result = client.post('/alert/batch_update_thresholds', json={'ids': [ids['material']], 'min_stock': 5})
    finally:
        event.remove(w.OperationLog, 'before_insert', fail)
    with w.app.app_context():
        assert w.db.session.get(w.Material, ids['material']).min_stock == 1
    assert result.status_code == 500, result.json
