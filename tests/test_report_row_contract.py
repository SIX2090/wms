"""报表内存分页与导出共用的行顺序契约。"""

import app as m
import pytest


def test_report_row_service_binding():
    from services import report_filters

    assert m.sort_report_rows is report_filters.sort_report_rows
    assert m._paginate_rows is report_filters._paginate_rows


def test_report_sort_keys():
    rows = [{'k': 'b'}, {'k': 'A'}, {'k': 'a'}, {'k': None}, {}]
    old = [row.copy() for row in rows]
    for order, indices in [('asc', [1, 2, 0, 3, 4]), ('desc', [3, 4, 0, 1, 2])]:
        result = m.sort_report_rows('inventory', rows, 'k', order)
        assert isinstance(result, list)
        assert result == [old[i] for i in indices]
        assert rows == old
    for field in ('', 'missing'):
        assert m.sort_report_rows('inventory', rows, field, 'desc') is rows
    assert m.sort_report_rows('ledger', rows, 'k', 'asc') is rows
    assert m._paginate_rows([], 1, 2) == []


@pytest.mark.parametrize('kind,expected', [('inventory', [5, 4, 3, 2, 1]), ('ledger', [4, 3, 5, 1, 2])])
def test_report_pages_and_export(monkeypatch, kind, expected):
    rows = [{'stock': value} for value in (4, 3, 5, 1, 2)]
    monkeypatch.setitem(m.REPORT_BUILDERS, kind, lambda filters: ([], rows, {'stock': 15}))
    monkeypatch.delitem(m.SQL_PAGED_REPORT_BUILDERS, kind, raising=False)
    filters = dict(page_size=2, sort_field='stock', sort_order='desc', export='')
    with m.app.test_request_context():
        for page in (1, 2, 3, 4):
            result = m._build_report_payload(kind, dict(filters, page=page))
            assert [r['stock'] for r in result['rows']] == expected[2 * page - 2:2 * page]
            assert [r['stock'] for r in result['all_rows']] == expected
            assert (result['total'], result['total_pages'], result['summary']) == (5, 3, {'stock': 15})
        batches = m._iter_report_export_batches(kind, filters)
        assert [r['stock'] for _, batch in batches for r in batch] == expected
        export = m._build_report_payload(kind, dict(filters, export='excel', page=2))
        assert [r['stock'] for r in export['rows']] == expected
