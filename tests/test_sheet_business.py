"""Real two-warehouse operations reached from the unified forms."""
from datetime import date

import pytest
from sqlalchemy import event

from tests.document_revision_client import document_post
from tests.test_bug_2026_09_13_004_check_row_identity import _save
from tests.test_requisition_location_flow_integration import accepted, scene, wms


@pytest.mark.parametrize('scene', [False], indirect=True)
def test_sheet_transfer_and_pallet_count(scene):
    client, first, second, mid, unit = scene
    wms.User.query.filter_by(username='u1-integration').one().role = 'warehouse'
    wms.db.session.commit()

    def verify(left, right):
        wms.db.session.expire_all()
        assert [wms.get_warehouse_stock_quantities(wms.db.session.get(wms.Warehouse, wid))[mid]
                for wid in (first, second)] == [left, right]
        assert wms.db.session.get(wms.Material, mid).stock == left + right

    data = dict(date=date.today().isoformat(), header=dict(from_warehouse='U1仓A', to_warehouse='U1仓B'),
                items=[dict(material_id=mid, unit_id=unit, quantity=4)])
    order_id = accepted(client.post('/transfer/save_table', json=data))['id']
    path = f'/transfer/{order_id}'
    verify(70, 80)
    attempted = []

    def interrupt(mapper, connection, row):
        attempted.append(row.quantity)
        if len(attempted) == 2:
            raise RuntimeError('模拟第二笔流水写入失败')

    event.listen(wms.StockTransaction, 'before_insert', interrupt)
    try:
        failed = client.post(path + '/complete')
    finally:
        event.remove(wms.StockTransaction, 'before_insert', interrupt)
    assert failed.json['status'] == 'error'
    assert sorted(attempted) == [-4, 4]
    verify(70, 80)
    transactions = wms.StockTransaction.query.filter_by(reference_type='transfer')
    assert transactions.count() == 0
    accepted(client.post(path + '/complete'))
    assert client.post(path + '/complete').json['status'] == 'error'
    verify(66, 84)
    assert sorted(t.quantity for t in transactions.all()) == [-4, 4]
    accepted(client.post(path + '/revert'))
    verify(70, 80)

    warehouse = wms.db.session.get(wms.Warehouse, second)
    material = wms.db.session.get(wms.Material, mid)
    saved = _save(client, warehouse, material, [{'actual_stock': 50}])
    assert saved['status'] == 'success', saved
    verify(70, 80)
    check_id = saved['id']
    line = wms.InventoryCheckItem.query.one()
    result = _save(client, warehouse, material, [
        {'line_id': line.id, 'actual_stock': 50}, {'actual_stock': 28},
    ], check_id)
    assert result['status'] == 'success', result
    verify(70, 80)
    accepted(document_post(client, f'/check/{check_id}/complete', json={'post_differences': True}))
    adjustment = wms.AdjustmentOrder.query.one()
    assert adjustment.source_id == check_id and adjustment.status == 'completed'
    assert [item.quantity for item in adjustment.items] == [50 + 28 - 80]
    assert wms.StockTransaction.query.filter_by(reference_type='adjustment').one().quantity == -2
    verify(70, 78)
