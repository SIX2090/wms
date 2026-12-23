# -*- coding: utf-8 -*-
"""报表导出与模板打印批次收集服务契约测试（app/services/report_export_batches.py）。"""
from __future__ import annotations

import pytest
from flask import g

import app as m
from services.report_export_batches import (
    _collect_report_export_rows,
    _iter_report_export_batches,
    _report_export_truncation,
)


COLUMNS = [{'field': 'seq', 'title': '序号'}, {'field': 'balance_quantity', 'title': '结存'}]


def _make_sql_paged_builder(dataset, *, empty_tail_at_page=None):
    seen_calls = []

    def _builder(batch_filters):
        seen_calls.append(dict(batch_filters))
        sort_field = batch_filters.get('sort_field') or 'seq'
        reverse = (batch_filters.get('sort_order') or 'asc') == 'desc'
        ordered = sorted(dataset, key=lambda r: (r[sort_field], r['id']), reverse=reverse)
        total = batch_filters.get('_known_total')
        if total is None:
            total = len(ordered) if empty_tail_at_page is None else len(ordered) + 10
        page = batch_filters['page']
        size = batch_filters['page_size']
        if empty_tail_at_page is not None and page >= empty_tail_at_page:
            return COLUMNS, [], {'skipped': batch_filters.get('_skip_summary')}, total
        start = (page - 1) * size
        return COLUMNS, ordered[start:start + size], {'skipped': batch_filters.get('_skip_summary')}, total

    return _builder, seen_calls


@pytest.mark.parametrize(
    ('row_count', 'batch_size', 'expected_batch_lengths'),
    [
        (0, 3, [0]),
        (6, 3, [3, 3]),
        (7, 3, [3, 3, 1]),
    ],
)
def test_sql_paged_export_batches_zero_exact_and_remainder(row_count, batch_size, expected_batch_lengths):
    dataset = [{'id': i, 'seq': (i * 7) % 11} for i in range(1, row_count + 1)]
    builder, seen_calls = _make_sql_paged_builder(dataset)
    original_filters = {'warehouse_id': 1, 'sort_field': 'seq', 'sort_order': 'asc', 'export': 'excel', 'page': 9}
    snapshot = dict(original_filters)

    batches = list(
        _iter_report_export_batches(
            'synthetic_sql',
            original_filters,
            sql_paged_builders={'synthetic_sql': builder},
            report_builders={},
            batch_size=batch_size,
        )
    )
    assert original_filters == snapshot, '导出分批不得修改传入的原筛选条件字典'
    assert [len(rows) for _, rows in batches] == expected_batch_lengths
    merged = [row for _, rows in batches for row in rows]
    expected_sorted = sorted(dataset, key=lambda r: (r['seq'], r['id']))
    assert merged == expected_sorted
    assert len({r['id'] for r in merged}) == row_count

    assert seen_calls[0]['_known_total'] is None
    for idx, call in enumerate(seen_calls, start=1):
        assert call['page'] == idx
        assert call['page_size'] == batch_size
        assert call['export'] == ''
        assert call['_skip_summary'] is True
        if idx > 1:
            assert call['_known_total'] == row_count


def test_sql_paged_empty_tail_and_early_termination():
    dataset = [{'id': i, 'seq': i} for i in range(1, 4)]
    builder, seen_calls = _make_sql_paged_builder(dataset, empty_tail_at_page=2)
    batches = list(
        _iter_report_export_batches(
            'synthetic_tail',
            {'warehouse_id': 1},
            sql_paged_builders={'synthetic_tail': builder},
            report_builders={},
            batch_size=3,
        )
    )
    assert [len(rows) for _, rows in batches] == [3, 0]
    assert len(seen_calls) == 2

    gen_builder, gen_calls = _make_sql_paged_builder([{'id': i, 'seq': i} for i in range(1, 10)])
    gen = _iter_report_export_batches(
        'synthetic_early',
        {'warehouse_id': 1},
        sql_paged_builders={'synthetic_early': gen_builder},
        report_builders={},
        batch_size=2,
    )
    assert gen_calls == []
    first_cols, first_rows = next(gen)
    gen.close()
    assert first_cols == COLUMNS and len(first_rows) == 2
    assert len(gen_calls) == 1


