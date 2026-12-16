"""AI-C01 价格开关须同时作用于普通回复及事件流。"""
import json

import pytest

from tests.test_ai_text_query_regressions import query_case, ask, wms


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('question,amount', [
    ('原料仓A库存金额多少', '140元'),
    ('成品仓B库存价值多少', '1000元'),
    ('资金占用多少', '1140'),
])
def test_stock_value_visibility_by_channel(query_case, stream, question, amount):
    with wms.app.app_context():
        before = [(m.id, m.price) for m in wms.Material.query.order_by(wms.Material.id)]
        movements = wms.StockTransaction.query.count()
    for enabled in (True, False, True):
        with wms.app.app_context():
            wms.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            wms.db.session.commit()
        result = ask(query_case, question, stream)
        text = json.dumps(result, ensure_ascii=False).replace(',', '')
        if enabled:
            assert amount in text
        else:
            assert amount not in text and '¥' not in text
            assert '价格' in result['reply'] and '关闭' in result['reply']
    with wms.app.app_context():
        assert [(m.id, m.price) for m in wms.Material.query.order_by(wms.Material.id)] == before
        assert wms.StockTransaction.query.count() == movements


def test_price_sensitive_analysis_and_cards(query_case):
    from flask_login import login_user
    with wms.app.test_request_context('/api/ai/warehouse_assistant'):
        login_user(query_case[1])
        category = wms.MaterialCategory(name='合成分类', code='SYN')
        wms.db.session.add(category)
        wms.db.session.flush()
        from datetime import datetime, timedelta
        query_case[4].created_at = datetime.now() - timedelta(days=100)
        query_case[4].category_id = category.id
        query_case[7].total_amount = 9876.54
        wms.InOrder.query.first().total_amount = 7654.32
        wms.db.session.commit()
        for enabled in (True, False, True):
            wms.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            wms.db.session.commit()
            category_reply = wms._ai_analysis_category_summary()
            assert '合成分类' in category_reply and '108' in category_reply
            assert ('¥1,080.00' in category_reply) == enabled
            month = wms._ai_report_mom_insights()
            assert '入库单数' in month and ('¥' in month) == enabled
            slow = wms._ai_stage4_slow_moving_report()
            assert 'A001' in slow and ('当前参考价估值' in slow) == enabled
            performance = wms._ai_stage4_supplier_performance_report(days=30)
            assert '合成供应商' in performance and ('9,876.54' in performance) == enabled
            for response, marker, money in [
                (wms._ai_supplier_profile_response('合成供应商', force=True), '合成供应商', '9,876.54'),
                (wms._ai_exception_workbench_response('异常工作台', force=True), 'A001', '1,080.00'),
                (wms._ai_replenishment_planning_response('补货预测', force=True), '补货', '建议金额'),
                (wms._ai_purchase_workbench_response('采购工作台', force=True), '采购工作台', '采购价异常'),
            ]:
                data = json.dumps(response.get_json(), ensure_ascii=False)
                assert marker in data, marker
                assert (money in data) == enabled, marker
                if not enabled:
                    assert '7,654.32' not in data and '金额' not in data
            assert query_case[7].total_amount == pytest.approx(9876.54)


def test_sales_check_price_payload(query_case):
    with wms.app.app_context():
        customer = wms.Customer(code='SYN-C', name='合成客户')
        wms.db.session.add(customer)
        wms.db.session.flush()
        order = wms.SalesOrder(order_no='QA-SO', status='draft', customer_id=customer.id,
                               warehouse='原料仓A', warehouse_id=query_case[2].id,
                               total_amount=2469.12, operator_id=query_case[1].id)
        wms.db.session.add(order)
        wms.db.session.flush()
        wms.db.session.add(wms.SalesOrderItem(sales_order_id=order.id, material_id=query_case[4].id,
                                             quantity=2, price=1234.56, tax_rate=0))
        wms.db.session.commit()
        oid = order.id
        old = wms.SalesOrder(order_no='HISTORY', status='confirmed', customer_id=customer.id,
                             warehouse='原料仓A', warehouse_id=query_case[2].id, operator_id=query_case[1].id)
        wms.db.session.add(old)
        wms.db.session.flush()
        wms.db.session.add(wms.SalesOrderItem(sales_order_id=old.id, material_id=query_case[4].id,
                                             quantity=2, price=20, tax_rate=0))
        wms.db.session.commit()
    for enabled in (True, False, True):
        with wms.app.app_context():
            wms.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            wms.db.session.commit()
        result = query_case[0].post(f'/api/ai/sales/{oid}/draft_check', json={})
        assert result.status_code == 200 and result.json['status'] == 'success'
        assert result.json['sales_order']['lines'][0]['quantity'] == 2
        raw = result.get_data(as_text=True)
        for value in ('1234.56', '2469.12', '"price"', '"total_amount"', '"tax_included_amount"'):
            assert (value in raw) == enabled, value
        anomaly = query_case[0].get(f'/api/ai/sales_order/{oid}/anomaly_analysis')
        assert anomaly.status_code == 200
        body = json.dumps(anomaly.json, ensure_ascii=False)
        assert ('1234.56' in body) == enabled
        assert ('价格异常' in body) == enabled


def test__ai_report_prices_visible(query_case):
    with wms.app.app_context():
        for active in (True, False, True):
            wms.set_system_setting('price_dimension_enabled', str(int(active)))
            wms.db.session.commit()
            assert wms._ai_report_prices_visible() is active


def test_without_sales_price_fields():
    from services.price_visibility import without_sales_price_fields
    original = {'evidence': {'outbound_draft': {'lines': [{'quantity': 2, 'price': 3, 'amount': '6.00'}]}}}
    assert without_sales_price_fields(original) == {'evidence': {'outbound_draft': {'lines': [{'quantity': 2}]}}}
    assert original['evidence']['outbound_draft']['lines'][0]['price'] == 3


@pytest.mark.parametrize('route,required,hidden', [
    ('inventory/value', 'material_count', ('total_value', 'value')),
    ('purchase/insights', 'pending_count', ('total_amount', 'amount')),
    ('purchase/suppliers', 'order_count', ('total_amount',)),
    ('purchase/pending', 'order_no', ('total_amount',)),
])
def test_v2_tool_amount_visibility(query_case, route, required, hidden):
    with wms.app.app_context():
        query_case[7].status = 'pending'
        query_case[7].total_amount = 9876.54
        wms.db.session.commit()
    for enabled in (True, False, True):
        with wms.app.app_context():
            wms.set_system_setting('price_dimension_enabled', str(int(enabled)))
            wms.db.session.commit()
        result = query_case[0].get('/api/ai/v2/tools/' + route)
        assert result.status_code == 200 and result.json['status'] == 'success'
        raw = json.dumps(result.json['data'], ensure_ascii=False)
        assert f'"{required}"' in raw
        for key in hidden:
            assert (f'"{key}"' in raw) == enabled, key
        if not enabled:
            assert '9876.54' not in raw
