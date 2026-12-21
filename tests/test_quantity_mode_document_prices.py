"""Quantity mode must filter the full response while preserving recorded costs."""
from datetime import date

import pytest

import app as w
from tests.document_revision_client import document_post
from tests.template_config import read_config
from tests.test_bom_history_orm_20261113 import finance, seed
from tests.test_money_route_synthetic_20261109 import money_case, unchanged_inventory


def _set_prices(enabled):
    w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
    w.db.session.commit()


@pytest.fixture
def price_docs(money_case):
    c = money_case
    mat = w.db.session.get(w.Material, c.ids['material'])
    mat.price = 77.77
    ident = seed(c, 1.2345, 61.45, 75.86, 75.86)
    transfer = w.TransferOrder(transfer_no='TR-95', date=date.today(), from_warehouse=c.warehouse,
                               to_warehouse='合成金额乙仓', status='pending',
                               from_location=c.warehouse, to_location='合成金额乙仓')
    check = w.InventoryCheck(check_no='CK-95', warehouse=c.warehouse)
    req = w.ProductionRequisition(req_no='RQ-95', warehouse=c.warehouse)
    adj = w.AdjustmentOrder(adjustment_no='AD-95', adjustment_type='surplus', warehouse=c.warehouse)
    w.db.session.add_all([transfer, check, req, adj])
    w.db.session.flush()
    for value in (29.42, 0):
        transfer.items.append(w.TransferOrderItem(material_id=mat.id, unit_id=mat.unit_id,
                                                   quantity=1, price=value, amount=value))
    check.items.append(w.InventoryCheckItem(material_id=mat.id, system_stock=5, actual_stock=4, difference=-1))
    req.items.append(w.ProductionRequisitionItem(material_id=mat.id, quantity=1, unit_id=mat.unit_id))
    adj.items.append(w.AdjustmentOrderItem(material_id=mat.id, quantity=1, unit_id=mat.unit_id))
    w.db.session.commit()
    c.ids.update(transfer=transfer.id, check=check.id, requisition=req.id, adjustment=adj.id, bom_line=ident)
    return c


@pytest.mark.parametrize('path,expected', [
    ('/bom?search=BOM-AUDIT&sort=total_cost', '75.86'),
    ('/bom/{bom}', '61.45'),
    ('/bom/add', '77.77'),
    ('/transfer/{transfer}', '29.42'),
    ('/transfer/add', '77.77'),
    ('/check/{check}', '77.77'),
    ('/requisition/{requisition}', '77.77'),
    ('/adjustment/{adjustment}', '77.77'),
    ('/material_archive/{material}/print', '77.77'),
])
def test_switch_filters_quantity_document_responses(price_docs, path, expected):
    c = price_docs
    for enabled in (True, False):
        _set_prices(enabled)
        page = c.client.get(path.format(**c.ids))
        assert page.status_code == 200
        text = page.get_data(as_text=True)
        assert ('BOM-AUDIT' if path.startswith('/bom?') else 'B-M') in text
        if enabled:
            assert expected in text
            if path == '/transfer/{transfer}':
                rows = read_config(text, 'docFormConfigData')['existingItems']
                assert sorted(row['price'] for row in rows) == [0, 29.42]
        else:
            assert all(value not in text for value in ('77.77', '61.45', '75.86', '29.42'))
            if 'id="docFormConfigData"' in text:
                config = read_config(text, 'docFormConfigData')
                for row in [*config['materials'], *config['existingItems']]:
                    assert not set(row) & {'price', 'amount', 'unit_cost', 'total_cost',
                                           'recorded_unit_cost', 'recorded_total_cost'}
    unchanged_inventory(c)


def test_quantity_bom_new_request_discards_submitted_price_and_replays(money_case):
    c = money_case
    _set_prices(False)
    payload = dict(header=dict(product_code='NEW', product_name='新增', version='V1', status='active'),
                   items=[dict(code='B-M', quantity=1.15, price=3.5, line_id=None)])
    headers = {'X-Idempotency-Key': 'quantity-bom-new-case'}
    first = c.client.post('/bom/save_table', json=payload, headers=headers)
    assert first.status_code == 200, first.json
    replay = c.client.post('/bom/save_table', json=payload, headers=headers)
    assert replay.status_code == 200 and replay.json == first.json
    w.db.session.remove()
    created = w.db.session.get(w.BOM, first.json['id'])
    assert w.BOM.query.count() == 2 and len(created.items) == 1
    assert created.items[0].unit_cost == 0.5 and created.total_cost == 0.58
    unchanged_inventory(c)


