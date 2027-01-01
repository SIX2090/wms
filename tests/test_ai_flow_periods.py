"""中文业务时段、单据时间字段、实际收货与采购交期。"""
import datetime as dt

import app as wms
import pytest
from flask_login import login_user

from ai.inventory_intents import _ai_parse_flow_time_range
from ai.read_queries import _movement_period
from tests.test_ai_text_query_regressions import ask, query_case


@pytest.fixture
def clock(monkeypatch):
    class LocalClock(dt.datetime):
        @classmethod
        def now(cls):
            return cls(2024, 3, 1, 13, 25, 59)

    monkeypatch.setattr(dt, 'datetime', LocalClock)
    return LocalClock.now()


@pytest.mark.parametrize('text, first, last', [
    ('今天', '2024-03-01', '2024-03-01'),
    ('昨日', '2024-02-29', '2024-02-29'),
    ('前天', '2024-02-28', '2024-02-28'),
    ('明天', '2024-03-02', '2024-03-02'),
    ('后天', '2024-03-03', '2024-03-03'),
    ('本周', '2024-02-26', '2024-03-01'),
    ('上周', '2024-02-19', '2024-02-25'),
    ('本月', '2024-03-01', '2024-03-01'),
    ('上个月', '2024-02-01', '2024-02-29'),
    ('最近七天', '2024-02-24', '2024-03-01'),
    ('最近三十天', '2024-02-01', '2024-03-01'),
    ('今年', '2024-01-01', '2024-03-01'),
    ('去年', '2023-01-01', '2023-12-31'),
    ('2023-11-09', '2023-11-09', '2023-11-09'),
    ('2024年2月29日', '2024-02-29', '2024-02-29'),
    ('2月29号', '2024-02-29', '2024-02-29'),
    ('2023/12/30 到 2024/1/2', '2023-12-30', '2024-01-02'),
    ('2024年2月28日至3月1日', '2024-02-28', '2024-03-01'),
    ('2024-02-28~2024-02-29', '2024-02-28', '2024-02-29'),
    ('前天到昨天', '2024-02-28', '2024-02-29'),
])
def test_movement_period(clock, text, first, last):
    start, end, label = _movement_period(f'{text}入库了哪些物料')
    assert (start.isoformat(), end.isoformat()) == (first, last)
    assert label
    left, right, _ = _ai_parse_flow_time_range(f'{text}的流水')
    assert left == dt.datetime.combine(start, dt.time.min)
    assert right == (clock if text in {'今天', '本周', '本月', '今年', '最近七天', '最近三十天'}
                     else dt.datetime.combine(end + dt.timedelta(days=1), dt.time.min))


def test_ai_parse_flow_time_range(clock):
    # 嵌在物料编码中的数字不是指定日期。
    start, end, label = _ai_parse_flow_time_range('查AX2023-12-23流水')
    assert (start, end, label) == (dt.datetime(2024, 2, 24), clock, '最近7天')


@pytest.mark.parametrize('text', [
    '2023年2月29日入库多少', '2026-04-10到2026-04-09出库多少',
    '最近零天入库多少', '最近367天待收货有哪些', '昨天和今天各入库多少',
    '2025-02-30原料仓A的A001库存流水', '2024年2月5日至2024年2月入库多少',
    '2024-03/01出库多少', '2024-04-03~的入库单有哪些',
])
def test_invalid_period_clarifies_without_default_data(query_case, text):
    result = ask(query_case, text)
    assert not result.get('cards')
    assert '请' in result['reply'] and any(word in result['reply'] for word in ('时间', '日期', '天数'))


@pytest.mark.parametrize('stream', [False, True])
def test_inclusive_document_range_excludes_other_dates_and_drafts(query_case, stream):
    for n, day in [(1, 28), (2, 29), (3, 29)]:
        wms.InOrder.query.filter_by(order_no=f'QA-IN-{n}').one().date = dt.date(2024, 2, day)
    wms.db.session.commit()
    result = ask(query_case, '2024-02-28至2024-02-29实际收货多少套？', stream)
    assert '54套' in result['reply']
    assert len(result['cards']) == 2 and 'QA-IN-3' not in str(result['cards'])
    day = ask(query_case, '2024年2月29日入库多少？', stream)
    assert '50套' in day['reply'] and len(day['cards']) == 1


def test_creation_time_never_uses_document_date_or_link(query_case):
    record = wms.InOrder.query.filter_by(order_no='QA-IN-1').one()
    record.created_at = dt.datetime(2023, 4, 5, 23, 59, 59, 999999)
    record.date = dt.date(2023, 4, 7)
    wms.InOrder.query.filter_by(order_no='QA-IN-2').one().created_at = dt.datetime(2023, 4, 6)
    wms.db.session.commit()
    by_created = ask(query_case, '按创建时间查询2023-04-05的入库单有几张？')
    assert '创建时间' in by_created['reply'] and '1 张' in by_created['reply']
    assert 'QA-IN-1' in str(by_created['cards']) and not by_created.get('actions')
    by_date = ask(query_case, '按单据日期查询2023-04-05的入库单有几张？')
    assert '没有' in by_date['reply'] and not by_date.get('cards')


def test_missing_completion_time_does_not_substitute_order_date(query_case):
    data = ask(query_case, '按完成时间查询今天的入库单有哪些？')
    assert '完成时间' in data['reply'] and not data.get('cards')
    assert '请' in data['reply'] or '无法' in data['reply']


