"""Behavioral contracts for the shared report entry points, using synthetic rows only."""
from datetime import date
from types import SimpleNamespace

import pytest
from flask import g
from sqlalchemy import column, select

import app as w


def test_filter_keywords_and_inclusive_dates():
    row = SimpleNamespace(code='SK-10', name='供应 商', spec='220V')
    assert w._material_matches(row, '220v  SK-10')
    assert not w._supplier_matches(row, '220V')
    assert w._supplier_matches(row, 'sk 供应')
    assert not w._material_matches(None, 'X')
    assert not w._supplier_matches(None, 'X')
    assert w._supplier_matches(None, '')
    assert w._material_matches(None, None)
    start, end = date(2026, 1, 1), date(2026, 1, 31)
    assert w._within_date_range(start, start, end)
    assert w._within_date_range(end, start, end)
    assert not w._within_date_range(None)
    assert not w._within_date_range(date(2026, 2, 1), start, end)


def test_truncation_tracks_largest_total_per_context():
    with w.app.test_request_context('/'):
        w._warn_report_row_limit(10, 10, 'at limit')
        assert not hasattr(g, '_report_truncated_total')
        w._warn_report_row_limit(17, 10, 'first')
        w._warn_report_row_limit(12, 10, 'second')
        assert g._report_truncated_total == 17
    with w.app.test_request_context('/'):
        assert not hasattr(g, '_report_truncated_total')
    w._warn_report_row_limit(4, 2, 'no context')


@pytest.mark.parametrize('field,order,expected', [
    (' code ', 'desc', 'code DESC, id DESC'),
    ('code', 'asc', 'code ASC, id ASC'),
    ('missing', 'desc', 'id ASC'),
])
def test_sql_order_keeps_tie_breaker_and_default(field, order, expected):
    code, key = column('code'), column('id')
    query = w._sql_order_by(select(key, code), {'code': code}, field, order, (key.asc(),), key)
    assert str(query).endswith('ORDER BY ' + expected)


def test_reference_fallback_never_links_to_unrelated_opening_line():
    doc = SimpleNamespace(id=88, doc_no='OP-88', warehouse_id=3)
    line = SimpleNamespace(doc=doc, material_id=12, warehouse_id=None)
    with w.app.test_request_context('/'):
        ref = w._report_reference_info
        assert ref('opening_stock', 7, opening_lines={7: line}, warehouse_id=4) == ('期初记录 #7', '')
        assert ref('opening_stock', 7, opening_lines={7: line}, material_id=99) == ('期初记录 #7', '')
        label, url = ref('opening_stock', 7, opening_lines={7: line}, warehouse_id=3, material_id=12)
        assert label == 'OP-88'
        assert url == w.url_for('opening_stock_doc_detail', id=88)
        assert w._report_detail_url('missing_synthetic_endpoint', 88) == ''
