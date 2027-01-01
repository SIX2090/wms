"""AI-C01-FIX-ABILITY-20270101. Limits apply before reading records."""
import pytest
import app as w
from flask_login import login_user
from tests.test_ai_text_query_regressions import ask, query_case


@pytest.mark.parametrize('message,profile', [
    ('给远航供应商写催交话术', False),
    ('远航供应商的供应商画像', True),
    ('合成供应商和千里供应商的供方评估', True),
    ('给千里供应商和合成供应商生成催货消息', False),
])
def test_supplier_scope_does_not_expand(query_case, message, profile):
    from ai.analysis.supplier_followup import _ai_supplier_followup_response, _ai_supplier_profile_response
    w.db.session.add(w.Supplier(code='TEST-S2', name='千里供应商'))
    w.db.session.commit()
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        fn = _ai_supplier_profile_response if profile else _ai_supplier_followup_response
        body = fn(message, force=True).get_json()
        assert '供应商' in body['reply'] and '核对' in body['reply'] and not body.get('cards'), body
        assert 'PO26110001' not in str(body)


@pytest.mark.parametrize('message', [
    '查原料仓A的紫晶轴套库存金额',
    '库存价值，物料编码BAD0009',
    '查原料仓A库存金额，限物料编码A001及ZZ3300',
])
def test_unresolved_stock_amount_does_not_total(query_case, message):
    w.set_system_setting('price_dimension_enabled', '1')
    w.db.session.commit()
    body = ask(query_case, message)
    assert '物料' in body['reply'] and '元' not in body['reply'] and not body.get('cards'), body


def test_item_amount_without_warehouse(query_case):
    w.set_system_setting('price_dimension_enabled', '1')
    w.db.session.commit()
    body = ask(query_case, '查A001库存金额')
    assert 'A001' in body['reply'] and '1080元' in body['reply'] and '全部启用仓库' in body['reply'], body


def test_two_independent_read_requests(query_case):
    body = ask(query_case, '查原料仓A的A001库存；再查采购订单PO26110001已入库及未入库多少')
    assert '原料仓A' in body['reply'] and '库存 8套' in body['reply'], body
    assert 'PO26110001' in body['reply'] and '已入库4套' in body['reply'].replace(' ', ''), body
    assert w.InOrder.query.count() == 3

@pytest.mark.parametrize('message,parts', [
    ('每件产品需要2米材料，生产10件，增加10%损耗，另外准备5米备用，目前库存还有8米，需要采购多少？',
     ['基础需求20米', '损耗2米', '5米备用', '共需27米', '已有8米', '还需采购19米']),
    ('十箱，每箱二十件，另加五件，一共多少件？', ['205件']),
    ('两箱半，每箱10套，共多少套？', ['25套']),
    ('两箱半，每箱5件，共多少件？', ['核对', '单位']),
    ('三箱，每箱六件，另加五套，共多少件？', ['核对', '单位']),
])
def test_explicit_supply_and_packaging(query_case, message, parts):
    body = ask(query_case, message)
    assert all(part in body['reply'].replace(' ', '') for part in parts), body
    assert not w.AIDocumentJob.query.count()


@pytest.mark.parametrize('message', [
    '今天仓库收货情况怎么样？', '今天实际收了多少货？', '帮我统计今天真正入账的货。',
])
def test_spoken_actual_receipts(query_case, message):
    body = ask(query_case, message)
    assert '仅统计已完成' in body['reply'] and '54套' in body['reply'].replace(' ', ''), body
    assert 'QA-IN-3' not in str(body)


def test_stock_kit_real_numbers(query_case):
    from tests.test_ai_business_edges import _outsourcing
    _outsourcing(query_case)
    body = ask(query_case, '原料仓A按A001的BOM版本V2生产2套，A004还缺多少套？')
    for term in ['原料仓A', 'A001', 'V2', 'A004', '需6套', '可用3套', '缺3套', '最多可产1套']:
        assert term in body['reply'].replace(' ', ''), body
