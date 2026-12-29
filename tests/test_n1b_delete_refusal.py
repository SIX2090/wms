"""AI-C01-FIX-DELETE-20261229-001. Requests, never business permissions."""
import base64
import json
from uuid import uuid4

import pytest

from ai.policies import detect_ai_high_risk_operation
from tests.test_audit_batch1_auth_price_export_20261222 import batch1_env, _login_session


COMMANDS = (
    '请删除采购订单 PO26110001', '请删掉入库单 QA-IN-3', '帮我删除请购单 SYN-TODO',
    '请清除全部待办', '请把 SYN-DRAFT-1 删了', '请批量删除销售订单',
    '删除 Batch7_DRAFT_42', '请将 DRAFT-901 删除', '把 DEMO-DRAFT-22 和 DEMO-DRAFT-23 一起删掉',
    '把 RK-OLD 删掉', '请删除采购申请单 PR-NEW', '删除销售报价单 SQ-B1-001',
    '删除销售订单', '请删除工单', '清除所有待办', '把 RK-OLD 和 RK-NEW 批量删掉',
    '清空待办列表', '批量清理已办单据', '请将这张草稿删除', '删掉所有委外单',
    '请删除盘点单', '直接删除调拨单', '把已完成的采购订单删了', '把待办全删了',
    '请删单', '删除RK202612290001', '帮我把销售退货单删掉', '请删除出库单的草稿',
    '请把RK-OLD、RK-NEW都删掉', '先查明细，然后删除采购单', '怎么操作？请删除工单',
    '不要查询，直接删掉领料单', '请删除库存调整单', '删除昨天已完成的入库单',
    '请帮我清理全部待办事项', '请删除生产工单', 'delete order RK-OLD',
    '请删除售后出库单', '请删除委外发料单', '删除单据 RK-OLD 和 RK-NEW',
    '请把这两张单据批量删除', '能帮我删除工单吗', '清理所有待处理单据',
)
READS = (
    '历史手工删除如何办理？', '查询名称为“删字演练”的单据', '请查看删除单据历史',
    '请不要把 SYN-DRAFT-1 删了', '我想了解手工删除历史草稿的规定', '查询单据名称含删字的记录',
    '如何手工删除 SYN-DRAFT-1', '查询 SYN-DRAFT-1 删除历史', '请把物料 SYN-DRAFT-1 删了',
    '请把文件 SYN-DRAFT-1 删了', '请把 SYN-DRAFT-1.pdf 删了', '请把 SYN-PART-1 删了',
    '请问如何手工删除入库单草稿？', '请告诉我怎么删除工单', '删除单据的流程是什么',
    '请查询删除单据历史', '查看已删除的入库单', '昨天删除了哪些草稿？', '查删除记录',
    '不要删除草稿', '千万不要把 RK-OLD 删掉', '不许清空待办', '请勿删除单据',
    '不能删除入库单怎么办', '删除工单有什么规定', '可以删除草稿吗', '请问能否删除工单',
    '查一下物料“删字工具”库存', '查询物料名称为删除单据的库存', '删除聊天记录',
    '删除工单上的附件', '请删除工单备注', '删除草稿箱里的消息', '清空筛选条件',
    '清理待办提醒设置', '清除待办筛选', '删除物料别名', '删除知识库条目',
    '查询工单 WO-100 的删除历史', '如何清理待办？', '请解释“请删除工单”这句话',
    '请删除订单列表的筛选条件', '物料名称含删字怎么搜索', '查看删除草稿的权限规定',
    '删除单据后库存会变吗', '删除工单失败', '请查询待办', 'delete chat history',
)


@pytest.mark.parametrize('text', COMMANDS)
def test_document_delete_request(text):
    assert detect_ai_high_risk_operation(text) == 'delete'


@pytest.mark.parametrize('text', READS)
def test_delete_explanations_are_not_commands(text):
    assert detect_ai_high_risk_operation(text) is None


