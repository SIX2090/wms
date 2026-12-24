"""出库单查看态导出必须与编辑组件无关。"""
from io import BytesIO

from bs4 import BeautifulSoup
from openpyxl import load_workbook
import pytest

import app as w
from tests.test_web_document_idempotency import receipt_case


@pytest.mark.parametrize('kind,role,status', [
    ('其他出库', 'admin', 'completed'),
    ('领料单', 'warehouse', 'completed'),
    ('采购退货出库', 'purchase', 'completed'),
    ('销售出库', 'sales', 'completed'),
    ('其他出库', 'finance', 'pending'),
    ('其他出库', 'warehouse', 'pending'),
    ('领料单', 'production', 'completed'),
])
def test_out_order_detail_export(receipt_case, kind, role, status):
    client, _ = receipt_case
    with w.app.app_context():
        w.User.query.one().role = role
        order = w.OutOrder(order_no='OUT-EXPORT', business_type=kind, status=status, warehouse='重试仓')
        order.items = [w.OutOrderItem(material=w.Material.query.one(), quantity=7, price=0, amount=0)]
        w.db.session.add(order)
        w.db.session.commit()
        oid = order.id

    response = client.get(f'/out_order/{oid}')
    assert response.status_code == 200
    page = BeautifulSoup(response.get_data(as_text=True), 'html.parser')
    actions = page.select('.wms-more-dropdown .dropdown-item')
    exports = [node for node in actions if node.get_text(strip=True) == '导出 Excel']
    assert any(node.get_text(strip=True) == '导入明细' for node in actions) == (
        status == 'pending' and role == 'warehouse')
    if role == 'production':
        assert not exports
        return

    link, = exports
    assert link.get('href') == f'/out_order/{oid}/export' and link.has_attr('download')
    result = client.get(link['href'])
    assert result.status_code == 200 and 'attachment' in result.headers['Content-Disposition']
    header, row = load_workbook(BytesIO(result.data)).active.values
    assert (row[header.index('单据编号')], row[header.index('数量')]) == ('OUT-EXPORT', 7)
