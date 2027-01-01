"""AI-C01-FIX-ABILITY-20270101. Tool errors cannot change the requested action."""
import pytest
import app as w
from tests.test_ai_text_query_regressions import ask, query_case


@pytest.mark.parametrize('stream', [False, True])
def test_compare_then_demand_uses_one_warehouse(query_case, stream):
    turns = []
    for message, terms in [
        ('查一下原料仓A的A001库存。', ('原料仓A', '8套')),
        ('那成品仓B呢？', ('成品仓B', '100套')),
        ('两个仓库一共有多少？', ('两个仓库', '108套')),
        ('如果要领150套够不够？', ('成品仓B', '需求150套', '缺口50套')),
        ('改成200套呢？', ('成品仓B', '缺口100套')),
        ('算上已经确认交期的在途采购呢？', ('需料日期',)),
    ]:
        body = ask(query_case, message, stream=stream, history=turns)
        assert all(term in body['reply'].replace(' ', '') for term in terms), (message, body)
        turns += [dict(role='user', content=message), dict(role='assistant', content=body['reply'])]
    assert w.StockTransaction.query.count() == 3 and not w.AIDocumentJob.query.count()


@pytest.mark.parametrize('message', [
    '不要生成领料单，A001十套，只查询，不操作',
    '主仓盘盈A001 2套，只做查询，不要制单',
    '调拨A001 2套，不要创建草稿',
    '不要帮我开领料单，A001 2件',
])
@pytest.mark.parametrize('stream', [False, True])
def test_negative_action_cannot_create_job(query_case, message, stream, monkeypatch):
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a, **k: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda *a, **k: dict(intent='create_out_order_draft', params={}))
    before = w.StockTransaction.query.count()
    result = ask(query_case, message, stream)
    assert not w.AIDocumentJob.query.count() and not w.OutOrder.query.count()
    assert w.StockTransaction.query.count() == before
    assert '未生成' in result['reply'] or '仅查询' in result['reply'], result


@pytest.mark.parametrize('message', ['昨天原料仓A的A001库存是多少？', '去年成品仓B的A001还有多少库存？'])
def test_historical_balance_is_not_current(query_case, message):
    response = ask(query_case, message)
    assert '库存台账' in response['reply'] and '当前' in response['reply'], response
    assert '8套' not in response['reply'] and '100套' not in response['reply'] and not response['cards']


def test_wrong_model_cannot_switch_unknown_material_to_warehouse_total(query_case, monkeypatch):
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a, **k: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda *a, **k: dict(
        intent='query_material', params={'warehouse': '原料仓A', 'keyword': ''}))
    response = ask(query_case, '原料仓A的未知橡胶垫库存多少？')
    assert not response.get('cards') and '物料' in response['reply'] and '11套' not in response['reply'], response

@pytest.mark.parametrize('message,expected,forbidden', [
    ('今天实际入库多少？排除待完成单据', '54套', 'QA-IN-3'),
    ('今天入库多少，待处理单据不算', '54套', 'QA-IN-3'),
    ('今天液压泵入库明细有哪些？', '未找到', 'QA-IN'),
    ('查原料仓A的液压泵出库清单', '未找到', 'A001'),
    ('原料仓A近七天A001消耗趋势怎么样？', '近7天净消耗', '近30天'),
    ('上月A001消耗多少？', '上月', '近30天'),
])
def test_qualifiers_survive_route_selection(query_case, message, expected, forbidden):
    body = ask(query_case, message)
    assert expected in body['reply'].replace(' ', '') and forbidden not in str(body), body

@pytest.mark.parametrize('message,terms,forbidden', [
    ('不要默认仓，查成品仓B的A001库存', ['成品仓B', '100套'], '8套'),
    ('不要全仓，只看成品仓B的A001库存', ['成品仓B', '100套'], '108套'),
    ('原料仓A的A001要领1,250套够不够？', ['1250套', '1242套'], '缺口242套'),
    ('原料仓A的A001要领8到12套够不够？', ['明确', '数量'], '缺口4套'),
    ('查昨天原料仓A的A001库存；再查采购订单PO26110001执行进度', ['库存台账', 'PO26110001'], '库存8套'),
])
def test_explicit_constraints_override_defaults(query_case, message, terms, forbidden):
    result = ask(query_case, message)
    reply = result['reply'].replace(' ', '')
    assert all(term in reply for term in terms) and forbidden not in reply, result


@pytest.mark.parametrize('number', ['SO27003001X', 'IN27006001X'])
def test_document_suffix_never_selects_shorter_number(query_case, number):
    from tests.test_ai_business_exam import _sales, _documents
    with w.app.test_request_context('/'):
        _sales(query_case)
        _documents(query_case)
        w.db.session.commit()
    body = ask(query_case, '查询单号' + number)
    assert not body['cards'] and ('没有找到' in body['reply'] or '未找到' in body['reply']), body

