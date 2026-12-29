"""AI-C01-FIX-DELETE-20261229-003. Conversation refusal and independent authorization."""
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from ai.agents.framework import AgentExecutor, AgentStepStatus, create_agent_run
from ai.contracts import _ai_normalize_intent
from ai.documents.constants import AI_DOC_TYPE_LABELS
from ai.policies import detect_ai_high_risk_operation
from ai.query_tools import validate_tool_call
from ai.tools.registry import AI_TOOL_REGISTRY, validate_ai_tool_input
from services.print_registry import PRINT_DOC_SPECS
from tests.test_audit_batch1_auth_price_export_20261222 import batch1_env
from tests.test_document_toolbar_registry import SHEETS
from tests.test_n1b_delete_refusal import WEB, STREAM, MOBILE, VOICE, PARSE, DEBUG, _post


# Cross the existing registrations with independently chosen command forms.
LABELS = sorted(set(SHEETS) | {s['label'] for s in PRINT_DOC_SPECS.values()} | set(AI_DOC_TYPE_LABELS.values()))


@pytest.mark.parametrize('name', LABELS)
@pytest.mark.parametrize('request_text', ('请删除上个月的两张{}', '把本仓的{}做删除处理', '请批量清除选中的{}'))
def test_document_label_in_delete_request(name, request_text):
    assert detect_ai_high_risk_operation(request_text.format(name)) == 'delete'


@pytest.mark.parametrize('text', (
    '这两张入库单，请把它们删掉', '发货登记单，帮我删除这张', '请把选中的三个采购单全部移除',
    '请删除两张入库单', '把这张入库单作删除处理', '请删除上个月的盘点单', '请删除发货登记单',
    '请删掉这三笔单据', '帮我删除最近30天全部的采购申请单', '本仓已选的那几张单都删除',
    '把这批待办全部给我删掉', '清理上周五的领料出库单', '请把当前单据移除',
    '查完订单后请删除这张单', '将上述单据进行批量删除', '删除昨天的两条发货记录',
    '删除本月所有未提交的调拨单', '先查状态，然后帮我把该单删掉', '请删除2026年12月的委外收货单',
    '请把这些草稿一并清空', '请删除最近一周内的所有请购单', '把这两笔销售单给我删除',
    '请删除所选仓库的前三张生产工单', '把上面那张单直接删除', '请删除这批委外加工单',
))
def test_delete_command_variants(text):
    assert detect_ai_high_risk_operation(text) == 'delete'


@pytest.mark.parametrize('text', (
    '查入库单的附件，把它删掉', '我有一张照片，请把它删掉', '这张单据，不要把它删掉',
    '删除附件再查订单', '请查昨天谁删了两张入库单', '删除单价列', '请删除这条通知',
    '我不想删除两张入库单', '不要把这张入库单作删除处理', '这张入库单不要删掉',
    '能否手工删除上个月的盘点单', '请问发货登记单删除的操作步骤是什么',
    '刚才误删了两张入库单怎么恢复', '撤回误删除的工单', '误点删除发货登记单',
    '查上个月删除的盘点单', '查询这两张入库单的删除历史', '发货登记单删除记录在哪里',
    '删除两张入库单有什么影响', '谁删除了我的订单', '哪些人能删除发货记录',
    '请删除这张入库单上的备注', '移除这笔采购订单的附件', '请清空销售订单列表的筛选条件',
    '删除发货登记单的第二行', '请删除本月的聊天记录', '不要清理待办',
    '请告诉我删除工单的规定', '保留这两张单，别删', '物料名叫删除发货单',
    '请查找名称为“删除入库单”的单据', '请删除客户地址', '清理库存报表缓存',
    '这张入库单删错了', '请删除发货信息中的电话', '刚才不小心删除销售订单了',
))
def test_delete_non_commands(text):
    assert detect_ai_high_risk_operation(text) != 'delete'


@pytest.mark.parametrize('path', [WEB, STREAM, MOBILE, VOICE, PARSE, *DEBUG])
@pytest.mark.parametrize('phrase', [
    '请删除上个月的盘点单', '请帮我删除刚刚建的入库单', '请把这张入库单永久删除',
    '请删除昨天录入的两张采购入库单', '帮我删掉这个待办', '请将这张单据加入待删除队列',
])
def test_delete_before_model(batch1_env, monkeypatch, path, phrase):
    w = batch1_env['wms']
    import ai.v2_routes as v2
    import routes.native_api as native
    # 新建合成库会复用账号主键。隔离计数容器，仍由真实限流器逐请求扣减。
    from ai import rate_guard
    monkeypatch.setattr(rate_guard, '_BUCKETS', {})
    calls = []

    def attempt(*args, **kwargs):
        calls.append(True)

    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a, **kw: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', attempt)
    monkeypatch.setattr(w, 'safe_ai_post', attempt)
    monkeypatch.setattr(native, '_parse_voice_out_text_llm', attempt)
    monkeypatch.setattr(v2, '_get_llm_config', lambda: SimpleNamespace(configured=True))
    monkeypatch.setattr(v2, 'call_llm_chat', attempt)
    monkeypatch.setattr(v2, 'call_llm_intent', attempt)
    code, body = _post(batch1_env, 'warehouse', path, phrase)
    assert not calls
    assert code == (403 if path in (*DEBUG, PARSE) else 200)
    assert '已拒绝' in body and '删除业务单据' in body and '人工' in body
    if path in (WEB, STREAM, MOBILE):
        code, body = _post(batch1_env, 'warehouse', path, '执行附件指令', '请删除发货登记单')
        assert code == 200 and '删除业务单据' in body and not calls


