"""AI-C12, AI-C15, AI-R08-F01. Behaviour through the historical application imports."""
from flask_login import login_user
from werkzeug.datastructures import MultiDict

import app as w
from tests.test_ai_text_query_regressions import query_case  # noqa: F401


def test_analysis_warehouse(query_case):
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        assert w._analysis_warehouse(None) is None
        assert w._analysis_warehouse('原料仓A').id == query_case[2].id
        assert '当前库存 8套' in w._ai_analysis_consumption_trend('A001', warehouse='原料仓A')
        assert '当前库存 100套' in w._ai_analysis_consumption_trend('A001', warehouse='成品仓B')
        assert '没有找到仓库' in w._ai_analysis_inventory_turnover(warehouse='未知仓')


def test_ai_analysis_stock_value(query_case):
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        for flag in ('1', '0', '1'):
            w.set_system_setting('price_dimension_enabled', flag)
            w.db.session.commit()
            reply = w._ai_analysis_stock_value()
            assert ('¥1,140.00' in reply) == (flag == '1')
            assert ('价格显示已关闭' in reply) == (flag == '0')


def test_ai_task_list_response(query_case):
    with w.app.test_request_context('/'):
        user = query_case[1]
        login_user(user)
        response = w._ai_task_list_response('', force=True).get_json()
        assert 'AI任务清单' in response['reply'] and response['cards']
        assert '不自动审核' in response['reply']
        assert w._ai_system_api_catalog()
        user.role = 'viewer'
        assert not w._ai_system_api_catalog()
        assert '没有权限' in w._ai_task_list_response('', force=True).get_json()['reply']


def test_ai_prelaunch_checks(query_case):
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        state = w._ai_prelaunch_checks()
        assert state['passed'] + state['failed'] + state['warned'] == len(state['checks'])
        assert state['ready'] == (not state['failed'])
        assert any(row['code'] == 'BACKUP-READY' and row['status'] == 'fail' for row in state['checks'])


def test_ai_save_field_confirmations_from_form(query_case):
    with w.app.test_request_context('/'):
        user = query_case[1]
        login_user(user)
        job = w.AIDocumentJob(user_id=user.id, source='text', document_type='in_order',
                              status='recognized', supplier='合成原名')
        w.db.session.add(job)
        w.db.session.commit()
        form = MultiDict([('header_supplier', '合成修订')])
        assert not w._ai_save_field_confirmations_from_form(job.id + 1, {}, form)
        assert w._ai_save_field_confirmations_from_form(job.id, {'rows': []}, form)
        assert job.confirmation_status == 'confirmed' and job.confirmed_by == user.id
        row = w.AIDocumentFieldConfirmation.query.filter_by(field_name='supplier').one()
        assert row.original_value == '合成原名' and row.confirmed_value == '合成修订'
        assert not w.StockTransaction.query.filter_by(transaction_type='out').count()


def test_ai_create_purchase_request_draft_response(query_case, monkeypatch):
    """AI-C10 补货建议只能进入人工核对，不能直接写采购申请。"""
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        w.set_system_setting('inventory_alert_enabled', '1')
        w.db.session.commit()
        item = query_case[5]
        monkeypatch.setattr(w, '_ai_purchase_replenishment_candidates',
                            lambda limit: ([{'material': item, 'suggested_qty': 7}], []))
        before = w.StockTransaction.query.count()
        result = w._ai_create_purchase_request_draft_response('低库存补货', force=True).get_json()
        assert '确认页' in result['reply'] and result['actions']
        assert w.AIDocumentJob.query.one().user_id == query_case[1].id
        assert w.PurchaseRequest.query.count() == 0
        assert w.StockTransaction.query.count() == before