def test_recalculate_cost_keeps_value_private_in_quantity_mode(price_docs):
    c = price_docs
    for enabled in (True, False):
        _set_prices(enabled)
        result = c.client.post(f'/bom/{c.ids["bom"]}/calculate_cost')
        assert result.status_code == 200 and result.json['status'] == 'success'
        bom = w.db.session.get(w.BOM, c.ids['bom'])
        assert bom.items[0].unit_cost == 77.77
        if enabled:
            assert result.json['total_cost'] == bom.total_cost
        else:
            assert 'total_cost' not in result.json
            assert format(bom.total_cost, '.2f') not in result.json['msg']
    unchanged_inventory(c)


@pytest.mark.parametrize('role', ['viewer', 'production', 'warehouse'])
def test_material_query_distinguishes_maintenance_from_lookup(price_docs, role):
    c = price_docs
    actor = w.User(username=f'role_{role}', role=role, password_hash='disabled', status='normal',
                   must_change_password=False)
    w.db.session.add(actor)
    w.db.session.commit()
    client = w.app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(actor.get_id())
        session['_fresh'] = True
    for enabled in (True, False):
        _set_prices(enabled)
        r = client.get(f'/material/{c.ids["material"]}')
        assert r.status_code == 200 and r.json['material']['code'] == 'B-M'
        if enabled or role == 'warehouse':
            assert r.json['material']['price'] == 77.77
        else:
            assert 'price' not in r.json['material'] and '77.77' not in r.text
    unchanged_inventory(c)


@pytest.mark.parametrize('supplied', [{}, {'price': 0}])
def test_quantity_bom_keeps_recorded_unit_cost_and_historical_precision(price_docs, supplied):
    c = price_docs
    _set_prices(False)
    before = finance(c)
    item = dict(line_id=c.ids['bom_line'], material_id=c.ids['material'], code='B-M', unit_id=c.ids['unit'],
                quantity=1.2345, remark='仅改备注', **supplied)
    payload = dict(order_id=c.ids['bom'], order_no='BOM-AUDIT', items=[item],
                   header=dict(product_code='B-P', product_name='审计产品', version='V1', status='active'))
    response = document_post(c.client, '/bom/save_table', json=payload)
    assert response.status_code == 200 and response.json['status'] == 'success', response.json
    assert finance(c) == before
    assert w.db.session.get(w.BOMItem, c.ids['bom_line']).remark == '仅改备注'
    unchanged_inventory(c)


@pytest.mark.parametrize('identified,unit_cost,amount,head', [
    (True, None, 75.86, 75.86), (True, 61.45, None, None),
    (False, 61.45, 75.86, 75.86), (False, None, None, None), (False, 0, 0, 0),
])
def test_quantity_bom_preserves_unknown_costs_and_unique_legacy_rows(price_docs, identified, unit_cost, amount, head):
    c = price_docs
    seed(c, 1.2345, unit_cost, amount, head)
    _set_prices(False)
    before = finance(c)
    assert before[0] == head and before[1][0][4:] == (unit_cost, amount)
    item = dict(code='B-M', unit_id=c.ids['unit'], quantity='1.2345', remark='只改备注')
    if identified:
        item['line_id'] = c.ids['bom_line']
    payload = dict(order_id=c.ids['bom'], order_no='BOM-AUDIT', items=[item],
                   header=dict(product_code='B-P', product_name='审计产品', version='V1', status='active'))
    response = document_post(c.client, '/bom/save_table', json=payload)
    assert response.status_code == 200 and response.json['status'] == 'success', response.json
    assert finance(c) == before
    assert w.db.session.get(w.BOMItem, c.ids['bom_line']).remark == '只改备注'
    unchanged_inventory(c)


