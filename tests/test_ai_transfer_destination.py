"""WMS-A08：仓管人工确认调拨时，仓名不得截短后命中别仓编码。"""
from urllib.parse import urlsplit

import pytest
from flask import session
from flask_login import login_user

from tests.test_ai_notice_replay import arrival, w
from ai.documents.confirmation_session import _ai_store_document_confirmation
from models import LocationInventory
from services.warehouse_stock_service import apply_stock_delta


def _ledger(mid):
    with w.app.app_context():
        w.db.session.remove()
        material = w.db.session.get(w.Material, mid)
        tx = [(t.id, t.material_id, t.warehouse_id, t.quantity, t.reference_type)
              for t in w.StockTransaction.query.order_by(w.StockTransaction.id)]
        return material.stock, tx, LocationInventory.query.count()


@pytest.fixture
def transfer_case(arrival):
    _, _, actor, mid = arrival
    with w.app.app_context():
        first, second = w.Warehouse.query.order_by(w.Warehouse.id).all()
        first.name, first.code = '原料仓', 'WH01'
        second.name, second.code = '成品仓', 'WH02'
        third = w.Warehouse(name='丙仓', code='原料', status='active')
        fourth = w.Warehouse(name='丁仓', code='成品', status='active')
        w.db.session.add_all([third, fourth])
        material = w.db.session.get(w.Material, mid)
        material.code, material.name, material.spec = 'X', '合成件X', ''
        w.db.session.get(w.Unit, material.unit_id).name = '件'
        w.set_system_setting('location_management_enabled', '0')
        w.db.session.flush()
        with w.app.test_request_context('/'):
            for wh, qty in [(first, 12), (third, 5)]:
                ok, reason = apply_stock_delta(material, qty, transaction_type='in',
                                               reference_type='qa_query', warehouse=wh)
                assert ok, reason
        warehouse_ids = first.id, second.id, third.id, fourth.id
        w.db.session.commit()
    before = _ledger(mid)
    assert before[0] == 17 and before[2] == 0
    assert [row[1:] for row in before[1]] == [
        (mid, warehouse_ids[0], 12, 'qa_query'), (mid, warehouse_ids[2], 5, 'qa_query'),
    ]
    return actor, mid, warehouse_ids, before


def _confirmation(case, text):
    actor, mid, _, _ = case
    with w.app.test_request_context('/'):
        employee = w.db.session.get(w.User, actor)
        assert employee.role == 'warehouse' and login_user(employee)
        token, payload = _ai_store_document_confirmation({
            'source_text': text, 'document_type': 'transfer',
            'items': [{'code': 'X', 'name': '合成件X', 'quantity': 3, 'unit': '件'}],
        })
        assert payload['source_text'] == text
        assert [row['material_id'] for row in payload['rows']] == [mid]
        pending = session['_ai_document_confirmations']
        actor_key = employee.get_id()
    client = w.app.test_client()
    with client.session_transaction() as state:
        state['_user_id'], state['_fresh'] = actor_key, True
        state['_ai_document_confirmations'] = pending
    form = {'row_count': '1', 'use_row_0': '1', 'material_id_0': str(mid), 'quantity_0': '3'}
    return client, f'/ai/document_confirm/{token}', form


