"""U02 同一收货单的详情、打印和导出须跟随价格开关。"""
from io import BytesIO

import pytest
from openpyxl import load_workbook

from tests.test_bug_2026_08_16_001_subcontract_location_inventory import app_module as w, client


@pytest.mark.parametrize('role', ['admin', 'warehouse'])
def test_subcontract_receive_price_visibility(client, role):
    with w.app.app_context():
        oid = w.SubcontractOrder.query.one().id
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()
    res = client.post(f'/subcontract/{oid}/receive',
                      data=dict(material_code='M-FG', quantity=3, price='12.34'),
                      headers={'X-Idempotency-Key': 'receive-price-visibility-001'})
    assert res.status_code == 200 and res.json['status'] == 'success', res.json
    rid = res.json['receive_id']
    with w.app.app_context():
        w.User.query.filter_by(username='admin').one().role = role
        empty = w.SubcontractReceive(receive_no='EMPTY', warehouse='主仓', subcontract_order_id=oid)
        w.db.session.add(empty)
        w.db.session.commit()
        empty_id = empty.id

    for enabled in (True, False, True):
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            w.db.session.commit()
        for path in ('/subcontract/receive', '/subcontract_receive'):
            detail = client.get(f'{path}/{rid}')
            assert detail.status_code == 200 and detail.headers['X-WMS-Document-Read-Revision']
            html = detail.get_data(as_text=True)
            assert 'M-FG' in html and '>3.00<' in html
            for value in ('单位加工费', '加工费金额', '12.34', '37.02'):
                assert (value in html) == enabled, (path, value)
            columns = 7 if enabled else 5
            assert html.count('<td') == columns and html.count('</th>') == columns
            blank = client.get(f'{path}/{empty_id}').get_data(as_text=True)
            assert '暂无明细' in blank and f'colspan="{columns}"' in blank
            assert ('加工费' in blank) == enabled

        if role == 'admin':
            printed = client.get(f'/subcontract/receive/{rid}/print')
            export = client.get('/subcontract/receive/export')
            assert printed.status_code == export.status_code == 200
            book = load_workbook(BytesIO(export.data), data_only=True)
            cells = ' '.join(str(v) for row in book.active.values for v in row)
            book.close()
            for text in (printed.get_data(as_text=True), cells):
                assert 'M-FG' in text
                for fee in ('12.34', '37.02'):
                    assert (fee in text) == enabled
    with w.app.app_context():
        item = w.db.session.get(w.SubcontractReceive, rid).items[0]
        assert (item.quantity, item.price, item.amount) == pytest.approx((3, 12.34, 37.02))