@pytest.mark.parametrize('intent', ['new', 'ambiguous'])
def test_quantity_bom_distinguishes_new_from_ambiguous_legacy_replacement(price_docs, intent):
    c = price_docs
    seed(c, 2, 61.45, 122.90, 122.90)
    _set_prices(False)
    item = dict(code='B-M', unit_id=c.ids['unit'], quantity=2, price=999.99)
    if intent == 'new':
        item['line_id'] = None
    else:
        w.db.session.add(w.BOMItem(bom_id=c.ids['bom'], material_id=c.ids['material'], quantity=2,
                                    unit_id=c.ids['unit'], unit_cost=0, total_cost=0))
        w.db.session.commit()
    before = finance(c)
    payload = dict(order_id=c.ids['bom'], order_no='BOM-AUDIT', items=[item],
                   header=dict(product_code='B-P', product_name='审计产品', version='V1', status='active'))
    response = document_post(c.client, '/bom/save_table', json=payload)
    if intent == 'new':
        assert response.status_code == 200 and response.json['status'] == 'success', response.json
        head, rows = finance(c)
        assert len(rows) == 1 and rows[0][4:] == (77.77, 155.54) and head == 155.54
    else:
        assert response.status_code in (400, 409) and '刷新' in response.json['msg']
        assert finance(c) == before
    unchanged_inventory(c)


@pytest.mark.parametrize('invalid', [None, 'duplicate', 'foreign', 'ambiguous'])
def test_quantity_transfer_preserves_each_original_including_zero(price_docs, invalid):
    c = price_docs
    _set_prices(False)
    initial = w.db.session.get(w.TransferOrder, c.ids['transfer'])
    rows = sorted(initial.items, key=lambda row: row.id)
    payload = dict(order_id=initial.id, header=dict(from_warehouse=initial.from_warehouse,
                                                   to_warehouse=initial.to_warehouse),
                   items=[dict(transfer_line_id=row.id, material_id=row.material_id, code='B-M',
                               unit_id=row.unit_id, quantity=1, price=123.45) for row in reversed(rows)])
    if invalid == 'ambiguous':
        for row in payload['items']:
            del row['transfer_line_id']
    elif invalid:
        payload['items'][0]['transfer_line_id'] = rows[0].id if invalid == 'duplicate' else 99999
    else:
        payload['items'].append(dict(code='B-M', quantity=1, transfer_line_id=None))
    response = document_post(c.client, '/transfer/save_table', json=payload)
    w.db.session.remove()
    saved = w.db.session.get(w.TransferOrder, c.ids['transfer'])
    values = [(row.price, row.amount) for row in sorted(saved.items, key=lambda row: row.id)]
    if invalid:
        assert response.status_code in (400, 409)
        assert values == [(29.42, 29.42), (0, 0)]
    else:
        assert response.status_code == 200 and response.json['status'] == 'success', response.json
        assert values == [(0, 0), (29.42, 29.42), (77.77, 77.77)]
    assert saved.status == 'pending'
    unchanged_inventory(c)


def test_quantity_transfer_legacy_unique_match_and_material_change(price_docs):
    c = price_docs
    _set_prices(False)
    initial = w.db.session.get(w.TransferOrder, c.ids['transfer'])
    w.db.session.delete(next(row for row in initial.items if row.price == 0))
    material = w.db.session.get(w.Material, c.ids['material'])
    other = w.Material(code='B-NEW', name='换料', category_id=material.category_id,
                       price=8.12, unit_id=c.ids['unit'])
    w.db.session.add(other)
    w.db.session.commit()
    payload = dict(order_id=initial.id, header=dict(from_warehouse=initial.from_warehouse,
                                                   to_warehouse=initial.to_warehouse),
                   items=[dict(code='B-M', quantity=2, price=123.45)])
    response = document_post(c.client, '/transfer/save_table', json=payload)
    assert response.status_code == 200 and response.json['status'] == 'success', response.json
    w.db.session.remove()
    row = w.TransferOrderItem.query.one()
    assert (row.price, row.amount) == (29.42, 58.84)
    unchanged_inventory(c)
    w.set_system_setting('allow_negative_stock', '1')
    w.db.session.commit()
    payload['items'] = [dict(code='B-NEW', transfer_line_id=str(row.id), quantity=1, price=123.45)]
    response = document_post(c.client, '/transfer/save_table', json=payload)
    assert response.status_code == 200 and response.json['status'] == 'success', response.json
    w.db.session.remove()
    row = w.TransferOrderItem.query.one()
    assert (row.material.code, row.price, row.amount) == ('B-NEW', 8.12, 8.12)
    unchanged_inventory(c)


