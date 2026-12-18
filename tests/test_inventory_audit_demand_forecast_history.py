"""Predict from actual net outbound quantities before applying the UI result cap."""

from datetime import date, datetime, time, timedelta

import pytest

import app as wms
from services.demand_forecast_history import demand_forecast_history
from tests.test_bug_2026_10_31_audit_followup import followup_client  # noqa: F401


def record(material_id, warehouse_id, days_ago, transaction_type, quantity, reference=None):
    created = datetime.combine(date.today() - timedelta(days=days_ago), time(8))
    reference_type, reference_id = reference or (None, None)
    wms.db.session.add(wms.StockTransaction(
        material_id=material_id, warehouse_id=warehouse_id, created_at=created,
        transaction_type=transaction_type, quantity=quantity,
        reference_type=reference_type, reference_id=reference_id,
    ))


def forecast(client, category=''):
    response = client.post('/api/ai/demand_forecast', json={'forecast_days': 30, 'category': category})
    assert response.status_code == 200, response.get_json()
    assert response.json['status'] == 'success'
    return response.json


def test_demand_forecast_history(followup_client):
    """Reverting an adjustment must keep an outbound order with the same database ID."""
    _, (material_id, _, warehouse_id, _, _) = followup_client
    record(material_id, warehouse_id, 3, 'out', -2, ('out_order', 12))
    record(material_id, warehouse_id, 2, 'adjustment_out', -9, ('adjustment', 12))
    record(material_id, warehouse_id, 1, 'revert_adjustment_out', 9, ('adjustment', 12))
    wms.db.session.commit()

    history = demand_forecast_history(date.today() - timedelta(days=180))
    rows = wms.db.session.query(history.c.day, history.c.quantity).filter(
        history.c.material_id == material_id,
    ).all()
    assert [(str(day), quantity) for day, quantity in rows] == [
        (str(date.today() - timedelta(days=3)), 2),
    ]


@pytest.mark.parametrize('category', ['', '合成分类'])
def test_forecast_finds_consumption_beyond_old_material_cutoffs(followup_client, category):
    client, (material_id, _, warehouse_id, other_warehouse_id, _) = followup_client
    category_id = wms.db.session.get(wms.Material, material_id).category_id
    wms.db.session.add_all([
        wms.Material(code=f'A-EMPTY-{i:03}', name='无消耗物料', category_id=category_id)
        for i in range(105)
    ])
    inactive = wms.Material(code='A-INACTIVE', name='停用物料', status='inactive', category_id=category_id)
    wms.db.session.add(inactive)
    wms.db.session.flush()
    record(inactive.id, warehouse_id, 1, 'out', -120)
    record(material_id, warehouse_id, 3, 'out', -2)
    record(material_id, other_warehouse_id, 2, 'out', -3)
    record(material_id, warehouse_id, 1, 'transfer_out', -100)
    wms.db.session.commit()

    payload = forecast(client, category)
    assert [row['material_code'] for row in payload['forecasts']] == ['QA-M']
    assert payload['forecasts'][0]['total_out'] == 5
    assert payload['forecasts'][0]['forecast_qty'] == 0.83
    assert payload['summary']['total'] == 1


def test_forecast_counts_recompleted_documents_and_keeps_independent_debits(followup_client):
    client, (material_id, _, warehouse_id, _, _) = followup_client
    record(material_id, warehouse_id, 8, 'out', -10, ('out_order', 1))
    record(material_id, warehouse_id, 6, 'revert_out', 10, ('out_order', 1))
    record(material_id, warehouse_id, 4, 'out', -4, ('out_order', 1))
    record(material_id, warehouse_id, 2, 'out', -2, ('out_order', 2))
    record(material_id, warehouse_id, 7, 'adjustment_out', -20, ('adjustment', 1))
    record(material_id, warehouse_id, 5, 'revert_adjustment_out', 20, ('adjustment', 1))
    record(material_id, warehouse_id, 1, 'adjustment_out', -6, ('adjustment', 2))
    record(material_id, warehouse_id, 182, 'out', -80, ('out_order', 4))
    record(material_id, warehouse_id, 1, 'revert_out', 80, ('out_order', 4))
    record(material_id, warehouse_id, 1, 'requisition', -100)
    record(material_id, warehouse_id, 1, 'subcontract_issue', -100)
    wms.db.session.commit()

    row = forecast(client)['forecasts'][0]
    assert row['total_out'] == 12
    assert row['forecast_qty'] == 2
    assert row['std'] == 1.63
    assert row['cv'] == 0.41


def test_forecast_keeps_recompleted_quantity_across_history_boundary(followup_client):
    client, (material_id, _, warehouse_id, _, _) = followup_client
    reference = ('out_order', 3)
    record(material_id, warehouse_id, 181, 'out', -10, reference)
    record(material_id, warehouse_id, 2, 'revert_out', 10, reference)
    record(material_id, warehouse_id, 1, 'out', -4, reference)
    wms.db.session.commit()

    row = forecast(client)['forecasts'][0]
    assert row['total_out'] == 4
    assert row['forecast_qty'] == 0.67


def test_forecast_only_reverted_or_transferred_stock_is_not_demand(followup_client):
    client, (material_id, _, warehouse_id, _, _) = followup_client
    record(material_id, warehouse_id, 6, 'out', -6, ('out_order', 8))
    record(material_id, warehouse_id, 1, 'revert_out', 6, ('out_order', 8))
    record(material_id, warehouse_id, 1, 'transfer_out', -800)
    wms.db.session.commit()

    payload = forecast(client)
    assert payload['forecasts'] == []
    assert '近180天没有可用于需求预测的出库记录' in payload['msg']


def test_forecast_unlinked_reverts_do_not_offset_independent_warehouses_or_businesses(followup_client):
    client, (material_id, _, warehouse_id, other_warehouse_id, _) = followup_client
    record(material_id, warehouse_id, 1, 'out', -2, ('out_order', 1))
    record(material_id, other_warehouse_id, 1, 'out', -3)
    record(material_id, warehouse_id, 1, 'revert_out', 8)
    record(material_id, other_warehouse_id, 1, 'revert_adjustment_out', 10)
    wms.db.session.commit()

    row = forecast(client)['forecasts'][0]
    assert row['total_out'] == 5
    assert row['forecast_qty'] == 0.83


def test_forecast_includes_all_valid_items_beyond_original_fifty(followup_client):
    client, (_, _, warehouse_id, _, _) = followup_client
    materials = [wms.Material(code=f'Z-ACTIVE-{i:02}', name='有效消耗物料') for i in range(57)]
    wms.db.session.add_all(materials)
    wms.db.session.flush()
    for material in materials:
        record(material.id, warehouse_id, 1, 'out', -1)
    wms.db.session.commit()

    payload = forecast(client)
    assert payload['summary']['total'] == 57
    assert {row['material_code'] for row in payload['forecasts']} == {
        f'Z-ACTIVE-{i:02}' for i in range(57)
    }
