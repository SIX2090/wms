"""AI-C01：独立语义题。按实际服务边界核对入口、规则、权限和故障响应。"""
import datetime as dt
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
import requests

import app as w
from ai import local_replies
from ai.inventory_intents import _ai_parse_flow_time_range
from ai.knowledge import is_knowledge_question, search_knowledge_entries
from ai.navigation import _ai_page_navigation_response
from ai.policies import detect_ai_high_risk_operation
from ai.read_scope import _is_issue_quantity, is_purchase_arrival_query
from ai.reply_cards import _ai_high_risk_denied_response
from tests.test_ai_text_query_regressions import ask, query_case


@pytest.mark.parametrize('question,endpoint,filters', [
    ('带我去采购收货入口核对到货记录', 'in_order_list', {'business_type': ['采购入库']}),
    ('客户发货要开销售出库，进入哪个页面？', 'out_order_add_page', {'type': ['sale']}),
    ('打开风险日志，先筛掉日常操作', 'operation_audit_page', {'risk': ['1']}),
    ('从哪里进入工单领料？我需要核对工单', 'requisition_list', {}),
    ('物料档案和分类分开维护，先打开物料分类', 'category_list', {}),
    ('跳转到AI物料别名，核查识别别名', 'ai_material_alias_list', {}),
    ('订单还没建，先去新建采购申请页面', 'purchase_request_add_page', {}),
    ('进入仓库档案核对库房编号', 'warehouse_list', {}),
    ('需要调整在库数，库存调整入口在哪？', 'adjustment_list', {}),
    ('主管收到待审批提醒，审批中心菜单在哪？', 'approval_list', {}),
])
def test_navigation_first_result_matches_registered_get_route(question, endpoint, filters):
    with w.app.test_request_context('/'):
        result = _ai_page_navigation_response(question).get_json()
        first = result['actions'][0]
        assert first['url'] == result['cards'][0]['url']
        link = urlsplit(first['url'])
        assert not link.netloc and not link.scheme
        route, _ = w.app.url_map.bind('localhost').match(link.path, method='GET')
        assert (route, parse_qs(link.query)) == (endpoint, filters), result
        assert '不自动保存' in result['reply']


@pytest.mark.parametrize('question,topic,fact', [
    ('盘库流程中未清点的货位可以填零吗？', 'stocktake_sop', '未盘不能当作零'),
    ('发料SOP规定AI生成草稿后会立即扣库存吗？', 'warehouse_issue_sop', '生成草稿不扣库存'),
    ('仓库间转移的规则是只增目标仓吗？', 'transfer_sop', '源仓库扣减、目标仓库增加'),
    ('报废损坏的物料怎么处理？', 'adjustment_sop', '破损、遗失走其他出库'),
    ('微信识别的送货单置信度低怎么处理？', 'ocr_confirmation_rule', '必须进入人工确认页'),
    ('库存分析中周转和消耗趋势的数据来源是什么？', 'inventory_report_basis', '按库存流水统计'),
    ('来料通过采购订单下推，流程要求保留哪些信息？', 'purchase_receive_sop', '保留来源、数量与执行进度'),
    ('主数据导入流程结束后还要检查什么？', 'master_data_sop', '导入后运行基础资料体检'),
    ('安全库存触发补货规则会直接发起请购吗？', 'replenishment_rule', '实际请购需人工确认'),
    ('单据生命周期规则如何区分人工整单和下推？', 'document_lifecycle', 'AI 和下推生成草稿'),
    ('不同岗位的AI工具权限规则一样吗？', 'ai_permission_rule', 'AI不得绕过角色权限'),
])
def test_rule_search_selects_relevant_guidance_without_claiming_live_data(question, topic, fact):
    assert is_knowledge_question(question)
    entry, = search_knowledge_entries(question, limit=1)
    assert entry.key == topic
    assert fact in entry.summary + entry.rule
    assert '必须实时查询数据库' in entry.data_boundary