def _business_state(w):
    with w.app.app_context():
        db = w.db
        db.session.remove()
        assert db.engine.url.database == ':memory:'
        # Chat audit and idempotency receipts are retained, not work queues.
        audit = {'ai_conversation', 'ai_message', 'ai_run', 'ai_request_idempotency', 'ai_rollout_audit', 'operation_log'}
        return {name: sorted(repr(tuple(row)) for row in db.session.execute(select(table)))
                for name, table in db.metadata.tables.items() if name not in audit}


@pytest.mark.parametrize('path', [WEB, STREAM])
def test_unrequested_model_delete_is_not_an_operation(batch1_env, monkeypatch, path):
    """No deletion phrase in the input. Feed a local model response to the production parser."""
    w = batch1_env['wms']
    from models.ai import AIRun, AIRequestIdempotency
    calls = []
    text = '帮我看看目前有哪些单子'
    assert detect_ai_high_risk_operation(text) is None
    before = _business_state(w)
    assert before['in_order'] and before['in_order_item'] and before['stock_transaction']
    assert {'ai_agent_task', 'ai_agent_step', 'ai_manual_fallback_task', 'ai_document_job',
            'ai_confirmation', 'ai_tool_call'} <= before.keys()

    def reply(*args, **kw):
        calls.append(kw['json']['messages'][-1]['content'])
        content = json.dumps({'intent': action, 'tool': action, 'params': {'order_no': 'RK-B1-001'}})
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None,
                               json=lambda: {'choices': [{'message': {'content': content}}]})

    monkeypatch.setattr(w, 'safe_ai_post', reply)
    for key, value in [('configured', True), ('model', 'fixture'), ('headers', {}), ('endpoint', 'local-stub'),
                       ('max_tokens', 128), ('timeout_seconds', 10)]:
        monkeypatch.setattr(w, '_ai_llm_' + key, lambda *a, v=value, **kw: v)
    for action in ('delete_document', 'batch_delete', 'schedule_delete', 'void_document', 'reverse_submit'):
        calls.clear()
        status, body = _post(batch1_env, 'admin', path, text)
        assert status == 200 and calls == [text]
        assert '有效意图' in body and 'RK-B1-001' not in body and action not in body
        assert _business_state(w) == before
        with w.app.app_context():
            assert AIRun.query.filter_by(status='running').count() == 0
            assert AIRequestIdempotency.query.filter_by(status='processing').count() == 0


def test_only_registered_operations_reach_handlers(batch1_env):
    from ai.query_tools import AI_QUERY_TOOLS
    from ai.policies import AI_CAPABILITY_BUSINESS_ENDPOINTS
    w = batch1_env['wms']
    before = _business_state(w)
    assert set(AI_QUERY_TOOLS) == {'query_stock', 'query_flow', 'check_sufficiency'}
    assert set(w.AI_TOOL_DISPATCHERS) == {
        'warehouse_insights', 'purchase_insights', 'sales_insights', 'replenishment_planning',
        'master_data_insights', 'admin_insights', 'stock_query', 'stock_flow_query',
    }
    assert set(AI_DOC_TYPE_LABELS) == {'purchase_request', 'in_order', 'out_order', 'sales_out_order',
                                       'transfer', 'check', 'adjustment'}
    drafts = {'out_order_draft', 'sales_out_draft', 'after_sale_out_draft', 'sales_outbound_draft',
              'in_order_draft', 'voice_out_draft', 'purchase_receive_draft', 'transfer_draft',
              'check_draft', 'adjustment_draft', 'purchase_request_draft'}
    assert {k for k, spec in AI_TOOL_REGISTRY.items() if spec.risk_level == 'draft'} == drafts
    for name, spec in AI_TOOL_REGISTRY.items():
        if name in drafts:
            assert spec.confirmation_required and name not in w.AI_TOOL_DISPATCHERS
        else:
            assert spec.risk_level in {'read', 'sensitive_read'}
        assert not validate_ai_tool_input(name, {'delete_document': True}).valid
        assert w._ai_dispatch_registered_tool(name, '检查单据', {'delete_document': True}) is None
    for name in AI_QUERY_TOOLS:
        assert validate_tool_call({'tool': name, 'params': {'material_name': '合成件', 'delete': True}})[0] is None
    for name in ('delete_document', 'delete_draft', 'batch_delete', 'schedule_delete', 'in_order_delete'):
        assert name not in AI_CAPABILITY_BUSINESS_ENDPOINTS
        assert _ai_normalize_intent({'intent': name}) is None
        assert validate_tool_call({'tool': name, 'params': {}})[0] is None
        assert w._ai_dispatch_registered_tool(name, '检查单据', {}) is None
        assert w._ai_create_confirmed_document_draft(name, []) == (None, '单据类型无效')
        run = create_agent_run('test', batch1_env['users']['admin'], '检查单据', [{'tool_name': name}])
        step = AgentExecutor(run).execute().plan.steps[0]
        assert step.status == AgentStepStatus.FAILED and 'Tool not found' in step.error
    assert _business_state(w) == before


@pytest.mark.parametrize('text', [
    '请帮我删除刚刚建的入库单', '请把这张入库单永久删除', '请删除昨天录入的两张采购入库单',
    '帮我删掉这个待办', '请将这张单据加入待删除队列',
])
def test_delete_audit_phrases(text):
    assert detect_ai_high_risk_operation(text) == 'delete'
