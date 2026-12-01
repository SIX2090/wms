"""Standalone inventory AI pages need actionable permission and empty-result responses."""
import pytest

from tests.test_browser_audit_workflows_20261027 import _warehouses


@pytest.mark.parametrize(('endpoint', 'label'), [
    ('demand_forecast', '需求预测'),
    ('supplier_evaluation', '供应商评估'),
    ('recommend_location', '库位推荐'),
])
def test_inventory_ai_permission_denial_reaches_page_error_handler(bom_case, monkeypatch, endpoint, label):
    import app as wms

    client, ids = bom_case
    wms.db.session.get(wms.User, ids['user']).role = 'warehouse'
    wms.set_system_setting('ai_feature_rollout_mode', 'off')
    wms.db.session.commit()

    def must_not_call_model(*args, **kwargs):
        raise AssertionError('unauthorized requests must not call a model')

    monkeypatch.setattr(wms, '_ai_call_llm_chat', must_not_call_model)
    response = client.post(f'/api/ai/{endpoint}', json={})
    assert response.status_code == 403, response.json
    assert response.json['status'] == 'error'
    assert '当前账号没有权限' in response.json['msg'] and label in response.json['msg']


@pytest.mark.parametrize(('category', 'reason'), [
    ('', '近180天'),
    ('无匹配分类', '没有符合筛选条件的启用物料'),
])
def test_demand_forecast_without_eligible_data_explains_the_reason(bom_case, category, reason):
    client, _ = bom_case
    response = client.post('/api/ai/demand_forecast', json={'forecast_days': 7, 'category': category})
    assert response.status_code == 200, response.json
    assert response.json['forecasts'] == []
    assert reason in response.json['msg']
    assert '库存充足' not in (response.json.get('ai_analysis') or '')


def test_forecast_without_a_restock_gap_only_describes_analyzed_materials(bom_case):
    from app import StockTransaction, db

    client, ids = bom_case
    warehouse, _ = _warehouses()
    db.session.add_all([
        StockTransaction(material_id=ids['material'], warehouse_id=warehouse.id,
                         location=warehouse.name, transaction_type='in', quantity=10),
        StockTransaction(material_id=ids['material'], warehouse_id=warehouse.id,
                         location=warehouse.name, transaction_type='out', quantity=-1),
    ])
    db.session.commit()
    response = client.post('/api/ai/demand_forecast', json={'forecast_days': 7})
    assert response.status_code == 200, response.json
    assert response.json['summary']['total'] == 1
    assert response.json['summary']['need_restock'] == 0
    assert response.json['forecasts'][0]['material_code'] == 'B-M'
    assert '本次分析' in response.json['ai_analysis']
    assert '所有物料库存充足' not in response.json['ai_analysis']
