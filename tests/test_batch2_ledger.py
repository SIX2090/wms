"""过账行、来源和逐笔冲回必须来自同一批次的凭据。"""
from datetime import date
from io import BytesIO
from time import perf_counter

from openpyxl import load_workbook
from sqlalchemy import event

import app as w
from tests.document_revision_client import document_post
from tests.test_web_document_idempotency import receipt_case


def _two(case, *, history=False, count=2):
    client, payload = case
    wh = payload['warehouse_id']
    with w.app.app_context():
        mat = w.Material.query.one()
        doc = w.InOrder(order_no='RK-TRACE', date=date.today(), warehouse='重试仓', business_type='产品入库',
                        status='completed' if history else 'pending', operator_id=w.User.query.one().id)
        w.db.session.add(doc)
        w.db.session.flush()
        for i in range(count):
            suffix = '甲乙'[i % 2]
            doc.items.append(w.InOrderItem(material_id=mat.id, quantity=3, price=2, amount=6,
                                           contract_no='HT-' + suffix, project_name='工程' + suffix))
            if history:
                w.db.session.add(w.StockTransaction(
                    material_id=mat.id, warehouse_id=wh, transaction_type='in', quantity=3,
                    reference_type='in_order', reference_id=doc.id))
        w.db.session.commit()
        did, lines = doc.id, sorted(line.id for line in doc.items)
    if not history:
        result = document_post(client, f'/in_order/{did}/complete?force=1', json={})
        assert result.json['status'] == 'success', result.json
    return client, dict(warehouse_id=wh, material_code='RETRY'), did, lines


def _report(client, params, kind='ledger', **extra):
    result = client.get('/report/api/' + kind, query_string={**params, **extra})
    assert result.status_code == 200, result.json
    return result.json


def _details(rows):
    return [r for r in rows if r.get('reference_no') == 'RK-TRACE']


def test_equal_quantities_have_distinct_snapshots(receipt_case):
    client, params, did, keys = _two(receipt_case)
    data = _report(client, params)
    rows = _details(data['data'])
    assert len(rows) == 2 and sum(x['quantity'] for x in rows) == 6
    assert {row['contract_no'] for row in rows} == {'HT-甲', 'HT-乙'}
    assert {(r['project_name'], r['trace_lines'][0]['line_id']) for r in rows} == {
        ('工程甲', keys[0]), ('工程乙', keys[1])}
    assert all(r['trace_status'] == '直接关联' and r['transaction_id'] and
               r['trace_lines'][0]['quantity'] == 3 for r in rows)
    assert all('from_result=' in r['reference_url'] and client.get(r['reference_url']).status_code == 200 for r in rows)
    with w.app.app_context():
        order = w.db.session.get(w.InOrder, did)
        order.items[0].project_name = '模拟主档改名'
        w.db.session.commit()
    for kind in ['stock_ledger', 'in_out_detail']:
        seen = {}
        for page in (1, 2):
            result = client.get('/api/mobile/report/' + kind, query_string=dict(params, page=page, page_size=1))
            assert result.status_code == 200, result.json
            mobile = result.json['data']
            assert mobile['total'] == 2
            item = mobile['items'][0]
            seen[item['contract_no']] = item['project_name']
            assert '过账' in item['trace_text'] and item['trace_lines'][0]['line_id'] in keys
        assert seen == {'HT-甲': '工程甲', 'HT-乙': '工程乙'}
    for kind in ('ledger', 'in_detail'):
        sheet = client.get('/report/api/' + kind, query_string=dict(params, export='excel'))
        cells = list(load_workbook(BytesIO(sheet.data), read_only=True).active.values)
        for label in ['HT-甲', 'HT-乙', '工程甲', '工程乙', '流水追溯']:
            assert label in str(cells), (kind, label)
        preview = client.get(f'/report/{kind}/print_preview', query_string=params)
        assert preview.status_code == 200 and '流水追溯' in preview.text and '工程甲' in preview.text
    detail = _report(client, params, 'in_detail', page_size=1)['data'][0]
    assert '过账' in detail['trace_text']


