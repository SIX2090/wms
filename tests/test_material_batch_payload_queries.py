"""Batch lookups must preserve every unit and location without per-row queries."""
import re

import pytest
from sqlalchemy import event

from tests.test_bug_2026_09_10_004_material_search_n_plus_one import (
    MATERIAL_COUNT, Material, Unit, app_module, client, db, set_system_setting,
)


@pytest.mark.parametrize('locations', [True, False])
@pytest.mark.parametrize('mode', ['search', 'all', 'opening'])
def test_material_batch_payload_queries(client, mode, locations):
    with app_module.app.app_context():
        engine = db.engine
        set_system_setting("location_management_enabled", '1' if locations else '0')
        for i, material in enumerate(Material.query.order_by(Material.code).all()):
            material.unit = Unit(name=f'计量{i}', code=f'U{i}')
        db.session.commit()

    codes = [f'DX{i:03d}' for i in range(MATERIAL_COUNT)]
    expected = {}
    for i, code in enumerate(codes):
        row = client.get('/api/material/info', query_string={'code': code}).get_json()['data']
        assert row['unit'] == f'计量{i}'
        assert len(row['locations']) == (3 if locations else 0)
        expected[code] = row

    selects = {'unit': 0, 'location_inventory': 0}

    def count(_conn, _cursor, statement, *_):
        for name in selects:
            if re.search(r'\bFROM\s+' + name + r'\b', statement, re.I):
                selects[name] += 1

    event.listen(engine, 'before_cursor_execute', count)
    try:
        if mode == 'opening':
            response = client.post('/opening_stock/materials/lookup',
                                   json={'codes': codes + ['dx000', 'unknown']})
        elif mode == 'all':
            response = client.get('/api/material/all')
        else:
            response = client.get('/api/material/search?kw=DX')
    finally:
        event.remove(engine, 'before_cursor_execute', count)
    assert response.status_code == 200
    payload = response.get_json()['data']
    if mode == 'opening':
        assert payload['missing'] == ['unknown']
        payload = payload['items']
    assert len(payload) == MATERIAL_COUNT
    by_code = {entry['code']: entry for entry in payload}
    assert set(by_code) == set(expected)
    for code, expected_row in expected.items():
        for key in ('unit', 'unit_id', 'stock', 'locations', 'location_code', 'min_stock', 'reorder_point'):
            assert by_code[code][key] == expected_row[key], (code, key)
    assert selects['location_inventory'] == int(locations), selects
    assert selects['unit'] <= 1, selects
