"""AI-C01-FIX-LATENCY-20261228-001. AI 只读问答口径。"""
from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from flask_login import login_user

import app as w
from tests.test_ai_text_query_regressions import ask, query_case


@pytest.fixture
def issued(query_case, monkeypatch):
    _, _, wa, wb, first, second, *_ = query_case
    first.name = second.name = '铜排'
    first.spec, second.spec = '15*3', '20*3'
    kg = w.Unit(name='公斤', code='KG')
    w.db.session.add(kg)
    w.db.session.flush()
    third = w.Material(name='铜排', code='A005', spec='20*5', unit_id=kg.id)
    sensor = w.Material(name='铜排机感应传感器', code='203010', unit_id=first.unit_id)
    w.db.session.add_all([third, sensor])
    w.db.session.flush()
    for n, (mat, qty, wh, kind) in enumerate([
        (first, 2, wa.name, '领料单'), (second, 3, wa.name, '生产出库'),
        (first, 4, wb.name, '领料单'), (third, 1.25, wa.name, '领料单'),
        (first, 1, '', '领料单'), (sensor, 99, wa.name, '领料单'),
        (first, 101, wa.name, '销售出库'), (first, 202, wa.name, '其他出库'),
        (first, 303, wa.name, '采购退货出库'), (first, 404, wa.name, '领料单'),
        (first, 505, wa.name, '领料单'),
    ]):
        order = w.OutOrder(order_no=f'ISSUE-{n}', date=date.today() - timedelta(days=int(n == 9)),
                           warehouse=wh, status='pending' if n == 10 else 'completed', business_type=kind)
        w.db.session.add(order)
        w.db.session.flush()
        w.db.session.add(w.OutOrderItem(out_order_id=order.id, material_id=mat.id, quantity=qty, price=1, amount=qty))
    w.db.session.commit()
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a: True)
    intent = Mock(return_value={'intent': 'today_issued_materials', 'params': {}})
    monkeypatch.setattr(w, '_ai_call_llm_intent', intent)
    return intent


@pytest.mark.parametrize('stream', [True, False])
@pytest.mark.parametrize('intent', ['today_issued_materials', 'general_chat', 'query_material'])
def test_issued_by_name(query_case, issued, stream, intent):
    issued.return_value['intent'] = intent
    result = ask(query_case, '铜排今天发了多少', stream, history=[{'role': 'user', 'content': '今天入库多少'}])
    issued.assert_called_once_with('铜排今天发了多少')
    reply = result['reply']
    assert '10套' in reply and '1.25公斤' in reply and '领料' in reply, result
    assert 'A001 铜排 15*3' in reply and '7套' in reply and 'A004 铜排 20*3' in reply and '3套' in reply
    assert '203010' not in str(result) and len(result['cards']) == 5 and not result['actions']


def test_issued_scope(query_case, issued):
    for message, qty in [('今天原料仓A铜排发了多少？', '5套'), ('成品仓B今天发了多少铜排', '4套'),
                         ('铜排昨天发了多少', '404套'), ('A001今天发了多少', '7套')]:
        result = ask(query_case, message)
        assert qty in result['reply'] and '203010' not in str(result), result
    assert '多个时间' in ask(query_case, '铜排今天昨天发了多少')['reply']
    assert '仓库' in ask(query_case, '不存在仓铜排今天发了多少')['reply']
    assert '未找到' in ask(query_case, '铜片今天发了多少')['reply']


def test_issued_requires_permission(query_case, issued):
    query_case[1].role = 'sales'
    w.db.session.commit()
    data = ask(query_case, '铜排今天发了多少')
    assert '权限' in data['reply'] and 'A001' not in str(data) and not data.get('cards'), data


def test_discrepancy_instructions(query_case):
    from ai.analysis.discrepancy_answers import _ai_inventory_discrepancy_response
    from ai.knowledge import AI_KNOWLEDGE_BASE
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        for message in ('库存不准怎么办', 'A001库存不对怎么办'):
            reply = _ai_inventory_discrepancy_response(message).get_json()['reply']
            assert '审核后提交' not in reply and '作废后重做' not in reply and '完成盘点' in reply, reply
    knowledge = {entry.key: entry.summary + entry.rule for entry in AI_KNOWLEDGE_BASE}
    assert '整单保存' in knowledge['transfer_sop']
    assert '选填' in knowledge['adjustment_sop'] and '其他出库' in knowledge['adjustment_sop']


def test_is_issue_quantity():
    from ai.read_scope import _is_issue_quantity
    assert _is_issue_quantity('铜排今天发了多少')
    for question in ('供应商今天发了多少铜排', '今天发了多少钱', '客户今天发了多少', '铜排今天销售发了多少'):
        assert not _is_issue_quantity(question)


def test_issue_materials(query_case, issued):
    from ai.read_scope import _issue_materials
    for value in ('15*3', '15×3'):
        assert _issue_materials(f'铜排 {value} 今天发了多少', None) == [query_case[4]]
    assert not _issue_materials('铜排15*30今天发了多少', None)
    assert not _issue_materials('编码Z999今天发了多少', None)
    assert not _issue_materials('铜排机今天发了多少', None)
    assert not _issue_materials('铜排和传感器今天发了多少', None)


def test_named_requisition_picker():
    from ai.read_scope import _named_requisition_picker
    assert _named_requisition_picker('林一今天领了什么', None) == '林一'
    assert _named_requisition_picker('铜排今天发了多少', None) is None


def test_issued_detail_limit_does_not_change_quantity(query_case, issued):
    from ai.read_queries import _movement_response
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        data = _movement_response('铜排今天发了多少', False, limit=1).get_json()
        assert len(data['cards']) == 1 and '10套' in data['reply'] and '1.25公斤' in data['reply']
        assert 'A001 铜排 15*3' in data['reply'] and 'A004 铜排 20*3' in data['reply']
        assert '前 1 条' in data['reply']
