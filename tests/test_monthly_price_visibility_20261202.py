"""仓库月报随价格开关切换，查询、导出、内置及自定义打印读取相同数据。"""
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook, load_workbook

import app as w
from tests.test_bug_2026_10_26_003_monthly_report import monthly


def _cells(response):
    assert response.status_code == 200
    book = load_workbook(BytesIO(response.data), read_only=True)
    try:
        return list(book.active.values)
    finally:
        book.close()


def test_report_print_item_fields():
    from doc_print_excel import report_print_item_fields

    visible = [{'field': 'in_quantity'}]
    monthly_fields = report_print_item_fields('warehouse_monthly', visible)
    assert {'in_quantity', 'inventory_amount', 'subcontract_in_estimate_amount'} <= monthly_fields
    assert 'subcontract_in_estimate_amount' not in report_print_item_fields('out_detail', visible)


def test_price_toggle_query_export_and_builtin_print(monthly):
    client = monthly['client']
    params = dict(warehouse_id=monthly['a'], start_month='2026-10', end_month='2026-10',
                  material_code='MONTH-FREE', include_prices='1')
    for enabled in (True, False, True):
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            w.db.session.commit()
        payload = client.get('/report/api/warehouse_monthly', query_string=params).get_json()
        assert payload['status'] == 'success'
        fields = {c['field'] for c in payload['columns']}
        row, = payload['data']
        assert row['in_quantity'] == row['ending_quantity'] == 2
        money = {'price', 'price_status', 'in_amount', 'out_amount', 'in_reference_amount',
                 'in_verified_amount', 'out_verified_amount', 'in_without_price_quantity', 'out_without_price_quantity',
                 'out_reference_amount', 'subcontract_in_estimate_amount',
                 'subcontract_out_estimate_amount', 'inventory_amount'}
        if enabled:
            assert money <= fields and row['price'] == 99 and row['in_amount'] == 0
            assert row['inventory_amount'] == payload['summary']['amount'] == 198
        else:
            assert fields.isdisjoint(money) and money.isdisjoint(row)
            assert 'amount' not in payload['summary']
            assert money.isdisjoint(payload['summary'])
            empty = client.get('/report/api/warehouse_monthly', query_string=dict(
                params, warehouse_id=monthly['empty'], material_code='no-such-item')).get_json()
            assert not empty['data'] and 'amount' not in empty['summary']
            assert money.isdisjoint(c['field'] for c in empty['columns'])
        for url in ('/report/api/warehouse_monthly', '/report/warehouse_monthly/print_excel'):
            grid = _cells(client.get(url, query_string=dict(params, export='excel')))
            header = next(r for r in grid if '期末结存' in r)
            values = next(r for r in grid if 'MONTH-FREE' in r)
            assert values[header.index('期末结存')] == 2
            assert ('入库金额' in header) == enabled and ('单价' in header) == enabled
            if enabled:
                assert values[header.index('入库金额')] == 0
        preview = client.get('/report/warehouse_monthly/print_preview', query_string=params)
        assert preview.status_code == 200
        assert ('库存金额' in preview.get_data(as_text=True)) == enabled
        assert 'MONTH-FREE' in preview.get_data(as_text=True)


def test_custom_monthly_template_preserves_layout_and_masks_prices(monthly):
    folder = Path(w.app.static_folder) / 'uploads/print_templates'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'custom-monthly-prices.xlsx'
    wb = Workbook()
    wb.active.append(['自定义物料', '实收数量', '期末估值', '来源单金额'])
    wb.active.append(['{item.material_code}', '{item.in_quantity}',
                      '{item.inventory_amount}', '{item.in_amount}'])
    wb.save(path)
    wb.close()
    original = path.read_bytes()
    with w.app.app_context():
        template = w.ExcelPrintTemplate(target_type='report', target_code='report_warehouse_monthly',
                                         template_type='excel', name='月报明细',
                                         excel_template_path='/static/uploads/print_templates/' + path.name)
        w.db.session.add(template)
        w.db.session.commit()
        template_id = template.id
    args = dict(warehouse_id=monthly['a'], start_month='2026-10', end_month='2026-10',
                material_code='MONTH-FREE', template_id=template_id)
    for flag, expected in [('0', (None, None)), ('1', (198, 0))]:
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', flag)
            w.db.session.commit()
        preview = monthly['client'].get('/report/warehouse_monthly/print_preview', query_string=args)
        assert preview.status_code == 200 and '自定义物料' in preview.get_data(as_text=True)
        grid = _cells(monthly['client'].get('/report/warehouse_monthly/print_excel', query_string=args))
        assert grid[1][:4] == ('MONTH-FREE', 2, *expected)
    assert path.read_bytes() == original
