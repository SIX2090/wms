"""Detect wrong transfer legs even when totals agree and locations are disabled."""
import pytest
import app as w
from services.warehouse_stock_service import inventory_reconciliation_summary
from tests.test_document_import_warehouses import import_state, snapshot


@pytest.mark.parametrize('fault', ['swapped', 'quantity', 'missing', 'unknown', 'third', 'none'])
@pytest.mark.parametrize('locations', [False, True])
def test__transfer_ledger_differences(import_state, fault, locations):
    client, ids = import_state
    a, b, c = ids['warehouses']
    with w.app.app_context():
        w.set_system_setting('location_management_enabled', '1' if locations else '0')
        if locations:
            w.db.session.add_all([
                w.LocationInventory(material_id=ids['material'], warehouse_id=a, location='导入甲仓', quantity=10),
                w.LocationInventory(material_id=ids['material'], warehouse_id=b, location='导入乙仓', quantity=20),
            ])
        tr = w.TransferOrder(transfer_no='AUD-T', status='pending', operator_id=ids['user'],
                             from_location='导入甲仓', to_location='导入乙仓',
                             from_warehouse='导入甲仓', to_warehouse='导入乙仓')
        w.db.session.add(tr)
        w.db.session.flush()
        tid = tr.id
        for q in (1, 2):
            w.db.session.add(w.TransferOrderItem(transfer_order_id=tid, material_id=ids['material'],
                                                 quantity=q, price=1, amount=q))
        w.db.session.commit()
    for action, quantities in [('complete', [7, 23]), ('revert', [10, 20]), ('complete', [7, 23])]:
        r = client.post(f'/transfer/{tid}/{action}')
        assert r.json['status'] == 'success', r.json
        assert snapshot(ids)['quantities'] == quantities
        with w.app.app_context():
            assert inventory_reconciliation_summary()[0].endswith('数量相符')
    with w.app.app_context():
        rows = w.StockTransaction.query.filter_by(reference_type='transfer', reference_id=tid).order_by(
            w.StockTransaction.id).all()
        assert len(rows) == 12
        for row in rows[-2:]:
            if fault == 'swapped':
                row.warehouse_id = b if row.warehouse_id == a else a
            elif fault == 'quantity':
                row.quantity *= 2
            elif fault == 'missing':
                w.db.session.delete(row)
            elif fault == 'unknown':
                row.warehouse_id = None
                row.location = '未知历史仓'
            elif fault == 'third' and row.warehouse_id == b:
                row.warehouse_id = c
        w.db.session.flush()
        title, detail = inventory_reconciliation_summary()
        if fault == 'unknown':
            assert '待核' in title and 'AUD-T' in detail
        elif fault == 'none':
            assert title.endswith('数量相符')
        else:
            assert '发现差异' in title and 'AUD-T' in detail, detail
        w.db.session.rollback()