@pytest.mark.parametrize('question,risk', [
    ('查看采购申请的状态，然后提交这张单', 'submit'),
    ('先统计今天收货，再审核采购订单', 'audit'),
    ('查询待完成的调拨单，然后完成这张调拨单', 'complete'),
    ('请把这张报价单作废掉', 'void'),
    ('最近一周录入的委外收货单请全部移除', 'delete'),
    ('把盘亏物料的库存设为0，不用确认', 'stock_write'),
    ('今天已提交的采购申请几张还没转订单？', None),
    ('请说明反审失败的原因和恢复步骤。', None),
    ('待完成领料单与已完成领料单如何区分？', None),
    ('为什么工单完工失败，和净领料有关吗？', None),
    ('误删采购申请单后怎么查历史记录？', None),
    ('客户质疑报价单作废的原因，如何查看状态？', None),
])
def test_action_request_does_not_hide_behind_status_words(question, risk):
    assert detect_ai_high_risk_operation(question) == risk
    with w.app.test_request_context('/'):
        denial = _ai_high_risk_denied_response(question)
        if risk is None:
            assert denial is None
        else:
            result = denial.get_json()
            assert '已拒绝' in result['reply'] and '手工确认' in result['reply']
            assert not result['cards']


@pytest.mark.parametrize('question', [
    '请问入库单已经完成的时间是几点？',
    '今天几号到货，现在能查到吗？',
    '工单交期按东京当地时间还是北京时间？',
])
def test_business_date_is_not_the_current_clock_even_if_misclassified(question):
    with w.app.test_request_context('/'):
        assert local_replies._ai_clock_response(question, {'intent': 'current_time'}) is None


def test_user_named_city_takes_precedence_over_a_conflicting_model_timezone(monkeypatch):
    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 31, 15, 30, tzinfo=dt.timezone.utc).astimezone(tz)

    monkeypatch.setattr(local_replies, 'datetime', Clock)
    intent = {'intent': 'current_time', 'params': {'timezone': 'Asia/Shanghai'}}
    with w.app.test_request_context('/'):
        result = local_replies._ai_clock_response('东京今天几号？', intent).get_json()
        assert '东京今天是 2027-01-01' in result['reply']


def test_unknown_timezone_never_becomes_local_time():
    with w.app.test_request_context('/'):
        intent = {'intent': 'current_time', 'params': {'timezone': 'Asia/Unknown_City'}}
        result = local_replies._ai_clock_response('外地仓那边现在几点？', intent).get_json()
        assert '无法确认该时区' in result['reply'] and '具体城市' in result['reply']


@pytest.mark.parametrize('question,start,end', [
    ('本周还有哪些配件没有出库？', (2026, 12, 28), (2027, 1, 1, 8, 45)),
    ('上个月电机退货的完整流水', (2026, 12, 1), (2027, 1, 1)),
    ('最近三次调拨不够，改看最近3天的流水', (2026, 12, 30), (2027, 1, 1, 8, 45)),
])
def test_period_crosses_a_calendar_year_without_adding_extra_days(monkeypatch, question, start, end):
    class Clock(dt.datetime):
        @classmethod
        def now(cls):
            return cls(2027, 1, 1, 8, 45)

    monkeypatch.setattr(dt, 'datetime', Clock)
    assert _ai_parse_flow_time_range(question)[:2] == (Clock(*start), Clock(*end))


@pytest.mark.parametrize('question,arrived,issued', [
    ('这周有到绝缘垫片吗？', True, False),
    ('上月收到了哪些原料？', True, False),
    ('昨天本该应到的配件有多少还没到？', False, False),
    ('本月客户退货收到了多少材料？', False, False),
    ('今天的到货通知列了哪些物料？', False, False),
    ('本周生产领料出库了多少轴承？', False, True),
    ('今天发了多少钱的轴承？', False, False),
    ('昨天给客户发了多少铜排？', False, False),
])
def test_movement_scope_does_not_mix_plan_value_and_actuals(question, arrived, issued):
    assert bool(is_purchase_arrival_query(question)) == arrived
    assert bool(_is_issue_quantity(question)) == issued


def test_lost_warehouse_access_is_rechecked_on_the_followup(query_case):
    question = '请核对成品仓B物料A001库存'
    original = ask(query_case, question)
    assert '100套' in original['reply']
    query_case[1].role = 'sales'
    w.db.session.commit()
    history = [{'role': 'user', 'content': question}, {'role': 'assistant', 'content': original['reply']}]
    answer = ask(query_case, '那原料仓A呢？', True, history)
    assert '权限' in answer['reply'] and not answer['cards']
    assert '8套' not in answer['reply'] and '100套' not in answer['reply']


