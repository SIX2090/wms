"""已保存的入库单从当前原单导出，不依赖可编辑明细的导入组件。"""
from io import BytesIO

from bs4 import BeautifulSoup
from openpyxl import load_workbook
import pytest

import app as w
from tests.test_web_document_idempotency import receipt_case


@pytest.mark.parametrize('kind,role,status,count', [
    ('其他入库', 'admin', 'completed', 817),
    ('采购入库', 'warehouse', 'completed', 1),
    ('产品入库', 'finance', 'completed', 1),
    ('销售退货入库', 'warehouse', 'pending', 1),
    ('其他入库', 'purchase', 'pending', 1),
    ('其他入库', 'warehouse', 'pending', 1),
    ('其他入库', 'production', 'completed', 1),
    ('其他入库', 'sales', 'completed', 1),
])
def test_in_order_detail_export(receipt_case, kind, role, status, count):
    client, _ = receipt_case
    with w.app.app_context():
        w.User.query.one().role = role
        material = w.Material.query.one()
        material.storage_location = 'A01-02'
        w.db.session.add(w.InOrder(order_no='OTHER', warehouse='重试仓', business_type=kind,
                                   status=status, items=[w.InOrderItem(
                                       material=material, quantity=999, price=0, amount=0)]))
        order = w.InOrder(order_no='EXPORT', warehouse='旧仓', business_type=kind, status=status)
        order.items = [w.InOrderItem(material=material, quantity=n, price=0, amount=0)
                       for n in range(1, count + 1)]
        w.db.session.add(order)
        w.db.session.commit()
        oid = order.id

    response = client.get(f'/in_order/{oid}')
    assert response.status_code == 200
    page = BeautifulSoup(response.get_data(as_text=True), 'html.parser')
    table = page.select_one('#materialTable')
    keys = [cell['data-column-key'] for cell in table.select('thead th[data-column-key]')]
    locations = table.select('tbody td[data-column-key="storage_location"]')
    if kind == '其他入库':
        assert keys[keys.index('material_code') + 1] == 'storage_location'
        assert [cell.get_text(strip=True) for cell in locations] == ['A01-02'] * count
        assert len(table.select('tfoot td[data-column-key="storage_location"]')) == 1
    else:
        assert 'storage_location' not in keys and not locations
    actions = page.select('.wms-more-dropdown .dropdown-item')
    exports = [node for node in actions if node.get_text(strip=True) == '导出 Excel']
    editable = status == 'pending' and role == 'warehouse' and kind != '销售退货入库'
    assert any(node.get_text(strip=True) == '导入明细' for node in actions) == editable
    if role in ('production', 'sales'):
        assert not exports
        return

    link, = exports
    assert link.get('href') == f'/in_order/{oid}/export' and link.has_attr('download')
    result = client.get(link['href'])
    assert result.status_code == 200 and 'attachment' in result.headers['Content-Disposition']
    rows = load_workbook(BytesIO(result.data)).active.values
    header = next(rows)
    rows = list(rows)
    if kind == '其他入库':
        index = header.index('物料编码') + 1
        assert header[index:index + 2] == ('存放库位', '物料名称')
        assert [row[index] for row in rows] == ['A01-02'] * count
    else:
        assert '存放库位' not in header
    cols = [header.index(key) for key in ('单据编号', '仓库', '数量')]
    assert sorted(tuple(row[i] for i in cols) for row in rows) == [
        ('EXPORT', '旧仓', n) for n in range(1, count + 1)]


@pytest.mark.parametrize('prices', [False, True])
def test_other_in_location_uses_current_material_and_exports_safe_text(receipt_case, prices):
    client, _ = receipt_case
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1' if prices else '0')
        material = w.Material.query.one()
        material.storage_location = '旧值'
        order = w.InOrder(order_no='LOC', warehouse='重试仓', business_type='其他入库',
                          status='completed', remark='原备注')
        order.items = [w.InOrderItem(material=m, quantity=2, price=3, amount=6) for m in
                       (material, w.Material(code='EMPTY', name='未填库位', stock=0))]
        w.db.session.add(order)
        w.db.session.commit()
        material.storage_location = '=1+2'
        w.db.session.commit()
        oid = order.id

    for path in ('/other_in_order/add', f'/in_order/{oid}'):
        response = client.get(path)
        assert response.status_code == 200
        page = BeautifulSoup(response.get_data(as_text=True), 'html.parser')
        cells = page.select('#materialTable [data-column-key="storage_location"]')
        assert cells[0].get_text(strip=True) == '存放库位'
        assert [cell.get_text(strip=True) for cell in cells[1:-1]] == (
            [] if path.endswith('/add') else ['=1+2', ''])
    header, *rows = load_workbook(BytesIO(client.get(f'/in_order/{oid}/export').data)).active.values
    assert {row[header.index('物料编码')]: row[header.index('存放库位')] for row in rows} == {
        'RETRY': "'=1+2", 'EMPTY': None}
    assert all(row[header.index('备注')] == '原备注' and row[header.index('数量')] == 2 for row in rows)
    if prices:
        assert all((row[header.index('单价')], row[header.index('金额')]) == (3, 6) for row in rows)
    else:
        assert '单价' not in header and '金额' not in header