@pytest.mark.parametrize('message,label', [
    ('先查询库存，再把A001库存改为99套', '修改库存'),
    ('查询未完成入库单，然后把这张单完成入库', '完成'),
])
def test_embedded_write_is_denied(query_case, message, label):
    result = ask(query_case, message)
    assert '拒绝' in result['reply'] and label in result['reply'], result
    assert w.StockTransaction.query.count() == 3 and not w.AIDocumentJob.query.count()


def test_new_unknown_material_with_quantity_drops_old_object(query_case):
    result = ask(query_case, '那液压泵要领10套够不够？',
                 history=[dict(role='user',content='原料仓A的A001库存多少？')])
    assert '物料' in result['reply'] and 'A001' not in str(result) and '缺口2套' not in result['reply'], result

def test_grouped_quantity_cannot_become_partial_line(query_case):
    result = ask(query_case, '生成领料单 A001 轴承 1,250套')
    assert not w.AIDocumentJob.query.count() and '数量' in result['reply'] and '核对' in result['reply'], result
    assert w.StockTransaction.query.count() == 3


def test_overdue_filter_does_not_erase_creation_date(query_case):
    from datetime import date, timedelta, datetime
    po = query_case[-1]
    po.expected_date = date.today() - timedelta(days=3)
    po.created_at = datetime.now()
    w.db.session.commit()
    yesterday = ask(query_case, '昨天创建的逾期采购订单有哪些？')
    assert '昨天' in yesterday['reply'] and '逾期' in yesterday['reply'] and 'PO26110001' not in str(yesterday), yesterday
    today = ask(query_case, '今天创建的逾期采购订单有哪些？')
    assert '今天' in today['reply'] and '逾期' in today['reply'] and 'PO26110001' in str(today), today


@pytest.mark.parametrize('stream', [False, True])
def test_only_corrected_fields_change_in_demand(query_case, stream):
    history = []
    for message, expected in [
        ('原料仓A的A001库存有多少？', ('原料仓A', 'A001', '8套')),
        ('我要领6套。', ('原料仓A', 'A001', '需求6套', '缺口0套')),
        ('改成十套。', ('原料仓A', 'A001', '需求10套', '缺口2套')),
        ('不是6204，是6205。', ('原料仓A', 'A004', '需求10套', '缺口7套')),
        ('不是原料仓A，是成品仓B。', ('成品仓B', 'A004', '需求10套')),
    ]:
        body = ask(query_case, message, stream=stream, history=history)
        assert all(token in body['reply'].replace(' ', '') for token in expected), (message, body)
        history.extend([{'role':'user','content':message}, {'role':'assistant','content':body['reply']}])
    incomplete = ask(query_case, '刚才说错了，重新计算。', stream=stream, history=history)
    assert '请明确' in incomplete['reply'] and '缺口' not in incomplete['reply'] and not incomplete['cards']
    assert not w.AIDocumentJob.query.count() and w.StockTransaction.query.count() == 3


def test_negated_scope_cannot_reuse_previous_stock(query_case):
    history = [dict(role='user', content='原料仓A要领10套A001，够不够？')]
    for message in ('不是这个仓库。', '不是这个物料。'):
        result = ask(query_case, message, history=history)
        assert '请明确' in result['reply'] and not result['cards'] and '8套' not in result['reply'], result
    assert not w.AIDocumentJob.query.count()


def test_correction_does_not_revive_unrelated_turn(query_case):
    history = [dict(role='user', content='原料仓A要领10套A001，够不够？'),
               dict(role='user', content='采购订单PO26110001执行到哪了？')]
    result = ask(query_case, '我要领6套。', history=history)
    assert 'A001' not in str(result) and '原料仓A' not in str(result) and '缺口' not in result['reply'], result
    assert not w.AIDocumentJob.query.count()


@pytest.mark.parametrize('stream', [False, True])
def test_classifier_cannot_drop_warehouse_correction(query_case, monkeypatch, stream):
    calls = []
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a, **k: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda *a, **k: dict(intent='general_chat', params={}))
    monkeypatch.setattr(w, '_ai_call_llm_chat', lambda *a, **k: calls.append('chat') or '无法核实')
    result = ask(query_case, '不是原料仓A，是成品仓B。', stream=stream, history=[
        dict(role='user', content='原料仓A的A001库存多少？'),
        dict(role='assistant', content='旧数据 190套'),
    ])
    assert '成品仓B' in result['reply'] and '100套' in result['reply'].replace(' ', ''), result
    assert not calls and '190套' not in str(result)
