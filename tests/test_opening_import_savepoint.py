"""Real XLSX import with one failed row and a SQLite ROLLBACK TO fault."""
from io import BytesIO
import sqlite3

from openpyxl import Workbook
import pytest
from sqlalchemy import event

from tests.test_money_route_synthetic_20261109 import money_case
from tests.test_opening_money_routes_20261109 import seed, state


def _upload(c):
    book = Workbook()
    sheet = book.active
    sheet.append(['仓库编码', '物料编码', '数量', '单价'])
    sheet.append(['S-MONEY-W1', 'B-M', 7, 1])
    sheet.append(['S-MONEY-W2', 'B-M', 9, 2])
    stream = BytesIO()
    book.save(stream)
    book.close()
    stream.seek(0)
    return c.client.post('/opening_stock/import', data={'file': (stream, 'two-warehouses.xlsx')})


def _balances(c, expected):
    w = c.w
    stock, locations, movements, _ = state(c)
    assert stock == sum(expected)
    assert len(movements) == w.OpeningStock.query.count()
    for wh, qty in zip([c.wh1, c.wh2], expected):
        assert sum(n for k, n in movements if k == wh) == qty
        assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, wh))[c.ids['material']] == qty
        if w.location_management_enabled():
            assert sum(n for k, n in locations if k == wh) == qty


@pytest.mark.parametrize('locations', [False, True])
@pytest.mark.parametrize('bad_row', [1, 2])
@pytest.mark.parametrize('deny_rollback', [False, True])
def test_opening_import_row_rollback(money_case, locations, bad_row, deny_rollback):
    c = money_case
    w = c.w
    seed(c, locations, 3, 2, 6)
    before = state(c)
    docs = w.OpeningStockDoc.query.count()
    connection = w.db.session.connection().connection.driver_connection
    updates = []
    rollbacks = []

    def reject_row(conn, cursor, statement, params, context, many):
        if statement.lower().startswith('update material set stock='):
            updates.append(cursor.rowcount)
            if len(updates) == bad_row:
                raise ValueError('合成行在总账更新后失败')

    def authorize(action, operation, name, database, caller):
        if action == sqlite3.SQLITE_SAVEPOINT and operation == 'ROLLBACK':
            rollbacks.append(name)
            if deny_rollback:
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    event.listen(w.db.engine, 'after_cursor_execute', reject_row)
    connection.set_authorizer(authorize)
    try:
        result = _upload(c)
    finally:
        connection.set_authorizer(None)
        event.remove(w.db.engine, 'after_cursor_execute', reject_row)
    w.db.session.remove()
    assert len(rollbacks) == 1, (updates, rollbacks, result.json)
    if deny_rollback:
        assert result.status_code == 400 and result.json['status'] == 'error', (result.json, state(c))
        assert '导入失败' in result.json['msg']
        assert updates == [1] * bad_row
        assert state(c) == before
        assert w.OpeningStockDoc.query.count() == docs
        _balances(c, (3, 2))
        retry = _upload(c)
        assert retry.status_code == 200 and retry.json['status'] == 'success', retry.json
        assert (retry.json['imported'], retry.json['skipped']) == (2, 0)
        w.db.session.remove()
        _balances(c, (10, 11))
    else:
        assert updates == [1, 1]
        assert result.status_code == 200 and result.json['status'] == 'success', result.json
        assert (result.json['imported'], result.json['skipped']) == (1, 1)
        assert result.json['rows'][bad_row - 1]['action'] == 'skip'
        _balances(c, (3, 11) if bad_row == 1 else (10, 2))
    assert w.OpeningStockDoc.query.count() == docs + 1
