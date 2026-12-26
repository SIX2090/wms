"""Sales audit regressions using app report functions with synthetic in-memory models."""
import ast
import io
import logging
import re
import sys
from datetime import date, datetime
from pathlib import Path

import pytest
from flask import Flask, g, send_file, url_for
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload, selectinload

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))

from db import db
from models import (Customer, DocumentPushLine, InOrder, InOrderItem, Material, OutOrder, OutOrderItem,
                    SalesOrder, SalesOrderItem, Supplier, Warehouse)
from services.report_catalog import STATUS_LABELS, _status_label
from services.sales_returns import check_shipment_return, returned_by_shipment
from services.warehouse_identity import warehouse_aliases
from utils import STOCK_COMPARE_EPSILON, round_money_product, round_to_2_decimals


@pytest.fixture
def sales_audit_component():
    app = Flask('sales-audit-repair')
    app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
    db.init_app(app)
    for name in ('out_order_detail', 'in_order_detail', 'sales_order_detail'):
        app.add_url_rule(f'/{name}/<int:id>', name, lambda id: str(id))
    source = ROOT / 'app' / 'app.py'
    names = {
        '_keyword_tokens', '_material_filter_clause', '_supplier_filter_clause', '_document_warehouse_scope',
        '_report_detail_url', '_report_check_row_limit', '_warn_report_row_limit', '_statement_scope_ready',
        '_customer_like_clause', '_scope_statement_query', '_append_customer_statement_row', '_customer_statement_rows',
        '_build_customer_reconciliation_report',
        'sales_return_remaining_check', '_build_return_quality_analysis_report', '_safe_float', '_hide_report_prices',
        '_build_report_excel_download', '_iter_report_export_batches', '_report_export_truncation',
        '_collect_report_export_rows', 'sort_report_rows', '_sort_rows', '_serialize_excel_value',
    }
    nodes = [node for path in (source, source.parent / 'services/report_catalog.py',
                             source.parent / 'services/report_export_batches.py',
                             source.parent / 'services/report_excel_download.py',
                             source.parent / 'services/customer_reconciliation_report.py',
                             source.parent / 'services/return_quality_report.py',
                             source.parent / 'services/report_filters.py',
                             source.parent / 'services/ledger_references.py',
                             source.parent / 'services/report_paging.py',
                             source.parent / 'services/sales_dispatch.py')
             for node in ast.parse(path.read_text(encoding='utf-8-sig')).body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    detail_source = ROOT / 'app' / 'services' / 'document_detail.py'
    nodes.extend(
        node for node in ast.parse(detail_source.read_text(encoding='utf-8-sig')).body
        if isinstance(node, ast.FunctionDef) and node.name == '_sales_returned_quantity_by_source_item'
    )
    from services.print_report_values import visible_report_data

    scope = dict(globals(), app=app, REPORT_ROW_LIMIT=50000, visible_report_data=visible_report_data)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), scope)
    scope.update(
        SQL_PAGED_REPORT_BUILDERS={}, _OUT_DETAIL_REPORT_TYPES=(),
        REPORT_BUILDERS={'customer_reconciliation': scope['_build_customer_reconciliation_report']},
        _get_report_definition=lambda *_: {'title': '客户对账'},
    )
    with app.test_request_context():
        assert db.engine.url.database == ':memory:'
        db.create_all()
        db.session.add_all([
            Warehouse(id=1, code='A', name='A仓'), Warehouse(id=2, code='B', name='B仓'),
            Customer(id=1, code='C1', name='甲'), Customer(id=2, code='C2', name='乙'),
            Material(id=1, code='M1', name='物料', price=80),
            SalesOrder(id=1, order_no='SO-A', date=date(2026, 11, 20), status='confirmed',
                       warehouse='A仓', warehouse_id=1, customer_id=1, contract_no='HT-A', currency='CNY'),
        ])
        db.session.flush()
        db.session.add(SalesOrderItem(id=1, sales_order_id=1, material_id=1, quantity=10, shipped_quantity=10,
                                      price=113, tax_rate=.13, contract_no='HT-A'))
        for identity, amount in ((1, 6), (2, 4)):
            shipment = OutOrder(id=identity, order_no=f'OUT-{identity}', date=date(2026, 11, 25),
                                warehouse='A仓', status='completed', business_type='销售出库',
                                source_sales_order_id=1, customer='甲')
            db.session.add(OutOrderItem(id=identity, out_order=shipment, material_id=1, quantity=amount,
                                       price=113, amount=113 * amount, source_sales_order_item_id=1, contract_no='HT-A'))
        db.session.commit()
        yield scope
        db.session.remove()


