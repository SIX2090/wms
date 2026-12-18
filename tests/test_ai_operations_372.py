"""BUG-2026-12-18-023 — business conditions and confirmation round trips."""
from datetime import date, timedelta

import pytest

import app as w
from tests.test_ai_today_inbound_scope import mixed, numbers
from tests.test_ai_text_query_regressions import query_case, ask


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('text,expected', [
    ('今天哪些采购入库还没完成', {'QA-IN-3'}),
    ('今天A001采购入库多少套', {'QA-IN-1', 'QA-IN-2'}),
    ('今天原料仓A采购入库的轴承6204有多少', {'QA-IN-1'}),
    ('今天不是采购入库的有哪些', {'MISC', 'RETURN', 'PRODUCT'}),
    ('查今天采购入库明细，排除其他入库', {'QA-IN-1', 'QA-IN-2', 'MANUAL'}),
    ('昨天采购入库了什么', {'EARLY'}),
])
def test_scope(mixed, stream, text, expected, monkeypatch):
    monkeypatch.setattr(w, '_ai_llm_configured', lambda: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda *a: {'intent':'today_received_materials'})
    data = ask(mixed, text, stream)
    assert numbers(data) == expected
    if '多少套' in text:
        assert '54套' in data['reply']
    if '未完成' in text or '还没完成' in text:
        assert 'status=pending' in data['actions'][0]['url']


def test_summaries(mixed):
    assert '合成供应商' in ask(mixed, '今天采购入库有哪些供应商')['reply']
    assert 'A001' in ask(mixed, '今天采购入库最多的物料是什么')['reply']
    assert '订单' in ask(mixed, '今天待入库的采购单有哪些')['reply']
    assert '价格' in ask(mixed, '查询一下今天采购入库金额')['reply']
    assert '追查' in ask(mixed, '为什么 A001 库存不对')['reply']


def test_outbound(mixed):
    for i, kind in enumerate(['领料单', '销售出库', '其他出库', '采购退货出库']):
        o = w.OutOrder(order_no=f'TESTOUT{i}', status='completed', date=date.today(),
                       warehouse=mixed[2].name, business_type=kind)
        w.db.session.add(o)
        w.db.session.flush()
        w.db.session.add(w.OutOrderItem(out_order_id=o.id,material_id=mixed[4].id,
                                      quantity=1, price=1, amount=1))
    w.db.session.commit()
    for i, typ in enumerate(('领料出库','销售出库','其他出库','采购退货出库')):
        data = ask(mixed, '今天'+typ+'什么东西')
        assert len(data['cards']) == 1
        assert f'TESTOUT{i}' in data['cards'][0]['meta']
    both = ask(mixed, '今天入库和出库各多少')['reply']
    assert '6 张入库' in both and '4 张出库' in both


def test_brands(query_case):
    a,b = query_case[4:6]
    a.brand, b.brand, b.spec = '甲牌','乙牌',a.spec
    w.db.session.commit()
    for t, expected in [('原料仓A里的轴承6204库存',2), ('原料仓A乙牌轴承6204库存',1)]:
        result = ask(query_case,t)
        assert len(result['cards']) == expected
        assert '乙牌' in str(result['cards'])
        if expected == 1:
            assert 'A004' in str(result['cards'])


def test_price_scope(query_case):
    c,user,*_ = query_case
    w.set_system_setting('ai_feature_rollout_mode','all')
    w.set_system_setting('price_dimension_enabled','0')
    user.role='purchase'
    w.db.session.commit()
    j=c.post('/api/ai/supplier_evaluation',json={}).get_json()
    assert j['evaluations'] and not j['price_enabled']
    assert 'total_amount' not in j['summary']
    assert not {'gross_amount','return_amount','total_amount'} & j['evaluations'][0].keys()
    user.role='sales'
    w.db.session.commit()
    assert c.get('/api/ai/v2/tools/purchase/pending').status_code==403
    user.role='admin'
    w.set_system_setting('ai_feature_global_enabled','0')
    w.db.session.commit()
    for mode in ('intent', 'chat'):
        assert c.post('/api/ai/v2/llm/' + mode, json={'message': '合成测试'}).status_code == 503
    for path in ['/api/ai/v2/tools/inventory/material?keyword=A001','/api/ai/warehouse_workbench']:
        assert c.get(path).status_code in (403,503)


