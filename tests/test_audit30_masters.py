"""启动不得重做主档，销售导出和列表不得忽略非法日期。"""
import pytest
import app as w
from tests.test_native_request_concurrent import unseeded_file_case
from tests.test_project_equipment_http import engineering_case, receipt_case


def test_ensure_default_warehouses(unseeded_file_case):
    with w.app.app_context():
        w.ensure_default_warehouses()
        first = w.Warehouse.query.filter_by(code='WH001').one()
        first.name = '新材料库'
        w.db.session.add(w.Warehouse(code='WH004', name='第四仓', status='active'))
        w.db.session.commit()
        def rows():
            return [(x.id, x.code, x.name) for x in w.Warehouse.query.order_by(w.Warehouse.id)]
        before = rows()
        assert len(before) == 4
        for _ in range(3):
            w.ensure_default_warehouses()
            w.db.session.remove()
            assert rows() == before
            assert w.StockTransaction.query.count() == 0


def test_ensure_material_category_tree_defaults(unseeded_file_case, monkeypatch):
    monkeypatch.setattr(w, 'startup_db_upgrade_disabled', lambda: False)
    with w.app.app_context():
        w.ensure_material_category_tree_defaults()
        assert w.MaterialCategory.query.count() == 4
        w.db.session.add(w.MaterialCategory(code='199', name='独立根分类'))
        w.db.session.commit()
        for _ in range(3):
            w.ensure_material_category_tree_defaults()
            w.db.session.remove()
            assert w.MaterialCategory.query.filter_by(code='199').one().parent_id is None
            assert w.MaterialCategory.query.count() == 5


@pytest.mark.parametrize('path', ['/sales', '/sales/export'])
def test_sales_order_date_bounds(engineering_case, path):
    client, keys = engineering_case
    wid = keys[2]
    for start, end in [('2026-02-01', '2026-02-29'), ('2025-13-01', ''), ('2027-01-01', '2026-12-31'), ('2026-03-xx', '')]:
        r = client.get(path, query_string=dict(warehouse_id=wid, date_start=start, date_end=end))
        assert r.status_code == 400 and r.json['status'] == 'error' and '日期' in r.json['msg']
    for start, end in [('', ''), ('2024-02-29', '2024-02-29'), ('2025-12-31', '2026-01-01')]:
        r = client.get(path, query_string=dict(warehouse_id=wid, date_start=start, date_end=end))
        assert r.status_code == 200
        assert r.data.startswith(b'PK') == (path == '/sales/export')
