"""通过真实 Flask 入口验证改码后候选立即刷新，不等 300 秒缓存过期。"""
from tests.test_purchase_selection_search_scope import selection_case


def test_warehouse_option_refresh_after_rename(selection_case):
    from routes.options_api import invalidate_options_pool
    from utils import compute_master_edit_revision

    w, client, _ = selection_case
    invalidate_options_pool('warehouse')
    try:
        warehouse = w.Warehouse(code='WH-OLD', name='旧样品仓', status='active')
        w.db.session.add(warehouse)
        w.db.session.commit()
        key = warehouse.id
        fields = ('id', 'code', 'name', 'type', 'location', 'status', 'remark', 'is_default')
        revision = compute_master_edit_revision(warehouse, fields)

        def _options(term):
            response = client.get('/api/options/warehouse', query_string={'kw': term})
            assert response.status_code == 200
            return [(v['code'], v['name']) for v in response.get_json()['data']]

        assert _options('WH-OLD') == [('WH-OLD', '旧样品仓')]
        path = f'/warehouse/{key}/edit'
        data = {'code': 'WH-NEW', 'name': '新样品仓', 'status': 'active'}
        conflict = client.post(path, data={**data, 'edit_revision': 'stale'})
        assert conflict.status_code == 409
        assert _options('WH-OLD') == [('WH-OLD', '旧样品仓')]
        saved = client.post(path, data={**data, 'edit_revision': revision})
        assert saved.status_code == 200 and saved.get_json()['status'] == 'success'
        assert _options('WH-NEW') == [('WH-NEW', '新样品仓')]
        assert _options('WH-OLD') == []
    finally:
        invalidate_options_pool('warehouse')
