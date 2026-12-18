"""BUG-2026-12-18-026: AI read queries must retain scope, ties and open quantities."""
from datetime import date, timedelta

import pytest

import app as w
from tests.test_ai_today_inbound_scope import mixed
from tests.test_ai_text_query_regressions import query_case, ask


@pytest.mark.parametrize('stream', [False, True])
def test_due_is_not_receipts(query_case, stream):
    c, user, wa, wb, m, other, supplier, po = query_case
    po.expected_date = date.today()
    for i, (days, status) in enumerate([(-1, 'pending'), (1, 'pending'), (0, 'closed'), (0, 'completed'), (None, 'pending')]):
        due = date.today() + timedelta(days=days) if days is not None else None
        order = w.PurchaseOrder(order_no=f'PO-ALT-{i}', date=date.today(), status=status,
                                supplier_id=supplier.id, expected_date=due)
        w.db.session.add(order)
        w.db.session.flush()
        w.db.session.add(w.PurchaseOrderItem(purchase_order_id=order.id, material_id=other.id,
                                            quantity=30, price=1, amount=30))
    w.db.session.commit()
    for question in ('今天待入库的采购单有哪些', '今天应到的采购订单', '查询今天待到货的采购订单'):
        data = ask(query_case, question, stream)
        assert len(data['cards']) == 1 and po.order_no in str(data['cards'])
        assert '待收6套' in str(data['cards']) and 'A001' in str(data['cards'])
        assert 'PO-ALT' not in str(data) and '预计' in data['reply']
    due = ask(query_case, '逾期未到货的采购订单有哪些', stream)
    assert 'PO-ALT-0' in str(due['cards']) and len(due['cards']) == 1
    missing = ask(query_case, '哪些采购单还没填交期', stream)
    assert 'PO-ALT-4' in str(missing['cards']) and len(missing['cards']) == 1
    assert w.InOrder.query.count() == 3 and m.stock == 108


def test_due_missing_and_denied(query_case):
    c, user, *rest = query_case
    assert '未填' in ask(query_case, '今天待入库的采购单有哪些')['reply']
    user.role = 'sales'
    w.set_system_setting('ai_feature_rollout_mode', 'all')
    w.db.session.commit()
    data = ask(query_case, '逾期未到货的采购订单有哪些')
    assert '权限' in data['reply'] and not data['cards']


@pytest.mark.parametrize('stream', [False, True])
def test_ranking_ties(mixed, stream):
    row = w.InOrder.query.filter_by(order_no='MANUAL').one().items[0]
    row.quantity = 54
    w.db.session.commit()
    for question in ('今天采购入库最多的物料是什么', '今天采购入库数量排名前2'):
        reply = ask(mixed, question, stream)['reply']
        assert 'A001' in reply and 'A004' in reply and '108套' in reply
        assert '并列' in reply and '取首项' not in reply
    row.quantity = 7
    w.db.session.commit()
    reply = ask(mixed, '今天采购入库排名前2', stream)['reply']
    assert reply.index('A001') < reply.index('A004') and '7套' in reply


def test_trace_is_warehouse_scoped(query_case):
    data = ask(query_case, '为什么原料仓A的A001库存不对')
    assert '库存 8套' in data['reply'] and '待完成入库' in data['reply']
    assert '+8套' in data['reply'] and '+100套' not in data['reply']
    assert 'QA-IN-3' in str(data) and '2套' in str(data) and '流水' in data['reply']
    assert '100套' not in str(data) and 'QA-IN-2' not in str(data)
    other = ask(query_case, '为什么成品仓B的A001库存不对')
    assert '库存 100套' in other['reply'] and 'QA-IN-3' not in str(other)
    assert query_case[4].stock == 108


def test_unknown_and_multiple_specs(mixed):
    data = ask(mixed, '今天采购入库的轴承6204和轴承6205各多少')
    assert '请' in data['reply'] and 'A001' in str(data) and 'A004' in str(data)
    assert '仅统计' not in data['reply']
    for question in ('今天采购入库Z999轴承多少套', '今天采购入库轴承6299多少套'):
        data = ask(mixed, question)
        assert not data['cards'] and '核对' in data['reply']
    assert not ask(mixed, '原料仓A的轴承6299库存')['cards']


def test_multiple_days_never_become_today(mixed):
    for question in ('今天和昨天采购入库各多少', '今天和上周采购入库各多少'):
        result = ask(mixed, question)
        assert '分别' in result['reply'] and not result['cards']