def test_ledger_reverse_and_rebook_are_not_reassigned(receipt_case):
    client, params, did, _ = _two(receipt_case)
    for action in ('revert', 'complete?force=1'):
        response = document_post(client, f'/in_order/{did}/' + action, json={})
        assert response.json['status'] == 'success', response.json
    rows = _details(_report(client, params)['data'])
    assert len(rows) == 6 and sum(row['quantity'] for row in rows) == 6
    assert all(row.get('trace_text') for row in rows)
    by_id = {row['transaction_id']: row for row in rows}
    for row in rows:
        if row['quantity'] < 0:
            rev = row['trace_lines'][0]
            original = by_id[rev['original_transaction_id']]
            assert rev['quantity'] == -3 and original['project_name'] == row['project_name']
            assert row['transaction_id'] in original['related_transaction_ids']
        if '重办' in row['trace_text']:
            assert not row['related_transaction_ids']
    assert sum('重办' in r['trace_text'] for r in rows) == 2


def test_history_does_not_guess_or_write(receipt_case):
    client, params, _, _ = _two(receipt_case, history=True)
    rows = _details(_report(client, params)['data'])
    assert len(rows) == 2 and sum(row['quantity'] for row in rows) == 6
    assert all(row.get('trace_status') == '来源待核' and '同料' in row['trace_text'] and
               not row['project_name'] and not row['trace_lines'] for row in rows)
    with w.app.app_context():
        from models.inventory import StockTransactionTrace
        assert StockTransactionTrace.query.count() == 0


def test_old_database_reads_without_ddl_or_binding(receipt_case):
    from sqlalchemy import inspect, text
    client, params, did, _ = _two(receipt_case, history=True, count=1)
    with w.app.app_context():
        engine = w.db.engine
        if inspect(engine).has_table('stock_transaction_trace'):
            assert str(engine.url) == 'sqlite:///:memory:'
            with engine.begin() as conn:
                conn.execute(text('DROP TABLE stock_transaction_trace'))
    row, = _details(_report(client, params)['data'])
    assert row['trace_status'] == '历史推定' and row['project_name'] == '工程甲'
    assert not inspect(engine).has_table('stock_transaction_trace')


def test_reused_number_or_key_cannot_redirect_a_snapshot(receipt_case):
    from datetime import timedelta

    client, params, did, _ = _two(receipt_case)
    original = _details(_report(client, params)['data'])[0]['reference_url']
    with w.app.app_context():
        doc = w.db.session.get(w.InOrder, did)
        doc.created_at += timedelta(minutes=1)
        doc.order_no = 'RK-NEW'
        doc.date = date.today() + timedelta(days=10)
        w.db.session.commit()
    assert client.get(original).status_code == 409
    rows = _details(_report(client, params)['data'])
    assert len(rows) == 2 and all(r['date'] == str(date.today()) and not r['reference_url'] for r in rows)


def test_trace_query_budget(receipt_case, tmp_path):
    from tests.accuracy_browser_replay import save_replay
    client, params, _, _ = _two(receipt_case, count=32)
    with w.app.app_context():
        engine = w.db.engine
    measures = []
    for size in (1, 20):
        calls = []

        def track(*args):
            calls.append(args[2])

        event.listen(engine, 'before_cursor_execute', track)
        try:
            start = perf_counter()
            data = _report(client, params, 'in_detail', page_size=size)
            measures.append(dict(size=size, sql=len(calls), ms=round(1000 * (perf_counter() - start), 1)))
        finally:
            event.remove(engine, 'before_cursor_execute', track)
        assert data['total'] == 32 and len(data['data']) == size
        assert all('过账' in row.get('trace_text', '') for row in data['data'])
    assert measures[1]['sql'] <= measures[0]['sql'] + 2, measures
    save_replay(tmp_path, 'trace-query', measures)
