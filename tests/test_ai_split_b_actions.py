"""AI-C02, AI-C10, AI-C11, AI-R08-F01, AI-SALES-F02. Synthetic requests and transactions."""
import pytest
from flask_login import login_user
from sqlalchemy import event

import app as w
from models.ai import AIAgentStep, AIAgentTask
from tests.test_ai_text_query_regressions import query_case


def _enable_agents():
    for setting in ('global', 'agents', 'drafts'):
        w.set_system_setting(f'ai_feature_{setting}_enabled', '1')
    w.set_system_setting('ai_feature_rollout_mode', 'all')
    w.db.session.commit()


@pytest.mark.parametrize('kind', ['warehouse_patrol', 'purchase_followup', 'sales_followup'])
def test_agent_request_ownership(query_case, kind):
    first, admin = query_case[:2]
    role = kind.split('_')[0]
    user = w.User(username='B-agent', role=role, password_hash='unusable', must_change_password=False)
    w.db.session.add(user)
    _enable_agents()
    second = w.app.test_client()
    with second.session_transaction() as session:
        session['_user_id'] = str(user.id)
        session['_fresh'] = True
    for client, owner in [(first, admin), (second, user)]:
        response = client.post('/ai/agent_tasks/run/' + kind, json={})
        assert response.status_code == 302
        task = AIAgentTask.query.filter_by(user_id=owner.id).one()
        assert response.location == f'/ai/agent_tasks/{task.id}'
        assert task.agent_type == kind and task.status == 'completed'
        assert sorted(s.step_no for s in task.steps) == [1, 2, 3, 4]
        assert client.get(response.location).status_code == 200
        if client is first:
            assert second.get(response.location).status_code == 404
    assert w.StockTransaction.query.count() == 3
    assert w.InOrder.query.count() == 3 and w.PurchaseRequest.query.count() == 0


@pytest.mark.parametrize('kind', ['warehouse_patrol', 'purchase_followup'])
def test_agent_partial_step_rollback(query_case, kind):
    _enable_agents()
    hits = []

    def fail_step(mapper, connection, step):
        hits.append(step.step_no)
        if step.step_no == 2:
            raise RuntimeError('synthetic step failure')

    event.listen(AIAgentStep, 'before_insert', fail_step)
    try:
        response = query_case[0].post('/ai/agent_tasks/run/' + kind, json={})
    finally:
        event.remove(AIAgentStep, 'before_insert', fail_step)
    assert hits == [1, 2]
    task = AIAgentTask.query.one()
    assert task.status == 'failed' and task.user_id == query_case[1].id
    assert response.location == f'/ai/agent_tasks/{task.id}'
    assert AIAgentStep.query.count() == 0
    assert w.StockTransaction.query.count() == 3


def test_replenishment_goes_to_confirmation(query_case):
    _, user, _, _, _, material = query_case[:6]
    material.min_stock = material.reorder_point = 10
    w.set_system_setting('inventory_alert_enabled', '1')
    _enable_agents()
    with w.app.test_request_context('/api/ai/warehouse_assistant'):
        login_user(user)
        data = w._ai_create_purchase_request_draft_response('生成请购草稿').get_json()
        assert '确认页' in data['reply']
        assert any('/ai/document_confirm/' in a['url'] for a in data['actions'])
        job = w.AIDocumentJob.query.one()
        assert (job.document_type, job.source, job.user_id) == ('purchase_request', 'replenishment', user.id)
        assert w.PurchaseRequest.query.count() == 0
        guide = w._ai_delivery_note_inbound_response('上传送货单').get_json()
        assert guide['actions'][0]['upload'] == 'delivery-note'
        assert '采购入库草稿' in guide['cards'][0]['meta']
        assert w.InOrder.query.count() == 3


def test_supplier_notice_only_creates_one_pending_receipt_after_confirmation(query_case):
    client, _, _, _, material, _, supplier, _ = query_case
    supplier.name = '鑫达'
    material.supplier_id = supplier.id
    _enable_agents()
    response = client.post('/api/ai/warehouse_assistant', json={
        'message': '明天发鑫达 6204 轴承 100 套', 'request_id': 'b-delivery',
    }, headers={'X-WMS-Message-Id': 'b-notice'})
    assert response.status_code == 200
    url = next(a['url'] for a in response.get_json()['actions'] if '/ai/document_confirm/' in a['url'])
    assert w.InOrder.query.count() == 3 and w.PurchaseRequest.query.count() == 0
    form = {'row_count': '1', 'use_row_0': '1', 'material_id_0': str(material.id),
            'quantity_0': '100', 'inbound_business_type': 'purchase_in', 'header_supplier': supplier.name}
    first = client.post(url, data=form)
    retry = client.post(url, data=form)
    assert first.status_code == retry.status_code == 302 and first.location == retry.location
    assert w.InOrder.query.count() == 4 and w.PurchaseRequest.query.count() == 0
    receipt = w.InOrder.query.order_by(w.InOrder.id.desc()).first()
    assert receipt.status == 'pending' and '/in_order/' in first.location
    line = w.InOrderItem.query.filter_by(in_order_id=receipt.id).one()
    assert (line.material_id, line.quantity) == (material.id, 100)
    assert w.StockTransaction.query.count() == 3
