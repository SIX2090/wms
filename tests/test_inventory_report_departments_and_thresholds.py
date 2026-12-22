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


def test_inventory_analysis_boundary_uses_each_warehouses_stock(menu_documents):
    clients, ids = menu_documents
    client = clients('warehouse')
    with w.app.app_context():
        material = w.db.session.get(w.Material, ids['material'])
        material.min_stock = 3
        material.max_stock = 8
        for wid, amount in zip(ids['warehouses'], (2, 3)):
            w.db.session.add(w.StockTransaction(material_id=material.id, warehouse_id=wid, quantity=amount,
                                               transaction_type='in', location=w.db.session.get(w.Warehouse, wid).name))
        w.db.session.commit()
    for wid, status, suggest in zip(ids['warehouses'], ('低于最低库存', '等于最低库存'), (6, 5)):
        scope = {'warehouse_id': wid}
        url = '/report/api/inventory_analysis'
        resp = client.get(url, query_string=scope)
        assert resp.status_code == 200
        row = next(r for r in resp.get_json()['data'] if r['code'] == 'MENU-M')
        assert (row['stock_status'], row['suggest_qty']) == (status, suggest)
        excel = _excel_rows(client.get(url, query_string={**scope, 'export': 'excel'}))
        assert next(r for r in excel if r['物料编码'] == 'MENU-M')['库存状态'] == status
    assert w._inventory_stock_status(4, 3) == '正常'
    assert w._inventory_stock_status(0, 3) == '缺货'
    assert w._inventory_stock_status(0, 0) == '正常'


@pytest.mark.parametrize(('stock', 'expected'), [(2, '低于最低库存'), (3, '等于最低库存'),
                                                (4, '低于安全库存'), (5, '等于安全库存')])
def test_stock_query_prompt_describes_exact_threshold(stock, expected):
    material = dict.fromkeys(['code', 'name', 'spec', 'unit', 'category', 'supplier', 'warehouse'], '')
    material.update(current_stock=stock, min_stock=3, safety_stock=5)
    prompt = w._build_stock_query_llm_prompt('查库存', material)
    assert expected in next(line for line in prompt.splitlines() if '⚠️' in line)


def test_inventory_analysis_counts_each_unit_across_pages(menu_documents):
    clients, ids = menu_documents
    client = clients('admin')
    first, second = ids['warehouses']
    with w.app.app_context():
        unit = w.Unit(code='METER', name='米')
        w.db.session.add(unit)
        w.db.session.flush()
        w.db.session.add(w.Material(code='TEST-CABLE', name='电缆', unit_id=unit.id))
        vendor = w.Supplier.query.filter_by(code='MENU-S').one().id
        w.db.session.commit()
    for wid, items in [(first, [('MENU-M', 2), ('TEST-CABLE', 5)]), (second, [('MENU-M', 3)])]:
        inbound = client.post('/in_order/add', json=dict(
            business_type='采购入库', warehouse_id=wid, supplier_id=vendor,
            items=[dict(code=code, quantity=q, price=1) for code, q in items]))
        assert inbound.status_code == 200, inbound.json
        done = client.post(f"/in_order/{inbound.json['id']}/complete", json={})
        assert done.status_code == 200, done.json

    url = '/report/api/inventory_analysis'
    for page in (1, 2):
        result = client.get(url, query_string=dict(warehouse_id=first, page_size=1, page=page, hide_zero=1))
        assert result.status_code == 200
        summary = result.json['summary']
        assert summary['count'] == 2 and len(result.json['data']) == 1
        assert summary['quantity'] is None, summary
        assert summary['quantity_text'] == '2 台 / 5 米'
        assert summary['unit_totals'] == [{'unit': '台', 'quantity': 2}, {'unit': '米', 'quantity': 5}]
    exported = _excel_rows(client.get(url, query_string=dict(warehouse_id=first, export='excel', hide_zero=1)))
    assert {(r['物料编码'], r['单位'], float(r['当前库存'])) for r in exported if r['物料编码']} == {
        ('MENU-M', '台', 2), ('TEST-CABLE', '米', 5)}
    other = client.get(url, query_string=dict(warehouse_id=second, hide_zero=1))
    assert other.json['summary']['quantity'] == 3
    assert other.json['summary']['unit_totals'] == [{'unit': '台', 'quantity': 3}]


def test_inventory_analysis_resolves_settings_only_when_needed(menu_documents, monkeypatch):
    _, ids = menu_documents
    calls = []

    def read_threshold(key, default):
        calls.append((key, default))
        return 45

    monkeypatch.setattr(w, 'get_system_setting_int', read_threshold)
    with w.app.app_context():
        query = w._sql_paged_inventory_analysis_report
        assert query({'include_prices': False})[1:] == ([], {'count': 0, 'quantity': 0.0}, 0)
        scope = {'warehouse_id': ids['warehouses'][0], 'include_prices': False}
        query(scope, idle_only=True, idle_threshold=30)
        assert calls == []
        columns, rows, summary, total = query(scope)
        assert calls == [('stock_idle_days', 90)]
        assert total == summary['count'] == len(rows) == 1
        assert rows[0]['code'] == 'MENU-M'
        assert {'price', 'stock_value'}.isdisjoint(c['field'] for c in columns)
        assert {'price', 'stock_value'}.isdisjoint(rows[0])
        assert 'amount' not in summary