def test_app_entry_preserves_lazy_lookup_and_error_timing(monkeypatch):
    gen_bad = m._iter_report_export_batches('__nonexistent_report__', {'warehouse_id': 1})
    with pytest.raises(ValueError, match='unsupported report type'):
        next(gen_bad)

    dataset = [{'id': i, 'seq': i} for i in range(1, 6)]
    builder, seen_calls = _make_sql_paged_builder(dataset)
    lazy_gen = m._iter_report_export_batches('__dynamic_sql__', {'warehouse_id': 1})
    monkeypatch.setitem(m.SQL_PAGED_REPORT_BUILDERS, '__dynamic_sql__', builder)
    monkeypatch.setattr(m, 'REPORT_EXPORT_BATCH_SIZE', 2)
    batches = list(lazy_gen)
    assert [len(rows) for _, rows in batches] == [2, 2, 1]
    assert [c['page_size'] for c in seen_calls] == [2, 2, 2]


def test_memory_report_sorting_vs_ledger_running_balance_preserved():
    ledger_rows = [
        {'reference_type': '期初结存', 'seq': 99, 'balance_quantity': 10.0},
        {'reference_type': '入库单', 'seq': 1, 'balance_quantity': 15.0},
        {'reference_type': '领料单', 'seq': 50, 'balance_quantity': 12.0},
        {'reference_type': '本期合计', 'seq': 0, 'balance_quantity': 12.0},
    ]
    mem_rows = [{'seq': 2}, {'seq': 5}, {'seq': 1}]
    builders = {
        'ledger': lambda _f: (COLUMNS, list(ledger_rows), {}),
        'custom_mem': lambda _f: (COLUMNS, list(mem_rows), {}),
    }

    _, out_ledger = next(
        _iter_report_export_batches(
            'ledger',
            {'sort_field': 'seq', 'sort_order': 'asc'},
            sql_paged_builders={},
            report_builders=builders,
        )
    )
    assert out_ledger == ledger_rows
    assert [r['balance_quantity'] for r in out_ledger] == [10.0, 15.0, 12.0, 12.0]

    _, out_mem = next(
        _iter_report_export_batches(
            'custom_mem',
            {'sort_field': 'seq', 'sort_order': 'desc'},
            sql_paged_builders={},
            report_builders=builders,
        )
    )
    assert [r['seq'] for r in out_mem] == [5, 2, 1]


def test_truncation_flag_cleared_after_read_and_outside_request_context():
    assert _report_export_truncation('custom_mem', 4, sql_paged_builders={}) == (False, 4)

    with m.app.test_request_context():
        g._report_truncated_total = 50005
        assert _report_export_truncation('sql_kind', 10, sql_paged_builders={'sql_kind': object()}) == (False, None)
        assert g._report_truncated_total == 50005

        assert _report_export_truncation('ledger', 102, sql_paged_builders={}) == (True, 50005)
        assert g._report_truncated_total == 0
        assert _report_export_truncation('ledger', 102, sql_paged_builders={}) == (False, 102)

        def _truncated_builder(_f):
            g._report_truncated_total = 60000
            return COLUMNS, [{'seq': 1, 'balance_quantity': 1.0}], {}

        cols, rows, truncated, raw_total = _collect_report_export_rows(
            'ledger',
            {},
            sql_paged_builders={},
            report_builders={'ledger': _truncated_builder},
        )
        assert cols == COLUMNS and len(rows) == 1
        assert (truncated, raw_total) == (True, 60000)
        assert g._report_truncated_total == 0
