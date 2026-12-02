"""Ordinary issues keep their original department and purpose; labels retain warning boundaries."""
from datetime import date
from io import BytesIO

import pytest
from openpyxl import load_workbook

import app as w
from tests.test_menu_document_regressions import menu_documents  # noqa: F401


def _excel_rows(response):
    assert response.status_code == 200
    book = load_workbook(BytesIO(response.data), read_only=True)
    try:
        values = iter(book.active.values)
        headers = next(values)
        return [dict(zip(headers, row)) for row in values]
    finally:
        book.close()


def test_issue_department_and_purpose_on_reports_and_excel(menu_documents):
    clients, ids = menu_documents
    warehouse_id = ids['warehouses'][0]
    cases = [
        ('EMPTY', '领料单', None, None, ''),
        ('DEPT', '领料单', ids['department'], '早期名称', '菜单领料部'),
        ('OLD', '', None, '历史车间', '历史车间'),
        ('SALE', '销售出库', ids['department'], '销售客户', '销售客户'),
        ('OTHER', '其他出库', ids['department'], '寄存客户', '寄存客户'),
        ('RETURN', '采购退货出库', None, '退货对象', '退货对象'),
    ]
    with w.app.app_context():
        for suffix, kind, dept_id, legacy_text, _ in cases:
            order = w.OutOrder(order_no='DEPT-' + suffix, business_type=kind, department_id=dept_id,
                               customer=legacy_text, purpose='试制用途', warehouse='菜单甲仓',
                               date=date.today(), status='completed')
            w.db.session.add(order)
            w.db.session.flush()
            w.db.session.add(w.OutOrderItem(out_order_id=order.id, material_id=ids['material'],
                                           quantity=1, price=0, amount=0))
        w.db.session.commit()
    client = clients('warehouse')
    for report, accepted in [('requisition_detail', cases[:3]), ('out_detail', cases)]:
        scope = {'warehouse_id': warehouse_id, 'business_type': 'all', 'sort_field': 'customer', 'sort_order': 'asc'}
        url = '/report/api/' + report
        response = client.get(url, query_string=scope)
        assert response.status_code == 200
        payload = response.get_json()
        columns = {column['field']: column['title'] for column in payload['columns']}
        expected = {'DEPT-' + suffix: (party, '试制用途') for suffix, _, _, _, party in accepted}
        result = {r['order_no']: (r['customer'], r['purpose']) for r in payload['data']
                  if r['order_no'].startswith('DEPT-')}
        assert result == expected
        assert [party for party, _ in result.values()] == sorted(party for party, _ in expected.values())
        excel = _excel_rows(client.get(url, query_string={**scope, 'export': 'excel'}))
        assert {r[columns['order_no']]: (r[columns['customer']] or '', r[columns['purpose']])
                for r in excel if str(r[columns['order_no']]).startswith('DEPT-')} == expected