def _return(identity, amount, *, shipment_id=2, customer_id=1, status='completed'):
    order = InOrder(id=identity, order_no=f'RET-{identity}', date=date(2026, 12, 5), warehouse='B仓',
                    business_type='销售退货入库', status=status, customer_id=customer_id, source_sales_order_id=1)
    db.session.add(InOrderItem(id=identity, in_order=order, material_id=1, quantity=amount, price=113,
                               amount=113 * amount, contract_no='HT-A',
                               source_sales_order_item_id=1 if shipment_id else None))
    db.session.flush()
    if shipment_id:
        db.session.add(DocumentPushLine(source_document_type='sales_out', source_document_id=shipment_id,
            source_document_no=f'OUT-{shipment_id}', source_item_id=shipment_id, target_document_type='sales_return',
            target_document_id=identity, target_document_no=order.order_no, target_item_id=identity,
            pushed_quantity=amount, created_by=1, request_id=f'case-{identity}', status='active'))
    db.session.commit()
    return order


@pytest.mark.parametrize('number_only', [False, True])
def test_completed_header_only_return_blocks_shipment_and_completion(sales_audit_component, number_only):
    scope = sales_audit_component
    old = _return(1, 10, shipment_id=None)
    if number_only:
        old.source_sales_order_id = None
        old.source_sales_order_no = 'SO-A'
        db.session.commit()
    draft = _return(2, 1, status='pending')
    for check in (check_shipment_return, lambda order: scope['sales_return_remaining_check'](order, require_shipment=True)):
        accepted, reason = check(draft)
        assert not accepted and 'RET-1' in reason and '历史退货' in reason
    assert draft.status == 'pending' and old.status == 'completed'
    assert old.items[0].source_sales_order_item_id is None
    assert returned_by_shipment(2) == {}
    old.status = 'pending'
    db.session.commit()
    assert check_shipment_return(draft) == (True, '')


def test_unassigned_shipment_returns(sales_audit_component):
    from services.sales_returns import unassigned_shipment_returns

    _return(1, 2, shipment_id=None)
    shipment = db.session.get(OutOrder, 2)
    shipment.source_sales_order_id = None
    other_sale = SalesOrder(order_no='SO-B', customer_id=1, currency='CNY', contract_no='HT-B')
    other_line = SalesOrderItem(sales_order=other_sale, material_id=1, quantity=3, shipped_quantity=3, price=99)
    other_ship_line = OutOrderItem(out_order=shipment, source_sales_order_item=other_line,
                                   material_id=1, quantity=3, price=99, amount=297)
    db.session.add(other_ship_line)
    db.session.flush()
    assert unassigned_shipment_returns(shipment) == {2: ['RET-1']}
    assert other_ship_line.id not in unassigned_shipment_returns(shipment)


def test_return_price_and_contract_are_verified_before_statement_totals(sales_audit_component):
    build_report = sales_audit_component['_build_customer_reconciliation_report']
    filters = {'all_warehouses': True, 'customer_id': 1}
    period = {'warehouse_id': 2, 'start_date': date(2026, 12, 1),
              'contract_no': 'HT-A', 'contract_movements': True, 'customer_id': 1}
    returned = _return(1, 2)
    item = returned.items[0]
    item.contract_no, item.price, item.amount = 'HT-B', 80, 160
    db.session.commit()
    assert build_report(filters)[2]['amount'] == 1130
    assert build_report(period)[1] == []
    _, pending, _ = build_report(dict(filters, statement_review=True, contract_no='HT-A'))
    row, = pending
    assert (row['source_contract_no'], row['recorded_contract_no'], row['source_amount'], row['recorded_amount']) == (
        'HT-A', 'HT-B', 226, 160)
    assert row['source_shipment_no'] == 'OUT-2' and row['quantity'] == -2
    _, masked, _ = build_report(dict(filters, statement_review=True, include_prices=False))
    assert 'source_price' not in masked[0] and 'recorded_amount' not in masked[0]
    item.contract_no, item.price, item.amount = 'HT-A', 113, 226
    db.session.commit()
    assert build_report(filters)[2]['amount'] == 904
    assert build_report(period)[2]['amount'] == -226
    assert build_report(dict(filters, statement_review=True))[1] == []