def test_no_order_confirmation(query_case):
    c,user,wa,wb,m,other,supplier,po=query_case
    po.status='completed'
    w.db.session.commit()
    token='review-in'
    past=date.today()-timedelta(days=1)
    with c.session_transaction() as session:
        session['_ai_document_confirmations']={token:dict(document_type='in_order',supplier='旧供应商',
            source_text='收货到原料仓A',date=past.isoformat(),order_no='SAMPLE',
            rows=[dict(material_id=other.id,material_code=other.code,name=other.name,quantity=2,unit='套')])}
    url='/ai/document_confirm/'+token
    data=dict(row_count='1',use_row_0='1',material_id_0=other.id,quantity_0='2',
              header_supplier=supplier.name,header_date=past.isoformat(),header_order_no='ABC',
              inbound_business_type='purchase_in')
    for _ in range(2):
        assert c.post(url,data=data).status_code==302
        last=w.InOrder.query.order_by(w.InOrder.id.desc()).first()
        assert last.supplier_id==supplier.id and last.date==past
        assert last.status=='pending' and other.stock==3 and w.InOrder.query.count()==4
        assert 'ABC' in last.remark


def test_coverage_and_samples(query_case):
    from services.warehouse_stock_service import apply_stock_delta
    c, user, wa, wb, m, other, supplier, po = query_case
    w.set_system_setting('ai_feature_rollout_mode', 'all')
    with w.app.test_request_context('/'):
        for n in range(104):
            mat = w.Material(code=f'QA{n:03}', name=f'测试{n}', unit_id=m.unit_id, status='active', stock=0)
            w.db.session.add(mat)
            w.db.session.flush()
            if n >= 53:
                continue
            for qty in [8, -8]:
                ok, err = apply_stock_delta(mat, qty, transaction_type='in' if qty > 0 else 'out',
                                            reference_type='qa', warehouse=wa)
                assert ok, err
    w.db.session.commit()
    data = c.post('/api/ai/demand_forecast', json={'forecast_days': 30}).get_json()
    assert len(data['forecasts']) >= 53
    assert sum(row['stability'] == '样本不足' for row in data['forecasts']) >= 53
    items = c.post('/api/ai/recommend_location', json={}).get_json()['materials']
    assert 'QA103' in {row['code'] for row in items}


def test_reject_wrong_header(query_case):
    c, user, wa, wb, mat, other, supplier, po = query_case
    with w.app.test_request_context('/'):
        from flask_login import login_user
        login_user(user)
        for header in ({'supplier': '不存在'}, {'date': '2099-12-31'}, {'date': 'x'}):
            draft, error = w._ai_create_confirmed_document_draft(
                'in_order', [{'material_id': other.id, 'quantity': 3}],
                source_text='原料仓A', inbound_business_type='purchase_in', header=header)
            assert not draft and ('日期' in error or '供应商' in error)
        assert w.InOrder.query.count() == 3 and other.stock == 3


def test_offline_actions(query_case):
    for text in ('销售工作台', '系统管理AI体检', 'AI任务清单', 'AI能力对标路线图', '查看库存预警',
                 '查一下可领料的 BOM 齐套情况', '最近未完成的生产领料单和委外加工进度', '客户履约画像'):
        body = ask(query_case, text, True)
        assert body['reply'] and '我可以按权限查询' not in body['reply']


def test_rollout_for_read_tools(query_case):
    c, user, *_ = query_case
    user.role = 'warehouse'
    w.set_system_setting('ai_feature_global_enabled', '1')
    w.set_system_setting('ai_feature_rollout_mode', 'allowlist')
    w.set_system_setting('ai_feature_allowed_user_ids', str(user.id + 99))
    w.db.session.commit()
    for path in ['/api/ai/warehouse_workbench', '/api/ai/v2/tools/inventory/material?keyword=A001']:
        assert c.get(path).status_code == 403
    assert c.post('/report/dashboard/ai_insights', json={}).status_code == 403
    assert c.post('/api/ai/v2/llm/intent', json={'message': '合成测试'}).status_code == 403
    w.set_system_setting('ai_feature_allowed_user_ids', str(user.id))
    w.db.session.commit()
    assert c.get('/api/ai/warehouse_workbench').status_code == 200
    assert c.get('/api/ai/purchase_followup_workbench').status_code == 200
    assert c.get('/api/ai/v2/tools/purchase/pending').status_code == 200
