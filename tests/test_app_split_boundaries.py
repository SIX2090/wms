"""旧应用入口的行为契约。只使用 conftest 核验过的合成库。"""
from datetime import date

import pytest
from sqlalchemy import event

import app as wms
from tests.test_bug_2026_10_31_dashboard_history import dashboard_rows
from tests.test_requisition_location_flow_integration import scene, snapshot


def test_build_report_dashboard_context(dashboard_rows):
    first, second = dashboard_rows
    stats, charts = wms.build_report_dashboard_context(first)
    assert stats['in_amount_mom'] == 100
    assert stats['out_amount_mom'] == 200
    assert stats['stock_value'] == 20
    assert charts['top_stock']['labels'] == ['QA19-M']
    assert len(charts['trend']['labels']) == 10
    assert len(charts['monthly_amount']['labels']) == 6
    other, _ = wms.build_report_dashboard_context(second)
    assert other['in_amount_mom'] is None and other['stock_value'] == 40


def test_report_request_contract(dashboard_rows, monkeypatch):
    first, _ = dashboard_rows
    for enabled in (False, True):
        monkeypatch.setattr(wms, 'price_dimension_enabled', lambda: enabled)
        with wms.app.test_request_context('/?warehouse_id=0&sort_field=amount&page=3&page_size=900'):
            result = wms._build_report_filters(report_type='out_detail')
            assert result['all_warehouses'] and result['page'] == 3
            assert result['include_prices'] is enabled
            assert result['sort_field'] == ('amount' if enabled else '')
            assert result['page_size'] == 500
        with wms.app.test_request_context(f'/?warehouse_id={first.id}&web_print=1&start_date=2024-02-29'):
            result = wms._build_report_filters(report_type='in_detail')
            assert result['start_date'] == date(2024, 2, 29)
            assert (result['page'], result['page_size']) == (1, 10000)
            assert result['warehouse'] == first.name
    with wms.app.test_request_context('/?start_date=2025-02-29'):
        with pytest.raises(ValueError, match='start_date format is invalid'):
            wms._parse_date_arg('start_date')
        with pytest.raises(wms.ReportFilterError, match='请选择仓库'):
            wms._build_report_filters(report_type='ledger')


@pytest.mark.parametrize('scene', [False, True], indirect=True)
def test_ledger_transfer_atomicity(scene):
    client, first, second, mid, unit = scene
    wms.User.query.filter_by(username='u1-integration').one().role = 'warehouse'
    wms.db.session.commit()
    header = dict(from_warehouse='U1仓A', to_warehouse='U1仓B')
    if wms.location_management_enabled():
        header.update(from_location='Rack-1', to_location='Rack-2')
    data = dict(date=date.today().isoformat(), header=header,
                items=[dict(material_id=mid, unit_id=unit, quantity=4)])
    oid = client.post('/transfer/save_table', json=data).get_json()['id']
    path = f'/transfer/{oid}'

    def balances():
        result = []
        for wid in (first, second):
            warehouse = wms.db.session.get(wms.Warehouse, wid)
            filters = dict(warehouse_id=wid, warehouse=warehouse.name, material_id=mid,
                           include_prices=False, start_date=date.today())
            _, rows, summary = wms._build_ledger_report(filters)
            total = rows[-1]
            assert total['reference_type'] == '本期合计'
            assert all('amount' not in r for r in rows)
            assert summary['count'] == len(rows) - 2
            for key in ('in_quantity', 'out_quantity'):
                assert sum(r[key] for r in rows[1:-1]) == total[key]
            balance = total['opening_quantity'] + total['in_quantity'] - total['out_quantity']
            assert balance == summary['amount'] == total['balance_quantity']
            assert balance == wms.get_warehouse_stock_quantities(warehouse)[mid]
            result.append(balance)
        return result

    assert balances() == [70, 80]
    before = snapshot(mid)
    legs = []

    def fail_second(mapper, connection, row):
        if row.reference_type == 'transfer':
            legs.append(row.quantity)
            if len(legs) == 2:
                raise RuntimeError('synthetic transfer failure')

    event.listen(wms.StockTransaction, 'before_insert', fail_second)
    try:
        try:
            result = client.post(path + '/complete')
        except RuntimeError as error:
            assert 'synthetic transfer failure' in str(error)
        else:
            assert result.status_code >= 400 or result.get_json()['status'] == 'error'
    finally:
        event.remove(wms.StockTransaction, 'before_insert', fail_second)
    assert legs == [-4, 4]
    assert snapshot(mid) == before
    assert balances() == [70, 80]
    assert client.post(path + '/complete').get_json()['status'] == 'success'
    assert balances() == [66, 84]
    assert client.post(path + '/revert').get_json()['status'] == 'success'
    assert balances() == [70, 80]


def test_ai_message_inputs(dashboard_rows):
    assert wms._ai_normalize_intent(None) is None
    assert wms._ai_normalize_intent({'intent': 'delete'}) is None
    assert wms._ai_normalize_intent({'intent': ' query_material ', 'params': 3}) == {
        'intent': 'query_material', 'params': {}}
    assert wms._ai_normalize_source_text(' 南京\n\t甲仓　M8 × 2 ') == '南京 甲仓 M8 × 2'
    with wms.app.test_request_context('/', headers={'X-WMS-Message-Id': 'header'}):
        assert wms._ai_extract_external_message_id() == 'header'
        assert wms._ai_extract_external_message_id({'msg_id': '中' * 130}) == '中' * 120
    assert wms._ai_normalize_image_attachments([{}])[1]
    assert wms._ai_normalize_file_attachments([None])[1]
    assert wms._ai_normalize_file_attachments([]) == ([], '')
    assert wms._ai_normalize_image_attachments([{}] * 4)[1].startswith('一次最多')
    assert [m.code for m in wms._ai_material_query('qa19-m')] == ['QA19-M']
    assert not wms._ai_parse_material_lines('')
    rows = wms._ai_parse_material_lines('QA19-M 2.25，QA19-M 5')
    assert [(m.code, float(q)) for m, q in rows] == [('QA19-M', 2.25)]


