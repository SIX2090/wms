"""委外详情、收货、进度及导出使用同一可见性策略，不改变历史成本。"""
from io import BytesIO

import pytest
from openpyxl import load_workbook

from services import price_visibility
from tests.template_config import read_config
from tests.test_bug_2026_08_16_001_subcontract_location_inventory import app_module as w, client


@pytest.mark.parametrize('role', ['admin', 'warehouse', 'finance', 'viewer'])
def test_subcontract_display_switch_preserves_receipt(client, role, monkeypatch):
    purpose = price_visibility.PricePurpose
    original = price_visibility.can_expose_price
    seen = []

    def observe(use, *args, **kwargs):
        visible = original(use, *args, **kwargs)
        seen.append((use, visible))
        return visible

    monkeypatch.setattr(price_visibility, 'can_expose_price', observe)
    with w.app.app_context():
        oid = w.SubcontractOrder.query.one().id
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()
    response = client.post(f'/subcontract/{oid}/receive',
                           data=dict(material_code='M-FG', quantity=3, price='12.34'),
                           headers={'X-Idempotency-Key': 'synthetic-display'})
    assert response.status_code == 200 and response.json['status'] == 'success'
    rid = response.json['receive_id']
    with w.app.app_context():
        w.User.query.filter_by(username='admin').one().role = role
        w.db.session.commit()
        before = [(x.id, x.quantity, x.warehouse_id) for x in w.StockTransaction.query.order_by(w.StockTransaction.id)]

    checks = []
    for enabled in (True, False, True):
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            w.db.session.commit()
        for path, use in (
            (f'/subcontract/{oid}', purpose.DOCUMENT_QUERY),
            (f'/subcontract_receive/{rid}', purpose.DOCUMENT_QUERY),
            ('/subcontract/progress', purpose.REPORT_DISPLAY),
        ):
            seen.clear()
            response = client.get(path)
            html = response.get_data(as_text=True)
            assert response.status_code == 200 and 'M-FG' in html, (path, role, response.status_code)
            assert ('37.02' in html) == enabled, (path, role)
            if path == f'/subcontract/{oid}':
                assert read_config(html, 'subDetailConfigData')['showPrice'] is enabled
            checks.append((path, (use, enabled) in seen))
        if role == 'admin':
            seen.clear()
            result = client.get('/subcontract/receive/export')
            assert result.status_code == 200
            book = load_workbook(BytesIO(result.data), data_only=True)
            try:
                values = [value for row in book.active.values for value in row]
                assert 'M-FG' in values
                for value in ('单位加工费', '加工费金额', 12.34, 37.02):
                    assert (value in values) == enabled
            finally:
                book.close()
            checks.append(('export', (purpose.EXPORT_CSV_EXCEL, enabled) in seen))
        with w.app.app_context():
            item = w.db.session.get(w.SubcontractReceive, rid).items[0]
            assert (item.quantity, item.price, item.amount) == pytest.approx((3, 12.34, 37.02))
            assert [(x.id, x.quantity, x.warehouse_id) for x in w.StockTransaction.query.order_by(w.StockTransaction.id)] == before
    assert all(ok for _, ok in checks), checks
