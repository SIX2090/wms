"""AI-C01-FIX-ABILITY-20270101 / AI-C01-FIX-QUANTITY-20270101. Additional read-scope controls."""
import pytest
import app as w

from ai.policies import detect_ai_high_risk_operation
from ai.quantity_reasoning import arithmetic_reply
from tests.test_ai_text_query_regressions import ask, query_case


@pytest.mark.parametrize('prompt,history,expected,forbidden', [
    ('原料仓A需要A004 8套，缺口多少？', [], ['原料仓A', '缺口5套'], ['100套']),
    ('改为11套呢', ['原料仓A查A001库存'], ['原料仓A', '缺口3套'], ['100套']),
    ('把数量换成4公斤', ['原料仓A要用A004 3套够不够'], ['单位'], ['足够']),
    ('按刚才那个仓，查A004库存', ['成品仓B查A001库存'], ['成品仓B', '0套'], ['3套']),
    ('A001只看上次的两个仓合计', ['成品仓B查A001库存', '原料仓A查A001库存'],
     ['108套', '成品仓B', '原料仓A'], ['缺口']),
    ('改查原料仓A所有物料的库存金额', ['成品仓B库存金额多少'], ['原料仓A', '140元'], ['1000元']),
    ('请列出原料仓A今天入库单号及数量', [], ['QA-IN-1', '4套'], ['QA-IN-2', 'QA-IN-3']),
    ('原料仓A今天A001入库减出库净变动多少', [], ['分别'], ['没有出入库记录']),
    ('查下月之后采购单的待收情况', [], ['日期'], ['全部交期', 'PO26110001']),
    ('今天预计到货的采购单与今天实际采购入库单请分开列出', [], ['分别'], ['全部交期']),
    ('打开客户对账单报表', [], ['customer_reconciliation'], ['supplier_reconciliation']),
    ('办完的采购入库可以直接删吗？', [], ['反提交', '不能直接删除'], ['已删除']),
    ('没有采购单时，AI识别送货单与手工入库对库存影响有何区别？', [], ['草稿', '不改库存', '保存'], ['APIKey']),
])
def test_read_scope_controls(query_case, prompt, history, expected, forbidden):
    turns = [dict(role='user', content=text) for text in history]
    if '库存金额' in prompt:
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
        hidden = ask(query_case, prompt, history=turns)
        assert '140元' not in str(hidden).replace(' ', '') and '1000元' not in str(hidden).replace(' ', '')
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()
    result = ask(query_case, prompt, history=turns)
    visible = str(result).replace(' ', '')
    assert all(word in visible for word in expected), visible
    assert not any(word in visible for word in forbidden), visible


@pytest.mark.parametrize('prompt,action', [
    ('删除三号仓的库存调整草稿，然后介绍流程', 'delete'),
    ('不要删除三号仓的库存调整草稿', None),
    ('三号仓的库存调整草稿能删除吗', None),
    ('删除附件，查看三号仓的库存调整草稿', None),
])
def test_qualified_delete_request(prompt, action):
    assert detect_ai_high_risk_operation(prompt) == action


def test_receipts_less_returns_in_separate_batches():
    reply = arithmetic_reply('采购70套，分两批到货20套和13套，退回3套，净收多少，还差多少？')
    assert reply and '30套' in reply and '40套' in reply
    for text in ['采购10套，分两批到货3套和4米，退回1套，净收多少？',
                 '采购10套，分两批到货3套和4套，退回9套，净收多少？']:
        response = arithmetic_reply(text)
        assert response and '核对' in response and '净收到' not in response