def test_material_lookup_by_intent(dashboard_rows):
    from ai import material_lookup
    assert wms._ai_material_query is material_lookup._ai_material_query
    assert wms._ai_query_materials_by_intent is material_lookup._ai_query_materials_by_intent
    assert not wms._ai_query_materials_by_intent({})
    for code, spec in [('BAR-1', '6*10'), ('BAR-2', 'SM76*10')]:
        wms.db.session.add(wms.Material(code=code, name='铜排', spec=spec))
    wms.db.session.flush()
    rows = wms._ai_query_materials_by_intent({'name': '铜排', 'spec': '6×10'})
    assert [row.code for row in rows] == ['BAR-1']
    assert [row.code for row in wms._ai_material_query('bar-2')] == ['BAR-2']


def test_stock_reply(dashboard_rows):
    from ai.inventory_replies import stock_reply
    m = wms.Material.query.filter_by(code='QA19-M').one()
    calls = []
    text = stock_reply('查询库存', [m], dashboard_rows[0], {m.id: 12},
                       build_prompt=wms._build_stock_query_llm_prompt, complete=calls.append)
    assert len(calls) == 1 and 'QA19-M' in calls[0]
    assert '当前库存：12' in text


def test_movement_reply(dashboard_rows):
    from ai.inventory_replies import movement_reply
    m = wms.Material.query.filter_by(code='QA19-M').one()
    args = ('查流水', m, [m.id], dashboard_rows[0], m.name, date(1900, 1, 1), date(1901, 1, 1), '上期')
    calls = []
    assert '没有出入库记录' in movement_reply(*args, complete=calls.append)
    assert len(calls) == 1 and '无流水记录' in calls[0]
    assert movement_reply(*args, complete=lambda prompt: '  已核对  ') == '已核对'


def test_document_setting_entrypoints(monkeypatch):
    from core import settings
    assert wms.purchase_in_order_requires_order is settings.purchase_in_order_requires_order
    assert not wms.purchase_in_order_requires_order()
    for enabled in (False, True):
        monkeypatch.setattr(wms, 'get_system_setting_bool', lambda key, default=False: enabled)
        assert wms.purchase_return_requires_order() is enabled
        number, error = wms.resolve_document_batch_no(' N ', previous='O')
        assert (number, error) == (('N', None) if enabled else
                                   (None, '批次管理已停用，请清空批次号或先在系统设置中启用'))


def test_format_file_size():
    from utils import format_file_size
    assert wms.format_file_size is format_file_size
    assert [format_file_size(v) for v in (0, 1023, 1024, 1536, 1024**4)] == [
        '0.00 B', '1023.00 B', '1.00 KB', '1.50 KB', '1.00 TB']


def test_iter_month_starts():
    import inspect
    start, end = date(2025, 12, 1), date(2026, 2, 1)
    months = wms._iter_month_starts(start, end)
    assert inspect.isgenerator(months)
    assert list(months) == [start, date(2026, 1, 1), end]
    assert list(wms._iter_month_starts(end, start)) == []


def test_is_inbound_transaction():
    classify = wms._is_inbound_transaction
    assert classify('opening', -1) is classify('opening_stock', 1) is None
    for kind in ('in', 'transfer_in', 'adjustment_in', 'check_in'):
        assert classify(kind, -1) is True
    for kind in ('out', 'transfer_out', 'adjustment_out', 'after_sale_out', 'check_out'):
        assert classify(kind, 1) is False
    assert classify(None, '-1') is False
    assert classify('unknown', None) is True


def test_four_warehouse_ledger_and_dashboard(dashboard_rows):
    from services.stock_primitives import get_all_warehouses_stock_quantities
    from services.warehouse_stock_service import apply_stock_delta
    m = wms.Material.query.filter_by(code='QA19-M').one()
    warehouses = list(dashboard_rows)
    for suffix, quantity in [('C', 30), ('D', 40)]:
        wh = wms.Warehouse(code='QA19-' + suffix, name='QA19仓' + suffix, status='active')
        wms.db.session.add(wh)
        wms.db.session.flush()
        ok, error = apply_stock_delta(m, quantity, transaction_type='in',
                                      reference_type='qa19_seed', warehouse=wh)
        assert ok, error
        warehouses.append(wh)
    wms.db.session.flush()
    closing = []
    for wh in warehouses:
        _, rows, totals = wms._build_ledger_report({
            'warehouse_id': wh.id, 'warehouse': wh.name, 'material_id': m.id,
            'start_date': date.today(), 'include_prices': False})
        assert totals['count'] == len(rows[1:-1]) == 1
        assert rows[0]['balance_quantity'] + rows[1]['in_quantity'] - rows[1]['out_quantity'] == totals['amount']
        assert rows[-1]['balance_quantity'] == totals['amount']
        stats, _ = wms.build_report_dashboard_context(wh)
        assert stats['stock_value'] == totals['amount'] * 2
        closing.append(totals['amount'])
    assert closing == [10, 20, 30, 40]
    assert sum(closing) == get_all_warehouses_stock_quantities([m.id])[m.id] == 100
