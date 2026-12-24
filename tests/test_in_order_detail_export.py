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
    cols = [header.index(key) for key in ('单据编号', '仓库', '数量')]
    assert sorted(tuple(row[i] for i in cols) for row in rows) == [
        ('EXPORT', '旧仓', n) for n in range(1, count + 1)]