def test_blank_and_invalid_sales_currency_are_pending_not_cny(sales_audit_component):
    build_report = sales_audit_component['_build_customer_reconciliation_report']
    ret = _return(1, 2)
    sale = db.session.get(SalesOrder, 1)
    filters = {'all_warehouses': True, 'customer_id': 1}
    for unknown in (' ', 'VOID', ''):
        sale.currency = unknown
        db.session.flush()
        _, normal, summary = build_report(filters)
        assert not normal and not summary['currency_totals']
        _, pending, _ = build_report(dict(filters, statement_review=True))
        assert {row['order_no'] for row in pending} == {'RET-1', 'OUT-1', 'OUT-2'}
        assert {row['currency'] for row in pending} == {'待核'}
    sale.currency = ' usd '
    db.session.flush()
    assert build_report(filters)[2]['currency_totals'] == [{'currency': 'USD', 'amount': 904}]
    assert ret.items[0].amount == 226


def test_return_quality_conflict_is_pending_for_both_parties(sales_audit_component):
    quality = sales_audit_component['_build_return_quality_analysis_report']
    ret = _return(1, 2, customer_id=2)
    for customer_id in (1, 2):
        _, rows, _ = quality({'warehouse_id': 2, 'customer_id': customer_id, 'return_direction': 'sales'})
        row, = rows
        assert row['direction_label'] == '销售退货待核'
        assert (row['order_no'], row['source_shipment_no'], row['warehouse']) == ('RET-1', 'OUT-2', 'B仓')
        assert row['return_quantity'] == 2 and row['return_rate_pct'] is None
    ret.customer_id = 1
    db.session.commit()
    _, rows, _ = quality({'warehouse_id': 2, 'customer_id': 1, 'return_direction': 'sales'})
    row, = rows
    assert (row['party'], row['return_rate_pct'], row['return_quantity']) == ('甲', None, 2)
    assert not quality({'warehouse_id': 2, 'customer_id': 2, 'return_direction': 'sales'})[1]


def test_scope_statement_return_customer(sales_audit_component, tmp_path):
    from openpyxl import Workbook, load_workbook
    from doc_print_excel import render_report_excel_print
    from services.report_print_preview import build_report_print_preview

    statement = sales_audit_component['_customer_statement_rows']
    returned = _return(1, 2)
    many = InOrder(order_no='OLDER', warehouse='B仓', date=date(2026, 11, 30), customer_id=2,
                   status='completed', business_type='销售退货入库')
    db.session.add(many)
    db.session.flush()
    db.session.execute(db.insert(InOrderItem), [
        {'in_order_id': many.id, 'material_id': 1, 'quantity': 1, 'price': 113, 'amount': 113}
        for _ in range(50100)
    ])
    db.session.commit()
    row, = statement({'warehouse_id': 2, 'customer_id': 1})
    assert (row['order_no'], row['amount']) == (returned.order_no, -226)
    assert not getattr(g, '_report_truncated_total', 0)
    filters = {'warehouse_id': 2, 'customer_id': 1}
    kind = 'customer_reconciliation'
    response = sales_audit_component['_build_report_excel_download'](kind, filters)
    response.direct_passthrough = False
    values = list(load_workbook(io.BytesIO(response.get_data())).active.values)
    titles, detail = values
    assert detail[titles.index('出库/退货单号')] == returned.order_no and -226 in detail

    columns, export_rows, truncated, raw_total = sales_audit_component['_collect_report_export_rows'](kind, filters)
    assert not truncated and raw_total == 1
    workbook = Workbook()
    workbook.active['A1'] = '{item.order_no}'
    workbook.active['B1'] = '{item.amount}'
    path = tmp_path / 'statement.xlsx'
    workbook.save(path)
    printed, _, _ = render_report_excel_print(kind, '客户对账', columns, export_rows, resolved_layout=(None, path))
    assert tuple(load_workbook(printed).active.values) == ((returned.order_no, -226),)
    preview = build_report_print_preview('客户对账', columns, export_rows, path, report_type=kind)
    assert returned.order_no in str(preview) and '-226' in str(preview)


def test_sales_statement_currency():
    from services.reconciliation_reports import sales_statement_currency

    assert [sales_statement_currency(value) for value in (' cny ', 'USD', 'hKd', 'VOID', ' ', None)] == [
        'CNY', 'USD', 'HKD', '', '', '',
    ]


