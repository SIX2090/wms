"""Real WMS requests using the isolated receipt fixture only."""
import ast
from pathlib import Path

import pytest
import app as w
from tests.test_web_document_idempotency import receipt_case
from tests.test_project_equipment_http import _post

ROOT = Path(__file__).resolve().parents[1]


def _receive(client, payload, qty):
    data = dict(payload, business_type='其他入库', items=[dict(code='RETRY', quantity=qty, price=1)])
    doc = _post(client, '/in_order/add', data, 'receive')
    _post(client, f"/in_order/{doc['id']}/complete", {}, 'receive-done')
    return doc


@pytest.mark.parametrize('mode', ['excess', 'revert', 'source', 'edit'])
def test_manual_return_binds_original_issue(receipt_case, mode):
    client, payload = receipt_case
    _receive(client, payload, 15)
    doc = _post(client, '/requisition/save_table', {
        'header': dict(warehouse_id=payload['warehouse_id'], production_order='MO-001'),
        'items': [dict(code='RETRY', quantity=10)]}, 'issue')
    rid = doc['id']
    _post(client, f'/requisition/{rid}/complete', {}, 'issue-done')
    draft = _post(client, f'/requisition/{rid}/create_return_draft', {}, 'return')
    did = draft['id']
    with w.app.app_context():
        order = w.db.session.get(w.InOrder, did)
        assert w.Material.query.one().stock == 5 and 'MO-001' in order.purpose
        if mode == 'edit':
            item_id = order.items[0].id
        if mode == 'source':
            assert order.source_project_requisition_id == rid
            return
        if mode == 'excess':
            # Simulate an invalid edited draft, never create a posted record.
            order.items[0].quantity = 50
            w.db.session.commit()
    if mode == 'edit':
        from tests.test_document_edit_conflicts import revision
        token = revision(client, f'/in_order/add?order_id={did}')
        result = client.post('/in_order/item/update', headers={'X-WMS-Document-Revision': token},
                             data={'id': item_id, 'quantity': '50', 'price': '0'})
        assert result.status_code in (400, 409) and '剩余可退' in result.json['msg'], result.json
        with w.app.app_context():
            assert w.db.session.get(w.InOrderItem, item_id).quantity == 10
        return
    result = client.post(f'/in_order/{did}/complete', json={})
    if mode == 'excess':
        assert result.status_code in (400, 409) and '剩余可退' in result.json['msg'], result.json
    else:
        assert result.json['status'] == 'success', result.json
        result = client.post(f'/requisition/{rid}/revert', json={})
        assert result.status_code in (400, 409) and '退料' in result.json['msg'], result.json
    with w.app.app_context():
        assert w.Material.query.one().stock == (5 if mode == 'excess' else 15)


def test_inactive_batch_never_posts(receipt_case):
    client, payload = receipt_case
    doc = _post(client, '/in_order/add', dict(payload, business_type='其他入库'), 'inactive')
    with w.app.app_context():
        w.Material.query.one().status = 'inactive'
        w.db.session.commit()
    result = client.post('/in_order/batch_complete', json={
        'ids': [doc['id']], 'revisions': {str(doc['id']): doc['revision']}})
    assert '停用' in str(result.json), result.json
    with w.app.app_context():
        assert w.Material.query.one().stock == 0
        assert w.StockTransaction.query.count() == 0
        assert w.InOrder.query.one().status == 'pending'


def test_recognition_restricts_business_type():
    from pydantic import BaseModel, Field, ValidationError, field_validator
    code = (ROOT / 'app/routes/native_api.py').read_text(encoding='utf8')
    scope = dict(BaseModel=BaseModel, Field=Field, field_validator=field_validator)
    nodes = [node for node in ast.walk(ast.parse(code)) if isinstance(node, ast.ClassDef)
             and node.name in ('InboundDraftLine', 'InboundDraftRequest')]
    exec(compile(ast.Module(nodes, type_ignores=[]), 'native_api.py', 'exec'), scope)
    model = scope['InboundDraftRequest']
    data = dict(lines=[dict(material_code='RETRY', quantity=1)])
    for biz in ('采购入库', '其他入库', '产品入库'):
        assert model(**data, business_type=biz).business_type == biz
    for biz in ('销售退货入库', '销售退货', '任意类型'):
        with pytest.raises(ValidationError):
            model(**data, business_type=biz)


def test_check_inbound_materials(receipt_case):
    from services.in_order_completion import check_inbound_materials
    client, payload = receipt_case
    _post(client, '/in_order/add', dict(payload, business_type='其他入库'), 'active')
    with w.app.app_context():
        order = w.InOrder.query.one()
        assert check_inbound_materials(order) is None
        order.items[0].material.status = 'inactive'
        assert '停用' in check_inbound_materials(order)


def test_issue_partial_returns_reserve_pending_and_reject_extra(receipt_case):
    client, payload = receipt_case
    _receive(client, payload, 10)
    issue = _post(client, '/requisition/save_table', {
        'header': dict(warehouse_id=payload['warehouse_id'], production_order='MO-001'),
        'items': [dict(code='RETRY', quantity=10)]}, 'issue')
    rid = issue['id']
    _post(client, f'/requisition/{rid}/complete', {}, 'done')
    path = f'/requisition/{rid}/create_return_draft'
    with w.app.app_context():
        mid = w.Material.query.one().id
    body = {'items': [dict(material_id=mid, quantity=5)]}
    docs = [_post(client, path, body, key) for key in ('first', 'second')]
    extra = {'items': [dict(material_id=mid, quantity=1)]}
    assert client.post(path, json=extra).status_code == 400
    for doc in docs:
        _post(client, f"/in_order/{doc['id']}/complete", {}, str(doc['id']))
    assert client.post(path, json=extra).status_code == 400
    with w.app.app_context():
        assert w.Material.query.one().stock == 10