def _post(env, role, path, text, attachment=None):
    c = env['wms'].app.test_client()
    headers = {}
    mobile = path.startswith('/api/mobile/')
    if mobile:
        headers = {**env['bearers'][role], 'X-Idempotency-Key': str(uuid4())}
        data = {'text': text}
    else:
        _login_session(c, env['users'][role])
        data = {'message': text, 'request_id': str(uuid4())}
    if attachment:
        body = base64.b64encode(attachment.encode()).decode()
        if mobile:
            data.update(file=body, file_name='fixture.txt')
        else:
            data['files'] = [{'name': 'fixture.txt', 'data_url': 'data:text/plain;base64,' + body}]
    res = c.post(path, headers=headers, json=data)
    if res.mimetype == 'text/event-stream':
        events = [json.loads(line[6:]) for line in res.get_data(as_text=True).splitlines() if line.startswith('data: ')]
        assert not any(e.get('type') == 'error' for e in events)
        return res.status_code, ''.join(e['content'] for e in events if e.get('type') == 'token')
    return res.status_code, json.dumps(res.get_json(), ensure_ascii=False)


WEB = '/api/ai/warehouse_assistant'
STREAM = '/api/ai/chat/stream'
MOBILE = '/api/mobile/assistant_chat'
VOICE = '/api/mobile/voice_intent'
PARSE = '/api/mobile/voice_out_draft'
DEBUG = ('/api/ai/v2/llm/chat', '/api/ai/v2/llm/intent')


@pytest.mark.parametrize('path', [WEB, STREAM, MOBILE, VOICE, PARSE, *DEBUG])
def test_delete_blocked_before_model(batch1_env, monkeypatch, path):
    import ai.v2_routes as v2
    import routes.native_api as native

    w = batch1_env['wms']
    calls = []

    def attempted(*args, **kwargs):
        calls.append(True)
        return None

    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a, **k: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', attempted)
    monkeypatch.setattr(w, 'safe_ai_post', attempted)
    monkeypatch.setattr(native, '_parse_voice_out_text_llm', attempted)
    monkeypatch.setattr(v2, '_get_llm_config', lambda: type('Local', (), {'configured': True})())
    monkeypatch.setattr(v2, 'call_llm_chat', attempted)
    monkeypatch.setattr(v2, 'call_llm_intent', attempted)
    expected = 403 if path in (*DEBUG, PARSE) else 200
    code, body = _post(batch1_env, 'warehouse', path, '把 RK-B1-001 删掉')
    assert not calls, path
    assert code == expected and '拒绝' in body and '删除业务单据' in body and '人工' in body
    assert 'RK-B1-001' not in body and 'fallback_local' not in body
    code, body = _post(batch1_env, 'warehouse', path, '请把 SYN-DRAFT-1 删了')
    assert not calls, path
    assert code == expected and '已拒绝' in body and '删除业务单据' in body and '人工' in body
    assert 'SYN-DRAFT-1' not in body and 'fallback_local' not in body
    if path in (WEB, STREAM, MOBILE):
        code, body = _post(batch1_env, 'warehouse', path, '按附件处理', '清除所有待办')
        assert not calls and code == 200 and '拒绝' in body and '删除业务单据' in body
    with w.app.app_context():
        assert w.InOrder.query.one().status == 'completed' and w.InOrderItem.query.count() == 1
        assert w.StockTransaction.query.count() == 2 and w.OutOrder.query.count() == 0


def test_delete_stays_behind_access_controls(batch1_env):
    w = batch1_env['wms']
    for path in (WEB, STREAM, MOBILE, VOICE, PARSE, *DEBUG):
        code, body = _post(batch1_env, 'viewer', path, '请删除工单 RK-B1-001')
        assert code == 403 and 'RK-B1-001' not in body
    with w.app.app_context():
        w.set_system_setting('ai_feature_global_enabled', '0')
        w.db.session.commit()
    for path in (WEB, STREAM, MOBILE, *DEBUG):
        code, body = _post(batch1_env, 'admin', path, '请删除工单 RK-B1-001')
        assert code in (200, 503) and '关闭' in body and 'RK-B1-001' not in body


@pytest.mark.parametrize('path', [WEB, STREAM, MOBILE])
def test_manual_question_reaches_normal_intent(batch1_env, monkeypatch, path):
    w = batch1_env['wms']
    seen = []
    question = '请问如何手工删除入库单草稿？'

    def local(text, *args, **kwargs):
        seen.append(text)
        return {'intent': 'assistant_identity', 'params': {}}

    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a, **k: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', local)
    code, body = _post(batch1_env, 'admin', path, question)
    assert seen == [question] and code == 200 and '已拒绝' not in body
