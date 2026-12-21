"""收发存三个页签按物料档案分类筛选，按仓和筛选后全量核对。"""
from datetime import date
from io import BytesIO

import pytest
from openpyxl import load_workbook

import app as m
from tests.test_bug_2026_10_26_003_monthly_report import monthly


@pytest.fixture
def categorized(monthly):
    with m.app.app_context():
        parent = m.MaterialCategory(code='CAT-P', name='电气元件')
        child = m.MaterialCategory(code='CAT-C', name='断路器', parent=parent)
        other = m.MaterialCategory(code='CAT-O', name='辅料')
        m.db.session.add_all([parent, child, other])
        for category, codes in ((parent, ['A']), (child, ['B', 'LEGACY', 'UNKNOWN']),
                                (other, ['METRE', 'ZERO', 'CARRY'])):
            for code in codes:
                m.db.session.get(m.Material, monthly['mats'][code]).category = category
        m.db.session.commit()
        monthly.update(parent=parent.id, child=child.id)
    return monthly


def params(case, **changes):
    return dict({'warehouse_id': case['a'], 'category_id': case['parent'],
                 'start_date': '2026-09-01', 'end_date': '2026-10-31'}, **changes)


def query(case, report, **changes):
    response = case['client'].get('/report/api/' + report, query_string=params(case, **changes))
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def test_summary_category_views_and_invalid_filter(categorized):
    case = categorized
    for view, report in [('warehouse_monthly', 'warehouse_monthly'),
                         ('summary?summary_view=material', 'material_movement'),
                         ('summary?summary_view=daily', 'summary')]:
        html = case['client'].get('/report/view/' + view).get_data(as_text=True)
        assert 'name="category_id"' in html and '电气元件' in html and '断路器' in html
        assert '全部分类' in html and '未分类' in html
        invalid = case['client'].get('/report/api/' + report, query_string=params(case, category_id='x'))
        assert invalid.status_code == 400 and '物料分类' in invalid.get_json()['msg']


@pytest.mark.parametrize('report,closing', [('warehouse_monthly', 'ending_quantity'),
                                             ('material_movement', 'balance_quantity')])
def test_summary_category_balances_and_output(categorized, report, closing):
    case = categorized
    expected = {'MONTH-A': 85, 'MONTH-LEGACY': 5}
    full = query(case, report)
    assert {r['material_code']: r[closing] for r in full['data']} == expected
    page = query(case, report, page=2, page_size=1)
    assert len(page['data']) == 1 and page['total'] == 2
    assert page['summary'] == full['summary']
    assert page['summary']['unit_totals'][0][closing] == sum(expected.values())
    child = query(case, report, category_id=case['child'])
    assert [r['material_code'] for r in child['data']] == ['MONTH-LEGACY']
    second = query(case, report, warehouse_id=case['b'])
    assert [(r['material_code'], r[closing]) for r in second['data']] == [('MONTH-B', 777)]
    assert query(case, report, material_code='MONTH-METRE')['total'] == 0
    assert query(case, report, category_id=999999)['total'] == 0
    assert [r['material_code'] for r in query(case, report, category_id='uncategorized')['data']] == ['MONTH-FREE']
    assert query(case, report, category_id='')['total'] > full['total']
    selected = params(case, page=2, page_size=1)
    for url in (f'/report/api/{report}', f'/report/{report}/print_excel'):
        response = case['client'].get(url, query_string=dict(selected, export='excel'))
        assert response.status_code == 200
        book = load_workbook(BytesIO(response.data), read_only=True)
        try:
            cells = {cell for row in book.active.iter_rows(values_only=True) for cell in row}
            assert cells & {'MONTH-' + code for code in case['mats']} == set(expected)
        finally:
            book.close()
    preview = case['client'].get(f'/report/{report}/print_preview', query_string=selected)
    html = preview.get_data(as_text=True)
    assert preview.status_code == 200 and all(code in html for code in expected)
    assert 'MONTH-METRE' not in html and 'MONTH-FREE' not in html


def test_summary_category_before_daily_grouping(categorized):
    case = categorized
    with m.app.app_context():
        order = m.OutOrder(order_no='CAT-OUT', date=date(2026, 10, 12), warehouse='A月报仓',
                           status='completed', operator_id=case['user'])
        m.db.session.add(order)
        m.db.session.flush()
        for code, qty in [('LEGACY', 3), ('FREE', 10)]:
            m.db.session.add(m.OutOrderItem(out_order_id=order.id, material_id=case['mats'][code],
                                            quantity=qty, price=2, amount=2 * qty))
        m.db.session.commit()
    result = query(case, 'summary')
    assert result['total'] == 1
    row = result['data'][0]
    assert (row['in_quantity'], row['out_quantity'], row['net_quantity']) == (5, 3, 2)
    assert result['summary']['net_quantity_total'] == 2
    assert query(case, 'summary', category_id=case['child'])['summary']['out_quantity_total'] == 3
    unassigned = query(case, 'summary', category_id='uncategorized', page_size=1)
    assert unassigned['total'] == 2
    assert unassigned['summary']['net_quantity_total'] == -8