@pytest.mark.parametrize('original_price,quantities,error', [
    (29.42, [1, 4], None),
    (0, [4, 1], None),
    (29.42, [2, 1, 2], None),
    (29.42, [5, 1], '库存不足'),
    (0, [1, 5], '库存不足'),
    (29.42, [1, 1], '刷新'),
    (29.42, [0.3, 0.7], '刷新'),
])
def test_quantity_transfer_legacy_append_same_material(price_docs, original_price, quantities, error):
    c = price_docs
    w.set_system_setting('allow_negative_stock', '0')
    _set_prices(False)
    initial = w.db.session.get(w.TransferOrder, c.ids['transfer'])
    w.db.session.delete(next(row for row in initial.items if row.price != original_price))
    w.db.session.commit()
    payload = dict(order_id=initial.id, header=dict(from_warehouse=initial.from_warehouse,
                                                   to_warehouse=initial.to_warehouse, remark='旧页追加'),
                   items=[dict(code='B-M', quantity=qty, price=123.45) for qty in quantities])
    response = document_post(c.client, '/transfer/save_table', json=payload)
    w.db.session.remove()
    saved = w.db.session.get(w.TransferOrder, c.ids['transfer'])
    values = [(row.quantity, row.price, row.amount) for row in sorted(saved.items, key=lambda row: row.id)]
    if error:
        assert response.json['status'] == 'error' and error in response.json['msg'], response.json
        if error == '刷新':
            assert response.status_code == 409
        assert not saved.remark and values == [(1, original_price, original_price)]
    else:
        assert response.status_code == 200 and response.json['status'] == 'success', response.json
        assert saved.remark == '旧页追加'
        assert values == [(1, original_price, original_price) if qty == 1
                          else (qty, 77.77, round(qty * 77.77, 2)) for qty in quantities]
    assert saved.status == 'pending'
    unchanged_inventory(c)


@pytest.mark.parametrize('price,amount', [(None, None), (None, 29.42), (29.42, None), (0, None), (None, 0), (29.42, 29.41)])
@pytest.mark.parametrize('identified', [True, False, None])
def test_quantity_transfer_note_only_keeps_unknown_values(price_docs, price, amount, identified):
    c = price_docs
    _set_prices(False)
    order = w.db.session.get(w.TransferOrder, c.ids['transfer'])
    row, extra = sorted(order.items, key=lambda item: item.id)
    w.db.session.delete(extra)
    row.price, row.amount = price, amount
    w.db.session.commit()
    w.db.session.remove()
    row = w.TransferOrderItem.query.one()
    assert (row.price, row.amount) == (price, amount)
    item = dict(code='B-M', material_id=row.material_id, quantity=row.quantity,
                unit_id=row.unit_id, remark='只改备注', price=123.45)
    if identified:
        item['transfer_line_id'] = str(row.id)
    payload = dict(order_id=c.ids['transfer'], items=[item],
                   header=dict(from_warehouse=c.warehouse, to_warehouse='合成金额乙仓'))
    if identified is None:
        url = f'/transfer/{row.transfer_order_id}/item/{row.id}/update'
        response = document_post(c.client, url, data=dict(quantity=1, price=123.45, remark='只改备注'))
    else:
        response = document_post(c.client, '/transfer/save_table', json=payload)
    assert response.status_code == 200 and response.json['status'] == 'success', response.json
    w.db.session.remove()
    saved = w.db.session.get(w.TransferOrder, c.ids['transfer'])
    changed, = saved.items
    assert (changed.price, changed.amount) == (price, amount)
    assert saved.status == 'pending' and changed.remark == '只改备注' and changed.quantity == 1
    unchanged_inventory(c)
