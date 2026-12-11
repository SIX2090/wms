"""Browser-audit regressions on the normal report and home routes."""
from datetime import date, datetime
from io import BytesIO
import re

import pytest
from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

import app as m


@pytest.fixture
def client_and_ids(monkeypatch):
    monkeypatch.setitem(m.app.config, 'TESTING', True)
    monkeypatch.setitem(m.app.config, 'WTF_CSRF_ENABLED', False)
    with m.app.app_context():
        assert m.db.engine.url.get_backend_name() == 'sqlite'
        assert m.db.engine.url.database in (None, '', ':memory:')
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()
        a = m.Warehouse(name='测试甲仓', code='WA', status='active', is_default=True)
        b = m.Warehouse(name='测试乙仓', code='WB', status='active')
        unit = m.Unit(code='EA', name='件')
        user = m.User(username='warehouse-test', role='warehouse', must_change_password=False,
                      password_hash=generate_password_hash('fixture'))
        supplier = m.Supplier(code='SUP', name='测试供应商')
        customer = m.Customer(code='CUS', name='测试客供方')
        m.db.session.add_all([a, b, unit, user, supplier, customer])
        m.db.session.flush()
        material = m.Material(code='MAT1', name='测试物料', unit_id=unit.id, price=4, stock=30)
        m.db.session.add(material)
        m.db.session.flush()
        for warehouse, quantity in [(a, 23), (b, 7)]:
            m.db.session.add(m.StockTransaction(material_id=material.id, quantity=quantity,
                                               warehouse_id=warehouse.id, transaction_type='in',
                                               created_at=datetime(2026, 9, 5)))
        orders = []
        for i, (kind, vendor_id, customer_id) in enumerate([
            ('采购入库', supplier.id, None), ('采购入库', None, None), ('产品入库', None, None),
            ('其他入库', None, None), ('其他入库', None, customer.id),
        ], start=1):
            order = m.InOrder(order_no=f'AUDIT-IN{i}', date=date(2026, 9, 5), status='pending',
                              business_type=kind, warehouse=a.name, supplier_id=vendor_id, customer_id=customer_id)
            orders.append(order)
        m.db.session.add_all(orders)
        m.db.session.commit()
        data = b.id, {order.order_no: order.id for order in orders}

    client = m.app.test_client()
    assert client.post('/login', data={'username': 'warehouse-test', 'password': 'fixture'}).status_code == 302
    return client, data


@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('kind', ['inventory', 'inventory_analysis', 'warehouse_monthly'])
def test_warehouse_report_price_visibility(client_and_ids, monkeypatch, enabled, kind):
    client, (warehouse_id, _) = client_and_ids
    monkeypatch.setattr(m, 'price_dimension_enabled', lambda: enabled)
    selected = {'warehouse_id': warehouse_id, 'start_date': '2026-09-01', 'end_date': '2026-09-30'}
    page = client.get('/report/view/' + kind, query_string=selected)
    assert page.status_code == 200
    if kind == 'warehouse_monthly':
        assert ('按月汇总（含金额）' in page.get_data(as_text=True)) is enabled
        assert ('按月汇总（纯数量）' in page.get_data(as_text=True)) is (not enabled)

    url = '/report/api/' + kind
    result = client.get(url, query_string=selected).get_json()
    assert result['status'] == 'success'
    monthly = kind == 'warehouse_monthly'
    code_key, quantity_key = ('material_code', 'ending_quantity') if monthly else ('code', 'stock')
    amount_key = 'inventory_amount' if monthly else 'stock_value'
    rows = [row for row in result['data'] if row.get(code_key) == 'MAT1']
    assert len(rows) == 1 and rows[0][quantity_key] == 7
    fields = {col['field'] for col in result['columns']}
    for name in ('price', amount_key):
        assert (name in fields) is enabled
        assert (name in rows[0]) is enabled
    if not monthly:
        assert result['summary']['quantity'] == 7
        for section in ('summary', 'summary_labels', 'summary_types'):
            assert ('amount' in result[section]) is enabled
        if enabled:
            assert rows[0]['price'] == 4
            assert rows[0][amount_key] == result['summary']['amount'] == 28

    excel = client.get(url, query_string={**selected, 'export': 'excel'})
    assert excel.status_code == 200
    with BytesIO(excel.data) as handle:
        sheet = load_workbook(handle, read_only=True).active
        values = list(sheet.values)
    assert any('MAT1' in row and 7 in row for row in values)
    for price_label in ('单价', '库存金额'):
        assert any(price_label in row for row in values) is enabled


def test_inbound_counterparty(client_and_ids):
    client, (_, ids) = client_and_ids
    response = client.get('/')
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    for code, kind, party in [
        ('AUDIT-IN1', '采购入库', '测试供应商'), ('AUDIT-IN2', '采购入库', '未选择供应商'),
        ('AUDIT-IN3', '产品入库', ''), ('AUDIT-IN4', '其他入库', ''), ('AUDIT-IN5', '其他入库', '测试客供方'),
    ]:
        href = '/in_order/' + str(ids[code])
        card = re.search(rf'<a href="{href}" class="todo-item".*?</a>', page, re.S)
        assert card, code
        assert code in card[0] and kind in card[0] and '继续处理' in card[0]
        if party:
            assert party in card[0]
        if kind != '采购入库':
            assert '未选择供应商' not in card[0]
        detail = client.get(href)
        assert detail.status_code == 200 and code in detail.get_data(as_text=True)
