"""采购入库专用入口的日期完整性与禁迁移环境维护页。"""
from datetime import date
from io import BytesIO

from openpyxl import load_workbook
import pytest
from sqlalchemy import inspect

from tests.test_audit95_batch3_ops_device import _setup_batch3_env
from tests.test_document_import_dates import _upload
from tests.test_purchase_import_integrity_20261213 import import_env, w

URL = '/import/in_order?business_type=采购入库'
DAY = date(2026, 2, 28)
EXPIRY = date(2026, 10, 31)
MADE = date(2025, 10, 31)


def test_no_ddl_on_missing_workstation(monkeypatch):
    env = _setup_batch3_env(monkeypatch)
    monkeypatch.setenv('WMS_NO_DB_TOUCH', '1')
    with w.app.app_context():
        assert w.db.engine.url.database == ':memory:'
        w.db.session.execute(w.db.text('DROP TABLE print_workstation'))
        w.db.session.commit()
        before = set(inspect(w.db.engine).get_table_names())
        assert 'print_workstation' not in before
    client = w.app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(env['admin_id'])
        session['_fresh'] = True
    result = client.get('/print_routing')
    assert result.status_code == 503 and '禁止自动建表' in result.json['msg']
    with w.app.app_context():
        assert set(inspect(w.db.engine).get_table_names()) == before


@pytest.fixture
def opening_twenty(import_env):
    from services.warehouse_stock_service import apply_stock_delta
    client, ids = import_env
    with w.app.test_request_context('/'):
        wh = w.Warehouse.query.filter_by(code='A').one()
        mat = w.db.session.get(w.Material, ids['m_ok'])
        mat.unit = w.Unit(code='S1-PCS', name='件')
        w.db.session.add_all(w.Warehouse(code=k, name='合成仓'+k, status='active') for k in 'CD')
        w.set_system_setting('batch_management_enabled', '1')
        w.set_system_setting('location_management_enabled', '0')
        ok, error = apply_stock_delta(mat, 20, transaction_type='opening', reference_type='opening_stock',
                                      warehouse=wh, operator_id=ids['user'])
        assert ok, error
        w.db.session.commit()
        ids['wid'] = wh.id
    return client, ids


@pytest.mark.parametrize('bad', ['2026-02-30', '非日期文本'])
@pytest.mark.parametrize('last', [False, True])
def test_purchase_receipt_bad_cell_rejects_file(opening_twenty, bad, last):
    client, ids = opening_twenty
    header = ['单据编号', '仓库', '供应商', '物料编码', '数量', '入库日期']
    good = ['S1-G', ids['wh_name'], ids['sup_name'], 'B3-MAT-OK', 3, DAY]
    rows = ([good] if last else []) + [['S1-B', *good[1:-1], bad]]
    result = _upload(client, URL, header, rows)
    with w.app.app_context():
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == 0
        assert w.StockTransaction.query.one().quantity == w.Material.query.one().stock == 20
    assert result.status_code == 400 and result.json['status'] == 'error', result.json
    assert f'F{len(rows)+1}' in result.json['msg'] and '入库日期' in result.json['msg']


@pytest.mark.parametrize('label', ['入库日期', '失效日期', '未知日期'])
def test_inbound_date_columns(opening_twenty, label):
    client, ids = opening_twenty
    header = ['单据编号', '仓库', '供应商', '物料编码', '数量', '入库日期', '有效期', label]
    row = ['S1-AMB', ids['wh_name'], ids['sup_name'], 'B3-MAT-OK', 3, DAY, EXPIRY, MADE]
    result = _upload(client, URL, header, [row])
    assert result.status_code == 400 and 'H1' in result.json['msg'], result.json
    with w.app.app_context():
        assert w.InOrder.query.count() == 0 and w.StockTransaction.query.count() == 1


