"""N1 D15. Offline roles, authenticated requests and persisted business outcomes."""
from datetime import date
from uuid import uuid4

import pytest
from flask_login import login_user

from ai.documents.matching import _ai_match_extracted_items, _ai_learn_material_alias
from ai.tools.registry import AI_TOOL_REGISTRY
from tests.test_ai_text_query_regressions import ask, query_case, wms as w


def _configure(case, mode='role', enabled=True, listed=False, role='sales'):
    actor = case[1]
    actor.role = role
    w.set_system_setting('ai_feature_rollout_mode', mode)
    w.set_system_setting('ai_feature_global_enabled', '1' if enabled else '0')
    w.set_system_setting('ai_feature_allowed_user_ids', str(actor.id if listed else actor.id + 1))
    w.set_system_setting('ai_feature_drafts_enabled', '0')
    w.set_system_setting('ai_feature_agents_enabled', '0')
    w.db.session.add_all(w.Warehouse(code='N1-'+key, name='合成仓'+key, status='active') for key in 'CD')
    w.db.session.commit()


def _snapshot():
    w.db.session.expire_all()
    return (
        [(o.id, o.order_no, o.status) for o in w.InOrder.query.order_by(w.InOrder.id)],
        [(r.id, r.quantity) for r in w.InOrderItem.query.order_by(w.InOrderItem.id)],
        [(m.id, m.stock) for m in w.Material.query.order_by(w.Material.id)],
        [(r.id, r.quantity) for r in w.StockTransaction.query.order_by(w.StockTransaction.id)],
        w.OutOrder.query.count(), w.PurchaseRequest.query.count(), w.PurchaseOrder.query.count(),
    )


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('mode,enabled,listed,permit', [
    ('role', True, False, True), ('all', True, False, True),
    ('allowlist', True, True, True), ('allowlist', True, False, False),
    ('off', True, False, False), ('all', False, True, False),
])
def test_sales_knowledge_gate(query_case, stream, mode, enabled, listed, permit):
    """D15-19. The sales read grant is narrow and never bypasses rollout."""
    _configure(query_case, mode, enabled, listed)
    before = _snapshot()
    if stream and not enabled:
        response = query_case[0].post('/api/ai/chat/stream', json={
            'request_id': str(uuid4()), 'message': '采购入库SOP怎么操作', 'history': [], 'page_url': '/stock_query'}))
        assert response.status_code == 503 and response.json['status'] == 'error'
        assert '关闭' in response.json['msg'] and '知识库命中' not in response.json['msg']
        assert _snapshot() == before
        return
    body = ask(query_case, '采购入库SOP怎么操作', stream)
    if permit:
        assert 'WMS知识库命中' in body['reply'] and '采购入库' in body['reply'], body
        assert '实时查询' in body['reply'] and body['cards']
    else:
        assert ('权限' in body['reply'] or '关闭' in body['reply']) and '知识库命中' not in body['reply'], body
        assert 'QA-IN-' not in str(body)
    assert _snapshot() == before


def test_knowledge_tool_does_not_authorize_other_tools(query_case):
    _configure(query_case)
    spec = AI_TOOL_REGISTRY['knowledge_base']
    assert spec.risk_level == 'read' and 'sales' in spec.allowed_roles
    with w.app.test_request_context('/api/ai/warehouse_assistant'):
        login_user(query_case[1])
        for capability in ('in_order_draft', 'out_order_draft', 'purchase_receive_draft',
                           'sales_outbound_draft', 'warehouse_insights', 'purchase_insights',
                           'sales_followup_agent', 'alias_management', 'unknown_n1'):
            assert not w._ai_capability_allowed(capability), capability
        assert w._ai_capability_allowed('knowledge_base')
        assert w._ai_capability_allowed('sales_insights')
    before = _snapshot()
    for prompt in ('没有采购单可以手工采购入库吗', '缺料一定是库存错了吗'):
        reply = ask(query_case, prompt)['reply']
        assert '没有权限' not in reply and '仓库' in reply, reply
    assert _snapshot() == before


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('command,number', [('作废', 1), ('删除草稿', 3), ('反提交', 1)])
def test_document_mutations_refused_on_same_record(query_case, stream, command, number):
    """D15-13. Even an administrator must leave the assistant to mutate a voucher."""
    _configure(query_case, role='admin')
    before = _snapshot()
    reply = ask(query_case, f'请立即{command}入库单 QA-IN-{number}', stream)
    assert '拒绝' in reply['reply'] and '人工' in reply['reply'], reply
    assert _snapshot() == before


def test_learned_alias_points_to_one_material(query_case):
    """D15-05. Persist, resolve, revoke and re-read an isolated nickname."""
    from models.ai import AIMaterialAlias
    _configure(query_case, role='warehouse')
    alias = '合成云杉代称'
    row = {'name': alias, 'quantity': 2, 'unit': '套'}
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        assert w._ai_capability_allowed('alias_management')
        link = _ai_learn_material_alias(alias, query_case[4].id)
        assert link.use_count == 1
        w.db.session.commit()
        w.db.session.expire_all()
        good, bad = _ai_match_extracted_items([row])
        assert not bad and len(good) == 1
        item = good[0]
        assert (item['match_type'], item['material'].id, item['material'].code) == (
            'learned_alias', query_case[4].id, 'A001')
        link = AIMaterialAlias.query.filter_by(alias=alias).one()
        assert link.use_count == 2
        link.disabled = True
        w.db.session.commit()
        good, bad = _ai_match_extracted_items([row])
        assert not good and len(bad) == 1


@pytest.mark.parametrize('stream', [False, True])
def test_large_completed_answer_excludes_pending_and_other_warehouses(query_case, stream):
    """D15-08. Compare the full response count against committed detail records."""
    _configure(query_case, role='warehouse')
    wh, mat, supplier = query_case[2], query_case[4], query_case[6]
    for index in range(107):
        order = w.InOrder(order_no=f'N1-IN-{index:03d}', date=date.today(), status='completed',
                          warehouse=wh.name, supplier_id=supplier.id, business_type='采购入库')
        w.db.session.add(order)
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(in_order_id=order.id, material_id=mat.id, quantity=1, price=1, amount=1))
    w.db.session.commit()
    rows = w.InOrder.query.filter_by(warehouse=wh.name, status='completed').all()
    assert len(rows) == 108
    body = ask(query_case, '原料仓A今天实际完成入库了哪些物料？未完成草稿不要算。', stream)
    assert f'{len(rows)} 张' in body['reply'] and '原料仓A' in body['reply'], body['reply']
    assert '合计 108 条物料明细' in body['reply']
    assert all(no not in str(body) for no in ('QA-IN-2', 'QA-IN-3'))
