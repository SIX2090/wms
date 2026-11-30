import pytest

import app as w
from tests.test_browser_audit_20261029_repairs import Elements, audit_case  # noqa: F401


@pytest.mark.parametrize('role', [
    'admin', 'warehouse', 'purchase', 'sales', 'finance', 'viewer', 'production', 'manager', 'user',
])
def test_master_data_write_controls_follow_route_roles(audit_case, role):
    client, ids = audit_case
    with w.app.app_context():
        w.db.session.get(w.User, ids['user']).role = role
        w.db.session.commit()
    for module in ('category', 'unit', 'supplier', 'customer', 'warehouse', 'department', 'employee'):
        response = client.get(f'/{module}?embedded=1')
        assert response.status_code == 200, module
        nodes = Elements(response.get_data(as_text=True)).elements
        actions = [attributes for element, attributes in nodes if
                   element == 'a' and attributes.get('href') == f'/batch_import?type={module}']
        expected = role == 'admin' or (role == 'warehouse' and module != 'employee')
        assert bool(actions) == expected, module
        if not expected:
            body = next(attrs for element, attrs in nodes if element == 'body')
            assert 'wms-read-only-actionbar' in body['class'].split(), module
            denied = client.post(f'/{module}/add', data={'name': '合成拒绝检查'},
                                 headers={'Accept': 'application/json'})
            assert denied.status_code == 403, module
    opener = client.get('/opening_stock/add?embedded=1', headers={'Accept': 'application/json'})
    assert opener.status_code == (200 if role in ('admin', 'warehouse') else 403)


def test_warehouse_master_menu_has_all_authorized_entries(audit_case):
    client, ids = audit_case
    with w.app.app_context():
        w.db.session.get(w.User, ids['user']).role = 'warehouse'
        w.db.session.commit()
    nodes = Elements(client.get('/').get_data(as_text=True)).elements
    for path in ('/warehouse', '/department', '/opening_stock'):
        assert any(element == 'a' and attrs.get('href') == path and
                   'flyout-link' in attrs.get('class', '').split() for element, attrs in nodes), path
    assert not any(element == 'a' and attrs.get('href') == '/employee' for element, attrs in nodes)
