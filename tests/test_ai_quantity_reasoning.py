"""AI-C01-FIX-QUANTITY-20270101：合成账、两种应答入口及题面算术。"""
import pytest

import app as w
from tests.test_ai_text_query_regressions import ask, query_case


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('message,expected', [
    ('每件要2.5米，做8件另留10%损耗，共需多少米？', ('共需 22米',)),
    ('每件要2米，做10件，另加10%损耗，再加5米备用，共需多少米？', ('共需 27米', '备用')),
    ('每件要2米，做10件，另加10%损耗，已有5米，还要买多少米？', ('共需 22米', '还需采购 17米')),
    ('订100套，已到60套，其中5套退回，净收多少，还欠多少？', ('净收到 55套', '还欠 45套')),
    ('账面100个，实盘97个，怎么处理？', ('差异 -3个', '盘点草稿不改库存')),
    ('500个零件，每箱20个，已发10箱，另发5个散件，算算还剩多少？', ('还剩 295个', '散件')),
    ('每件要2米，先做10件，再做5件，另加10%损耗，共需多少米？', ('共需 33米', '15件')),
], ids=['M01', 'M02', 'M03', 'M04', 'M05', 'M06', 'M07'])
def test_arithmetic_reply(query_case, stream, message, expected):
    before = (w.StockTransaction.query.count(), w.InOrder.query.count(), w.OutOrder.query.count())
    answer = ask(query_case, message, stream)
    assert all(part in answer['reply'] for part in expected), answer
    assert (w.StockTransaction.query.count(), w.InOrder.query.count(), w.OutOrder.query.count()) == before


@pytest.mark.parametrize('stream', [False, True])
def test_normalize_quantities(query_case, stream):
    direct = ask(query_case, '原料仓A要领十套A001，够不够？', stream)['reply']
    history = [{'role': 'user', 'content': '原料仓A要领6套A001，够不够？'}]
    updated = ask(query_case, '数量改成十套呢？', stream, history)['reply']
    for reply in (direct, updated):
        assert '原料仓A' in reply and 'A001' in reply and '库存 8套' in reply, reply
        assert '需求 10套' in reply and '缺口 2套' in reply and '数量足够' not in reply, reply


@pytest.mark.parametrize('question', [
    '每件要2米，做10件，另加10%损耗，另用2卷，共需多少米？',
    '每件要2米，做10件，另加10%损耗，另加5%损耗，共需多少米？',
    '500个零件，每箱20个，已发10箱，另发5包，算算还剩多少？',
    '500个零件，每箱20个，已发30箱，算算还剩多少？',
    '订100套，已到60套，其中65套退回，净收多少，还欠多少？',
    '账面100个，实盘97个，另有3箱未点，怎么处理？',
])
def test_arithmetic_asks_when_a_condition_cannot_be_used(query_case, question):
    reply = ask(query_case, question)['reply']
    assert '请' in reply and all(t not in reply for t in ('共需 ', '还剩 ', '净收到 ', '差异 -')), reply


@pytest.mark.parametrize('question,expected', [
    ('每件要两点五米，先做四件，再做6件，另加百分之十损耗，另备半米，已有3米，还要买多少米？',
     ('共需 28米', '还需采购 25米')),
    ('每件要3米，生产4件，另加5%损耗，已有13米，还要买多少米？', ('共需 12.6米', '还需采购 0米')),
    ('五百个零件，每箱二十个，已发十箱又发2箱和五个散件，还剩多少个？', ('还剩 255个',)),
    ('订一百套，已到六十套，其中五套退回，净收多少，还欠多少？', ('净收到 55套', '还欠 45套')),
])
def test_combined_quantity_terms(query_case, question, expected):
    reply = ask(query_case, question)['reply']
    assert all(part in reply for part in expected), reply


def test_numeric_boundaries_in_questions():
    from ai.quantity_reasoning import arithmetic_reply, normalize_quantities

    assert normalize_quantities('原料仓A要领一百零五套A001') == '原料仓A要领105套A001'
    assert normalize_quantities('数量改成二十五呢？') == '数量改成25呢？'
    assert normalize_quantities('要两千克铜线') == '要2千克铜线'
    for text in ('查三号仓A001、规格八乘二十五、昨天十点', '最近一个月零件出库多少？',
                 '型号A十套，编号B-二十米', '数量改成二三十套', '数量改成一百二套'):
        assert normalize_quantities(text) == text
    for text in ('今天实际入库多少？', '原料仓A的A001库存多少？', '开领料草稿A001 2套'):
        assert arithmetic_reply(text) is None