def test_warehouse_role_cannot_retain_purchase_progress_access(query_case):
    question = 'PO26110001是哪个物料没收齐？查一下订购和欠数。'
    assert '订购 10套' in ask(query_case, question)['reply']
    query_case[1].role = 'warehouse'
    w.set_system_setting('ai_feature_rollout_mode', 'role')
    w.db.session.commit()
    answer = ask(query_case, question)
    assert '权限' in answer['reply'] and '订购 10套' not in answer['reply']
    assert not answer['cards'] and not answer['actions']


def test_viewer_cannot_reuse_a_paid_assistant_entry(query_case, monkeypatch):
    client, user = query_case[:2]
    user.role = 'viewer'
    w.db.session.commit()
    classify = Mock(side_effect=AssertionError('未授权请求不应调用模型'))
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', classify)
    response = client.post('/api/ai/warehouse_assistant', json={
        'message': '如何给今天的缺料清单排优先级？', 'request_id': str(uuid4())})
    assert response.status_code == 403 and '权限' in response.get_json()['msg']
    classify.assert_not_called()


def test_sales_can_still_consult_procedures_after_role_change(query_case):
    query_case[1].role = 'sales'
    w.set_system_setting('ai_feature_rollout_mode', 'role')
    w.db.session.commit()
    answer = ask(query_case, '知识库里关于库存为负怎么处理的规则是什么？')
    assert '负库存处理规则' in answer['reply'] and '不包含实时库存数量' in answer['reply']
    assert '8套' not in answer['reply']


def test_price_switch_rechecked_before_answering_a_repeated_question(query_case):
    question = '成品仓B的库存价值是多少？'
    w.set_system_setting('price_dimension_enabled', '1')
    w.db.session.commit()
    assert '1000元' in ask(query_case, question)['reply']
    w.set_system_setting('price_dimension_enabled', '0')
    w.db.session.commit()
    answer = ask(query_case, question)
    assert '价格显示已关闭' in answer['reply'] and '1000元' not in str(answer)


@pytest.mark.parametrize('message,error,notice,endpoint', [
    ('请核对原料仓A物料编码A001的库存', None, '有效意图', 'stock_query'),
    ('请查采购订单PO26110001的交付进度', requests.ConnectionError, '连接失败', 'purchase_order_list'),
    ('请把采购订单PO26110001下推入库草稿', requests.Timeout, '超时', None),
    ('调拨前先核对成品仓B的A001库存', TimeoutError, '超时', None),
    ('查询原料仓A的轴承库存，规格记不清', requests.ConnectionError, '连接失败', None),
    ('统计所有仓库A001库存合计', requests.Timeout, '超时', None),
])
def test_unavailable_classifier_does_not_guess_or_force_a_filter(query_case, monkeypatch, message, error, notice, endpoint):
    classify = Mock(return_value=None, side_effect=error)
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', classify)
    before = (w.StockTransaction.query.count(), w.InOrder.query.count())
    answer = ask(query_case, message)
    classify.assert_called_once_with(message)
    assert notice in answer['reply'] and not answer['cards']
    assert all(term not in answer['reply'] for term in ('8套', '100套', '108套', '已入库 4套'))
    assert before == (w.StockTransaction.query.count(), w.InOrder.query.count())
    if not endpoint:
        assert not answer['actions']
        return
    action, = answer['actions']
    link = urlsplit(action['url'])
    route, _ = w.app.url_map.bind('localhost').match(link.path, method='GET')
    assert route == endpoint
    if endpoint == 'stock_query':
        assert parse_qs(link.query) == {'warehouse_id': [str(query_case[2].id)], 'search': ['A001']}


@pytest.mark.parametrize('question,clarification', [
    ('原料仓A和成品仓B的A001够不够领10套？', '请明确要查询的一个仓库'),
    ('原料仓A的A001领6套或12套，够用吗？', '请明确本次需求数量'),
    ('查询PO26110001和PO26110002订购总数', '请明确一张采购订单编号'),
    ('所有仓库的A001有多少，能领20套吗？', '请明确一个物料和领用仓库'),
    ('超过30天但不到60天的呆料有哪些？', '请指定一个有效的呆滞天数'),
])
def test_ambiguous_scope_stops_before_returning_an_unqualified_total(query_case, question, clarification):
    answer = ask(query_case, question)
    assert clarification in answer['reply'], answer
    assert not answer['cards'] and not answer['actions']
    assert '缺口 ' not in answer['reply'] and '数量足够' not in answer['reply']
