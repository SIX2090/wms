"""Verify audit rollback and two independent operators editing the same work order."""
import app as w
from tests.test_project_equipment_http import engineering_case, receipt_case, _post
from tests.test_document_edit_conflicts import revision


def _inputs(keys):
    return dict(material_id=keys[3], planned_quantity=2, issue_warehouse_id=keys[2], receipt_warehouse_id=keys[2])


def test_failed_work_order_audit(engineering_case, monkeypatch):
    client, keys = engineering_case
    reached = []
    def fail(*args, **kwargs):
        reached.append(True)
        raise RuntimeError('synthetic audit failure')
    from routes import work_order
    monkeypatch.setattr(work_order, 'log_audit', fail)
    result = client.post('/work_order/add', json=_inputs(keys), headers={'X-Idempotency-Key':'create-wo'})
    assert reached and result.status_code >= 400
    with w.app.app_context():
        assert w.WorkOrder.query.count() == 0
        assert w.MobileApiRequest.query.filter_by(request_key='create-wo').count() == 0


def test_two_work_order_editors(engineering_case):
    client, keys = engineering_case
    args = _inputs(keys)
    doc = _post(client,'/work_order/add',args,'wo-test')
    path = f"/work_order/{doc['id']}"
    with w.app.app_context():
        actor = w.User(username='second-planner', role='production', password_hash='unused', must_change_password=False)
        w.db.session.add(actor)
        w.db.session.commit()
        uid = actor.id
    other = w.app.test_client()
    with other.session_transaction() as session:
        session['_user_id'], session['_fresh'] = str(uid), True
    a, b = revision(client,path), revision(other,path)
    def save(who, token, qty):
        return who.post(path+'/update', json=dict(args, planned_quantity=qty),
                        headers={'X-WMS-Document-Revision':token})
    assert save(client,a,3).status_code == 200
    assert save(other,b,4).status_code == 409
    assert save(other,'',5).status_code == 409
    with w.app.app_context():
        assert w.db.session.get(w.WorkOrder,doc['id']).planned_quantity == 3


def test_log_audit(receipt_case):
    with w.app.test_request_context('/work_order/add'):
        w.log_audit('synthetic', 'work_order', 42, commit=False)
        w.db.session.flush()
        assert w.OperationAudit.query.filter_by(operation='synthetic').count() == 1
        w.db.session.rollback()
        assert w.OperationAudit.query.filter_by(operation='synthetic').count() == 0
