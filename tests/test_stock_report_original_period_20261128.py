"""Report totals follow the original business period of verified corrections."""
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

import app as m
from tests.test_bug_2026_10_26_003_monthly_report import monthly


@pytest.mark.parametrize('known,expected', [(True, (-2, 0)), (False, (0, 2))])
def test_stock_report_flow(known, expected):
    from services.stock_report_flow import stock_report_flow

    transaction = SimpleNamespace(quantity=-2, transaction_type='adjust_in_item', reference_type='in_order')
    incoming, outgoing = stock_report_flow(transaction, original_document_known=known)
    assert (incoming, outgoing) == expected
    assert incoming - outgoing == Decimal('-2')


@pytest.mark.parametrize('correction', ['partial', 'cancelled', 'recompleted', 'return', 'outbound'])
def test_stock_reports_original_period(monthly, correction):
    a, b = monthly['a'], monthly['b']
    with m.app.app_context():
        material = m.Material(code='ORIGINAL-PERIOD', name='跨月更正测试物料', price=9)
        m.db.session.add(material)
        m.db.session.flush()
        mid = material.id
        warehouse = m.db.session.get(m.Warehouse, a)
        outbound = correction == 'outbound'
        model = m.OutOrder if outbound else m.InOrder
        doc = model(order_no='ORIGINAL', date=date(2026, 10, 11), warehouse=warehouse.name,
                    status='pending' if correction in ('cancelled', 'outbound') else 'completed')
        m.db.session.add(doc)
        m.db.session.flush()

        def txn(kind, quantity, day, source=None, reference_type=None, wid=a):
            m.db.session.add(m.StockTransaction(
                material_id=mid, transaction_type=kind, quantity=quantity,
                warehouse_id=wid, created_at=datetime.fromisoformat(day),
                reference_id=source.id if source else None, reference_type=reference_type))

        if outbound:
            txn('opening', 12, '2026-09-01')
            txn('out', -5, '2026-10-11', doc, 'out_order')
            txn('revert_out', 5, '2026-11-03', doc, 'out_order')
            october = (12, 0, 0, 12)
            november = (12, 0, 0, 12)
        else:
            final_quantity = {'partial': 8, 'cancelled': 0, 'recompleted': 8, 'return': 10}[correction]
            if final_quantity:
                m.db.session.add(m.InOrderItem(in_order_id=doc.id, material_id=mid,
                                              quantity=final_quantity, price=8, amount=final_quantity * 8))
            txn('in', 10, '2026-10-11', doc, 'in_order')
            if correction == 'partial':
                txn('adjust_in_item', -2, '2026-11-03', doc, 'in_order')
            elif correction in ('cancelled', 'recompleted'):
                txn('revert_in', -10, '2026-11-03', doc, 'in_order')
                if correction == 'recompleted':
                    txn('in', 8, '2026-11-04', doc, 'in_order')
            else:
                returned = m.OutOrder(order_no='RETURN', date=date(2026, 11, 4), warehouse=warehouse.name,
                                      status='completed', business_type='采购退货出库')
                m.db.session.add(returned)
                m.db.session.flush()
                m.db.session.add(m.OutOrderItem(out_order_id=returned.id, material_id=mid,
                                               quantity=2, price=8, amount=16))
                txn('out', -2, '2026-11-04', returned, 'out_order')
            october = (0, final_quantity, 0, final_quantity)
            november = (10, 0, 2, 8) if correction == 'return' else (final_quantity, 0, 0, final_quantity)
        txn('in', 50, '2026-10-11', wid=b)
        m.db.session.commit()

        for month, last_day, expected in [(10, 31, october), (11, 30, november)]:
            filters = dict(warehouse_id=a, material_code='ORIGINAL-PERIOD',
                           start_date=date(2026, month, 1), end_date=date(2026, month, last_day))
            movement = m._build_material_movement_report(filters)[1][0]
            monthly_row = m._build_warehouse_monthly_report(filters)[1][0]
            ledger = m._collect_ledger_rows(filters)
            closing = ledger[-1]
            for row in (movement, closing):
                assert tuple(row[name] for name in
                             ('opening_quantity', 'in_quantity', 'out_quantity', 'balance_quantity')) == expected
            assert tuple(monthly_row[name] for name in
                         ('beginning_quantity', 'in_quantity', 'out_quantity', 'ending_quantity')) == expected
            assert monthly_row['in_amount'] == pytest.approx(expected[1] * 8)
            assert monthly_row['out_amount'] == pytest.approx(expected[2] * 8)
            if month == 10 and correction != 'return':
                reversal = next(row for row in ledger if abs(row['quantity']) in (2, 5, 10)
                                and (row['in_quantity'] < 0 or row['out_quantity'] < 0))
                assert reversal['date'] == '2026-10-11'

    if correction == 'partial':
        response = monthly['client'].get('/api/mobile/report/stock_ledger', query_string={
            'warehouse_id': a, 'material_code': 'ORIGINAL-PERIOD',
            'start_date': '2026-10-01', 'end_date': '2026-10-31',
        })
        assert response.status_code == 200
        ledger = response.get_json()['data']
        assert ledger['summary']['total_in_quantity'] == 8
        assert ledger['summary']['total_out_quantity'] == 0
        assert [(row['in_quantity'], row['out_quantity'], row['balance_quantity'])
                for row in ledger['items']] == [(10, 0, 10), (-2, 0, 8)]
        assert '入库更正' in ledger['items'][1]['reference_type']
        for report, expected_headers in (
            ('material_movement', ('本期入库', '本期出库')),
            ('warehouse_monthly', ('入库数量', '出库数量')),
        ):
            response = monthly['client'].get(f'/report/api/{report}', query_string={
                'warehouse_id': a, 'material_code': 'ORIGINAL-PERIOD', 'export': 'excel',
                'start_date': '2026-10-01', 'end_date': '2026-10-31',
                'start_month': '2026-10', 'end_month': '2026-10',
            })
            assert response.status_code == 200
            workbook = load_workbook(BytesIO(response.data), read_only=True)
            try:
                headers, first, *_ = workbook.active.values
                assert first[0] == 'ORIGINAL-PERIOD'
                assert tuple(first[headers.index(header)] for header in expected_headers) == (8, 0)
            finally:
                workbook.close()