@pytest.mark.parametrize('stream', [False, True])
def test_expected_date_uses_confirmed_line_before_header(query_case, stream):
    po = query_case[7]
    po.expected_date = dt.date.today() + dt.timedelta(days=1)
    line = wms.PurchaseOrderItem.query.filter_by(purchase_order_id=po.id).one()
    line.confirmed_receipt_date = dt.date.today() + dt.timedelta(days=2)
    wms.db.session.commit()
    result = ask(query_case, '交期在后天的采购订单有哪些？', stream)
    assert '后天' in result['reply'] and 'PO26110001' in str(result['cards'])
    assert '待收6套' in str(result['cards'])
    tomorrow = ask(query_case, '明天预计到货的采购单有哪些？', stream)
    assert '明天' in tomorrow['reply'] and not tomorrow.get('cards')


def test_supplier_intent_days_do_not_override_calendar_date(query_case):
    wms.InOrder.query.filter_by(order_no='QA-IN-1').one().date = dt.date(2023, 12, 29)
    wms.db.session.commit()
    with wms.app.test_request_context('/'):
        login_user(query_case[1])
        data = wms._ai_execute_intent('合成供应商2023-12-29送了什么货？', {
            'intent': 'query_supplier_deliveries', 'params': {'supplier': '合成供应商', 'days': 30},
        }).get_json()
    assert '2023-12-29' in data['reply'] and 'QA-IN-1' in str(data['cards'])
    assert 'QA-IN-2' not in str(data['cards']) and 'QA-IN-3' not in str(data['cards'])


def test_material_intent_uses_date_and_warehouse_even_if_model_omits_them(query_case):
    with wms.app.test_request_context('/'):
        login_user(query_case[1])
        payload = {'intent': 'stock_transactions', 'params': {'keyword': 'A001', 'days': 30}}
        past = wms._ai_execute_intent('原料仓A的A001在2023-12-29的库存流水', payload).get_json()
        assert '2023-12-29' in past['reply'] and '没有' in past['reply'] and not past.get('cards')
        recent = wms._ai_execute_intent('原料仓A的A001最近三十天流水', payload).get_json()
        assert '最近30天' in recent['reply'] and '原料仓A' in recent['reply']
        assert f'入库合计 {wms.normalize_stock_quantity(8)}套' in recent['reply'] and '共 1 笔' in recent['reply']
        assert f'入库合计 {wms.normalize_stock_quantity(108)}套' not in recent['reply']
        assert '流水创建时间' in recent['reply']


def test_business_date_request_does_not_use_ledger_timestamp(query_case):
    data = ask(query_case, '按业务发生日期查原料仓A的A001昨天库存流水')
    assert '库存台账' in data['reply'] and '业务' in data['reply']
    assert not data.get('cards')


def test_dated_flow_without_warehouse_cannot_return_recent_unrelated_rows(query_case):
    with wms.app.test_request_context('/'):
        login_user(query_case[1])
        payload = {'intent': 'stock_transactions', 'params': {'keyword': 'A001'}}
        data = wms._ai_execute_intent('A001在2023-11-20的库存流水', payload).get_json()
        assert '仓库' in data['reply'] and '请' in data['reply'] and not data.get('cards')
        all_wh = wms._ai_execute_intent('全部仓库A001在2023-11-20的库存流水', payload).get_json()
        assert '2023-11-20' in all_wh['reply'] and '没有' in all_wh['reply'] and not all_wh.get('cards')


def test_pending_order_date_does_not_use_delivery_date(query_case):
    po = query_case[7]
    po.date = dt.date(2023, 2, 14)
    po.expected_date = dt.date(2023, 2, 16)
    wms.db.session.commit()
    placed = ask(query_case, '按单据日期查2023年2月14日的待收采购订单有哪些？')
    assert '单据日期' in placed['reply'] and 'PO26110001' in str(placed['cards'])
    expected = ask(query_case, '2023年2月14日预计到货的采购订单有哪些？')
    assert '没有' in expected['reply'] and not expected.get('cards')


@pytest.mark.parametrize('stream', [False, True])
def test_explicit_period_cannot_be_replaced_by_general_chat(query_case, monkeypatch, stream):
    monkeypatch.setattr(wms, '_ai_llm_configured', lambda: True)
    monkeypatch.setattr(wms, '_ai_call_llm_intent', lambda *a, **k: {'intent': 'general_chat', 'params': {}})
    monkeypatch.setattr(wms, '_ai_call_llm_chat', lambda *a, **k: '没有依据的模型回答')
    wms.InOrder.query.filter_by(order_no='QA-IN-1').one().date = dt.date(2024, 12, 31)
    query_case[7].expected_date = dt.date(2025, 1, 1)
    wms.db.session.commit()
    data = ask(query_case, '2024年12月31日入库多少？', stream)
    assert '4套' in data['reply'] and len(data['cards']) == 1
    due = ask(query_case, '2025年1月1日预计到货的采购单有哪些？', stream)
    assert 'PO26110001' in str(due['cards']) and 'QA-IN-1' not in str(due['cards'])


def test_flow_tool_rejects_invalid_day_before_material_search(query_case):
    with wms.app.test_request_context('/'):
        login_user(query_case[1])
        result = wms._ai_flow_query_response('原料仓A的A001在2025年2月29日的流水').get_json()
        assert '日期' in result['reply'] and '请' in result['reply'] and not result.get('cards')


def test_colloquial_created_date_is_not_create_command(query_case):
    record = wms.InOrder.query.filter_by(order_no='QA-IN-1').one()
    record.created_at = dt.datetime(2024, 6, 8, 8)
    wms.db.session.commit()
    result = ask(query_case, '2024年6月8日创建了几张入库单？')
    assert '创建时间' in result['reply'] and '1 张' in result['reply']
    assert 'QA-IN-1' in str(result['cards']) and wms.InOrder.query.count() == 3
