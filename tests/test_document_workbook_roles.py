"""Role and price contracts for real XLSX responses, including hidden data."""
import io
import json
import zipfile

from openpyxl import load_workbook

from tests.test_audit_batch1_auth_price_export_20261222 import batch1_env, _login_session
from tests.test_role_price_entry_matrix import _configure_cases


def test_document_workbook_roles(batch1_env, record_property):
    from models import OutOrder, OutOrderItem, Material
    from utils import ASSIGNABLE_ROLES
    env = batch1_env
    w = env['wms']
    _configure_cases(env)
    with w.app.app_context():
        material = Material.query.filter_by(code='MAT-B1').one()
        order = OutOrder(order_no='CK-B1-001', warehouse='审计一仓', business_type='其他出库',
                         operator_id=env['users']['warehouse'], status='completed', total_amount=13403.46)
        order.items = [OutOrderItem(material=material, quantity=2, price=6701.73, amount=13403.46)]
        w.db.session.add(order)
        w.db.session.commit()
        out_id = order.id
    assert set(env['users']) == set(ASSIGNABLE_ROLES)
    printers = {'admin', 'warehouse', 'finance', 'production', 'sales', 'purchase'}
    exporters = {'admin', 'warehouse', 'finance', 'purchase'}
    inbound, outbound = f"/in_order/{env['in_order_id']}", f"/out_order/{out_id}"
    cases = [
        (inbound + '/print_excel', printers, 'RK-B1-001'),
        (outbound + '/print_excel', printers, 'CK-B1-001'),
        (inbound + '/export', exporters, 'RK-B1-001'),
        (outbound + '/export', exporters | {'sales'}, 'CK-B1-001'),
        ('/bom/export', set(ASSIGNABLE_ROLES), 'BOM-B1-001'),
        (f"/sales/quotes/{env['quote_id']}/export", {'admin', 'warehouse', 'finance', 'sales'}, 'SQ-B1-001'),
    ]
    evidence = []
    for enabled in (False, True):
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', str(int(enabled)))
            w.db.session.commit()
        for role, uid in env['users'].items():
            client = w.app.test_client()
            _login_session(client, uid)
            for url, allowed, number in cases:
                response = client.get(url, headers={'X-Requested-With': 'XMLHttpRequest'})
                status = 200 if role in allowed else 403
                row = dict(role=role, enabled=enabled, url=url, number=number,
                           expected=status, actual=response.status_code)
                assert response.status_code == status, row
                evidence.append(row)
                if status == 403:
                    assert response.is_json and response.json['status'] == 'error'
                    assert number not in response.get_data(as_text=True)
                    continue
                with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                    xml = b' '.join(archive.read(key) for key in archive.namelist() if key.endswith('.xml'))
                    if not enabled:
                        for price in (b'6701.73', b'13403.46', b'7421.35', b'37106.75'):
                            assert price not in xml, (row, price)
                book = load_workbook(io.BytesIO(response.data), data_only=False)
                try:
                    cells = [c for sheet in book for line in sheet.rows for c in line if c.value is not None]
                    values = [c.value for c in cells]
                    row.update(sheets=len(book.worksheets), cells=len(values),
                               hidden=sum(bool(col.hidden) for sheet in book for col in sheet.column_dimensions.values()),
                               formulas=sum(c.data_type == 'f' for c in cells))
                    if number.startswith('BOM'):
                        assert number in values and 'PRD-B1' in values
                        assert ('总成本' in values) == (177 in values) == enabled
                    elif number.startswith('SQ'):
                        assert 'MAT-B1' in values and 5 in values
                        assert (7421.35 in values) == (37106.75 in values) == enabled
                    else:
                        assert any(number in str(v) for v in values), row
                        assert 'MAT-B1' in values and 2 in values, row
                        assert (6701.73 in values) == (13403.46 in values) == enabled, row
                        if url.endswith('/export'):
                            assert '审计一仓' in values, row
                finally:
                    book.close()
    assert len(evidence) == 96
    record_property('workbook_matrix', json.dumps(evidence))
