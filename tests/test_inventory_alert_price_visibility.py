"""Stock alerts retain replenishment inputs without sending hidden reference prices."""
import pytest
from bs4 import BeautifulSoup

import app as w
from tests.test_document_import_warehouses import import_state, snapshot


@pytest.mark.parametrize('role', ['admin', 'warehouse', 'purchase', 'sales', 'production', 'finance', 'viewer', 'user'])
@pytest.mark.parametrize('enabled', [False, True])
def test_alert_price_visibility_and_replenishment_fields(import_state, role, enabled):
    client, ids = import_state
    with w.app.app_context():
        w.db.session.get(w.User, ids['user']).role = role
        material = w.db.session.get(w.Material, ids['material'])
        material.price = 62917.23
        material.min_stock = 40
        material.reorder_point = 50
        w.set_system_setting('inventory_alert_enabled', '1')
        w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
        w.db.session.commit()
    before = snapshot(ids)
    observed = []
    for warehouse, stock in zip([0, *ids['warehouses'][:2]], [30, 10, 20]):
        page = client.get('/alert', query_string={'warehouse_id': warehouse, 'search': 'AI-M'})
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        row = BeautifulSoup(html, 'html.parser').select_one('#alertTable tr[data-code="AI-M"]')
        assert row and int(row['data-material-id']) == ids['material']
        assert row['data-name'] == '合成物料' and row['data-unit'] == '个'
        assert row['data-inactive'] == '0' and row['data-status'] in ('danger', 'low')
        assert float(row['data-stock']) == stock
        assert float(row['data-in-transit']) == 0
        assert float(row['data-suggested-qty']) == 50 - stock
        observed.append((row.get('data-price'), '62917.23' in html))
    assert snapshot(ids) == before
    assert observed == [('62917.23', True) if enabled else (None, False)] * 3
