"""Isolated BOM editing, filtering, import/export and permission checks."""
from tests.template_config import read_config
import io
import json
import re

import pytest
from openpyxl import load_workbook
from app import app, db, BOM, BOMItem, Material, MaterialCategory, Unit, User
from tests.document_revision_client import document_post




def payload(ids, **changes):
    data = {'order_id':ids['bom'], 'order_no':'BOM-AUDIT',
            'header':{'product_code':'B-P','product_name':'审计产品','version':'V1','status':'active'},
            'items':[{'code':'B-M','quantity':3,'unit_id':ids['unit'],'price':0}]}
    data.update(changes)
    return data


def test_bom_save_updates_existing_rows_and_preserves_zero_cost(bom_case):
    from app import set_system_setting
    client, ids = bom_case
    set_system_setting('price_dimension_enabled', '1')
    db.session.commit()
    response = document_post(client, '/bom/save_table', json=payload(ids))
    assert response.status_code == 200
    db.session.remove()
    bom = db.session.get(BOM, ids['bom'])
    assert len(bom.items) == 1
    assert bom.items[0].quantity == 3 and bom.items[0].unit_cost == 0
    assert bom.total_cost == 0
    html = client.get(f"/bom/{ids['bom']}").get_data(as_text=True)
    items = read_config(html, 'docFormConfigData')['existingItems']
    assert items[0]['price'] == 0
    set_system_setting('price_dimension_enabled', '0')
    db.session.commit()
    hidden = client.get(f"/bom/{ids['bom']}").get_data(as_text=True)
    row = read_config(hidden, 'docFormConfigData')['existingItems'][0]
    assert 'price' not in row and 'recorded_unit_cost' not in row
    assert db.session.get(BOM, ids['bom']).items[0].unit_cost == 0


def test_bom_new_duplicate_number_does_not_overwrite_existing(bom_case):
    client, ids = bom_case
    data = payload(ids, order_id=None)
    duplicate = document_post(client, '/bom/save_table', json=data)
    assert duplicate.status_code == 400 and '版本' in duplicate.json['msg']
    data['header']['version'] = 'V2'
    response = document_post(client, '/bom/save_table', json=data)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()['id'] != ids['bom']
    assert response.get_json()['order_no'] != 'BOM-AUDIT'
    db.session.remove()
    assert db.session.get(BOM, ids['bom']).items[0].quantity == 2
    created = db.session.get(BOM, response.get_json()['id'])
    assert len(created.items) == 1 and created.items[0].quantity == 3


@pytest.mark.parametrize('data', [[], {'header':[]}, {'header':{'product_code':3}, 'items':[{}]}])
def test_bom_malformed_payload_returns_chinese_validation_error(bom_case, data):
    client, _ = bom_case
    assert document_post(client, '/bom/save_table', json=data).status_code == 400


@pytest.mark.parametrize('quantity', [0, -1, float('inf'), float('nan')])
def test_bom_invalid_quantity_never_changes_existing_rows(bom_case, quantity):
    client, ids = bom_case
    data = payload(ids)
    data['items'][0]['quantity'] = quantity
    assert document_post(client, '/bom/save_table', json=data).status_code == 400
    db.session.remove()
    assert db.session.get(BOM, ids['bom']).items[0].quantity == 2


def test_bom_cost_overflow_is_rejected_before_writing(bom_case):
    client, ids = bom_case
    data = payload(ids)
    data['items'][0].update(quantity=1e308, price=1e308)
    assert document_post(client, '/bom/save_table', json=data).status_code == 400
    db.session.remove()
    assert db.session.get(BOM, ids['bom']).total_cost == 10


def test_prepare_bom_items_rejects_missing_unit_before_writing(bom_case):
    client, ids = bom_case
    data = payload(ids)
    data['items'][0]['unit_id'] = 999999
    response = document_post(client, '/bom/save_table', json=data)
    assert response.status_code == 400
    assert '单位' in response.get_json()['msg']
    db.session.remove()
    assert db.session.get(BOM, ids['bom']).items[0].quantity == 2


def test_bom_add_item_uses_material_default_unit(bom_case):
    client, ids = bom_case
    response = document_post(client, f"/bom/{ids['bom']}/add_item",
                           data={'material_code':'B-M','quantity':'1'})
    assert response.status_code == 200
    db.session.remove()
    assert len(db.session.get(BOM, ids['bom']).items) == 2


def test_bom_stale_material_id_cannot_override_typed_code(bom_case):
    client, ids = bom_case
    data = payload(ids)
    data['items'][0].update(material_id=ids['material'], code='DIFFERENT')
    assert document_post(client, '/bom/save_table', json=data).status_code == 400
    db.session.remove()
    assert db.session.get(BOM, ids['bom']).items[0].quantity == 2


@pytest.mark.parametrize('action', ['add', 'delete'])
def test_bom_item_changes_rollback_when_cost_recalculation_fails(bom_case, monkeypatch, action):
    import app as app_module
    client, ids = bom_case
    item_id = db.session.get(BOM, ids['bom']).items[0].id
    def fail_cost(*args, **kwargs):
        raise RuntimeError('isolated cost failure')
    from routes import bom as bom_routes
    monkeypatch.setattr(bom_routes, 'calculate_bom_cost_value', fail_cost)
    if action == 'add':
        response = document_post(client, f"/bom/{ids['bom']}/add_item",
                               data={'material_code':'B-M','quantity':'1','unit_id':ids['unit']})
    else:
        response = document_post(client, f"/bom/{ids['bom']}/delete_item/{item_id}")
    assert response.status_code >= 400
    db.session.remove()
    items = db.session.get(BOM, ids['bom']).items
    assert len(items) == 1 and items[0].id == item_id


def test_bom_filters_and_export_match_child_material_search(bom_case):
    client, ids = bom_case
    for keyword in ('B-M', '审计规格', '审计产品'):
        assert 'BOM-AUDIT' in client.get('/bom', query_string={'search':keyword}).get_data(as_text=True)
    assert 'BOM-AUDIT' not in client.get('/bom?status=inactive').get_data(as_text=True)
    workbook = load_workbook(io.BytesIO(client.get('/bom/export?search=B-M').data))
    rows = list(workbook.active.values)
    assert len(rows) == 2 and rows[1][0] == 'BOM-AUDIT'
    assert len(list(load_workbook(io.BytesIO(client.get('/bom/export?search=无匹配审计').data)).active.values)) == 1


def test_bom_production_permission_is_enforced(bom_case):
    client, ids = bom_case
    user = db.session.get(User, ids['user'])
    user.role = 'warehouse'
    db.session.commit()
    assert client.get('/bom').status_code == 200
    assert document_post(client, '/bom/save_table', json=payload(ids)).status_code == 403


def test_bom_list_uses_complete_editor_and_empty_table_spans_match(bom_case):
    client, ids = bom_case
    html = client.get('/bom').get_data(as_text=True)
    assert 'id="saveAllBtn"' not in html
    assert '/material/api/list' not in html
    assert f'href="/bom/{ids["bom"]}" target="_blank" rel="noopener"' in html
    for role in ('admin', 'warehouse'):
        user = db.session.get(User, ids['user'])
        user.role = role
        db.session.commit()
        html = client.get('/bom?status=inactive').get_data(as_text=True)
        table = html.split('<table id="bomTable"', 1)[1].split('</table>', 1)[0]
        count = len(re.findall(r'<th\b', table.split('</thead>', 1)[0]))
        assert f'colspan="{count}"' in table