@pytest.mark.parametrize('text,expected', [
    ('从原料仓转到成品仓 X 3', ('原料仓', '成品仓')),
    ('从WH01仓转到WH02仓 X 3', ('原料仓', '成品仓')),
    ('从WH01转到WH02 X 3', ('原料仓', '成品仓')),
    ('从WH01仓库转到WH02仓库 X 3', ('原料仓', '成品仓')),
    ('从成品仓转到原料仓 X 3', ('成品仓', '原料仓')),
    ('从原料仓库转到成品仓库 X 3', ('原料仓库', '成品仓库')),
    ('调出仓库：东仓\n调入仓库：西仓\nX 3', ('东仓', '西仓')),
    ('调拨\n调出仓库：原料仓\n调入仓库：成品仓（外协）\nX 3', ('原料仓', '成品仓（外协）')),
    ('调出仓库：原料仓 西区\n调入仓库：成品仓\nX 3', ('原料仓 西区', '成品仓')),
    ('调拨 X 3\n调出仓库：原料仓\n调入仓库：成品仓', ('原料仓', '成品仓')),
    ('调拨 X 3\n调出仓库：原料仓\n调入仓库：成品仓（外协）', ('原料仓', '成品仓（外协）')),
])
def test_ai_extract_transfer_locations_preserves_both_ends_and_replay(transfer_case, text, expected):
    actor, mid, ids, before = transfer_case
    if expected[0] in ('原料仓库', '东仓'):
        with w.app.app_context():
            for wid, name in zip(ids[:2], expected):
                w.db.session.get(w.Warehouse, wid).name = name
            w.db.session.commit()
    elif expected[1] == '成品仓（外协）' or expected[0] == '原料仓 西区':
        with w.app.app_context():
            w.db.session.get(w.Warehouse, ids[2]).name = '原料仓 西区'
            w.db.session.get(w.Warehouse, ids[3]).name = '成品仓（外协）'
            w.db.session.commit()
    client, url, form = _confirmation(transfer_case, text)
    original = None
    for _ in range(2):
        response = client.post(url, data=form)
        assert response.status_code == 302
        with w.app.app_context():
            w.db.session.remove()
            order = w.TransferOrder.query.one()
            assert urlsplit(response.location).path == f'/transfer/{order.id}'
            assert (order.from_warehouse, order.to_warehouse) == expected
            assert (order.status, order.operator_id, order.from_location, order.to_location) == (
                'pending', actor, '', '',
            )
            item = w.TransferOrderItem.query.one()
            assert (item.transfer_order_id, item.material_id, item.quantity) == (order.id, mid, 3)
            identity = (order.id, order.transfer_no, item.id)
            if original is None:
                original = identity
            assert identity == original
        assert _ledger(mid) == before


@pytest.mark.parametrize('text,case', [
    ('从原料仓转到成品仓 X 3', '调入仓库歧义'),
    ('从原料仓转到成品仓 X 3', '停用调入仓'),
    ('从原料仓转到成品仓 X 3', '停用调出仓'),
    ('从原料仓转到WH01仓 X 3', '同仓'),
    ('从原料仓转到未知仓 X 3', '未知仓'),
    ('从WH01仓转到WH020仓 X 3', '编码仅前缀相同'),
    ('调出仓库：原料仓\n调入仓库：成品仓（不存在）\nX 3', '完整调入仓不存在'),
    ('调出仓库：原料仓 西区\n调入仓库：成品仓\nX 3', '完整调出仓不存在'),
])
def test_ai_match_transfer_warehouse_rejects_unsafe_destination(transfer_case, text, case):
    _, mid, ids, before = transfer_case
    with w.app.app_context():
        if case == '调入仓库歧义':
            # 当前 ORM 拒绝新增重名。仅在隔离内存库还原历史跨仓名称与编码冲突。
            w.db.session.execute(w.Warehouse.__table__.update().where(
                w.Warehouse.id == ids[3]).values(code='成品仓'))
        elif case.startswith('停用'):
            wid = ids[1] if case == '停用调入仓' else ids[0]
            w.db.session.get(w.Warehouse, wid).status = 'inactive'
        w.db.session.commit()
    client, url, form = _confirmation(transfer_case, text)
    result = client.post(url, data=form)
    assert result.status_code in (200, 400)
    body = result.get_data(as_text=True)
    assert '仓库' in body and any(word in body for word in ('歧义', '明确', '相同', '未识别', '没有识别', '停用', '重名'))
    with w.app.app_context():
        w.db.session.remove()
        assert w.TransferOrder.query.count() == w.TransferOrderItem.query.count() == 0
        assert w.AIDraftIdempotency.query.filter_by(status='completed').count() == 0
    assert _ledger(mid) == before