def test_line_dates_and_warehouse_win(query_case):
    _, _, wa, wb, m, other, supplier, po = query_case
    po.expected_date = date.today() - timedelta(days=1)
    po.items[0].confirmed_receipt_date = date.today()
    po.items[0].confirmed_warehouse_id = wa.id
    w.db.session.add(w.PurchaseOrderItem(purchase_order_id=po.id, material_id=other.id, quantity=12,
                                        confirmed_warehouse_id=wb.id, price=1, amount=12))
    w.db.session.commit()
    data = ask(query_case, '今天合成供应商原料仓A待收的采购单有哪些')
    assert 'A001' in str(data['cards']) and 'A004' not in str(data)
    assert date.today().isoformat() in str(data['cards']) and '原料仓A' in str(data)
    assert not ask(query_case, '今天成品仓B待收的采购单有哪些')['cards']
    late = ask(query_case, '逾期采购订单有哪些')
    assert 'A004' in str(late['cards']) and 'A001' not in str(late)
    assert not ask(query_case, 'A001逾期采购订单有哪些')['cards']
    assert not ask(query_case, '今天和明天待收的采购单有哪些')['cards']
    for fetch, quantity in ((w._ai_pf_query_pending_arrival, 6), (w._ai_pf_query_delayed_arrival, 12)):
        count, rows = fetch()
        assert count == 1 and rows[0]['id'] == po.id
        assert rows[0]['extra']['pending_receipt_qty'] == quantity
    followup = w._ai_pf_query_supplier_followup_list()
    assert len(followup) == 1 and followup[0]['supplier_id'] == supplier.id
    assert followup[0]['pending_count'] == followup[0]['delayed_count'] == followup[0]['short_delivery_count'] == 1
    assert followup[0]['needs_manual_confirmation'] is True


@pytest.mark.parametrize('disposition, expected', [('replace', 8), ('terminate', 6)])
def test_returns_and_closed_order(query_case, disposition, expected):
    _, _, wa, wb, m, other, supplier, po = query_case
    src = w.InOrder.query.filter_by(order_no='QA-IN-1').one().items[0]
    out = w.OutOrder(order_no='QA-RETURN', warehouse=wa.name, date=date.today(), status='completed',
                     purchase_return_disposition=disposition, business_type='采购退货出库')
    w.db.session.add(out)
    w.db.session.flush()
    w.db.session.add(w.OutOrderItem(out_order_id=out.id, material_id=m.id, source_in_order_item_id=src.id,
                                   quantity=2, price=1, amount=2))
    w.db.session.commit()
    po.expected_date = date.today() - timedelta(days=1)
    w.db.session.commit()
    count, short = w._ai_pf_query_short_delivery()
    assert count == 1 and short[0]['extra']['shortage'] == expected
    assert short[0]['extra']['received'] == 2
    query = '采购订单PO26110001还待收多少'
    reply = ask(query_case, query)['reply']
    assert '已退货 2套' in reply and '净收 2套' in reply and f'待收 {expected}套' in reply
    assert f'待收{expected}套' in str(ask(query_case, '待收采购订单有哪些')['cards'])
    po.status = 'closed'
    w.db.session.commit()
    assert '已关闭' in ask(query_case, query)['reply']
    assert not ask(query_case, '待收采购订单有哪些')['cards']


def test_brand_and_code_conflicts(mixed):
    m, other = mixed[4:6]
    m.brand, other.brand = '甲牌', '乙牌'
    other.spec = m.spec
    w.db.session.commit()
    for question in ('原料仓A的轴承6204乙牌库存', '今天乙牌轴承6204采购入库多少'):
        cards = ask(mixed, question)['cards']
        assert 'A004' in str(cards) and 'A001' not in str(cards)
    for question in ('今天采购入库A001和Z999多少', '今天采购入库A001乙牌轴承6204多少'):
        data = ask(mixed, question)
        assert '核对' in data['reply'] and not data['cards']
    flow = ask(mixed, '今天原料仓A乙牌轴承6204库存流水')
    assert f'入库合计 {w.normalize_stock_quantity(3)}套' in flow['reply'] and '共 1 笔' in flow['reply']


def test_different_units_never_rank_together(mixed):
    mixed[5].unit = w.Unit(name='件', code='PIECE')
    w.db.session.commit()
    reply = ask(mixed, '今天采购入库数量排名前1')['reply']
    assert '54套' in reply and '7件' in reply and '61' not in reply
    assert reply.count('第1名') == 2
