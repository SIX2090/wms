"""五个 AI 高风险入口局部抽取的行为契约，保留原入口和事务测试。"""
from types import SimpleNamespace

import pytest

from ai.documents.matching import _ai_confirmation_key_items
from ai.documents.review_evidence import _ai_confirmation_actions
from ai.documents.vision_parsing import _is_valid_document_extract
from ai.material_lookup import _ai_intent_material_params
from ai.streaming import _ai_stream_messages
from tests.test_ai_text_query_regressions import query_case  # noqa: F401


def test_ai_confirmation_key_items():
    """AI-R01，采购申请与其他入库须对换序不敏感，但不能丢失同料重复行。"""
    matched = [
        {'material': SimpleNamespace(id='12'), 'quantity': 1.0},
        {'material': SimpleNamespace(id=2), 'quantity': '2.1234567'},
        {'material': SimpleNamespace(id=2), 'quantity': 0.5},
        {'material': SimpleNamespace(id=2), 'quantity': 0.5},
    ]
    expected = [(2, 0.5), (2, 0.5), (2, 2.123457), (12, 1.0)]
    assert _ai_confirmation_key_items(matched) == expected
    assert _ai_confirmation_key_items(matched[::-1]) == expected
    assert _ai_confirmation_key_items(matched[:-1]) == [(2, 0.5), (2, 2.123457), (12, 1.0)]
    assert matched[0]['material'].id == '12'


def test_ai_confirmation_actions():
    """AI-R08-F02，同内容到货先展示旧草稿，独立到货仍必须进入确认页。"""
    payload = {'document_job_id': 13}
    action = {'label': '确认识别结果', 'url': '/confirm/demo', 'payload': payload}
    actions, hint = _ai_confirmation_actions(action.copy(), None)
    assert actions == [action]
    assert hint == ''
    previous = {'order_no': 'RK-008', 'url': '/in_order/8'}
    actions, hint = _ai_confirmation_actions(action.copy(), previous)
    assert actions == [
        {'label': '查看原草稿（RK-008）', 'url': '/in_order/8'},
        {'label': '确认并作为新到货建稿', 'url': '/confirm/demo', 'payload': payload},
    ]
    assert '相同内容草稿 RK-008' in hint
    assert '同一条通知补传' in hint and '确认页勾选确认后建新稿' in hint


@pytest.mark.parametrize('doc,expected', [
    (None, False),
    (['送货单'], False),
    ({'document_type': 'label'}, False),
    ({'document_type': 'other', 'supplier': '合成供应商', 'items': []}, False),
    ({'document_type': 'in_order', 'order_no': 'RK-008'}, False),
    ({'document_type': 'in_order', 'items': [{'code': 'A001', 'quantity': 2}]}, True),
    ({'document_type': ' LABEL ', 'items': [{'raw': '轴承 2 套'}]}, True),
])
def test_is_valid_document_extract(doc, expected):
    """AI-C07，只有表头或标签时不能进入明细匹配。"""
    assert _is_valid_document_extract(doc) is expected


def test_ai_intent_material_params(query_case):
    """AI-C02，使用真实双仓和物料查询，复核明确仓库、按最长别名补仓和关键词回退。"""
    _, _, wa, wb, material, other, *_ = query_case
    explicit = {'keyword': '  A001  ', 'warehouse': wb.name}
    params, keyword = _ai_intent_material_params(
        '原料仓A库存', 'query_material', {'params': explicit},
    )
    assert params == {'keyword': '  A001  ', 'warehouse': wb.name}
    assert keyword == material.code

    inferred = {'keyword': 'A004'}
    params, keyword = _ai_intent_material_params(
        '原料 仓A库房A001库存', 'stock_transactions', {'params': inferred},
    )
    assert params == inferred == {'keyword': other.code, 'warehouse': wa.name}
    assert keyword == material.code

    params, keyword = _ai_intent_material_params('WB库存', 'stock_alerts', {})
    assert params == {'warehouse': wb.name}
    assert keyword == ''

    params, keyword = _ai_intent_material_params(
        '查询 A004 库存', 'query_material', {'params': {'keyword': '未命中词'}},
    )
    assert params == {'keyword': '未命中词'}
    assert keyword == other.code


def test_ai_stream_messages():
    """AI-C01，系统约束位于历史之前，本轮问题仅追加一次，下一请求不继承上次消息。"""
    history = [{'role': 'user', 'content': '原料仓A还有多少库存？'}]
    messages = _ai_stream_messages('合成系统约束。', history, '那成品仓B呢？')
    assert messages[0]['role'] == 'system'
    assert messages[0]['content'].startswith('合成系统约束。')
    assert '不要编造' in messages[0]['content']
    assert messages[1:] == [
        {'role': 'user', 'content': '原料仓A还有多少库存？'},
        {'role': 'user', 'content': '那成品仓B呢？'},
    ]
    assert history == [{'role': 'user', 'content': '原料仓A还有多少库存？'}]
    second = _ai_stream_messages('其他约束。', [], '怎样查物料？')
    assert len(second) == 2
    assert second[0]['content'].startswith('其他约束。')
    assert second[1] == {'role': 'user', 'content': '怎样查物料？'}
