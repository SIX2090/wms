"""库存与收发存只按物料档案库位筛选，不按实际流水库位拆分。"""
from datetime import date
from io import BytesIO

import pytest
from openpyxl import load_workbook

import app as m
from tests.test_bug_2026_10_26_003_monthly_report import monthly
from tests.test_stock_summary_category import categorized, params, query


@pytest.fixture
def located(categorized):
    case = categorized
    with m.app.app_context():
        for code, location in [('A', 'A01-02'), ('LEGACY', 'A01-01'), ('B', 'A01-03'),
                               ('FREE', '   '), ('CARRY', 'X%_1')]:
            item = m.db.session.get(m.Material, case['mats'][code])
            item.storage_location = location
            item.name = '同名物料'
        supplier = m.Supplier(code='LOC', name='库位测试供应商')
        m.db.session.add(supplier)
        m.db.session.get(m.Material, case['mats']['A']).supplier = supplier
        for code, wh, qty in [('A', 'a', 85), ('LEGACY', 'a', 5), ('B', 'b', 777),
                              ('CARRY', 'a', 9), ('FREE', 'a', 2), ('ZERO', 'a', 0)]:
            m.db.session.add(m.LocationInventory(material_id=case['mats'][code],
                warehouse_id=case[wh], location='实际库位', quantity=qty))
        m.db.session.commit()
    return case


DETAILS = [('inventory', 'code', 'stock'), ('warehouse_monthly', 'material_code', 'ending_quantity'),
           ('material_movement', 'material_code', 'balance_quantity')]


@pytest.mark.parametrize('report,code,closing', DETAILS)
def test_report_material_scope(located, report, code, closing):
    case = located
    base = query(case, report)
    assert query(case, report, storage_location='  ') == base
    fields = [col['field'] for col in base['columns']]
    assert fields[fields.index(closing) + 1] == 'storage_location'
    filters = dict(storage_location=' A01 ', sort_field='storage_location', sort_order='asc')
    full = query(case, report, **filters)
    assert [(r[code], r['storage_location'], r[closing]) for r in full['data']] == [
        ('MONTH-LEGACY', 'A01-01', 5), ('MONTH-A', 'A01-02', 85)]
    page = query(case, report, **filters, page=2, page_size=1)
    assert page['total'] == 2 and page['data'] == full['data'][1:]
    assert page['summary'] == full['summary'] == base['summary']
    assert full['summary']['unit_totals'][0]['quantity' if report == 'inventory' else closing] == 90
    if report != 'material_movement':
        assert full['summary']['amount'] == 90 * 99
        assert query(case, report, supplier='库位测试', **filters)['total'] == 1
    assert query(case, report, **filters, warehouse_id=case['b'])['data'][0][closing] == 777
    assert query(case, report, **filters, material_code='MONTH-A')['total'] == 1
    assert query(case, report, category_id='', storage_location='%_')['total'] == 1
    assert query(case, report, storage_location='实际库位')['total'] == 0
    missing = query(case, report, category_id='', storage_location_empty='1')
    assert 'MONTH-FREE' in {row[code] for row in missing['data']}
    assert all(row['storage_location'] == '' for row in missing['data'])
    with m.app.app_context():
        m.db.session.get(m.Material, case['mats']['A']).storage_location = 'B02'
        m.set_system_setting('price_dimension_enabled', '0')
        m.db.session.commit()
    assert query(case, report, **filters)['total'] == 1
    changed = query(case, report, storage_location='B02')['data']
    assert [(r['storage_location'], r[closing]) for r in changed] == [('B02', 85)]
    assert 'price' not in changed[0]


@pytest.mark.parametrize('report,code,closing', DETAILS)
def test_location_output_and_legacy_builtin(located, report, code, closing):
    case = located
    from pathlib import Path
    folder = Path(m.app.static_folder) / 'uploads' / 'print_templates'
    folder.mkdir(parents=True, exist_ok=True)
    suffix = 'fee_v2' if report == 'warehouse_monthly' else 'default'
    old = folder / f'builtin_report_{report}_{suffix}.xlsx'
    old.write_bytes(b'old layout')
    with m.app.app_context():
        m.db.session.add(m.ExcelPrintTemplate(target_type='report', target_code='report_' + report,
            template_type='excel', name='旧版', is_default=True,
            excel_template_path='/static/uploads/print_templates/' + old.name))
        m.db.session.commit()
    selected = params(case, storage_location='A01', page=2, page_size=1)
    for url in (f'/report/api/{report}', f'/report/{report}/print_excel'):
        response = case['client'].get(url, query_string=dict(selected, export='excel'))
        assert response.status_code == 200
        book = load_workbook(BytesIO(response.data), read_only=True)
        try:
            cells = {value for row in book.active.values for value in row}
            assert {'库位', 'MONTH-A', 'MONTH-LEGACY', 'A01-01', 'A01-02'} <= cells
            assert 'MONTH-B' not in cells and 'MONTH-FREE' not in cells
        finally:
            book.close()
    preview = case['client'].get(f'/report/{report}/print_preview', query_string=selected)
    assert preview.status_code == 200
    assert all(v in preview.get_data(as_text=True) for v in ('库位', 'A01-02', 'A01-01'))
    assert old.read_bytes() == b'old layout'


def test_location_daily_grouping_and_views(located):
    case = located
    for view in ('inventory', 'warehouse_monthly', 'summary?summary_view=material', 'summary?summary_view=daily'):
        html = case['client'].get('/report/view/' + view).get_data(as_text=True)
        assert html.index('name="warehouse_id"') < html.index('name="storage_location"') < html.index('name="category_id"')
        assert 'name="storage_location_empty"' in html
    with m.app.app_context():
        order = m.OutOrder(order_no='LOC-OUT', date=date(2026, 10, 12), warehouse='A月报仓',
                           status='completed', operator_id=case['user'])
        m.db.session.add(order)
        m.db.session.flush()
        for code, qty in [('LEGACY', 3), ('A', 10)]:
            m.db.session.add(m.OutOrderItem(out_order_id=order.id, material_id=case['mats'][code],
                                            quantity=qty, price=2, amount=2 * qty))
        m.db.session.commit()
    result = query(case, 'summary', storage_location='A01-02')
    assert result['total'] == 1
    row = result['data'][0]
    assert (row['in_quantity'], row['out_quantity'], row['net_quantity']) == (5, 10, -5)
    assert 'storage_location' not in row
    assert query(case, 'summary', storage_location='A01')['summary']['out_quantity_total'] == 13
    assert query(case, 'summary', category_id='', storage_location_empty='1')['summary']['in_quantity_total'] == 2