def test_iter_statement_return_sources(sales_audit_component):
    from services.sales_returns import iter_statement_return_sources

    _return(1, 2)
    _return(2, 1, shipment_id=None)
    first, last = list(iter_statement_return_sources(InOrderItem.query.order_by(InOrderItem.id)))
    assert first[0].id == 1 and first[1][0][1].out_order.order_no == 'OUT-2'
    assert last[0].id == 2 and not last[1]


def test_unassigned_return_message():
    from services.sales_returns import unassigned_return_message

    message = unassigned_return_message([f'RET-{n}' for n in range(6)])
    assert 'RET-0' in message and 'RET-4' in message and 'RET-5' not in message
    assert '等 6 张' in message


def test_sales_return_report_rows(sales_audit_component):
    from services.sales_returns import sales_return_report_rows

    correct = _return(1, 2)
    conflict = _return(2, 1, customer_id=2)
    recorded = list(sales_return_report_rows([correct, conflict]))
    assert [(item.id, sale.id, party.id, currency, pending) for item, sale, party, currency, pending in recorded] == [
        (1, 1, 1, 'CNY', False), (2, 1, 1, 'CNY', True),
    ]



def test_report_print_amount(tmp_path):
    from openpyxl import Workbook, load_workbook
    from doc_print_excel import render_report_excel_print
    from services.report_print_preview import build_report_print_preview
    from services.sales_report_print import render_sales_report_excel

    template = Workbook()
    template.active['A1'] = '{total_amount}'
    template.active['A2'] = '{item.amount}'
    template.active['B2'] = '{item.currency}'
    path = tmp_path / 'currency.xlsx'
    template.save(path)
    rows = [{'amount': 1130, 'currency': 'CNY'}, {'amount': 100, 'currency': 'USD'},
            {'amount': 99, 'currency': ' '}]
    columns = [{'field': 'amount', 'title': '金额', 'type': 'money'}, {'field': 'currency', 'title': '币别'}]
    expected = 'CNY 1,130.00 / USD 100.00 / 币别待核 1 行'
    report, _, _ = render_report_excel_print('customer_reconciliation', '对账', columns, rows,
                                             resolved_layout=(None, path))
    assert load_workbook(report).active['A1'].value == expected
    report = render_sales_report_excel('执行', columns, rows, path, report_type='sales_execution')
    assert load_workbook(report).active['A1'].value == expected
    for kind in ('customer_reconciliation', 'sales_execution'):
        preview = build_report_print_preview('检查', columns, rows, path, report_type=kind)
        assert expected in str(preview)
        preview = build_report_print_preview('检查', columns, rows, path, report_type=kind, include_prices=False)
        assert expected not in str(preview) and '1,130' not in str(preview)


def test_serialize_excel_value_edge_cases():
    from decimal import Decimal
    from services.report_catalog import _serialize_excel_value

    text_col = {'field': 'remark', 'title': '备注'}
    num_col = {'field': 'qty', 'title': '数量', 'type': 'number'}
    flag_col = {'field': 'active', 'title': '启用'}
    date_col = {'field': 'biz_date', 'title': '日期'}
    status_col = {'field': 'status', 'title': '状态', 'type': 'status'}

    assert _serialize_excel_value(text_col, {}) == ''
    assert _serialize_excel_value(text_col, {'remark': None}) == ''
    assert _serialize_excel_value(num_col, {'qty': 0}) == 0
    assert _serialize_excel_value(num_col, {'qty': 0.0}) == 0.0
    assert _serialize_excel_value(flag_col, {'active': False}) is False
    d = date(2026, 12, 23)
    assert _serialize_excel_value(date_col, {'biz_date': d}) == d
    assert _serialize_excel_value(num_col, {'qty': 12.3456}) == 12.3456
    assert _serialize_excel_value(num_col, {'qty': Decimal('10.2500')}) == Decimal('10.2500')
    assert _serialize_excel_value(status_col, {'status': 'completed'}) == '已完成'
    assert _serialize_excel_value(status_col, {'status': 'pending'}) == '待处理'
    assert _serialize_excel_value(status_col, {'status': 'custom_unknown'}) == 'custom_unknown'
    assert _serialize_excel_value(status_col, {'status': ''}) == '-'
    assert _serialize_excel_value(status_col, {'status': None}) == ''
