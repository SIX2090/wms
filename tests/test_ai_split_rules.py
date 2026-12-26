"""通过原 app 命名验证 AI 入口拆分前后的数据、路由分组和幂等语义。"""
from types import SimpleNamespace

import pytest
from werkzeug.routing import Rule

import app as w
from tests.test_ai_text_query_regressions import query_case  # noqa: F401


def test_ai_business_context_text(query_case):
    """合成库中只给出启用仓和有物料的分类，第二次读取反映本次变更。"""
    first, second = query_case[4:6]
    used = w.MaterialCategory(code='317', name='合成轴承类')
    empty = w.MaterialCategory(code='318', name='合成空分类')
    hidden = w.Warehouse(code='WZ', name='合成停用仓', status='inactive')
    w.db.session.add_all([used, empty, hidden])
    w.db.session.flush()
    first.category_id = used.id
    w.db.session.flush()
    text = w._ai_business_context_text()
    assert '仓库：原料仓A(WA)（默认）、成品仓B(WB)' in text
    assert '合成停用仓' not in text
    assert '317=合成轴承类(1个)' in text and '合成空分类' not in text
    assert '物料总数：2 个' in text and 'LPY' in text
    second.category_id = used.id
    w.db.session.flush()
    refreshed = w._ai_business_context_text()
    assert '317=合成轴承类(2个)' in refreshed
    assert '物料总数：2 个' in refreshed


def test_ai_context_purchase_order_id():
    assert w._ai_context_purchase_order_id() is None
    assert w._ai_context_purchase_order_id({'page_url': '/purchase_order/42?line=7'}) == 42
    assert w._ai_context_purchase_order_id({'page_url': '/purchase_order/00091'}) == 91
    assert w._ai_context_purchase_order_id({'page_url': '/purchase_order/add?id=42'}) is None
    assert w._ai_context_purchase_order_id({'page_url': '/sales_order/42'}) is None


@pytest.mark.parametrize('path,group', [
    ('/API/AI/warehouse_assistant', 'AI助手'),
    ('/api/stocktake', '原生接口'),
    ('/mobile/api/scan', '移动扫码'),
    ('/material/api/query', '物料'),
    ('/api/suppliers', '基础资料'),
    ('/api/purchase_order/42', '采购'),
    ('/api/subcontract/42', '委外'),
    ('/report/api/inventory', '查询报表'),
    ('/api/share_order', '打印分享'),
    ('/api/field_config/order', '字段配置'),
    ('/api/barcode/resolve', '标签条码'),
    ('/api/wechat_helper/health', '微信助手'),
    ('/api/unknown', '其他'),
])
def test_ai_api_route_group(path, group):
    assert w._ai_is_api_route(Rule(path, endpoint='sample'))
    assert w._ai_api_route_group(path) == group


def test_ai_is_api_route():
    assert not w._ai_is_api_route(Rule('/api/<path:filename>', endpoint='static'))
    assert not w._ai_is_api_route(Rule('/material/list', endpoint='material_list'))
    assert not w._ai_is_api_route(Rule('/apiary/list', endpoint='apiary'))
    assert w._ai_is_api_route(next(w.app.url_map.iter_rules('ai.warehouse_assistant')))


def test_ai_override_value():
    assert w._ai_override_value(None, 'model') is None
    assert w._ai_override_value({}, 'model') is None
    assert w._ai_override_value({'model': None}, 'model') == ''
    assert w._ai_override_value({'model': '  '}, 'model') == ''
    assert w._ai_override_value({'model': '  local  '}, 'model') == 'local'


def test_ai_strip_general_chat_marker():
    assert w._ai_strip_general_chat_marker(' 问GPT：， 问题一 ') == '问题一'
    assert w._ai_strip_general_chat_marker('通用聊天: 解释流程') == '解释流程'
    assert w._ai_strip_general_chat_marker('怎样使用AI聊天') == '怎样使用AI聊天'
    assert w._ai_strip_general_chat_marker(None) == ''


def test_ai_should_try_general_chat():
    assert w._ai_should_try_general_chat('如何整理会议纪要？')
    for message in ('', '查库存', '今天缺货吗', '还能用几天', 'STAGE4', 'A PP 怎么用'):
        assert not w._ai_should_try_general_chat(message)


def test_ai_should_try_llm_document():
    for message in ('请 GPT 识别送货单', 'Ai识别', '大模型识别', '智能识别'):
        assert w._ai_should_try_llm_document(message)
    assert not w._ai_should_try_llm_document('查看已识别的单据')
    assert not w._ai_should_try_llm_document(None)


def test_ai_task_priority_label():
    assert [w._ai_task_priority_label(v) for v in (54, 55, 74, 75, 89, 90)] == [
        'P3', 'P2', 'P2', 'P1', 'P1', 'P0',
    ]


def test_ai_percentile():
    values = ['21', 2.9, None, 7, 15]
    assert w._ai_percentile(values, 0.5) == 15
    assert w._ai_percentile(values, -1) == 2
    assert w._ai_percentile(values, 2) == 21
    assert w._ai_percentile([None], 0.95) == 0
    assert values == ['21', 2.9, None, 7, 15]


def test_ai_prelaunch_add_check():
    checks = []
    w._ai_prelaunch_add_check(checks, 'settings', '参数', 'ok', '正常')
    w._ai_prelaunch_add_check(checks, 'role', '角色', 'warning', '待核对',
                              action_label='查看', action_url='/roles', severity='high')
    assert checks == [
        {'code': 'settings', 'title': '参数', 'status': 'ok', 'detail': '正常',
         'action_label': '', 'action_url': '', 'severity': 'medium'},
        {'code': 'role', 'title': '角色', 'status': 'warning', 'detail': '待核对',
         'action_label': '查看', 'action_url': '/roles', 'severity': 'high'},
    ]


def test_ai_draft_business_key_from_items():
    """AI-R01，业务键保留同料多行，顺序不变更身份，换仓会变更身份。"""
    items = [(SimpleNamespace(id=9), '1.2345678'), ('2', 4), [2, 1], (2, 1)]
    expected = {'items': [(2, 1.0), (2, 1.0), (2, 4.0), (9, 1.234568)], 'warehouse': '甲'}
    assert w._ai_draft_business_key_from_items(items, {'warehouse': '甲'}) == expected
    assert w._ai_draft_business_key_from_items(items[::-1], {'warehouse': '甲'}) == expected
    assert w._ai_draft_business_key_from_items(items, {'warehouse': '乙'}) != expected
    assert w._ai_draft_business_key_from_items([(9, '无效'), (8,)]) == {'items': [(9, 0)]}


def test_ai_draft_identity_extra():
    """AI-R01，重复消息优先于任务、确认凭据与请求标识，且保留原业务字段。"""
    extra = {'warehouse': '甲'}
    identity = w._ai_draft_identity_extra
    assert identity(extra=extra, external_message_id=' msg ', document_job_id=9,
                    confirmation_token='t', request_id='r') == {'warehouse': '甲', 'external_message_id': 'msg'}
    assert identity(external_message_id=' ', document_job_id='09',
                    confirmation_token='t', request_id='r') == {'document_job_id': 9}
    assert identity(document_job_id='bad', confirmation_token='t' * 70,
                    request_id='r') == {'confirmation_token': 't' * 64}
    assert identity(confirmation_token=' ', request_id='r' * 125) == {'request_id': 'r' * 120}
    assert identity(external_message_id='m' * 125) == {'external_message_id': 'm' * 120}
    assert identity(extra=extra) == {'warehouse': '甲'}
    assert extra == {'warehouse': '甲'}