@pytest.mark.parametrize('label', ['有效期', '失效日期'])
@pytest.mark.parametrize('reverse', [True, False])
def test_purchase_receipt_keeps_original_day(opening_twenty, label, reverse):
    client, ids = opening_twenty
    columns = ['单据编号', '仓库', '供应商', '物料编码', '数量', '入库日期', label, '生产日期', '批次号']
    row = ['S1-RK', ids['wh_name'], ids['sup_name'], 'B3-MAT-OK', 3, DAY, EXPIRY, MADE, 'S1-LOT']
    if reverse:
        row.reverse()
        columns.reverse()
    response = _upload(client, URL, columns, [row])
    assert response.status_code == 200 and response.json['count'] == 1, response.json
    with w.app.app_context():
        order = w.InOrder.query.one()
        assert order.status == 'pending' and order.date == DAY
        assert order.items[0].expiry_date == EXPIRY
        assert w.Material.query.one().stock == w.StockTransaction.query.one().quantity == 20
        oid = order.id
    c = client()
    done = c.post(f'/in_order/{oid}/complete', json={})
    assert done.status_code == 200 and done.json['status'] == 'success', done.json
    assert c.post(f'/in_order/{oid}/complete', json={}).status_code in (400, 409)
    with w.app.app_context():
        w.db.session.remove()
        assert w.Material.query.one().stock == 23
        assert [r.quantity for r in w.StockTransaction.query.order_by(w.StockTransaction.id)] == [20, 3]
        order = w.InOrder.query.one()
        assert order.date == DAY and order.items[0].expiry_date == EXPIRY and order.status == 'completed'
    for day in (DAY, EXPIRY, MADE, date.today()):
        params = dict(warehouse_id=ids['wid'], start_date=day.isoformat(), end_date=day.isoformat())
        for extra in ({}, {'web_print': 1}, {'export': 'excel'}):
            result = c.get('/report/api/in_detail', query_string={**params, **extra})
            assert result.status_code == 200
            if 'export' in extra:
                book = load_workbook(BytesIO(result.data), read_only=True, data_only=True)
                try:
                    headers, *values = book.active.values
                    assert len(values) == int(day == DAY)
                    if values:
                        line = dict(zip(headers, values[0]))
                        assert line['入库单号'] == 'S1-RK' and float(line['数量']) == 3
                        assert (str(line['日期'])[:10], str(line['有效期'])[:10]) == (str(DAY), str(EXPIRY))
                finally:
                    book.close()
            else:
                assert result.json['total'] == len(result.json['data']) == int(day == DAY)
                if day == DAY:
                    record, = result.json['data']
                    assert (record['order_no'], record['date'], record['expiry_date'], record['quantity']) == (
                        'S1-RK', str(DAY), str(EXPIRY), 3)


@pytest.mark.parametrize('col, wrong, address', [
    (5, '2026-02-30', 'F3'), (6, '无效', 'G3'), (5, '2026-02-27', 'F3'),
])
@pytest.mark.parametrize('preview', ['true', 'false'])
def test_inbound_same_number_date_errors(opening_twenty, col, wrong, address, preview):
    client, ids = opening_twenty
    columns = ['单据编号', '仓库', '供应商', '物料编码', '数量', '入库日期', '有效期']
    first = ['S1-REPEAT', ids['wh_name'], ids['sup_name'], 'B3-MAT-OK', 3, DAY, EXPIRY]
    second = first.copy()
    second[col] = wrong
    response = _upload(client, URL, columns, [first, second], preview=preview)
    assert response.status_code == 400 and address in response.json['msg'], response.json
    with w.app.app_context():
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == 0
        assert w.StockTransaction.query.one().quantity == 20


def test_purchase_receipt_last_row_failure_is_atomic(opening_twenty):
    client, ids = opening_twenty
    header = ['单据编号', '仓库', '供应商', '物料编码', '数量', '入库日期']
    first = ['S1-NEW', ids['wh_name'], '合成临时供应商', 'B3-MAT-OK', 3, DAY]
    second = ['S1-LAST', '不存在的仓库', ids['sup_name'], 'B3-MAT-OK', 3, DAY]
    result = _upload(client, URL, header, [first, second])
    with w.app.app_context():
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == 0
        assert w.Supplier.query.count() == 1
        assert w.StockTransaction.query.one().quantity == 20
    assert result.status_code == 400 and '第3行' in result.json['msg']
